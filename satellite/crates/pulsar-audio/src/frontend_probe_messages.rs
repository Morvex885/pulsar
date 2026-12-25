pulsar_core::messages! {
    usage {
        Ru => "Использование: frontend_probe [seconds=30] [--wake <id|dir>]... [--switch <id|dir> <seconds>] [--stream] [--music] [--commands] [--record <wav> <seconds>]",
        En => "usage: frontend_probe [seconds=30] [--wake <id|dir>]... [--switch <id|dir> <seconds>] [--stream] [--music] [--commands] [--record <wav> <seconds>]"
    }
    missing_seconds {
        Ru => "Не указано число секунд",
        En => "missing seconds"
    }
    bad_seconds(s: &str) {
        Ru => "Недопустимое число секунд: {s}",
        En => "bad seconds: {s}"
    }
    missing_wake {
        Ru => "--wake: не указана модель",
        En => "--wake: missing model"
    }
    missing_switch {
        Ru => "--switch: не указана модель",
        En => "--switch: missing model"
    }
    missing_record {
        Ru => "--record: не указан файл WAV",
        En => "--record: missing wav"
    }
    unknown_argument(arg: &str) {
        Ru => "Неизвестный аргумент: {arg}",
        En => "unknown argument: {arg}"
    }
    recorded(path: impl std::fmt::Display, frames: u64, seconds: f64, channels: u16, rate: u32) {
        Ru => "Записано в {path}: кадров {frames}, {seconds:.2} с, каналов {channels} @ {rate} Гц",
        En => "recorded {path}: {frames} frames, {seconds:.2} s, {channels} ch @ {rate} Hz"
    }
    runtime(err: impl std::fmt::Display) {
        Ru => "Среда выполнения Tokio: {err}",
        En => "tokio runtime: {err}"
    }
    start(model: &str, codename: &str, seconds: u64, wake: &str, stream: &str, music: &str, commands: &str, record: impl std::fmt::Display) {
        Ru => "frontend_probe: {model} ({codename}), {seconds} с, активация {wake}, поток {stream}, музыка {music}, команды {commands}{record}",
        En => "frontend_probe: {model} ({codename}), {seconds} s, wake {wake}, stream {stream}, music {music}, commands {commands}{record}"
    }
    record(seconds: u64, path: impl std::fmt::Display) {
        Ru => ", запись {seconds} с в {path}",
        En => ", record {seconds} s to {path}"
    }
    wake(t: f64, phrase: &str, level_db: f32, preroll: usize) {
        Ru => "t={t:6.2}s WAKE '{phrase}' уровень {level_db:.1} дБ, пре-ролл {preroll} мс",
        En => "t={t:6.2}s WAKE '{phrase}' level {level_db:.1} dB preroll {preroll} ms"
    }
    tick(t: f64, chunks: u64, audio: u64, music: u64, beats: u64, loudness: f32, captured: u64, fifo: u64, fifo_ms: f64, dropped: u64) {
        Ru => "t={t:3.0}s чанки {chunks:3} аудио {audio:3} музыка {music:3} (доли {beats}, громкость {loudness:.2}) захвачено кадров {captured}, FIFO {fifo} кадров ({fifo_ms:.1} мс), потеряно {dropped}",
        En => "t={t:3.0}s chunks {chunks:3} audio {audio:3} music {music:3} (beats {beats}, loudness {loudness:.2}) captured {captured} frames fifo {fifo} frames ({fifo_ms:.1} ms) dropped {dropped}"
    }
    done(t: f64, chunks: u64, audio: u64, frame: usize, audio_samples: usize, audio_note: impl std::fmt::Display, music: u64, beats: u64, wakes: u64, commands: u64, captured: u64, dropped: u64, vqe_us: f64, spotter_us: f64, command_us: f64) {
        Ru => "Готово: {t:.1} с, чанков {chunks}, аудио {audio} × {frame} отсчётов (всего {audio_samples}){audio_note}, музыка {music} (доли {beats}), активаций {wakes}, команд {commands}, захвачено кадров {captured}, потеряно {dropped}, VQE {vqe_us:.0} мкс/вызов, спотер {spotter_us:.0} мкс/вызов, команды {command_us:.0} мкс/вызов",
        En => "done: {t:.1} s, chunks {chunks}, audio {audio} x {frame} samples ({audio_samples} total){audio_note}, music {music} (beats {beats}), wake {wakes}, command {commands}, captured {captured} frames, dropped {dropped} frames, VQE {vqe_us:.0} us/call, spotter {spotter_us:.0} us/call, command {command_us:.0} us/call"
    }
    audio_note(frame: usize) {
        Ru => " (не по {frame} отсчётов)",
        En => " (not {frame} samples each)"
    }
    rates(dt: f64, chunks: f64, audio: f64, music: f64, captured: f64, rate: u32) {
        Ru => "Частоты за {dt:.1} с: чанки {chunks:.2}/с, аудио {audio:.2}/с, музыка {music:.2}/с, захват {captured:.1} кадров/с (модель {rate} Гц)",
        En => "rates over {dt:.1} s: chunks {chunks:.2}/s, audio {audio:.2}/s, music {music:.2}/s, captured {captured:.1} frames/s (model {rate} Hz)"
    }
    on {
        Ru => "вкл.",
        En => "on"
    }
    off {
        Ru => "выкл.",
        En => "off"
    }
}
