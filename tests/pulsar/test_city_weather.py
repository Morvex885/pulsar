"""Погода в городе на изолированных HTTP-ответах поставщиков."""

import asyncio
import json
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from urllib.parse import urlparse

from aiohttp import ClientConnectionError
import pytest
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.pulsar import city_weather
from custom_components.pulsar.city_weather import CityWeather, valid_city
from custom_components.pulsar.weather_units import convert_weather, display_units

_GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
_OPEN = "https://api.open-meteo.com/v1/forecast"
_MET = "https://api.met.no/weatherapi/locationforecast/2.0/compact"


def _time(value):
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def _epoch(value):
    return int(_time(value).timestamp())


def _place(**changes):
    return {
        "name": "Paris",
        "admin1": "Île-de-France",
        "country": "France",
        "latitude": 48.856612,
        "longitude": -2.352298,
        "timezone": "Europe/Paris",
        **changes,
    }


def _series(*points):
    return {"properties": {"timeseries": list(points)}}


def _point(instant, temperature, *, hourly=None, six_hourly=None):
    data = {
        "instant": {
            "details": {
                "air_temperature": temperature,
                "wind_speed": 3,
                "wind_from_direction": 170,
                "relative_humidity": 73,
                "air_pressure_at_sea_level": 1015,
                "cloud_area_fraction": 100,
            }
        }
    }
    for hours, rain in [(1, hourly), (6, six_hourly)]:
        if rain is not None:
            data[f"next_{hours}_hours"] = {
                "summary": {"symbol_code": "rain" if rain else "clearsky_day"},
                "details": {"precipitation_amount": rain},
            }
    return {"time": instant.isoformat(), "data": data}


class _Response:
    def __init__(self, body, status, headers, entered, release):
        self.body = body
        self.content = self
        self.status = status
        self.headers = headers
        self.entered = entered
        self.release = release

    async def __aenter__(self):
        if self.entered is not None:
            self.entered.set()
            await self.release.wait()
        if isinstance(self.body, (ClientConnectionError, TimeoutError)):
            raise self.body
        return self

    async def __aexit__(self, *_):
        pass

    async def iter_chunked(self, size):
        if isinstance(self.body, ValueError):
            raise self.body
        yield json.dumps(self.body).encode()


class _HTTP:
    def __init__(self):
        self.calls = []
        self.responses = defaultdict(deque)

    def reply(self, url, body=None, *, status=200, headers=None, entered=None, release=None):
        self.responses[url].append(_Response(body, status, headers or {}, entered, release))

    def get(self, url, *, params, timeout, allow_redirects, headers=None):
        assert not allow_redirects
        assert urlparse(url).scheme == "https"
        assert timeout.total == 4
        self.calls.append((url, params, headers))
        assert self.responses[url], f"Unexpected request: {url}"
        return self.responses[url].popleft()

    def fallback(self, place=None):
        self.reply(_GEOCODING, {"results": [place or _place()]})
        self.reply(_OPEN, status=503)


@pytest.fixture
def http(monkeypatch):
    client = _HTTP()
    monkeypatch.setattr(city_weather, "async_get_clientsession", lambda _: client)
    return client


@pytest.fixture
def clock(monkeypatch):
    now = [_time("2026-03-28T23:30:00")]
    monkeypatch.setattr(dt_util, "utcnow", lambda: now[0])
    return now


@pytest.mark.parametrize("name", ["  Ростов-на-Дону ", "St. John’s", "पुणे", "São Paulo, Brasil"])
def test_valid_city(name):
    assert valid_city(name)


@pytest.mark.parametrize(
    "name",
    [None, "", "   ", "A" * 101, "47.1, 15.2", "Paris, 75001", "7 Main Street",
     "https://example.com", "www.example.invalid", "example.com", "example.ru", "Paris/France", "Paris,",
     "Paris, France, Europe", "---", "... , City", "New\nYork", "A@B"],
)
async def test_invalid_city_never_contacts_provider(hass, http, name):
    service = CityWeather(hass)
    assert not valid_city(name)
    assert await service.async_weather(name, "current", 0, "en") == {"error": "invalid_arguments"}
    assert http.calls == []


