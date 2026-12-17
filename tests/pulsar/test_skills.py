"""Независимое включение навыков в штатном Assist."""

import asyncio
from datetime import UTC, datetime
import json
from types import MappingProxyType, SimpleNamespace
from unittest.mock import MagicMock, patch

import probatio as p
import pytest
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_READ
from homeassistant.auth.permissions.entities import ENTITY_ENTITY_IDS
from homeassistant.components import conversation
from homeassistant.components.conversation import async_converse
from homeassistant.components.homeassistant.const import DATA_EXPOSED_ENTITIES
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import Context, SupportsResponse
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent, llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.pulsar.const import DOMAIN
from custom_components.pulsar.language import PACKS, base_language, language_code
from custom_components.pulsar.settings import music_setup_defaults
from custom_components.pulsar.speech.models import CurrencyReport, WeatherQuery, WeatherReport


def test_assist_language_regions():
    assert base_language("QAA_test") == "qaa"
    assert language_code("en-GB") == "en"
    assert language_code("RU_ru") == "ru"
    assert language_code("de", "ru-RU") == "ru"
    assert language_code(None) == "en"


@pytest.mark.parametrize("language", PACKS)
def test_speech_pack_contract(language):
    pack, english = PACKS[language], PACKS["en"]
    for skill in ("weather", "currency"):
        module = getattr(pack, skill)
        assert module.PHRASES.keys() == getattr(english, skill).PHRASES.keys()
        for phrases in module.PHRASES.values():
            assert phrases and all(phrase.strip() for phrase in phrases)
        assert module.UNAVAILABLE.strip()
    assert pack.currency.UNKNOWN.strip()
    assert isinstance(
        pack.weather.parse(pack.EXAMPLES["weather"][0], datetime(2026, 12, 15).date()),
        WeatherQuery,
    )
    report = WeatherReport("humidity", {"variant": "current", "humidity": 64})
    assert pack.weather.render(report).strip()
    query = pack.currency.parse({"id": "rate", "sentence": pack.EXAMPLES["currency"][0]})
    assert query is not None and query.base
    assert pack.currency.render(CurrencyReport("no_cbr", {})).strip()
    for name in ("MUSIC_PHRASES", "MUSIC_REPLIES", "EXAMPLES", "PROMPTS"):
        resource = getattr(pack, name)
        assert resource.keys() == getattr(english, name).keys()
        for value in resource.values():
            texts = (value,) if isinstance(value, str) else value
            assert texts and all(text.strip() for text in texts)


def test_no_sentence_template_routes_conflict():
    routes = {}
    for language, pack in PACKS.items():
        for skill, groups in (
            ("weather", pack.weather.PHRASES), ("currency", pack.currency.PHRASES),
            ("music", pack.MUSIC_PHRASES),
        ):
            for group, phrases in groups.items():
                route = (language, skill, group)
                for phrase in phrases:
                    assert routes.setdefault(phrase, route) == route, phrase


async def test_weather_and_rates_toggle_independently(hass):
    weather = "weather.test_house"
    sensor = "sensor.test_rates"
    hass.states.async_set(weather, "cloudy", {"humidity": 64})
    hass.states.async_set(
        sensor,
        "ok",
        {
            "Valute": {"JPY": {"Value": 61.25, "Previous": 60.0, "Nominal": 100}},
            "Date": "2026-01-15T00:00:00+03:00",
        },
    )
    context = Context()
    calls = []

    async def forecasts(call):
        assert call.context is context
        calls.append(call.data["type"])
        return {
            weather: {
                "forecast": [
                    {
                        "datetime": "2026-01-15T12:00:00+00:00",
                        "temperature": 2,
                        "condition": "cloudy",
                    }
                ]
            }
        }

    hass.services.async_register(
        "weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "weather": True,
            "currency": False,
            "weather_entity": weather,
            "rates_sensor": sensor,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    async def say(text, language="ru"):
        response = await async_converse(hass, text, None, context, language=language)
        return response.as_dict()["response"]["speech"]["plain"]["speech"]

    humidity = "Влажность на улице шестьдесят четыре процента."
    conversion = "Двести иен — это сто двадцать три рубля по курсу ЦБ."
    assert await say("какая влажность на улице") == humidity
    assert not calls
    english, russian = await asyncio.gather(
        say("Какая влажность на улице", "en-GB"),
        say("What's the humidity outside?", "RU_ru"),
    )
    assert "64 percent" in english and russian == humidity
    assert await say("какая влажность на улице", "qaa") == humidity
    assert await say("What's the humidity outside?", "qaa") == english
    assert await say("двести иен это сколько рублей") != conversion

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "weather": False, "currency": True}
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert await say("двести иен это сколько рублей") == conversion
    assert (await say("курс иены в рублях")).startswith("Сто иен по курсу ЦБ — ")
    assert await say("какая влажность на улице") != humidity
    assert not calls


