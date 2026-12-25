"""Маршрутизация сердечек и приватное хранение токенов Music Assistant."""

import logging
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestServer
import music_assistant_client
from music_assistant_client.exceptions import CannotConnect, ConnectionClosed
from music_assistant_models.errors import AuthenticationFailed
import pytest
from homeassistant.components.conversation import ConversationInput
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.helpers.aiohttp_client import HomeAssistantTCPConnector
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pulsar import ratings, speaker_api
from custom_components.pulsar.speaker_api import SpeakerError
from custom_components.pulsar.speaker_tokens import SpeakerTokens

PLAYER = "media_player.station"
SATELLITE = "assist_satellite.station"
EVENT = "event.station_rating"
URI = "library://track/the-track"


def user(user_id, username, *, enabled=True):
    return SimpleNamespace(user_id=user_id, username=username, enabled=enabled)


def queue(item_id="first", owner=None):
    return {
        "queue_id": "station",
        "current_item": {
            "queue_item_id": item_id,
            "userid": owner,
            "media_item": {"uri": URI, "media_type": "track"},
        },
    }


@pytest.fixture
async def rig(hass, monkeypatch):
    info = SimpleNamespace(server_id="the-server", schema_version=133, server_version="2.11.0")
    active = {"queue": queue()}
    writes, connections, feedback = [], [], []
    clients = {"fixture-eva": user("eva-uid", "eva"), "fixture-dan": user("dan-uid", "dan")}
    hooks = {}

    async def get_active_queue(command, *, require_schema, player_id):
        assert (command, require_schema, player_id) == (
            "player_queues/get_active_queue", 133, "station"
        )
        return active["queue"]

    async def add_ha(uri):
        writes.append(("ha-uid", uri))

    mass = SimpleNamespace(
        server_url="https://ma.example.invalid",
        server_info=info,
        player_queues={"station": SimpleNamespace(current_item=SimpleNamespace(queue_item_id="first"))},
        auth=SimpleNamespace(get_current_user=AsyncMock(return_value=user("ha-uid", "ha"))),
        music=SimpleNamespace(add_item_to_favorites=add_ha),
        send_command=get_active_queue,
    )
    server = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
    server.runtime_data = SimpleNamespace(mass=mass)
    server.add_to_hass(hass)

    class PrivateClient:
        def __init__(self, url, session, *, token):
            connections.append(url)
            self.token = token
            self.server_info = info
            self.auth = SimpleNamespace(get_current_user=self.authenticate)
            self.music = SimpleNamespace(add_item_to_favorites=self.add)

        async def __aenter__(self):
            # Версия клиента 1.8.1 на DEBUG пишет исходящий auth-кадр целиком.
            logging.getLogger("music_assistant_client.connection").debug("auth token=%s", self.token)
            return self

        async def __aexit__(self, *exc):
            pass

        async def authenticate(self):
            if hook := hooks.get("before_auth"):
                await hook()
            if self.token not in clients:
                raise AuthenticationFailed("credentials declined")
            return clients[self.token]

        async def add(self, uri):
            writes.append((clients[self.token].user_id, uri))

    monkeypatch.setattr(music_assistant_client, "MusicAssistantClient", PrivateClient)
    tokens = SpeakerTokens(hass)
    await tokens.load()
    profiles = {
        name: {"music": {"server": server.entry_id, "username": name}, "revision": 1}
        for name in ("eva", "dan")
    }
    registry = SimpleNamespace(tokens=tokens, profiles=profiles, allows=lambda key, device, sat: device == "device")
    entry = SimpleNamespace(runtime_data={"speakers": registry})
    station = ratings.RatingStation(
        "player-registry-id", PLAYER, server.entry_id, "station", EVENT,
        {"led_show": "led", "clock_show_face": "face"}, SATELLITE,
    )

    stations = [station]

    async def read_queue(player, context):
        assert any(row.player == player for row in stations)
        if hook := hooks.get("before_queue"):
            await hook()
        return active["queue"]

    async def feedback_call(domain, service, context, **data):
        feedback.append((service, data))

    music = SimpleNamespace(
        hass=hass, entry=entry, options={"like": True, "feedback": True}, current=lambda: True,
        state=hass.states.get, rating_stations=lambda: stations, queue=read_queue,
        call=feedback_call,
    )
    hass.states.async_set(PLAYER, "playing", {"media_content_id": URI, "active_queue": "station"})
    rater = ratings.Ratings(music)
    context = Context()
    conversation = ConversationInput("like this track", context, None, "device", SATELLITE, "en", "agent")
    turn = {"runtime": object(), "satellite_id": SATELLITE}
    monkeypatch.setattr(ratings, "active_station", lambda *_: turn)
    monkeypatch.setattr(speaker_api, "active_station", lambda *_: turn)

    async def bind(name, *, profile=None, credential=None):
        music = profiles[name]["music"]
        binding = await tokens.prepare(music, credential or f"fixture-{name}")
        await tokens.replace(profile or name, music, binding)

    async def short_like():
        await rater.handle(stations, station, EVENT, rater._playing(station), context)

    yield SimpleNamespace(
        tokens=tokens, profiles=profiles, bind=bind, short_like=short_like, mass=mass,
        writes=writes, connections=connections, clients=clients, hooks=hooks, active=active,
        feedback=feedback, conversation=conversation, rater=rater, stations=stations,
    )
    server.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_token_binding_is_private_persistent_and_unique(hass, rig, caplog):
    caplog.set_level(logging.DEBUG, logger="music_assistant_client.connection")
    await rig.bind("eva")
    with pytest.raises(SpeakerError) as error:
        await rig.bind("eva", profile="another-profile")
    assert error.value.code == "conflict"
    with pytest.raises(SpeakerError) as error:
        await rig.bind("eva", credential="fixture-dan")
    assert error.value.code == "invalid"
    assert "fixture-eva" not in caplog.text and "fixture-dan" not in caplog.text
    stored = SpeakerTokens(hass)
    await stored.load()
    assert stored.linked("eva") and not stored.linked("another-profile")
    await stored.remove_many(frozenset({"eva"}))
    restarted = SpeakerTokens(hass)
    await restarted.load()
    assert not restarted.linked("eva")


