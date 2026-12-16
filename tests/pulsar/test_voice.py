"""Настройка Алисы через WebSocket HA, хранилище Assist и локальный Wyoming."""

import asyncio
import socket
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest
from aiohasupervisor.exceptions import (
    SupervisorBadRequestError,
    SupervisorNotFoundError,
)
from aiohasupervisor.models.addons import AddonState
from homeassistant.components.hassio import handler
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.event import async_read_event, async_write_event
from wyoming.info import Attribution, Describe, Info, TtsProgram, TtsVoice
from wyoming.tts import Synthesize, SynthesizeStopped

from custom_components.pulsar import voice
from custom_components.pulsar.const import DOMAIN
from custom_components.pulsar.settings import music_setup_defaults

HOST = "127.0.0.1"
VOICE = "ru_RU-alisa-medium"
URL = "https://github.com/Morvex885/pulsar"
REPO = "7ca99523"
OWN = f"{REPO}_pulsar_alisa"
LOCAL = "local_pulsar_alisa"
PIPER = "core_piper"
PIPELINE_WS = "assist_pipeline/pipeline"


def repository(source=URL, slug=REPO):
    return SimpleNamespace(slug=slug, source=source)


def app(slug, repo, state=AddonState.STARTED):
    return SimpleNamespace(
        slug=slug, repository=repo, state=state, hostname=HOST, version="1.2.3",
        url="https://github.com/Morvex885/pulsar-voices", build=False,
    )


@dataclass
class Supervisor:
    """Подмена внешнего транспорта Supervisor на обеих точках входа HA."""

    arch: str = "amd64"
    repositories: list = field(default_factory=list)
    installed: dict = field(default_factory=dict)
    mutations: list = field(default_factory=list)
    fault: str | None = None
    indexed: bool = True
    local_catalog: bool = False
    arch_reads: int = 0
    starting: bool = False
    startup_reads: int = 0
    install_entered: asyncio.Event = field(default_factory=asyncio.Event)
    install_cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    release_install: asyncio.Event | None = None

    def seed_app(self):
        self.repositories = [repository()]
        self.installed[OWN] = app(OWN, REPO)

    @property
    def client(self):
        return SimpleNamespace(
            supervisor=SimpleNamespace(info=self.info),
            addons=SimpleNamespace(
                list=self.list_installed,
                addon_info=self.installed_info,
                start_addon=self.start,
                uninstall_addon=self.uninstall,
            ),
            store=SimpleNamespace(
                repositories_list=self.list_repositories,
                addon_info=self.store_info,
                addon_availability=self.availability,
                install_addon=self.install,
                reload=self.reload,
            ),
        )

    async def info(self):
        self.arch_reads += 1
        return SimpleNamespace(arch=self.arch)

    async def list_installed(self):
        return list(self.installed.values())

    async def list_repositories(self):
        return self.repositories.copy()

    async def installed_info(self, slug):
        if slug not in self.installed:
            raise SupervisorNotFoundError(slug)
        installed = self.installed[slug]
        if installed.state == AddonState.STARTUP:
            self.startup_reads += 1
            if self.startup_reads == 2:
                installed.state = AddonState.STARTED
        return installed

    async def store_info(self, slug):
        if slug == LOCAL:
            if not self.local_catalog:
                raise SupervisorNotFoundError(slug)
            item = app(LOCAL, "local")
            item.installed = slug in self.installed
            return item
        assert slug == OWN
        if not self.indexed:
            raise SupervisorNotFoundError(slug)
        return SimpleNamespace(
            slug=slug, repository=REPO, available=True, installed=slug in self.installed
        )

    async def availability(self, slug):
        assert slug == OWN
        if self.fault == "availability":
            raise SupervisorBadRequestError("Not available")

    async def reload(self):
        self.mutations.append(("reload",))
        if self.fault != "index":
            self.indexed = True

    async def send_command(self, command, *, payload, timeout):
        assert command == "/store/repositories"
        assert payload == {"repository": URL}
        assert timeout == 120
        self.mutations.append(("repository",))
        if self.fault == "repository":
            raise handler.HassioAPIError("Repository refused")
        self.repositories.append(repository())
        if self.fault == "repository_timeout":
            raise TimeoutError("Added before timeout")
        return {}

    async def install(self, slug):
        assert slug == OWN and slug not in self.installed
        self.mutations.append(("install", slug))
        self.install_entered.set()
        if self.release_install is not None:
            try:
                await self.release_install.wait()
            except asyncio.CancelledError:
                self.install_cancelled.set()
                raise
        if self.fault == "install":
            raise SupervisorBadRequestError("Image unavailable")
        self.installed[slug] = app(slug, REPO, AddonState.STOPPED)

    async def uninstall(self, slug, options):
        assert slug == OWN and options.remove_config
        self.mutations.append(("uninstall", slug))
        if self.fault == "uninstall":
            raise SupervisorBadRequestError("Busy")
        del self.installed[slug]

    async def start(self, slug):
        assert slug == OWN
        assert self.installed[slug].state in {AddonState.STOPPED, AddonState.ERROR}
        self.mutations.append(("start", slug))
        if self.fault == "start":
            raise SupervisorBadRequestError("Startup refused")
        if self.fault == "startup_error":
            self.installed[slug].state = AddonState.ERROR
        else:
            self.installed[slug].state = (
                AddonState.STARTUP if self.starting else AddonState.STARTED
            )