async def test_custom_response_and_reset(hass, hass_ws_client):
    hass.config.language = "ru"
    weather = "weather.home"
    hass.states.async_set(weather, "cloudy", {"humidity": 64})
    calls = []

    async def forecasts(call):
        calls.append(call.data["type"])
        return {weather: {"forecast": [{"temperature": 18}]}}

    hass.services.async_register(
        "weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY
    )
    inactive_response = {"currency": "Курс: {{ answer }}"}
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "weather": True,
            "weather_entity": weather,
            "responses": inactive_response,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    question = "какая влажность на улице"
    question_en = "What's the humidity outside?"
    client = await hass_ws_client()

    async def say(text=question, language="ru"):
        result = await async_converse(hass, text, None, Context(), language=language)
        assert not calls
        return result.as_dict()["response"]["speech"]["plain"]["speech"]

    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/get", "entry_id": entry.entry_id}
    )
    response = await client.receive_json()
    assert response["success"], response
    snapshot = response["result"]

    async def customize(source):
        nonlocal snapshot
        await client.send_json_auto_id(
            {
                "type": f"{DOMAIN}/save",
                "entry_id": entry.entry_id,
                "revision": snapshot["revision"],
                "action": "response",
                "values": {"skill": "weather", "source": source},
            }
        )
        saved = await client.receive_json()
        assert saved["success"], saved
        assert saved["result"]["applied"] is True, saved
        snapshot = saved["result"]["snapshot"]

    original = await say()
    original_en = await say(question_en, "en")
    await customize("{{ sentence }}: {{ answer }}")
    assert await say() == f"{question}: {original}"
    await customize(
        "{% if language == 'en' %}Listen: {% else %}Слушай: {% endif %}{{ answer }}"
    )
    assert await say(question_en, "en-GB") == f"Listen: {original_en}"
    assert await say(question, "en-GB") == f"Listen: {original_en}"
    assert await say() == f"Слушай: {original}"

    hass.states.async_set(weather, "unavailable")
    unavailable = await async_converse(hass, question, None, Context(), language="ru")
    assert unavailable.as_dict()["response"]["speech"]["plain"]["speech"] == (
        "Слушай: Погода сейчас недоступна: сервис прогноза не отвечает."
    )
    hass.states.async_set(weather, "cloudy", {"humidity": 64})

    await customize("{{ 1 / 0 }}")
    assert await say() == original
    await customize("{{ '' }}")
    assert await say(question_en, "en") == original_en
    await customize(" \n ")
    assert await say() == original
    assert await say(question_en, "en") == original_en
    assert entry.options["responses"] == inactive_response


_HOME = "home_weather"
_CITY = "city_weather"
_RATES = "exchange_rate"
_PURCHASE = "Хватит ли ста тысяч рублей на покупку за тысячу долларов?"
_RUN = "Когда завтра лучше выйти на пробежку, чтобы не попасть под дождь?"


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir):
    return hass_tmp_config_dir


@pytest.fixture
def skill_now(hass, monkeypatch):
    now = datetime(2026, 12, 15, 10, tzinfo=UTC)
    with monkeypatch.context() as patch:
        patch.setattr(dt_util, "DEFAULT_TIME_ZONE", UTC)
        patch.setattr(dt_util, "now", lambda tz=None: now.astimezone(tz or UTC))
        patch.setattr(dt_util, "utcnow", lambda: now)
        yield now


@pytest.fixture
def skill_sources(hass, skill_now):
    registry = er.async_get(hass)
    house = registry.async_get_or_create("weather", "demo", "skill_forecast")
    sensor = registry.async_get_or_create("sensor", "demo", "skill_rates")
    hass.states.async_set(
        house.entity_id, "cloudy",
        {"humidity": 64, "temperature": 7, "temperature_unit": "°C", "private": "omit me"},
    )
    rates = {
        "Valute": {"USD": {"Value": 93.52, "Previous": 93.52, "Nominal": 1}},
        "Date": "2026-12-15T00:00:00+03:00",
    }
    hass.states.async_set(sensor.entity_id, "ok", rates)
    for entry in (house, sensor):
        async_expose_entity(hass, conversation.DOMAIN, entry.entity_id, True)
    calls = []

    async def forecasts(call):
        assert call.data["entity_id"] == house.entity_id
        period = call.data["type"]
        calls.append((period, call.context))
        rows = {
            "daily": [{"datetime": "2026-12-15", "condition": "cloudy", "temperature": 7}],
            "hourly": [
                {"datetime": "2026-12-15T07:00:00+00:00", "precipitation_probability": 0},
                {"datetime": "2026-12-16T08:00:00+00:00", "precipitation_probability": 90},
                {"datetime": "2026-12-16T11:00:00+00:00", "precipitation_probability": 0},
            ],
        }
        return {house.entity_id: {"forecast": rows[period]}}

    hass.services.async_register(
        "weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY
    )
    return SimpleNamespace(
        house=house.entity_id, sensor=sensor.entity_id, calls=calls, forecasts=forecasts,
        rates=rates, now=skill_now,
        options={"weather": True, "weather_entity": house.id, "currency": True,
                 "rates_sensor": sensor.id},
    )


