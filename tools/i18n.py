"""Сообщения автономных утилит pulsar."""

import json
import os
import re
from functools import cache
from pathlib import Path


CATALOGS = Path(__file__).with_name("translations")


@cache
def _catalog(code: str) -> dict[str, str]:
    return json.loads((CATALOGS / f"{code}.json").read_text(encoding="utf-8"))


@cache
def _messages() -> dict[str, str]:
    code = re.split(r"[-_]", os.environ.get("PULSAR_LANG", "").lower(), maxsplit=1)[0]
    if re.fullmatch(r"[a-z]+", code) and (CATALOGS / f"{code}.json").is_file():
        return _catalog(code)
    return _catalog("ru")


def tr(key: str, **values: object) -> str:
    template = _messages().get(key)
    if template is None:
        template = _catalog("en")[key]
    return template.format(**values)
