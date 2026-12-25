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

/// Добавление одного слова в `phrases.txt` станционного каталога.
/// Вход — одна фраза ESPHome Text (до 18 символов, ≤4 слов, только `а-я`/`ё`);
/// валидация та же, что для файла. Уже присутствующее слово — успех без
/// записи. Запись атомарна: `phrases.txt.new` + rename. Возвращает
/// нормализованное (нижний регистр) слово или `None`.
pub fn add_phrase(input: &str) -> Option<String> {
    add_phrase_in(Path::new(CUSTOM_DIR), input)
}

fn add_phrase_in(dir: &Path, input: &str) -> Option<String> {
    let parsed = parse(input.trim())?;
    if parsed.len() != 1 {
        return None;
    }
    let word = parsed.into_iter().next()?;
    let mut words = phrases(dir).unwrap_or_default();
    if words.contains(&word) {
        return Some(word);
    }
    if words.len() >= MAX_PHRASES {
        return None;
    }
    words.push(word.clone());
    let tmp = dir.join(format!("{PHRASES}.new"));
    std::fs::write(&tmp, words.join("\n") + "\n").ok()?;
    std::fs::rename(&tmp, dir.join(PHRASES)).ok()?;
    Some(word)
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
    fn add_phrase_appends_one_word() {
        let dir = std::env::temp_dir().join(format!("pulsar-custom-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        assert_eq!(add_phrase_in(&dir, " Тянка "), Some("тянка".into()));
        assert_eq!(add_phrase_in(&dir, "Тайлер"), Some("тайлер".into()));
        assert_eq!(
            add_phrase_in(&dir, "какая погода"),
            Some("какая погода".into())
        );
        // Повтор — успех без дублирования.
        assert_eq!(add_phrase_in(&dir, "ТЯНКА"), Some("тянка".into()));
        assert_eq!(
            std::fs::read_to_string(dir.join(PHRASES)).unwrap(),
            "тянка\nтайлер\nкакая погода\n"
        );
        assert_eq!(phrases(&dir).unwrap().len(), 3);
        // Невалидное не трогает файл: пусто, латиница, коротко, две фразы разом.
        for bad in ["", "hello", "дом", "привет\nпривет", "привет;привет"]
        {
            assert!(add_phrase_in(&dir, bad).is_none(), "{bad:?}");
        }
        assert_eq!(phrases(&dir).unwrap().len(), 3);
        let _ = std::fs::remove_dir_all(&dir);
    }
    #[test]
    fn add_phrase_respects_max_phrases() {
        let dir = std::env::temp_dir().join(format!("pulsar-custom-limit-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let suffix = ["а", "б", "в", "г", "д", "е"];
        for i in 0..MAX_PHRASES {
            let word = format!("фраза{}{}", suffix[i % 6], suffix[i / 6]);
            assert_eq!(add_phrase_in(&dir, &word), Some(word));
        }
        assert_eq!(phrases(&dir).unwrap().len(), MAX_PHRASES);
        // 33-е слово отклоняется, уже добавленное — успех без записи.
        assert_eq!(add_phrase_in(&dir, "фразажж"), None);
        assert_eq!(add_phrase_in(&dir, "фразааа"), Some("фразааа".into()));
        assert_eq!(phrases(&dir).unwrap().len(), MAX_PHRASES);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
