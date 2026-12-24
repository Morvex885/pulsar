"""Команды Music Assistant и локальный лайк на определённых плеерах."""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace

import pytest
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_READ
from homeassistant.auth.permissions.entities import ENTITY_ENTITY_IDS
from homeassistant.components import conversation
from homeassistant.components.conversation import async_converse
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.pulsar import music_setup, ratings
from custom_components.pulsar.const import DOMAIN
from custom_components.pulsar.music_setup import resolve_player, speakers
from custom_components.pulsar.settings import music_setup_defaults

_PLAYABLE = MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.PLAY
_SEEKABLE = _PLAYABLE | MediaPlayerEntityFeature.SEEK


@dataclass
class Actions:
    calls: list = field(default_factory=list)
    queue: dict = field(default_factory=dict)
    queue_hook: object = None

    async def handle(self, call):
        self.calls.append((call.domain, call.service, dict(call.data)))
        if call.service == "get_queue":
            entity = call.data["entity_id"]
            return {
                entity: self.queue_hook(entity)
                if self.queue_hook
                else self.queue.get(entity, {})
            }
        return None

    def played(self):
        return [data for _, service, data in self.calls if service == "play_media"]


async def speak(hass, phrase, sat=None, *, language="ru"):
    result = await async_converse(
        hass, phrase, None, Context(), language=language, satellite_id=sat
    )
    return result.as_dict()["response"]["speech"]["plain"]["speech"]


def queue_on(player, item="current"):
    return {
        "queue_id": player,
        "active": True,
        "current_index": 0,
        "current_item": {
            "queue_item_id": item,
            "duration": 230,
            "media_item": {"media_type": "track", "name": "Кино", "uri": f"library://track/{item}"},
        },
    }


def setup_state(
    hass, player, state="idle", kind="player", *, queue_id=None, item="current",
    features=_SEEKABLE,
):
    attrs = {"supported_features": features, "mass_player_type": kind}
    if queue_id is not None:
        attrs["active_queue"] = queue_id
    if item is not None and (queue_id is not None or state == "playing"):
        attrs["media_content_id"] = f"library://track/{item}"
    hass.states.async_set(player, state, attrs)


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir):
    # Assist создаёт каталог кэша TTS внутри уже существующего каталога конфигурации.
    return hass_tmp_config_dir


