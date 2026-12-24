"""Знакомство с голосом на границах сервисов Assist и RPC станции."""

import asyncio
from collections import deque
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aioesphomeapi.api_pb2 import (
    ExecuteServiceResponse, VoiceAssistantAnnounceFinished, VoiceAssistantRequest,
)
from homeassistant.components import assist_satellite
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType, PipelineStage
from homeassistant.components.assist_satellite import entity as satellite_entity
from homeassistant.components.assist_satellite.services import async_setup_services
from homeassistant.components.conversation import ConversationInput, async_converse
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pulsar import sentences, speaker_dialog
from custom_components.pulsar.speaker_api import SpeakerError

_DEVICE = "device"
_SATELLITE = "assist_satellite.kitchen"
_SESSION = "ab" * 16


class Connection:
    is_connected = True

    def __init__(self):
        self.callbacks = {}

    def add_message_callback(self, callback, types):
        self.callbacks[callback] = types
        return lambda: self.callbacks.pop(callback)

    def dispatch(self, message):
        for callback, types in tuple(self.callbacks.items()):
            if isinstance(message, types):
                callback(message)

    def acknowledge(self, success):
        self.dispatch(VoiceAssistantAnnounceFinished(success=success))


def enrollment(attempt, done, prompt=None, *, ready=True, active=True, note=""):
    return {"enrollment": {
        "session": _SESSION, "attempt": attempt, "done": done,
        "prompt": prompt, "ready": ready, "active": active, "note": note,
    }}


@pytest.fixture
async def harness(hass, monkeypatch):
    entry = MockConfigEntry(domain="pulsar", state=ConfigEntryState.LOADED)
    entry.add_to_hass(hass)
    entry.runtime_data = {"options": entry.options}
    registry = SimpleNamespace(
        hass=hass, entry=entry, share_default=False, available=True, supported=lambda _: True,
        allows=lambda key, device, satellite: device == _DEVICE,
        sharing_for_enrollment=AsyncMock(side_effect=lambda: registry.share_default),
        refresh=AsyncMock(),
    )
    connection = Connection()
    client = SimpleNamespace(_connection=connection)
    runtime = SimpleNamespace(client=client)
    target = {"name": "Kitchen", "available": True, "runtime": runtime,
              "satellite_id": _SATELLITE, "encrypted": True}
    monkeypatch.setattr(speaker_dialog, "stations", lambda _: {_DEVICE: target})
    monkeypatch.setattr(speaker_dialog, "_POLL", 0)
    tokens = count(int(_SESSION, 16))
    monkeypatch.setattr(speaker_dialog, "token_hex", lambda _: f"{next(tokens):032x}")
    hass.states.async_set(_SATELLITE, "idle")
    log = []
    statuses = deque()
    answers = deque()
    question_calls = []
    question_open = AsyncMock(return_value={})
    question_cancel = AsyncMock(return_value={})
    sample_open = AsyncMock(return_value={})
    sample_result = AsyncMock(return_value={})
    verify_result = AsyncMock()
    begin = AsyncMock(side_effect=lambda **fields: {"session": fields["session"]})
    cancel = AsyncMock(return_value={})
    playback = AsyncMock(return_value=True)
    sample_playback = AsyncMock(return_value=True)
    announced = asyncio.Event()
    question_announced = asyncio.Event()
    rendered = {}

    async def resolve(text, _):
        media_id = f"http://localhost/api/tts_proxy/test{len(rendered)}.wav"
        rendered[media_id] = text
        return SimpleNamespace(media_id=media_id)

    satellite = SimpleNamespace(_resolve_announcement_media_id=resolve, _ask_question_future=None)
    hass.data[assist_satellite.DATA_COMPONENT] = SimpleNamespace(get_entity=lambda _: satellite)

    async def request(selected_runtime, op, **fields):
        assert selected_runtime is runtime
        if op in {"question_open", "verify_open"}:
            question_calls.append((op, fields["token"]))
            return await question_open(**fields)
        if op == "verify_result":
            return await verify_result(**fields)
        if op == "question_cancel":
            question_calls.append((op, fields["token"]))
            return await question_cancel(**fields)
        if op != "status":
            log.append((op, fields))
        match op:
            case "begin":
                return await begin(**fields)
            case "cancel":
                return await cancel(**fields)
            case "status":
                return statuses.popleft()
            case "sample_open":
                question_calls.append((op, fields["token"]))
                return await sample_open(**fields)
            case "sample_result":
                return await sample_result(**fields)
        pytest.fail(f"Unexpected RPC: {op}")

    async def announce(call):
        data = dict(call.data)
        assert data["entity_id"] == _SATELLITE and not data["preannounce"]
        text = data["message"]
        log.append(("announce", text))
        announced.set()
        connection.acknowledge(await playback(text))

    async def ask_question(call):
        data = dict(call.data)
        assert data["entity_id"] == _SATELLITE and not data["preannounce"]
        op, token = question_calls[-1]
        assert op in {"question_open", "sample_open", "verify_open"}
        assert data["question"] == f"pulsar:speaker-question:{token}"
        data["question"] = rendered[data.pop("question_media_id")]
        log.append(("ask_question", data))
        hass.states.async_set(_SATELLITE, "responding", context=call.context)
        satellite._ask_question_future = asyncio.get_running_loop().create_future()
        question_announced.set()
        try:
            success = op == "question_open" or await sample_playback(data["question"])
            connection.acknowledge(success)
            if not success:
                raise HomeAssistantError("playback failed")
            connection.dispatch(VoiceAssistantRequest(start=True))
            answer = answers.popleft()
            if isinstance(answer, Exception):
                raise answer
            return answer
        finally:
            satellite._ask_question_future = None
            hass.states.async_set(_SATELLITE, "idle", context=call.context)

    monkeypatch.setattr(speaker_dialog, "request", request)
    hass.services.async_register("assist_satellite", "announce", announce)
    hass.services.async_register(
        "assist_satellite", "ask_question", ask_question, supports_response=SupportsResponse.ONLY,
    )
    dialog = speaker_dialog.Dialog(registry)
    registry.shutdown = AsyncMock(side_effect=dialog.close)
    entry.runtime_data["speakers"] = registry
    yield SimpleNamespace(
        dialog=dialog, registry=registry, log=log, statuses=statuses, answers=answers,
        begin=begin, announced=announced, cancel=cancel, playback=playback,
        client=client, connection=connection, question_open=question_open,
        question_cancel=question_cancel, question_calls=question_calls,
        sample_open=sample_open, sample_result=sample_result, sample_playback=sample_playback,
        question_announced=question_announced, verify_result=verify_result,
    )
    dialog.close()


def voice_input(context, *, satellite=_SATELLITE, device=_DEVICE, language="en"):
    return ConversationInput(
        text="remember my voice", context=context, conversation_id="conversation",
        device_id=device, satellite_id=satellite, language=language, agent_id="conversation.home_assistant",
    )


