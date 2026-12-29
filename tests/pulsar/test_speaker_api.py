"""Привязка реплики к реальному Assist и приватный ESPHome RPC."""

import asyncio
from base64 import b64decode, b64encode
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from io import BytesIO
import json
import logging
from struct import pack, unpack
from types import SimpleNamespace
from unittest.mock import AsyncMock
import wave

import pytest
from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO, ZERO_NOISE_PSK
from aioesphomeapi.model import ExecuteServiceResponse, VoiceAssistantEventType, VoiceAssistantFeature
from google.protobuf.json_format import MessageToDict
from homeassistant.components import assist_satellite, conversation, stt, tts
from homeassistant.components.assist_pipeline import PipelineStage
from homeassistant.components.assist_pipeline.pipeline import KEY_ASSIST_PIPELINE
from homeassistant.components.stt.const import DATA_PROVIDERS
from homeassistant.components.tts.const import DATA_TTS_MANAGER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.helpers import device_registry as dr, entity_registry as er, intent
from homeassistant.setup import async_setup_component
from noise.connection import NoiseConnection
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pulsar import speaker_api
from custom_components.pulsar.const import DOMAIN
from custom_components.pulsar.language import PACKS
from custom_components.pulsar.speaker_dialog import Dialog

_EVA = "a" * 32
_DANIIL = "b" * 32
_KEY = 0x50535001
_PSK = b64encode(bytes(range(32))).decode()
_OTHER_PSK = b64encode(bytes(range(1, 33))).decode()


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir):
    return hass_tmp_config_dir


class _Client:
    is_connected = True
    noise_psk = _PSK

    def __init__(self):
        self.closed = set()
        self.execute_service = AsyncMock()

    def add_connection_closed_callback(self, callback):
        self.closed.add(callback)
        return lambda: self.closed.remove(callback)

    def reconnect(self):
        self.is_connected = False
        for callback in tuple(self.closed):
            callback(None)
        self.is_connected = True


@pytest.fixture
def station(hass):
    entry = MockConfigEntry(
        domain="esphome", state=ConfigEntryState.LOADED, data={"noise_psk": _PSK},
    )
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("esphome", "test")},
        name="Speaker", manufacturer="pulsar", model="satellite",
    )
    entity = er.async_get(hass).async_get_or_create(
        "assist_satellite", "esphome", "test", config_entry=entry, device_id=device.id,
        suggested_object_id="speaker",
    )
    runtime = entry.runtime_data = SimpleNamespace(
        entry_id=entry.entry_id, store=SimpleNamespace(hass=hass), client=_Client(),
        device_info=SimpleNamespace(project_name="pulsar.satellite"),
        available=True, main_device_entry_id=device.id,
    )
    context = Context()
    hass.states.async_set(entity.entity_id, "processing", context=context)
    yield SimpleNamespace(entry=entry, device=device, entity=entity, runtime=runtime, context=context)
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


def _response(**data):
    return ExecuteServiceResponse(success=True, response_data=json.dumps(data).encode())


def _known(context, profile_id=_EVA, name="Ева", seq=1, revision=1):
    return {
        "context": context, "seq": seq, "profile_id": profile_id, "name": name,
        "revision": revision if profile_id else None,
    }


@pytest.mark.parametrize("change", [
    "context", "idle", "restored", "reconnect", "client", "entry", "unload", "noise_key",
])
async def test_late_current_cannot_supply_the_next_turn(hass, station, change):
    entered, release = asyncio.Event(), asyncio.Event()
    entity_id, device_id = station.entity.entity_id, station.device.id
    client = station.runtime.client

    async def execute(service, data, *, return_response, timeout):
        assert service.key == _KEY and return_response and timeout == 0.5
        assert json.loads(data["payload"]) == {"op": "current", "context": station.context.id}
        entered.set()
        await release.wait()
        return _response(**_known(station.context.id))

    client.execute_service.side_effect = execute
    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(speaker_api.current_profile(hass, entity_id, device_id, station.context))
        await entered.wait()
        if change == "context":
            next_context = Context()
            hass.states.async_set(entity_id, "listening", context=next_context)
            hass.states.async_set(entity_id, "processing", context=next_context)
        elif change == "idle":
            hass.states.async_set(entity_id, "idle", context=station.context)
        elif change == "restored":
            hass.states.async_set(entity_id, "responding", {"restored": True}, context=station.context)
        elif change == "reconnect":
            client.reconnect()  # Same APIClient, different connection.
        elif change == "client":
            station.runtime.client = _Client()
        elif change == "entry":
            station.entry.runtime_data = SimpleNamespace(**vars(station.runtime))
        elif change == "noise_key":
            hass.config_entries.async_update_entry(station.entry, data={"noise_psk": _OTHER_PSK})
            client.noise_psk = _OTHER_PSK
        else:
            station.entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
        release.set()
    assert pending.result() is None
    assert not client.closed


async def test_current_checks_actual_microphone_and_unique_registry_binding(hass, station):
    device_id, entity_id = station.device.id, station.entity.entity_id
    client, context = station.runtime.client, station.context
    expected = _known(context.id)
    client.execute_service.return_value = _response(**expected)
    assert await speaker_api.current_profile(hass, None, device_id, context) == expected
    hass.states.async_set(entity_id, "responding", context=context)
    assert await speaker_api.current_profile(hass, entity_id, None, context) == expected
    assert await speaker_api.current_profile(hass, entity_id, "other-device", context) is None
    assert await speaker_api.current_profile(hass, "assist_satellite.other", device_id, context) is None
    assert await speaker_api.current_profile(hass, None, device_id, Context()) is None
    assert await speaker_api.current_profile(hass, None, None, context) is None

    er.async_get(hass).async_get_or_create("assist_satellite", "demo", "duplicate", device_id=device_id)
    assert await speaker_api.current_profile(hass, None, device_id, context) is None
    assert client.execute_service.await_count == 2


async def test_like_accepts_unknown_voice_only_for_active_turn(hass, station):
    client, context = station.runtime.client, station.context
    args = hass, station.entity.entity_id, station.device.id, context
    client.execute_service.return_value = _response(**_known(context.id, None, None))
    assert await speaker_api.current_profile(*args, require_active=True) is None
    client.execute_service.return_value = _response(**_known(Context().id, None, None))
    with pytest.raises(speaker_api.SpeakerError):
        await speaker_api.current_profile(*args, require_active=True)
    client.execute_service.return_value = ExecuteServiceResponse(success=False, error_message="unavailable")
    assert await speaker_api.current_profile(*args, require_active=True) is None
    client.execute_service.side_effect = TimeoutError
    with pytest.raises(speaker_api.SpeakerError, match="unavailable"):
        await speaker_api.current_profile(*args, require_active=True)
    hass.config_entries.async_update_entry(station.entry, data={"noise_psk": None})
    client.noise_psk = None
    assert await speaker_api.current_profile(*args, require_active=True) is None
    hass.states.async_set(station.entity.entity_id, "idle", context=context)
    with pytest.raises(speaker_api.SpeakerError):
        await speaker_api.current_profile(*args, require_active=True)