@pytest.mark.parametrize("period,day", [("monthly", 0), ("current", 1), ("daily", 6), ("hourly", True), ("hourly", 7)])
async def test_invalid_window_never_contacts_provider(hass, http, period, day):
    assert await CityWeather(hass).async_weather("Paris", period, day, "en") == {"error": "invalid_arguments"}
    assert not http.calls


@pytest.mark.parametrize(
    "body,status,error",
    [
        ({"results": []}, 200, "city_not_found"),
        ({"generationtime_ms": 1}, 200, "city_not_found"),
        ({"results": [_place(feature_code="PCLI")]}, 200, "city_not_found"),
        ({"results": "invalid"}, 200, "unavailable"),
        ({"results": [None]}, 200, "unavailable"),
        ({"error": True, "reason": "private data"}, 200, "unavailable"),
        (None, 503, "unavailable"),
        (ClientConnectionError(), 200, "unavailable"),
        (TimeoutError(), 200, "unavailable"),
        (ValueError(), 200, "unavailable"),
        ({"results": [_place(latitude=True)]}, 200, "unavailable"),
        ({"results": [_place(latitude=91)]}, 200, "unavailable"),
        ({"results": [_place(longitude=float("nan"))]}, 200, "unavailable"),
        ({"results": [_place(longitude="2.35")]}, 200, "unavailable"),
        ({"results": [_place(timezone="Invalid/Nowhere")]}, 200, "unavailable"),
        ({"results": [_place(timezone="localtime")]}, 200, "unavailable"),
    ],
)
async def test_geocoding_failures_do_not_call_forecast(hass, http, body, status, error):
    http.reply(_GEOCODING, body, status=status)
    assert await CityWeather(hass).async_weather("Paris", "hourly", 0, "en") == {"error": error}
    assert [url for url, *_ in http.calls] == [_GEOCODING]


@pytest.mark.parametrize("exact", [True, False])
async def test_ambiguity_labels_are_limited_and_distinct(hass, http, exact):
    name = "Paris" if exact else "Parisol"
    records = [
        _place(id=1, name=name),
        _place(id=1, name=name),
        _place(id=2, name=name, admin1="Texas", country="United States"),
        _place(id=3, name=name, admin1="Ontario", country="Canada"),
        _place(id=4, name=name, admin1="Kentucky", country="United States"),
        _place(id=5, name="Paris Hill", admin1="Maine", country="United States"),
    ]
    http.reply(_GEOCODING, {"results": records})
    assert await CityWeather(hass).async_weather("Paris", "hourly", 0, "en") == {
        "error": "ambiguous_city",
        "candidates": [f"{name}, Île-de-France, France", f"{name}, Texas, United States", f"{name}, Ontario, Canada"],
    }
    assert [url for url, *_ in http.calls] == [_GEOCODING]


async def test_current_city_prefers_normalized_exact_match_and_only_allowed_fields(hass, http, clock):
    http.reply(_GEOCODING, {"results": [_place(name="Санкт-Петербург Южный"), _place(name="Санкт-Петербург")]})
    http.reply(_OPEN, {"current": {
        "time": _epoch("2026-03-28T23:30:00"), "temperature_2m": 7, "apparent_temperature": 5,
        "relative_humidity_2m": 0, "surface_pressure": 1014, "weather_code": 0,
        "wind_speed_10m": 2.5, "wind_direction_10m": 175, "precipitation": 0,
        "private": "ignored",
    }})
    assert await CityWeather(hass).async_weather("  санкт‑петербург, France  ", "current", 0, "ru") == {
        "source": "open_meteo", "timezone": "Europe/Paris", "local_now": "2026-03-29T00:30:00+01:00",
        "location": {"name": "Санкт-Петербург", "region": "Île-de-France", "country": "France"},
        "units": {"temperature": "°C", "wind_speed": "m/s", "pressure": "hPa", "precipitation": "mm",
                  "humidity": "%", "precipitation_probability": "%", "wind_bearing": "°"},
        "rows": [{"time": "2026-03-29T00:30:00+01:00", "temperature": 7, "apparent_temperature": 5,
                  "humidity": 0, "pressure": 1014, "condition": "clear sky", "wind_speed": 2.5,
                  "wind_bearing": 175, "precipitation": 0}],
    }
    assert http.calls == [
        (_GEOCODING, {"name": "санкт‑петербург, France", "language": "ru", "count": 10, "format": "json"}, None),
        (_OPEN, {"latitude": 48.856612, "longitude": -2.352298, "timezone": "Europe/Paris",
                 "forecast_days": 7, "wind_speed_unit": "ms", "timeformat": "unixtime",
                 "current": "temperature_2m,apparent_temperature,weather_code,relative_humidity_2m,surface_pressure,"
                            "wind_speed_10m,wind_direction_10m,precipitation"}, None),
    ]


