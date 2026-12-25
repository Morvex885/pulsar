"""Приватные запросы через существующее соединение ESPHome."""

from base64 import b64decode
import json
import logging
import re

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_RESTORED
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .settings import _is_pulsar, _runtime, _satellite_available

_SERVICE_KEY = 0x50535001
_MAX_PAYLOAD = 32 * 1024
_PROFILE_ID = re.compile(r"[a-f0-9]{32}")
# ESPHome без шифрования: преамбула 0, длина varint, тип 42, поле fixed32 1.
_PRIVATE_FRAME = re.compile(
    r"00(?:[89a-f][0-9a-f]){0,4}[0-7][0-9a-f]2a0d" + _SERVICE_KEY.to_bytes(4, "little").hex()
)
_OPERATIONS = frozenset({
    "status", "begin", "cancel", "rename", "forget", "export", "import", "drop",
    "current", "question_open", "question_cancel", "sample_open", "sample_result",
    "verify_open", "verify_result",
})
_ERRORS = frozenset({
    "unsupported", "busy", "invalid", "conflict", "not_found", "unavailable",
    "encryption_required", "storage", "stale", "cancelled",
})


class SpeakerError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _integer(value, minimum=0) -> bool:
    return type(value) is int and minimum <= value <= 2**64 - 1


def _enrollment(value) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not (
        isinstance(session := value.get("session"), str) and _PROFILE_ID.fullmatch(session)
        and _integer(value.get("attempt"), 1)
        and _integer(value.get("done")) and value["done"] <= 5
        and type(value.get("active")) is bool
        and isinstance(value.get("note"), str) and len(value["note"]) <= 255
        and "prompt" in value and (value["prompt"] is None or (
            isinstance(value["prompt"], str) and len(value["prompt"]) <= 255
        ))
        and type(value.get("ready")) is bool
    ):
        raise SpeakerError("invalid")
    return {key: value[key] for key in (
        "session", "attempt", "done", "note", "active", "prompt", "ready",
    )}


def _encrypted(entry, client) -> bool:
    key = client.noise_psk
    if not isinstance(key, str) or entry.data.get("noise_psk") != key:
        return False
    try:
        # Нулевой PSK используется для подключения до установки ключа.
        decoded = b64decode(key, validate=True)
    except ValueError:
        return False
    return len(decoded) == 32 and any(decoded)


def _station(hass: HomeAssistant, items: list[er.RegistryEntry]) -> dict | None:
    if len(items) != 1:
        return None
    item = items[0]
    if item.platform != "esphome":
        return None
    device = dr.async_get(hass).async_get(item.device_id)
    if device is None:
        return None
    runtime = _runtime(hass, item)
    if runtime is None or runtime.device_info is None:
        # ESPHome сохраняет project_name как manufacturer/model. Это только метка
        # недоступной станции, никогда не основание отправить ей запрос.
        if (device.manufacturer, device.model) != ("pulsar", "satellite"):
            return None
        runtime = None
    elif not _is_pulsar(runtime) or runtime.main_device_entry_id != device.id:
        return None
    state = hass.states.get(item.entity_id)
    available = bool(
        runtime is not None and not item.disabled and not device.disabled
        and _satellite_available(state, runtime) and not state.attributes.get(ATTR_RESTORED)
        and runtime.client.is_connected
    )
    return {
        "name": device.name_by_user or device.name or item.entity_id,
        "satellite_id": item.entity_id,
        "available": available,
        "runtime": runtime,
        "encrypted": runtime is not None and _encrypted(
            hass.config_entries.async_get_entry(item.config_entry_id), runtime.client
        ),
    }


def _satellite(item: er.RegistryEntry) -> bool:
    return item.domain == "assist_satellite"


def stations(hass: HomeAssistant) -> dict[str, dict]:
    """Инвентарь Pulsar с однозначными спутниками в реестре HA."""
    grouped: dict[str, list[er.RegistryEntry]] = {}
    for item in er.async_get(hass).entities.values():
        if item.device_id and _satellite(item):
            grouped.setdefault(item.device_id, []).append(item)
    return {
        device_id: station for device_id, items in grouped.items()
        if (station := _station(hass, items)) is not None
    }


