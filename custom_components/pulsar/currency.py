"""Источники курсов и расчёты для локальных фраз и ИИ-инструмента."""

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, timedelta, timezone
from decimal import Decimal, DecimalException
from math import isfinite
from time import monotonic
from typing import Any

from aiohttp import ClientError, ClientTimeout
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt

from .const import entity_id
from .http import read_json
from .language import PACKS, language_code
from .sentences import async_action, async_can_read
from .speech.models import CurrencyQuery, CurrencyReport, InvalidAmount

PHRASES = {code: pack.currency.PHRASES for code, pack in PACKS.items()}

_RATES_URL = "https://www.cbr-xml-daily.ru/daily_json.js"
_RATES_TIMEOUT = ClientTimeout(total=10)
_CACHE_SECONDS = 3600
_MOSCOW = timezone(timedelta(hours=3))
_CURRENCY_CODE = re.compile(r"[A-Za-z]{3}")
_ONE = Decimal(1)
_FALLBACK_ACTIVE = ContextVar("pulsar_currency_fallback_active", default=False)


def _valid_code(code: object) -> bool:
    return isinstance(code, str) and _CURRENCY_CODE.fullmatch(code) is not None


def _iso_date(value: object) -> date:
    if not isinstance(value, str):
        raise ValueError
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError
    return parsed


@dataclass(frozen=True)
class _Rates:
    valute: Mapping[str, Any]
    date: date

    @property
    def codes(self) -> list[str]:
        return sorted({"RUB", *self.valute})

    @classmethod
    def from_data(cls, data: object) -> "_Rates | None":
        if not isinstance(data, Mapping):
            return None
        valute, published_at = data.get("Valute"), data.get("Date")
        if not isinstance(valute, Mapping) or not isinstance(published_at, str):
            return None
        try:
            published = _iso_date(published_at[:10])
        except ValueError:
            return None
        usable = {}
        for code, row in valute.items():
            if not _valid_code(code) or (code := code.upper()) == "RUB":
                continue
            try:
                price, nominal = _row_price(row, "Value")
                if isfinite(price) and isfinite(nominal) and float(price / nominal) > 0:
                    usable[code] = row
            except (DecimalException, ValueError, OverflowError):
                continue
        return cls(usable, published) if usable else None


@dataclass(frozen=True)
class _Table:
    base: str
    rates: Mapping[str, Decimal]
    date: date | None

    @property
    def codes(self) -> list[str]:
        return sorted({self.base, *self.rates})


def sensor_rates(attributes: Mapping) -> _Rates | _Table | None:
    """Распознать один из двух форматов сенсора, но не их смесь."""
    if "base" not in attributes and "rates" not in attributes:
        return _Rates.from_data(attributes)
    if "Valute" in attributes or "Date" in attributes:
        return None

    base, raw_rates = attributes.get("base"), attributes.get("rates")
    if not _valid_code(base) or not isinstance(raw_rates, Mapping):
        return None
    base = base.upper()
    rates = {}
    try:
        published = _iso_date(attributes["date"]) if "date" in attributes else None
        for code, raw in raw_rates.items():
            if not _valid_code(code) or isinstance(raw, bool):
                return None
            code = code.upper()
            value = Decimal(str(raw))
            if code in rates or not value.is_finite() or value <= 0:
                return None
            if code == base and value != _ONE:
                return None
            rates[code] = value
    except (DecimalException, ValueError):
        return None
    if not any(code != base for code in rates):
        return None
    return _Table(base, rates, published)