@pytest.mark.parametrize(("version", "schema"), [("2.10.9", 107), ("2.11.0", 100)])
async def test_token_rejected_before_connecting_to_unsupported_server(rig, version, schema):
    rig.mass.server_info.server_version = version
    rig.mass.server_info.schema_version = schema
    with pytest.raises(SpeakerError) as error:
        await rig.bind("eva")
    assert error.value.code == "invalid"
    assert not rig.connections


@pytest.mark.parametrize("case", ["matching", "redirect", "different_server"])
async def test_private_ma_local_hostname_checks_server_before_auth(hass, monkeypatch, socket_enabled, case):
    async def resolve(_connector, host):
        assert host == "music-assistant-addon"
        return [{
            "hostname": host, "host": "127.0.0.1", "port": 0,
            "family": socket.AF_INET, "proto": socket.IPPROTO_TCP, "flags": 0,
        }]

    monkeypatch.setattr(HomeAssistantTCPConnector, "async_resolve_host", resolve)
    auth_frames = []
    redirects = []

    async def ws(request):
        if case == "redirect":
            raise web.HTTPFound("/other")
        connection = web.WebSocketResponse()
        await connection.prepare(request)
        await connection.send_json({
            "server_id": "test", "server_version": "2.11.0", "schema_version": 133,
            "min_supported_schema_version": 28,
        })
        if case == "different_server":
            message = await connection.receive()
            if message.type == web.WSMsgType.TEXT:
                auth_frames.append(message.data)
            await connection.close()
            return connection
        frame = await connection.receive_json()
        auth_frames.append((frame["command"], frame["args"]))
        await connection.send_json({"message_id": frame["message_id"], "result": True})
        await connection.close()
        return connection

    async def other(request):
        redirects.append(request.path)
        return web.Response()

    app = web.Application()
    app.router.add_get("/ws", ws)
    app.router.add_get("/other", other)
    async with TestServer(app) as server:
        url = str(server.make_url("/").with_host("music-assistant-addon"))
        tokens = SpeakerTokens(hass)
        if case == "redirect":
            with pytest.raises(CannotConnect, match="Music Assistant redirect"):
                async with tokens._connect(url, "fixture-secret", "test"):
                    pytest.fail("Редирект не должен доходить до авторизации")
            assert not redirects and not auth_frames
        elif case == "different_server":
            with pytest.raises(AuthenticationFailed, match="Unexpected Music Assistant server"):
                async with tokens._connect(url, "fixture-secret", "original"):
                    pytest.fail("Другому серверу нельзя передавать токен")
            assert not auth_frames
        else:
            async with tokens._connect(url, "fixture-secret", "test") as client:
                assert client.server_info.server_id == "test"
                with pytest.raises(ConnectionClosed):
                    await client.connection.receive_message()
            assert auth_frames == [("auth", {"token": "fixture-secret"})]


