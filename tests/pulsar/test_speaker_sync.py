"""Consent and durable replication on the private station RPC boundary."""

from asyncio import CancelledError, Event
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock

from aioesphomeapi import TextSensorInfo, build_device_unique_id
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.pulsar import speakers
from custom_components.pulsar.speaker_api import SpeakerError

_STORE = "pulsar.speakers"
_EVA = "e" * 32
_DAN = "d" * 32
_SPACE = "a" * 64
_GENERATION = "1" * 32
_VECTOR = [1.0, *([0.0] * 511)]


def _voice(name, *, revision=1, origin=True):
    return {"name": name, "revision": revision, "origin": origin}


def _profile(snapshot, id_=_EVA):
    return next(row for row in snapshot["profiles"] if row["id"] == id_)


class _House:
    def __init__(self, hass, storage, monkeypatch):
        self.hass = hass
        self.storage = storage
        self.devices = {}
        self.galleries = {}
        self.calls = []
        self.reject = {}
        self.lose_import_reply = set()
        self.registries = []
        monkeypatch.setattr(speakers, "stations", lambda _hass: self.devices)
        monkeypatch.setattr(speakers, "request", self.request)

    def add(self, id_, profiles=None, *, space=_SPACE, available=True, encrypted=True):
        runtime = SimpleNamespace(id=id_, client=SimpleNamespace(_connection=object()))
        self.devices[id_] = {
            "name": id_, "satellite_id": f"assist_satellite.{id_}", "available": available,
            "runtime": runtime, "encrypted": encrypted,
        }
        self.galleries[id_] = (space, profiles if profiles is not None else {})

    async def open(self):
        entry = MockConfigEntry(domain="pulsar")
        entry.add_to_hass(self.hass)
        entry.runtime_data = {}
        registry = speakers.Speakers(self.hass, entry)
        entry.runtime_data["speakers"] = registry
        self.registries.append(registry)
        await registry.load()
        return registry

    async def request(self, runtime, op, **fields):
        device = runtime.id
        self.calls.append((device, op, fields.get("id")))
        if failure := self.reject.get((device, op)):
            raise SpeakerError(failure)
        space, rows = self.galleries[device]
        if op == "status":
            page = list(rows.items())[fields["offset"]:fields["offset"] + 32]
            next_offset = fields["offset"] + len(page)
            return {
                "space": space, "encrypted": self.devices[device]["encrypted"], "enrollment": None,
                "generation": _GENERATION,
                "profiles": [{"id": id_, **row} for id_, row in page],
                "next_offset": next_offset if next_offset < len(rows) else None,
            }
        id_ = fields["id"]
        current = rows.get(id_)
        if op == "import":
            assert self.devices[device]["encrypted"]
            saved = self.storage[_STORE]["data"]["profiles"][id_]
            assert saved["embedding"] == fields["embedding"] == _VECTOR
            assert device in saved["targets"]
            rows[id_] = _voice(fields["name"], revision=fields["revision"], origin=False)
            if device in self.lose_import_reply:
                self.lose_import_reply.remove(device)
                raise SpeakerError("unavailable")
            return {}
        if current is None:
            raise SpeakerError("not_found")
        if current["revision"] != fields["revision"]:
            raise SpeakerError("stale")
        if op == "export":
            assert self.devices[device]["encrypted"] and current["origin"]
            return {"id": id_, "name": current["name"], "space": space,
                    "revision": current["revision"], "embedding": _VECTOR}
        if op == "drop" or op == "forget":
            assert current["origin"] is (op == "forget")
            del rows[id_]
            return {}
        if op == "rename":
            assert current["origin"]
            current.update(name=fields["name"], revision=current["revision"] + 1)
            return {}
        raise AssertionError(op)


