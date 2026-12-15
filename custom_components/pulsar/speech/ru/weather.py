"""Русские фразы, разбор и озвучивание погоды."""

from datetime import date, datetime, timedelta

from ..models import WeatherQuery, WeatherReport
from .numbers import plural, words

PHRASES = {
    "weather": [
        (
            "[а] [какая] [будет] [[на] (сегодня|завтра|послезавтра|сейчас)] "
            "[(утром|днем|днём|вечером|ночью)] погода [будет] [на улице] [[на] "
            "(сегодня|завтра|послезавтра|сейчас)] [(утром|днем|днём|вечером|ночью)] [(в|во) "
            "(понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)] [на "
            "(выходные|выходных|неделю|неделе|этой неделе)]"
        ),
        (
            "[а] [какой] прогноз [погоды] [[на] (сегодня|завтра|послезавтра)] "
            "[(утро|утром|днем|днём|вечер|вечером|ночь|ночью)] [(в|во|на) "
            "(понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)] [на "
            "(выходные|неделю)]"
        ),
        (
            "что [там] (с погодой|по погоде) [на улице] [[на] "
            "(сегодня|завтра|послезавтра|сейчас)] [(утром|днем|днём|вечером|ночью)] [(в|во) "
            "(понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)] [на "
            "(выходные|выходных|неделю|неделе|этой неделе)]"
        ),
    ],
    "temp": [
        (
            "[а] [какая] [будет] [(сегодня|завтра|послезавтра|сейчас)] температура [будет] "
            "(на улице|за окном) [[на] (сегодня|завтра|послезавтра|сейчас)] "
            "[(утром|днем|днём|вечером|ночью)]"
        ),
        (
            "[а] [какая] [будет] температура [будет] [на] (сегодня|завтра|послезавтра) "
            "[(утром|днем|днём|вечером|ночью)]"
        ),
        (
            "сколько [сейчас] градусов [(на улице|за окном)] "
            "[(сегодня|завтра|послезавтра|сейчас)] [(утром|днем|днём|вечером|ночью)]"
        ),
    ],
    "warm": [
        (
            "[а] [(сегодня|завтра|сейчас)] (тепло|холодно|жарко|прохладно) [ли] [будет] "
            "[(на улице|за окном)] [(сегодня|завтра|послезавтра|сейчас)] "
            "[(утром|днем|днём|вечером|ночью)]"
        ),
        (
            "(как|во что) [мне] одеться [(сегодня|завтра|послезавтра|сейчас)] "
            "[(утром|днем|днём|вечером|ночью)]"
        ),
        (
            "что [мне] надеть [(сегодня|завтра|послезавтра|сейчас)] "
            "[(утром|днем|днём|вечером|ночью)]"
        ),
    ],
    "precip": [
        (
            "[а] [(сегодня|завтра|послезавтра)] [(утром|днем|днём|вечером|ночью)] "
            "(будет|пойдет|пойдёт|идет|идёт) [ли] [(сегодня|завтра|послезавтра)] "
            "(дождь|снег|осадки|гроза|ливень) [(сегодня|завтра|послезавтра)] "
            "[(утром|днем|днём|вечером|ночью)] [(в|во) "
            "(понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)] [на "
            "(выходных|выходные)]"
        ),
    ],
    "umbrella": [
        (
            "(нужен|нужно|надо|стоит) [ли] [(брать|взять)] (зонт|зонтик) "
            "[(сегодня|завтра|послезавтра)] [(утром|днем|днём|вечером|ночью)]"
        ),
    ],
    "start": ["когда (начнется|начнётся|пойдет|пойдёт|будет) (дождь|снег|гроза|ливень)"],
    "end": ["когда (закончится|кончится|прекратится|перестанет) [(идти|лить)] (дождь|снег|ливень)"],
    "wind": [
        (
            "[а] [какой] [сильный] [ли] [сейчас] [будет] ветер [(на улице|за окном)] "
            "[(сегодня|завтра|послезавтра|сейчас)] [(утром|днем|днём|вечером|ночью)]"
        ),
        (
            "что [там] с ветром [(сегодня|завтра|послезавтра|сейчас)] "
            "[(утром|днем|днём|вечером|ночью)]"
        ),
        (
            "ветрено [ли] [(на улице|за окном)] [(сегодня|завтра|послезавтра|сейчас)] "
            "[(утром|днем|днём|вечером|ночью)]"
        ),
    ],
    "pressure": ["[а] [какое] [сейчас] [атмосферное] давление [(на улице|сегодня|сейчас)]"],
    "humidity": ["[а] [какая] [сейчас] влажность (на улице|за окном)"],
}
UNAVAILABLE = "Погода сейчас недоступна: сервис прогноза не отвечает."
_WEEKDAYS = ("понедельн", "вторн", "сред", "четверг", "пятниц", "суббот", "воскресен")
_DAYS = ("в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу", "в воскресенье")
_PARTS = {"morning": ("утр", "утром"), "afternoon": ("днем", "днём"), "evening": ("вечер", "вечером"), "night": ("ноч", "ночью")}
_CONDITIONS = {
    "clear-night": "ясно", "sunny": "солнечно", "partlycloudy": "переменная облачность",
    "cloudy": "пасмурно", "fog": "туман", "rainy": "дождь", "pouring": "ливень",
    "lightning": "гроза", "lightning-rainy": "гроза с дождём", "snowy": "снег",
    "snowy-rainy": "мокрый снег", "hail": "град", "windy": "ветрено",
    "windy-variant": "ветрено и облачно", "exceptional": "опасная погода",
    "precipitation": "осадки", "possible": "возможны осадки",
}
_CLOTHING = {
    "very_cold": "Очень холодно, одевайтесь как можно теплее.",
    "cold": "Холодно, нужны зимняя куртка, шапка и перчатки.",
    "chilly": "Прохладно, понадобится тёплая куртка.",
    "cool": "Свежо, подойдёт лёгкая куртка.",
    "warm": "Тепло, хватит кофты или ветровки.",
    "hot": "Жарко, одевайтесь легко.",
}
_PRECIPITATION = {"rain": "дождя", "snow": "снега", "storm": "грозы", "any": "осадков"}
_PRECIPITATION_NAMES = {"rain": "дождь", "snow": "снег", "storm": "гроза", "any": "осадки"}
_DIRECTIONS = ("северный", "северо-восточный", "восточный", "юго-восточный", "южный", "юго-западный", "западный", "северо-западный")
_STRENGTH = {"light": "слабый", "moderate": "умеренный", "strong": "сильный", "very_strong": "очень сильный"}
_SPEED_UNITS = {
    "m/s": (("метр", "метра", "метров"), "в секунду", "m"),
    "km/h": (("километр", "километра", "километров"), "в час", "m"),
    "mph": (("миля", "мили", "миль"), "в час", "f"),
    "kn": (("узел", "узла", "узлов"), "", "m"),
    "ft/s": (("фут", "фута", "футов"), "в секунду", "m"),
    "Beaufort": (("балл", "балла", "баллов"), "по шкале Бофорта", "m"),
}
_PRESSURE_UNITS = {
    "hPa": (("гектопаскаль", "гектопаскаля", "гектопаскалей"), ""),
    "kPa": (("килопаскаль", "килопаскаля", "килопаскалей"), ""),
    "mbar": (("миллибар", "миллибара", "миллибаров"), ""),
    "mmHg": (("миллиметр", "миллиметра", "миллиметров"), " ртутного столба"),
    "inHg": (("дюйм", "дюйма", "дюймов"), " ртутного столба"),
}