@pytest.mark.parametrize("answer", [
    "wrong_context", "bad_id", "bool_seq", "unknown", "timeout", "no_revision", "bool_revision",
])
async def test_current_never_guesses_a_profile(hass, station, answer):
    client = station.runtime.client
    data = _known(station.context.id)
    if answer == "timeout":
        client.execute_service.side_effect = TimeoutError
    else:
        data.update({
            "wrong_context": {"context": Context().id}, "bad_id": {"profile_id": "not-an-id"},
            "bool_seq": {"seq": True},
            "bool_revision": {"revision": True}, "no_revision": {},
            "unknown": {"profile_id": None, "name": None, "revision": None},
        }[answer])
        if answer == "no_revision":
            del data["revision"]
        client.execute_service.return_value = _response(**data)
    assert await speaker_api.current_profile(hass, None, station.device.id, station.context) is None
    assert not client.closed


@pytest.mark.parametrize("op", [
    "status", "begin", "cancel", "rename", "forget", "export", "import", "drop",
    "current", "question_open", "question_cancel", "sample_open", "sample_result",
    "verify_open", "verify_result",
])
async def test_private_rpc_never_sends_request_without_configured_noise(hass, station, op):
    client = station.runtime.client
    for configured, actual in (
        (None, None), (None, _PSK), (_PSK, None), (_PSK, _OTHER_PSK),
        (ZERO_NOISE_PSK, ZERO_NOISE_PSK), ("invalid", "invalid"),
    ):
        hass.config_entries.async_update_entry(station.entry, data={"noise_psk": configured})
        client.noise_psk = actual
        with pytest.raises(speaker_api.SpeakerError, match="^encryption_required$"):
            await speaker_api.request(station.runtime, op, id=_EVA)
    client.execute_service.assert_not_awaited()

    client.noise_psk = _PSK
    hass.config_entries.async_update_entry(station.entry, data={"noise_psk": _PSK})
    client.execute_service.return_value = _response()
    assert await speaker_api.request(station.runtime, op, id=_EVA) == {}
    command, data = client.execute_service.await_args.args
    assert command.key == _KEY and json.loads(data["payload"]) == {"op": op, "id": _EVA}


@pytest.mark.parametrize("response", [
    ExecuteServiceResponse(success=False, error_message="unexpected untrusted details"),
    ExecuteServiceResponse(success=True, response_data=b'{"n":NaN}'),
    ExecuteServiceResponse(success=True, response_data=b'{"name":"\xff"}'),
    ExecuteServiceResponse(success=True, response_data=b"[]"),
    ExecuteServiceResponse(success=True, response_data=b" " * 32769),
])
async def test_rpc_rejects_invalid_or_untrusted_reply(station, response):
    station.runtime.client.execute_service.return_value = response
    with pytest.raises(speaker_api.SpeakerError, match="^invalid$"):
        await speaker_api.request(station.runtime, "status", offset=0)


@pytest.mark.parametrize("code", ["storage", "cancelled", "unsupported", "encryption_required"])
async def test_rpc_preserves_enrollment_failures(station, code):
    station.runtime.client.execute_service.return_value = ExecuteServiceResponse(
        success=False, error_message=code,
    )
    with pytest.raises(speaker_api.SpeakerError, match=f"^{code}$"):
        await speaker_api.request(
            station.runtime, "sample_result", session=_EVA, token=_DANIIL, attempt=5, accept=True,
        )


def test_enrollment_rejects_incomplete_or_malformed_status():
    status = {
        "session": _EVA, "active": True, "done": 4, "ready": True,
        "note": "", "prompt": "Повторите фразу.", "attempt": 5,
    }
    for key, bad in (
        ("session", []), ("session", "wrong"), ("active", 1), ("done", True),
        ("done", 6), ("ready", 1), ("prompt", {}), ("attempt", 0), ("attempt", 2**64),
        ("attempt", "5"), ("note", False),
    ):
        with pytest.raises(speaker_api.SpeakerError, match="^invalid$"):
            speaker_api._enrollment({**status, key: bad})
    for key in status:
        with pytest.raises(speaker_api.SpeakerError, match="^invalid$"):
            speaker_api._enrollment({k: v for k, v in status.items() if k != key})


async def test_oversized_or_nonfinite_outbound_payload_never_reaches_client(station):
    for value in ("x" * 32768, float("nan")):
        with pytest.raises(speaker_api.SpeakerError, match="^invalid$"):
            await speaker_api.request(station.runtime, "status", offset=0, value=value)
    station.runtime.client.execute_service.assert_not_awaited()


async def test_private_packets_are_not_logged_even_after_request_timeout(station, caplog):
    station.runtime.client.execute_service.side_effect = TimeoutError
    with pytest.raises(speaker_api.SpeakerError, match="^unavailable$"):
        await speaker_api.request(station.runtime, "status", offset=0)
    logger = logging.getLogger("aioesphomeapi.connection")
    raw = logging.getLogger("aioesphomeapi._frame_helper.base")
    packet = MESSAGE_TYPE_TO_PROTO[42](key=_KEY, args=[{"string_": "SECRET"}])
    frame = packet.SerializeToString()
    with caplog.at_level(logging.DEBUG, logger=raw.name):
        raw.debug("%s: Sending frame: [%s]", "test", (b"\0" + _varint(len(frame)) + b"\x2a" + frame).hex())
        raw.debug("%s: Sending frame: [%s]", "Ordinary frame", "000007")
    private = [
        {"embedding": [0.112233], "name": "ExportName"},
        {"profiles": [{"name": "StatusName"}], "generation": "1" * 32},
        {"profile_id": _EVA, "seq": 1, "name": "CurrentName", "context": station.context.id},
        {"profile_id": _EVA, "seq": 2, "name": "VerifyName", "token": _DANIIL},
    ]
    ordinary = {"value": 42}
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        for convert in (lambda value: value, MessageToDict):
            logger.debug("%s: Sending %s: %s", "private", "ExecuteServiceRequest", convert(packet))
            logger.debug(
                "%s: Sending %s: %s", "ordinary", "ExecuteServiceRequest",
                convert(MESSAGE_TYPE_TO_PROTO[42](key=1, args=[{"string_": "PUBLIC"}])),
            )
            for payload in (*private, ordinary):
                label = "ordinary" if payload is ordinary else "private"
                data = json.dumps(payload).encode()
                logger.debug(
                    "%s: Got message of type %s (len=%d): %s", label, "ExecuteServiceResponse",
                    len(data), convert(MESSAGE_TYPE_TO_PROTO[131](response_data=data)),
                )
    assert "Ordinary frame" in caplog.text
    assert caplog.text.count("ordinary: Got") == 2 and caplog.text.count("ordinary: Sending") == 2
    assert "PUBLIC" in caplog.text
    assert "private:" not in caplog.text and "SECRET" not in caplog.text
    assert frame.hex() not in caplog.text


