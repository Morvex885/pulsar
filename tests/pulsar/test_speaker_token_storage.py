"""Сбой записи и перезагрузка не возвращают отозванную привязку MA."""

from asyncio import CancelledError, Event, create_task
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace

from homeassistant.config_entries import ConfigEntryState
from homeassistant.util.file import WriteError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pulsar import speakers
from custom_components.pulsar.speaker_api import SpeakerError
from custom_components.pulsar.speaker_tokens import SpeakerTokens

_ID = "a" * 32
_REGISTRY = "pulsar.speakers"
_TOKENS = "pulsar.speaker_tokens"
_OLD = "fixture-original"
_NEW = "fixture-replacement"


@pytest.fixture
async def house(hass, hass_storage, monkeypatch):
    owner = {"id": _ID, "name": "Eva", "revision": 1, "origin": True}
    gallery = {_ID: owner}
    runtime = SimpleNamespace(client=SimpleNamespace(_connection=object()))
    devices = {"home": {"name": "Home", "available": True, "satellite_id": "assist_satellite.home",
                        "runtime": runtime, "encrypted": True}}

    async def request(_runtime, op, **fields):
        if op == "status":
            return {"space": "a" * 64, "encrypted": True, "next_offset": None,
                    "generation": "1" * 32, "profiles": list(gallery.values()), "enrollment": None}
        if op == "export":
            return {**gallery[fields["id"]], "space": "a" * 64, "embedding": [1.0, *([0.0] * 511)]}
        assert op == "forget"
        del gallery[fields["id"]]
        return {}

    info = SimpleNamespace(server_id="fixture-ma", schema_version=133, server_version="2.11.0")
    mass = SimpleNamespace(server_info=info, server_url="https://ma.example.invalid")
    ma = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
    ma.runtime_data = SimpleNamespace(mass=mass)
    ma.add_to_hass(hass)
    auth = SimpleNamespace(hook=None, calls=[])

    @asynccontextmanager
    async def connect(_tokens, url, token, server_id):
        assert url == mass.server_url and server_id == info.server_id
        auth.calls.append(token)

        async def identify():
            if auth.hook is not None:
                await auth.hook()
            return SimpleNamespace(enabled=True, username="eva", user_id="eva-uid")

        yield SimpleNamespace(server_info=info, auth=SimpleNamespace(get_current_user=identify))

    monkeypatch.setattr(speakers, "stations", lambda _hass: devices)
    monkeypatch.setattr(speakers, "request", request)
    monkeypatch.setattr(SpeakerTokens, "_connect", connect)
    entry = MockConfigEntry(domain="pulsar")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    registry = entry.runtime_data["speakers"]
    snapshot = await registry.status()
    music = {"server": ma.entry_id, "username": "eva"}
    changed = await registry.change(snapshot["revision"], "music", {"id": _ID, "music": music})
    await registry.token(changed["revision"], _ID, _OLD)

    async def reload():
        assert await hass.config_entries.async_reload(entry.entry_id)
        return entry.runtime_data["speakers"]

    yield SimpleNamespace(registry=registry, gallery=gallery, music=music, mass=mass, auth=auth,
                          storage=hass_storage, reload=reload, station=devices["home"])
    ma.mock_state(hass, ConfigEntryState.NOT_LOADED)


def _reject_writes(monkeypatch, store, key):
    io_type = type(store._io)
    write = io_type.async_write

    async def reject(io, *args):
        if io._key == key:
            raise WriteError("fixture disk failure")
        await write(io, *args)

    monkeypatch.setattr(io_type, "async_write", reject)


@pytest.mark.parametrize("failed_store", [_REGISTRY, _TOKENS])
async def test_bind_disk_failure_keeps_old_token_and_reserves_revision(house, monkeypatch, failed_store):
    registry = house.registry
    revision = registry.revision
    old_tokens = deepcopy(house.storage[_TOKENS])
    with monkeypatch.context() as patch:
        _reject_writes(patch, registry._store, failed_store)
        with pytest.raises(SpeakerError, match="storage"):
            await registry.token(revision, _ID, _NEW)
    assert house.storage[_TOKENS] == old_tokens
    registry = await house.reload()
    account = registry.tokens.for_profile(_ID, house.music, house.music["server"], house.mass)
    assert account.token == _OLD
    if failed_store == _REGISTRY:
        assert registry.revision == revision
    else:
        assert registry.revision > revision
        house.auth.calls.clear()
        with pytest.raises(SpeakerError, match="conflict"):
            await registry.token(revision, _ID, _NEW)
        assert house.auth.calls == []
    await registry.token(registry.revision, _ID, _NEW)
    assert house.storage[_TOKENS]["data"][_ID]["token"] == _NEW