def parse(sentence: str, today: date) -> WeatherQuery:
    text = sentence.lower().replace("ё", "е")
    day_after = "послезавтра" in text
    offset = 2 if day_after else 1 if "завтра" in text else 0 if "сегодня" in text else None
    for index, stem in enumerate(_WEEKDAYS):
        if stem in text:
            offset = (index - today.weekday()) % 7
    part = next((name for name in reversed(_PARTS) if _PARTS[name][0] in text), None)
    span = "weekend" if "выходн" in text else "week" if "недел" in text.replace("понедельн", "") else None
    precipitation = "snow" if "снег" in text else "storm" if "гроз" in text else "rain" if any(stem in text for stem in ("дожд", "ливен", "ливн")) else "any"
    current = "идет" in text.split() and offset in (None, 0) and part is None and span is None
    return WeatherQuery(offset, part, span, precipitation, False, day_after, current)


def _head(text: str) -> str:
    return text[:1].upper() + text[1:]


def _day(day: date, today: date, query: WeatherQuery) -> str:
    difference = (day - today).days
    if difference == 0:
        return "сегодня"
    if difference == 1:
        return "завтра"
    if difference == 2 and query.day_after:
        return "послезавтра"
    return _DAYS[day.weekday()]


def _when(time: datetime, now: datetime, query: WeatherQuery) -> str:
    hour, minute = time.hour, time.minute
    if hour == 0 and not minute:
        clock = "в полночь"
    elif hour == 12 and not minute:
        clock = "в полдень"
    else:
        hour12 = hour % 12 or 12
        number = "час" if hour12 == 1 else words(hour12) + (" часа" if 2 <= hour12 <= 4 else " часов" if minute else "")
        if minute:
            digits = words(minute, "f")
            if digits.endswith("одна"):
                digits = digits.removesuffix("одна") + "одну"
            number += f" {digits} {plural(minute, 'минуту', 'минуты', 'минут')}"
        period = "ночи" if hour < 5 else "утра" if hour < 12 else "дня" if hour < 17 else "вечера"
        clock = f"в {number} {period}"
    if time.date() == now.date() or (time.date() == now.date() + timedelta(days=1) and hour < 5 and now.hour >= 18):
        return clock
    return f"{_day(time.date(), now.date(), query)} {clock}"