@pytest.fixture
async def supervisor(hass, monkeypatch):
    transport = Supervisor()
    hass.config.components.add("hassio")
    monkeypatch.setattr(handler, "get_supervisor_client", lambda hass: transport.client)
    monkeypatch.setattr(
        handler, "get_supervisor_passthrough_client", lambda hass: transport
    )
    yield transport
    if "hassio" in hass.config.components:
        hass.config.components.remove("hassio")


@dataclass
class WyomingPeer:
    language: str = "ru"
    voice_id: str = VOICE
    name: str = "Alisa test"
    pcm: bytes = b"\x01\x00\xfe\xff" * 80
    rate: int = 22050
    width: int = 2
    channels: int = 1
    port: int = 0
    descriptions: int = 0
    reject_flow: bool = False
    requests: list = field(default_factory=list)
    synth_entered: asyncio.Event = field(default_factory=asyncio.Event)
    release_synth: asyncio.Event | None = None
    clients: set = field(default_factory=set)

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.clients.add(task)
        try:
            while event := await async_read_event(reader):
                if Describe.is_type(event.type):
                    self.descriptions += 1
                    attribution = Attribution("Test", "https://example.invalid")
                    metadata = {
                        "attribution": attribution,
                        "installed": True,
                        "description": None,
                        "version": None,
                    }
                    tts_voice = TtsVoice(
                        name=self.voice_id, languages=[self.language], **metadata
                    )
                    info = Info(
                        tts=[TtsProgram(name=self.name, voices=[tts_voice], **metadata)]
                    )
                    # Первый запрос проверяет готовность, второй идёт из формы подключения HA.
                    if self.reject_flow and self.descriptions > 1:
                        info = Info()
                    await async_write_event(info.event(), writer)
                elif Synthesize.is_type(event.type):
                    self.requests.append(Synthesize.from_event(event))
                    self.synth_entered.set()
                    if self.release_synth is not None:
                        await self.release_synth.wait()
                    audio = (self.rate, self.width, self.channels)
                    await async_write_event(AudioStart(*audio).event(), writer)
                    if self.pcm:
                        await async_write_event(
                            AudioChunk(*audio, self.pcm).event(), writer
                        )
                    await async_write_event(AudioStop().event(), writer)
                    await async_write_event(SynthesizeStopped().event(), writer)
        finally:
            writer.close()
            await writer.wait_closed()
            self.clients.remove(task)


@asynccontextmanager
async def wyoming_server(**settings):
    peer = WyomingPeer(**settings)
    server = await asyncio.start_server(peer.handle, HOST, 0)
    peer.port = server.sockets[0].getsockname()[1]
    try:
        async with server:
            yield peer
    finally:
        clients = tuple(peer.clients)
        for task in clients:
            task.cancel()
        await asyncio.gather(*clients, return_exceptions=True)


@pytest.fixture
async def wyoming(monkeypatch):
    async with wyoming_server() as peer:
        monkeypatch.setattr(voice, "PORT", peer.port)
        yield peer


class Panel:
    def __init__(self, client, entry):
        self.client = client
        self.entry = entry

    async def send(self, command, **data):
        await self.client.send_json_auto_id({"type": command, **data})
        return await self.client.receive_json()

    async def result(self, command, **data):
        response = await self.send(command, **data)
        assert response["success"], response
        return response["result"]

    async def status(self):
        return await self.result(f"{DOMAIN}/voice_status", entry_id=self.entry.entry_id)

    async def install(self, **data):
        return await self.send(f"{DOMAIN}/voice_install", entry_id=self.entry.entry_id, **data)

    async def remove(self, target):
        return await self.send(f"{DOMAIN}/voice_remove", entry_id=self.entry.entry_id, target=target)

    async def finish(self, error=None):
        async with asyncio.timeout(5):
            while (status := await self.status())["stage"] not in {"idle", "unavailable"}:
                await asyncio.sleep(0.01)
        assert status["error"] == error, status
        return status

    async def create(self, language, name="Assistant", **settings):
        return await self.result(
            f"{PIPELINE_WS}/create",
            **{
                "name": name,
                "language": language,
                "conversation_language": language,
                "conversation_engine": "conversation.home_assistant",
                "stt_engine": None,
                "stt_language": None,
                "tts_engine": None,
                "tts_language": None,
                "tts_voice": None,
                "wake_word_entity": None,
                "wake_word_id": None,
                **settings,
            },
        )

    async def update(self, pipeline, **changes):
        settings = {key: value for key, value in pipeline.items() if key != "id"}
        return await self.result(
            f"{PIPELINE_WS}/update",
            pipeline_id=pipeline["id"],
            **(settings | changes),
        )

    async def get(self, pipeline=None):
        return await self.result(
            f"{PIPELINE_WS}/get",
            **({"pipeline_id": pipeline["id"]} if pipeline else {}),
        )


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir):
    return hass_tmp_config_dir