@pytest.fixture
async def house(hass, hass_storage, monkeypatch):
    home = _House(hass, hass_storage, monkeypatch)
    yield home
    for registry in home.registries:
        registry.close()
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_only_satellite_availability_triggers_reconciliation(house):
    house.add("source")
    hass = house.hass
    device = house.devices["source"]
    satellite = device["satellite_id"]
    runtime = device["runtime"]
    runtime.device_info = SimpleNamespace(mac_address="02:00:00:00:00:55")
    info = TextSensorInfo(object_id="speaker", key=1)
    runtime.info = {TextSensorInfo: {info.key: info}}
    entities = er.async_get(hass)
    sensor = entities.async_get_or_create(
        "sensor", "esphome", build_device_unique_id(runtime.device_info.mac_address, info),
        suggested_object_id="speaker",
    )
    hass.states.async_set(satellite, "idle")
    hass.states.async_set(sensor.entity_id, "unknown")
    registry = await house.open()
    await hass.async_block_till_done(wait_background_tasks=True)
    house.calls.clear()

    # Обычные реплики не запускают опрос даже при смене имени.
    house.galleries["source"][1][_EVA] = _voice("Eva")
    for state in ("listening", "processing", "responding", "idle"):
        hass.states.async_set(satellite, state)
    hass.states.async_set(sensor.entity_id, "Eva")
    entities.async_update_entity(sensor.entity_id, name="Last speaker")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not house.calls and _EVA not in registry.profiles

    device["available"] = False
    hass.states.async_set(satellite, STATE_UNAVAILABLE)
    await hass.async_block_till_done(wait_background_tasks=True)
    device["available"] = True
    runtime.client._connection = object()
    hass.states.async_set(satellite, "idle")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert registry.profiles[_EVA]["name"] == "Eva"


