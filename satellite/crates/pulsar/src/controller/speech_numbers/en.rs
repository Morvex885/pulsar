use super::{Clock, Grammar, Kind, Literal, Token, combine_tens, word_at};

pub(super) const GRAMMAR: Grammar = Grammar {
    kind,
    cardinal,
    clock,
    ignored_one,
};

fn unit(word: &str) -> Option<i32> {
    Some(match word {
        "zero" => 0,
        "one" => 1,
        "two" => 2,
        "three" => 3,
        "four" => 4,
        "five" => 5,
        "six" => 6,
        "seven" => 7,
        "eight" => 8,
        "nine" => 9,
        "ten" => 10,
        "eleven" => 11,
        "twelve" => 12,
        "thirteen" => 13,
        "fourteen" => 14,
        "fifteen" => 15,
        "sixteen" => 16,
        "seventeen" => 17,
        "eighteen" => 18,
        "nineteen" => 19,
        _ => return None,
    })
}

fn tens(word: &str) -> Option<i32> {
    Some(match word {
        "twenty" => 20,
        "thirty" => 30,
        "forty" => 40,
        "fifty" => 50,
        "sixty" => 60,
        "seventy" => 70,
        "eighty" => 80,
        "ninety" => 90,
        _ => return None,
    })
}

fn compound(word: &str) -> Option<i32> {
    let (ten, one) = word.split_once(['-', '‐', '‑'])?;
    let digit @ 1..=9 = unit(one)? else {
        return None;
    };
    Some(tens(ten)? + digit)
}

fn scale(word: &str) -> bool {
    matches!(
        word,
        "hundred"
            | "thousand"
            | "million"
            | "billion"
            | "trillion"
            | "hundreds"
            | "thousands"
            | "millions"
            | "billions"
            | "trillions"
    )
}

fn kind(word: &str) -> Kind {
    match word {
        "minus" => Kind::Sign { negative: true },
        "plus" => Kind::Sign { negative: false },
        "point" => Kind::Decimal,
        // «oh» входит в числовую последовательность (one point oh five), но отдельно не выводится.
        "oh" => Kind::Number,
        "and" => Kind::Bridge,
        _ if scale(word) => Kind::Scale,
        _ if unit(word).is_some() || tens(word).is_some() || compound(word).is_some() => {
            Kind::Number
        }
        _ if word.contains(['-', '‐', '‑']) => {
            let mut last = Kind::Other;
            let mut unsupported = false;
            for part in word.split(['-', '‐', '‑']) {
                last = if scale(part) {
                    unsupported = true;
                    Kind::Scale
                } else if part == "point" {
                    unsupported = true;
                    Kind::Unsupported
                } else if part == "and" || unit(part).is_some() || tens(part).is_some() {
                    Kind::Number
                } else {
                    return Kind::Other;
                };
            }
            if last == Kind::Scale {
                Kind::Scale
            } else if unsupported {
                Kind::Unsupported
            } else {
                Kind::Other
            }
        }
        _ => Kind::Other,
    }
}

