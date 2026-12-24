"""Русские фразы, распознавание и озвучка курсов валют."""

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from homeassistant.generated.currencies import ACTIVE_CURRENCIES

from ..models import CurrencyQuery, CurrencyReport, InvalidAmount
from .numbers import plural, words

UNAVAILABLE = "Курсы валют сейчас недоступны"
UNKNOWN = "Не удалось распознать валюту"
_NO_CBR = "Курсы ЦБ недоступны в этом источнике."
_NO_TOMORROW = "Курс на завтра ЦБ ещё не установил."
_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
    "сентября", "октября", "ноября", "декабря",
)
_ORDINALS = (
    "первое", "второе", "третье", "четвёртое", "пятое", "шестое", "седьмое", "восьмое",
    "девятое", "десятое", "одиннадцатое", "двенадцатое", "тринадцатое", "четырнадцатое",
    "пятнадцатое", "шестнадцатое", "семнадцатое", "восемнадцатое", "девятнадцатое",
    "двадцатое", "двадцать первое", "двадцать второе", "двадцать третье", "двадцать четвёртое",
    "двадцать пятое", "двадцать шестое", "двадцать седьмое", "двадцать восьмое",
    "двадцать девятое", "тридцатое", "тридцать первое",
)

# Единственное число, формы для 2–4 и 5+, родительный ед., род,
# дательный ед., предложный ед. и мн., винительный мн.
_CURRENCIES = {
    "USD": ("доллар", "доллара", "долларов", "доллара", "m", "доллару", "долларе", "долларах", "доллары"),
    "EUR": ("евро", "евро", "евро", "евро", "m", "евро", "евро", "евро", "евро"),
    "CNY": ("юань", "юаня", "юаней", "юаня", "m", "юаню", "юане", "юанях", "юани"),
    "GBP": ("фунт", "фунта", "фунтов", "фунта", "m", "фунту", "фунте", "фунтах", "фунты"),
    "JPY": ("иена", "иены", "иен", "иены", "f", "иене", "иене", "иенах", "иены"),
    "CHF": ("франк", "франка", "франков", "франка", "m", "франку", "франке", "франках", "франки"),
    "KZT": ("тенге", "тенге", "тенге", "тенге", "m", "тенге", "тенге", "тенге", "тенге"),
    "TRY": ("лира", "лиры", "лир", "лиры", "f", "лире", "лире", "лирах", "лиры"),
    "UAH": ("гривна", "гривны", "гривен", "гривны", "f", "гривне", "гривне", "гривнах", "гривны"),
    "AED": ("дирхам", "дирхама", "дирхамов", "дирхама", "m", "дирхаму", "дирхаме", "дирхамах", "дирхамы"),
    "GEL": ("лари", "лари", "лари", "лари", "m", "лари", "лари", "лари", "лари"),
    "AMD": ("драм", "драма", "драмов", "драма", "m", "драму", "драме", "драмах", "драмы"),
    "UZS": ("сум", "сума", "сумов", "сума", "m", "суму", "суме", "сумах", "сумы"),
    "KGS": ("сом", "сома", "сомов", "сома", "m", "сому", "соме", "сомах", "сомы"),
    "TJS": ("сомони", "сомони", "сомони", "сомони", "m", "сомони", "сомони", "сомони", "сомони"),
    "INR": ("рупия", "рупии", "рупий", "рупии", "f", "рупии", "рупии", "рупиях", "рупии"),
    "THB": ("бат", "бата", "батов", "бата", "m", "бату", "бате", "батах", "баты"),
    "PLN": ("злотый", "злотых", "злотых", "злотого", "m", "злотому", "злотом", "злотых", "злотые"),
    "KRW": ("вона", "воны", "вон", "воны", "f", "воне", "воне", "вонах", "воны"),
    "AZN": ("манат", "маната", "манатов", "маната", "m", "манату", "манате", "манатах", "манаты"),
    "VND": ("донг", "донга", "донгов", "донга", "m", "донгу", "донге", "донгах", "донги"),
    "RUB": ("рубль", "рубля", "рублей", "рубля", "m", "рублю", "рубле", "рублях", "рубли"),
}


