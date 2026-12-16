"""Подтверждение установки и ресурсы Pulsar в Home Assistant."""

import json
from ipaddress import ip_address
from pathlib import Path
from string import Formatter
from unittest.mock import patch

import pytest
import yaml
from homeassistant.components.persistent_notification.helpers import (
    _async_get_or_create_notifications,
)
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF, ConfigEntryState
from homeassistant.core import Context
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.helpers.translation import async_get_translations
from homeassistant.loader import async_get_integration
from pytest_homeassistant.common import MockConfigEntry

from custom_components.pulsar import currency
from custom_components.pulsar.const import DOMAIN, NAME, NOTIFIED_VERSION
from custom_components.pulsar.settings import (
    SettingsError,
    apply_change,
    music_setup_defaults,
)


async def test_music_setup_targets(hass):
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    group = er.async_get(hass).async_get_or_create("media_player", "music_assistant", "g")

    def change(**values):
        return apply_change(hass, entry, "music_setup", {**music_setup_defaults(), **values})

    for uri in (
        " ", "music://", "https://example.org", "FILE:///music",
        "music://user:pass@host", "music://playlist/1?token=x", "music://a b",
    ):
        with pytest.raises(SettingsError, match="invalid_uri"):
            change(wave=uri)
    for invalid in (
        {"step": 2}, {"enabled": "true"}, {"default": "favorites"},
        {"everywhere": group.id}, {"everywhere": group.id, "default": "resume"},
    ):
        with pytest.raises(SettingsError):
            change(**invalid)
    hass.states.async_set(group.entity_id, "idle", {"mass_player_type": "group"})
    ma = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
    ma.add_to_hass(hass)
    options = change(
        wave=" library://playlist/1 ", wave_server=ma.entry_id,
        default="wave", everywhere=group.id,
    )
    assert options["music_setup"]["wave"] == "library://playlist/1"
    hass.config_entries.async_update_entry(entry, options=options)
    hass.states.async_remove(group.entity_id)
    off = change(**{**options["music_setup"], "enabled": False})
    assert off["music_setup"]["everywhere"] == group.id
    hass.config_entries.async_update_entry(entry, options=off)
    with pytest.raises(SettingsError, match="invalid_entity"):
        change(**options["music_setup"])
    ma.mock_state(hass, ConfigEntryState.NOT_LOADED)
    second = MockConfigEntry(domain="music_assistant", state=ConfigEntryState.LOADED)
    second.add_to_hass(hass)
    try:
        for owner in (None, ma.entry_id):
            with pytest.raises(SettingsError, match="reselect_playlist"):
                change(wave="library://playlist/1", wave_server=owner, like=True)
        selected = change(wave="library://playlist/1", wave_server=second.entry_id)
        assert selected["music_setup"]["wave_server"] == second.entry_id
    finally:
        second.mock_state(hass, ConfigEntryState.NOT_LOADED)
    with patch.object(type(hass.config_entries), "async_loaded_entries", return_value=[1, 2]):
        with pytest.raises(SettingsError, match="multiple_servers"):
            change(default="library://playlist/1")
        assert change(default="resume")["music_setup"]["default"] == "resume"


def discovery(name, project_name="pulsar.satellite"):
    ip = ip_address("192.0.2.40")
    return ZeroconfServiceInfo(
        ip,
        [ip],
        6053,
        f"{name}.local.",
        "_esphomelib._tcp.local.",
        name,
        {"project_name": project_name},
    )