async def test_full_city_name_without_accents_beats_prefix_matches(hass, http, clock):
    http.reply(_GEOCODING, {"results": [_place(name="São Paulo do Monte"), _place(name="São Paulo")]})
    http.reply(_OPEN, {"current": {"time": int(clock[0].timestamp()), "temperature_2m": 14}})
    result = await CityWeather(hass).async_weather("Sao Paulo", "current", 0, "en")
    assert result["location"]["name"] == "São Paulo"
    assert result["rows"][0]["temperature"] == 14


async def test_daily_iso_dates_stay_on_calendar_days(hass, http, clock):
    http.reply(_GEOCODING, {"results": [_place()]})
    http.reply(_OPEN, {"daily": {
        "time": ["2026-03-28", "2026-03-29", "invalid", "2026-04-04", "2026-04-05"],
        "temperature_2m_max": [17, 15, 20, 10, 30],
        "temperature_2m_min": [8, 2, 10, 0, 10],
        "precipitation_sum": [None, 0.9], "precipitation_probability_max": [7, 45],
        "weather_code": [0, 95, 0, 48, 0], "wind_speed_10m_max": [3, 5],
    }})
    result = await CityWeather(hass).async_weather("Paris", "daily", 0, "en")
    assert result["rows"] == [
        {"time": "2026-03-29", "temperature": 15, "templow": 2, "condition": "thunderstorm",
         "precipitation": 0.9, "precipitation_probability": 45, "wind_speed": 5},
        {"time": "2026-04-04", "temperature": 10, "templow": 0, "condition": "freezing fog"},
    ]
    _, params, _ = http.calls[-1]
    assert params["timeformat"] == "iso8601"
    assert params.keys() & {"daily", "hourly", "current"} == {"daily"}
    assert params["daily"] == (
        "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
        "precipitation_probability_max,wind_speed_10m_max"
    )


@pytest.mark.parametrize(
    "utc_start,length,repeat",
    [("2026-03-28T23:00:00", 23, False), ("2026-10-24T22:00:00", 25, True)],
)
async def test_hourly_keeps_actual_dst_hours_and_unshifted_sparse_columns(hass, http, clock, utc_start, length, repeat):
    start = _time(utc_start)
    clock[0] = start - timedelta(hours=5)
    http.reply(_GEOCODING, {"results": [_place()]})
    http.reply(_OPEN, {"hourly": {
        "time": [int((start + timedelta(hours=i)).timestamp()) for i in range(-1, length + 1)],
        "temperature_2m": [i for i in range(-1, length + 1)],
        "precipitation_probability": [100, 0, None, 65],
        "precipitation": [0, "NaN", 0],
        "wind_speed_10m": [0, False, 4],
        "weather_code": [0, 3, 56, 80],
    }})
    result = await CityWeather(hass).async_weather("Paris", "hourly", 1, "en")
    rows = result["rows"]
    assert [row["temperature"] for row in rows] == list(range(length))
    assert rows[0]["time"][11:16] == "00:00"
    assert rows[-1]["time"][11:16] == "23:00"
    assert [row["time"][11:] for row in rows if row["time"][11:16] == "02:00"] == (
        ["02:00:00+02:00", "02:00:00+01:00"] if repeat else []
    )
    assert rows[0]["precipitation_probability"] == 0
    assert "precipitation" not in rows[0] and "wind_speed" not in rows[0]
    assert "precipitation_probability" not in rows[1] and rows[1]["precipitation"] == 0
    assert rows[2]["precipitation_probability"] == 65
    assert rows[1]["condition"] == "light freezing drizzle"
    _, params, _ = http.calls[-1]
    assert params.keys() & {"daily", "hourly", "current"} == {"hourly"}
    assert params["hourly"].endswith(",precipitation_probability")