async def test_voice_delete_racing_rerecord_keeps_music_and_token(house, monkeypatch):
    registry = house.registry
    original = speakers.request
    before = deepcopy(house.storage[_TOKENS])
    match = {"name": "Eva", "profile_id": _ID, "revision": 1}

    async def rerecord(runtime, op, **fields):
        if op == "forget":
            house.gallery[_ID]["revision"] = 2
            if fields["revision"] != house.gallery[_ID]["revision"]:
                raise SpeakerError("stale")
        return await original(runtime, op, **fields)

    monkeypatch.setattr(speakers, "request", rerecord)
    with pytest.raises(SpeakerError, match="conflict"):
        await registry.delete_by_voice(registry.revision, "home", match, lambda: None)
    await registry.refresh()
    assert registry.profiles[_ID]["revision"] == 2
    assert registry.profiles[_ID]["music"] == house.music
    assert registry.tokens.linked(_ID)
    assert house.storage[_TOKENS] == before


@pytest.mark.parametrize("lost_reply", [False, True])
async def test_confirmed_deletion_revokes_token_before_disk_recovers(house, monkeypatch, lost_reply):
    registry = house.registry
    match = {"name": "Eva", "profile_id": _ID, "revision": 1}
    original = speakers.request

    with monkeypatch.context() as patch:
        async def request(runtime, op, **fields):
            result = await original(runtime, op, **fields)
            if op == "forget":
                _reject_writes(patch, registry._store, _REGISTRY)
                if lost_reply:
                    raise SpeakerError("unavailable")
            return result

        patch.setattr(speakers, "request", request)
        with pytest.raises(SpeakerError, match="unavailable" if lost_reply else "storage"):
            await registry.delete_by_voice(registry.revision, "home", match, lambda: None)
        await registry.hass.async_block_till_done(wait_background_tasks=True)
        assert not house.gallery and not registry.profiles
        assert not registry.tokens.linked(_ID)
        assert registry.tokens.profile_for_user(house.mass, "eva-uid") is None
    monkeypatch.setattr(speakers, "stations", lambda _hass: {})
    await registry.refresh()
    assert not house.storage[_TOKENS]["data"]
    assert not (await house.reload()).profiles


@pytest.mark.parametrize("new_revision", [False, True])
async def test_lost_forget_reply_hides_token_until_source_confirms_survival(house, monkeypatch, new_revision):
    registry = house.registry
    original = speakers.request
    match = {"name": "Eva", "profile_id": _ID, "revision": 1}
    before = deepcopy(house.storage[_TOKENS])
    forgets = 0

    async def request(runtime, op, **fields):
        nonlocal forgets
        if op == "forget":
            forgets += 1
            house.station["available"] = False
            raise SpeakerError("unavailable")
        return await original(runtime, op, **fields)

    monkeypatch.setattr(speakers, "request", request)
    with pytest.raises(SpeakerError, match="unavailable"):
        await registry.delete_by_voice(registry.revision, "home", match, lambda: None)
    registry = await house.reload()
    pending = (await registry.status())["profiles"][0]
    assert pending["deleting"] and not pending["music"] and not pending["linked"]
    assert not registry.allows(_ID, "home", None)
    assert not registry.tokens.linked(_ID)
    assert registry.tokens.profile_for_user(house.mass, "eva-uid") is None
    assert house.storage[_TOKENS] == before

    if new_revision:
        house.gallery[_ID]["revision"] += 1
    house.station["available"] = True
    restored = (await registry.status())["profiles"][0]
    assert restored["linked"] and restored["music"] == house.music
    assert restored["revision"] == (2 if new_revision else 1)
    assert registry.tokens.for_profile(_ID, house.music, house.music["server"], house.mass).token == _OLD
    assert house.storage[_TOKENS] == before
    assert forgets == 1


async def test_voice_deletion_removes_personal_music_and_persisted_token(house):
    registry = house.registry
    match = {"name": "Eva", "profile_id": _ID, "revision": 1}
    assert registry.tokens.linked(_ID)
    assert await registry.delete_by_voice(registry.revision, "home", match, lambda: None)
    assert not house.gallery
    assert not house.storage[_TOKENS]["data"]
    assert not (await house.reload()).profiles