@pytest.fixture
async def panel(hass, hass_ws_client):
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return Panel(await hass_ws_client(), entry)


@pytest.fixture
async def assist(hass, panel):
    assert await async_setup_component(hass, "assist_pipeline", {})
    return panel


@pytest.fixture
async def russian(assist):
    return await assist.create("ru-RU")


def assert_ws_error(response, code):
    assert not response["success"], response
    assert response["error"]["code"] == code, response


async def provision(panel):
    response = await panel.install()
    assert response["success"], response


def wyoming_entries(hass):
    return hass.config_entries.async_entries("wyoming", include_ignore=False)


async def add_wyoming(hass, peer, *, host=HOST):
    result = await hass.config_entries.flow.async_init(
        "wyoming",
        context={"source": SOURCE_USER},
        data={"host": host, "port": peer.port},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY, result
    entry = result["result"]
    assert entry.state == ConfigEntryState.LOADED
    return entry


def tts_entity(hass, entry):
    (entity,) = [
        entity
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if entity.domain == "tts" and entity.platform == "wyoming"
    ]
    return entity.entity_id


@pytest.mark.parametrize("foreign", [None, "local_catalog", "local_installed", "third_party"])
async def test_install_remove_reinstall_without_assist(
    hass, panel, supervisor, wyoming, foreign
):
    supervisor.local_catalog = foreign in {"local_catalog", "local_installed"}
    if foreign == "local_installed":
        supervisor.installed[LOCAL] = app(LOCAL, "local", AddonState.STOPPED)
    elif foreign == "third_party":
        supervisor.repositories = [repository("https://example.invalid/pulsar", "third")]
        slug = "third_pulsar_alisa"
        supervisor.installed[slug] = app(slug, "third", AddonState.STOPPED)
    foreign_apps = supervisor.installed.copy()
    assert (await panel.status())["target"] is None
    assert not supervisor.mutations
    await provision(panel)
    status = await panel.finish()
    assert status["ready"] and not status["in_use"]
    (entry,) = wyoming_entries(hass)
    assert status["entity_id"] == tts_entity(hass, entry)
    assert hass.states.get(status["entity_id"]).name == "Pulsar Alisa"
    assert (await panel.remove(status["target"]))["success"]
    removed = await panel.finish()
    assert removed["target"] is None and not removed["ready"]
    assert not wyoming_entries(hass) and supervisor.installed == foreign_apps
    await provision(panel)
    assert (await panel.finish())["ready"]
    assert supervisor.mutations == [
        ("repository",), ("install", OWN), ("start", OWN), ("uninstall", OWN),
        ("install", OWN), ("start", OWN),
    ]


@pytest.mark.parametrize("data", [{"hostname": HOST}, {"url": URL}, {"pipeline_id": "ru"}])
async def test_install_does_not_accept_pipeline_or_provisioning_parameters(panel, supervisor, data):
    assert_ws_error(await panel.install(**data), "invalid_format")
    assert supervisor.mutations == []


@pytest.mark.parametrize("error", ["no_supervisor", "unsupported_arch"])
async def test_supervisor_unavailable(hass, assist, russian, supervisor, error):
    if error == "no_supervisor":
        hass.config.components.remove("hassio")
    else:
        supervisor.arch = "armv7"
    status = await assist.status()
    assert status == {"stage": "unavailable", "error": error}
    if error == "no_supervisor":
        assert_ws_error(await assist.install(), error)
    else:
        await provision(assist)
        await assist.finish(error)
    assert supervisor.mutations == [] and await assist.get(russian) == russian


@pytest.mark.parametrize("change", ["unload", "reload", "remove"])
async def test_voice_status_discards_stale_supervisor_response(
    hass, hass_ws_client, panel, supervisor, monkeypatch, change
):
    supervisor.seed_app()
    entered, release = asyncio.Event(), asyncio.Event()
    installed_info = supervisor.installed_info

    async def delayed_info(slug):
        snapshot = await installed_info(slug)
        if not entered.is_set():
            entered.set()
            await release.wait()
        return snapshot

    monkeypatch.setattr(supervisor, "installed_info", delayed_info)
    other = Panel(await hass_ws_client(), panel.entry)
    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        stale = tasks.create_task(panel.status())
        await entered.wait()
        if change == "remove":
            status = await other.status()
            response = await other.remove(status["target"])
            assert response["success"], response
            assert (await other.finish())["target"] is None
        elif change == "reload":
            assert await hass.config_entries.async_reload(panel.entry.entry_id)
        else:
            assert await hass.config_entries.async_unload(panel.entry.entry_id)
        release.set()
        assert await stale == {"stage": "unavailable", "error": "connection"}

    if change == "unload":
        assert_ws_error(await other.install(), "not_ready")
    else:
        status = await other.status()
        assert status["stage"] == "idle" and status["error"] is None
        assert status["target"] == (f"{OWN}:" if change == "reload" else None)


@pytest.mark.parametrize("arch", ["amd64", "aarch64"])
async def test_install_once_across_tabs(
    hass, hass_ws_client, assist, russian, supervisor, wyoming, arch
):
    supervisor.arch = arch
    supervisor.release_install = asyncio.Event()
    supervisor.installed[PIPER] = app(PIPER, "core")
    english = await assist.create(
        "en-US", tts_engine="tts.original", tts_language="en", tts_voice="original"
    )
    await assist.result(f"{PIPELINE_WS}/set_preferred", pipeline_id=english["id"])
    second_tab = Panel(await hass_ws_client(), assist.entry)
    try:
        await provision(assist)
        async with asyncio.timeout(3):
            await supervisor.install_entered.wait()
        arch_reads = supervisor.arch_reads
        assert (await second_tab.status())["stage"] == "installing"
        repeated = await second_tab.install()
        assert repeated["success"] and repeated["result"]["stage"] == "installing"
        assert_ws_error(await second_tab.remove(OWN), "conflict")
        assert supervisor.arch_reads == arch_reads
        await assist.client.close()
    finally:
        supervisor.release_install.set()
    done = await second_tab.finish()
    (entry,) = wyoming_entries(hass)
    assert entry.state == ConfigEntryState.LOADED
    assert dict(entry.data) == {"host": HOST, "port": wyoming.port}
    assert done["ready"] and done["entity_id"] == tts_entity(hass, entry)
    assert await second_tab.get(russian) == russian
    assert await second_tab.get() == english
    assert assist.entry.options == {}
    assert supervisor.installed[PIPER].state == AddonState.STARTED
    assert [(q.text, q.voice.name) for q in wyoming.requests] == [
        ("Проверка голоса Алисы.", VOICE)
    ]
    await provision(second_tab)
    await second_tab.finish()
    assert wyoming_entries(hass) == [entry]
    assert len(wyoming.requests) == 2
    assert supervisor.mutations == [("repository",), ("install", OWN), ("start", OWN)]


async def test_save_and_voice_operations_do_not_interrupt_each_other(
    hass, hass_ws_client, panel, supervisor, wyoming, monkeypatch
):
    other = Panel(await hass_ws_client(), panel.entry)
    snapshot = await other.result(f"{DOMAIN}/get")
    values = {**music_setup_defaults(), "agent_context": True}
    save = {
        "entry_id": panel.entry.entry_id,
        "revision": snapshot["revision"],
        "action": "music_setup",
        "values": values,
    }

    supervisor.release_install = asyncio.Event()
    try:
        await provision(panel)
        async with asyncio.timeout(3):
            await supervisor.install_entered.wait()
        assert_ws_error(await other.send(f"{DOMAIN}/save", **save), "conflict")
        assert (await other.result(f"{DOMAIN}/get")) == snapshot
    finally:
        supervisor.release_install.set()
    status = await panel.finish()
    assert status["ready"]

    reload_entry = hass.config_entries.async_reload
    reload_entered = asyncio.Event()
    release_reload = asyncio.Event()

    async def hold_reload(entry_id):
        applied = await reload_entry(entry_id)
        reload_entered.set()
        await release_reload.wait()
        return applied

    monkeypatch.setattr(hass.config_entries, "async_reload", hold_reload)
    saving = asyncio.create_task(other.send(f"{DOMAIN}/save", **save))
    try:
        async with asyncio.timeout(3):
            await reload_entered.wait()
        assert_ws_error(await panel.install(), "conflict")
        assert_ws_error(await panel.remove(status["target"]), "conflict")
    finally:
        release_reload.set()
        saved = await saving
    assert saved["success"] and saved["result"]["applied"]
    assert (await panel.remove(status["target"]))["success"]
    assert (await panel.finish())["target"] is None
    assert not wyoming_entries(hass)


async def test_preview_metadata_tracks_installed_app_and_available_voice(
    hass, panel, supervisor, wyoming
):
    supervisor.seed_app()
    wyoming.language = "ru-RU"
    await add_wyoming(hass, wyoming)
    status = await panel.status()
    assert status["ready"] and status["version"] == "1.2.3"
    assert (status["model"], status["language"]) == (VOICE, "ru-RU")
    assert not wyoming.requests

    supervisor.installed[OWN].state = AddonState.STOPPED
    stopped = await panel.status()
    assert stopped["target"] and not stopped["ready"] and "language" not in stopped


async def test_status_rejects_another_model_for_preview(hass, panel, supervisor, wyoming):
    supervisor.seed_app()
    wyoming.voice_id = "ru_RU-other"
    await add_wyoming(hass, wyoming)
    status = await panel.status()
    assert not status["ready"] and status["error"] == "missing_voice"
    assert not wyoming.requests


async def test_remove_preserves_external_alisa_and_unrelated_piper(
    hass, assist, supervisor, wyoming
):
    supervisor.installed[PIPER] = app(PIPER, "core")
    supervisor.installed["local_piper_alisa"] = app("local_piper_alisa", "local")
    async with wyoming_server() as lxc:
        old = await add_wyoming(hass, lxc)
        pipeline = await assist.create(
            "ru", tts_engine=tts_entity(hass, old), tts_language="ru", tts_voice=VOICE
        )
        await provision(assist)
        status = await assist.finish()
        assert status["ready"] and not status["in_use"]
        assert status["entity_id"] != pipeline["tts_engine"]
        assert len(wyoming.requests) == 1 and not lxc.requests
        assert await assist.get(pipeline) == pipeline
        assert (await assist.remove(status["target"]))["success"]
        assert (await assist.finish())["target"] is None
        assert wyoming_entries(hass) == [old]
        assert await assist.get(pipeline) == pipeline
        assert set(supervisor.installed) == {PIPER, "local_piper_alisa"}


async def test_other_saved_voice_blocks_removal_without_showing_alisa_in_use(
    hass, assist, supervisor, wyoming
):
    supervisor.seed_app()
    engine = tts_entity(hass, await add_wyoming(hass, wyoming))
    other = await assist.create(
        "ru", "Other voice", tts_engine=engine, tts_language="ru", tts_voice="ru_RU-other"
    )
    status = await assist.status()
    assert status["ready"] and not status["in_use"]
    assert status["engine_users"] == [other["name"]]
    assert (await assist.remove(status["target"]))["success"]
    blocked = await assist.finish("in_use")
    assert not blocked["in_use"] and not supervisor.mutations
    assert await assist.get(other) == other

    await assist.create("ru", "Default", tts_engine=engine, tts_language="ru")
    await assist.create("ru", "Explicit", tts_engine=engine, tts_language="ru", tts_voice=VOICE)
    status = await assist.status()
    assert set(status["in_use"]) == {"Default", "Explicit"}
    assert set(status["engine_users"]) == {"Default", "Explicit", other["name"]}


async def test_app_blocks_remove_until_manual_switch(
    hass, assist, russian, supervisor, wyoming
):
    supervisor.seed_app()
    await provision(assist)
    await assist.finish()
    (entry,) = wyoming_entries(hass)
    er.async_get(hass).async_update_entity(tts_entity(hass, entry), new_entity_id="tts.other")
    await hass.async_block_till_done()
    before = await assist.status()
    assert before["ready"] and not before["in_use"]
    changed = {**russian, "tts_engine": "tts.other", "tts_language": "ru", "tts_voice": VOICE}
    await assist.update(russian, tts_engine="tts.other", tts_language="ru", tts_voice=VOICE)
    other = await assist.create("en", "Other", tts_engine="tts.other", tts_language="ru")
    assert (await assist.remove(before["target"]))["success"]
    blocked = await assist.finish("in_use")
    assert set(blocked["in_use"]) == {russian["name"], "Other"}
    assert not supervisor.mutations and wyoming_entries(hass) == [entry]
    assert await assist.get(russian) == changed
    await assist.update(russian)
    assert (await assist.status())["in_use"] == ["Other"]
    await assist.update(other, tts_engine=None, tts_language=None)
    assert (await assist.remove(before["target"]))["success"]
    assert (await assist.finish())["target"] is None
    assert supervisor.mutations == [("uninstall", OWN)]
    assert not wyoming_entries(hass)
    assert await assist.get(russian) == russian


async def test_uppercase_wyoming_hostname_protects_manual_connection(
    hass, assist, russian, supervisor, wyoming
):
    supervisor.seed_app()
    supervisor.installed[OWN].hostname = "localhost"
    manual = await add_wyoming(hass, wyoming)
    hass.config_entries.async_update_entry(manual, data={**manual.data, "host": "LOCALHOST"})
    pipeline = await assist.update(
        russian, tts_engine=tts_entity(hass, manual), tts_language="ru"
    )
    status = await assist.status()
    assert status["engine_users"] == [russian["name"]]
    assert (await assist.remove(status["target"]))["success"]
    await assist.finish("in_use")
    assert supervisor.mutations == []

    await assist.update(pipeline, tts_engine=None, tts_language=None)
    assert (await assist.remove(status["target"]))["success"]
    assert (await assist.finish())["target"] is None
    assert supervisor.mutations == [("uninstall", OWN)]
    assert wyoming_entries(hass) == [manual]


async def test_assignment_during_supervisor_recheck_blocks_uninstall(
    hass, hass_ws_client, assist, russian, supervisor, wyoming, monkeypatch
):
    await provision(assist)
    status = await assist.finish()
    (connection,) = wyoming_entries(hass)
    addon_info = supervisor.installed_info
    rechecking = asyncio.Event()
    release = asyncio.Event()
    reads = 0

    async def hold_final_check(slug):
        nonlocal reads
        reads += 1
        if reads == 2:
            rechecking.set()
            await release.wait()
        return await addon_info(slug)

    monkeypatch.setattr(supervisor, "installed_info", hold_final_check)
    admin = Panel(await hass_ws_client(), assist.entry)
    try:
        assert (await assist.remove(status["target"]))["success"]
        async with asyncio.timeout(3):
            await rechecking.wait()
            await admin.update(russian, tts_engine=status["entity_id"], tts_language="ru")
    finally:
        release.set()

    blocked = await assist.finish("in_use")
    assert blocked["engine_users"] == [russian["name"]]
    assert ("uninstall", OWN) not in supervisor.mutations
    assert OWN in supervisor.installed and wyoming_entries(hass) == [connection]


async def test_reconnect_and_remove_preserves_manually_added_connection(
    hass, panel, supervisor, wyoming
):
    supervisor.repositories = [repository("https://GITHUB.COM/morvex885/PULSAR.git/")]
    supervisor.installed[OWN] = app(OWN, REPO, AddonState.STOPPED)
    supervisor.starting = True
    entry = await add_wyoming(hass, wyoming)
    registry = er.async_get(hass)
    registry.async_update_entity(tts_entity(hass, entry), name="My Piper")
    assert not (await panel.status())["ready"]
    await provision(panel)
    status = await panel.finish()
    assert status["ready"]
    assert registry.async_get(tts_entity(hass, entry)).name == "My Piper"
    assert (await panel.remove(status["target"]))["success"]
    assert (await panel.finish())["target"] is None
    assert wyoming_entries(hass) == [entry]
    assert supervisor.mutations == [("start", OWN), ("uninstall", OWN)]


async def test_duplicate_created_during_wyoming_flow_preserves_manual_connection(
    hass, panel, supervisor, wyoming, monkeypatch
):
    supervisor.seed_app()
    entries = hass.config_entries
    init = entries.flow.async_init
    manual = MockConfigEntry(
        domain="wyoming", title="Manual Alisa", data={"host": HOST, "port": wyoming.port}
    )

    async def overlap(handler, **kwargs):
        result = await init(handler, **kwargs)
        if handler == "wyoming" and result["type"] is FlowResultType.CREATE_ENTRY:
            manual.add_to_hass(hass)
            assert await entries.async_setup(manual.entry_id)
        return result

    monkeypatch.setattr(entries.flow, "async_init", overlap)
    await provision(panel)
    status = await panel.finish()
    assert status["ready"] and status["entity_id"] == tts_entity(hass, manual)
    assert wyoming_entries(hass) == [manual]
    assert (await panel.remove(status["target"]))["success"]
    assert (await panel.finish())["target"] is None
    assert wyoming_entries(hass) == [manual]


async def test_forged_target_cannot_remove_local_app_or_wyoming(
    hass, panel, supervisor, wyoming
):
    supervisor.installed[LOCAL] = app(LOCAL, "local")
    entry = await add_wyoming(hass, wyoming)
    assert (await panel.remove(f"{LOCAL}:{entry.entry_id}"))["success"]
    assert (await panel.finish("conflict"))["target"] is None
    assert not supervisor.mutations and wyoming_entries(hass) == [entry]


async def test_stale_removal_cannot_delete_replacement(hass, panel, supervisor, wyoming):
    supervisor.seed_app()
    await provision(panel)
    target = (await panel.finish())["target"]
    (first,) = wyoming_entries(hass)
    await hass.config_entries.async_remove(first.entry_id)
    replacement = await add_wyoming(hass, wyoming)
    assert (await panel.remove(target))["success"]
    await panel.finish("conflict")
    assert not supervisor.mutations and wyoming_entries(hass) == [replacement]
    current = await panel.status()
    assert (await panel.remove(current["target"]))["success"]
    assert (await panel.finish())["target"] is None
    assert wyoming_entries(hass) == [replacement]


async def test_retry_remove_after_supervisor_failure(hass, panel, supervisor, wyoming):
    await provision(panel)
    status = await panel.finish()
    supervisor.fault = "uninstall"
    assert (await panel.remove(status["target"]))["success"]
    pending = await panel.finish("removing")
    assert pending["target"] == status["target"] and pending["ready"]
    supervisor.fault = None
    assert (await panel.remove(pending["target"]))["success"]
    assert (await panel.finish())["target"] is None
    assert not supervisor.installed and not wyoming_entries(hass)


@pytest.mark.parametrize("changed", [None, "replacement", "endpoint"])
async def test_reload_can_finish_interrupted_removal(
    hass, panel, supervisor, wyoming, monkeypatch, changed
):
    await provision(panel)
    status = await panel.finish()
    (connection,) = wyoming_entries(hass)
    uninstall = supervisor.uninstall
    awaiting_response = asyncio.Event()

    async def lost_response(slug, options):
        await uninstall(slug, options)
        awaiting_response.set()
        await asyncio.Future()

    monkeypatch.setattr(supervisor, "uninstall", lost_response)
    assert (await panel.remove(status["target"]))["success"]
    async with asyncio.timeout(3):
        await awaiting_response.wait()
        assert await hass.config_entries.async_reload(panel.entry.entry_id)

    entries = hass.config_entries
    if changed == "replacement":
        await entries.async_remove(connection.entry_id)
        connection = await add_wyoming(hass, wyoming)
    elif changed == "endpoint":
        entries.async_update_entry(connection, data={**connection.data, "host": "localhost"})

    pending = await panel.status()
    assert not pending["ready"]
    assert pending["target"] == (None if changed else status["target"])
    assert (await panel.remove(status["target"]))["success"]
    assert (await panel.finish("conflict" if changed else None))["target"] is None
    assert wyoming_entries(hass) == ([connection] if changed else [])
    assert supervisor.mutations.count(("uninstall", OWN)) == 1


@pytest.mark.parametrize("fault", [None, "repository_timeout"])
async def test_repository_branch_is_not_source_and_stale_index_is_reloaded(
    assist, russian, supervisor, wyoming, fault
):
    supervisor.fault = fault
    supervisor.indexed = False
    supervisor.repositories = [repository(f"{URL}#experimental", "experimental")]
    await provision(assist)
    await assist.finish()
    assert supervisor.mutations == [
        ("repository",),
        ("reload",),
        ("install", OWN),
        ("start", OWN),
    ]
    assert await assist.get(russian) == russian


@pytest.mark.parametrize("reason", ["ambiguous_repository", "foreign_app"])
async def test_repository_or_app_ownership_conflict(
    assist, russian, supervisor, reason
):
    supervisor.repositories = [repository()]
    if reason == "ambiguous_repository":
        supervisor.repositories.append(repository(URL.lower(), "duplicate"))
    else:
        supervisor.installed[OWN] = app(OWN, "foreign")
    await provision(assist)
    await assist.finish("conflict")
    assert supervisor.mutations == [] and await assist.get(russian) == russian


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        ("repository", "repository"),
        ("index", "installing"),
        ("availability", "installing"),
        ("start", "starting"),
        ("startup_error", "starting"),
    ],
)
async def test_supervisor_failure_leaves_pipeline_unchanged(
    hass, assist, russian, supervisor, fault, error
):
    supervisor.fault = fault
    if fault == "index":
        supervisor.indexed = False
    await provision(assist)
    await assist.finish(error)
    assert await assist.get(russian) == russian and wyoming_entries(hass) == []
    assert supervisor.mutations.count(("start", OWN)) <= 1
    if fault == "index":
        assert supervisor.mutations == [("repository",), ("reload",)]


