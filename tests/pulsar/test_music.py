"""Команды Music Assistant и локальный лайк на определённых плеерах."""

from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace

import pytest
from homeassistant.components.conversation import async_converse
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pulsar import ratings
from custom_components.pulsar.const import DOMAIN
from custom_components.pulsar.music_setup import resolve_player, speakers
from custom_components.pulsar.settings import music_setup_defaults

_PLAYABLE = MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.PLAY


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
        "current_item": {
            "queue_item_id": item,
            "media_item": {"media_type": "track", "name": "Кино", "uri": f"library://track/{item}"},
        },
    }


def setup_state(hass, player, state="idle", kind="player"):
    attrs = {"supported_features": _PLAYABLE, "mass_player_type": kind}
    if state == "playing":
        attrs["media_content_id"] = "library://track/current"
    hass.states.async_set(player, state, attrs)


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
async def test_resume_rechecks_destination_after_queue(hass, music_setup_house, change):
    entry, actions, (a, _, _), (pa, pb, group) = music_setup_house
    registry = er.async_get(hass)
    await configure_music_setup(
        hass, entry, default="resume", everywhere=registry.async_get(group).id,
    )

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
            setup_state(hass, entity)
            assert resolve_player(hass, registry.async_get(a).device_id)["player"] == replacement.id
        actions.calls.append(("music_assistant", "get_queue", dict(call.data)))
        return {entity: queue_on(player.unique_id)}

    hass.services.async_register(
        "music_assistant", "get_queue", get_queue, supports_response=SupportsResponse.ONLY
    )
    phrase = "play music everywhere" if change == "group" else "play music"
    await speak(hass, phrase, a, language="en")
    assert actions.calls == [
        ("music_assistant", "get_queue", {"entity_id": group if change == "group" else pa})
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


@pytest.mark.parametrize("failure", [TimeoutError, HomeAssistantError])
async def test_music_setup_shortcut_never_retries_failed_playback(hass, music_setup_house, failure):
    entry, actions, (a, _, _), (pa, _, _) = music_setup_house
    await configure_music_setup(hass, entry, default="spotify://playlist/mine")

    async def fail(call):
        await actions.handle(call)
        raise failure("failed")

    hass.services.async_register("music_assistant", "play_media", fail)
    assert await speak(hass, "play music", a, language="en") == "I couldn't complete the command."
    assert actions.played() == [{
        "entity_id": pa, "media_id": "spotify://playlist/mine", "enqueue": "replace"
    }]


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