async def _load_skills(hass, sources, **options):
    entry = MockConfigEntry(domain=DOMAIN, options=sources.options | options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry


async def _assist(hass, context=None, *, language="ru", assistant=conversation.DOMAIN,
                  device_id=None, api_id=llm.LLM_API_ASSIST, platform="test", agent_id=None):
    return await llm.async_get_api(
        hass, api_id, llm.LLMContext(platform, context, language, assistant, device_id, agent_id)
    )


def _skill_tools(api):
    prefix = f"{DOMAIN}__"
    return {
        tool.name.removeprefix(prefix): tool
        for tool in api.tools if tool.name.startswith(prefix)
    }


async def _tool(api, operation, **args):
    return await api.async_call_tool(llm.ToolInput(f"{DOMAIN}__{operation}", args))


async def _error(api, operation, error, **args):
    result = await _tool(api, operation, **args)
    assert result.error is True
    assert result.data == {"error": error}


def _mock_http(monkeypatch, provider, *payloads):
    client = MagicMock()
    responses = []
    for payload in payloads:
        response = MagicMock(status=200, headers={})
        response.content.iter_chunked.return_value.__aiter__.return_value = [json.dumps(payload).encode()]
        request = MagicMock()
        request.__aenter__.return_value = response
        responses.append(request)
    client.get.side_effect = responses
    monkeypatch.setattr(provider, "async_get_clientsession", lambda hass: client)
    return client


async def test_assist_skill_metadata_and_queries(hass, hass_owner_user, skill_sources, monkeypatch):
    from custom_components.pulsar import city_weather, currency

    await _load_skills(hass, skill_sources, weather_cities=True)
    city_http = _mock_http(
        monkeypatch, city_weather,
        {"results": [{"name": "Rome", "country": "Italy", "admin1": "Lazio",
                      "latitude": 41.9, "longitude": 12.5, "timezone": "Europe/Rome"}]},
        {"current": {"time": int(skill_sources.now.timestamp()),
                     "temperature_2m": 14, "weather_code": 0}},
    )
    rates_http = _mock_http(monkeypatch, currency)
    voice_context = Context()
    russian = await _assist(hass, voice_context, language="ru-RU")
    english = await _assist(hass, language="en-GB")
    assert set(_skill_tools(russian)) == set(_skill_tools(english)) == {_HOME, _CITY, _RATES}
    assert "Передавай quote только" in russian.api_prompt and "not retail quotes" not in russian.api_prompt
    assert "not retail quotes" in english.api_prompt and "Omit quote" in english.api_prompt
    assert skill_sources.house not in english.api_prompt
    assert skill_sources.sensor not in english.api_prompt
    assert skill_sources.calls == []
    city_http.get.assert_not_called()
    rates_http.get.assert_not_called()
    other = await _assist(
        hass, Context(user_id=hass_owner_user.id), api_id=llm.LLM_API_HOME_ASSISTANT
    )
    assert not _skill_tools(other)
    assert "not retail quotes" not in other.api_prompt

    required_and_optional = {
        _HOME: ({"period"}, {"day"}),
        _CITY: ({"city", "period"}, {"day"}),
        _RATES: ({"base"}, {"quote", "amount", "when"}),
    }
    for operation, tool in _skill_tools(english).items():
        schema = json.loads(json.dumps(p.to_openapi(tool.parameters, openapi_version="3.1.0")))
        required, optional = required_and_optional[operation]
        assert set(schema["required"]) == required
        assert set(schema["properties"]) == required | optional
        assert schema["additionalProperties"] is False
        assert tool.integration == DOMAIN
        assert tool.annotations == llm.ToolAnnotations(
            read_only=True, destructive=False, idempotent=True, open_world=True
        )

    for operation, args in (
        (_HOME, {}), (_HOME, {"period": "weekly"}),
        (_HOME, {"period": "current", "day": 1}),
        (_HOME, {"period": "hourly", "day": True}),
        (_HOME, {"period": "hourly", "day": 0.0}),
        (_HOME, {"period": "hourly", "day": 7}),
        (_HOME, {"period": "current", "entity_id": skill_sources.house}),
        (_CITY, {"period": "current"}), (_CITY, {"city": "55.7, 37.6", "period": "current"}),
        (_RATES, {}), (_RATES, {"base": "USD", "quote": "руб"}),
        (_RATES, {"base": "USD", "when": "yesterday"}),
        *((_RATES, {"base": "USD", "amount": amount})
          for amount in (True, "1", -1, float("nan"), float("inf"))),
    ):
        await _error(russian, operation, "invalid_arguments", **args)
    assert not skill_sources.calls
    city_http.get.assert_not_called()
    rates_http.get.assert_not_called()

    result = await _tool(english, _HOME, period="current", day=0)
    assert not result.error and result.data["source"] == "home_assistant"
    [row] = result.data["rows"]
    assert row["humidity"] == 64 and row["temperature"] == 7
    assert "private" not in row and skill_sources.house not in json.dumps(result.data)
    assert not skill_sources.calls

    result = await _tool(russian, _HOME, period="hourly")
    assert not result.error
    assert [row["time"] for row in result.data["rows"]] == ["2026-12-15T07:00:00+00:00"]
    assert skill_sources.calls == [("hourly", voice_context)]
    await _error(russian, _HOME, "no_forecast", period="hourly", day=6)
    result = await _tool(russian, _RATES, base="usd")
    assert not result.error
    assert (
        result.data["base"], result.data["quote"], result.data["amount"],
        result.data["converted"], result.data["when"],
    ) == ("USD", "RUB", 1, 93.52, "today")
    await _error(russian, _RATES, "unknown_currency", base="ZZZ")
    hass.states.async_set(skill_sources.sensor, "unavailable")
    await _error(russian, _RATES, "unavailable", base="USD")
    rates_http.get.assert_not_called()

    result = await _tool(english, _CITY, city="Rome", period="current")
    assert not result.error and result.data["source"] == "open_meteo"
    assert result.data["location"]["name"] == "Rome"
    assert result.data["rows"][0]["temperature"] == 14
    geocoding, forecast = city_http.get.call_args_list
    assert geocoding.kwargs["params"]["language"] == "en"
    assert geocoding.kwargs["params"]["name"] == "Rome"
    assert forecast.kwargs["params"]["latitude"] == 41.9
    assert forecast.kwargs["params"]["longitude"] == 12.5


async def test_city_uses_system_units_without_reading_private_home(hass, skill_sources, monkeypatch):
    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
    from custom_components.pulsar import city_weather

    monkeypatch.setattr(hass.config, "units", US_CUSTOMARY_SYSTEM)
    await _load_skills(hass, skill_sources, weather_cities=True)
    async_expose_entity(hass, conversation.DOMAIN, skill_sources.house, False)
    api = await _assist(hass, language="ru")
    _mock_http(
        monkeypatch, city_weather,
        {"results": [{"name": "Rome", "country": "Italy", "admin1": "Lazio",
                      "latitude": 41.9, "longitude": 12.5, "timezone": "Europe/Rome"}]},
        {"current": {"time": int(skill_sources.now.timestamp()),
                     "temperature_2m": 0, "wind_speed_10m": 10, "weather_code": 0}},
    )
    states = type(hass.states)
    with patch.object(states, "get", autospec=True, side_effect=states.get) as read:
        result = await _tool(api, _CITY, city="Rome", period="current")
    assert skill_sources.house not in {call.args[1] for call in read.call_args_list}
    assert not result.error
    row, = result.data["rows"]
    assert row["temperature"] == 32
    assert row["wind_speed"] == pytest.approx(22.3694, abs=0.001)
    assert result.data["units"]["temperature"] == "°F"
    assert result.data["units"]["wind_speed"] == "mph"


async def test_assist_skill_availability_follows_reload_and_unload(hass, skill_sources, monkeypatch):
    from custom_components.pulsar import city_weather

    city_http = _mock_http(monkeypatch, city_weather)
    assert await async_setup_component(hass, "llm", {})
    assert not _skill_tools(await _assist(hass))
    entry = await _load_skills(hass, skill_sources, currency=False, weather_cities=True)
    weather = await _assist(hass)
    assert set(_skill_tools(weather)) == {_HOME, _CITY}

    hass.config_entries.async_update_entry(entry, options={**entry.options, "weather": False})
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert not _skill_tools(await _assist(hass))
    await _error(weather, _HOME, "not_available", period="current")
    await _error(weather, _CITY, "not_available", city="Rome", period="current")

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "weather_cities": False, "currency": True}
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    currency = await _assist(hass)
    assert set(_skill_tools(currency)) == {_RATES}
    assert not (await _tool(currency, _RATES, base="USD")).error

    duplicate = await _load_skills(hass, skill_sources)
    assert not _skill_tools(await _assist(hass))
    await _error(currency, _RATES, "not_available", base="USD")
    await hass.config_entries.async_remove(duplicate.entry_id)
    assert set(_skill_tools(await _assist(hass))) == {_RATES}

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not _skill_tools(await _assist(hass))
    await _error(currency, _RATES, "not_available", base="USD")
    assert await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    assert not _skill_tools(await _assist(hass))
    assert not skill_sources.calls
    city_http.get.assert_not_called()


