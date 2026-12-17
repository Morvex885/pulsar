"""Русские фразы, распознавание и озвучка курсов валют."""

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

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

PHRASES: dict[str, list[str]] = {
    "convert": [
        (
            "{q} в ([(белорусских|белорусские|канадских|канадские|австралийских|"
            "австралийские|турецких|турецкие|египетских|египетские)] "
            "(рубли|долларах|доллары|евро|юанях|юани|фунтах|фунты|иенах|иены|"
            "йенах|йены|франках|франки|тенге|лирах|лиры|гривнах|гривны|дирхамах|дирхамы|"
            "лари|драмах|драмы|сумах|сумы|сомах|сомы|сомони|рупиях|рупии|батах|баты|"
            "злотых|вонах|воны|манатах|манаты|донгах|донги)|белорусских рублях|"
            "чешских кронах|чешские кроны) "
            "[по [(текущему|сегодняшнему|нынешнему)] курсу] [(сегодня|сейчас)]"
        ),
        # И курс, и перевод «в рублях» должны давать ровно одно совпадение.
        (
            "{q} в рублях [по [(текущему|сегодняшнему|нынешнему)] курсу] "
            "[будет] [(сейчас|сегодня|на сегодня|на завтра|завтра)]"
        ),
    ],
    "convert_rub": [
        (
            "{q} сколько рублей [по "
            "[(текущему|сегодняшнему|нынешнему)] курсу] [(сегодня|сейчас)]"
        )
    ],
    "rate": [
        (
            "[а] [какой] [(сейчас|сегодня|теперь|завтра)] [будет] курс "
            "[(цб|центробанка)] (доллара|бакса|евро|юаня|фунта|иены|йены|франка|"
            "тенге|белорусского рубля|лиры|турецкой лиры|гривны|дирхама|лари|драма|"
            "сума|сома|сомони|рупии|бата|злотого|чешской кроны|воны|маната|донга|"
            "канадского доллара|австралийского доллара|египетского фунта) "
            "[к рублю] [будет] [(сейчас|сегодня|на сегодня|на завтра|завтра)]"
        ),
        (
            "[а] (почем|почём|сколько [сейчас] стоит|сколько будет стоить) "
            "[(сейчас|сегодня|завтра)] (доллар|бакс|евро|юань|фунт|иена|йена|франк|"
            "тенге|белорусский рубль|лира|турецкая лира|гривна|дирхам|лари|драм|сум|"
            "сом|сомони|рупия|бат|злотый|чешская крона|вона|манат|донг|канадский доллар|"
            "австралийский доллар|египетский фунт) [(сейчас|сегодня|завтра|на завтра)]"
        ),
        (
            "а [(сейчас|сегодня|завтра)] (доллар|доллара|бакс|евро|юань|юаня|фунт|"
            "фунта|иена|иены|йена|йены|франк|франка|тенге|белорусский рубль|"
            "белорусского рубля|лира|лиры|гривна|гривны|дирхам|дирхама|лари|драм|"
            "драма|сум|сума|сом|сома|сомони|рупия|рупии|бат|бата|злотый|злотого|"
            "чешская крона|чешской кроны|вона|воны|манат|маната|донг|донга|"
            "канадский доллар|канадского доллара|австралийский доллар|"
            "австралийского доллара|египетский фунт|египетского фунта) "
            "[(сейчас|сегодня|завтра|на завтра)]"
        ),
    ],
    "all": [
        (
            "[а] [(какой|какие)] [(сейчас|сегодня|завтра)] [будет] (курс|курсы) "
            "[(валют|валюты|рубля)] [(цб|центробанка)] [будет] [(сейчас|сегодня|на сегодня|на завтра|завтра)]"
        )
    ],
}

