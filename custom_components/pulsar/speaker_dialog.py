"""Запись и удаление голосового профиля через Assist на той же станции."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import re
from secrets import token_hex
from typing import TYPE_CHECKING, Any
from unicodedata import category

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import assist_satellite
from homeassistant.components.conversation import ConversationInput
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_RESTORED
from homeassistant.core import Context, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

from .language import PACKS, language_code
from .sentences import async_action, async_can_read
from .speaker_api import SpeakerError, _enrollment, _integer, current_profile, matches_turn, request, stations

if TYPE_CHECKING:
    from .speakers import Speakers

_POLL = 0.5
_IDLE_TIMEOUT = 30
_QUESTION_TIMEOUT = 30
_ANSWER_TIMEOUT = 30
# Станция ограничивает ожидание запроса и его воспроизведение: по 60 с.
_QUESTION_WIRE_TIMEOUT = 120
_ATTEMPT_TIMEOUT = 30
_CANCEL_TIMEOUT = 5
_SAMPLE_COUNT = 5

_ADDRESSEE = r"(?:алиса|яндекс|ясмина|alisa|alice|yandex|yasmina)"
_STOP_WORD = r"(?:стоп|хватит|отмена|не надо|stop|enough|cancel|no need|never mind|don t)"
_STOP_ANSWER = re.compile(
    rf"(?:{_ADDRESSEE} )?(?:(?:да|нет|yes|no|please|пожалуйста) )*{_STOP_WORD}(?: {_STOP_WORD})*"
    rf"(?: (?:please|пожалуйста))?(?: {_ADDRESSEE})?"
)


def _answer_words(sentence: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", sentence.casefold()))


def _valid_name(name: str) -> bool:
    return (
        isinstance(name, str)
        and 1 <= len(name) <= 32
        and name == name.strip()
        and name.casefold() not in {"unknown", "unavailable"}
        and not any(category(c) in {"Cc", "Cs"} for c in name)
    )


def _optional_name(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SpeakerError("invalid")
    name = value.strip()
    if name and not _valid_name(name):
        raise SpeakerError("invalid")
    return name or None


def _spoken_name(sentence: str, prefix: str) -> str:
    def trim(text: str) -> str:
        start, end = 0, len(text)
        while start < end and (text[start].isspace() or category(text[start])[0] == "P"):
            start += 1
        while end > start and (text[end - 1].isspace() or category(text[end - 1])[0] == "P"):
            end -= 1
        return text[start:end]

    text = trim(sentence)
    if match := re.match(rf"{prefix}(?!\w)", text, re.IGNORECASE):
        text = trim(text[match.end():])
    if not _valid_name(text):
        raise SpeakerError("invalid")
    return text


@dataclass(slots=True)
class _Job:
    device_id: str
    satellite_id: str
    runtime: Any
    connection: Any
    context: Context
    replies: dict[str, str]
    session: str
    naming: bool = False
    begin_sent: bool = False
    needs_cancel: bool = False
    done: int = 0
    uncertain_result: bool = False
    task: asyncio.Task | None = None


class Dialog:
    def __init__(self, registry: "Speakers") -> None:
        self.registry = registry
        self.hass = registry.hass
        self.entry = registry.entry
        self._generation = self.entry.runtime_data
        self._closed = False
        self._jobs: dict[str, _Job] = {}
        self._questions: dict[str, asyncio.Task] = {}
        self.errors: dict[str, str] = {}

    def _live(self) -> bool:
        return (
            not self._closed
            and self.entry.state is ConfigEntryState.LOADED
            and self.entry.runtime_data is self._generation
            and self._generation["options"] is self.entry.options
        )

    def _reserve(self, device_id: str, station: dict, context: Context, language: str) -> _Job:
        if not self._live():
            raise SpeakerError("stale")
        if device_id in self._jobs or device_id in self._questions:
            raise SpeakerError("busy")
        runtime = station["runtime"]
        satellite_id = station["satellite_id"]
        if not station["available"] or not satellite_id:
            raise SpeakerError("unavailable")
        connection = runtime.client._connection
        if connection is None or not connection.is_connected:
            raise SpeakerError("unavailable")
        job = _Job(device_id, satellite_id, runtime, connection, context,
                   PACKS[language].SPEAKER_REPLIES, token_hex(16))
        self._jobs[device_id] = job
        self.errors.pop(device_id, None)
        return job

    def _release(self, job: _Job) -> None:
        if self._jobs.get(job.device_id) is job:
            del self._jobs[job.device_id]

    def _same_connection(self, job: _Job, *, available: bool = True) -> bool:
        station = stations(self.hass).get(job.device_id)
        return bool(
            station and (not available or station["available"])
            and station["satellite_id"] == job.satellite_id
            and station["runtime"] is job.runtime
            and job.runtime.client._connection is job.connection
            and job.connection.is_connected
        )

    def _check(self, job: _Job):
        if not self._live() or self._jobs.get(job.device_id) is not job:
            raise SpeakerError("stale")
        state = self.hass.states.get(job.satellite_id)
        if not self._same_connection(job) or state is None or state.attributes.get(ATTR_RESTORED):
            raise SpeakerError("unavailable")
        return state

    def _idle(self, job: _Job) -> None:
        if self._check(job).state != "idle":
            raise SpeakerError("busy")

    async def _rpc(self, job: _Job, op: str, **fields) -> dict:
        self._check(job)
        response = await request(job.runtime, op, **fields)
        self._check(job)
        return response

    async def sentence(self, user_input: ConversationInput, action: str, language: str) -> str:
        replies = PACKS[language].SPEAKER_REPLIES
        satellite_id = user_input.satellite_id
        context = user_input.context
        if action == "who":
            if not self._live() or not satellite_id or not await async_can_read(
                self.hass, context, satellite_id
            ):
                return replies["unknown"]
            profile = await current_profile(self.hass, satellite_id, user_input.device_id, context)
            if (
                self._live() and profile and profile.get("name")
                and self.registry.allows(profile["profile_id"], user_input.device_id, satellite_id)
            ):
                return replies["known"].format(name=profile["name"])
            return replies["unknown"]
        if action not in ("enroll", "delete"):
            raise ValueError("invalid speaker sentence action")
        unavailable = replies["delete_failed" if action == "delete" else "unavailable"]
        if not self.registry.available:
            return unavailable

        match = next(
            ((device_id, station) for device_id, station in stations(self.hass).items()
             if satellite_id and station["satellite_id"] == satellite_id
             and user_input.device_id in (None, device_id)),
            None,
        )
        if match is None:
            return unavailable
        if match[1]["available"] and not match[1]["encrypted"]:
            return replies["encryption_required"]
        try:
            job = self._reserve(*match, context, language)
        except SpeakerError as err:
            return replies["busy"] if err.code == "busy" else unavailable
        try:
            if not await async_can_read(self.hass, context, satellite_id) or not self.registry.available:
                return unavailable
            profile = None
            if action == "delete":
                profile = await current_profile(self.hass, satellite_id, job.device_id, context)
                if not profile or not self.registry.voice_matches(job.device_id, profile):
                    return replies["delete_unknown"]
            elif not self.registry.supported(job.device_id):
                await self._rpc(job, "status", offset=0)
            state = self._check(job)
            if state.state not in {"processing", "responding"} or not matches_turn(
                self.hass, state, job.device_id, context
            ):
                return replies["delete_cancelled" if action == "delete" else "cancelled"]
            if profile is not None:
                job.task = self.entry.async_create_background_task(
                    self.hass, self._run_delete(job, profile, self.registry.revision), "pulsar_voice_delete"
                )
                return replies["delete_starting"]
            job.task = self.entry.async_create_background_task(
                self.hass, self._run(job, voice=True), "pulsar_voice_enrollment"
            )
            return replies["starting"]
        except SpeakerError as err:
            return unavailable if action == "delete" else replies.get(err.code, unavailable)
        finally:
            if job.task is None:
                self._release(job)

    async def _run_delete(self, job: _Job, profile: dict, revision: int) -> None:
        from aioesphomeapi.api_pb2 import VoiceAssistantRequest

        starts = 0
        stopped = False

        @callback
        def track_turn(message: VoiceAssistantRequest) -> None:
            nonlocal starts, stopped
            if message.start:
                starts += 1
            elif starts:
                stopped = True

        unsubscribe = None
        try:
            await self._wait_idle(job)
            # Первый запуск — ответ на вопрос. Следующий виден на проводе
            # раньше, чем HA закончит проверку pipeline и выйдет из idle.
            unsubscribe = job.connection.add_message_callback(track_turn, (VoiceAssistantRequest,))
            question = job.replies["delete_confirm"].format(name=profile["name"])
            try:
                await self._question(job, question, verify=profile)
                idle = self._check(job)

                def check_turn() -> None:
                    # Пока ждали блокировку реестра, мог завершиться уже другой диалог.
                    if starts != 1 or stopped or self._check(job) is not idle:
                        raise SpeakerError("stale")

                complete = await self.registry.delete_by_voice(revision, job.device_id, profile, check_turn)
                outcome = "deleted" if complete else "delete_pending"
            except SpeakerError as err:
                if err.code in {"stale", "busy"}:
                    return
                outcome = err.code if err.code in {"delete_unknown", "delete_cancelled"} else "delete_failed"
            if starts <= 1:
                await self._play(job, job.replies[outcome])
        except SpeakerError:
            # Не озвучиваем результат поверх нового диалога или на другом подключении.
            pass
        finally:
            if unsubscribe is not None:
                unsubscribe()
            self._release(job)

    @property
    def active(self) -> bool:
        return bool(self._jobs)

    def naming(self, station: str) -> dict | None:
        job = self._jobs.get(station)
        if not job or not job.naming or not self._live() or not self._same_connection(job):
            return None
        return {
            "session": job.session, "active": True, "done": 0, "ready": False,
            "note": "naming", "prompt": None, "attempt": 1,
        }

    async def begin(
        self, station: str, name: str | None = None, *, replace_id: str | None = None,
        replace_revision: int | None = None,
    ) -> None:
        name = _optional_name(name)
        replacement = None
        if replace_id is not None or replace_revision is not None:
            if name is None or replace_id is None or not _integer(replace_revision, 1):
                raise SpeakerError("invalid")
            replacement = (replace_id, replace_revision)
        if (target := stations(self.hass).get(station)) is None:
            raise SpeakerError("unavailable")
        job = self._reserve(station, target, Context(), language_code(self.hass.config.language))
        started = asyncio.get_running_loop().create_future()
        job.task = self.entry.async_create_background_task(
            self.hass, self._run(job, name, replacement, started), "pulsar_panel_enrollment"
        )
        try:
            error = await asyncio.shield(started)
        except asyncio.CancelledError:
            self._stop(job)
            raise
        if error is not None:
            raise SpeakerError(error)

    async def cancel(self, station: str, session: str) -> None:
        job = self._jobs.get(station)
        temporary = job is None
        if job is None:
            target = stations(self.hass).get(station)
            if target is None:
                raise SpeakerError("unavailable")
            job = self._reserve(station, target, Context(), language_code(self.hass.config.language))
        elif job.session != session:
            raise SpeakerError("stale")
        elif not job.begin_sent:
            self._stop(job)
            if job.task is not None:
                await asyncio.wait({job.task})
            return

        def check_connection() -> None:
            # Диалог может завершиться, пока станция отвечает на RPC.
            if not self._live() or not self._same_connection(job):
                raise SpeakerError("unavailable")

        try:
            check_connection()
            try:
                await request(job.runtime, "cancel", session=session)
            except SpeakerError as err:
                if err.code not in {"not_found", "stale", "unavailable"}:
                    raise
            # Граница сохранения закрывается раньше окончания сигнала. Не
            # прерываем диалог, пока станция не подтвердила итог этой сессии.
            try:
                async with asyncio.timeout(_CANCEL_TIMEOUT):
                    while True:
                        check_connection()
                        status = await request(job.runtime, "status", offset=0)
                        check_connection()
                        enrollment = _enrollment(status.get("enrollment"))
                        if enrollment is None or enrollment["session"] != session:
                            raise SpeakerError("stale")
                        if not enrollment["active"]:
                            break
                        await asyncio.sleep(_POLL)
            except TimeoutError:
                raise SpeakerError("unavailable") from None

            match enrollment["note"]:
                case "saved" if enrollment["done"] == _SAMPLE_COUNT:
                    raise SpeakerError("already_saved")
                case "expired":
                    raise SpeakerError("timeout")
                case "storage":
                    raise SpeakerError("storage")
                case "cancelled":
                    if self._jobs.get(station) is job and job.session == session and job.task is not None:
                        job.needs_cancel = False
                        job.uncertain_result = False
                        self._stop(job)
                        await asyncio.wait({job.task})
                        if not job.task.cancelled():
                            job.task.result()
                    current = self._jobs.get(station)
                    if current is None or current is job:
                        self.errors.pop(station, None)
                case _:
                    raise SpeakerError("stale")
        finally:
            if temporary:
                self._release(job)

    def close(self) -> None:
        self._closed = True
        for job in self._jobs.values():
            # ConfigEntry также отменяет задачи при выгрузке. Не отменяем одну дважды.
            self.hass.loop.call_soon(self._stop, job)

    @staticmethod
    def _stop(job: _Job) -> None:
        if job.task and not job.task.cancelling():
            job.task.cancel()

    async def _wait_idle(self, job: _Job) -> None:
        from aioesphomeapi.api_pb2 import VoiceAssistantAnnounceFinished, VoiceAssistantRequest

        future = asyncio.get_running_loop().create_future()
        replies = []
        interrupted = False

        @callback
        def finished(message: VoiceAssistantAnnounceFinished | VoiceAssistantRequest) -> None:
            nonlocal interrupted
            if isinstance(message, VoiceAssistantRequest):
                # При остановке до начала TTS HA тоже публикует idle с прежним контекстом.
                interrupted = True
                if not future.done():
                    future.set_result(None)
            else:
                replies.append(message.success)

        @callback
        def track(event) -> None:
            nonlocal verified
            if future.done():
                return
            state = event.data["new_state"]
            if state is not None and state.state == "idle":
                future.set_result((event.data["old_state"], state))
            elif (
                state is None or state.state not in {"processing", "responding"}
                or not matches_turn(self.hass, state, job.device_id, job.context)
            ):
                future.set_result(None)
            else:
                verified = state

        remove_finished = job.connection.add_message_callback(
            finished, (VoiceAssistantAnnounceFinished, VoiceAssistantRequest),
        )
        unsubscribe = async_track_state_change_event(self.hass, job.satellite_id, track)
        try:
            verified = self._check(job)
            if not matches_turn(self.hass, verified, job.device_id, job.context):
                raise SpeakerError("stale")
            if verified.state == "idle":
                return
            try:
                async with asyncio.timeout(_IDLE_TIMEOUT):
                    transition = await future
            except TimeoutError:
                raise SpeakerError("stale") from None
            if interrupted or transition is None:
                raise SpeakerError("stale")
            previous, idle = transition
            if self._check(job) is not idle or previous is not verified:
                raise SpeakerError("stale")
            # Через 5 с HA сбрасывает контекст сущности. Для длинного ответа
            # связываем исходный responding с idle по подтверждению этой станции.
            if previous.state == "responding":
                if replies != [True]:
                    raise SpeakerError("stale")
            elif idle.context.id != job.context.id:
                raise SpeakerError("stale")
        finally:
            unsubscribe()
            remove_finished()

    async def _play(self, job: _Job, text: str) -> None:
        from aioesphomeapi import APIConnectionError
        from aioesphomeapi.api_pb2 import VoiceAssistantAnnounceFinished

        self._idle(job)
        if job.device_id in self._questions:
            raise SpeakerError("busy")
        replies = []

        @callback
        def finished(message: VoiceAssistantAnnounceFinished) -> None:
            replies.append(message.success)

        unsubscribe = job.connection.add_message_callback(finished, (VoiceAssistantAnnounceFinished,))
        try:
            await async_action(
                self.hass, "assist_satellite", "announce",
                {"entity_id": job.satellite_id, "preannounce": False, "message": text},
                Context(parent_id=job.context.id, user_id=job.context.user_id),
                timeout=_QUESTION_TIMEOUT,
            )
        except (TimeoutError, APIConnectionError, HomeAssistantError):
            self._check(job)
            raise SpeakerError("tts") from None
        finally:
            unsubscribe()
        if replies != [True]:
            raise SpeakerError("tts")
        self._idle(job)

    async def _question(
        self, job: _Job, text: str, answers=None, *, attempt: int | None = None, verify: dict | None = None,
    ) -> str:
        self._idle(job)
        # При выгрузке или отмене job перехват отпускает микрофон только
        # после отмены уже отправленного вопроса на станции.
        stop = asyncio.get_running_loop().create_future()
        task = self.hass.async_create_background_task(
            self._intercept_answer(job, text, answers, stop, attempt=attempt, verify=verify),
            "pulsar_answer_intercept",
            eager_start=False,
        )
        self._questions[job.device_id] = task

        @callback
        def finished(done: asyncio.Task) -> None:
            del self._questions[job.device_id]
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        try:
            # Отмена родителя не должна прерывать закрытие вопроса. У shield
            # при одновременной ошибке RPC может остаться непрочитанный Future.
            await asyncio.wait({task})
        except asyncio.CancelledError:
            stop.set_result(None)
            raise
        reply = task.result()
        self._idle(job)
        return reply

    async def _intercept_answer(
        self, job: _Job, text: str, answers, stop: asyncio.Future, *, attempt: int | None = None,
        verify: dict | None = None,
    ) -> str:
        from aioesphomeapi import APIConnectionError
        from aioesphomeapi.api_pb2 import (
            ExecuteServiceResponse, VoiceAssistantAnnounceFinished, VoiceAssistantRequest,
        )

        self._idle(job)
        component = self.hass.data.get(assist_satellite.DATA_COMPONENT)
        entity = component.get_entity(job.satellite_id) if component else None
        if entity is None:
            raise SpeakerError("unavailable")
        if job.context.user_id:
            user = await self.hass.auth.async_get_user(job.context.user_id)
            if user is None or not user.is_active or not user.permissions.check_entity(job.satellite_id, POLICY_CONTROL):
                raise SpeakerError("unavailable")

        loop = asyncio.get_running_loop()
        play_until = loop.time() + _QUESTION_TIMEOUT
        wire_until = None
        token = token_hex(16)
        context = Context(parent_id=job.context.id, user_id=job.context.user_id)
        ack = loop.create_future()
        ask = None
        owned_reply = None
        interrupted = False
        playback_failed = False
        spoken_stop = None
        answer_started = False
        verified = False
        cancelled_message = f"pulsar:speaker-question-cancelled:{token}"
        opening = False
        unsubscribe_state = unsubscribe_messages = None

        @callback
        def claim_reply() -> None:
            nonlocal owned_reply
            state = self.hass.states.get(job.satellite_id)
            if owned_reply is None and state is not None and state.context.id == context.id:
                owned_reply = entity._ask_question_future

        @callback
        def track(event) -> None:
            state = event.data["new_state"]
            if state is not None and state.state == "responding" and state.context.id == context.id:
                # HA публикует responding перед созданием _ask_question_future.
                loop.call_soon(claim_reply)

        @callback
        def on_message(message) -> None:
            nonlocal answer_started, interrupted, playback_failed, spoken_stop
            if interrupted:
                return
            if isinstance(message, VoiceAssistantRequest) and message.start:
                # Только первый запуск после сигнала принадлежит вопросу.
                if ack.done() and not answer_started:
                    answer_started = True
                    return
                claim_reply()
            elif ask is not None and ask.done() and attempt is None and verify is None:
                return
            if isinstance(message, ExecuteServiceResponse):
                if message.call_id != 0 or message.error_message != cancelled_message:
                    return
                claim_reply()
            elif isinstance(message, VoiceAssistantAnnounceFinished):
                if ack.done():
                    return
                claim_reply()
                if message.success:
                    if owned_reply is not None:
                        ack.set_result(loop.time() + _ANSWER_TIMEOUT)
                    return
                if owned_reply is None:
                    # До передачи объявления отмену подтверждает сообщение с токеном.
                    return
                playback_failed = True
            elif not message.start and not ack.done():
                return
            elif not message.start and owned_reply is not None and owned_reply.done() and not owned_reply.cancelled():
                # Станция может вернуть stop по STT_END. Сохраняем только
                # уже полученную стоп-фразу, чтобы не принять позднее согласие.
                text = owned_reply.result()
                if text and _STOP_ANSWER.fullmatch(_answer_words(text)):
                    spoken_stop = text
            interrupted = True
            if ask is not None:
                ask.cancel()
            if owned_reply is not None and entity._ask_question_future is owned_reply:
                # aioesphomeapi запускает новый pipeline синхронно из того же
                # чтения сокета. Одной отмены задачи с очисткой future в finally
                # недостаточно: новый запуск тогда остановится на стадии STT.
                entity._ask_question_future = None

        try:
            unsubscribe_state = async_track_state_change_event(self.hass, job.satellite_id, track)
            unsubscribe_messages = job.connection.add_message_callback(
                on_message, (ExecuteServiceResponse, VoiceAssistantAnnounceFinished, VoiceAssistantRequest),
            )
            async with asyncio.timeout_at(play_until):
                opening = True
                if verify is not None:
                    await self._rpc(job, "verify_open", token=token)
                elif attempt is None:
                    await self._rpc(job, "question_open", token=token)
                else:
                    await self._rpc(job, "sample_open", token=token, session=job.session, attempt=attempt)
                wire_until = loop.time() + _QUESTION_WIRE_TIMEOUT
                if stop.done():
                    raise asyncio.CancelledError
                if interrupted:
                    raise SpeakerError("stale")
                media = await entity._resolve_announcement_media_id(text, None)
                if stop.done():
                    raise asyncio.CancelledError
                if interrupted:
                    raise SpeakerError("stale")
                self._idle(job)
            data = {
                "entity_id": job.satellite_id, "preannounce": False,
                "question": f"pulsar:speaker-question:{token}",
                "question_media_id": media.media_id,
            }
            if answers is not None:
                data["answers"] = answers
            ask = self.hass.async_create_background_task(
                self.hass.services.async_call(
                    "assist_satellite", "ask_question", data,
                    context=context, blocking=True, return_response=True,
                ),
                "pulsar_ask_question", eager_start=False,
            )
            done, _ = await asyncio.wait(
                {ask, ack, stop}, timeout=play_until - loop.time(),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop in done:
                raise asyncio.CancelledError
            if interrupted and spoken_stop is None:
                raise SpeakerError("tts" if playback_failed and attempt is not None else "stale")
            if not ack.done():
                if ask in done:
                    ask.result()
                raise SpeakerError("tts")
            # Новый дедлайн начинается только после окончания подсказки и сигнала.
            done, _ = await asyncio.wait(
                {ask, stop}, timeout=ack.result() - loop.time(),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop in done:
                raise asyncio.CancelledError
            if interrupted and spoken_stop is None:
                raise SpeakerError("stale")
            if not done:
                raise SpeakerError("timeout")
            try:
                sentence = spoken_stop if spoken_stop is not None else (ask.result()["sentence"] or "")
            except HomeAssistantError as err:
                if not answer_started or err.translation_key != "no_answer":
                    raise
                if verify is not None:
                    raise SpeakerError("delete_cancelled") from None
                if attempt is None:
                    raise
                # Станция отличает отсутствие текста от ошибки прогона.
                sentence = ""
            if verify is not None:
                if _answer_words(sentence) not in (job.replies["yes"], job.replies["delete_yes"]):
                    raise SpeakerError("delete_cancelled")
                if not answer_started or interrupted:
                    raise SpeakerError("stale")
                proof = await self._rpc(job, "verify_result", token=token)
                if not (
                    proof.get("token") == token and _integer(proof.get("seq"), verify["seq"] + 1)
                    and _integer(proof.get("revision"), 1)
                    and all(proof.get(key) == verify[key] for key in ("profile_id", "name", "revision"))
                ):
                    raise SpeakerError("delete_unknown")
                verified = True
            elif attempt is not None:
                words = _answer_words(sentence)
                if _STOP_ANSWER.fullmatch(words):
                    raise SpeakerError("cancelled")
                self._check(job)
                if not answer_started:
                    raise SpeakerError("stale")
                if words and job.done == _SAMPLE_COUNT - 1:
                    job.uncertain_result = True
                await request(
                    job.runtime, "sample_result", token=token, session=job.session, attempt=attempt, accept=bool(words),
                )
                opening = False  # Станция уже получила решение, токен больше не закрываем.
                self._check(job)
        except TimeoutError:
            raise SpeakerError("tts") from None
        except (APIConnectionError, HomeAssistantError) as err:
            code = "stale" if getattr(err, "translation_key", None) == "no_answer" else "tts"
            raise SpeakerError(code) from None
        finally:
            try:
                if opening and self._same_connection(job, available=False):
                    # До отмены токена позднее окончание озвучивания ещё может
                    # запустить микрофон. Не снимаем перехват до ответа станции.
                    try:
                        await request(job.runtime, "question_cancel", token=token)
                    except SpeakerError:
                        if verified:
                            raise
                        # При потерянном подтверждении сохраняем STT-перехват
                        # до конца срока действия токена, не используя поздний ответ.
                        if (
                            ask is not None and not ask.done() and wire_until is not None
                            and self._same_connection(job, available=False)
                        ):
                            await asyncio.wait({ask}, timeout=wire_until + _ANSWER_TIMEOUT - loop.time())
            finally:
                if unsubscribe_state is not None:
                    unsubscribe_state()
                if unsubscribe_messages is not None:
                    unsubscribe_messages()
                if ask is not None:
                    if not ask.done():
                        ask.cancel()
                    await asyncio.wait({ask})
                    if not ask.cancelled():
                        ask.exception()
        if stop.done():
            raise asyncio.CancelledError
        if interrupted and spoken_stop is None:
            raise SpeakerError("stale")
        return sentence

    async def _ask_name(self, job: _Job) -> str | None:
        replies = job.replies
        answer = await self._question(job, replies["ask_name"])
        if _STOP_ANSWER.fullmatch(_answer_words(answer)):
            return None
        name = _spoken_name(answer, replies["name_prefix"])
        # Начатая до диалога запись настроек дома могла ещё не завершиться.
        sharing = await self.registry.sharing_for_enrollment()
        answers = [{"id": key, "sentences": [replies[key]]} for key in ("yes", "no")]
        for key in ("confirm_name", "confirm_retry"):
            question = replies[key].format(name=name)
            if sharing:
                question += " " + replies["confirm_sharing"]
            text = _answer_words(await self._question(
                job, question + " " + replies["confirm_yes"], answers=answers,
            ))
            if _STOP_ANSWER.fullmatch(text) or (not sharing and self.registry.share_default):
                return None
            # «Да-да» подтверждает запись; смешанный ответ («да, нет»)
            # не даёт согласия, даже если Assist вернул идентификатор ответа.
            words = set(text.split())
            if words == {replies["yes"]}:
                return name
            if words == {replies["no"]}:
                return None
        return None

    async def _begin(self, job: _Job, name: str, replacement: tuple[str, int] | None) -> None:
        self._idle(job)
        # Станция может принять begin, даже если HA не получил ответ.
        job.begin_sent = True
        job.needs_cancel = True
        fields = {"session": job.session, "name": name}
        if replacement is not None:
            fields["replace_id"], fields["replace_revision"] = replacement
        if (await self._rpc(job, "begin", **fields)).get("session") != job.session:
            raise SpeakerError("stale")

    async def _enrollment(self, job: _Job) -> dict:
        status = await self._rpc(job, "status", offset=0)
        enrollment = _enrollment(status.get("enrollment"))
        if enrollment is None or enrollment["session"] != job.session:
            raise SpeakerError("stale")
        if not enrollment["active"]:
            job.needs_cancel = False
            if enrollment["note"] != "saved":
                job.uncertain_result = False
            if enrollment["note"] in {"cancelled", "storage"}:
                raise SpeakerError(enrollment["note"])
        return enrollment

    async def _next_attempt(self, job: _Job, previous: int) -> dict:
        async with asyncio.timeout(_ATTEMPT_TIMEOUT):
            while True:
                enrollment = await self._enrollment(job)
                if not enrollment["active"] or (enrollment["ready"] and enrollment["attempt"] > previous):
                    return enrollment
                await asyncio.sleep(_POLL)

    async def _drive(self, job: _Job) -> str:
        attempt = 0
        previous_short = False
        while True:
            enrollment = await self._next_attempt(job, attempt)
            if not enrollment["active"]:
                note = enrollment["note"]
                if note == "saved" and enrollment["done"] == _SAMPLE_COUNT:
                    job.uncertain_result = False
                    return "saved"
                return {"expired": "timeout", "limit": "limit"}.get(note, "failed")
            short = enrollment["note"] == "too_short"
            if short and previous_short:
                raise SpeakerError("too_short")
            previous_short = short
            attempt = enrollment["attempt"]
            job.done = enrollment["done"]
            job.uncertain_result = False
            prompt = enrollment["prompt"]
            if not prompt or not prompt.strip() or attempt > 12 or job.done == _SAMPLE_COUNT:
                raise SpeakerError("invalid")
            try:
                await self._question(job, prompt, attempt=attempt)
            except SpeakerError as err:
                if err.code in {"tts", "stale"}:
                    # Локальный «Стоп» может прервать подсказку или STT.
                    # Подтверждённая отмена важнее вторичной ошибки вопроса.
                    await self._enrollment(job)
                raise

    async def _cleanup(self, job: _Job) -> None:
        if job.needs_cancel:
            job.needs_cancel = False
            if self._same_connection(job, available=False):
                with suppress(SpeakerError):
                    await request(job.runtime, "cancel", session=job.session)

    async def _refresh_uncertain(self, job: _Job) -> None:
        if job.uncertain_result and self._live():
            station = stations(self.hass).get(job.device_id)
            if station is not None and station["available"]:
                await self.registry.refresh()

    async def _finish_intercept(self, job: _Job, question: asyncio.Task) -> None:
        # Удерживать WS до истечения токена нельзя, но поздний ответ должен
        # оставаться в STT-вопросе, пока станция не снимет его перехват.
        await asyncio.wait({question})
        await self._cleanup(job)
        await self._refresh_uncertain(job)

    async def _run(self, job: _Job, name: str | None = None, replacement: tuple[str, int] | None = None,
                   started: asyncio.Future | None = None, *, voice: bool = False) -> None:
        saved = False
        ask_name = name is None
        error = "stale"
        try:
            if voice:
                await self._wait_idle(job)
            else:
                self._idle(job)
            if name is None:
                if not self.registry.available:
                    raise SpeakerError("unavailable")
                job.naming = True
                # Не удерживаем блокировку реестра и WS до ответа человека.
                if started is not None:
                    started.set_result(None)
                try:
                    name = await self._ask_name(job)
                finally:
                    job.naming = False
                if name is None:
                    await self._play(job, job.replies["cancelled"])
                    return
            if not self.registry.available:
                raise SpeakerError("unavailable")
            await self._begin(job, name, replacement)
            if started is not None and not started.done():
                started.set_result(None)
            outcome = await self._drive(job)
            saved = outcome == "saved"
            await self._play(job, job.replies[outcome])
        except (SpeakerError, TimeoutError) as err:
            error = err.code if isinstance(err, SpeakerError) else "timeout"
            if not saved and self._live() and error not in {"stale", "cancelled"}:
                self.errors[job.device_id] = error
            await self._cleanup(job)
            if not saved and (
                error in {"too_short", "unsupported", "storage"}
                or (ask_name and error not in {"stale", "unavailable", "busy", "cancelled"})
            ):
                with suppress(SpeakerError):
                    await self._play(job, job.replies.get(error, job.replies["failed"]))
        finally:
            question = self._questions.get(job.device_id)
            try:
                if question is None or question.done():
                    await self._cleanup(job)
            finally:
                self._release(job)
                if started is not None and not started.done():
                    started.set_result(error)
                if question is not None and not question.done():
                    self.hass.async_create_background_task(
                        self._finish_intercept(job, question), "pulsar_finish_intercept",
                    )
                elif job.uncertain_result:
                    self.hass.async_create_background_task(
                        self._refresh_uncertain(job), "pulsar_refresh_uncertain_enrollment",
                    )
        if saved and self._live():
            await self.registry.refresh()
