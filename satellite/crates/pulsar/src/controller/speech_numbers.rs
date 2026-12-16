//! Последовательный показ чисел ответа без синхронизации с отдельными словами.

mod en;
mod ru;

use std::borrow::Cow;

const HOLD_MS: i64 = 3_000;

#[derive(Default)]
pub(super) struct SpeechDisplay {
    numbers: Vec<String>,
    started: bool,
    next_answer: bool,
    next: usize,
    until: Option<i64>,
    displayed: String,
}

impl SpeechDisplay {
    pub fn text(&mut self, text: &str) {
        if self.next_answer {
            self.reset_answer();
        }
        if self.numbers.is_empty() {
            self.numbers = from_text(text);
        }
    }

    pub fn followup(&mut self) {
        self.next_answer = true;
    }

    fn reset_answer(&mut self) {
        // Старое число остаётся до первого кадра нового ответа, чтобы tick отправил замену.
        let displayed = std::mem::take(&mut self.displayed);
        *self = Self::default();
        self.displayed = displayed;
    }

    pub fn start(&mut self) {
        if self.next_answer {
            self.reset_answer();
        }
        self.started = true;
    }

    pub fn clear(&mut self) -> Option<String> {
        let changed = !self.displayed.is_empty();
        *self = Self::default();
        changed.then(String::new)
    }

    /// Очередь начата и ещё не сброшена текстом нового ответа.
    pub fn started(&self) -> bool {
        self.started
    }

    pub fn wake(&self) -> Option<i64> {
        self.until
    }

    pub fn tick(&mut self, now: i64, scroll_ms: i64) -> Option<String> {
        if !self.started || self.until.is_some_and(|until| now < until) {
            return None;
        }
        let display = if let Some(number) = self.numbers.get(self.next) {
            let cells = number.bytes().filter(|&b| b != b':').count() as i64;
            let hold = HOLD_MS.max(if cells > 4 {
                (cells + 4) * scroll_ms
            } else {
                0
            });
            self.until = Some(now + hold);
            let display = positioned(&self.numbers, self.next);
            self.next += 1;
            display
        } else {
            self.until = None;
            String::new()
        };
        if display == self.displayed {
            return None;
        }
        self.displayed.clone_from(&display);
        Some(display)
    }
}

fn positioned(numbers: &[String], index: usize) -> String {
    let value = &numbers[index];
    let two_digits = |value: &str| value.len() == 2 && value.bytes().all(|b| b.is_ascii_digit());
    if two_digits(value) {
        let preceding = numbers[..index]
            .iter()
            .filter(|value| two_digits(value))
            .count();
        if preceding.is_multiple_of(2) {
            format!("{value}  ")
        } else {
            format!("  {value}")
        }
    } else {
        value.clone()
    }
}

struct Token<'a> {
    raw: &'a str,
    word: Cow<'a, str>,
    literal: Option<Literal<'a>>,
}

impl<'a> Token<'a> {
    fn new(raw: &'a str) -> Self {
        let word = raw.trim_matches(|c: char| !c.is_alphanumeric());
        let word = if word.chars().any(|c| c.is_uppercase() || c == 'ё') {
            let lower = word.to_lowercase();
            Cow::Owned(if lower.contains('ё') {
                lower.replace('ё', "е")
            } else {
                lower
            })
        } else {
            Cow::Borrowed(word)
        };
        Self {
            raw,
            word,
            literal: literal(raw),
        }
    }

    fn boundary(&self) -> bool {
        self.raw
            .chars()
            .rev()
            .take_while(|c| !c.is_alphanumeric())
            .any(|c| ".,;:!?…".contains(c))
    }

    fn literal(&self) -> Option<Literal<'a>> {
        self.literal
    }
}