def _qualified(code: str, stem: str) -> tuple[str, ...]:
    forms = _CURRENCIES[code]
    endings = (
        ("ая", "ие", "их", "ой", "", "ой", "ой", "их", "ие")
        if forms[4] == "f" else
        ("ий", "их", "их", "ого", "", "ому", "ом", "их", "ие")
    )
    return tuple(f"{stem}{end} {word}" if end else word for end, word in zip(endings, forms))


_CURRENCIES.update({
    "BYN": _qualified("RUB", "белорусск"),
    "CAD": _qualified("USD", "канадск"),
    "AUD": _qualified("USD", "австралийск"),
    "EGP": _qualified("GBP", "египетск"),
    "CZK": ("чешская крона", "чешские кроны", "чешских крон", "чешской кроны",
            "f", "чешской кроне", "чешской кроне", "чешских кронах", "чешские кроны"),
})
_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₽": "RUB"}
_ALIASES = [
    ("USD", tuple(word.replace("доллар", "бакс") for word in _CURRENCIES["USD"])),
    ("JPY", tuple(word.replace("иен", "йен") for word in _CURRENCIES["JPY"])),
    ("RUB", _qualified("RUB", "российск")),
    ("TRY", _qualified("TRY", "турецк")),
    *(
        (code, tuple(f"{word} {suffix}" if i != 4 else word for i, word in enumerate(_CURRENCIES[code])))
        for code, suffix in (("USD", "сша"), ("GBP", "стерлингов"))
    ),
]
_FORMS = [*_CURRENCIES.items(), *_ALIASES]
_NAMES = {
    word: code for code, forms in _FORMS for word in (*forms[:4], *forms[5:])
}
_ISO = {code.lower() for code in ACTIVE_CURRENCIES}
_NAMES.update({code: code.upper() for code in _ISO})
# Неоднозначную валюту передаём агенту только после разбора всей фразы.
_PESO = "песо"
_PESO_NAMES = {
    f"{stem}{ending} песо"
    for stem in ("мексиканск", "аргентинск", "чилийск", "колумбийск", "кубинск",
                 "доминиканск", "филиппинск", "уругвайск")
    for ending in ("ий", "их", "ого", "ом", "ие", "им", "ими", "ому")
} | {_PESO}
_NAMES.update(dict.fromkeys(_PESO_NAMES, _PESO))
_NAMES.update({
    "иену": "JPY", "йену": "JPY", "лиру": "TRY", "турецкую лиру": "TRY",
    "гривну": "UAH", "рупию": "INR", "вону": "KRW", "чешскую крону": "CZK",
})
_CURRENCY = re.compile(r"\b(?:" + "|".join(sorted(_NAMES, key=len, reverse=True)) + r")\b")
_AMOUNT_QUALIFIER = {
    "американск": "USD", "японск": "JPY", "китайск": "CNY", "британск": "GBP",
    "английск": "GBP", "швейцарск": "CHF", "казахск": "KZT", "казахстанск": "KZT",
    "турецк": "TRY", "украинск": "UAH", "эмиратск": "AED", "грузинск": "GEL",
    "армянск": "AMD", "узбекск": "UZS", "киргизск": "KGS", "таджикск": "TJS",
    "индийск": "INR", "тайск": "THB", "польск": "PLN", "корейск": "KRW",
    "южнокорейск": "KRW", "азербайджанск": "AZN", "вьетнамск": "VND", "российск": "RUB",
}
_QUALIFIER = re.compile(r"\b(" + "|".join(_AMOUNT_QUALIFIER) + r")[а-я]*$")


def _options(names: set[str]) -> str:
    return "(" + "|".join(sorted(names, key=lambda name: (-len(name), name))) + ")"