async def test_private_ma_requires_tls_for_public_dns_result(hass, monkeypatch, socket_enabled):
    async def resolve(_connector, host):
        return [{
            "hostname": host, "host": "192.0.2.1", "port": 0,
            "family": socket.AF_INET, "proto": socket.IPPROTO_TCP, "flags": 0,
        }]

    monkeypatch.setattr(HomeAssistantTCPConnector, "async_resolve_host", resolve)
    with pytest.raises(CannotConnect, match="requires TLS outside private networks"):
        async with SpeakerTokens(hass)._connect("http://ma.example.invalid", "fixture-secret", "test"):
            pytest.fail("На внешнем адресе открытый WebSocket недопустим")


@pytest.mark.parametrize(
    ("owner", "selected"), [("eva-uid", "eva-uid"), (None, "ha-uid"), ("ha-uid", "ha-uid"),
                            ("unlinked-uid", None)],
)
async def test_short_like_uses_only_verified_queue_account(rig, owner, selected):
    await rig.bind("eva")
    rig.active["queue"] = queue(owner=owner)
    await rig.short_like()
    if selected:
        assert rig.writes == [(selected, URI)]
        assert [name for name, data in rig.feedback] == ["led", "face"]
    else:
        assert not rig.writes
        assert rig.feedback == [("led", {"effect": "", "color": "#FFAA00", "seconds": 2})]


@pytest.mark.parametrize("view", ["cache", "attribute", "missing"])
async def test_short_like_does_not_switch_accounts_before_first_queue_reply(hass, rig, view):
    await rig.bind("eva")
    rig.active["queue"] = queue(owner="ha-uid")
    if view != "cache":
        rig.mass.player_queues.clear()
    if view == "attribute":
        hass.states.async_set(PLAYER, "playing", {
            "media_content_id": URI, "active_queue": "station", "queue_item_id": "first",
        })

    async def switch():
        rig.active["queue"] = queue("next", "eva-uid")

    rig.hooks["before_queue"] = switch
    await rig.short_like()

    assert not rig.writes
    assert rig.feedback == [("led", {"effect": "", "color": "#FFAA00", "seconds": 2})]


@pytest.mark.parametrize(
    ("owner", "selected"), [(None, "ha-uid"), ("ha-uid", "ha-uid"), ("unlinked-uid", None)],
)
async def test_prerelease_reads_queue_owner_without_personal_writes(rig, owner, selected):
    rig.mass.server_info.server_version = "2.11.0rc13"
    rig.active["queue"] = queue(owner=owner)

    await rig.short_like()

    assert rig.writes == ([(selected, URI)] if selected else [])
    assert not rig.connections


