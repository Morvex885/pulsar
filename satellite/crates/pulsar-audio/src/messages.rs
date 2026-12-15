pulsar_core::messages! {
    audio_threads(err: impl std::fmt::Display) {
        Ru => "Потоки аудио: {err}",
        En => "audio threads: {err}"
    }
    frontend_start_failed {
        Ru => "Не удалось запустить обработку сигнала микрофона",
        En => "microphone front-end failed to start"
    }
    capture_flush(err: impl std::fmt::Display) {
        Ru => "Захват: сброс буфера при включении микрофона: {err}",
        En => "capture: flush on unmute: {err}"
    }
    capture_recover(err: impl std::fmt::Display) {
        Ru => "Захват: {err}, восстанавливаем захват",
        En => "capture: {err}, recovering"
    }
    capture_overrun(d: usize) {
        Ru => "Захват: обработка отстаёт, пропускаем {d} кадр(ов)",
        En => "capture: processing behind, dropping {d} frames"
    }
    capture_config(dev: &str, rate: u32, channels: u32, bits: u32, per: u64, buf: u64) {
        Ru => "Захват {dev}: {rate} Гц, каналов: {channels}, {bits} бит, период {per}, буфер {buf}",
        En => "capture {dev}: {rate} Hz, {channels} ch, {bits} bits, period {per}, buffer {buf}"
    }
    capture_step(dev: &str, what: &str, err: impl std::fmt::Display) {
        Ru => "Захват {dev}: {what}: {err}",
        En => "capture {dev}: {what}: {err}"
    }
    capture_rate(dev: &str, got: u32, expected: u32) {
        Ru => "Захват {dev}: частота {got} Гц, нужна {expected} Гц",
        En => "capture {dev}: rate {got} Hz, need {expected}"
    }
    capture_rate_unexpected(dev: &str) {
        Ru => "Захват {dev}: неожиданное значение частоты",
        En => "capture {dev}: rate: unexpected value"
    }
    music_layout_unsupported {
        Ru => "Анализ музыки: раскладка каналов захвата не поддерживается",
        En => "music analysis: unsupported capture layout"
    }
    wake_switch_failed(dir: impl std::fmt::Display) {
        Ru => "Не удалось переключить модель активации на {dir}",
        En => "failed to switch wake word model to {dir}"
    }
    wake_anchor_outside_ring(a: usize, stored: usize) {
        Ru => "Точка активации на {a} отсчётов раньше, в буфере {stored}; пре-ролла нет",
        En => "wake anchor {a} samples back, the ring holds {stored}; no pre-roll"
    }
    nul_path(path: impl std::fmt::Display) {
        Ru => "{path}: нулевой байт в пути",
        En => "{path}: NUL in path"
    }
    nul_preset(preset: &str) {
        Ru => "{preset}: нулевой байт в имени пресета",
        En => "{preset}: NUL in preset name"
    }
    vqe_channel_counts(nmic: usize, nspk: usize) {
        Ru => "Число каналов: микрофон — {nmic}, динамик — {nspk}",
        En => "{nmic} mic, {nspk} speaker channels"
    }
    no_config {
        Ru => "Конфигурация отсутствует",
        En => "no config"
    }
    no_instance {
        Ru => "Экземпляр не создан",
        En => "no instance"
    }
    probe_vqe_outputs(err: impl std::fmt::Display) {
        Ru => "VQE: не удалось прочитать число выходов из конфигурации: {err}; проверяем на чанке тишины",
        En => "VQE config output count: {err}; probing a silent chunk"
    }
    vqe_sample_counts(mic: usize, spk: usize, need_mic: usize, need_spk: usize) {
        Ru => "Отсчётов микрофона и динамика: {mic} / {spk}, нужно {need_mic} / {need_spk}",
        En => "{mic} mic / {spk} speaker samples, need {need_mic} / {need_spk}"
    }
    channel_type_out_of_range(ty: impl std::fmt::Display) {
        Ru => "Тип канала {ty} вне допустимого диапазона",
        En => "type {ty} out of range"
    }
    spotter_channels(count: usize) {
        Ru => "Каналов: {count}",
        En => "{count} channels"
    }
    wake_word {
        Ru => "Активация",
        En => "wake word"
    }
    command {
        Ru => "Команда",
        En => "command"
    }
    unhandled_bytes(what: &str, v: i32, n: usize) {
        Ru => "{what}: {v} необработанных байт не кратны кадру из {n} каналов",
        En => "{what}: unhandled bytes {v} are not whole {n}-channel frames"
    }
    spotter_detected(what: &str, phrase: &str, ev: i32) {
        Ru => "{what}: распознано «{phrase}» (событие {ev})",
        En => "{what} detected: '{phrase}' (event {ev})"
    }
    spotter_file(what: &str, path: impl std::fmt::Display, err: impl std::fmt::Display) {
        Ru => "{what}: файл модели спотера {path}: {err}",
        En => "{what} spotter: {path}: {err}"
    }
    spotter_loaded(what: &str, path: impl std::fmt::Display, rate: i32, layout: impl std::fmt::Display) {
        Ru => "{what}: модель спотера {path}: исходная частота {rate}, каналы [{layout}]",
        En => "{what} spotter {path}: native rate {rate}, channels [{layout}]"
    }
    spotter_reload_failed(what: &str, path: impl std::fmt::Display) {
        Ru => "{what}: не удалось заново загрузить прежнюю модель спотера {path}",
        En => "{what} spotter: previous model {path} did not reload"
    }
    spotter_no_channels(what: &str) {
        Ru => "{what}: у модели спотера нет поддерживаемых входных каналов",
        En => "{what} spotter: model requires no supported input channels"
    }
    vqe_fallback_layout(what: &str, name: &str, ty: i32, layout: impl std::fmt::Display) {
        Ru => "{what}: в VQE нет выхода {name}({ty}); используем запасную раскладку [{layout}]",
        En => "{what} spotter: VQE has no output {name}({ty}); legacy channels [{layout}]"
    }
    vqe_no_layout(what: &str, name: &str, ty: i32) {
        Ru => "{what}: в VQE нет выхода {name}({ty}) и каналов запасной раскладки; спотер выключен",
        En => "{what} spotter: VQE has no output {name}({ty}), nor the legacy channels; spotter off"
    }
    missing_evil_symbol(name: &str) {
        Ru => "libyandex_evil: нет символа {name}",
        En => "libyandex_evil: missing {name}"
    }
    vqe_config(err: impl std::fmt::Display) {
        Ru => "Конфигурация VQE: {err}",
        En => "VQE config: {err}"
    }
    vqe_create(err: impl std::fmt::Display) {
        Ru => "Создание VQE: {err}",
        En => "VQE create: {err}"
    }
    vqe_config_sizes(chunk: i32, frame: i32) {
        Ru => "Конфигурация VQE: входных кадров {chunk}, выходных отсчётов на чанк {frame}",
        En => "VQE config: {chunk} input frames, {frame} output samples per chunk"
    }
    vqe_sizes(preset: &str, chunk: i32, frame: i32) {
        Ru => "VQE '{preset}': входных кадров {chunk} → выходных отсчётов на чанк {frame}",
        En => "VQE '{preset}': {chunk} input frames -> {frame} output samples per chunk"
    }
    vqe_outputs(err: impl std::fmt::Display) {
        Ru => "Выходные каналы VQE: {err}",
        En => "VQE output channels: {err}"
    }
    vqe_process(err: impl std::fmt::Display) {
        Ru => "Обработка VQE: {err}",
        En => "VQE process: {err}"
    }
    vqe_output(err: impl std::fmt::Display) {
        Ru => "Выход VQE: {err}",
        En => "VQE output: {err}"
    }
    no_unhandled_bytes {
        Ru => "libyandex_evil: нет spotter_get_unhandled_nbytes; пре-ролла после слова активации не будет",
        En => "libyandex_evil: no spotter_get_unhandled_nbytes; no pre-roll after the wake word"
    }
    unexpected_spotter_events(first: i32, c1: impl std::fmt::Debug, second: i32, c2: impl std::fmt::Debug) {
        Ru => "Таблица событий спотера отличается: {first}={c1:?} {second}={c2:?}; пре-ролла после слова активации не будет",
        En => "spotter event table differs: {first}={c1:?} {second}={c2:?}; no pre-roll after the wake word"
    }
    wake_model_fallback(dir: impl std::fmt::Display) {
        Ru => "Модель активации {dir} не загрузилась; пробуем следующую",
        En => "wake word model {dir} did not load; trying the next"
    }
    wake_spotter_missing {
        Ru => "Спотер активации недоступен",
        En => "wake word spotter unavailable"
    }
    command_spotter_missing {
        Ru => "Спотер команд недоступен; голосовые команды без слова активации выключены",
        En => "command spotter unavailable; voice commands without the wake word are disabled"
    }
}
