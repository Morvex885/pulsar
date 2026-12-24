//! Обучение голосу: сопоставление образцов и подсказки для вопросов Assist.

use super::gallery::{EMBEDDING_DIM, cosine, normalized};
use std::fmt::Write as _;

pub const ENROLL_UTTERANCES: u32 = 5;
/// Пока идёт запись, станция не отвечает на активационное слово, поэтому запись не висит вечно.
pub const ENROLL_EXPIRE_MS: u64 = 5 * 60 * 1000;

// Посередине между замерами на Миди: один говорящий от 0,70, разные до 0,47.
const MIN_SAMPLE_COS: f32 = 0.55;
// После стольких отказов подряд, видимо, плох первый образец: начинаем заново.
const MAX_REJECTS: u32 = 3;

use pulsar_core::i18n::language;
pulsar_core::messages! {
    weather {Ru=>"Сегодня на улице тепло и светит солнце.",En=>"It is warm and sunny outside today."}
    bread {Ru=>"На кухне пахнет свежим хлебом.",En=>"The kitchen smells of fresh bread."}
    morning {Ru=>"Утром я обычно открываю окно.",En=>"I usually open the window in the morning."}
    weekend {Ru=>"В выходные мы поедем за город.",En=>"We are going to the countryside this weekend."}
    sky {Ru=>"За окном медленно плывут облака.",En=>"Clouds drift slowly past the window."}
    near {Ru=>"Говорите обычным голосом в метре от колонки. ",En=>"Speak normally, one metre from the speaker. "}
    normal {Ru=>"Говорите с привычного места. ",En=>"Speak from your usual spot. "}
    far {Ru=>"Отойдите как можно дальше, но так, чтобы колонка вас слышала. ",En=>"Move as far away as you can while the speaker can still hear you. "}
    limit {Ru=>"Запись отменена. За двенадцать попыток не удалось записать пять фраз.",En=>"Recording canceled. Five phrases were not recorded in twelve attempts."}
    saved(name:&str,wake:&str) {Ru=>"Голос сохранён: {name}. Проверьте: «{wake}, как меня зовут?»",En=>"Voice saved: {name}. Try “{wake}, what is my name?”"}
    storage {Ru=>"Ошибка записи голосовых профилей. Проверьте speakers.conf.",En=>"Could not save voice profiles. Check speakers.conf."}
    cancelled {Ru=>"Запись отменена.",En=>"Recording cancelled."}
    expired {Ru=>"Запись отменена: 5 минут не было фраз.",En=>"Recording cancelled after 5 minutes of inactivity."}
    short {Ru=>"Недостаточно речи. ",En=>"Not enough speech detected. "}
    rejected {Ru=>"Голос не совпал с предыдущими образцами. ",En=>"Voice did not match the previous samples. "}
    restarted {Ru=>"Три несовпадения. Запись начата заново. ",En=>"Three mismatches. Recording restarted. "}
    first { Ru => "Первая", En => "First" }
    second { Ru => "Вторая", En => "Second" }
    third { Ru => "Третья", En => "Third" }
    fourth { Ru => "Четвёртая", En => "Fourth" }
    fifth { Ru => "Пятая", En => "Fifth" }
    step(ordinal: &str) {Ru=>"{ordinal} фраза из пяти. ",En=>"{ordinal} phrase of five. "}
    repeat(phrase: &str) {Ru=>"После сигнала повторите: «{phrase}»",En=>"Repeat after the tone: “{phrase}”"}
    instruction {Ru=>"Слово активации не произносите. ",En=>"Do not say the wake word. "}
}

#[derive(Debug)]
pub(super) struct Enrollment {
    pub(super) name: String,
    pub(super) samples: Vec<Vec<f32>>,
    rejects: u32,
}

#[derive(Debug, PartialEq)]
pub(super) enum Offer {
    Accepted,
    Rejected(f32),
    Restarted,
    Done,
}

impl Enrollment {
    pub(super) fn new(name: String) -> Enrollment {
        Enrollment {
            name,
            samples: Vec::new(),
            rejects: 0,
        }
    }

    #[allow(clippy::cast_possible_truncation)]
    pub(super) fn done(&self) -> u32 {
        self.samples.len() as u32
    }

    pub(super) fn offer(&mut self, embedding: Vec<f32>) -> Offer {
        if let Some(center) = self.center() {
            let score = cosine(&center, &embedding);
            if score < MIN_SAMPLE_COS {
                self.rejects += 1;
                if self.rejects >= MAX_REJECTS {
                    self.samples.clear();
                    self.rejects = 0;
                    return Offer::Restarted;
                }
                return Offer::Rejected(score);
            }
        }
        self.rejects = 0;
        self.samples.push(embedding);
        if self.done() >= ENROLL_UTTERANCES {
            Offer::Done
        } else {
            Offer::Accepted
        }
    }

    pub(super) fn center(&self) -> Option<Vec<f32>> {
        let mut sum = vec![0.0f32; EMBEDDING_DIM];
        for s in &self.samples {
            for (a, b) in sum.iter_mut().zip(s) {
                *a += b;
            }
        }
        normalized(sum)
    }
}