@pytest.mark.parametrize("action", ["delete", "discover", "music", "unlink"])
async def test_revocation_keeps_intent_across_disk_failure_and_reload(house, monkeypatch, action):
    registry = house.registry
    revision = registry.revision
    if action == "delete":
        def revoke():
            return registry.change(revision, "delete", {"id": _ID})
    elif action == "discover":
        house.gallery.clear()
        revoke = registry.status
    elif action == "music":
        def revoke():
            return registry.change(revision, "music", {"id": _ID, "music": {}})
    else:
        def revoke():
            return registry.token(revision, _ID, None)

    old_tokens = deepcopy(house.storage[_TOKENS])
    old_registry = deepcopy(house.storage[_REGISTRY])
    with monkeypatch.context() as patch:
        _reject_writes(patch, registry._store, _REGISTRY)
        with pytest.raises(SpeakerError, match="storage"):
            await revoke()
        assert registry.tokens.linked(_ID) is (action != "discover")
        assert house.storage[_REGISTRY] == old_registry
        assert house.storage[_TOKENS] == old_tokens
    with monkeypatch.context() as patch:
        _reject_writes(patch, registry._store, _TOKENS)
        with pytest.raises(SpeakerError, match="storage"):
            await revoke()
        assert not registry.tokens.linked(_ID)
        assert house.storage[_REGISTRY]["data"]["token_removals"] == [_ID]
        assert house.storage[_TOKENS] == old_tokens
        if action == "delete":
            assert _ID in house.gallery
        registry = await house.reload()
        assert not registry.tokens.linked(_ID)
        assert registry.tokens.profile_for_user(house.mass, "eva-uid") is None
    snapshot = await registry.status()
    assert not house.storage[_REGISTRY]["data"]["token_removals"]
    assert not house.storage[_TOKENS]["data"]
    if action in ("delete", "discover"):
        assert snapshot["profiles"] == [] and not house.gallery
    elif action == "music":
        # Смена аккаунта обратно не должна подхватить старый токен.
        snapshot = await registry.change(snapshot["revision"], "music", {"id": _ID, "music": house.music})
        assert not snapshot["profiles"][0]["linked"]


@pytest.mark.parametrize("reload", [False, True])
async def test_authentication_cannot_commit_to_changed_registry(house, reload):
    registry = house.registry
    entered, proceed = Event(), Event()

    async def block():
        entered.set()
        await proceed.wait()

    house.auth.hook = block
    task = create_task(registry.token(registry.revision, _ID, _NEW))
    await entered.wait()
    try:
        if reload:
            registry = await house.reload()
        else:
            await registry.change(registry.revision, "music", {"id": _ID, "music": {}})
        revision = registry.revision
    finally:
        proceed.set()
    with pytest.raises(SpeakerError, match="unavailable" if reload else "conflict"):
        await task
    assert registry.revision == revision
    tokens = house.storage[_TOKENS]["data"]
    if reload:
        assert tokens[_ID]["token"] == _OLD
    else:
        assert _ID not in tokens


@pytest.mark.parametrize("failed_store", [_REGISTRY, _TOKENS])
async def test_unconfirmed_rename_blocks_writes_until_reload(house, monkeypatch, failed_store):
    registry = house.registry
    revision = registry.revision
    io = (registry._store if failed_store == _REGISTRY else registry.tokens._store)._io
    write = io.async_write

    async def fail_after_rename(*args):
        await write(*args)
        raise WriteError("fixture directory sync failure")

    monkeypatch.setattr(io, "async_write", fail_after_rename)
    with pytest.raises(SpeakerError, match="storage"):
        if failed_store == _REGISTRY:
            await registry.change(revision, "delete", {"id": _ID})
        else:
            await registry.token(revision, _ID, _NEW)
    assert not registry.tokens.linked(_ID)
    with pytest.raises(SpeakerError, match="storage"):
        await registry.token(revision, _ID, _OLD)
    registry = await house.reload()
    snapshot = await registry.status()
    assert snapshot["revision"] > revision
    if failed_store == _REGISTRY:
        assert not house.gallery and not house.storage[_TOKENS]["data"]
    else:
        assert house.storage[_TOKENS]["data"][_ID]["token"] == _NEW


async def test_cancelled_disk_write_finishes_before_reload(house, monkeypatch):
    registry = house.registry
    entered, proceed, closed = Event(), Event(), Event()
    io = registry.tokens._store._io
    write, close = io.async_write, registry.close

    async def block(*args):
        entered.set()
        await proceed.wait()
        await write(*args)

    def closing():
        close()
        closed.set()

    monkeypatch.setattr(io, "async_write", block)
    monkeypatch.setattr(registry, "close", closing)
    task = create_task(registry.token(registry.revision, _ID, _NEW))
    await entered.wait()
    task.cancel()
    reload = create_task(house.reload())
    try:
        await closed.wait()
        assert not reload.done()
    finally:
        proceed.set()
    with pytest.raises(CancelledError):
        await task
    registry = await reload
    account = registry.tokens.for_profile(_ID, house.music, house.music["server"], house.mass)
    assert account.token == _NEW
