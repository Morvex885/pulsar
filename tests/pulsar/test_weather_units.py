"""Единицы погоды зависят от настроек HA, а не от языка вопроса."""

import pytest
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.pulsar.weather_units import (
    UNIT_OPTIONS,
    convert_value,
    convert_weather,
    display_units,
    system_units,
)


def test_weather_units_follow_live_preferences(hass, monkeypatch):
    monkeypatch.setattr(hass.config, "units", METRIC_SYSTEM)
    assert system_units(hass) == {
        "temperature": "°C", "wind_speed": "km/h", "pressure": "hPa", "precipitation": "mm",
    }
    options = {"temperature_unit": "°C", "wind_speed_unit": None}
    attributes = {"temperature_unit": "°F", "wind_speed_unit": "m/s", "pressure_unit": "HPA"}
    assert display_units(hass, options, attributes) == {
        "temperature": "°C", "wind_speed": "m/s", "pressure": "hPa", "precipitation": "mm",
    }
    monkeypatch.setattr(hass.config, "units", US_CUSTOMARY_SYSTEM)
    assert display_units(hass, options, attributes) == {
        "temperature": "°C", "wind_speed": "m/s", "pressure": "inHg", "precipitation": "in",
    }
    assert display_units(hass, {}, {}) == {
        "temperature": "°F", "wind_speed": "mph", "pressure": "inHg", "precipitation": "in",
    }


def test_supported_choices_match_weather_unit_wire_codes():
    assert UNIT_OPTIONS == {
        "temperature_unit": sorted(["°C", "°F"]),
        "wind_speed_unit": sorted(["m/s", "km/h", "mph", "kn", "ft/s", "Beaufort"]),
        "pressure_unit": sorted(["hPa", "kPa", "mbar", "mmHg", "inHg"]),
        "precipitation_unit": sorted(["mm", "in"]),
    }


def test_converts_all_fields_that_share_a_weather_unit():
    result = {
        "units": {"temperature": "°F", "wind_speed": "m/s", "pressure": "hPa", "precipitation": "in"},
        "rows": [
            {"temperature": 41, "templow": 32, "apparent_temperature": 50,
             "wind_speed": 10, "wind_gust_speed": 15, "wind_bearing": "NE",
             "pressure": 1000, "precipitation": 0.02},
            {"wind_speed": 0, "wind_gust_speed": 0, "precipitation": 0, "humidity": 0},
        ],
    }
    targets = {"temperature": "°C", "wind_speed": "Beaufort", "pressure": "inHg", "precipitation": "mm"}
    converted = convert_weather(result, targets)
    assert converted["units"] == targets
    assert converted["rows"] == [
        {"temperature": 5, "templow": 0, "apparent_temperature": 10,
         "wind_speed": 5, "wind_gust_speed": 7, "wind_bearing": "NE",
         "pressure": pytest.approx(29.53, abs=0.005), "precipitation": pytest.approx(0.508)},
        {"wind_speed": 0, "wind_gust_speed": 0, "precipitation": 0, "humidity": 0},
    ]
    assert result["units"]["temperature"] == "°F"
    assert result["rows"][0]["temperature"] == 41
    assert convert_weather(converted, targets) == converted


def test_unknown_or_missing_source_units_are_not_relabelled():
    result = {
        "units": {"pressure": "HPA", "precipitation": "in", "wind_speed": "m/s"},
        "rows": [{"temperature": 41, "pressure": 1000, "wind_speed": 10, "precipitation_probability": 0}],
    }
    converted = convert_weather(result, {
        "temperature": "°C", "pressure": "hPa", "precipitation": "mm", "wind_speed": "km/h",
    })
    assert converted == {
        "units": {"pressure": "HPA", "precipitation": "in", "wind_speed": "km/h"},
        "rows": [{"temperature": 41, "pressure": 1000, "wind_speed": 36, "precipitation_probability": 0}],
    }
    assert convert_weather({"error": "no_forecast"}, {"temperature": "°C"}) == {"error": "no_forecast"}


def test_failed_numbers_cannot_acquire_a_converted_label():
    result = {
        "units": {"temperature": "°C"},
        "rows": [{"temperature": float("inf"), "templow": -1.7e308, "apparent_temperature": 5}],
    }
    assert convert_weather(result, {"temperature": "°F"}) == {
        "units": {"temperature": "°F"},
        "rows": [{"apparent_temperature": 41}],
    }


@pytest.mark.parametrize("value", [True, None, "5", float("nan"), float("inf"), 10**400])
def test_local_conversion_rejects_non_finite_or_non_numeric_values(value):
    assert convert_value(value, "°C", "°C", "temperature") is None


def test_local_conversion_checks_units_when_no_conversion_is_required():
    assert convert_value(10, "M/S", "M/S", "wind_speed") is None
    assert convert_value(10, None, "m/s", "wind_speed") is None
    assert convert_value(41, "°F", "°C", "templow") == 5
    assert convert_value(0, "m/s", "m/s", "wind_speed") == 0
    assert convert_value(5, "Beaufort", "m/s", "wind_gust_speed") == pytest.approx(9.347, abs=0.001)
