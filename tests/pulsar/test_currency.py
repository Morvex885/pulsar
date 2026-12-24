"""Ответы исходного навыка и источники курсов валют."""

import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from aiohttp import ClientError, ClientTimeout
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_READ
from homeassistant.auth.permissions.entities import ENTITY_ENTITY_IDS
from homeassistant.components.conversation import async_converse
from homeassistant.components.conversation.agent_manager import get_agent_manager
from homeassistant.core import Context, SupportsResponse
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.pulsar import currency
from custom_components.pulsar.const import DOMAIN
from custom_components.pulsar.speech.ru import currency as ru_currency

VALUTE = {
    "USD": {"Value": 93.52, "Previous": 92.31, "Nominal": 1},
    "EUR": {"Value": 100.50, "Previous": 101.24, "Nominal": 1},
    "CNY": {"Value": 13.25, "Previous": 13.10, "Nominal": 1},
    "JPY": {"Value": 61.25, "Previous": 60.00, "Nominal": 100},
}
TODAY = "2026-01-15"
TOMORROW = "2026-01-16"
UNAVAILABLE = "Курсы валют сейчас недоступны"
UNKNOWN = "Не удалось распознать валюту"
UNAVAILABLE_EN = "Exchange rates are currently unavailable."
UNKNOWN_EN = "I couldn't identify the currency."
AGENT = "conversation.currency_agent"


def request(kind, sentence, q=None):
    return {"id": kind, "sentence": sentence, "slots": {"q": q} if q else {}}


def english_request(kind, sentence, *, language="en"):
    return {**request(kind, sentence), "phrase_language": "en", "language": language}


RATE_TODAY = request("rate", "Курс иены сегодня")
RATE_TOMORROW = request("rate", "Курс иены на завтра")
ALL_TODAY = request("all", "Курс доллара, евро и юаня сегодня")
ALL_TOMORROW = request("all", "Курс доллара, евро и юаня на завтра")
CONVERT_RUB = request("convert_rub", "Двести иен это сколько рублей", "Двести иен")
UNKNOWN_REQUEST = request(
    "convert_rub", "Двести песо это сколько рублей", "Двести песо"
)
UNKNOWN_REQUEST_EN = english_request("convert", "Convert two pesos to RUB!")
DOLLAR = (
    "Доллар по курсу ЦБ — девяносто три рубля пятьдесят две копейки, "
    "на один рубль двадцать одну копейку больше, чем накануне."
)
RATE_CURRENT = (
    "Сто иен по курсу ЦБ — шестьдесят один рубль двадцать пять копеек, "
    "на один рубль двадцать пять копеек больше, чем накануне."
)
RATE_WITH_PREVIOUS = (
    "Сто иен по курсу ЦБ — шестьдесят рублей, а на завтра — "
    "шестьдесят один рубль двадцать пять копеек."
)


@pytest.fixture(autouse=True)
def moscow_date(monkeypatch):
    monkeypatch.setattr(
        dt, "now", lambda tz=None: datetime(2026, 1, 15, 10, tzinfo=tz or UTC)
    )


@pytest.fixture
def sensor(hass):
    return er.async_get(hass).async_get_or_create(
        "sensor", "rest", "cbr_rates", suggested_object_id="cbr_rates"
    )


def rates_source(hass, entry):
    source = currency.RatesSource(hass, entry)
    entry.runtime_data = {"rates": source}
    return source


async def load_currency(hass, entry):
    rates_source(hass, entry)
    return await currency.async_load(hass, entry)


@pytest.fixture
def sensor_source(hass, sensor):
    return rates_source(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )


# Ответы получены рендерингом исходного YAML в Home Assistant на тех же данных.
@pytest.mark.parametrize(
    ("trigger", "date", "expected"),
    [
        (
            request("convert", "Двести японских иен в юанях", "Двести японских иен"),
            TOMORROW,
            "Двести иен — это девять целых две десятых юаня по курсу ЦБ.",
        ),
        (CONVERT_RUB, TOMORROW, "Двести иен — это сто двадцать рублей по курсу ЦБ."),
        (CONVERT_RUB, TODAY, "Двести иен — это сто двадцать три рубля по курсу ЦБ."),
        (
            request("convert", "1,04 доллара в рублях"),
            TODAY,
            "1,04 доллара — это девяносто семь рублей двадцать шесть копеек по курсу ЦБ.",
        ),
        (
            request("convert", "Евро 1,5 в рублях"),
            TODAY,
            "1,5 евро — это сто пятьдесят один рубль по курсу ЦБ.",
        ),
        (
            request("convert", "$1,5 доллара в рублях"),
            TODAY,
            "1,5 доллара — это сто сорок рублей по курсу ЦБ.",
        ),
        (
            RATE_TOMORROW,
            TOMORROW,
            (
                "Сто иен по курсу ЦБ на завтра — шестьдесят один рубль двадцать пять "
                "копеек, на один рубль двадцать пять копеек больше, чем сегодня."
            ),
        ),
        (
            RATE_TOMORROW,
            TODAY,
            (
                "Курс на завтра ЦБ ещё не установил. Сто иен сейчас — "
                "шестьдесят один рубль двадцать пять копеек."
            ),
        ),
        (RATE_TODAY, TOMORROW, RATE_WITH_PREVIOUS),
        (RATE_TODAY, TODAY, RATE_CURRENT),
        (
            ALL_TOMORROW,
            TOMORROW,
            (
                "По курсу ЦБ на завтра доллар — девяносто три рубля пятьдесят две "
                "копейки, евро — сто рублей пятьдесят копеек, юань — тринадцать "
                "рублей двадцать пять копеек."
            ),
        ),
        (
            ALL_TODAY,
            TOMORROW,
            (
                "По курсу ЦБ доллар — девяносто два рубля тридцать одна копейка, "
                "евро — сто один рубль двадцать четыре копейки, юань — тринадцать "
                "рублей десять копеек."
            ),
        ),
        (
            ALL_TOMORROW,
            TODAY,
            (
                "Курс на завтра ЦБ ещё не установил. Сейчас доллар — девяносто три "
                "рубля пятьдесят две копейки, евро — сто рублей пятьдесят копеек, "
                "юань — тринадцать рублей двадцать пять копеек."
            ),
        ),
    ],
)
async def test_original_answers_after_entity_rename(
    hass, sensor, trigger, date, expected
):
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    renamed = er.async_get(hass).async_update_entity(
        sensor.entity_id, new_entity_id="sensor.renamed_exchange_rates"
    )
    hass.states.async_set(renamed.entity_id, "on", {"Date": date, "Valute": VALUTE})
    assert await handler(trigger, Context()) == expected


