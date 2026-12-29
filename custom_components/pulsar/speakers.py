"""Закрытый реестр голосовых профилей и синхронизация между станциями."""

from asyncio import CancelledError, Lock, create_task, gather, get_running_loop, shield, timeout_at
from collections.abc import Callable
from dataclasses import dataclass
from math import hypot, isfinite
from pathlib import Path
import re

from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntry
from homeassistant.const import ATTR_RESTORED, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.storage import Store

from .speaker_api import SpeakerError, _enrollment, _integer, request, stations
from .speaker_dialog import Dialog, _optional_name, _valid_name
from .speaker_tokens import SpeakerTokens
from .wake_words import WakeWords

_ID = re.compile(r"[0-9a-f]{32}")
_SPACE = re.compile(r"[0-9a-f]{64}")
_SHARING = ("inherit", "always", "never")
_PAGE = 32
# Запас для чтения и очистки старых галерей сверх лимита записи в 1024 профиля.
_MAX_PAGES = 64
_SNAPSHOT_TIMEOUT = 6
_REMOVAL_RETRY_SECONDS = 60
_TRANSIENT = {"busy", "unavailable", "storage", "timeout", "stale"}
_MUSIC_FIELDS = frozenset({
    "server", "username", "wave", "wave_server", "favorites", "favorites_server",
    "default", "default_server",
})


class SpeakerStore(Store[dict]):
    """Не заменяем нечитаемый файл и требуем подтверждения записи на диск."""

    def __init__(self, hass: HomeAssistant, key: str) -> None:
        super().__init__(hass, 1, key, private=True, atomic_writes=True,
                         serialize_in_event_loop=False)
        self._committed_envelope = {}
        self.uncertain = False

    async def _async_load_data(self) -> dict | None:
        # Штатный Store переносит повреждённый JSON и считает хранилище пустым.
        try:
            envelope = await self._io.async_load()
            if envelope == {} and not await self.hass.async_add_executor_job(Path(self.path).exists):
                return None
            if (
                type(envelope["version"]) is int
                and envelope["version"] == 1
                and envelope["minor_version"] == self.minor_version
                and envelope["key"] == self.key
                and isinstance(envelope["data"], dict)
            ):
                self._committed_envelope = envelope
                return envelope["data"]
        except (HomeAssistantError, OSError, ValueError, KeyError, TypeError):
            raise SpeakerError("storage") from None
        raise SpeakerError("storage")

    async def async_save(self, data: dict) -> None:
        if self.hass.is_stopping:
            raise SpeakerError("storage")
        await super().async_save(data)

    async def commit(self, data: dict, publish: Callable[[], None]) -> None:
        async def write() -> None:
            await self.async_save(data)
            publish()

        # Отмена обработчика не прерывает запись в executor: держим блокировку
        # вызывающего кода до записи и публикации одного и того же состояния.
        task = create_task(write(), eager_start=True)
        cancelled = None
        try:
            while not task.done():
                try:
                    await shield(task)
                except CancelledError as err:
                    cancelled = err
            task.result()
        finally:
            if cancelled is not None:
                raise cancelled

    async def _async_write_data(self, data: dict) -> None:
        # Иначе Store может скрыть ошибку записи.
        try:
            await super()._async_write_data(data)
        except (HomeAssistantError, OSError):
            # fsync каталога может упасть после rename. Если прежний файл
            # уже не читается, продолжать запись со старой ревизией нельзя.
            try:
                self.uncertain = await self._io.async_load() != self._committed_envelope
            except (HomeAssistantError, OSError, ValueError):
                self.uncertain = True
            raise SpeakerError("storage") from None
        self._committed_envelope = data


def _hex(value, pattern: re.Pattern) -> bool:
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def _embedding(value) -> bool:
    if not isinstance(value, list) or len(value) != 512:
        return False
    if any(type(x) not in (int, float) or not -1.001 <= x <= 1.001 for x in value):
        return False
    norm = hypot(*value)
    return isfinite(norm) and abs(norm - 1) <= 0.002


def _profile_metadata(row) -> bool:
    return (
        isinstance(row, dict)
        and _valid_name(row.get("name"))
        and _integer(row.get("revision"), 1)
    )


@dataclass(slots=True)
class _Remote:
    runtime: object
    connection: object
    space: str
    profiles: dict[str, dict]
    enrollment: dict | None


def _connection(runtime):
    return runtime.client._connection


def _same_connection(station: dict | None, remote: _Remote | None) -> bool:
    return bool(
        station and station["available"] and station["encrypted"] and remote
        and station["runtime"] is remote.runtime
        and _connection(remote.runtime) is remote.connection
    )


