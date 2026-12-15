"""Погодные сценарии по местному календарю HA и физическим величинам."""

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from math import isfinite

from homeassistant.util import dt as dt_util

from .speech.models import WeatherQuery, WeatherReport
from .weather_units import convert_value

_PARTS = {"morning": (6, 11), "afternoon": (12, 17), "evening": (18, 23), "night": (0, 5)}
_RAIN = {"rainy", "pouring", "lightning-rainy", "snowy-rainy", "hail"}
_SNOW = {"snowy", "snowy-rainy"}
_STORM = {"lightning", "lightning-rainy"}
_WET = _RAIN | _SNOW
_PRECIP = {"rain": _RAIN, "snow": _SNOW, "storm": _STORM, "any": _WET | _STORM}
_PHYSICAL = {"temperature": "°C", "wind_speed": "m/s", "pressure": "mmHg", "precipitation": "mm"}
_COMPASS = dict(zip("N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split(), range(16), strict=True))


def forecast_time(stamp: object, daily: bool) -> datetime | date | None:
    if not isinstance(stamp, str):
        return None
    if len(stamp) <= 10:
        try:
            day = date.fromisoformat(stamp)
        except ValueError:
            pass
        else:
            return day if daily else None
    try:
        parsed = dt_util.parse_datetime(stamp)
        if parsed is None:
            return None
        local = dt_util.as_local(parsed)
    except (ValueError, OverflowError):
        return None
    return local.date() if daily else local


def _window(query: WeatherQuery, now: datetime) -> tuple[date | None, date | None, int, int]:
    """Для ночи календарная дата часов и дата в вопросе могут различаться."""
    today = now.date()
    if query.part is None:
        day = today + timedelta(days=query.offset) if query.offset else None
        return day, day, 0, 23
    first, last = _PARTS[query.part]
    offset = query.offset or 0
    if query.part == "night":
        label = today + timedelta(days=offset)
        day = today if not query.tonight and query.offset is None and now.hour < 6 else label + timedelta(days=1)
    else:
        if query.offset is None and now.hour > last:
            offset = 1
        day = label = today + timedelta(days=offset)
    return day, label, first, last


def _direction(value: object) -> int | None:
    if isinstance(value, str):
        if (index := _COMPASS.get(value.upper().strip())) is not None:
            return round(index / 2) % 8
        try:
            value = float(value)
        except ValueError:
            return None
    if type(value) is int or (type(value) is float and isfinite(value)):
        return round((value % 360) / 45) % 8
    return None


def _clothing(celsius: float) -> str:
    for threshold, category in ((-15, "very_cold"), (-5, "cold"), (5, "chilly"), (12, "cool"), (20, "warm")):
        if celsius <= threshold:
            return category
    return "hot"


def _middle(rows: list[tuple[datetime, dict]], first: int, last: int) -> dict:
    midpoint = (first + last) // 2
    return next((point for time, point in reversed(rows) if time.hour <= midpoint), rows[0][1])


def build_report(
    group: str,
    query: WeatherQuery,
    now: datetime,
    state: str,
    attributes: Mapping,
    daily: list[dict],
    hourly: list[dict],
    targets: Mapping[str, str],
) -> WeatherReport:
    """Пороги не зависят от единиц озвучки. В attributes уже учтены умолчания HA."""
    today = now.date()
    day, label, first, last = _window(query, now)
    now_stamp = now.timestamp()
    conditions = _PRECIP[query.precipitation]
    amount_matters = query.precipitation in ("any", "rain")

    def report(variant: str, **values) -> WeatherReport:
        return WeatherReport(group, {"variant": variant, "query": query, "now": now, **values})

    def physical(row: Mapping, key: str, field: str | None = None) -> float | None:
        return convert_value(row.get(field or key), attributes.get(f"{key}_unit"), _PHYSICAL[key], key)

    def display(value: float | None, key: str) -> float | None:
        return convert_value(value, _PHYSICAL[key], targets[key], key)

    def matches(row: Mapping, states: set[str], threshold: float, use_amount: bool = True) -> bool:
        return row.get("condition") in states or (use_amount and (physical(row, "precipitation") or 0) >= threshold)

    def wet_name(row: Mapping) -> str:
        condition = row.get("condition")
        if condition in _PRECIP["any"]:
            return condition
        temperature = physical(row, "temperature")
        if temperature is None:
            return "precipitation"
        return "rainy" if temperature > 0 else "snowy"

    unavailable = WeatherReport("unavailable", {})
    if group == "humidity":
        humidity = attributes.get("humidity")
        if type(humidity) is not int and (type(humidity) is not float or not isfinite(humidity)):
            return unavailable
        return report("current", humidity=humidity)
    if group == "pressure":
        pressure = physical(attributes, "pressure")
        if pressure is None or (shown := display(pressure, "pressure")) is None:
            return unavailable
        rounded = round(pressure)
        level = "low" if rounded < 740 else "high" if rounded > 770 else None
        return report("current", pressure=shown, level=level, units={"pressure": targets["pressure"]})

    def wind_report(variant: str, speed: float | None, bearing: object, gusts: bool) -> WeatherReport:
        if speed is None or (shown := display(speed, "wind_speed")) is None:
            return unavailable
        rounded = round(speed)
        strength = (
            "calm" if rounded <= 0 else "light" if rounded <= 3 else "moderate"
            if rounded <= 7 else "strong" if rounded <= 13 else "very_strong"
        )
        return report(
            variant, day=day, label=label, speed=shown, strength=strength,
            direction=_direction(bearing), gusts=gusts, units={"wind_speed": targets["wind_speed"]},
        )

    if group == "wind" and day is None:
        return wind_report("current", physical(attributes, "wind_speed"), attributes.get("wind_bearing"), False)

    hours = sorted(
        ((time, point) for point in hourly if (time := forecast_time(point.get("datetime"), False)) is not None),
        key=lambda item: item[0].timestamp(),
    )

    def first_future(states: set[str], use_amount: bool, *, wet: bool, limit: float | None = None):
        for time, point in hours:
            distance = time.timestamp() - now_stamp
            if limit is not None and distance > limit:
                break
            if distance > 0 and matches(point, states, 0.3, use_amount) == wet:
                return time, point
        return None

    if group == "start":
        if state in conditions:
            return report("already", condition=state)
        if event := first_future(conditions, amount_matters, wet=True):
            return report("starts", time=event[0], condition=wet_name(event[1]))
        return report("no_point")
    if group == "end":
        if state not in conditions:
            return report("not_now")
        if event := first_future(conditions, amount_matters, wet=False):
            return report("ends", time=event[0], condition=state)
        return report("no_point", condition=state)

    window = {"day": day, "label": label}
    if day is None:
        rows = [(time, point) for time, point in hours if -3600 < time.timestamp() - now_stamp <= 12 * 3600]
    else:
        rows = [(time, point) for time, point in hours if time.date() == day and first <= time.hour <= last]

    if group == "wind":
        if not rows:
            return report("no_period")
        speed = max((value for _, point in rows if (value := physical(point, "wind_speed")) is not None), default=None)
        if speed is None:
            return unavailable
        gusts = speed >= 10 or any(
            (physical(point, "wind_speed", "wind_gust_speed") or 0) >= 10 for _, point in rows
        )
        return wind_report("part", speed, _middle(rows, first, last).get("wind_bearing"), gusts)

    wet = next(((time, point) for time, point in rows if matches(point, conditions, 0.3, amount_matters)), None)
    days = {}
    if day is not None or query.span:
        for point in daily:
            if (point_day := forecast_time(point.get("datetime"), True)) is not None:
                days.setdefault(point_day, point)

    if group in ("precip", "umbrella"):
        if day is None and state in conditions:
            return report("current", condition=state)
        if rows:
            return report("window", **window, event=(wet[0], wet_name(wet[1])) if wet else None)
        if (point := days.get(day)) is None:
            return report("no_day")
        condition = point.get("condition")
        if not matches(point, conditions, 0.5, amount_matters):
            condition = None
        elif condition not in _PRECIP["any"]:
            condition = "possible"
        return report("day", day=day, condition=condition)

    units = {"temperature": targets["temperature"]}

    def day_summary(day: date, point: Mapping) -> dict:
        high = physical(point, "temperature")
        condition = point.get("condition")
        precipitation = physical(point, "precipitation")
        return {
            "day": day, "high": display(high, "temperature"),
            "low": display(physical(point, "temperature", "templow"), "temperature"),
            "condition": condition,
            "wet": None if condition in _WET or precipitation is None else precipitation >= 0.5,
            "clothing": _clothing(high) if group == "warm" and high is not None else None,
        }

    if query.span == "week":
        week = [(day, point) for day, point in days.items() if 0 <= (day - today).days < 7]
        if not week:
            return report("no_week")
        temps = [(day, value) for day, point in week if (value := physical(point, "temperature")) is not None]
        if not temps:
            return unavailable
        hot_day, hottest = max(temps, key=lambda pair: pair[1])
        cold_day, coolest = min(temps, key=lambda pair: pair[1])
        high, low = display(hottest, "temperature"), display(coolest, "temperature")
        if high is None or low is None:
            return unavailable
        return report(
            "week", hottest=(hot_day, high), coolest=(cold_day, low),
            wet_days=[day for day, point in week if matches(point, _WET, 1)], units=units,
        )
    if query.span == "weekend":
        if today.weekday() == 6:
            weekend = [today]
        else:
            saturday = today + timedelta(days=(5 - today.weekday()) % 7)
            weekend = [saturday, saturday + timedelta(days=1)]
        summaries = [day_summary(d, days[d]) if d in days else {"day": d} for d in weekend]
        if any("high" in summary and summary["high"] is None for summary in summaries):
            return unavailable
        return report("weekend", summaries=summaries, units=units)
    if query.part and rows:
        temperatures = [value for _, point in rows if (value := physical(point, "temperature")) is not None]
        if not temperatures:
            return unavailable
        average = sum(temperatures) / len(temperatures)
        if (shown := display(average, "temperature")) is None:
            return unavailable
        condition = wet[1].get("condition") if wet else None
        if condition not in _PRECIP["any"]:
            condition = _middle(rows, first, last).get("condition")
        return report(
            "part", **window, temperature=shown, condition=condition,
            wet=wet is not None and condition not in _PRECIP["any"],
            clothing=_clothing(average) if group == "warm" else None, units=units,
        )
    if day is not None:
        if (point := days.get(day)) is None:
            return report("day", summary={"day": day}, units=units)
        summary = day_summary(day, point)
        if summary["high"] is None:
            return unavailable
        return report("day", summary=summary, units=units)

    temperature = physical(attributes, "temperature")
    if temperature is None or (shown := display(temperature, "temperature")) is None:
        return unavailable
    feels = physical(attributes, "temperature", "apparent_temperature")
    if feels is None:
        speed = physical(attributes, "wind_speed")
        if temperature <= 10 and speed is not None and speed > 4.8 / 3.6:
            factor = convert_value(speed, "m/s", "km/h", "wind_speed") ** 0.16
            feels = 13.12 + 0.6215 * temperature - 11.37 * factor + 0.3965 * temperature * factor
        else:
            feels = temperature
    current = {"temperature": shown, "feels": display(feels, "temperature") if abs(feels - temperature) >= 2 else None, "units": units}
    if group == "temp":
        return report("current", **current)
    if group == "warm":
        return report("current", **current, clothing=_clothing(feels), take_umbrella=wet is not None)

    part = "afternoon" if now.hour < 12 else "evening" if now.hour < 18 else "night"
    next_day = today + timedelta(days=1) if part == "night" else today
    lo, hi = _PARTS[part]
    upcoming = [
        value for time, point in hours if time.date() == next_day and lo <= time.hour <= hi
        if (value := physical(point, "temperature")) is not None
    ]
    outlook = None
    if upcoming:
        chosen = max(upcoming) if part == "afternoon" else min(upcoming) if part == "night" else sum(upcoming) / len(upcoming)
        if (shown := display(chosen, "temperature")) is not None:
            outlook = (part, shown)
    if state in _WET:
        end = first_future(_WET, True, wet=False, limit=12 * 3600)
        precipitation = ("ends", end[0], None) if end else ("continues", None, None)
    elif wet:
        precipitation = ("starts", wet[0], wet_name(wet[1]))
    else:
        precipitation = ("none", None, None)
    return report("current", **current, condition=state, outlook=outlook, precipitation=precipitation)
