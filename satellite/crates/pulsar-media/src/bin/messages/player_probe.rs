pulsar_core::messages! {
    restored(raw: [i64; 2]) {
        Ru => "микшер: восстановлено raw={raw:?}",
        En => "mixer restored raw={raw:?}"
    }
    restore_failed(raw: [i64; 2], err: impl std::fmt::Display) {
        Ru => "микшер: не удалось восстановить raw={raw:?}: {err}",
        En => "mixer restore raw={raw:?} failed: {err}"
    }
    amixer_error(e: impl std::fmt::Display) {
        Ru => "ошибка amixer: {e}",
        En => "amixer: {e}"
    }
    announce(ts: f64, file: &str, base: &str) {
        Ru => "[{ts:6.2}] == ANNOUNCE [{file}, {base}/announce.flac], приглушаю музыку",
        En => "[{ts:6.2}] == ANNOUNCE [{file}, {base}/announce.flac], duck music"
    }
    pause(ts: f64) {
        Ru => "[{ts:6.2}] == пауза MUSIC",
        En => "[{ts:6.2}] == pause MUSIC"
    }
    resume(ts: f64, state: &str) {
        Ru => "[{ts:6.2}] == продолжение MUSIC (состояние {state})",
        En => "[{ts:6.2}] == resume MUSIC (state {state})"
    }
    https_stop(ts: f64, state: &str) {
        Ru => "[{ts:6.2}] состояние HTTPS через 5 с: {state} → stop()",
        En => "[{ts:6.2}] https state after 5 s: {state} -> stop()"
    }
    timeout(ts: f64) {
        Ru => "[{ts:6.2}] ВРЕМЯ ВЫШЛО",
        En => "[{ts:6.2}] TIMEOUT"
    }
    state(ts: f64, name: &str, state: &str) {
        Ru => "[{ts:6.2}] состояние {name} → {state}",
        En => "[{ts:6.2}] state {name} -> {state}"
    }
    player_init_failed {
        Ru => "не удалось инициализировать проигрыватель",
        En => "player init failed"
    }
    music_done(ts: f64, ok: u8) {
        Ru => "[{ts:6.2}] музыка завершена ok={ok}",
        En => "[{ts:6.2}] music done ok={ok}"
    }
    announce_done(ts: f64, ok: u8) {
        Ru => "[{ts:6.2}] объявление завершено ok={ok}, восстанавливаю громкость музыки",
        En => "[{ts:6.2}] announce done ok={ok}, unduck"
    }
    http_tone_done(ts: f64, ok: u8) {
        Ru => "[{ts:6.2}] HTTP MP3 завершён ok={ok}",
        En => "[{ts:6.2}] http mp3 done ok={ok}"
    }
    missing_done(ts: f64, ok: u8) {
        Ru => "[{ts:6.2}] запрос отсутствующего файла завершён ok={ok} (ожидается 0)",
        En => "[{ts:6.2}] missing done ok={ok} (expect 0)"
    }
    https_done(ts: f64, ok: u8) {
        Ru => "[{ts:6.2}] HTTPS завершён ok={ok}",
        En => "[{ts:6.2}] https done ok={ok}"
    }
    usage(command: &str) {
        Ru => "Использование: {command} <music_uri> <announce_file> <http_base> [https_url]",
        En => "usage: {command} <music_uri> <announce_file> <http_base> [https_url]"
    }
    no_cap {
        Ru => "микшер недоступен: без ограничения громкости воспроизведение не запускается",
        En => "mixer unavailable: no volume cap, not playing"
    }
    volume(ts: f64, volume: f32, orig_raw: impl std::fmt::Debug) {
        Ru => "[{ts:6.2}] громкость микшера {volume:.3} raw={orig_raw:?}",
        En => "[{ts:6.2}] mixer volume {volume:.3} raw={orig_raw:?}"
    }
    master_muted {
        Ru => "мастер-громкость выключена (raw 0): воспроизведение не запускается",
        En => "master muted (raw 0): not playing"
    }
    runtime(e: impl std::fmt::Display) {
        Ru => "среда выполнения Tokio: {e}",
        En => "runtime: {e}"
    }
    signal_handlers_failed {
        Ru => "не удалось установить обработчики сигналов, воспроизведение не запускается",
        En => "cannot install signal handlers, not playing"
    }
    set_volume(ts: f64, volume: f32, want: i64) {
        Ru => "[{ts:6.2}] set_volume({volume:.3}): ожидаются values={want},{want}",
        En => "[{ts:6.2}] set_volume({volume:.3}): expect values={want},{want}"
    }
    set_muted(ts: f64) {
        Ru => "[{ts:6.2}] set_muted(true): ожидаются values=0,0",
        En => "[{ts:6.2}] set_muted(true): expect values=0,0"
    }
    set_unmuted(ts: f64, want: i64) {
        Ru => "[{ts:6.2}] set_muted(false): ожидаются values={want},{want}",
        En => "[{ts:6.2}] set_muted(false): expect values={want},{want}"
    }
    hardware_cap_exceeded(raw: impl std::fmt::Debug, cap: i64) {
        Ru => "громкость выше тестового предела ({raw:?} > {cap}), воспроизведение не запускается",
        En => "volume above the test cap ({raw:?} > {cap}), not playing"
    }
    software_cap_exceeded(volume: f32, cap: f32) {
        Ru => "громкость {volume} выше тестового предела ({cap}), воспроизведение не запускается",
        En => "volume {volume} above the test cap ({cap}), not playing"
    }
    signal_exit(ts: f64) {
        Ru => "[{ts:6.2}] получен сигнал: выход",
        En => "[{ts:6.2}] signal: exit"
    }
    exit(ts: f64) {
        Ru => "[{ts:6.2}] выход",
        En => "[{ts:6.2}] exit"
    }
}