@pytest.mark.parametrize(
    ("trigger", "date", "expected"),
    [
        (
            english_request("convert", "Convert two hundred yen to rubles"),
            TODAY,
            "200 yen is 123 rubles at the Bank of Russia rate.",
        ),
        (
            english_request("convert", "Convert two hundred yen to rubles"),
            TOMORROW,
            "200 yen is 120 rubles at the Bank of Russia rate.",
        ),
        (
            english_request(
                "convert", "Convert two hundred yen to rubles", language="ru"
            ),
            TODAY,
            "Двести иен — это сто двадцать три рубля по курсу ЦБ.",
        ),
        (
            {**CONVERT_RUB, "language": "en"},
            TODAY,
            "200 yen is 123 rubles at the Bank of Russia rate.",
        ),
        (
            english_request("convert", "Convert 1.5 USD in euros"),
            TODAY,
            "1.5 US dollars is 1.4 euros at the Bank of Russia rate.",
        ),
        (
            english_request("convert", "1,500 roubles in JPY"),
            TODAY,
            "1500 rubles is 2449 yen at the Bank of Russia rate.",
        ),
        (
            english_request("convert", "Convert 1.5 yen to rubles"),
            TODAY,
            "1.5 yen is 92 kopecks at the Bank of Russia rate.",
        ),
        (
            english_request("convert", "Convert one point five yen to rubles"),
            TODAY,
            "1.5 yen is 92 kopecks at the Bank of Russia rate.",
        ),
        (
            english_request("convert", "Convert one point zero four US dollars to rubles"),
            TODAY,
            "1.04 US dollars is 97 rubles and 26 kopecks at the Bank of Russia rate.",
        ),
        (
            english_request("convert", "Convert point zero five yen to rubles"),
            TODAY,
            "0.05 yen is 3 kopecks at the Bank of Russia rate.",
        ),
        (
            english_request("convert_rub", "How many rubles is a dollar?"),
            TODAY,
            "1 US dollar is 93 rubles and 52 kopecks at the Bank of Russia rate.",
        ),
        (
            english_request("convert_rub", "how many roubles is zero yen"),
            TODAY,
            "0 yen is 0 rubles at the Bank of Russia rate.",
        ),
        (
            english_request("convert", "Convert a Russian rouble to RUB"),
            TODAY,
            "Those are the same currency.",
        ),
        (
            english_request("rate", "What's the exchange rate for JPY tomorrow?"),
            TOMORROW,
            "100 yen at the Bank of Russia rate for tomorrow — 61 rubles and 25 "
            "kopecks, 1 ruble and 25 kopecks more than today.",
        ),
        (
            english_request("rate", "What's the exchange rate for yen tomorrow?"),
            TODAY,
            "The Bank of Russia hasn't published tomorrow's rate yet. "
            "100 yen now — 61 rubles and 25 kopecks.",
        ),
        (
            english_request("rate", "What is the exchange rate for US dollars today?"),
            "2026-01-19",
            "US dollar at the Bank of Russia rate — 92 rubles and 31 kopecks, "
            "and for January 19 — 93 rubles and 52 kopecks.",
        ),
        (
            english_request("all", "Exchange rates tomorrow"),
            TOMORROW,
            "Bank of Russia rates for tomorrow: US dollar — 93 rubles and 52 kopecks, "
            "euro — 100 rubles and 50 kopecks, Chinese yuan — 13 rubles and 25 kopecks.",
        ),
        (
            english_request("all", "Exchange rates today"),
            TOMORROW,
            "Bank of Russia rates: US dollar — 92 rubles and 31 kopecks, "
            "euro — 101 rubles and 24 kopecks, Chinese yuan — 13 rubles and 10 kopecks.",
        ),
    ],
)
async def test_english_rates_and_conversions(hass, sensor, trigger, date, expected):
    hass.states.async_set(sensor.entity_id, "on", {"Date": date, "Valute": VALUTE})
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    assert await handler(trigger, Context()) == expected


@pytest.mark.parametrize(
    ("sentence", "expected"),
    [
        (
            "Convert one Canadian dollar to Australian dollars",
            "1 Canadian dollar is 2 Australian dollars",
        ),
        ("Convert one US dollar to CAD", "1 US dollar is 8 Canadian dollars"),
        ("Convert Canadian dollars twenty-one to USD", "21 Canadian dollars is 2.6 US dollars"),
        (
            "Convert one Canadian dollar and fifty cents to Australian dollars",
            "1.5 Canadian dollars is 3 Australian dollars",
        ),
        ("Convert a British pound in EGP", "1 British pound is 2 Egyptian pounds"),
        (
            "Convert one Belarusian rouble to Russian rubles",
            "1 Belarusian ruble is 30 rubles",
        ),
        ("Convert two dollars in cash to euros", "2 US dollars is 9.6 euros"),
        (
            "Convert one billion two million three thousand four hundred and "
            "twenty-one rubles to CAD",
            "1002003421 rubles is about 167000570 Canadian dollars",
        ),
    ],
)
async def test_english_amount_and_currency_disambiguation(
    hass, sensor, sentence, expected
):
    rates = {
        code: {"Value": value, "Previous": value, "Nominal": 1}
        for code, value in {
            "USD": 48, "EUR": 10, "CAD": 6, "AUD": 3, "GBP": 12, "EGP": 6, "BYN": 30
        }.items()
    }
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": rates})
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    assert await handler(english_request("convert", sentence), Context()) == (
        f"{expected} at the Bank of Russia rate."
    )


@pytest.mark.parametrize(
    ("sentence", "amount", "base", "quote"),
    [
        ("Сколько долларов в пяти тысячах рублей?", 5000, "RUB", "USD"),
        ("Два с половиной доллара в евро", 2.5, "USD", "EUR"),
        ("Две с половиной тысячи евро в рублях", 2500, "EUR", "RUB"),
        ("Полмиллиона рублей сколько в долларах?", 500000, "RUB", "USD"),
        ("Сколько рублей в одной тысяче долларов?", 1000, "USD", "RUB"),
        ("Три белорусских рубля сколько в евро", 3, "BYN", "EUR"),
        ("Два канадских доллара сколько юаней", 2, "CAD", "CNY"),
        ("Сотня баксов сколько евро", 100, "USD", "EUR"),
        (",5 доллара в евро", 0.5, "USD", "EUR"),
        ("1\u202f500,50 доллара в евро", 1500.50, "USD", "EUR"),
        ("Сколько евро в одном рубле и одной копейке?", 1.01, "RUB", "EUR"),
        ("Сколько рублей в трёхстах сорока двух йенах?", 342, "JPY", "RUB"),
        ("100₽ в евро", 100, "RUB", "EUR"),
    ],
)
def test_spoken_conversion_amounts(sentence, amount, base, quote):
    query = ru_currency.parse(request("convert", sentence, "не исходный текст"))
    assert (query.kind, query.amount, query.base, query.quote) == ("convert", amount, base, quote)