# Единственное число, формы для 2–4 и 5+, родительный ед., род и шаблон поиска.
_CURRENCIES = {
    'BYN': ('белорусский рубль', 'белорусских рубля', 'белорусских рублей', 'белорусского рубля', 'm', r'белорус[а-я]*\s+рубл|\bbyn\b'),
    'CAD': ('канадский доллар', 'канадских доллара', 'канадских долларов', 'канадского доллара', 'm', r'канадск[а-я]*\s+доллар|\bcad\b'),
    'AUD': ('австралийский доллар', 'австралийских доллара', 'австралийских долларов', 'австралийского доллара', 'm', r'австралийск[а-я]*\s+доллар|\baud\b'),
    'EGP': ('египетский фунт', 'египетских фунта', 'египетских фунтов', 'египетского фунта', 'm', r'египетск[а-я]*\s+фунт|\begp\b'),
    'CZK': ('чешская крона', 'чешские кроны', 'чешских крон', 'чешской кроны', 'f', r'чешск[а-я]*\s+крон|\bczk\b'),
    'TJS': ('сомони', 'сомони', 'сомони', 'сомони', 'm', 'сомони|\\btjs\\b'),
    'USD': ('доллар', 'доллара', 'долларов', 'доллара', 'm', r'доллар[а-я]*(?:\s+сша\b)?|бакс|\$|\busd\b'),
    'EUR': ('евро', 'евро', 'евро', 'евро', 'm', 'евро|€|\\beur\\b'),
    'CNY': ('юань', 'юаня', 'юаней', 'юаня', 'm', 'юан|\\bcny\\b'),
    'GBP': ('фунт', 'фунта', 'фунтов', 'фунта', 'm', r'фунт[а-я]*(?:\s+стерлингов\b)?|£|\bgbp\b'),
    'JPY': ('иена', 'иены', 'иен', 'иены', 'f', '\\b[ий]ен|\\bjpy\\b'),
    'CHF': ('франк', 'франка', 'франков', 'франка', 'm', 'франк|\\bchf\\b'),
    'KZT': ('тенге', 'тенге', 'тенге', 'тенге', 'm', 'тенге|\\bkzt\\b'),
    'TRY': ('лира', 'лиры', 'лир', 'лиры', 'f', '\\bлир(а|ы|у|ах)?\\b|\\btry\\b'),
    'UAH': ('гривна', 'гривны', 'гривен', 'гривны', 'f', 'гривн|гривен|\\buah\\b'),
    'AED': ('дирхам', 'дирхама', 'дирхамов', 'дирхама', 'm', 'дирхам|\\baed\\b'),
    'GEL': ('лари', 'лари', 'лари', 'лари', 'm', '\\bлари\\b|\\bgel\\b'),
    'AMD': ('драм', 'драма', 'драмов', 'драма', 'm', '\\bдрам(а|ов|ы|ах)?\\b|\\bamd\\b'),
    'UZS': ('сум', 'сума', 'сумов', 'сума', 'm', '\\bсум(а|ов|ы|ах)?\\b|\\buzs\\b'),
    'KGS': ('сом', 'сома', 'сомов', 'сома', 'm', '\\bсом(а|ов|ы|ах)?\\b|\\bkgs\\b'),
    'INR': ('рупия', 'рупии', 'рупий', 'рупии', 'f', 'рупи|\\binr\\b'),
    'THB': ('бат', 'бата', 'батов', 'бата', 'm', '\\bбат(а|ов|ы|ах)?\\b|\\bthb\\b'),
    'PLN': ('злотый', 'злотых', 'злотых', 'злотого', 'm', 'злот|\\bpln\\b'),
    'KRW': ('вона', 'воны', 'вон', 'воны', 'f', '\\bвон(а|ы|ах)?\\b|\\bkrw\\b'),
    'AZN': ('манат', 'маната', 'манатов', 'маната', 'm', 'манат|\\bazn\\b'),
    'VND': ('донг', 'донга', 'донгов', 'донга', 'm', 'донг|\\bvnd\\b'),
    'RUB': ('рубль', 'рубля', 'рублей', 'рубля', 'm', 'рубл|\\brub\\b|₽'),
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
}

_CODE = re.compile(r"\b([A-Z]{3})(?:\s+(?i:сегодня|на завтра|завтра|сейчас))?[.?!]*\s*$")
_EXPLICIT_CBR = re.compile(r"\b(?:цб|центробанк[ауеом]*)\b", re.IGNORECASE)
_RUB_TARGET = re.compile(r"(?<!\s)\s+(?:к рублю|в рублях)\b", re.IGNORECASE)
_RATE_PREFIX = re.compile(
    r"^\s*(?:а\s+)?(?:какой\s+)?(?:(?:сейчас|сегодня|теперь|завтра)\s+)?(?:будет\s+)?курс\s+",
    re.IGNORECASE,
)
_AMOUNT_PREFIX = re.compile(
    r"^\s*(?:а\s+)?(?:пожалуйста\s*,?\s+)?"
    r"(?:(?:переведи(?:те)?|конвертируй(?:те)?|сколько"
    r"(?:\s+(?:сейчас|сегодня|завтра))?(?:\s+(?:будет(?:\s+стоить)?|стоит|получится))?)\s+)?"
    r"(?:(примерно|около|приблизительно|порядка)\s+)?",
    re.IGNORECASE,
)
_AMOUNT_QUALIFIER = re.compile(
    r"\b(?:американск|японск|китайск|британск|английск|швейцарск|казах(?:стан)?ск|"
    r"турецк|украинск|эмиратск|грузинск|армянск|узбекск|киргизск|таджикск|"
    r"индийск|тайск|польск|(?:южно)?корейск|азербайджанск|вьетнамск|российск)[а-я]*\s+$"
)
_CURRENCY_PATTERNS = {
    code: re.compile(rf"(?:{forms[-1]})(?:(?<=[а-я])[а-я]+)?")
    for code, forms in _CURRENCIES.items()
}
_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₽": "RUB"}
_SOURCE_SUFFIX = re.compile(
    r"(?<!\s)(?:\s+(?:наличными|сейчас|(?:на\s+)?(?:сегодня|завтра)|"
    r"по\s+(?:(?:текущему|сегодняшнему|нынешнему)\s+)?"
    rf"курсу(?:\s+{_EXPLICIT_CBR.pattern})?)){{1,3}}$",
    re.IGNORECASE,
)
_MINOR_AMOUNT = re.compile(r"(?:и\s++)?(.+?)(?<!\s)\s+(цент(?:а|ов)?|копе(?:йк[аиу]|ек))")
_MINOR_CURRENCIES = {"USD", "EUR", "CAD", "AUD"}
_AMOUNT_TOKENS = re.compile(
    r"\d+(?:[ \u00a0\u202f]\d{3}(?!\d))*(?:[.,]\d+)?|[.,]\d+|[а-я]+\.?|\S"
)
_SCALES = (("миллиард", 10**9), ("миллион", 10**6), ("тысяч", 10**3), ("тыщ", 10**3))
_SHORT_SCALES = {"млрд": 10**9, "млн": 10**6, "тыс": 10**3, "к": 10**3}


