pulsar_core::messages! {
    failure_close_pairing {
        Ru => "не удалось выключить режим сопряжения",
        En => "cannot close pairing flags",
    }
    failure_set_pairing {
        Ru => "не удалось настроить режим сопряжения",
        En => "cannot set pairing flags",
    }
    failure_pcm_output {
        Ru => "выход PCM недоступен",
        En => "PCM output unavailable",
    }
    failure_stock_player {
        Ru => "не удалось подтвердить остановку штатного проигрывателя",
        En => "stock player not verified stopped",
    }
    failure_service {
        Ru => "служба Bluetooth недоступна",
        En => "Bluetooth service unavailable",
    }
    handoff_disabled {
        Ru => "супервизор не разрешил передачу управления штатным проигрывателем",
        En => "stock player handoff is not enabled by the supervisor",
    }
    verify_ownership(e: impl std::fmt::Display) {
        Ru => "не удалось подтвердить управление штатным проигрывателем: {e}",
        En => "cannot verify stock ownership: {e}",
    }
    inspect_ownership(e: impl std::fmt::Display) {
        Ru => "не удалось проверить управление штатным проигрывателем: {e}",
        En => "cannot inspect stock ownership: {e}",
    }
    recovery_pending {
        Ru => "управление штатным проигрывателем ещё восстанавливается",
        En => "stock player ownership recovery is still pending",
    }
    flags_refresh_failed {
        Ru => "не удалось обновить исходные флаги BlueZ",
        En => "could not refresh the original BlueZ flags",
    }
    take_ownership(e: impl std::fmt::Display) {
        Ru => "не удалось взять управление штатным проигрывателем: {e}",
        En => "could not take stock player ownership: {e}",
    }
    capability_failed {
        Ru => "проверка поддержки входящего A2DP не удалась",
        En => "incoming A2DP capability probe failed",
    }
    startup_pcm_unready {
        Ru => "при запуске выход PCM не был готов",
        En => "PCM output was not ready during the startup probe",
    }
    verify_pcm(e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось проверить выход PCM: {e}",
        En => "bluetooth: cannot verify PCM output: {e}",
    }
    pcm_probe_timeout {
        Ru => "bluetooth: истекло время проверки выхода PCM",
        En => "bluetooth: PCM output probe timed out",
    }
    start_pcm(e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось запустить поток PCM: {e}",
        En => "bluetooth: cannot start PCM worker: {e}",
    }
    refresh_flags(e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось обновить флаги штатного адаптера: {e}",
        En => "bluetooth: cannot refresh stock adapter flags: {e}",
    }
    flags_timeout {
        Ru => "bluetooth: истекло время проверки флагов штатного адаптера",
        En => "bluetooth: stock adapter flags probe timed out",
    }
    capability_probe(e: impl std::fmt::Display) {
        Ru => "bluetooth: проверка возможностей: {e}",
        En => "bluetooth: capability probe: {e}",
    }
    capability_timeout {
        Ru => "bluetooth: истекло время проверки возможностей",
        En => "bluetooth: capability probe timed out",
    }
    restore_ownership(e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось вернуть управление штатному проигрывателю: {e}",
        En => "bluetooth: cannot restore stock ownership: {e}",
    }
    close_pairing(e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось выключить режим сопряжения: {e}",
        En => "bluetooth: close pairing: {e}",
    }
    close_pairing_timeout {
        Ru => "bluetooth: истекло время выключения режима сопряжения",
        En => "bluetooth: close pairing timed out",
    }
    pcm_failed(e: impl std::fmt::Display) {
        Ru => "bluetooth: PCM: {e}",
        En => "bluetooth: PCM: {e}",
    }
    keep_stopped(e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось удержать штатный проигрыватель остановленным: {e}",
        En => "bluetooth: cannot keep stock player stopped: {e}",
    }
    pairing_flags(e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось настроить режим сопряжения: {e}",
        En => "bluetooth: pairing flags: {e}",
    }
    disconnect_profile(e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось вызвать DisconnectProfile: {e}",
        En => "bluetooth: DisconnectProfile: {e}",
    }
    avrcp_failure(method: &str, e: impl std::fmt::Display) {
        Ru => "bluetooth: не удалось вызвать AVRCP {method}: {e}",
        En => "bluetooth: AVRCP {method}: {e}",
    }
    invalid_reply {
        Ru => "некорректный ответ или разрыв связи с шиной",
        En => "invalid reply or disconnected bus",
    }
    queue_overflow {
        Ru => "переполнение очереди сигналов при настройке Bluetooth",
        En => "Bluetooth setup signal queue overflow",
    }
    no_adapter {
        Ru => "нет адаптера для входящего A2DP",
        En => "no incoming A2DP adapter",
    }
    owner_changed {
        Ru => "владелец службы Bluetooth изменился",
        En => "Bluetooth service owner changed",
    }
    bus_timeout {
        Ru => "истекло время ожидания D-Bus",
        En => "D-Bus timeout",
    }
    positive_capacity {
        Ru => "ёмкость должна быть положительной",
        En => "positive capacity",
    }
    startup_not_finished {
        Ru => "запуск ещё не завершён",
        En => "startup not finished",
    }
    no_owner_lock {
        Ru => "ctl.sh не поддерживает блокировку владельца Bluetooth",
        En => "ctl.sh does not support Bluetooth owner locking",
    }
    invalid_lock {
        Ru => "некорректная блокировка владельца Bluetooth",
        En => "invalid Bluetooth ownership lock",
    }
    ownership_lost {
        Ru => "управление Bluetooth больше не подтверждено",
        En => "Bluetooth ownership no longer confirmed",
    }
    stock_not_executable {
        Ru => "скрипт запуска штатного проигрывателя не исполняемый",
        En => "stock player init script is not executable",
    }
    restore_timeout {
        Ru => "истекло время восстановления штатного проигрывателя",
        En => "stock restore timed out",
    }
    restore_failed {
        Ru => "не удалось восстановить штатный проигрыватель",
        En => "stock restore failed",
    }
    restore_markers {
        Ru => "после восстановления остались маркеры владения",
        En => "stock restore left ownership markers",
    }
    invalid_owner_snapshot {
        Ru => "некорректный снимок владельца Bluetooth",
        En => "invalid Bluetooth owner snapshot",
    }
    legacy_owner {
        Ru => "устаревший маркер владельца Bluetooth можно только восстановить",
        En => "legacy Bluetooth owner is restore-only",
    }
    owner_exists {
        Ru => "маркер владельца Bluetooth уже существует",
        En => "Bluetooth owner marker exists",
    }
    invalid_owner_marker {
        Ru => "некорректный маркер владельца Bluetooth",
        En => "invalid Bluetooth owner marker",
    }
    stop_timeout {
        Ru => "истекло время остановки штатного проигрывателя",
        En => "stock player stop timed out",
    }
    stop_failed {
        Ru => "штатный проигрыватель не остановился",
        En => "stock player did not stop",
    }
    pcm_output {
        Ru => "выход ALSA",
        En => "ALSA output",
    }
    pcm_output_format {
        Ru => "формат выхода ALSA",
        En => "ALSA output format",
    }
    pcm_address {
        Ru => "адрес A2DP",
        En => "A2DP address",
    }
    pcm_input {
        Ru => "вход A2DP",
        En => "A2DP input",
    }
    pcm_input_format {
        Ru => "формат входа A2DP",
        En => "A2DP input format",
    }
    pcm_output_drop {
        Ru => "сброс выхода ALSA",
        En => "ALSA output reset",
    }
    pcm_output_prepare {
        Ru => "подготовка выхода ALSA",
        En => "ALSA output preparation",
    }
    pcm_input_read {
        Ru => "чтение A2DP",
        En => "A2DP read",
    }
    pcm_output_write {
        Ru => "запись ALSA",
        En => "ALSA write",
    }
    pcm_stopped {
        Ru => "поток PCM остановился при проверке выхода",
        En => "PCM worker stopped during output probe",
    }
    pcm_drop_failed(err: impl std::fmt::Display) {
        Ru => "bt: не удалось сбросить очередь ALSA: {err}",
        En => "bt: could not flush the ALSA queue: {err}",
    }
}