/// Пометка к подсказке: чем кончилось последнее действие.
#[derive(Clone, Debug, PartialEq)]
pub enum EnrollNote {
    None,
    TooShort,
    Rejected,
    Restarted,
    Similar,
    Limit,
    Saved(String),
    SaveFailed,
    Cancelled,
    Expired,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum EnrollSound {
    Accepted,
    Saved,
    Rejected,
}

#[derive(Clone, Debug, PartialEq)]
pub struct EnrollView {
    /// Имя и число принятых образцов; None — запись не идёт.
    pub active: Option<(String, u32)>,
    pub note: EnrollNote,
    pub sound: Option<EnrollSound>,
}

/// Подсказка для Assist. `wake` нужен только для проверки сохранённого голоса.
#[must_use]
pub fn prompt(view: &EnrollView, wake: &str) -> String {
    let l = language();
    let note = match &view.note {
        EnrollNote::Saved(name) => return saved(l, name, wake).to_string(),
        EnrollNote::SaveFailed => storage(l),
        EnrollNote::Cancelled => cancelled(l),
        EnrollNote::Expired => expired(l),
        EnrollNote::TooShort => short(l),
        EnrollNote::Rejected => rejected(l),
        EnrollNote::Restarted => restarted(l),
        EnrollNote::Limit => limit(l),
        EnrollNote::Similar | EnrollNote::None => "",
    };
    let Some((_, done)) = &view.active else {
        return note.to_owned();
    };
    let i = (*done as usize).min(4);
    let ordinal = [first, second, third, fourth, fifth][i](l);
    let phrase = [weather, bread, morning, weekend, sky][i](l);
    let mut text = String::from(note);
    if !matches!(view.note, EnrollNote::TooShort | EnrollNote::Rejected) {
        write!(text, "{}", step(l, ordinal)).unwrap();
        text.push_str(match i {
            0 => near(l),
            2 => normal(l),
            4 => far(l),
            _ => "",
        });
        if i == 0 {
            text.push_str(instruction(l));
        }
    }
    write!(text, "{}", repeat(l, phrase)).unwrap();
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    fn voice(cos: f32) -> Vec<f32> {
        let mut v = vec![0.0; EMBEDDING_DIM];
        v[0] = cos;
        v[1] = (1.0 - cos * cos).sqrt();
        v
    }

    fn view(active: Option<u32>, note: EnrollNote) -> EnrollView {
        EnrollView {
            active: active.map(|d| ("Мама".to_owned(), d)),
            note,
            sound: None,
        }
    }

    #[test]
    fn five_like_samples_finish() {
        let mut e = Enrollment::new("Мама".into());
        for _ in 0..4 {
            assert_eq!(e.offer(voice(1.0)), Offer::Accepted);
        }
        assert_eq!(e.offer(voice(0.8)), Offer::Done);
        assert_eq!(e.done(), 5);
    }

    #[test]
    fn unlike_sample_is_rejected_and_not_counted() {
        let mut e = Enrollment::new("Мама".into());
        assert_eq!(e.offer(voice(1.0)), Offer::Accepted);
        assert!(matches!(e.offer(voice(0.4)), Offer::Rejected(s) if s < MIN_SAMPLE_COS));
        assert_eq!(e.done(), 1);
        assert_eq!(e.offer(voice(0.9)), Offer::Accepted);
        assert_eq!(e.done(), 2);
    }

    #[test]
    fn rejects_in_a_row_restart_and_a_good_sample_resets_the_count() {
        let mut e = Enrollment::new("Мама".into());
        e.offer(voice(1.0));
        assert!(matches!(e.offer(voice(0.1)), Offer::Rejected(_)));
        assert!(matches!(e.offer(voice(0.1)), Offer::Rejected(_)));
        assert_eq!(e.offer(voice(1.0)), Offer::Accepted);
        assert!(matches!(e.offer(voice(0.1)), Offer::Rejected(_)));
        assert!(matches!(e.offer(voice(0.1)), Offer::Rejected(_)));
        assert_eq!(e.offer(voice(0.1)), Offer::Restarted);
        assert_eq!(e.done(), 0);
        // Первый образец новой записи сравнить не с чем.
        assert_eq!(e.offer(voice(0.1)), Offer::Accepted);
    }

    #[test]
    fn prompts_follow_progress_without_activating_assist() {
        let p = prompt(&view(Some(2), EnrollNote::None), "Алиса");
        assert!(
            p.starts_with("Третья фраза из пяти.") && p.contains("«Утром"),
            "{p}"
        );
        let first = prompt(&view(Some(0), EnrollNote::None), "Алиса");
        assert!(first.contains("Слово активации не произносите"));
        assert!(first.contains("После сигнала повторите: «Сегодня"));
        let p = prompt(&view(Some(0), EnrollNote::Restarted), "Яндекс");
        assert!(p.contains("Первая фраза") && p.contains("«Сегодня"), "{p}");
        let p = prompt(&view(None, EnrollNote::Saved("Мама".into())), "Алиса");
        assert_eq!(
            p,
            "Голос сохранён: Мама. Проверьте: «Алиса, как меня зовут?»"
        );
        for done in 0..ENROLL_UTTERANCES {
            let initial = prompt(&view(Some(done), EnrollNote::None), "");
            let retry = prompt(&view(Some(done), EnrollNote::TooShort), "");
            assert_eq!(
                initial.split_once('«').unwrap().1,
                retry.split_once('«').unwrap().1
            );
            assert!(!retry.contains("метре") && !retry.contains("отойдите"));
            assert_eq!(initial, prompt(&view(Some(done), EnrollNote::Similar), ""));
            assert_eq!(
                initial,
                prompt(&view(Some(done), EnrollNote::None), "Алиса")
            );
        }
    }
}
