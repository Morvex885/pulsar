"""Чтение настроек и проверка изменений отдельного раздела Pulsar."""

import hashlib
import json
import re
from urllib.parse import unquote

import probatio as p
from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_FRIENDLY_NAME, ATTR_RESTORED, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.helpers import selector as s

from .const import entity_id, entry_for
from .currency import _CURRENCY_CODE, _Rates, _Table, sensor_rates
from .music_mcp import agent_apis
from .skills import SKILLS
from .weather_units import UNIT_OPTIONS

_STATE_FIELDS = {
    "weather": "weather_entity",
    "sensor": "rates_sensor",
    "conversation": "llm_agent",
}
URI = re.compile(r"[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)


class SettingsError(ValueError):
    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(errors)
        self.errors = errors


_NULLABLE_TEXT = p.Any(None, str)
_SKILL = p.Any(*SKILLS)
_PROFILE_MODE = p.In(("satellites", "pulsar", "rules", "voice", "voice_all", "off"))


def assistant_profile_defaults() -> dict:
    return {"default_mode": "satellites", "agents": {}}


def music_setup_defaults() -> dict:
    return {
        "enabled": True,
        "agent_context": False,
        "like": False,
        "feedback": False,
        "wave": None,
        "favorites": None,
        "default": None,
        "everywhere": None,
        "wave_server": None,
        "favorites_server": None,
        "default_server": None,
    }


_SCHEMAS = {
    "assistant_profile": p.Schema({
        p.Required("default_mode"): _PROFILE_MODE,
        p.Required("agents"): {str: _PROFILE_MODE},
    }),
    "music_setup": p.Schema(
        {
            p.Required(key): _NULLABLE_TEXT if value is None else bool
            for key, value in music_setup_defaults().items()
        }
    ),
    "weather": p.Schema(
        {
            p.Required("weather_entity"): str,
            p.Optional("source"): str,
            p.Optional("weather_cities"): bool,
            **{p.Optional(key): p.Any(None, p.In(units)) for key, units in UNIT_OPTIONS.items()},
        }
    ),
    "currency": p.Schema(
        {
            p.Required("rates_source"): p.Any("builtin", "sensor"),
            p.Optional("source"): str,
            p.Optional("rates_sensor"): _NULLABLE_TEXT,
            p.Optional("rates_quote"): _NULLABLE_TEXT,
            p.Optional("llm_agent"): _NULLABLE_TEXT,
        }
    ),
    "enabled": p.Schema({p.Required("skill"): _SKILL, p.Required("enabled"): bool}),
}


def revision(entry: ConfigEntry) -> str:
    data = json.dumps(dict(entry.options), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _binding(hass: HomeAssistant, value: str | None, domain: str) -> str | None:
    if item := entry_for(hass, value):
        if item.domain == domain and not item.disabled:
            return item.id
    elif value and value.startswith(f"{domain}.") and hass.states.get(value):
        return value
    return None


def _label(current: str, *names: object) -> str:
    for name in names:
        if isinstance(name, str) and name.strip() and name != current:
            return name
    # Порядковую метку локализует клиент, для голосового имени она не подходит.
    return ""


def _rates_ok(state: State | None) -> _Rates | _Table | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    return sensor_rates(state.attributes)


def _sensor_choice(state: State | None, saved: bool) -> dict | None:
    if rates := _rates_ok(state):
        return {"format": "table" if isinstance(rates, _Table) else "cbr", "codes": rates.codes}
    return {"format": None, "codes": []} if saved else None


def _runtime(hass: HomeAssistant, item: er.RegistryEntry):
    if (
        item.config_entry_id
        and (entry := hass.config_entries.async_get_entry(item.config_entry_id))
        and entry.domain == item.platform
        and entry.state is ConfigEntryState.LOADED
    ):
        return getattr(entry, "runtime_data", None)
    return None


def _esphome_service_index(
    hass: HomeAssistant,
) -> dict[str, tuple[str, str] | None]:
    index = {}
    for entry in hass.config_entries.async_entries("esphome"):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        runtime = getattr(entry, "runtime_data", None)
        device_name = getattr(getattr(runtime, "device_info", None), "name", None)
        services = getattr(runtime, "services", None)
        if not (device_name and services):
            continue
        prefix = device_name.replace("-", "_")
        for service in services.values():
            if name := getattr(service, "name", None):
                full_name = f"{prefix}_{name}".lower()
                index[full_name] = (
                    None if full_name in index else (entry.entry_id, name)
                )
    return index


def _is_pulsar(runtime) -> bool:
    info = getattr(runtime, "device_info", None)
    return getattr(info, "project_name", None) == "pulsar.satellite"


def _satellite_available(state: State | None, runtime) -> bool:
    return (
        state is not None
        and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
        and bool(getattr(runtime, "available", False))
    )


def profile_device(hass: HomeAssistant, device_id: str) -> str | None:
    """Источник для правил Assist, не для приватных команд станциям."""
    device = dr.async_get(hass).async_get(device_id)
    if not device or device.disabled:
        return None
    # В LLMContext нет satellite_id. Достаточно одного доступного спутника устройства.
    source = None
    for item in er.async_entries_for_device(er.async_get(hass), device_id, include_disabled_entities=False):
        if item.domain != "assist_satellite":
            continue
        state = hass.states.get(item.entity_id)
        if (
            not state or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            or state.attributes.get(ATTR_RESTORED)
        ):
            continue
        if item.platform == "esphome" and _is_pulsar(runtime := _runtime(hass, item)):
            if (
                runtime.main_device_entry_id == device_id
                and runtime.available and runtime.client.is_connected
            ):
                return "pulsar"
            continue
        source = "satellite"
    return source


def _satellite_actions(
    hass: HomeAssistant,
    item: er.RegistryEntry,
    runtime,
    index: dict[str, tuple[str, str] | None],
) -> dict[str, str]:
    if not item.device_id or item.device_id != getattr(
        runtime, "main_device_entry_id", None
    ):
        return {}
    device_name = getattr(getattr(runtime, "device_info", None), "name", None)
    if not device_name:
        return {}
    prefix = device_name.replace("-", "_").lower()
    return {
        action: name
        for action in ("led_show", "clock_show_face")
        if index.get(name := f"{prefix}_{action}") == (item.config_entry_id, action)
        and hass.services.has_service("esphome", name)
    }


def _mac(value: object) -> str | None:
    if isinstance(value, str):
        mac = value.replace(":", "").replace("-", "").lower()
        if (
            re.fullmatch(r"[0-9a-f]{12}", mac)
            and mac != "000000000000"
            and not int(mac[:2], 16) & 1  # Исключает и широковещательный адрес.
        ):
            return mac
    return None


def _player_mac(hass: HomeAssistant, item: er.RegistryEntry) -> str | None:
    runtime = _runtime(hass, item)
    players = getattr(getattr(runtime, "mass", None), "players", None)
    player = players.get(item.unique_id) if players is not None else None
    return _mac(getattr(getattr(player, "device_info", None), "mac_address", None))


def _choices(hass: HomeAssistant, options: dict) -> dict:
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    areas = ar.async_get(hass)
    choices = {key: [] for key in _STATE_FIELDS.values()}
    satellite_ids = set()
    saved_sensor = entity_id(hass, options.get("rates_sensor"))
    for item in registry.entities.values():
        if item.domain == "assist_satellite" and item.device_id:
            satellite_ids.add(item.device_id)
        if item.disabled or not (field := _STATE_FIELDS.get(item.domain)):
            continue
        state = hass.states.get(item.entity_id)
        metadata = {}
        if field == "rates_sensor":
            metadata = _sensor_choice(state, item.entity_id == saved_sensor)
            if metadata is None:
                continue
        elif field == "llm_agent" and item.entity_id != conversation.HOME_ASSISTANT_AGENT:
            selected = agent_apis(hass, item)
            metadata = {
                "platform": item.platform,
                "assist": llm.LLM_API_ASSIST in selected if selected is not None else None,
            }
        device = devices.async_get(item.device_id) if item.device_id else None
        area_id = item.area_id or (device.area_id if device else None)
        area = areas.async_get_area(area_id) if area_id else None
        choices[field].append(
            {
                **metadata,
                "id": item.id,
                "entity_id": item.entity_id,
                "label": _label(
                    item.entity_id,
                    item.name,
                    state.attributes.get(ATTR_FRIENDLY_NAME) if state else None,
                    device.name_by_user if device else None,
                    device.name if device else None,
                    item.original_name,
                ),
                "device_id": item.device_id,
                "area": area.name if area else None,
                "suggested": False,
            }
        )

    for state in hass.states.async_all(_STATE_FIELDS):
        if registry.async_get(state.entity_id):
            continue
        field = _STATE_FIELDS[state.domain]
        metadata = {}
        if field == "rates_sensor":
            metadata = _sensor_choice(state, state.entity_id == saved_sensor)
            if metadata is None:
                continue
        choices[field].append(
            {
                **metadata,
                "id": state.entity_id,
                "entity_id": state.entity_id,
                "label": _label(
                    state.entity_id, state.attributes.get(ATTR_FRIENDLY_NAME)
                ),
                "device_id": None,
                "area": None,
                "suggested": False,
            }
        )
    satellites = []
    for device_id in satellite_ids:
        if source := profile_device(hass, device_id):
            device = devices.async_get(device_id)
            satellites.append({"name": device.name_by_user or device.name or "", "source": source})
    choices["profile_devices"] = sorted(satellites, key=lambda row: (row["name"], row["source"]))
    choices["weather_units"] = UNIT_OPTIONS
    return choices


def snapshot(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    options = entry.options
    settings = {skill: options.get(skill, False) for skill in SKILLS}
    settings.update(
        assistant_profile=options.get("assistant_profile") or assistant_profile_defaults(),
        weather_cities=options.get("weather_cities", False),
        responses={
            key: value
            for key, value in options.get("responses", {}).items()
            if key in SKILLS
        },
        music_setup=dict(options["music_setup"]) if "music_setup" in options else None,
    )
    for key in ("rates_builtin", "rates_quote", *UNIT_OPTIONS):
        settings[key] = options.get(key)
    for domain, key in _STATE_FIELDS.items():
        value = options.get(key)
        settings[key] = _binding(hass, value, domain) or value
    return {
        "entry_id": entry.entry_id,
        "revision": revision(entry),
        "settings": settings,
        "choices": _choices(hass, options),
    }


def validate_template(source: str) -> str:
    if not source.strip():
        return ""
    try:
        return s.TemplateSelector()(source)
    except p.Invalid as err:
        raise SettingsError({"source": "invalid_template"}) from err


def _weather(hass: HomeAssistant, value: str | None) -> str:
    if binding := _binding(hass, value, "weather"):
        return binding
    raise SettingsError({"weather_entity": "invalid_entity"})


def _currency(
    hass: HomeAssistant, source: str, sensor: str | None, agent: str | None, quote: str | None
) -> dict:
    sensor_binding = None if source == "builtin" else _binding(hass, sensor, "sensor")
    agent_binding = _binding(hass, agent, "conversation")
    errors = {}
    if quote is not None:
        if not _CURRENCY_CODE.fullmatch(quote):
            errors["rates_quote"] = "unsupported_quote"
        quote = quote.upper()
    if source == "sensor":
        current = entity_id(hass, sensor_binding)
        rates = _rates_ok(hass.states.get(current) if current else None)
        if rates is None:
            errors["rates_sensor"] = "invalid_rates"
        else:
            default_quote = "RUB" if isinstance(rates, _Rates) else hass.config.currency.upper()
            if (quote or default_quote) not in rates.codes:
                errors["rates_quote"] = "unsupported_quote"
    if agent and not agent_binding:
        errors["llm_agent"] = "invalid_entity"
    if errors:
        raise SettingsError(errors)
    return {
        "rates_builtin": source == "builtin",
        "rates_sensor": sensor_binding,
        "rates_quote": quote,
        "llm_agent": agent_binding,
    }


def _check_enabled(hass: HomeAssistant, options: dict, skill: str) -> None:
    if skill == "weather":
        _weather(hass, options.get("weather_entity"))
    else:
        builtin, sensor = options.get("rates_builtin"), options.get("rates_sensor")
        if builtin is None and not sensor:
            raise SettingsError({"rates_source": "required"})
        if builtin and sensor:
            raise SettingsError({"rates_sensor": "invalid_choice"})
        _currency(
            hass, "builtin" if builtin else "sensor", sensor, options.get("llm_agent"),
            options.get("rates_quote"),
        )


def is_group(hass: HomeAssistant, item: er.RegistryEntry) -> bool:
    return (
        item.domain == "media_player"
        and item.platform == "music_assistant"
        and (state := hass.states.get(item.entity_id)) is not None
        and state.attributes.get("mass_player_type") == "group"
    )


def valid_music_uri(uri: str) -> bool:
    if not URI.fullmatch(uri):
        return False
    decoded = unquote(uri)
    return (
        not decoded.lower().startswith(("file:", "http:", "https:", "ftp:", "ftps:"))
        and decoded.count("://") == 1
        and not any(char in decoded for char in "@?#")
        and bool(decoded.partition("://")[2].strip("/"))
    )


def _music_setup(hass: HomeAssistant, values: dict, previous: dict) -> dict:
    setup = {
        key: value.strip() if isinstance(value, str) else value
        for key, value in values.items()
    }
    if not setup["enabled"] and setup == {**previous, "enabled": False}:
        # Пропавшая группа или второй сервер не должны мешать выключению.
        return setup

    default = setup["default"]
    if default in ("wave", "favorites") and not setup[default]:
        raise SettingsError({"default": "invalid_choice"})
    servers = hass.config_entries.async_loaded_entries("music_assistant")
    for key in ("wave", "favorites", "default"):
        uri = setup[key]
        owner = f"{key}_server"
        if uri is None or (key == "default" and uri in ("resume", "wave", "favorites")):
            setup[owner] = None
            continue
        if not valid_music_uri(uri):
            raise SettingsError({key: "invalid_uri"})
        if setup["enabled"] and len(servers) > 1:
            raise SettingsError({key: "multiple_servers"})
        # Один и тот же library:// URI в двух библиотеках обозначает разные плейлисты.
        if not any(server.entry_id == setup[owner] for server in servers):
            if setup["enabled"] or uri != previous.get(key) or setup[owner] != previous.get(owner):
                raise SettingsError({key: "reselect_playlist"})

    group = setup["everywhere"]
    if group is not None:
        if not default:
            raise SettingsError({"everywhere": "invalid_choice"})
        item = entry_for(hass, group)
        if not item or item.id != group or item.disabled or not is_group(hass, item):
            raise SettingsError({"everywhere": "invalid_entity"})
    return setup


def apply_change(
    hass: HomeAssistant, entry: ConfigEntry, action: str, values: dict
) -> dict:
    """Вернуть новые options, не меняя запись и её вложенные объекты."""
    schema = _SCHEMAS.get(action)
    if schema is None:
        raise SettingsError({"base": "invalid_choice"})
    try:
        values = schema(values)
    except p.Invalid as err:
        raise SettingsError(
            {
                issue.path[0] if issue.path else "base": (
                    "required"
                    if issue.path and issue.path[0] not in values
                    else "invalid_choice"
                )
                for issue in getattr(err, "errors", (err,))
            }
        ) from err

    options = dict(entry.options)
    if action == "assistant_profile":
        previous = options.get(action, {}).get("agents", {})
        for key, mode in values["agents"].items():
            # Исчезнувшее назначение можно сохранить без изменений или снять.
            if previous.get(key) == mode:
                continue
            item = entry_for(hass, key)
            if (
                item is None or item.id != key or item.disabled
                or item.domain != conversation.DOMAIN
                or item.entity_id == conversation.HOME_ASSISTANT_AGENT
            ):
                raise SettingsError({"agents": "invalid_entity"})
        if values == assistant_profile_defaults():
            options.pop(action, None)
        else:
            options[action] = values
    elif action == "music_setup":
        options["music_setup"] = _music_setup(
            hass, values, options.get("music_setup", {})
        )
    elif action == "weather":
        options.update(
            weather=True, weather_entity=_weather(hass, values["weather_entity"])
        )
        if "weather_cities" in values:
            options["weather_cities"] = values["weather_cities"]
        for key in UNIT_OPTIONS:
            if key in values:
                if values[key] is None:
                    options.pop(key, None)
                else:
                    options[key] = values[key]
    elif action == "currency":
        options.update(
            currency=True,
            **_currency(
                hass,
                values["rates_source"],
                values.get("rates_sensor"),
                values.get("llm_agent"),
                values.get("rates_quote", options.get("rates_quote")),
            ),
        )
    elif action == "enabled":
        skill = values["skill"]
        if values["enabled"]:
            _check_enabled(hass, options, skill)
        options[skill] = values["enabled"]

    if action in SKILLS and "source" in values:
        responses = options.get("responses", {})
        if source := validate_template(values["source"]):
            options["responses"] = {**responses, action: source}
        elif action in responses:
            options["responses"] = {
                key: value for key, value in responses.items() if key != action
            }
    return options
