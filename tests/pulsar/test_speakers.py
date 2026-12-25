"""Голос — данные текущей реплики, а не полномочия или история диалога."""

from unittest.mock import AsyncMock, patch

from homeassistant.components import conversation
from homeassistant.core import Context
from homeassistant.helpers import llm
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pulsar import llm as platform
from custom_components.pulsar.const import DOMAIN
from custom_components.pulsar.language import PACKS
from custom_components.pulsar.settings import music_setup_defaults


async def test_speaker_tool_revoked_even_on_cached_api(hass):
    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    speakers = entry.runtime_data['speakers']
    ctx = llm.LLMContext('test', Context(), 'ru', conversation.DOMAIN, 'device', None)
    assert platform.async_get_tools(hass, ctx, llm.LLM_API_ASSIST) is None
    speakers.llm_enabled = True
    tools = platform.async_get_tools(hass, ctx, llm.LLM_API_ASSIST)
    tool, = tools.tools
    call = llm.ToolInput(tool.name, {})
    with (
        patch.object(speakers, 'allows', side_effect=lambda key, device, satellite: device == 'device'),
        patch.object(platform, 'stations', return_value={'device': {'satellite_id': 'assist_satellite.test'}}),
        patch.object(platform, 'current_profile', new=AsyncMock(side_effect=[
            {'name': 'Ева', 'profile_id': 'private'}, {'name': 'Даниил', 'profile_id': 'other'}, None,
        ])) as identify,
    ):
        for name in ('Ева', 'Даниил', None):
            result = await tool.async_call(hass, call, ctx)
            assert result.data == {'name': name}
        assert 'Ева' not in tools.prompt
        with patch.object(platform, 'async_can_read', return_value=False):
            assert (await tool.async_call(hass, call, ctx)).error
        speakers.llm_enabled = False
        assert (await tool.async_call(hass, call, ctx)).data == {'error': 'not_available'}
        assert identify.await_count == 3


async def test_voice_commands_keep_original_context_and_language(hass):
    options = {**music_setup_defaults(), 'enabled': True, 'like': True}
    entry = MockConfigEntry(domain=DOMAIN, options={'music_setup': options})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    context = Context()

    async def say(text, language):
        result = await conversation.async_converse(hass, text, None, context, language=language)
        return result.as_dict()['response']['speech']['plain']['speech']

    for phrase in (
        "Как меня зовут?", "Ты меня узнаёшь?", "Ты меня узнаешь?",
        "Ты знаешь, кто я?", "Ты узнала меня?", "Чей это голос?",
    ):
        assert await say(phrase, "ru") == PACKS["ru"].SPEAKER_REPLIES["unknown"], phrase
    for phrase in (
        "Запомни мой голос", "Сохрани мой голос", "Запиши мой голос",
        "Научись узнавать мой голос", "Научись распознавать мой голос",
        "Запомни меня", "Давай познакомимся!", "Хочу познакомиться", "Научись узнавать меня",
    ):
        assert await say(phrase, "ru") == PACKS["ru"].SPEAKER_REPLIES["unavailable"], phrase
    assert await say('remember my voice', 'en') == PACKS['en'].SPEAKER_REPLIES['unavailable']
    for phrase in ("Забудь мой голос", "Удали мой голос", "Забудь меня"):
        assert await say(phrase, "ru") == PACKS["ru"].SPEAKER_REPLIES["delete_failed"]
    for phrase in ("Forget my voice", "Delete my voice", "Forget me"):
        assert await say(phrase, "en") == PACKS["en"].SPEAKER_REPLIES["delete_failed"]
    with patch.object(entry.runtime_data["speakers"], "sentence", new=AsyncMock()) as handle:
        await say("Кто я?", "ru")
        await say("Удали голос Евы", "ru")
        await say("Забудь голос Даниила", "ru")
        handle.assert_not_awaited()
    ratings = entry.runtime_data['music_setup'].ratings
    with patch.object(ratings, 'personal', return_value=False) as like:
        assert await say('добавь это в мой плейлист', 'ru') == PACKS['ru'].SPEAKER_REPLIES['personal_like_failed']
        assert like.await_args.args[0].context is context
        like.return_value = True
        assert await say("поставь лайк", "ru") == "Трек добавлен в избранное."
        assert await say("like this track", "en") == "Track added to favorites."
