"""Общие имена и привязки Pulsar."""

from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers import entity_registry as er

DOMAIN = "pulsar"
NAME = "Pulsar"
RELEASES = "https://github.com/Morvex885/pulsar/releases/tag/v"
NOTIFIED_VERSION = "last_notified_version"


def normalize(value: str) -> str:
    return " ".join(value.lower().replace("ё", "е").split())


def entry_for(hass: HomeAssistant, binding: str | None) -> er.RegistryEntry | None:
    if not binding:
        return None
    return er.async_get(hass).async_get(binding)


def entity_id(hass: HomeAssistant, binding: str | None) -> str | None:
    if entry := entry_for(hass, binding):
        return entry.entity_id if not entry.disabled else None
    return binding if binding and valid_entity_id(binding) else None
