pulsar_core::messages! {
    gst_symbol(symbol: impl std::fmt::Display) {
        Ru => "player: отсутствует символ {symbol}",
        En => "player: missing symbol {symbol}"
    }
    gst_dlopen(library: &str, e: impl std::fmt::Display) {
        Ru => "player: ошибка dlopen для {library}: {e}",
        En => "player: dlopen {library}: {e}"
    }
    gst_init_failed(err: impl std::fmt::Display) {
        Ru => "player: сбой gst_init_check: {err}",
        En => "player: gst_init_check failed: {err}"
    }
    gst_missing_plugin(p: &str) {
        Ru => "player: плагин {p} отсутствует",
        En => "player: plugin {p} not present"
    }
    gst_initialized(regs: impl std::fmt::Display) {
        Ru => "player: GStreamer инициализирован, число зарегистрированных плагинов: {regs}",
        En => "player: gstreamer initialised, {regs} plugins registered"
    }
    gst_create_playbin(err: impl std::fmt::Display) {
        Ru => "player: не удалось создать playbin: {err}",
        En => "player: cannot create playbin: {err}"
    }
    gst_playbin_warning(err: impl std::fmt::Display) {
        Ru => "player: предупреждение playbin: {err}",
        En => "player: playbin: {err}"
    }
    mixer_software {
        Ru => "mixer: программная громкость",
        En => "mixer: software volume"
    }
    mixer_open(err: impl std::fmt::Display) {
        Ru => "mixer: ошибка snd_ctl_open для hw:0: {err}",
        En => "mixer: snd_ctl_open hw:0: {err}"
    }
    mixer_missing_control(control: &str) {
        Ru => "mixer: регулятор «{control}» не найден",
        En => "mixer: control '{control}' not found"
    }
    mixer_master(raw: i64, volume: f32) {
        Ru => "mixer: мастер raw={raw} → громкость {volume:.2}",
        En => "mixer: master raw={raw} -> volume {volume:.2}"
    }
    mixer_write(raw: i64, err: impl std::fmt::Display) {
        Ru => "mixer: ошибка записи raw={raw}: {err}",
        En => "mixer: write {raw}: {err}"
    }
    mixer_volume(volume: f32, muted: i32, raw: i64) {
        Ru => "mixer: громкость {volume:.2}, muted={muted} → raw {raw}",
        En => "mixer: volume {volume:.2} muted={muted} -> raw {raw}"
    }
    announce_thread(e: impl std::fmt::Display) {
        Ru => "player: поток вывода объявлений: {e}",
        En => "player: announce output thread: {e}"
    }
    announce_socketpair(e: impl std::fmt::Display) {
        Ru => "player: не удалось создать пару сокетов для объявлений: {e}",
        En => "player: announce socketpair: {e}"
    }
    announce_socket(e: impl std::fmt::Display) {
        Ru => "player: сокет объявлений: {e}",
        En => "player: announce socket: {e}"
    }
    announce_reader_thread(e: impl std::fmt::Display) {
        Ru => "player: поток чтения объявлений: {e}",
        En => "player: announce reader thread: {e}"
    }
    announce_read(e: impl std::fmt::Display) {
        Ru => "player: ошибка чтения объявления: {e}",
        En => "player: announce read: {e}"
    }
    announce_panicked {
        Ru => "player: паника в потоке вывода объявлений",
        En => "player: announce output thread panicked"
    }
    announce_closed {
        Ru => "player: вывод объявлений закрыт",
        En => "player: announce output closed"
    }
    announce_stalled {
        Ru => "player: вывод объявлений остановился, снова заполняю буфер",
        En => "player: announce output stalled, priming again"
    }
    announce_timeout {
        Ru => "player: истекло время ожидания завершения вывода объявления",
        En => "player: announce output play-out timed out"
    }
    announce_open_failed(pcm: &str, step: &str, err: impl std::fmt::Display) {
        Ru => "player: ошибка {step} для устройства объявлений «{pcm}»: {err}",
        En => "player: announce output '{pcm}' {step} failed: {err}"
    }
    announce_open(pcm: &str, period: impl std::fmt::Display, buffer: impl std::fmt::Display) {
        Ru => "player: устройство объявлений «{pcm}» открыто (период {period}, буфер {buffer} кадров)",
        En => "player: announce output '{pcm}' open (period {period}, buffer {buffer} frames)"
    }
    announce_error(err: impl std::fmt::Display) {
        Ru => "player: ошибка вывода объявления: {err}",
        En => "player: announce output error {err}"
    }
    player_state(ch: usize, prev: &str, state: &str) {
        Ru => "player: ch{ch} {prev} → {state}",
        En => "player: ch{ch} {prev} -> {state}"
    }
    play(ch: usize, index: usize, total: usize, uri: impl std::fmt::Display) {
        Ru => "player: ch{ch} воспроизвожу [{index}/{total}] {uri}",
        En => "player: ch{ch} play [{index}/{total}] {uri}"
    }
    no_output(ch: usize, uri: impl std::fmt::Display) {
        Ru => "player: ch{ch} нет выхода для {uri}",
        En => "player: ch{ch} no output for {uri}"
    }
    set_state_failed(ch: usize, uri: impl std::fmt::Display) {
        Ru => "player: ch{ch} сбой set_state для {uri}",
        En => "player: ch{ch} set_state failed for {uri}"
    }
    network_retry(ch: usize, retries: impl std::fmt::Display, limit: impl std::fmt::Display, delay: impl std::fmt::Display) {
        Ru => "player: ch{ch} сбой сети, попытка {retries}/{limit} через {delay} мс",
        En => "player: ch{ch} network failure, retry {retries}/{limit} in {delay} ms"
    }
    eos(i: usize) {
        Ru => "player: ch{i} конец потока (EOS)",
        En => "player: ch{i} EOS"
    }
    player_error(i: usize, message: &str, debug: &str) {
        Ru => "player: ch{i} ошибка: {message} ({debug})",
        En => "player: ch{i} error: {message} ({debug})"
    }
    player_warning(i: usize, message: impl std::fmt::Display) {
        Ru => "player: ch{i} предупреждение: {message}",
        En => "player: ch{i} warning: {message}"
    }
    buffering(i: usize, pct: impl std::fmt::Display) {
        Ru => "player: ch{i} буферизация {pct}%",
        En => "player: ch{i} buffering {pct}%"
    }
    seek(i: usize, outcome: &str, pos: i64) {
        Ru => "player: ch{i} {outcome}, позиция {pos} мс",
        En => "player: ch{i} {outcome} at {pos} ms"
    }
    resumed {
        Ru => "воспроизведение продолжено",
        En => "resumed"
    }
    restarted {
        Ru => "не удалось перейти к позиции, воспроизведение начато заново",
        En => "cannot seek, restarted"
    }
    played_out(ch: usize) {
        Ru => "player: ch{ch} вывод завершён",
        En => "player: ch{ch} played out"
    }
    stop(ch: usize) {
        Ru => "player: ch{ch} остановка",
        En => "player: ch{ch} stop"
    }
    no_sink(ch: usize) {
        Ru => "player: ch{ch} нет приёмника вывода",
        En => "player: ch{ch} has no output sink"
    }
    glib_panicked {
        Ru => "player: паника в потоке GLib",
        En => "player: GLib thread panicked"
    }
    player_already_started {
        Ru => "player: уже запущен, допускается один проигрыватель на процесс",
        En => "player: already started, one player per process"
    }
    player_thread(e: impl std::fmt::Display) {
        Ru => "player: ошибка запуска потока: {e}",
        En => "player: thread: {e}"
    }
    player_init_failed {
        Ru => "не удалось инициализировать проигрыватель",
        En => "player init failed"
    }
}