def _boundary(names: set[str], *, after_slot: bool) -> str:
    # Hassil перебирает все границы слота. Из «канадского доллара» оставляем
    # только «доллара» после слота, иначе HA пропустит соседнюю автоматизацию.
    return _options({
        name for name in names
        if " " not in name or name.split()[int(after_slot)] not in names
    })


_INTRO = "[а] [пожалуйста] [(скажи|скажите|подскажи|подскажите|посчитай|посчитайте|пересчитай|пересчитайте)]"
_DATE = "(сейчас|сегодня|на сегодня|завтра|на завтра|на данный момент|теперь)"
_BANK = "(цб|центробанка)"
_SUFFIX = f"[по [(текущему|сегодняшнему|нынешнему)] курсу [{_BANK}]] [{_DATE}]"
_QUESTION = "[это] сколько [это] [(будет|получится|выйдет|составит)]"
_MINOR = {"цент", "цента", "центов", "центе", "центах", "копейка", "копейки", "копейку", "копеек", "копейке", "копейках"}
_UNITS = set(_NAMES)
_TARGET_NAMES = {word for _, forms in _FORMS for word in forms[7:]} | _ISO | _PESO_NAMES
_TARGET = _options(_TARGET_NAMES)
_COUNTED = _options({forms[2] for _, forms in _FORMS} | _ISO | _PESO_NAMES)
_END = _boundary(_UNITS | _MINOR, after_slot=True)
_START = _boundary(_UNITS, after_slot=False)
_SIGN = _options(set(_CURRENCY_SYMBOLS))


def _conversions(*, with_preposition: bool) -> list[str]:
    if with_preposition:
        end = f"в {_TARGET} [([это] сколько [будет]|будет)] {_SUFFIX}"
        link = f"[(это|{_QUESTION})] "
    else:
        end = f"{_QUESTION} {_COUNTED} {_SUFFIX}"
        link = ""
    # После кода может идти ещё одно число. Весь хвост до предлога
    # разбирается один раз, включая дату и связку «это сколько».
    words = _boundary((_UNITS - _ISO) | _MINOR, after_slot=True)
    return [
        f"{{q}} {words} [наличными] {_SUFFIX} {link}{end}",
        f"{{q}} {_options(_ISO)} [{{tail}}] {end}",
        f"{_START} [{{q}}] {end}",
        f"{_INTRO} [(переведи|конвертируй)] [примерно] {_SIGN}{{q}} {end}",
        f"{{q}}{_SIGN} {_SUFFIX} {link}{end}",
    ]


def _reverse_conversions() -> list[str]:
    # Перед свободным слотом оставляем одну границу, перед кодом — полное имя.
    # Конечный слот включает дату, иначе у Hassil две границы одной суммы.
    short_target = _boundary(_TARGET_NAMES, after_slot=False)
    return [
        f"{_INTRO} сколько {question} {source}"
        for source, target in (
            (f"{{q}} {_END} {_SUFFIX}", short_target),
            (f"{_options(_ISO)} {{tail}}", _TARGET),
            (f"{_SIGN}{{tail}}", _TARGET),
            (f"{{q}}{_SIGN} {_SUFFIX}", short_target),
        )
        for question in (
            f"[(будет|получится)] в {target}",
            f"[(будет|получится|я получу|мне дадут)] {_COUNTED} (за|в)",
        )
    ]


_RATE_START = f"{_INTRO} [(какой|какие)] [{_DATE}] [будет] [официальный] (курс|курсы) [{_BANK}] [у]"
_RATE_END = f"[по {_BANK}] [будет] [{_DATE}]"
_RATE_NAMES = {word for _, forms in _FORMS for word in (forms[0], forms[3])} | _ISO | _PESO_NAMES
_RATE_NAME = _options(_RATE_NAMES)
_DATIVE = {forms[5] for _, forms in _FORMS} | _ISO | {"юани"} | _PESO_NAMES
_FIRST = _boundary(_RATE_NAMES, after_slot=False)
_LAST = _boundary(_UNITS, after_slot=True)