async def test_home_default_and_overrides_with_late_station(house):
    house.add("source", {_EVA: _voice("Eva"), _DAN: _voice("Dan")})
    house.add("nearby")
    house.add("different", space="b" * 64)
    house.add("plaintext", encrypted=False)
    house.add("old")
    house.reject["old", "status"] = "unsupported"
    registry = await house.open()
    initial = await registry.status()
    assert set(house.galleries["nearby"][1]) == {_EVA, _DAN}
    shared = await registry.change(initial["revision"], "sharing", {"id": _DAN, "sharing": "never"})
    assert _profile(shared)["copies"] == {
        "nearby": "synced", "different": "incompatible", "plaintext": "encryption_required", "old": "unsupported",
    }
    assert set(house.galleries["nearby"][1]) == {_EVA}
    assert all(not house.galleries[key][1] for key in ("different", "plaintext", "old"))
    assert "embedding" not in repr(shared) and "token" not in repr(shared)
    assert not any(device == "plaintext" and op != "status" for device, op, _ in house.calls)

    house.devices["source"]["available"] = False
    registry.close()
    house.add("late")
    registry = await house.open()
    snapshot = await registry.status()
    assert _profile(snapshot)["copies"]["late"] == "synced"
    assert house.calls.count(("source", "export", _EVA)) == 1
    assert house.calls.count(("nearby", "import", _EVA)) == 1
    snapshot = await registry.change(snapshot["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    await registry.change(snapshot["revision"], "defaults", {"share_default": False, "llm_enabled": True})
    assert _EVA in house.galleries["late"][1]
    assert _DAN not in house.galleries["late"][1]


async def test_disabled_household_sharing_survives_reload_and_new_profiles(house):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    initial = await registry.status()
    assert _EVA in house.galleries["copy"][1]
    await registry.change(initial["revision"], "defaults", {"share_default": False, "llm_enabled": False})
    registry.close()

    house.galleries["source"][1][_DAN] = _voice("Dan")
    house.add("late")
    registry = await house.open()
    snapshot = await registry.status()
    assert not snapshot["share_default"]
    assert not house.galleries["copy"][1] and not house.galleries["late"][1]
    assert set(registry.profiles) == {_EVA, _DAN}
    assert all("embedding" not in row for row in registry.profiles.values())

    await registry.change(snapshot["revision"], "defaults", {"share_default": True, "llm_enabled": False})
    assert set(house.galleries["copy"][1]) == set(house.galleries["late"][1]) == {_EVA, _DAN}


@pytest.mark.parametrize("offline", [False, True])
async def test_revoked_copy_cannot_identify_even_before_drop(house, offline):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    initial = await registry.status()
    shared = await registry.change(initial["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    assert registry.allows(_EVA, "copy", None)
    house.devices["copy"]["available"] = not offline
    house.reject["copy", "drop"] = "unavailable"
    await registry.change(shared["revision"], "sharing", {"id": _EVA, "sharing": "never"})
    house.devices["copy"]["available"] = True
    assert _EVA in house.galleries["copy"][1]
    assert not registry.allows(_EVA, "copy", None)
    assert registry.allows(_EVA, "source", None)


async def test_conflicting_name_and_offline_revocation(house):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    house.add("collision", {_DAN: _voice("eVA")})
    registry = await house.open()
    snapshot = await registry.status()
    shared = await registry.change(snapshot["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    assert _profile(shared)["copies"]["collision"] == "conflict"
    assert set(house.galleries["collision"][1]) == {_DAN}
    house.devices["copy"]["available"] = False
    revoked = await registry.change(shared["revision"], "sharing", {"id": _EVA, "sharing": "never"})
    assert _profile(revoked)["copies"]["copy"] == "removing"
    assert "embedding" not in house.storage[_STORE]["data"]["profiles"][_EVA]
    assert _EVA in house.galleries["copy"][1]
    house.devices["copy"]["available"] = True
    reconciled = await registry.status()
    assert _EVA not in house.galleries["copy"][1]
    assert _EVA in house.galleries["source"][1]
    assert "copy" not in _profile(reconciled)["copies"]


async def test_names_use_lowercase_not_casefold(house):
    house.add("source", {_EVA: _voice("Straße")})
    house.add("destination", {_DAN: _voice("STRASSE", origin=False)})
    registry = await house.open()

    snapshot = await registry.status()
    assert _profile(snapshot)["copies"]["destination"] == "synced"
    assert set(house.galleries["destination"][1]) == {_EVA, _DAN}


@pytest.mark.parametrize("failure", ["status", "drop"])
async def test_reconnected_copy_retries_revocation_without_panel(house, failure):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    await house.hass.async_block_till_done(wait_background_tasks=True)
    house.devices["copy"]["available"] = False
    await registry.change(registry.revision, "sharing", {"id": _EVA, "sharing": "never"})
    house.devices["copy"]["available"] = True
    house.reject["copy", failure] = "busy"
    async_dispatcher_send(house.hass, SIGNAL_CONFIG_ENTRY_CHANGED, "updated", SimpleNamespace(domain="esphome"))
    await house.hass.async_block_till_done(wait_background_tasks=True)
    assert _EVA in house.galleries["copy"][1]
    assert registry.profiles[_EVA]["targets"] == ["copy"]
    del house.reject["copy", failure]
    async_fire_time_changed(house.hass, dt_util.utcnow() + timedelta(seconds=5))
    await house.hass.async_block_till_done(wait_background_tasks=True)
    assert _EVA in house.galleries["copy"][1]
    async_fire_time_changed(house.hass, dt_util.utcnow() + timedelta(seconds=65))
    await house.hass.async_block_till_done(wait_background_tasks=True)
    assert not house.galleries["copy"][1]
    assert _EVA in house.galleries["source"][1]
    assert not registry.profiles[_EVA]["targets"]


async def test_import_without_reply_still_revokes_on_reconnect(house):
    house.add("source", {_EVA: _voice("Eva")})
    registry = await house.open()
    await house.hass.async_block_till_done(wait_background_tasks=True)
    house.add("copy")
    house.lose_import_reply.add("copy")
    shared = await registry.status()
    assert _profile(shared)["copies"]["copy"] == "unavailable"
    assert _EVA in house.galleries["copy"][1]

    house.devices["copy"]["available"] = False
    revoked = await registry.change(shared["revision"], "sharing", {"id": _EVA, "sharing": "never"})
    assert _profile(revoked)["copies"]["copy"] == "removing"
    house.devices["copy"]["available"] = True
    async_dispatcher_send(house.hass, SIGNAL_CONFIG_ENTRY_CHANGED, "updated", SimpleNamespace(domain="esphome"))
    await house.hass.async_block_till_done(wait_background_tasks=True)
    assert _EVA not in house.galleries["copy"][1]
    assert house.calls.count(("copy", "import", _EVA)) == 1


@pytest.mark.parametrize("offline", [False, True])
async def test_voice_delete_from_synced_copy_removes_only_own_voice(house, offline):
    house.add("source", {_EVA: _voice("Eva"), _DAN: _voice("Dan")})
    house.add("copy")
    house.add("late")
    registry = await house.open()
    initial = await registry.status()
    shared = await registry.change(initial["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    house.devices["late"]["available"] = not offline
    match = {"profile_id": _EVA, "name": "Eva", "revision": 1}
    assert await registry.delete_by_voice(shared["revision"], "copy", match, lambda: None) is not offline
    assert set(house.galleries["source"][1]) == {_DAN}
    assert set(house.galleries["copy"][1]) == {_DAN}
    assert (_EVA in house.galleries["late"][1]) is offline
    assert not registry.allows(_EVA, "late", None)
    house.devices["late"]["available"] = True
    await registry.refresh()
    assert set(house.galleries["late"][1]) == {_DAN}
    assert set(registry.profiles) == {_DAN}


async def test_restored_original_stays_blocked_across_disconnect(house):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    await registry.status()
    house.devices["copy"]["available"] = False
    match = {"profile_id": _EVA, "name": "Eva", "revision": 1}
    assert not await registry.delete_by_voice(registry.revision, "source", match, lambda: None)
    house.galleries["source"][1][_EVA] = _voice("Eva")
    assert _profile(await registry.status())["delete_conflict"]
    await registry.shutdown()
    house.devices["source"]["available"] = False
    house.devices["copy"]["available"] = True
    registry = await house.open()
    offline = _profile(await registry.status())
    assert offline["delete_conflict"] and "delete_target" not in offline
    assert not house.galleries["copy"][1]
    house.devices["source"]["available"] = True
    assert _profile(await registry.status())["delete_target"] == {"name": "Eva", "revision": 1}
    assert house.calls.count(("source", "forget", _EVA)) == 1
    assert not registry.profiles
    house.galleries["source"][1].clear()
    assert not (await registry.status())["profiles"]


@pytest.mark.parametrize("change", ["rerecorded", "revoked", "disconnected", "wrong_revision", "busy", "offline"])
async def test_stale_voice_delete_preserves_original_and_settings(house, change):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    initial = await registry.status()
    shared = await registry.change(initial["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    match = {"profile_id": _EVA, "name": "Eva", "revision": 1}
    assert registry.voice_matches("copy", match)
    if change == "rerecorded":
        house.galleries["source"][1][_EVA]["revision"] = 2
    elif change == "revoked":
        await registry.change(shared["revision"], "sharing", {"id": _EVA, "sharing": "never"})
    elif change == "disconnected":
        house.devices["copy"]["runtime"].client._connection = object()
    elif change == "wrong_revision":
        match["revision"] = 2
    elif change == "offline":
        house.devices["source"]["available"] = False

    def check_turn():
        if change == "busy":
            raise SpeakerError("stale")

    with pytest.raises(SpeakerError, match="conflict|stale|unavailable"):
        await registry.delete_by_voice(shared["revision"], "copy", match, check_turn)
    assert _EVA in house.galleries["source"][1]
    assert _EVA in house.storage[_STORE]["data"]["profiles"]
    assert not any(op == "forget" for _, op, _ in house.calls)


@pytest.mark.parametrize("error", ["stale", "conflict", "storage", "unavailable"])
async def test_voice_delete_does_not_drop_copies_until_source_confirms(house, monkeypatch, error):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    initial = await registry.status()
    shared = await registry.change(initial["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    before = deepcopy(house.storage[_STORE]["data"]["profiles"][_EVA])
    stale = {"profile_id": _EVA, "name": "Eva", "revision": 1}
    called = []

    async def request(runtime, op, **fields):
        if op == "forget":
            called.append((runtime.id, fields))
            if error == "stale":
                house.galleries["source"][1][_EVA]["revision"] = 2
            else:
                raise SpeakerError(error)
        return await house.request(runtime, op, **fields)

    monkeypatch.setattr(speakers, "request", request)
    with pytest.raises(SpeakerError, match="conflict" if error == "stale" else error):
        await registry.delete_by_voice(shared["revision"], "copy", stale, lambda: None)
    assert called == [("source", {"id": _EVA, "revision": 1})]
    assert house.galleries["source"][1][_EVA]["revision"] == (2 if error == "stale" else 1)
    assert _EVA in house.galleries["copy"][1]
    assert not any(op == "drop" for _, op, _ in house.calls)
    assert registry.allows(_EVA, "source", None) is (error in {"conflict", "storage"})
    await registry.refresh()
    saved = house.storage[_STORE]["data"]["profiles"][_EVA]
    assert saved == {**before, "revision": 2 if error == "stale" else 1}
    assert registry.allows(_EVA, "source", None)
    assert len(called) == 1


async def test_lost_voice_delete_reply_retries_status_not_forget(house, monkeypatch):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    await house.hass.async_block_till_done(wait_background_tasks=True)

    async def lose_reply(runtime, op, **fields):
        result = await house.request(runtime, op, **fields)
        if op == "forget":
            house.reject["source", "status"] = "busy"
            raise SpeakerError("unavailable")
        return result

    monkeypatch.setattr(speakers, "request", lose_reply)
    match = {"profile_id": _EVA, "name": "Eva", "revision": 1}
    with pytest.raises(SpeakerError, match="unavailable"):
        await registry.delete_by_voice(registry.revision, "source", match, lambda: None)
    await house.hass.async_block_till_done(wait_background_tasks=True)
    assert _EVA in house.galleries["copy"][1]
    del house.reject["source", "status"]
    async_fire_time_changed(house.hass, dt_util.utcnow() + timedelta(seconds=65))
    await house.hass.async_block_till_done(wait_background_tasks=True)
    assert not house.galleries["copy"][1]
    assert house.calls.count(("source", "forget", _EVA)) == 1


@pytest.mark.parametrize("cancelled", [False, True])
async def test_voice_delete_reconciles_missing_forget_reply(house, monkeypatch, cancelled):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    initial = await registry.status()
    assert _profile(initial)["sharing"] == "inherit"

    async def lost_reply(runtime, op, **fields):
        result = await house.request(runtime, op, **fields)
        if op == "forget":
            house.devices["source"]["available"] = False
            if cancelled:
                raise CancelledError
            raise SpeakerError("unavailable")
        return result

    monkeypatch.setattr(speakers, "request", lost_reply)
    match = {"profile_id": _EVA, "name": "Eva", "revision": 1}
    with pytest.raises(CancelledError if cancelled else SpeakerError):
        await registry.delete_by_voice(registry.revision, "source", match, lambda: None)
    await registry.shutdown()
    house.add("late")
    registry = await house.open()
    pending = await registry.status()
    assert _profile(pending)["deleting"]
    assert _EVA in house.galleries["copy"][1]
    assert not house.galleries["late"][1]
    assert not registry.allows(_EVA, "copy", None)
    assert not any(device == "late" and op == "import" for device, op, _ in house.calls)
    revoked = await registry.change(pending["revision"], "defaults", {
        "share_default": False, "llm_enabled": False,
    })
    assert _profile(revoked)["deleting"]
    assert not house.galleries["copy"][1]

    house.devices["source"]["available"] = True
    assert not (await registry.status())["profiles"]
    assert house.calls.count(("source", "forget", _EVA)) == 1
    assert not house.galleries["copy"][1]


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("other", [
    _voice("Eva"), _voice("Eva", revision=2, origin=False), _voice("Eve", origin=False),
])
async def test_voice_delete_preserves_conflicting_remote(house, late, other):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    initial = await registry.status()
    await registry.change(initial["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    house.galleries["copy"][1][_EVA] = other
    match = {"profile_id": _EVA, "name": "Eva", "revision": 1}
    if late:
        assert not await registry.delete_by_voice(registry.revision, "source", match, lambda: None)
        assert _profile(await registry.status())["copies"]["copy"] == "conflict"
        assert not registry.profiles
    else:
        await registry.refresh()
        with pytest.raises(SpeakerError, match="conflict"):
            await registry.delete_by_voice(registry.revision, "source", match, lambda: None)
        assert _EVA in house.galleries["source"][1]
    assert house.galleries["copy"][1][_EVA] == other
    assert not any(op == "drop" for _, op, _ in house.calls)


@pytest.mark.parametrize("lost_reply", [False, True])
async def test_voice_delete_disk_error_cannot_redistribute_when_origin_offline(house, monkeypatch, lost_reply):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    initial = await registry.status()
    await registry.change(initial["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    match = {"profile_id": _EVA, "name": "Eva", "revision": 1}

    with monkeypatch.context() as patch:
        async def request(runtime, op, **fields):
            result = await house.request(runtime, op, **fields)
            if op == "forget":
                patch.setattr(registry._store, "async_save", AsyncMock(side_effect=SpeakerError("storage")))
                if lost_reply:
                    raise SpeakerError("unavailable")
            return result

        patch.setattr(speakers, "request", request)
        with pytest.raises(SpeakerError, match="unavailable" if lost_reply else "storage"):
            await registry.delete_by_voice(registry.revision, "source", match, lambda: None)
        await house.hass.async_block_till_done(wait_background_tasks=True)
        assert not house.galleries["source"][1]
        assert not registry.allows(_EVA, "copy", None)
        house.devices["source"]["available"] = False
        house.add("new")
    async_fire_time_changed(house.hass, dt_util.utcnow() + timedelta(seconds=65))
    await house.hass.async_block_till_done(wait_background_tasks=True)
    assert house.calls.count(("source", "forget", _EVA)) == 1
    assert not house.galleries["new"][1] and not house.galleries["copy"][1]
    assert not house.storage[_STORE]["data"]["profiles"]


async def test_delete_intent_survives_restart_and_stale_original(house):
    house.add("source", {_EVA: _voice("Eva")})
    house.add("copy")
    registry = await house.open()
    snapshot = await registry.status()
    await registry.change(snapshot["revision"], "sharing", {"id": _EVA, "sharing": "always"})
    snapshot = await registry.status()
    house.devices["source"]["available"] = house.devices["copy"]["available"] = False
    deleted = await registry.change(snapshot["revision"], "delete", {"id": _EVA})
    assert _profile(deleted)["deleting"] and _EVA not in registry.profiles
    assert set(_profile(deleted)["copies"].values()) == {"removing"}
    assert "embedding" not in house.storage[_STORE]["data"]["deleting"][_EVA]
    registry.close()

    house.devices["source"]["available"] = True
    house.galleries["source"][1][_EVA].update(name="Eva B", revision=2)
    registry = await house.open()
    pending = await registry.status()
    assert _profile(pending)["delete_conflict"] and _EVA not in registry.profiles
    target = _profile(pending)["delete_target"]
    assert target == {"name": "Eva B", "revision": 2}
    assert _EVA in house.galleries["source"][1]
    with pytest.raises(SpeakerError, match="not_found"):
        await registry.change(pending["revision"], "delete", {"id": _EVA})
    with pytest.raises(SpeakerError, match="conflict"):
        await registry.change(pending["revision"], "delete_conflict", {
            "id": _EVA, "name": "Eva", "profile_revision": 2,
        })

    # Переименование между открытием окна подтверждения и нажатием кнопки.
    house.galleries["source"][1][_EVA].update(name="Eva C", revision=3)
    pending = await registry.change(pending["revision"], "delete_conflict", {
        "id": _EVA, "name": target["name"], "profile_revision": target["revision"],
    })
    assert _EVA in house.galleries["source"][1]
    target = _profile(pending)["delete_target"]
    assert target == {"name": "Eva C", "revision": 3}
    with pytest.raises(SpeakerError, match="conflict"):
        await registry.change(pending["revision"], "delete_conflict", {
            "id": _EVA, "name": "Eva C", "profile_revision": 2,
        })
    confirmed = await registry.change(pending["revision"], "delete_conflict", {
        "id": _EVA, "name": target["name"], "profile_revision": target["revision"],
    })
    assert _profile(confirmed)["deleting"]
    assert _EVA not in house.galleries["source"][1]
    house.devices["copy"]["available"] = True
    assert not (await registry.status())["profiles"]
    assert not house.galleries["copy"][1]


async def test_failed_page_cannot_imply_original_disappeared(house, monkeypatch):
    originals = {_EVA: _voice("Eva"), **{
        f"{i:032x}": _voice(f"Person {i}") for i in range(32)
    }}
    house.add("source", originals)
    registry = await house.open()
    assert len((await registry.status())["profiles"]) == 33
    originals.pop(_EVA)
    originals["b" * 32] = _voice("Bella")

    async def fail_second(runtime, op, **fields):
        if op == "status" and fields["offset"] == 32:
            raise SpeakerError("unavailable")
        return await house.request(runtime, op, **fields)

    monkeypatch.setattr(speakers, "request", fail_second)
    snapshot = await registry.status()
    assert _profile(snapshot)["name"] == "Eva"
    assert snapshot["stations"][0]["error"] == "unavailable"
    monkeypatch.setattr(speakers, "request", house.request)
    assert _EVA not in {row["id"] for row in (await registry.status())["profiles"]}


@pytest.mark.parametrize(("count", "broken_offset", "missing"), [
    (0, 0, "generation"), (32, 0, "generation"), (32, 32, "generation"), (32, 0, "next_offset"),
])
async def test_incomplete_status_cannot_confirm_deletion(house, monkeypatch, count, broken_offset, missing):
    originals = {_EVA: _voice("Eva"), **{
        f"{i:032x}": _voice(f"Person {i}") for i in range(count)
    }}
    house.add("source", originals)
    registry = await house.open()
    assert len((await registry.status())["profiles"]) == count + 1
    originals.pop(_EVA)
    originals["b" * 32] = _voice("Bella")

    async def incomplete(runtime, op, **fields):
        result = await house.request(runtime, op, **fields)
        if op == "status" and fields["offset"] == broken_offset:
            result.pop(missing)
        return result

    monkeypatch.setattr(speakers, "request", incomplete)
    snapshot = await registry.status()
    assert _profile(snapshot)["name"] == "Eva"
    assert snapshot["stations"][0]["error"] == "invalid"

    monkeypatch.setattr(speakers, "request", house.request)
    snapshot = await registry.status()
    assert _EVA not in {row["id"] for row in snapshot["profiles"]}


@pytest.mark.parametrize("remove_first", [True, False])
async def test_gallery_change_between_pages_is_not_reconciled(house, monkeypatch, remove_first):
    originals = {
        **{f"{i:032x}": _voice(f"Person {i}") for i in range(32)},
        _EVA: _voice("Eva"),
    }
    house.add("source", originals)
    registry = await house.open()
    assert len((await registry.status())["profiles"]) == 33
    if not remove_first:
        # Первая страница уже выглядит как подтверждение удаления, вторая всё ещё не пуста.
        del originals[_EVA]
        originals["b" * 32] = _voice("Bella")

    async def edit_during_read(runtime, op, **fields):
        if op == "status" and fields["offset"] == 32:
            if remove_first:
                del originals[f"{0:032x}"]
            else:
                originals["b" * 32]["name"] = "Bella B"
            result = await house.request(runtime, op, **fields)
            return {**result, "generation": "2" * 32}
        return await house.request(runtime, op, **fields)

    monkeypatch.setattr(speakers, "request", edit_during_read)
    snapshot = await registry.status()
    assert _profile(snapshot)["name"] == "Eva"
    assert snapshot["stations"][0]["error"] == "stale"

    monkeypatch.setattr(speakers, "request", house.request)
    ids = {row["id"] for row in (await registry.status())["profiles"]}
    if remove_first:
        assert _EVA in ids and f"{0:032x}" not in ids
    else:
        assert _EVA not in ids and "b" * 32 in ids


@pytest.mark.parametrize("limit", ["pages", "time"])
async def test_snapshot_limit_does_not_apply_partial_gallery(house, monkeypatch, limit):
    originals = {_EVA: _voice("Eva"), **{
        f"{i:032x}": _voice(f"Person {i}") for i in range(32)
    }}
    house.add("source", originals)
    registry = await house.open()
    assert len((await registry.status())["profiles"]) == 33
    del originals[_EVA]
    originals["b" * 32] = _voice("Bella")
    offsets = []

    async def request(runtime, op, **fields):
        if op == "status":
            offsets.append(fields["offset"])
            if limit == "time" and fields["offset"] != 0:
                await Event().wait()
        return await house.request(runtime, op, **fields)

    monkeypatch.setattr(speakers, "request", request)
    if limit == "pages":
        monkeypatch.setattr(speakers, "_MAX_PAGES", 1)
    else:
        monkeypatch.setattr(speakers, "_SNAPSHOT_TIMEOUT", 0.02)

    snapshot = await registry.status()
    assert offsets == ([0] if limit == "pages" else [0, 32])
    assert snapshot["stations"][0]["error"] == ("invalid" if limit == "pages" else "timeout")
    assert _profile(snapshot)["name"] == "Eva"
    assert "b" * 32 not in {row["id"] for row in snapshot["profiles"]}


async def test_plaintext_station_never_reads_or_exports(house):
    house.add("plain_source", {_DAN: _voice("Dan")}, encrypted=False)
    house.add("copy")
    registry = await house.open()
    snapshot = await registry.status()
    station = next(row for row in snapshot["stations"] if row["id"] == "plain_source")
    assert station["error"] == "encryption_required"
    assert not snapshot["profiles"]
    with pytest.raises(SpeakerError, match="encryption_required"):
        await registry.change(snapshot["revision"], "begin", {"station": "plain_source", "name": "Dan"})
    assert not any(device == "plain_source" or op != "status" for device, op, _ in house.calls)


@pytest.mark.parametrize("voice", [False, True])
async def test_failed_intent_write_leaves_station_and_snapshot_untouched(house, monkeypatch, voice):
    house.add("source", {_EVA: _voice("Eva")})
    registry = await house.open()
    snapshot = await registry.status()
    before = deepcopy(house.storage[_STORE])
    calls = len(house.calls)

    async def broken_write(*_args):
        raise WriteError("disk failure")

    monkeypatch.setattr(registry._store._io, "async_write", broken_write)
    with pytest.raises(SpeakerError, match="storage"):
        if voice:
            match = {"profile_id": _EVA, "name": "Eva", "revision": 1}
            await registry.delete_by_voice(snapshot["revision"], "source", match, lambda: None)
        else:
            await registry.change(snapshot["revision"], "delete", {"id": _EVA})
    assert not any(op == "forget" for _, op, _ in house.calls[calls:])
    assert house.storage[_STORE] == before
    assert _profile(await registry.status())["name"] == "Eva"


@pytest.mark.parametrize(("action", "values"), [
    ("begin", {"station": "source", "name": "Daniel"}),
    ("rerecord", {"id": _EVA}),
])
async def test_panel_recording_never_starts_if_revision_write_fails(house, monkeypatch, action, values):
    house.add("source", {_EVA: _voice("Eva")})
    registry = await house.open()
    snapshot = await registry.status()
    before = deepcopy(house.storage[_STORE])
    start = AsyncMock()
    monkeypatch.setattr(registry.dialog, "begin", start)

    async def broken_write(*_args):
        raise WriteError("disk failure")

    monkeypatch.setattr(registry._store._io, "async_write", broken_write)
    with pytest.raises(SpeakerError, match="storage"):
        await registry.change(snapshot["revision"], action, values)
    start.assert_not_awaited()
    assert house.storage[_STORE] == before
    assert (await registry.status())["revision"] == snapshot["revision"]


@pytest.mark.parametrize("local_dialog", [False, True])
async def test_enrollment_blocks_enabling_sharing(house, monkeypatch, local_dialog):
    house.add("source", {_EVA: _voice("Eva")})
    registry = await house.open()
    initial = await registry.status()
    private = await registry.change(initial["revision"], "sharing", {"id": _EVA, "sharing": "never"})
    disabled = await registry.change(private["revision"], "defaults", {"share_default": False, "llm_enabled": False})

    async def request(runtime, op, **fields):
        result = await house.request(runtime, op, **fields)
        if op == "status":
            result["enrollment"] = {
                "session": "a" * 32, "active": True, "done": 1, "ready": True,
                "note": "", "prompt": None, "attempt": 2,
            }
        return result

    with monkeypatch.context() as patch:
        if local_dialog:
            patch.setattr(type(registry.dialog), "active", PropertyMock(return_value=True), raising=False)
        else:
            patch.setattr(speakers, "request", request)
            await registry.refresh()
        configured = await registry.change(
            disabled["revision"], "defaults", {"share_default": False, "llm_enabled": True},
        )
        with pytest.raises(SpeakerError, match="busy"):
            await registry.change(
                configured["revision"], "defaults", {"share_default": True, "llm_enabled": True},
            )
        with pytest.raises(SpeakerError, match="busy"):
            await registry.change(configured["revision"], "sharing", {"id": _EVA, "sharing": "always"})
        assert not registry.share_default
        assert registry.profiles[_EVA]["sharing"] == "never"

    initial = await registry.status()
    enabled = await registry.change(
        initial["revision"], "defaults", {"share_default": True, "llm_enabled": True},
    )
    assert enabled["share_default"]


async def test_stale_admin_edit_does_not_overwrite_local_rename(house):
    house.add("source", {_EVA: _voice("Eva")})
    registry = await house.open()
    snapshot = await registry.status()
    house.galleries["source"][1][_EVA].update(name="Eve", revision=2)
    with pytest.raises(SpeakerError, match="stale"):
        await registry.change(snapshot["revision"], "rename", {"id": _EVA, "name": "Eva B"})
    fresh = await registry.status()
    assert _profile(fresh)["name"] == "Eve"
    with pytest.raises(SpeakerError, match="conflict"):
        await registry.change(snapshot["revision"], "sharing", {"id": _EVA, "sharing": "always"})


async def test_corrupted_sharing_is_a_storage_error(house):
    house.add("source", {_EVA: _voice("Eva")})
    registry = await house.open()
    await registry.status()
    await registry.shutdown()
    house.storage[_STORE]["data"]["profiles"][_EVA]["sharing"] = {"always": True}
    original = deepcopy(house.storage[_STORE])

    registry = await house.open()
    with pytest.raises(SpeakerError, match="storage"):
        await registry.status()
    assert house.storage[_STORE] == original


async def test_unreadable_store_does_not_adopt_or_overwrite(house):
    house.storage[_STORE] = {"key": _STORE, "version": 1, "minor_version": 1, "data": {"profiles": []}}
    original = deepcopy(house.storage[_STORE])
    house.add("source", {_EVA: _voice("Eva")})
    registry = await house.open()
    with pytest.raises(SpeakerError, match="storage"):
        await registry.status()
    assert not house.calls
    assert house.storage[_STORE] == original