async def test_assist_sources_must_be_exposed_and_enabled(hass, skill_sources, monkeypatch):
    await _load_skills(hass, skill_sources, weather_cities=True)
    api = await _assist(hass)
    assert set(_skill_tools(api)) == {_HOME, _CITY, _RATES}
    assert set(_skill_tools(await _assist(hass, assistant="cloud.alexa"))) == {_CITY}

    async_expose_entity(hass, conversation.DOMAIN, skill_sources.house, False)
    assert set(_skill_tools(await _assist(hass))) == {_CITY, _RATES}
    await _error(api, _HOME, "not_available", period="hourly")
    async_expose_entity(hass, conversation.DOMAIN, skill_sources.house, True)
    er.async_get(hass).async_update_entity(
        skill_sources.sensor, disabled_by=er.RegistryEntryDisabler.USER
    )
    assert set(_skill_tools(await _assist(hass))) == {_HOME, _CITY}
    await _error(api, _RATES, "not_available", base="USD")
    with monkeypatch.context() as patch:
        patch.delitem(hass.data, DATA_EXPOSED_ENTITIES)
        await _error(api, _HOME, "not_available", period="hourly")
    assert not skill_sources.calls


async def test_assist_skill_checks_read_permissions_and_active_user(
    hass, hass_read_only_user, skill_sources, monkeypatch,
):
    from custom_components.pulsar import currency

    entry = await _load_skills(hass, skill_sources)
    limited = MockUser().add_to_hass(hass)
    limited.mock_policy(
        {CAT_ENTITIES: {ENTITY_ENTITY_IDS: {skill_sources.sensor: {POLICY_READ: True}}}}
    )
    api = await _assist(hass, Context(user_id=limited.id))
    assert not (await _tool(api, _RATES, base="USD")).error
    await _error(api, _HOME, "not_available", period="hourly")
    limited.mock_policy({})
    await _error(api, _RATES, "not_available", base="USD")

    reader = await _assist(hass, Context(user_id=hass_read_only_user.id))
    assert not (await _tool(reader, _HOME, period="current")).error
    assert not (await _tool(reader, _RATES, base="USD")).error
    for user_id in (MockUser(is_active=False).add_to_hass(hass).id, "missing-user"):
        denied = await _assist(hass, Context(user_id=user_id))
        await _error(denied, _HOME, "not_available", period="hourly")
        await _error(denied, _RATES, "not_available", base="USD")
    assert not skill_sources.calls

    # Источнику ЦБ без сущности не нужно разрешение на чтение сенсора.
    hass.config_entries.async_update_entry(entry, options={**entry.options, "rates_builtin": True})
    assert await hass.config_entries.async_reload(entry.entry_id)
    client = _mock_http(monkeypatch, currency, skill_sources.rates)
    async_expose_entity(hass, conversation.DOMAIN, skill_sources.sensor, False)
    assert (await _tool(api, _RATES, base="USD")).data["converted"] == 93.52
    client.get.assert_called_once()


