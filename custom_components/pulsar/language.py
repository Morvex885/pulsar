"""Язык речи принадлежит запросу, а не общей записи интеграции."""

from .speech import en, ru

PACKS = {"ru": ru, "en": en}


def language_code(value: str | None, fallback: str = "en") -> str:
    for candidate in (value, fallback):
        code = (candidate or "").lower().replace("_", "-").partition("-")[0]
        if code in PACKS:
            return code
    return "en"
