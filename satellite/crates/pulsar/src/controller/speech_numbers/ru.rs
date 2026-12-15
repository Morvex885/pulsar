use super::{Clock, Grammar, Kind, Token, combine_tens, word_at};

pub(super) const GRAMMAR: Grammar = Grammar {
    kind,
    cardinal,
    clock,
    ignored_one,
};

fn unit(word: &str) -> Option<i32> {
    Some(match word {
        "ноль" | "нуля" => 0,
        "один" | "одна" | "одно" | "одного" | "одной" | "одну" => 1,
        "два" | "две" | "двух" => 2,
        "три" | "трех" => 3,
        "четыре" | "четырех" => 4,
        "пять" | "пяти" => 5,
        "шесть" | "шести" => 6,
        "семь" | "семи" => 7,
        "восемь" | "восьми" => 8,
        "девять" | "девяти" => 9,
        "десять" | "десяти" => 10,
        "одиннадцать" | "одиннадцати" => 11,
        "двенадцать" | "двенадцати" => 12,
        "тринадцать" | "тринадцати" => 13,
        "четырнадцать" | "четырнадцати" => 14,
        "пятнадцать" | "пятнадцати" => 15,
        "шестнадцать" | "шестнадцати" => 16,
        "семнадцать" | "семнадцати" => 17,
        "восемнадцать" | "восемнадцати" => 18,
        "девятнадцать" | "девятнадцати" => 19,
        _ => return None,
    })
}

fn tens(word: &str) -> Option<i32> {
    Some(match word {
        "двадцать" | "двадцати" => 20,
        "тридцать" | "тридцати" => 30,
        "сорок" | "сорока" => 40,
        "пятьдесят" | "пятидесяти" => 50,
        "шестьдесят" | "шестидесяти" => 60,
        "семьдесят" | "семидесяти" => 70,
        "восемьдесят" | "восьмидесяти" => 80,
        "девяносто" | "девяноста" => 90,
        _ => return None,
    })
}

fn kind(word: &str) -> Kind {
    if unit(word).is_some() || tens(word).is_some() {
        Kind::Number
    } else if [
        "двухс",
        "двумс",
        "двумяс",
        "трехс",
        "тремс",
        "тремяс",
        "четырехс",
        "четыремс",
        "четырьмяс",
        "пятис",
        "пятьюс",
        "шестис",
        "шестьюс",
        "семис",
        "семьюс",
        "восьмис",
        "восемьюс",
        "восьмьюс",
        "девятис",
        "девятьюс",
        "тысяч",
        "миллион",
        "миллиард",
        "десят",
        "сотых",
        "сотая",
        "тысячных",
    ]
    .iter()
    .any(|prefix| word.starts_with(prefix))
        || matches!(
            word,
            "сто"
                | "ста"
                | "двести"
                | "двухсот"
                | "триста"
                | "трехсот"
                | "четыреста"
                | "четырехсот"
                | "пятьсот"
                | "шестьсот"
                | "семьсот"
                | "восемьсот"
                | "девятьсот"
                | "целая"
                | "целую"
                | "целой"
                | "целых"
                | "целые"
        )
    {
        Kind::Unsupported
    } else {
        match word {
            "минус" => Kind::Sign { negative: true },
            "плюс" => Kind::Sign { negative: false },
            _ => Kind::Other,
        }
    }
}

fn cardinal(tokens: &[Token<'_>], i: usize) -> Option<(i32, usize)> {
    let word = word_at(tokens, i);
    if let Some(value) = tens(word) {
        Some(combine_tens(tokens, i, value, unit))
    } else {
        Some((unit(word)?, 1))
    }
}

// «Один момент», «одну секунду» и «ни одного» не сообщают измеренного значения.
fn ignored_one(tokens: &[Token<'_>], i: usize) -> bool {
    matches!(
        word_at(tokens, i + 1),
        "момент" | "мгновение" | "секунду" | "секундочку" | "минутку"
    ) || (i > 0 && word_at(tokens, i - 1) == "ни" && !tokens[i - 1].boundary())
}

fn clock_part(tokens: &[Token<'_>], i: usize) -> Option<(u8, usize)> {
    if let Some((value, len)) = cardinal(tokens, i) {
        Some((value.try_into().ok()?, len))
    } else {
        Some((tokens.get(i)?.literal()?.as_integer()?, 1))
    }
}

fn minutes(tokens: &[Token<'_>], i: usize) -> Option<(u8, usize)> {
    let (value, len) = clock_part(tokens, i)?;
    if value == 0
        && (unit(word_at(tokens, i)) == Some(0) || tokens[i].literal()?.is_zero())
        && !tokens[i + len - 1].boundary()
        && let Some((digit @ 0..=9, extra)) = clock_part(tokens, i + len)
    {
        return Some((digit, len + extra));
    }
    Some((value, len))
}

fn clock(tokens: &[Token<'_>], i: usize) -> Option<(Clock, usize)> {
    if !tokens[i.saturating_sub(2)..i]
        .iter()
        .any(|t| matches!(t.word.as_ref(), "сейчас" | "время"))
    {
        return None;
    }
    let (hour @ 0..=23, hour_len) = clock_part(tokens, i)? else {
        return None;
    };
    let unit_index = i + hour_len;
    if tokens[unit_index - 1].boundary()
        || !matches!(word_at(tokens, unit_index), "час" | "часа" | "часов")
        || tokens[unit_index].boundary()
    {
        return None;
    }
    let (minute @ 0..=59, minute_len) = minutes(tokens, unit_index + 1)? else {
        return None;
    };
    if tokens[unit_index + minute_len].boundary()
        || !matches!(
            word_at(tokens, unit_index + 1 + minute_len),
            "минута" | "минуты" | "минут" | "минуту"
        )
    {
        return None;
    }
    Some((Clock(hour, minute), hour_len + minute_len + 2))
}