class RatesSource:
    """Общий источник курсов для локальных фраз и ИИ-инструмента."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._sensor = entry.options.get("rates_sensor")
        self._builtin = entry.options.get("rates_builtin", False)
        self._quote = entry.options.get("rates_quote")
        self._lock = asyncio.Lock()
        self._cached: _Rates | None = None
        self._expires = 0.0

    def default_quote(self, rates: _Rates | _Table) -> str:
        if self._quote is not None:
            return self._quote.upper()
        if isinstance(rates, _Rates):
            return "RUB"
        return self._hass.config.currency.upper()

    async def async_rates(self, context: Context | None = None) -> _Rates | _Table | None:
        if not self._builtin:
            if not (sensor_id := entity_id(self._hass, self._sensor)) or (
                context is not None and not await async_can_read(self._hass, context, sensor_id)
            ):
                return None
            state = self._hass.states.get(sensor_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                return None
            return sensor_rates(state.attributes)

        if self._cached is not None and monotonic() < self._expires:
            return self._cached
        async with self._lock:
            if self._cached is not None and monotonic() < self._expires:
                return self._cached
            try:
                session = async_get_clientsession(self._hass)
                async with session.get(
                    _RATES_URL, timeout=_RATES_TIMEOUT, allow_redirects=False
                ) as response:
                    if response.status != 200:
                        return None
                    rates = _Rates.from_data(await read_json(response))
            except (ClientError, TimeoutError, ValueError):
                return None
            if rates is not None:
                self._cached = rates
                self._expires = monotonic() + _CACHE_SECONDS
            return rates


def _row_price(row: object, field: str) -> tuple[Decimal, Decimal]:
    if not isinstance(row, Mapping):
        raise ValueError
    price = Decimal(str(row.get(field)))
    nominal = Decimal(str(row.get("Nominal")))
    if (
        not price.is_finite()
        or price <= 0
        or not nominal.is_finite()
        or nominal <= 0
        or nominal != nominal.to_integral_value()
    ):
        raise ValueError
    return price, nominal


def _rub_price(rates: _Rates, code: str, field: str) -> tuple[Decimal, Decimal]:
    return (_ONE, _ONE) if code == "RUB" else _row_price(rates.valute[code], field)


def _valid_amount_and_day(amount: int | float, when: str) -> bool:
    return (
        type(amount) in (int, float)
        and (not isinstance(amount, float) or isfinite(amount))
        and amount >= 0
        and when in ("today", "tomorrow")
    )


def exchange(
    rates: _Rates | _Table, base: str, quote: str, amount: int | float, when: str
) -> dict:
    if not (
        _valid_code(base) and _valid_code(quote) and _valid_amount_and_day(amount, when)
    ):
        return {"error": "invalid_arguments"}
    base, quote = base.upper(), quote.upper()
    tomorrow_available = False
    try:
        if isinstance(rates, _Rates):
            today = dt.now(_MOSCOW).date()
            published = rates.date
            if any(code != "RUB" and code not in rates.valute for code in (base, quote)):
                return {"error": "unknown_currency"}
            tomorrow_available = when == "tomorrow" and published == today + timedelta(days=1)
            field = "Previous" if published > today and not tomorrow_available else "Value"
            base_value, base_nominal = _rub_price(rates, base, field)
            if base == quote:
                quote_value, quote_nominal = base_value, base_nominal
                unit_rate = _ONE
            else:
                quote_value, quote_nominal = _rub_price(rates, quote, field)
                unit_rate = (base_value / base_nominal) / (quote_value / quote_nominal)
            source = "cbr"
        else:
            today = dt.now().date()
            published = rates.date
            if published is not None and published > today:
                return {"error": "unavailable"}
            base_value = _ONE if base == rates.base else rates.rates.get(base)
            quote_value = _ONE if quote == rates.base else rates.rates.get(quote)
            if base_value is None or quote_value is None:
                return {"error": "unknown_currency"}
            unit_rate = _ONE if base == quote else quote_value / base_value
            source = "sensor"

        rate = float(unit_rate)
        converted = float(Decimal(str(amount)) * unit_rate)
        if (
            rate <= 0
            or not isfinite(rate)
            or not isfinite(converted)
            or (amount and not converted)
        ):
            return {"error": "unavailable"}
        result = {
            "base": base,
            "quote": quote,
            "amount": amount,
            "unit_rate": rate,
            "converted": converted,
            "as_of": today.isoformat(),
            "published_for": published.isoformat() if published is not None else None,
            "when": "tomorrow" if tomorrow_available else "today",
            "source": source,
        }
        if source == "cbr" and "RUB" in (base, quote):
            price, nominal = (
                (base_value, base_nominal) if quote == "RUB" else (quote_value, quote_nominal)
            )
            rub_per_nominal = float(price)
            if rub_per_nominal <= 0 or not isfinite(rub_per_nominal) or not isfinite(float(nominal)):
                return {"error": "unavailable"}
            result.update(nominal=int(nominal), rub_per_nominal=rub_per_nominal)
    except (DecimalException, ValueError, OverflowError):
        return {"error": "unavailable"}
    if when == "tomorrow":
        result["tomorrow_available"] = tomorrow_available
    return result


async def async_exchange(
    source: RatesSource,
    base: str,
    quote: str | None = None,
    amount: float = 1,
    when: str = "today",
) -> dict:
    if (
        not _valid_code(base)
        or (quote is not None and not _valid_code(quote))
        or not _valid_amount_and_day(amount, when)
    ):
        return {"error": "invalid_arguments"}
    if (rates := await source.async_rates()) is None:
        return {"error": "unavailable"}
    return exchange(
        rates, base, source.default_quote(rates) if quote is None else quote, amount, when
    )


def _cbr_rate_details(rates: _Rates, base: str, values: dict) -> None:
    """Дополнить рассчитанный курс к рублю сравнением с другой публикацией."""
    today = date.fromisoformat(values["as_of"])
    published = date.fromisoformat(values["published_for"])
    compare_field = "Value" if published > today and values["when"] == "today" else "Previous"
    try:
        comparison, _ = _rub_price(rates, base, compare_field)
        if compare_field == "Value":
            next_price = float(comparison)
            if isfinite(next_price) and next_price > 0:
                values.update(
                    next_price=next_price,
                    next_date=published,
                    next_is_tomorrow=published == today + timedelta(days=1),
                )
        else:
            reported, _ = _rub_price(rates, base, "Value")
            change = float(reported - comparison)
            if isfinite(change):
                values["change"] = change
    except (DecimalException, ValueError, OverflowError):
        # Действующий курс уже проверен; недоступно только сравнение.
        pass


def _report(rates: _Rates | _Table, query: CurrencyQuery, quote: str) -> CurrencyReport:
    if query.cbr_only and isinstance(rates, _Table):
        return CurrencyReport("no_cbr", {})
    if query.kind == "all":
        if query.codes:
            rows, missing = [], []
            for code in dict.fromkeys(query.codes):
                row = exchange(rates, code, quote, 1, query.when)
                if "error" in row:
                    missing.append(code)
                else:
                    rows.append(row)
            if not rows and (
                quote in missing or "error" in exchange(rates, quote, quote, 1, query.when)
            ):
                return CurrencyReport("unavailable", {})
            return CurrencyReport("all", {"rows": rows, "missing": missing})
        available = set(rates.codes) - {quote}
        if isinstance(rates, _Rates) and quote == "RUB":
            codes = [code for code in ("USD", "EUR", "CNY") if code in available]
        else:
            preferred = ("USD", "EUR", "GBP", "CNY", "JPY", "CHF")
            codes = [code for code in preferred if code in available]
            if len(codes) < 3:
                codes.extend(sorted(available.difference(preferred))[: 3 - len(codes)])
        rows = [exchange(rates, code, quote, 1, query.when) for code in codes[:3]]
        if not rows or any("error" in row for row in rows):
            return CurrencyReport("unavailable", {})
        return CurrencyReport("all", {"rows": rows})

    values = exchange(rates, query.base, quote, query.amount, query.when)
    if "error" in values:
        return CurrencyReport("unavailable", {})
    if values["base"] == values["quote"]:
        return CurrencyReport("same", {})
    if query.kind == "rate" and isinstance(rates, _Rates) and quote == "RUB":
        _cbr_rate_details(rates, values["base"], values)
    return CurrencyReport(query.kind, values)


async def async_load(
    hass: HomeAssistant, entry: ConfigEntry
) -> Callable[[dict, Context], Awaitable[str]]:
    runtime = entry.runtime_data
    options = entry.options
    source: RatesSource = runtime["rates"]
    agent = options.get("llm_agent")

    def current() -> bool:
        return (
            not entry.disabled_by
            and entry.state is not ConfigEntryState.UNLOAD_IN_PROGRESS
            and entry.options is options
            and getattr(entry, "runtime_data", None) is runtime
        )

    async def async_handle(trigger: dict, context: Context) -> str:
        phrase_language = language_code(trigger.get("phrase_language"), "ru")
        language = language_code(trigger.get("language"), phrase_language)
        speech = PACKS[language].currency
        if _FALLBACK_ACTIVE.get():
            return speech.UNKNOWN
        if (rates := await source.async_rates(context)) is None:
            return speech.UNAVAILABLE
        try:
            query = PACKS[phrase_language].currency.parse(trigger)
        except InvalidAmount:
            return speech.UNKNOWN
        if query is not None:
            quote = query.quote or source.default_quote(rates)
            return speech.render(_report(rates, query, quote))
        if isinstance(rates, _Table) and rates.date is not None and rates.date > dt.now().date():
            return speech.UNAVAILABLE
        if not current() or not (agent_id := entity_id(hass, agent)):
            return speech.UNKNOWN

        # Агент может снова передать эту же фразу локальному Assist.
        token = _FALLBACK_ACTIVE.set(True)
        try:
            result = await async_action(
                hass,
                "conversation",
                "process",
                {"agent_id": agent_id, "language": language, "text": trigger["sentence"]},
                context,
                response=True,
            )
        except (HomeAssistantError, TimeoutError, ValueError):
            return speech.UNKNOWN
        finally:
            _FALLBACK_ACTIVE.reset(token)
        if not current():
            return speech.UNKNOWN
        response = (result or {}).get("response", {})
        if response.get("response_type") == "error":
            return speech.UNKNOWN
        text = response.get("speech", {}).get("plain", {}).get("speech")
        return text if isinstance(text, str) and text.strip() else speech.UNKNOWN

    return async_handle