@pytest.mark.parametrize("condition", ["disabled", "unloaded", "ambiguous"])
async def test_matching_unusable_wyoming_is_not_duplicated(
    hass, assist, russian, supervisor, wyoming, condition
):
    supervisor.seed_app()
    if condition == "disabled":
        original = await add_wyoming(hass, wyoming)
        await hass.config_entries.async_set_disabled_by(
            original.entry_id, ConfigEntryDisabler.USER
        )
    else:
        if condition == "ambiguous":
            await add_wyoming(hass, wyoming)
        unloaded = MockConfigEntry(
            domain="wyoming", data={"host": HOST, "port": wyoming.port}
        )
        unloaded.add_to_hass(hass)
    entries = wyoming_entries(hass)
    await provision(assist)
    await assist.finish("conflict" if condition == "ambiguous" else "connecting")
    assert wyoming_entries(hass) == entries and await assist.get(russian) == russian
    assert supervisor.mutations == [] and not wyoming.requests


@pytest.mark.parametrize(
    ("condition", "error"),
    [
        ("foreign_voice", "missing_voice"),
        ("english_voice", "missing_voice"),
        ("empty", "testing"),
        ("silent", "testing"),
        ("wrong_rate", "testing"),
        ("stereo", "testing"),
        ("eight_bit", "testing"),
        ("flow_abort", "connecting"),
        ("timeout", "connecting"),
    ],
)
async def test_app_validation_failure_never_falls_back(
    hass, assist, russian, supervisor, wyoming, monkeypatch, condition, error
):
    supervisor.seed_app()
    if condition == "foreign_voice":
        wyoming.voice_id = "ru_RU-someone-else"
    elif condition == "english_voice":
        wyoming.language = "en-US"
    elif condition == "empty":
        wyoming.pcm = b""
    elif condition == "silent":
        wyoming.pcm = b"\0\0" * 80
    elif condition == "wrong_rate":
        wyoming.rate = 16000
    elif condition == "stereo":
        wyoming.channels = 2
    elif condition == "eight_bit":
        wyoming.width = 1
    elif condition == "flow_abort":
        wyoming.reject_flow = True
    elif condition == "timeout":
        # Занимаем порт без listen, чтобы другой процесс не смог ответить на проверку.
        socket_without_listener = socket.socket()
        socket_without_listener.bind((HOST, 0))
        monkeypatch.setattr(voice, "PORT", socket_without_listener.getsockname()[1])
        monkeypatch.setattr(voice, "READY_TIMEOUT", 0.05)
    try:
        await provision(assist)
        await assist.finish(error)
        assert await assist.get(russian) == russian and supervisor.mutations == []
        assert not hass.config_entries.flow.async_progress_by_handler("wyoming")
        if error != "testing":
            assert wyoming_entries(hass) == []
    finally:
        if condition == "timeout":
            socket_without_listener.close()