def _varint(value):
    data = bytearray()
    while value >= 128:
        data.append((value & 127) | 128)
        value >>= 7
    return bytes(data) + bytes((value,))


async def _read_noise_frame(reader):
    indicator, size = unpack("!BH", await reader.readexactly(3))
    assert indicator == 1
    return await reader.readexactly(size)


def _noise_frame(data):
    return pack("!BH", 1, len(data)) + data


def _packet_frame(noise, kind, **fields):
    payload = MESSAGE_TYPE_TO_PROTO[kind](**fields).SerializeToString()
    return _noise_frame(noise.encrypt(pack("!HH", kind, len(payload)) + payload))


@dataclass
class _Peer:
    name: str
    mac: str
    profile_id: str | None = None
    profile_name: str | None = None
    seq: int = 1
    profile_revision: int = 1
    expire_response: bool = False
    late_rpc: dict | None = None
    events: list[VoiceAssistantEventType] = field(default_factory=list)
    contexts: list[str] = field(default_factory=list)
    writers: dict = field(default_factory=dict)

    features = VoiceAssistantFeature.VOICE_ASSISTANT | VoiceAssistantFeature.API_AUDIO

    def reply(self, kind, packet):
        return {
            1: (2, {"api_version_major": 1, "api_version_minor": 14, "name": self.name}),
            3: (4, {}), 5: (6, {}), 7: (8, {}), 9: (10, {
                "name": self.name, "friendly_name": self.name, "mac_address": self.mac,
                "project_name": "pulsar.satellite", "esphome_version": "2026.12.0",
                "voice_assistant_feature_flags": int(self.features),
            }), 11: (19, {}),
        }.get(kind)

    def speaker_reply(self, data):
        assert data.pop("op") == "current"
        context = data.pop("context")
        assert not data
        assert self.events[-2:] == [
            VoiceAssistantEventType.VOICE_ASSISTANT_STT_END,
            VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_START,
        ]
        self.contexts.append(context)
        return _known(context, self.profile_id, self.profile_name, self.seq, self.profile_revision)

    async def handle(self, reader, writer):
        try:
            assert await _read_noise_frame(reader) == b""
            noise = NoiseConnection.from_name(b"Noise_NNpsk0_25519_ChaChaPoly_SHA256")
            noise.set_as_responder()
            noise.set_psks(b64decode(_PSK))
            noise.set_prologue(b"NoiseAPIInit\0\0")
            noise.start_handshake()
            hello = await _read_noise_frame(reader)
            assert hello[:1] == b"\0"
            noise.read_message(hello[1:])
            writer.write(_noise_frame(f"\x01{self.name}\0{self.mac}\0".encode()))
            writer.write(_noise_frame(b"\0" + noise.write_message()))
            self.writers[writer] = noise
            await writer.drain()

            while True:
                message = noise.decrypt(await _read_noise_frame(reader))
                kind, size = unpack("!HH", message[:4])
                assert len(message) == size + 4
                packet = MESSAGE_TYPE_TO_PROTO[kind].FromString(message[4:])
                reply = self.reply(kind, packet)
                if kind == 92:
                    self.events.append(VoiceAssistantEventType(packet.event_type))
                if kind == 42:
                    assert packet.key == _KEY and packet.return_response and packet.call_id
                    (argument,) = packet.args
                    try:
                        response = self.speaker_reply(json.loads(argument.string_))
                    except speaker_api.SpeakerError as err:
                        fields = {"success": False, "error_message": err.code}
                    else:
                        fields = {"success": True, "response_data": json.dumps(response).encode()}
                    reply = (131, {"call_id": packet.call_id, **fields})
                if reply is not None:
                    reply_kind, fields = reply
                    if kind == 42:
                        if self.expire_response:
                            self.expire_response = False
                            self.late_rpc = fields
                            continue
                        if self.late_rpc is not None:
                            writer.write(_packet_frame(noise, 131, **self.late_rpc))
                            self.late_rpc = None
                    writer.write(_packet_frame(noise, reply_kind, **fields))
                    await writer.drain()
                if kind == 5:
                    break
        except asyncio.IncompleteReadError:
            pass
        finally:
            self.writers.pop(writer, None)
            writer.close()
            await writer.wait_closed()


@asynccontextmanager
async def _esphome(hass, peer):
    async with await asyncio.start_server(peer.handle, "127.0.0.1", 0) as server:
        entry = MockConfigEntry(domain="esphome", title=peer.name, unique_id=peer.mac, data={
            "host": "127.0.0.1", "port": server.sockets[0].getsockname()[1], "password": None,
            "device_name": peer.name, "noise_psk": _PSK,
        })
        entry.add_to_hass(hass)
        try:
            assert await hass.config_entries.async_setup(entry.entry_id)
            await entry.runtime_data.first_connect_done.wait()
            rows = speaker_api.stations(hass)
            row = rows[entry.runtime_data.main_device_entry_id]
            assert row["available"] and row["runtime"] is entry.runtime_data and row["encrypted"]
            yield hass.data[assist_satellite.DATA_COMPONENT].get_entity(row["satellite_id"])
        finally:
            await hass.config_entries.async_remove(entry.entry_id)
            for writer in tuple(peer.writers):
                writer.close()
                await writer.wait_closed()


class _STT(stt.Provider):
    slow = False
    text = "Same phrase each time"
    supported_languages = ["en"]
    supported_formats = [stt.AudioFormats.WAV]
    supported_codecs = [stt.AudioCodecs.PCM]
    supported_bit_rates = [stt.AudioBitRates.BITRATE_16]
    supported_sample_rates = [stt.AudioSampleRates.SAMPLERATE_16000]
    supported_channels = [stt.AudioChannels.CHANNEL_MONO]

    async def async_process_audio_stream(self, metadata, stream):
        async for _ in stream:
            pass
        if self.slow:
            await asyncio.sleep(5.1)
        return stt.SpeechResult(self.text, stt.SpeechResultState.SUCCESS)


class _Agent(conversation.ConversationEntity):
    _attr_name = "Speaker test agent"
    supported_languages = ["en"]

    def __init__(self):
        self.observed = []
        self.enrollment = {}
        self.parallel = None

    async def async_process(self, user_input):
        if self.parallel is not None:
            await self.parallel.wait()
        state = self.hass.states.get(user_input.satellite_id)
        assert state.state == "processing"
        if self.parallel is not None:
            assert state.context.id != user_input.context.id
            assert not speaker_api.matches_turn(self.hass, state, "other", user_input.context)
            assert not speaker_api.matches_turn(self.hass, state, user_input.device_id, Context())
        else:
            assert state.context.id == user_input.context.id
        assert user_input.context.user_id is None
        profile = await speaker_api.current_profile(
            self.hass, user_input.satellite_id, user_input.device_id, user_input.context,
        )
        self.observed.append((user_input, profile))
        if self.parallel is not None:
            self.enrollment[user_input.satellite_id] = await self.dialog.sentence(user_input, "enroll", "en")
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech("OK")
        return conversation.ConversationResult(response, user_input.conversation_id)