PHRASES: dict[str, list[str]] = {
    "convert": [
        *_conversions(with_preposition=True),
        *_reverse_conversions(),
    ],
    "convert_rub": _conversions(with_preposition=False),
    "rate": [
        f"{_RATE_START} {_RATE_NAME} {_RATE_END}",
        f"{_INTRO} (почем|почём|по сколько|сколько [сейчас] стоит|сколько будет стоить) "
        f"[{_DATE}] [(один|одна)] {_RATE_NAME} {_RATE_END}",
        f"{_INTRO} сколько {_DATE} {_RATE_NAME} {_RATE_END}",
        f"{_INTRO} {_RATE_NAME} [{_DATE}] (почем|почём|по сколько|сколько стоит) {_RATE_END}",
        f"{_INTRO} сколько {_COUNTED} стоит {_RATE_NAME} {_RATE_END}",
        f"а [{_DATE}] {_RATE_NAME} {_RATE_END}",
    ],
    "all": [
        f"({_RATE_START}|{_INTRO} сколько стоят) {_FIRST} [{{q}}] {_LAST} {_RATE_END}",
    ],
}


_NUMBER_WORDS = {
    'ноль': 0, 'нуль': 0, 'один': 1, 'одна': 1, 'одну': 1,
    'два': 2, 'две': 2, 'три': 3, 'четыре': 4, 'пять': 5,
    'шесть': 6, 'семь': 7, 'восемь': 8, 'девять': 9, 'десять': 10,
    'одиннадцать': 11, 'двенадцать': 12, 'тринадцать': 13, 'четырнадцать': 14, 'пятнадцать': 15,
    'шестнадцать': 16, 'семнадцать': 17, 'восемнадцать': 18, 'девятнадцать': 19, 'двадцать': 20,
    'тридцать': 30, 'сорок': 40, 'пятьдесят': 50, 'шестьдесят': 60, 'семьдесят': 70,
    'восемьдесят': 80, 'девяносто': 90, 'сто': 100, 'сотню': 100, 'двести': 200,
    'триста': 300, 'четыреста': 400, 'пятьсот': 500, 'шестьсот': 600, 'семьсот': 700,
    'восемьсот': 800, 'девятьсот': 900, 'полтора': 1.5, 'полторы': 1.5,
    "нуле": 0, "нуля": 0, "одном": 1, "одной": 1, "одного": 1,
    "двух": 2, "трех": 3, "четырех": 4, "пяти": 5, "шести": 6, "семи": 7,
    "восьми": 8, "девяти": 9, "десяти": 10, "одиннадцати": 11, "двенадцати": 12,
    "тринадцати": 13, "четырнадцати": 14, "пятнадцати": 15, "шестнадцати": 16,
    "семнадцати": 17, "восемнадцати": 18, "девятнадцати": 19, "двадцати": 20,
    "тридцати": 30, "сорока": 40, "пятидесяти": 50, "шестидесяти": 60,
    "семидесяти": 70, "восьмидесяти": 80, "девяноста": 90, "ста": 100,
    "сотня": 100, "сотне": 100, "сотни": 100, "двухстах": 200, "трехстах": 300,
    "четырехстах": 400, "пятистах": 500, "шестистах": 600, "семистах": 700,
    "восьмистах": 800, "девятистах": 900, "двухсот": 200, "трехсот": 300,
    "четырехсот": 400, "пятисот": 500, "шестисот": 600, "семисот": 700,
    "восьмисот": 800, "девятисот": 900, "полутора": 1.5,
}