@pytest.mark.parametrize("expired", [False, True])
async def test_voice_enrollment_waits_for_own_answer_and_explicit_consent(hass, harness, expired):
    h = harness
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    h.registry.share_default = True
    h.answers.extend([{"sentence": "«Меня  зовут: Ева!»"}, {"id": "no", "sentence": "нет"}])
    user_input = voice_input(context, language="ru")

    replies = speaker_dialog.PACKS["ru"].SPEAKER_REPLIES
    assert await h.dialog.sentence(user_input, "enroll", "ru") == replies["starting"]
    assert await h.dialog.sentence(user_input, "enroll", "ru") == replies["busy"]
    assert h.log == []
    hass.states.async_set(_SATELLITE, "responding", context=context)
    assert h.log == []
    h.connection.acknowledge(True)
    hass.states.async_set(_SATELLITE, "idle", context=None if expired else context)
    async with asyncio.timeout(2):
        await h.announced.wait()
    assert [op for op, _ in h.log] == ["ask_question", "ask_question", "announce"]
    confirmation = h.log[1][1]
    assert "«Ева»?" in confirmation["question"]
    assert "совместимых" in confirmation["question"]
    assert confirmation["answers"] == [
        {"id": "yes", "sentences": ["да"]}, {"id": "no", "sentences": ["нет"]},
    ]
    h.begin.assert_not_awaited()


async def test_voice_explicit_yes_uses_spoken_name_without_replacing_profile(hass, harness):
    h = harness
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    h.answers.extend([{"sentence": "My name is: Eva!"}, {"id": "yes", "sentence": "yes"}])
    h.statuses.append(enrollment(1, 0, active=False, note="expired"))

    await h.dialog.sentence(voice_input(context), "enroll", "en")
    job = h.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "idle", context=context)
    async with asyncio.timeout(2):
        await job

    h.begin.assert_awaited_once_with(name="Eva", session=_SESSION)
    assert h.log[-1] == ("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["timeout"])
    h.registry.refresh.assert_not_awaited()


@pytest.mark.parametrize(("language", "text", "accepted"), [
    ("ru", "Да.", True),
    ("ru", "Да-да.", True),
    ("ru", "Да-да-да-да.", True),
    ("ru", "Да, да!", True),
    ("en", "Yes, yes.", True),
    ("ru", "Нет.", False),
    ("ru", "Нет-нет.", False),
    ("ru", "Да нет.", False),
    ("ru", "Давайте.", False),
    ("en", "Yes, no.", False),
    ("ru", "", False),
])
async def test_confirmation_accepts_only_unambiguous_yes(hass, harness, language, text, accepted):
    h = harness
    satellite = _QuestionSatellite()
    satellite.hass = hass
    replies = speaker_dialog.PACKS[language].SPEAKER_REPLIES
    answer = satellite._question_response_to_answer(
        text, [{"id": key, "sentences": [replies[key]]} for key in ("yes", "no")],
    )
    h.answers.extend([{"sentence": "Eva"}, {"id": answer.id, "sentence": answer.sentence}])
    if not accepted and text not in ("Нет.", "Нет-нет."):
        h.answers.append({"sentence": "..."})
    h.statuses.append(enrollment(1, 0, active=False, note="expired"))
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    await h.dialog.sentence(voice_input(context, language=language), "enroll", language)
    job = h.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "idle", context=context)
    async with asyncio.timeout(2):
        await job
    if accepted:
        h.begin.assert_awaited_once_with(name="Eva", session=_SESSION)
    else:
        h.begin.assert_not_awaited()
        assert h.log[-1] == ("announce", replies["cancelled"])
        assert not h.answers


@pytest.mark.parametrize(("language", "first", "second", "accepted"), [
    ("ru", "Может быть", "Да-да.", True),
    ("ru", "", "Нет.", False),
    ("ru", "А?", "Не знаю", False),
    ("en", "Sorry?", "Yes!", True),
])
async def test_unclear_confirmation_repeats_once(hass, harness, language, first, second, accepted):
    h = harness
    replies = speaker_dialog.PACKS[language].SPEAKER_REPLIES
    h.answers.extend([{"sentence": "Eva"}, {"sentence": first}, {"sentence": second}])
    h.statuses.append(enrollment(1, 0, active=False, note="expired"))
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    await h.dialog.sentence(voice_input(context, language=language), "enroll", language)
    job = h.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "idle", context=context)
    async with asyncio.timeout(2):
        await job
    questions = [data["question"] for op, data in h.log if op == "ask_question"]
    assert len(questions) == 3
    assert questions[-1] == replies["confirm_retry"].format(name="Eva") + " " + replies["confirm_yes"]
    if accepted:
        h.begin.assert_awaited_once_with(name="Eva", session=_SESSION)
    else:
        h.begin.assert_not_awaited()
        assert h.log[-1] == ("announce", replies["cancelled"])


@pytest.mark.parametrize(("language", "text", "confirmation"), [
    ("ru", "Стоп.", False),
    ("ru", "Алиса, хватит-хватит!", False),
    ("ru", "Отмена, Алиса.", True),
    ("ru", "Не надо, не надо.", True),
    ("ru", "Да-да, не надо.", True),
    ("en", "Alice, stop-stop!", False),
    ("en", "Cancel, please?", False),
    ("en", "Yasmina, never mind; no need.", True),
    ("en", "Enough, Alice!", True),
])
async def test_stt_stop_cancels_before_name_or_consent(hass, harness, language, text, confirmation):
    h = harness
    replies = speaker_dialog.PACKS[language].SPEAKER_REPLIES
    if confirmation:
        h.answers.append({"sentence": "Eva"})
    h.answers.append({"sentence": text})
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    await h.dialog.sentence(voice_input(context, language=language), "enroll", language)
    job = h.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "idle", context=context)
    async with asyncio.timeout(2):
        await job

    assert [op for op, _ in h.log] == ["ask_question"] * (2 if confirmation else 1) + ["announce"]
    assert h.log[-1] == ("announce", replies["cancelled"])
    h.begin.assert_not_awaited()


async def test_unsupported_station_does_not_arm_assist(hass, harness):
    h = harness
    h.question_open.side_effect = SpeakerError("unsupported")
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    await h.dialog.sentence(voice_input(context), "enroll", "en")
    job = h.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "idle", context=context)
    async with asyncio.timeout(2):
        await job

    assert h.log == [("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["unsupported"])]
    h.begin.assert_not_awaited()
    assert not h.connection.callbacks


async def test_voice_enrollment_does_not_bypass_unavailable_registry(hass, harness):
    h = harness
    h.registry.available = False
    h.registry.supported = lambda _: False
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)

    assert await h.dialog.sentence(voice_input(context), "enroll", "en") == (
        "Voice recording isn't available on this speaker."
    )
    assert h.log == []
    h.begin.assert_not_awaited()


@pytest.mark.parametrize("ack", [False, None])
async def test_expired_context_without_successful_playback_cannot_open_mic(hass, harness, ack):
    h = harness
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    await h.dialog.sentence(voice_input(context), "enroll", "en")
    task = h.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "responding", context=context)
    if ack is not None:
        h.connection.acknowledge(ack)
    hass.states.async_set(_SATELLITE, "idle")
    async with asyncio.timeout(2):
        await task
    assert not h.log
    assert not h.connection.callbacks


