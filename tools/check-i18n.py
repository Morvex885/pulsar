"""Проверка каталогов программ из tools/ и автономных скриптов станции."""

import json
import re
from pathlib import Path
from string import Formatter

TOOLS = Path(__file__).resolve().parent
STATION = TOOLS.parent / "satellite/deploy/station"
ENTRY = re.compile(r"([a-z][a-z0-9_]*):([a-z]+)\)\s+fmt='((?:[^']|'\\'')*)'\s*;;")


def check(path, catalogs):
    if not {"en", "ru"} <= catalogs.keys() or not catalogs["en"]:
        raise ValueError(f"{path}: нужны непустые каталоги en и ru")
    reference = catalogs["en"]
    for lang, catalog in catalogs.items():
        if not re.fullmatch("[a-z]+", lang):
            raise ValueError(f"{path}: неверный код языка {lang}")
        if missing := reference.keys() ^ catalog.keys():
            raise ValueError(f"{path}: {lang}: различаются ключи: {sorted(missing)}")
        for key, fields in catalog.items():
            if fields != reference[key]:
                raise ValueError(f"{path}: {lang}:{key}: {fields} != {reference[key]}")


def shell_catalogs(path):
    text = path.read_text(encoding="utf-8")
    if text.count("# i18n-begin") != 1 or text.count("# i18n-end") != 1:
        raise ValueError(f"{path}: нужен один блок переводов")
    block = text.split("# i18n-begin")[1].split("# i18n-end")[0]
    catalogs = {}
    for line in block.splitlines():
        if not line.strip():
            continue
        match = ENTRY.fullmatch(line.strip())
        if not match:
            raise ValueError(f"{path}: неверная запись: {line}")
        key, lang, fmt = match.groups()
        entries = catalogs.setdefault(lang, {})
        if key in entries or not fmt.strip() or "%" in re.sub("%[sd%]", "", fmt):
            raise ValueError(f"{path}: {lang}:{key}: дубликат, пустой текст или неверный формат")
        entries[key] = re.findall("%[sd%]", fmt)
    return catalogs


def fields(pairs):
    entries = {}
    for key, text in pairs:
        if key in entries or not isinstance(text, str) or not text.strip():
            raise ValueError(f"{key}: дубликат или пустой перевод")
        params = []
        for _, name, spec, conversion in Formatter().parse(text):
            if name is not None:
                if not name.isidentifier():
                    raise ValueError(f"{key}: нужно именованное поле: {name}")
                params.append((name, spec, conversion or ""))
        entries[key] = sorted(params)
    return entries


def main():
    for path in (STATION / "boot.sh", STATION / "supervise.sh", STATION / "ctl.sh",
                 TOOLS / "station.sh", TOOLS / "check-authorship.sh", TOOLS / "ha-release-notes.sh"):
        check(path, shell_catalogs(path))
    directory = TOOLS / "translations"
    check(directory, {
        path.stem: json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=fields)
        for path in directory.glob("*.json")
    })


if __name__ == "__main__":
    main()
