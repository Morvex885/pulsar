"""Панель настройки Pulsar для администраторов HA."""

import hashlib
import logging
from pathlib import Path

from aiohttp import ClientError
import probatio as p
from homeassistant.components import conversation, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers.template import Template

from .const import DOMAIN
from .language import PACKS, message, translation_errors
from .llm import _profile_text
from .music import MA
from .music_panel import async_music_playlists, async_music_status
from .settings import SettingsError, apply_change, revision, snapshot, validate_template
from .skill_tools import async_agent_guide, available_tools
from .skills import SKILLS, render_response
from .voice import VoiceError, async_start_voice, async_voice_status

_LOGGER = logging.getLogger(__name__)
_FRONTEND = Path(__file__).parent / "frontend"
_SAVING = f"{DOMAIN}_panel_saving"


def _build_id() -> str:
    digest = hashlib.sha256()
    for name in ("panel.js", "elements.js", "editors.js", "music-setup.js", "voice.js", "panel.css"):
        digest.update((_FRONTEND / name).read_bytes())
    return digest.hexdigest()[:16]


async def async_register_panel(hass: HomeAssistant) -> None:
    for handler in (
        _get,
        _save,
        _preview,
        _assistant_profile_preview,
        _agent_guide,
        _voice_status,
        _voice_install,
        _voice_remove,
        _music_status,
        _music_playlists,
    ):
        websocket_api.async_register_command(hass, handler)
    build = await hass.async_add_executor_job(_build_id)
    url = f"/api/{DOMAIN}/static/{build}"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(url, str(_FRONTEND), cache_headers=True)]
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=DOMAIN,
        config_panel_domain=DOMAIN,
        config={
            "languages": list(PACKS),
            "translation_errors": translation_errors(hass),
        },
        webcomponent_name="pulsar-panel",
        module_url=f"{url}/panel.js",
        embed_iframe=False,
        require_admin=True,
    )


def _entry(hass: HomeAssistant, connection, msg: dict) -> ConfigEntry | None:
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    if not entries:
        connection.send_error(msg["id"], "not_found", message(hass, "entry_missing"))
    elif len(entries) != 1:
        connection.send_error(msg["id"], "conflict", message(hass, "entry_ambiguous"))
    else:
        entry = entries[0]
        if msg.get("entry_id", entry.entry_id) != entry.entry_id:
            foreign = hass.config_entries.async_get_entry(msg["entry_id"])
            connection.send_error(
                msg["id"], "not_found" if foreign else "conflict",
                message(hass, "entry_mismatch"),
            )
        elif entry.disabled_by or entry.state is not ConfigEntryState.LOADED:
            connection.send_error(msg["id"], "not_ready", message(hass, "entry_not_loaded"))
        else:
            return entry
    return None


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/agent_guide",
        p.Required("entry_id"): str,
        p.Required("skill"): p.In(tuple(SKILLS)),
        p.Required("language"): p.In(tuple(PACKS)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _agent_guide(hass, connection, msg):
    if entry := _entry(hass, connection, msg):
        result = await async_agent_guide(hass, entry, msg["skill"], msg["language"])
        connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    p.Required("type"): f"{DOMAIN}/assistant_profile_preview",
    p.Required("entry_id"): str,
    p.Required("language"): p.In(tuple(PACKS)),
    p.Required("voice"): bool,
})
@websocket_api.require_admin
@callback
def _assistant_profile_preview(hass, connection, msg):
    if not _entry(hass, connection, msg):
        return
    tools = available_tools(hass, conversation.DOMAIN)
    text = _profile_text(
        msg["language"], voice=msg["voice"], operations={tool.operation for tool in tools}
    )
    connection.send_result(msg["id"], {"text": text})


@websocket_api.websocket_command(
    {p.Required("type"): f"{DOMAIN}/get", p.Optional("entry_id"): str}
)
@websocket_api.require_admin
@callback
def _get(hass, connection, msg):
    if entry := _entry(hass, connection, msg):
        connection.send_result(msg["id"], snapshot(hass, entry))


