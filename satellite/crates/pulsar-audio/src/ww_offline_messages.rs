pulsar_core::messages! {
    bad_capture_channel(c: u32, cap: usize) {
        Ru => "SPK: нет канала захвата {c} (всего каналов: {cap})",
        En => "SPK: no capture channel {c} ({cap} channels)"
    }
    bad_capture_count(given: usize, preset: &str, need: usize) {
        Ru => "SPK: задано каналов {given}, пресет {preset} принимает {need}",
        En => "SPK: {given} channels given, the {preset} preset takes {need}"
    }
    usage(argv0: &str) {
        Ru => "Использование: {argv0} wav [model_dir]",
        En => "usage: {argv0} wav [model_dir]"
    }
    missing_symbol(name: &str) {
        Ru => "Нет символа {name}",
        En => "missing {name}"
    }
    vqe_config(err: impl std::fmt::Display) {
        Ru => "Конфигурация VQE: {err}",
        En => "cfg: {err}"
    }
    input_chunk(chunk: i32) {
        Ru => "Конфигурация VQE: размер входного чанка {chunk}",
        En => "cfg: input chunk size {chunk}"
    }
    processing_frame(frame: i32) {
        Ru => "Конфигурация VQE: размер кадра обработки {frame}",
        En => "cfg: processing frame {frame}"
    }
    spotter_configuration(err: &str) {
        Ru => "Конфигурация спотера: {err}",
        En => "conf: {err}"
    }
    spotter_creation(err: &str) {
        Ru => "Создание спотера: {err}",
        En => "spotter: {err}"
    }
    no_error_details {
        Ru => "Подробностей нет",
        En => "ok"
    }
    model(path: impl std::fmt::Display, count: usize) {
        Ru => "Модель {path}: каналов {count}",
        En => "model {path}: {count} channels"
    }
    submit(err: impl std::fmt::Display) {
        Ru => "Подача данных спотеру: {err}",
        En => "submit: {err}"
    }
    unhandled(err: impl std::fmt::Display) {
        Ru => "Не удалось получить число необработанных байт: {err}",
        En => "unhandled: {err}"
    }
    no_channels {
        Ru => "Спотер: в модели нет каналов",
        En => "spotter: no channels in the model"
    }
    process(err: impl std::fmt::Display) {
        Ru => "Обработка VQE: {err}",
        En => "process: {err}"
    }
    output_error(ty: i32, err: impl std::fmt::Display) {
        Ru => "Выход {ty}: {err}",
        En => "out {ty}: {err}"
    }
    output_absent(ty: i32) {
        Ru => "Выход {ty}: отсутствует в пресете",
        En => "out {ty}: none in the preset"
    }
    sample_count(ty: i32, got: usize, need: usize) {
        Ru => "Выход {ty}: {got} из {need} отсчётов",
        En => "out {ty}: {got} of {need} samples"
    }
    measure(t: f64, speaker: f64, vqe: f64) {
        Ru => "t={t:6.2}s RMS дБFS: референс динамика {speaker:6.1}, выход VQE {vqe:6.1}",
        En => "t={t:6.2}s rms dBFS: speaker ref {speaker:6.1}, vqe out {vqe:6.1}"
    }
    done(t: f64, hits: i32) {
        Ru => "Готово: {t:.1} с, hits={hits}",
        En => "done: {t:.1}s, hits={hits}"
    }
}