fn cardinal(tokens: &[Token<'_>], i: usize) -> Option<(i32, usize)> {
    let word = word_at(tokens, i);
    if let Some(value) = tens(word) {
        Some(combine_tens(tokens, i, value, unit))
    } else {
        Some((unit(word).or_else(|| compound(word))?, 1))
    }
}

fn ignored_one(tokens: &[Token<'_>], i: usize) -> bool {
    !tokens[i].boundary()
        && match word_at(tokens, i + 1) {
            "moment" => true,
            "second" => word_at(tokens, i + 2) == "please",
            _ => false,
        }
}

fn minutes(tokens: &[Token<'_>], i: usize) -> Option<(i32, usize)> {
    if matches!(word_at(tokens, i), "oh" | "zero")
        && !tokens[i].boundary()
        && let Some(digit @ 0..=9) = unit(word_at(tokens, i + 1))
    {
        return Some((digit, 2));
    }
    if matches!(word_at(tokens, i), "o'clock" | "o’clock") {
        return Some((0, 1));
    }
    let (minute @ 0..=59, len) = cardinal(tokens, i)? else {
        return None;
    };
    Some((minute, len))
}

fn meridiem_offset(suffix: &str) -> Option<u8> {
    match suffix {
        "am" | "a.m" => Some(0),
        "pm" | "p.m" => Some(12),
        _ => None,
    }
}

fn clock_with_meridiem(hour: u8, minute: u8, offset: u8) -> Option<Clock> {
    (1..=12)
        .contains(&hour)
        .then(|| Clock(hour % 12 + offset, minute))
}

fn duration_unit(word: &str) -> bool {
    matches!(
        word.strip_suffix('s').unwrap_or(word),
        "second" | "minute" | "hour" | "day" | "week" | "month" | "year"
    )
}

fn continues_duration(tokens: &[Token<'_>], i: usize) -> bool {
    // «two and a half hours», «two and three quarter hours», но не «two and it's sunny».
    for token in tokens.iter().skip(i).take(4) {
        let word = token.word.as_ref();
        if duration_unit(word) {
            return true;
        }
        if token.boundary()
            || !(matches!(word, "a" | "half" | "quarter" | "quarters" | "more")
                || super::kind(token) == Kind::Number)
        {
            break;
        }
    }
    false
}

fn clock(tokens: &[Token<'_>], i: usize) -> Option<(Clock, usize)> {
    let token = tokens.get(i)?;
    // Не начинать новые часы с минут неподдерживаемой фразы «thirteen oh five AM».
    let follows_number =
        || i > 0 && !tokens[i - 1].boundary() && super::kind(&tokens[i - 1]) == Kind::Number;
    if let Some(literal) = token.literal() {
        if token.boundary() {
            return None;
        }
        let offset = meridiem_offset(word_at(tokens, i + 1))?;
        let (hour, minute) = match literal {
            Literal::Clock(Clock(hour, minute)) => (hour, minute),
            Literal::Scalar { digits, .. } if !follows_number() => {
                // word теряет не только кавычки, но и знаки величин: «2%», «$2».
                let bare = token.raw.trim_matches(|c| "()[]{}«»“”‘’\"'".contains(c));
                if bare.trim_start_matches(['~', '≈']) != digits
                    || i > 0 && tokens[i - 1].raw.ends_with(['$', '€', '£', '₽', '¥', '₹'])
                {
                    return None;
                }
                (literal.as_integer()?, 0)
            }
            _ => return None,
        };
        return Some((clock_with_meridiem(hour, minute, offset)?, 2));
    }
    let (hour @ 0..=23, hour_len) = cardinal(tokens, i)? else {
        return None;
    };
    let next = i + hour_len;
    let (minute, minute_len) = if tokens[next - 1].boundary() {
        (0, 0)
    } else {
        minutes(tokens, next).unwrap_or((0, 0))
    };
    let end = next + minute_len;
    let before_boundary = !tokens[end - 1].boundary();
    let suffix = if before_boundary {
        word_at(tokens, end)
    } else {
        ""
    };
    let previous = if i > 0 && !tokens[i - 1].boundary() {
        word_at(tokens, i - 1)
    } else {
        ""
    };
    if let Some(offset) = meridiem_offset(suffix) {
        if follows_number() {
            return None;
        }
        return Some((
            clock_with_meridiem(hour as u8, minute as u8, offset)?,
            end + 1 - i,
        ));
    }
    let pair = previous == "is" && i > 1 && !tokens[i - 2].boundary();
    let exact_time = pair && word_at(tokens, i - 2) == "time";
    let conversational =
        matches!(previous, "it's" | "it’s") || pair && word_at(tokens, i - 2) == "it";
    if !(exact_time || conversational && minute_len > 0)
        || hour == 1 && ignored_one(tokens, i)
        || duration_unit(suffix)
        || suffix == "and" && !tokens[end].boundary() && continues_duration(tokens, end + 1)
        || !matches!(kind(suffix), Kind::Other | Kind::Bridge)
        || before_boundary && tokens.get(end).is_some_and(|t| t.literal().is_some())
    {
        return None;
    }
    Some((Clock(hour as u8, minute as u8), end - i))
}
