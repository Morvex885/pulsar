"""Ответы о погоде на фиксированном прогнозе Home Assistant."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from hassil import is_match, parse_sentence
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_READ
from homeassistant.auth.permissions.entities import ENTITY_ENTITY_IDS
from homeassistant.components.conversation import async_converse
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.pulsar.const import DOMAIN
from custom_components.pulsar.weather import (
    PHRASES,
    async_home_weather,
    async_load,
)

UNAVAILABLE = "Погода сейчас недоступна: сервис прогноза не отвечает."
UNAVAILABLE_EN = "Weather is unavailable right now: the forecast service is not responding."
CURRENT = {
    "temperature": 5,
    "apparent_temperature": 2,
    "wind_speed": 18,
    "wind_speed_unit": "km/h",
    "wind_bearing": 270,
    "pressure": 1000,
    "pressure_unit": "hPa",
    "humidity": 64,
}


def forecast(day, hour, temperature, condition, wind_speed=18, **extra):
    return {
        "datetime": datetime(2026, 12, day, hour, tzinfo=UTC).isoformat(),
        "temperature": temperature,
        "condition": condition,
        "wind_speed": wind_speed,
        "wind_bearing": 90,
        "precipitation": 2 if condition == "rainy" else 0,
        **extra,
    }


FORECASTS = {
    "daily": [
        forecast(13, 0, 8, "rainy", templow=1),
        forecast(14, 0, 8, "rainy", templow=-1),
        forecast(15, 0, 12, "sunny", templow=1),
    ],
    "hourly": [
        forecast(13, 10, 5, "cloudy"),
        forecast(13, 12, 7, "rainy"),
        forecast(13, 14, 8, "cloudy"),
        forecast(14, 2, 1, "clear-night"),
        forecast(14, 7, 3, "cloudy"),
        forecast(14, 9, 4, "rainy", wind_speed=36),
        forecast(14, 11, 5, "rainy"),
    ],
}


@pytest.fixture
def fixed_time(hass, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(dt_util, "DEFAULT_TIME_ZONE", UTC)
        patch.setattr(dt_util, "now", lambda *_: datetime(2026, 12, 13, 10, tzinfo=UTC))
        yield


@pytest.fixture
def fixed_zoned_time(hass, monkeypatch):
    with monkeypatch.context() as patch:
        def set_time(zone, now):
            tz = ZoneInfo(zone)
            patch.setattr(dt_util, "DEFAULT_TIME_ZONE", tz)
            patch.setattr(dt_util, "now", lambda *_: now.astimezone(tz))

        yield set_time


@pytest.fixture
async def weather(hass, request):
    registry = er.async_get(hass)
    registered = registry.async_get_or_create(
        "weather", "test", "local", suggested_object_id="original"
    )
    entry = MockConfigEntry(
        options={"weather_entity": registered.id, **getattr(request, "param", {})}
    )
    handler = await async_load(hass, entry)
    renamed = registry.async_update_entity(
        registered.entity_id, new_entity_id="weather.renamed"
    )
    return handler, renamed.entity_id


@pytest.fixture
def forecasts():
    return FORECASTS.copy()


@pytest.fixture
def forecast_service(hass, forecasts):
    context = Context()
    calls = []

    async def get_forecasts(call):
        assert call.context is context
        target = call.data["entity_id"]
        assert hass.states.get(target) is not None
        period = call.data["type"]
        calls.append(period)
        return {target: {"forecast": forecasts[period]}}

    hass.services.async_register(
        "weather",
        "get_forecasts",
        get_forecasts,
        supports_response=SupportsResponse.ONLY,
    )
    return context, calls


def assert_phrase(phrase_language, sentence, group):
    matched = [
        name
        for name, commands in PHRASES[phrase_language].items()
        if any(is_match(sentence, parse_sentence(command)) for command in commands)
    ]
    assert matched == [group]


# Ответы исходного шаблона на том же прогнозе и в прежних единицах речи.
@pytest.mark.parametrize("weather", [{"wind_speed_unit": "m/s", "pressure_unit": "mmHg"}], indirect=True)
@pytest.mark.parametrize(
    "group,sentence,state,expected",
    [
        (
            "weather",
            "какая сегодня погода",
            "cloudy",
            (
                "Сейчас плюс пять, пасмурно, ощущается как плюс два. Днём плюс восемь. "
                "Дождь начнётся в полдень."
            ),
        ),
        (
            "weather",
            "прогноз погоды на завтра",
            "cloudy",
            "Завтра днём плюс восемь, ночью минус один, дождь.",
        ),
        (
            "temp",
            "сколько градусов на улице",
            "cloudy",
            "Сейчас на улице плюс пять градусов, ощущается как плюс два.",
        ),
        (
            "warm",
            "как мне одеться завтра",
            "cloudy",
            (
                "Завтра днём плюс восемь, ночью минус один, дождь. Свежо, подойдёт лёгкая "
                "куртка."
            ),
        ),
        (
            "precip",
            "пойдёт ли дождь сегодня",
            "cloudy",
            "Да, дождь начнётся в полдень.",
        ),
        (
            "umbrella",
            "нужно ли брать зонт завтра утром",
            "cloudy",
            "Да, возьмите зонт: дождь начнётся завтра в девять утра.",
        ),
        (
            "start",
            "когда начнётся дождь",
            "cloudy",
            "Дождь начнётся в полдень.",
        ),
        (
            "end",
            "когда закончится дождь",
            "rainy",
            "Дождь закончится в два часа дня.",
        ),
        (
            "wind",
            "какой ветер завтра утром",
            "cloudy",
            "Завтра утром сильный восточный ветер, десять метров в секунду.",
        ),
        (
            "pressure",
            "какое сейчас атмосферное давление",
            "cloudy",
            "Давление семьсот пятьдесят миллиметров ртутного столба.",
        ),
        (
            "humidity",
            "какая влажность на улице",
            "cloudy",
            "Влажность на улице шестьдесят четыре процента.",
        ),
    ],
)
async def test_weather_responses(
    hass, weather, fixed_time, forecast_service, group, sentence, state, expected
):
    handler, weather_entity = weather
    hass.states.async_set(weather_entity, state, CURRENT)
    context, _ = forecast_service

    assert_phrase("ru", sentence, group)
    assert await handler({"id": group, "sentence": sentence}, context) == expected


@pytest.mark.parametrize("weather", [{"wind_speed_unit": "m/s", "pressure_unit": "mmHg"}], indirect=True)
@pytest.mark.parametrize(
    "group,sentence,state,expected",
    [
        (
            "weather", "What's the weather like today?", "cloudy",
            "Right now: 5 degrees Celsius, cloudy, feels like 2 degrees Celsius. "
            "This afternoon: 8 degrees Celsius. Rain will start at noon.",
        ),
        (
            "weather", "Weather forecast for the weekend", "cloudy",
            "Today during the day: 8 degrees Celsius, overnight: 1 degree Celsius, rain.",
        ),
        (
            "weather", "Weather forecast for this week", "cloudy",
            "It will be warmest on Tuesday at 12 degrees Celsius, and coolest today at "
            "8 degrees Celsius. Precipitation is expected today, tomorrow.",
        ),
        (
            "weather", "Weather forecast for the day after tomorrow", "cloudy",
            "The day after tomorrow during the day: 12 degrees Celsius, overnight: "
            "1 degree Celsius, sunny, with no precipitation.",
        ),
        (
            "weather", "What is the weather like on Monday?", "cloudy",
            "Tomorrow during the day: 8 degrees Celsius, overnight: -1 degree Celsius, rain.",
        ),
        (
            "temp", "What's the temperature outside?", "cloudy",
            "It is 5 degrees Celsius outside, feels like 2 degrees Celsius.",
        ),
        (
            "temp", "What is the temperature tonight?", "cloudy",
            "Tonight: 1 degree Celsius, clear.",
        ),
        (
            "warm", "What should I wear tomorrow?", "cloudy",
            "Tomorrow during the day: 8 degrees Celsius, overnight: -1 degree Celsius, "
            "rain. It is cool. A light jacket should be enough.",
        ),
        ("precip", "Will it rain today?", "cloudy", "Yes, rain will start at noon."),
        (
            "precip", "Will it snow tomorrow morning?", "cloudy",
            "There is no forecast for that period yet.",
        ),
        (
            "umbrella", "Do I need an umbrella tomorrow morning?", "cloudy",
            "Yes, take an umbrella: rain will start tomorrow at 9 AM.",
        ),
        (
            "precip", "Will there be thunderstorms today?", "cloudy",
            "No, the forecast shows no thunderstorms today.",
        ),
        ("start", "When will the rain start?", "cloudy", "Rain will start at noon."),
        ("end", "When will the rain stop?", "rainy", "Rain will stop at 2 PM."),
        (
            "wind", "How windy will it be tomorrow morning?", "cloudy",
            "Tomorrow morning: strong easterly wind at 10 meters per second.",
        ),
        (
            "pressure", "What's the air pressure?", "cloudy",
            "The air pressure is 750 millimeters of mercury.",
        ),
        (
            "humidity", "What's the humidity outside?", "cloudy",
            "The humidity outside is 64 percent.",
        ),
    ],
)
async def test_english_weather_responses(
    hass, weather, fixed_time, forecast_service, group, sentence, state, expected
):
    handler, weather_entity = weather
    hass.states.async_set(weather_entity, state, CURRENT)
    context, _ = forecast_service

    assert_phrase("en", sentence, group)
    trigger = {"id": group, "sentence": sentence, "phrase_language": "en", "language": "en"}
    assert await handler(trigger, context) == expected


@pytest.mark.parametrize(
    "temperature,unit,wind_speed,spoken_temperature",
    [
        (5, "°C", 0, "5 degrees Celsius"),
        (41, "°F", 0, "41 degrees Fahrenheit"),
        (5, "°C", 18, "5 degrees Celsius, feels like 1.3 degrees Celsius"),
        (41, "°F", 18, "41 degrees Fahrenheit, feels like 34.4 degrees Fahrenheit"),
    ],
)
async def test_weather_clothing_uses_celsius_thresholds(
    hass, weather, fixed_time, forecast_service, temperature, unit, wind_speed,
    spoken_temperature,
):
    handler, weather_entity = weather
    context, _ = forecast_service
    hass.states.async_set(
        weather_entity,
        "cloudy",
        {
            **CURRENT,
            "temperature": temperature,
            "temperature_unit": unit,
            "apparent_temperature": None,
            "wind_speed": wind_speed,
        },
    )
    trigger = {
        "id": "warm",
        "sentence": "What should I wear now?",
        "phrase_language": "en",
        "language": "en",
    }
    assert await handler(trigger, context) == (
        f"Right now: {spoken_temperature}. It is chilly. Wear a warm jacket. Take an umbrella."
    )


@pytest.mark.parametrize(
    "sentence,language,expected",
    [
        (
            "Do I need an umbrella tomorrow morning?", "en-GB",
            "Yes, take an umbrella: rain will start tomorrow at 9 AM.",
        ),
        (
            "Do I need an umbrella tomorrow morning?", "ru-RU",
            "Да, возьмите зонт: дождь начнётся завтра в девять утра.",
        ),
        (
            "нужно ли брать зонт завтра утром", "en-GB",
            "Yes, take an umbrella: rain will start tomorrow at 9 AM.",
        ),
    ],
)
async def test_weather_through_assist(
    hass, fixed_time, forecast_service, sentence, language, expected
):
    entity = "weather.test_assist"
    hass.states.async_set(entity, "cloudy", CURRENT)
    context, _ = forecast_service
    entry = MockConfigEntry(
        domain=DOMAIN, options={"weather": True, "weather_entity": entity}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    result = await async_converse(hass, sentence, None, context, language=language)
    assert result.as_dict()["response"]["speech"]["plain"]["speech"] == expected


@pytest.mark.parametrize(
    "sentence,state,expected,periods",
    [
        ("Will it rain now?", "sunny", "No rain right now.", []),
        ("Will it rain now?", "rainy", "Yes, rain has already started.", []),
        ("Will it rain today?", "sunny", "Yes, rain will start at 7 PM.", ["daily", "hourly"]),
        ("Will it rain now in the evening?", "sunny", "Yes, rain will start at 7 PM.", ["hourly"]),
    ],
)
async def test_english_rain_now_through_assist(
    hass, fixed_time, forecast_service, forecasts, sentence, state, expected, periods
):
    entity = "weather.test_assist"
    hass.states.async_set(entity, state, CURRENT)
    forecasts["hourly"] = [forecast(13, 10, 5, "sunny"), forecast(13, 19, 7, "rainy")]
    context, calls = forecast_service
    entry = MockConfigEntry(domain=DOMAIN, options={"weather": True, "weather_entity": entity})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    assert_phrase("en", sentence, "precip")
    result = await async_converse(hass, sentence, None, context, language="en")
    assert result.as_dict()["response"]["speech"]["plain"]["speech"] == expected
    assert calls == periods


async def test_local_weather_checks_read_access_before_and_after_forecast(hass, fixed_time):
    entity = "weather.test_assist"
    hass.states.async_set(entity, "cloudy", CURRENT)
    entry = MockConfigEntry(domain=DOMAIN, options={"weather": True, "weather_entity": entity})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    user = MockUser().add_to_hass(hass)
    policy = {CAT_ENTITIES: {ENTITY_ENTITY_IDS: {entity: {POLICY_READ: True}}}}
    context = Context(user_id=user.id)
    calls = []

    async def get_forecasts(call):
        assert call.context is context
        period = call.data["type"]
        calls.append(period)
        if period == "hourly":
            user.mock_policy({})
        return {entity: {"forecast": FORECASTS[period]}}

    hass.services.async_register(
        "weather", "get_forecasts", get_forecasts, supports_response=SupportsResponse.ONLY
    )

    async def say():
        result = await async_converse(hass, "Нужен ли зонт?", None, context, language="ru")
        return result.as_dict()["response"]["speech"]["plain"]["speech"]

    user.mock_policy({})
    assert await say() == UNAVAILABLE
    assert not calls

    user.mock_policy(policy)
    assert await say() == UNAVAILABLE
    assert calls == ["hourly"]


@pytest.mark.parametrize("state", [None, "unknown", "unavailable"])
async def test_weather_unavailable(hass, weather, state):
    handler, weather_entity = weather
    if state is not None:
        hass.states.async_set(weather_entity, state)

    async def get_forecasts(call):
        pytest.fail("Прогноз недоступной сущности не должен запрашиваться")

    hass.services.async_register(
        "weather",
        "get_forecasts",
        get_forecasts,
        supports_response=SupportsResponse.ONLY,
    )
    assert (
        await handler({"id": "weather", "sentence": "погода"}, Context()) == UNAVAILABLE
    )
    assert (
        await async_home_weather(hass, weather_entity, "hourly", 0, Context())
        == {"error": "unavailable"}
    )


@pytest.mark.parametrize(
    "group,sentence,period,expected",
    [
        ("temp", "температура завтра", "daily", "Завтра днём плюс восемь, ночью минус один, дождь."),
        ("wind", "какой ветер завтра утром", "hourly",
         "Завтра утром сильный восточный ветер, тридцать шесть километров в час."),
    ],
)
async def test_weather_only_requests_the_needed_forecast(
    hass, weather, fixed_time, group, sentence, period, expected
):
    handler, entity = weather
    hass.states.async_set(entity, "cloudy", CURRENT)

    async def get_forecasts(call):
        assert call.data["type"] == period
        return {entity: {"forecast": FORECASTS[period]}}

    hass.services.async_register(
        "weather", "get_forecasts", get_forecasts, supports_response=SupportsResponse.ONLY
    )
    assert await handler({"id": group, "sentence": sentence}, Context()) == expected


@pytest.mark.parametrize(
    "failure", ["missing", "missing_hourly", "empty", "error", "timeout"]
)
async def test_weather_forecast_failure(hass, weather, failure):
    handler, weather_entity = weather
    hass.states.async_set(weather_entity, "cloudy", CURRENT)

    async def get_forecasts(call):
        if call.data["type"] == "daily":
            return {weather_entity: {"forecast": FORECASTS["daily"]}}
        if failure == "error":
            raise HomeAssistantError("Прогноз не получен")
        if failure == "timeout":
            raise TimeoutError
        if failure == "empty":
            return {weather_entity: {"forecast": []}}
        return {}

    if failure != "missing":
        hass.services.async_register(
            "weather",
            "get_forecasts",
            get_forecasts,
            supports_response=SupportsResponse.ONLY,
        )
    assert (
        await handler({"id": "weather", "sentence": "погода"}, Context()) == UNAVAILABLE
    )
    assert await handler(
        {
            "id": "weather",
            "sentence": "weather forecast",
            "phrase_language": "en",
            "language": "en",
        },
        Context(),
    ) == UNAVAILABLE_EN


async def test_home_weather_current(hass, weather, fixed_time, forecast_service):
    _, entity = weather
    context, calls = forecast_service
    attributes = {
        **CURRENT,
        "temperature": 41,
        "temperature_unit": "°F",
        "apparent_temperature": 35.6,
        "wind_speed": 11.2,
        "wind_speed_unit": "mph",
        "wind_gust_speed": 17.4,
        "pressure": 29.53,
        "pressure_unit": "inHg",
        "precipitation_unit": "in",
        "friendly_name": "Private weather name",
        "latitude": 12,
        "longitude": 34,
        "address": "Private address",
    }
    hass.states.async_set(entity, "cloudy", attributes)

    assert await async_home_weather(hass, entity, "current", 0, context) == {
        "source": "home_assistant",
        "timezone": "UTC",
        "local_now": "2026-12-13T10:00:00+00:00",
        "units": {
            "temperature": "°F",
            "wind_speed": "mph",
            "pressure": "inHg",
            "precipitation": "in",
            "humidity": "%",
            "precipitation_probability": "%",
            "wind_bearing": "°",
        },
        "rows": [
            {
                "time": "2026-12-13T10:00:00+00:00",
                "condition": "cloudy",
                "temperature": 41,
                "apparent_temperature": 35.6,
                "humidity": 64,
                "pressure": 29.53,
                "wind_speed": 11.2,
                "wind_gust_speed": 17.4,
                "wind_bearing": 270,
            }
        ],
    }
    assert calls == []


async def test_home_weather_daily_calendar_window(
    hass, weather, forecast_service, forecasts, fixed_zoned_time
):
    fixed_zoned_time("America/Los_Angeles", datetime(2026, 12, 14, 0, 30, tzinfo=UTC))
    _, entity = weather
    hass.states.async_set(entity, "cloudy", {"temperature_unit": "°C"})
    context, calls = forecast_service
    forecasts["daily"] = [
        {"datetime": "2026-12-13T07:59:00Z", "temperature": 5},
        {"datetime": "2026-12-13", "temperature": 7, "templow": 0},
        {"datetime": "2026-12-15T05:00:00Z", "condition": "rainy"},
        {"datetime": "2026-12-19", "condition": "snowy"},
        {"datetime": "2026-12-20T08:00:00Z", "temperature": 9},
        {"datetime": "2026-12-32T00:00:00Z", "temperature": 100},
        {"condition": "cloudy"},
    ]
    forecasts.pop("hourly")

    result = await async_home_weather(hass, entity, "daily", 0, context)
    assert result["timezone"] == "America/Los_Angeles"
    assert result["local_now"] == "2026-12-13T16:30:00-08:00"
    assert result["rows"] == [
        {"time": "2026-12-13", "temperature": 7, "templow": 0},
        {"time": "2026-12-14", "condition": "rainy"},
        {"time": "2026-12-19", "condition": "snowy"},
    ]
    assert "precipitation" not in result["units"]
    assert calls == ["daily"]


async def test_home_weather_hourly_keeps_gaps_and_numeric_zero(
    hass, weather, forecast_service, forecasts, fixed_zoned_time
):
    fixed_zoned_time("Europe/Moscow", datetime(2026, 12, 13, 20, 45, tzinfo=UTC))
    _, entity = weather
    hass.states.async_set(entity, "cloudy", {"precipitation_unit": "mm"})
    context, calls = forecast_service
    forecasts["hourly"] = [
        {"datetime": "2026-12-13T20:00:00Z", "condition": "fog"},
        {
            "datetime": "2026-12-13T21:00:00Z",
            "condition": "clear-night",
            "precipitation_probability": 0,
            "precipitation": 0,
            "wind_bearing": "NE",
            "latitude": 12,
        },
        {
            "datetime": "2026-12-14T05:00:00Z",
            "condition": "cloudy",
            "precipitation_probability": None,
        },
        {"datetime": "2026-12-14", "temperature": 6},
        {"datetime": "2026-12-14T21:00:00Z", "condition": "rainy"},
    ]
    forecasts.pop("daily")

    result = await async_home_weather(hass, entity, "hourly", 1, context)
    assert result["units"]["precipitation"] == "mm"
    assert result["units"]["precipitation_probability"] == "%"
    assert result["rows"] == [
        {
            "time": "2026-12-14T00:00:00+03:00",
            "condition": "clear-night",
            "precipitation_probability": 0,
            "precipitation": 0,
            "wind_bearing": "NE",
        },
        {"time": "2026-12-14T08:00:00+03:00", "condition": "cloudy"},
    ]
    assert calls == ["hourly"]


@pytest.mark.parametrize(
    "start,count,transition",
    [
        (
            datetime(2026, 3, 28, 23, tzinfo=UTC),
            23,
            ["2026-03-29T01:00:00+01:00", "2026-03-29T03:00:00+02:00"],
        ),
        (
            datetime(2026, 10, 24, 22, tzinfo=UTC),
            25,
            ["2026-10-25T02:00:00+02:00", "2026-10-25T02:00:00+01:00"],
        ),
    ],
)
async def test_home_weather_hourly_dst(
    hass, weather, forecast_service, forecasts, fixed_zoned_time, start, count, transition
):
    fixed_zoned_time("Europe/Berlin", start)
    _, entity = weather
    hass.states.async_set(entity, "cloudy")
    context, calls = forecast_service
    forecasts["hourly"] = [
        {"datetime": (start + timedelta(hours=hour)).isoformat(), "temperature": hour}
        for hour in range(-1, count + 1)
    ]

    result = await async_home_weather(hass, entity, "hourly", 0, context)
    assert [row["temperature"] for row in result["rows"]] == list(range(count))
    start_transition = 1 if count == 23 else 2
    assert [
        row["time"] for row in result["rows"][start_transition : start_transition + 2]
    ] == transition
    assert calls == ["hourly"]


async def test_home_weather_no_forecast(hass, weather, fixed_time, forecast_service):
    _, entity = weather
    hass.states.async_set(entity, "cloudy", CURRENT)
    context, calls = forecast_service
    assert await async_home_weather(hass, entity, "hourly", 2, context) == {
        "error": "no_forecast"
    }
    assert calls == ["hourly"]


@pytest.mark.parametrize("failure", ["unavailable", "timeout", "service_error", "empty"])
async def test_home_weather_forecast_failure(hass, weather, fixed_time, failure):
    _, entity = weather
    hass.states.async_set(entity, "cloudy", CURRENT)

    async def get_forecasts(call):
        if failure == "unavailable":
            hass.states.async_set(entity, "unavailable")
            return {entity: {"forecast": FORECASTS["daily"]}}
        if failure == "timeout":
            raise TimeoutError
        if failure == "service_error":
            raise HomeAssistantError("Прогноз не получен")
        return {entity: {"forecast": []}}

    hass.services.async_register(
        "weather",
        "get_forecasts",
        get_forecasts,
        supports_response=SupportsResponse.ONLY,
    )
    error = "no_forecast" if failure == "empty" else "unavailable"
    assert await async_home_weather(hass, entity, "daily", 0, Context()) == {
        "error": error
    }


@pytest.mark.parametrize(
    "language,wind,pressure",
    [
        (
            "ru",
            "Завтра утром сильный восточный ветер, тридцать шесть километров в час.",
            "Давление тысяча гектопаскалей.",
        ),
        (
            "en",
            "Tomorrow morning: strong easterly wind at 36 kilometers per hour.",
            "The air pressure is 1000 hectopascals.",
        ),
    ],
)
async def test_weather_automatic_units_follow_entity(
    hass, weather, fixed_time, forecast_service, language, wind, pressure
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    assert await handler(
        {"id": "wind", "sentence": "какой ветер завтра утром", "language": language}, context
    ) == wind
    assert await handler(
        {"id": "pressure", "sentence": "какое давление", "language": language}, context
    ) == pressure


@pytest.mark.parametrize(
    "weather",
    [{"wind_speed_unit": "Beaufort", "pressure_unit": "inHg", "temperature_unit": "°F"}],
    indirect=True,
)
async def test_weather_manual_units_and_compass(hass, weather, fixed_time, forecast_service):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(
        entity, "cloudy", {**CURRENT, "wind_speed": 36, "wind_bearing": "NE"}
    )
    trigger = {"sentence": "сейчас", "language": "en"}
    assert await handler({**trigger, "id": "wind"}, context) == (
        "Right now: strong northeasterly wind at 5 points on the Beaufort scale."
    )
    assert await handler({**trigger, "id": "pressure"}, context) == (
        "The air pressure is 29.53 inches of mercury."
    )
    assert await handler({**trigger, "id": "temp"}, context) == (
        "It is 41 degrees Fahrenheit outside, feels like 35.6 degrees Fahrenheit."
    )


@pytest.mark.parametrize("weather", [{"temperature_unit": "°C"}], indirect=True)
async def test_weather_fahrenheit_converts_before_clothing_advice(
    hass, weather, fixed_time, forecast_service
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(
        entity, "cloudy", {**CURRENT, "temperature": 41, "temperature_unit": "°F", "apparent_temperature": 35.6}
    )
    assert await handler(
        {"id": "warm", "sentence": "what should I wear now", "language": "en", "phrase_language": "en"},
        context,
    ) == (
        "Right now: 5 degrees Celsius, feels like 2 degrees Celsius. It is chilly. "
        "Wear a warm jacket. Take an umbrella."
    )


@pytest.mark.parametrize(
    "group,attributes,expected",
    [
        ("humidity", {"humidity": 0}, "Влажность на улице ноль процентов."),
        ("pressure", {"pressure": 0}, "Давление ноль гектопаскалей, это ниже нормы."),
        ("wind", {"wind_speed": 0}, "Сейчас штиль."),
        ("wind", {"wind_speed": 18, "wind_bearing": "unknown"}, "Сейчас умеренный ветер, восемнадцать километров в час."),
        ("temp", {"temperature": 0}, "Сейчас на улице ноль градусов."),
        ("temp", {"temperature": None}, UNAVAILABLE),
        ("pressure", {"pressure": 1000, "pressure_unit": "unknown"}, UNAVAILABLE),
    ],
)
async def test_weather_measurements_without_forecast(
    hass, weather, fixed_time, group, attributes, expected
):
    handler, entity = weather
    hass.states.async_set(entity, "cloudy", attributes)
    assert await handler({"id": group, "sentence": "сейчас"}, Context()) == expected


@pytest.mark.parametrize(
    "unit,amount,expected",
    [
        ("in", 0.02, "Да, возьмите зонт: дождь начнётся в полдень."),
        ("mm", 0.508, "Да, возьмите зонт: дождь начнётся в полдень."),
        ("in", 0.01, "Зонт не понадобится, осадков не ожидается."),
    ],
)
async def test_weather_hourly_rain_threshold_uses_millimeters(
    hass, weather, fixed_time, forecast_service, forecasts, unit, amount, expected
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", {**CURRENT, "precipitation_unit": unit})
    forecasts["hourly"] = [forecast(13, 12, 7, "cloudy", precipitation=amount)]
    assert await handler({"id": "umbrella", "sentence": "нужен ли зонт"}, context) == expected
    # Количество осадков не позволяет определить их вид.
    for sentence, precip in (("когда начнётся снег", "снега"), ("когда начнётся гроза", "грозы")):
        expected = f"Прогноз пока не показывает, когда ждать {precip}."
        assert await handler({"id": "start", "sentence": sentence}, context) == expected


async def test_precipitation_uses_current_state_and_requested_window(
    hass, weather, fixed_zoned_time, forecast_service, forecasts
):
    fixed_zoned_time("UTC", datetime(2026, 12, 13, 21, tzinfo=UTC))
    handler, entity = weather
    context, calls = forecast_service
    hass.states.async_set(entity, "rainy", CURRENT)
    forecasts["hourly"] = []
    start = {"id": "start", "sentence": "Когда начнётся дождь?"}
    assert await handler(start, context) == "Дождь уже идёт."
    assert not calls

    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["hourly"] = [forecast(14, 6, 8, "cloudy")]
    umbrella = {"id": "umbrella", "sentence": "Нужен ли зонт завтра утром?"}
    assert await handler(umbrella, context) == "На это время прогноза пока нет."
    forecasts["hourly"] = [forecast(14, hour, 8, "cloudy") for hour in range(6, 12)]
    assert await handler(umbrella, context) == "Зонт завтра утром не понадобится, осадков не ожидается."
    forecasts["hourly"] = [forecast(14, 0, 7, "rainy")]
    forecasts["daily"] = [forecast(13, 0, 8, "cloudy")]
    today = {"id": "precip", "sentence": "Будет ли дождь сегодня?"}
    assert await handler(today, context) == "Нет, сегодня дождя не ожидается."


async def test_weather_daily_and_weekly_precipitation_thresholds(
    hass, weather, fixed_time, forecast_service, forecasts
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", {**CURRENT, "precipitation_unit": "in"})
    forecasts["hourly"] = [forecast(13, 10, 5, "cloudy")]
    forecasts["daily"] = [
        {"datetime": "2026-12-32", "temperature": 50, "condition": "cloudy"},
        {"datetime": "2026-12-14", "temperature": 5, "condition": "cloudy", "precipitation": 0.02},
        {"datetime": "2026-12-15", "temperature": 10, "condition": "cloudy", "precipitation": 0.04},
    ]
    assert await handler({"id": "umbrella", "sentence": "нужен ли зонт завтра"}, context) == (
        "Да, завтра возможны осадки, зонт пригодится."
    )
    assert await handler({"id": "weather", "sentence": "прогноз погоды на неделю"}, context) == (
        "Теплее всего будет во вторник, днём плюс десять, холоднее всего завтра, плюс пять. "
        "Осадки ожидаются во вторник."
    )


@pytest.mark.parametrize(
    "sentence,expected",
    [
        ("прогноз погоды утром", "Утром плюс пять, пасмурно."),
        ("прогноз погоды днём", "Днём плюс восемь, дождь."),
        ("прогноз погоды вечером", "Вечером плюс шесть, солнечно."),
        ("прогноз погоды ночью", "Ночью плюс один, ясно."),
        ("прогноз погоды в понедельник", "Завтра днём плюс восемь, ночью минус один, дождь."),
    ],
)
async def test_weather_calendrical_parts(
    hass, weather, fixed_time, forecast_service, forecasts, sentence, expected
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["hourly"] = [*forecasts["hourly"], forecast(13, 18, 6, "sunny")]
    assert await handler({"id": "weather", "sentence": sentence}, context) == expected


@pytest.mark.parametrize(
    "zone,now,rows,group,sentence,expected",
    [
        (
            "America/Los_Angeles", datetime(2026, 12, 14, 2, tzinfo=UTC),
            [("2026-12-14T15:00:00Z", "sunny", 4), ("2026-12-14T17:00:00Z", "sunny", 8)],
            "temp", "what is the temperature this morning",
            "There is no forecast for that period yet.",
        ),
        (
            "America/Los_Angeles", datetime(2026, 12, 14, 2, tzinfo=UTC),
            [("2026-12-14T15:00:00Z", "sunny", 4), ("2026-12-14T17:00:00Z", "sunny", 8)],
            "temp", "what is the temperature in the morning",
            "Tomorrow morning: 6 degrees Celsius, sunny.",
        ),
        (
            "Europe/Berlin", datetime(2026, 3, 29, 0, 30, tzinfo=UTC),
            [("2026-03-29T12:00:00Z", "rainy", 7)],
            "umbrella", "do I need an umbrella", "Yes, take an umbrella: rain will start at 2 PM.",
        ),
        (
            "Europe/Berlin", datetime(2026, 10, 25, 0, 45, tzinfo=UTC),
            [("2026-10-25T00:15:00Z", "rainy", 7), ("2026-10-25T01:15:00Z", "rainy", 3)],
            "start", "when will the rain start", "Rain will start at 2:15 AM.",
        ),
        (
            "Europe/Berlin", datetime(2026, 10, 25, 0, 45, tzinfo=UTC),
            [("2026-10-25T00:15:00Z", "clear-night", 7), ("2026-10-25T01:15:00Z", "clear-night", 3)],
            "temp", "what is the temperature at night", "This night: 5 degrees Celsius, clear.",
        ),
    ],
)
async def test_local_weather_uses_calendar_time_for_parts_and_timestamp_for_events(
    hass, weather, fixed_zoned_time, forecast_service, forecasts, zone, now, rows, group,
    sentence, expected,
):
    fixed_zoned_time(zone, now)
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["daily"] = [{**FORECASTS["daily"][0], "datetime": "2026-12-13"}]
    forecasts["hourly"] = [
        {"datetime": time, "condition": condition, "temperature": temperature}
        for time, condition, temperature in rows
    ]
    assert_phrase("en", sentence, group)
    assert await handler(
        {"id": group, "sentence": sentence, "phrase_language": "en", "language": "en"}, context
    ) == expected


@pytest.mark.parametrize(
    "group,sentence,state,expected",
    [
        ("start", "когда начнётся дождь", "rainy", "Дождь уже идёт."),
        ("end", "когда закончится дождь", "cloudy", "Сейчас дождя нет."),
        ("end", "когда закончится дождь", "rainy", "Прогноз пока не показывает, когда закончится дождь."),
        ("umbrella", "нужен ли зонт", "rainy", "Да, возьмите зонт, сейчас дождь."),
        ("umbrella", "нужен ли зонт послезавтра", "cloudy", "На этот день прогноза пока нет."),
        ("wind", "какой ветер завтра утром", "cloudy", "На это время прогноза пока нет."),
    ],
)
async def test_weather_events_and_missing_periods(
    hass, weather, fixed_time, forecast_service, forecasts, group, sentence, state, expected
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, state, CURRENT)
    forecasts["daily"] = FORECASTS["daily"][:1]
    forecasts["hourly"] = [
        forecast(13, 12, 7, "rainy"),
        {"datetime": "2026-12-14", "condition": "cloudy"},
        {"datetime": "invalid", "condition": "cloudy"},
    ]
    assert await handler({"id": group, "sentence": sentence}, context) == expected


@pytest.mark.parametrize("weather", [{"pressure_unit": "hPa", "temperature_unit": "°C"}], indirect=True)
async def test_weather_missing_source_metadata_follows_ha_not_override(
    hass, weather, fixed_time, forecast_service
):
    hass.config.units = US_CUSTOMARY_SYSTEM
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", {"temperature": 41, "pressure": 29.53})
    trigger = {"sentence": "сейчас", "language": "en"}
    assert await handler({**trigger, "id": "temp"}, context) == "It is 5 degrees Celsius outside."
    assert await handler({**trigger, "id": "pressure"}, context) == (
        "The air pressure is 1000 hectopascals."
    )


@pytest.mark.parametrize(
    "hour,expected",
    [
        (10, "Днём плюс двенадцать."),
        (13, "Вечером плюс восемь."),
        (19, "Ночью плюс один."),
    ],
)
async def test_weather_current_outlook_uses_part_specific_statistics(
    hass, weather, fixed_zoned_time, forecast_service, forecasts, hour, expected
):
    fixed_zoned_time("UTC", datetime(2026, 12, 13, hour, tzinfo=UTC))
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", {"temperature": 5})
    forecasts["hourly"] = [
        forecast(13, 12, 6, "sunny"), forecast(13, 17, 12, "sunny"),
        forecast(13, 18, 12, "sunny"), forecast(13, 23, 4, "sunny"),
        forecast(14, 0, 3, "clear-night"), forecast(14, 5, 1, "clear-night"),
    ]
    assert await handler({"id": "weather", "sentence": "погода сейчас"}, context) == (
        f"Сейчас плюс пять, пасмурно. {expected} Осадков не ожидается."
    )


async def test_weather_rechecks_state_after_forecast(hass, weather, fixed_time):
    handler, entity = weather
    hass.states.async_set(entity, "cloudy", CURRENT)
    calls = []

    async def get_forecasts(call):
        period = call.data["type"]
        calls.append(period)
        if period == "hourly":
            hass.states.async_set(entity, "unavailable")
        return {entity: {"forecast": FORECASTS[period]}}

    hass.services.async_register(
        "weather", "get_forecasts", get_forecasts, supports_response=SupportsResponse.ONLY
    )
    assert await handler({"id": "weather", "sentence": "погода"}, Context()) == UNAVAILABLE
    assert calls == ["hourly"]


@pytest.mark.parametrize("period", ["daily", "hourly"])
@pytest.mark.parametrize("restore", [False, True])
async def test_forecast_does_not_mix_values_and_units(hass, weather, fixed_time, period, restore):
    handler, entity = weather
    calls = []

    async def get_forecasts(call):
        requested = call.data["type"]
        calls.append(requested)
        if requested == period:
            hass.states.async_set(entity, "cloudy", {**CURRENT, "temperature_unit": "°F"})
            if restore:
                hass.states.async_set(entity, "cloudy", {**CURRENT, "temperature_unit": "°C"})
        return {entity: {"forecast": FORECASTS[requested]}}

    hass.services.async_register(
        "weather", "get_forecasts", get_forecasts, supports_response=SupportsResponse.ONLY
    )

    hass.states.async_set(entity, "cloudy", {**CURRENT, "temperature_unit": "°C"})
    assert await handler({"id": "precip", "sentence": "будет ли дождь завтра"}, Context()) == UNAVAILABLE
    assert calls == (["daily"] if period == "daily" else ["daily", "hourly"])

    hass.states.async_set(entity, "cloudy", {**CURRENT, "temperature_unit": "°C"})
    assert await async_home_weather(hass, entity, period, 0, Context()) == {"error": "unavailable"}


async def test_rain_questions_do_not_treat_snowfall_as_rain(
    hass, weather, fixed_time, forecast_service, forecasts
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", {**CURRENT, "precipitation_unit": "mm"})
    forecasts["hourly"] = [forecast(13, 11, -1, "snowy", precipitation=2)]
    forecasts["daily"] = [forecast(14, 0, -1, "snowy", precipitation=2)]
    for group, sentence, expected in (
        ("precip", "Will it rain?", "No. No rain in the forecast."),
        ("precip", "Will it rain tomorrow?", "No, the forecast shows no rain tomorrow."),
        ("start", "When will the rain start?", "The forecast does not show when to expect rain."),
        ("precip", "Will there be precipitation?", "Yes, snow will start at 11 AM."),
    ):
        assert_phrase("en", sentence, group)
        trigger = {"id": group, "sentence": sentence, "phrase_language": "en"}
        assert await handler(trigger, context) == expected
    hass.states.async_set(entity, "rainy", CURRENT)
    assert await handler({"id": "end", "sentence": "когда закончится дождь"}, context) == (
        "Дождь закончится в одиннадцать утра."
    )


@pytest.mark.parametrize(
    "language,sentence,unknown,start",
    [
        ("ru", "Когда начнётся дождь?",
         "Прогноз пока не показывает, когда ждать дождя.", "Дождь начнётся в полдень."),
        ("en", "When will the rain start?",
         "The forecast does not show when to expect rain.", "Rain will start at noon."),
    ],
)
async def test_rain_start_can_be_unknown_until_a_later_wet_point(
    hass, weather, fixed_time, forecast_service, forecasts, language, sentence, unknown, start
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["hourly"] = [
        {"datetime": "2026-12-13T10:30:00Z", "temperature": 6},
        forecast(13, 11, 6, "cloudy"),
    ]
    trigger = {"id": "start", "sentence": sentence, "phrase_language": language}
    assert await handler(trigger, context) == unknown
    forecasts["hourly"].append(forecast(13, 12, 7, "rainy"))
    assert await handler(trigger, context) == start


@pytest.mark.parametrize("dry", [{"condition": "cloudy"}, {"precipitation": 0}])
async def test_rain_end_requires_evidence(
    hass, weather, fixed_time, forecast_service, forecasts, dry
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "rainy", {**CURRENT, "precipitation_unit": "mm"})
    forecasts["hourly"] = [
        {"datetime": "2026-12-13T11:00:00Z", "temperature": 6},
        forecast(13, 12, 7, "rainy"),
        {"datetime": "2026-12-13T14:00:00Z", **dry},
    ]
    assert await handler({"id": "end", "sentence": "когда закончится дождь"}, context) == (
        "Дождь закончится в два часа дня."
    )
    forecasts["hourly"].pop()
    assert await handler({"id": "end", "sentence": "когда закончится дождь"}, context) == (
        "Прогноз пока не показывает, когда закончится дождь."
    )


@pytest.mark.parametrize(
    "minute,condition,umbrella,weather_clause",
    [
        (14, "rainy", "Yes, take an umbrella: the forecast shows rain for the current hour.",
         "The forecast shows rain for the current hour."),
        (15, "rainy", "Yes, take an umbrella: the forecast shows rain for the current hour.",
         "The forecast shows rain for the current hour."),
        (16, "rainy", "Yes, take an umbrella: rain will start at 2:16 PM.", "Rain will start at 2:16 PM."),
        (15, "cloudy", "You will not need an umbrella. No precipitation in the forecast.",
         "No precipitation is expected."),
    ],
)
async def test_precipitation_start_distinguishes_current_hour_from_future(
    hass, weather, fixed_zoned_time, forecast_service, forecasts, minute, condition, umbrella, weather_clause
):
    fixed_zoned_time("UTC", datetime(2026, 12, 13, 14, 15, tzinfo=UTC))
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["hourly"] = [
        forecast(13, 13, 6, "rainy"),
        {**forecast(13, 14, 6, "rainy" if minute <= 15 else "cloudy"), "datetime": "2026-12-13T13:30:00Z"},
        {**forecast(13, 14, 6, condition), "datetime": f"2026-12-13T14:{minute:02}:00Z"},
    ]
    trigger = {"phrase_language": "en"}
    assert await handler({**trigger, "id": "umbrella", "sentence": "Do I need an umbrella?"}, context) == umbrella
    assert await handler({**trigger, "id": "weather", "sentence": "What's the weather?"}, context) == (
        f"Right now: 5 degrees Celsius, cloudy, feels like 2 degrees Celsius. {weather_clause}"
    )


@pytest.mark.parametrize(
    "hour,expected",
    [
        (None, "Сегодня вечером в прогнозе дождь."),
        (21, "Да, возьмите зонт: на этот час в прогнозе дождь."),
        (22, "Да, возьмите зонт: дождь начнётся в десять вечера."),
    ],
)
async def test_umbrella_prioritizes_ongoing_or_future_rain(
    hass, weather, fixed_zoned_time, forecast_service, forecasts, hour, expected
):
    fixed_zoned_time("UTC", datetime(2026, 12, 13, 21, tzinfo=UTC))
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["hourly"] = [forecast(13, 19, 7, "rainy")]
    if hour is not None:
        forecasts["hourly"].append(forecast(13, hour, 7, "rainy"))
    sentence = "Нужен ли зонт сегодня вечером?"
    assert_phrase("ru", sentence, "umbrella")
    assert await handler({"id": "umbrella", "sentence": sentence}, context) == expected


@pytest.mark.parametrize("gust,clause", [(None, ""), (39.6, ""), (43.2, ", with stronger gusts")])
async def test_wind_only_mentions_stronger_observed_gusts(
    hass, weather, fixed_time, forecast_service, forecasts, gust, clause
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["hourly"] = [forecast(13, 20, 6, "cloudy", wind_speed=39.6, wind_gust_speed=gust)]
    trigger = {"id": "wind", "sentence": "How windy will it be this evening?", "phrase_language": "en"}
    assert await handler(trigger, context) == (
        f"This evening: strong easterly wind at 40 kilometers per hour{clause}."
    )


@pytest.mark.parametrize(
    "clock,expected",
    [
        ("00:00", "в полночь"),
        ("00:21", "в двенадцать часов двадцать одну минуту ночи"),
        ("02:15", "в два часа пятнадцать минут ночи"),
        ("12:00", "в полдень"),
        ("12:02", "в двенадцать часов две минуты дня"),
    ],
)
async def test_russian_precipitation_time_preserves_minutes(
    hass, weather, fixed_zoned_time, forecast_service, forecasts, clock, expected
):
    fixed_zoned_time("UTC", datetime(2026, 12, 12, 23, tzinfo=UTC))
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["hourly"] = [{"datetime": f"2026-12-13T{clock}:00Z", "condition": "rainy"}]
    day = "" if clock < "05:00" else "завтра "
    assert await handler({"id": "start", "sentence": "когда начнётся дождь"}, context) == (
        f"Дождь начнётся {day}{expected}."
    )


@pytest.mark.parametrize(
    "state,sentence,expected,calls_expected",
    [
        ("cloudy", "Идёт ли дождь?", "Сейчас дождя нет.", []),
        ("rainy", "Идет ли дождь?", "Да, сейчас дождь.", []),
        ("cloudy", "Будет ли дождь?", "Да, дождь начнётся в полдень.", ["hourly"]),
    ],
)
async def test_current_rain_question_uses_entity_not_forecast(
    hass, weather, fixed_time, forecast_service, state, sentence, expected, calls_expected
):
    handler, entity = weather
    context, calls = forecast_service
    hass.states.async_set(entity, state, CURRENT)
    assert_phrase("ru", sentence, "precip")
    assert await handler({"id": "precip", "sentence": sentence}, context) == expected
    assert calls == calls_expected


@pytest.mark.parametrize(
    "hourly,daily,expected",
    [
        ("cloudy", "rainy", "Да, завтра дождь."),
        ("cloudy", None, "На этот день прогноза пока нет."),
        ("rainy", "cloudy", "Да, дождь начнётся завтра в полдень."),
        (None, "rainy", "Да, завтра дождь."),
    ],
)
async def test_rain_tomorrow_uses_both_sources_without_assuming_missing_hours_are_dry(
    hass, weather, fixed_time, forecast_service, forecasts, hourly, daily, expected
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["hourly"] = [forecast(14, 12, 7, hourly)] if hourly else []
    forecasts["daily"] = [forecast(14, 0, 7, daily)] if daily else []
    assert await handler({"id": "precip", "sentence": "будет ли дождь завтра"}, context) == expected


@pytest.mark.parametrize(
    "missing_hour,expected",
    [(None, "Нет, завтра дождя не ожидается."), (12, "На этот день прогноза пока нет.")],
)
async def test_rain_tomorrow_uses_hourly_coverage_across_dst(
    hass, weather, fixed_zoned_time, forecast_service, forecasts, missing_hour, expected
):
    fixed_zoned_time("Europe/Berlin", datetime(2026, 3, 28, 12, tzinfo=UTC))
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    midnight = datetime(2026, 3, 28, 23, tzinfo=UTC)
    forecasts["hourly"] = [
        {"datetime": (midnight + timedelta(hours=hour)).isoformat(), "condition": "cloudy"}
        for hour in range(23) if hour != missing_hour
    ]
    forecasts["daily"] = []
    assert await handler({"id": "precip", "sentence": "будет ли дождь завтра"}, context) == expected


@pytest.mark.parametrize(
    "weekend_hourly,sunday,expected",
    [
        ([], "cloudy", "Нет, на выходных дождя не ожидается."),
        ([forecast(12, 12, 6, "rainy")], "cloudy", "Да, завтра в прогнозе дождь."),
        ([], "rainy", "Да, в воскресенье в прогнозе дождь."),
        ([forecast(13, 12, 6, "cloudy")], None, "На выходные пока нет данных об осадках."),
        ([forecast(13, hour, 6, "cloudy") for hour in range(24)], None,
         "Нет, на выходных дождя не ожидается."),
    ],
)
async def test_weekend_rain_excludes_friday(
    hass, weather, fixed_zoned_time, forecast_service, forecasts, weekend_hourly, sunday, expected
):
    fixed_zoned_time("UTC", datetime(2026, 12, 11, 10, tzinfo=UTC))
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "rainy", CURRENT)
    forecasts["hourly"] = [forecast(11, 11, 6, "rainy"), *weekend_hourly]
    forecasts["daily"] = [forecast(11, 0, 6, "rainy"), forecast(12, 0, 6, "sunny")]
    if sunday:
        forecasts["daily"].append(forecast(13, 0, 6, sunday))
    sentence = "Будет ли дождь на выходных?"
    assert_phrase("ru", sentence, "precip")
    assert await handler({"id": "precip", "sentence": sentence}, context) == expected


@pytest.mark.parametrize("unknown_days", [0, 1, 7])
async def test_weekly_summary_requires_evidence_to_claim_dry_week(
    hass, weather, fixed_time, forecast_service, forecasts, unknown_days
):
    handler, entity = weather
    context, _ = forecast_service
    hass.states.async_set(entity, "cloudy", CURRENT)
    forecasts["daily"] = [
        {"datetime": f"2026-12-{13 + offset}", "temperature": 5 + offset,
         **({"condition": "sunny"} if offset >= unknown_days else {})}
        for offset in range(7)
    ]
    for language, sentence, summary, dry in (
        ("ru", "прогноз погоды на неделю",
         "Теплее всего будет в субботу, днём плюс одиннадцать, холоднее всего сегодня, плюс пять.",
         " Без осадков."),
        ("en", "Weather forecast for this week",
         "It will be warmest on Saturday at 11 degrees Celsius, and coolest today at 5 degrees Celsius.",
         " No precipitation is expected."),
    ):
        trigger = {"id": "weather", "sentence": sentence, "phrase_language": language}
        assert await handler(trigger, context) == summary + ("" if unknown_days else dry)
