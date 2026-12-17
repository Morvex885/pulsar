"""Установка и удаление Pulsar Alisa без изменения настроек Assist."""

import asyncio
import logging
import wave
from dataclasses import dataclass
from io import BytesIO

from homeassistant.config_entries import SOURCE_USER, ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.requirements import async_get_integration_with_requirements

from .language import base_language, message
from .voice_supervisor import (
    VoiceError,
    async_client,
    async_ensure_app,
    async_installed_app,
    async_uninstall_app,
)

_LOGGER = logging.getLogger(__name__)
VOICE = "ru_RU-alisa-medium"
PORT = 10200
READY_TIMEOUT = 120
_WYOMING_ENTRY = "voice_wyoming_entry_id"
_PENDING_REMOVE = "voice_pending_remove"
_UNVERIFIED = "voice_unverified"


@dataclass(slots=True)
class _Operation:
    action: str
    target: str | None
    stage: str = "repository"
    error: str | None = None
    task: asyncio.Task | None = None

    def progress(self, stage: str) -> None:
        self.stage = stage


def _russian(tag: str) -> bool:
    return base_language(tag) == "ru"


def _assignments(hass, entity_ids):
    if not entity_ids or "assist_pipeline" not in hass.config.components:
        return [], []
    from homeassistant.components.assist_pipeline.pipeline import async_get_pipelines

    engine_users = []
    voice_users = []
    for pipeline in async_get_pipelines(hass):
        if pipeline.tts_engine not in entity_ids:
            continue
        engine_users.append(pipeline.name)
        # Без явного голоса Wyoming использует голос по умолчанию образа Pulsar Alisa.
        # Чужая сохранённая модель не включает метку, но движок удалять всё равно нельзя.
        if pipeline.tts_voice in (None, VOICE):
            voice_users.append(pipeline.name)
    return engine_users, voice_users


def _pending_connection(hass, entry, pending):
    owned_id = entry.data.get(_WYOMING_ENTRY)
    if not pending or pending["entry_id"] != owned_id:
        return None
    connection = hass.config_entries.async_get_entry(owned_id)
    if (
        connection
        and connection.domain == "wyoming"
        and _matches_endpoint(connection, pending["host"], pending["port"])
    ):
        return connection
    return None


def _installation(hass, entry, app):
    # Не удаляем подключение, заменённое между показом диалога и подтверждением.
    if app:
        connection = _connection(hass, app.hostname)
        target = f"{app.slug}:{connection.entry_id if connection else ''}"
    else:
        pending = entry.data.get(_PENDING_REMOVE)
        connection = _pending_connection(hass, entry, pending)
        target = pending["target"] if connection else None
    entities = []
    if connection:
        entities = [
            item.entity_id
            for item in er.async_entries_for_config_entry(
                er.async_get(hass), connection.entry_id
            )
            if item.domain == "tts" and item.platform == "wyoming"
        ]
    entity_id = next(
        (
            entity for entity in entities
            if (state := hass.states.get(entity)) and state.state != STATE_UNAVAILABLE
        ),
        None,
    )
    ready = (
        app is not None
        and connection is not None
        and app.state == "started"
        and connection.state is ConfigEntryState.LOADED
        and entity_id is not None
    )
    engine_users, voice_users = _assignments(hass, entities)
    return connection, {
        "target": target,
        "ready": ready,
        "engine_users": engine_users,
        "in_use": voice_users,
        "entity_id": entity_id or next(iter(entities), None),
        "version": app.version if app else None,
        "model": VOICE,
    }