async def test_real_assist_context_and_esphome_fifo_on_two_microphones(hass, socket_enabled):
    assert await async_setup_component(hass, "assist_pipeline", {})
    # Запускаем настоящую интеграцию до добавления записей с локальными адресами.
    assert await async_setup_component(hass, "esphome", {})
    provider = hass.data[DATA_PROVIDERS]["speaker_test"] = _STT()
    agent = _Agent()
    entry = MockConfigEntry(domain="pulsar", state=ConfigEntryState.LOADED)
    entry.add_to_hass(hass)
    entry.runtime_data = {"options": entry.options}
    agent.dialog = Dialog(SimpleNamespace(hass=hass, entry=entry, available=True, supported=lambda _: True))
    await hass.data[conversation.DATA_COMPONENT].async_add_entities([agent])
    store = hass.data[KEY_ASSIST_PIPELINE].pipeline_store
    pipeline = await store.async_create_item({
        "name": "Speaker context", "language": "en", "conversation_language": "en",
        "conversation_engine": agent.entity_id, "prefer_local_intents": False,
        "stt_engine": "speaker_test", "stt_language": "en", "tts_engine": None,
        "tts_language": None, "tts_voice": None, "wake_word_entity": None, "wake_word_id": None,
    })
    store.async_set_preferred_item(pipeline.id)
    a = _Peer("speaker-a", "02:00:00:00:00:11", _EVA, "Ева")
    b = _Peer("speaker-b", "02:00:00:00:00:22", _DANIIL, "Даниил")

    async def audio():
        yield b"\0" * 1024

    async def run(satellite):
        # В настоящем конвейере спутника подменяем только источник звука микрофона.
        await satellite.async_accept_pipeline_from_satellite(audio(), end_stage=PipelineStage.INTENT)

    try:
        async with asyncio.timeout(12), AsyncExitStack() as stack:
            sat_a = await stack.enter_async_context(_esphome(hass, a))
            sat_b = await stack.enter_async_context(_esphome(hass, b))
            provider.slow = True
            agent.parallel = asyncio.Barrier(2)
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(run(sat_a))
                tasks.create_task(run(sat_b))
            agent.parallel = None
            provider.slow = False
            assert {item.satellite_id: profile["name"] for item, profile in agent.observed} == {
                sat_a.entity_id: "Ева", sat_b.entity_id: "Даниил",
            }
            assert agent.enrollment == {
                sat.entity_id: PACKS["en"].SPEAKER_REPLIES["starting"] for sat in (sat_a, sat_b)
            }
            a.expire_response = True
            await run(sat_a)
            assert a.late_rpc is not None and agent.observed[-1][1] is None
            a.profile_id, a.profile_name, a.seq = _DANIIL, "Даниил", 3
            await run(sat_a)
            assert a.late_rpc is None and agent.observed[-1][1]["profile_id"] == _DANIIL
            a.profile_id, a.profile_name, a.seq = None, None, 4
            await run(sat_a)
            guest, profile = agent.observed[-1]
            assert profile is None
            assert await speaker_api.current_profile(hass, guest.satellite_id, guest.device_id, guest.context) is None
            assert len(set(a.contexts + b.contexts)) == 5
            assert {item.text for item, _ in agent.observed} == {"Same phrase each time"}
            turns_a = [item for item, _ in agent.observed if item.satellite_id == sat_a.entity_id]
            assert len({item.conversation_id for item in turns_a}) == 1
            assert a.contexts == [item.context.id for item in turns_a]
            assert b.contexts == [item.context.id for item, _ in agent.observed if item.satellite_id == sat_b.entity_id]
    finally:
        agent.dialog.close()
        entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
        await agent.async_remove()


