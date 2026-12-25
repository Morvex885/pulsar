//! Один пункт ESPHome для любого числа локальных фраз (до [`MAX_PHRASES`]).
use super::*;
use std::io::Read;

pub const CUSTOM_ID: &str = "custom_wake";
pub const CUSTOM_DIR: &str = "/data/pulsar/custom_wake";
/// Верхний предел списка: каждый детектор — отдельный Spotter, память и CPU растут линейно.
pub const MAX_PHRASES: usize = 32;
/// Ограничение файла не зависит от числа фраз: 32 фразы по 18 символов помещаются с запасом.
const MAX_PHRASES_FILE: usize = 4096;
const PHRASES: &str = "phrases.txt";
pub(super) const FILES: [&str; 8] = [
    "flags.txt",
    "background.ckwsbg",
    "ctc_head_fp32.tflite",
    "lexicon.txt",
    "model.tflite",
    "text_embedder_fp32.tflite",
    "words.txt",
    PHRASES,
];

fn parse(text: &str) -> Option<Vec<String>> {
    let mut names = Vec::new();
    for line in text.lines() {
        let name = line.to_lowercase();
        if names.len() >= MAX_PHRASES
            || names.contains(&name)
            || !(4..=18).contains(&name.chars().count())
            || name.split(' ').count() > 4
            || !name
                .split(' ')
                .all(|word| !word.is_empty() && word.chars().all(|c| matches!(c, 'а'..='я' | 'ё')))
        {
            return None;
        }
        names.push(name);
    }
    (!names.is_empty()).then_some(names)
}

/// Текущий список фраз из станционного каталога, или `None`, если файла нет
/// или список не проходит [`parse`].
pub fn read_phrases() -> Option<Vec<String>> {
    phrases(Path::new(CUSTOM_DIR))
}

/// Запись списка фраз в `phrases.txt` станционного каталога.
/// Вход — фразы через `;` (одна строка ESPHome Text); валидация та же, что
/// для файла: всякая ошибка отклоняет весь список. Запись атомарна:
/// `phrases.txt.new` + rename, чтобы спотер никогда не прочёл половину.
/// Возвращает нормализованный (нижний регистр) список или `None`.
pub fn set_phrases(input: &str) -> Option<Vec<String>> {
    set_phrases_in(Path::new(CUSTOM_DIR), input)
}

fn set_phrases_in(dir: &Path, input: &str) -> Option<Vec<String>> {
    let parts: Vec<&str> = input
        .split(';')
        .map(str::trim)
        .filter(|part| !part.is_empty())
        .collect();
    if parts.is_empty() {
        return None;
    }
    let words = parse(&parts.join("\n"))?;
    let tmp = dir.join(format!("{PHRASES}.new"));
    std::fs::write(&tmp, words.join("\n") + "\n").ok()?;
    std::fs::rename(&tmp, dir.join(PHRASES)).ok()?;
    Some(words)
}

/// Каноническое представление списка для ESPHome Text: фразы через `;`.
pub fn phrases_text(words: &[String]) -> String {
    words.join(";")
}

pub(super) fn phrases(dir: &Path) -> Option<Vec<String>> {
    let path = dir.join(PHRASES);
    if !path.is_file() {
        return None;
    }
    let mut text = String::new();
    std::fs::File::open(path)
        .ok()?
        .take(MAX_PHRASES_FILE as u64 + 1)
        .read_to_string(&mut text)
        .ok()?;
    if text.len() > MAX_PHRASES_FILE {
        return None;
    }
    parse(&text)
}

pub fn custom_available() -> bool {
    let dir = Path::new(CUSTOM_DIR);
    if !dir.is_dir() || model_version(dir).is_err() || phrases(dir).is_none() {
        return false;
    }
    let _ = preload_deps();
    Lib::load().is_ok_and(|lib| lib.supports_phrases())
}