async def async_voice_status(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    runtime = entry.runtime_data
    op = runtime.get("voice")
    if op and op.task:
        return {"stage": op.stage}
    try:
        app = await async_installed_app(await async_client(hass))
        # Пока ждали Supervisor, HA мог выгрузить запись, а другая вкладка — сменить голос.
        if (
            entry.state is not ConfigEntryState.LOADED
            or entry.disabled_by
            or getattr(entry, "runtime_data", None) is not runtime
        ):
            raise VoiceError("connection")
        current = runtime.get("voice")
        if current and current.task:
            return {"stage": current.stage}
        if current is not op:
            raise VoiceError("connection")
        connection, status = _installation(hass, entry, app)
    except VoiceError as err:
        return {"stage": "unavailable", "error": str(err)}
    error = op.error if op else None
    if error == "in_use" and not status["engine_users"]:
        error = None
    if status["ready"]:
        try:
            _, language = _voice_engine(hass, status["entity_id"])
            unverified = entry.data.get(_UNVERIFIED)
            if unverified and unverified == _test_identity(app, connection):
                raise VoiceError("testing")
            status["language"] = language
        except VoiceError as err:
            status["ready"] = False
            error = error or str(err)
    return {**status, "stage": "idle", "error": error}


async def async_start_voice(
    hass: HomeAssistant, entry: ConfigEntry, action: str, target: str | None
) -> dict:
    op = entry.runtime_data.get("voice")
    if op and op.task:
        if op.action != action or op.target != target:
            raise VoiceError("conflict")
        return {"stage": op.stage}
    if "hassio" not in hass.config.components:
        raise VoiceError("no_supervisor")

    # До первого await резервируем операцию за записью, а не за WebSocket.
    op = entry.runtime_data["voice"] = _Operation(action, target)
    if action == "remove":
        op.progress("removing")
    op.task = entry.async_create_background_task(
        hass, _run(hass, entry, op), "pulsar voice", eager_start=False
    )
    return {"stage": op.stage}


async def _describe(hass, host):
    integration = await async_get_integration_with_requirements(hass, "wyoming")
    await integration.async_get_component()
    from homeassistant.components.wyoming.data import load_wyoming_info

    async with asyncio.timeout(READY_TIMEOUT):
        while not (
            info := await load_wyoming_info(
                host, PORT, retries=0, retry_wait=0, timeout=3
            )
        ):
            await asyncio.sleep(2)
    program = next((p for p in info.tts if p.installed), None)
    if not program or not any(
        v.installed and v.name == VOICE and any(map(_russian, v.languages))
        for v in program.voices
    ):
        raise VoiceError("missing_voice")


def _matches_endpoint(entry, host, port):
    configured_host = entry.data.get("host")
    return (
        entry.data.get("port") == port
        and isinstance(configured_host, str)
        and bool(host)
        and configured_host.casefold() == host.casefold()
    )


def _connections(hass, host):
    return [
        entry
        for entry in hass.config_entries.async_entries("wyoming", include_ignore=False)
        if _matches_endpoint(entry, host, PORT)
    ]


def _connection(hass, host):
    matches = _connections(hass, host)
    if len(matches) > 1:
        raise VoiceError("conflict")
    return matches[0] if matches else None


async def _connect(hass, entry, host):
    await _describe(hass, host)
    entries = hass.config_entries
    connection = _connection(hass, host)
    created = False
    if not connection:
        result = await entries.flow.async_init(
            "wyoming",
            context={"source": SOURCE_USER},
            data={"host": host, "port": PORT},
        )
        if result["type"] not in (FlowResultType.CREATE_ENTRY, FlowResultType.ABORT):
            entries.flow.async_abort(result["flow_id"])
            raise VoiceError("connecting")
        if result["type"] is FlowResultType.CREATE_ENTRY:
            connection = result["result"]
            matches = _connections(hass, host)
            if not any(match is connection for match in matches):
                raise VoiceError("conflict")
            if len(matches) > 1:
                # Параллельное ручное подключение могло пройти ту же проверку.
                await entries.async_remove(connection.entry_id)
                connection = _connection(hass, host)
            else:
                created = True
                entries.async_update_entry(
                    entry, data={**entry.data, _WYOMING_ENTRY: connection.entry_id}
                )
        else:
            connection = _connection(hass, host)
    if (
        not connection
        or connection.disabled_by
        or connection.state is not ConfigEntryState.LOADED
    ):
        raise VoiceError("connecting")

    registry = er.async_get(hass)
    async with asyncio.timeout(30):
        while True:
            for item in er.async_entries_for_config_entry(
                registry, connection.entry_id
            ):
                if item.domain != "tts" or item.platform != "wyoming" or item.disabled:
                    continue
                state = hass.states.get(item.entity_id)
                if state and state.state != STATE_UNAVAILABLE:
                    # Assist показывает имя сущности. Смена заголовка записи перезапускает Wyoming.
                    if created:
                        registry.async_update_entity(item.entity_id, name="Pulsar Alisa")
                    return connection, item.entity_id
            await asyncio.sleep(0.5)


def _voice_engine(hass, entity_id):
    from homeassistant.components import tts

    engine = tts.get_engine_instance(hass, entity_id)
    if not engine:
        raise VoiceError("connecting")
    tag = next(
        (
            lang
            for lang in engine.supported_languages
            if _russian(lang)
            and any(
                v.voice_id == VOICE
                for v in engine.async_get_supported_voices(lang) or ()
            )
        ),
        None,
    )
    if not tag:
        raise VoiceError("missing_voice")
    return engine, tag


async def _test_voice(hass, entity_id):
    engine, tag = _voice_engine(hass, entity_id)
    async with asyncio.timeout(60):
        fmt, data = await engine.async_get_tts_audio(
            "Проверка голоса Алисы.", tag, {"voice": VOICE}
        )
    if fmt != "wav" or not data:
        raise VoiceError("testing")
    with wave.open(BytesIO(data)) as wav:
        if (
            wav.getframerate() != 22050
            or wav.getnchannels() != 1
            or wav.getsampwidth() != 2
            or not any(wav.readframes(wav.getnframes()))
        ):
            raise VoiceError("testing")


def _test_identity(app, connection):
    return {
        "slug": app.slug,
        "version": app.version,
        "host": app.hostname.casefold(),
        "port": PORT,
        "entry_id": connection.entry_id,
    }


def _save(hass, entry, key, value):
    if entry.data.get(key) == value:
        return
    data = dict(entry.data)
    if value is None:
        del data[key]
    else:
        data[key] = value
    hass.config_entries.async_update_entry(entry, data=data)


async def _remove(hass, entry, client, target):
    def checked_connection(app):
        connection, status = _installation(hass, entry, app)
        if not target or status["target"] != target:
            raise VoiceError("conflict")
        if status["engine_users"]:
            raise VoiceError("in_use")
        return connection

    def confirm(app):
        # Проверяем Assist после последнего запроса Supervisor, не уступая цикл перед удалением.
        connection = checked_connection(app)
        pending = None
        # Совпадения адреса недостаточно: Wyoming мог быть настроен вручную.
        if connection and connection.entry_id == entry.data.get(_WYOMING_ENTRY):
            pending = {
                "target": target,
                "entry_id": connection.entry_id,
                "host": app.hostname,
                "port": PORT,
            }
        _save(hass, entry, _PENDING_REMOVE, pending)

    app = await async_installed_app(client)
    checked_connection(app)
    if app:
        await async_uninstall_app(client, app.slug, confirm)

    entries = hass.config_entries
    pending = entry.data.get(_PENDING_REMOVE)
    if (connection := _pending_connection(hass, entry, pending)) is not None:
        # Пока шёл запрос удаления, администратор мог назначить или заменить запись.
        checked_connection(None)
        await entries.async_remove(connection.entry_id)
    data = dict(entry.data)
    if pending and data.get(_WYOMING_ENTRY) == pending["entry_id"]:
        del data[_WYOMING_ENTRY]
    data.pop(_PENDING_REMOVE, None)
    data.pop(_UNVERIFIED, None)
    entries.async_update_entry(entry, data=data)


async def _run(hass, entry, op):
    try:
        client = await async_client(hass)
        if op.action == "remove":
            await _remove(hass, entry, client, op.target)
        else:
            app = await async_ensure_app(hass, client, op.progress)
            op.progress("connecting")
            connection, entity_id = await _connect(hass, entry, app.hostname)
            op.progress("testing")
            # Не считаем синтез успешным, если проверка сорвалась или была отменена при reload.
            _save(hass, entry, _UNVERIFIED, _test_identity(app, connection))
            await _test_voice(hass, entity_id)
            _save(hass, entry, _UNVERIFIED, None)
            _save(hass, entry, _PENDING_REMOVE, None)
    except VoiceError as err:
        op.error = str(err)
    except Exception:
        _LOGGER.exception("%s", message(hass, "voice_stage_failed", stage=op.stage))
        op.error = op.stage
    finally:
        op.task = None
