"""Английские фразы, разбор и озвучивание погоды."""

import re
from datetime import date, datetime, timedelta

from ..models import WeatherQuery, WeatherReport

_WHEN = (
    "[now|today|tomorrow|[the] day after tomorrow|[on] "
    "(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)] "
    "[[this|in the|at] (morning|afternoon|evening|night)|tonight]"
)
_WEATHER_WHEN = f"({_WHEN}|[this|the] (weekend|week))"
_PRECIP = "(rain|snow|thunderstorm[s]|precipitation)"
PHRASES = {
    "weather": [
        f"(what's|what is) the weather [like] [outside] [for] {_WEATHER_WHEN}",
        f"[what's the|what is the] weather forecast [for] {_WEATHER_WHEN}",
    ],
    "temp": [f"(what's|what is) the temperature [outside] {_WHEN}"],
    "warm": [f"what should I wear [outside] {_WHEN}"],
    "precip": [f"will it (rain|snow) {_WHEN}", f"will there be [a] {_PRECIP} {_WHEN}"],
    "umbrella": [f"do I need an umbrella {_WHEN}"],
    "start": [f"when will [the] {_PRECIP} start"],
    "end": [f"when will [the] {_PRECIP} stop"],
    "wind": [
        f"how windy (is it|will it be) [outside] {_WHEN}",
        f"(what's|what is) the wind speed [outside] {_WHEN}",
    ],
    "pressure": ["(what's|what is) the [air|atmospheric] pressure [outside] [now]"],
    "humidity": ["(what's|what is) the humidity [outside] [now]"],
}
UNAVAILABLE = "Weather is unavailable right now: the forecast service is not responding."
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_PARTS = ("morning", "afternoon", "evening", "night")
_CONDITIONS = {
    "clear-night": "clear", "sunny": "sunny", "partlycloudy": "partly cloudy",
    "cloudy": "cloudy", "fog": "fog", "rainy": "rain", "pouring": "heavy rain",
    "lightning": "a thunderstorm", "lightning-rainy": "a thunderstorm with rain",
    "snowy": "snow", "snowy-rainy": "sleet", "hail": "hail", "windy": "windy",
    "windy-variant": "windy and cloudy", "exceptional": "hazardous weather",
    "precipitation": "precipitation", "possible": "possible precipitation",
}
_CLOTHING = {
    "very_cold": "It is very cold. Dress as warmly as you can.",
    "cold": "It is cold. Wear a winter coat, a hat, and gloves.",
    "chilly": "It is chilly. Wear a warm jacket.",
    "cool": "It is cool. A light jacket should be enough.",
    "warm": "It is warm. A sweater or a windbreaker should be enough.",
    "hot": "It is hot. Dress lightly.",
}
_PRECIPITATION = {"rain": "rain", "snow": "snow", "storm": "thunderstorms", "any": "precipitation"}
_DIRECTIONS = ("northerly", "northeasterly", "easterly", "southeasterly", "southerly", "southwesterly", "westerly", "northwesterly")
_STRENGTH = {"light": "light", "moderate": "moderate", "strong": "strong", "very_strong": "very strong"}
_SPEED_UNITS = {
    "m/s": ("meter per second", "meters per second"), "km/h": ("kilometer per hour", "kilometers per hour"),
    "mph": ("mile per hour", "miles per hour"), "kn": ("knot", "knots"),
    "ft/s": ("foot per second", "feet per second"), "Beaufort": ("point on the Beaufort scale", "points on the Beaufort scale"),
}
_PRESSURE_UNITS = {
    "hPa": ("hectopascal", "hectopascals"), "kPa": ("kilopascal", "kilopascals"),
    "mbar": ("millibar", "millibars"), "mmHg": ("millimeter of mercury", "millimeters of mercury"),
    "inHg": ("inch of mercury", "inches of mercury"),
}


def parse(sentence: str, today: date) -> WeatherQuery:
    text = " " + re.sub(r"[^a-z]+", " ", sentence.lower()).strip() + " "
    words = set(text.split())
    day_after = " day after tomorrow " in text
    tonight = "tonight" in words
    offset = 2 if day_after else 1 if "tomorrow" in words else 0 if words & {"today", "this"} else None
    for index, name in enumerate(_WEEKDAYS):
        if name.lower() in words:
            offset = (index - today.weekday()) % 7
    part = "night" if tonight else next((name for name in reversed(_PARTS) if name in words), None)
    span = "weekend" if "weekend" in words else "week" if "week" in words else None
    precipitation = "snow" if "snow" in words else "storm" if words & {"thunderstorm", "thunderstorms"} else "rain" if "rain" in words else "any"
    current = False
    if "now" in words and offset is None:
        offset = 0
        current = part is None and span is None
    return WeatherQuery(offset, part, span, precipitation, tonight, day_after, current)