async def _read_station(station: dict) -> _Remote:
    if not station["encrypted"]:
        raise SpeakerError("encryption_required")
    runtime = station["runtime"]
    connection = _connection(runtime)
    deadline = get_running_loop().time() + _SNAPSHOT_TIMEOUT
    offset = 0
    profiles = {}
    space = enrollment = generation = None
    for _ in range(_MAX_PAGES):
        try:
            async with timeout_at(deadline):
                status = await request(runtime, "status", offset=offset)
        except TimeoutError:
            raise SpeakerError("timeout") from None
        if _connection(runtime) is not connection:
            raise SpeakerError("stale")
        page = status.get("profiles")
        page_generation = status.get("generation")
        if not (
            _hex(status.get("space"), _SPACE)
            and type(status.get("encrypted")) is bool
            and isinstance(page, list) and len(page) <= _PAGE
            and _hex(page_generation, _ID)
            and "next_offset" in status and "enrollment" in status
        ):
            raise SpeakerError("invalid")
        if not status["encrypted"]:
            raise SpeakerError("encryption_required")
        if offset == 0:
            space = status["space"]
            enrollment = _enrollment(status["enrollment"])
            generation = page_generation
        elif (
            status["space"] != space
            or page_generation != generation
            or not page
        ):
            raise SpeakerError("stale")
        for row in page:
            if not (
                _profile_metadata(row)
                and row.keys() == {"id", "name", "revision", "origin"}
                and _hex(row["id"], _ID)
                and row["id"] not in profiles
                and type(row.get("origin")) is bool
            ):
                raise SpeakerError("invalid")
            profiles[row["id"]] = {k: row[k] for k in ("name", "revision", "origin")}
        next_offset = status["next_offset"]
        if next_offset is None:
            return _Remote(runtime, connection, space, profiles, enrollment)
        if not page or not _integer(next_offset, 1) or next_offset != offset + len(page):
            raise SpeakerError("invalid")
        offset = next_offset
    raise SpeakerError("invalid")


def _stored_rows(rows, *, removing=False) -> bool:
    fields = {"origin", "name", "revision", "space", "targets"}
    fields.update({"forget", "conflict"} if removing else {"sharing", "music", "embedding"})
    return isinstance(rows, dict) and all(
        _hex(id_, _ID)
        and _profile_metadata(row)
        and row.keys() <= fields
        and isinstance(row.get("origin"), str) and bool(row["origin"])
        and _hex(row.get("space"), _SPACE)
        and isinstance(row.get("targets"), list)
        and all(isinstance(target, str) and target and target != row["origin"]
                for target in row["targets"])
        and (
            type(row.get("forget")) is bool and type(row.get("conflict", False)) is bool
            if removing else (
                row.get("sharing") in _SHARING
                and isinstance(row.get("music"), dict)
                and row["music"].keys() <= _MUSIC_FIELDS
                and all(isinstance(value, str) and value for value in row["music"].values())
                and ("embedding" not in row or _embedding(row["embedding"]))
            )
        )
        for id_, row in rows.items()
    )


