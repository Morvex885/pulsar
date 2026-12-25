//! Локальный каталог и выбранные детекторы активации.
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

/// Удаляет только пользовательскую фразу. Активную пару сначала меняют через Assist.
pub fn remove_phrase(input: &str, in_use: bool) -> Option<String> {
    remove_in(Path::new(CUSTOM_DIR), input, in_use)
}

fn remove_in(dir: &Path, input: &str, in_use: bool) -> Option<String> {
    let name = input.trim().to_lowercase();
    let mut words = phrases(dir)?;
    let index = words.iter().position(|w| w == &name)?;
    if in_use && selected(dir)?.contains(&name) {
        return None;
    }
    // Каталог пишем первым: при отказе записи прежний выбор в `active.txt` остаётся
    // согласованным со списком. `active.txt` убираем только после успешной записи.
    let drop_active =
        !in_use && read_list(dir.join(ACTIVE)).is_some_and(|names| names.contains(&name));
    words.remove(index);
    if words.is_empty() {
        std::fs::remove_file(dir.join(PHRASES)).ok()?;
    } else {
        save(dir, PHRASES, &words)?;
    }
    if drop_active {
        std::fs::remove_file(dir.join(ACTIVE)).ok()?;
    }
    Some(name)
}

fn add_phrase_in(dir: &Path, input: &str) -> Option<String> {
    let parsed = parse(input.trim())?;
    if parsed.len() != 1 {
        return None;
    }
    let word = parsed.into_iter().next()?;
    let mut words = if dir.join(PHRASES).try_exists().ok()? {
        phrases(dir)?
    } else {
        Vec::new()
    };
    if words.contains(&word) {
        return Some(word);
    }
    if words.len() >= MAX_PHRASES {
        return None;
    }
    words.push(word.clone());
    save(dir, PHRASES, &words)?;
    Some(word)
}
fn save(dir: &Path, file: &str, words: &[String]) -> Option<()> {
    save_file(dir, file, words, true)
}

/// Атомарная запись через временный файл с `create_new`: при совпадении имени
/// (остаток от прерванной записи или повтор PID) берём следующее имя, а не
/// пропускаем сохранение. `sync` — `sync_all` файла; без него атомарность
/// сохраняет только `rename`, а запись каталога для `fsync` откладывается.
fn save_file(dir: &Path, file: &str, words: &[String], sync: bool) -> Option<()> {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;
    for attempt in 0..32 {
        let tmp = dir.join(format!(".{file}.{}.{}", std::process::id(), attempt));
        let mut out = match std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp)
        {
            Ok(out) => out,
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(_) => return None,
        };
        let result = writeln!(out, "{}", words.join("\n"))
            .and_then(|_| if sync { out.sync_all() } else { Ok(()) })
            .and_then(|_| std::fs::rename(&tmp, dir.join(file)));
        if result.is_err() {
            let _ = std::fs::remove_file(&tmp);
        }
        return result.ok();
    }
    None
}

/// `fsync` каталога в отдельном потоке: `rename` уже завершён, а блокирующая
/// запись не должна задерживать следующий аудиочанк в потоке обработки.
fn fsync_dir_later(dir: &Path) {
    let dir = dir.to_owned();
    let _ = std::thread::spawn(move || {
        if let Ok(f) = std::fs::File::open(&dir) {
            let _ = f.sync_all();
        }
    });
}

pub(super) fn phrases(dir: &Path) -> Option<Vec<String>> {
    read_list(dir.join(PHRASES))
}

fn read_list(path: PathBuf) -> Option<Vec<String>> {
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
    if !FILES[..FILES.len() - 1]
        .iter()
        .all(|file| dir.join(file).is_file())
        || (dir.join(PHRASES).exists() && phrases(dir).is_none())
    {
        return false;
    }
    let _ = preload_deps();
    Lib::load().is_ok_and(|lib| lib.supports_phrases())
}

const ACTIVE: &str = "active.txt";

fn selected(dir: &Path) -> Option<Vec<String>> {
    let words = phrases(dir)?;
    let path = dir.join(ACTIVE);
    if !path.try_exists().ok()? {
        return Some(words.into_iter().take(1).collect());
    }
    let names = read_list(path)?;
    (names.len() <= 2 && names.iter().all(|w| words.contains(w))).then_some(names)
}

pub fn active_phrases() -> Vec<String> {
    selected(Path::new(CUSTOM_DIR)).unwrap_or_default()
}

