pulsar_core::messages! {
    ybl_short {
        Ru => "файл слишком короткий",
        En => "file too short",
    }
    ybl_size {
        Ru => "поле размера не совпадает с размером файла",
        En => "size field does not match the file",
    }
    ybl_large {
        Ru => "образ слишком большой",
        En => "image too large",
    }
    ybl_flag {
        Ru => "нет стартового флага Telink",
        En => "no Telink start flag",
    }
    ybl_crc {
        Ru => "CRC-32 не совпадает",
        En => "CRC-32 mismatch",
    }
    ybl_radio {
        Ru => "образ не для этого радиомодуля",
        En => "not an image for this radio",
    }
    ybl_read(path: impl std::fmt::Display) {
        Ru => "не удалось прочитать {path}",
        En => "cannot read {path}",
    }
    failure_radio {
        Ru => "не удалось открыть радиомодуль",
        En => "cannot open the radio",
    }
    failure_deconz {
        Ru => "не удалось открыть порт deCONZ",
        En => "cannot open the deCONZ port",
    }
    failure_rejected(version: u32) {
        Ru => "радиомодуль не принимает прошивку 0x{version:08x}",
        En => "the radio does not take firmware 0x{version:08x}",
    }
    failure_already_rejected(version: u32) {
        Ru => "радиомодуль не принял прошивку 0x{version:08x}; повторной записи не будет",
        En => "the radio did not take firmware 0x{version:08x}; not written again",
    }
    service_failure(why: impl std::fmt::Display) {
        Ru => "zigbee: {why}",
        En => "zigbee: {why}",
    }
    flash_failure(why: impl std::fmt::Display) {
        Ru => "zigbee flash: {why}",
        En => "zigbee flash: {why}",
    }
    flash_open(tty: &str, err: impl std::fmt::Display) {
        Ru => "не удалось открыть {tty}: {err}",
        En => "cannot open {tty}: {err}",
    }
    flash_lines {
        Ru => "не удалось управлять линиями reset/boot радиомодуля",
        En => "cannot drive the radio's reset/boot lines",
    }
    flash_prompt(seen: &str) {
        Ru => "нет приглашения загрузчика (получено «{seen}»)",
        En => "no bootloader prompt (got '{seen}')",
    }
    flash_xmodem {
        Ru => "загрузчик не запустил XMODEM",
        En => "bootloader did not start XMODEM",
    }
    flash_cancel(number: usize) {
        Ru => "загрузчик отменил передачу на блоке {number}",
        En => "bootloader cancelled the transfer at block {number}",
    }
    flash_no_ack(number: usize) {
        Ru => "нет подтверждения для блока {number}",
        En => "block {number} not acknowledged",
    }
    flash_no_eot {
        Ru => "конец передачи не подтверждён",
        En => "end of transfer not acknowledged",
    }
    flash_bootloader(seen: impl std::fmt::Display) {
        Ru => "zigbee flash: загрузчик: {seen}",
        En => "zigbee flash: bootloader: {seen}",
    }
    flash_uploaded(seen: impl std::fmt::Display) {
        Ru => "zigbee flash: загрузка завершена: {seen}",
        En => "zigbee flash: upload done: {seen}",
    }
    flash_thread(e: impl std::fmt::Display) {
        Ru => "zigbee: не удалось запустить поток записи прошивки: {e}",
        En => "zigbee: could not start the firmware writer thread: {e}",
    }
    gateway_family {
        Ru => "шлюза Яндекса",
        En => "Yandex's gateway",
    }
    router_family {
        Ru => "роутера",
        En => "router",
    }
    coordinator_family {
        Ru => "координатора",
        En => "coordinator",
    }
    unknown_family {
        Ru => "неизвестного семейства",
        En => "unknown",
    }
    role_selected(role: &str) {
        Ru => "zigbee: роль {role}",
        En => "zigbee: role {role}",
    }
    radio_firmware(version: u32) {
        Ru => "zigbee: прошивка радиомодуля 0x{version:08x}",
        En => "zigbee: radio firmware 0x{version:08x}",
    }
    radio_keep(version: u32, rejected: u32) {
        Ru => "zigbee: остаётся прошивка 0x{version:08x} (0x{rejected:08x} не принята)",
        En => "zigbee: keeping radio firmware 0x{version:08x} (0x{rejected:08x} was not taken)",
    }
    radio_needs_image(family: &str, role: &str, path: impl std::fmt::Display, version: u32) {
        Ru => "zigbee: установлена прошивка {family}, для роли {role} нужна {path} 0x{version:08x}",
        En => "zigbee: radio runs {family} firmware, the {role} role needs {path} 0x{version:08x}",
    }
    radio_write_image(path: impl std::fmt::Display, version: u32, size: usize) {
        Ru => "zigbee: запись {path} (версия 0x{version:08x}, {size} байт) в радиомодуль",
        En => "zigbee: writing {path} (version 0x{version:08x}, {size} bytes) to the radio",
    }
    radio_written {
        Ru => "zigbee: прошивка записана в радиомодуль",
        En => "zigbee: radio firmware written",
    }
    radio_write_failed(e: impl std::fmt::Display) {
        Ru => "zigbee: не удалось записать прошивку в радиомодуль: {e}",
        En => "zigbee: writing the radio failed: {e}",
    }
    radio_version_timeout {
        Ru => "zigbee: радиомодуль не сообщает версию прошивки",
        En => "zigbee: the radio does not identify its firmware",
    }
    network_erase {
        Ru => "zigbee: удаление сети из радиомодуля",
        En => "zigbee: erasing the network in the radio",
    }
    network_form(channel: u8, pan: u16, update_id: u8) {
        Ru => "zigbee: создание сети на канале {channel}, PAN 0x{pan:04x}, идентификатор обновления {update_id}",
        En => "zigbee: forming a network on channel {channel}, PAN 0x{pan:04x}, update id {update_id}",
    }
    network_move(channel: u8) {
        Ru => "zigbee: перенос сети на канал {channel}",
        En => "zigbee: moving the network to channel {channel}",
    }
    endpoint_refused(ep: u8, status: i32) {
        Ru => "zigbee: радиомодуль отклонил конечную точку {ep} (статус {status})",
        En => "zigbee: the radio refused endpoint {ep} (status {status})",
    }
    network_refused(status: i32) {
        Ru => "zigbee: радиомодуль отказался создать сеть (статус {status})",
        En => "zigbee: the radio refused to form a network (status {status})",
    }
    energy_scan(measured: &str) {
        Ru => "zigbee: сканирование энергии (канал:энергия){measured}",
        En => "zigbee: energy scan (channel:energy){measured}",
    }
    pan_taken(previous: u16, channel: u8, pan: u16) {
        Ru => "zigbee: PAN ID 0x{previous:04x} занят на канале {channel}, сеть получила 0x{pan:04x}",
        En => "zigbee: PAN ID 0x{previous:04x} was taken on channel {channel}, the network got 0x{pan:04x}",
    }
    device_joined(ieee: u64, nwk: u16, status: u8) {
        Ru => "zigbee: устройство {ieee:016x} присоединилось с адресом 0x{nwk:04x} (статус {status})",
        En => "zigbee: device {ieee:016x} joined as 0x{nwk:04x} (status {status})",
    }
    device_left(ieee: u64, suffix: &str) {
        Ru => "zigbee: устройство {ieee:016x} покинуло сеть{suffix}",
        En => "zigbee: device {ieee:016x} left{suffix}",
    }
    join_permitted(seconds: u8) {
        Ru => "zigbee: присоединение разрешено на {seconds} с",
        En => "zigbee: joining permitted for {seconds} s",
    }
    join_closed {
        Ru => "zigbee: присоединение запрещено",
        En => "zigbee: joining closed",
    }
    deconz_bind(port: u16, err: impl std::fmt::Display) {
        Ru => "zigbee: не удалось открыть порт :{port}: {err}",
        En => "zigbee: bind/listen :{port}: {err}",
    }
    deconz_listener(port: u16) {
        Ru => "zigbee: координатор deCONZ слушает :{port}",
        En => "zigbee: deCONZ coordinator on :{port}",
    }
    deconz_accept(err: impl std::fmt::Display) {
        Ru => "zigbee: не удалось принять подключение: {err}",
        En => "zigbee: accept: {err}",
    }
    deconz_replaced {
        Ru => "zigbee: новый клиент заменяет предыдущего",
        En => "zigbee: new client replaces the previous one",
    }
    deconz_connected(addr: impl std::fmt::Display) {
        Ru => "zigbee: клиент {addr} подключился",
        En => "zigbee: client {addr} connected",
    }
    deconz_disconnected {
        Ru => "zigbee: клиент отключился",
        En => "zigbee: client disconnected",
    }
    deconz_not_reading {
        Ru => "zigbee: клиент не читает данные, соединение закрывается",
        En => "zigbee: client not reading, dropping it",
    }
    deconz_unknown_command(cmd: u8) {
        Ru => "zigbee: команда deCONZ 0x{cmd:02x} не поддерживается",
        En => "zigbee: deCONZ command 0x{cmd:02x} not supported",
    }
    deconz_radio_restarting {
        Ru => "zigbee: радиомодуль перезапускается, соединение с клиентом закрывается",
        En => "zigbee: radio restarting, dropping the client",
    }
    deconz_form_failed {
        Ru => "zigbee: радиомодуль не смог создать сеть",
        En => "zigbee: the radio failed to form the network",
    }
    link_open(tty: &str, err: impl std::fmt::Display) {
        Ru => "zigbee: не удалось открыть {tty}: {err}",
        En => "zigbee: open {tty}: {err}",
    }
    link_configure(tty: &str, err: impl std::fmt::Display) {
        Ru => "zigbee: не удалось настроить {tty}: {err}",
        En => "zigbee: configure {tty}: {err}",
    }
    link_reset_lines(reset: &str, boot: &str) {
        Ru => "zigbee: не удалось управлять {reset} / {boot}, сброс радиомодуля не выполнен",
        En => "zigbee: cannot drive {reset} / {boot}, radio not reset",
    }
    link_read_stopped(tty: &str, why: &str) {
        Ru => "zigbee: чтение {tty}: {why}; чтение из радиомодуля остановлено",
        En => "zigbee: read {tty}: {why}; no more input from the radio",
    }
    link_no_frame(ty: u16) {
        Ru => "zigbee: радиомодуль не прислал 0x{ty:04x}",
        En => "zigbee: no 0x{ty:04x} from the radio",
    }
    link_no_boot {
        Ru => "zigbee: нет сигнала о запуске радиомодуля, работа продолжается",
        En => "zigbee: no boot indication from the radio, continuing",
    }
    link_no_ack(ty: u16) {
        Ru => "zigbee: нет подтверждения кадра 0x{ty:04x}",
        En => "zigbee: no ACK for frame 0x{ty:04x}",
    }
    link_no_answer {
        Ru => "zigbee: радиомодуль не отвечает, выполняется сброс",
        En => "zigbee: radio not answering, resetting it",
    }
    link_rejected(ty: u16, status: u8) {
        Ru => "zigbee: радиомодуль отклонил кадр 0x{ty:04x}: статус 0x{status:02x}",
        En => "zigbee: radio rejected frame 0x{ty:04x}: status 0x{status:02x}",
    }
    link_booted {
        Ru => "zigbee: приложение радиомодуля запущено",
        En => "zigbee: radio application started",
    }
    router_joining {
        Ru => "zigbee router: присоединение к сети",
        En => "zigbee router: joining",
    }
    router_leaving {
        Ru => "zigbee router: выход из сети",
        En => "zigbee router: leaving the network",
    }
    router_joined(pan: u16, nwk: u16) {
        Ru => "zigbee router: присоединился к PAN 0x{pan:04x} с адресом 0x{nwk:04x}",
        En => "zigbee router: joined PAN 0x{pan:04x} as 0x{nwk:04x}",
    }
    router_left {
        Ru => "zigbee router: вышел из сети",
        En => "zigbee router: left the network",
    }
    router_join_error(why: impl std::fmt::Display) {
        Ru => "zigbee router: {why}",
        En => "zigbee router: {why}",
    }
    device_rejoining {
        Ru => " (присоединяется повторно)",
        En => " (rejoining)",
    }
    network_formed {
        Ru => "в своей сети",
        En => "on its network",
    }
    network_forming {
        Ru => "создаёт сеть",
        En => "forming a network",
    }
    network_absent {
        Ru => "без сети",
        En => "has no network",
    }
    network_state(what: &str, pan: u16, channel: u8, status: u8) {
        Ru => "zigbee: радиомодуль {what}, PAN 0x{pan:04x}, канал {channel} (статус {status})",
        En => "zigbee: radio {what}, PAN 0x{pan:04x}, channel {channel} (status {status})",
    }
    link_hung_up {
        Ru => "соединение разорвано",
        En => "hung up",
    }
    open_network_missing {
        Ru => "нет открытой сети (разрешите присоединяться на координаторе)",
        En => "no open network found (allow joining on the coordinator)",
    }
    key_exchange_failed {
        Ru => "обмен ключами с центром доверия не удался",
        En => "trust center key exchange failed",
    }
    join_failed(bdb_status: u8) {
        Ru => "присоединение не удалось (статус BDB {bdb_status})",
        En => "join failed (BDB status {bdb_status})",
    }
}
