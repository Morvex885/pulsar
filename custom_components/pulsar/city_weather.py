"""Погода в явно указанном городе через Open-Meteo и MET Norway."""

import asyncio
import logging
import re
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal, ROUND_DOWN
from email.utils import parsedate_to_datetime
from math import isfinite
from time import monotonic
from unicodedata import category, combining, normalize

from aiohttp import ClientError, ClientResponse, ClientSession, ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .http import read_json
from .language import language_code

_LOGGER = logging.getLogger(__name__)

_GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
_GEOCODING_ID = "https://geocoding-api.open-meteo.com/v1/get"
_CITY_ID = re.compile(r"geonames:([1-9][0-9]{0,9})")
_OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
_MET = "https://api.met.no/weatherapi/locationforecast/2.0/compact"
_USER_AGENT = "Pulsar https://github.com/Morvex885/pulsar"
_TIMEOUT = ClientTimeout(total=4)
_HTTP_ERRORS = (ClientError, TimeoutError, ValueError)
_DEFAULT_RETRY_DELAY = timedelta(minutes=10)
_OPEN_METEO_CONCURRENT_REQUESTS = 2
_OPEN_METEO_REQUESTS_PER_MINUTE = 60
_MET_MAX_LOCATIONS = 32
_MET_DEFAULT_TTL = timedelta(minutes=10)
_MET_REQUESTS_PER_SECOND = 19
_MIN_UTC = datetime.min.replace(tzinfo=UTC)
_HOUR = timedelta(hours=1)
_UNITS = {
    "temperature": "°C",
    "wind_speed": "m/s",
    "pressure": "hPa",
    "precipitation": "mm",
    "humidity": "%",
    "precipitation_probability": "%",
    "wind_bearing": "°",
}
_OPEN_CURRENT = {
    "temperature_2m": "temperature",
    "apparent_temperature": "apparent_temperature",
    "weather_code": "condition",
    "relative_humidity_2m": "humidity",
    "pressure_msl": "pressure",
    "wind_speed_10m": "wind_speed",
    "wind_direction_10m": "wind_bearing",
    "precipitation": "precipitation",
}
_OPEN_FIELDS = {
    "current": _OPEN_CURRENT,
    "hourly": _OPEN_CURRENT | {"precipitation_probability": "precipitation_probability"},
    "daily": {
        "weather_code": "condition",
        "temperature_2m_max": "temperature",
        "temperature_2m_min": "templow",
        "precipitation_sum": "precipitation",
        "precipitation_probability_max": "precipitation_probability",
        "wind_speed_10m_max": "wind_speed",
    },
}
_OPEN_DAILY_HOURLY = (
    "temperature_2m", "weather_code", "wind_speed_10m", "precipitation_probability", "precipitation",
)
_WMO = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "freezing fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "light rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "light snowfall",
    73: "moderate snowfall",
    75: "heavy snowfall",
    77: "snow grains",
    80: "light rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "light snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with light hail",
    97: "heavy thunderstorm",
    99: "thunderstorm with heavy hail",
}
_MET_FIELDS = {
    "air_temperature": "temperature",
    "relative_humidity": "humidity",
    "wind_speed": "wind_speed",
    "wind_from_direction": "wind_bearing",
    "air_pressure_at_sea_level": "pressure",
}
_MET_INTERVALS = {hours: timedelta(hours=hours) for hours in (1, 6)}
_NAME_PUNCTUATION = str.maketrans("’‐‑", "'--")


def valid_city(city: str) -> bool:
    """Проверить название с необязательным регионом или идентификатор варианта."""
    if not isinstance(city, str):
        return False
    city = city.strip()
    if _CITY_ID.fullmatch(city):
        return True
    if not 1 <= len(city) <= 100 or city.count(",") > 1:
        return False
    for part in city.split(","):
        if not any(char.isalpha() for char in part) or not all(
            char.isalpha() or char in "'.-’‐‑" or category(char) in {"Zs", "Mn", "Mc"}
            for char in part
        ):
            return False
        text = part.strip().casefold()
        if not any(char.isspace() for char in text):
            _, dot, suffix = text.removesuffix(".").rpartition(".")
            if text.startswith("www.") or (
                dot and suffix.isascii() and (
                    len(suffix) == 2 and suffix.isalpha()
                    or suffix in {"app", "com", "dev", "info", "invalid", "local", "net", "org", "test"}
                )
            ):
                return False
    return True