async def test_retry_after_image_unavailable_reuses_repository(
    hass, assist, russian, supervisor, wyoming
):
    supervisor.fault = "install"
    await provision(assist)
    await assist.finish("installing")
    assert await assist.get(russian) == russian and not wyoming_entries(hass)

    supervisor.fault = None
    await provision(assist)
    await assist.finish()
    assert await assist.get(russian) == russian
    assert supervisor.mutations == [
        ("repository",),
        ("install", OWN),
        ("install", OWN),
        ("start", OWN),
    ]


async def test_retry_resumes_from_installed_app_and_connection(
    hass, assist, russian, supervisor, wyoming
):
    supervisor.fault = "startup_error"
    await provision(assist)
    await assist.finish("starting")
    supervisor.fault = None
    pcm = wyoming.pcm
    wyoming.pcm = b""
    await provision(assist)
    await assist.finish("testing")
    (entry,) = wyoming_entries(hass)
    wyoming.pcm = pcm
    await provision(assist)
    await assist.finish()
    assert wyoming_entries(hass) == [entry]
    assert await assist.get(russian) == russian
    assert supervisor.mutations == [
        ("repository",),
        ("install", OWN),
        ("start", OWN),
        ("start", OWN),
    ]


async def test_reload_preserves_failed_synthesis_until_successful_repair(
    hass, panel, supervisor, wyoming
):
    supervisor.seed_app()
    pcm, wyoming.pcm = wyoming.pcm, b""
    await provision(panel)
    failed = await panel.finish("testing")
    assert not failed["ready"]

    assert await hass.config_entries.async_reload(panel.entry.entry_id)
    offline = await panel.status()
    assert offline["target"] == failed["target"]
    assert not offline["ready"] and offline["error"] == "testing"

    wyoming.pcm = pcm
    await provision(panel)
    assert (await panel.finish())["ready"]
    assert await hass.config_entries.async_reload(panel.entry.entry_id)
    assert (await panel.status())["ready"]
    assert len(wyoming.requests) == 2 and supervisor.mutations == []


