"""Раздельный выбор языка речи, панели и сообщений дома."""

import json
from pathlib import Path

from homeassistant.core import HomeAssistant

from .speech import en, ru

PACKS = {"ru": ru, "en": en}
_TRANSLATIONS = Path(__file__).with_name("translations")
_DATA = "pulsar_messages"
_RETRY_KEYS = ("translations_failed", "retry")


def base_language(value: str | None) -> str:
    return (value or "").lower().replace("_", "-").partition("-")[0]


def language_code(value: str | None, fallback: str = "en") -> str:
    for candidate in (value, fallback):
        code = base_language(candidate)
        if code in PACKS:
            return code
    return "en"


def _load_messages() -> dict[str, dict[str, str]]:
    catalogs = {}
    for path in _TRANSLATIONS.glob("*.json"):
        try:
            panel = json.loads(path.read_text(encoding="utf-8"))["panel"]
            catalogs[path.stem] = {
                **panel["messages"],
                **{key: panel[key] for key in (*_RETRY_KEYS, "version_notice")},
            }
        except (OSError, ValueError, KeyError, TypeError) as err:
            if path.stem == "en":
                raise RuntimeError(f"Cannot load the required Pulsar catalog: {path}") from err
    if "en" not in catalogs:
        raise RuntimeError(f"Missing the required Pulsar catalog: {_TRANSLATIONS / 'en.json'}")
    return catalogs


async def async_load_messages(hass: HomeAssistant) -> None:
    if _DATA not in hass.data:
        hass.data[_DATA] = await hass.async_add_executor_job(_load_messages)


def message(hass: HomeAssistant, key: str, **values) -> str:
    catalogs = hass.data[_DATA]
    localized = catalogs.get(base_language(hass.config.language), {})
    return (localized.get(key) or catalogs["en"][key]).format(**values)


def translation_errors(hass: HomeAssistant) -> dict[str, list[str]]:
    return {
        code: [catalog[key] for key in _RETRY_KEYS]
        for code, catalog in hass.data[_DATA].items()
    }
