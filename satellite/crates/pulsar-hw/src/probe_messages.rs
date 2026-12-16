pulsar_core::messages! {
    usage {
        Ru => "Использование: hw_probe leds [state_ms=2000] | input [seconds=15] | clock [state_ms=2000] | light [seconds=10] | all [input_seconds=15] [state_ms=2000]",
        En => "usage: hw_probe leds [state_ms=2000] | input [seconds=15] | clock [state_ms=2000] | light [seconds=10] | all [input_seconds=15] [state_ms=2000]"
    }
    runtime(err: impl std::fmt::Display) {
        Ru => "не удалось запустить среду Tokio: {err}", En => "tokio runtime: {err}"
    }
    i2c_no_read { Ru => "I²C (обратное чтение недоступно)", En => "i2c (no read-back)" }
    no_sysfs { Ru => "нет светодиодов в sysfs", En => "no sysfs LEDs" }
    check_i2c(what: &str) {
        Ru => "   проверка {what}: кольцо I²C нельзя прочитать, SKIP", En => "   check {what}: I²C ring has no read-back, SKIP"
    }
    fb_skipped_sysfs { Ru => "фреймбуфер не проверен (вывод через sysfs)", En => "fb not checked (sysfs output)" }
    fb_skipped_no_sysfs { Ru => "фреймбуфер не проверен (нет светодиодов в sysfs)", En => "fb not checked (no sysfs LEDs)" }
    fb_ok { Ru => "фреймбуфер в норме", En => "fb ok" }
    fb_diff(pixels: impl std::fmt::Debug) {
        Ru => "фреймбуфер отличается: {pixels:?}", En => "fb differs: {pixels:?}"
    }
    fb_unreadable { Ru => "фреймбуфер недоступен для чтения", En => "fb not readable" }
    no_sysfs_values { Ru => " (нет светодиодов в sysfs)", En => " (no sysfs LEDs)" }
    check_strip(what: impl std::fmt::Display, fb: impl std::fmt::Display, fb_state: &str, want: impl std::fmt::Display, got: &str, result: &str) {
        Ru => "   проверка {what}: fb {fb} {fb_state}; sysfs: ожидалось {want}, получено{got}: {result}",
        En => "   check {what}: fb {fb} {fb_state}; sysfs want {want} got{got}: {result}"
    }
    fb_unknown_format(path: &str) {
        Ru => "{path}: неизвестный формат пикселей, замер записи пропущен",
        En => "{path}: unknown pixel format, skipping write benchmark"
    }
    fb_short_write(path: &str, actual: usize, total: usize) {
        Ru => "{path}: неполная запись кадра ({actual}/{total})", En => "{path}: short frame write ({actual}/{total})"
    }
    fb_write_failed(path: &str, err: impl std::fmt::Display) {
        Ru => "{path}: ошибка записи кадра: {err}", En => "{path}: frame write failed: {err}"
    }
    fb_rate(path: &str, millis: u128) {
        Ru => "{path}: 100 записей кадра за {millis} мс", En => "{path}: 100 frame writes in {millis} ms"
    }
    idle_during_error { Ru => "запрос IDLE во время ERROR (погаснет после окончания)", En => "IDLE requested during ERROR (off once it ends)" }
    idle_muted { Ru => "IDLE, микрофоны отключены", En => "IDLE, mic muted" }
    unmuted { Ru => "микрофоны включены", En => "mic unmuted" }
    user_effect(effect: &str) { Ru => "IDLE, эффект {effect}", En => "IDLE user {effect}" }
    solid_red { Ru => "сплошной красный, максимальная яркость", En => "solid red, full brightness" }
    led_show(effect: &str) { Ru => "led_show {effect}, зелёный, 3 с", En => "led_show {effect} green 3 s" }
    volume_light_off { Ru => "show_volume 0.2 (подсветка выключена)", En => "show_volume 0.2 (user light off)" }
    music(style: &str) { Ru => "музыка: {style}", En => "music {style}" }
    solid_white(color: &str) { Ru => "сплошной белый, цвет корпуса {color}", En => "solid white, case colour {color}" }
    led_reset { Ru => "музыка и подсветка выключены, цвет корпуса сброшен", En => "music off, light off, no case colour" }
    led_timer { Ru => "таймер запущен (15 с)", En => "timer started (15 s)" }
    countdown_muted { Ru => "микрофоны отключены во время отсчёта", En => "mic muted during the countdown" }
    countdown_unmuted { Ru => "микрофоны включены во время отсчёта", En => "mic unmuted during the countdown" }
    exit(stopped: bool) { Ru => "== выход (акторы остановлены: {stopped})", En => "== exit (actors stopped: {stopped})" }
    off_after_exit { Ru => "выключено после выхода", En => "off after exit" }
    monitor_input(seconds: u64) {
        Ru => "== проверка ввода в течение {seconds} с (нажимайте кнопки и переключайте микрофоны)",
        En => "== monitoring input for {seconds} s (press buttons, toggle mute)"
    }
    check_masks(what: &str, masks: &str, result: &str) {
        Ru => "   проверка {what}: [{masks}] {result}", En => "   check {what}: [{masks}] {result}"
    }
    time_utc { Ru => "время (UTC)", En => "time (UTC)" }
    time_tz { Ru => "время (задан TZ, только минуты)", En => "time (TZ set, minutes only)" }
    dark { Ru => "дисплей погас", En => "dark" }
    code { Ru => "код", En => "code" }
    clock_current(values: impl std::fmt::Debug) { Ru => "ток {values:?}", En => "current {values:?}" }
    lit_segments(values: impl std::fmt::Debug) { Ru => "горящие сегменты {values:?}", En => "lit segments {values:?}" }
    check_level(want: i32, got: impl std::fmt::Display, result: &str) {
        Ru => "   проверка уровня {want}: {got} {result}", En => "   check level {want}: {got} {result}"
    }
    clock_time { Ru => "часы: время", En => "clock time" }
    clock_first_level { Ru => "часы: начальная яркость", En => "clock level at start" }
    clock_set_timer { Ru => "часы: set_timer 125 с", En => "clock set_timer 125 s" }
    clock_timer_cleared { Ru => "часы: таймер сброшен, яркость 1.0, освещённость 0 лк", En => "clock timer cleared, brightness 1.0 lux 0" }
    clock_lux(lux: u32) { Ru => "часы: освещённость {lux} лк", En => "clock lux {lux}" }
    clock_state(state: &str) { Ru => "часы: {state}", En => "clock {state}" }
    clock_voice_off { Ru => "часы: голосовая индикация выключена", En => "clock voice indication off" }
    clock_updating { Ru => "часы: обновление", En => "clock updating" }
    clock_update_done { Ru => "часы: обновление завершено", En => "clock update done" }
    clock_text { Ru => "часы: текст 1234", En => "clock text 1234" }
    clock_face { Ru => "часы: лицо Smiley", En => "clock face Smiley" }
    clock_face_cleared { Ru => "часы: лицо сброшено, код 123456", En => "clock face cleared, code 123456" }
    clock_code_cleared { Ru => "часы: код сброшен", En => "clock code cleared" }
    clock_music(style: &str) { Ru => "часы: музыка {style}", En => "clock music {style}" }
    clock_disabled { Ru => "часы выключены", En => "clock disabled" }
    clock_enabled { Ru => "часы включены, в покое погашены", En => "clock enabled, idle off" }
    clock_current_restored(first: &str, second: &str) {
        Ru => "ток контроллеров часов восстановлен: {first}/{second}", En => "restored clock current {first}/{second}"
    }
    light_failed(err: impl std::fmt::Display) {
        Ru => "датчик освещённости недоступен: {err}", En => "light: {err}"
    }
    monitor_light(seconds: u64) {
        Ru => "== проверка освещённости в течение {seconds} с", En => "== monitoring lux for {seconds} s"
    }
    monitor_input_light(seconds: u64) {
        Ru => "== проверка ввода и освещённости в течение {seconds} с (нажимайте кнопки и переключайте микрофоны)",
        En => "== monitoring input/lux for {seconds} s (press buttons, toggle mute)"
    }
}