def _name(value: str) -> str:
    return " ".join(normalize("NFC", value).casefold().translate(_NAME_PUNCTUATION).split())


def _unaccented(value: str) -> str:
    return "".join(char for char in normalize("NFD", value) if not combining(char))


def _label(value: object) -> str:
    if isinstance(value, str) and len(value) <= 100 and value.isprintable():
        return value.strip()
    return ""


def _number(value: object) -> int | float | None:
    try:
        if type(value) in (int, float) and isfinite(value):
            return value
    except OverflowError:
        pass
    return None


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _location(record: dict) -> dict:
    return {
        field: label
        for field, raw in (
            ("name", record.get("name")),
            ("region", record.get("admin1")),
            ("country", record.get("country") or record.get("country_code")),
        )
        if (label := _label(raw))
    }


def _is_city(record: dict) -> bool:
    feature = record.get("feature_code")
    return not isinstance(feature, str) or feature.startswith("PPL")


def _select_city(body: object, city: str) -> tuple[dict | None, dict | None]:
    if not isinstance(body, dict) or body.get("error"):
        return None, {"error": "unavailable"}
    records = body.get("results", [])
    if not isinstance(records, list):
        return None, {"error": "unavailable"}
    exact, accent_matches, others = {}, {}, {}
    malformed = False
    name = _name(city.partition(",")[0])
    unaccented_name = _unaccented(name)
    for record in records:
        if not isinstance(record, dict):
            malformed = True
            continue
        if not _is_city(record):
            continue
        location = _location(record)
        if not location.get("name"):
            malformed = True
            continue
        normalized = _name(location["name"])
        ident = record.get("id")
        key = ident if type(ident) is int else (
            normalized,
            _number(record.get("latitude")),
            _number(record.get("longitude")),
            location.get("region"),
            location.get("country"),
        )
        if normalized == name:
            exact.setdefault(key, record)
        elif _unaccented(normalized) == unaccented_name:
            accent_matches.setdefault(key, record)
        else:
            others.setdefault(key, record)
    matches = exact or accent_matches or others
    if not matches:
        return None, {"error": "unavailable" if malformed else "city_not_found"}
    if len(matches) == 1:
        return next(iter(matches.values())), None
    choices = []
    for ident, record in matches.items():
        if type(ident) is int and 0 < ident < 10**10:
            location = _location(record)
            choices.append((location, ", ".join(dict.fromkeys(location.values())), record, ident))
    base_labels = [label for _, label, _, _ in choices]
    labels = [
        ", ".join(dict.fromkeys((location["name"], county, *location.values())))
        if base_labels.count(label) > 1 and (county := _label(record.get("admin2"))) else label
        for location, label, record, _ in choices
    ]
    queries = {}
    for (_, _, _, ident), label in zip(choices, labels, strict=True):
        if labels.count(label) > 1:
            label = f"{label} (GeoNames {ident})"
        queries[label] = f"geonames:{ident}"
        if len(queries) == 3:
            break
    if not queries:
        return None, {"error": "unavailable"}
    return None, {"error": "ambiguous_city", "candidates": list(queries), "candidate_queries": queries}


def _open_hour_value(column: object, index: int) -> int | float | None:
    if isinstance(column, list) and index < len(column):
        return _number(column[index])
    return None


def _open_values(section: dict, fields: dict, index: int | None = None) -> dict:
    row = {}
    for source, target in fields.items():
        column = section.get(source)
        value = _number(column) if index is None else _open_hour_value(column, index)
        if value is not None:
            if target == "condition":
                if (condition := _WMO.get(value)) is not None:
                    row[target] = condition
            else:
                row[target] = value
    return row


def _open_time(value: object, daily: bool) -> date | datetime | None:
    try:
        if daily:
            if isinstance(value, str) and len(value) == 10 and value[4] == value[7] == "-":
                return date.fromisoformat(value)
        elif type(value) is int:
            return dt_util.utc_from_timestamp(value)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _open_rows(body: object, period: str, day: int, now: datetime) -> list[dict] | None:
    if not isinstance(body, dict) or body.get("error"):
        return None
    section = _object(body.get(period))
    fields = _OPEN_FIELDS[period]
    if period == "current":
        instant = _open_time(section.get("time"), False)
        values = _open_values(section, fields)
        if instant is None or not values:
            return None
        return [{"time": instant.astimezone(now.tzinfo).isoformat(), **values}]

    times = section.get("time")
    if not isinstance(times, list):
        return None
    today = now.date()
    target = today + timedelta(days=day)
    last = today + timedelta(days=6)
    daily = period == "daily"
    rows = {}
    valid = False
    for index, value in enumerate(times):
        instant = _open_time(value, daily)
        if instant is None or not (values := _open_values(section, fields, index)):
            continue
        valid = True
        if daily:
            if not today <= instant <= last:
                continue
            local = instant
        else:
            local = instant.astimezone(now.tzinfo)
            if local.date() != target:
                continue
        rows.setdefault(instant, {"time": local.isoformat(), **values})
    return [rows[instant] for instant in sorted(rows)[:25]] if valid else None