def _label(values: dict) -> str:
    today, query = values["now"].date(), values["query"]
    day, label = values["day"], values["label"]
    if query.part is None:
        return _head(_day(label, today, query))
    part = _PARTS[query.part][1]
    if query.offset is None and (query.part == "night" or day == today):
        return _head(part)
    return _head(f"{_day(label, today, query)} {part}")


def _degrees(value: float, unit: str, named: bool = False) -> str:
    n = round(value)
    magnitude = abs(n)
    prefix = "минус " if n < 0 else "плюс " if n > 0 else ""
    name = f" {plural(magnitude, 'градус', 'градуса', 'градусов')}" if named or unit == "°F" else ""
    return f"{prefix}{words(magnitude)}{name}{' Фаренгейта' if unit == '°F' else ''}"


def _pressure(value: float, unit: str) -> str:
    digits = 2 if unit == "inHg" else 1 if unit == "kPa" else 0
    whole, _, decimals = f"{value:.{digits}f}".partition(".")
    n = int(whole)
    forms, suffix = _PRESSURE_UNITS[unit]
    if digits:
        fraction = int(decimals)
        fractions = ("десятая", "десятых", "десятых") if digits == 1 else ("сотая", "сотых", "сотых")
        sign = "минус " if whole.startswith("-") else ""
        text = f"{sign}{words(abs(n), 'f')} {plural(n, 'целая', 'целых', 'целых')} {words(fraction, 'f')} {plural(fraction, *fractions)} {forms[1]}"
    else:
        text = f"{words(n)} {plural(n, *forms)}"
    return text + suffix


def _daily(summary: dict, today: date, query: WeatherQuery, unit: str) -> str:
    label = _head(_day(summary["day"], today, query))
    if "high" not in summary:
        return f"{label} прогноза пока нет."
    text = f"{label} днём {_degrees(summary['high'], unit)}"
    if summary["low"] is not None:
        text += f", ночью {_degrees(summary['low'], unit)}"
    if condition := summary["condition"]:
        text += f", {_CONDITIONS.get(condition, condition)}"
    if summary["wet"] is not None:
        text += ", возможны осадки" if summary["wet"] else ", без осадков"
    return text + "." + (f" {_CLOTHING[summary['clothing']]}" if summary["clothing"] else "")


def _start(condition: str) -> str:
    return "начнутся" if condition == "осадки" else "начнётся"