def _private_packet(record: logging.LogRecord) -> bool:
    # Ответ может прийти после timeout. Определяем приватные данные по форме
    # ответа, чтобы не скрывать ответы на обычные ESPHome-сервисы.
    if not isinstance(record.args, tuple) or len(record.args) < 3:
        return True
    kind, packet = record.args[1], record.args[-1]
    if kind == "ExecuteServiceRequest":
        key = packet.get("key") if isinstance(packet, dict) else packet.key
        return key != _SERVICE_KEY
    if kind != "ExecuteServiceResponse":
        return True
    try:
        if isinstance(packet, dict):
            # На Windows MessageToDict представляет bytes как base64.
            data = b64decode(packet.get("responseData", ""), validate=True)
        else:
            data = packet.response_data
        if not data:
            return True
        payload = json.loads(data)
    except (ValueError, RecursionError):
        return True
    return not isinstance(payload, dict) or not (
        "embedding" in payload
        or ("profiles" in payload and "generation" in payload)
        or ("profile_id" in payload and "seq" in payload and "name" in payload)
    )


def _private_frame(record: logging.LogRecord) -> bool:
    return not (
        record.msg == "%s: Sending frame: [%s]" and _PRIVATE_FRAME.match(record.args[1])
    )


def _reject_constant(value: str) -> None:
    raise ValueError("invalid JSON constant")