@pytest.mark.parametrize("action", ["enroll", "delete"])
async def test_stop_during_initial_processing_does_not_open_question(hass, harness, monkeypatch, action):
    h = harness
    profile = {"name": "Eva", "profile_id": "a" * 32, "revision": 1, "seq": 7}
    monkeypatch.setattr(speaker_dialog, "current_profile", AsyncMock(return_value=profile))
    h.registry.voice_matches = lambda device, row: True
    h.registry.revision = 1
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    await h.dialog.sentence(voice_input(context), action, "en")
    job = h.dialog._jobs[_DEVICE].task
    h.connection.dispatch(VoiceAssistantRequest(start=False))
    hass.states.async_set(_SATELLITE, "idle", context=context)
    async with asyncio.timeout(2):
        await job
    assert not h.question_calls and not h.log and not h.connection.callbacks


async def test_voice_enrollment_does_not_follow_a_different_run(hass, harness):
    h = harness
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    await h.dialog.sentence(voice_input(context), "enroll", "en")
    job = h.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "responding", context=Context())
    h.connection.acknowledge(True)
    hass.states.async_set(_SATELLITE, "idle", context=context)
    async with asyncio.timeout(2):
        await job
    assert h.log == []
    h.begin.assert_not_awaited()


async def test_who_uses_current_turn_and_never_a_previous_profile(harness, monkeypatch):
    lookup = AsyncMock(side_effect=[{"name": "Eva", "profile_id": "a"}, {"name": "Daniel", "profile_id": "b"}, None])
    monkeypatch.setattr(speaker_dialog, "current_profile", lookup)
    contexts = [Context(), Context(), Context()]
    for context, expected in zip(contexts, [
        "Your name is Eva.", "Your name is Daniel.", "I couldn't recognize your voice.",
    ], strict=True):
        assert await harness.dialog.sentence(voice_input(context), "who", "en") == expected
    assert [call.args[-1] for call in lookup.await_args_list] == contexts
    assert await harness.dialog.sentence(voice_input(Context(), satellite=None), "enroll", "en") == (
        "Voice recording isn't available on this speaker."
    )
    assert harness.log == []


@pytest.mark.parametrize(("answer", "change", "outcome"), [
    ("Yes, delete my voice.", None, "deleted"),
    ("Yes", "offline_copy", "delete_pending"),
    ("Yes, no", None, "delete_cancelled"),
    ("", None, "delete_cancelled"),
    ("No.", None, "delete_cancelled"),
    ("Stop!", None, "delete_cancelled"),
    ("Yes, delete Eva", None, "delete_cancelled"),
    ("Yes", "old_capture", "delete_unknown"),
    ("Yes", "same_capture", "delete_unknown"),
    ("Yes", "bool_revision", "delete_unknown"),
    ("Yes", "no_match", "delete_unknown"),
    ("Yes", "reconnect", None),
    ("Yes", "interrupted", None),
    ("Yes", "new_start_before_stt", None),
    ("Yes", "close_error", "delete_failed"),
    ("Yes", "unload", None),
])
async def test_delete_requires_fresh_confirmation_on_the_same_connection(
    hass, harness, monkeypatch, answer, change, outcome,
):
    h = harness
    profile = {"name": "Eva", "profile_id": "a" * 32, "revision": 1, "seq": 7}
    monkeypatch.setattr(speaker_dialog, "current_profile", AsyncMock(return_value=profile))
    h.registry.revision = 5
    h.registry.voice_matches = lambda device, row: device == _DEVICE and row == profile
    h.registry.delete_by_voice = AsyncMock(return_value=change != "offline_copy")
    if change == "close_error":
        h.question_cancel.side_effect = SpeakerError("unavailable")
    if change == "new_start_before_stt":
        async def while_waiting(revision, device, profile, check_turn):
            h.connection.dispatch(VoiceAssistantRequest(start=True))
            assert hass.states.get(_SATELLITE).state == "idle"
            check_turn()
            pytest.fail("New pipeline must invalidate the previous confirmation before forget")

        h.registry.delete_by_voice.side_effect = while_waiting

    async def proof(token):
        observed = {**profile, "seq": 8, "token": token}
        if change == "old_capture":
            observed["seq"] = 6
        elif change == "same_capture":
            observed["seq"] = 7
        elif change == "bool_revision":
            observed["revision"] = True
        elif change == "no_match":
            observed.update(name=None, profile_id=None, revision=None)
        elif change == "reconnect":
            h.client._connection = Connection()
        elif change == "interrupted":
            h.connection.dispatch(VoiceAssistantRequest(start=True))
        elif change == "unload":
            h.dialog.close()
        return observed

    h.verify_result.side_effect = proof
    h.answers.append({"sentence": answer})
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    replies = speaker_dialog.PACKS["en"].SPEAKER_REPLIES
    assert await h.dialog.sentence(voice_input(context), "delete", "en") == replies["delete_starting"]
    task = h.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "idle", context=context)
    async with asyncio.timeout(2):
        await asyncio.wait({task})
        if not task.cancelled():
            task.result()
    assert h.log[0][1]["question"] == replies["delete_confirm"].format(name="Eva")
    assert h.question_calls[0][0] == "verify_open"
    if outcome == "delete_cancelled":
        h.verify_result.assert_not_awaited()
    else:
        h.verify_result.assert_awaited_once_with(token=h.question_calls[0][1])
    assert not h.connection.callbacks
    if outcome in {"deleted", "delete_pending"} or change == "new_start_before_stt":
        assert h.registry.delete_by_voice.await_args.args[:3] == (5, _DEVICE, profile)
    else:
        h.registry.delete_by_voice.assert_not_awaited()
    if outcome:
        assert h.log[-1] == ("announce", replies[outcome])
    else:
        assert not h.announced.is_set()


