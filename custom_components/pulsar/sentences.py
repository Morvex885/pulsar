"""Адаптер sentence triggers Home Assistant 2026.12."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.conversation.agent_manager import get_agent_manager
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er

from .language import language_code


async def async_can_read(
    hass: HomeAssistant, context: Context, entity: str | None
) -> bool:
    if context.user_id is None:
        return True
    user = await hass.auth.async_get_user(context.user_id)
    return bool(
        user and user.is_active
        and (entity is None or user.permissions.check_entity(entity, POLICY_READ))
    )


async def async_action(
    hass: HomeAssistant,
    domain: str,
    action: str,
    data: dict,
    context: Context,
    *,
    response: bool = False,
    timeout: float = 10,
):
    async with asyncio.timeout(timeout):
        return await hass.services.async_call(
            domain,
            action,
            data,
            context=context,
            blocking=True,
            return_response=response,
        )


type Handler = Callable[[dict[str, Any], Context], Awaitable[str | None]]


def register(
    hass: HomeAssistant,
    entry: ConfigEntry,
    skills: Iterable[tuple[dict[str, dict[str, list[str]]], Handler]],
) -> None:
    # HA вызывает все совпавшие triggers. Один trigger для Pulsar устраняет двойной
    # ответ на фразы вроде «курс доллара в рублях» (курс и перевод).
    routes = {}
    for languages, handler in skills:
        for language, groups in languages.items():
            for group, phrases in groups.items():
                for phrase in phrases:
                    route = (language, group, handler)
                    if routes.setdefault(phrase, route) != route:
                        raise ValueError(f"Дублирующийся шаблон Assist: {phrase}")
    if not routes:
        return
    registry = er.async_get(hass)

    async def trigger(user_input, result):
        phrase_language, group, handler = routes[result.intent_sentence.text]
        details = {
            name: {
                "name": name,
                "text": entity.text.strip(),
                "value": entity.value.strip()
                if isinstance(entity.value, str)
                else entity.value,
            }
            for name, entity in result.entities.items()
        }
        satellite_id = user_input.satellite_id
        sat = registry.async_get(satellite_id) if satellite_id else None
        return await handler(
            {
                "id": group,
                "phrase_language": phrase_language,
                "language": language_code(user_input.language, phrase_language),
                "platform": "conversation",
                "sentence": user_input.text,
                "details": details,
                "slots": {name: slot["value"] for name, slot in details.items()},
                "device_id": sat.device_id
                if sat and sat.device_id
                else user_input.device_id,
                "satellite_id": satellite_id,
                "user_input": user_input.as_dict(),
            },
            user_input.context,
        )

    # «{q} в рублях» общее, а «курс … в рублях» — конкретный запрос, даже если подошли оба.
    phrases = sorted(routes, key=lambda phrase: phrase.startswith("{"))
    entry.async_on_unload(get_agent_manager(hass).register_trigger(phrases, trigger))