async def request(runtime, op: str, **fields) -> dict:
    """Один адресный RPC без HA services, state или второй voice-подписки."""
    # ESPHome — необязательная интеграция, её зависимости могут отсутствовать.
    from aioesphomeapi import APIConnectionError
    from aioesphomeapi.model import UserService, UserServiceArg, UserServiceArgType

    if op not in _OPERATIONS:
        raise SpeakerError("unsupported")
    if runtime is None:
        raise SpeakerError("unavailable")
    hass = runtime.store.hass
    client = runtime.client
    device_id = runtime.main_device_entry_id

    def loaded_entry():
        entry = hass.config_entries.async_get_entry(runtime.entry_id)
        if (
            entry is not None and entry.domain == "esphome"
            and entry.state is ConfigEntryState.LOADED
            and getattr(entry, "runtime_data", None) is runtime and runtime.client is client
            and device_id and runtime.main_device_entry_id == device_id
            and runtime.available and client.is_connected and _is_pulsar(runtime)
        ):
            return entry
        return None

    if (entry := loaded_entry()) is None:
        raise SpeakerError("unavailable")
    if not _encrypted(entry, client):
        raise SpeakerError("encryption_required")
    psk = client.noise_psk

    try:
        payload = json.dumps({"op": op, **fields}, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        raise SpeakerError("invalid") from None
    if len(payload) > _MAX_PAYLOAD:  # json.dumps по умолчанию экранирует не-ASCII.
        raise SpeakerError("invalid")

    logging.getLogger("aioesphomeapi.connection").addFilter(_private_packet)
    logging.getLogger("aioesphomeapi._frame_helper.base").addFilter(_private_frame)
    service = UserService(
        key=_SERVICE_KEY, name="pulsar_speaker_v1",
        args=[UserServiceArg(name="payload", type=UserServiceArgType.STRING)],
    )
    disconnected = False

    def closed(_event):
        nonlocal disconnected
        disconnected = True

    unsubscribe = client.add_connection_closed_callback(closed)
    try:
        response = await client.execute_service(
            service, {"payload": payload}, return_response=True,
            timeout=0.5 if op == "current" else 3,
        )
    except (APIConnectionError, TimeoutError):
        raise SpeakerError("unavailable") from None
    finally:
        unsubscribe()

    if (
        disconnected or loaded_entry() is not entry
        or entry.data.get("noise_psk") != psk or client.noise_psk != psk
    ):
        raise SpeakerError("stale")
    if response is None:
        raise SpeakerError("unavailable")
    if not response.success:
        # У current явный отказ станции означает отсутствие движка, в отличие от тайм-аута RPC.
        if op == "current" and response.error_message == "unavailable":
            raise SpeakerError("unsupported")
        raise SpeakerError(response.error_message if response.error_message in _ERRORS else "invalid")
    try:
        if len(response.response_data) <= _MAX_PAYLOAD:
            result = json.loads(response.response_data.decode("utf-8"), parse_constant=_reject_constant)
            if isinstance(result, dict):
                return result
    except (ValueError, RecursionError):
        pass
    raise SpeakerError("invalid")


def matches_turn(hass: HomeAssistant, state, device_id: str, context: Context) -> bool:
    if state.context.id == context.id:
        return True
    # HA сбрасывает контекст сущности через 5 с, иногда ещё до INTENT_START.
    # В истории отладки есть и завершённые ходы; годится только живой запуск
    # самого спутника, а не произвольный pipeline с таким же device_id.
    from homeassistant.components import assist_satellite
    from homeassistant.components.assist_pipeline.pipeline import KEY_ASSIST_PIPELINE

    component = hass.data.get(assist_satellite.DATA_COMPONENT)
    entity = component.get_entity(state.entity_id) if component else None
    if entity is None or getattr(entity, "_context", False) is not None:
        return False
    data = hass.data.get(KEY_ASSIST_PIPELINE)
    runs = getattr(getattr(data, "pipeline_runs", None), "_pipeline_runs", {})
    found = False
    for group in runs.values():
        for run in group.values():
            if run.satellite_id != state.entity_id:
                continue
            if (
                found or run.device_id != device_id or run.context.id != context.id
                or getattr(run.event_callback, "__self__", None) is not entity
            ):
                return False
            found = True
    return found


def active_station(
    hass: HomeAssistant, satellite_id: str | None, device_id: str | None, context: Context,
) -> dict | None:
    registry = er.async_get(hass)
    if satellite_id is not None:
        item = registry.async_get(satellite_id)
        if item is None or not _satellite(item) or not item.device_id or (
            device_id is not None and device_id != item.device_id
        ):
            return None
        device_id = item.device_id
    if not device_id:
        return None
    items = [
        item for item in er.async_entries_for_device(registry, device_id, include_disabled_entities=True)
        if _satellite(item)
    ]
    if (station := _station(hass, items)) is None or not station["available"]:
        return None
    state = hass.states.get(station["satellite_id"])
    if state.state in ("processing", "responding") and matches_turn(hass, state, device_id, context):
        return station
    return None


async def current_profile(
    hass: HomeAssistant, satellite_id: str | None, device_id: str | None, context: Context | None,
    *, require_active: bool = False,
) -> dict | None:
    """Для лайка отсутствие профиля разрешает запись, а устаревшая реплика — нет."""
    if context is None or (station := active_station(hass, satellite_id, device_id, context)) is None:
        if require_active:
            raise SpeakerError("stale")
        return None
    runtime = station["runtime"]
    # Не уступать event loop между проверкой контекста и отправкой кадра.
    try:
        answer = await request(runtime, "current", context=context.id)
    except SpeakerError as err:
        if not require_active:
            return None
        if err.code not in {"encryption_required", "unsupported"}:
            raise
        answer = None
    current = active_station(hass, station["satellite_id"], device_id, context)
    if current is None or current["runtime"] is not runtime:
        if require_active:
            raise SpeakerError("stale")
        return None
    if answer is None:
        return None
    profile_id, name, seq = answer.get("profile_id"), answer.get("name"), answer.get("seq")
    if (
        answer.get("context") == context.id and _integer(seq, 1)
        and _integer(answer.get("revision"), 1)
        and isinstance(profile_id, str) and _PROFILE_ID.fullmatch(profile_id)
        and isinstance(name, str) and 0 < len(name.strip()) <= 32
    ):
        return {key: answer[key] for key in ("context", "seq", "profile_id", "name", "revision")}
    if require_active and not (
        answer.get("context") == context.id and _integer(seq, 1)
        and all(key in answer and answer[key] is None for key in ("profile_id", "name", "revision"))
    ):
        raise SpeakerError("invalid")
    return None