@dataclass
class _EnrollmentPeer(_Peer):
    calls: list[dict] = field(default_factory=list)
    announcements: asyncio.Queue = field(default_factory=asyncio.Queue)
    question_cancellations: asyncio.Queue = field(default_factory=asyncio.Queue)
    voice_responses: asyncio.Queue = field(default_factory=asyncio.Queue)
    run_ends: asyncio.Queue = field(default_factory=asyncio.Queue)
    speech: str | None = None
    enrollment: dict | None = None
    pending_name: str | None = None
    pending_sample: dict | None = None
    pending_verify: tuple[str, int] | None = None
    verification: dict | None = None
    current_unknown: bool = False
    copies: dict[str, tuple[str, int]] = field(default_factory=dict)
    tts_messages: asyncio.Queue[str] = field(default_factory=asyncio.Queue)

    features = (
        _Peer.features
        | VoiceAssistantFeature.ANNOUNCE
        | VoiceAssistantFeature.START_CONVERSATION
    )

    def reply(self, kind, packet):
        if kind == 121:
            return 122, {}
        if kind == 119:
            # Тест завершает объявление или отменяет его через панель.
            self.announcements.put_nowait(packet)
            return None
        if kind == 91:
            self.voice_responses.put_nowait(packet)
        if kind == 92 and packet.event_type == VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_END:
            self.speech = next(item.value for item in packet.data if item.name == "speech")
        if kind == 92 and packet.event_type == VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END:
            self.run_ends.put_nowait(None)
        return super().reply(kind, packet)

    async def send(self, kind, **fields):
        ((writer, noise),) = self.writers.items()
        writer.write(_packet_frame(noise, kind, **fields))
        await writer.drain()

    def speaker_reply(self, data):
        self.calls.append(data)
        match data["op"]:
            case "status":
                profiles = [
                    {"id": key, "name": name, "origin": False, "revision": revision}
                    for key, (name, revision) in self.copies.items()
                ]
                if self.profile_id:
                    profiles.append({
                        "id": self.profile_id, "name": self.profile_name, "origin": True,
                        "revision": self.profile_revision,
                    })
                return {
                    "space": "a" * 64, "encrypted": True, "enrollment": self.enrollment,
                    "profiles": profiles, "next_offset": None, "generation": "1" * 32,
                }
            case "export":
                assert data["id"] == self.profile_id and data["revision"] == self.profile_revision
                return {
                    "space": "a" * 64, "id": self.profile_id, "revision": self.profile_revision,
                    "name": self.profile_name, "embedding": [1.0] + [0.0] * 511,
                }
            case "import":
                assert data["space"] == "a" * 64 and data["id"] != self.profile_id
                assert data["embedding"] == [1.0] + [0.0] * 511
                self.copies[data["id"]] = data["name"], data["revision"]
                return {}
            case "question_open":
                return {}
            case "verify_open":
                assert self.pending_verify is None
                self.pending_verify = data["token"], len(self.events)
                return {}
            case "verify_result":
                if self.pending_verify is None or data["token"] != self.pending_verify[0]:
                    raise speaker_api.SpeakerError("stale")
                token, before = self.pending_verify
                assert VoiceAssistantEventType.VOICE_ASSISTANT_STT_END in self.events[before:]
                assert self.verification is not None
                self.pending_verify = None
                return {"token": token, **self.verification}
            case "question_cancel":
                if self.pending_verify and self.pending_verify[0] == data["token"]:
                    self.pending_verify = None
                self.question_cancellations.put_nowait(data["token"])
                return {}
            case "begin" if data["name"] == self.profile_name and "replace_id" not in data:
                raise speaker_api.SpeakerError("conflict")
            case "begin":
                if "replace_id" in data:
                    assert data["replace_id"] == self.profile_id
                    if data["replace_revision"] != self.profile_revision:
                        raise speaker_api.SpeakerError("stale")
                else:
                    assert "replace_revision" not in data
                self.pending_name = data["name"]
                self.enrollment = {
                    "session": data["session"], "active": True, "done": 0, "ready": True,
                    "note": "", "prompt": "После сигнала произнесите первую фразу.", "attempt": 1,
                }
                return {"session": data["session"]}
            case "sample_open":
                run = self.enrollment
                assert run["active"] and run["ready"] and self.pending_sample is None
                assert data["session"] == run["session"] and data["attempt"] == run["attempt"]
                self.pending_sample = {k: data[k] for k in ("session", "attempt", "token")}
                run["ready"] = False
                return {}
            case "sample_result":
                run = self.enrollment
                assert self.pending_sample == {k: data[k] for k in ("session", "attempt", "token")}
                self.pending_sample = None
                accepted = data["accept"]
                run["done"] += int(accepted)
                if run["done"] == 5:
                    self.profile_id = _DANIIL
                    self.profile_name = self.pending_name
                    run.update(active=False, note="saved", prompt=None)
                else:
                    run.update(
                        attempt=run["attempt"] + 1, ready=True, note="" if accepted else "too_short",
                    )
                return {}
            case "forget":
                assert data["id"] == self.profile_id and data["revision"] == self.profile_revision
                self.profile_id = self.profile_name = None
                return {}
            case "drop":
                _, revision = self.copies[data["id"]]
                assert data["revision"] == revision
                del self.copies[data["id"]]
                return {}
            case "cancel":
                raise speaker_api.SpeakerError("stale")
            case "current" if self.current_unknown:
                result = super().speaker_reply(data.copy())
                return _known(result["context"], None, None, result["seq"])
            case _:
                return super().speaker_reply(data.copy())


class _EnrollmentTTS(tts.Provider):
    supported_languages = ["ru"]

    def __init__(self, messages):
        self.messages = messages

    async def async_get_tts_audio(self, message, language, options):
        self.messages.put_nowait(message)
        with BytesIO() as audio:
            with wave.open(audio, "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\0" * 320)
            return "wav", audio.getvalue()


class _EnrollmentAgent(conversation.ConversationEntity):
    _attr_name = "Speaker enrollment test agent"
    supported_languages = ["ru"]

    def __init__(self):
        self.calls = []

    async def async_process(self, user_input):
        self.calls.append(user_input)
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech("Обычный ответ агента.")
        return conversation.ConversationResult(response, user_input.conversation_id)


async def test_two_wake_words_follow_slot_order_after_reselect(hass, socket_enabled):
    from homeassistant.components.esphome.const import NO_WAKE_WORD

    active = ["alisa"]
    sent = []

    class Peer(_EnrollmentPeer):
        def reply(self, kind, packet):
            if kind == 121:
                return 122, {
                    "available_wake_words": [
                        {"id": "alisa", "wake_word": "Алиса"},
                        {"id": "yandex", "wake_word": "Яндекс"},
                    ],
                    "active_wake_words": active, "max_active_wake_words": 2,
                }
            if kind == 123:
                active[:] = dict.fromkeys(packet.active_wake_words)
                sent.append(active.copy())
            return super().reply(kind, packet)

    assert await async_setup_component(hass, "assist_pipeline", {})
    assert await async_setup_component(hass, "esphome", {})
    peer = Peer("speaker-words", "02:00:00:00:00:55")
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    async with asyncio.timeout(10), _esphome(hass, peer) as satellite:
        first, second = [satellite.get_wake_word_entity(i) for i in (0, 1)]
        updates = asyncio.Queue()
        runtime = next(iter(speaker_api.stations(hass).values()))["runtime"]
        remove = runtime.async_register_assist_satellite_config_updated_callback(
            lambda config: updates.put_nowait(config.active_wake_words.copy())
        )

        async def choose(entity_id, option):
            await hass.services.async_call(
                "select", "select_option", {"entity_id": entity_id, "option": option}, blocking=True,
            )
            return await updates.get()

        try:
            assert await hass.config_entries.async_setup(entry.entry_id)
            assert await choose(second, "Яндекс") == ["alisa", "yandex"]
            assert await choose(first, NO_WAKE_WORD) == ["yandex"]
            assert await choose(first, "Алиса") == ["yandex", "alisa"]
            assert await updates.get() == ["alisa", "yandex"]
            assert [hass.states.get(key).state for key in (first, second)] == ["Алиса", "Яндекс"]
            assert sent == [["alisa", "yandex"], ["yandex"], ["yandex", "alisa"], ["alisa", "yandex"]]
            # Без интеграции ручная переустановка второй фразы восстанавливает порядок.
            assert await hass.config_entries.async_unload(entry.entry_id)
            assert await choose(second, NO_WAKE_WORD) == ["alisa"]
            assert await choose(second, "Яндекс") == ["alisa", "yandex"]
            # Уже перепутанные слоты исправляются при подключении интеграции.
            assert await choose(first, NO_WAKE_WORD) == ["yandex"]
            assert await choose(first, "Алиса") == ["yandex", "alisa"]
            assert await hass.config_entries.async_setup(entry.entry_id)
            assert await updates.get() == ["alisa", "yandex"]
            assert await choose(second, NO_WAKE_WORD) == ["alisa"]
            assert await choose(first, "Яндекс") == ["yandex"]
            assert await choose(second, "Алиса") == ["yandex", "alisa"]
            assert [hass.states.get(key).state for key in (first, second)] == ["Яндекс", "Алиса"]
        finally:
            remove()
            if entry.state is ConfigEntryState.LOADED:
                assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
