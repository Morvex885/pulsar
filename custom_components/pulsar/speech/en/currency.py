"""Английские фразы, распознавание и озвучка курсов валют."""

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from ..models import CurrencyQuery, CurrencyReport

UNAVAILABLE = "Exchange rates are currently unavailable."
UNKNOWN = "I couldn't identify the currency."
_NO_CBR = "Bank of Russia rates are unavailable from this source."
_NO_TOMORROW = "The Bank of Russia hasn't published tomorrow's rate yet."
_SENSOR_TOMORROW = "Tomorrow's rate is unavailable. "
_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
)

# Единственное, множественное, синонимы. Уточнённые валюты идут раньше общих.
_EN_CURRENCIES = {
    "BYN": (
        "Belarusian ruble", "Belarusian rubles", "Belarusian rouble", "Belarusian roubles"
    ),
    "CAD": ("Canadian dollar", "Canadian dollars"),
    "AUD": ("Australian dollar", "Australian dollars"),
    "EGP": ("Egyptian pound", "Egyptian pounds"),
    "USD": (
        "US dollar", "US dollars", "American dollar", "American dollars", "dollar", "dollars"
    ),
    "EUR": ("euro", "euros"),
    "CNY": ("Chinese yuan", "Chinese yuan", "yuan", "renminbi"),
    "GBP": (
        "British pound", "British pounds", "pound sterling", "pounds sterling", "pound", "pounds"
    ),
    "JPY": ("yen", "yen", "Japanese yen"),
    "CHF": ("Swiss franc", "Swiss francs", "franc", "francs"),
    "KZT": ("Kazakhstani tenge", "Kazakhstani tenge", "Kazakh tenge", "tenge"),
    "TRY": ("Turkish lira", "Turkish liras", "Turkish lire", "lira", "liras", "lire"),
    "UAH": ("Ukrainian hryvnia", "Ukrainian hryvnias", "hryvnia", "hryvnias"),
    "AED": ("UAE dirham", "UAE dirhams", "dirham", "dirhams"),
    "GEL": ("Georgian lari", "Georgian lari", "lari"),
    "AMD": ("Armenian dram", "Armenian drams", "dram", "drams"),
    "UZS": (
        "Uzbekistani sum", "Uzbekistani sums", "Uzbek som", "Uzbek soms", "sum", "sums"
    ),
    "KGS": (
        "Kyrgyzstani som", "Kyrgyzstani soms", "Kyrgyz som", "Kyrgyz soms", "som", "soms"
    ),
    "TJS": ("Tajikistani somoni", "Tajikistani somoni", "Tajik somoni", "somoni"),
    "INR": ("Indian rupee", "Indian rupees", "rupee", "rupees"),
    "THB": ("Thai baht", "Thai baht", "baht"),
    "PLN": ("Polish zloty", "Polish zlotys", "zloty", "zlotys", "złoty", "złotys"),
    "CZK": (
        "Czech koruna", "Czech korunas", "Czech crown", "Czech crowns", "koruna", "korunas"
    ),
    "KRW": ("South Korean won", "South Korean won", "Korean won", "won"),
    "AZN": ("Azerbaijani manat", "Azerbaijani manats", "manat", "manats"),
    "VND": ("Vietnamese dong", "Vietnamese dong", "dong", "dongs"),
    "RUB": (
        "ruble", "rubles", "rouble", "roubles",
        "Russian ruble", "Russian rubles", "Russian rouble", "Russian roubles",
    ),
}
_EN_ALIASES = {
    code: tuple(dict.fromkeys((code.lower(), *(name.lower() for name in names))))
    for code, names in _EN_CURRENCIES.items()
}
_EN_PATTERNS = {
    code: r"\b(?:" + "|".join(map(re.escape, aliases)) + r")\b"
    for code, aliases in _EN_ALIASES.items()
}
_EN_DESTINATION = "(" + "|".join(
    alias for aliases in _EN_ALIASES.values() for alias in aliases
) + ")"

PHRASES = {
    "rate": [
        "(what's|what is) the exchange rate for {q}",
        "exchange rate for {q}",
    ],
    "all": [
        "[(what's|what is|what are) the] exchange rates "
        "[from (the Bank of Russia|the Central Bank of Russia|CBR)] [(today|tomorrow)]",
    ],
    # Слот также захватывает необязательное слово convert в начале.
    "convert": ["{q} (to|in) " + _EN_DESTINATION],
    "convert_rub": ["how many (rubles|roubles) is {q}"],
}