async def test_failed_synthesis_does_not_mark_a_replacement_wyoming_entry_unready(
    hass, panel, supervisor, wyoming
):
    supervisor.seed_app()
    pcm, wyoming.pcm = wyoming.pcm, b""
    await provision(panel)
    failed = await panel.finish("testing")
    (original,) = wyoming_entries(hass)
    await hass.config_entries.async_remove(original.entry_id)
    wyoming.pcm = pcm
    replacement = await add_wyoming(hass, wyoming)
    assert await hass.config_entries.async_reload(panel.entry.entry_id)

    current = await panel.status()
    assert current["error"] is None and current["ready"]
    assert current["target"] != failed["target"]
    assert current["entity_id"] == tts_entity(hass, replacement)


async def test_admin_can_change_assistant_during_installation(
    hass, hass_ws_client, assist, russian, supervisor, wyoming
):
    supervisor.seed_app()
    wyoming.release_synth = asyncio.Event()
    alternate = {
        "tts_engine": "tts.another",
        "tts_language": "ru",
        "tts_voice": "another",
    }
    try:
        await provision(assist)
        async with asyncio.timeout(3):
            await wyoming.synth_entered.wait()
        admin = Panel(await hass_ws_client(), assist.entry)
        await admin.update(russian, **alternate)
    finally:
        wyoming.release_synth.set()
    await assist.finish()
    assert await assist.get(russian) == {**russian, **alternate}
    assert len(wyoming_entries(hass)) == 1
    assert supervisor.mutations == []


