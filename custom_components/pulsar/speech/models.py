"""Языковые пакеты обмениваются с расчётами запросами и готовыми фактами."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class WeatherQuery:
    offset: int | None
    part: str | None
    span: str | None
    precipitation: str
    tonight: bool
    day_after: bool
    current_precipitation: bool = False


@dataclass(frozen=True, slots=True)
class WeatherReport:
    kind: str
    values: dict


class InvalidAmount(ValueError):
    """Валюты известны, передавать фразу резервному агенту не нужно."""


@dataclass(frozen=True, slots=True)
class CurrencyQuery:
    kind: str
    base: str | None
    quote: str | None
    amount: int | float
    when: str
    cbr_only: bool
    codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CurrencyReport:
    kind: str
    values: dict
