"""Панель, разрешения и настройки через настоящий WebSocket Home Assistant."""

import asyncio
from datetime import datetime
import json
import logging
from pathlib import Path
import re
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

from freezegun import freeze_time
import pytest
import yaml
from homeassistant.components import conversation
from homeassistant.components.assist_pipeline.models import Pipeline
from homeassistant.components.assist_pipeline.pipeline import (
    KEY_ASSIST_PIPELINE,
    async_get_pipeline,
)
from homeassistant.components.homeassistant import exposed_entities
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.script.config import SCRIPT_ENTITY_SCHEMA
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_LLM_HASS_API, STATE_UNAVAILABLE
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.helpers.script import Script
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pulsar import language
from custom_components.pulsar.const import DOMAIN, NOTIFIED_VERSION, entity_id
from custom_components.pulsar.music_panel import validate_profile_music
from custom_components.pulsar.settings import music_setup_defaults
from custom_components.pulsar.speaker_api import SpeakerError


async def request(client, command, **values):
    await client.send_json_auto_id({"type": command, **values})
    return await client.receive_json()


async def result(client, command, **values):
    response = await request(client, command, **values)
    assert response["success"], response
    return response["result"]


async def get(client, **values):
    return await result(client, f"{DOMAIN}/get", **values)


async def agent_guide(client, entry, skill, language="en"):
    return await result(
        client, f"{DOMAIN}/agent_guide", entry_id=entry.entry_id,
        skill=skill, language=language,
    )


async def save(client, snapshot, action, **values):
    return await result(
        client, f"{DOMAIN}/save", **save_message(snapshot, action, values)
    )


def save_message(snapshot, action, values):
    return {
        "entry_id": snapshot["entry_id"],
        "revision": snapshot["revision"],
        "action": action,
        "values": values,
    }


async def applied(client, snapshot, action, **values):
    response = await save(client, snapshot, action, **values)
    assert response.get("applied") is True, response
    return response["snapshot"]


def assert_ws_error(response, code):
    assert response["success"] is False, response
    assert response["error"]["code"] == code


@pytest.fixture
async def panel(hass, hass_ws_client):
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry, await hass_ws_client()