@pytest.fixture
async def music_setup_house(hass):
    actions = Actions()
    esphome = MockConfigEntry(domain="esphome")
    ma = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
    ma.runtime_data = SimpleNamespace(mass=SimpleNamespace(players={}))
    esphome.add_to_hass(hass)
    ma.add_to_hass(hass)
    registry, devices, areas = er.async_get(hass), dr.async_get(hass), ar.async_get(hass)
    den = areas.async_create("Den")
    office = areas.async_create("Office")
    sats, players = [], []
    for idx, suffix in enumerate("abc"):
        area = office if idx == 1 else den
        name = f"Speaker {idx}"
        mic = devices.async_get_or_create(
            config_entry_id=esphome.entry_id,
            identifiers={("esphome", suffix)},
            name=name,
        )
        devices.async_update_device(mic.id, area_id=area.id)
        sat = registry.async_get_or_create(
            "assist_satellite", "esphome", suffix, device_id=mic.id,
            suggested_object_id=suffix,
        )
        device = devices.async_get_or_create(
            config_entry_id=ma.entry_id,
            identifiers={("music_assistant", suffix)},
            name=name if idx != 1 else "Music Output",
        )
        devices.async_update_device(device.id, area_id=area.id)
        player = registry.async_get_or_create(
            "media_player", "music_assistant", suffix, config_entry=ma,
            device_id=device.id, suggested_object_id=suffix,
        )
        sats.append(sat.entity_id)
        players.append(player.entity_id)
        hass.states.async_set(sat.entity_id, "idle")
        setup_state(hass, player.entity_id, kind="group" if idx == 2 else "player")

    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hass.services.async_register(
        "music_assistant", "get_queue", actions.handle,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register("music_assistant", "play_media", actions.handle)
    hass.services.async_register("media_player", "media_play", actions.handle)
    hass.services.async_register("media_player", "media_seek", actions.handle)
    yield entry, actions, sats, players
    # У тестового клиента нет фонового подключения, которое выгружает интеграция MA.
    ma.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def configure_music_setup(hass, entry, **options):
    server = hass.config_entries.async_entries("music_assistant")[0]
    for key in ("wave", "favorites", "default"):
        if "://" in (options.get(key) or ""):
            options.setdefault(f"{key}_server", server.entry_id)
    hass.config_entries.async_update_entry(
        entry,
        options={"music_setup": {**music_setup_defaults(), **options}},
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("language", "phrases", "success"),
    [
        ("ru", ("включи мою волну", "включи избранное", "включи музыку",
                "включи музыку везде", "сыграй группу Кино"), "Готово."),
        ("en", ("play my wave", "play my favorites", "play music",
                "play music everywhere", "play the band Kino"), "Done."),
    ],
)
async def test_music_setup_assist_shortcuts_are_exact(hass, music_setup_house, language, phrases, success):
    entry, actions, (a, b, _), (pa, pb, group) = music_setup_house
    wave, favorites, playlist = (
        "spotify://playlist/wave", "library://playlist/7", "tidal://playlist/default"
    )
    await configure_music_setup(
        hass, entry, wave=wave, favorites=favorites, default=playlist,
        everywhere=er.async_get(hass).async_get(group).id,
    )
    for phrase, source, player, uri in zip(
        phrases[:4], (a, b, a, None), (pa, pb, pa, group),
        (wave, favorites, playlist, playlist), strict=True,
    ):
        assert await speak(hass, phrase, source, language=language) == success
        assert actions.calls == [
            ("music_assistant", "play_media", {
                "entity_id": player, "media_id": uri, "enqueue": "replace"
            })
        ]
        actions.calls.clear()
    other_phrase = "play my wave" if language == "ru" else "включи мою волну"
    reply_tag = "RU_ru" if language == "ru" else "en-GB"
    assert await speak(hass, other_phrase, a, language=reply_tag) == success
    assert actions.played() == [
        {"entity_id": pa, "media_id": wave, "enqueue": "replace"}
    ]
    actions.calls.clear()
    if language == "en":
        assert await speak(hass, "play my favourites", b, language="en-GB") == success
        assert actions.played() == [
            {"entity_id": pb, "media_id": favorites, "enqueue": "replace"}
        ]
        actions.calls.clear()
    await speak(hass, phrases[4], a, language=language)
    assert not actions.calls
    assert await hass.config_entries.async_unload(entry.entry_id)
    await speak(hass, phrases[0], a, language=language)
    assert not actions.calls


async def test_playlist_language_and_default_choices(hass, music_setup_house):
    entry, actions, (sat, _, _), (player, _, group) = music_setup_house
    sources = {"wave": "library://playlist/1", "favorites": "library://playlist/2"}
    er.async_get(hass).async_update_entity(
        player, aliases=["всех колонках", "all speakers", "all-speakers", "всех_колонках"]
    )
    async_expose_entity(hass, conversation.DOMAIN, player, True)
    for default in ("favorites", "wave"):
        await configure_music_setup(
            hass, entry, **sources, default=default, everywhere=er.async_get(hass).async_get(group).id
        )
        for phrase, target in (
            ("Включи музыку", player), ("Включи музыку на всех колонках", group),
            ("play music on all speakers", group),
            ("play music on all-speakers", group), ("включи музыку на всех_колонках", group),
        ):
            await speak(hass, phrase, sat)
            assert actions.played() == [
                {"entity_id": target, "media_id": sources[default], "enqueue": "replace"}
            ]
            actions.calls.clear()
    for source, phrases in (
        ("favorites", (
            "Включи мою музыку.", "Поставь мою музыку", "Включи любимую музыку",
            "Включи мою любимую музыку", "Включи мои любимые песни",
            "Включи мои любимые треки", "Поставь избранное", "Включи понравившиеся треки",
            "play my music", "play my favourite songs", "play my liked tracks",
        )),
        ("wave", ("Включи мою волну", "Поставь мою волну")),
    ):
        for phrase in phrases:
            await speak(hass, phrase, sat, language="en" if phrase.startswith("play") else "ru")
            assert actions.calls == [
                ("music_assistant", "play_media", {
                    "entity_id": player, "media_id": sources[source], "enqueue": "replace",
                })
            ], phrase
            actions.calls.clear()


async def test_all_speakers_room_and_group(hass, music_setup_house):
    entry, actions, (sat, _, _), (_, player, group) = music_setup_house
    registry = er.async_get(hass)
    office = er.async_get_effective_area_id(hass, registry.async_get(player))
    ar.async_get(hass).async_update(office, name="All Speakers")
    async_expose_entity(hass, conversation.DOMAIN, player, True)
    await configure_music_setup(
        hass, entry, default="library://playlist/7", everywhere=registry.async_get(group).id,
    )
    for preposition, expected in (("in", player), ("on", group)):
        await speak(hass, f"Play music {preposition} All Speakers", sat, language="en")
        assert [call["entity_id"] for call in actions.played()] == [expected]
        actions.calls.clear()


@pytest.mark.parametrize("exposed", [False, True])
async def test_dashboard_is_not_an_audio_player(hass, music_setup_house, exposed):
    entry, actions, (a, b, _), (_, player, _) = music_setup_house
    registry = er.async_get(hass)
    office = er.async_get_effective_area_id(hass, registry.async_get(player))
    ma = hass.config_entries.async_entries("music_assistant")[0]
    display = registry.async_get_or_create(
        "media_player", "music_assistant", "dashboard:b", config_entry=ma,
    )
    registry.async_update_entity(display.entity_id, area_id=office, aliases=["Monitor"])
    hass.states.async_set(display.entity_id, "idle")
    async_expose_entity(hass, conversation.DOMAIN, display.entity_id, exposed)
    async_expose_entity(hass, conversation.DOMAIN, player, True)
    await configure_music_setup(hass, entry, favorites="library://playlist/7")
    await speak(hass, "Play my music in the Office", a, language="en")
    await speak(hass, "Play my music", b, language="en")
    await speak(hass, "Play my music on Monitor", a, language="en")
    assert [call["entity_id"] for call in actions.played()] == [player, player]


async def test_named_music_targets_follow_registries(hass, music_setup_house):
    entry, actions, (a, b, _), (pa, pb, _) = music_setup_house
    registry, areas = er.async_get(hass), ar.async_get(hass)
    den, office = (er.async_get_effective_area_id(hass, registry.async_get(p)) for p in (pa, pb))
    for player in (pa, pb):
        async_expose_entity(hass, conversation.DOMAIN, player, True)
    source = "library://playlist/7"
    await configure_music_setup(hass, entry, favorites=source, wave="library://playlist/8")
    areas.async_update(office, aliases={"Спальня", "спальне"})
    areas.async_update(den, aliases={"Кухня", "кухне"})
    registry.async_update_entity(pb, aliases=["Альфа", "зал|офис", "Спальня"])
    extra = registry.async_get_or_create("media_player", "esphome", "other")
    registry.async_update_entity(extra.entity_id, area_id=office, aliases=["Альфа"])
    hass.states.async_set(extra.entity_id, "playing")
    await hass.async_block_till_done()
    for phrase in (
        "Включи мою музыку в спальне", "Поставь мою музыку на Альфа",
        "play my music in the Office", "play my music in Спальня", "Включи мою музыку на зал|офис",
    ):
        await speak(hass, phrase, a)
        assert actions.played() == [
            {"entity_id": pb, "media_id": source, "enqueue": "replace"}
        ], phrase
        actions.calls.clear()
    await speak(hass, "поставь мою волну на кухне", b)
    assert actions.played() == [
        {"entity_id": pa, "media_id": "library://playlist/8", "enqueue": "replace"}
    ]
    actions.calls.clear()
    setup_state(hass, pb, "paused", queue_id="b")
    actions.queue[pb] = queue_on("b")
    assert await speak(hass, "Повтори песню в спальне", a) == "Готово."
    assert actions.calls == [
        ("music_assistant", "get_queue", {"entity_id": pb}),
        ("media_player", "media_seek", {"entity_id": pb, "seek_position": 0}),
    ]
    actions.calls.clear()
    for phrase in ("включи мою музыку на зал", "включи мою музыку на офис"):
        await speak(hass, phrase, a)
    denied = MockUser().add_to_hass(hass)
    denied.mock_policy({})
    phrase = "включи мою музыку в спальне"
    await async_converse(hass, phrase, None, Context(user_id=denied.id), language="ru", satellite_id=a)
    assert not actions.calls
    registry.async_update_entity(pa, aliases=["спальне"])
    await hass.async_block_till_done()
    assert await speak(hass, phrase, a) == "Не удалось определить колонку. Уточните её имя или псевдоним."
    registry.async_update_entity(pa, aliases=[])
    device = registry.async_get(pa).device_id
    dr.async_get(hass).async_update_device(device, area_id=office)
    async_expose_entity(hass, conversation.DOMAIN, pa, False)
    await hass.async_block_till_done()
    assert await speak(hass, phrase, a) == "Не удалось определить колонку. Уточните её имя или псевдоним."
    dr.async_get(hass).async_update_device(device, area_id=den)
    async_expose_entity(hass, conversation.DOMAIN, pb, False)
    await hass.async_block_till_done()
    await speak(hass, phrase, a)
    async_expose_entity(hass, conversation.DOMAIN, pb, True)
    areas.async_update(office, aliases={"кабинете"})
    registry.async_update_entity(pb, aliases=["Бета"])
    await hass.async_block_till_done()
    await speak(hass, phrase, a)
    await speak(hass, "поставь мою музыку на Альфа", a)
    assert not actions.calls
    for _ in range(2):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        await speak(hass, "поставь мою музыку на Бета", a)
        assert [call["entity_id"] for call in actions.played()] == [pb]
        actions.calls.clear()
    registry.async_remove(pb)
    await hass.async_block_till_done()
    await speak(hass, "включи мою музыку в кабинете", a)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await speak(hass, "включи мою музыку на кухне", b)
    assert not actions.calls


async def test_named_target_uses_hassil_equivalence(hass, music_setup_house):
    entry, actions, (sat, _, _), (pa, pb, _) = music_setup_house
    registry = er.async_get(hass)
    registry.async_update_entity(pa, aliases=["Living-Room", "Studıo"])
    registry.async_update_entity(pb, aliases=["Living Room", "Studio", "Straße"])
    async_expose_entity(hass, conversation.DOMAIN, pb, True)
    await configure_music_setup(hass, entry, favorites="library://playlist/7")
    for visible in (False, True):
        async_expose_entity(hass, conversation.DOMAIN, pa, visible)
        await hass.async_block_till_done()
        for target in ("Living-Room", "Living_Room", "Studio"):
            answer = await speak(hass, f"play my music in {target}", sat, language="en")
            assert answer == "I couldn't identify the speaker. Specify its name or alias."
            assert not actions.calls
    await speak(hass, "play my music on Straße", sat, language="en")
    assert [data["entity_id"] for data in actions.played()] == [pb]


async def test_named_music_precedes_currency_wildcard(hass, music_setup_house, monkeypatch):
    from unittest.mock import AsyncMock

    from homeassistant.components.conversation.agent_manager import get_agent_manager

    from custom_components.pulsar.currency import RatesSource

    entry, actions, (sat, _, _), (_, player, _) = music_setup_house
    er.async_get(hass).async_update_entity(player, aliases=["рублях"])
    async_expose_entity(hass, conversation.DOMAIN, player, True)
    await configure_music_setup(hass, entry, favorites="library://playlist/7")
    hass.config_entries.async_update_entry(entry, options={**entry.options, "currency": True})
    rates = AsyncMock(return_value=None)
    monkeypatch.setattr(RatesSource, "async_rates", rates)
    assert await hass.config_entries.async_reload(entry.entry_id)
    sentence = "включи мою музыку в рублях"
    automation = AsyncMock(return_value=None)
    unsubscribe = get_agent_manager(hass).register_trigger([sentence], automation)
    try:
        assert await speak(hass, sentence, sat) == "Готово."
        automation.assert_awaited_once()
    finally:
        unsubscribe()
    await hass.async_block_till_done()
    rates.assert_not_awaited()
    assert [data["entity_id"] for data in actions.played()] == [player]
    await speak(hass, "десять долларов в рублях", sat)
    rates.assert_awaited_once()


async def test_named_restart_keeps_context_with_two_servers(hass, music_setup_house):
    entry, actions, (sat, _, _), (_, player, _) = music_setup_house
    async_expose_entity(hass, conversation.DOMAIN, player, True)
    setup_state(hass, player, "playing", queue_id="b")
    actions.queue[player] = queue_on("b")
    other = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
    other.add_to_hass(hass)
    context = Context()

    async def handle(call):
        assert call.context is context
        return await actions.handle(call)

    hass.services.async_register(
        "music_assistant", "get_queue", handle, supports_response=SupportsResponse.ONLY
    )
    hass.services.async_register("media_player", "media_seek", handle)
    try:
        await configure_music_setup(hass, entry)
        await async_converse(
            hass, "restart this song in the Office", None, context, language="en", satellite_id=sat
        )
        assert actions.calls == [
            ("music_assistant", "get_queue", {"entity_id": player}),
            ("media_player", "media_seek", {"entity_id": player, "seek_position": 0}),
        ]
    finally:
        other.mock_state(hass, ConfigEntryState.NOT_LOADED)


@pytest.mark.parametrize("phrase", ["restart this song", "play music in the Office"])
@pytest.mark.parametrize("revoke", ["exposure", "read"])
async def test_music_access_revoked_during_queue_read(hass, music_setup_house, phrase, revoke):
    entry, actions, (_, sat, _), (_, player, _) = music_setup_house
    user = MockUser().add_to_hass(hass)
    user.mock_policy({CAT_ENTITIES: {ENTITY_ENTITY_IDS: {player: {POLICY_READ: True}}}})
    async_expose_entity(hass, conversation.DOMAIN, player, True)
    setup_state(hass, player, "playing", queue_id="b")
    await configure_music_setup(hass, entry, default="resume")

    def revoke_access(entity):
        if revoke == "exposure":
            async_expose_entity(hass, conversation.DOMAIN, entity, False)
        else:
            user.mock_policy({})
        return queue_on("b")

    actions.queue_hook = revoke_access
    result = await async_converse(
        hass, phrase, None, Context(user_id=user.id), language="en", satellite_id=sat
    )
    assert actions.calls == [("music_assistant", "get_queue", {"entity_id": player})]
    assert result.as_dict()["response"]["speech"]["plain"]["speech"] == (
        "The Music Assistant player is unavailable."
    )


class _MusicAgent(conversation.ConversationEntity):
    _attr_name = "Music conversation"
    _attr_supported_features = conversation.ConversationEntityFeature.CONTROL
    supported_languages = ["ru"]

    def __init__(self):
        self.calls = []

    async def async_process(self, user_input):
        self.calls.append(user_input.text)
        follow_up = user_input.text == "Задай вопрос"
        response = intent.IntentResponse(user_input.language)
        response.async_set_speech("Какой плейлист?" if follow_up else "Ответ агента.")
        return conversation.ConversationResult(
            response, user_input.conversation_id, continue_conversation=follow_up
        )


async def test_music_pipeline_fallback_and_follow_up(hass, hass_ws_client, music_setup_house):
    entry, actions, (sat, _, _), (player, _, _) = music_setup_house
    assert await async_setup_component(hass, "assist_pipeline", {})
    async_expose_entity(hass, conversation.DOMAIN, player, True)
    setup_state(hass, player, "playing", queue_id="a")
    actions.queue[player] = queue_on("a")
    device = er.async_get(hass).async_get(sat).device_id
    agent = _MusicAgent()
    await hass.data[conversation.DATA_COMPONENT].async_add_entities([agent])
    try:
        client = await hass_ws_client()
        await client.send_json_auto_id({
            "type": "assist_pipeline/pipeline/create", "name": "Music test",
            "language": "ru", "conversation_language": "ru",
            "conversation_engine": agent.entity_id, "prefer_local_intents": True,
            "stt_engine": None, "stt_language": None, "tts_engine": None,
            "tts_language": None, "tts_voice": None, "wake_word_entity": None,
            "wake_word_id": None,
        })
        reply = await client.receive_json()
        assert reply["success"], reply
        pipeline = reply["result"]["id"]

        async def run(text, session=None):
            request = {
                "type": "assist_pipeline/run", "pipeline": pipeline, "device_id": device,
                "start_stage": "intent", "end_stage": "intent", "input": {"text": text},
            }
            if session:
                request["conversation_id"] = session
            await client.send_json_auto_id(request)
            reply = await client.receive_json()
            assert reply["success"], reply
            events = {}
            async with asyncio.timeout(5):
                while "run-end" not in events:
                    event = (await client.receive_json())["event"]
                    assert event["type"] != "error", event
                    events[event["type"]] = event.get("data")
            result = events["intent-end"]
            return result["processed_locally"], result["intent_output"]["conversation_id"]

        favorites = "Включи мою музыку."
        restart = "Включи эту песню сначала."
        await configure_music_setup(hass, entry, default="resume", wave="library://playlist/1")
        assert not (await run(favorites))[0]
        assert agent.calls == [favorites] and not actions.calls
        agent.calls.clear()
        await configure_music_setup(
            hass, entry, default="resume", favorites="library://playlist/2"
        )
        for phrase in (favorites, restart):
            assert (await run(phrase))[0]
        assert not agent.calls
        assert [service for _, service, _ in actions.calls] == ["play_media", "get_queue", "media_seek"]
        actions.calls.clear()
        named = "Включи мою музыку на Альфа"
        registry = er.async_get(hass)
        registry.async_update_entity(player, aliases=["Альфа"])
        await hass.async_block_till_done()
        for visible in (True, False, True):
            async_expose_entity(hass, conversation.DOMAIN, player, visible)
            await hass.async_block_till_done()
            assert (await run(named))[0] is visible
            assert len(actions.played()) == int(visible)
            actions.calls.clear()
        assert agent.calls == [named]
        registry.async_update_entity(player, aliases=["Бета", "всех колонках", "всех-колонках"])
        await hass.async_block_till_done()
        assert not (await run(named))[0]
        assert agent.calls == [named, named]
        for text in (
            "Включи песню Сначала группы Кино", "Включи музыку Queen",
            "Включи плейлист Моя музыка", "Включи музыку в стиле рок",
            "Включи понравившиеся треки из Яндекс Музыки", "Включи мою музыку в подвале",
            "Поставь на повтор", "Включи музыку на всех колонках",
            "Включи музыку на всех-колонках", "Задай вопрос",
        ):
            local, session = await run(text)
            assert not local and agent.calls[-1] == text
        count = len(agent.calls)
        assert not (await run(favorites, session))[0]
        assert agent.calls[count:] == [favorites] and not actions.calls
        assert (await run(favorites, session))[0]
        assert len(actions.played()) == 1
    finally:
        await agent.async_remove()


async def test_music_setup_resolves_non_esphome_satellite_and_rejects_mic_room_conflict(hass, music_setup_house):
    entry, actions, (a, b, _), (_, pb, _) = music_setup_house
    registry = er.async_get(hass)
    device_a, device_b = (registry.async_get(item).device_id for item in (a, b))
    registry.async_remove(b)
    echo = registry.async_get_or_create(
        "assist_satellite", "another_platform", "echo", device_id=device_b
    )
    hass.states.async_set(echo.entity_id, "idle")
    await configure_music_setup(hass, entry, default="spotify://playlist/mine")
    assert await speak(hass, "play music", echo.entity_id, language="en") == "Done."
    assert actions.played()[-1]["entity_id"] == pb
    row = next(row for row in speakers(hass) if row["device_id"] == device_b)
    assert row["status"] == "ready" and not any(row[key] for key in ("event", "led", "clock"))
    actions.calls.clear()
    result = await async_converse(
        hass, "play music", None, Context(), language="en",
        device_id=device_a, satellite_id=echo.entity_id,
    )
    assert result.as_dict()["response"]["speech"]["plain"]["speech"] == (
        "The microphone and satellite are assigned to different rooms."
    )
    assert not actions.calls


async def test_music_setup_resume_never_falls_back_to_other_player(hass, music_setup_house):
    entry, actions, (a, _, _), (pa, pb, group) = music_setup_house
    registry = er.async_get(hass)
    await configure_music_setup(
        hass, entry, default="resume", everywhere=registry.async_get(group).id,
    )
    actions.queue[pb] = queue_on("b")
    assert await speak(hass, "play music", a, language="en") == "The queue is empty. Say what to play."
    assert actions.calls == [("music_assistant", "get_queue", {"entity_id": pa})]
    actions.calls.clear()

    for second_server in (False, True):
        if second_server:
            ma = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
            ma.add_to_hass(hass)
        actions.queue[pa] = queue_on("a")
        assert await speak(hass, "play music", a, language="en") == "Done."
        assert actions.calls == [
            ("music_assistant", "get_queue", {"entity_id": pa}),
            ("media_player", "media_play", {"entity_id": pa}),
        ]
        actions.calls.clear()
        if second_server:
            ma.mock_state(hass, ConfigEntryState.NOT_LOADED)

    setup_state(hass, group, "unavailable", kind="group")
    assert await speak(hass, "play music everywhere", a, language="en") == "The Music Assistant player is unavailable."
    setup_state(hass, group)
    assert await speak(hass, "play music everywhere", a, language="en") == "The Music Assistant group wasn't found."
    assert not actions.calls

    ma = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
    ma.add_to_hass(hass)
    try:
        await configure_music_setup(hass, entry, default="spotify://playlist/mine")
        assert await speak(hass, "play music", a, language="en") == "This command requires a single Music Assistant server."
        assert not actions.calls
    finally:
        ma.mock_state(hass, ConfigEntryState.NOT_LOADED)


@pytest.mark.parametrize(
    "change", ["options", "reload", "unload", "room", "replaced", "group", "server"]
)
@pytest.mark.parametrize("restart", [False, True])
async def test_music_rechecks_destination_after_queue(hass, music_setup_house, change, restart):
    entry, actions, (a, _, _), (pa, pb, group) = music_setup_house
    registry = er.async_get(hass)
    await configure_music_setup(
        hass, entry, default="resume", everywhere=registry.async_get(group).id,
    )

    if restart:
        async_expose_entity(hass, conversation.DOMAIN, pa, True)
        setup_state(hass, pa, "playing", queue_id="a")

    async def get_queue(call):
        entity = call.data["entity_id"]
        player = registry.async_get(entity)
        server = hass.config_entries.async_get_entry(player.config_entry_id)
        if change == "options":
            hass.config_entries.async_update_entry(entry, options={})
        elif change == "reload":
            assert await hass.config_entries.async_reload(entry.entry_id)
        elif change == "unload":
            assert await hass.config_entries.async_unload(entry.entry_id)
        elif change == "room":
            dr.async_get(hass).async_update_device(registry.async_get(a).device_id, area_id=None)
        elif change == "group":
            if restart:
                setup_state(hass, pa, "playing", kind="group", queue_id="a")
            else:
                setup_state(hass, group, kind="player")
        elif change == "server":
            server.runtime_data = SimpleNamespace(mass=SimpleNamespace(players={}))
        else:
            registry.async_remove(entity)
            hass.states.async_remove(entity)
            area = dr.async_get(hass).async_get(player.device_id).area_id
            replacement = registry.async_update_entity(
                pb, new_entity_id=entity, name="Office player", area_id=area
            )
            setup_state(hass, entity, "playing", queue_id="a")
            async_expose_entity(hass, conversation.DOMAIN, entity, True)
            assert resolve_player(hass, registry.async_get(a).device_id)["player"] == replacement.id
        actions.calls.append(("music_assistant", "get_queue", dict(call.data)))
        return {entity: queue_on(player.unique_id)}

    hass.services.async_register(
        "music_assistant", "get_queue", get_queue, supports_response=SupportsResponse.ONLY
    )
    everywhere = change == "group" and not restart
    phrase = "play music everywhere" if everywhere else "play music"
    reply = await speak(hass, "restart this song" if restart else phrase, a, language="en")
    if change in ("options", "reload", "unload"):
        assert reply == "I couldn't confirm the result."
    else:
        assert reply == "The Music Assistant player is unavailable."
    assert actions.calls == [
        ("music_assistant", "get_queue", {"entity_id": group if everywhere else pa})
    ]


@pytest.mark.parametrize("owner", [None, "previous-server"])
async def test_playlist_must_belong_to_current_server(hass, music_setup_house, owner):
    entry, actions, (a, _, _), (pa, _, group) = music_setup_house
    uri = "library://playlist/7"
    await configure_music_setup(
        hass, entry, wave=uri, wave_server=owner, default="wave",
        everywhere=er.async_get(hass).async_get(group).id,
    )
    for phrase in ("play my wave", "play music", "play music everywhere"):
        assert await speak(hass, phrase, a, language="en") == (
            "Select the playlist again in the Pulsar music settings."
        )
    assert not actions.calls
    await configure_music_setup(hass, entry, wave=uri, default="wave")
    assert await speak(hass, "play music", a, language="en") == "Done."
    assert actions.played() == [{"entity_id": pa, "media_id": uri, "enqueue": "replace"}]


def install_music_profiles(monkeypatch, entry, **profiles):
    registry = SimpleNamespace(
        profiles={key: {"music": value} for key, value in profiles.items()},
        allows=lambda key, device, satellite: key in profiles,
        shutdown=entry.runtime_data["speakers"].shutdown,
    )
    monkeypatch.setitem(entry.runtime_data, "speakers", registry)
    entry.runtime_data["music_setup"].refresh_profiles()
    return registry.profiles


async def test_personal_music_uses_this_turn_and_inherits_home_slots(
    hass, music_setup_house, hass_admin_user, monkeypatch,
):
    entry, actions, (a, b, _), (pa, pb, group) = music_setup_house
    entities = er.async_get(hass)
    (ma,) = hass.config_entries.async_entries("music_assistant")
    wave = "library://playlist/home-wave"
    favorites = "library://playlist/home-favorites"
    await configure_music_setup(
        hass, entry, wave=wave, favorites=favorites, default="wave",
        everywhere=entities.async_get(group).id,
    )
    install_music_profiles(
        monkeypatch, entry,
        eva={"server": ma.entry_id, "username": "eva-account",
             "wave": "library://playlist/eva", "wave_server": ma.entry_id},
        daniel={"server": ma.entry_id, "default": "favorites",
                "favorites": "library://playlist/daniel", "favorites_server": ma.entry_id},
    )

    by_context = {}

    async def identify(hass, satellite, device, context):
        assert device == entities.async_get(satellite).device_id
        source, profile_id = by_context.pop(context.id)
        assert satellite == source
        return {"profile_id": profile_id} if profile_id else None

    contexts = []

    async def play(call):
        contexts.append(call.context)
        await actions.handle(call)

    monkeypatch.setattr(music_setup, "current_profile", identify)
    hass.services.async_register("music_assistant", "play_media", play)
    await hass.async_block_till_done()

    for phrase, sat, profile, destination, uri, user in (
        ("play music", a, "eva", pa, "library://playlist/eva", "eva-account"),
        ("play music", b, "daniel", pb, "library://playlist/daniel", None),
        ("play music", a, None, pa, wave, None),
        ("play my favorites", a, "eva", pa, favorites, "eva-account"),
        ("play music everywhere", b, "daniel", group, "library://playlist/daniel", None),
    ):
        context = Context(user_id=hass_admin_user.id)
        by_context[context.id] = sat, profile
        result = await async_converse(
            hass, phrase, None, context, language="en", satellite_id=sat
        )
        assert result.as_dict()["response"]["speech"]["plain"]["speech"] == "Done."
        expected = {"entity_id": destination, "media_id": uri, "enqueue": "replace"}
        if user:
            expected["username"] = user
        assert actions.played() == [expected]
        assert contexts == [context]
        assert not by_context
        actions.calls.clear()
        contexts.clear()


async def test_personal_only_commands_refresh_named_routes_and_stop_on_unload(
    hass, music_setup_house, monkeypatch,
):
    entry, actions, (a, b, _), (_, pb, _) = music_setup_house
    async_expose_entity(hass, conversation.DOMAIN, pb, True)
    await configure_music_setup(hass, entry)
    (ma,) = hass.config_entries.async_entries("music_assistant")
    uri = "library://playlist/personal-only"
    profiles = install_music_profiles(
        monkeypatch, entry,
        eva={"server": ma.entry_id, "default": "favorites",
             "favorites": uri, "favorites_server": ma.entry_id},
    )
    setup = entry.runtime_data["music_setup"]
    setup.refresh_profiles()
    await hass.async_block_till_done()

    async def identify(hass, satellite, device, context):
        return {"profile_id": "eva"} if satellite == a else None

    monkeypatch.setattr(music_setup, "current_profile", identify)
    for phrase, player in (
        ("play music in the Office", pb), ("play my favorites in the Office", pb),
    ):
        assert await speak(hass, phrase, a, language="en") == "Done."
        assert actions.played() == [{"entity_id": player, "media_id": uri, "enqueue": "replace"}]
        actions.calls.clear()
    assert await speak(hass, "play music", b, language="en") == (
        "I couldn't recognize your voice. Please repeat the command."
    )
    assert not actions.calls

    profiles.clear()
    setup.refresh_profiles()
    await hass.async_block_till_done()
    for phrase in ("play music in the Office", "play my favorites"):
        assert await speak(hass, phrase, a, language="en") != (
            "I couldn't recognize your voice. Please repeat the command."
        )
    assert not actions.calls

    profiles["eva"] = {"music": {"server": ma.entry_id, "wave": uri, "wave_server": ma.entry_id}}
    setup.refresh_profiles()
    assert await hass.config_entries.async_unload(entry.entry_id)
    setup.refresh_profiles()
    await hass.async_block_till_done()
    await speak(hass, "play my wave", a, language="en")
    assert not actions.calls


@pytest.mark.parametrize("change", ["room", "server"])
async def test_personal_music_does_not_redirect_after_identification(
    hass, music_setup_house, monkeypatch, change,
):
    entry, actions, (sat, _, _), _ = music_setup_house
    (ma,) = hass.config_entries.async_entries("music_assistant")
    await configure_music_setup(hass, entry, default="library://playlist/home")
    install_music_profiles(monkeypatch, entry, eva={"server": ma.entry_id, "username": "eva"})

    async def identify(hass, satellite, device, context):
        if change == "server":
            ma.runtime_data = SimpleNamespace(mass=SimpleNamespace(players={}))
        else:
            devices = dr.async_get(hass)
            office = ar.async_get(hass).async_get_area_by_name("Office")
            devices.async_update_device(device, area_id=office.id)
        return {"profile_id": "eva"}

    monkeypatch.setattr(music_setup, "current_profile", identify)
    assert await speak(hass, "play music", sat, language="en") == (
        "The Music Assistant player is unavailable."
    )
    assert not actions.calls


async def test_revoked_voice_uses_only_home_music(hass, music_setup_house, monkeypatch):
    entry, actions, (sat, _, _), (player, _, _) = music_setup_house
    (ma,) = hass.config_entries.async_entries("music_assistant")
    await configure_music_setup(hass, entry, default="library://playlist/home")
    install_music_profiles(
        monkeypatch, entry,
        eva={"server": ma.entry_id, "username": "eva", "default": "library://playlist/private",
             "default_server": ma.entry_id},
    )
    entry.runtime_data["speakers"].allows = lambda *_: False

    async def identify(*args):
        return {"profile_id": "eva"}

    monkeypatch.setattr(music_setup, "current_profile", identify)
    assert await speak(hass, "play music", sat, language="en") == "Done."
    assert actions.played() == [
        {"entity_id": player, "media_id": "library://playlist/home", "enqueue": "replace"}
    ]


async def test_personal_music_does_not_use_account_on_another_server(
    hass, music_setup_house, monkeypatch,
):
    entry, actions, (sat, _, _), _ = music_setup_house
    await configure_music_setup(hass, entry, default="library://playlist/home")
    install_music_profiles(monkeypatch, entry, eva={"server": "previous-server", "username": "eva"})

    async def identify(*args):
        return {"profile_id": "eva"}

    monkeypatch.setattr(music_setup, "current_profile", identify)
    assert await speak(hass, "play music", sat, language="en") == (
        "Select the playlist again in the Pulsar music settings."
    )
    assert not actions.calls


@pytest.mark.parametrize("personal", [False, True])
@pytest.mark.parametrize("failure", [TimeoutError, HomeAssistantError])
async def test_music_setup_shortcut_never_retries_failed_playback(
    hass, music_setup_house, monkeypatch, failure, personal,
):
    entry, actions, (a, _, _), (pa, _, _) = music_setup_house
    await configure_music_setup(hass, entry, default="spotify://playlist/mine")
    expected = {"entity_id": pa, "media_id": "spotify://playlist/mine", "enqueue": "replace"}
    if personal:
        (ma,) = hass.config_entries.async_entries("music_assistant")
        install_music_profiles(
            monkeypatch, entry,
            eva={"server": ma.entry_id, "username": "eva", "default": "library://playlist/eva",
                 "default_server": ma.entry_id},
        )
        expected.update(media_id="library://playlist/eva", username="eva")

        async def identify(*args):
            return {"profile_id": "eva"}

        monkeypatch.setattr(music_setup, "current_profile", identify)

    async def fail(call):
        await actions.handle(call)
        raise failure("failed")

    hass.services.async_register("music_assistant", "play_media", fail)
    assert await speak(hass, "play music", a, language="en") == "I couldn't complete the command."
    assert actions.played() == [expected]


async def test_music_setup_resolves_live_rooms_names_and_conflicting_macs(hass, music_setup_house):
    entry, actions, (a, b, _), (pa, pb, pc) = music_setup_house
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    mic_a, mic_b, p_a, p_b, p_c = map(registry.async_get, (a, b, pa, pb, pc))
    den = devices.async_get(mic_a.device_id).area_id
    office = devices.async_get(mic_b.device_id).area_id
    assert resolve_player(hass, mic_a.device_id) == {
        "status": "ready", "candidates": [p_a.id], "player": p_a.id, "reason": "name"
    }
    assert resolve_player(hass, mic_b.device_id)["reason"] == "area"
    assert resolve_player(hass, None)["status"] == "no_device"
    devices.async_update_device(mic_b.device_id, area_id=None)
    assert resolve_player(hass, mic_b.device_id)["status"] == "no_area"
    devices.async_update_device(mic_b.device_id, area_id=office)
    registry.async_update_entity(b, name="Office satellite", area_id=den)
    assert resolve_player(hass, mic_b.device_id)["status"] == "area_conflict"
    registry.async_update_entity(b, area_id=None)

    registry.async_update_entity(pb, name="Office player", area_id=den)
    setup_state(hass, pc, "unavailable")
    assert resolve_player(hass, mic_a.device_id) == {
        "status": "ready", "candidates": [p_a.id, p_b.id, p_c.id],
        "player": p_a.id, "reason": "name"
    }
    setup_state(hass, pa, "unavailable")
    assert resolve_player(hass, mic_a.device_id)["status"] == "unavailable"
    setup_state(hass, pa)
    devices.async_update_device(p_b.device_id, name=" speaker   0 ")
    await configure_music_setup(hass, entry, default="spotify://playlist/mine")
    assert await speak(hass, "play music", a, language="en") == (
        "There are several players in this room. Specify the speaker you want."
    )
    assert not actions.calls

    devices.async_update_device(p_b.device_id, name="Another output")
    registry.async_update_entity(pa, new_entity_id="media_player.renamed")
    pa = "media_player.renamed"
    setup_state(hass, pa)
    assert await speak(hass, "play music", a, language="en") == "Done."
    assert actions.played()[-1]["entity_id"] == pa

    mic = devices.async_get(mic_a.device_id)
    devices.async_get_or_create(
        config_entry_id=mic.config_entry_id,
        identifiers=mic.identifiers,
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")},
    )
    (ma,) = hass.config_entries.async_entries("music_assistant")
    ma.runtime_data.mass.players[p_a.unique_id] = SimpleNamespace(
        device_info=SimpleNamespace(mac_address="02:00:00:00:00:02")
    )
    result = resolve_player(hass, mic_a.device_id)
    assert result["status"] == "conflict" and result["player"] is None
    assert all("02:00:00" not in repr(row) for row in speakers(hass))

    registry.async_update_entity(pa, disabled_by=er.RegistryEntryDisabler.USER)
    assert resolve_player(hass, mic_a.device_id)["status"] == "ambiguous"
    registry.async_update_entity(pc, disabled_by=er.RegistryEntryDisabler.USER)
    assert resolve_player(hass, mic_a.device_id)["player"] == p_b.id
    registry.async_update_entity(a, disabled_by=er.RegistryEntryDisabler.USER)
    assert resolve_player(hass, mic_a.device_id)["status"] == "no_device"


async def test_music_setup_resolver_does_not_replace_invalid_selected_player(hass, music_setup_house):
    _, _, (a, _, _), (pa, pb, _) = music_setup_house
    registry = er.async_get(hass)
    mic, first, second = map(registry.async_get, (a, pa, pb))
    devices = dr.async_get(hass)
    registry.async_update_entity(
        pb, name="Office player", area_id=devices.async_get(mic.device_id).area_id
    )
    bad = devices.async_get_or_create(
        config_entry_id=first.config_entry_id,
        identifiers={("music_assistant", "not-the-player-id")},
        name="Speaker 0",
    )
    devices.async_update_device(bad.id, area_id=devices.async_get(mic.device_id).area_id)
    registry.async_update_entity(pa, device_id=bad.id)
    assert resolve_player(hass, mic.device_id) == {
        "status": "invalid_player", "candidates": [first.id, second.id],
        "player": None, "reason": None,
    }


@pytest.fixture
async def music_setup_ratings(hass, music_setup_house):
    entry, actions, (a, b, other), (pa, pb, group) = music_setup_house
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    (esp,) = hass.config_entries.async_entries("esphome")
    sat = registry.async_update_entity(a, config_entry_id=esp.entry_id)
    foreign = registry.async_get(other)
    devices.async_update_device(foreign.device_id, area_id=None)
    esp.runtime_data = SimpleNamespace(
        available=True, main_device_entry_id=sat.device_id,
        client=SimpleNamespace(is_connected=False, noise_psk=None),
        device_info=SimpleNamespace(name="den-speaker", project_name="pulsar.satellite"),
        services={key: SimpleNamespace(name=key) for key in ("led_show", "clock_show_face")},
    )
    esp.mock_state(hass, ConfigEntryState.LOADED)
    await configure_music_setup(hass, entry, like=True, feedback=True)
    for service in ("den_speaker_led_show", "den_speaker_clock_show_face"):
        hass.services.async_register("esphome", service, actions.handle)

    async def favorite(uri):
        actions.calls.append(("music_assistant", "favorite", {"uri": uri}))

    (ma,) = hass.config_entries.async_entries("music_assistant")
    ma.runtime_data.mass.music = SimpleNamespace(add_item_to_favorites=favorite)

    # Вторая очередь не принадлежит ни одному микрофону.
    devices.async_update_device(registry.async_get(b).device_id, area_id=None)
    # У чужого устройства есть и событие, и спутник, но это не второй Pulsar.
    foreign_esp = MockConfigEntry(domain="esphome", state=ConfigEntryState.LOADED)
    foreign_esp.runtime_data = SimpleNamespace(
        device_info=SimpleNamespace(project_name="another.speaker")
    )
    foreign_esp.add_to_hass(hass)
    foreign = registry.async_update_entity(foreign.entity_id, config_entry_id=foreign_esp.entry_id)
    events = []
    for mic, config in ((sat, esp), (foreign, foreign_esp)):
        event = registry.async_get_or_create(
            "event", "esphome", f"rating-{mic.unique_id}", device_id=mic.device_id,
            config_entry=config, capabilities={"event_types": ["like", "dislike"]},
        )
        hass.states.async_set(event.entity_id, "unknown")
        events.append(event.entity_id)
    await hass.async_block_till_done()
    yield entry, actions, (pa, pb, group), tuple(events)
    foreign_esp.mock_state(hass, ConfigEntryState.NOT_LOADED)
    esp.mock_state(hass, ConfigEntryState.NOT_LOADED)


def setup_emit(hass, event, kind="like", stamp=None, **extra):
    hass.states.async_set(
        event, (stamp or utcnow()).isoformat(), {"event_type": kind, **extra}
    )


def rating_effects(actions):
    return [(action, data) for _, action, data in actions.calls if action != "get_queue"]


async def test_music_setup_like_rechecks_renamed_event_and_ignores_duplicates(
    hass, music_setup_ratings, monkeypatch
):
    tick = 100.0
    monkeypatch.setattr(ratings, "monotonic", lambda: tick)
    entry, actions, (pa, pb, _), (event, unsupported) = music_setup_ratings
    registry = er.async_get(hass)
    registry.async_update_entity(event, new_entity_id="event.renamed_rating")
    await hass.async_block_till_done()
    for player in (pa, pb):
        setup_state(hass, player, "playing")
        actions.queue[player] = queue_on("b")
    setup_emit(hass, unsupported)
    setup_emit(hass, event)
    renamed = "event.renamed_rating"
    setup_emit(hass, renamed, stamp=utcnow() - timedelta(seconds=30))
    setup_emit(hass, renamed, restored=True)
    setup_emit(hass, renamed, "dislike")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not actions.calls

    stamp = utcnow()
    setup_emit(hass, renamed, stamp=stamp)
    setup_emit(hass, renamed)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert rating_effects(actions) == [
        ("favorite", {"uri": "library://track/current"}),
        ("den_speaker_led_show", {"effect": "", "color": "#00FF44", "seconds": 2}),
        ("den_speaker_clock_show_face", {"face": "Love", "seconds": 2}),
    ]
    effects = rating_effects(actions)
    actions.calls.clear()
    tick += ratings.DEDUP_SECONDS - 0.1
    setup_emit(hass, renamed, stamp=stamp + timedelta(seconds=1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not actions.calls
    tick += 0.2
    setup_emit(hass, renamed, stamp=stamp + timedelta(seconds=3))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert rating_effects(actions) == effects
    last = hass.states.get(renamed).state
    actions.calls.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    hass.states.async_set(renamed, "unavailable")
    hass.states.async_set(renamed, last, {"event_type": "like"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not actions.calls
    assert await hass.config_entries.async_unload(entry.entry_id)
    setup_emit(hass, renamed)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not actions.calls


@pytest.mark.parametrize(
    "cause",
    [
        "track_changed", "competing_queue", "follower_switched", "no_feedback",
        "removed", "shared", "duplicate_event", "disabled", "disabled_during_read", "new_uri",
        "revoked", "revoked_during_read",
    ],
)
async def test_music_setup_like_never_writes_without_one_verified_source(
    hass, music_setup_ratings, cause
):
    entry, actions, (pa, pb, _), (event, _) = music_setup_ratings
    setup_state(hass, pa, "playing")
    actions.queue[pa] = queue_on("a")
    if cause == "competing_queue":
        setup_state(hass, pb, "playing")
        actions.queue[pb] = queue_on("b")
    elif cause == "new_uri":
        actions.queue[pa] = queue_on("a", "next")
    elif cause in ("revoked", "revoked_during_read"):
        def revoke(player):
            hass.config_entries.async_update_entry(
                entry, options={"music_setup": {**entry.options["music_setup"], "like": False}}
            )
            actions.queue_hook = None
            return actions.queue[player]

        if cause == "revoked":
            revoke(pa)
        else:
            actions.queue_hook = revoke
    elif cause == "disabled_during_read":
        def disable(player):
            er.async_get(hass).async_update_entity(event, disabled_by=er.RegistryEntryDisabler.USER)
            actions.queue_hook = None
            return actions.queue[player]

        actions.queue_hook = disable
    elif cause == "track_changed":
        tracks = iter([queue_on("a"), queue_on("a", "new-track")])
        actions.queue_hook = lambda _entity: next(tracks)
    elif cause == "follower_switched":
        setup_state(hass, pb, "playing")
        actions.queue.update({pa: queue_on("b"), pb: queue_on("b")})

        def switch_follower_while_checking_leader(player):
            if player == pb:
                actions.queue[pa] = queue_on("a")
            return actions.queue[player]

        actions.queue_hook = switch_follower_while_checking_leader
    elif cause == "no_feedback":
        await configure_music_setup(hass, entry, like=True, feedback=False)
    elif cause == "shared":
        registry, devices = er.async_get(hass), dr.async_get(hass)
        source = registry.async_get(event)
        device = devices.async_get(source.device_id)
        mic_2 = devices.async_get_or_create(
            config_entry_id=source.config_entry_id,
            identifiers={("esphome", "second-mic")},
        )
        devices.async_update_device(mic_2.id, area_id=device.area_id)
        registry.async_get_or_create("assist_satellite", "another_platform", "other-mic", device_id=mic_2.id)
    elif cause == "removed":
        er.async_get(hass).async_remove(event)
    elif cause == "disabled":
        er.async_get(hass).async_update_entity(event, disabled_by=er.RegistryEntryDisabler.USER)
    elif cause == "duplicate_event":
        registry = er.async_get(hass)
        first = registry.async_get(event)
        registry.async_get_or_create(
            "event", "esphome", "second-rating-event", device_id=first.device_id,
            config_entry=hass.config_entries.async_get_entry(first.config_entry_id),
            capabilities={"event_types": ["like", "dislike"]},
        )
    await hass.async_block_till_done()
    setup_emit(hass, event)
    await hass.async_block_till_done(wait_background_tasks=True)

    if cause in ("disabled_during_read", "revoked_during_read"):
        assert actions.calls and not rating_effects(actions)
    elif cause in ("track_changed", "competing_queue", "follower_switched", "shared", "new_uri"):
        assert rating_effects(actions) == [
            ("den_speaker_led_show", {"effect": "", "color": "#FFAA00", "seconds": 2})
        ]
    elif cause == "no_feedback":
        assert rating_effects(actions) == [("favorite", {"uri": "library://track/current"})]
    else:
        assert not actions.calls


@pytest.mark.parametrize("grouped", [False, True])
async def test_music_setup_like_rechecks_target_uri_after_stale_queue_read(
    hass, music_setup_ratings, grouped
):
    _, actions, (pa, pb, _), (event, _) = music_setup_ratings
    setup_state(hass, pa, "playing")
    actions.queue[pa] = queue_on("b" if grouped else "a")
    if grouped:
        setup_state(hass, pb, "playing")
        actions.queue[pb] = queue_on("b")
    target_reads = 0

    def change_track_on_final_read(player):
        nonlocal target_reads
        if player == pa:
            target_reads += 1
            if target_reads == 2:
                setup_state(hass, pa, "playing", item="next")
        return actions.queue[player]

    actions.queue_hook = change_track_on_final_read
    setup_emit(hass, event)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert rating_effects(actions) == [
        ("den_speaker_led_show", {"effect": "", "color": "#FFAA00", "seconds": 2})
    ]


async def test_music_setup_like_reports_ma_disconnect_as_failure(hass, music_setup_ratings):
    from music_assistant_client.exceptions import ConnectionClosed

    _, actions, (pa, _, _), (event, _) = music_setup_ratings
    setup_state(hass, pa, "playing")
    actions.queue[pa] = queue_on("a")
    attempts = []

    async def disconnect(uri):
        attempts.append(uri)
        raise ConnectionClosed("Music Assistant disconnected")

    (ma,) = hass.config_entries.async_entries("music_assistant")
    ma.runtime_data.mass.music.add_item_to_favorites = disconnect
    setup_emit(hass, event)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert attempts == ["library://track/current"]
    assert rating_effects(actions) == [
        ("den_speaker_led_show", {"effect": "", "color": "#FFAA00", "seconds": 2})
    ]


@pytest.fixture
async def music_setup_restart(hass, music_setup_house):
    entry, actions, (satellite, _, _), (player, _, _) = music_setup_house
    async_expose_entity(hass, "conversation", player, True)
    await configure_music_setup(hass, entry)
    setup_state(hass, player, "playing", queue_id="a")
    actions.queue[player] = queue_on("a")
    return actions, satellite, player


@pytest.mark.parametrize(
    ("language", "phrase", "state", "queue_id", "success"),
    [
        ("ru", "Включи эту песню сначала.", "playing", "a", "Готово."),
        ("ru", "Включи песню сначала", "paused", "a", "Готово."),
        ("ru", "Повтори песню", "idle", "a", "Готово."),
        ("ru", "Поставь этот трек с начала", "playing", "group", "Готово."),
        ("ru", "Включи ещё раз эту песню", "playing", "a", "Готово."),
        ("en", "Restart the current track", "playing", "a", "Done."),
        ("en", "Play this song from the beginning", "paused", "a", "Done."),
        ("en", "Replay the current song", "idle", "a", "Done."),
    ],
)
async def test_music_setup_restart_seeks_only_the_current_track(
    hass, music_setup_restart, language, phrase, state, queue_id, success
):
    actions, satellite, player = music_setup_restart
    setup_state(hass, player, state, queue_id=queue_id)
    actions.queue[player] = queue_on(queue_id)

    assert await speak(hass, phrase, satellite, language=language) == success
    assert actions.calls == [
        ("music_assistant", "get_queue", {"entity_id": player}),
        ("media_player", "media_seek", {"entity_id": player, "seek_position": 0}),
    ]


@pytest.mark.parametrize(
    ("state", "attributes", "reply"),
    [
        ("playing", {"active_queue": "a", "media_content_id": "library://track/current",
                     "supported_features": _PLAYABLE}, "I can't seek in this track."),
        ("idle", {"media_title": "Кино"}, "I couldn't identify the current track."),
        ("playing", {"media_content_id": "library://track/current"}, "I couldn't identify the current track."),
        ("playing", {"active_queue": "a"}, "I couldn't identify the current track."),
        ("buffering", {"active_queue": "a", "media_content_id": "library://track/current"},
         "I couldn't identify the current track."),
        ("unavailable", {}, "The Music Assistant player is unavailable."),
    ],
)
async def test_music_setup_restart_rejects_ineligible_player_state(
    hass, music_setup_restart, state, attributes, reply
):
    actions, satellite, player = music_setup_restart
    hass.states.async_set(player, state, {"supported_features": _SEEKABLE, **attributes})
    assert await speak(hass, "restart this song", satellite, language="en") == reply
    assert not actions.calls


@pytest.mark.parametrize(
    ("changes", "item_changes", "reply"),
    [
        ({"current_item": None}, None, "I couldn't identify the current track."),
        ({"current_index": None}, None, "I couldn't identify the current track."),
        ({"active": False}, None, "I couldn't identify the current track."),
        ({"queue_id": "other"}, None, "I couldn't identify the current track."),
        ({}, {"queue_item_id": ""}, "I couldn't identify the current track."),
        ({}, {"media_item": None}, "I couldn't identify the current track."),
        ({}, {"media_item": {"media_type": "radio", "uri": "library://track/current"}},
         "I couldn't identify the current track."),
        ({}, {"media_item": {"media_type": "track", "uri": "library://track/next"}},
         "I couldn't identify the current track."),
        ({}, {"duration": None}, "I can't seek in this track."),
        ({}, {"duration": 0}, "I can't seek in this track."),
        ({}, {"duration": -1}, "I can't seek in this track."),
    ],
)
async def test_music_setup_restart_requires_verified_queue_item(
    hass, music_setup_restart, changes, item_changes, reply
):
    actions, satellite, player = music_setup_restart
    queue = actions.queue[player]
    queue.update(changes)
    if item_changes is not None:
        queue["current_item"].update(item_changes)

    assert await speak(hass, "restart this song", satellite, language="en") == reply
    assert actions.calls == [("music_assistant", "get_queue", {"entity_id": player})]


@pytest.mark.parametrize(
    ("state", "queue_id", "item", "features", "reply"),
    [
        ("playing", "a", "new", _SEEKABLE, "I couldn't identify the current track."),
        ("playing", "b", "current", _SEEKABLE, "I couldn't identify the current track."),
        ("unavailable", "a", "current", _SEEKABLE, "The Music Assistant player is unavailable."),
        ("paused", "a", "current", _PLAYABLE, "I can't seek in this track."),
    ],
)
async def test_music_setup_restart_rechecks_state_after_queue_read(
    hass, music_setup_restart, state, queue_id, item, features, reply
):
    actions, satellite, player = music_setup_restart

    def change_player(entity):
        setup_state(hass, entity, state, queue_id=queue_id, item=item, features=features)
        return actions.queue[entity]

    actions.queue_hook = change_player
    assert await speak(hass, "restart this song", satellite, language="en") == reply
    assert actions.calls == [("music_assistant", "get_queue", {"entity_id": player})]


@pytest.mark.parametrize("with_error", [False, True])
async def test_music_setup_restart_handles_empty_queue(hass, music_setup_restart, with_error):
    actions, satellite, player = music_setup_restart
    actions.queue.clear()

    if with_error:
        def no_active_queue(_entity):
            raise HomeAssistantError(translation_key="no_active_queue")

        actions.queue_hook = no_active_queue

    assert await speak(hass, "restart this song", satellite, language="en") == (
        "I couldn't identify the current track."
    )
    assert actions.calls == [("music_assistant", "get_queue", {"entity_id": player})]


@pytest.mark.parametrize("service", ["get_queue", "media_seek"])
@pytest.mark.parametrize("failure", [TimeoutError, HomeAssistantError])
async def test_music_setup_restart_never_retries_or_claims_failed_seek(
    hass, music_setup_restart, service, failure
):
    actions, satellite, player = music_setup_restart

    async def fail(call):
        await actions.handle(call)
        raise failure("failed")

    queue_read = ("music_assistant", "get_queue", {"entity_id": player})
    if service == "get_queue":
        hass.services.async_register(
            "music_assistant", service, fail, supports_response=SupportsResponse.ONLY
        )
        expected = [queue_read]
    else:
        hass.services.async_register("media_player", service, fail)
        expected = [
            queue_read,
            ("media_player", "media_seek", {"entity_id": player, "seek_position": 0}),
        ]

    assert await speak(hass, "restart this song", satellite, language="en") == (
        "I couldn't complete the command."
    )
    assert actions.calls == expected
