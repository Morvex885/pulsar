use std::fmt::Display;

pulsar_core::messages! {
    listening(port: u16, name: &str) { Ru => "api: порт {port} открыт под именем '{name}'", En => "api: listening on :{port} as '{name}'" }
    socket(err: impl Display) { Ru => "api: ошибка сокета: {err}", En => "api: socket: {err}" }
    bind_listen(port: u16, err: impl Display) { Ru => "api: не удалось открыть порт {port}: {err}", En => "api: bind/listen :{port}: {err}" }
    bound_address(err: impl Display) { Ru => "api: не удалось узнать локальный адрес: {err}", En => "api: bound address: {err}" }
    noise_frame_too_large(msg_type: u32, len: usize) { Ru => "api: сообщение {msg_type} слишком велико для кадра Noise ({len} байт)", En => "api: message {msg_type} too large for a Noise frame ({len} bytes)" }
    noise_encrypt_failed { Ru => "api: не удалось зашифровать кадр Noise", En => "api: noise encrypt failed" }
    accept(err: impl Display) { Ru => "api: не удалось принять подключение: {err}", En => "api: accept: {err}" }
    connection(peer: &str) { Ru => "api: подключение от {peer}", En => "api: connection from {peer}" }
    client_disconnected(peer: &str, why: &str) { Ru => "api: {peer} отключён ({why})", En => "api: {peer} disconnected ({why})" }
    client_dropped(peer: &str, why: &str) { Ru => "api: подключение от {peer} сброшено ({why})", En => "api: {peer} dropped ({why})" }
    superseded { Ru => "поступили более новые подключения", En => "superseded by newer connections" }
    replaced { Ru => "заменено новым подключением", En => "replaced by a new connection" }
    closed_by_peer { Ru => "клиент закрыл подключение", En => "connection closed by peer" }
    bad_frame_preamble { Ru => "неверное начало кадра", En => "bad frame preamble" }
    malformed_frame_header { Ru => "неверный заголовок кадра", En => "malformed frame header" }
    frame_too_large { Ru => "слишком большой кадр", En => "frame too large" }
    noise_setup(err: impl Display) { Ru => "api: не удалось настроить Noise ({err})", En => "api: noise setup failed ({err})" }
    noise_setup_failed { Ru => "не удалось настроить Noise", En => "noise setup failed" }
    noise_split_failed { Ru => "не удалось перейти к обмену данными Noise", En => "noise split failed" }
    noise_decrypt_failed { Ru => "не удалось расшифровать кадр Noise", En => "noise decrypt failed" }
    noise_message_short { Ru => "слишком короткое сообщение Noise", En => "short noise message" }
    noise_message_length { Ru => "неверная длина сообщения Noise", En => "bad noise message length" }
    noise_rejected(peer: &str, reason: &str) { Ru => "api: подключение от {peer} отклонено: {reason}", En => "api: {peer} rejected: {reason}" }
    noise_bad_indicator { Ru => "неверный байт-индикатор", En => "Bad indicator byte" }
    noise_bad_handshake_length { Ru => "неверная длина пакета рукопожатия", En => "Bad handshake packet len" }
    noise_empty_handshake { Ru => "пустое сообщение рукопожатия", En => "Empty handshake message" }
    noise_bad_handshake_status { Ru => "неверный байт состояния рукопожатия", En => "Bad handshake error byte" }
    noise_handshake_mac_failure { Ru => "неверный код аутентификации рукопожатия", En => "Handshake MAC failure" }
    noise_handshake_error { Ru => "ошибка рукопожатия", En => "Handshake error" }
    noise_wrong_key(peer: &str) { Ru => "api: {peer}: сбой рукопожатия Noise: неверный ключ шифрования", En => "api: {peer} noise handshake failed: wrong encryption key" }
    noise_protocol_error(peer: &str) { Ru => "api: {peer}: сбой рукопожатия Noise: ошибка протокола", En => "api: {peer} noise handshake failed: protocol error" }
    noise_device_key(peer: &str) { Ru => "api: {peer}: шифрованное подключение (ключ устройства)", En => "api: {peer} encrypted session (device key)" }
    noise_provisioning_key(peer: &str) { Ru => "api: {peer}: шифрованное подключение (ключ первичной настройки)", En => "api: {peer} encrypted session (provisioning key)" }
    voice_owner_moved(from: &str, to: &str) { Ru => "api: голосовой ассистент передан от {from} клиенту {to}", En => "api: voice assistant moves from {from} to {to}" }
    voice_owner(peer: &str) { Ru => "api: голосовой ассистент обслуживает {peer}", En => "api: voice assistant served by {peer}" }
    recv(err: impl Display) { Ru => "api: ошибка чтения: {err}", En => "api: recv: {err}" }
    send_zero { Ru => "api: отправлено 0 байт", En => "api: send: 0 bytes" }
    send(err: impl Display) { Ru => "api: ошибка отправки: {err}", En => "api: send: {err}" }
    write_error { Ru => "ошибка записи", En => "write error" }
    client_not_reading { Ru => "клиент не читает данные", En => "client not reading" }
    disconnect_requested { Ru => "запрошено отключение", En => "disconnect requested" }
    disconnect_acknowledged { Ru => "отключение подтверждено", En => "disconnect acknowledged" }
    no_hello { Ru => "клиент не представился", En => "no hello" }
    keepalive_timeout { Ru => "не получен ответ на проверку подключения", En => "keepalive timeout" }
    key_changed { Ru => "ключ шифрования изменён", En => "encryption key changed" }
    key_changed_disconnect { Ru => "api: ключ шифрования изменён, все клиенты будут отключены", En => "api: encryption key changed, disconnecting all clients" }
    before_hello(msg_type: u32) { Ru => "api: сообщение {msg_type} до приветствия", En => "api: message {msg_type} before hello" }
    protocol_violation { Ru => "нарушение протокола", En => "protocol violation" }
    hello(name: &str, major: u32, minor: u32, peer: &str) { Ru => "api: приветствие от '{name}' (api {major}.{minor}), адрес {peer}", En => "api: hello from '{name}' (api {major}.{minor}) at {peer}" }
    log_subscription(peer: &str, level: u32) { Ru => "api: {peer} подписался на журнал, уровень {level}", En => "api: {peer} log subscription, level {level}" }
    time(epoch: u32, tz: &str) { Ru => "api: время от HA: epoch={epoch} tz='{tz}'", En => "api: time from HA: epoch={epoch} tz='{tz}'" }
    voice_subscribed(peer: &str, flags: u32) { Ru => "api: {peer} подписался на голосовой ассистент (flags={flags})", En => "api: {peer} voice assistant subscribed (flags={flags})" }
    voice_unsubscribed(peer: &str, flags: u32) { Ru => "api: {peer} отписался от голосового ассистента (flags={flags})", En => "api: {peer} voice assistant unsubscribed (flags={flags})" }
    voice_pipeline_failed { Ru => "api: HA не удалось запустить голосовой конвейер", En => "api: HA failed to start the voice pipeline" }
    voice_pipeline_started(via: &str) { Ru => "api: голосовой конвейер запущен (звук через {via})", En => "api: voice pipeline started ({via} audio)" }
    malformed_payload(msg_type: u32) { Ru => "api: неверные данные в сообщении {msg_type}", En => "api: malformed payload in message {msg_type}" }
    voice_no_subscriber { Ru => "api: запуск голосового запроса без подписанного клиента", En => "api: voice_request_start without a subscribed client" }
    voice_backlog { Ru => "api: накопились неотправленные данные, голосовой конвейер остановлен", En => "api: network backlog, ending the voice pipeline" }
    key_read(path: impl Display, err: impl Display) { Ru => "api: не удалось прочитать {path}: {err}; до устранения ошибки клиенты не смогут подключиться", En => "api: cannot read {path}: {err}; no client can connect until it is fixed" }
    key_missing(path: impl Display) { Ru => "api: ключа шифрования нет ({path}), API без шифрования", En => "api: no encryption key ({path}), plaintext API" }
    key_invalid(path: impl Display) { Ru => "api: в {path} не 32 байта в кодировке base64; до устранения ошибки клиенты не смогут подключиться", En => "api: {path} is not base64 of 32 bytes; no client can connect until it is fixed" }
    key_enabled { Ru => "api: шифрование Noise включено", En => "api: Noise encryption enabled" }
    random_failed { Ru => "api: сбой getrandom; все клиенты будут отклонены", En => "api: getrandom failed; rejecting every client" }
    key_remove(path: impl Display, err: impl Display) { Ru => "api: не удалось удалить {path}: {err}", En => "api: cannot remove {path}: {err}" }
    key_cleared { Ru => "api: клиент удалил ключ шифрования", En => "api: encryption key cleared by client" }
    key_rejected { Ru => "api: ключ шифрования отклонён (нужно 32 байта в base64, не все нулевые)", En => "api: rejected encryption key (must be base64 of 32 non-zero bytes)" }
    key_write(path: impl Display, err: impl Display) { Ru => "api: не удалось записать {path}: {err}", En => "api: cannot write {path}: {err}" }
    key_set { Ru => "api: клиент установил ключ шифрования", En => "api: encryption key set by client" }
    key_sync(path: impl Display, err: impl Display) { Ru => "api: не удалось синхронизировать {path}: {err}", En => "api: cannot sync {path}: {err}" }
    clock_text_too_long(n: usize) { Ru => "api: текст для часов слишком длинный ({n} символов)", En => "api: clock text too long ({n} chars)" }
    unknown_voice_event(event: u32) { Ru => "api: неизвестный тип голосового события {event}", En => "api: unknown voice event type {event}" }
    announce(text: &str, media: &str) { Ru => "api: объявление '{text}', медиа: {media}", En => "api: announce '{text}' media={media}" }
    message_ignored(msg_type: u32, len: usize) { Ru => "api: сообщение типа {msg_type} проигнорировано ({len} байт)", En => "api: ignoring message type {msg_type} ({len} bytes)" }
    zigbee_button(key: u32, peer: &str) { Ru => "api: {peer} нажал кнопку Zigbee {key}", En => "api: Zigbee button {key} pressed by {peer}" }
    restart_requested(peer: &str) { Ru => "api: {peer} запросил перезапуск", En => "api: restart requested by {peer}" }
    unknown_media_command(cmd: u32) { Ru => "api: неизвестная команда проигрывателя {cmd}", En => "api: unknown media command {cmd}" }
    unknown_select_option(what: &str, value: &str) { Ru => "api: неизвестное значение '{value}' для параметра «{what}»", En => "api: unknown {what} '{value}'" }
    select_zigbee_role { Ru => "Роль Zigbee", En => "Zigbee role" }
    select_clock_music { Ru => "Отображение музыки на часах", En => "clock music" }
    select_clock_format { Ru => "Формат часов", En => "clock format" }
    select_language { Ru => "Язык", En => "language" }
    select_music_viz { Ru => "Визуализация музыки", En => "music visualization" }
    select_thinking_sound { Ru => "Звук ожидания", En => "thinking sound" }
    select_case_color { Ru => "Цвет корпуса", En => "case color" }
    select_clock_face { Ru => "Циферблат", En => "clock face" }
    bad_action(key: u32, args: usize) { Ru => "api: неверный вызов действия: ключ {key}, аргументов {args}", En => "api: bad action call key={key} args={args}" }
    unknown_led_effect(effect: &str) { Ru => "api: неизвестный эффект подсветки '{effect}'", En => "api: unknown LED effect '{effect}'" }
    unknown_clock_face(face: &str) { Ru => "api: неизвестный циферблат '{face}'", En => "api: unknown clock face '{face}'" }
    light_nan { Ru => "api: команда подсветки со значением NaN проигнорирована", En => "api: light command with NaN ignored" }
    voice_event(event: u32) { Ru => "api: голосовое событие {event}", En => "api: voice event {event}" }
    unknown_timer_event(event: u32) { Ru => "api: неизвестное событие таймера {event} отброшено", En => "api: unknown timer event {event} dropped" }
    wake_reads_overflow { Ru => "слишком много ожидающих запросов настроек активации", En => "too many pending wake config reads" }
    unknown_wake_words(count: impl Display, first: &str) { Ru => "api: пропущены неизвестные слова активации ({count}), первое — '{first}'", En => "api: ignoring {count} wake word(s), first '{first}'" }
    no_known_wake_word { Ru => "api: в новых настройках нет известных слов активации; действующие настройки сохранены", En => "api: no known wake word in the new configuration, keeping the current one" }
}
