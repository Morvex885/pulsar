"""Единые операции для штатного Assist и скриптов Extended OpenAI."""

import re
import sys

import probatio as p
import yaml
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import conversation
from homeassistant.components.homeassistant.const import DATA_EXPOSED_ENTITIES
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.helpers import llm

from .city_weather import valid_city
from .const import DOMAIN, entity_id
from .currency import async_exchange
from .language import PACKS, language_code
from .weather import async_home_weather
from .weather_units import convert_weather, display_units


class SkillTool(llm.Tool):
    integration = DOMAIN
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=True
    )

    def __init__(self, operation: str, skill: str, description: str, fields: dict):
        self.operation = operation
        self.skill = skill
        self.name = f"{DOMAIN}__{operation}"
        self.description = description
        self.parameters = p.Schema(fields)

    async def async_call(self, hass, tool_input, llm_context) -> llm.ToolResult:
        data = await async_query(
            hass, self.operation, tool_input.tool_args, llm_context.context or Context(),
            llm_context.assistant, language_code(llm_context.language, hass.config.language),
        )
        return llm.ToolResult(data=data, error="error" in data)

    def function(self) -> dict:
        if self.operation == "exchange_rate":
            # Отсутствие quote оставляет выбор валюты настройкам дома, а не копии скрипта.
            data = (
                "{% set d = dict(base=base, amount=amount | default(1), when=when | default('today')) %}"
                "{{ dict(d, quote=quote) if quote is defined else d }}"
            )
        else:
            data = {}
            for field in self.parameters.schema:
                expr = str(field)
                if isinstance(field, p.Optional):
                    expr += f" | default({field.default()!r})"
                data[str(field)] = "{{ " + expr + " }}"
        return {
            "spec": {
                "name": self.name,
                "description": self.description,
                "parameters": p.to_openapi(self.parameters, openapi_version="3.1.0"),
            },
            "function": {
                "type": "script",
                "sequence": [{
                    "service": f"{DOMAIN}.{self.operation}",
                    "data": data,
                    "response_variable": "_function_result",
                }],
            },
        }


_WEATHER_FIELDS = {
    p.Required("period", description="Current conditions, daily or hourly forecast"): p.In(
        ("current", "daily", "hourly")
    ),
    p.Optional("day", default=0, description="Hourly only: local day offset 0–6, today is 0"): int,
}
TOOLS = {
    tool.operation: tool for tool in (
        SkillTool("home_weather", "weather", "Weather at home only, in local time.", _WEATHER_FIELDS),
        SkillTool(
            "city_weather", "weather", "Weather in an explicitly named city, in city time.",
            {p.Required("city", description="City name, optionally followed by comma and region or country"): str,
             **_WEATHER_FIELDS},
        ),
        SkillTool(
            "exchange_rate", "currency", "Exchange rates and conversion using the configured source.",
            {
                p.Required("base", description="Source currency, three-letter code"): str,
                p.Optional("quote", description="Target code only if explicitly requested; otherwise omit"): str,
                p.Optional("amount", default=1, description="Non-negative amount in base currency"): p.Any(int, float),
                p.Optional("when", default="today", description="Requested day; check tomorrow_available"): p.In(("today", "tomorrow")),
            },
        ),
    )
}


def _loaded(hass: HomeAssistant) -> ConfigEntry | None:
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    if len(entries) != 1:
        return None
    entry = entries[0]
    if entry.disabled_by or entry.state is not ConfigEntryState.LOADED:
        return None
    return entry if entry.runtime_data["options"] is entry.options else None


def _access(hass, entry, tool, assistant) -> tuple[str, str | None]:
    options = entry.options
    if not options.get(tool.skill):
        return "disabled", None
    if tool.operation == "city_weather":
        return ("ready" if options.get("weather_cities") else "disabled"), None
    if tool.skill == "currency" and options.get("rates_builtin"):
        return "ready", None
    key, domain = ("weather_entity", "weather") if tool.skill == "weather" else ("rates_sensor", "sensor")
    source = entity_id(hass, options.get(key))
    if not source or not source.startswith(domain + ".") or hass.states.get(source) is None:
        return "missing_source", None
    exposure = hass.data.get(DATA_EXPOSED_ENTITIES)
    if not exposure or not exposure.async_get_should_expose(assistant, source):
        return "not_exposed", None
    return "ready", source