@pytest.mark.parametrize("owner", ["ha-uid", "eva-uid"])
@pytest.mark.parametrize("change", [None, "queue", "state", "item", "uri", "owner"])
async def test_like_checks_followers_queue_as_last_rpc(hass, rig, owner, change):
    if owner == "eva-uid":
        await rig.bind("eva")
    target = rig.stations[0]
    target.ma_id = "follower"
    leader = ratings.RatingStation(
        "leader-registry-id", "media_player.leader", target.config_entry, "station", None, {},
    )
    rig.stations.append(leader)
    hass.states.async_set(leader.player, "playing", {"media_content_id": URI, "active_queue": "station"})
    rig.active["queue"] = queue(owner=owner)
    requests = []

    async def raw_queue(command, *, player_id, require_schema=133):
        requests.append(player_id)
        reply = queue(owner=owner)
        if len(requests) == 2 and player_id == "follower":
            if change == "queue":
                # Состояние HA ещё не получило смену, ведущий играет старую очередь.
                reply["queue_id"] = "follower"
            elif change == "state":
                # Станция сменила очередь, пока ответ о старой очереди шёл к HA.
                hass.states.async_set(PLAYER, "playing", {
                    "media_content_id": URI, "active_queue": "follower",
                })
            elif change == "item":
                reply["current_item"]["queue_item_id"] = "next"
            elif change == "uri":
                reply["current_item"]["media_item"]["uri"] = "library://track/next"
            elif change == "owner":
                reply["current_item"]["userid"] = "dan-uid"
        return reply

    rig.mass.send_command = raw_queue
    await rig.short_like()

    assert rig.writes == ([(owner, URI)] if change is None else [])
    assert requests == ["follower", "follower"]


async def test_spoken_like_uses_speaker_not_queue_owner(rig, monkeypatch):
    await rig.bind("eva")
    await rig.bind("dan")
    rig.active["queue"] = queue(owner="eva-uid")
    resolve = AsyncMock(return_value={"profile_id": "dan", "revision": 1})
    monkeypatch.setattr(ratings, "current_profile", resolve)
    await rig.short_like()
    assert rig.writes == [("eva-uid", URI)]
    rig.rater.until = 0
    assert await rig.rater.personal(rig.conversation) is True
    resolve.assert_awaited_once_with(
        rig.rater.hass, SATELLITE, "device", rig.conversation.context, require_active=True,
    )
    assert rig.writes == [("eva-uid", URI), ("dan-uid", URI)]


async def test_revoked_voice_cannot_like(rig, monkeypatch):
    await rig.bind("dan")
    rig.rater.entry.runtime_data["speakers"].allows = lambda *_: False
    monkeypatch.setattr(ratings, "current_profile", AsyncMock(return_value={"profile_id": "dan", "revision": 1}))
    assert await rig.rater.personal(rig.conversation) is False
    assert not rig.writes


async def test_spoken_like_loses_access_if_sharing_revoked_during_auth(rig, monkeypatch):
    await rig.bind("dan")
    await rig.bind("eva")
    rig.active["queue"] = queue(owner="eva-uid")
    monkeypatch.setattr(ratings, "current_profile", AsyncMock(return_value={"profile_id": "dan", "revision": 1}))

    async def revoke():
        rig.rater.entry.runtime_data["speakers"].allows = lambda *_: False

    rig.hooks["before_auth"] = revoke
    assert await rig.rater.personal(rig.conversation) is False
    assert not rig.writes


@pytest.mark.parametrize("voice", [None, {"profile_id": "dan", "revision": 1}])
@pytest.mark.parametrize(("owner", "selected"), [
    ("eva-uid", "eva-uid"), (None, "ha-uid"), ("ha-uid", "ha-uid"), ("unlinked-uid", None),
])
async def test_spoken_like_without_personal_binding_uses_track_owner(
    rig, monkeypatch, voice, owner, selected,
):
    await rig.bind("eva")
    rig.active["queue"] = queue(owner=owner)
    monkeypatch.setattr(ratings, "current_profile", AsyncMock(return_value=voice))
    assert await rig.rater.personal(rig.conversation) is (selected is not None)
    assert rig.writes == ([(selected, URI)] if selected else [])


@pytest.mark.parametrize("change", ["revoked", "invalid", "removed", "revision"])
async def test_spoken_like_never_switches_accounts_after_selection(rig, monkeypatch, change):
    await rig.bind("dan")
    await rig.bind("eva")
    rig.active["queue"] = queue(owner="eva-uid")
    voice = {"profile_id": "dan", "revision": 1}
    monkeypatch.setattr(ratings, "current_profile", AsyncMock(return_value=voice))
    if change == "revoked":
        rig.tokens.revoke(frozenset({"dan"}))
    elif change == "invalid":
        del rig.clients["fixture-dan"]
    elif change == "removed":
        rig.hooks["before_queue"] = lambda: rig.tokens.remove_many(frozenset({"dan"}))
    else:
        rig.profiles["dan"]["revision"] += 1
    assert await rig.rater.personal(rig.conversation) is False
    assert not rig.writes