@pytest.mark.parametrize("source", [SOURCE_USER, SOURCE_ZEROCONF])
async def test_single_confirmation_creates_empty_entry(hass, source):
    flow = hass.config_entries.flow
    wrong_project = await flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=discovery("other", "other.satellite"),
    )
    assert wrong_project["type"] is FlowResultType.ABORT
    assert wrong_project["reason"] == "not_pulsar"

    async def start():
        return await flow.async_init(
            DOMAIN,
            context={"source": source},
            data=discovery("pulsar1") if source == SOURCE_ZEROCONF else None,
        )

    abandoned = await start()
    assert abandoned["step_id"] == "confirm"
    flow.async_abort(abandoned["flow_id"])
    assert hass.config_entries.async_entries(DOMAIN) == []

    confirm = await start()
    assert confirm["type"] is FlowResultType.FORM
    assert confirm["step_id"] == "confirm"
    assert confirm["data_schema"]({}) == {}
    for name in ("pulsar2", "pulsar3"):
        duplicate = await flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=discovery(name)
        )
        assert duplicate["type"] is FlowResultType.ABORT
        assert duplicate["reason"] == "already_in_progress"
    assert hass.config_entries.async_entries(DOMAIN) == []

    result = await flow.async_configure(confirm["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.title == NAME
    assert entry.unique_id == DOMAIN
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options == {}
    integration = await async_get_integration(hass, DOMAIN)
    assert entry.data == {NOTIFIED_VERSION: integration.version}
    assert not _async_get_or_create_notifications(hass)

    for next_source in (SOURCE_USER, SOURCE_ZEROCONF):
        duplicate = await flow.async_init(
            DOMAIN,
            context={"source": next_source},
            data=discovery("pulsar4") if next_source == SOURCE_ZEROCONF else None,
        )
        assert duplicate["type"] is FlowResultType.ABORT
        assert duplicate["reason"] == "single_instance_allowed"


@pytest.mark.parametrize(
    ("language", "text"), [("RU_ru", "Настройки навыков"), ("en-US", "Skill settings"), ("de", "Skill settings")]
)
async def test_version_notice_once_per_new_installed_version(hass, language, text):
    hass.config.language = language
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    integration = await async_get_integration(hass, DOMAIN)
    notices = _async_get_or_create_notifications(hass)
    with patch.object(type(integration), "version", "0.8.0"):
        assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.data[NOTIFIED_VERSION] == "0.8.0"
    assert not notices
    with patch.object(type(integration), "version", "0.8.1"):
        assert await hass.config_entries.async_reload(entry.entry_id)
        notice = notices["pulsar_update_0.8.1"]
        assert await hass.config_entries.async_reload(entry.entry_id)
        assert notices["pulsar_update_0.8.1"] is notice
    assert notice["title"] == "Pulsar 0.8.1"
    assert f"[{text}](/pulsar)" in notice["message"]
    assert (
        "https://github.com/Morvex885/pulsar/releases/tag/v0.8.1" in notice["message"]
    )
    for version in ("0.9.0", "0.7.0", "0.9.0"):
        with patch.object(type(integration), "version", version):
            assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.data[NOTIFIED_VERSION] == "0.9.0"
    assert set(notices) == {"pulsar_update_0.8.1", "pulsar_update_0.9.0"}


async def test_actions_during_source_change(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, options={"currency": True, "rates_sensor": "sensor.private_rates"}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    actions = (await async_get_all_descriptions(hass))[DOMAIN]
    assert actions["exchange_rate"]["fields"]["base"]["required"]
    assert actions["city_weather"]["fields"]["day"]["selector"]["number"]["max"] == 6
    for service in ("home_weather", "city_weather"):
        period = actions[service]["fields"]["period"]["selector"]["select"]
        assert period["translation_key"] == "period"
        assert period["options"] == ["current", "daily", "hourly"]
    when = actions["exchange_rate"]["fields"]["when"]["selector"]["select"]
    assert when["translation_key"] == "when"
    assert when["options"] == ["today", "tomorrow"]
    assert actions["home_weather"]["response"] == {"optional": False}

    hass.config_entries.async_update_entry(
        entry, options={"currency": True, "rates_builtin": True}
    )
    with patch.object(entry.runtime_data["rates"], "async_rates") as read:
        result = await hass.services.async_call(
            DOMAIN, "exchange_rate", {"base": "USD"}, blocking=True, return_response=True
        )
        assert result == {"error": "not_available"}
        read.assert_not_called()


async def test_builtin_rates_recover_immediately_after_invalid_publication_date(
    hass, aioclient_mock,
):
    entry = MockConfigEntry(domain=DOMAIN, options={"currency": True, "rates_builtin": True})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    url = "https://www.cbr-xml-daily.ru/daily_json.js"
    valute = {"USD": {"Value": 93.52, "Nominal": 1}}

    async def query():
        return await hass.services.async_call(
            DOMAIN, "exchange_rate", {"base": "USD"}, blocking=True, return_response=True,
        )

    aioclient_mock.get(url, json={"Date": "2026-02-30", "Valute": valute})
    assert await query() == {"error": "unavailable"}
    assert aioclient_mock.call_count == 1
    aioclient_mock.clear_requests()
    aioclient_mock.get(url, json={"Date": "2026-02-28T11:30:00+03:00", "Valute": valute})
    result = await query()
    assert result["converted"] == 93.52
    assert result["published_for"] == "2026-02-28"
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize("change", ["while_reading", "reload", "while_processing", None])
async def test_currency_fallback_uses_only_current_configuration(hass, change):
    entry = MockConfigEntry(domain=DOMAIN, options={
        "currency": True, "rates_builtin": True, "llm_agent": "conversation.fallback",
    })
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    handler = await currency.async_load(hass, entry)
    rates = currency.sensor_rates({"base": "USD", "rates": {"RUB": 93.52}})
    trigger = {
        "sentence": "Convert two pesos to RUB!",
        "id": "convert",
        "phrase_language": "en",
        "language": "en",
    }

    def disable_fallback():
        hass.config_entries.async_update_entry(entry, options={**entry.options, "llm_agent": None})

    async def read(_context):
        if change == "while_reading":
            disable_fallback()
        elif change == "reload":
            assert await hass.config_entries.async_reload(entry.entry_id)
        return rates

    async def process(*args, **kwargs):
        if change == "while_processing":
            disable_fallback()
        return {"response": {"speech": {"plain": {"speech": "Which peso?"}}}}

    with (
        patch.object(entry.runtime_data["rates"], "async_rates", side_effect=read),
        patch.object(currency, "async_action", side_effect=process) as action,
    ):
        answer = await handler(trigger, Context())
    assert answer == ("Which peso?" if change is None else "I couldn't identify the currency.")
    assert action.await_count == int(change not in ("while_reading", "reload"))


_ROOT = Path(__file__).parents[2]
_PULSAR_TRANSLATIONS = _ROOT / "custom_components" / DOMAIN / "translations"


def _flatten(obj, prefix=""):
    for key, value in obj.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            yield from _flatten(value, path)
        else:
            assert isinstance(value, str) and value.strip(), path
            yield path, value


def _placeholders(obj):
    return {
        path: {
            field
            for _, field, _, _ in Formatter().parse(value)
            if field is not None
        }
        for path, value in _flatten(obj)
    }


async def test_native_translations(hass):
    catalogs = {
        file.stem: json.loads(file.read_text(encoding="utf-8"))
        for file in _PULSAR_TRANSLATIONS.glob("*.json")
    }
    assert catalogs.keys() >= {"ru", "en"}
    baseline = _placeholders(catalogs["en"])
    for lang, resource in catalogs.items():
        assert _placeholders(resource) == baseline, lang
        assert "options" not in resource
        assert set(resource["config"]["step"]) == {"confirm"}
        assert "](/pulsar)" in resource["config"]["create_entry"]["default"]
        for category in ("config", "panel", "services", "selector"):
            prefix = f"component.{DOMAIN}.{category}."
            actual = await async_get_translations(hass, lang, category, [DOMAIN])
            expected = {
                prefix + path: value for path, value in _flatten(resource[category])
            }
            assert expected
            translated = {
                key: value for key, value in actual.items() if key.startswith(prefix)
            }
            assert translated == expected

    missing = await async_get_translations(hass, "qaa", "panel", [DOMAIN])
    english = await async_get_translations(hass, "en", "panel", [DOMAIN])
    assert missing == english


def test_supervisor_app_translations():
    catalogs = {
        file.stem: yaml.safe_load(file.read_text(encoding="utf-8"))
        for file in (_ROOT / "pulsar_alisa" / "translations").glob("*.yaml")
    }
    assert catalogs.keys() >= {"ru", "en"}
    baseline = _placeholders(catalogs["en"])
    assert "configuration.threads.name" in baseline
    assert "configuration.threads.description" in baseline
    for lang, resource in catalogs.items():
        assert _placeholders(resource) == baseline, lang
