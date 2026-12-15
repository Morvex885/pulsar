"""Соответствие записи Music Assistant её встроенному MCP в Home Assistant."""

from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from yarl import URL

from .music import MA

_SERVER_NAME = "Music Assistant"
_TOOL_NAMES = {"get_players", "get_queue", "play", "search_music"}


@dataclass(frozen=True, slots=True)
class MusicMCP:
    name: str
    api_id: str
    available: bool
    _entry: ConfigEntry = field(repr=False)


def loaded_servers(hass: HomeAssistant) -> list[ConfigEntry]:
    return hass.config_entries.async_loaded_entries(MA)


def music_mcp_apis(hass: HomeAssistant) -> list[MusicMCP]:
    registered = {api.id for api in llm.async_get_apis(hass)}
    apis = []
    for entry in hass.config_entries.async_entries("mcp", include_ignore=False):
        if entry.data.get("server_name") != _SERVER_NAME:
            continue
        api_id = f"mcp-{entry.data.get('slug', entry.entry_id)}"
        available = entry.state is ConfigEntryState.LOADED and api_id in registered
        apis.append(MusicMCP(entry.title, api_id, available, entry))
    return apis


def _configured_servers(hass: HomeAssistant) -> list[ConfigEntry]:
    return hass.config_entries.async_entries(
        MA, include_ignore=False, include_disabled=False
    )


def _same_server(ma: ConfigEntry, mcp: ConfigEntry) -> bool:
    try:
        ma_url = URL(ma.data.get(CONF_URL, ""))
        mcp_url = URL(mcp.data.get(CONF_URL, ""))
        if ma_url.scheme not in ("http", "https") or not ma_url.host:
            return False
        if mcp_url.scheme not in ("http", "https") or not mcp_url.host:
            return False
        if (
            ma_url.origin() == mcp_url.origin()
            and mcp_url.path.rstrip("/") == ma_url.path.rstrip("/") + "/mcp"
        ):
            return True
    except ValueError:
        return False
    # В объявлениях Supervisor обе записи используют hostname приложения.
    # У MCP может быть приватный путь, а slug хранится только в его записи.
    slug = mcp.data.get("slug")
    return bool(
        slug
        and ma_url.host == mcp_url.host
        and ma_url.host.replace("_", "-") == slug.replace("_", "-")
        and (mcp_url.path == "/mcp" or mcp_url.path.startswith("/mcp/"))
    )


def matching_music_mcp(
    hass: HomeAssistant, apis: list[MusicMCP], *, player_entry_id: str | None = None
) -> MusicMCP | None:
    servers = _configured_servers(hass)
    if len(servers) != 1:
        return None
    (ma,) = servers
    if ma.state is not ConfigEntryState.LOADED or (
        player_entry_id is not None and player_entry_id != ma.entry_id
    ):
        return None
    available = [api for api in apis if api.available]
    if len(available) == 1 and _same_server(ma, available[0]._entry):
        return available[0]
    return None


def music_mcp_ambiguous(hass: HomeAssistant, apis: list[MusicMCP]) -> bool:
    servers = _configured_servers(hass)
    if len(servers) > 1:
        return True
    available = [api for api in apis if api.available]
    if len(available) > 1:
        return True
    if servers and available:
        return not _same_server(servers[0], available[0]._entry)
    return len(apis) > 1


def has_music_tools(api: llm.APIInstance) -> bool:
    names = {tool.name for tool in api.tools}
    for name in names:
        namespace, _, tool = name.partition("__")
        if tool == "get_players" and (
            namespace == "music-assistant" or namespace.startswith("music-assistant-")
        ) and all(f"{namespace}__{required}" in names for required in _TOOL_NAMES):
            return True
    return False
