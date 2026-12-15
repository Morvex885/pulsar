pulsar_core::messages! {
    no_radio {
        Ru => "в этой модели нет радиомодуля Zigbee",
        En => "no Zigbee radio on this model",
    }
    usage {
        Ru => "Использование: zigbee_probe [порт] | info | flash <image.ybl>",
        En => "usage: zigbee_probe [port] | info | flash <image.ybl>",
    }
     frame_received(src: impl std::fmt::Display, dst: impl std::fmt::Display, profile: u16, cluster: u16, size: usize, signal: impl std::fmt::Display) {
         Ru => "приём {src} -> {dst} профиль 0x{profile:04x} кластер 0x{cluster:04x} {size} байт {signal}",
         En => "rx {src} -> {dst} profile 0x{profile:04x} cluster 0x{cluster:04x} {size} bytes {signal}",
    }
    frame_sent(handle: u32, status: u8) {
        Ru => "отправлено {handle:08x}: статус 0x{status:02x}",
        En => "sent {handle:08x}: status 0x{status:02x}",
    }
    network_changed(ready: u8, formed: u8, pan: u16, channel: u8, ieee: u64) {
        Ru => "готовность {ready}, сеть создана {formed}, PAN 0x{pan:04x}, канал {channel}, IEEE {ieee:016x}",
        En => "ready {ready} formed {formed} PAN 0x{pan:04x} channel {channel} IEEE {ieee:016x}",
    }
    runtime(e: impl std::fmt::Display) {
        Ru => "среда выполнения Tokio: {e}",
        En => "tokio runtime: {e}",
    }
    version_timeout {
        Ru => "радиомодуль не сообщает версию прошивки",
        En => "the radio does not identify its firmware",
    }
    writing(path: impl std::fmt::Display, version: u32) {
        Ru => "запись {path} (версия 0x{version:08x})",
        En => "writing {path} (version 0x{version:08x})",
    }
    group {
        Ru => "группа ",
        En => "group ",
    }
}