async def test_missing_open_meteo_day_does_not_trigger_met(hass, http, clock):
    http.reply(_GEOCODING, {"results": [_place()]})
    http.reply(_OPEN, {"hourly": {"time": [_epoch("2026-03-29T01:00:00")], "temperature_2m": [5]}})
    assert await CityWeather(hass).async_weather("Paris", "hourly", 1, "en") == {"error": "no_forecast"}
    assert len(http.calls) == 2


@pytest.mark.parametrize("body,status", [
    (None, 429), (None, 502), (TimeoutError(), 200), (ClientConnectionError(), 200),
    (ValueError(), 200), ({"hourly": {"time": []}}, 200),
    ({"hourly": {"time": ["broken"], "temperature_2m": [5]}}, 200),
])
async def test_open_meteo_forecast_failure_uses_one_met_request(hass, http, clock, body, status):
    http.reply(_GEOCODING, {"results": [_place()]})
    http.reply(_OPEN, body, status=status)
    http.reply(_MET, _series(
        _point(_time("2026-03-28T22:00:00"), 2, hourly=1),
        _point(_time("2026-03-28T23:00:00"), 3, hourly=0, six_hourly=5),
        _point(_time("2026-03-29T05:00:00"), 4, six_hourly=6),
    ))
    result = await CityWeather(hass).async_weather("Paris", "hourly", 0, "en")
    assert result["source"] == "met_no"
    assert result["rows"] == [
        {"time": "2026-03-29T00:00:00+01:00", "temperature": 3, "wind_speed": 3, "wind_bearing": 170,
         "humidity": 73, "pressure": 1015, "interval_hours": 1, "condition": "clearsky_day", "precipitation": 0},
        {"time": "2026-03-29T07:00:00+02:00", "temperature": 4, "wind_speed": 3, "wind_bearing": 170,
         "humidity": 73, "pressure": 1015, "interval_hours": 6, "condition": "rain", "precipitation": 6},
    ]
    assert http.calls[-1] == (
        _MET, {"lat": "48.8566", "lon": "-2.3522"},
        {"User-Agent": "Pulsar https://github.com/Morvex885/pulsar"},
    )
    assert len(http.calls) == 3


async def test_malformed_forecast_parameters_do_not_fall_back(hass, http):
    http.reply(_GEOCODING, {"results": [_place()]})
    http.reply(_OPEN, status=400)
    assert await CityWeather(hass).async_weather("Paris", "daily", 0, "en") == {"error": "unavailable"}
    assert [url for url, *_ in http.calls] == [_GEOCODING, _OPEN]


@pytest.mark.parametrize("endpoint", [_GEOCODING, _OPEN])
@pytest.mark.parametrize("retry_after,seconds", [("120", 120), ("date", 180), (None, 600)])
async def test_open_meteo_429_pauses_only_the_limited_endpoint(hass, http, clock, endpoint, retry_after, seconds):
    service = CityWeather(hass)
    if retry_after == "date":
        retry_after = format_datetime(clock[0] + timedelta(seconds=seconds), usegmt=True)
    if endpoint == _OPEN:
        http.reply(_GEOCODING, {"results": [_place()]})
        http.reply(_MET, _series(_point(clock[0], 11)))
    http.reply(endpoint, status=429, headers={"Retry-After": retry_after} if retry_after else {})
    first = await service.async_weather("Paris", "current", 0, "en")
    if endpoint == _OPEN:
        assert first["source"] == "met_no"
        assert first["rows"][0]["temperature"] == 11
    else:
        assert first == {"error": "unavailable"}

    clock[0] += timedelta(seconds=seconds - 1)
    if endpoint == _OPEN:
        http.reply(_GEOCODING, {"results": [_place()]})
        assert (await service.async_weather("Paris", "current", 0, "en"))["source"] == "met_no"
        assert [url for url, *_ in http.calls] == [_GEOCODING, _OPEN, _MET, _GEOCODING]
    else:
        assert await service.async_weather("Paris", "current", 0, "en") == {"error": "unavailable"}
        assert [url for url, *_ in http.calls] == [_GEOCODING]

    clock[0] += timedelta(seconds=1)
    http.reply(_GEOCODING, {"results": [_place()]})
    http.reply(_OPEN, {"current": {"time": int(clock[0].timestamp()), "temperature_2m": 14}})
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == 14