def _find_currency(text: str, *, conversion: bool = False) -> tuple[str, int, int] | None:
    lowered = text.lower().replace("ё", "е")
    for code, pattern in _CURRENCY_PATTERNS.items():
        if match := pattern.search(lowered):
            return code, *match.span()
    if conversion and (match := re.match(r"([A-Z]{3})\s", text)):
        return match[1], *match.span(1)
    if match := _CODE.search(text):
        return match[1], *match.span(1)
    return None


def _detect(text: str) -> str | None:
    return found[0] if (found := _find_currency(text)) else None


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
        elif token == "и":
            if not previous or previous == "и":
                return None
        else:
            word = token.removesuffix(".")
            scale = _SHORT_SCALES.get(word) or next(
                (value for stem, value in _SCALES if word.startswith(stem)), None
            )
            if (scale is None or scale >= previous_scale or previous == "и"
                    or (word == "к" and current is None)):
                return None
            total = (total or 0) + (1 if current is None else current) * scale
            current = None
            previous_scale = scale
    if (total is None and current is None) or token == "и":
        return None
    return (total or Decimal(0)) + (current or Decimal(0))


def _conversion_amount(base: str, before: str, after: str, approximate: bool) -> Decimal | None:
    if not before and not after:
        return None if approximate else Decimal(1)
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


def parse(trigger: dict) -> CurrencyQuery | None:
    kind = trigger["id"]
    sentence = trigger["sentence"]
    lowered = sentence.lower().replace("ё", "е")
    when = "tomorrow" if "завтра" in lowered else "today"
    cbr_only = bool(_EXPLICIT_CBR.search(sentence))
    if kind == "all":
        rubles = re.search(r"\bкурс(?:ы)?\s+рубля\b", lowered) or _RUB_TARGET.search(sentence)
        return CurrencyQuery(kind, None, "RUB" if rubles else None, 1, when, cbr_only)
    if kind == "rate":
        text, *target = _RUB_TARGET.split(sentence, maxsplit=1)
        base = _detect(text)
        return CurrencyQuery(kind, base, "RUB" if target else None, 1, when, cbr_only) if base else None

    if kind == "convert_rub":
        quote = "RUB"
        text = re.split(r"(?<!\s)\s+(?:это\s+)?сколько\s+рублей\b", sentence, maxsplit=1, flags=re.IGNORECASE)[0]
    else:
        parts = re.split(r"(?<!\s)\s+в\s+", sentence, flags=re.IGNORECASE)
        if len(parts) < 2 or not (quote := _detect(parts[-1])):
            return None
        text = " в ".join(parts[:-1])
        if quote == "RUB" and _RATE_PREFIX.match(text) and _RUB_TARGET.search(sentence):
            base = _detect(text)
            return CurrencyQuery("rate", base, "RUB", 1, when, cbr_only) if base else None
    prefix = _AMOUNT_PREFIX.match(text)
    text = _SOURCE_SUFFIX.sub("", text[prefix.end():].rstrip(".?! \t\r\n"))
    symbol = _CURRENCY_SYMBOLS.get(text[:1])
    if symbol:
        text = text[1:].lstrip()
    if found := _find_currency(text, conversion=True):
        base, start, end = found
        if symbol and symbol != base:
            raise InvalidAmount
    elif symbol:
        # Знак валюты может заменять её название: «$200».
        base, start, end = symbol, 0, 0
    else:
        return None
    text = text.lower().replace("ё", "е")
    before = _AMOUNT_QUALIFIER.sub("", text[:start]).strip()
    after = text[end:].strip()
    if (amount := _conversion_amount(base, before, after, bool(prefix[1]))) is None:
        raise InvalidAmount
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
        first = rows[0]
        if first["source"] == "cbr" and first["quote"] == "RUB":
            head = (
                "По курсу ЦБ на завтра " if first["when"] == "tomorrow"
                else f"{_NO_TOMORROW} Сейчас " if first.get("tomorrow_available") is False
                else "По курсу ЦБ "
            )
            return head + ", ".join(f"{_cbr_base(row)} — {_rub(row['rub_per_nominal'])}" for row in rows) + "."
        rates = ", ".join(f"{_name(row['base'])} — {_precise(row['unit_rate'], row['quote'])}" for row in rows)
        head = _title(_attribution(first))
        return f"{_prefix(first)}{head}: {rates}."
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