_CODE = re.compile(r"\b([A-Z]{3})(?:\s+(?i:сегодня|на завтра|завтра|сейчас))?[.?!]*\s*$")
_EXPLICIT_CBR = re.compile(r"\b(?:цб|центробанк[ауеом]*)\b", re.IGNORECASE)
_INTRO_PREFIX = re.compile(
    r"^(?:а )?(?:пожалуйста )?(?:(?:подскажи|скажи|посчитай|пересчитай)(?:те)? )?", re.I
)
_AMOUNT_PREFIX = re.compile(
    r"(?:(?:переведи(?:те)?|конвертируй(?:те)?|сколько"
    r"(?:\s+(?:сейчас|сегодня|завтра))?(?:\s+(?:будет(?:\s+стоить)?|стоит|получится))?)\s+)?"
    r"(?:(примерно|около|приблизительно|порядка)\s+)?",
    re.IGNORECASE,
)
_SOURCE_SUFFIX = re.compile(
    r"(?<!\s)(?:\s+(?:наличными|сейчас|теперь|на данный момент|(?:на\s+)?(?:сегодня|завтра)|"
    r"по\s+(?:(?:текущему|сегодняшнему|нынешнему)\s+)?"
    rf"курсу(?:\s+{_EXPLICIT_CBR.pattern})?)){{1,3}}$",
    re.IGNORECASE,
)
_MINOR_AMOUNT = re.compile(r"(?:и )?(.+) " + _options(_MINOR))
_MINOR_CURRENCIES = {"USD", "EUR", "CAD", "AUD"}
_AMOUNT_TOKENS = re.compile(
    r"\d+(?: \d{3}(?!\d))*(?:[.,]\d+)?|[.,]\d+|с половиной\b|[а-я]+\.?|\S"
)
_SCALES = {
    stem + ending: value
    for stem, value, endings in (
        ("тысяч", 10**3, ("а", "и", "", "у", "е", "ах")),
        ("тыщ", 10**3, ("а", "и", "", "у", "е", "ах")),
        ("миллион", 10**6, ("", "а", "ов", "е", "ах")),
        ("миллиард", 10**9, ("", "а", "ов", "е", "ах")),
    )
    for ending in endings
}
_SHORT_SCALES = {"млрд": 10**9, "млн": 10**6, "тыс": 10**3, "к": 10**3}


def _find_currency(text: str, *, conversion: bool = False) -> tuple[str, int, int] | None:
    if match := _CURRENCY.search(text.lower()):
        return _NAMES[match[0]], *match.span()
    if conversion and (match := re.match(r"([A-Z]{3})\s", text)):
        return match[1], *match.span(1)
    if match := _CODE.search(text):
        return match[1], *match.span(1)
    return None


def _normalize(sentence: str) -> str:
    text = " ".join(sentence.replace("ё", "е").replace("Ё", "Е").split()).rstrip("?!. ")
    text = re.sub(r"(?<=[а-яА-Яa-zA-Z]), *|(?<=\d), *(?=[а-яА-Яa-zA-Z])", " ", text)
    return re.sub(r" [—–-] (?=(?:это|сколько|в)\b)", " ", text, flags=re.I)


def _amount(text: str) -> Decimal | None:
    total = current = None
    limit = 0
    previous_scale = float("inf")
    token = ""
    for match in _AMOUNT_TOKENS.finditer(text):
        previous, token = token, match[0]
        if (value := _NUMBER_WORDS.get(token)) is not None:
            if current is not None and not (0 < value < limit and isinstance(value, int)):
                return None
            current = (current or 0) + Decimal(str(value))
            limit = 100 if value >= 100 else 10 if value >= 20 else 0
        elif token[0].isdecimal() or (token[0] in ".," and len(token) > 1):
            if current is not None:
                return None
            current = Decimal("".join(token.split()).replace(",", "."))
            limit = 0
        elif token == "с половиной":
            if current is None or current != current.to_integral_value() or previous == "и":
                return None
            current += Decimal("0.5")
            limit = 0
        elif token == "и":
            if not previous or previous in ("и", "с половиной"):
                return None
        else:
            word = token.removesuffix(".")
            if word == "полмиллиона":
                if current is not None:
                    return None
                current, scale = Decimal("0.5"), 10**6
            else:
                scale = _SHORT_SCALES.get(word) or _SCALES.get(word)
            if (scale is None or scale >= previous_scale or previous == "и"
                    or (word == "к" and current is None)):
                return None
            total = (total or 0) + (1 if current is None else current) * scale
            current = None
            previous_scale = scale
    if (total is None and current is None) or token == "и":
        return None
    return (total or Decimal(0)) + (current or Decimal(0))