async def enrollment_assist(hass, socket_enabled):
    hass.config.language = "ru"
    hass.config.internal_url = "http://127.0.0.1:8123"
    assert await async_setup_component(hass, "assist_pipeline", {})
    assert await async_setup_component(hass, "esphome", {})
    provider = hass.data[DATA_PROVIDERS]["speaker_test"] = _STT()
    provider.supported_languages = ["ru"]
    provider.text = "Запомни меня"
    peer = _EnrollmentPeer("speaker-name", "02:00:00:00:00:33", _EVA, "Ева")
    hass.data[DATA_TTS_MANAGER].async_register_legacy_engine(
        "speaker_test", _EnrollmentTTS(peer.tts_messages), {},
    )
    agent = _EnrollmentAgent()
    await hass.data[conversation.DATA_COMPONENT].async_add_entities([agent])
    store = hass.data[KEY_ASSIST_PIPELINE].pipeline_store
    pipeline = await store.async_create_item({
        "name": "Знакомство", "language": "ru", "conversation_language": "ru",
        "conversation_engine": agent.entity_id, "prefer_local_intents": True,
        "stt_engine": "speaker_test", "stt_language": "ru",
        "tts_engine": "speaker_test", "tts_language": "ru", "tts_voice": None,
        "wake_word_entity": None, "wake_word_id": None,
    })
    store.async_set_preferred_item(pipeline.id)
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    try:
        async with _esphome(hass, peer) as satellite:
            try:
                yield entry, satellite, peer, agent
            finally:
                if entry.state is ConfigEntryState.LOADED:
                    assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await agent.async_remove()


async def _speaker_ws(client, entry, command, **values):
    await client.send_json_auto_id({
        "type": f"{DOMAIN}/speaker_{command}", "entry_id": entry.entry_id, **values,
    })
    return await client.receive_json()


async def _speaker_status(client, entry):
    reply = await _speaker_ws(client, entry, "status")
    assert reply["success"], reply
    return reply["result"]


async def _speaker_change(client, entry, snapshot, action, **values):
    return await _speaker_ws(
        client, entry, "change", revision=snapshot["revision"], action=action, values=values,
    )


async def _name_question(peer):
    announcement = await peer.announcements.get()
    assert announcement.start_conversation and not announcement.preannounce_media_id
    (request,) = [call for call in peer.calls if call["op"] == "question_open"]
    assert announcement.text == f"pulsar:speaker-question:{request['token']}"
    return request["token"]


async def _answer_question(peer, provider, text):
    event = VoiceAssistantEventType
    before = len(peer.events)
    provider.text = text
    await peer.send(120, success=True)
    await peer.send(90, start=True)
    assert not (await peer.voice_responses.get()).error
    await peer.send(106, data=b"\0" * 1024)
    await peer.send(106, end=True)
    await peer.run_ends.get()
    events = peer.events[before:]
    assert events[0] == event.VOICE_ASSISTANT_RUN_START
    assert events[-1] == event.VOICE_ASSISTANT_RUN_END
    assert event.VOICE_ASSISTANT_STT_START in events and event.VOICE_ASSISTANT_STT_END in events
    assert event.VOICE_ASSISTANT_INTENT_START not in events and event.VOICE_ASSISTANT_TTS_START not in events


async def test_speaker_phrase_routes_via_assist_only_when_pulsar_is_loaded(
    hass, hass_ws_client, enrollment_assist,
):
    entry, satellite, peer, agent = enrollment_assist

    async def audio():
        yield b"\0" * 1024

    async def speak():
        await satellite.async_accept_pipeline_from_satellite(audio(), end_stage=PipelineStage.INTENT)

    async with asyncio.timeout(5):
        assert entry.state is ConfigEntryState.NOT_LOADED
        await speak()
        (turn,) = agent.calls
        assert turn.text == "Запомни меня" and turn.satellite_id == satellite.entity_id
        assert not peer.calls and peer.announcements.empty()

        assert await hass.config_entries.async_setup(entry.entry_id)
        await speak()
        assert agent.calls == [turn]
        token = await _name_question(peer)
        assert not any(call["op"] == "begin" for call in peer.calls)

        client = await hass_ws_client()
        snapshot = await _speaker_status(client, entry)
        (station,) = snapshot["stations"]
        reply = await _speaker_change(
            client, entry, snapshot, "cancel",
            station=station["id"], session=station["enrollment"]["session"],
        )
        assert reply["success"], reply
        assert await peer.question_cancellations.get() == token


@pytest.mark.parametrize("name", [{}, {"name": ""}, {"name": "   "}], ids=["missing", "empty", "blank"])
async def test_speaker_ws_can_poll_and_cancel_while_waiting_for_name(
    hass, hass_ws_client, enrollment_assist, name,
):
    entry, satellite, peer, _ = enrollment_assist
    previous = peer.enrollment = {
        "session": "b" * 32, "active": False, "done": 5, "ready": False,
        "note": "saved", "prompt": None, "attempt": 5,
    }
    other_peer = _EnrollmentPeer("speaker-other", "02:00:00:00:00:44")
    async with asyncio.timeout(5), _esphome(hass, other_peer) as other:
        assert await hass.config_entries.async_setup(entry.entry_id)
        client = await hass_ws_client()
        monitor = await hass_ws_client()
        snapshot = await _speaker_status(client, entry)
        registry = er.async_get(hass)
        station = registry.async_get(satellite.entity_id).device_id
        other_station = registry.async_get(other.entity_id).device_id
        reply = await _speaker_change(client, entry, snapshot, "begin", station=station, **name)
        assert reply["success"], reply
        token = await _name_question(peer)

        reply = await _speaker_change(
            monitor, entry, reply["result"], "begin", station=other_station,
        )
        assert reply["success"], reply
        other_token = await _name_question(other_peer)

        snapshot = await _speaker_status(monitor, entry)
        readings = {row["id"]: row["enrollment"] for row in snapshot["stations"]}
        naming = readings[station]
        session = naming["session"]
        other_naming = readings[other_station]
        assert len(session) == 32 and session not in (token, previous["session"], other_naming["session"])
        assert naming == {
            "session": session, "active": True, "done": 0, "ready": False,
            "note": "naming", "prompt": None, "attempt": 1,
        }
        assert other_naming["note"] == "naming"
        reply = await _speaker_change(
            monitor, entry, snapshot, "cancel", station=station, session=session,
        )
        assert reply["success"], reply
        assert await peer.question_cancellations.get() == token
        assert other_peer.question_cancellations.empty()
        snapshot = await _speaker_status(client, entry)
        assert {row["id"]: row["enrollment"] for row in snapshot["stations"]} == {
            station: previous, other_station: other_naming,
        }

        reply = await _speaker_change(
            client, entry, snapshot, "cancel", station=other_station, session=other_naming["session"],
        )
        assert reply["success"], reply
        assert await other_peer.question_cancellations.get() == other_token
        assert {call["op"] for call in peer.calls} == {
            "status", "export", "question_open", "question_cancel",
        }
        assert {call["op"] for call in other_peer.calls} == {
            "status", "import", "question_open", "question_cancel",
        }