def available_tools(hass: HomeAssistant, assistant: str) -> list[SkillTool]:
    if not (entry := _loaded(hass)):
        return []
    return [tool for tool in TOOLS.values() if _access(hass, entry, tool, assistant)[0] == "ready"]


def _valid(args: dict) -> bool:
    if "amount" in args:
        amount = args["amount"]
        return (
            type(amount) in (int, float) and 0 <= amount <= sys.float_info.max
            and all(re.fullmatch("[a-zA-Z]{3}", args[k]) for k in ("base", "quote") if k in args)
        )
    day = args["day"]
    return (
        type(day) is int and 0 <= day <= 6 and (day == 0 or args["period"] == "hourly")
        and ("city" not in args or valid_city(args["city"]))
    )


async def async_query(
    hass: HomeAssistant, operation: str, args: dict, context: Context, assistant: str, language: str
) -> dict:
    tool = TOOLS.get(operation)
    if not tool or not (entry := _loaded(hass)):
        return {"error": "not_available"}
    runtime = entry.runtime_data
    status, source = _access(hass, entry, tool, assistant)
    if status != "ready":
        return {"error": "not_available"}
    try:
        args = tool.parameters(args)
    except p.Invalid:
        return {"error": "invalid_arguments"}
    if not _valid(args):
        return {"error": "invalid_arguments"}

    async def permitted() -> bool:
        if context.user_id is not None:
            user = await hass.auth.async_get_user(context.user_id)
            if not user or not user.is_active or (
                source and not user.permissions.check_entity(source, POLICY_READ)
            ):
                return False
        # Пока ждали пользователя или поставщика, запись могли перезагрузить.
        return (
            _loaded(hass) is entry and entry.runtime_data is runtime
            and _access(hass, entry, tool, assistant) == ("ready", source)
        )

    if not await permitted():
        return {"error": "not_available"}
    if operation == "home_weather":
        result = await async_home_weather(hass, source, context=context, **args)
    elif operation == "city_weather":
        result = await runtime["cities"].async_weather(language=language, **args)
    else:
        result = await async_exchange(runtime["rates"], **args)
    if tool.skill == "weather" and "error" not in result:
        # Для города разрешение на чтение домашней сущности не требуется.
        attributes = (
            {f"{key}_unit": unit for key, unit in result["units"].items()}
            if operation == "home_weather" else {}
        )
        result = convert_weather(result, display_units(hass, entry.options, attributes))
    return result if await permitted() else {"error": "not_available"}


async def async_skill_query(call: ServiceCall) -> dict:
    return await async_query(
        call.hass, call.service, dict(call.data), call.context, conversation.DOMAIN,
        language_code(call.hass.config.language),
    )


def instructions(tools: list[SkillTool], language: str) -> str:
    if not tools:
        return ""
    prompts = PACKS[language].PROMPTS
    lines = [f"{tool.name}: {prompts[tool.operation]}." for tool in tools]
    if any(tool.skill == "weather" for tool in tools):
        lines.append(prompts["weather_units"])
    lines.append(prompts["tool_results"])
    return "\n".join(lines)


def _functions(tools: list[SkillTool]) -> str:
    return yaml.safe_dump([tool.function() for tool in tools], allow_unicode=True, sort_keys=False)


async def async_agent_guide(hass, entry, skill, language) -> dict:
    assistant = conversation.DOMAIN
    primary = TOOLS["home_weather" if skill == "weather" else "exchange_rate"]
    status, _ = _access(hass, entry, primary, assistant)
    tools = [tool for tool in available_tools(hass, assistant) if tool.skill == skill]
    return {
        "status": status,
        "operations": [tool.operation for tool in tools],
        "functions": await hass.async_add_executor_job(_functions, tools) if tools else "",
        "prompt": instructions(tools, language),
    }