def _head(text: str) -> str:
    return text[:1].upper() + text[1:]


def _day(day: date, today: date, query: WeatherQuery, *, on: bool = True) -> str:
    difference = (day - today).days
    if difference == 0:
        return "today"
    if difference == 1:
        return "tomorrow"
    if difference == 2 and query.day_after:
        return "the day after tomorrow"
    return ("on " if on else "") + _WEEKDAYS[day.weekday()]


def _when(time: datetime, now: datetime, query: WeatherQuery) -> str:
    if time.hour in (0, 12) and not time.minute:
        clock = "at midnight" if time.hour == 0 else "at noon"
    else:
        minute = f":{time.minute:02}" if time.minute else ""
        clock = f"at {time.hour % 12 or 12}{minute} {'AM' if time.hour < 12 else 'PM'}"
    if time.date() == now.date():
        return clock
    if time.date() == now.date() + timedelta(days=1) and time.hour < 5 and now.hour >= 18:
        return f"tonight {clock}"
    return f"{_day(time.date(), now.date(), query)} {clock}"


def _label(values: dict) -> str:
    today, query = values["now"].date(), values["query"]
    day, label = values["day"], values["label"]
    if query.part is None:
        return _head(_day(label, today, query))
    if query.part == "night" and label == today and day != today:
        return "Tonight"
    return _head(f"{'this' if label == today else _day(label, today, query)} {query.part}")


def _degrees(value: float, unit: str) -> str:
    rounded = round(value, 1)
    magnitude = int(rounded) if rounded == int(rounded) else rounded
    degree = "degree" if abs(magnitude) == 1 else "degrees"
    return f"{magnitude} {degree} {'Fahrenheit' if unit == '°F' else 'Celsius'}"


def _daily(summary: dict, today: date, query: WeatherQuery, unit: str) -> str:
    day = summary["day"]
    if "high" not in summary:
        return f"There is no forecast for {_day(day, today, query, on=False)} yet."
    text = f"{_head(_day(day, today, query))} during the day: {_degrees(summary['high'], unit)}"
    if summary["low"] is not None:
        text += f", overnight: {_degrees(summary['low'], unit)}"
    if condition := summary["condition"]:
        text += f", {_CONDITIONS.get(condition, condition)}"
    if summary["wet"] is not None:
        text += ", with possible precipitation" if summary["wet"] else ", with no precipitation"
    return text + "." + (f" {_CLOTHING[summary['clothing']]}" if summary["clothing"] else "")