def render(report: WeatherReport) -> str:
    group, values = report.kind, report.values
    if group == "unavailable":
        return UNAVAILABLE
    variant = values["variant"]
    if group == "humidity":
        value = round(values["humidity"])
        return f"Влажность на улице {words(value)} {plural(value, 'процент', 'процента', 'процентов')}."
    if group == "pressure":
        pressure = _pressure(values["pressure"], values["units"]["pressure"])
        level = {"low": ", это ниже нормы", "high": ", это выше нормы"}.get(values["level"], "")
        return f"Давление {pressure}{level}."
    if variant == "no_period":
        return "На это время прогноза пока нет."
    if group == "wind":
        label = "Сейчас" if variant == "current" else _label(values)
        if values["strength"] == "calm":
            text = "штиль"
        else:
            speed = round(values["speed"])
            forms, suffix, gender = _SPEED_UNITS[values["units"]["wind_speed"]]
            direction = values["direction"]
            direction = f" {_DIRECTIONS[direction]}" if direction is not None else ""
            text = f"{_STRENGTH[values['strength']]}{direction} ветер, {words(speed, gender)} {plural(speed, *forms)}"
            if suffix:
                text += f" {suffix}"
        return f"{label} {text}{', порывы будут сильнее' if values['gusts'] else ''}."

    now, query = values["now"], values["query"]
    today = now.date()
    code = values.get("condition")
    condition = _CONDITIONS.get(code, code)
    precip = _PRECIPITATION[query.precipitation]
    if group == "start":
        if variant == "already":
            return f"{_head(condition)} уже идёт."
        if variant == "starts":
            return f"{_head(condition)} {_start(condition)} {_when(values['time'], now, query)}."
        if variant == "unknown_start":
            return f"Прогноз пока не показывает, когда ждать {precip}."
        return f"В ближайшие дни {precip} не ожидается."
    if group == "end":
        if variant == "not_now":
            return f"Сейчас {precip} нет."
        if variant == "ends":
            return f"{_head(condition)} закончится {_when(values['time'], now, query)}."
        return f"Прогноз пока не показывает, когда закончится {condition}."
    if group in ("precip", "umbrella"):
        umbrella = group == "umbrella"
        if variant == "not_now":
            return f"Сейчас {precip} нет."
        if variant == "current":
            return f"Да, возьмите зонт, сейчас {condition}." if umbrella else f"Да, сейчас {condition}."
        if variant == "ongoing":
            yes = "Да, возьмите зонт: " if umbrella else "Да, "
            return f"{yes}на этот час в прогнозе {condition}."
        if variant == "past_period":
            return f"{_label(values)} в прогнозе {condition}."
        if variant == "precip_weekend":
            if wet := ", ".join(_day(day, today, query) for day in values["wet_days"]):
                return f"Да, {wet} в прогнозе {_PRECIPITATION_NAMES[query.precipitation]}."
            if values["known"]:
                return f"Нет, на выходных {precip} не ожидается."
            return "На выходные пока нет данных об осадках."
        if variant == "window":
            if event := values["event"]:
                condition = _CONDITIONS.get(event[1], event[1])
                yes = "Да, возьмите зонт: " if umbrella else "Да, "
                return f"{yes}{condition} {_start(condition)} {_when(event[0], now, query)}."
            label = f"{_label(values).lower()} " if values["day"] is not None else ""
            return f"Зонт {label}не понадобится, {precip} не ожидается." if umbrella else f"Нет, {label}{precip} не ожидается."
        if variant == "no_day":
            return "На этот день прогноза пока нет."
        day = _day(values["day"], today, query)
        if condition:
            return f"Да, {day} {condition}{', зонт пригодится' if umbrella else ''}."
        return f"Нет, {day} {precip} не ожидается."

    if variant == "no_week":
        return "Прогноза на неделю пока нет."
    unit = values["units"]["temperature"]
    if variant == "week":
        hot_day, hot = values["hottest"]
        cold_day, cold = values["coolest"]
        text = f"Теплее всего будет {_day(hot_day, today, query)}, днём {_degrees(hot, unit)}, холоднее всего {_day(cold_day, today, query)}, {_degrees(cold, unit)}."
        wet = ", ".join(_day(day, today, query) for day in values["wet_days"])
        if wet:
            return f"{text} Осадки ожидаются {wet}."
        return f"{text} Без осадков." if values["dry"] else text
    if variant == "weekend":
        return " ".join(_daily(day, today, query, unit) for day in values["summaries"])
    if variant == "day":
        return _daily(values["summary"], today, query, unit)
    temperature = _degrees(values["temperature"], unit, group == "temp")
    if variant == "part":
        text = f"{_label(values)} {temperature}"
        if condition:
            text += f", {condition}"
        if values["wet"]:
            text += ", возможны осадки"
        return text + "." + (f" {_CLOTHING[values['clothing']]}" if values["clothing"] else "")
    feels = f", ощущается как {_degrees(values['feels'], unit)}" if values["feels"] is not None else ""
    if group == "temp":
        return f"Сейчас на улице {temperature}{feels}."
    if group == "warm":
        umbrella = " Возьмите зонт." if values["take_umbrella"] else ""
        return f"Сейчас {temperature}{feels}. {_CLOTHING[values['clothing']]}{umbrella}"
    text = f"Сейчас {temperature}, {condition}{feels}."
    if outlook := values["outlook"]:
        part, temperature = outlook
        text += f" {_head(_PARTS[part][1])} {_degrees(temperature, unit)}."
    event, time, code = values["precipitation"]
    if event == "ends":
        return f"{text} Осадки закончатся {_when(time, now, query)}."
    if event == "continues":
        return f"{text} Прогноз пока не показывает, когда закончатся осадки."
    if event == "starts":
        condition = _CONDITIONS.get(code, code)
        return f"{text} {_head(condition)} {_start(condition)} {_when(time, now, query)}."
    if event == "ongoing":
        return f"{text} На этот час в прогнозе {_CONDITIONS.get(code, code)}."
    return f"{text} Осадков не ожидается." if event == "none" else text
