//! Сигналы прошивки. Имена задаёт модель, но формат зависит и от версии прошивки, поэтому файл
//! ищется на станции: см. docs/lite2.md, «Звук».

use std::path::Path;

use pulsar_core::model::Model;

use super::SOUNDS;

/// Полные пути сигналов.
#[derive(Debug, PartialEq)]
pub(super) struct Sounds {
    pub error: String,
    pub wake: String,
    pub cancel: String,
    pub timer: String,
    pub volume: String,
}

impl Sounds {
    pub fn find(model: &Model) -> Sounds {
        Sounds::find_in(Path::new(SOUNDS), model)
    }

    fn find_in(dir: &Path, model: &Model) -> Sounds {
        Sounds {
            error: find(dir, model.error_sound),
            wake: find(dir, model.wake_sound),
            cancel: find(dir, model.cancel_sound),
            timer: find(dir, model.timer_sound),
            volume: find(dir, model.volume_sound),
        }
    }
}

/// Файл из модели, а если его нет — тот же сигнал в `.opus`. Когда нет обоих, остаётся путь из
/// модели: его и покажет ошибка плеера в логе.
fn find(dir: &Path, name: &str) -> String {
    let path = dir.join(name);
    let opus = path.with_extension("opus");
    let found = if !path.exists() && opus.exists() {
        opus
    } else {
        path
    };
    found.to_string_lossy().into_owned()
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::path::PathBuf;

    use pulsar_core::model::model_from_compatible;

    use super::*;

    struct Dir(PathBuf);

    impl Dir {
        fn new(name: &str, files: &[&str]) -> Dir {
            let dir =
                std::env::temp_dir().join(format!("pulsar-sounds-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&dir);
            for sub in ["common", "ru-RU"] {
                fs::create_dir_all(dir.join(sub)).unwrap();
            }
            for file in files {
                fs::write(dir.join(file), b"").unwrap();
            }
            Dir(dir)
        }

        fn sounds(&self, compatible: &str) -> [String; 5] {
            let model = model_from_compatible(compatible.as_bytes()).unwrap();
            let s = Sounds::find_in(&self.0, model);
            [s.error, s.wake, s.cancel, s.timer, s.volume].map(|path| {
                let path = Path::new(&path).strip_prefix(&self.0).unwrap();
                path.to_str().unwrap().to_owned()
            })
        }
    }

    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    const OLD: [&str; 5] = [
        "ru-RU/playback_error.mp3",
        "common/spotter_start.mp3",
        "common/spotter_cancel.mp3",
        "common/timer.wav",
        "common/volume_sound.mp3",
    ];
    const OPUS: [&str; 5] = [
        "ru-RU/playback_error.opus",
        "common/spotter_start.opus",
        "common/spotter_cancel.opus",
        "common/timer.opus",
        "common/volume_sound.opus",
    ];

    #[test]
    fn format_follows_the_firmware() {
        for board in ["yandex,plum", "yandex,prune"] {
            assert_eq!(Dir::new("old", &OLD).sounds(board), OLD);
            assert_eq!(Dir::new("opus", &OPUS).sounds(board), OPUS);
        }
    }

    #[test]
    fn model_file_wins_and_missing_stays_visible() {
        let both: Vec<&str> = OLD.iter().chain(&OPUS).copied().collect();
        assert_eq!(Dir::new("both", &both).sounds("yandex,prune"), OLD);
        assert_eq!(Dir::new("none", &[]).sounds("yandex,prune"), OLD);
    }
}
