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
from .music_mcp import loaded_servers
from .music_panel import async_music_playlists, async_music_status, validate_profile_music
from .settings import SettingsError, apply_change, revision, snapshot, validate_template
from .skill_tools import async_agent_guide, available_tools
from .skills import SKILLS, render_response
from .speaker_api import SpeakerError
from .voice import VoiceError, async_start_voice, async_voice_status

_LOGGER = logging.getLogger(__name__)
_FRONTEND = Path(__file__).parent / "frontend"
_SAVING = f"{DOMAIN}_panel_saving"
_NULLABLE_TEXT = p.Any(None, str)
_PROFILE_ACCOUNT = {p.Optional(key): _NULLABLE_TEXT for key in ("server", "username")}
_PROFILE_MUSIC = p.Schema({
    **_PROFILE_ACCOUNT,
    **{p.Optional(key): _NULLABLE_TEXT for slot in ("wave", "favorites", "default")
       for key in (slot, f"{slot}_server")},
})
_SPEAKER_ACTIONS = {
    "begin": p.Schema({p.Required("station"): str, p.Optional("name"): str}),
    "cancel": p.Schema({p.Required("station"): str, p.Required("session"): str}),
    "rename": p.Schema({p.Required("id"): str, p.Required("name"): str}),
    "rerecord": p.Schema({p.Required("id"): str}),
    "delete": p.Schema({p.Required("id"): str}),
    "delete_conflict": p.Schema({
        p.Required("id"): str, p.Required("name"): str,
        p.Required("profile_revision"): p.All(int, p.Range(min=1)),
    }),
    "sharing": p.Schema({
        p.Required("id"): str, p.Required("sharing"): p.In(("inherit", "always", "never")),
    }),
    "defaults": p.Schema({p.Required("share_default"): bool, p.Required("llm_enabled"): bool}),
    "music": p.Schema({p.Required("id"): str, p.Required("music"): _PROFILE_MUSIC}),
}
_SPEAKER_ERRORS = frozenset({
    "unsupported", "busy", "invalid", "conflict", "not_found", "unavailable",
    "encryption_required", "storage", "stale", "tts", "timeout", "already_saved",
})


def _build_id() -> str:
    digest = hashlib.sha256()
    for name in (
        "panel.js", "elements.js", "editors.js", "music-setup.js", "speakers.js",
        "voice.js", "panel.css",
    ):
        digest.update((_FRONTEND / name).read_bytes())
    return digest.hexdigest()[:16]


def _private_speaker_log(record: logging.LogRecord) -> bool:
    # Последний аргумент — кадр, в том числе при переполнении очереди и после закрытия.
    if not isinstance(record.args, tuple) or not record.args:
        return True
    data = record.args[-1]
    if isinstance(data, bytes):
        if b'"share_default":' in data and b'"llm_enabled":' in data and b'"profiles":' in data:
            record.args = (*record.args[:-1], "[pulsar/speaker_status]")
    elif isinstance(data, (dict, list)):
        messages = data if isinstance(data, list) else (data,)
        for msg in messages:
            if isinstance(msg, dict) and msg.get("type") in (
                "pulsar/speaker_change", "pulsar/speaker_token",
            ):
                record.args = (*record.args[:-1], f"[{msg['type']}]")
                break
    return True


async def async_register_panel(hass: HomeAssistant) -> None:
    logging.getLogger("homeassistant.components.websocket_api.http.connection").addFilter(_private_speaker_log)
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
        _speaker_status,
        _speaker_change,
        _speaker_token,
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


async def _speaker_response(hass, connection, msg, operation, *args):
    if not (entry := _entry(hass, connection, msg)):
        return
    speakers = entry.runtime_data.get("speakers")
    try:
        if speakers is None:
            raise SpeakerError("unavailable")
        snapshot = await getattr(speakers, operation)(*args)
        if (
            hass.config_entries.async_get_entry(entry.entry_id) is not entry
            or entry.state is not ConfigEntryState.LOADED
            or entry.runtime_data.get("speakers") is not speakers
        ):
            raise SpeakerError("stale")
    except SpeakerError as err:
        code = err.code if err.code in _SPEAKER_ERRORS else "unavailable"
        key = "token_invalid" if operation == "token" and code == "invalid" else code
        connection.send_error(msg["id"], code, message(hass, f"speaker_error_{key}"))
        return
    connection.send_result(msg["id"], {
        **snapshot,
        "servers": [
            {"entry_id": server.entry_id, "title": server.title}
            for server in loaded_servers(hass) if not server.disabled_by
        ],
    })