@pytest.mark.parametrize("change", ["unexpose", "reload", "unload"])
async def test_assist_discards_an_in_flight_result_after_access_changes(hass, skill_sources, change):
    entry = await _load_skills(hass, skill_sources)
    api = await _assist(hass)
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_forecast(call):
        started.set()
        await release.wait()
        return await skill_sources.forecasts(call)

    hass.services.async_register(
        "weather", "get_forecasts", delayed_forecast, supports_response=SupportsResponse.ONLY
    )
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        result = tasks.create_task(_tool(api, _HOME, period="hourly", day=1))
        await started.wait()
        if change == "unexpose":
            async_expose_entity(hass, conversation.DOMAIN, skill_sources.house, False)
        elif change == "reload":
            assert await hass.config_entries.async_reload(entry.entry_id)
        else:
            assert await hass.config_entries.async_unload(entry.entry_id)
        release.set()
    assert result.result().error is True
    assert result.result().data == {"error": "not_available"}
    if change == "reload":
        assert not (await _tool(api, _HOME, period="hourly", day=1)).error


@pytest.mark.parametrize("change", ["reload", "unload"])
async def test_local_response_is_discarded_after_unload(hass, skill_sources, change):
    entry = await _load_skills(hass, skill_sources, responses={"weather": "Старый прогноз"})
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(call):
        started.set()
        await release.wait()
        return await skill_sources.forecasts(call)

    hass.services.async_register(
        "weather", "get_forecasts", delayed, supports_response=SupportsResponse.ONLY
    )

    async def ask():
        result = await async_converse(hass, "прогноз погоды на завтра", None, Context(), language="ru")
        return result.as_dict()["response"]["speech"]["plain"]["speech"]

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        result = tasks.create_task(ask())
        await started.wait()
        if change == "reload":
            assert await hass.config_entries.async_reload(entry.entry_id)
        else:
            assert await hass.config_entries.async_unload(entry.entry_id)
        release.set()
    assert result.result() == "Не удалось подтвердить результат."
    if change == "reload":
        assert await ask() == "Старый прогноз"


class _PipelineAgent(conversation.AbstractConversationAgent):
    supported_languages = ["ru", "en"]

    def __init__(self, hass):
        self.hass = hass
        self.calls = []

    async def async_process(self, user_input):
        api = await llm.async_get_api(
            self.hass, llm.LLM_API_ASSIST, user_input.as_llm_context("test")
        )
        if user_input.text == _PURCHASE:
            operation = _RATES
            args = {"base": "USD", "quote": "RUB", "amount": 1000, "when": "today"}
        else:
            assert user_input.text == _RUN
            operation = _HOME
            args = {"period": "hourly", "day": 1}
        self.calls.append((operation, args))
        result = await _tool(api, operation, **args)
        assert not result.error, result.data
        response = intent.IntentResponse(user_input.language)
        if operation == _RATES:
            cost = result.data["converted"]
            response.async_set_speech(f"{'Хватит' if cost <= 100_000 else 'Не хватит'}: {cost:g} RUB.")
        else:
            dry = next(row for row in result.data["rows"] if row.get("precipitation_probability") == 0)
            response.async_set_speech(f"Сухой час: {dry['time']}.")
        return conversation.ConversationResult(response, user_input.conversation_id)


@pytest.mark.parametrize(
    ("prefer_local_intents", "language"), [(False, "ru"), (True, "ru"), (True, "en")]
)
async def test_skills_through_text_assist_pipeline(
    hass, hass_ws_client, skill_sources, prefer_local_intents, language,
):
    assert await async_setup_component(hass, "assist_pipeline", {})
    await _load_skills(hass, skill_sources)
    agent_entry = MockConfigEntry(domain="test", title="Pulsar test conversation")
    agent_entry.add_to_hass(hass)
    agent = _PipelineAgent(hass)
    conversation.async_set_agent(hass, agent_entry, agent)
    try:
        client = await hass_ws_client()
        await client.send_json_auto_id(
            {"type": "assist_pipeline/pipeline/create", "name": "Pulsar text test",
             "language": language, "conversation_language": language,
             "conversation_engine": agent_entry.entry_id,
             "prefer_local_intents": prefer_local_intents,
             "stt_engine": None, "stt_language": None, "tts_engine": None,
             "tts_language": None, "tts_voice": None, "wake_word_entity": None,
             "wake_word_id": None}
        )
        reply = await client.receive_json()
        assert reply["success"], reply
        pipeline = reply["result"]
        assert pipeline["prefer_local_intents"] is prefer_local_intents

        async def run(text):
            await client.send_json_auto_id(
                {"type": "assist_pipeline/run", "pipeline": pipeline["id"],
                 "start_stage": "intent", "end_stage": "intent", "input": {"text": text}}
            )
            reply = await client.receive_json()
            assert reply["success"], reply
            events = {}
            async with asyncio.timeout(5):
                while "run-end" not in events:
                    event = (await client.receive_json())["event"]
                    assert event["type"] != "error", event
                    events[event["type"]] = event.get("data", {})
            result = events["intent-end"]
            return (
                result["processed_locally"],
                result["intent_output"]["response"]["speech"]["plain"]["speech"],
            )

        if language == "en":
            local, answer = await run(PACKS["en"].EXAMPLES["currency"][0])
            assert local and "93 rubles and 52 kopecks" in answer
            assert not agent.calls
            return

        assert await run("Курс доллара") == (
            True, "Доллар по курсу ЦБ — девяносто три рубля пятьдесят две копейки, как и накануне."
        )
        assert await run("Какая влажность на улице?") == (
            True, "Влажность на улице шестьдесят четыре процента."
        )
        assert not agent.calls
        assert not skill_sources.calls

        assert await run(_PURCHASE) == (False, "Хватит: 93520 RUB.")
        assert agent.calls == [(_RATES, {"base": "USD", "quote": "RUB", "amount": 1000, "when": "today"})]
        assert await run(_RUN) == (False, "Сухой час: 2026-12-16T11:00:00+00:00.")
        assert agent.calls[1:] == [(_HOME, {"period": "hourly", "day": 1})]
        assert [period for period, _ in skill_sources.calls] == ["hourly"]
    finally:
        conversation.async_unset_agent(hass, agent_entry)