async def test_currency_routes_through_assist(hass, sensor):
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    entry = MockConfigEntry(
        domain=DOMAIN, options={"currency": True, "rates_sensor": sensor.id}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    async def say(sentence, language):
        result = await async_converse(hass, sentence, None, Context(), language=language)
        return result.as_dict()["response"]

    pairs = [
        ("Сколько в евро десять тысяч рублей?", "ru", "Десять тысяч рублей — это примерно сто евро"),
        ("Сколько евро за 10050 рублей?", "ru", "Десять тысяч пятьдесят рублей — это сто евро"),
        ("Сто долларов сколько в евро", "ru", "Сто долларов — это примерно девяносто три евро"),
        ("Сколько мне дадут евро за сто долларов?", "ru", "Сто долларов — это примерно девяносто три евро"),
        ("1,5 доллара — это сколько в рублях?", "ru", "1,5 доллара — это сто сорок рублей"),
        ("Переведи $100 в рублях", "ru", "Сто долларов — это девять тысяч триста пятьдесят два рубля"),
        ("100 USD в рублях", "ru", "Сто долларов — это девять тысяч триста пятьдесят два рубля"),
        ("Сколько рублей за один доллар и пятьдесят центов?", "ru", "1,5 доллара — это сто сорок рублей"),
        ("Сколько рублей в одном долларе и пятидесяти центах?", "ru", "1,5 доллара — это сто сорок рублей"),
        ("Сколько рублей в двухстах иенах?", "ru", "Двести иен — это сто двадцать три рубля"),
        ("Сколько рублей в нуле долларов?", "ru", "Ноль долларов — это ноль рублей"),
        ("Два с половиной доллара в рублях", "ru", "2,5 доллара — это двести тридцать четыре рубля"),
        ("Две с половиной тысячи евро в рублях", "ru", "Две тысячи пятьсот евро — это двести пятьдесят одна тысяча двести пятьдесят рублей"),
        ("Полмиллиона рублей сколько в долларах?", "ru", "Пятьсот тысяч рублей — это примерно пять тысяч триста сорок шесть долларов"),
        ("Сколько евро в пяти тысячах рублей?", "ru", "Пять тысяч рублей — это примерно пятьдесят евро"),
        ("Сколько рублей в долларах?", "ru", UNKNOWN),
        ("Сколько рублей за одну тысячную доллара?", "ru", UNKNOWN),
        ("Сколько рублей за один юань и пять центов?", "ru", UNKNOWN),
        ("Сколько рублей за один доллар и сто центов?", "ru", UNKNOWN),
        ("Сто японских долларов в евро", "ru", UNKNOWN),
        ("50 USD 100 сколько в рублях", "ru", UNKNOWN),
        ("− 5 долларов в евро", "ru", UNKNOWN),
        ("- 5 долларов в евро", "ru", UNKNOWN),
        ("Минус пять долларов сколько в евро", "ru", UNKNOWN),
        ("Два с половиной с половиной доллара в евро", "ru", UNKNOWN),
        ("100 долларов сколько евро?", "ru", "Сто долларов — это примерно девяносто три евро"),
        ("Сколько рублей в одной тысяче долларов?", "ru", "Тысяча долларов — это девяносто три тысячи пятьсот двадцать рублей"),
        ("Сколько будет в евро десять тысяч рублей?", "ru", "Десять тысяч рублей — это примерно сто евро"),
        ("Сколько сегодня евро?", "ru", "Евро по курсу ЦБ — сто рублей пятьдесят копеек"),
        ("Подскажи курс юаня", "ru", "Юань по курсу ЦБ — тринадцать рублей двадцать пять копеек"),
        ("Двести песо это сколько рублей", "ru", UNKNOWN),
        ("Convert USD 100 to EUR", "en-GB", "100 US dollars is about 93 euros"),
        ("USD 100 в рублях", "ru", "Сто долларов — это девять тысяч триста пятьдесят два рубля"),
        ("100 долларов США в рублях", "ru", "Сто долларов — это девять тысяч триста пятьдесят два рубля"),
        ("100 долларов по текущему курсу в рублях", "ru", "Сто долларов — это девять тысяч триста пятьдесят два рубля"),
        ("USD 100 по сегодняшнему курсу в рублях", "ru", "Сто долларов — это девять тысяч триста пятьдесят два рубля"),
        ("Один доллар пятьдесят центов по нынешнему курсу в рублях", "ru", "1,5 доллара — это сто сорок рублей"),
        ("Convert two dollars at today's rate to euros", "en", "2 US dollars is 1.9 euros"),
        ("Convert one dollar and fifty cents at today’s rate to euros", "en", "1.5 US dollars is 1.4 euros"),
        ("Convert 50 USD 100 at today's rate to EUR", "en", UNKNOWN_EN),
        ("50 USD 100 по текущему курсу в рублях", "ru", UNKNOWN),
        ("Переведи один рубль и одну копейку в доллары", "ru", "1,01 рубля — это"),
        ("Переведи один рубль и одну копейку в евро", "ru", "1,01 рубля — это"),
        ("Convert one hundred thousand and a hundred dollars to EUR", "en", "100100 US dollars is"),
        ("Один доллар пятьдесят центов в рублях", "ru", "1,5 доллара — это сто сорок рублей"),
        ("Convert one dollar and fifty cents to euros", "en", "1.5 US dollars is 1.4 euros"),
        ("Convert USD to EUR", "en", "1 US dollar is 0.93 euros"),
        ("Доллар в рублях", "ru", "Один доллар — это девяносто три рубля пятьдесят две копейки"),
        ("Convert 50 USD 100 to EUR", "en", UNKNOWN_EN),
        ("50 USD 100 в рублях", "ru", UNKNOWN),
        ("Convert USD a few to EUR", "en", UNKNOWN_EN),
        ("USD несколько в рублях", "ru", UNKNOWN),
        ("Convert two hundred yen to rubles", "en-GB", "200 yen is 123 rubles"),
        (
            "Convert two hundred yen to rubles",
            "ru-RU",
            "Двести иен — это сто двадцать три рубля",
        ),
        ("1,500 roubles in JPY", "en", "1500 rubles is 2449 yen"),
        ("How many rubles is 1.5 yen?", "en", "1.5 yen is 92 kopecks"),
        ("How many roubles  is two pesos?", "en", UNKNOWN_EN),
        (
            "What is the exchange rate for yen tomorrow?",
            "en",
            "The Bank of Russia hasn't published tomorrow's rate yet.",
        ),
        ("Exchange rates today", "en", "Bank of Russia rates: US dollar — 93 rubles"),
    ]
    for sentence in (
        "100 долларов сколько в рублях?",
        "Сто долларов, это сколько будет в рублях?",
        "100 долларов это сколько рублей",
        "Сто долларов в рублях сколько будет?",
        "Сколько рублей в ста долларах?",
        "Сколько рублей за USD 100?",
        "Сколько рублей за $100?",
        "Сколько в рублях 100$?",
        "Сколько в рублях 100 долларов?",
        "Подскажи, сколько я получу рублей за сотню баксов?",
        "Посчитай 100 долларов по курсу на сегодня в рублях",
        "Сто долларов сколько получится в рублях по курсу Центробанка?",
        "Сто долларов это в рублях сколько?",
    ):
        assert (await say(sentence, "ru"))["speech"]["plain"]["speech"] == (
            "Сто долларов — это девять тысяч триста пятьдесят два рубля по курсу ЦБ."
        ), sentence
    for sentence in (
        "Доллар почём?", "Курс доллара", "Подскажи курс доллара",
        "Сколько сегодня доллар?", "Доллар сейчас по сколько?", "Почем доллар?",
        "Сколько стоит сейчас один доллар?", "Какой официальный курс у доллара по ЦБ?",
        "Сколько стоит доллар на данный момент?",
    ):
        assert (await say(sentence, "ru"))["speech"]["plain"]["speech"] == DOLLAR, sentence
    for sentence, expected in (
        ("Курс евро к доллару", "Один евро — 1,075 доллара по курсу ЦБ."),
        ("Сколько долларов стоит евро?", "Один евро — 1,075 доллара по курсу ЦБ."),
        ("Курс доллара к евро", "Один доллар — 0,9305 евро по курсу ЦБ."),
        ("Сколько евро стоит доллар?", "Один доллар — 0,9305 евро по курсу ЦБ."),
        ("Курс евро к юаню", "Один евро — 7,585 юаня по курсу ЦБ."),
        ("Курс евро к юани", "Один евро — 7,585 юаня по курсу ЦБ."),
        ("Курс доллара и бакса", DOLLAR),
        ("Курс рубля", "Это одна и та же валюта."),
        ("Курс евро доллар", "По курсу ЦБ евро — сто рублей пятьдесят копеек, доллар — девяносто три рубля пятьдесят две копейки."),
        ("Сколько стоят евро и доллар?", "По курсу ЦБ евро — сто рублей пятьдесят копеек, доллар — девяносто три рубля пятьдесят две копейки."),
        ("Курс евро, песо и доллара", UNKNOWN),
        ("Курс евро и фунта", "По курсу ЦБ евро — сто рублей пятьдесят копеек. Нет данных: фунт."),
    ):
        assert (await say(sentence, "ru"))["speech"]["plain"]["speech"] == expected, sentence
    for sentence, language, expected in pairs:
        speech = (await say(sentence, language))["speech"]["plain"]["speech"]
        assert speech.startswith(expected), sentence
    assert (await say("Put the books in the cupboard", "en"))["response_type"] == "error"


@pytest.mark.parametrize(
    ("sentence", "language", "expected"),
    [
        ("курс иены в рублях", "ru", RATE_CURRENT),
        ("Сколько стоит доллар", "ru", DOLLAR),
        ("Курс рубля", "ru", "Это одна и та же валюта."),
        ("Сколько рублей за два канадских доллара?", "ru", "Два канадских доллара — это сто рублей по курсу ЦБ."),
        ("Курс евро к канадскому доллару", "ru", "Один евро — 2,01 канадского доллара по курсу ЦБ."),
        ("Курс евро канадского доллара", "ru", "По курсу ЦБ евро — сто рублей пятьдесят копеек, канадский доллар — пятьдесят рублей."),
        ("Курс доллара США к евро", "ru", "Один доллар — 0,9305 евро по курсу ЦБ."),
        ("Сколько в долларах США сто рублей?", "ru", "Сто рублей — это одна целая одна десятая доллара по курсу ЦБ."),
        ("Сколько в фунтах стерлингов 115 рублей?", "ru", "Сто пятнадцать рублей — это один фунт по курсу ЦБ."),
        ("100 SGD в рублях", "ru", "Сто SGD — это шесть тысяч рублей по курсу ЦБ."),
        ("Сколько в долларах США EUR 100?", "ru", "Сто евро — это примерно сто семь долларов по курсу ЦБ."),
        ("Сколько рублей за USD 100 сегодня?", "ru", "Сто долларов — это девять тысяч триста пятьдесят два рубля по курсу ЦБ."),
        ("Сколько в рублях $100 долларов?", "ru", "Сто долларов — это девять тысяч триста пятьдесят два рубля по курсу ЦБ."),
        ("Курс евро и египетского фунта", "ru", "По курсу ЦБ евро — сто рублей пятьдесят копеек, египетский фунт — два рубля."),
        (
            "двести иен в рублях",
            "ru",
            "Двести иен — это сто двадцать три рубля по курсу ЦБ.",
        ),
        (
            "двести иен это сколько рублей",
            "ru",
            "Двести иен — это сто двадцать три рубля по курсу ЦБ.",
        ),
        (
            "Exchange rate for yen in rubles",
            "en",
            "100 yen at the Bank of Russia rate — 61 rubles and 25 kopecks, "
            "1 ruble and 25 kopecks more than the previous rate.",
        ),
    ],
)
async def test_currency_does_not_skip_matching_automation(
    hass, sensor, sentence, language, expected
):
    rates = {
        **VALUTE,
        "CAD": {"Value": 50, "Previous": 50, "Nominal": 1},
        "EGP": {"Value": 2, "Previous": 2, "Nominal": 1},
        "GBP": {"Value": 115, "Previous": 115, "Nominal": 1},
        "SGD": {"Value": 60, "Previous": 60, "Nominal": 1},
    }
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": rates})
    entry = MockConfigEntry(
        domain=DOMAIN, options={"currency": True, "rates_sensor": sensor.id}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    automation = AsyncMock(return_value=None)
    # Hassil удаляет конечную пунктуацию из реплики, но не из шаблона.
    unsubscribe = get_agent_manager(hass).register_trigger([sentence.removesuffix("?")], automation)
    try:
        result = await async_converse(hass, sentence, None, Context(), language=language)
        assert result.as_dict()["response"]["speech"]["plain"]["speech"] == expected
        automation.assert_awaited_once()
    finally:
        unsubscribe()


async def test_currency_template_receives_original_phrase(hass, sensor):
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    entry = MockConfigEntry(domain=DOMAIN, options={
        "currency": True, "rates_sensor": sensor.id,
        "responses": {"currency": "{{ sentence }}: {{ answer }}"},
    })
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    sentence = "Подскажи, 1,5 доллара — это сколько в рублях?"
    result = await async_converse(hass, sentence, None, Context(), language="ru")
    assert result.as_dict()["response"]["speech"]["plain"]["speech"] == (
        f"{sentence}: 1,5 доллара — это сто сорок рублей по курсу ЦБ."
    )


async def test_russian_conversion_requires_czech_qualifier_for_crowns(hass, sensor):
    rates = {**VALUTE, "CZK": {"Value": 18.704, "Previous": 18.704, "Nominal": 1}}
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": rates})
    entry = MockConfigEntry(
        domain=DOMAIN, options={"currency": True, "rates_sensor": sensor.id}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    result = await async_converse(
        hass, "один доллар в чешских кронах", None, Context(), language="ru"
    )
    assert result.as_dict()["response"]["speech"]["plain"]["speech"] == (
        "Один доллар — это пять чешских крон по курсу ЦБ."
    )
    for sentence in (
        "один доллар в кронах",
        "Хватит ли ста тысяч рублей на покупку за тысячу долларов?",
    ):
        result = await async_converse(hass, sentence, None, Context(), language="ru")
        assert result.as_dict()["response"]["response_type"] == "error"


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (request("convert", "минус пять долларов в евро"), UNKNOWN),
        (request("convert", "−5 долларов в евро"), UNKNOWN),
        (request("convert_rub", "-0,5 доллара это сколько рублей"), UNKNOWN),
        (english_request("convert", "Convert minus five dollars to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert -5 dollars to euros"), UNKNOWN_EN),
        (english_request("convert_rub", "How many rubles is −.5 dollars?"), UNKNOWN_EN),
        (english_request("convert", "Convert one point dollars to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert one point twenty dollars to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert one point five point two dollars to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert about umpteen dollars to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert about one blarg dollars to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert about dollars to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert about . dollars to euros"), UNKNOWN_EN),
        (request("convert", "Сколько будет несколько долларов в евро"), UNKNOWN),
        (request("convert", "Сколько будет двадцать с лишним долларов в евро"), UNKNOWN),
        (request("convert", "Сколько будет примерно −200 долларов в евро"), UNKNOWN),
        (request("convert", "Сколько будет , долларов в евро"), UNKNOWN),
        (request("convert", "USD минус пять в евро"), UNKNOWN),
        (request("convert", "USD 10 20 в евро"), UNKNOWN),
        (request("convert", "Один доллар сто центов в евро"), UNKNOWN),
        (request("convert", "Один юань пятьдесят центов в евро"), UNKNOWN),
        (request("convert", "Полтора доллара и пятьдесят центов в евро"), UNKNOWN),
        (english_request("convert", "Convert USD minus five to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert USD ten twenty to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert one dollar and one hundred cents to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert one yuan and fifty cents to euros"), UNKNOWN_EN),
        (english_request("convert", "Convert 1.5 dollars and fifty cents to euros"), UNKNOWN_EN),
        (
            request("convert", "пять долларов в евро"),
            "Пять долларов — это четыре целых семь десятых евро по курсу ЦБ.",
        ),
        (
            english_request("convert", "Convert five dollars to euros"),
            "5 US dollars is 4.7 euros at the Bank of Russia rate.",
        ),
    ],
)
async def test_conversion_rejects_negative_and_malformed_amounts(hass, sensor, trigger, expected):
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    assert await handler(trigger, Context()) == expected


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (
            request("all", "Курс доллара и евро"),
            "По курсу ЦБ два доллара — сто восемьдесят семь рублей четыре копейки, евро — сто рублей пятьдесят копеек.",
        ),
        (
            english_request("all", "Exchange rates today"),
            "Bank of Russia rates: 2 US dollars — 187 rubles and 4 kopecks.",
        ),
    ],
)
async def test_cbr_summary_names_nominal(hass, sensor, trigger, expected):
    rates = {"USD": {"Value": 187.04, "Previous": 187.04, "Nominal": 2}}
    if trigger.get("phrase_language") != "en":
        rates["EUR"] = VALUTE["EUR"]
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": rates})
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    assert await handler(trigger, Context()) == expected