@pytest.mark.parametrize("endpoint", [_GEOCODING, _OPEN])
async def test_open_meteo_rejects_excess_in_flight_requests(hass, http, clock, endpoint):
    service = CityWeather(hass)
    release = asyncio.Event()
    place = {"results": [_place()]}
    forecast = {"current": {"time": int(clock[0].timestamp()), "temperature_2m": 14}}
    pending = []
    try:
        for _ in range(2):
            entered = asyncio.Event()
            blocked = {"entered": entered, "release": release}
            http.reply(_GEOCODING, place, **(blocked if endpoint == _GEOCODING else {}))
            http.reply(_OPEN, forecast, **(blocked if endpoint == _OPEN else {}))
            pending.append(asyncio.create_task(service.async_weather("Paris", "current", 0, "en")))
            await asyncio.wait_for(entered.wait(), timeout=2)

        before = len(http.calls)
        if endpoint == _OPEN:
            http.reply(_GEOCODING, place)
            http.reply(_MET, _series(_point(clock[0], 11)))
            result = await service.async_weather("Paris", "current", 0, "en")
            assert result["source"] == "met_no"
            assert result["rows"][0]["temperature"] == 11
            assert [url for url, *_ in http.calls[before:]] == [_GEOCODING, _MET]
        else:
            assert await service.async_weather("Paris", "current", 0, "en") == {"error": "unavailable"}
            assert not http.calls[before:]
    finally:
        release.set()
        completed = await asyncio.gather(*pending)
    assert [result["source"] for result in completed] == ["open_meteo", "open_meteo"]


async def test_open_meteo_rate_limit_expires_after_one_minute(hass, http, monkeypatch):
    tick = [0]
    monkeypatch.setattr(city_weather, "monotonic", lambda: tick[0])
    monkeypatch.setattr(city_weather, "_OPEN_METEO_REQUESTS_PER_MINUTE", 2)
    service = CityWeather(hass)
    for _ in range(2):
        http.reply(_GEOCODING, {"results": []})
        assert await service.async_weather("Paris", "current", 0, "en") == {"error": "city_not_found"}

    tick[0] = 59
    assert await service.async_weather("Paris", "current", 0, "en") == {"error": "unavailable"}
    assert [url for url, *_ in http.calls] == [_GEOCODING, _GEOCODING]
    tick[0] = 60
    http.reply(_GEOCODING, {"results": []})
    assert await service.async_weather("Paris", "current", 0, "en") == {"error": "city_not_found"}


async def test_met_current_uses_nearest_real_point_and_missing_day_has_no_forecast(hass, http, clock):
    service = CityWeather(hass)
    http.fallback()
    http.reply(_MET, _series(
        _point(_time("2026-03-28T22:00:00"), 1),
        _point(_time("2026-03-29T00:00:00"), 2, hourly=0),
        _point(_time("2026-03-29T03:00:00"), 3),
    ))
    result = await service.async_weather("Paris", "current", 0, "en")
    assert result["local_now"] == "2026-03-29T00:30:00+01:00"
    assert result["rows"][0]["time"] == "2026-03-29T01:00:00+01:00"
    assert result["rows"][0]["temperature"] == 2
    http.fallback()
    assert await service.async_weather("Paris", "hourly", 1, "en") == {"error": "no_forecast"}


