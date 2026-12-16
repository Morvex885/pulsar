"""Общие числительные и согласование для погоды и валют."""

_ONES = (
    "", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять",
    "десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
    "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать",
)
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто")
_HUNDREDS = ("", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот")
_SCALES = (
    ("тысяча", "тысячи", "тысяч"),
    ("миллион", "миллиона", "миллионов"),
    ("миллиард", "миллиарда", "миллиардов"),
    ("триллион", "триллиона", "триллионов"),
)


def plural(n: int, one: str, few: str, many: str) -> str:
    last = abs(n) % 10
    if 11 <= abs(n) % 100 <= 14:
        return many
    return one if last == 1 else few if 2 <= last <= 4 else many


def _triad(n: int, gender: str) -> list[str]:
    hundreds, rest = divmod(n, 100)
    tens, ones = divmod(rest, 10) if rest >= 20 else (0, rest)
    tail = ("одна" if ones == 1 else "две") if gender == "f" and ones in (1, 2) else _ONES[ones]
    return [word for word in (_HUNDREDS[hundreds], _TENS[tens], tail) if word]


def words(n: int, gender: str = "m") -> str:
    if n == 0:
        return "ноль"
    magnitude = abs(n)
    if magnitude >= 1000 ** (len(_SCALES) + 1):
        return str(n)
    groups = []
    remaining, tail = divmod(magnitude, 1000)
    if tail:
        groups.append(_triad(tail, gender))
    for i, forms in enumerate(_SCALES):
        if not remaining:
            break
        remaining, group = divmod(remaining, 1000)
        if group:
            groups.append([*(_triad(group, "f" if i == 0 else "m") if group != 1 else []), plural(group, *forms)])
    text = " ".join(word for group in reversed(groups) for word in group)
    return f"минус {text}" if n < 0 else text
