//! Один пункт ESPHome для одной или двух локальных фраз.
use super::*;
use std::io::Read;

pub const CUSTOM_ID: &str = "custom_wake";
pub const CUSTOM_DIR: &str = "/data/pulsar/custom_wake";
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
        if names.len() == 2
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

pub(super) fn phrases(dir: &Path) -> Option<Vec<String>> {
    let path = dir.join(PHRASES);
    if !path.is_file() {
        return None;
    }
    let mut text = String::new();
    std::fs::File::open(path)
        .ok()?
        .take(129)
        .read_to_string(&mut text)
        .ok()?;
    if text.len() > 128 {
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
        // При отказе второй фразы первая тоже должна освободиться до отката.
        let mut detectors = Vec::new();
        for name in names {
            let Some(mut conf) =
                self.read_model_conf(dir, || SpotterConf::read_for_engine(lib, dir))
            else {
                return false;
            };
            if !conf.set_phrase(&name)
                || conf.native_rate() != (SPOTTER_RATE, None)
                || counts
                    .iter()
                    .enumerate()
                    .any(|(i, &n)| conf.channel_count(i as i64) != Ok(n))
            {
                return false;
            }
            let (Some(sp), None) = Spotter::create(&conf, SPOTTER_RATE, &self.layout.types) else {
                return false;
            };
            detectors.push(sp);
        }
        let mut detectors = detectors.into_iter();
        self.sp = detectors.next();
        self.second = detectors.next();
        self.custom = true;
        self.dir = dir.to_owned();
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn one_or_two_phrases() {
        assert_eq!(parse("Привет").unwrap(), ["привет"]);
        assert_eq!(
            parse("Ёлочка\r\nПривет мир\r\n").unwrap(),
            ["ёлочка", "привет мир"]
        );
        assert!(parse(&"я".repeat(18)).is_some());
    }
    #[test]
    fn reject_whole_list_on_error() {
        for s in [
            "",
            "дом",
            "привет\nПРИВЕТ",
            "привет\nморе\nлето",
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
}