impl Engine {
    // Собираем только выбранную пару. До успешного сохранения прежний набор остаётся рабочим.
    pub(crate) fn select_custom(&mut self, names: Vec<String>) -> bool {
        let dir = Path::new(CUSTOM_DIR);
        if names.is_empty()
            || names.len() > 2
            || (names.len() == 2 && names[0] == names[1])
            || !phrases(dir).is_some_and(|words| names.iter().all(|w| words.contains(w)))
        {
            return false;
        }
        if self.wake.custom_names == names && self.wake.sp.is_some() {
            return true;
        }
        let mut next = Slot::new(SpotterKind::Wake, self.wake.anchor);
        next.rejected = std::mem::take(&mut self.wake.rejected);
        if !next.load_custom(&self.lib, dir, self.outputs, names)
            // Вызывается из потока обработки микрофона: без `sync_all`, иначе
            // fsync задерживает следующий чанк. `rename` атомарен, `fsync`
            // каталога уходит в отдельный поток после подмены детекторов.
            || save_file(dir, ACTIVE, &next.custom_names, false).is_none()
        {
            self.wake.rejected = next.rejected;
            return false;
        }
        fsync_dir_later(dir);
        self.wake = next;
        true
    }
}

impl Slot {
    pub(super) fn init_custom(&mut self, lib: &Lib, dir: &Path, outputs: u32) -> bool {
        selected(dir).is_some_and(|names| self.load_custom(lib, dir, outputs, names))
    }

    fn load_custom(&mut self, lib: &Lib, dir: &Path, outputs: u32, names: Vec<String>) -> bool {
        if !lib.supports_phrases() {
            return false;
        }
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
        self.custom_names = names;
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
    fn edit_catalog_keeps_active_pair() {
        let dir = std::env::temp_dir().join(format!("pulsar-edit-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        for word in ["тянка", "тайлер", "аврора"] {
            add_phrase_in(&dir, word).unwrap();
        }
        save(&dir, ACTIVE, &["тайлер".into(), "тянка".into()]).unwrap();
        assert!(remove_in(&dir, "ТАЙЛЕР", true).is_none());
        assert!(remove_in(&dir, "алиса", true).is_none());
        assert_eq!(remove_in(&dir, " Аврора ", true).as_deref(), Some("аврора"));
        assert_eq!(selected(&dir).unwrap(), ["тайлер", "тянка"]);
        remove_in(&dir, "тайлер", false).unwrap();
        remove_in(&dir, "тянка", false).unwrap();
        assert!(!dir.join(PHRASES).exists());
        add_phrase_in(&dir, "салют").unwrap();
        assert_eq!(selected(&dir).unwrap(), ["салют"]);
        std::fs::remove_dir_all(dir).unwrap();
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
        assert_eq!(selected(&dir).unwrap(), ["тянка"]);
        save(&dir, ACTIVE, &["тайлер".into(), "тянка".into()]).unwrap();
        assert_eq!(selected(&dir).unwrap(), ["тайлер", "тянка"]);
        save(&dir, ACTIVE, &["другое".into()]).unwrap();
        assert!(selected(&dir).is_none());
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
        std::fs::write(dir.join(PHRASES), "broken").unwrap();
        assert!(add_phrase_in(&dir, "тайлер").is_none());
        assert_eq!(
            std::fs::read_to_string(dir.join(PHRASES)).unwrap(),
            "broken"
        );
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
    #[test]
    fn remove_drops_active_only_after_catalog_save() {
        let dir = std::env::temp_dir().join(format!("pulsar-remove-active-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        add_phrase_in(&dir, "тайлер").unwrap();
        add_phrase_in(&dir, "тянка").unwrap();
        save(&dir, ACTIVE, &["тайлер".into(), "тянка".into()]).unwrap();
        assert_eq!(remove_in(&dir, "тайлер", false).as_deref(), Some("тайлер"));
        // Каталог записан без удалённой фразы, а `active.txt` убран: выбор
        // откатывается к первой оставшейся фразе, а не к удалённой паре.
        assert!(!dir.join(ACTIVE).exists());
        assert_eq!(selected(&dir).unwrap(), ["тянка"]);
        let _ = std::fs::remove_dir_all(&dir);
    }
    #[test]
    fn stale_tmp_file_retries_next_attempt() {
        let dir = std::env::temp_dir().join(format!("pulsar-stale-tmp-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        // Остаток прерванной записи с той же попыткой: сохранение должно
        // взять следующее имя, а не пропускаться.
        std::fs::write(
            dir.join(format!(".{PHRASES}.{}.0", std::process::id())),
            "stale",
        )
        .unwrap();
        assert_eq!(add_phrase_in(&dir, "салют"), Some("салют".into()));
        assert_eq!(phrases(&dir).unwrap(), ["салют"]);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