def _day_start(day: date, zone: tzinfo) -> datetime:
    return datetime.combine(day, time.min, zone).astimezone(UTC)


def _open_dst_daily(body: object, now: datetime) -> list[dict] | None:
    section = _object(_object(body).get("hourly"))
    times = section.get("time")
    if _object(body).get("error") or not isinstance(times, list):
        return None
    samples = {}
    groups = defaultdict(list)
    today = now.date()
    last = today + timedelta(days=6)
    for index, value in enumerate(times):
        instant = _open_time(value, False)
        if instant is None or instant in samples:
            continue
        samples[instant] = index
        local_day = instant.astimezone(now.tzinfo).date()
        if today <= local_day <= last:
            groups[local_day].append(instant)

    rows = []
    for day, instants in sorted(groups.items()):
        row = {"time": day.isoformat()}
        for variable, high, low in (
            ("temperature_2m", "temperature", "templow"),
            ("wind_speed_10m", "wind_speed", None),
            ("weather_code", "condition", None),
        ):
            column = section.get(variable)
            values = [
                value for instant in instants
                if (value := _open_hour_value(column, samples[instant])) is not None
                and (high != "condition" or value in _WMO)
            ]
            if values:
                maximum = max(values)
                row[high] = _WMO[maximum] if high == "condition" else maximum
                if low is not None:
                    row[low] = min(values)

        start = _day_start(day, now.tzinfo)
        end = _day_start(day + timedelta(days=1), now.tzinfo)
        first = start.replace(minute=0, second=0, microsecond=0)
        if first < start:
            first += _HOUR
        last_hour = end.replace(minute=0, second=0, microsecond=0)
        hours = (last_hour - first) // _HOUR
        calendar_hours = hours + (last_hour < end)
        complete = len(instants) == calendar_hours and all(
            first + i * _HOUR in samples for i in range(calendar_hours)
        )

        rain_column = section.get("precipitation")
        probability_column = section.get("precipitation_probability")
        total: int | float | None = 0 if complete else None
        aligned = first == start and last_hour == end
        probability = 0 if complete and aligned else None
        # Осадки и их вероятность относятся к часу до отметки, включая следующую полночь.
        # При дробной границе вероятность для части часа неизвестна.
        for i in range(1, hours + 1):
            index = samples.get(first + i * _HOUR)
            if index is None:
                total = probability = None
                break
            if total is not None:
                rain = _open_hour_value(rain_column, index)
                total = None if rain is None or rain < 0 else total + rain
            if probability is not None:
                value = _open_hour_value(probability_column, index)
                probability = None if value is None or not 0 <= value <= 100 else max(probability, value)
        if probability is not None:
            row["precipitation_probability"] = probability

        # Если полночь разрезает час, его вклад известен только при нулевых осадках.
        if total is not None and not aligned:
            for split, hour_end in ((first > start, first), (last_hour < end, last_hour + _HOUR)):
                if split:
                    index = samples.get(hour_end)
                    if index is None or _open_hour_value(rain_column, index) != 0:
                        total = None
                        break
        if not complete or (total is None and (end - start) % _HOUR):
            row["partial"] = True
        if _number(total) is not None:
            row["precipitation"] = total

        if len(row) > 1 + ("partial" in row):
            rows.append(row)
    return rows or None


@dataclass(slots=True)
class _Interval:
    hours: int
    condition: str
    precipitation: int | float | None


@dataclass(slots=True)
class _Point:
    instant: datetime
    values: dict
    intervals: list[_Interval]