def _conversion_amount(base: str, before: str, after: str, required: bool) -> Decimal | None:
    if not before and not after:
        return None if required else Decimal(1)
    if not after:
        return _amount(before)
    if not before:
        return _amount(after)
    if not (minor := _MINOR_AMOUNT.fullmatch(after)):
        return None
    if minor[2].startswith("цент"):
        if base not in _MINOR_CURRENCIES:
            return None
    elif base not in ("RUB", "BYN"):
        return None
    major, units = _amount(before), _amount(minor[1])
    if (
        major is None or major != major.to_integral_value()
        or units is None or units != units.to_integral_value() or not 0 <= units < 100
    ):
        return None
    return major + units / 100


_REVERSE = re.compile(
    rf"^сколько (?:(?:будет|получится) )?(?:в {_TARGET} |"
    rf"(?:(?:я получу|мне дадут) )?{_COUNTED} (?:за|в) )", re.I
)
_LINK = re.compile(
    r" (?:(?:это )?сколько (?:это )?(?:(?:будет|получится|выйдет|составит) )?(?:в )?|(?:это )?в )",
    re.I,
)


def _split_conversion(sentence: str) -> tuple[str, str] | None:
    text = _SOURCE_SUFFIX.sub("", sentence)
    if reverse := _REVERSE.match(text):
        target = reverse[1] or reverse[2]
        source = text[reverse.end():]
    else:
        text = re.sub(r" (?:это )?(?:сколько(?: будет)?|будет)$", "", text, flags=re.I)
        if not (link := _LINK.search(text)):
            return None
        source, target = text[:link.start()], text[link.end():]
    if not (quote := _NAMES.get(target.lower())):
        raise InvalidAmount
    return _SOURCE_SUFFIX.sub("", source), quote


def _rate(sentence: str, when: str, cbr_only: bool) -> CurrencyQuery | None:
    text = _SOURCE_SUFFIX.sub("", sentence.lower())
    if not (first := _CURRENCY.search(text)):
        raise InvalidAmount
    base = _NAMES[first[0]]
    tail = re.sub(r"(?: по (?:цб|центробанка))?(?: будет)?$", "", text[first.end():]).strip()
    if not tail or re.fullmatch(rf"(?:{_DATE} )?(?:почем|по сколько|сколько стоит)", tail):
        return None if base == _PESO else CurrencyQuery("rate", base, None, 1, when, cbr_only)

    link, _, target = tail.partition(" ")
    if link in ("к", "в", "стоит"):
        if target not in _NAMES or (link == "к" and target not in _DATIVE):
            raise InvalidAmount
        quote = _NAMES[target]
        if _PESO in (base, quote):
            return None
        if link == "стоит":
            base, quote = quote, base
        return CurrencyQuery("rate", base, quote, 1, when, cbr_only)

    codes = {base: None}
    while tail:
        tail = tail.removeprefix("и ")
        if not (match := _CURRENCY.match(tail)):
            raise InvalidAmount
        codes[_NAMES[match[0]]] = None
        tail = tail[match.end():].lstrip()
    if _PESO in codes:
        return None
    if len(codes) == 1:
        return CurrencyQuery("rate", base, None, 1, when, cbr_only)
    return CurrencyQuery("all", None, None, 1, when, cbr_only, tuple(codes))


_NON_REFERENCE = re.compile(
    r"\b(?:через месяц|на бирже|в обменнике|с комиссией|покупк[аиу]|продаж[аиу])\b", re.I
)