async def test_panel_locale_can_exist_without_assist_pack(
    hass, hass_ws_client, monkeypatch, tmp_path
):
    from homeassistant.components.persistent_notification.helpers import (
        _async_get_or_create_notifications,
    )

    locale = "qaa"
    integration = await async_get_integration(hass, DOMAIN)
    english = (integration.file_path / "translations" / "en.json").read_text(encoding="utf-8")
    translations = tmp_path / "translations"
    translations.mkdir()
    (translations / "en.json").write_text(english, encoding="utf-8")
    (translations / "ru.json").write_text("{ invalid JSON", encoding="utf-8")
    resource = json.loads(english)
    resource["panel"].update(
        title_music_setup="Musique",
        translations_failed="Traductions indisponibles.",
        retry="Réessayer",
        version_notice="Version {version}. [Réglages]({settings_url}) · [Notes]({release_url})",
    )
    resource["panel"]["messages"]["entry_mismatch"] = "La configuration ne correspond pas."
    (translations / f"{locale}.json").write_text(json.dumps(resource), encoding="utf-8")
    monkeypatch.setattr(language, "_TRANSLATIONS", translations)
    monkeypatch.setattr(integration, "file_path", tmp_path)

    entry = MockConfigEntry(domain=DOMAIN, data={NOTIFIED_VERSION: "0.0.1"})
    entry.add_to_hass(hass)
    hass.config.language = "QAA_test"
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client()
    menu = await result(
        client, "frontend/get_translations", category="panel", integration=[DOMAIN],
        language=locale,
    )
    assert menu["resources"][f"component.{DOMAIN}.panel.title_music_setup"] == "Musique"

    config = (await result(client, "get_panels"))[DOMAIN]["config"]
    assert config["translation_errors"][locale] == ["Traductions indisponibles.", "Réessayer"]
    assert locale not in config["languages"]
    preview = await result(
        client, f"{DOMAIN}/preview", entry_id=entry.entry_id,
        language="en", skill="currency",
        source="{% if language == 'en' %}{{ sentence }} {{ answer }}{% endif %}",
    )
    assert preview["text"] == "What's the exchange rate for dollars? One dollar is 90 rubles."

    error = await request(client, f"{DOMAIN}/get", entry_id="missing")
    assert_ws_error(error, "conflict")
    assert error["error"]["message"] == "La configuration ne correspond pas."
    hass.config.language = "RU_ru"
    error = await request(client, f"{DOMAIN}/get", entry_id="missing")
    assert_ws_error(error, "conflict")
    assert error["error"]["message"] == "Entry mismatch"

    notice_id = f"{DOMAIN}_update_{integration.version}"
    notices = _async_get_or_create_notifications(hass)
    notice = notices[notice_id]
    assert f"Version {integration.version}. [Réglages](/pulsar)" in notice["message"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert notices == {notice_id: notice}


async def test_panel_catalog_requires_english(hass, monkeypatch, tmp_path):
    monkeypatch.setattr(language, "_TRANSLATIONS", tmp_path)
    with pytest.raises(RuntimeError, match=r"required Pulsar catalog: .*en\.json"):
        await language.async_load_messages(hass)


async def test_panel_is_only_accessible_to_admins(
    panel, hass_ws_client, hass_read_only_access_token
):
    entry, admin = panel
    registered = (await result(admin, "get_panels"))["pulsar"]
    assert registered["config_panel_domain"] == DOMAIN
    assert registered["require_admin"] is True
    assert not registered["title"]
    snapshot = await get(admin, entry_id=entry.entry_id)
    assert set(snapshot) == {"entry_id", "revision", "settings", "choices"}
    assert snapshot["entry_id"] == entry.entry_id
    assert not any(snapshot["settings"][skill] for skill in ("weather", "currency"))
    assert snapshot["settings"]["weather_cities"] is False
    assert snapshot["settings"]["music_setup"] is None
    assert snapshot["settings"]["responses"] == {}
    assert {
        "music", "music_llm", "stations", "presets", "default_preset", "visual_feedback",
    }.isdisjoint(snapshot["settings"])
    assert snapshot["choices"]["profile_devices"] == []
    assert await get(admin) == snapshot

    viewer = await hass_ws_client(access_token=hass_read_only_access_token)
    assert "pulsar" not in await result(viewer, "get_panels")
    for command, values in (
        ("get", {"entry_id": entry.entry_id}),
        ("save", save_message(snapshot, "music_setup", music_setup_defaults())),
        ("voice_status", {"entry_id": entry.entry_id}),
        ("music_status", {"entry_id": entry.entry_id}),
        ("speaker_status", {"entry_id": entry.entry_id}),
        (
            "speaker_change",
            {"entry_id": entry.entry_id, "revision": 0, "action": "defaults",
             "values": {"share_default": True, "llm_enabled": True}},
        ),
        (
            "speaker_token",
            {"entry_id": entry.entry_id, "revision": 0, "profile_id": "a" * 32, "token": "test-secret"},
        ),
        ("agent_guide", {"entry_id": entry.entry_id, "skill": "weather", "language": "en"}),
        ("assistant_profile_preview", {"entry_id": entry.entry_id, "language": "ru", "voice": True}),
        (
            "music_playlists",
            {"entry_id": entry.entry_id, "server": "unknown", "search": "", "offset": 0},
        ),
        ("voice_install", {"entry_id": entry.entry_id}),
        ("voice_remove", {"entry_id": entry.entry_id, "target": "other"}),
        (
            "preview",
            {
                "entry_id": entry.entry_id,
                "skill": "weather",
                "language": "ru",
                "source": "",
            },
        ),
    ):
        assert_ws_error(
            await request(viewer, f"{DOMAIN}/{command}", **values), "unauthorized"
        )
    assert await get(admin) == snapshot
    assert entry.options == {}


async def test_speaker_panel_rejects_stale_and_open_forms(panel, hass_ws_client):
    entry, client = panel
    other = await hass_ws_client()
    entry_id = entry.entry_id
    initial = await result(client, f"{DOMAIN}/speaker_status", entry_id=entry_id)
    assert initial["share_default"] is True
    assert initial["llm_enabled"] is False
    assert initial["profiles"] == []

    async def change(ws, revision, action="defaults", **values):
        return await request(ws, f"{DOMAIN}/speaker_change", entry_id=entry_id,
                             revision=revision, action=action, values=values)

    for action, values in (
        ("defaults", {"share_default": True, "llm_enabled": True, "embedding": [0.2]}),
        ("begin", {"station": "speaker", "name": "Eva", "replace_id": "a" * 32}),
        ("cancel", {"station": "speaker"}),
        ("cancel", {"station": "speaker", "session": 1}),
        ("delete", {"id": "a" * 32, "profile_revision": 2}),
        ("delete_conflict", {"id": "a" * 32, "name": "Eva"}),
        ("delete_conflict", {"id": "a" * 32, "name": "Eva", "profile_revision": True}),
        ("music", {"id": "a" * 32, "music": {"token": "test-secret"}}),
        ("sharing", {"id": "a" * 32, "sharing": "all"}),
    ):
        assert_ws_error(await change(client, initial["revision"], action, **values), "invalid_format")
    assert_ws_error(
        await change(client, True, share_default=True, llm_enabled=True), "invalid_format"
    )
    assert await result(client, f"{DOMAIN}/speaker_status", entry_id=entry_id) == initial

    updated = await change(client, initial["revision"], share_default=False, llm_enabled=False)
    assert updated["success"]
    assert updated["result"]["share_default"] is False
    assert updated["result"]["revision"] != initial["revision"]
    assert_ws_error(
        await change(other, initial["revision"], share_default=True, llm_enabled=True), "conflict"
    )
    assert await result(other, f"{DOMAIN}/speaker_status", entry_id=entry_id) == updated["result"]
    assert entry.options == {}


@pytest.mark.parametrize(("locale", "action", "code", "text"), [
    ("en", "cancel", "already_saved", "The voice profile was already saved and could not be canceled."),
    ("ru", "cancel", "already_saved", "Голосовой профиль уже сохранён. Отменить запись не удалось."),
    ("en", "begin", "unsupported", "This speaker does not support voice profiles."),
    ("ru", "begin", "unsupported", "Эта станция не поддерживает голосовые профили."),
])
async def test_speaker_panel_reports_enrollment_errors(hass, panel, locale, action, code, text):
    entry, client = panel
    hass.config.language = locale
    registry = entry.runtime_data["speakers"]
    values = {"station": "speaker"}
    if action == "cancel":
        values["session"] = "a" * 32
    with patch.object(registry, "_station"), patch.object(
        registry.dialog, action, side_effect=SpeakerError(code),
    ):
        response = await request(
            client, f"{DOMAIN}/speaker_change", entry_id=entry.entry_id,
            revision=registry.revision, action=action, values=values,
        )
    assert_ws_error(response, code)
    assert response["error"]["message"] == text


async def test_speaker_token_errors_and_voice_status_do_not_expose_private_data(
    panel, hass_ws_client, caplog,
):
    entry, _ = panel
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.websocket_api.http.connection")
    client = await hass_ws_client()
    key = "a" * 32
    speakers = entry.runtime_data["speakers"]
    speakers.profiles[key] = {
        "origin": "offline-device", "name": "Eva", "revision": 1,
        "space": "b" * 64, "sharing": "always", "targets": [], "music": {},
        "embedding": [1.0, *([0.0] * 511)],
    }
    initial = await result(client, f"{DOMAIN}/speaker_status", entry_id=entry.entry_id)
    assert initial["profiles"][0]["name"] == "Eva"
    logger = logging.getLogger("homeassistant.components.websocket_api.http.connection")
    frame = json.dumps(initial, separators=(",", ":")).encode()
    logger.error("%s queue full (%s): %s", "test", 42, frame)
    logger.debug("Already closed: %s", frame)
    assert "test queue full (42): [pulsar/speaker_status]" in caplog.text
    assert "Already closed: [pulsar/speaker_status]" in caplog.text
    assert "Eva" not in caplog.text
    assert "embedding" not in json.dumps(initial)
    assert initial["profiles"][0]["linked"] is False

    token = "not-a-real-token-private-to-the-request"

    async def send(revision=initial["revision"], **values):
        return await request(client, f"{DOMAIN}/speaker_token", entry_id=entry.entry_id,
                             revision=revision, profile_id=key, **values)

    assert_ws_error(await send(), "invalid_format")  # Explicit null is required to unlink.
    assert_ws_error(await send(token=""), "invalid_format")
    failed = await send(token=token)
    assert_ws_error(failed, "invalid")
    assert token not in json.dumps(failed)
    assert "pulsar/speaker_token" in caplog.text
    assert token not in caplog.text
    updated = await result(
        client, f"{DOMAIN}/speaker_change", entry_id=entry.entry_id,
        revision=initial["revision"], action="defaults",
        values={"share_default": False, "llm_enabled": True},
    )
    stale = await send(token=token)
    assert_ws_error(stale, "conflict")
    assert token not in json.dumps(stale) and token not in caplog.text
    removed = await send(revision=updated["revision"], token=None)
    assert removed["success"]
    assert removed["result"]["profiles"][0]["linked"] is False
    assert "embedding" not in json.dumps(removed)
    assert token not in json.dumps(removed)


async def test_panel_rejects_missing_foreign_disabled_and_replaced_entries(
    hass, hass_ws_client
):
    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client()
    assert_ws_error(await request(client, f"{DOMAIN}/get"), "not_found")
    assert_ws_error(
        await request(
            client, f"{DOMAIN}/agent_guide", entry_id="missing", skill="weather",
            language="en",
        ),
        "not_found",
    )

    disabled = MockConfigEntry(domain=DOMAIN, disabled_by=ConfigEntryDisabler.USER)
    disabled.add_to_hass(hass)
    assert_ws_error(
        await request(client, f"{DOMAIN}/get", entry_id=disabled.entry_id), "not_ready"
    )
    await hass.config_entries.async_remove(disabled.entry_id)

    foreign = MockConfigEntry(domain="light")
    foreign.add_to_hass(hass)
    original = MockConfigEntry(domain=DOMAIN)
    original.add_to_hass(hass)
    assert await hass.config_entries.async_setup(original.entry_id)
    snapshot = await get(client)
    assert_ws_error(
        await request(client, f"{DOMAIN}/get", entry_id=foreign.entry_id), "not_found"
    )
    assert_ws_error(
        await request(
            client, f"{DOMAIN}/agent_guide", entry_id=foreign.entry_id, skill="currency",
            language="ru",
        ),
        "not_found",
    )
    await hass.config_entries.async_remove(original.entry_id)
    assert_ws_error(
        await request(client, f"{DOMAIN}/get", entry_id=original.entry_id), "not_found"
    )

    replacement = MockConfigEntry(domain=DOMAIN)
    replacement.add_to_hass(hass)
    assert await hass.config_entries.async_setup(replacement.entry_id)
    assert_ws_error(
        await request(client, f"{DOMAIN}/get", entry_id=original.entry_id), "conflict"
    )
    stale = save_message(snapshot, "music_setup", music_setup_defaults())
    assert_ws_error(await request(client, f"{DOMAIN}/save", **stale), "conflict")
    assert replacement.options == {}


async def test_revision_and_reload_contract(hass, panel, hass_ws_client):
    entry, client = panel
    other = await hass_ws_client()
    before = await get(client)
    stale = await get(other)
    hass.config_entries.async_update_entry(entry, data={NOTIFIED_VERSION: "0.0.0"})
    assert (await get(other))["revision"] == stale["revision"]

    enabled = {**music_setup_defaults(), "agent_context": True}
    disabled = {**enabled, "enabled": False}
    config_entries = hass.config_entries
    with patch.object(
        config_entries, "async_reload", wraps=config_entries.async_reload
    ) as reload_entry:
        current = await applied(client, before, "music_setup", **enabled)
        assert current["settings"]["music_setup"] == enabled
        assert current["revision"] != stale["revision"]
        stale_change = save_message(stale, "music_setup", disabled)
        assert_ws_error(
            await request(other, f"{DOMAIN}/save", **stale_change), "conflict"
        )
        assert await get(other) == current
        assert await applied(client, current, "music_setup", **enabled) == current
        reload_entry.assert_awaited_once_with(entry.entry_id)

    with patch.object(
        config_entries, "async_reload", return_value=False
    ) as reload_entry:
        saved = await save(client, current, "music_setup", **disabled)
        reload_entry.assert_awaited_once_with(entry.entry_id)
    assert saved["applied"] is False
    assert saved["snapshot"]["settings"]["music_setup"] == disabled
    assert saved["snapshot"]["revision"] != current["revision"]
    assert entry.options == {"music_setup": disabled}
    assert await get(other) == saved["snapshot"]


@pytest.mark.parametrize("upgrade", [False, True])
async def test_assistant_profile_defaults_and_overrides(hass, hass_ws_client, upgrade):
    registry = er.async_get(hass)
    cloud = registry.async_get_or_create("conversation", "open_router", "cloud")
    local = registry.async_get_or_create("conversation", "ollama", "local")
    legacy = {"music_setup": music_setup_defaults(), "llm_agent": cloud.id} if upgrade else {}
    entry = MockConfigEntry(domain=DOMAIN, options=legacy)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client, other = await hass_ws_client(), await hass_ws_client()
    action = "assistant_profile"
    original = await get(client)
    defaults = {"default_mode": "satellites", "agents": {}}
    assert original["settings"][action] == defaults
    assert entry.options == legacy
    choices = {row["id"]: row for row in original["choices"]["llm_agent"]}
    assert choices[local.id]["platform"] == "ollama"
    assert choices[cloud.id]["assist"] is None
    stale = save_message(await get(other), action, defaults)
    current = await applied(client, original, action, default_mode="off", agents={})
    assert_ws_error(await request(other, f"{DOMAIN}/save", **stale), "conflict")
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert (await get(other))["settings"][action] == {"default_mode": "off", "agents": {}}
    overrides = {cloud.id: "off", local.id: "rules"}
    for mode in ("satellites", "pulsar", "rules", "voice", "voice_all", "off"):
        current = await applied(client, current, action, default_mode=mode, agents=overrides)
        assert current["settings"][action] == {"default_mode": mode, "agents": overrides}
    current = await applied(client, current, action, default_mode="satellites", agents={local.id: "rules"})
    assert entry.options[action]["agents"] == {local.id: "rules"}
    current = await applied(client, current, action, **defaults)
    assert entry.options == legacy
    with patch.object(hass.config_entries, "async_reload") as reload_entry:
        assert await applied(client, current, action, **defaults) == current
        reload_entry.assert_not_called()


async def test_assistant_profile_registry_only(hass, hass_ws_client):
    registry = er.async_get(hass)
    agent = registry.async_get_or_create("conversation", "other", "custom")
    sensor = registry.async_get_or_create("sensor", "other", "state")
    builtin = registry.async_get_or_create(
        "conversation", "conversation", "builtin",
        suggested_object_id=conversation.HOME_ASSISTANT_AGENT.split(".")[1],
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client()
    hass.states.async_set("conversation.unregistered", "ok")
    current = await get(client)
    action = "assistant_profile"
    assert {row["id"] for row in current["choices"]["llm_agent"] if "platform" in row} == {agent.id}
    for key in ("missing", sensor.id, builtin.id, agent.entity_id, "conversation.unregistered"):
        response = await save(client, current, action, default_mode="satellites", agents={key: "off"})
        assert response["errors"] == {"agents": "invalid_entity"}
    current = await applied(client, current, action, default_mode="satellites", agents={agent.id: "voice"})
    registry.async_update_entity(agent.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    for mode in ("off", "pulsar"):
        current = await applied(client, current, action, default_mode=mode, agents={agent.id: "voice"})
        assert current["settings"][action]["agents"] == {agent.id: "voice"}
        invalid = await save(client, current, action, default_mode=mode, agents={agent.id: "voice_all"})
        assert invalid["errors"] == {"agents": "invalid_entity"}
        if mode == "off":
            registry.async_remove(agent.entity_id)
    current = await applied(client, current, action, default_mode="satellites", agents={})
    assert action not in entry.options
    assert (await save(client, current, action, default_mode="rules", agents={agent.id: "voice"}))["errors"]


async def test_save_values_have_closed_schemas(hass, panel):
    entry, client = panel
    snapshot = await get(client)
    setup = music_setup_defaults()
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload_entry:
        for action, values, field, error in (
            ("assistant_profile", {"default_mode": "off"}, "agents", "required"),
            ("assistant_profile", {"default_mode": "inherit", "agents": {}}, "default_mode", "invalid_choice"),
            ("assistant_profile", {"default_mode": "rules", "agents": {"id": "inherit"}}, "agents", "invalid_choice"),
            ("assistant_profile", {"default_mode": "pulsar", "agents": {}, "extra": 1}, "extra", "invalid_choice"),
            ("music_setup", {**setup, "enabled": "true"}, "enabled", "invalid_choice"),
            ("music_setup", {**setup, "step": 2}, "step", "invalid_choice"),
            (
                "music_setup",
                {key: value for key, value in setup.items() if key != "like"},
                "like",
                "required",
            ),
            (
                "music_setup",
                {**setup, "wave": "https://example.invalid/playlist"},
                "wave",
                "invalid_uri",
            ),
            ("enabled", {"skill": "music", "enabled": True}, "skill", "invalid_choice"),
            ("agent", {"music_llm": True}, "base", "invalid_choice"),
            ("currency", {"rates_source": "automatic"}, "rates_source", "invalid_choice"),
            ("weather", {"weather_entity": "weather.home", "source": 1}, "source", "invalid_choice"),
        ):
            assert await save(client, snapshot, action, **values) == {
                "errors": {field: error}
            }
        reload_entry.assert_not_awaited()
    assert entry.options == {}
    assert await get(client) == snapshot


@pytest.fixture
async def five_speakers(hass):
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    entries = []
    satellites = {}
    for key, version in (
        ("midi", "v0.7.2"),
        ("mini", "0.7.1"),
        ("bedroom", "v0.8.0"),
        ("nursery", "custom-build"),
        ("max", ""),
    ):
        esphome = MockConfigEntry(domain="esphome", state=ConfigEntryState.LOADED)
        esphome.add_to_hass(hass)
        entries.append(esphome)
        device = devices.async_get_or_create(
            config_entry_id=esphome.entry_id,
            identifiers={("esphome", key)},
        )
        esphome.runtime_data = SimpleNamespace(
            main_device_entry_id=device.id, available=False,
            client=SimpleNamespace(is_connected=False, noise_psk=None),
            device_info=SimpleNamespace(
                project_name="pulsar.satellite", project_version=version
            ),
        )
        satellites[key] = registry.async_get_or_create(
            "assist_satellite", "esphome", key,
            config_entry=esphome, device_id=device.id,
        )

    yield satellites

    for entry in entries:
        entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_like_update_requires_known_old_pulsar_without_voice_event(
    hass, panel, five_speakers
):
    entry, client = panel
    midi = five_speakers["midi"]
    mini = five_speakers["mini"]
    registry = er.async_get(hass)
    config = hass.config_entries.async_get_entry(midi.config_entry_id)
    registry.async_get_or_create(
        "event", "esphome", "button", device_id=midi.device_id, config_entry=config,
        capabilities={"event_types": ["action", "volume_up"]},
    )

    async def updates():
        data = await result(client, f"{DOMAIN}/music_status", entry_id=entry.entry_id)
        return {
            row["device_id"]: row["like_update"]
            for row in data["speakers"] if row.get("like_update")
        }

    assert await updates() == {midi.device_id: "0.7.2", mini.device_id: "0.7.1"}
    event = registry.async_get_or_create(
        "event", "esphome", "voice", device_id=midi.device_id, config_entry=config,
        capabilities={"event_types": ["like", "dislike"]},
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    assert await updates() == {mini.device_id: "0.7.1"}
    registry.async_update_entity(event.entity_id, disabled_by=None)
    hass.states.async_set(event.entity_id, "unknown")
    mini_config = hass.config_entries.async_get_entry(mini.config_entry_id)
    mini_config.runtime_data.device_info.project_version = "v0.7.3"
    assert await updates() == {}


async def test_missing_music_group_does_not_block_editing_weather(hass, panel):
    entry, client = panel
    registry = er.async_get(hass)
    weather = registry.async_get_or_create("weather", "test", "registered")
    hass.states.async_set(weather.entity_id, "unavailable")
    hass.states.async_set(
        "weather.new", "cloudy", {"friendly_name": "Garden", "temperature": 18}
    )
    snapshot = await get(client)
    snapshot = await applied(client, snapshot, "weather", weather_entity=weather.id)
    assert snapshot["settings"]["weather_entity"] == weather.id
    rejected = await save(client, snapshot, "weather", weather_entity="weather.new", source="{{")
    assert rejected == {"errors": {"source": "invalid_template"}}
    assert entry.options["weather_entity"] == weather.id
    renamed = registry.async_update_entity(
        weather.entity_id, new_entity_id="weather.renamed"
    )
    assert entity_id(hass, entry.options["weather_entity"]) == renamed.entity_id
    group = registry.async_get_or_create("media_player", "music_assistant", "g")
    hass.states.async_set(group.entity_id, "idle", {"mass_player_type": "group"})
    music = {**music_setup_defaults(), "default": "resume", "everywhere": group.id}
    snapshot = await applied(client, snapshot, "music_setup", **music)
    hass.states.async_remove(group.entity_id)
    new_choice = next(
        item
        for item in snapshot["choices"]["weather_entity"]
        if item["id"] == "weather.new"
    )
    assert new_choice["label"] == "Garden"
    assert "temperature" not in new_choice and "attributes" not in new_choice
    snapshot = await applied(client, snapshot, "weather", weather_entity="weather.new")
    snapshot = await applied(client, snapshot, "enabled", skill="weather", enabled=False)
    assert snapshot["settings"]["weather"] is False
    assert snapshot["settings"]["weather_entity"] == "weather.new"
    assert snapshot["settings"]["music_setup"] == music


async def test_skill_response_saved_with_settings(hass, panel):
    entry, client = panel
    hass.states.async_set("weather.home", "cloudy")
    weather = {"weather_entity": "weather.home", "source": "Погода: {{ answer }}"}
    rates = {"rates_source": "builtin", "source": "Курс: {{ answer }}"}
    snapshot = await applied(client, await get(client), "weather", **weather)
    snapshot = await applied(client, snapshot, "currency", **rates)
    expected = {"weather": weather["source"], "currency": rates["source"]}
    assert snapshot["settings"]["responses"] == expected
    rejected = await save(client, snapshot, "currency", rates_source="builtin", rates_quote="USD", source="{{")
    assert rejected == {"errors": {"source": "invalid_template"}}
    assert await get(client) == snapshot
    snapshot = await applied(client, snapshot, "weather", weather_entity="weather.home", weather_cities=True)
    assert snapshot["settings"]["responses"] == expected
    snapshot = await applied(client, snapshot, "currency", rates_source="builtin", source="")
    assert entry.options["responses"] == {"weather": weather["source"]}
    assert snapshot["settings"]["weather_cities"] is True


async def test_weather_unit_overrides_are_independent(hass, panel):
    entry, client = panel
    hass.states.async_set("weather.home", "cloudy")
    snapshot = await get(client)
    selected = dict(temperature_unit="°F", wind_speed_unit="mph", pressure_unit="inHg", precipitation_unit="in")
    assert set(snapshot["choices"]["weather_units"]) == selected.keys()
    for field, unit in selected.items():
        assert snapshot["settings"][field] is None
        assert unit in snapshot["choices"]["weather_units"][field]
        invalid = await save(
            client, snapshot, "weather", weather_entity="weather.home",
            **{**selected, field: "invalid"},
        )
        assert invalid["errors"] == {field: "invalid_choice"}
        assert not entry.options
    snapshot = await applied(
        client, snapshot, "weather", weather_entity="weather.home", **selected,
    )
    for enabled in (False, True):
        snapshot = await applied(client, snapshot, "enabled", skill="weather", enabled=enabled)
        assert selected.items() <= snapshot["settings"].items()
    snapshot = await applied(
        client, snapshot, "weather", weather_entity="weather.home", pressure_unit=None,
    )
    assert snapshot["settings"]["pressure_unit"] is None
    assert snapshot["settings"]["temperature_unit"] == "°F"


async def test_table_selection_and_quote_validation(hass, panel):
    entry, client = panel
    hass.config.currency = "CAD"
    registry = er.async_get(hass)
    sensor = registry.async_get_or_create("sensor", "test", "rates")
    attrs = {"base": "eur", "rates": {"USD": "1.25", "gbp": 0.8}}
    hass.states.async_set(sensor.entity_id, "ok", attrs)
    hass.states.async_set("sensor.other", "unknown", attrs)
    snapshot = await get(client)
    choice, = snapshot["choices"]["rates_sensor"]
    assert choice["id"] == sensor.id
    assert choice["format"] == "table" and choice["codes"] == ["EUR", "GBP", "USD"]
    assert "1.25" not in json.dumps(choice)
    values = {"rates_source": "sensor", "rates_sensor": sensor.id}
    for quote in (None, "CAD", "12", "руб", ""):
        failure = await save(client, snapshot, "currency", rates_quote=quote, **values)
        assert failure == {"errors": {"rates_quote": "unsupported_quote"}}
        assert entry.options == {}
    snapshot = await applied(client, snapshot, "currency", rates_quote="gbp", **values)
    assert snapshot["settings"]["rates_quote"] == "GBP"
    snapshot = await applied(client, snapshot, "enabled", skill="currency", enabled=False)
    assert snapshot["settings"]["rates_quote"] == "GBP"
    hass.states.async_set(sensor.entity_id, "ok", {"base": "EUR", "rates": {"USD": 1.25}})
    failure = await save(client, snapshot, "enabled", skill="currency", enabled=True)
    assert failure == {"errors": {"rates_quote": "unsupported_quote"}}
    assert not entry.options["currency"]
    hass.config.currency = "USD"
    snapshot = await applied(client, snapshot, "currency", rates_quote=None, **values)
    assert snapshot["settings"]["rates_quote"] is None
    hass.states.async_set(sensor.entity_id, "unavailable", attrs)
    choice, = (await get(client))["choices"]["rates_sensor"]
    assert choice["id"] == sensor.id and choice["format"] is None and not choice["codes"]
    assert (await save(client, snapshot, "currency", **values))["errors"] == {"rates_sensor": "invalid_rates"}


async def test_panel_template_sensor_example(hass, panel):
    entry, client = panel
    path = Path(__file__).parents[2] / "custom_components" / DOMAIN / "frontend/editors.js"
    script = await hass.async_add_executor_job(path.read_text)
    example = re.search(r"const RATES_SENSOR_EXAMPLE = `([^`]*)`;", script)[1]
    hass.config.currency = "USD"
    hass.states.async_set("sensor.eur_usd", "1.25")
    hass.states.async_set("sensor.eur_gbp", "0.8")
    assert await async_setup_component(hass, "template", yaml.safe_load(example))
    await hass.async_block_till_done()
    snapshot = await get(client)
    choice, = snapshot["choices"]["rates_sensor"]
    assert choice["format"] == "table"
    await applied(client, snapshot, "currency", rates_source="sensor", rates_sensor=choice["id"])
    sensor = choice["entity_id"]
    exposed_entities.async_expose_entity(hass, conversation.DOMAIN, sensor, True)

    async def query():
        return await hass.services.async_call(
            DOMAIN, "exchange_rate", {"base": "EUR", "amount": 10},
            blocking=True, return_response=True,
        )

    assert (await query())["converted"] == 12.5
    hass.states.async_set("sensor.eur_usd", "1.5")
    await hass.async_block_till_done()
    assert (await query())["converted"] == 15
    hass.states.async_set("sensor.eur_usd", "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == STATE_UNAVAILABLE
    assert await query() == {"error": "unavailable"}


async def test_currency_sensor_and_explicit_builtin_source(hass, panel):
    entry, client = panel
    sensor = "sensor.rates"
    date = "2026-01-15"
    usable = {"Value": 93.52, "Nominal": 1}
    for attributes in (
        {"Valute": {}, "Date": date},
        {"Valute": {"USD": usable}, "Date": "2026-02-30"},
        {"Valute": {"USD": {}}, "Date": date},
        {"Valute": {"USD": {"Value": 93.52, "Nominal": 1.5}}, "Date": date},
    ):
        hass.states.async_set(sensor, "ok", attributes)
        snapshot = await get(client)
        assert not snapshot["choices"]["rates_sensor"]
        assert await save(
            client, snapshot, "currency", rates_source="sensor", rates_sensor=sensor
        ) == {"errors": {"rates_sensor": "invalid_rates"}}
    assert entry.options == {}

    hass.states.async_set(
        sensor, "ok", {"Valute": {"usd": usable, "EUR": {}}, "Date": date}
    )
    hass.states.async_set("conversation.fallback", "unknown")
    snapshot = await get(client)
    choice, = snapshot["choices"]["rates_sensor"]
    assert (choice["id"], choice["format"], choice["codes"]) == (sensor, "cbr", ["RUB", "USD"])
    assert await save(
        client, snapshot, "currency", rates_source="sensor", rates_sensor=sensor,
        rates_quote="EUR",
    ) == {"errors": {"rates_quote": "unsupported_quote"}}
    agent = "conversation.fallback"
    assert agent in {item["id"] for item in snapshot["choices"]["llm_agent"]}
    snapshot = await applied(
        client,
        snapshot,
        "currency",
        rates_source="sensor",
        rates_sensor=sensor,
        llm_agent=agent,
    )
    assert entry.options["currency"] and not entry.options["rates_builtin"]
    assert entry.options["rates_sensor"] == sensor
    hass.states.async_set(sensor, "unavailable")
    snapshot = await get(client)
    assert [item["id"] for item in snapshot["choices"]["rates_sensor"]] == [sensor]
    snapshot = await applied(
        client,
        snapshot,
        "currency",
        rates_source="builtin",
        rates_sensor=sensor,
        llm_agent=agent,
    )
    assert entry.options["rates_builtin"] and entry.options["rates_sensor"] is None
    assert entry.options["llm_agent"] == agent
    assert "rates_source" not in entry.options
    snapshot = await applied(
        client, snapshot, "enabled", skill="currency", enabled=False
    )
    assert snapshot["settings"]["currency"] is False
    assert snapshot["settings"]["rates_builtin"] is True
    assert entry.state is ConfigEntryState.LOADED


async def test_late_registry_bindings_use_choice_ids_without_changing_options(
    hass, hass_ws_client,
):
    options = {
        "weather_entity": "weather.home",
        "rates_sensor": "sensor.rates",
        "llm_agent": "conversation.fallback",
    }
    entry = MockConfigEntry(domain=DOMAIN, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client()
    before = await get(client)
    assert options.items() <= before["settings"].items()

    registry = er.async_get(hass)
    bindings = {}
    for key, entity in options.items():
        domain, _, object_id = entity.partition(".")
        bindings[key] = registry.async_get_or_create(
            domain, "test", object_id, suggested_object_id=object_id,
        )
    hass.states.async_set(
        "sensor.rates", "ok",
        {"Date": "2026-01-15", "Valute": {"USD": {"Value": 93.52, "Nominal": 1}}},
    )

    after = await get(client)
    for key, binding in bindings.items():
        assert after["settings"][key] == binding.id
        ids = [choice["id"] for choice in after["choices"][key]]
        assert ids.count(binding.id) == 1
        assert options[key] not in ids
    assert after["choices"]["rates_sensor"][0]["codes"] == ["RUB", "USD"]

    registry.async_update_entity("weather.home", disabled_by=er.RegistryEntryDisabler.USER)
    disabled = await get(client)
    assert disabled["settings"]["weather_entity"] == options["weather_entity"]
    assert not disabled["choices"]["weather_entity"]
    assert disabled["revision"] == after["revision"] == before["revision"]
    assert entry.options == options


async def test_city_weather_preference_survives_old_clients_and_skill_toggle(
    hass, hass_ws_client, aioclient_mock,
):
    registry = er.async_get(hass)
    weather = registry.async_get_or_create("weather", "test", "original")
    replacement = registry.async_get_or_create("weather", "test", "replacement")
    for item in (weather, replacement):
        hass.states.async_set(item.entity_id, "sunny")
    legacy = {"weather": True, "weather_entity": weather.id}
    entry = MockConfigEntry(domain=DOMAIN, options=legacy)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client()

    before = await get(client)
    assert before["settings"]["weather"] is True
    assert before["settings"]["weather_cities"] is False
    assert entry.options == legacy
    for entity, cities, field, error in (
        (weather.id, "true", "weather_cities", "invalid_choice"),
        ("weather.missing", True, "weather_entity", "invalid_entity"),
    ):
        assert await save(
            client, before, "weather", weather_entity=entity, weather_cities=cities,
        ) == {"errors": {field: error}}
    assert await get(client) == before

    snapshot = await applied(
        client, before, "weather", weather_entity=weather.id, weather_cities=True,
    )
    assert snapshot["settings"]["weather_cities"] is True
    assert snapshot["revision"] != before["revision"]
    assert entry.options["weather_cities"] is True
    assert_ws_error(
        await request(
            client, f"{DOMAIN}/save", **save_message(
                before, "weather", {"weather_entity": weather.id, "weather_cities": False},
            ),
        ),
        "conflict",
    )

    snapshot = await applied(
        client, snapshot, "weather", weather_entity=replacement.id,
    )
    assert snapshot["settings"]["weather_entity"] == replacement.id
    assert snapshot["settings"]["weather_cities"] is True
    exposed_entities.async_expose_entity(
        hass, conversation.DOMAIN, replacement.entity_id, False,
    )
    guide = await agent_guide(client, entry, "weather")
    assert guide["status"] == "not_exposed"
    assert guide["operations"] == ["city_weather"]
    assert [
        item["spec"]["name"] for item in yaml.safe_load(guide["functions"])
    ] == [f"{DOMAIN}__city_weather"]

    snapshot = await applied(client, snapshot, "enabled", skill="weather", enabled=False)
    assert snapshot["settings"]["weather"] is False
    assert snapshot["settings"]["weather_cities"] is True
    assert await agent_guide(client, entry, "weather") == {
        "status": "disabled", "operations": [], "functions": "", "prompt": "",
    }
    snapshot = await applied(client, snapshot, "enabled", skill="weather", enabled=True)
    assert snapshot["settings"]["weather_cities"] is True
    assert (await agent_guide(client, entry, "weather"))["operations"] == ["city_weather"]
    snapshot = await applied(
        client, snapshot, "weather", weather_entity=replacement.id, weather_cities=False,
    )
    assert snapshot["settings"]["weather_cities"] is False
    assert await agent_guide(client, entry, "weather") == {
        "status": "not_exposed", "operations": [], "functions": "", "prompt": "",
    }
    assert aioclient_mock.call_count == 0


async def test_agent_guide_uses_saved_source_and_live_exposure(
    hass, hass_ws_client, aioclient_mock,
):
    entry = MockConfigEntry(domain=DOMAIN, options={"weather": True})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client()
    assert await agent_guide(client, entry, "weather") == {
        "status": "missing_source", "operations": [], "functions": "", "prompt": "",
    }
    for values in (
        {"skill": "music", "language": "en"},
        {"skill": "weather", "language": "de"},
        {"skill": "weather"},
        {"language": "en"},
    ):
        assert_ws_error(
            await request(
                client, f"{DOMAIN}/agent_guide", entry_id=entry.entry_id, **values,
            ),
            "invalid_format",
        )
    assert_ws_error(
        await request(client, f"{DOMAIN}/agent_guide", skill="weather", language="en"),
        "invalid_format",
    )

    weather = er.async_get(hass).async_get_or_create("weather", "test", "private_source")
    hass.states.async_set(weather.entity_id, "sunny", {"friendly_name": "Private source"})
    exposed_entities.async_expose_entity(hass, conversation.DOMAIN, weather.entity_id, True)
    assert (await agent_guide(client, entry, "weather"))["status"] == "missing_source"
    saved = await applied(client, await get(client), "weather", weather_entity=weather.id)
    english = await agent_guide(client, entry, "weather")
    russian = await agent_guide(client, entry, "weather", "ru")
    for guide in (english, russian):
        assert guide["status"] == "ready"
        assert guide["operations"] == ["home_weather"]
        assert guide["prompt"].strip()
        assert [
            item["spec"]["name"] for item in yaml.safe_load(guide["functions"])
        ] == [f"{DOMAIN}__home_weather"]
        for private in (weather.id, weather.entity_id, "Private source"):
            assert private not in json.dumps(guide)
    assert english["prompt"] != russian["prompt"]

    exposed_entities.async_expose_entity(hass, conversation.DOMAIN, weather.entity_id, False)
    assert await agent_guide(client, entry, "weather") == {
        "status": "not_exposed", "operations": [], "functions": "", "prompt": "",
    }
    assert await get(client) == saved
    assert aioclient_mock.call_count == 0


@freeze_time("2026-01-15T11:00:00Z", real_asyncio=True)
async def test_copied_extended_functions_match_assist_and_respect_disable(
    hass, panel, hass_admin_user, aioclient_mock,
):
    entry, client = panel
    registry = er.async_get(hass)
    weather = registry.async_get_or_create("weather", "test", "house")
    sensor = registry.async_get_or_create("sensor", "test", "rates")
    hass.states.async_set(
        weather.entity_id, "cloudy", {"temperature": 8, "temperature_unit": "°C"},
    )
    hass.states.async_set(sensor.entity_id, "ok", {
        "Date": "2026-01-16T00:00:00+03:00",
        "Valute": {"JPY": {"Value": 61.25, "Previous": 60, "Nominal": 100}},
    })
    context = Context(user_id=hass_admin_user.id)
    forecast_calls = []

    async def forecasts(call):
        assert call.context is context
        assert call.data["type"] == "hourly"
        forecast_calls.append(call)
        return {weather.entity_id: {"forecast": [{
            "datetime": "2026-01-16T12:00:00+00:00",
            "condition": "sunny",
            "temperature": 11,
        }]}}

    hass.services.async_register(
        "weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY,
    )
    aioclient_mock.get("https://geocoding-api.open-meteo.com/v1/search", json={"results": [{
        "id": 3143244, "name": "Oslo", "admin1": "Oslo", "country": "Norway",
        "latitude": 59.91, "longitude": 10.75, "timezone": "Europe/Oslo",
    }]})
    aioclient_mock.get("https://api.open-meteo.com/v1/forecast", json={
        "timezone": "Europe/Oslo", "utc_offset_seconds": 3600,
        "hourly": {
            "time": [
                int(datetime.fromisoformat(value).timestamp())
                for value in ("2026-01-15T11:00:00+00:00", "2026-01-16T02:00:00+00:00")
            ],
            "temperature_2m": [5, 6],
            "apparent_temperature": [3, 4],
            "weather_code": [0, 3],
            "relative_humidity_2m": [70, 80],
            "surface_pressure": [1005, 1007],
            "wind_speed_10m": [2, 3],
            "wind_direction_10m": [90, 90],
            "precipitation": [0, 0],
            "precipitation_probability": [0, 20],
        },
    })

    snapshot = await applied(
        client, await get(client), "weather", weather_entity=weather.id, weather_cities=True,
        temperature_unit="°F", wind_speed_unit="mph",
    )
    snapshot = await applied(
        client, snapshot, "currency", rates_source="sensor", rates_sensor=sensor.id,
    )
    exposed_entities.async_expose_entity(hass, conversation.DOMAIN, sensor.entity_id, False)
    for locale in ("en", "ru"):
        assert await agent_guide(client, entry, "currency", locale) == {
            "status": "not_exposed", "operations": [], "functions": "", "prompt": "",
        }
    for item in (weather, sensor):
        exposed_entities.async_expose_entity(hass, conversation.DOMAIN, item.entity_id, True)
    for locale, rules in (
        ("en", (
            "A conversion needs both currencies",
            "ask which currency to convert to or from before calling the tool",
            "A rate lookup needs only one currency",
            "Omit quote unless the target currency was explicitly named",
        )),
        ("ru", (
            "Для пересчёта суммы нужны обе валюты",
            "Если одной не хватает, не вызывай инструмент",
            "В какую валюту перевести?",
            "Из какой валюты перевести?",
            "Для курса без суммы достаточно одной валюты",
            "Передавай quote только при явно названной целевой валюте",
        )),
    ):
        guide = await agent_guide(client, entry, "currency", locale)
        assert guide["status"] == "ready"
        assert all(rule in guide["prompt"] for rule in rules)
    scripts = {}
    for skill, operations in (
        ("weather", {"home_weather", "city_weather"}),
        ("currency", {"exchange_rate"}),
    ):
        guide = await agent_guide(client, entry, skill)
        assert guide["status"] == "ready"
        assert set(guide["operations"]) == operations
        definitions = yaml.safe_load(guide["functions"])
        assert len(definitions) == len(operations)
        for definition in definitions:
            spec = definition["spec"]
            operation = spec["name"].removeprefix(f"{DOMAIN}__")
            assert spec["name"] == f"{DOMAIN}__{operation}"
            assert operation in operations
            assert spec["description"].strip()
            required, optional = {
                "home_weather": ({"period"}, {"day"}),
                "city_weather": ({"city", "period"}, {"day"}),
                "exchange_rate": ({"base"}, {"quote", "amount", "when"}),
            }[operation]
            assert set(spec["parameters"]["required"]) == required
            assert set(spec["parameters"]["properties"]) == required | optional
            assert spec["parameters"]["additionalProperties"] is False
            function = dict(definition["function"])
            assert function.pop("type") == "script"
            config = SCRIPT_ENTITY_SCHEMA(function)
            scripts[operation] = Script(
                hass, config["sequence"], operation, "extended_openai_conversation",
                logger=logging.getLogger(__name__),
            )
        assert operations <= scripts.keys()

    api = await llm.async_get_api(
        hass, llm.LLM_API_ASSIST,
        llm.LLMContext(DOMAIN, context, hass.config.language, conversation.DOMAIN, None),
    )
    assert not forecast_calls
    assert aioclient_mock.call_count == 0

    async def run_script(operation, arguments):
        response = await scripts[operation].async_run(run_variables=arguments, context=context)
        return response.variables["_function_result"]

    explicit_arguments = {
        "home_weather": {"period": "hourly", "day": 1},
        "city_weather": {"city": "Oslo", "period": "hourly", "day": 1},
        "exchange_rate": {"base": "jpy", "quote": "rub", "amount": 200, "when": "tomorrow"},
    }
    for operation, default_arguments, expected_explicit, expected_default in (
        ("home_weather", {"period": "current"}, 11, 8),
        ("city_weather", {"city": "Oslo", "period": "hourly"}, 6, 5),
        ("exchange_rate", {"base": "JPY"}, 122.5, 0.6),
    ):
        for arguments, expected in (
            (explicit_arguments[operation], expected_explicit),
            (default_arguments, expected_default),
        ):
            assist = await api.async_call_tool(llm.ToolInput(f"{DOMAIN}__{operation}", arguments))
            assert not assist.error, assist.data
            copied = await run_script(operation, arguments)
            assert copied == assist.data
            if operation == "exchange_rate":
                assert copied["quote"] == "RUB"
                assert copied["converted"] == expected
            else:
                assert copied["source"] == (
                    "home_assistant" if operation == "home_weather" else "open_meteo"
                )
                assert copied["units"]["temperature"] == "°F"
                assert copied["rows"][0]["temperature"] == pytest.approx(expected * 1.8 + 32)
                if operation == "city_weather":
                    assert copied["units"]["wind_speed"] == "mph"
                    assert copied["rows"][0]["wind_speed"] == pytest.approx((expected - 3) / 0.44704)
    assert len(forecast_calls) == 2

    hass.config.currency = "USD"
    hass.states.async_set(sensor.entity_id, "ok", {"base": "EUR", "rates": {"USD": 1.25, "GBP": 0.8}})
    for quote, arguments, expected in (
        ("GBP", {"base": "USD", "amount": 10}, 6.4),
        ("GBP", {"base": "USD", "quote": "EUR", "amount": 10}, 8),
        (None, {"base": "EUR", "amount": 10}, 12.5),
    ):
        snapshot = await applied(
            client, snapshot, "currency", rates_source="sensor", rates_sensor=sensor.id, rates_quote=quote,
        )
        assist = await api.async_call_tool(llm.ToolInput(f"{DOMAIN}__exchange_rate", arguments))
        direct = await hass.services.async_call(
            DOMAIN, "exchange_rate", arguments, context=context, blocking=True, return_response=True,
        )
        assert not assist.error
        assert direct == assist.data == await run_script("exchange_rate", arguments)
        assert direct["source"] == "sensor" and direct["converted"] == expected
    hass.config.currency = "GBP"
    assert (await run_script("exchange_rate", {"base": "EUR"}))["converted"] == 0.8
    direct = await hass.services.async_call(
        DOMAIN, "home_weather", {"period": "current"}, context=context, blocking=True, return_response=True,
    )
    assert direct == await run_script("home_weather", {"period": "current"})
    assert direct["rows"][0]["temperature"] == pytest.approx(46.4)

    snapshot = await applied(client, snapshot, "enabled", skill="weather", enabled=False)
    await applied(client, snapshot, "enabled", skill="currency", enabled=False)
    aioclient_mock.clear_requests()
    states_type = type(hass.states)
    with patch.object(states_type, "get", autospec=True, side_effect=states_type.get) as read_state:
        for operation, arguments in explicit_arguments.items():
            assert await run_script(operation, arguments) == {"error": "not_available"}
    assert not {call.args[1] for call in read_state.call_args_list} & {
        weather.entity_id, sensor.entity_id,
    }
    assert len(forecast_calls) == 2
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(("locale", "voice"), [("ru", True), ("en", False)])
async def test_assistant_profile_preview(hass, panel, locale, voice, aioclient_mock):
    entry, client = panel
    agent = er.async_get(hass).async_get_or_create("conversation", "test", "private-agent")
    before = await applied(
        client, await get(client), "assistant_profile", default_mode="off",
        agents={agent.id: "voice_all" if voice else "rules"},
    )
    for currency in (False, True):
        if currency:
            before = await applied(client, before, "currency", rates_source="builtin")
        preview = await result(
            client, f"{DOMAIN}/assistant_profile_preview", entry_id=entry.entry_id,
            language=locale, voice=voice,
        )
        api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, llm.LLMContext(
            agent.platform, Context(), locale, conversation.DOMAIN, None, agent.entity_id
        ))
        prompts = language.PACKS[locale].PROMPTS
        text = preview["text"]
        assert prompts["profile_rules"] in text
        assert (prompts["profile_voice"] in text) is voice
        assert (prompts["profile_currency"] in text) is currency
        assert (prompts["profile_voice_currency"] in text) is (currency and voice)
        assert prompts["profile_weather"] not in text
        assert agent.entity_id not in text and agent.id not in text
        assert api.api_prompt.endswith(text)
        assert await get(client) == before
    assert aioclient_mock.call_count == 0


async def test_preview_uses_localized_examples_not_house_state(hass, panel):
    entry, client = panel
    hass.states.async_set("sensor.private", "do not show")

    async def preview(source, language="ru", skill="weather"):
        return await result(
            client,
            f"{DOMAIN}/preview",
            entry_id=entry.entry_id,
            skill=skill,
            language=language,
            source=source,
        )

    assert await preview("По моим данным, {{ answer }}") == {
        "text": "По моим данным, На улице 18 градусов."
    }
    assert await preview("{{ language }}: {{ sentence }}; {{ answer }}", "en") == {
        "text": "en: What's the weather like?; It is 18 degrees outside."
    }
    for source in (" \n ", "{{ '' }}", "{{ '   ' }}"):
        assert await preview(source) == {"text": "На улице 18 градусов."}
    assert_ws_error(
        await request(
            client, f"{DOMAIN}/preview", entry_id=entry.entry_id,
            skill="music", language="en", source="",
        ),
        "invalid_format",
    )
    assert await preview("{{ sentence }}", "ru", "currency") == {
        "text": "Курс доллара."
    }
    assert await preview("{{") == {"errors": {"source": "invalid_template"}}
    assert await preview("{{ 1 / 0 }}") == {"errors": {"source": "preview_error"}}
    assert await preview("{{ states('sensor.private') }}") == {
        "errors": {"source": "preview_error"}
    }
    assert entry.options == {}


@pytest.fixture
async def music_panel_ma(hass):
    entry = MockConfigEntry(
        domain="music_assistant",
        title="Library",
        data={"url": "http://192.168.1.50:8095", "token": "private-ma-token"},
        state=ConfigEntryState.LOADED,
    )
    entry.add_to_hass(hass)
    yield entry
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_music_status_without_pipeline(panel):
    entry, client = panel
    status = await result(client, f"{DOMAIN}/music_status", entry_id=entry.entry_id)
    assert status == {
        "servers": [], "groups": [], "speakers": [], "pipelines": [],
        "pipeline_id": None,
        "agent": {
            "name": None, "platform": None, "control": False,
            "assist": None, "ma_selected": None, "ma_tools": None, "ambiguous": False,
        },
        "mcp": [],
    }
    assert_ws_error(
        await request(client, f"{DOMAIN}/music_status", entry_id=entry.entry_id, pipeline_id="gone"),
        "pipeline_not_found",
    )


async def test_music_status_speakers_and_groups_follow_live_registry(hass, panel, music_panel_ma):
    entry, client = panel
    assert await async_setup_component(hass, "homeassistant", {})
    esphome = MockConfigEntry(domain="esphome")
    esphome.add_to_hass(hass)
    room = ar.async_get(hass).async_create("Kitchen")
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    satellite = devices.async_get_or_create(
        config_entry_id=esphome.entry_id,
        identifiers={("esphome", "private-satellite-identifier")},
        name="Kitchen speaker",
    )
    devices.async_update_device(satellite.id, area_id=room.id)
    registry.async_get_or_create(
        "assist_satellite", "esphome", "private-audio",
        device_id=satellite.id, config_entry=esphome,
    )

    def player(key, name, *, group=False):
        device = devices.async_get_or_create(
            config_entry_id=music_panel_ma.entry_id,
            identifiers={("music_assistant", key)}, name=name,
        )
        devices.async_update_device(device.id, area_id=room.id)
        item = registry.async_get_or_create(
            "media_player", "music_assistant", key,
            device_id=device.id, config_entry=music_panel_ma, original_name=name,
        )
        hass.states.async_set(item.entity_id, "idle", {
            "mass_player_type": "group" if group else "player",
            "supported_features": MediaPlayerEntityFeature.PLAY_MEDIA,
        })
        return item

    ordinary = player("private-ma-player", "Kitchen speaker")
    group = player("private-ma-group", "All speakers", group=True)

    async def status():
        return await result(client, f"{DOMAIN}/music_status", entry_id=entry.entry_id)

    exposed_entities.async_expose_entity(hass, conversation.DOMAIN, ordinary.entity_id, False)
    first = await status()
    assert first["servers"] == [{"entry_id": music_panel_ma.entry_id, "title": "Library"}]
    assert first["groups"] == [{"id": group.id, "label": "All speakers", "available": True}]
    assert first["speakers"] == [{
        "device_id": satellite.id, "name": "Kitchen speaker", "area": "Kitchen",
        "status": "not_exposed", "player": ordinary.id, "reason": "name",
        "candidates": [{
            "id": ordinary.id, "label": "Kitchen speaker", "device_id": ordinary.device_id,
        }],
        "exposed": False, "event": False, "led": False, "clock": False,
        "pulsar": False,
    }]
    assert "private-" not in json.dumps(first)
    assert "192.168." not in json.dumps(first)

    exposed_entities.async_expose_entity(hass, conversation.DOMAIN, ordinary.entity_id, True)
    group_attrs = dict(hass.states.get(group.entity_id).attributes)
    hass.states.async_set(group.entity_id, STATE_UNAVAILABLE, group_attrs)
    after = await status()
    assert after["groups"] == [{"id": group.id, "label": "All speakers", "available": False}]
    assert after["speakers"][0]["status"] == "ready"
    assert after["speakers"][0]["exposed"] is True


class _DiagnosticTool(llm.Tool):
    integration = "mcp"

    def __init__(self, name):
        self.name = f"music-assistant__{name}"

    async def async_call(self, hass, tool_input, llm_context):
        pytest.fail("Diagnostics must not execute a discovered tool")


class _DiagnosticAPI(llm.API):
    def __init__(self, *, tool_names, **kwargs):
        super().__init__(**kwargs)
        self.tools = [_DiagnosticTool(name) for name in tool_names]

    async def async_get_api_instance(self, llm_context):
        return llm.APIInstance(self, "private MCP prompt", llm_context, self.tools)


async def test_music_status_pipeline_and_agent_tools_are_independent(hass, panel, music_panel_ma):
    entry, client = panel
    hass.config.components.add("assist_pipeline")
    engines = dict(
        stt_engine=None, stt_language=None, tts_engine=None, tts_language=None,
        tts_voice=None, wake_word_entity=None, wake_word_id=None,
    )
    preferred = Pipeline(
        name="Home Assistant", language="en", conversation_language="en",
        conversation_engine=conversation.HOME_ASSISTANT_AGENT, **engines,
    )
    agent_entry = MockConfigEntry(domain="llama_cpp", state=ConfigEntryState.LOADED)
    agent_entry.add_to_hass(hass)
    subentry = ConfigSubentry(
        subentry_type="conversation", title="Agent", unique_id=None,
        data=MappingProxyType({CONF_LLM_HASS_API: ["assist", "mcp-external", "mcp-ma"]}),
    )
    hass.config_entries.async_add_subentry(agent_entry, subentry)
    agent = er.async_get(hass).async_get_or_create(
        "conversation", "llama_cpp", "agent", config_entry=agent_entry,
        config_subentry_id=subentry.subentry_id,
    )
    hass.states.async_set(agent.entity_id, "unknown", {
        "supported_features": 1, "friendly_name": "Agent",
    })
    pipeline = Pipeline(
        name="Агент", language="ru", conversation_language="ru",
        conversation_engine=agent.entity_id, **engines,
    )
    extended_entry = MockConfigEntry(domain="extended_openai_conversation", title="Extended")
    extended_entry.add_to_hass(hass)
    extended = Pipeline(
        name="Extended", language="en", conversation_language="en",
        conversation_engine=extended_entry.entry_id, **engines,
    )
    hass.data[KEY_ASSIST_PIPELINE] = SimpleNamespace(pipeline_store=SimpleNamespace(
        data={p.id: p for p in (preferred, pipeline, extended)},
        async_get_preferred_item=lambda: preferred.id,
    ))
    mcp = MockConfigEntry(
        domain="mcp", title="Built-in MA",
        data={"slug": "ma", "server_name": "Music Assistant", "url": "http://192.168.1.50:8095/mcp"},
        state=ConfigEntryState.LOADED,
    )
    mcp.add_to_hass(hass)
    foreign = MockConfigEntry(
        domain="mcp", title="Music Assistant",
        data={"slug": "external", "server_name": "Another server"},
        state=ConfigEntryState.LOADED,
    )
    foreign.add_to_hass(hass)
    tool_names = ["get_players", "get_queue", "play", "search_music"]
    unsub_external = llm.async_register_api(hass, _DiagnosticAPI(
        hass=hass, id="mcp-external", name="Music Assistant", tool_names=tool_names,
    ))

    async def status(**values):
        return await result(client, f"{DOMAIN}/music_status", entry_id=entry.entry_id, **values)

    try:
        fallback = await status()
        assert fallback["pipeline_id"] == preferred.id
        assert {p["id"] for p in fallback["pipelines"]} == {preferred.id, pipeline.id, extended.id}
        assert (await status(pipeline_id=extended.id))["agent"] == {
            "name": "Extended", "platform": "extended_openai_conversation", "control": False,
            "assist": None, "ma_selected": None, "ma_tools": None, "ambiguous": False,
        }
        diagnostics = await status(pipeline_id=pipeline.id)
        assert diagnostics["agent"] == {
            "name": "Agent", "platform": "llama_cpp", "control": True,
            "assist": True, "ma_selected": True, "ma_tools": False, "ambiguous": False,
        }
        assert len(diagnostics["mcp"]) == 1
        assert diagnostics["mcp"][0]["available"] is False
        real_api = _DiagnosticAPI(
            hass=hass, id="mcp-ma", name="Built-in MA", requires_admin=True,
            tool_names=tool_names[:-1],
        )
        unsub_real = llm.async_register_api(hass, real_api)
        try:
            diagnostics = await status(pipeline_id=pipeline.id)
            assert diagnostics["mcp"] == [{"name": "Built-in MA", "available": True}]
            assert diagnostics["agent"]["ma_selected"] is True
            assert diagnostics["agent"]["ma_tools"] is False
            real_api.tools.append(_DiagnosticTool(tool_names[-1]))

            def select(*ids):
                hass.config_entries.async_update_subentry(
                    agent_entry, agent_entry.subentries[subentry.subentry_id],
                    data={CONF_LLM_HASS_API: [llm.LLM_API_ASSIST, *ids]},
                )

            for ids in ((), ("mcp-external",)):
                select(*ids)
                diagnostics = await status(pipeline_id=pipeline.id)
                assert diagnostics["agent"]["ma_selected"] is False
                assert diagnostics["agent"]["ma_tools"] is False
                assert diagnostics["agent"]["assist"] is True
            select("mcp-ma")
            with patch.object(real_api, "async_get_api_instance", side_effect=HomeAssistantError("private error")):
                diagnostics = await status(pipeline_id=pipeline.id)
                assert diagnostics["agent"]["ma_selected"] is True
                assert diagnostics["agent"]["ma_tools"] is False
                assert "private error" not in json.dumps(diagnostics)
            diagnostics = await status(pipeline_id=pipeline.id)
            assert diagnostics["agent"]["ma_selected"] is True
            assert diagnostics["agent"]["ma_tools"] is True
            assert not diagnostics["agent"]["ambiguous"]
            assert "192.168." not in json.dumps(diagnostics)
            assert "private MCP prompt" not in json.dumps(diagnostics)
            original = mcp.data
            hass.config_entries.async_update_entry(mcp, data={**original, "url": "http://other.invalid/mcp"})
            assert (await status(pipeline_id=pipeline.id))["agent"]["ambiguous"] is True
            hass.config_entries.async_update_entry(mcp, data=original)
            second = MockConfigEntry(domain="music_assistant")
            second.add_to_hass(hass)
            assert (await status(pipeline_id=pipeline.id))["agent"]["ambiguous"] is True
            assert async_get_pipeline(hass).id == preferred.id
        finally:
            unsub_real()
    finally:
        unsub_external()
        mcp.mock_state(hass, ConfigEntryState.NOT_LOADED)
        foreign.mock_state(hass, ConfigEntryState.NOT_LOADED)
        agent_entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_music_playlist_search_pages_and_validates_target(
    hass, panel, music_panel_ma, hass_admin_user,
):
    entry, client = panel
    second = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
    second.add_to_hass(hass)
    unloaded = MockConfigEntry(domain="music_assistant")
    unloaded.add_to_hass(hass)
    calls = []
    started, finish = asyncio.Event(), asyncio.Event()
    speakers = entry.runtime_data["speakers"]
    key = "a" * 32
    speakers.profiles[key] = {
        "origin": "offline-device", "name": "Eva", "revision": 1,
        "space": "b" * 64, "sharing": "inherit", "targets": [],
        "music": {"server": second.entry_id, "username": "eva"},
    }

    async def library(call):
        calls.append(call)
        if call.data.get("search") == "failure":
            raise TimeoutError("private MA URL")
        if call.data.get("search") == "late":
            started.set()
            await finish.wait()
        if call.data["offset"] != 0:
            return {"items": []}
        items = [{
            "name": f"Playlist {n}", "uri": f"library://playlist/{n}",
            "image": "https://example.invalid/private-image",
        } for n in range(24)]
        items.append({"name": "Private playlist", "uri": "https://example.invalid/private-uri"})
        return {"items": items}

    hass.services.async_register(
        "music_assistant", "get_library", library, supports_response=SupportsResponse.ONLY
    )

    def search(**changes):
        return request(client, f"{DOMAIN}/music_playlists", **{
            "entry_id": entry.entry_id, "server": second.entry_id, "search": "  Wave  ",
            "offset": 0, **changes,
        })

    try:
        for bad in ({"offset": -1}, {"offset": 0.5}, {"offset": True}, {"search": "a" * 129}):
            assert_ws_error(await search(**bad), "invalid_format")
        for server in (unloaded.entry_id, entry.entry_id, "missing"):
            assert_ws_error(await search(server=server), "server_unavailable")
        assert not calls
        page = await search()
        assert page["success"]
        assert page["result"] == {
            "items": [{"name": f"Playlist {n}", "uri": f"library://playlist/{n}"} for n in range(24)],
            "next_offset": 25,
        }
        assert dict(calls[0].data) == {
            "config_entry_id": second.entry_id, "media_type": "playlist",
            "limit": 25, "offset": 0, "search": "Wave",
        }
        assert calls[0].context.user_id == hass_admin_user.id
        last = await search(offset=25, search="  ")
        assert last["success"] and last["result"] == {"items": [], "next_offset": None}
        assert "search" not in calls[1].data
        failed = await search(search="failure")
        assert_ws_error(failed, "playlist_failed")
        assert "private MA URL" not in str(failed)
        assert len(calls) == 3

        assert_ws_error(await search(account={"username": "eva"}), "invalid_format")
        assert_ws_error(await search(profile_id="unknown"), "not_found")
        assert_ws_error(await search(profile_id=key, server=music_panel_ma.entry_id), "invalid_format")
        assert_ws_error(await search(profile_id=key, account={
            "server": second.entry_id, "username": "eva", "token": "test-secret",
        }), "invalid_format")
        assert len(calls) == 3
        assert (await search(profile_id=key))["success"]
        assert calls[-1].data["username"] == "eva"
        assert calls[-1].data["config_entry_id"] == second.entry_id
        page = await search(profile_id=key, offset=25, account={
            "server": second.entry_id, "username": None,
        })
        assert page["success"]
        assert page["result"] == {"items": [], "next_offset": None}
        assert "username" not in calls[-1].data

        async with asyncio.timeout(3):
            late = asyncio.create_task(search(profile_id=key, search="late"))
            try:
                await started.wait()
                speakers.profiles[key] = {**speakers.profiles[key],
                                          "music": {"server": second.entry_id, "username": "dan"}}
            finally:
                finish.set()
            assert_ws_error(await late, "stale")
    finally:
        speakers.profiles.pop(key, None)
        second.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_personal_music_library_binding_is_not_portable(hass, music_panel_ma):
    server = music_panel_ma.entry_id
    assert validate_profile_music(hass, {
        "server": server, "username": "  eva ", "wave": " library://playlist/9 ",
        "wave_server": server, "favorites": "", "favorites_server": "other", "default": "favorites",
    }) == {
        "server": server, "username": "eva", "wave": "library://playlist/9",
        "wave_server": server, "default": "favorites",
    }
    for invalid in (
        {"server": server, "wave": "library://playlist/9", "wave_server": "other"},
        {"server": server, "wave": "https://example.invalid/playlist/9", "wave_server": server},
        {"server": server, "wave": "library://playlist/9"},
        {"username": "eva"},
        {"server": server, "username": "eva\nother"},
        {"server": server, "token": "test-secret"},
    ):
        with pytest.raises(SpeakerError, match="invalid"):
            validate_profile_music(hass, invalid)