@websocket_api.websocket_command(
    {p.Required("type"): f"{DOMAIN}/speaker_status", p.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def _speaker_status(hass, connection, msg):
    await _speaker_response(hass, connection, msg, "status")


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/speaker_change",
        p.Required("entry_id"): str,
        p.Required("revision"): p.All(int, p.Range(min=0)),
        p.Required("action"): p.In(tuple(_SPEAKER_ACTIONS)),
        p.Required("values"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _speaker_change(hass, connection, msg):
    try:
        if type(msg["revision"]) is not int:
            raise p.Invalid("Expected integer revision")
        values = _SPEAKER_ACTIONS[msg["action"]](msg["values"])
        if msg["action"] == "delete_conflict" and type(values["profile_revision"]) is not int:
            raise p.Invalid("Expected integer profile revision")
    except p.Invalid:
        connection.send_error(msg["id"], "invalid_format", message(hass, "speaker_error_invalid"))
        return
    await _speaker_response(hass, connection, msg, "change", msg["revision"], msg["action"], values)


@websocket_api.websocket_command(
    {
        p.Required("type"): f"{DOMAIN}/speaker_token",
        p.Required("entry_id"): str,
        p.Required("revision"): p.All(int, p.Range(min=0)),
        p.Required("profile_id"): str,
        p.Required("token"): p.Any(None, p.All(str, p.Length(min=1, max=8192))),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _speaker_token(hass, connection, msg):
    if type(msg["revision"]) is not int:
        connection.send_error(msg["id"], "invalid_format", message(hass, "speaker_error_invalid"))
        return
    await _speaker_response(
        hass, connection, msg, "token", msg["revision"], msg["profile_id"], msg["token"]
    )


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
        p.Optional("profile_id"): str,
        p.Optional("account"): p.Schema(_PROFILE_ACCOUNT),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _music_playlists(hass, connection, msg):
    offset = msg["offset"]
    if type(offset) is not int or offset < 0:
        connection.send_error(msg["id"], "invalid_format", message(hass, "playlist_offset"))
        return
    if not (entry := _entry(hass, connection, msg)):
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

    profile_id = msg.get("profile_id")
    speakers = entry.runtime_data.get("speakers")
    profile = None
    music = None
    username = None
    if profile_id is not None:
        profile = speakers and speakers.profiles.get(profile_id)
        if not profile:
            connection.send_error(msg["id"], "not_found", message(hass, "speaker_error_not_found"))
            return
        music = profile["music"]
        try:
            account = validate_profile_music(hass, msg.get("account", {
                "server": music.get("server"), "username": music.get("username"),
            }))
            if account.get("server") != server.entry_id:
                raise SpeakerError("invalid")
        except SpeakerError:
            connection.send_error(msg["id"], "invalid_format", message(hass, "speaker_error_invalid"))
            return
        username = account.get("username")
    elif "account" in msg:
        connection.send_error(msg["id"], "invalid_format", message(hass, "speaker_error_invalid"))
        return

    from music_assistant_models.errors import MusicAssistantError

    try:
        playlists = await async_music_playlists(
            hass, server.entry_id, msg["search"], offset, connection.context(msg),
            username=username,
        )
    except (HomeAssistantError, MusicAssistantError, ClientError, OSError):
        connection.send_error(msg["id"], "playlist_failed", message(hass, "playlist_failed"))
    else:
        if profile is not None and (
            hass.config_entries.async_get_entry(entry.entry_id) is not entry
            or entry.state is not ConfigEntryState.LOADED
            or entry.runtime_data.get("speakers") is not speakers
            or not (current := speakers.profiles.get(profile_id))
            or current["music"] != music
            or hass.config_entries.async_get_entry(server.entry_id) is not server
            or server.state is not ConfigEntryState.LOADED
            or server.disabled_by
        ):
            connection.send_error(msg["id"], "stale", message(hass, "speaker_error_stale"))
            return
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