async def test_speaker_ws_only_accepts_optional_names_for_new_profiles(
    hass, hass_ws_client, enrollment_assist,
):
    entry, _, peer, _ = enrollment_assist
    async with asyncio.timeout(5):
        assert await hass.config_entries.async_setup(entry.entry_id)
        client = await hass_ws_client()
        snapshot = await _speaker_status(client, entry)
        (station,) = snapshot["stations"]
        for action, values, code in (
            ("begin", {"name": "Ева"}, "invalid_format"),
            *[("begin", {"station": station["id"], "name": name}, "invalid_format")
              for name in (None, True, 42, [], {})],
            *[("begin", {"station": station["id"], "name": name}, "invalid")
              for name in (" unknown ", "Е\0ва", "я" * 33)],
            ("rename", {"id": _EVA}, "invalid_format"),
            ("rename", {"id": _EVA, "name": "   "}, "invalid"),
            ("rerecord", {"id": _EVA, "name": ""}, "invalid_format"),
        ):
            reply = await _speaker_change(client, entry, snapshot, action, **values)
            assert not reply["success"] and reply["error"]["code"] == code, reply
        assert {call["op"] for call in peer.calls} == {"status", "export"}
        assert (await _speaker_status(client, entry))["revision"] == snapshot["revision"]

        reply = await _speaker_change(
            client, entry, snapshot, "begin", station=station["id"], name=" Ева ",
        )
        assert not reply["success"] and reply["error"]["code"] == "conflict", reply
        (begin,) = [call for call in peer.calls if call["op"] == "begin"]
        assert begin["name"] == "Ева" and "replace_id" not in begin and "replace_revision" not in begin
        assert {call["op"] for call in peer.calls} <= {"status", "export", "begin", "cancel"}
        assert (await _speaker_status(client, entry))["profiles"] == snapshot["profiles"]


