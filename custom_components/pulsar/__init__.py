"""Голосовые навыки pulsar для Home Assistant."""

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers.template import Template
from homeassistant.loader import async_get_integration
from packaging.version import Version

from .city_weather import CityWeather
from .const import DOMAIN, NAME, NOTIFIED_VERSION, RELEASES
from .currency import RatesSource
from .language import PACKS, language_code
from .music_setup import MusicSetup
from .panel import async_register_panel
from .sentences import register
from .skill_tools import TOOLS, async_skill_query
from .skills import SKILLS, with_response


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    for operation, tool in TOOLS.items():
        hass.services.async_register(
            DOMAIN,
            operation,
            async_skill_query,
            schema=tool.parameters,
            supports_response=SupportsResponse.ONLY,
        )
    await async_register_panel(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.minor_version < 2:
        # Старые привязки и разрешения не включают автоматический выбор или доступ ИИ.
        options = dict(entry.options)
        for key in (
            "music", "stations", "presets", "default_preset", "music_llm", "visual_feedback"
        ):
            options.pop(key, None)
        if "music" in options.get("responses", {}):
            responses = dict(options.pop("responses"))
            del responses["music"]
            if responses:
                options["responses"] = responses
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # HA меняет options до перезагрузки. Старый источник нельзя читать с новыми правами.
    entry.runtime_data = {"options": entry.options}
    skills = []
    for name, skill in SKILLS.items():
        if not entry.options.get(name):
            continue
        if name == "currency":
            entry.runtime_data["rates"] = RatesSource(hass, entry)
        elif name == "weather" and entry.options.get("weather_cities"):
            entry.runtime_data["cities"] = CityWeather(hass)
        handler = await skill.load(hass, entry)
        if source := entry.options.get("responses", {}).get(name):
            handler = with_response(handler, Template(source, hass))
        skills.append((skill.phrases, handler))
    if (options := entry.options.get("music_setup", {})).get("enabled"):
        music = entry.runtime_data["music_setup"] = MusicSetup(hass, options)
        music.subscribe(entry)
        skills.append((music.shortcuts(), music.async_shortcut))
    register(hass, entry, skills)
    await async_notify_version(hass, entry)
    return True


async def async_notify_version(hass: HomeAssistant, entry: ConfigEntry) -> None:
    version = (await async_get_integration(hass, DOMAIN)).version
    previous = entry.data.get(NOTIFIED_VERSION)
    if previous is not None:
        if Version(version) <= Version(previous):
            return
        installed, settings, changes = PACKS[language_code(hass.config.language)].NOTICE
        persistent_notification.async_create(
            hass,
            f"{installed} {version}. [{settings}](/{DOMAIN})"
            f" · [{changes}]({RELEASES}{version})",
            title=f"{NAME} {version}",
            notification_id=f"{DOMAIN}_update_{version}",
        )
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, NOTIFIED_VERSION: version}
    )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Подписки и фоновые задачи выгружает ConfigEntry.
    return True
