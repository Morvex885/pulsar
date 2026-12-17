"""Инструменты навыков и музыкальная подсказка для штатного Assist."""

import json

from homeassistant.components import conversation
from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import llm
from homeassistant.util.async_ import create_eager_task

from .const import DOMAIN, entry_for
from .language import PACKS, language_code
from .music_mcp import agent_apis, matching_music_mcp, music_mcp_apis
from .music_setup import resolve_player
from .sentences import async_can_read
from .skill_tools import available_tools, instructions


def music_prompt(
    language: str, name: str | None = None, player_id: str | None = None
) -> str:
    prompts = PACKS[language_code(language)].PROMPTS
    if not name or not player_id:
        return prompts["music_ask"]
    target = json.dumps({"name": name, "player_id": player_id}, ensure_ascii=False)
    return f"{prompts['music_heading']}{target}\n{prompts['music_use']} {prompts['music_confirm']}"


def _can_read_player(hass: HomeAssistant, context: Context | None, entity: str) -> bool:
    if context is None or context.user_id is None:
        return True
    # Платформа LLM синхронна, а HA получает пользователя из памяти.
    # Если вызову потребуется ожидание, не раскрываем данные плеера.
    check = create_eager_task(async_can_read(hass, context, entity))
    if not check.done():
        check.cancel()
        return False
    return check.result()


def _music_context(
    hass: HomeAssistant, llm_context: llm.LLMContext, language: str
) -> LLMTools | None:
    if llm_context.assistant != conversation.DOMAIN:
        return None

    enabled = any(
        entry.state is ConfigEntryState.LOADED
        and (music := entry.runtime_data.get("music_setup")) is not None
        and music.current()
        and music.options.get("agent_context")
        for entry in hass.config_entries.async_entries(
            DOMAIN, include_ignore=False, include_disabled=False
        )
    )
    if not enabled:
        return None

    if (
        (agent := entry_for(hass, llm_context.agent_id)) is None
        or agent.domain != conversation.DOMAIN
        or agent.platform != llm_context.platform
        or agent.disabled
        or not (selected := agent_apis(hass, agent))
        or llm.LLM_API_ASSIST not in selected
        or (match := matching_music_mcp(hass, music_mcp_apis(hass))) is None
    ):
        return None

    mcp, server_entry_id = match
    if mcp.api_id not in selected:
        return None

    result = resolve_player(hass, llm_context.device_id)
    if (
        result["status"] == "ready"
        and (player := entry_for(hass, result["player"])) is not None
        and player.config_entry_id == server_entry_id
        and player.device_id
        and (device := dr.async_get(hass).async_get(player.device_id)) is not None
        and not device.disabled
        and async_should_expose(hass, llm_context.assistant, player.entity_id)
        and _can_read_player(hass, llm_context.context, player.entity_id)
    ):
        return LLMTools(
            tools=[], prompt=music_prompt(language, device.name, player.unique_id)
        )
    return LLMTools(tools=[], prompt=music_prompt(language))


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext, api_id: str
) -> LLMTools | None:
    if api_id != llm.LLM_API_ASSIST:
        return None
    language = language_code(llm_context.language)
    music = _music_context(hass, llm_context, language)
    tools = available_tools(hass, llm_context.assistant)
    if not tools:
        return music
    prompts = (music.prompt if music else None, instructions(tools, language))
    return LLMTools(tools=tools, prompt="\n".join(filter(None, prompts)))
