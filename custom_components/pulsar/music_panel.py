"""Диагностика мастера музыки без выполнения голосовых запросов."""

from homeassistant.components import conversation
from homeassistant.components.homeassistant.const import DATA_EXPOSED_ENTITIES
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, llm

from .music_mcp import (
    MusicMCP,
    has_music_tools,
    loaded_servers,
    music_mcp_apis,
    music_mcp_ambiguous,
)
from .music_setup import group_status, speakers
from .sentences import async_action
from .settings import valid_music_uri

PLAYLIST_LIMIT = 25
_KNOWN_AGENTS = {"open_router", "llama_cpp", "openai_conversation", "ollama"}


def _agent_apis(hass: HomeAssistant, item: er.RegistryEntry) -> set[str] | None:
    if item.platform not in _KNOWN_AGENTS:
        return None
    entry = hass.config_entries.async_get_entry(item.config_entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        return None
    subentry = entry.subentries.get(item.config_subentry_id)
    if subentry is None or subentry.subentry_type != "conversation":
        return None
    # Эти платформы читают именно данные подзаписи; отсутствие ключа там
    # означает, что агент не выбрал ни одного набора инструментов HA.
    selected = subentry.data.get(CONF_LLM_HASS_API)
    if selected is None:
        return set()
    if isinstance(selected, str):
        return {selected}
    if isinstance(selected, list) and all(isinstance(api, str) for api in selected):
        return set(selected)
    return None


async def _agent_status(
    hass: HomeAssistant, pipeline, apis: list[MusicMCP], context: Context
) -> dict:
    result = {
        "name": None,
        "platform": None,
        "control": False,
        "assist": None,
        "ma_tools": None,
        "ambiguous": music_mcp_ambiguous(hass, apis),
    }
    if not pipeline or not (engine := pipeline.conversation_engine):
        return result
    state = hass.states.get(engine)
    if state is not None:
        result["control"] = bool(
            state.attributes.get("supported_features", 0)
            & conversation.ConversationEntityFeature.CONTROL
        )
    item = er.async_get(hass).async_get(engine)
    if item is None:
        if engine == conversation.HOME_ASSISTANT_AGENT:
            result.update(
                name="Home Assistant", platform="homeassistant", assist=False, ma_tools=False
            )
        elif entry := hass.config_entries.async_get_entry(engine):
            result.update(name=entry.title, platform=entry.domain)
        return result
    result.update(
        name=state.name if state is not None else er.async_get_full_entity_name(hass, item),
        platform=item.platform,
    )
    if (selected := _agent_apis(hass, item)) is None:
        return result
    result["assist"] = llm.LLM_API_ASSIST in selected
    result["ma_tools"] = False
    llm_context = llm.LLMContext(
        platform=item.platform,
        context=context,
        language=pipeline.conversation_language,
        assistant=conversation.DOMAIN,
        device_id=None,
        agent_id=engine,
    )
    for api in apis:
        if not api.available or api.api_id not in selected:
            continue
        try:
            instance = await llm.async_get_api(hass, api.api_id, llm_context)
        except HomeAssistantError:
            continue
        if has_music_tools(instance):
            result["ma_tools"] = True
            break
    return result


def _pipelines(hass: HomeAssistant, pipeline_id: str | None):
    if "assist_pipeline" not in hass.config.components:
        return [], None
    from homeassistant.components.assist_pipeline.pipeline import (
        PipelineNotFound,
        async_get_pipeline,
        async_get_pipelines,
    )

    pipelines = async_get_pipelines(hass)
    if pipeline_id is not None:
        return pipelines, next((p for p in pipelines if p.id == pipeline_id), None)
    if not pipelines:
        return pipelines, None
    try:
        return pipelines, async_get_pipeline(hass)
    except PipelineNotFound:
        return pipelines, None


def _speaker_status(hass: HomeAssistant) -> list[dict]:
    registry = er.async_get(hass)
    exposure = hass.data.get(DATA_EXPOSED_ENTITIES)
    rows = speakers(hass)
    for row in rows:
        row["candidates"] = [
            {
                "id": item.id,
                "label": er.async_get_full_entity_name(hass, item),
                "device_id": item.device_id,
            }
            for id_ in row["candidates"]
            if (item := registry.async_get(id_)) is not None
        ]
        row["exposed"] = bool(
            row["player"]
            and (player := registry.async_get(row["player"]))
            and exposure is not None
            and exposure.async_get_should_expose(conversation.DOMAIN, player.entity_id)
        )
        if row["status"] == "ready" and not row["exposed"]:
            row["status"] = "not_exposed"
    return rows


def _groups(hass: HomeAssistant) -> list[dict]:
    return [
        {
            "id": item.id,
            "label": er.async_get_full_entity_name(hass, item),
            "available": status == "ready",
        }
        for item in er.async_get(hass).entities.values()
        if (status := group_status(hass, item)) != "no_group"
    ]


async def async_music_status(
    hass: HomeAssistant, pipeline_id: str | None, context: Context
) -> dict | None:
    pipelines, pipeline = _pipelines(hass, pipeline_id)
    if pipeline_id is not None and pipeline is None:
        return None
    servers = loaded_servers(hass)
    apis = music_mcp_apis(hass)
    return {
        "servers": [{"entry_id": entry.entry_id, "title": entry.title} for entry in servers],
        "groups": _groups(hass),
        "speakers": _speaker_status(hass),
        "pipelines": [
            {"id": p.id, "name": p.name, "conversation_engine": p.conversation_engine}
            for p in pipelines
        ],
        "pipeline_id": pipeline.id if pipeline is not None else None,
        "agent": await _agent_status(hass, pipeline, apis, context),
        "mcp": [{"name": api.name, "available": api.available} for api in apis],
    }


async def async_music_playlists(
    hass: HomeAssistant, server: str, search: str, offset: int, context: Context
) -> dict:
    data = {
        "config_entry_id": server,
        "media_type": "playlist",
        "limit": PLAYLIST_LIMIT,
        "offset": offset,
    }
    if search := search.strip():
        data["search"] = search
    response = await async_action(
        hass, "music_assistant", "get_library", data, context, response=True
    )
    items = response["items"]
    return {
        "items": [
            {"name": item["name"], "uri": uri}
            for item in items
            if valid_music_uri(uri := item["uri"].strip())
        ],
        "next_offset": offset + PLAYLIST_LIMIT if len(items) == PLAYLIST_LIMIT else None,
    }
