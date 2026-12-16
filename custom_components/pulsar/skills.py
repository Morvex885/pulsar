"""Реестр задаёт порядок настройки и связывает фразы с обработчиками Assist."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import TemplateError
from homeassistant.helpers.template import Template

from . import currency, weather
from .language import language_code
from .sentences import Handler


@dataclass(frozen=True)
class Skill:
    phrases: dict[str, dict[str, list[str]]]
    load: Callable[[HomeAssistant, ConfigEntry], Awaitable[Handler]]


SKILLS = {
    "weather": Skill(weather.PHRASES, weather.async_load),
    "currency": Skill(currency.PHRASES, currency.async_load),
}


def render_response(template: Template, answer: str, sentence: str, language: str) -> str:
    rendered = template.async_render(
        {"answer": answer, "sentence": sentence, "language": language},
        limited=True,
        parse_result=False,
    ).strip()
    return rendered or answer


def with_response(handler: Handler, template: Template) -> Handler:
    async def respond(trigger, context):
        answer = await handler(trigger, context)
        # Пустой ответ оставляет микрофон для уточняющего вопроса.
        if not answer:
            return answer
        try:
            phrase_language = language_code(trigger.get("phrase_language"), "ru")
            language = language_code(trigger.get("language"), phrase_language)
            return render_response(template, answer, trigger["sentence"], language)
        except TemplateError:
            return answer

    return respond