fn word_at<'a>(tokens: &'a [Token<'_>], i: usize) -> &'a str {
    tokens.get(i).map_or("", |t| t.word.as_ref())
}

fn combine_tens(
    tokens: &[Token<'_>],
    i: usize,
    tens: i32,
    unit: fn(&str) -> Option<i32>,
) -> (i32, usize) {
    if !tokens[i].boundary()
        && let Some(digit @ 1..=9) = unit(word_at(tokens, i + 1))
    {
        (tens + digit, 2)
    } else {
        (tens, 1)
    }
}

#[derive(Clone, Copy)]
struct Clock(u8, u8);

impl std::fmt::Display for Clock {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(out, "{:02}:{:02}", self.0, self.1)
    }
}

#[derive(Clone, Copy)]
enum Literal<'a> {
    Scalar { digits: &'a str, negative: bool },
    Clock(Clock),
}

impl Literal<'_> {
    fn as_integer(self) -> Option<u8> {
        match self {
            Self::Scalar {
                digits,
                negative: false,
            } => digits.parse().ok(),
            _ => None,
        }
    }

    fn is_zero(self) -> bool {
        matches!(
            self,
            Self::Scalar {
                digits: "0",
                negative: false
            }
        )
    }

    fn display(self, force_negative: bool) -> String {
        match self {
            Self::Scalar { digits, negative } => {
                let negative = negative || force_negative;
                let mut text = String::with_capacity(digits.len() + usize::from(negative));
                if negative {
                    text.push('-');
                }
                if let Some((whole, fraction)) = digits.split_once(',') {
                    text.push_str(whole);
                    text.push('.');
                    text.push_str(fraction);
                } else {
                    text.push_str(digits);
                }
                text
            }
            Self::Clock(clock) if force_negative => format!("-{clock}"),
            Self::Clock(clock) => clock.to_string(),
        }
    }
}

fn literal(token: &str) -> Option<Literal<'_>> {
    let token = token.trim_matches(|c: char| !c.is_alphanumeric() && !matches!(c, '-' | '−'));
    let token = token
        .strip_suffix("°C")
        .or_else(|| token.strip_suffix("°С"))
        .or_else(|| token.strip_suffix("°F"))
        .unwrap_or(token);
    // Буквенный префикс — часть имени (COVID-19), а не отрицательное число.
    if !token.starts_with(|c: char| c.is_ascii_digit() || matches!(c, '-' | '−')) {
        return None;
    }
    let value = if let Some((digits, suffix)) = token.split_once(['-', '−']) {
        if !digits.is_empty()
            && digits.bytes().all(|b| b.is_ascii_digit())
            && matches!(
                suffix,
                "го" | "му"
                    | "й"
                    | "я"
                    | "е"
                    | "ый"
                    | "ой"
                    | "ая"
                    | "ое"
                    | "ые"
                    | "х"
                    | "м"
            )
        {
            digits
        } else {
            token
        }
    } else {
        token
    };
    if let Some((h, m)) = value.split_once(':') {
        if !(1..=2).contains(&h.len()) || m.len() != 2 {
            return None;
        }
        let hour = h.parse::<u8>().ok()?;
        let minute = m.parse::<u8>().ok()?;
        return (hour < 24 && minute < 60).then_some(Literal::Clock(Clock(hour, minute)));
    }
    let unsigned = value.strip_prefix(['-', '−']).unwrap_or(value);
    let negative = unsigned.len() != value.len();
    if unsigned.len() + usize::from(negative) > 32 {
        return None;
    }
    let mut parts = unsigned.split(['.', ',']);
    let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    if !digits(parts.next()?)
        || parts.next().is_some_and(|part| !digits(part))
        || parts.next().is_some()
    {
        return None;
    }
    Some(Literal::Scalar {
        digits: unsigned,
        negative,
    })
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Other,
    Number,
    Sign { negative: bool },
    Decimal,
    Scale,
    Bridge,
    Unsupported,
}

