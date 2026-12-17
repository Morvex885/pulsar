pulsar_core::messages! {
    no_segments(path: &str) {
        Ru => "часы: в {path} нет сегментов дисплея", En => "clock: no clock segments under {path}"
    }
    segments_missing(missing: usize, total: usize) {
        Ru => "часы: отсутствуют сегменты ({missing} из {total})", En => "clock: {missing} of {total} segments missing"
    }
    centre_missing(name: &str) {
        Ru => "часы: отсутствует центральный светодиод {name}", En => "clock: missing centre LED {name}"
    }
    dimming_current { Ru => "ток контроллера", En => "chip current" }
    dimming_segments { Ru => "яркость сегментов", En => "segment brightness" }
    opened(segments: usize, colon: usize, dimming: &str) {
        Ru => "часы: сегментов — {segments}, светодиодов двоеточия — {colon}, регулировка — {dimming}",
        En => "clock: {segments} segments, {colon} colon LEDs, {dimming} dimming"
    }
    level(value: i32, user: f32, lux: f32) {
        Ru => "часы: уровень={value} (настройка {user:.2}, освещённость {lux:.1} лк)",
        En => "clock: level={value} (user {user:.2}, lux {lux:.1})"
    }
    unavailable { Ru => "часы недоступны", En => "clock unavailable" }
    light_missing(name: &str) {
        Ru => "датчик освещённости: устройство IIO {name} не найдено", En => "light: iio device {name} not found"
    }
    light_unreadable(path: impl std::fmt::Display) {
        Ru => "датчик освещённости: не удалось прочитать {path}/", En => "light: cannot read {path}/"
    }
    light_open(path: impl std::fmt::Display, lux: f32) {
        Ru => "датчик освещённости: {path}/ ({lux:.2} лк)", En => "light: {path}/ ({lux:.2} lx)"
    }
}
