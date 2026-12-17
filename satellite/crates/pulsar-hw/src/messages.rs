pulsar_core::messages! {
    input_open(path: &str, err: impl std::fmt::Display) {
        Ru => "ввод: открытие {path}: {err}", En => "input: open {path}: {err}"
    }
    input_missing(names: impl std::fmt::Debug) {
        Ru => "ввод: нет доступных устройств среди {names:?}", En => "input: no usable device among {names:?}"
    }
    input_device(name: &str, path: &str) {
        Ru => "ввод: \"{name}\" -> {path}", En => "input: \"{name}\" -> {path}"
    }
    input_poll_path(path: &str, err: impl std::fmt::Display) {
        Ru => "ввод: ожидание событий {path}: {err}", En => "input: poll {path}: {err}"
    }
    gpio_not_input(gpio: u32, direction: &str) {
        Ru => "ввод: gpio{gpio} не настроен на ввод ('{direction}'), переключатель микрофона недоступен",
        En => "input: gpio{gpio} is not an input ('{direction}'), no mute switch"
    }
    gpio_mute(gpio: u32) {
        Ru => "ввод: переключатель микрофона на gpio{gpio}", En => "input: mute switch on gpio{gpio}"
    }
    gpio_open(path: &str, err: impl std::fmt::Display) {
        Ru => "ввод: {path}: {err}", En => "input: {path}: {err}"
    }
    action { Ru => "действие", En => "action" }
    volume_up { Ru => "громче", En => "volume up" }
    volume_down { Ru => "тише", En => "volume down" }
    long_press { Ru => "долгое нажатие", En => "long" }
    short_press { Ru => "короткое нажатие", En => "short" }
    button(name: &str, press: &str) {
        Ru => "ввод: {press}: {name}", En => "input: {name} {press}"
    }
    ignored_touch(held: i64) {
        Ru => "ввод: касание кнопки действия проигнорировано (длительность {held} мс)",
        En => "input: action touch ignored (held {held} ms)"
    }
    unhandled_key(code: u16, value: i32) {
        Ru => "ввод: необработанная кнопка {code}={value}", En => "input: unhandled key {code}={value}"
    }
    action_stuck(seconds: u64) {
        Ru => "ввод: кнопка действия удерживается > {seconds} с, считаем её отпущенной",
        En => "input: action key held > {seconds} s, assuming released"
    }
    volume_stuck(seconds: u64) {
        Ru => "ввод: кнопка громкости удерживается > {seconds} с, считаем её отпущенной",
        En => "input: volume key held > {seconds} s, assuming released"
    }
    hardware_mute_on { Ru => "ввод: микрофоны аппаратно отключены", En => "input: hardware mute on" }
    hardware_mute_off { Ru => "ввод: микрофоны аппаратно включены", En => "input: hardware mute off" }
    input_ioctl(call: &str, err: impl std::fmt::Display) {
        Ru => "ввод: {call}: {err}", En => "input: {call}: {err}"
    }
    input_dropped(fd: std::os::fd::RawFd) {
        Ru => "ввод: потеря событий на fd {fd}, запрашиваем состояние заново",
        En => "input: events dropped on fd {fd}, resyncing"
    }
    mute_button { Ru => "ввод: кнопка отключения микрофона", En => "input: mute button" }
    read_gpio(gpio: u32, err: impl std::fmt::Display) {
        Ru => "ввод: чтение gpio{gpio}: {err}", En => "input: read gpio{gpio}: {err}"
    }
    input_poll(err: impl std::fmt::Display) {
        Ru => "ввод: ожидание событий: {err}", En => "input: poll: {err}"
    }
    input_read(err: impl std::fmt::Display) {
        Ru => "ввод: чтение событий: {err}", En => "input: read: {err}"
    }
    panel_led_outside_volume { Ru => "светодиод контура вне столбцов громкости", En => "outline LED is outside the volume columns" }
    case_color(stem: &str) {
        Ru => "светодиоды: цвет корпуса {stem}", En => "leds: case colour {stem}"
    }
    case_color_unreadable(stem: &str) {
        Ru => "светодиоды: не удалось прочитать профиль цвета корпуса {stem}", En => "leds: case colour {stem} unreadable"
    }
    leds_i2c(count: usize, dev: &str, addr: u16) {
        Ru => "светодиоды: управление кольцом ({count}) через I²C {dev}@0x{addr:02x}",
        En => "leds: driving {count} ring LEDs via i2c {dev}@0x{addr:02x}"
    }
    leds_framebuffer(ring: usize, logo: usize) {
        Ru => "светодиоды: управление кольцом ({ring}) и логотипом ({logo}) через фреймбуфер",
        En => "leds: driving {ring} ring + {logo} logo LEDs via framebuffer"
    }
    leds_sysfs(ring: usize, logo: usize) {
        Ru => "светодиоды: управление кольцом ({ring}) и логотипом ({logo}) через яркость в sysfs",
        En => "leds: driving {ring} ring + {logo} logo LEDs via sysfs brightness"
    }
    leds_unavailable { Ru => "светодиоды недоступны", En => "LEDs unavailable" }
    ring_fb { Ru => "во фреймбуфер кольца", En => "ring fb" }
    logo_fb { Ru => "во фреймбуфер логотипа", En => "logo fb" }
    i2c_write_target { Ru => "по I²C", En => "i2c" }
    leds_write(what: &str, err: impl std::fmt::Display, suppressed: u32) {
        Ru => "светодиоды: запись {what}: {err} (пропущено похожих ошибок: {suppressed})",
        En => "leds: {what} write: {err} ({suppressed} similar suppressed)"
    }
    leds_trigger(trigger: &str, device: &str) {
        Ru => "светодиоды: триггер {trigger} не активен на {device}", En => "leds: trigger {trigger} not active on {device}"
    }
    leds_fb_name(device: &str, name: &str, expected: &str) {
        Ru => "светодиоды: имя {device} — '{name}', ожидалось '{expected}'", En => "leds: {device} is '{name}', expected '{expected}'"
    }
    leds_open(device: &str, err: impl std::fmt::Display) {
        Ru => "светодиоды: открытие {device}: {err}", En => "leds: open {device}: {err}"
    }
    leds_i2c_layout(ring: usize, logo: usize) {
        Ru => "светодиоды: для I²C нужно кольцо из 6 светодиодов без логотипа ({ring} + {logo})",
        En => "leds: i2c backend expects 6 ring LEDs and no logo ({ring} + {logo})"
    }
    leds_i2c_init(device: &str, addr: u16, err: impl std::fmt::Display) {
        Ru => "светодиоды: инициализация {device}@0x{addr:02x}: {err}", En => "leds: init {device}@0x{addr:02x}: {err}"
    }
    leds_cannot_open(path: &str) {
        Ru => "светодиоды: не удалось открыть {path}", En => "leds: cannot open {path}"
    }
    speaker { Ru => "динамик", En => "speaker" }
    leds_music_source(source: &str) {
        Ru => "светодиоды: источник музыки — {source}", En => "leds: music source {source}"
    }
}
