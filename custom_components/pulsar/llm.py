"""Инструменты и инструкции Pulsar для штатного Assist."""

import json

import probatio as p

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
from .settings import assistant_profile_defaults, profile_device
from .skill_tools import _loaded, available_tools, instructions
from .speaker_api import current_profile, stations


def _consent(hass):
    if (entry := _loaded(hass)) and (speakers := entry.runtime_data.get("speakers")):
        if speakers.llm_enabled:
            return speakers
    return None


class CurrentSpeaker(llm.Tool):
    integration = DOMAIN
    name = "pulsar__current_speaker"
    parameters = p.Schema({})
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    def __init__(self, speakers, description):
        self._speakers = speakers
        self.description = description

    async def async_call(self, hass, tool_input, llm_context):
        denied = llm.ToolResult(data={"error": "not_available"}, error=True)
        if (
            _consent(hass) is not self._speakers
            or llm_context.assistant != conversation.DOMAIN
            or tool_input.tool_args
        ):
            return denied
        device, context = llm_context.device_id, llm_context.context
        station = stations(hass).get(device)
        if not station or not context:
            return llm.ToolResult(data={"name": None})
        satellite = station["satellite_id"]
        if not await async_can_read(hass, context, satellite):
            return denied
        profile = await current_profile(hass, satellite, device, context)
        if _consent(hass) is not self._speakers:
            return denied
        if profile and self._speakers.allows(profile["profile_id"], device, satellite):
            return llm.ToolResult(data={"name": profile["name"]})
        return llm.ToolResult(data={"name": None})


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


def _profile_mode(hass: HomeAssistant, llm_context: llm.LLMContext) -> str | None:
    if (
        llm_context.assistant != conversation.DOMAIN
        or not (entry := _loaded(hass))
        or not (item := entry_for(hass, llm_context.agent_id))
        or item.domain != conversation.DOMAIN
        or item.entity_id == conversation.HOME_ASSISTANT_AGENT
        or item.disabled
        or item.platform != llm_context.platform
    ):
        return None

    profile = entry.options.get("assistant_profile") or assistant_profile_defaults()
    mode = profile["agents"].get(item.id, profile["default_mode"])
    if mode == "off":
        return None
    if mode == "rules":
        return "rules"
    if mode == "voice_all":
        return "voice"

    # Один агент может отвечать и станции, и чату в разных беседах.
    if llm_context.device_id:
        source = profile_device(hass, llm_context.device_id)
        if source and (mode != "pulsar" or source == "pulsar"):
            return "voice"
    return "rules" if mode == "voice" else None


def _profile_text(language: str, *, voice: bool, operations: set[str]) -> str:
    prompts = PACKS[language_code(language)].PROMPTS
    keys = ["profile_rules", "profile_home", "profile_music", "profile_information"]
    weather = "home_weather" in operations or "city_weather" in operations
    currency = "exchange_rate" in operations
    if weather:
        keys.append("profile_weather")
    if currency:
        keys.append("profile_currency")
    if voice:
        keys.append("profile_voice")
        if weather:
            keys.append("profile_voice_weather")
        if currency:
            keys.append("profile_voice_currency")
    return "\n\n".join(prompts[key] for key in keys)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext, api_id: str
) -> LLMTools | None:
    if api_id != llm.LLM_API_ASSIST:
        return None
    language = language_code(llm_context.language)
    music = _music_context(hass, llm_context, language)
    skills = available_tools(hass, llm_context.assistant)
    tools: list[llm.Tool] = list(skills)
    prompts = [music.prompt if music else None, instructions(skills, language)]
    if llm_context.assistant == conversation.DOMAIN and (speakers := _consent(hass)):
        instruction = PACKS[language].PROMPTS["speaker"]
        tools.append(CurrentSpeaker(speakers, instruction))
        prompts.append(instruction)
    if mode := _profile_mode(hass, llm_context):
        prompts.append(_profile_text(
            language, voice=mode == "voice", operations={tool.operation for tool in skills}
        ))
    prompt = "\n".join(filter(None, prompts))
    return LLMTools(tools=tools, prompt=prompt) if tools or prompt else None