async def test_unloading_cancels_and_reload_can_retry(
    hass, assist, russian, supervisor, wyoming
):
    supervisor.release_install = asyncio.Event()
    try:
        await provision(assist)
        async with asyncio.timeout(3):
            await supervisor.install_entered.wait()
            await hass.config_entries.async_reload(assist.entry.entry_id)
            await supervisor.install_cancelled.wait()
        assert await assist.get(russian) == russian
    finally:
        supervisor.release_install.set()
    await provision(assist)
    await assist.finish()
    assert supervisor.mutations == [
        ("repository",),
        ("install", OWN),
        ("install", OWN),
        ("start", OWN),
    ]


async def test_english_assistant_still_runs_with_original_voice(
    hass,
    assist,
    russian,
    supervisor,
    wyoming,
):
    hass.config.language = "en"
    supervisor.seed_app()
    async with wyoming_server(
        language="en", voice_id="original", name="English test"
    ) as english_peer:
        engine = tts_entity(hass, await add_wyoming(hass, english_peer))
        english = await assist.create(
            "en-US", tts_engine=engine, tts_language="en", tts_voice="original"
        )
        await assist.result(f"{PIPELINE_WS}/set_preferred", pipeline_id=english["id"])
        await provision(assist)
        await assist.finish()
        assert await assist.get() == english
        await assist.client.send_json_auto_id(
            {
                "type": "assist_pipeline/run",
                "pipeline": english["id"],
                "start_stage": "intent",
                "end_stage": "tts",
                "input": {"text": "What time is it?"},
            }
        )
        assert (await assist.client.receive_json())["success"]
        events = {}
        async with asyncio.timeout(5):
            while "run-end" not in events:
                event = (await assist.client.receive_json())["event"]
                assert event["type"] != "error", event
                events[event["type"]] = event.get("data", {})
        tts_start = events["tts-start"]
        assert (tts_start["engine"], tts_start["voice"]) == (engine, "original")
        assert tts_start["tts_input"] and tts_start["tts_input"].isascii()
        assert events["tts-end"]["tts_output"]["url"]