impl Slot {
    pub(super) fn init_custom(&mut self, lib: &Lib, dir: &Path, outputs: u32) -> bool {
        if !lib.supports_phrases() {
            return false;
        }
        let Some(names) = phrases(dir) else {
            return false;
        };
        // Поддерживаем только моно на 16 кГц. Для других моделей нужна своя раскладка.
        let mut counts = [0; SPOTTER_TYPES];
        counts[0] = 1;
        self.set_layouts(&counts, VQE_OMNI);
        if !self.resolve(|ty| outputs & (1 << ty) != 0) {
            return false;
        }
        // При отказе любой фразы уже созданные детекторы освобождаются вместе
        // с локальным Vec до отката к штатному набору.
        let mut detectors = Vec::with_capacity(names.len());
        for (index, name) in names.iter().enumerate() {
            let Some(mut conf) =
                self.read_model_conf(dir, || SpotterConf::read_for_engine(lib, dir))
            else {
                return false;
            };
            // Частота и раскладка не зависят от фразы: проверять их достаточно
            // один раз, на первом детекторе. Остальным — только set_phrase.
            let compatible = index > 0
                || (conf.native_rate() == (SPOTTER_RATE, None)
                    && counts
                        .iter()
                        .enumerate()
                        .all(|(i, &n)| conf.channel_count(i as i64) == Ok(n)));
            if !conf.set_phrase(name) || !compatible {
                return false;
            }
            let (Some(sp), None) = Spotter::create(&conf, SPOTTER_RATE, &self.layout.types) else {
                return false;
            };
            detectors.push(sp);
        }
        let mut detectors = detectors.into_iter();
        self.sp = detectors.next();
        self.extra = detectors.collect();
        self.custom = true;
        self.dir = dir.to_owned();
        true
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn any_number_of_phrases() {
        assert_eq!(parse("Привет").unwrap(), ["привет"]);
        assert_eq!(
            parse("Ёлочка\r\nПривет мир\r\n").unwrap(),
            ["ёлочка", "привет мир"]
        );
        assert_eq!(
            parse("Тянка\nТайлер\nКакая погода\n").unwrap(),
            ["тянка", "тайлер", "какая погода"]
        );
        assert!(parse(&"я".repeat(18)).is_some());
    }
    #[test]
    fn phrase_limit_is_max_phrases() {
        // Разные валидные фразы: префикс + две буквы из «абвгде» (36 комбинаций).
        let phrase = |i: usize| {
            let suffix = ["а", "б", "в", "г", "д", "е"];
            format!("фраза{}{}", suffix[i % 6], suffix[i / 6])
        };
        let many: Vec<String> = (0..MAX_PHRASES).map(&phrase).collect();
        assert_eq!(parse(&many.join("\n")).unwrap().len(), MAX_PHRASES);
        let over: Vec<String> = (0..=MAX_PHRASES).map(&phrase).collect();
        assert!(parse(&over.join("\n")).is_none());
    }
    #[test]
    fn reject_whole_list_on_error() {
        for s in [
            "",
            "дом",
            "привет\nПРИВЕТ",
            "привет\nморе\nлето\nдом",
            "привет\n\n",
            "привет\nмир!",
            "привет  мир",
            "раз два три я я",
            "прив\0ет",
            "hello",
            &"я".repeat(19),
        ] {
            assert!(parse(s).is_none(), "{s:?}");
        }
    }
    #[test]
    fn set_phrases_from_text_input() {
        let dir = std::env::temp_dir().join(format!("pulsar-custom-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        assert_eq!(
            set_phrases_in(&dir, "Тянка; Тайлер ;какая погода"),
            Some(vec!["тянка".into(), "тайлер".into(), "какая погода".into()])
        );
        assert_eq!(
            std::fs::read_to_string(dir.join(PHRASES)).unwrap(),
            "тянка\nтайлер\nкакая погода\n"
        );
        assert_eq!(phrases(&dir).unwrap().len(), 3);
        // Ошибка отклоняет весь список и не трогает файл.
        for bad in ["", ";", "привет;привет", "hello;привет", "дом;привет"]
        {
            assert!(set_phrases_in(&dir, bad).is_none(), "{bad:?}");
        }
        assert_eq!(phrases(&dir).unwrap().len(), 3);
        let _ = std::fs::remove_dir_all(&dir);
    }
    #[test]
    fn phrases_text_roundtrip() {
        let words = vec!["тянка".to_owned(), "какая погода".to_owned()];
        assert_eq!(phrases_text(&words), "тянка;какая погода");
    }
}