@pytest.mark.parametrize("utc_start,length", [("2026-03-28T23:00:00", 23), ("2026-10-24T22:00:00", 25)])
async def test_met_daily_exact_nonoverlapping_cover_on_dst(hass, http, clock, utc_start, length):
    start = _time(utc_start)
    clock[0] = start + timedelta(minutes=30)
    first_six = length - 18
    hours = (*range(first_six), first_six, first_six + 6, first_six + 12)
    points = [
        _point(start + timedelta(hours=i), i, hourly=1 if i <= first_six else None,
               six_hourly=50 if i < first_six else 6)
        for i in hours
    ]
    # Следующий день начинается с последней неполной серии, а не с остатка предыдущих суток.
    points.append(_point(start + timedelta(hours=length), -2, six_hourly=9))
    http.fallback()
    http.reply(_MET, _series(*points))
    rows = (await CityWeather(hass).async_weather("Paris", "daily", 0, "en"))["rows"]
    assert rows[0] == {"time": "2026-03-29" if length == 23 else "2026-10-25", "temperature": hours[-1],
                       "templow": 0, "wind_speed": 3, "representative_condition": "rain", "precipitation": length}
    assert rows[1]["partial"] is True
    assert rows[1]["temperature"] == -2
    assert "precipitation" not in rows[1]


@pytest.mark.parametrize("provider", ["open_meteo", "met_no"])
async def test_daily_city_conversion_preserves_provider_data(hass, http, clock, monkeypatch, provider):
    monkeypatch.setattr(hass.config, "units", US_CUSTOMARY_SYSTEM)
    targets = display_units(hass, {}, {})
    service = CityWeather(hass)
    start = _time("2026-03-29T22:00:00")  # March 30 at midnight in Paris, a 24-hour day.
    clock[0] = start + timedelta(minutes=30)
    if provider == "open_meteo":
        for _ in range(2):
            http.reply(_GEOCODING, {"results": [_place()]})
            http.reply(_OPEN, {"daily": {
                "time": ["2026-03-30"],
                "temperature_2m_max": [0],
                "temperature_2m_min": [-5],
                "precipitation_sum": [25.4],
                "wind_speed_10m_max": [10],
            }})
    else:
        http.fallback()
        http.fallback()
        points = [
            _point(start + timedelta(hours=hour), -5 if hour == 0 else 0, six_hourly=6.35)
            for hour in range(0, 24, 6)
        ]
        points[0]["data"]["instant"]["details"]["wind_speed"] = 10
        http.reply(_MET, _series(*points))

    first = await service.async_weather("Paris", "daily", 0, "en")
    converted = convert_weather(first, targets)
    second = await service.async_weather("Paris", "daily", 0, "en")
    repeated = convert_weather(second, targets)

    assert first["source"] == converted["source"] == provider
    assert repeated == converted
    assert first == second
    assert {key: first["units"][key] for key in targets} == {
        "temperature": "°C", "wind_speed": "m/s", "precipitation": "mm", "pressure": "hPa",
    }
    assert {key: converted["units"][key] for key in ("temperature", "wind_speed", "precipitation")} == {
        "temperature": "°F", "wind_speed": "mph", "precipitation": "in",
    }
    assert converted["rows"][0]["time"] == "2026-03-30"
    assert converted["rows"][0]["temperature"] == 32
    assert converted["rows"][0]["templow"] == 23
    assert converted["rows"][0]["precipitation"] == pytest.approx(1)
    assert converted["rows"][0]["wind_speed"] == pytest.approx(22.369, abs=0.001)
    assert [url for url, *_ in http.calls].count(_MET) == (1 if provider == "met_no" else 0)


@pytest.mark.parametrize("status,body", [
    (501, None), (304, None), (200, []), (200, _series()), (200, _series({"time": "broken"})),
    (200, ValueError()), (200, TimeoutError()), (200, ClientConnectionError()),
])
async def test_both_forecasts_unavailable_without_retry(hass, http, status, body):
    http.fallback()
    http.reply(_MET, body, status=status)
    assert await CityWeather(hass).async_weather("Paris", "current", 0, "en") == {"error": "unavailable"}
    assert [url for url, *_ in http.calls] == [_GEOCODING, _OPEN, _MET]