def parse(trigger: dict) -> CurrencyQuery | None:
    kind = trigger["id"]
    sentence = _INTRO_PREFIX.sub("", _normalize(trigger["sentence"]))
    if _NON_REFERENCE.search(sentence) or re.search(r"[İıſK]", sentence):
        raise InvalidAmount
    when = "tomorrow" if re.search(r"\bзавтра\b", sentence, re.I) else "today"
    cbr_only = bool(_EXPLICIT_CBR.search(sentence))
    if kind in ("rate", "all"):
        return _rate(sentence, when, cbr_only)

    if not (parts := _split_conversion(sentence)):
        raise InvalidAmount
    text, quote = parts
    prefix = _AMOUNT_PREFIX.match(text)
    text = text[prefix.end():]
    symbol = _CURRENCY_SYMBOLS.get(text[:1])
    if symbol:
        text = text[1:].lstrip()
    elif symbol := _CURRENCY_SYMBOLS.get(text[-1:]):
        text = text[:-1].rstrip()
    if found := _find_currency(text, conversion=True):
        base, start, end = found
        if symbol and symbol != base:
            raise InvalidAmount
    elif symbol:
        base, start, end = symbol, 0, 0
    else:
        raise InvalidAmount
    before, after = text[:start].lower().strip(), text[end:].lower().strip()
    if qualifier := _QUALIFIER.search(before):
        if _AMOUNT_QUALIFIER[qualifier[1]] != base:
            raise InvalidAmount
        before = before[:qualifier.start()].rstrip()
    # В отличие от «доллар в рублях», в обратном вопросе нужна явная сумма.
    required = bool(prefix[1]) or (not before and not after and bool(_REVERSE.match(sentence)))
    if (amount := _conversion_amount(base, before, after, required)) is None:
        raise InvalidAmount
    if _PESO in (base, quote):
        return None
    return CurrencyQuery("convert", base, quote, float(amount), when, cbr_only)


def _name(code: str) -> str:
    return forms[0] if (forms := _CURRENCIES.get(code)) else code


def _title(text: str) -> str:
    return text[0].upper() + text[1:]


def _whole(n: int, code: str) -> str:
    if forms := _CURRENCIES.get(code):
        return f"{words(n, forms[4])} {plural(n, *forms[:3])}"
    return f"{words(n)} {code}"


def _qty(x: float, code: str) -> str:
    n = round(x)
    i = int(x)
    p = 2 if x < 1 and round((x - i) * 100) % 10 else 1
    f = round((x - i) * 10**p)
    if x >= 10 or f in (0, 10**p):
        if x and not n:
            return _precise(x, code)
        about = "примерно " if abs(x - n) >= 0.05 else ""
        return about + _whole(n, code)
    forms = _CURRENCIES.get(code)
    name = forms[3] if forms else code
    whole = plural(i, "целая", "целых", "целых")
    tenth = ("десятая", "десятых", "десятых") if p == 1 else ("сотая", "сотых", "сотых")
    return f"{words(i, 'f')} {whole} {words(f, 'f')} {plural(f, *tenth)} {name}"


def _precise(x: float, code: str) -> str:
    number = Decimal(f"{x:.4g}")
    if number == number.to_integral_value():
        return _whole(int(number), code)
    forms = _CURRENCIES.get(code)
    name = forms[3] if forms else code
    return f"{number:f} {name}".replace(".", ",")


def _rub(x: float, *, kopecks: bool = True) -> str:
    if x >= 100 and not kopecks:
        return _whole(int(Decimal(str(x)).to_integral_value(rounding=ROUND_HALF_UP)), "RUB")
    rubles, cents = divmod(int((Decimal(str(x)) * 100).to_integral_value(rounding=ROUND_HALF_UP)), 100)
    parts = []
    if rubles:
        parts.append(_whole(rubles, "RUB"))
    if cents:
        parts.append(f"{words(cents, 'f')} {plural(cents, 'копейка', 'копейки', 'копеек')}")
    return " ".join(parts) or ("ноль рублей" if x == 0 else "меньше копейки")


def _day(day: date) -> str:
    return f"{_ORDINALS[day.day - 1]} {_MONTHS[day.month - 1]}"


def _attribution(values: dict) -> str:
    if values["source"] == "cbr":
        return "по курсу ЦБ"
    attribution = "по данным сенсора"
    if values["published_for"]:
        day = date.fromisoformat(values["published_for"])
        attribution += f" ({_day(day)} {day.year} года)"
    return attribution