async def test_named_rates_through_assist(hass, sensor, monkeypatch):
    agent = AsyncMock()
    monkeypatch.setattr(currency, "async_action", agent)
    entry = MockConfigEntry(domain=DOMAIN, options={
        "currency": True, "rates_sensor": sensor.id, "llm_agent": AGENT,
    })
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    source = entry.runtime_data["rates"]
    load = AsyncMock(wraps=source.async_rates)
    monkeypatch.setattr(source, "async_rates", load)

    async def say(sentence, language="ru"):
        load.reset_mock()
        result = await async_converse(hass, sentence, None, Context(), language=language)
        load.assert_awaited_once()
        agent.assert_not_called()
        return result.as_dict()["response"]["speech"]["plain"]["speech"]

    rates = {**VALUTE, "GBP": {"Value": 115, "Previous": 115, "Nominal": 1}}
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": rates})
    sentence = "Курс евро, иены, доллара, юаня и фунта"
    four = (
        "По курсу ЦБ евро — сто рублей пятьдесят копеек, "
        "сто иен — шестьдесят один рубль двадцать пять копеек, "
        "доллар — девяносто три рубля пятьдесят две копейки, "
        "юань — тринадцать рублей двадцать пять копеек"
    )
    assert await say(sentence) == four + ", фунт — сто пятнадцать рублей."
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    assert await say(sentence) == four + ". Нет данных: фунт."
    assert await say("Курс фунта и франка") == "Нет данных: фунт, франк."
    assert await say("Курс евро и фунта", "en") == (
        "Bank of Russia rates: euro — 100 rubles and 50 kopecks. No data for: British pound."
    )
    assert await say("Курсы рубля и иены") == (
        "По курсу ЦБ рубль — один рубль, сто иен — шестьдесят один рубль двадцать пять копеек."
    )
    assert await say("Курс евро через неделю и доллара") == UNKNOWN