async def test_met_coalesces_in_flight_requests_and_revalidates_expired_body(hass, http, clock):
    service = CityWeather(hass)
    entered, release = asyncio.Event(), asyncio.Event()
    modified = format_datetime(clock[0] - timedelta(hours=1), usegmt=True)
    expires = clock[0] + timedelta(minutes=32)
    http.fallback()
    http.fallback(_place(latitude=48.856699, longitude=-2.35225))
    http.reply(
        _MET, _series(_point(clock[0], 11, hourly=0)), entered=entered, release=release,
        headers={"Expires": format_datetime(expires, usegmt=True), "Last-Modified": modified},
    )
    first = asyncio.create_task(service.async_weather("Paris", "current", 0, "en"))
    second_entered = asyncio.Event()

    async def second_query():
        await entered.wait()
        second_entered.set()
        return await service.async_weather("Paris", "current", 0, "en")

    second = asyncio.create_task(second_query())
    await second_entered.wait()
    release.set()
    initial, concurrent = await asyncio.gather(first, second)
    assert concurrent == initial
    assert initial["rows"][0]["temperature"] == 11
    assert sum(url == _MET for url, *_ in http.calls) == 1
    clock[0] = expires - timedelta(seconds=1)
    http.fallback()
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"] == initial["rows"]
    clock[0] = expires
    http.fallback()
    http.reply(_MET, status=304)
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"] == initial["rows"]
    assert http.calls[-1][2]["If-Modified-Since"] == modified
    clock[0] += timedelta(minutes=9, seconds=59)
    http.fallback()
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"] == initial["rows"]
    clock[0] += timedelta(seconds=1)
    http.fallback()
    http.reply(_MET, _series(_point(clock[0], 12)))
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == 12
    assert http.calls[-1][2]["If-Modified-Since"] == modified


@pytest.mark.parametrize("retry_after,seconds", [("120", 120), ("date", 180), (None, 600)])
async def test_met_429_pauses_requests_even_for_other_coordinates(hass, http, clock, retry_after, seconds):
    service = CityWeather(hass)
    if retry_after == "date":
        retry_after = format_datetime(clock[0] + timedelta(seconds=seconds), usegmt=True)
    http.fallback()
    http.reply(_MET, status=429, headers={"Retry-After": retry_after} if retry_after else {})
    assert await service.async_weather("Paris", "current", 0, "en") == {"error": "unavailable"}
    clock[0] += timedelta(seconds=seconds - 1)
    http.fallback(_place(latitude=48.7))
    assert await service.async_weather("Paris", "current", 0, "en") == {"error": "unavailable"}
    assert sum(url == _MET for url, *_ in http.calls) == 1
    clock[0] += timedelta(seconds=1)
    http.fallback(_place(latitude=48.7))
    http.reply(_MET, _series(_point(clock[0], 9)))
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == 9


async def test_met_request_cap_does_not_block_cached_data(hass, http, clock, monkeypatch):
    tick = [1]
    monkeypatch.setattr(city_weather, "monotonic", lambda: tick[0])
    service = CityWeather(hass)
    for i in range(19):
        http.fallback(_place(longitude=i))
        http.reply(_MET, _series(_point(clock[0], i)))
        assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == i
    http.fallback(_place(longitude=19))
    assert await service.async_weather("Paris", "current", 0, "en") == {"error": "unavailable"}
    http.fallback(_place(longitude=1))
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == 1
    tick[0] += 1
    http.fallback(_place(longitude=19))
    http.reply(_MET, _series(_point(clock[0], 19)))
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == 19


async def test_met_cache_limit_evicts_expired_not_fresh(hass, http, clock, monkeypatch):
    tick = [0]
    monkeypatch.setattr(city_weather, "monotonic", lambda: tick[0])
    service = CityWeather(hass)
    for i in range(32):
        tick[0] = i
        http.fallback(_place(longitude=i))
        headers = {"Expires": format_datetime(clock[0] + timedelta(hours=1), usegmt=True)} if i else {}
        http.reply(_MET, _series(_point(clock[0], i)), headers=headers)
        assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == i
    http.fallback(_place(longitude=32))
    assert await service.async_weather("Paris", "current", 0, "en") == {"error": "unavailable"}
    clock[0] += timedelta(minutes=10)
    http.fallback(_place(longitude=32))
    http.reply(_MET, _series(_point(clock[0], 32)))
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == 32
    http.fallback(_place(longitude=1))
    assert (await service.async_weather("Paris", "current", 0, "en"))["rows"][0]["temperature"] == 1
    assert sum(url == _MET for url, *_ in http.calls) == 33