def render(report: WeatherReport) -> str:
    group, values = report.kind, report.values
    if group == "unavailable":
        return UNAVAILABLE
    variant = values["variant"]
    if group == "humidity":
        return f"The humidity outside is {round(values['humidity'])} percent."
    if group == "pressure":
        unit = values["units"]["pressure"]
        digits = 2 if unit == "inHg" else 1 if unit == "kPa" else 0
        value = values["pressure"]
        number = round(value, digits)
        name = _PRESSURE_UNITS[unit][number != 1]
        level = {"low": ", below normal", "high": ", above normal"}.get(values["level"], "")
        return f"The air pressure is {number:.{digits}f} {name}{level}."
    if variant == "no_period":
        return "There is no forecast for that period yet."
    if group == "wind":
        label = "Right now" if variant == "current" else _label(values)
        if values["strength"] == "calm":
            text = "calm"
        else:
            speed = round(values["speed"])
            unit = _SPEED_UNITS[values["units"]["wind_speed"]][speed != 1]
            direction = values["direction"]
            direction = f" {_DIRECTIONS[direction]}" if direction is not None else ""
            text = f"{_STRENGTH[values['strength']]}{direction} wind at {speed} {unit}"
        return f"{label}: {text}{', with stronger gusts' if values['gusts'] else ''}."

    now, query = values["now"], values["query"]
    today = now.date()
    code = values.get("condition")
    condition = _CONDITIONS.get(code, code)
    precip = _PRECIPITATION[query.precipitation]
    if group == "start":
        if variant == "already":
            return f"{_head(condition)} has already started."
        if variant == "starts":
            return f"{_head(condition)} will start {_when(values['time'], now, query)}."
        if variant == "unknown_start":
            return f"The forecast does not show when to expect {precip}."
        return f"The forecast shows no {precip} in the next few days."
    if group == "end":
        if variant == "not_now":
            return f"No {precip} right now."
        if variant == "ends":
            return f"{_head(condition)} will stop {_when(values['time'], now, query)}."
        return "The forecast does not show a break in the precipitation yet."
    if group in ("precip", "umbrella"):
        umbrella = group == "umbrella"
        yes = "Yes, take an umbrella: " if umbrella else "Yes, "
        if variant == "not_now":
            return f"No {precip} right now."
        if variant == "current":
            return f"{yes}{condition} has already started."
        if variant == "ongoing":
            return f"{yes}the forecast shows {condition} for the current hour."
        if variant == "past_period":
            return f"{_label(values)}: the forecast shows {condition}."
        if variant == "precip_weekend":
            if wet := ", ".join(_day(day, today, query) for day in values["wet_days"]):
                return f"Yes, the forecast shows {precip} {wet}."
            if values["known"]:
                return f"No, the weekend forecast shows no {precip}."
            return f"There is no weekend forecast for {precip} yet."
        if variant == "window":
            if event := values["event"]:
                return f"{yes}{_CONDITIONS.get(event[1], event[1])} will start {_when(event[0], now, query)}."
            no = "You will not need an umbrella. " if umbrella else "No. "
            label = f"{_label(values)}: no" if values["day"] is not None else "No"
            return f"{no}{label} {precip} in the forecast."
        if variant == "no_day":
            return "There is no forecast for that day yet."
        day = _day(values["day"], today, query)
        if condition:
            return f"Yes, the forecast shows {condition} {day}." + (" Take an umbrella." if umbrella else "")
        return f"No, the forecast shows no {precip} {day}."

    if variant == "no_week":
        return "There is no weekly forecast yet."
    unit = values["units"]["temperature"]
    if variant == "week":
        hot_day, hot = values["hottest"]
        cold_day, cold = values["coolest"]
        text = f"It will be warmest {_day(hot_day, today, query)} at {_degrees(hot, unit)}, and coolest {_day(cold_day, today, query)} at {_degrees(cold, unit)}."
        wet = ", ".join(_day(day, today, query) for day in values["wet_days"])
        if wet:
            return f"{text} Precipitation is expected {wet}."
        return f"{text} No precipitation is expected." if values["dry"] else text
    if variant == "weekend":
        return " ".join(_daily(day, today, query, unit) for day in values["summaries"])
    if variant == "day":
        return _daily(values["summary"], today, query, unit)
    temperature = _degrees(values["temperature"], unit)
    if variant == "part":
        text = f"{_label(values)}: {temperature}"
        if condition:
            text += f", {condition}"
        if values["wet"]:
            text += ", with possible precipitation"
        return text + "." + (f" {_CLOTHING[values['clothing']]}" if values["clothing"] else "")
    feels = f", feels like {_degrees(values['feels'], unit)}" if values["feels"] is not None else ""
    if group == "temp":
        return f"It is {temperature} outside{feels}."
    if group == "warm":
        umbrella = " Take an umbrella." if values["take_umbrella"] else ""
        return f"Right now: {temperature}{feels}. {_CLOTHING[values['clothing']]}{umbrella}"
    text = f"Right now: {temperature}, {condition}{feels}."
    if outlook := values["outlook"]:
        part, temperature = outlook
        label = {"afternoon": "This afternoon", "evening": "This evening", "night": "Tonight"}[part]
        text += f" {label}: {_degrees(temperature, unit)}."
    event, time, code = values["precipitation"]
    if event == "ends":
        return f"{text} Precipitation will stop {_when(time, now, query)}."
    if event == "continues":
        return f"{text} The forecast does not show when precipitation will stop yet."
    if event == "starts":
        return f"{text} {_head(_CONDITIONS.get(code, code))} will start {_when(time, now, query)}."
    if event == "ongoing":
        return f"{text} The forecast shows {_CONDITIONS.get(code, code)} for the current hour."
    return f"{text} No precipitation is expected." if event == "none" else text