@pytest.mark.parametrize("name", [None, "", "   "])
async def test_panel_name_question_reserves_station_until_confirmed(harness, name):
    h = harness
    h.answers.extend([{"sentence": "Eva"}, {"sentence": "yes"}])
    h.answers.extend({"sentence": f"Phrase {n}"} for n in range(1, 6))
    h.statuses.extend(enrollment(n, n - 1, f"Phrase {n}") for n in range(1, 6))
    h.statuses.append(enrollment(6, 5, active=False, note="saved"))
    h.registry.share_default = True
    async with asyncio.timeout(2):
        await h.dialog.begin(_DEVICE, name)
        assert h.dialog.naming(_DEVICE)["session"] == _SESSION
        await h.dialog._jobs[_DEVICE].task
    assert h.dialog.naming(_DEVICE) is None
    assert speaker_dialog.PACKS["en"].SPEAKER_REPLIES["confirm_sharing"] in h.log[1][1]["question"]
    h.begin.assert_awaited_once_with(name="Eva", session=_SESSION)
    assert [call.kwargs["attempt"] for call in h.sample_result.await_args_list] == list(range(1, 6))
    assert h.log[-1] == ("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["saved"])


async def test_panel_cancel_while_asking_name_does_not_cancel_remote_recording(hass, harness, native_question):
    h = harness
    satellite, _ = native_question
    async with asyncio.timeout(2):
        await h.dialog.begin(_DEVICE)
        await satellite.prompt_started.wait()
        with pytest.raises(SpeakerError, match="stale"):
            await h.dialog.cancel(_DEVICE, "cd" * 16)
        assert h.dialog.naming(_DEVICE)["note"] == "naming"
        intercept = h.dialog._questions[_DEVICE]
        await h.dialog.cancel(_DEVICE, _SESSION)
        await asyncio.wait({intercept})
    assert h.dialog.naming(_DEVICE) is None
    h.question_cancel.assert_awaited_once()
    h.begin.assert_not_awaited()
    h.cancel.assert_not_awaited()


@pytest.mark.parametrize("name", ["unknown", "a\0b", "x" * 33, "\ud800", False, 42])
async def test_panel_invalid_name_does_not_open_question(harness, name):
    with pytest.raises(SpeakerError, match="invalid"):
        await harness.dialog.begin(_DEVICE, name)
    assert not harness.log


async def test_panel_needs_idle_and_rerecord_needs_name(hass, harness):
    hass.states.async_set(_SATELLITE, "processing")
    with pytest.raises(SpeakerError, match="invalid"):
        await harness.dialog.begin(_DEVICE, " ", replace_id="profile", replace_revision=3)
    with pytest.raises(SpeakerError, match="invalid"):
        await harness.dialog.begin(_DEVICE, "Eva", replace_id="profile")
    with pytest.raises(SpeakerError, match="invalid"):
        await harness.dialog.begin(_DEVICE, "Eva", replace_revision=3)
    with pytest.raises(SpeakerError, match="busy"):
        await harness.dialog.begin(_DEVICE)
    assert not harness.log


async def test_panel_spoken_empty_name_or_conflict_never_replaces(harness):
    h = harness
    h.answers.extend([{"sentence": "..."}, {"sentence": "Eva"}, {"sentence": "yes"}])
    h.begin.side_effect = SpeakerError("conflict")
    sessions = set()
    for error in ("invalid", "conflict"):
        async with asyncio.timeout(2):
            await h.dialog.begin(_DEVICE)
            job = h.dialog._jobs[_DEVICE]
            assert job.session not in sessions
            sessions.add(job.session)
            await job.task
        assert h.dialog.errors[_DEVICE] == error
        assert h.log[-1] == ("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES[error])
    h.begin.assert_awaited_once_with(name="Eva", session=job.session)


async def test_panel_sample_waits_for_playback_and_never_repeats_attempt(harness):
    h = harness
    h.statuses.extend([
        enrollment(1, 0, "first phrase"),
        enrollment(1, 0, "old prompt"),
        enrollment(2, 0, "processing", ready=False),
        enrollment(2, 0, "repeat the first phrase"),
        enrollment(3, 1, "third attempt"),
        enrollment(4, 2, "fourth attempt"),
        enrollment(5, 3, "fifth attempt"),
        enrollment(6, 4, "last attempt"),
        enrollment(6, 5, active=False, note="saved"),
    ])
    release = asyncio.Event()

    async def play(text):
        if text == "first phrase":
            await release.wait()
        return True

    h.sample_playback.side_effect = play
    h.answers.extend({"sentence": "different recognized words"} for _ in range(6))
    await h.dialog.begin(_DEVICE, " Eva ", replace_id="profile", replace_revision=3)
    job = h.dialog._jobs[_DEVICE].task
    async with asyncio.timeout(2):
        await h.question_announced.wait()
        h.begin.assert_awaited_once_with(name="Eva", replace_id="profile", replace_revision=3, session=_SESSION)
        h.sample_result.assert_not_awaited()
        release.set()
        await job
    questions = [data for op, data in h.log if op == "ask_question"]
    assert [data["question"] for data in questions] == [
        "first phrase", "repeat the first phrase", "third attempt", "fourth attempt",
        "fifth attempt", "last attempt",
    ]
    assert all("answers" not in data for data in questions)
    opened = [call.kwargs for call in h.sample_open.await_args_list]
    assert [data["attempt"] for data in opened] == list(range(1, 7))
    assert len({data["token"] for data in opened}) == 6
    assert [call.kwargs for call in h.sample_result.await_args_list] == [
        {**data, "accept": True} for data in opened
    ]
    assert [text for op, text in h.log if op == "announce"] == [
        speaker_dialog.PACKS["en"].SPEAKER_REPLIES["saved"],
    ]
    h.question_cancel.assert_not_awaited()
    h.cancel.assert_not_awaited()
    h.registry.refresh.assert_awaited_once()


@pytest.mark.parametrize("during_prompt", [True, False])
async def test_station_stop_ends_enrollment_silently(harness, during_prompt):
    h = harness
    h.statuses.extend([
        enrollment(1, 0, "first phrase"),
        enrollment(1, 0, active=False, note="cancelled"),
    ])
    h.sample_playback.return_value = not during_prompt
    h.answers.append({"sentence": "first phrase"})
    if not during_prompt:
        h.sample_result.side_effect = SpeakerError("stale")
    await h.dialog.begin(_DEVICE, "Eva")
    if job := h.dialog._jobs.get(_DEVICE):
        async with asyncio.timeout(2):
            await job.task
    assert [op for op, _ in h.log] == (
        ["begin", "sample_open", "ask_question"] if during_prompt else
        ["begin", "sample_open", "ask_question", "sample_result"]
    )
    h.question_cancel.assert_awaited_once_with(token=h.sample_open.await_args.kwargs["token"])
    h.cancel.assert_not_awaited()
    assert not h.dialog.errors
    assert not h.statuses
    h.registry.refresh.assert_not_awaited()


async def test_two_empty_samples_cancel_without_advancing(harness):
    h = harness
    h.statuses.extend([
        enrollment(1, 0, "first"),
        enrollment(2, 0, "repeat first", note="too_short"),
        enrollment(3, 0, "repeat first", note="too_short"),
    ])
    h.answers.extend([{"sentence": " ... "}, HomeAssistantError(translation_key="no_answer")])
    await h.dialog.begin(_DEVICE, "Eva")
    async with asyncio.timeout(2):
        await h.dialog._jobs[_DEVICE].task
    assert [data["question"] for op, data in h.log if op == "ask_question"] == ["first", "repeat first"]
    assert h.log[-1] == ("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["too_short"])
    assert h.dialog.errors[_DEVICE] == "too_short"
    assert [(call.kwargs["attempt"], call.kwargs["accept"]) for call in h.sample_result.await_args_list] == [
        (1, False), (2, False),
    ]
    h.question_cancel.assert_not_awaited()
    h.cancel.assert_awaited_once_with(session=_SESSION)
    h.registry.refresh.assert_not_awaited()


async def test_attempt_limit_explained_without_requesting_another_sample(harness):
    h = harness
    h.statuses.extend([
        enrollment(12, 3, "fourth phrase"),
        enrollment(13, 0, active=False, note="limit"),
    ])
    h.answers.append({"sentence": "fourth phrase"})
    await h.dialog.begin(_DEVICE, "Eva", replace_id="profile", replace_revision=3)
    async with asyncio.timeout(2):
        await h.dialog._jobs[_DEVICE].task
    assert [call.kwargs["attempt"] for call in h.sample_open.await_args_list] == [12]
    h.sample_result.assert_awaited_once_with(**h.sample_open.await_args.kwargs, accept=True)
    assert h.log[-1] == ("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["limit"])
    h.cancel.assert_not_awaited()
    h.registry.refresh.assert_not_awaited()


async def test_failed_playback_ack_cancels_without_sample_result(harness):
    h = harness
    h.statuses.extend([enrollment(1, 0, "first phrase"), enrollment(1, 0, "first phrase")])
    h.sample_playback.return_value = False
    await h.dialog.begin(_DEVICE, "Eva")
    if job := h.dialog._jobs.get(_DEVICE):
        async with asyncio.timeout(2):
            await job.task
    assert [op for op, _ in h.log] == ["begin", "sample_open", "ask_question", "cancel"]
    h.sample_result.assert_not_awaited()
    h.question_cancel.assert_awaited_once_with(token=h.sample_open.await_args.kwargs["token"])
    assert h.dialog.errors[_DEVICE] == "tts"


@pytest.mark.parametrize("lost_reply", [False, True])
async def test_cancel_during_begin_accepts_only_the_exact_session(harness, lost_reply):
    h = harness
    entered = asyncio.Event()

    async def begin(**_):
        entered.set()
        await asyncio.Event().wait()

    h.begin.side_effect = begin
    begin_call = asyncio.create_task(h.dialog.begin(_DEVICE, "Eva"))
    async with asyncio.timeout(2):
        await entered.wait()
        with pytest.raises(SpeakerError, match="busy"):
            await h.dialog.begin(_DEVICE, "Daniel")
        with pytest.raises(SpeakerError, match="stale"):
            await h.dialog.cancel(_DEVICE, "cd" * 16)
        h.cancel.assert_not_awaited()
        if lost_reply:
            h.cancel.side_effect = SpeakerError("unavailable")
        h.statuses.append(enrollment(1, 0, active=False, note="cancelled"))
        await h.dialog.cancel(_DEVICE, _SESSION)
        with pytest.raises(SpeakerError, match="stale"):
            await begin_call
    assert h.log == [("begin", {"name": "Eva", "session": _SESSION}), ("cancel", {"session": _SESSION})]


async def test_panel_cancel_after_replacement_commit_reports_saved_and_keeps_final_announcement(harness):
    h = harness
    release = asyncio.Event()

    async def hold_final_playback(_):
        await release.wait()
        return True

    h.playback.side_effect = hold_final_playback
    h.answers.extend({"sentence": f"Phrase {n}"} for n in range(1, 6))
    h.statuses.extend(enrollment(n, n - 1, f"Phrase {n}") for n in range(1, 6))
    saved = enrollment(6, 5, active=False, note="saved")
    h.statuses.extend([saved, saved])
    h.cancel.side_effect = SpeakerError("stale")
    await h.dialog.begin(_DEVICE, "Eva", replace_id="ef" * 16, replace_revision=7)
    task = h.dialog._jobs[_DEVICE].task
    async with asyncio.timeout(2):
        await h.announced.wait()
        with pytest.raises(SpeakerError, match="already_saved"):
            await h.dialog.cancel(_DEVICE, _SESSION)
        assert not task.done()
        release.set()
        await task
    h.begin.assert_awaited_once_with(name="Eva", replace_id="ef" * 16, replace_revision=7, session=_SESSION)
    assert h.log[-2:] == [
        ("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["saved"]),
        ("cancel", {"session": _SESSION}),
    ]
    h.cancel.assert_awaited_once_with(session=_SESSION)
    h.registry.refresh.assert_awaited_once()


@pytest.mark.parametrize("failure", ["first", "fifth", "reconnect"])
async def test_lost_sample_result_is_not_retried_or_announced_as_saved(harness, failure):
    h = harness
    last = failure != "first"
    last_attempt = 5 if last else 1
    h.answers.extend({"sentence": f"Phrase {n}"} for n in range(1, last_attempt + 1))
    h.statuses.extend(enrollment(n, n - 1, f"Phrase {n}") for n in range(1, last_attempt + 1))

    async def lose_result(*, attempt, **_):
        if attempt == last_attempt:
            if failure != "reconnect":
                raise SpeakerError("unavailable")
            h.client._connection = Connection()
        return {}

    h.sample_result.side_effect = lose_result
    lock = asyncio.Lock()
    refreshed = asyncio.Event()

    async def refresh():
        assert _DEVICE not in h.dialog._jobs
        async with lock:
            refreshed.set()

    h.registry.refresh.side_effect = refresh
    async with asyncio.timeout(2):
        async with lock:
            await h.dialog.begin(_DEVICE, "Eva", replace_id="profile", replace_revision=3)
            await h.dialog._jobs[_DEVICE].task
            assert not refreshed.is_set()
        if last:
            await refreshed.wait()
    assert [call.kwargs["attempt"] for call in h.sample_open.await_args_list] == list(range(1, last_attempt + 1))
    assert h.sample_result.await_count == last_attempt
    if failure == "reconnect":
        h.question_cancel.assert_not_awaited()
        h.cancel.assert_not_awaited()
    else:
        h.question_cancel.assert_awaited_once_with(token=h.sample_open.await_args.kwargs["token"])
        h.cancel.assert_awaited_once_with(session=_SESSION)
    assert not h.announced.is_set()
    assert h.dialog.errors[_DEVICE] == "unavailable"
    assert h.registry.refresh.await_count == int(last)


async def test_lost_sample_open_reply_closes_its_token_before_cancelling_session(harness):
    h = harness
    h.statuses.append(enrollment(1, 0, "first"))
    h.sample_open.side_effect = SpeakerError("unavailable")

    async def cancel(**_):
        h.question_cancel.assert_awaited_once_with(token=h.sample_open.await_args.kwargs["token"])
        return {}

    h.cancel.side_effect = cancel
    async with asyncio.timeout(2):
        await h.dialog.begin(_DEVICE, "Eva")
        await h.dialog._jobs[_DEVICE].task
    h.sample_open.assert_awaited_once()
    h.sample_result.assert_not_awaited()
    h.cancel.assert_awaited_once_with(session=_SESSION)
    assert not h.question_announced.is_set()


@pytest.mark.parametrize(("change", "error"), [
    ({"session": "cd" * 16}, None),
    ({"ready": 1}, "invalid"),
    ({"prompt": " "}, "invalid"),
    ({"attempt": 13}, "invalid"),
    ({"note": "storage", "active": False, "prompt": None}, "storage"),
])
async def test_bad_or_terminal_status_does_not_open_sample(harness, change, error):
    h = harness
    status = enrollment(1, 0, "first phrase")
    status["enrollment"].update(change)
    h.statuses.append(status)
    async with asyncio.timeout(2):
        await h.dialog.begin(_DEVICE, "Eva")
        if job := h.dialog._jobs.get(_DEVICE):
            await job.task
    assert h.dialog.errors.get(_DEVICE) == error
    h.sample_open.assert_not_awaited()
    h.registry.refresh.assert_not_awaited()
    assert h.cancel.await_count == int(error != "storage")


async def test_lost_begin_response_cancels_the_created_session(harness):
    h = harness
    active = set()

    async def begin(*, session, **_):
        active.add(session)
        raise SpeakerError("unavailable")

    async def cancel(*, session):
        active.remove(session)
        return {}

    h.begin.side_effect = begin
    h.cancel.side_effect = cancel
    with pytest.raises(SpeakerError, match="unavailable"):
        await h.dialog.begin(_DEVICE, "Eva")
    assert not active
    assert h.log == [("begin", {"name": "Eva", "session": _SESSION}), ("cancel", {"session": _SESSION})]


async def test_ack_on_replaced_connection_cannot_submit_sample(harness):
    h = harness
    h.statuses.append(enrollment(1, 0, "first phrase"))
    release = asyncio.Event()

    async def play(_):
        await release.wait()
        return True

    h.sample_playback.side_effect = play
    h.answers.append({"sentence": "first phrase"})
    await h.dialog.begin(_DEVICE, "Eva")
    job = h.dialog._jobs[_DEVICE].task
    async with asyncio.timeout(2):
        await h.question_announced.wait()
        h.client._connection = Connection()
        release.set()
        await job
    h.sample_result.assert_not_awaited()
    h.cancel.assert_not_awaited()
    h.question_cancel.assert_not_awaited()
    assert not h.connection.callbacks


async def test_unload_cancels_its_session_and_releases_ack_observer(harness):
    h = harness
    h.statuses.append(enrollment(1, 0, "first phrase"))

    # Блокируем сервис на подсказке, чтобы выгрузка совпала с ожиданием playback.
    async def blocked(_):
        await asyncio.Event().wait()

    cancelled = asyncio.Event()
    h.sample_playback.side_effect = blocked
    h.cancel.side_effect = lambda **_: cancelled.set() or {}
    await h.dialog.begin(_DEVICE, "Eva")
    job = h.dialog._jobs[_DEVICE].task
    async with asyncio.timeout(2):
        await h.question_announced.wait()
        h.dialog.close()
        with pytest.raises(asyncio.CancelledError):
            await job
        await cancelled.wait()
    h.question_cancel.assert_awaited_once_with(token=h.sample_open.await_args.kwargs["token"])
    h.sample_result.assert_not_awaited()
    h.cancel.assert_awaited_once_with(session=_SESSION)
    assert not h.connection.callbacks


async def test_panel_stale_cancel_cannot_stop_a_new_session(harness):
    h = harness
    current = "cd" * 16
    active = {current}

    async def cancel(*, session):
        if session not in active:
            raise SpeakerError("stale")
        active.remove(session)
        return {}

    h.cancel.side_effect = cancel
    status = enrollment(1, 0)
    status["enrollment"].update(session=current)
    h.statuses.append(status)
    with pytest.raises(SpeakerError, match="stale"):
        await h.dialog.cancel(_DEVICE, _SESSION)
    assert active == {current}
    status["enrollment"].update(active=False, note="cancelled")
    h.statuses.append(status)
    await h.dialog.cancel(_DEVICE, current)
    assert not active


class _QuestionSatellite(satellite_entity.AssistSatelliteEntity):
    def async_get_configuration(self):
        raise NotImplementedError

    async def async_set_configuration(self, config):
        raise NotImplementedError

    def on_pipeline_event(self, event):
        pass

    async def _resolve_announcement_media_id(self, message, media_id, preannounce_media_id=None):
        if media_id is None:
            assert "pulsar:" not in message
            return SimpleNamespace(media_id="http://localhost/api/tts_proxy/test.wav")
        assert media_id == "http://localhost/api/tts_proxy/test.wav"
        return SimpleNamespace(message=message)

    async def async_start_conversation(self, announcement):
        op, token = self.question_calls[-1]
        assert op in {"question_open", "sample_open", "verify_open"}
        assert announcement.message == f"pulsar:speaker-question:{token}"
        self.prompts.put_nowait(token)
        self.prompt_started.set()
        await self.prompt_finished.wait()

    def async_write_ha_state(self):
        self.hass.states.async_set(self.entity_id, self.state, context=self._context)


@pytest.fixture
async def native_question(hass, harness, monkeypatch):
    satellite = _QuestionSatellite()
    satellite.hass = hass
    satellite.entity_id = _SATELLITE
    satellite.platform = SimpleNamespace(
        config_entry=MockConfigEntry(domain="esphome", state=ConfigEntryState.LOADED),
    )
    satellite.prompt_started = asyncio.Event()
    satellite.prompt_finished = asyncio.Event()
    satellite.connection = harness.connection
    satellite.question_calls = harness.question_calls
    satellite.prompts = asyncio.Queue()
    satellite.transcript = "Eva"
    end_stages = []

    async def pipeline(_hass, *, end_stage, event_callback, **_):
        end_stages.append(end_stage)
        if satellite.transcript is not None:
            event_callback(PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": satellite.transcript}}))
        event_callback(PipelineEvent(PipelineEventType.RUN_END))

    monkeypatch.setattr(satellite_entity, "async_pipeline_from_audio_stream", pipeline)
    hass.data[assist_satellite.DATA_COMPONENT] = SimpleNamespace(
        get_entity=lambda _: satellite,
        async_register_entity_service=lambda *_: None,
    )
    async_setup_services(hass)
    return satellite, end_stages


async def _start_native_question(hass, harness, satellite):
    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    await harness.dialog.sentence(voice_input(context), "enroll", "en")
    task = harness.dialog._jobs[_DEVICE].task
    hass.states.async_set(_SATELLITE, "idle", context=context)
    await satellite.prompt_started.wait()
    return task


async def _speak(satellite):
    async def audio():
        yield b"\0\0"

    satellite.connection.dispatch(VoiceAssistantRequest(start=True))
    await satellite.async_accept_pipeline_from_satellite(audio())


async def _answer_next(satellite, text):
    token = await satellite.prompts.get()
    satellite.prompt_finished.clear()
    satellite.transcript = text
    satellite.connection.acknowledge(True)
    satellite.prompt_finished.set()
    await _speak(satellite)
    satellite.prompt_finished.clear()
    return token


@pytest.mark.parametrize(("language", "command"), [
    ("ru", "Запомни мой голос"),
    ("ru", "Сохрани мой голос"),
    ("ru", "Запиши мой голос"),
    ("ru", "Давай познакомимся"),
    ("ru", "Запомни меня"),
    ("en", "Remember my voice"),
])
async def test_assist_enroll_phrase_runs_name_consent_and_five_stt_questions(
    hass, harness, native_question, monkeypatch, language, command,
):
    h = harness
    satellite, end_stages = native_question
    replies = speaker_dialog.PACKS[language].SPEAKER_REPLIES
    profile_name = "Ева" if language == "ru" else "Eva"
    hass.config.language = language
    assert await async_setup_component(hass, "conversation", {})

    async def route(trigger, context):
        user_input = ConversationInput(**{**trigger["user_input"], "context": context})
        return await h.dialog.sentence(user_input, trigger["id"], trigger["language"])

    async def say(text, context):
        result = await async_converse(
            hass, text, None, context, language=language, device_id=_DEVICE, satellite_id=_SATELLITE,
        )
        return result.as_dict()["response"]["speech"]["plain"]["speech"]

    context = Context()
    hass.states.async_set(_SATELLITE, "processing", context=context)
    assert await say(command, context) != replies["starting"]
    assert _DEVICE not in h.dialog._jobs
    h.begin.assert_not_awaited()

    phrases = {lang: pack.SPEAKER_PHRASES for lang, pack in speaker_dialog.PACKS.items()}
    unsubscribe = sentences.register(hass, h.registry.entry, [(phrases, route)])
    try:
        h.statuses.extend(enrollment(n, n - 1, f"Phrase {n}") for n in range(1, 6))
        h.statuses.append(enrollment(6, 5, active=False, note="saved"))
        async with asyncio.timeout(2):
            assert await say(command, context) == replies["starting"]
            job = h.dialog._jobs[_DEVICE].task
            hass.states.async_set(_SATELLITE, "idle", context=context)
            tokens = [
                await _answer_next(satellite, profile_name),
                await _answer_next(satellite, replies["yes"]),
            ]
            # Даже фраза-команда и неточная расшифровка остаются в STT,
            # а не идут в агента или в сравнение с текстом подсказки.
            for text in ("turn on the light", "turn of the lihgt", "three", "four", "five"):
                tokens.append(await _answer_next(satellite, text))
            await job
            await _speak(satellite)

            turn = Context()
            current = AsyncMock(return_value={"name": profile_name, "profile_id": "a"})
            monkeypatch.setattr(speaker_dialog, "current_profile", current)
            question = "Как меня зовут?" if language == "ru" else "Who am I?"
            assert await say(question, turn) == replies["known"].format(name=profile_name)
            current.assert_awaited_once_with(hass, _SATELLITE, _DEVICE, turn)
    finally:
        unsubscribe()
    assert len(set(tokens)) == 7 and _SESSION not in tokens
    assert end_stages == [PipelineStage.STT] * 7 + [PipelineStage.TTS]
    h.begin.assert_awaited_once_with(name=profile_name, session=_SESSION)
    assert [call.kwargs for call in h.sample_result.await_args_list] == [
        {"session": _SESSION, "token": token, "attempt": attempt, "accept": True}
        for attempt, token in enumerate(tokens[2:], 1)
    ]
    assert [token for op, token in h.question_calls if op == "question_cancel"] == tokens[:2]
    assert h.log[-1] == ("announce", replies["saved"])
    h.registry.refresh.assert_awaited_once()


@pytest.mark.parametrize(("language", "stop", "station_stop"), [
    ("en", "No, please stop, Alice!", False),
    ("ru", "Нет, не надо, Алиса!", False),
    ("ru", "Стоп!", True),
])
async def test_fifth_stt_stop_never_submits_sample(hass, harness, native_question, language, stop, station_stop):
    h = harness
    satellite, end_stages = native_question
    hass.config.language = language
    h.statuses.extend(enrollment(n, n - 1, f"Phrase {n}") for n in range(1, 6))
    async with asyncio.timeout(2):
        await h.dialog.begin(_DEVICE, "Eva", replace_id="profile", replace_revision=3)
        job = h.dialog._jobs[_DEVICE].task
        for n in range(1, 5):
            await _answer_next(satellite, f"Recognition {n}")
        if station_stop:
            token = await satellite.prompts.get()
            h.connection.acknowledge(True)
            satellite.prompt_finished.set()
            h.connection.dispatch(VoiceAssistantRequest(start=True))
            satellite._internal_on_pipeline_event(
                PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": stop}}),
            )
            h.connection.dispatch(VoiceAssistantRequest(start=False))
            # Немедленный новый запуск не должен попасть в тот же STT-вопрос.
            await _speak(satellite)
            await job
        else:
            token = await _answer_next(satellite, stop)
            await job
            await _speak(satellite)
    assert end_stages == [PipelineStage.STT] * (4 if station_stop else 5) + [PipelineStage.TTS]
    assert [call.kwargs["attempt"] for call in h.sample_result.await_args_list] == [1, 2, 3, 4]
    h.question_cancel.assert_awaited_once_with(token=token)
    h.cancel.assert_awaited_once_with(session=_SESSION)
    assert h.log[-1] == ("cancel", {"session": _SESSION})
    assert not h.announced.is_set()
    assert not h.dialog.errors
    h.registry.refresh.assert_not_awaited()


async def test_native_fifth_empty_sample_needs_a_retry_before_saved(harness, native_question):
    h = harness
    satellite, end_stages = native_question
    h.statuses.extend(enrollment(n, n - 1, f"Phrase {n}") for n in range(1, 6))
    h.statuses.extend([
        enrollment(6, 4, "Repeat fifth", note="too_short"),
        enrollment(6, 5, active=False, note="saved"),
    ])
    async with asyncio.timeout(2):
        await h.dialog.begin(_DEVICE, " Eva ")
        job = h.dialog._jobs[_DEVICE].task
        for n in range(1, 5):
            await _answer_next(satellite, f"Recognition {n}")
        empty = await _answer_next(satellite, None)
        assert not h.announced.is_set()
        repeated = await _answer_next(satellite, "Recognition five")
        await job
    h.begin.assert_awaited_once_with(name="Eva", session=_SESSION)
    h.question_open.assert_not_awaited()
    assert [call.kwargs for call in h.sample_result.await_args_list[-2:]] == [
        {"session": _SESSION, "token": empty, "attempt": 5, "accept": False},
        {"session": _SESSION, "token": repeated, "attempt": 6, "accept": True},
    ]
    assert end_stages == [PipelineStage.STT] * 6
    assert h.log[-1] == ("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["saved"])
    h.registry.refresh.assert_awaited_once()


@pytest.mark.parametrize("started", [False, True])
async def test_native_no_answer_refuses_sample_only_on_its_own_started_run(harness, native_question, started):
    h = harness
    satellite, end_stages = native_question
    h.statuses.extend([enrollment(1, 0, "first"), enrollment(1, 0, active=False, note="cancelled")])
    async with asyncio.timeout(2):
        await h.dialog.begin(_DEVICE, "Eva")
        job = h.dialog._jobs[_DEVICE].task
        if started:
            token = await _answer_next(satellite, None)
        else:
            token = await satellite.prompts.get()
            h.connection.acknowledge(True)
            satellite.prompt_finished.set()
            satellite._internal_on_pipeline_event(PipelineEvent(PipelineEventType.RUN_END))
        await job
        await _speak(satellite)
    if started:
        h.sample_result.assert_awaited_once_with(session=_SESSION, token=token, attempt=1, accept=False)
        h.question_cancel.assert_not_awaited()
    else:
        h.sample_result.assert_not_awaited()
        h.question_cancel.assert_awaited_once_with(token=token)
    assert end_stages == ([PipelineStage.STT] if started else []) + [PipelineStage.TTS]
    assert not h.announced.is_set()


async def test_confirmed_panel_cancel_stops_job_without_waiting_for_question_cancel(harness, native_question):
    h = harness
    satellite, end_stages = native_question
    cancelling = asyncio.Event()
    released = asyncio.Event()
    h.statuses.extend([enrollment(1, 0, "first"), enrollment(1, 0, active=False, note="cancelled")])

    async def cancel_question(**_):
        cancelling.set()
        await released.wait()
        return {}

    h.question_cancel.side_effect = cancel_question
    async with asyncio.timeout(2):
        await h.dialog.begin(_DEVICE, "Eva")
        token = await satellite.prompts.get()
        intercept = h.dialog._questions[_DEVICE]
        await h.dialog.cancel(_DEVICE, _SESSION)
        assert _DEVICE not in h.dialog._jobs
        await cancelling.wait()
        assert not intercept.done()
        released.set()
        with pytest.raises(asyncio.CancelledError):
            await intercept
        await _speak(satellite)
    h.sample_result.assert_not_awaited()
    h.question_cancel.assert_awaited_once_with(token=token)
    h.cancel.assert_awaited_once_with(session=_SESSION)
    assert end_stages == [PipelineStage.TTS]


@pytest.mark.parametrize("during_playback", [False, True])
async def test_stop_confirmation_then_immediate_new_enrollment(hass, harness, native_question, during_playback):
    satellite, end_stages = native_question
    async with asyncio.timeout(2):
        job = await _start_native_question(hass, harness, satellite)
        harness.connection.acknowledge(True)
        satellite.prompt_started.clear()
        satellite.prompt_finished.set()
        await _speak(satellite)
        satellite.prompt_finished.clear()
        await satellite.prompt_started.wait()
        harness.connection.acknowledge(not during_playback)
        satellite.prompt_finished.set()
        if not during_playback:
            harness.connection.dispatch(VoiceAssistantRequest(start=False))
        # Новый Run приходит в том же чтении сокета, до отмены задачи HA.
        await _speak(satellite)
        assert end_stages == [PipelineStage.STT, PipelineStage.TTS]
        await job
        assert not harness.log
        assert not harness.dialog.errors
        satellite.prompt_started.clear()
        satellite.prompt_finished.clear()
        next_job = await _start_native_question(hass, harness, satellite)
        harness.connection.acknowledge(False)
        satellite.prompt_finished.set()
        await next_job
    assert not harness.connection.callbacks
    harness.begin.assert_not_awaited()


async def test_cancelled_arm_releases_same_read_run(hass, harness, native_question):
    satellite, end_stages = native_question
    async with asyncio.timeout(2):
        job = await _start_native_question(hass, harness, satellite)
        harness.connection.dispatch(ExecuteServiceResponse(
            call_id=0, error_message=f"pulsar:speaker-question-cancelled:{harness.question_open.await_args.kwargs['token']}",
        ))
        await _speak(satellite)
        await job
    assert end_stages == [PipelineStage.TTS]
    assert not harness.log
    harness.begin.assert_not_awaited()


async def test_native_stop_keeps_stt_cancellation_without_capturing_next_run(hass, harness, native_question):
    satellite, end_stages = native_question
    async with asyncio.timeout(2):
        job = await _start_native_question(hass, harness, satellite)
        harness.connection.acknowledge(True)
        satellite.prompt_finished.set()
        harness.connection.dispatch(VoiceAssistantRequest(start=True))
        satellite._internal_on_pipeline_event(
            PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "Alice, stop!"}}),
        )
        harness.connection.dispatch(VoiceAssistantRequest(start=False))
        await _speak(satellite)
        await job
    assert end_stages == [PipelineStage.TTS]
    assert harness.log == [("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["cancelled"])]
    harness.begin.assert_not_awaited()


async def test_answer_deadline_starts_after_playback(hass, harness, native_question, monkeypatch):
    satellite, end_stages = native_question
    now = hass.loop.time
    offset = 0
    monkeypatch.setattr(hass.loop, "time", lambda: now() + offset)
    async with asyncio.timeout(120):
        job = await _start_native_question(hass, harness, satellite)
        offset = speaker_dialog._QUESTION_TIMEOUT - 2
        harness.connection.acknowledge(True)
        satellite.prompt_finished.set()
        offset += 4
        satellite.prompt_started.clear()
        await _speak(satellite)
        # Первый ответ после старого общего дедлайна всё равно запустил подтверждение.
        satellite.prompt_finished.clear()
        await satellite.prompt_started.wait()
        harness.connection.acknowledge(False)
        await job
    assert end_stages == [PipelineStage.STT]


@pytest.mark.parametrize("unload", [False, True])
async def test_cancelled_question_keeps_its_reply_out_of_ordinary_assist(hass, harness, native_question, unload):
    satellite, end_stages = native_question
    cancelling = asyncio.Event()
    released = asyncio.Event()

    async def cancel_question(*, token):
        cancelling.set()
        await released.wait()
        return {}

    harness.question_cancel.side_effect = cancel_question
    async with asyncio.timeout(2):
        job = await _start_native_question(hass, harness, satellite)
        intercept = harness.dialog._questions[_DEVICE]
        if unload:
            assert await hass.config_entries.async_unload(harness.registry.entry.entry_id)
        else:
            job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        await cancelling.wait()
        assert satellite.state == "responding"
        harness.connection.acknowledge(True)
        satellite.prompt_finished.set()
        await _speak(satellite)
        released.set()
        with pytest.raises(asyncio.CancelledError):
            await intercept
        await _speak(satellite)
    assert end_stages == [PipelineStage.STT, PipelineStage.TTS]
    assert not harness.connection.callbacks
    assert not harness.log
    harness.begin.assert_not_awaited()


async def test_lost_question_cancel_does_not_route_a_late_reply_to_intent(
    hass, harness, native_question, monkeypatch,
):
    satellite, end_stages = native_question
    cancelling = asyncio.Event()
    now = hass.loop.time
    offset = 0
    monkeypatch.setattr(hass.loop, "time", lambda: now() + offset)

    async def lose_cancel(*, token):
        cancelling.set()
        raise SpeakerError("unavailable")

    harness.question_cancel.side_effect = lose_cancel
    async with asyncio.timeout(120):
        job = await _start_native_question(hass, harness, satellite)
        offset = speaker_dialog._QUESTION_TIMEOUT + 1
        await cancelling.wait()
        harness.connection.acknowledge(True)
        satellite.prompt_finished.set()
        await _speak(satellite)
        await job
        await _speak(satellite)
    assert end_stages == [PipelineStage.STT, PipelineStage.TTS]
    assert harness.log == [("announce", speaker_dialog.PACKS["en"].SPEAKER_REPLIES["tts"])]
    harness.begin.assert_not_awaited()


@pytest.mark.parametrize("success", [False, True])
async def test_failed_question_or_no_answer_releases_next_assist_run(hass, harness, native_question, monkeypatch, success):
    satellite, end_stages = native_question
    monkeypatch.setattr(speaker_dialog, "_ANSWER_TIMEOUT", 0)
    async with asyncio.timeout(2):
        job = await _start_native_question(hass, harness, satellite)
        harness.connection.acknowledge(success)
        satellite.prompt_finished.set()
        await job
        if success:
            assert harness.dialog.errors[_DEVICE] == "timeout"
        else:
            assert _DEVICE not in harness.dialog.errors
            assert not harness.log
        await _speak(satellite)
    assert end_stages == [PipelineStage.TTS]
    assert not harness.connection.callbacks
    harness.begin.assert_not_awaited()