def _diff(change: float, comparison: str) -> str:
    if abs(change) < 0.005:
        return f", как и {comparison}"
    direction = "больше" if change > 0 else "меньше"
    amount = _rub(abs(change)).replace("одна копейка", "одну копейку")
    return f", на {amount} {direction}, чем {comparison}"


def _cbr_base(v: dict) -> str:
    code, nominal = v["base"], v["nominal"]
    return _name(code) if nominal == 1 else _whole(nominal, code)


def _cbr_rate(v: dict) -> str:
    title = _title(_cbr_base(v))
    current = _rub(v["rub_per_nominal"])
    if v["when"] == "tomorrow":
        diff = _diff(v["change"], "сегодня") if "change" in v else ""
        return f"{title} по курсу ЦБ на завтра — {current}{diff}."
    if v.get("tomorrow_available") is False:
        text = f"{_NO_TOMORROW} {title} сейчас — {current}"
    else:
        text = f"{title} по курсу ЦБ — {current}"
    if "next_date" in v:
        label = "завтра" if v["next_is_tomorrow"] else _day(v["next_date"])
        text += f", а на {label} — {_rub(v['next_price'])}"
    elif "change" in v and "tomorrow_available" not in v:
        text += _diff(v["change"], "накануне")
    return text + "."


def render(report: CurrencyReport) -> str:
    kind, v = report.kind, report.values
    if kind == "unavailable":
        return UNAVAILABLE
    if kind == "no_cbr":
        return _NO_CBR
    if kind == "same":
        return "Это одна и та же валюта."
    if kind == "all":
        rows = v["rows"]
        missing = ""
        if v.get("missing"):
            missing = "Нет данных: " + ", ".join(map(_name, v["missing"])) + "."
            if not rows:
                return missing
            missing = " " + missing
        first = rows[0]
        if first["source"] == "cbr" and first["quote"] == "RUB":
            head = (
                "По курсу ЦБ на завтра " if first["when"] == "tomorrow"
                else f"{_NO_TOMORROW} Сейчас " if first.get("tomorrow_available") is False
                else "По курсу ЦБ "
            )
            rates = ", ".join(f"{_cbr_base(row)} — {_rub(row['rub_per_nominal'])}" for row in rows)
            return f"{head}{rates}.{missing}"
        rates = ", ".join(f"{_name(row['base'])} — {_precise(row['unit_rate'], row['quote'])}" for row in rows)
        head = _title(_attribution(first))
        if "missing" in v and first["when"] == "tomorrow":
            head += " на завтра"
        return f"{_prefix(first)}{head}: {rates}.{missing}"
    if kind == "rate":
        if "nominal" in v and v["quote"] == "RUB":
            return _cbr_rate(v)
        time = " на завтра" if v["when"] == "tomorrow" else ""
        amount = _title(_whole(1, v["base"]))
        return f"{_prefix(v)}{amount} — {_precise(v['unit_rate'], v['quote'])} {_attribution(v)}{time}."
    source, base, quote = v["source"], v["base"], v["quote"]
    amount = v["amount"]
    if amount == int(amount):
        text = _whole(int(amount), base)
    else:
        forms = _CURRENCIES.get(base)
        name = forms[3] if forms else base
        text = f"{Decimal(str(amount)):f} {name}".replace(".", ",")
    amount = _title(text)
    if source == "cbr" and quote == "RUB":
        converted = _rub(v["converted"], kopecks=False)
    elif source == "cbr" and base in _CURRENCIES and quote in _CURRENCIES:
        converted = _qty(v["converted"], quote)
    else:
        converted = _precise(v["converted"], quote)
    return f"{_prefix(v)}{amount} — это {converted} {_attribution(v)}."


def _prefix(values: dict) -> str:
    if values.get("tomorrow_available") is not False:
        return ""
    return "Курса на завтра нет. " if values["source"] == "sensor" else _NO_TOMORROW + " "