def _met_points(body: object) -> list[_Point]:
    series = _object(_object(body).get("properties")).get("timeseries")
    if not isinstance(series, list):
        return []
    points = {}
    for item in series:
        item = _object(item)
        value = item.get("time")
        if not isinstance(value, str):
            continue
        try:
            instant = dt_util.parse_datetime(value)
            if instant is None or instant.tzinfo is None:
                continue
            instant = instant.astimezone(UTC)
            if not 1 < instant.year < 9999:
                continue
        except (ValueError, OverflowError):
            continue
        data = _object(item.get("data"))
        details = _object(_object(data.get("instant")).get("details"))
        values = {
            key: value for field, key in _MET_FIELDS.items()
            if (value := _number(details.get(field))) is not None
        }
        intervals = []
        for hours in _MET_INTERVALS:
            section = _object(data.get(f"next_{hours}_hours"))
            if not section:
                continue
            symbol = _object(section.get("summary")).get("symbol_code")
            condition = (
                symbol if isinstance(symbol, str) and len(symbol) <= 40
                and symbol.isascii() and symbol.replace("_", "").isalpha() else ""
            )
            rain = _number(_object(section.get("details")).get("precipitation_amount"))
            rain = rain if rain is not None and rain >= 0 else None
            if condition or rain is not None:
                intervals.append(_Interval(hours, condition, rain))
        if values or intervals:
            points.setdefault(instant, _Point(instant, values, intervals))
    return [points[instant] for instant in sorted(points)]


def _met_row(point: _Point, local: datetime) -> dict:
    row = {"time": local.isoformat(), **point.values}
    if point.intervals:
        interval = point.intervals[0]
        row["interval_hours"] = interval.hours
        if interval.condition:
            row["condition"] = interval.condition
        if interval.precipitation is not None:
            row["precipitation"] = interval.precipitation
    return row


def _coverage(points: list[_Point]) -> list[tuple[datetime, datetime]]:
    coverage = []
    for point in points:
        if point.intervals:
            end = point.instant + _MET_INTERVALS[point.intervals[-1].hours]
            if coverage and point.instant <= coverage[-1][1]:
                if end > coverage[-1][1]:
                    coverage[-1] = (coverage[-1][0], end)
            else:
                coverage.append((point.instant, end))
    return coverage


def _daily_met_row(
    day: date, zone: tzinfo, points: list[_Point], coverage: list[tuple[datetime, datetime]]
) -> dict:
    start = _day_start(day, zone)
    end = _day_start(day + timedelta(days=1), zone)
    noon = datetime.combine(day, time(12), zone).astimezone(UTC)
    row = {"time": day.isoformat()}
    temperatures = [point.values["temperature"] for point in points if "temperature" in point.values]
    if temperatures:
        row["temperature"], row["templow"] = max(temperatures), min(temperatures)
    winds = [point.values["wind_speed"] for point in points if "wind_speed" in point.values]
    if winds:
        row["wind_speed"] = max(winds)
    middle = min(points, key=lambda point: abs(point.instant - noon))
    if middle.intervals and middle.intervals[0].condition:
        row["representative_condition"] = middle.intervals[0].condition
    if not any(begin <= start and end <= finish for begin, finish in coverage):
        row["partial"] = True
        return row

    # Идём от конца суток: короткий интервал берём только если после него нет разрыва.
    totals = {end: 0}
    for point in reversed(points):
        for interval in point.intervals:
            finish = point.instant + _MET_INTERVALS[interval.hours]
            if interval.precipitation is not None and finish in totals:
                totals[point.instant] = interval.precipitation + totals[finish]
                break
    if (total := _number(totals.get(start))) is not None:
        row["precipitation"] = total
    return row


def _met_rows(points: list[_Point], period: str, day: int, now: datetime) -> list[dict]:
    zone = now.tzinfo
    if period == "current":
        utc_now = now.astimezone(UTC)
        nearest = min(points, key=lambda point: abs(point.instant - utc_now))
        return [_met_row(nearest, nearest.instant.astimezone(zone))]
    today = now.date()
    if period == "hourly":
        target = today + timedelta(days=day)
        return [
            _met_row(point, local) for point in points
            if (local := point.instant.astimezone(zone)).date() == target
        ][:25]
    last = today + timedelta(days=6)
    groups = defaultdict(list)
    for point in points:
        local_day = point.instant.astimezone(zone).date()
        if today <= local_day <= last:
            groups[local_day].append(point)
    coverage = _coverage(points)
    return [_daily_met_row(day, zone, group, coverage) for day, group in groups.items()]


def _http_date(value: str | None) -> datetime | None:
    if value:
        try:
            parsed = parsedate_to_datetime(value)
            return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except (ValueError, OverflowError):
            pass
    return None