async def test_named_cross_rates_by_date(hass, sensor, monkeypatch):
    agent = AsyncMock()
    monkeypatch.setattr(currency, "async_action", agent)
    handler = await load_currency(hass, MockConfigEntry(domain=DOMAIN, options={
        "rates_sensor": sensor.id, "rates_quote": "USD", "llm_agent": AGENT,
    }))
    today = request("all", "Курс евро и иены")
    for code, expected in (
        ("USD", UNAVAILABLE),
        ("JPY", "По курсу ЦБ: евро — 1,097 доллара. Нет данных: иена."),
    ):
        rates = {**VALUTE, code: {k: v for k, v in VALUTE[code].items() if k != "Previous"}}
        hass.states.async_set(sensor.entity_id, "on", {"Date": TOMORROW, "Valute": rates})
        assert await handler(today, Context()) == expected

    for language, answer, missing in (
        ("ru", "По курсу ЦБ на завтра: евро — 1,075 доллара, иена — 0,006549 доллара.", " Нет данных: фунт."),
        ("en", "Rates at the Bank of Russia rate for tomorrow: euro — 1.075 US dollars, yen — 0.006549 US dollars.", " No data for: British pound."),
    ):
        for names, suffix in (("евро и иены", ""), ("евро, иены и фунта", missing)):
            query = request("all", f"Курс {names} на завтра")
            assert await handler({**query, "language": language}, Context()) == answer + suffix
    assert await handler(request("all", "Курс евро к рублю на завтра"), Context()) == (
        "Евро по курсу ЦБ на завтра — сто рублей пятьдесят копеек, "
        "на семьдесят четыре копейки меньше, чем сегодня."
    )
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    assert await handler(request("all", "Курс евро и иены завтра"), Context()) == (
        "Курс на завтра ЦБ ещё не установил. По курсу ЦБ: евро — 1,075 доллара, иена — 0,006549 доллара."
    )
    table = {"base": "USD", "rates": {"RUB": 100, "EUR": 0.8}, "date": TODAY}
    hass.states.async_set(sensor.entity_id, "on", table)
    assert await handler(request("rate", "Курс рубля"), Context()) == (
        "Один рубль — 0,01 доллара по данным сенсора (пятнадцатое января 2026 года)."
    )
    assert await handler(today, Context()) == (
        "По данным сенсора (пятнадцатое января 2026 года): евро — 1,25 доллара. Нет данных: иена."
    )
    hass.states.async_set(sensor.entity_id, "on", {**table, "date": TOMORROW})
    assert await handler(today, Context()) == UNAVAILABLE
    agent.assert_not_called()


async def test_local_currency_requires_read_access_to_sensor(hass, sensor):
    registry = er.async_get(hass)
    renamed = registry.async_update_entity(sensor.entity_id, new_entity_id="sensor.rates")
    hass.states.async_set(renamed.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    entry = MockConfigEntry(
        domain=DOMAIN, options={"currency": True, "rates_sensor": sensor.id}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    user = MockUser().add_to_hass(hass)
    user.mock_policy(
        {CAT_ENTITIES: {ENTITY_ENTITY_IDS: {renamed.entity_id: {POLICY_READ: True}}}}
    )
    context = Context(user_id=user.id)

    async def say():
        result = await async_converse(
            hass, "Convert two hundred yen to rubles", None, context, language="en"
        )
        return result.as_dict()["response"]["speech"]["plain"]["speech"]

    assert await say() == "200 yen is 123 rubles at the Bank of Russia rate."
    user.mock_policy({})
    assert await say() == UNAVAILABLE_EN


@pytest.mark.parametrize(
    ("state", "attrs"),
    [
        (None, {}),
        ("unavailable", {"Date": TODAY, "Valute": VALUTE}),
        ("on", {"Date": TODAY, "Valute": []}),
        ("on", {"Date": 20260115, "Valute": VALUTE}),
    ],
)
async def test_unavailable_sensor_never_calls_agent_or_http(
    hass, sensor, monkeypatch, state, attrs
):
    if state is not None:
        hass.states.async_set(sensor.entity_id, state, attrs)
    agent = AsyncMock()
    session = Mock()
    monkeypatch.setattr(currency, "async_action", agent)
    monkeypatch.setattr(currency, "async_get_clientsession", session)
    entry = MockConfigEntry(
        domain=DOMAIN, options={"rates_sensor": sensor.id, "llm_agent": AGENT}
    )
    handler = await load_currency(hass, entry)
    assert await currency.async_exchange(entry.runtime_data["rates"], "JPY") == {
        "error": "unavailable"
    }
    assert await handler(UNKNOWN_REQUEST, Context()) == UNAVAILABLE
    assert await handler(UNKNOWN_REQUEST_EN, Context()) == UNAVAILABLE_EN
    agent.assert_not_called()
    session.assert_not_called()


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    ("trigger", "language", "unknown", "agent_speech"),
    [
        (UNKNOWN_REQUEST, "ru", UNKNOWN, "Какой именно песо?"),
        (request("all", "Курс евро, песо и доллара"), "ru", UNKNOWN, "Какой именно песо?"),
        (request("convert", "Сто рублей в песо"), "ru", UNKNOWN, "Какой именно песо?"),
        (request("convert", "Сто мексиканских песо в рублях"), "ru", UNKNOWN, "Ответ агента."),
        (request("convert", "Сколько евро в одном чилийском песо?"), "ru", UNKNOWN, "Ответ агента."),
        (UNKNOWN_REQUEST_EN, "en", UNKNOWN_EN, "Which peso?"),
        (
            english_request("convert", "Convert two xusdx to RUB", language="ru"),
            "ru",
            UNKNOWN,
            "Какую валюту пересчитать?",
        ),
    ],
)
async def test_fallback_opt_in_uses_only_original_text(
    hass, sensor, enabled, trigger, language, unknown, agent_speech
):
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    context = Context()
    calls = []

    async def process(call):
        calls.append((dict(call.data), call.context.id))
        return {"response": {"speech": {"plain": {"speech": agent_speech}}}}

    hass.services.async_register(
        "conversation", "process", process, supports_response=SupportsResponse.ONLY
    )
    options = {"rates_sensor": sensor.id}
    if enabled:
        options["llm_agent"] = AGENT
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options=options)
    )
    assert await handler(RATE_TODAY, context) == RATE_CURRENT
    assert calls == []
    answer = await handler(trigger, context)
    if enabled:
        assert answer == agent_speech
        assert calls == [
            (
                {
                    "agent_id": AGENT,
                    "language": language,
                    "text": trigger["sentence"],
                },
                context.id,
            )
        ]
    else:
        assert answer == unknown
        assert calls == []


async def test_currency_calculation_error_does_not_call_agent(hass, sensor, monkeypatch):
    agent = AsyncMock()
    monkeypatch.setattr(currency, "async_action", agent)
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    handler = await load_currency(
        hass,
        MockConfigEntry(
            domain=DOMAIN, options={"rates_sensor": sensor.id, "llm_agent": AGENT}
        ),
    )
    assert await handler(
        english_request("convert", "Convert one Japanese yen to Swiss francs"), Context()
    ) == UNAVAILABLE_EN
    assert await handler(request("convert", "100 фунтов стерлингов в рублях"), Context()) == UNAVAILABLE
    for sentence in (
        "50 USD 100 в рублях", "50 USD 100 сколько в рублях",
        "минус пять долларов сколько в евро", "− 5 долларов в евро", "- 5 долларов в евро",
        "два с половиной с половиной доллара в евро", "два с половиной пять долларов в евро",
        "Сколько рублей за одну тысячную доллара?", "одна миллионная доллара в евро",
        "сто японских долларов в евро", "Сколько рублей за один доллар и сто центов?",
        "Сколько рублей за один юань и пять центов?", "Сколько рублей в долларах?",
        "Сколько я получу рублей за сто долларов в обменнике?", "сто с комиссией долларов в евро",
        "сто на бирже долларов в евро", "через месяц сто долларов в евро", "$100 евро в рублях",
        "Сколько рублей в пяти копейках?", "Сколько будет , долларов в евро",
        "Включи свет и пересчитай сто песо в рублях", "сто UſD в рублях",
        "Минус сто мексиканских песо в рублях", "сто мексиканских включи свет песо в рублях",
        "сто KZT в рублях", "сто рублей в KZT",
        "Сто долларов в мексиканских рублях", "Включи свет и переведи сто рублей в чилийских песо",
    ):
        assert await handler(request("convert", sentence), Context()) == UNKNOWN, sentence
    assert await handler(
        request("all", "Курс евро и песо, а ещё включи свет и назови курс доллара"), Context()
    ) == UNKNOWN
    assert await handler(english_request("convert", "Convert 50 USD 100 to EUR"), Context()) == UNKNOWN_EN
    agent.assert_not_called()


@pytest.mark.parametrize(
    ("trigger", "unknown"),
    [(UNKNOWN_REQUEST, UNKNOWN), (UNKNOWN_REQUEST_EN, UNKNOWN_EN)],
)
async def test_fallback_without_answer_cannot_reenter(hass, sensor, trigger, unknown):
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    entry = MockConfigEntry(
        domain=DOMAIN, options={"rates_sensor": sensor.id, "llm_agent": AGENT}
    )
    handler = await load_currency(hass, entry)
    source = entry.runtime_data["rates"]
    nested = []

    async def process(call):
        assert not nested
        nested.append(None)
        nested[0] = await handler(trigger, call.context)
        assert await currency.async_exchange(source, "XXX") == {
            "error": "unknown_currency"
        }
        assert (await currency.async_exchange(source, "JPY"))["converted"] == 0.6125
        return {"response": {"speech": {}}}

    hass.services.async_register(
        "conversation", "process", process, supports_response=SupportsResponse.ONLY
    )
    assert await handler(trigger, Context()) == unknown
    assert nested == [unknown]


