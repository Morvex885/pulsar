"""Адаптер sentence triggers Home Assistant 2026.12."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from hassil.intents import Intents, WildcardSlotList
from hassil.recognize import recognize
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.conversation.agent_manager import get_agent_manager
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er

from .language import PACKS, language_code, message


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
) -> Callable[[], None] | None:
    routes = {}
    for languages, handler in skills:
        for language, groups in languages.items():
            for group, phrases in groups.items():
                for phrase in phrases:
                    route = (language, group, handler)
                    if routes.setdefault(phrase, route) != route:
                        raise ValueError(message(hass, "duplicate_sentence", phrase=phrase))
    if not routes:
        return None
    registry = er.async_get(hass)
    runtime = entry.runtime_data
    # В HA 2026.12 второе совпадение одного триггера прекращает поиск автоматизаций.
    # «{q} в рублях» пересекается и с курсами, и с именами колонок. Регистрируем
    # такие фразы отдельно и отвечаем на них только при отсутствии более точной команды.
    specific = []
    wildcard = []
    def is_wildcard(phrase: str) -> bool:
        # «Сколько в рублях $100 долларов» совпадает также с «$» и произвольным хвостом.
        return phrase.startswith("{q}") or phrase.endswith("{tail}")

    for phrase in routes:
        (wildcard if is_wildcard(phrase) else specific).append(phrase)
    preferred = None
    if specific and wildcard:
        preferred = Intents.from_dict({
            "language": hass.config.language,
            "intents": {"specific": {"data": [{"sentences": specific}]}},
        })
        preferred.slot_lists["q"] = WildcardSlotList("q")

    def current():
        return (
            entry.state is ConfigEntryState.LOADED
            and entry.runtime_data is runtime
            and runtime["options"] is entry.options
        )

    async def trigger(user_input, result):
        phrase = result.intent_sentence.text
        if preferred and is_wildcard(phrase) and recognize(user_input.text, preferred):
            return None
        phrase_language, group, handler = routes[phrase]
        language = language_code(user_input.language, phrase_language)
        if not current():
            return PACKS[language].REQUEST_INTERRUPTED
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
        answer = await handler(
            {
                "id": group,
                "phrase_language": phrase_language,
                "language": language,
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
        # После выгрузки нельзя отдавать старый ответ, а None для HA означает «Готово».
        return answer if current() else PACKS[language].REQUEST_INTERRUPTED

    manager = get_agent_manager(hass)
    subscriptions = [
        manager.register_trigger(phrases, trigger) for phrases in (specific, wildcard) if phrases
    ]

    def unsubscribe():
        for remove in subscriptions:
            remove()

    return unsubscribe