def _retry_at(value: str | None, now: datetime) -> datetime:
    if value and value.isascii() and value.isdecimal():
        try:
            return now + timedelta(seconds=int(value))
        except (ValueError, OverflowError):
            pass
    return _http_date(value) or now + _DEFAULT_RETRY_DELAY


class _OpenMeteoLimit:
    def __init__(self) -> None:
        self._active = 0
        self._attempts: deque[float] = deque(maxlen=_OPEN_METEO_REQUESTS_PER_MINUTE)
        self._retry_at = _MIN_UTC

    @asynccontextmanager
    async def request(
        self, client: ClientSession, url: str, params: dict
    ) -> AsyncIterator[ClientResponse | None]:
        if self._active == _OPEN_METEO_CONCURRENT_REQUESTS or dt_util.utcnow() < self._retry_at:
            yield None
            return
        tick = monotonic()
        if len(self._attempts) == self._attempts.maxlen and tick - self._attempts[0] < 60:
            yield None
            return
        self._attempts.append(tick)
        self._active += 1
        try:
            async with client.get(url, params=params, timeout=_TIMEOUT, allow_redirects=False) as response:
                if response.status == 429:
                    self._retry_at = max(
                        self._retry_at, _retry_at(response.headers.get("Retry-After"), dt_util.utcnow())
                    )
                    yield None
                else:
                    yield response
        finally:
            self._active -= 1