async def test_speaker_ws_preserves_storage_status_and_rejects_bad_enrollment(
    hass, hass_ws_client, enrollment_assist,
):
    entry, _, peer, _ = enrollment_assist
    peer.enrollment = {
        "session": "c" * 32, "active": False, "done": 4, "ready": False,
        "note": "storage", "prompt": None, "attempt": 5,
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client()
    snapshot = await _speaker_status(client, entry)
    (station,) = snapshot["stations"]
    assert station["enrollment"] == peer.enrollment and station["error"] is None
    (profile,) = snapshot["profiles"]
    assert station["encrypted"] and profile["id"] == _EVA and profile["name"] == "Ева"
    assert profile["copies"] == {}
    exports = [call for call in peer.calls if call["op"] == "export"]
    assert exports == [{"op": "export", "id": _EVA, "revision": 1}]

    peer.enrollment.pop("ready")
    invalid = await _speaker_status(client, entry)
    (station,) = invalid["stations"]
    assert station["enrollment"] is None and station["error"] == "invalid"
    # При ошибке status экспорт не запускается. Сам профиль остаётся в реестре.
    assert invalid["profiles"] == [{**profile, "copies": {}}]
    assert invalid["revision"] == snapshot["revision"]
    assert [call for call in peer.calls if call["op"] == "export"] == exports


@pytest.mark.parametrize("command", ["Запомни мой голос", "Сохрани мой голос", "Давай познакомимся"])
async def test_voice_enrollment_runs_each_answer_in_assist_and_reconciles_without_panel(
    hass, hass_ws_client, enrollment_assist, monkeypatch, command,
):
    monkeypatch.setattr("custom_components.pulsar.speaker_dialog._POLL", 0)
    entry, satellite, peer, agent = enrollment_assist
    provider = hass.data[DATA_PROVIDERS]["speaker_test"]
    provider.text = command

    async def audio():
        yield b"\0" * 1024

    async def answer(text):
        announcement = await peer.announcements.get()
        assert announcement.start_conversation and not announcement.preannounce_media_id
        prefix = "pulsar:speaker-question:"
        assert announcement.text.startswith(prefix)
        token = announcement.text[len(prefix):]
        assert any(call.get("token") == token and call["op"] in {"question_open", "sample_open"}
                   for call in peer.calls)
        await _answer_question(peer, provider, text)
        return token

    async with asyncio.timeout(6):
        # Оставляем галерею пустой: профиль появится только после пятого принятого ответа.
        peer.profile_id = peer.profile_name = None
        assert await hass.config_entries.async_setup(entry.entry_id)
        registry = entry.runtime_data["speakers"]
        await registry.refresh()
        device = satellite.registry_entry.device_id
        await satellite.async_accept_pipeline_from_satellite(audio(), end_stage=PipelineStage.INTENT)
        await peer.run_ends.get()
        task = registry.dialog._jobs[device].task

        names = [await answer("Меня зовут Лена"), await answer("Да")]
        samples = [await answer(text) for text in (
            "...", "Включи свет", "Голос", "Четыре", "Проверка", "Хорошая погода",
        )]
        announcement = await peer.announcements.get()
        assert not announcement.start_conversation
        assert announcement.text == PACKS["ru"].SPEAKER_REPLIES["saved"]
        await peer.send(120, success=True)
        await task

        assert len(set(names + samples)) == 8
        assert not agent.calls
        assert registry.profiles[_DANIIL]["name"] == "Лена"
        (begin,) = [call for call in peer.calls if call["op"] == "begin"]
        assert begin["name"] == "Лена" and "replace_id" not in begin and "replace_revision" not in begin
        assert [call for call in peer.calls if call["op"] != "status"] == [
            {"op": "question_open", "token": names[0]},
            {"op": "question_cancel", "token": names[0]},
            {"op": "question_open", "token": names[1]},
            {"op": "question_cancel", "token": names[1]},
            begin,
            *(call for attempt, token in enumerate(samples, 1) for call in (
                {"op": "sample_open", "token": token, "session": begin["session"], "attempt": attempt},
                {"op": "sample_result", "token": token, "session": begin["session"],
                 "attempt": attempt, "accept": attempt > 1},
            )),
            {"op": "export", "id": _DANIIL, "revision": 1},
        ]

        provider.text = "Как меня зовут?"
        await satellite.async_accept_pipeline_from_satellite(audio(), end_stage=PipelineStage.INTENT)
        await peer.run_ends.get()
        assert peer.speech == PACKS["ru"].SPEAKER_REPLIES["known"].format(name="Лена")
        assert len(peer.contexts) == 1
        assert not agent.calls

        client = await hass_ws_client()
        snapshot = await _speaker_status(client, entry)
        assert snapshot["stations"][0]["enrollment"] == {
            "session": begin["session"], "active": False, "done": 5, "ready": False,
            "note": "saved", "prompt": None, "attempt": 6,
        }
        deleted = await _speaker_change(client, entry, snapshot, "delete", id=_DANIIL)
        assert deleted["success"] and not deleted["result"]["profiles"], deleted
        assert peer.profile_id is None


@pytest.mark.parametrize(("command", "answer", "match", "reply"), [
    pytest.param("Забудь мой голос", "Да!", "same", "deleted", id="yes"),
    pytest.param("Удали мой голос", "ДА, удалить мой голос.", "same", "deleted", id="explicit-yes"),
    pytest.param("Забудь меня", "Нет", None, "delete_cancelled", id="no"),
    pytest.param("Забудь меня", "Стоп", None, "delete_cancelled", id="stop"),
    pytest.param("Забудь меня", "Да, удали голос Даниила", None, "delete_cancelled", id="spoken-name"),
    pytest.param("Забудь меня", "Да", "different", "delete_unknown", id="different-speaker"),
    pytest.param("Забудь меня", "Да", "unknown", "delete_unknown", id="unknown-speaker"),
    pytest.param("Забудь меня", "Да", "changed", "delete_unknown", id="changed-revision"),
    pytest.param("Забудь меня", "Да", "old-seq", "delete_unknown", id="stale-capture"),
    pytest.param("Забудь меня", "Да", "wrong-token", "delete_unknown", id="wrong-token"),
])
async def test_voice_delete_confirms_own_profile_in_a_fresh_assist_run(
    hass, hass_ws_client, enrollment_assist, command, answer, match, reply,
):
    entry, satellite, peer, agent = enrollment_assist
    provider = hass.data[DATA_PROVIDERS]["speaker_test"]
    provider.text = command
    peer.profile_revision = 7
    other = _EnrollmentPeer("speaker-other", "02:00:00:00:00:44", _DANIIL, "Даниил")
    replies = PACKS["ru"].SPEAKER_REPLIES

    async def audio():
        yield b"\0" * 1024

    async with asyncio.timeout(6), _esphome(hass, other):
        assert await hass.config_entries.async_setup(entry.entry_id)
        registry = entry.runtime_data["speakers"]
        client = await hass_ws_client()
        snapshot = await _speaker_status(client, entry)
        for profile_id in (_EVA, _DANIIL):
            shared = await _speaker_change(client, entry, snapshot, "sharing", id=profile_id, sharing="always")
            assert shared["success"], shared
            snapshot = shared["result"]
        assert other.copies == {_EVA: ("Ева", 7)}
        assert peer.copies == {_DANIIL: ("Даниил", 1)}
        snapshot = await _speaker_status(client, entry)
        assert set(registry.profiles) == {_EVA, _DANIIL}
        replication = [call for call in peer.calls if call["op"] != "status"]
        assert [call["op"] for call in replication] == ["export", "import"]
        assert replication[0] == {"op": "export", "id": _EVA, "revision": 7}
        assert replication[1]["id"] == _DANIIL and replication[1]["revision"] == 1

        await satellite.async_accept_pipeline_from_satellite(audio(), end_stage=PipelineStage.INTENT)
        await peer.run_ends.get()
        assert peer.speech == replies["delete_starting"].format(name="Ева")
        announcement = await peer.announcements.get()
        task = registry.dialog._jobs[satellite.registry_entry.device_id].task
        assert announcement.start_conversation and not announcement.preannounce_media_id
        question = await peer.tts_messages.get()
        assert question == replies["delete_confirm"].format(name="Ева") and "Ева" in question
        (opened,) = [call for call in peer.calls if call["op"] == "verify_open"]
        token = opened["token"]
        assert announcement.text == f"pulsar:speaker-question:{token}"
        assert [call["op"] for call in peer.calls if call["op"] != "status"] == [
            "export", "import", "current", "verify_open",
        ]
        assert other.copies == {_EVA: ("Ева", 7)}
        assert set(registry.profiles) == {_EVA, _DANIIL}

        if match is not None:
            profile_id, name, revision = {
                "different": (_DANIIL, "Даниил", 1),
                "unknown": (None, None, None),
                "changed": (_EVA, "Ева", 8),
            }.get(match, (_EVA, "Ева", 7))
            peer.verification = {
                "seq": peer.seq if match == "old-seq" else peer.seq + 1,
                "profile_id": profile_id, "name": name, "revision": revision,
            }
            if match == "wrong-token":
                peer.verification["token"] = ("0" if token[0] != "0" else "1") + token[1:]
            if match == "changed":
                peer.profile_revision = revision

        await _answer_question(peer, provider, answer)
        outcome = await peer.announcements.get()
        assert not outcome.start_conversation
        assert outcome.text == replies[reply].format(name="Ева")
        await peer.send(120, success=True)
        await task

        assert not agent.calls
        ops = [call for call in peer.calls if call["op"] != "status"]
        assert ops == [
            *replication,
            {"op": "current", "context": peer.contexts[0]},
            {"op": "verify_open", "token": token},
            *([{"op": "verify_result", "token": token}] if match is not None else []),
            {"op": "question_cancel", "token": token},
            *([{"op": "forget", "id": _EVA, "revision": 7}] if reply == "deleted" else []),
        ]
        assert peer.pending_verify is None
        assert peer.copies == {_DANIIL: ("Даниил", 1)} and other.profile_id == _DANIIL
        dropped = [call for call in other.calls if call["op"] == "drop"]
        if reply == "deleted":
            assert peer.profile_id is None and not other.copies
            assert dropped == [{"op": "drop", "id": _EVA, "revision": 7}]
            assert set(registry.profiles) == {_DANIIL} and registry.revision > snapshot["revision"]
        else:
            assert peer.profile_id == _EVA and other.copies == {_EVA: ("Ева", 7)}
            assert not dropped and set(registry.profiles) == {_EVA, _DANIIL}
        final = await _speaker_status(client, entry)
        assert {row["id"]: row["revision"] for row in final["profiles"]} == (
            {_DANIIL: 1} if reply == "deleted" else {_EVA: peer.profile_revision, _DANIIL: 1}
        )


async def test_voice_delete_does_not_ask_an_unrecognized_speaker(hass, enrollment_assist):
    entry, satellite, peer, agent = enrollment_assist
    hass.data[DATA_PROVIDERS]["speaker_test"].text = "Забудь меня"
    peer.current_unknown = True

    async def audio():
        yield b"\0" * 1024

    async with asyncio.timeout(5):
        assert await hass.config_entries.async_setup(entry.entry_id)
        registry = entry.runtime_data["speakers"]
        await registry.refresh()
        await satellite.async_accept_pipeline_from_satellite(audio(), end_stage=PipelineStage.INTENT)
        await peer.run_ends.get()
        assert peer.speech == PACKS["ru"].SPEAKER_REPLIES["delete_unknown"]
        assert not agent.calls and peer.announcements.empty()
        assert [call["op"] for call in peer.calls if call["op"] != "status"] == ["export", "current"]
        assert peer.profile_id == _EVA and set(registry.profiles) == {_EVA}
