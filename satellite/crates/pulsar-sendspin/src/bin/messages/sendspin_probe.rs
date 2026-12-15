pulsar_core::messages! {
    usage {
        Ru => "Использование: sendspin_probe [port=18928] [name=pulsar-test] [seconds=120] [state_dir=/tmp/pulsar-test/sendspin]",
        En => "usage: sendspin_probe [port=18928] [name=pulsar-test] [seconds=120] [state_dir=/tmp/pulsar-test/sendspin]"
    }
    invalid_port(e: impl std::fmt::Display) {
        Ru => "неверный порт: {e}",
        En => "port: {e}"
    }
    invalid_seconds(e: impl std::fmt::Display) {
        Ru => "неверная длительность в секундах: {e}",
        En => "seconds: {e}"
    }
    software_volume {
        Ru => "громкость: программная (0.2)",
        En => "volume: software (0.2)"
    }
    control_open_failed(err: impl std::fmt::Display) {
        Ru => "громкость: hw:0: {err}, ограничение не установлено",
        En => "volume: hw:0: {err}, not capped"
    }
    control_missing(control: &str) {
        Ru => "громкость: на hw:0 нет «{control}», ограничение не установлено",
        En => "volume: no '{control}' on hw:0, not capped"
    }
    control_read(err: impl std::fmt::Display) {
        Ru => "громкость: ошибка чтения: {err}",
        En => "volume: read: {err}"
    }
    control_write(err: impl std::fmt::Display) {
        Ru => "громкость: ошибка записи: {err}",
        En => "volume: write: {err}"
    }
    volume_cap(left: i64, right: i64, new_left: i64, new_right: i64) {
        Ru => "громкость: мастер raw {left}/{right} → {new_left}/{new_right}",
        En => "volume: master raw {left}/{right} -> {new_left}/{new_right}"
    }
    volume_restored(left: i64, right: i64) {
        Ru => "громкость: мастер raw восстановлен до {left}/{right}",
        En => "volume: master raw restored to {left}/{right}"
    }
    restore_failed(err: impl std::fmt::Display) {
        Ru => "громкость: ошибка восстановления: {err}",
        En => "volume: restore: {err}"
    }
    runtime(e: impl std::fmt::Display) {
        Ru => "среда выполнения Tokio: {e}",
        En => "runtime: {e}"
    }
    summary(starts: u32, ends: u32, volume: u32, mute: u32, music: u32, transport: &str) {
        Ru => "итог: начал потока {starts}, завершений {ends}, изменений громкости {volume}, переключений звука {mute}, музыкальных кадров {music}, команда next {transport}",
        En => "summary: stream start {starts} end {ends}, volume {volume}, mute {mute}, music frames {music}, transport next {transport}"
    }
    create_state_dir(path: impl std::fmt::Display, e: impl std::fmt::Display) {
        Ru => "не удалось создать каталог {path}: {e}",
        En => "{path}: {e}"
    }
    install_signal(e: impl std::fmt::Display) {
        Ru => "ошибка установки обработчика сигнала: {e}",
        En => "signal: {e}"
    }
    listening(port: u16, name: &str, seconds: u64) {
        Ru => "sendspin_probe: ws://0.0.0.0:{port}/sendspin под именем «{name}» в течение {seconds} с",
        En => "sendspin_probe: ws://0.0.0.0:{port}/sendspin as '{name}' for {seconds} s"
    }
    stream(ts: f64, state: &str, streaming: bool) {
        Ru => "[{ts:8.3}] {state} потока (streaming={streaming})",
        En => "[{ts:8.3}] stream {state} (streaming={streaming})"
    }
    stream_start {
        Ru => "начало",
        En => "start"
    }
    stream_end {
        Ru => "конец",
        En => "end"
    }
    volume(ts: f64, v: f32) {
        Ru => "[{ts:8.3}] громкость {v:.2}",
        En => "[{ts:8.3}] volume {v:.2}"
    }
    mute(ts: f64, muted: u8) {
        Ru => "[{ts:8.3}] выключение звука: {muted}",
        En => "[{ts:8.3}] mute {muted}"
    }
    pairing_code(ts: f64, code: &str) {
        Ru => "[{ts:8.3}] код сопряжения «{code}»",
        En => "[{ts:8.3}] pairing code '{code}'"
    }
    pairing_window(ts: f64, state: &str) {
        Ru => "[{ts:8.3}] окно сопряжения {state}",
        En => "[{ts:8.3}] pairing window {state}"
    }
    open {
        Ru => "открыто",
        En => "open"
    }
    closed {
        Ru => "закрыто",
        En => "closed"
    }
    connection(ts: f64, state: &str) {
        Ru => "[{ts:8.3}] {state}",
        En => "[{ts:8.3}] {state}"
    }
    connected {
        Ru => "подключено",
        En => "connected"
    }
    disconnected {
        Ru => "отключено",
        En => "disconnected"
    }
    transport_next(ts: f64, result: &str) {
        Ru => "[{ts:8.3}] команда next: {result}",
        En => "[{ts:8.3}] transport next: {result}"
    }
    sent {
        Ru => "отправлена",
        En => "sent"
    }
    not_offered {
        Ru => "недоступна",
        En => "not offered"
    }
    not_tried {
        Ru => "не запрашивалась",
        En => "not tried"
    }
    music(ts: f64, frames: u32, beats: u32, loudness: impl std::fmt::Display, bands: impl std::fmt::Display) {
        Ru => "[{ts:8.3}] музыка: {frames} кадр/с, число ударов {beats}, громкость {loudness:.2}, полосы [{bands}]",
        En => "[{ts:8.3}] music {frames} frames/s, {beats} beats, loudness {loudness:.2}, bands [{bands}]"
    }
    stopping(ts: f64, streaming: bool, connected: bool) {
        Ru => "[{ts:8.3}] остановка (streaming={streaming}, connected={connected})",
        En => "[{ts:8.3}] stopping (streaming={streaming}, connected={connected})"
    }
}