@websocket_api.websocket_command(
    {p.Required("type"): f"{DOMAIN}/voice_status", p.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def _voice_status(hass, connection, msg):
    if entry := _entry(hass, connection, msg):
        connection.send_result(msg["id"], await async_voice_status(hass, entry))


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/music_status",
        p.Required("entry_id"): str,
        p.Optional("pipeline_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _music_status(hass, connection, msg):
    if not _entry(hass, connection, msg):
        return
    status = await async_music_status(hass, msg.get("pipeline_id"), connection.context(msg))
    if status is None:
        connection.send_error(
            msg["id"], "pipeline_not_found", message(hass, "pipeline_missing")
        )
    else:
        connection.send_result(msg["id"], status)


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/music_playlists",
        p.Required("entry_id"): str,
        p.Required("server"): str,
        p.Required("search"): p.All(str, p.Length(max=128)),
        p.Required("offset"): object,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _music_playlists(hass, connection, msg):
    offset = msg["offset"]
    if type(offset) is not int or offset < 0:
        connection.send_error(msg["id"], "invalid_format", message(hass, "playlist_offset"))
        return
    if not _entry(hass, connection, msg):
        return
    server = hass.config_entries.async_get_entry(msg["server"])
    if (
        server is None or server.domain != MA or server.disabled_by
        or server.state is not ConfigEntryState.LOADED
    ):
        connection.send_error(
            msg["id"], "server_unavailable", message(hass, "music_server_unavailable")
        )
        return

    from music_assistant_models.errors import MusicAssistantError

    try:
        playlists = await async_music_playlists(
            hass, server.entry_id, msg["search"], offset, connection.context(msg)
        )
    except (HomeAssistantError, MusicAssistantError, ClientError, OSError):
        connection.send_error(msg["id"], "playlist_failed", message(hass, "playlist_failed"))
    else:
        connection.send_result(msg["id"], playlists)


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/voice_install",
        p.Required("entry_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _voice_install(hass, connection, msg):
    await _voice_action(hass, connection, msg, "install")


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/voice_remove",
        p.Required("entry_id"): str,
        p.Required("target"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _voice_remove(hass, connection, msg):
    await _voice_action(hass, connection, msg, "remove")


async def _voice_action(hass, connection, msg, action):
    if not (entry := _entry(hass, connection, msg)):
        return
    if _SAVING in hass.data:
        connection.send_error(msg["id"], "conflict", message(hass, "settings_applying"))
        return
    try:
        status = await async_start_voice(hass, entry, action, msg.get("target"))
    except VoiceError as err:
        connection.send_error(msg["id"], str(err), message(hass, "voice_failed"))
        return
    connection.send_result(msg["id"], status)


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/save",
        p.Required("entry_id"): str,
        p.Required("revision"): str,
        p.Required("action"): str,
        p.Required("values"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _save(hass, connection, msg):
    if not (entry := _entry(hass, connection, msg)):
        return
    voice = entry.runtime_data.get("voice")
    if _SAVING in hass.data or (voice and voice.task):
        connection.send_error(msg["id"], "conflict", message(hass, "operation_active"))
        return
    # До записи не отдаём управление циклу HA: другая вкладка не вклинится.
    if revision(entry) != msg["revision"]:
        connection.send_error(msg["id"], "conflict", message(hass, "settings_changed"))
        return
    try:
        options = apply_change(hass, entry, msg["action"], msg["values"])
    except SettingsError as err:
        connection.send_result(msg["id"], {"errors": err.errors})
        return
    applied = True
    if hass.config_entries.async_update_entry(entry, options=options):
        # Перезагрузка заменяет runtime_data, поэтому флаг живёт в hass.data.
        hass.data[_SAVING] = True
        try:
            applied = await hass.config_entries.async_reload(entry.entry_id)
        except Exception:  # Перезагрузка сторонних платформ не отменяет запись options.
            _LOGGER.exception("%s", message(hass, "settings_apply_failed"))
            applied = False
        finally:
            del hass.data[_SAVING]
        applied = applied and entry.state is ConfigEntryState.LOADED
        if hass.config_entries.async_get_entry(entry.entry_id) is not entry:
            connection.send_error(msg["id"], "conflict", message(hass, "entry_replaced"))
            return
    connection.send_result(
        msg["id"], {"applied": applied, "snapshot": snapshot(hass, entry)}
    )


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/preview",
        p.Required("entry_id"): str,
        p.Required("language"): p.In(tuple(PACKS)),
        p.Required("skill"): p.In(SKILLS),
        p.Required("source"): str,
    }
)
@websocket_api.require_admin
@callback
def _preview(hass, connection, msg):
    if not _entry(hass, connection, msg):
        return
    language, source = msg["language"], msg["source"]
    sentence, answer = PACKS[language].EXAMPLES[msg["skill"]]
    try:
        if source.strip():
            validate_template(source)
            answer = render_response(Template(source, hass), answer, sentence, language)
    except SettingsError as err:
        connection.send_result(msg["id"], {"errors": err.errors})
    except TemplateError:
        connection.send_result(msg["id"], {"errors": {"source": "preview_error"}})
    else:
        connection.send_result(msg["id"], {"text": answer})
