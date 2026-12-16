"""Локальные прогнозы и структурированные данные погоды Home Assistant."""

from collections import ChainMap
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from math import isfinite
from typing import Any, TypeIs

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import entity_id
from .language import PACKS, language_code
from .sentences import async_action, async_can_read
from .weather_report import build_report, forecast_time, is_precipitating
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
_ENTITY_UNITS = {key: f"{key}_unit" for key in ("temperature", "wind_speed", "pressure", "precipitation")}


def _available(state: State | None) -> TypeIs[State]:
    return state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)


def _forecast_units(hass: HomeAssistant, state: State) -> tuple:
    # HA converts get_forecasts results to the entity's configured units but does
    # not include those units in the response.
    defaults = system_units(hass)
    entry = er.async_get(hass).async_get(state.entity_id)
    options = entry.options.get("weather", {}) if entry else {}
    return tuple(
        (unit if (unit := state.attributes.get(attr)) is not None else defaults[key], options.get(attr))
        for key, attr in _ENTITY_UNITS.items()
    )


@contextmanager
def _stable_forecast_units(
    hass: HomeAssistant, state: State
) -> Iterator[Callable[[State | None], TypeIs[State]]]:
    units = _forecast_units(hass, state)
    # A unit can change and then be restored before get_forecasts returns.
    changed = False

    @callback
    def track(event: Event[EventStateChangedData]) -> None:
        nonlocal changed
        updated = event.data["new_state"]
        if not changed and _available(updated):
            changed = _forecast_units(hass, updated) != units

    def valid(updated: State | None) -> TypeIs[State]:
        return not changed and _available(updated) and _forecast_units(hass, updated) == units

    unsubscribe = async_track_state_change_event(hass, state.entity_id, track)
    try:
        yield valid
    finally:
        unsubscribe()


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
        with _stable_forecast_units(hass, state) as valid_units:
            try:
                forecast = await async_forecast(hass, entity, period, context)
            except (HomeAssistantError, TimeoutError):
                return {"error": "unavailable"}
            updated = hass.states.get(entity)
            if not valid_units(updated):
                return {"error": "unavailable"}
            state = updated
        rows = _forecast_rows(forecast, period, now.date(), day)
        if not rows:
            return {"error": "no_forecast"}

    units = {
        "humidity": "%",
        "precipitation_probability": "%",
        "wind_bearing": "°",
    }
    for key, attr in _ENTITY_UNITS.items():
        if isinstance(unit := state.attributes.get(attr), str):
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
        if not weather_entity or not await async_can_read(hass, context, weather_entity):
            return speech.UNAVAILABLE
        state = hass.states.get(weather_entity)
        if not _available(state):
            return speech.UNAVAILABLE

        now = dt_util.now()
        query = PACKS[phrase_language].weather.parse(trigger["sentence"], now.date())
        group = trigger["id"]
        if (
            group in ("humidity", "pressure")
            or group in ("temp", "wind") and not (query.offset or query.part)
            or group == "precip" and query.current_precipitation
            or group == "start" and is_precipitating(query, state.state)
        ):
            periods = ()
        elif group in ("precip", "umbrella") and (
            query.span == "weekend" or query.offset is not None and not query.part
        ):
            periods = ("daily", "hourly")
        elif group not in ("precip", "umbrella", "start", "end", "wind") and (
            query.span or query.offset and not query.part
        ):
            periods = ("daily",)
        else:
            periods = ("hourly",)

        daily, hourly = [], []
        if periods:
            with _stable_forecast_units(hass, state) as valid_units:
                for period in periods:
                    try:
                        forecast = await async_forecast(hass, weather_entity, period, context)
                    except Unauthorized:
                        return speech.UNAVAILABLE
                    except (HomeAssistantError, TimeoutError):
                        forecast = []
                    if not await async_can_read(hass, context, weather_entity):
                        return speech.UNAVAILABLE
                    updated = hass.states.get(weather_entity)
                    if not valid_units(updated):
                        return speech.UNAVAILABLE
                    state = updated
                    if period == "daily":
                        daily = forecast
                    else:
                        hourly = forecast
            if not (daily or hourly):
                return speech.UNAVAILABLE
        defaults = {
            f"{key}_unit": unit
            for key, unit in system_units(hass).items()
            if state.attributes.get(f"{key}_unit") is None
        }
        report = build_report(
            group, query, now, state.state, ChainMap(defaults, state.attributes),
            daily, hourly, display_units(hass, entry.options, state.attributes),
        )
        return speech.render(report)

    return async_handle