def http_fixture(monkeypatch):
    client = MagicMock()
    response = Mock(status=200, payload=AsyncMock())

    async def chunks(size):
        yield json.dumps(await response.payload()).encode()

    response.content.iter_chunked = chunks
    client.get.return_value.__aenter__.return_value = response
    session = Mock(return_value=client)
    monkeypatch.setattr(currency, "async_get_clientsession", session)
    return session, client, response


async def test_builtin_fetches_once_concurrently_and_refreshes_at_expiry(
    hass, monkeypatch
):
    session, client, response = http_fixture(monkeypatch)
    time = 100.0
    monkeypatch.setattr(currency, "monotonic", lambda: time)
    entry = MockConfigEntry(domain=DOMAIN, options={"rates_builtin": True})
    handler = await load_currency(hass, entry)
    source = entry.runtime_data["rates"]
    session.assert_not_called()

    fetching = asyncio.Event()
    release = asyncio.Event()

    async def json(**_):
        fetching.set()
        await release.wait()
        return {"Date": TODAY, "Valute": VALUTE}

    response.payload.side_effect = json
    async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(handler(RATE_TODAY, Context()))
        await fetching.wait()
        second = tasks.create_task(handler(CONVERT_RUB, Context()))
        exchange = tasks.create_task(currency.async_exchange(source, "jpy", amount=200))
        await asyncio.sleep(0)
        client.get.assert_called_once_with(
            "https://www.cbr-xml-daily.ru/daily_json.js",
            timeout=ClientTimeout(total=10),
            allow_redirects=False,
        )
        time += 5
        release.set()
    assert first.result() == RATE_CURRENT
    assert second.result() == "Двести иен — это сто двадцать три рубля по курсу ЦБ."
    assert exchange.result()["converted"] == 122.50
    response.payload.assert_awaited_once_with()

    time += 3599
    assert await handler(RATE_TODAY, Context()) == RATE_CURRENT
    assert client.get.call_count == 1
    time += 1
    response.payload.side_effect = None
    response.payload.return_value = {"Date": TOMORROW, "Valute": VALUTE}
    assert await handler(RATE_TODAY, Context()) == RATE_WITH_PREVIOUS
    assert client.get.call_count == 2


@pytest.mark.parametrize(
    ("http_error", "json_error", "payload"),
    [
        (ClientError, None, None),
        (302, None, None),
        (None, None, {"Date": TODAY, "Valute": VALUTE, "extra": " " * 1048576}),
        (TimeoutError, None, None),
        (None, ValueError, None),
        (None, None, []),
        (None, None, {"Valute": [], "Date": TODAY}),
        (None, None, {"Valute": VALUTE, "Date": None}),
    ],
)
async def test_builtin_does_not_cache_failed_fetches(
    hass, monkeypatch, http_error, json_error, payload
):
    _, client, response = http_fixture(monkeypatch)
    enter = client.get.return_value.__aenter__
    if http_error == 302:
        response.status = http_error
    else:
        enter.side_effect = http_error
    response.payload.side_effect = json_error
    response.payload.return_value = payload
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_builtin": True})
    )
    assert await handler(RATE_TODAY, Context()) == UNAVAILABLE
    if http_error:
        response.payload.assert_not_awaited()
    enter.side_effect = None
    response.status = 200
    response.payload.side_effect = None
    response.payload.return_value = {"Valute": VALUTE, "Date": TODAY}
    assert await handler(RATE_TODAY, Context()) == RATE_CURRENT
    assert client.get.call_count == 2


@pytest.mark.parametrize(
    ("published", "when", "used_when", "available", "price"),
    [
        (TODAY, "today", "today", None, 61.25),
        (TOMORROW, "today", "today", None, 60.00),
        (TOMORROW, "tomorrow", "tomorrow", True, 61.25),
        (TODAY, "tomorrow", "today", False, 61.25),
        ("2026-01-19", "tomorrow", "today", False, 60.00),
        ("2026-01-13", "tomorrow", "today", False, 61.25),
    ],
)
async def test_exchange_keeps_publication_and_effective_day_separate(
    hass, sensor, sensor_source, published, when, used_when, available, price
):
    hass.states.async_set(
        sensor.entity_id, "on", {"Date": f"{published}T11:30:00+03:00", "Valute": VALUTE}
    )
    expected = {
        "base": "JPY",
        "quote": "RUB",
        "amount": 200,
        "unit_rate": price / 100,
        "converted": price * 2,
        "as_of": TODAY,
        "published_for": published,
        "when": used_when,
        "nominal": 100,
        "rub_per_nominal": price,
        "source": "cbr",
    }
    if available is not None:
        expected["tomorrow_available"] = available
    result = await currency.async_exchange(sensor_source, "jPy", amount=200, when=when)
    assert result == expected


async def test_exchange_uses_moscow_date_and_resolves_renamed_sensor(
    hass, sensor, sensor_source, monkeypatch
):
    instant = datetime(2026, 1, 15, 21, 15, tzinfo=UTC)
    monkeypatch.setattr(dt, "now", lambda tz=None: instant.astimezone(tz or UTC))
    session = Mock()
    monkeypatch.setattr(currency, "async_get_clientsession", session)
    renamed = er.async_get(hass).async_update_entity(
        sensor.entity_id, new_entity_id="sensor.renamed_exchange_rates"
    )
    hass.states.async_set(renamed.entity_id, "on", {"Date": TOMORROW, "Valute": VALUTE})
    result = await currency.async_exchange(sensor_source, "JPY", when="tomorrow")
    assert result["as_of"] == result["published_for"] == TOMORROW
    assert result["converted"] == 0.6125
    assert result["when"] == "today"
    assert result["tomorrow_available"] is False
    session.assert_not_called()


@pytest.mark.parametrize(
    ("base", "quote", "amount", "unit_rate", "converted"),
    [
        ("JPY", "KRW", 8, 1.225, 9.8),
        ("KRW", "JPY", 0, 40 / 49, 0),
        ("JPY", "JPY", 0.3, 1, 0.3),
        ("RUB", "KRW", 2, 2, 4),
        ("RUB", "RUB", 1, 1, 1),
    ],
)
async def test_exchange_cross_rates_use_both_nominals(
    hass, sensor, sensor_source, base, quote, amount, unit_rate, converted
):
    rates = {
        "JPY": VALUTE["JPY"],
        "KRW": {"Nominal": "1000", "Value": "500.0"},
        "USD": None,
    }
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": rates})
    result = await currency.async_exchange(sensor_source, base, quote, amount)
    assert result["unit_rate"] == unit_rate
    assert result["converted"] == converted
    if "RUB" not in (base, quote):
        assert "nominal" not in result and "rub_per_nominal" not in result
    elif base == quote:
        assert result["nominal"] == result["rub_per_nominal"] == 1
    else:
        assert result["nominal"] == 1000
        assert result["rub_per_nominal"] == 500.0


async def test_exchange_avoids_binary_rounding_before_serializing(
    hass, sensor, sensor_source
):
    hass.states.async_set(
        sensor.entity_id,
        "on",
        {"Date": TODAY, "Valute": {"JPY": {"Nominal": 100, "Value": 10}}},
    )
    result = await currency.async_exchange(sensor_source, "JPY", amount=3)
    assert result["converted"] == 0.3


@pytest.mark.parametrize(
    ("published", "when", "row"),
    [
        ("2026-02-30", "today", VALUTE["JPY"]),
        ("20260115", "today", VALUTE["JPY"]),
        (TODAY, "today", None),
        (TODAY, "today", {}),
        (TOMORROW, "today", {"Nominal": 100, "Value": 61.25}),
        (TOMORROW, "tomorrow", {"Nominal": 100, "Previous": 60}),
        *(
            (TODAY, "today", {"Nominal": 100, "Value": value})
            for value in ("", "not a price", float("nan"), float("inf"), True, -1, 0)
        ),
        *(
            (TODAY, "today", {"Value": 61.25, "Nominal": nominal})
            for nominal in (None, float("nan"), float("inf"), True, -1, 0, 1.5, "1e1000")
        ),
    ],
)
async def test_exchange_rejects_bad_requested_data(
    hass, sensor, sensor_source, published, when, row
):
    hass.states.async_set(
        sensor.entity_id, "on", {"Date": published, "Valute": {"JPY": row}}
    )
    assert await currency.async_exchange(sensor_source, "RUB", "JPY", when=when) == {
        "error": "unavailable"
    }