_EN_NUMBERS = {
    word: value
    for value, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve "
        "thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
    )
} | {
    word: index * 10
    for index, word in enumerate(
        "twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2
    )
}
_EN_SCALES = {"thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}
_EN_NUMBER_TOKENS = re.compile(
    r"[a-z]+|\d+(?:,\d{3})*(?:\.\d+)?|\.\d+|((?<=[a-z])-(?=[a-z]))|\S"
)
_AMOUNT_PREFIX = re.compile(
    r"^\s*(?:please\s+)?(?:convert\s+|how much is\s+|what(?: is|'s)\s+)?"
    r"(?:(about|around|approximately|roughly)\s+)?[$€£₽]?\s*",
    re.IGNORECASE,
)
_NEGATIVE = re.compile(r"^(?:[-−]|\b(?:minus|negative)\b)")


def _english_amount(text: str, *, approximate: bool) -> float | None:
    text = text.strip()
    if not text:
        return None if approximate else 1.0
    if text == "a":
        return 1.0
    if _NEGATIVE.match(text):
        return None

    total = current = fraction = None
    token = ""
    for match in _EN_NUMBER_TOKENS.finditer(text):
        if match[1]:
            continue  # Дефис в составном числительном.
        token = match[0]
        value = _EN_NUMBERS.get(token)
        numeric = token[0].isdecimal() or (token[0] == "." and len(token) > 1)
        if fraction is not None:
            if value is not None and value < 10:
                fraction.append(str(value))
                continue
            if token.isdecimal():
                fraction.append(token)
                continue
            if not fraction or value is not None or numeric or token in (
                "point", "hundred", "and"
            ):
                return None
            current = (current or 0) + Decimal("0." + "".join(fraction))
            fraction = None

        if value is not None:
            current = (current or 0) + value
        elif numeric:
            current = (current or 0) + Decimal(token.replace(",", ""))
        elif token == "point":
            if current is not None and current != int(current):
                return None
            fraction = []
        elif token == "hundred":
            current = (1 if current is None else current) * 100
        elif token in _EN_SCALES:
            total = (total or 0) + (1 if current is None else current) * _EN_SCALES[token]
            current = None
        elif token != "and" and not (token == "a" and current is None):
            return None

    if fraction is not None:
        if not fraction:
            return None
        current = (current or 0) + Decimal("0." + "".join(fraction))
    if (total is None and current is None) or token in ("and", "a"):
        return None
    return float((total or 0) + (current or 0))


_PAIR = re.compile(r"^(.+)\s+(?:to|in|against)\s+(.+)$", re.IGNORECASE | re.DOTALL)
_EXPLICIT_CBR = re.compile(r"\b(?:bank of russia|central bank of russia|cbr)\b", re.IGNORECASE)
_CODE = re.compile(r"\b([A-Z]{3})(?:\s+(?i:today|tomorrow|now))?[.?!]*\s*$")


def _find_currency(text: str) -> tuple[str, int] | None:
    lowered = text.lower()
    for code, pattern in _EN_PATTERNS.items():
        if match := re.search(pattern, lowered):
            return code, match.start()
    if match := _CODE.search(_EXPLICIT_CBR.sub(lambda explicit: " " * len(explicit[0]), text)):
        return match[1], match.start()
    return None


def _detect(text: str) -> str | None:
    return found[0] if (found := _find_currency(text)) else None


def parse(trigger: dict) -> CurrencyQuery | None:
    kind = trigger["id"]
    sentence = trigger["sentence"]
    when = "tomorrow" if re.search(r"\btomorrow\b", sentence, re.IGNORECASE) else "today"
    cbr_only = bool(_EXPLICIT_CBR.search(sentence))
    if kind == "all":
        return CurrencyQuery(kind, None, None, 1, when, cbr_only)
    if kind == "rate":
        text = re.sub(r"^.*?\bfor\s+", "", sentence, count=1, flags=re.IGNORECASE)
    elif kind == "convert_rub":
        text = re.sub(r"^.*?\s+is\s+", "", sentence, count=1, flags=re.IGNORECASE)
    else:
        text = sentence
    quote = "RUB" if kind == "convert_rub" else None
    if kind in ("rate", "convert") and (pair := _PAIR.fullmatch(text)):
        text, target = pair.groups()
        if not (quote := _detect(target)):
            return None
    elif kind == "convert":
        return None
    amount = 1
    if kind == "rate":
        if not (base := _detect(text)):
            return None
    else:
        prefix = _AMOUNT_PREFIX.match(text)
        text = text[prefix.end():]
        if not (found := _find_currency(text)):
            return None
        base, start = found
        amount = _english_amount(text[:start].lower(), approximate=bool(prefix[1]))
        if amount is None:
            return None
    return CurrencyQuery("rate" if kind == "rate" else "convert", base, quote, amount, when, cbr_only)


def _name(code: str, singular: bool = True) -> str:
    if names := _EN_CURRENCIES.get(code):
        return names[0 if singular else 1]
    return code


def _title(text: str) -> str:
    return text[0].upper() + text[1:]


def _qty(x: float, code: str) -> str:
    n = round(x)
    i = int(x)
    p = 2 if x < 1 and round((x - i) * 100) % 10 else 1
    f = round((x - i) * 10**p)
    if x >= 10 or f in (0, 10**p):
        if x and not n:
            return _precise(x, code)
        about = "about " if abs(x - n) >= 0.05 else ""
        return f"{about}{n} {_name(code, n == 1)}"
    value = i + f / 10**p
    return f"{value} {_name(code, value == 1)}"


def _precise(x: float, code: str) -> str:
    number = Decimal(f"{x:.4g}")
    return f"{number:f} {_name(code, number == 1)}"


def _rub(x: float, *, kopecks: bool = True) -> str:
    if x >= 100 and not kopecks:
        rubles = int(Decimal(str(x)).to_integral_value(rounding=ROUND_HALF_UP))
        return f"{rubles} {_name('RUB', rubles == 1)}"
    rubles, cents = divmod(int((Decimal(str(x)) * 100).to_integral_value(rounding=ROUND_HALF_UP)), 100)
    parts = []
    if rubles:
        parts.append(f"{rubles} {_name('RUB', rubles == 1)}")
    if cents:
        parts.append(f"{cents} {'kopeck' if cents == 1 else 'kopecks'}")
    return " and ".join(parts) or ("0 rubles" if x == 0 else "less than 1 kopeck")


def _day(day: date) -> str:
    return f"{_MONTHS[day.month - 1]} {day.day}"


def _attribution(values: dict) -> str:
    if values["source"] == "cbr":
        return "at the Bank of Russia rate"
    attribution = "according to the sensor"
    if values["published_for"]:
        day = date.fromisoformat(values["published_for"])
        attribution += f" ({_day(day)}, {day.year})"
    return attribution


def _diff(change: float, comparison: str) -> str:
    if abs(change) < 0.005:
        return f", the same as {comparison}"
    direction = "more" if change > 0 else "less"
    return f", {_rub(abs(change))} {direction} than {comparison}"


def _cbr_base(v: dict) -> str:
    code, nominal = v["base"], v["nominal"]
    return _name(code) if nominal == 1 else f"{nominal} {_name(code, False)}"


def _cbr_rate(v: dict) -> str:
    title = _title(_cbr_base(v))
    current = _rub(v["rub_per_nominal"])
    bank = "at the Bank of Russia rate"
    if v["when"] == "tomorrow":
        diff = _diff(v["change"], "today") if "change" in v else ""
        return f"{title} {bank} for tomorrow — {current}{diff}."
    if v.get("tomorrow_available") is False:
        text = f"{_NO_TOMORROW} {title} now — {current}"
    else:
        text = f"{title} {bank} — {current}"
    if "next_date" in v:
        label = "tomorrow" if v["next_is_tomorrow"] else _day(v["next_date"])
        text += f", and for {label} — {_rub(v['next_price'])}"
    elif "change" in v and "tomorrow_available" not in v:
        text += _diff(v["change"], "the previous rate")
    return text + "."


def render(report: CurrencyReport) -> str:
    kind, v = report.kind, report.values
    if kind == "unavailable":
        return UNAVAILABLE
    if kind == "no_cbr":
        return _NO_CBR
    if kind == "same":
        return "Those are the same currency."
    if kind == "all":
        rows = v["rows"]
        first = rows[0]
        if first["source"] == "cbr" and first["quote"] == "RUB":
            head = (
                "Bank of Russia rates for tomorrow: " if first["when"] == "tomorrow"
                else f"{_NO_TOMORROW} Current rates: " if first.get("tomorrow_available") is False
                else "Bank of Russia rates: "
            )
            return head + ", ".join(f"{_cbr_base(row)} — {_rub(row['rub_per_nominal'])}" for row in rows) + "."
        rates = ", ".join(f"{_name(row['base'])} — {_precise(row['unit_rate'], row['quote'])}" for row in rows)
        return f"{_prefix(first)}Rates {_attribution(first)}: {rates}."
    if kind == "rate":
        if "nominal" in v and v["quote"] == "RUB":
            return _cbr_rate(v)
        time = " for tomorrow" if v["when"] == "tomorrow" else ""
        return f"{_prefix(v)}1 {_name(v['base'])} — {_precise(v['unit_rate'], v['quote'])} {_attribution(v)}{time}."
    source, base, quote = v["source"], v["base"], v["quote"]
    quantity = v["amount"]
    number = format(Decimal(str(quantity)), "f").removesuffix(".0")
    amount = f"{number} {_name(base, quantity == 1)}"
    if source == "cbr" and quote == "RUB":
        converted = _rub(v["converted"], kopecks=False)
    elif source == "cbr" and base in _EN_CURRENCIES and quote in _EN_CURRENCIES:
        converted = _qty(v["converted"], quote)
    else:
        converted = _precise(v["converted"], quote)
    return f"{_prefix(v)}{amount} is {converted} {_attribution(v)}."


def _prefix(values: dict) -> str:
    if values.get("tomorrow_available") is not False:
        return ""
    return _SENSOR_TOMORROW if values["source"] == "sensor" else _NO_TOMORROW + " "
