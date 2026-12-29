pulsar_core::messages! {
    speaker_unavailable(err: impl std::fmt::Display) {
        Ru => "Распознавание голоса недоступно: {err}",
        En => "Speaker identification unavailable: {err}"
    }
    thinking_sound_error(err: impl std::fmt::Display) {
        Ru => "Звук ожидания: {err}",
        En => "Thinking sound: {err}"
    }
    teardown_timeout {
        Ru => "завершение не уложилось в 5 с, _exit\n",
        En => "teardown did not finish in 5 s, _exit\n"
    }
    teardown_watchdog(err: impl std::fmt::Display) {
        Ru => "сторожевой таймер завершения: {err}",
        En => "teardown watchdog: {err}"
    }
    tokio_runtime(err: impl std::fmt::Display) {
        Ru => "среда выполнения Tokio: {err}",
        En => "tokio runtime: {err}"
    }
    daemon_running(version: &str, model: &str, codename: &str) {
        Ru => "pulsar {version} запущен на {model} ({codename})",
        En => "pulsar {version} running on {model} ({codename})"
    }

    signals(err: impl std::fmt::Display) {
        Ru => "сигналы: {err}",
        En => "signals: {err}"
    }
    invalid_port_offset {
        Ru => "недопустимое значение PULSAR_PORT_OFFSET",
        En => "invalid PULSAR_PORT_OFFSET"
    }
    port_offset(offset: u16, api: u16, sendspin: u16, deconz: u16, arbiter: u16) {
        Ru => "PULSAR_PORT_OFFSET={offset}: API {api}, Sendspin {sendspin}, deCONZ {deconz}, арбитраж {arbiter}, без mDNS",
        En => "PULSAR_PORT_OFFSET={offset}: API {api}, Sendspin {sendspin}, deCONZ {deconz}, arbiter {arbiter}, no mDNS"
    }
    bluetooth_unavailable(reason: impl std::fmt::Display) {
        Ru => "Bluetooth недоступен до перезапуска Pulsar: {reason}",
        En => "bluetooth: unavailable until Pulsar restarts: {reason}"
    }
    mixer_unavailable {
        Ru => "микшер недоступен",
        En => "mixer unavailable"
    }
    migrated_volume(previous: f32, current: f32) {
        Ru => "громкость из предыдущей сборки: {previous:.3} → {current:.3}",
        En => "volume {previous:.3} from an earlier build -> {current:.3}"
    }
    missing_case_colour(colour: &str) {
        Ru => "цвета корпуса {colour} нет в этой прошивке, цвет не задан",
        En => "case colour {colour} not in this firmware, none used"
    }
    updated(version: &str) {
        Ru => "обновлено до {version}",
        En => "updated to {version}"
    }
    update_rolled_back(version: &str) {
        Ru => "обновление до {version} не сохранилось (откат?); автообновление пропустит эту версию",
        En => "update to {version} did not stay installed (rolled back?); automatic updates skip it"
    }
    sendspin_unavailable {
        Ru => "проигрыватель Sendspin недоступен",
        En => "Sendspin player unavailable"
    }
    mdns_unavailable {
        Ru => "API: объявление через mDNS недоступно",
        En => "api: mDNS advertising unavailable"
    }
    exit_signal(code: i32) {
        Ru => "получен сигнал {code}, завершение работы",
        En => "signal {code}, exiting"
    }
    update_interrupted(version: &str) {
        Ru => "обновление до {version} прервано при завершении работы, версия не установлена",
        En => "update to {version}: cut short by the exit, not installed"
    }
    followup_no_speech {
        Ru => "продолжение диалога: речь не началась, разговор завершён",
        En => "follow-up: no speech started, conversation ends"
    }

    ha_disconnected {
        Ru => "Home Assistant отключился",
        En => "Home Assistant disconnected"
    }
    ha_connected(client: &str) {
        Ru => "Home Assistant подключился: {client}",
        En => "Home Assistant connected: {client}"
    }
    ha_time(epoch: u32, tz: &str) {
        Ru => "время от Home Assistant: epoch={epoch} tz='{tz}' (часы станции учитывают часовой пояс)",
        En => "time from HA: epoch={epoch} tz='{tz}' (local clock now follows TZ)"
    }
    ha_restart_refused {
        Ru => "перезапуск по запросу Home Assistant отклонён: идёт прошивка радиомодуля Zigbee",
        En => "restart requested from Home Assistant: refused while the Zigbee radio is being written"
    }
    ha_restart {
        Ru => "Home Assistant запросил перезапуск",
        En => "restart requested from Home Assistant"
    }
    followup_disabled {
        Ru => "продолжение диалога отключено, разговор завершён",
        En => "follow-up: turned off, conversation ends"
    }
    zigbee_role(role: &str) {
        Ru => "Zigbee: выбрана роль {role}, перезапуск",
        En => "zigbee: role {role} chosen, restarting"
    }
    zigbee_router_only {
        Ru => "Zigbee: вход и выход из сети доступны только в роли маршрутизатора",
        En => "zigbee: join/leave only apply to the router role"
    }
    clock_text(value: &str, seconds: i32) {
        Ru => "часы: текст «{value}» на {seconds} с",
        En => "clock: temporary text '{value}' for {seconds} s"
    }
    clock_face(value: &str, seconds: i32) {
        Ru => "часы: циферблат «{value}» на {seconds} с",
        En => "clock: temporary face '{value}' for {seconds} s"
    }
    led_bad_colour(colour: &str) {
        Ru => "led_show: недопустимый цвет «{colour}»",
        En => "led_show: bad colour '{colour}'"
    }
    led_show(effect: &str, red: u8, green: u8, blue: u8, seconds: i32) {
        Ru => "подсветка: запрошен эффект «{effect}» #{red:02x}{green:02x}{blue:02x} на {seconds} с",
        En => "leds: show '{effect}' #{red:02x}{green:02x}{blue:02x}, {seconds} s requested"
    }
    wake_requested(id: &str) {
        Ru => "запрошена фраза активации: {id}",
        En => "wake word requested: {id}"
    }
    wake_model_failed(id: &str) {
        Ru => "не удалось загрузить модель фразы активации; активная модель: {id:?}",
        En => "wake word model did not load; active: {id:?}"
    }
    wake_changed(id: &str) {
        Ru => "фраза активации → {id}",
        En => "wake word -> {id}"
    }
    hardware_mic_mute(muted: u8) {
        Ru => "аппаратное отключение микрофона: {muted}",
        En => "hardware mic mute: {muted}"
    }
    ha_mic_unmute {
        Ru => "кнопка микрофона сняла блокировку от Home Assistant",
        En => "mute button lifted the mute from Home Assistant"
    }
    mic_button_muted {
        Ru => "кнопка микрофона: микрофон выключен",
        En => "mic mute button: muted"
    }
    mic_button_unmuted {
        Ru => "кнопка микрофона: микрофон включён",
        En => "mic mute button: unmuted"
    }
    bluetooth_unknown_action {
        Ru => "Bluetooth: неизвестное действие",
        En => "bluetooth: unknown action"
    }
    update_zigbee_busy {
        Ru => "обновление недоступно во время прошивки радиомодуля Zigbee",
        En => "update: not while the Zigbee radio is being written"
    }
    update_binary_mismatch {
        Ru => "обновление: установленный бинарный файл больше не совпадает с запущенным",
        En => "update: installed binary no longer matches the running binary"
    }
    update_missing_binary {
        Ru => "обновление: не удалось найти запущенный бинарный файл",
        En => "update: cannot find the running binary"
    }
    install_automatic(version: &str) {
        Ru => "установка версии {version} (автоматически)",
        En => "installing release {version} (automatic)"
    }
    install_requested(version: &str) {
        Ru => "установка версии {version} (по запросу Home Assistant)",
        En => "installing release {version} (requested from Home Assistant)"
    }
    update_attempt_not_saved(version: &str) {
        Ru => "обновление до {version}: не удалось записать update_attempt в state.conf, установка отменена",
        En => "update to {version}: update_attempt not written to state.conf, install refused"
    }
    update_check_failed(err: impl std::fmt::Display) {
        Ru => "проверка обновлений: {err}",
        En => "update check: {err}"
    }
    latest_release(latest: &str, current: &str) {
        Ru => "последняя версия {latest} (запущена {current})",
        En => "latest release {latest} (running {current})"
    }
    release_installed(version: &str) {
        Ru => "установлена версия {version}, перезапуск",
        En => "installed {version}, restarting"
    }
    update_failed(version: &str, err: impl std::fmt::Display) {
        Ru => "не удалось обновиться до {version}: {err}",
        En => "update to {version} failed: {err}"
    }

    voice_subscribed {
        Ru => "голосовой ассистент подписался",
        En => "voice assistant subscribed"
    }
    voice_unsubscribed {
        Ru => "голосовой ассистент отписался",
        En => "voice assistant unsubscribed"
    }
    wake_detected(phrase: &str, level_db: f32) {
        Ru => "фраза активации «{phrase}», уровень {level_db:.1} дБ",
        En => "wake word '{phrase}', level {level_db:.1} dB"
    }
    wake_peer_answers(station: &str, level_db: f32, local_db: f32) {
        Ru => "на фразу активации отвечает {station} ({level_db:.1} дБ, у нас {local_db:.1} дБ)",
        En => "wake word: {station} answers ({level_db:.1} dB, ours {local_db:.1} dB)"
    }
    wake_peer_busy(station: &str, level_db: f32, local_db: f32) {
        Ru => "на фразу активации отвечает {station} (занята, {level_db:.1} дБ, у нас {local_db:.1} дБ)",
        En => "wake word: {station} answers (busy, {level_db:.1} dB, ours {local_db:.1} dB)"
    }
    wake_local_answers(peers: usize) {
        Ru => "на фразу активации отвечает эта станция (услышали также другие станции: {peers})",
        En => "wake word: this station answers ({peers} other station(s) heard it)"
    }
    wake_without_subscription {
        Ru => "фраза активации пропущена: голосовой ассистент Home Assistant не подписан",
        En => "wake ignored: Home Assistant voice assistant not subscribed"
    }
    voice_start(phrase: &str) {
        Ru => "запуск голосового конвейера (фраза активации: «{phrase}»)",
        En => "starting voice pipeline (wake='{phrase}')"
    }
    voice_event(code: impl std::fmt::Display) {
        Ru => "событие голосового конвейера {code}",
        En => "voice event {code}"
    }
    voice_replaced_event(code: impl std::fmt::Display) {
        Ru => "событие голосового конвейера {code} пропущено: запуск уже заменён новым",
        En => "voice event {code}: from the replaced run, ignored"
    }
    voice_late_event(code: impl std::fmt::Display) {
        Ru => "событие голосового конвейера {code} пропущено: разговор уже завершён",
        En => "voice event {code}: dialog already ended, ignored"
    }
    voice_stt_stop {
        Ru => "голосовая команда: стоп-слово в распознанном тексте",
        En => "voice command: stop word in STT text"
    }
    pipeline_duplicate_wake {
        Ru => "голосовой конвейер: на фразу активации отвечает другая станция (Home Assistant обнаружил повторную активацию)",
        En => "pipeline: another satellite answers this wake word (HA duplicate wake-up)"
    }
    followup_silent {
        Ru => "продолжение диалога: ничего не сказано, разговор завершён",
        En => "follow-up: nothing said, conversation ends"
    }
    pipeline_failed(code: &str, detail: &str) {
        Ru => "ошибка голосового конвейера: {code} {detail}",
        En => "pipeline error: {code} {detail}"
    }
    answer_finished(ok: bool) {
        Ru => "голосовой конвейер: сообщение Home Assistant о завершении ответа (ok={ok})",
        En => "pipeline: answer finished reported to HA (ok={ok})"
    }
    pipeline_no_progress {
        Ru => "голосовой конвейер остановлен: нет новых событий от Home Assistant",
        En => "voice pipeline: no progress from Home Assistant, giving up"
    }
    pipeline_start_refused {
        Ru => "Home Assistant отказался запускать голосовой конвейер",
        En => "voice pipeline: Home Assistant refused to start it"
    }
    pipeline_slow_network {
        Ru => "голосовой конвейер: сеть слишком медленная для передачи звука с микрофона",
        En => "voice pipeline: network too slow for the microphone audio"
    }
    announce(text: &str) {
        Ru => "объявление: «{text}»",
        En => "announce: '{text}'"
    }
    announce_during_dialog(text: &str) {
        Ru => "объявление: «{text}» (во время разговора)",
        En => "announce: '{text}' (during a dialog)"
    }
    timer_event(event: u32, name: &str, id: &str, seconds: u32, active: u8) {
        Ru => "таймер: событие {event}, «{name}» ({id}), осталось {seconds} с, активен={active}",
        En => "timer {event} '{name}' ({id}) left={seconds} active={active}"
    }
    command_other_station(word: &str) {
        Ru => "голосовая команда «{word}» пропущена: отвечает другая станция",
        En => "voice command '{word}' ignored: another station answers this wake word"
    }
    command_held(word: &str) {
        Ru => "голосовая команда «{word}» отложена до выбора отвечающей станции",
        En => "voice command '{word}' held until the wake arbitration ends"
    }
    command_in_request(word: &str) {
        Ru => "голосовая команда «{word}» пропущена: это часть запроса",
        En => "voice command '{word}' ignored: part of the request"
    }
    command_wrong_station(word: &str) {
        Ru => "голосовая команда «{word}» пропущена: не для этой станции",
        En => "voice command '{word}' ignored: not for this station"
    }
    command(word: &str) {
        Ru => "голосовая команда «{word}»",
        En => "voice command '{word}'"
    }
    command_after_wake(word: &str) {
        Ru => "голосовая команда «{word}» (после фразы активации)",
        En => "voice command '{word}' (after wake word)"
    }
    command_cancelled_pipeline(word: &str) {
        Ru => "голосовая команда «{word}» (после фразы активации, конвейер Home Assistant остановлен)",
        En => "voice command '{word}' (after wake word, HA pipeline cancelled)"
    }
    command_during_dialog(word: &str) {
        Ru => "голосовая команда «{word}» (во время разговора)",
        En => "voice command '{word}' (in a dialog)"
    }
    command_left_to_ha(word: &str) {
        Ru => "голосовая команда «{word}» оставлена Home Assistant: слова меняют громкость дома",
        En => "voice command '{word}' left to Home Assistant: volume words control the house"
    }
    house_volume_up {
        Ru => "громкость дома: громче",
        En => "house volume up"
    }
    house_volume_down {
        Ru => "громкость дома: тише",
        En => "house volume down"
    }
    house_volume_peer(station: &str, level_db: f32) {
        Ru => "громкость дома меняет станция {station} ({level_db:.1} дБ)",
        En => "house volume is changed by {station} ({level_db:.1} dB)"
    }
    command_no_queue(word: &str) {
        Ru => "команда «{word}» пропущена: нет очереди Sendspin для переключения трека",
        En => "'{word}' ignored: no Sendspin queue to skip in"
    }

    activation_list_failed(path: impl std::fmt::Display, err: impl std::fmt::Display) {
        Ru => "не удалось получить список моделей активации в {path}: {err}",
        En => "cannot list activation models in {path}: {err}"
    }
    activation_read_failed(path: impl std::fmt::Display, err: impl std::fmt::Display) {
        Ru => "не удалось прочитать модель активации в {path}: {err}",
        En => "activation model unreadable in {path}: {err}"
    }
    activation_model_incomplete(path: impl std::fmt::Display, missing: &str) {
        Ru => "модель активации {path} пропущена: отсутствует {missing}",
        En => "activation model {path} skipped: missing {missing}"
    }
    activation_model_bad_id(id: &std::ffi::OsStr, max: usize) {
        Ru => "модель активации {id:?} пропущена: имя должно содержать от 1 до {max} символов из [a-z0-9_-]",
        En => "activation model {id:?} skipped: id must be 1-{max} chars of [a-z0-9_-]"
    }

    ignored_media_command(code: u32) {
        Ru => "медиакоманда {code} пропущена",
        En => "media command {code} ignored"
    }
    cannot_write(path: impl std::fmt::Display, err: impl std::fmt::Display) {
        Ru => "не удалось записать {path}: {err}",
        En => "cannot write {path}: {err}"
    }
    cannot_sync(path: impl std::fmt::Display, err: impl std::fmt::Display) {
        Ru => "не удалось синхронизировать {path}: {err}",
        En => "cannot sync {path}: {err}"
    }
}

#[cfg(test)]
mod tests {
    use std::ffi::OsStr;
    use std::os::unix::ffi::OsStrExt as _;

    use pulsar_core::i18n::Language;

    use super::activation_model_bad_id;

    #[test]
    fn diagnostic_language_preserves_non_utf8_model_id() {
        let id = OsStr::from_bytes(b"broken-\xff");
        let ru = "модель активации \"broken-\\xFF\" пропущена: имя должно содержать от 1 до 32 символов из [a-z0-9_-]";
        let en = "activation model \"broken-\\xFF\" skipped: id must be 1-32 chars of [a-z0-9_-]";
        for (locale, expected) in [(Language::Ru, ru), (Language::En, en), (Language::Ru, ru)] {
            assert_eq!(
                activation_model_bad_id(locale, id, 32).to_string(),
                expected
            );
        }
    }
}