def _truncate_coordinate(value: int | float) -> str:
    coordinate = Decimal(str(value)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    return format(coordinate.normalize() if coordinate else Decimal(0), "f")


@dataclass(slots=True)
class _MetCache:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    points: list[_Point] = field(default_factory=list)
    expires: datetime = _MIN_UTC
    last_modified: str | None = None
    attempt: int = 0
    successful_attempt: int = -1


class CityWeather:
    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        # При перегрузке прогноза геокодирование должно работать для резерва MET Norway.
        self._open_geocoding = _OpenMeteoLimit()
        self._open_forecast = _OpenMeteoLimit()
        self._met_cache: dict[tuple[str, str], _MetCache] = {}
        self._met_retry_at = _MIN_UTC
        self._met_attempts = deque(maxlen=_MET_REQUESTS_PER_SECOND)

    async def async_weather(self, city: str, period: str, day: int, language: str) -> dict:
        if (
            not valid_city(city) or period not in ("current", "daily", "hourly")
            or type(day) is not int or not 0 <= day <= 6 or (period != "hourly" and day)
        ):
            return {"error": "invalid_arguments"}
        try:
            async with asyncio.timeout(10):
                return await self._async_weather(city.strip(), period, day, language)
        except TimeoutError:
            return {"error": "unavailable"}

    async def _async_weather(self, city: str, period: str, day: int, language: str) -> dict:
        client = async_get_clientsession(self._hass)
        language = language_code(language)
        selected = _CITY_ID.fullmatch(city)
        if selected:
            ident = int(selected[1])
            url, params = _GEOCODING_ID, {"id": ident, "language": language}
        else:
            url, params = _GEOCODING, {"name": city, "language": language, "count": 10, "format": "json"}
        try:
            async with self._open_geocoding.request(client, url, params) as response:
                if selected and response is not None and response.status == 400:
                    return {"error": "city_not_found"}
                if response is None or response.status != 200:
                    return {"error": "unavailable"}
                body = await read_json(response)
                if selected:
                    record = _object(body)
                    if record.get("id") != ident or record.get("error"):
                        return {"error": "unavailable"}
                    if not _is_city(record):
                        return {"error": "city_not_found"}
                    if not _label(record.get("name")):
                        return {"error": "unavailable"}
                else:
                    record, error = _select_city(body, city)
                    if error is not None:
                        return error
        except _HTTP_ERRORS:
            return {"error": "unavailable"}
        latitude = _number(record.get("latitude"))
        longitude = _number(record.get("longitude"))
        timezone = record.get("timezone")
        if (
            latitude is None or not -90 <= latitude <= 90
            or longitude is None or not -180 <= longitude <= 180
            or not isinstance(timezone, str)
            or timezone in ("localtime", "posixrules")
            or timezone.startswith(("posix/", "right/"))
            or (zone := await dt_util.async_get_time_zone(timezone)) is None
        ):
            return {"error": "unavailable"}

        now = dt_util.utcnow().astimezone(zone)
        today = now.date()
        # Open-Meteo использует текущее смещение на всём диапазоне.
        dst_daily = period == "daily" and any(
            datetime.combine(today + timedelta(days=i), time.min, zone).utcoffset() != now.utcoffset()
            for i in range(8)
        )
        section = "hourly" if dst_daily else period
        fields = _OPEN_DAILY_HOURLY if dst_daily else _OPEN_FIELDS[period]
        params = {
            "latitude": latitude,
            "longitude": longitude,
            # При дробном смещении Open-Meteo сдвигает метки, но не часовые данные.
            "timezone": "GMT" if dst_daily else timezone,
            "forecast_days": 7,
            "wind_speed_unit": "ms",
            "timeformat": "iso8601" if section == "daily" else "unixtime",
            section: ",".join(fields),
        }
        if dst_daily:
            utc_today = now.astimezone(UTC).date()
            start = _day_start(today, zone)
            end = _day_start(today + timedelta(days=7), zone)
            params["past_days"] = (utc_today - start.date()).days
            params["forecast_days"] = ((end + _HOUR).date() - utc_today).days + 1
        elif section == "hourly":
            params["past_days"] = 1
            params["forecast_days"] = day + 2
        rows = None
        try:
            async with self._open_forecast.request(client, _OPEN_METEO, params) as response:
                if response is not None:
                    if 400 <= response.status < 500:
                        return {"error": "unavailable"}
                    if response.status == 200:
                        body = await read_json(response)
                        rows = _open_dst_daily(body, now) if dst_daily else _open_rows(body, period, day, now)
        except (*_HTTP_ERRORS, OverflowError):
            pass
        source = "open_meteo"
        if rows is None:
            points = await self._async_met(client, latitude, longitude)
            if not points:
                return {"error": "unavailable"}
            source = "met_no"
            rows = _met_rows(points, period, day, now)
        if not rows:
            return {"error": "no_forecast"}
        return {
            "source": source,
            "timezone": timezone,
            "local_now": now.isoformat(),
            "location": _location(record),
            "units": dict(_UNITS),
            "rows": rows,
        }

    async def _async_met(
        self, client: ClientSession, latitude: int | float, longitude: int | float
    ) -> list[_Point]:
        key = (_truncate_coordinate(latitude), _truncate_coordinate(longitude))
        now = dt_util.utcnow()
        cached = self._met_cache.get(key)
        if cached is None:
            if now < self._met_retry_at:
                return []
            if len(self._met_cache) >= _MET_MAX_LOCATIONS:
                expired = [
                    coordinates for coordinates, entry in self._met_cache.items()
                    if not entry.lock.locked() and entry.expires <= now
                ]
                for stale in expired:
                    del self._met_cache[stale]
                if not expired:
                    return []
            cached = self._met_cache[key] = _MetCache()
        attempt = cached.attempt
        async with cached.lock:
            now = dt_util.utcnow()
            if now < cached.expires:
                return cached.points
            if attempt != cached.attempt:
                return cached.points if cached.successful_attempt == cached.attempt else []
            if now < self._met_retry_at:
                return []
            tick = monotonic()
            if (
                len(self._met_attempts) == _MET_REQUESTS_PER_SECOND
                and tick - self._met_attempts[0] < 1
            ):
                return []
            self._met_attempts.append(tick)
            headers = {"User-Agent": _USER_AGENT}
            if (modified := _http_date(cached.last_modified)) is not None and modified <= now:
                headers["If-Modified-Since"] = cached.last_modified
            try:
                async with client.get(
                    _MET, params={"lat": key[0], "lon": key[1]}, headers=headers, timeout=_TIMEOUT,
                    allow_redirects=False,
                ) as response:
                    if response.status == 429:
                        self._met_retry_at = max(
                            self._met_retry_at, _retry_at(response.headers.get("Retry-After"), dt_util.utcnow())
                        )
                        return []
                    if response.status == 304 and cached.points:
                        points = cached.points
                        cached.last_modified = response.headers.get("Last-Modified", cached.last_modified)
                    elif response.status in (200, 203):
                        if response.status == 203:
                            _LOGGER.warning("MET Norway предупреждает об устаревшей версии API прогноза")
                        points = _met_points(await read_json(response))
                        if not points:
                            return []
                        cached.last_modified = response.headers.get("Last-Modified")
                    else:
                        return []
                    cached.points = points
                    cached.successful_attempt = cached.attempt + 1
                    cached.expires = (
                        _http_date(response.headers.get("Expires"))
                        or dt_util.utcnow() + _MET_DEFAULT_TTL
                    )
                    return points
            except _HTTP_ERRORS:
                return []
            finally:
                cached.attempt += 1