@pytest.mark.parametrize("base,quote", [("XXX", "RUB"), ("RUB", "XXX"), ("XXX", "XXX")])
async def test_exchange_unknown_codes_do_not_call_agent(
    hass, sensor, monkeypatch, base, quote
):
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    source = rates_source(
        hass,
        MockConfigEntry(
            domain=DOMAIN, options={"rates_sensor": sensor.id, "llm_agent": AGENT}
        ),
    )
    agent = AsyncMock()
    monkeypatch.setattr(currency, "async_action", agent)
    assert await currency.async_exchange(source, base, quote) == {
        "error": "unknown_currency"
    }
    agent.assert_not_called()


@pytest.mark.parametrize(
    "arguments",
    [
        {"amount": amount}
        for amount in (float("nan"), float("inf"), float("-inf"), True, -1, "200")
    ]
    + [
        {"base": "ЈPY"},
        {"base": "US"},
        {"quote": "1AB"},
        {"when": "next_week"},
    ],
)
async def test_exchange_rejects_invalid_arguments_before_http(
    hass, monkeypatch, arguments
):
    session, _, _ = http_fixture(monkeypatch)
    source = rates_source(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_builtin": True})
    )
    assert await currency.async_exchange(source, **({"base": "JPY"} | arguments)) == {
        "error": "invalid_arguments"
    }
    session.assert_not_called()


async def test_exchange_rejects_nonfinite_output(hass, sensor, sensor_source):
    hass.states.async_set(sensor.entity_id, "on", {"Date": TODAY, "Valute": VALUTE})
    assert await currency.async_exchange(sensor_source, "USD", amount=1e308) == {
        "error": "unavailable"
    }


TABLE = {"base": "eUr", "rates": {"usd": "1.25", "GbP": 0.8}}


async def test_table_uses_request_quote_then_manual_then_live_ha_currency(
    hass, sensor, monkeypatch
):
    session = Mock()
    monkeypatch.setattr(currency, "async_get_clientsession", session)
    hass.config.currency = "USD"
    hass.states.async_set(sensor.entity_id, "ok", TABLE)
    automatic = rates_source(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    manual = rates_source(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id, "rates_quote": "gbp"})
    )

    assert (await automatic.async_rates()).codes == ["EUR", "GBP", "USD"]
    assert await currency.async_exchange(automatic, "EUR", amount=10) == {
        "base": "EUR",
        "quote": "USD",
        "amount": 10,
        "unit_rate": 1.25,
        "converted": 12.5,
        "as_of": TODAY,
        "published_for": None,
        "when": "today",
        "source": "sensor",
    }
    assert (await currency.async_exchange(manual, "USD", amount=10))["converted"] == 6.4
    explicit = await currency.async_exchange(manual, "USD", "EUR", amount=10)
    assert (explicit["quote"], explicit["converted"]) == ("EUR", 8)
    reloaded = rates_source(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id, "rates_quote": None})
    )
    assert (await currency.async_exchange(reloaded, "EUR", amount=10))["quote"] == "USD"
    hass.config.currency = "EUR"
    same = await currency.async_exchange(reloaded, "EUR", amount=10)
    assert (same["quote"], same["unit_rate"], same["converted"]) == ("EUR", 1, 10)
    zero = await currency.async_exchange(reloaded, "USD", amount=0)
    assert (zero["unit_rate"], zero["converted"]) == (0.8, 0)
    hass.config.currency = "RUB"
    assert await currency.async_exchange(reloaded, "EUR") == {"error": "unknown_currency"}
    assert await currency.async_exchange(reloaded, "XYZ", "USD") == {"error": "unknown_currency"}
    session.assert_not_called()


async def test_cbr_manual_and_implicit_rub_quotes(hass, sensor):
    hass.config.currency = "USD"
    hass.states.async_set(sensor.entity_id, "ok", {"Date": TODAY, "Valute": VALUTE})
    implicit = rates_source(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    manual = rates_source(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id, "rates_quote": "USD"})
    )
    assert (await implicit.async_rates()).codes == ["CNY", "EUR", "JPY", "RUB", "USD"]
    assert (await currency.async_exchange(implicit, "JPY"))["quote"] == "RUB"
    assert (await currency.async_exchange(manual, "JPY"))["quote"] == "USD"
    assert (await currency.async_exchange(manual, "JPY", "RUB"))["rub_per_nominal"] == 61.25


@pytest.mark.parametrize(
    ("attributes", "published", "error"),
    [
        (TABLE, None, None),
        ({**TABLE, "date": "2026-01-11"}, "2026-01-11", None),
        ({**TABLE, "date": TODAY}, TODAY, None),
        ({**TABLE, "date": TOMORROW}, None, "unavailable"),
    ],
)
async def test_table_tomorrow_uses_snapshot_from_local_day(
    hass, sensor, sensor_source, attributes, published, error, monkeypatch
):
    instant = datetime(2026, 1, 15, 21, 15, tzinfo=UTC)
    monkeypatch.setattr(dt, "now", lambda tz=None: instant.astimezone(tz or UTC))
    hass.config.currency = "USD"
    hass.states.async_set(sensor.entity_id, "ok", attributes)
    result = await currency.async_exchange(sensor_source, "EUR", when="tomorrow")
    if error:
        assert result == {"error": error}
    else:
        assert result["as_of"] == TODAY
        assert result["published_for"] == published
        assert result["when"] == "today"
        assert result["tomorrow_available"] is False
        assert result["converted"] == 1.25


@pytest.mark.parametrize(
    "attributes",
    [
        {**TABLE, "Date": TODAY, "Valute": VALUTE},
        {"rates": TABLE["rates"]},
        {"base": "EUR"},
        {**TABLE, "base": "EU"},
        {**TABLE, "base": True},
        {**TABLE, "rates": [("USD", 1.25)]},
        {**TABLE, "rates": {}},
        {**TABLE, "rates": {"EUR": 1}},
        {**TABLE, "rates": {"USD": 2, "EUR": 2}},
        {**TABLE, "rates": {"USD": 1, "usd": 1}},
        {**TABLE, "rates": {"usd": 2, "eur": 1, "EUR": 1}},
        *({**TABLE, "rates": {code: 1.25}} for code in ("US", "USD ", "1SD", "USД", "")),
        *(
            {**TABLE, "rates": {"USD": value}}
            for value in (True, False, None, 0, -1.5, "invalid", "NaN", "inf", float("inf"))
        ),
        *(
            {**TABLE, "date": value}
            for value in (None, "2026-02-30", "20260115", "2026-01-15T11:00:00", 20260115)
        ),
    ],
)
async def test_invalid_table_is_unavailable_without_http(
    hass, sensor, sensor_source, attributes, monkeypatch
):
    session = Mock()
    monkeypatch.setattr(currency, "async_get_clientsession", session)
    hass.config.currency = "USD"
    hass.states.async_set(sensor.entity_id, "ok", attributes)
    assert await currency.async_exchange(sensor_source, "EUR") == {"error": "unavailable"}
    session.assert_not_called()