class _PlayerList(llm.Tool):
    integration = "mcp"
    name = "music-assistant__get_players"

    def __init__(self, player_id):
        self.player_id = player_id

    async def async_call(self, hass, tool_input, llm_context):
        return llm.ToolResult(data={"players": [{"player_id": self.player_id}]})


class _MusicAPI(llm.API):
    def __init__(self, hass, api_id, player_id):
        super().__init__(hass=hass, id=api_id, name="Music Assistant")
        self.tools = [_PlayerList(player_id)]

    async def async_get_api_instance(self, llm_context):
        return llm.APIInstance(self, "MCP test server", llm_context, self.tools)


@pytest.fixture
async def music_context(hass):
    config_entries = []

    def config(domain, data, state=ConfigEntryState.LOADED):
        entry = MockConfigEntry(domain=domain, data=data, state=state, title="Music Assistant")
        entry.add_to_hass(hass)
        config_entries.append(entry)
        return entry

    def add_mcp(url, player_id, *, slug=None, server_name="Music Assistant"):
        data = {"url": url, "server_name": server_name}
        if slug:
            data["slug"] = slug
        mcp = config("mcp", data)
        api = _MusicAPI(hass, f"mcp-{slug or mcp.entry_id}", player_id)
        mcp.async_on_unload(llm.async_register_api(hass, api))
        return mcp, api.id

    ma = config("music_assistant", {"url": "http://test-music:8094"})
    ma.runtime_data = SimpleNamespace()
    source = config("esphome", {}, ConfigEntryState.NOT_LOADED)
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    rooms = ar.async_get(hass)
    speakers = []
    for index, name in enumerate(('Тест "Кухня"\nданные', "Тест Студия", "Тест Балкон")):
        area = rooms.async_create(f"Room {index}")
        device = devices.async_get_or_create(
            config_entry_id=source.entry_id,
            identifiers={("esphome", f"mic-{index}")},
            name=name,
        )
        device = devices.async_update_device(device.id, area_id=area.id)
        satellite = entities.async_get_or_create(
            "assist_satellite", "esphome", f"mic-{index}", device_id=device.id
        )
        hass.states.async_set(satellite.entity_id, "idle")
        player_id = f"ma-private-player:{index}"
        output = devices.async_get_or_create(
            config_entry_id=ma.entry_id,
            identifiers={("music_assistant", player_id)},
            name=name,
        )
        devices.async_update_device(output.id, area_id=area.id)
        player = entities.async_get_or_create(
            "media_player", "music_assistant", player_id,
            suggested_object_id=f"example_speaker_{index}", config_entry=ma,
            device_id=output.id,
        )
        hass.states.async_set(
            player.entity_id, "idle",
            {"supported_features": MediaPlayerEntityFeature.PLAY_MEDIA},
        )
        async_expose_entity(hass, "conversation", player.entity_id, True)
        speakers.append((device, satellite, player))

    mcp, api_id = add_mcp(
        "http://test-music:8094/mcp/example-private-path",
        speakers[0][2].unique_id, slug="test_music",
    )

    def add_agent(platform, selected):
        agent_entry = config(platform, {})
        subentry = ConfigSubentry(
            subentry_type="conversation", title="Agent", unique_id=None,
            data=MappingProxyType({CONF_LLM_HASS_API: selected}),
        )
        hass.config_entries.async_add_subentry(agent_entry, subentry)
        agent = entities.async_get_or_create(
            conversation.DOMAIN, platform, f"{platform}-agent", config_entry=agent_entry,
            config_subentry_id=subentry.subentry_id,
        )
        hass.states.async_set(agent.entity_id, "unknown", {
            "supported_features": conversation.ConversationEntityFeature.CONTROL,
        })
        return agent, agent_entry, subentry

    agent, agent_entry, subentry = add_agent("open_router", [llm.LLM_API_ASSIST, api_id])

    def select(*apis):
        hass.config_entries.async_update_subentry(
            agent_entry, subentry, data={CONF_LLM_HASS_API: list(apis)}
        )

    entry = MockConfigEntry(
        domain=DOMAIN,
        options={"music_setup": {**music_setup_defaults(), "agent_context": True}},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    yield SimpleNamespace(
        entry=entry, speakers=speakers, mcp=mcp, api_id=api_id, config=config,
        add_mcp=add_mcp, agent=agent, subentry=subentry, select=select, add_agent=add_agent,
    )

    for config_entry in config_entries:
        config_entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def _music_api(hass, music, device_id, language="ru", *, context=None, api_id=None):
    return await _assist(
        hass, context if context is not None else Context(), device_id=device_id,
        language=language, platform=music.agent.platform, agent_id=music.agent.entity_id,
        api_id=music.subentry.data[CONF_LLM_HASS_API] if api_id is None else api_id,
    )


def _assert_no_music_target(api, music, *, ask=False):
    assert (PACKS["ru"].PROMPTS["music_ask"] in api.api_prompt) is ask
    assert all(pack.PROMPTS["music_heading"] not in api.api_prompt for pack in PACKS.values())
    assert all(player.unique_id not in api.api_prompt for _, _, player in music.speakers)


async def test_music_and_skill_contexts_keep_separate_access(hass, music_context, skill_sources):
    entry = music_context.entry
    device, _, player = music_context.speakers[0]
    hass.config_entries.async_update_entry(entry, options={**entry.options, **skill_sources.options})
    assert await hass.config_entries.async_reload(entry.entry_id)

    async_expose_entity(hass, conversation.DOMAIN, skill_sources.house, False)
    api = await _music_api(hass, music_context, device.id, "en-GB")
    assert set(_skill_tools(api)) == {_RATES}
    assert "not retail quotes" in api.api_prompt
    assert player.unique_id in api.api_prompt
    assert (await _tool(api, _RATES, base="USD")).data["converted"] == 93.52

    async_expose_entity(hass, conversation.DOMAIN, skill_sources.house, True)
    api = await _music_api(hass, music_context, device.id)
    assert set(_skill_tools(api)) == {_HOME, _RATES}
    assert player.unique_id in api.api_prompt
    assert "Плеер Music Assistant у микрофона" in api.api_prompt
    assert "погода дома" in api.api_prompt
    english = await _music_api(hass, music_context, device.id, "en-US")
    assert "Music Assistant player at the microphone" in english.api_prompt
    assert "weather at home" in english.api_prompt
    async_expose_entity(hass, conversation.DOMAIN, skill_sources.house, False)
    await _error(api, _HOME, "not_available", period="hourly")
    assert not skill_sources.calls

    outside = await _music_api(hass, music_context, device.id, api_id=music_context.api_id)
    assert not _skill_tools(outside)
    _assert_no_music_target(outside, music_context)

    music_context.select(llm.LLM_API_ASSIST)
    assist_only = await _music_api(hass, music_context, device.id)
    assert set(_skill_tools(assist_only)) == {_RATES}
    _assert_no_music_target(assist_only, music_context)

    music_context.select(music_context.api_id)
    stale = await _music_api(
        hass, music_context, device.id, api_id=[llm.LLM_API_ASSIST, music_context.api_id]
    )
    _assert_no_music_target(stale, music_context)
    assert set(_skill_tools(stale)) == {_RATES}


async def test_music_context_assist_targets_only_the_current_microphone(hass, music_context):
    speakers = music_context.speakers
    for language, (device, _, player) in zip(("ru-RU", "en-GB", "ru"), speakers, strict=True):
        api = await _music_api(hass, music_context, device.id, language)
        prompt_line = next(line for line in api.api_prompt.splitlines() if '{"name":' in line)
        assert json.loads(prompt_line[prompt_line.index("{"):]) == {
            "name": device.name, "player_id": player.unique_id,
        }
        priority = "takes priority" if language == "en-GB" else "Явно названная цель важнее"
        assert priority in api.api_prompt
        assert all(
            other.unique_id not in api.api_prompt
            for _, _, other in speakers if other.id != player.id
        )
        assert player.entity_id not in prompt_line and device.id not in prompt_line
        assert not _skill_tools(api)
        assert _PlayerList.name in {tool.name for tool in api.tools}

    device, satellite, player = speakers[0]

    async def assert_no_target(device_id):
        api = await _music_api(hass, music_context, device_id)
        _assert_no_music_target(api, music_context, ask=True)

    await assert_no_target(None)
    await assert_no_target("nonexistent-device")
    async_expose_entity(hass, "conversation", player.entity_id, False)
    await assert_no_target(device.id)
    async_expose_entity(hass, "conversation", player.entity_id, True)
    er.async_get(hass).async_update_entity(
        satellite.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await assert_no_target(device.id)


@pytest.mark.parametrize("disabled_option", ("agent_context", "enabled"))
async def test_music_context_revokes_consent_before_reload(hass, music_context, disabled_option):
    entry = music_context.entry
    device, _, player = music_context.speakers[0]
    assert player.unique_id in (await _music_api(hass, music_context, device.id)).api_prompt
    hass.config_entries.async_update_entry(
        entry, options={"music_setup": {**entry.options["music_setup"], disabled_option: False}}
    )
    _assert_no_music_target(await _music_api(hass, music_context, device.id), music_context)
    assert await hass.config_entries.async_reload(entry.entry_id)
    _assert_no_music_target(await _music_api(hass, music_context, device.id), music_context)


async def test_music_context_follows_integration_unload(hass, music_context):
    device, _, player = music_context.speakers[0]
    assert player.unique_id in (await _music_api(hass, music_context, device.id)).api_prompt
    assert await hass.config_entries.async_unload(music_context.entry.entry_id)
    _assert_no_music_target(await _music_api(hass, music_context, device.id), music_context)


async def test_music_context_requires_current_supported_conversation_agent(hass, music_context):
    device, _, _ = music_context.speakers[0]
    apis = music_context.subentry.data[CONF_LLM_HASS_API]
    unknown, _, _ = music_context.add_agent("extended_openai_conversation", apis)
    invalid, _, _ = music_context.add_agent("ollama", [*apis, 42])
    agent = music_context.agent
    for platform, agent_id in (
        (agent.platform, None),
        (agent.platform, conversation.HOME_ASSISTANT_AGENT),
        (agent.platform, "conversation.not_registered"),
        (unknown.platform, unknown.entity_id),
        (unknown.platform, agent.entity_id),
        (invalid.platform, invalid.entity_id),
    ):
        api = await _assist(
            hass, Context(), device_id=device.id, platform=platform, agent_id=agent_id,
            api_id=apis,
        )
        _assert_no_music_target(api, music_context)

    er.async_get(hass).async_update_entity(
        agent.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    _assert_no_music_target(await _music_api(hass, music_context, device.id), music_context)


async def test_music_context_requires_read_access_to_player(hass, music_context):
    device, _, player = music_context.speakers[0]
    user = MockUser().add_to_hass(hass)
    user.mock_policy(
        {CAT_ENTITIES: {ENTITY_ENTITY_IDS: {player.entity_id: {POLICY_READ: True}}}}
    )

    context = Context(user_id=user.id)
    api = await _music_api(hass, music_context, device.id, context=context)
    assert player.unique_id in api.api_prompt
    user.mock_policy({})

    inactive = MockUser(is_active=False).add_to_hass(hass)
    inactive.mock_policy(
        {CAT_ENTITIES: {ENTITY_ENTITY_IDS: {player.entity_id: {POLICY_READ: True}}}}
    )
    for user_id in (user.id, inactive.id, "missing-user"):
        api = await _music_api(hass, music_context, device.id, context=Context(user_id=user_id))
        _assert_no_music_target(api, music_context, ask=True)


async def test_music_context_does_not_use_exposure_to_resolve_ambiguity(hass, music_context):
    device, _, player = music_context.speakers[0]
    other = music_context.speakers[1][2]
    devices = dr.async_get(hass)
    devices.async_update_device(other.device_id, area_id=device.area_id)
    devices.async_update_device(device.id, name="Name with no match")
    async_expose_entity(hass, "conversation", other.entity_id, False)
    hass.states.async_set(other.entity_id, "unavailable")

    api = await _music_api(hass, music_context, device.id)
    _assert_no_music_target(api, music_context, ask=True)

    er.async_get(hass).async_update_entity(
        other.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    api = await _music_api(hass, music_context, device.id)
    assert player.unique_id in api.api_prompt


async def test_music_context_rejects_identical_player_ids_on_multiple_servers(hass, music_context):
    device, _, player = music_context.speakers[0]

    async def assert_no_target():
        _assert_no_music_target(await _music_api(hass, music_context, device.id), music_context)

    second_mcp, second_api = music_context.add_mcp(
        "http://different-music:8095/mcp", player.unique_id
    )
    for api_id in (music_context.api_id, second_api):
        api = await _music_api(hass, music_context, device.id, api_id=api_id)
        result = await api.async_call_tool(llm.ToolInput(_PlayerList.name, {}))
        assert result.data == {"players": [{"player_id": player.unique_id}]}
    await assert_no_target()

    second_mcp.mock_state(hass, ConfigEntryState.NOT_LOADED)
    second_ma = music_context.config(
        "music_assistant", {"url": "http://different-music:8095"}, ConfigEntryState.NOT_LOADED
    )
    await assert_no_target()
    second_ma.mock_state(hass, ConfigEntryState.LOADED)
    await assert_no_target()
    second_ma.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.config_entries.async_set_disabled_by(second_ma.entry_id, ConfigEntryDisabler.USER)
    assert player.unique_id in (await _music_api(hass, music_context, device.id)).api_prompt

    # Без зарегистрированного API и после выгрузки подсказки нет.
    first_mcp = music_context.mcp
    original = first_mcp.data
    hass.config_entries.async_update_entry(
        first_mcp, data={**original, "url": "http://test-music:8095/mcp/private"}
    )
    await assert_no_target()
    hass.config_entries.async_update_entry(first_mcp, data={**original, "slug": "not_registered"})
    await assert_no_target()
    hass.config_entries.async_update_entry(first_mcp, data=original)
    first_mcp.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await assert_no_target()

    # Оставшийся API не принадлежит серверу, на котором зарегистрирован плеер.
    second_mcp.mock_state(hass, ConfigEntryState.LOADED)
    music_context.select(llm.LLM_API_ASSIST, second_api)
    await assert_no_target()

    # Отображаемое название не заменяет идентификатор MCP сервера.
    hass.config_entries.async_update_entry(
        second_mcp, data={"url": "http://test-music:8094/mcp", "server_name": "Other"}
    )
    await assert_no_target()

    # Вне Supervisor стандартный путь на том же origin связывается и без slug.
    hass.config_entries.async_update_entry(
        second_mcp,
        data={"url": "http://test-music:8094/mcp", "server_name": "Music Assistant"},
    )
    assert player.unique_id in (await _music_api(hass, music_context, device.id)).api_prompt

    music_context.select(llm.LLM_API_ASSIST, music_context.api_id)
    await assert_no_target()
