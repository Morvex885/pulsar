"""Единицы погоды в Home Assistant и пересчёт показаний."""

from collections.abc import Callable, Mapping
from math import isfinite
from typing import TypeIs

from homeassistant.components.weather.const import VALID_UNITS
from homeassistant.const import UnitOfPrecipitationDepth, UnitOfPressure, UnitOfSpeed
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.unit_conversion import (
    DistanceConverter,
    PressureConverter,
    SpeedConverter,
    TemperatureConverter,
)
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

_CONVERSIONS = {
    "temperature": (TemperatureConverter, ("temperature", "templow", "apparent_temperature")),
    "wind_speed": (SpeedConverter, ("wind_speed", "wind_gust_speed")),
    "pressure": (PressureConverter, ("pressure",)),
    "precipitation": (DistanceConverter, ("precipitation",)),
}
_FIELD_FAMILIES = {
    field: family
    for family, (_, fields) in _CONVERSIONS.items()
    for field in fields
}
_UNIT_ATTRIBUTES = {family: f"{family}_unit" for family in _CONVERSIONS}
UNIT_OPTIONS = {
    name: sorted(str(unit) for unit in VALID_UNITS[name])
    for name in _UNIT_ATTRIBUTES.values()
}


def system_units(hass: HomeAssistant) -> dict[str, str]:
    """В погоде HA использует другие единицы давления, чем в общей системе."""
    units = hass.config.units
    customary = units is US_CUSTOMARY_SYSTEM
    return {
        "temperature": units.temperature_unit,
        "wind_speed": UnitOfSpeed.MILES_PER_HOUR if customary else UnitOfSpeed.KILOMETERS_PER_HOUR,
        "pressure": UnitOfPressure.INHG if customary else UnitOfPressure.HPA,
        "precipitation": UnitOfPrecipitationDepth.INCHES if customary else UnitOfPrecipitationDepth.MILLIMETERS,
    }


def _valid_unit(name: str, unit: object) -> TypeIs[str]:
    return isinstance(unit, str) and unit in VALID_UNITS[name]


def display_units(hass: HomeAssistant, options: Mapping, attributes: Mapping) -> dict[str, str]:
    """Настройка дома приоритетнее единицы сущности, затем действуют умолчания HA."""
    targets = system_units(hass)
    for family, name in _UNIT_ATTRIBUTES.items():
        if _valid_unit(name, unit := options.get(name)) or _valid_unit(
            name, unit := attributes.get(name)
        ):
            targets[family] = unit
    return targets


def _converter(family: str, source: object, target: object) -> Callable[[float], float] | None:
    name = _UNIT_ATTRIBUTES[family]
    if not (_valid_unit(name, source) and _valid_unit(name, target)):
        return None
    converter, _ = _CONVERSIONS[family]
    try:
        return converter.converter_factory(source, target)
    except HomeAssistantError:
        return None


def _convert(value: int | float, convert: Callable[[float], float]) -> int | float | None:
    try:
        if isfinite(value) and isfinite(converted := convert(value)):
            return converted
    except (OverflowError, TypeError):
        # Для отрицательной скорости шкала Бофорта даёт комплексное значение.
        pass
    return None


def convert_value(value: object, source: object, target: object, key: str) -> int | float | None:
    """Не угадывать отсутствующую или неизвестную единицу."""
    if type(value) not in (int, float) or (family := _FIELD_FAMILIES.get(key)) is None:
        return None
    convert = _converter(family, source, target)
    return _convert(value, convert) if convert is not None else None


def convert_weather(result: dict, targets: Mapping[str, str]) -> dict:
    """Менять числа и подписи вместе, не затрагивая ряды в кэше."""
    if "error" in result:
        return result
    original_units = result["units"]
    original_rows = result["rows"]
    units = original_units
    rows = original_rows
    for family, (_, fields) in _CONVERSIONS.items():
        source = original_units.get(family)
        target = targets.get(family)
        if source == target or (convert := _converter(family, source, target)) is None:
            continue
        for index, original in enumerate(original_rows):
            for field in fields:
                value = original.get(field)
                if type(value) not in (int, float):
                    continue
                if rows is original_rows:
                    rows = original_rows.copy()
                if rows[index] is original:
                    rows[index] = original.copy()
                if (converted := _convert(value, convert)) is None:
                    del rows[index][field]
                    continue
                rows[index][field] = converted
                if units is original_units:
                    units = original_units.copy()
                units[family] = target
    if rows is original_rows:
        return result
    return {**result, "rows": rows, "units": units}