async def test_table_selected_sensor_rename_and_unavailability(hass, sensor, monkeypatch):
    session = Mock()
    agent = AsyncMock()
    monkeypatch.setattr(currency, "async_get_clientsession", session)
    monkeypatch.setattr(currency, "async_action", agent)
    hass.config.currency = "USD"
    entry = MockConfigEntry(
        domain=DOMAIN, options={"rates_sensor": sensor.id, "llm_agent": AGENT}
    )
    handler = await load_currency(hass, entry)
    source = entry.runtime_data["rates"]
    renamed = er.async_get(hass).async_update_entity(
        sensor.entity_id, new_entity_id="sensor.renamed_table"
    )
    hass.states.async_set(renamed.entity_id, "ok", {**TABLE, "rates": {**TABLE["rates"], "eur": "1.00"}})
    assert (await currency.async_exchange(source, "USD", "EUR"))["converted"] == 0.8
    for state in ("unknown", "unavailable"):
        hass.states.async_set(renamed.entity_id, state, TABLE)
        assert await currency.async_exchange(source, "EUR") == {"error": "unavailable"}
        assert await handler(UNKNOWN_REQUEST_EN, Context()) == UNAVAILABLE_EN
    session.assert_not_called()
    agent.assert_not_called()


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (request("rate", "Курс евро сегодня"), "Один евро — 1,25 доллара по данным сенсора."),
        (
            english_request("rate", "What's the exchange rate for euros today?"),
            "1 euro — 1.25 US dollars according to the sensor.",
        ),
        (
            {**request("rate", "Курс евро сегодня"), "language": "en-GB"},
            "1 euro — 1.25 US dollars according to the sensor.",
        ),
        (
            english_request("rate", "What's the exchange rate for euros today?", language="ru_RU"),
            "Один евро — 1,25 доллара по данным сенсора.",
        ),
        (
            request("all", "Курс евро и фунта"),
            "По данным сенсора: евро — 1,25 доллара, фунт — 1,562 доллара.",
        ),
        (
            english_request("all", "Exchange rates today"),
            "Rates according to the sensor: euro — 1.25 US dollars, British pound — 1.562 US dollars.",
        ),
        (
            english_request("convert", "Convert about 200 dollars to euros"),
            "200 US dollars is 160 euros according to the sensor.",
        ),
        (
            english_request("convert", "Convert about one point five euros to US dollars"),
            "1.5 euros is 1.875 US dollars according to the sensor.",
        ),
        (
            english_request("convert", "Convert dollars to euros"),
            "1 US dollar is 0.8 euros according to the sensor.",
        ),
        (
            request("convert", "Сколько будет 200 долларов в евро"),
            "Двести долларов — это сто шестьдесят евро по данным сенсора.",
        ),
        (
            request("convert", "Сколько будет примерно сто двадцать пять долларов в евро"),
            "Сто двадцать пять долларов — это сто евро по данным сенсора.",
        ),
        (
            request("convert", "Переведи примерно $200 в евро"),
            "Двести долларов — это сто шестьдесят евро по данным сенсора.",
        ),
        (
            request("convert", "Переведи $200 сегодня в евро"),
            "Двести долларов — это сто шестьдесят евро по данным сенсора.",
        ),
        (
            request("convert", "Доллар в евро"),
            "Один доллар — это 0,8 евро по данным сенсора.",
        ),
        (
            request("convert", "Полторы тысячи долларов в евро", "Полторы тысячи долларов"),
            "Тысяча пятьсот долларов — это тысяча двести евро по данным сенсора.",
        ),
        (
            request("convert", "1,5 тысячи долларов в евро", "1,5 тысячи долларов"),
            "Тысяча пятьсот долларов — это тысяча двести евро по данным сенсора.",
        ),
        (
            request("convert", "1 миллион 200 тысяч долларов в евро"),
            "Миллион двести тысяч долларов — это девятьсот шестьдесят тысяч евро по данным сенсора.",
        ),
        (
            request("convert", "1 млн двести тыс. долларов в евро"),
            "Миллион двести тысяч долларов — это девятьсот шестьдесят тысяч евро по данным сенсора.",
        ),
        (
            request("convert", "1\u202f500 долларов в евро"),
            "Тысяча пятьсот долларов — это тысяча двести евро по данным сенсора.",
        ),
        (
            request("convert", "Ноль тысяч долларов в евро"),
            "Ноль долларов — это ноль евро по данным сенсора.",
        ),
        (
            english_request("convert", "Convert zero euros to US dollars"),
            "0 euros is 0 US dollars according to the sensor.",
        ),
        (
            english_request("convert", "Convert 1.234 euros to US dollars"),
            "1.234 euros is 1.542 US dollars according to the sensor.",
        ),
        (
            english_request("convert", "Convert euros to EUR"),
            "Those are the same currency.",
        ),
        (request("convert", "Евро в евро", "Евро"), "Это одна и та же валюта."),
        (
            english_request("rate", "Exchange rate for euros in pounds"),
            "1 euro — 0.8 British pounds according to the sensor.",
        ),
        (request("rate", "Курс евро к рублю"), UNAVAILABLE),
        (request("rate", "Курс евро в рублях"), UNAVAILABLE),
        (request("rate", "Курс рубля"), UNAVAILABLE),
        (request("rate", "Курс ЦБ евро"), "Курсы ЦБ недоступны в этом источнике."),
        (
            english_request("rate", "Exchange rate for euros from the Bank of Russia"),
            "Bank of Russia rates are unavailable from this source.",
        ),
        (english_request("convert", "Convert a pound to Russian rubles"), UNAVAILABLE_EN),
    ],
)
async def test_table_speech_uses_requested_language_and_respects_explicit_quote(
    hass, sensor, trigger, expected, monkeypatch
):
    session = Mock()
    agent = AsyncMock()
    monkeypatch.setattr(currency, "async_get_clientsession", session)
    monkeypatch.setattr(currency, "async_action", agent)
    hass.config.currency = "USD"
    hass.states.async_set(sensor.entity_id, "ok", TABLE)
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id, "llm_agent": AGENT})
    )
    assert await handler(trigger, Context()) == expected
    agent.assert_not_called()
    session.assert_not_called()


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (
            request("rate", "Курс евро завтра"),
            "Курса на завтра нет. Один евро — 0,00001235 доллара по данным сенсора "
            "(одиннадцатое января 2026 года).",
        ),
        (
            english_request("rate", "Exchange rate for euros tomorrow"),
            "Tomorrow's rate is unavailable. 1 euro — 0.00001235 US dollars according to the sensor (January 11, 2026).",
        ),
        (
            english_request("all", "Exchange rates tomorrow"),
            "Tomorrow's rate is unavailable. Rates according to the sensor (January 11, 2026): "
            "euro — 0.00001235 US dollars, ABC — 0.000006173 US dollars.",
        ),
    ],
)
async def test_table_voice_keeps_tiny_rates_and_labels_stale_snapshot(
    hass, sensor, trigger, expected
):
    hass.config.currency = "USD"
    hass.states.async_set(
        sensor.entity_id,
        "ok",
        {"base": "EUR", "rates": {"USD": "0.0000123456", "ABC": 2}, "date": "2026-01-11"},
    )
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    assert await handler(trigger, Context()) == expected
    hass.states.async_set(
        sensor.entity_id, "ok", {**TABLE, "date": TOMORROW}
    )
    unavailable = UNAVAILABLE_EN if trigger.get("language") == "en" else UNAVAILABLE
    assert await handler(trigger, Context()) == unavailable


@pytest.mark.parametrize("when", ["today", "tomorrow"])
async def test_cbr_later_publication_is_named_by_real_date(hass, sensor, when):
    hass.states.async_set(sensor.entity_id, "ok", {"Date": "2026-01-19", "Valute": VALUTE})
    handler = await load_currency(
        hass, MockConfigEntry(domain=DOMAIN, options={"rates_sensor": sensor.id})
    )
    speech = await handler(
        english_request("rate", f"Exchange rate for Japanese yen {when}"), Context()
    )
    assert "for January 19 — 61 rubles and 25 kopecks" in speech
    assert "for tomorrow — 61 rubles and 25 kopecks" not in speech


async def test_explicit_cbr_requests_do_not_use_table_through_assist(hass, sensor, monkeypatch):
    session = Mock()
    monkeypatch.setattr(currency, "async_get_clientsession", session)
    hass.config.currency = "USD"
    hass.states.async_set(sensor.entity_id, "ok", TABLE)
    entry = MockConfigEntry(
        domain=DOMAIN, options={"currency": True, "rates_sensor": sensor.id}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    for sentence, language, expected in (
        ("Курс ЦБ евро и доллара", "ru", "Курсы ЦБ недоступны в этом источнике."),
        ("100 долларов по курсу ЦБ в рублях", "ru", "Курсы ЦБ недоступны в этом источнике."),
        ("Convert 100 USD at the CBR rate to euros", "en", "Bank of Russia rates are unavailable from this source."),
        ("How many rubles is 100 dollars at the Bank of Russia rate?", "en", "Bank of Russia rates are unavailable from this source."),
        (
            "Exchange rates from the Bank of Russia",
            "en",
            "Bank of Russia rates are unavailable from this source.",
        ),
    ):
        result = await async_converse(hass, sentence, None, Context(), language=language)
        assert result.as_dict()["response"]["speech"]["plain"]["speech"] == expected
    session.assert_not_called()