@pytest.mark.parametrize("owner", [None, "eva-uid"])
async def test_spoken_owner_like_rechecks_permission(rig, monkeypatch, owner):
    await rig.bind("eva")
    rig.active["queue"] = queue(owner=owner)
    monkeypatch.setattr(ratings, "current_profile", AsyncMock(return_value=None))
    monkeypatch.setattr(rig.rater, "can_control", AsyncMock(side_effect=[True, False]))
    assert await rig.rater.personal(rig.conversation) is False
    assert not rig.writes


@pytest.mark.parametrize("ended", [False, True])
async def test_spoken_like_without_any_profiles_uses_home_account(rig, monkeypatch, ended):
    rig.profiles.clear()

    async def answer(runtime, op, *, context):
        if ended:
            monkeypatch.setattr(speaker_api, "active_station", lambda *_: None)
        return {"context": context, "seq": 1, "profile_id": None, "name": None, "revision": None}

    monkeypatch.setattr(speaker_api, "request", answer)
    assert await rig.rater.personal(rig.conversation) is not ended
    assert rig.writes == ([] if ended else [("ha-uid", URI)])


@pytest.mark.parametrize("change", ["during_rpc", "link", "replace", "end_turn"])
async def test_spoken_like_rejects_changes_during_command(rig, monkeypatch, change):
    await rig.bind("eva")
    if change in {"during_rpc", "replace"}:
        await rig.bind("dan")
    rig.active["queue"] = queue(owner="eva-uid")

    async def resolve(*args, **kwargs):
        if change == "during_rpc":
            await rig.tokens.remove_many(frozenset({"dan"}))
        return {"profile_id": "dan", "revision": 1}

    async def change_queue():
        rig.hooks.pop("before_queue")
        if change == "end_turn":
            monkeypatch.setattr(ratings, "active_station", lambda *_: None)
        elif change in {"link", "replace"}:
            await rig.bind("dan")

    monkeypatch.setattr(ratings, "current_profile", resolve)
    rig.hooks["before_queue"] = change_queue
    assert await rig.rater.personal(rig.conversation) is False
    assert not rig.writes


@pytest.mark.parametrize("voice", [None, {"profile_id": "dan", "revision": 1}])
async def test_spoken_like_snapshots_uri_before_awaiting_identity(hass, rig, monkeypatch, voice):
    await rig.bind("dan")
    await rig.bind("eva")

    async def resolve(*args, **kwargs):
        uri = "library://track/next"
        hass.states.async_set(PLAYER, "playing", {"media_content_id": uri})
        item = queue("next", "eva-uid")
        item["current_item"]["media_item"]["uri"] = uri
        rig.active["queue"] = item
        return voice

    monkeypatch.setattr(ratings, "current_profile", resolve)
    assert await rig.rater.personal(rig.conversation) is False
    assert not rig.writes


@pytest.mark.parametrize("failure", ["next_item_same_uri", "revoked", "invalid_token", "url_changed"])
async def test_short_like_does_not_fall_back_when_personal_write_is_no_longer_safe(rig, failure):
    await rig.bind("eva")
    rig.active["queue"] = queue(owner="eva-uid")
    rig.connections.clear()

    async def before_auth():
        if failure == "next_item_same_uri":
            rig.active["queue"] = queue("next", "eva-uid")
        elif failure == "revoked":
            await rig.tokens.remove_many(frozenset({"eva"}))

    rig.hooks["before_auth"] = before_auth
    if failure == "invalid_token":
        del rig.clients["fixture-eva"]
    elif failure == "url_changed":
        rig.mass.server_url = "https://replacement.example.invalid"
    await rig.short_like()
    assert not rig.writes
    assert rig.connections == ([] if failure == "url_changed" else [rig.mass.server_url])
    assert rig.feedback == [("led", {"effect": "", "color": "#FFAA00", "seconds": 2})]