type Cardinal = fn(&[Token<'_>], usize) -> Option<(i32, usize)>;
type ClockRecognizer = fn(&[Token<'_>], usize) -> Option<(Clock, usize)>;

struct Grammar {
    kind: fn(&str) -> Kind,
    cardinal: Cardinal,
    clock: ClockRecognizer,
    ignored_one: fn(&[Token<'_>], usize) -> bool,
}

enum Value<'a> {
    Number(i32, bool),
    Literal(Literal<'a>, bool),
    Time(Clock),
    Ignore,
}

impl Value<'_> {
    fn display(self) -> Option<String> {
        Some(match self {
            Self::Number(value, true) => format!("-{value}"),
            Self::Number(value, false) => value.to_string(),
            Self::Literal(value, negative) => value.display(negative),
            Self::Time(clock) => clock.to_string(),
            Self::Ignore => return None,
        })
    }
}

impl Grammar {
    fn recognize<'a>(&self, tokens: &[Token<'a>], i: usize) -> Option<(Value<'a>, usize)> {
        let (negative, start) = match (self.kind)(word_at(tokens, i)) {
            Kind::Sign { negative } if !tokens[i].boundary() => (negative, i + 1),
            _ => (false, i),
        };
        let prefix = start - i;
        if !negative && let Some((clock, len)) = (self.clock)(tokens, start) {
            return Some((Value::Time(clock), prefix + len));
        }
        if let Some((value, len)) = (self.cardinal)(tokens, start) {
            let value = if value == 1 && len == 1 && (self.ignored_one)(tokens, start) {
                Value::Ignore
            } else {
                Value::Number(value, negative)
            };
            Some((value, prefix + len))
        } else if prefix > 0 {
            Some((
                Value::Literal(tokens.get(start)?.literal()?, negative),
                prefix + 1,
            ))
        } else {
            None
        }
    }
}

const GRAMMARS: &[Grammar] = &[ru::GRAMMAR, en::GRAMMAR];

fn kind(token: &Token<'_>) -> Kind {
    if token.literal().is_some() {
        return Kind::Number;
    }
    GRAMMARS
        .iter()
        .map(|grammar| (grammar.kind)(&token.word))
        .find(|&kind| kind != Kind::Other)
        .unwrap_or(Kind::Other)
}

fn component(tokens: &[Token<'_>], i: usize) -> Kind {
    let Some(token) = tokens.get(i) else {
        return Kind::Other;
    };
    let component = kind(token);
    // «One point» может быть счётом, а не началом дробного числа.
    if component == Kind::Decimal
        && (token.boundary() || !tokens.get(i + 1).is_some_and(|t| kind(t) == Kind::Number))
    {
        Kind::Other
    } else {
        component
    }
}

fn grouped(left: &Token<'_>, right: &Token<'_>) -> bool {
    left.literal().is_some()
        && matches!(
            right.literal(),
            Some(Literal::Scalar { digits, negative: false })
                if digits.len() == 3 && digits.bytes().all(|b| b.is_ascii_digit())
        )
}

fn numeric_run(tokens: &[Token<'_>], start: usize) -> (usize, bool) {
    let mut previous = component(tokens, start);
    let standalone = |kind| !matches!(kind, Kind::Other | Kind::Bridge);
    if !standalone(previous) {
        return (start + 1, false);
    }
    let unsupported = |kind| matches!(kind, Kind::Decimal | Kind::Scale | Kind::Unsupported);
    let mut reject = unsupported(previous);
    let mut end = start + 1;
    while end < tokens.len() && !tokens[end - 1].boundary() {
        let mut next = component(tokens, end);
        // «One hundred and twenty-five» — одно число, «one and two» — два.
        if next == Kind::Bridge && previous == Kind::Scale && !tokens[end].boundary() {
            next = component(tokens, end + 1);
            if standalone(next) {
                end += 1;
            }
        }
        if !standalone(next) {
            break;
        }
        reject |= unsupported(next) || grouped(&tokens[end - 1], &tokens[end]);
        previous = next;
        end += 1;
    }
    (end, reject)
}

/// Числа текста ответа по порядку; см. docs/voice.md, «Голосовой ассистент HA (ESPHome)».
pub(super) fn from_text(input: &str) -> Vec<String> {
    let tokens: Vec<_> = input.split_whitespace().map(Token::new).collect();
    let mut numbers = Vec::new();
    let mut i = 0;
    let mut checked = 0;
    while i < tokens.len() && numbers.len() < 100 {
        if i >= checked {
            // Отбрасываем неподдерживаемое число целиком, не выводя удобный для разбора фрагмент.
            let (end, reject) = numeric_run(&tokens, i);
            checked = end;
            if reject {
                i = end;
                continue;
            }
        }
        if let Some((value, len)) = GRAMMARS
            .iter()
            .find_map(|grammar| grammar.recognize(&tokens, i))
        {
            numbers.extend(value.display());
            i += len;
        } else {
            numbers.extend(tokens[i].literal().map(|lit| lit.display(false)));
            i += 1;
        }
    }
    numbers
}

/// Время ответа в формате часов: в 12h — без ведущего нуля, как `font::time_glyphs`.
pub(super) fn clock_text(text: String, hour12: bool) -> String {
    let b = text.as_bytes();
    let time =
        b.len() == 5 && b[2] == b':' && [b[0], b[1], b[3], b[4]].iter().all(u8::is_ascii_digit);
    if !hour12 || !time {
        return text;
    }
    let hour = (b[0] - b'0') * 10 + (b[1] - b'0');
    let hour = match hour % 12 {
        0 => 12,
        h => h,
    };
    format!("{hour:>2}:{}", &text[3..])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognition_regressions() {
        for (text, expected) in [
            ("сто двадцать пять", vec![]),
            ("от пятисот двадцати пяти рублей", vec![]),
            ("1 час 30 минут осталось", vec!["1", "30"]),
            ("10 000 рублей", vec![]),
            ("ноль целых пять десятых", vec![]),
            ("−5 градусов", vec!["-5"]),
            ("Сейчас -5°C, ветер 3 м/с", vec!["-5", "3"]),
            ("Сейчас 5°C", vec!["5"]),
            ("Таймер на 1 час 30 минут", vec!["1", "30"]),
            ("21-го ноября", vec!["21"]),
            ("COVID-19", vec![]),
            ("один момент, ни одного", vec![]),
            ("двадцать одну минуту", vec!["21"]),
            ("Сейчас двадцать один час ноль пять минут", vec!["21:05"]),
            ("Сейчас 21 час 5 минут.", vec!["21:05"]),
            ("Сейчас плюс девять часов пять минут", vec!["09:05"]),
            ("Сейчас минус девять часов пять минут", vec!["-9", "5"]),
            ("плюс", vec![]),
            ("Время 9:05.", vec!["09:05"]),
            ("Температура -12,5, потом 7.5.", vec!["-12.5", "7.5"]),
            ("плюс два градуса, минус двадцать три", vec!["2", "-23"]),
            ("минус ноль", vec!["-0"]),
            ("5, завтра 6.", vec!["5", "6"]),
            ("123 12-34 1.2.3 -", vec!["123"]),
            ("Одну секунду", vec![]),
            ("одну минутку, сейчас посмотрю", vec![]),
            ("Таймер на 1 секунду", vec!["1"]),
            ("minus twenty-one and forty two", vec!["-21", "42"]),
            ("plus sixteen, ninety-nine", vec!["16", "99"]),
            ("one hundred and twenty-five", vec![]),
            ("minus, one hundred and twenty-five; six", vec!["6"]),
            ("one hundred and five and two", vec!["2"]),
            ("two thousand", vec![]),
            ("one point five", vec![]),
            ("one point lead", vec!["1"]),
            ("one moment, one second please, then two", vec!["2"]),
            ("one second remains", vec!["1"]),
            ("1,234", vec!["1.234"]),
            ("двадцать one and twenty два", vec!["20", "1", "20", "2"]),
            ("twenty. Five one-off one-10", vec!["20", "5"]),
            ("It is nine oh five PM", vec!["21:05"]),
            ("The time is 9:05 PM", vec!["21:05"]),
            ("9:05", vec!["09:05"]),
            ("12:05 a.m., 12:05 p.m.", vec!["00:05", "12:05"]),
            ("9:05. PM", vec!["09:05"]),
            ("13 five PM", vec!["13", "5"]),
            ("13, five PM", vec!["13", "17:00"]),
            ("The wait time is two and a half hours", vec!["2"]),
            ("The time is two.", vec!["02:00"]),
            ("The time is two and it's sunny", vec!["02:00"]),
            ("It’s twenty-one zero five", vec!["21:05"]),
            ("The time is nine fifty-nine", vec!["09:59"]),
            ("It's zero o'clock", vec!["00:00"]),
            ("twelve a.m., twelve p.m.", vec!["00:00", "12:00"]),
            ("seven thirty P.M.", vec!["19:30"]),
            ("It's thirteen oh five AM", vec!["13", "5"]),
            ("thirteen zero five a.m.", vec!["13", "0", "5"]),
            ("five hours, nine a.m.", vec!["5", "09:00"]),
            ("It's nine sixty PM", vec!["9", "60"]),
            ("It is nine. Five minutes remain", vec!["9", "5"]),
            ("A timer for nine hours five minutes", vec!["9", "5"]),
            ("It is nine hours five minutes long", vec!["9", "5"]),
            ("The delivery time is two days", vec!["2"]),
            ("The wait time is one moment", vec![]),
            ("one point oh five", vec![]),
            ("one point oh oh five, then two", vec!["2"]),
        ] {
            assert_eq!(from_text(text), expected, "{text}");
        }
        for separator in [".", "!", "?", ",", ";", "…", ".»"] {
            assert_eq!(
                from_text(&format!("двадцать{separator} Пять минут")),
                ["20", "5"]
            );
        }
    }

    #[test]
    fn english_numeric_hours_with_meridiem() {
        for (text, expected) in [
            ("Rain will stop at 2 PM.", &["14:00"][..]),
            ("Chance of rain: 2% PM.", &["2"]),
            ("It costs $2 PM.", &["2"]),
            ("It costs $ 2 PM.", &["2"]),
            ("Meet at ~2 PM or ≈3 PM.", &["14:00", "15:00"]),
            ("At (2 PM) or “3 PM”.", &["14:00", "15:00"]),
            ("From 12 AM to 12 PM.", &["00:00", "12:00"]),
            ("From 1 a.m. to 11 p.m.", &["01:00", "23:00"]),
            ("At 0 AM, 13 PM or 256 PM.", &["0", "13", "256"]),
            ("At 2. PM, then 3; AM.", &["2", "3"]),
            ("13 2 PM, then 13, 2 PM.", &["13", "2", "13", "14:00"]),
            ("-2 PM, 2.5 PM, 2°F PM or 2.", &["-2", "2.5", "2", "2"]),
        ] {
            assert_eq!(from_text(text), expected, "{text}");
        }
    }

    #[test]
    fn extraction_stops_at_one_hundred_values() {
        let reply = format!("{} minus two, then three", "one, ".repeat(99));
        let numbers = from_text(&reply);
        assert_eq!(
            numbers,
            ["1"; 99].into_iter().chain(["-2"]).collect::<Vec<_>>()
        );
    }

    #[test]
    fn clock_text_follows_format() {
        let [english_time] = from_text("It is nine oh five PM").try_into().unwrap();
        assert_eq!(clock_text(english_time, true), " 9:05");
        assert_eq!(clock_text("00:30".into(), true), "12:30");
        assert_eq!(clock_text("12:00".into(), true), "12:00");
        assert_eq!(clock_text("21:05".into(), false), "21:05");
        assert_eq!(clock_text("12  ".into(), true), "12  ");
    }

    #[test]
    fn late_text_and_short_answer_keep_every_number() {
        let mut display = SpeechDisplay::default();
        display.start();
        assert_eq!(display.tick(0, 400), None);
        display.text("12 34 56");
        assert_eq!(display.tick(10_000, 400).as_deref(), Some("12  "));
        assert_eq!(display.tick(10_100, 400), None);
        assert_eq!(display.tick(13_000, 400).as_deref(), Some("  34"));
        // Задержанный таймер не пропускает числа и даёт полное время чтения.
        assert_eq!(display.tick(20_000, 400).as_deref(), Some("56  "));
        assert_eq!(display.wake(), Some(23_000));
        assert_eq!(display.tick(23_000, 400).as_deref(), Some(""));
        display.text("12 34 56");
        assert_eq!(display.tick(30_000, 400), None);
        assert_eq!(display.wake(), None);
    }

    #[test]
    fn playback_gates_text_and_cancellation_clears_once() {
        let mut display = SpeechDisplay::default();
        display.text("5");
        assert_eq!(display.tick(0, 400), None);
        display.start();
        assert_eq!(display.tick(1, 400).as_deref(), Some("5"));
        assert_eq!(display.clear().as_deref(), Some(""));
        assert_eq!(display.clear(), None);
        assert_eq!(display.tick(5000, 400), None);
    }

    #[test]
    fn followup_keeps_queue_until_new_answer() {
        for text_first in [true, false] {
            let mut display = SpeechDisplay::default();
            display.text("12 34");
            display.start();
            assert_eq!(display.tick(0, 400).as_deref(), Some("12  "));
            display.followup();
            assert_eq!(display.tick(3000, 400).as_deref(), Some("  34"));
            // Тихий конец follow-up дочитывает очередь, пока новый ответ её не сбросил.
            assert!(display.started());
            if text_first {
                display.text("7");
                assert_eq!(display.tick(4000, 400), None);
                // Текст без воспроизведения: старое «  34» без таймера, его надо погасить.
                assert!(!display.started());
                assert_eq!(display.wake(), None);
                display.start();
            } else {
                display.start();
                display.text("7");
            }
            assert_eq!(display.tick(4000, 400).as_deref(), Some("7"));
            assert_eq!(display.wake(), Some(7000));
        }
    }

    #[test]
    fn long_numbers_finish_scrolling_and_sides_ignore_other_numbers() {
        let numbers = from_text("5, 12, 123, 34, 7,5, 56");
        assert_eq!(
            (0..numbers.len())
                .map(|i| positioned(&numbers, i))
                .collect::<Vec<_>>(),
            ["5", "12  ", "123", "  34", "7.5", "56  "]
        );
        let mut display = SpeechDisplay::default();
        display.text("-12.5 7");
        display.start();
        assert_eq!(display.tick(0, 400).as_deref(), Some("-12.5"));
        assert_eq!(display.wake(), Some(3600));
        assert_eq!(display.tick(3600, 400).as_deref(), Some("7"));
    }
}