class Speakers:
    """Изменения последовательны; сверяем только полные актуальные ответы станций."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.profiles: dict[str, dict] = {}
        self._deleting: dict[str, dict] = {}
        self._voice_deleting: dict[str, dict] = {}
        self._token_removals: frozenset[str] = frozenset()
        self.revision = 0
        self.share_default = True
        self.llm_enabled = False
        self.changed: Callable[[], None] | None = None
        self.tokens = SpeakerTokens(hass)
        self.dialog = Dialog(self)
        self._store = SpeakerStore(hass, "pulsar.speakers")
        self._lock = Lock()
        self._remote: dict[str, _Remote] = {}
        self._station_errors: dict[str, str] = {}
        self._copy_errors: dict[tuple[str, str], str] = {}
        self._delete_conflicts: set[str] = set()
        self._listeners = []
        self._state_unsubscribe = None
        self._watched: set[str] = set()
        self._wake_words = WakeWords(hass, entry)
        self._job = None
        self._cancel_retry: Callable[[], None] | None = None
        self._dirty = False
        self._scan = 0
        self._closed = False
        self._storage_error = False
        self._pending_save = False

    async def load(self) -> None:
        try:
            if (data := await self._store.async_load()) is not None:
                profiles, deleting = data.get("profiles"), data.get("deleting")
                voice_deleting = data.get("voice_deleting", {})
                token_removals = data.get("token_removals")
                if not (
                    _integer(data.get("revision"))
                    and type(data.get("share_default")) is bool
                    and type(data.get("llm_enabled")) is bool
                    and _stored_rows(profiles)
                    and _stored_rows(deleting, removing=True)
                    and not profiles.keys() & deleting.keys()
                    and _stored_rows(voice_deleting)
                    and not voice_deleting.keys() & (profiles.keys() | deleting.keys())
                    and isinstance(token_removals, list)
                    and all(_hex(key, _ID) for key in token_removals)
                ):
                    raise SpeakerError("storage")
                self.revision = data["revision"]
                self.share_default = data["share_default"]
                self.llm_enabled = data["llm_enabled"]
                self.profiles = profiles
                self._deleting = deleting
                self._voice_deleting = voice_deleting
                self._token_removals = frozenset(token_removals)
            await self.tokens.load(self._token_removals.union(self._voice_deleting))
        except SpeakerError:
            self._storage_error = True
            self.profiles = {}
            self.share_default = self.llm_enabled = False
            return
        if self._closed:
            return
        self._listeners.extend((
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed),
            self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._registry_changed),
            async_dispatcher_connect(self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._config_changed),
        ))
        self._schedule()

    @callback
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._wake_words.watch({})
        self.tokens.close()
        if self._job is not None:
            self._job.cancel()
        if self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None
        if self._state_unsubscribe is not None:
            self._state_unsubscribe()
        for remove in self._listeners:
            remove()
        self.dialog.close()

    async def shutdown(self) -> None:
        self.close()
        # Следующее поколение не должно читать файлы, пока старое их пишет.
        async with self._lock:
            pass

    @callback
    def _registry_changed(self, event) -> None:
        entity_id = event.data.get("entity_id")
        if entity_id is None or entity_id.startswith("assist_satellite."):
            self._schedule()

    @callback
    def _config_changed(self, _change, entry) -> None:
        if entry.domain == "esphome":
            self._schedule()

    @callback
    def _on_state(self, event) -> None:
        old, new = event.data["old_state"], event.data["new_state"]

        def available(state) -> bool:
            return (
                state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
                and not state.attributes.get(ATTR_RESTORED)
            )

        if available(old) != available(new):
            self._schedule()

    @callback
    def _watch(self, devices: dict[str, dict]) -> None:
        self._wake_words.watch(devices)
        watched = {station["satellite_id"] for station in devices.values()}
        if watched != self._watched:
            if self._state_unsubscribe is not None:
                self._state_unsubscribe()
            self._watched = watched
            self._state_unsubscribe = (
                async_track_state_change_event(self.hass, watched, self._on_state)
                if watched else None
            )

    @callback
    def _schedule(self) -> None:
        if not self.available:
            return
        self._dirty = True
        if self._job is None:
            self._job = self.entry.async_create_background_task(
                self.hass, self._scheduled_refresh(), "Pulsar voice profile reconciliation",
                eager_start=False,
            )

    @callback
    def _retry_removal(self, _now) -> None:
        self._cancel_retry = None
        self._schedule()

    def _plan_removal_retry(self, *, interrupted=False) -> None:
        # Доступность может не измениться после сбоя RPC. Один таймер на весь дом;
        # повторяем сверку, а не команду с устаревшей ревизией.
        def failed(key, device):
            return (
                interrupted or self._station_errors.get(device) in _TRANSIENT
                or self._copy_errors.get((key, device)) in _TRANSIENT
            )

        def pending():
            if self._token_removals or self._pending_save:
                return True
            for rows in (self._deleting, self._voice_deleting, self.profiles):
                for key, row in rows.items():
                    if (rows is self._voice_deleting or row.get("forget")) and failed(key, row["origin"]):
                        return True
                    if rows is not self._deleting and self._shared(row):
                        continue
                    if any(failed(key, device) for device in row["targets"]):
                        return True
            return False

        if pending():
            if self._cancel_retry is None and self.available:
                self._cancel_retry = async_call_later(self.hass, _REMOVAL_RETRY_SECONDS, self._retry_removal)
        elif self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None

    async def _scheduled_refresh(self) -> None:
        try:
            while self._dirty and not self._closed:
                self._dirty = False
                try:
                    await self.refresh()
                except SpeakerError:
                    # Повтор незавершённого отзыва уже запланирован при сверке.
                    pass
        finally:
            self._job = None

    def _check(self, revision: int | None = None) -> None:
        if self._closed:
            raise SpeakerError("unavailable")
        if not self.available:
            raise SpeakerError("storage")
        if revision is not None and (type(revision) is not int or revision != self.revision):
            raise SpeakerError("conflict")

    @property
    def available(self) -> bool:
        return not (self._closed or self._storage_error or self._store.uncertain or self.tokens.uncertain)

    def supported(self, device_id: str) -> bool:
        return self.available and _same_connection(
            stations(self.hass).get(device_id), self._remote.get(device_id)
        )

    def allows(self, key: str, device: str | None, satellite: str | None) -> bool:
        """Отзыв действует и тогда, когда станция ещё не удалила копию."""
        if not self.available or not (row := self.profiles.get(key)):
            return False
        if not device and satellite and (item := er.async_get(self.hass).async_get(satellite)):
            device = item.device_id
        if not device:
            return False
        if device == row["origin"]:
            return True
        if not self._shared(row) or device not in row["targets"]:
            return False
        remote = self._remote.get(device)
        if not remote or remote.space != row["space"]:
            return False
        copy = remote.profiles.get(key)
        return bool(
            copy and not copy["origin"]
            and copy["revision"] == row["revision"] and copy["name"] == row["name"]
            and self.supported(device)
        )

    @staticmethod
    def _conflicting_copy(row: dict, copy: dict) -> bool:
        return (
            copy["origin"] or copy["revision"] > row["revision"]
            or (copy["revision"] == row["revision"] and copy["name"] != row["name"])
        )

    def voice_matches(self, device: str, profile: dict) -> bool:
        key = profile["profile_id"]
        if not self.allows(key, device, None) or not self.supported(device):
            return False
        row = self.profiles[key]
        remote = self._remote[device]
        local = remote.profiles.get(key)
        return bool(
            local and remote.space == row["space"] and local["origin"] == (device == row["origin"])
            and device not in self._station_errors and row["origin"] not in self._station_errors
            and all(local[k] == row[k] == profile.get(k) for k in ("name", "revision"))
            and not any(
                other != row["origin"] and (copy := station.profiles.get(key))
                and self._conflicting_copy(row, copy)
                for other, station in self._remote.items()
            )
        )

    async def delete_by_voice(
        self, revision: int, device: str, profile: dict, check_turn: Callable[[], None],
    ) -> bool:
        async with self._lock:
            self._check(revision)
            check_turn()
            if not self.voice_matches(device, profile):
                raise SpeakerError("conflict")
            key = profile["profile_id"]
            row = self.profiles[key]
            if device != row["origin"]:
                # Копия могла отстать от оригинала после перезаписи на другой колонке.
                origin = self._station(row["origin"])
                remote = await _read_station(origin)
                current = remote.profiles.get(key)
                if not (
                    _same_connection(stations(self.hass).get(row["origin"]), remote)
                    and remote.space == row["space"] and current and current["origin"]
                    and current["name"] == row["name"] and current["revision"] == row["revision"]
                ):
                    raise SpeakerError("conflict")
                check_turn()
            try:
                # До ответа станции профиль не действует. При отказе
                # оригинала нужно вернуть настройки и не потерять токен.
                await self._save(
                    {id_: value for id_, value in self.profiles.items() if id_ != key},
                    voice_deleting={**self._voice_deleting, key: row},
                )
                try:
                    check_turn()
                except SpeakerError:
                    await self._restore_voice_profile(key, row)
                    raise
                try:
                    await self._call(row["origin"], "forget", id=key, revision=row["revision"])
                except SpeakerError as err:
                    # stale также означает смену соединения после отправки:
                    # в этом случае ответ ничего не доказывает.
                    if err.code in {"busy", "conflict", "storage", "encryption_required"}:
                        await self._restore_voice_profile(key, row)
                    if err.code in {"stale", "not_found"}:
                        raise SpeakerError("conflict") from None
                    raise
                await self._save(
                    deleting={**self._deleting, key: self._tombstone(row, forget=False)},
                    voice_deleting=self._without_voice_delete(key),
                    token_removals=self._token_removals | {key}, confirmed_delete=True,
                )
                await self._refresh_locked()
            except (SpeakerError, CancelledError):
                self._schedule()
                raise
            if key in self._delete_conflicts:
                raise SpeakerError("conflict")
            return key not in self._deleting

    def _without_voice_delete(self, key: str) -> dict[str, dict]:
        pending = dict(self._voice_deleting)
        del pending[key]
        return pending

    async def _restore_voice_profile(self, key: str, row: dict) -> None:
        await self._save(
            {**self.profiles, key: row}, voice_deleting=self._without_voice_delete(key),
        )

    def _shared(self, profile: dict) -> bool:
        return profile["sharing"] == "always" or (
            profile["sharing"] == "inherit" and self.share_default
        )

    async def _save(self, profiles=None, deleting=None, *, voice_deleting=None, share_default=None,
                    llm_enabled=None, token_removals=None, bump=False, confirmed_delete=False) -> None:
        self._check()
        profiles = self.profiles if profiles is None else profiles
        deleting = self._deleting if deleting is None else deleting
        voice_deleting = self._voice_deleting if voice_deleting is None else voice_deleting
        share_default = self.share_default if share_default is None else share_default
        llm_enabled = self.llm_enabled if llm_enabled is None else llm_enabled
        token_removals = self._token_removals if token_removals is None else token_removals
        visible_change = bump or (
            profiles != self.profiles or deleting != self._deleting
            or voice_deleting != self._voice_deleting
            or share_default != self.share_default or llm_enabled != self.llm_enabled
            or bool(token_removals - self._token_removals)
        )
        if not visible_change and token_removals == self._token_removals and not self._pending_save:
            return
        revision = self.revision + visible_change
        music_changed = {id_: row["music"] for id_, row in profiles.items() if row["music"]} != {
            id_: row["music"] for id_, row in self.profiles.items() if row["music"]
        }

        def publish() -> None:
            self.tokens.revoke(token_removals.union(voice_deleting))
            self._token_removals = token_removals
            self.profiles, self._deleting = profiles, deleting
            self._voice_deleting = voice_deleting
            self.share_default, self.llm_enabled = share_default, llm_enabled
            self.revision = revision
            if not self._closed and music_changed and self.changed is not None:
                self.changed()

        # Удаление оригинала уже необратимо. Даже если HA не может писать на
        # диск, копии не должны давать доступ к музыке или раздаваться дальше.
        if confirmed_delete:
            self._pending_save = True
            publish()

        def committed() -> None:
            self._pending_save = False
            if not confirmed_delete:
                publish()

        try:
            await self._store.commit({
                "revision": revision, "profiles": profiles, "deleting": deleting,
                "voice_deleting": voice_deleting,
                "share_default": share_default, "llm_enabled": llm_enabled,
                "token_removals": sorted(token_removals),
            }, committed)
        finally:
            if self._store.uncertain:
                self.tokens.close()
        self._check()

    async def _cleanup_tokens(self) -> None:
        # Намерение уже записано вместе с изменением профиля. При сбое удаление
        # повторится при следующей сверке, а до неё токены не действуют.
        if self._token_removals:
            self._check()
            await self.tokens.remove_many(self._token_removals)
            await self._save(token_removals=frozenset())

    async def refresh(self) -> None:
        self._check()
        scan = self._scan
        async with self._lock:
            self._check()
            if scan == self._scan:
                await self._refresh_locked()

    async def _refresh_locked(self) -> None:
        self._check()
        try:
            await self._reconcile()
        except (SpeakerError, CancelledError):
            self._plan_removal_retry(interrupted=True)
            raise
        self._plan_removal_retry()
        self._scan += 1

    async def _reconcile(self) -> None:
        if self._pending_save:
            await self._save()
        await self._cleanup_tokens()
        devices = stations(self.hass)
        self._watch(devices)
        online = {id_: row for id_, row in devices.items() if row["available"]}

        async def read(row):
            try:
                return await _read_station(row)
            except SpeakerError as err:
                return err.code

        results = await gather(*(read(row) for row in online.values()))
        self._check()
        current = stations(self.hass)
        self._remote = {}
        self._station_errors = {}
        self._copy_errors = {}
        self._delete_conflicts = set()
        for id_, result in zip(online, results, strict=True):
            if not (
                (station := current.get(id_)) and station["available"]
                and station["runtime"] is online[id_]["runtime"]
            ):
                continue
            if isinstance(result, _Remote):
                if _same_connection(station, result):
                    self._remote[id_] = result
            else:
                self._station_errors[id_] = result
        await self._discover()
        await self._export()
        await self._replicate()

    async def _discover(self) -> None:
        """До отправки изменений на станции сверяем реестр с оригиналами."""
        profiles = dict(self.profiles)
        deleting = dict(self._deleting)
        voice_deleting = dict(self._voice_deleting)
        confirmed_delete = False
        revoke = set()
        originals = {}
        copies = {}
        for id_, remote in self._remote.items():
            for key, row in remote.profiles.items():
                (originals if row["origin"] else copies).setdefault(key, []).append(id_)
        for key, row in self._voice_deleting.items():
            targets = self._observed_targets(key, row, copies)
            if targets != row["targets"]:
                row = voice_deleting[key] = {**row, "targets": targets}
            remote = self._remote.get(row["origin"])
            if remote is None or remote.space != row["space"]:
                continue
            current = remote.profiles.get(key)
            if current is None:
                deleting[key] = self._tombstone(row, forget=False)
                revoke.add(key)
                confirmed_delete = True
            elif current["origin"] and (
                current["revision"] > row["revision"]
                or (current["revision"] == row["revision"] and current["name"] == row["name"])
            ):
                # Полный снимок исходной станции показывает, что профиль уцелел.
                # Более свежую ревизию примет обычная сверка ниже.
                profiles[key] = row
            else:
                continue
            del voice_deleting[key]
        for key, owners in originals.items():
            if key in deleting or key in voice_deleting:
                continue
            if not (profile := profiles.get(key)):
                if len(owners) != 1:
                    self._station_errors.update(dict.fromkeys(owners, "conflict"))
                    continue
                origin = owners[0]
                remote = self._remote[origin]
                row = remote.profiles[key]
                profiles[key] = {
                    "origin": origin, "name": row["name"], "revision": row["revision"],
                    "space": remote.space, "sharing": "inherit",
                    "music": {}, "targets": [],
                }
                continue
            origin = profile["origin"]
            for other in owners:
                if other != origin:
                    self._copy_errors[key, other] = "conflict"
            if origin not in owners:
                continue
            remote = self._remote[origin]
            row = remote.profiles[key]
            if remote.space != profile["space"] or row["revision"] < profile["revision"]:
                self._station_errors[origin] = "conflict"
                continue
            if row["revision"] == profile["revision"]:
                if row["name"] != profile["name"]:
                    self._station_errors[origin] = "conflict"
                continue
            profile = {**profile, "name": row["name"], "revision": row["revision"]}
            profile.pop("embedding", None)
            profiles[key] = profile
        for key, profile in profiles.items():
            targets = self._observed_targets(key, profile, copies)
            if targets != profile["targets"]:
                profiles[key] = {**profile, "targets": targets}
        for key, profile in tuple(profiles.items()):
            remote = self._remote.get(profile["origin"])
            if (
                remote and remote.space == profile["space"] and key not in remote.profiles
                and key not in originals
            ):
                if self.tokens.linked(key):
                    revoke.add(key)
                deleting[key] = self._tombstone(profiles.pop(key), forget=False)
                confirmed_delete = True
        for key, row in deleting.items():
            # Второй оригинал нельзя удалить как копию или заново принять
            # за новый профиль при следующей сверке.
            targets = self._observed_targets(key, row, copies)
            if key in originals:
                targets = sorted(set(targets).union(originals[key]) - {row["origin"]})
            if targets != row["targets"]:
                deleting[key] = {**row, "targets": targets}
        await self._save(
            profiles, deleting, voice_deleting=voice_deleting,
            token_removals=self._token_removals | revoke,
            confirmed_delete=confirmed_delete,
        )
        await self._cleanup_tokens()

    def _observed_targets(self, key: str, row: dict, copies: dict) -> list[str]:
        targets = set(row["targets"])
        for device in copies.get(key, ()):
            if device != row["origin"] and self._remote[device].space == row["space"]:
                targets.add(device)
        return sorted(targets)

    @staticmethod
    def _tombstone(profile: dict, *, forget: bool) -> dict:
        return {**{k: profile[k] for k in (
            "origin", "name", "revision", "space", "targets"
        )}, "forget": forget}

    async def _call(self, device: str, op: str, **values) -> dict:
        self._check()
        station = stations(self.hass).get(device)
        remote = self._remote.get(device)
        if station and station["available"] and not station["encrypted"]:
            raise SpeakerError("encryption_required")
        if not _same_connection(station, remote):
            raise SpeakerError("unavailable")
        result = await request(remote.runtime, op, **values)
        self._check()
        if _connection(remote.runtime) is not remote.connection:
            raise SpeakerError("stale")
        return result

    async def _export(self) -> None:
        updated = dict(self.profiles)
        for key, row in self.profiles.items():
            origin = row["origin"]
            remote = self._remote.get(origin)
            if not self._shared(row):
                if "embedding" in row:
                    updated[key] = dict(row)
                    updated[key].pop("embedding")
                continue
            if "embedding" in row or remote is None or origin in self._station_errors:
                continue
            try:
                result = await self._call(origin, "export", id=key, revision=row["revision"])
                if not (
                    result.get("id") == key and result.get("space") == row["space"]
                    and result.get("revision") == row["revision"]
                    and result.get("name") == row["name"] and _embedding(result.get("embedding"))
                ):
                    raise SpeakerError("invalid")
            except SpeakerError as err:
                self._copy_errors[key, origin] = err.code
                continue
            updated[key] = {**row, "embedding": result["embedding"]}
        await self._save(updated)

    async def _replicate(self) -> None:
        # Сохраняем получателей до отправки: даже при потере ответа на импорт
        # отзыв согласия должен удалить копию с этой станции.
        profiles = dict(self.profiles)
        imports: dict[str, list[str]] = {}
        for key, row in profiles.items():
            if "embedding" not in row:
                continue
            if row["origin"] in self._station_errors:
                continue
            name = row["name"].lower()
            targets = []
            for device, remote in self._remote.items():
                if device == row["origin"] or remote.space != row["space"]:
                    continue
                copy = remote.profiles.get(key)
                if copy and (copy["origin"] or copy["revision"] >= row["revision"]):
                    if self._conflicting_copy(row, copy):
                        self._copy_errors[key, device] = "conflict"
                    continue
                if any(id_ != key and other["name"].lower() == name
                       for id_, other in remote.profiles.items()):
                    self._copy_errors[key, device] = "conflict"
                    continue
                targets.append(device)
            if targets:
                imports[key] = targets
                profiles[key] = {**row, "targets": sorted(set(row["targets"]).union(targets))}
        await self._save(profiles)

        deleting = dict(self._deleting)
        for key, row in self._deleting.items():
            forget = row["forget"]
            conflict = row.get("conflict", False)
            origin = row["origin"]
            remote = self._remote.get(origin)
            if remote is not None and remote.space == row["space"]:
                if (current := remote.profiles.get(key)) is None:
                    forget = conflict = False
                elif (conflict or not forget or not current["origin"]
                      or current["revision"] != row["revision"] or current["name"] != row["name"]):
                    # Возвращение оригинала из резервной копии не разрешает новый forget.
                    conflict = True
                elif await self._remove_copy(key, origin, remote, "forget"):
                    forget = False
                elif self._copy_errors.get((key, origin)) in ("conflict", "stale"):
                    conflict = True
            if conflict:
                self._delete_conflicts.add(key)
            targets = await self._drop_targets(key, row)
            if not forget and not targets and not conflict:
                deleting.pop(key)
            else:
                deleting[key] = {**row, "forget": forget, "conflict": conflict, "targets": targets}

        profiles = dict(self.profiles)
        voice_deleting = dict(self._voice_deleting)
        for rows in (profiles, voice_deleting):
            for key, row in rows.items():
                if not self._shared(row):
                    targets = await self._drop_targets(key, row)
                    if targets != row["targets"]:
                        rows[key] = {**row, "targets": targets}
        await self._save(profiles, deleting, voice_deleting=voice_deleting)

        for key, targets in imports.items():
            row = self.profiles[key]
            for device in targets:
                try:
                    await self._call(device, "import", id=key, **{k: row[k] for k in (
                        "name", "space", "revision", "embedding"
                    )})
                except SpeakerError as err:
                    self._copy_errors[key, device] = err.code
                else:
                    self._remote[device].profiles[key] = {
                        "name": row["name"], "revision": row["revision"], "origin": False,
                    }

    async def _drop_targets(self, key: str, row: dict) -> list[str]:
        pending = []
        for device in row["targets"]:
            remote = self._remote.get(device)
            if remote is None or remote.space != row["space"]:
                pending.append(device)
            elif key in remote.profiles:
                if self._conflicting_copy(row, remote.profiles[key]):
                    self._copy_errors[key, device] = "conflict"
                    pending.append(device)
                elif not await self._remove_copy(key, device, remote, "drop"):
                    pending.append(device)
        return pending

    async def _remove_copy(self, key: str, device: str, remote: _Remote, op: str) -> bool:
        try:
            await self._call(device, op, id=key, revision=remote.profiles[key]["revision"])
        except SpeakerError as err:
            if err.code != "not_found":
                self._copy_errors[key, device] = err.code
                return False
        remote.profiles.pop(key)
        return True

    async def status(self) -> dict:
        await self.refresh()
        return self._snapshot()

    def _station(self, id_: str) -> dict:
        row = stations(self.hass).get(id_)
        if row is None:
            raise SpeakerError("not_found")
        if not row["available"]:
            raise SpeakerError("unavailable")
        if not row["encrypted"]:
            raise SpeakerError("encryption_required")
        if not self.supported(id_):
            raise SpeakerError(self._station_errors.get(id_, "unsupported"))
        return row

    async def sharing_for_enrollment(self) -> bool:
        async with self._lock:
            self._check()
            return self.share_default

    def _check_enrollment(self) -> None:
        if self.dialog.active:
            raise SpeakerError("busy")
        devices = stations(self.hass)
        if any(
            remote.enrollment and remote.enrollment["active"] and _same_connection(devices.get(id_), remote)
            for id_, remote in self._remote.items()
        ):
            raise SpeakerError("busy")

    async def change(self, revision: int, action: str, values: dict) -> dict:
        async with self._lock:
            self._check(revision)
            if action in ("begin", "cancel"):
                station = values["station"]
                self._station(station)
                if action == "begin":
                    name = _optional_name(values.get("name"))
                    await self._save(bump=True)
                    await self.dialog.begin(station, name)
                else:
                    await self.dialog.cancel(station, values["session"])
                    await self._save(bump=True)
            elif action == "defaults":
                default = values["share_default"]
                if default and not self.share_default:
                    self._check_enrollment()

                def profiles_for_default(rows):
                    return {
                        id_: ({k: v for k, v in row.items() if k != "embedding"}
                              if row["sharing"] == "inherit" and not default else row)
                        for id_, row in rows.items()
                    }

                await self._save(
                    profiles_for_default(self.profiles),
                    voice_deleting=profiles_for_default(self._voice_deleting),
                    share_default=default, llm_enabled=values["llm_enabled"],
                )
            else:
                await self._alter(action, values)
            await self._refresh_locked()
            return self._snapshot()

    async def _alter(self, action: str, values: dict) -> None:
        key = values["id"]
        if action == "delete_conflict":
            if key not in self._delete_conflicts or (row := self._deleting.get(key)) is None:
                raise SpeakerError("conflict")
            self._station(row["origin"])
            remote = self._remote[row["origin"]]
            current = remote.profiles.get(key) if remote.space == row["space"] else None
            if (
                not current or not current["origin"]
                or current["revision"] != values["profile_revision"] or current["name"] != values["name"]
            ):
                raise SpeakerError("conflict")
            await self._save(deleting={
                **self._deleting,
                key: {**row, "name": current["name"], "revision": current["revision"],
                      "forget": True, "conflict": False},
            })
            return
        if (row := self.profiles.get(key)) is None:
            raise SpeakerError("not_found")
        if action in ("rename", "rerecord"):
            self._station(row["origin"])
            remote = self._remote[row["origin"]]
            current = remote.profiles.get(key)
            if not (
                remote.space == row["space"] and current and current["origin"]
                and current["revision"] == row["revision"]
            ):
                raise SpeakerError("conflict")
            if action == "rename":
                if not _valid_name(values["name"]):
                    raise SpeakerError("invalid")
                try:
                    await self._call(row["origin"], "rename", id=key, revision=row["revision"], name=values["name"])
                except SpeakerError as err:
                    if err.code in ("conflict", "stale", "not_found"):
                        await self._refresh_locked()
                    raise
            else:
                await self._save(bump=True)
                await self.dialog.begin(
                    row["origin"], row["name"], replace_id=key, replace_revision=row["revision"],
                )
        elif action == "delete":
            await self._save(
                {id_: value for id_, value in self.profiles.items() if id_ != key},
                {**self._deleting, key: self._tombstone(row, forget=True)},
                token_removals=self._with_token_revocation(key),
            )
        elif action == "sharing":
            sharing = values["sharing"]
            if sharing not in _SHARING:
                raise SpeakerError("invalid")
            updated = {**row, "sharing": sharing}
            if self._shared(updated):
                if not self._shared(row):
                    self._check_enrollment()
            else:
                updated.pop("embedding", None)
        elif action == "music":
            from .music_panel import validate_profile_music

            music = validate_profile_music(self.hass, values["music"])
            revoke = any(row["music"].get(field) != music.get(field) for field in ("server", "username"))
            await self._save(
                {**self.profiles, key: {**row, "music": music}},
                token_removals=self._with_token_revocation(key) if revoke else None,
            )
        else:
            raise SpeakerError("invalid")
        if action == "sharing":
            await self._save({**self.profiles, key: updated})

    def _with_token_revocation(self, id_: str) -> frozenset[str]:
        if self.tokens.linked(id_):
            return self._token_removals | {id_}
        return self._token_removals

    async def token(self, revision: int, id_: str, token: str | None) -> dict:
        self._check(revision)
        if (row := self.profiles.get(id_)) is None:
            raise SpeakerError("not_found")
        # Проверка сети не блокирует другие правки. Перед записью проверяем
        # исходную ревизию, жизненный цикл реестра и подключение MA ещё раз.
        binding = await self.tokens.prepare(row["music"], token) if token is not None else None

        async with self._lock:
            self._check(revision)
            if binding is None:
                await self._save(token_removals=self._with_token_revocation(id_), bump=True)
                await self._cleanup_tokens()
            else:
                await self._cleanup_tokens()
                music = row["music"]
                self.tokens.validate_binding(id_, music, binding)
                # При ошибке записи токена остаётся прежняя привязка, но старые
                # формы больше не могут записать свой токен по прежней ревизии.
                await self._save(bump=True)
                await self.tokens.replace(id_, music, binding)
            return self._snapshot()

    async def sentence(self, user_input, action: str, language: str) -> str:
        return await self.dialog.sentence(user_input, action, language)

    def _snapshot(self) -> dict:
        self._check()
        devices = stations(self.hass)
        remotes = {id_: remote for id_, remote in self._remote.items()
                   if _same_connection(devices.get(id_), remote)}
        stations_view = []
        for id_, row in devices.items():
            remote = remotes.get(id_)
            enrollment = remote.enrollment if remote else None
            if not enrollment or not enrollment["active"]:
                naming = self.dialog.naming(id_)
                if naming and (not enrollment or enrollment["session"] != naming["session"]):
                    enrollment = naming
            stations_view.append({
                "id": id_, "name": row["name"], "available": row["available"],
                "encrypted": row["encrypted"] and self._station_errors.get(id_) != "encryption_required",
                "space": remote.space if remote else None,
                "error": (self._station_errors.get(id_) or self.dialog.errors.get(id_)
                          or ("unavailable" if not row["available"] else None)),
                "enrollment": dict(enrollment) if enrollment else None,
            })
        profiles = []
        for deleting, rows in (
            (False, self.profiles), (True, self._deleting), (True, self._voice_deleting),
        ):
            for key, row in rows.items():
                copies = {}
                origin = row["origin"]
                origin_pending = deleting and (
                    row.get("forget") or key in self._voice_deleting or key in self._delete_conflicts
                )
                for device in dict.fromkeys((*devices, *row["targets"], origin)):
                    if device == origin:
                        if origin_pending:
                            copies[device] = self._copy_errors.get((key, device)) or (
                                "conflict" if key in self._delete_conflicts else "removing"
                            )
                        elif (error := self._copy_errors.get((key, origin))) is not None:
                            copies[device] = error
                        continue
                    shared = not deleting and self._shared(row)
                    if (error := self._copy_errors.get((key, device))) is not None:
                        copies[device] = "pending" if error == "stale" else error
                    elif device in row["targets"] and not shared:
                        copies[device] = "removing"
                    elif shared:
                        remote = remotes.get(device)
                        copy = remote.profiles.get(key) if remote and remote.space == row["space"] else None
                        if remote is None:
                            copies[device] = self._station_errors.get(device, "unavailable")
                        elif remote.space != row["space"]:
                            copies[device] = "incompatible"
                        elif copy and not copy["origin"] and copy["revision"] == row["revision"]:
                            copies[device] = "synced"
                        else:
                            copies[device] = "pending"
                item = {
                    "id": key, **{k: row[k] for k in ("origin", "name", "revision")},
                    "sharing": "never" if deleting else row["sharing"],
                    "music": {} if deleting else dict(row["music"]),
                    "linked": not deleting and self.tokens.linked(key), "copies": copies,
                }
                if deleting:
                    item.update(deleting=True, delete_conflict=key in self._delete_conflicts)
                    if item["delete_conflict"]:
                        remote = remotes.get(origin)
                        current = remote.profiles.get(key) if remote and remote.space == row["space"] else None
                        if current and current["origin"]:
                            item["delete_target"] = {k: current[k] for k in ("name", "revision")}
                profiles.append(item)
        profiles.sort(key=lambda row: (row["name"].casefold(), row["id"]))
        return {
            "revision": self.revision, "share_default": self.share_default,
            "llm_enabled": self.llm_enabled, "stations": stations_view, "profiles": profiles,
        }
