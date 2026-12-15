"""Локальные прогнозы и структурированные данные погоды Home Assistant."""

from collections import ChainMap
from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime, timedelta
from math import isfinite
from typing import Any, TypeIs

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import entity_id
from .language import PACKS, language_code
from .sentences import async_action, async_can_read
from .weather_report import build_report, forecast_time
from .weather_units import display_units, system_units

PHRASES = {code: pack.weather.PHRASES for code, pack in PACKS.items()}


_WEATHER_VALUES = (
    "temperature",
    "templow",
    "apparent_temperature",
    "precipitation",
    "precipitation_probability",
    "humidity",
    "pressure",
    "wind_speed",
    "wind_gust_speed",
    "wind_bearing",
)
_ENTITY_UNITS = ("temperature", "wind_speed", "pressure", "precipitation")


def _available(state: State | None) -> TypeIs[State]:
    return state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)


async def async_forecast(
    hass: HomeAssistant, entity: str, period: str, context: Context
) -> list[dict]:
    response = await async_action(
        hass,
        "weather",
        "get_forecasts",
        {"entity_id": entity, "type": period},
        context,
        response=True,
    )
    return (response and response.get(entity, {}).get("forecast")) or []


def _weather_row(time: str, data: Mapping[str, Any], condition: object) -> dict:
    row = {"time": time}
    if isinstance(condition, str):
        row["condition"] = condition
    for key in _WEATHER_VALUES:
        value = data.get(key)
        if (
            type(value) is int
            or (type(value) is float and isfinite(value))
            or (key == "wind_bearing" and isinstance(value, str))
        ):
            row[key] = value
    return row


def _forecast_rows(forecast: list[dict], period: str, today: date, day: int) -> list[dict]:
    daily = period == "daily"
    first_day = today if daily else today + timedelta(days=day)
    last_day = today + timedelta(days=6) if daily else first_day
    rows = []
    for point in forecast:
        time = forecast_time(point.get("datetime"), daily)
        if time is None:
            continue
        point_day = time.date() if isinstance(time, datetime) else time
        if first_day <= point_day <= last_day:
            rows.append(_weather_row(time.isoformat(), point, point.get("condition")))
            if not daily and len(rows) == 25:
                break
    return rows


async def async_home_weather(
    hass: HomeAssistant, entity: str, period: str, day: int, context: Context
) -> dict:
    state = hass.states.get(entity)
    if not _available(state):
        return {"error": "unavailable"}

    now = dt_util.now()
    if period == "current":
        rows = [_weather_row(now.isoformat(), state.attributes, state.state)]
    else:
        try:
            forecast = await async_forecast(hass, entity, period, context)
        except (HomeAssistantError, TimeoutError):
            return {"error": "unavailable"}
        state = hass.states.get(entity)
        if not _available(state):
            return {"error": "unavailable"}
        rows = _forecast_rows(forecast, period, now.date(), day)
        if not rows:
            return {"error": "no_forecast"}

    units = {
        "humidity": "%",
        "precipitation_probability": "%",
        "wind_bearing": "°",
    }
    for key in _ENTITY_UNITS:
        if isinstance(unit := state.attributes.get(f"{key}_unit"), str):
            units[key] = unit
    return {
        "source": "home_assistant",
        "timezone": str(now.tzinfo),
        "local_now": now.isoformat(),
        "units": units,
        "rows": rows,
    }


async def async_load(
    hass: HomeAssistant, entry: ConfigEntry
) -> Callable[[dict, Context], Awaitable[str]]:
    binding = entry.options.get("weather_entity")

    async def async_handle(trigger: dict, context: Context) -> str:
        phrase_language = language_code(trigger.get("phrase_language"), "ru")
        speech = PACKS[language_code(trigger.get("language"), phrase_language)].weather
        weather_entity = entity_id(hass, binding)
        if (
            not weather_entity
            or not await async_can_read(hass, context, weather_entity)
            or not _available(hass.states.get(weather_entity))
        ):
            return speech.UNAVAILABLE

        try:
            daily = await async_forecast(hass, weather_entity, "daily", context)
            if not daily or not await async_can_read(hass, context, weather_entity):
                return speech.UNAVAILABLE
            hourly = await async_forecast(hass, weather_entity, "hourly", context)
            if not hourly:
                return speech.UNAVAILABLE
        except (HomeAssistantError, TimeoutError):
            return speech.UNAVAILABLE

        if not await async_can_read(hass, context, weather_entity):
            return speech.UNAVAILABLE
        state = hass.states.get(weather_entity)
        if not _available(state):
            return speech.UNAVAILABLE
        defaults = {
            f"{key}_unit": unit
            for key, unit in system_units(hass).items()
            if state.attributes.get(f"{key}_unit") is None
        }
        now = dt_util.now()
        query = PACKS[phrase_language].weather.parse(trigger["sentence"], now.date())
        report = build_report(
            trigger["id"], query, now, state.state, ChainMap(defaults, state.attributes),
            daily, hourly, display_units(hass, entry.options, state.attributes),
        )
        return speech.render(report)

    return async_handle
