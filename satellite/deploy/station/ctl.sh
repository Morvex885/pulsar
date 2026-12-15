#!/bin/sh
# pulsar control: enable | disable | restart | reload | rollback | status | log | api-key | bt-restore
#   enable  - stop the Yandex stack, run pulsar now and on every boot
#   disable - stop pulsar, start the Yandex stack again (also after reboot)
#   reload  - restart the supervisor and the daemon (after supervise.sh was replaced); never starts
#             the Yandex stack
#   rollback - установить .prev после возврата штатного Bluetooth.
#   api-key [base64|clear] - ESPHome Noise key ($D/api_key, base64 of 32 bytes, mode 0600): no
#             argument shows whether one is set; a value sets it, `clear` removes it; both restart.
#             recent Home Assistant (mid-2026+) provisions a key automatically over the API on first
#             connect; setting or clearing a different key by hand makes HA ask to re-authenticate.
#             A corrupt file makes the daemon fail closed, hence the validation below.
#   bt-restore - вернуть флаги адаптера и штатный player после остановки pulsar.
D=${PULSAR_DIR:-/data/pulsar}
Q=${PULSAR_Q:-/system/vendor/quasar/q}
bt_legacy=/tmp/pulsar-bt-owner
bt_test_dir=/tmp/pulsar-test

bt_test_owner=$bt_test_dir/bt-owner

msg() {
  key=$1
  shift
  lang=ru
  # Настройки — данные; последнее значение language имеет приоритет.
  { while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in
        language=*)
          line=${line#language=}
          case "${line%%[-_]*}" in [Ee][Nn]) lang=en ;; *) lang=ru ;; esac ;;
      esac
    done < "$D/state.conf"; } 2>/dev/null
  case "$key:$lang" in
    # i18n-begin
    meta_unavailable:ru) fmt='pulsar-meta недоступен: повторно запустите установщик Pulsar\n' ;;
    meta_unavailable:en) fmt='pulsar-meta unavailable: run the Pulsar installer again\n' ;;
    test_metadata:ru) fmt='Не удалось проверить метаданные тестового каталога Bluetooth\n' ;;
    test_metadata:en) fmt='Could not check the Bluetooth test directory metadata\n' ;;
    test_not_restored:ru) fmt='Bluetooth тестового экземпляра не восстановлен: выполните test-stop\n' ;;
    test_not_restored:en) fmt='Bluetooth ownership for the test instance has not been restored: run test-stop\n' ;;
    test_ctl:ru) fmt='bt-restore: требуется отдельный ctl.sh в закрытом тестовом каталоге\n' ;;
    test_ctl:en) fmt='bt-restore: a separate ctl.sh in the private test directory is required\n' ;;
    marker_metadata:ru) fmt='Не удалось проверить владельца маркера Bluetooth: %s\n' ;;
    marker_metadata:en) fmt='Could not check the Bluetooth marker owner: %s\n' ;;
    killing_daemon:ru) fmt='pulsar не завершился за 10 с; принудительная остановка\n' ;;
    killing_daemon:en) fmt='did not exit in 10 s, killing\n' ;;
    supervisor_without_daemon:ru) fmt='Супервизор ещё работает без демона: дождитесь завершения перехода и повторите ctl.sh enable\n' ;;
    supervisor_without_daemon:en) fmt='The supervisor is still running without the daemon: wait for the transition to finish and retry ctl.sh enable\n' ;;
    enabled:ru) fmt='Pulsar включён\n' ;;
    enabled:en) fmt='enabled\n' ;;
    startup_pending:ru) fmt='Запуск Pulsar ещё не подтверждён: проверьте ctl.sh status\n' ;;
    startup_pending:en) fmt='Pulsar startup has not been confirmed yet: check ctl.sh status\n' ;;
    supervisor_exited_early:ru) fmt='Супервизор завершился до запуска Pulsar\n' ;;
    supervisor_exited_early:en) fmt='The supervisor exited before Pulsar started\n' ;;
    disable_restore_failed:ru) fmt='Bluetooth не восстановлен; после устранения ошибки повторите ctl.sh disable\n' ;;
    disable_restore_failed:en) fmt='Bluetooth ownership has not been restored; fix the error and retry ctl.sh disable\n' ;;
    disabled:ru) fmt='Pulsar отключён, стек Яндекса запущен\n' ;;
    disabled:en) fmt='disabled, Yandex stack started\n' ;;
    supervisor_start_failed:ru) fmt='Супервизор не запустился\n' ;;
    supervisor_start_failed:en) fmt='supervisor did not start\n' ;;
    supervisor_started:ru) fmt='Супервизор не работал и теперь запущен\n' ;;
    supervisor_started:en) fmt='no supervisor was running, started one\n' ;;
    supervisor_restarts:ru) fmt='Супервизор перезапустит pulsar примерно через секунду\n' ;;
    supervisor_restarts:en) fmt='supervisor restarts it in ~1 s\n' ;;
    daemon_did_not_exit:ru) fmt='pulsar не завершился\n' ;;
    daemon_did_not_exit:en) fmt='pulsar did not exit\n' ;;
    supervisor_still_running:ru) fmt='Супервизор ещё работает\n' ;;
    supervisor_still_running:en) fmt='supervisor is still running\n' ;;
    bt_marker_owner:ru) fmt='bt-restore: не удалось проверить владельца маркера (снимок сохранён в %s)\n' ;;
    bt_marker_owner:en) fmt='bt-restore: could not check the marker owner (snapshot saved in %s)\n' ;;
    bt_flock_required:ru) fmt='bt-restore: для возврата владения нужен flock (снимок сохранён в %s)\n' ;;
    bt_flock_required:en) fmt='bt-restore: flock is required to restore ownership (snapshot saved in %s)\n' ;;
    bt_bluez_owner:ru) fmt='bt-restore: не удалось определить владельца org.bluez (снимок сохранён в %s)\n' ;;
    bt_bluez_owner:en) fmt='bt-restore: could not determine the org.bluez owner (snapshot saved in %s)\n' ;;
    bt_bluez_changed:ru) fmt='bt-restore: владелец org.bluez сменился или недоступен (снимок сохранён в %s)\n' ;;
    bt_bluez_changed:en) fmt='bt-restore: the org.bluez owner changed or is unavailable (snapshot saved in %s)\n' ;;
    bt_restore_flag:ru) fmt='bt-restore: не удалось вернуть %s (снимок сохранён в %s)\n' ;;
    bt_restore_flag:en) fmt='bt-restore: could not restore %s (snapshot saved in %s)\n' ;;
    bt_snapshot_metadata:ru) fmt='bt-restore: не удалось проверить файл снимка (снимок сохранён в %s)\n' ;;
    bt_snapshot_metadata:en) fmt='bt-restore: could not check the snapshot file (snapshot saved in %s)\n' ;;
    bt_foreign_test_snapshot:ru) fmt='bt-restore: чужой файл тестового снимка (снимок сохранён в %s)\n' ;;
    bt_foreign_test_snapshot:en) fmt='bt-restore: the test snapshot is owned by someone else (snapshot saved in %s)\n' ;;
    bt_invalid_snapshot_file:ru) fmt='bt-restore: некорректный файл снимка (снимок сохранён в %s)\n' ;;
    bt_invalid_snapshot_file:en) fmt='bt-restore: invalid snapshot file (snapshot saved in %s)\n' ;;
    bt_invalid_snapshot_format:ru) fmt='bt-restore: некорректный формат снимка (снимок сохранён в %s)\n' ;;
    bt_invalid_snapshot_format:en) fmt='bt-restore: invalid snapshot format (snapshot saved in %s)\n' ;;
    bt_daemon_running:ru) fmt='bt-restore: pulsar ещё работает (снимок сохранён в %s)\n' ;;
    bt_daemon_running:en) fmt='bt-restore: pulsar is still running (snapshot saved in %s)\n' ;;
    bt_not_sole_daemon:ru) fmt='bt-restore: запрос не от единственного процесса pulsar (снимок сохранён в %s)\n' ;;
    bt_not_sole_daemon:en) fmt='bt-restore: the request did not come from the sole pulsar process (snapshot saved in %s)\n' ;;
    bt_invalid_pending_file:ru) fmt='bt-restore: некорректный файл незавершённой передачи (снимок сохранён в %s)\n' ;;
    bt_invalid_pending_file:en) fmt='bt-restore: invalid pending handover file (snapshot saved in %s)\n' ;;
    bt_pending_metadata:ru) fmt='bt-restore: не удалось прочитать маркер незавершённой передачи (снимок сохранён в %s)\n' ;;
    bt_pending_metadata:en) fmt='bt-restore: could not read the pending handover marker (snapshot saved in %s)\n' ;;
    bt_create_pending:ru) fmt='bt-restore: не удалось отметить незавершённый возврат (снимок сохранён в %s)\n' ;;
    bt_create_pending:en) fmt='bt-restore: could not mark the restore as pending (snapshot saved in %s)\n' ;;
    bt_player_unavailable:ru) fmt='bt-restore: штатный bluealsa-aplay недоступен (снимок сохранён в %s)\n' ;;
    bt_player_unavailable:en) fmt='bt-restore: the firmware bluealsa-aplay is unavailable (snapshot saved in %s)\n' ;;
    bt_clear_dmix:ru) fmt='bt-restore: не удалось очистить зависший dmix (снимок сохранён в %s)\n' ;;
    bt_clear_dmix:en) fmt='bt-restore: could not clear the stale dmix lock (snapshot saved in %s)\n' ;;
    bt_player_start:ru) fmt='bt-restore: init-скрипт не запустил bluealsa-aplay (снимок сохранён в %s)\n' ;;
    bt_player_start:en) fmt='bt-restore: the init script failed to start bluealsa-aplay (snapshot saved in %s)\n' ;;
    bt_player_absent:ru) fmt='bt-restore: процесс bluealsa-aplay не появился (снимок сохранён в %s)\n' ;;
    bt_player_absent:en) fmt='bt-restore: the bluealsa-aplay process did not appear (snapshot saved in %s)\n' ;;
    bt_restore_incomplete:ru) fmt='bt-restore: не удалось завершить возврат владения (снимок сохранён в %s)\n' ;;
    bt_restore_incomplete:en) fmt='bt-restore: could not finish restoring ownership (snapshot saved in %s)\n' ;;
    rollback_start_failed:ru) fmt='rollback: супервизор не запустился\n' ;;
    rollback_start_failed:en) fmt='rollback: supervisor did not start\n' ;;
    supervisor_reloaded:ru) fmt='Супервизор перезапущен\n' ;;
    supervisor_reloaded:en) fmt='supervisor reloaded\n' ;;
    supervisor_stopped:ru) fmt='Супервизор остановлен (Pulsar отключён)\n' ;;
    supervisor_stopped:en) fmt='supervisor stopped (not enabled)\n' ;;
    rollback_replace_failed:ru) fmt='rollback: бинарь не заменён; перезапускаем текущий\n' ;;
    rollback_replace_failed:en) fmt='rollback: the binary was not replaced; restarting the current one\n' ;;
    rollback_flock_required:ru) fmt='rollback: требуется flock для безопасной замены бинаря\n' ;;
    rollback_flock_required:en) fmt='rollback: flock is required to replace the binary safely\n' ;;
    missing_executable:ru) fmt='%s/pulsar или supervise.sh отсутствуют или не исполняются, ничего не изменено\n' ;;
    missing_executable:en) fmt='%s/pulsar or supervise.sh missing or not executable, nothing changed\n' ;;
    hide_failed:ru) fmt='Не удалось отключить видимость и сопряжение Bluetooth; супервизор перезапускается для восстановления\n' ;;
    hide_failed:en) fmt='Bluetooth hide failed; restarting the supervisor to recover\n' ;;
    status_mode:ru) fmt='режим: %s\n' ;;
    status_mode:en) fmt='mode: %s\n' ;;
    status_pids:ru) fmt='PID pulsar: %s\nPID quasar: %s\n' ;;
    status_pids:en) fmt='pulsar pid: %s\nquasar pid: %s\n' ;;
    api_key_present:ru) fmt='Ключ API: задан\n' ;;
    api_key_present:en) fmt='api key: set\n' ;;
    api_key_absent:ru) fmt='Ключ API: не задан (API без шифрования)\n' ;;
    api_key_absent:en) fmt='api key: not set (plaintext API)\n' ;;
    api_key_removed:ru) fmt='Ключ API удалён\n' ;;
    api_key_removed:en) fmt='api key removed\n' ;;
    api_key_invalid:ru) fmt='Это не base64 от 32 байт (44 символа), ничего не изменено\n' ;;
    api_key_invalid:en) fmt='not a base64 encoding of 32 bytes (44 characters), nothing changed\n' ;;
    api_key_write_failed:ru) fmt='Не удалось записать %s/api_key\n' ;;
    api_key_write_failed:en) fmt='cannot write %s/api_key\n' ;;
    api_key_set:ru) fmt='Ключ API задан\n' ;;
    api_key_set:en) fmt='api key set\n' ;;
    usage:ru) fmt='Использование: %s enable|disable|restart|reload [--stop]|rollback|status|log [число строк]|api-key [base64|clear]|bt-restore\n' ;;
    usage:en) fmt='usage: %s enable|disable|restart|reload [--stop]|rollback|status|log [lines]|api-key [base64|clear]|bt-restore\n' ;;
    # i18n-end
  esac
  printf "$fmt" "$@"
}

require_meta() {
  if meta_id=$("$D/pulsar-meta" identity "$D" 2>/dev/null); then
    case "$meta_id" in *[!0-9:]*|:*|*:|*:*:*) ;; *:*) return 0 ;; esac
  fi
  msg meta_unavailable >&2
  return 1
}

bt_exists() { [ -e "$1" ] || [ -L "$1" ]; }

bt_test_dir_trusted() {
  [ -d "$bt_test_dir" ] && [ ! -L "$bt_test_dir" ] || return 1
  bt_test_uid=$(id -u) || return 2
  bt_test_mode=$("$D/pulsar-meta" mode "$bt_test_dir" 2>/dev/null) || {
    [ "$?" = 3 ] && return 1
    bt_exists "$bt_test_dir" || return 1
    return 2
  }
  [ "$bt_test_mode" = "$bt_test_uid:700" ]
}

bt_test_reserved() {
  bt_exists "$bt_test_dir/bt-reserved" || bt_exists "$bt_test_owner" ||
    bt_exists "$bt_test_owner.pending"
}

bt_test_clear() {
  # Как в tools/station.sh: проверяем только закрытый каталог нашего UID.
  bt_test_reserved || return 0
  bt_test_dir_trusted || {
    [ "$?" = 1 ] && return 0
    msg test_metadata >&2
    return 2
  }
  bt_test_reserved || return 0
  msg test_not_restored >&2
  return 1
}

# Повторяем только неопределённое состояние метаданных (2), не подтверждённый отказ.
bt_retry_metadata() (
  bt_attempts=3
  while :; do
    "$@"
    case $? in 0) return 0 ;; 2) ;; *) return 1 ;; esac
    bt_attempts=$((bt_attempts - 1))
    [ "$bt_attempts" -gt 0 ] || return 2
    sleep 1
  done
)

bt_test_wait() { bt_retry_metadata bt_test_clear; }

bt_test_ctl() {
  if [ "$0" != "$bt_test_dir/ctl.sh" ] || ! bt_test_dir_trusted; then
    msg test_ctl >&2
    return 1
  fi
  bt_owner=$bt_test_owner
}

bt_owner_path() {
  if [ -n "${PULSAR_BT_OWNER:-}" ]; then
    printf '%s\n' "$PULSAR_BT_OWNER"
    return
  fi
  IFS= read -r bt_boot < /proc/sys/kernel/random/boot_id || return 1
  case "$bt_boot" in ''|*[!0-9a-f-]*) return 1 ;; esac
  printf '%s/.pulsar-bt-owner.%s\n' "$D" "$bt_boot"
}

bt_check_owner_meta() {
  for start_marker in "$1" "$1.pending"; do
    bt_exists "$start_marker" || continue
    if start_uid=$("$D/pulsar-meta" uid "$start_marker" 2>/dev/null); then
      case "$start_uid" in ''|*[!0-9]*) ;; *) continue ;; esac
    elif [ "$?" = 3 ]; then
      continue
    fi
    bt_exists "$start_marker" || continue
    msg marker_metadata "$start_marker" >&2
    return 2
  done
}

bt_service_clear() {
  bt_test_clear || return
  if [ -z "${PULSAR_BT_OWNER:-}" ]; then bt_check_owner_meta "$bt_legacy" || return; fi
  service_owner=$(bt_owner_path) || return 0
  bt_check_owner_meta "$service_owner"
}

bt_owner_lock_path() {
  command -v flock >/dev/null 2>&1 || return 1
  bt_lock_dir=$D
  case "${PULSAR_BT_OWNER:-$bt_legacy}" in
    "$bt_legacy") ;;
    */*) bt_lock_dir=${PULSAR_BT_OWNER%/*}; bt_lock_dir=${bt_lock_dir:-/} ;;
    *) bt_lock_dir=. ;;
  esac
  if [ "${PULSAR_BT_OWNER:-}" = "$bt_test_owner" ]; then
    bt_test_ctl || return 1
  fi
  [ -d "$bt_lock_dir" ] && [ ! -L "$bt_lock_dir" ] && [ -w "$bt_lock_dir" ] || return 1
  bt_lock=$bt_lock_dir/.pulsar-bt-lock
  if [ -e "$bt_lock" ] || [ -L "$bt_lock" ]; then
    [ ! -L "$bt_lock" ] && [ -f "$bt_lock" ] || return 1
    lock_uid=$(id -u) || return 2
    lock_meta=$("$D/pulsar-meta" mode "$bt_lock") || return 2
    [ "$lock_meta" = "$lock_uid:600" ] || return 1
  fi
  printf '%s\n' "$bt_lock"
}

bt_owner_lock_capable() {
  command -v dbus-send >/dev/null 2>&1 && bt_owner_lock_path >/dev/null || return 1
  [ "${PULSAR_BT_OWNER:-}" = "$bt_test_owner" ] || bt_test_clear
}

# Снимок нельзя прочитать до блокировки: другой возврат мог уже его заменить.
bt_locked() (
  bt_lock=$1
  shift
  umask 077
  exec 8>>"$bt_lock" || return 1
  flock -x 8 || return 1
  "$@"
)

bt_for_owners() {
  [ "${PULSAR_BT_OWNER:-}" != "$bt_test_owner" ] || return 1
  if command -v flock >/dev/null 2>&1; then
    bt_lock=$(bt_owner_lock_path) || return
    bt_locked "$bt_lock" bt_for_owners_locked "$@"
  else
    bt_for_owners_locked bt_no_lock
  fi
}

bt_no_lock() {
  # Без flock новый захват запрещён, но станции без снимка не нужен возврат.
  bt_lock_uid=$(id -u) || return 1
  for bt_marker in "$bt_owner" "$bt_owner.pending"; do
    bt_exists "$bt_marker" || continue
    bt_marker_uid=$("$D/pulsar-meta" uid "$bt_marker" 2>/dev/null) || {
      [ "$?" = 3 ] && continue
      bt_exists "$bt_marker" || continue
      bt_error bt_marker_owner
      return 2
    }
    [ "$bt_marker_uid" != "$bt_lock_uid" ] || { bt_error bt_flock_required; return 1; }
  done
}

bt_for_owners_locked() {
  bt_test_wait || return 1
  if [ -z "${PULSAR_BT_OWNER:-}" ]; then
    bt_owner=$bt_legacy
    "$@" || return
  fi
  bt_owner=$(bt_owner_path) || return 0
  "$@"
}

service_lock() (
  service_flock=$1
  shift
  # Для неуправляемой станции без flock нет снимка нового протокола.
  if ! command -v flock >/dev/null 2>&1; then "$@"; return; fi
  umask 077
  exec 7>>"$D/.pulsar-launch-lock" && flock "$service_flock" 7 || return 1
  "$@"
)

service_locked() { service_lock -x "$@"; }
service_try_locked() { service_lock -xn "$@"; }

process_start() (
  case "$1" in ''|*[!0-9]*) return 1 ;; esac
  IFS= read -r ps_stat < "/proc/$1/stat" || return 1
  # После comm, который сам может содержать пробелы и скобки, идут поля 3–22.
  set -- ${ps_stat##*) }
  [ "$1" != Z ] && [ "$1" != X ] && [ -n "${20-}" ] && printf '%s\n' "${20}"
)

registered_daemon() {
  [ -f "$D/.pulsar-daemon" ] &&
    IFS=' ' read -r daemon_pid daemon_start daemon_extra < "$D/.pulsar-daemon" &&
    [ -z "$daemon_extra" ] && [ -n "$daemon_start" ] &&
    [ "$(process_start "$daemon_pid" 2>/dev/null)" = "$daemon_start" ]
}

daemon_running() {
  registered_daemon || pidof pulsar >/dev/null 2>&1
}

signal_daemon() {
  if registered_daemon; then kill "-$1" "$daemon_pid" 2>/dev/null; fi
  # Совместимость с уже запущенным старым supervisor.
  if pidof pulsar >/dev/null 2>&1; then
    if [ "$1" = KILL ]; then killall -9 pulsar 2>/dev/null
    else killall pulsar 2>/dev/null; fi
  fi
}

# SIGTERM, wait up to 10 s for the process to go, then SIGKILL. Returns 1 if it is still there.
stop_daemon() {
  daemon_running || return 0
  signal_daemon TERM
  i=0
  while [ $i -lt 10 ] && daemon_running; do sleep 1; i=$((i + 1)); done
  if daemon_running; then
    msg killing_daemon
    signal_daemon KILL
    i=0
    while [ $i -lt 5 ] && daemon_running; do sleep 1; i=$((i + 1)); done
  fi
  ! daemon_running
}

restart_daemon() { service_locked stop_daemon; }

# Starts supervise.sh unless one runs; waits until it does. Ignores SIGHUP: when called through
# `adb shell`, the session ends right after this script and would otherwise kill it before setsid().
start_supervisor() { service_locked start_supervisor_locked; }

start_supervisor_locked() {
  [ -f "$D/enabled" ] || return 1
  bt_start_deferred=0
  bt_test_wait
  case $? in
    0) ;;
    2)
      # Если передача управления уже состоялась, supervisor продолжит проверку.
      ! pidof quasar_launcher2 maind >/dev/null 2>&1 || return 1
      bt_start_deferred=1 ;;
    *) return 1 ;;
  esac
  pidof supervise.sh >/dev/null 2>&1 && return 0
  (trap '' HUP; PULSAR_WAIT_BT_ADMISSION=$bt_start_deferred exec setsid "$D/supervise.sh" 7>&- </dev/null >/dev/null 2>&1) &
  i=0
  while [ $i -lt 3 ] && ! pidof supervise.sh >/dev/null 2>&1; do
    sleep 1
    i=$((i + 1))
  done
  pidof supervise.sh >/dev/null 2>&1
}

enable_ready() {
  if pidof supervise.sh >/dev/null 2>&1 && ! daemon_running; then
    msg supervisor_without_daemon >&2
    return 1
  fi
}

enable_preflight() {
  require_meta || return 2
  bt_service_clear
}

enable_locked() {
  # Проверка может повториться под блокировкой, пока штатный стек ещё работает.
  bt_retry_metadata enable_preflight && enable_ready || return 1
  touch "$D/enabled" || return 1
  "$Q" stop >/dev/null 2>&1 7>&-
  start_supervisor_locked
}

# Супервизор регистрирует демон под той же блокировкой: ждём уже после её снятия.
enable_wait() {
  i=0
  while [ -f "$D/enabled" ] && pidof supervise.sh >/dev/null 2>&1; do
    if daemon_running && ! pidof quasar_launcher2 maind >/dev/null 2>&1; then
      msg enabled
      return 0
    fi
    if [ "$i" -ge 3 ]; then
      msg startup_pending >&2
      return 76
    fi
    sleep 1
    i=$((i + 1))
  done
  msg supervisor_exited_early >&2
  return 1
}

disable_locked() {
  bt_service_clear || return 1
  rm -f "$D/enabled" || return 1
  stop_service_locked || return 1
  bt_retry_metadata bt_for_owners bt_restore ||
    { msg disable_restore_failed >&2; return 1; }
  bt_test_wait && [ ! -f "$D/enabled" ] || return 1
  pidof quasar_launcher2 >/dev/null 2>&1 || "$Q" start >/dev/null 2>&1 7>&- || return 1
  rm -f "$D/boot-error"
  msg disabled
}

# After stopping the daemon: the supervisor restarts it; start one if `enabled` but none runs.
restarted() {
  if [ -f "$D/enabled" ] && [ -x "$D/supervise.sh" ] && ! pidof supervise.sh >/dev/null 2>&1; then
    start_supervisor || { msg supervisor_start_failed >&2; return 1; }
    msg supervisor_started
  else
    msg supervisor_restarts
  fi
}

# SIGTERM to every supervise.sh (incl. its log-rotation subshell); a supervisor only acts on it when
# its child exits, so call this before stop_daemon. SIGKILL after the wait if one lingers.
stop_supervisors() {
  pidof supervise.sh >/dev/null 2>&1 || return 0
  killall supervise.sh 2>/dev/null
}

wait_supervisors_gone() {
  i=0
  while [ $i -lt 5 ] && pidof supervise.sh >/dev/null 2>&1; do sleep 1; i=$((i + 1)); done
  pidof supervise.sh >/dev/null 2>&1 && { killall -9 supervise.sh 2>/dev/null; sleep 1; }
  ! pidof supervise.sh >/dev/null 2>&1
}

stop_service() {
  service_locked stop_service_locked
}

stop_service_locked() {
  stop_supervisors
  stop_daemon || { msg daemon_did_not_exit >&2; return 1; }
  wait_supervisors_gone || { msg supervisor_still_running >&2; return 1; }
  # Старый supervisor не регистрирует ребёнка и не берёт блокировку запуска.
  stop_daemon || { msg daemon_did_not_exit >&2; return 1; }
  rm -f "$D/.pulsar-daemon"
}

bt_error() { msg "$@" "$bt_owner" >&2; return 1; }

bt_effective_uid() { awk '$1 == "Uid:" { print $3; exit }' "$1/status" 2>/dev/null; }

bt_player_running() {
  # Штатный init-скрипт сверяет и exe (-x), и имя процесса (-n), а не только pidfile.
  for bt_pid in "$bt_proc"/[0-9]*; do
    { IFS= read -r bt_comm < "$bt_pid/comm"; } 2>/dev/null || continue
    [ "$bt_comm" = bluealsa-aplay ] &&
      [ "$(readlink "$bt_pid/exe" 2>/dev/null)" = "$bt_player" ] &&
      [ "$(bt_effective_uid "$bt_pid")" = "$bt_uid" ] &&
      return 0
  done
  return 1
}

bt_bluez_owner() {
  bt_reply=$(dbus-send --system --print-reply --reply-timeout=2000 --dest=org.freedesktop.DBus \
    /org/freedesktop/DBus org.freedesktop.DBus.GetNameOwner string:org.bluez) || return 1
  printf '%s\n' "$bt_reply" | awk '
    $1 == "string" && NF == 2 && $2 ~ /^":[0-9]+(\.[0-9]+)+"$/ {
      owner = substr($2, 2, length($2) - 2); count++
    }
    END { if (count == 1) print owner; else exit 1 }
  '
}

bt_pin_bluez() {
  bt_bluez=$(bt_bluez_owner) || bt_error bt_bluez_owner
}

bt_same_bluez() {
  [ "$(bt_bluez_owner)" = "$bt_bluez" ] || bt_error bt_bluez_changed
}

bt_restore_flag() {
  bt_value=false
  [ "$2" = 0 ] || bt_value=true
  dbus-send --system --print-reply --reply-timeout=2000 "--dest=$bt_bluez" /org/bluez/hci0 \
    org.freedesktop.DBus.Properties.Set string:org.bluez.Adapter1 "string:$1" \
    "variant:boolean:$bt_value" >/dev/null || bt_error bt_restore_flag "$1"
}

bt_read_owner() {
  bt_flags=
  [ -L "$bt_owner" ] || [ -e "$bt_owner" ] || return 0
  bt_uid=$(id -u) || return 1
  bt_meta=$("$D/pulsar-meta" snapshot "$bt_owner" 2>/dev/null) || {
    [ "$?" = 3 ] && return 0
    bt_exists "$bt_owner" || return 0
    bt_error bt_snapshot_metadata
    return 2
  }
  # Чужой объект по старому пути в /tmp не мог появиться при нашем захвате.
  if [ "${bt_meta%%:*}" != "$bt_uid" ]; then
    [ "$bt_owner" != "$bt_test_owner" ] || { bt_error bt_foreign_test_snapshot; return 1; }
    return 0
  fi
  [ ! -L "$bt_owner" ] && [ -f "$bt_owner" ] &&
    { [ "$bt_meta" = "$bt_uid:600:6" ] || [ "$bt_meta" = "$bt_uid:600:9" ]; } ||
    { bt_error bt_invalid_snapshot_file; return 1; }
  # Точка сохраняет перевод строки при подстановке; читаем не более девяти байт.
  bt_flags=$(head -c 9 "$bt_owner" && printf .) || return 1
  case "$bt_meta:$bt_flags" in
    "$bt_uid:600:9:v2 "[01]' '[01]' '[01]'
.') bt_flags=${bt_flags#v2 }; bt_flags=${bt_flags%??} ;;
    "$bt_uid:600:6:"[01]' '[01]' '[01]'
.') bt_flags=${bt_flags%??} ;;
    *) bt_error bt_invalid_snapshot_format; return 1 ;;
  esac
}

bt_stopped() {
  bt_proc=${PULSAR_BT_PROC:-/proc}
  bt_pids= bt_test_exe=
  if [ "${bt_owner##*/}" = bt-owner ]; then bt_test_exe=${bt_owner%/*}/pulsar; fi
  bt_candidates=$(pidof pulsar)
  if [ "$bt_owner" != "$bt_test_owner" ] && registered_daemon; then
    # PID известен и до exec, когда exe и имя ещё принадлежат оболочке.
    if [ "${1-}" != --self ] || [ "$daemon_pid" != "$PPID" ]; then
      bt_error bt_daemon_running
      return 1
    fi
  fi
  for bt_pid in $bt_candidates; do
    case "$bt_pid" in ''|*[!0-9]*) continue ;; esac
    [ "$(bt_effective_uid "$bt_proc/$bt_pid")" = "$bt_uid" ] || continue
    bt_exe=$(readlink "$bt_proc/$bt_pid/exe" 2>/dev/null) || continue
    case "${bt_exe%' (deleted)'}" in
      "$D/pulsar"|"$D"/.pulsar-bt-executable.*/pulsar|"$bt_test_exe") ;;
      *) continue ;;
    esac
    bt_pids=${bt_pids:+$bt_pids }$bt_pid
  done
  if [ "${1-}" = --self ]; then
    [ "$bt_pids" = "$PPID" ] || { bt_error bt_not_sole_daemon; return 1; }
  elif [ -n "$bt_pids" ]; then
    bt_error bt_daemon_running
    return 1
  fi
}

bt_hide() {
  bt_read_owner || return 1
  [ -n "$bt_flags" ] || return 0
  bt_stopped || return 1
  # Обе записи должны попасть в один экземпляр BlueZ, даже если имя перехватили.
  bt_pin_bluez || return 1
  bt_ok=0
  bt_restore_flag Discoverable 0 || bt_ok=1
  bt_restore_flag Pairable 0 || bt_ok=1
  [ "$bt_ok" = 0 ] && bt_same_bluez
}

bt_restore_pending() {
  [ ! -L "$bt_pending" ] && [ -f "$bt_pending" ] ||
    { bt_error bt_invalid_pending_file; return 1; }
  pending_meta=$("$D/pulsar-meta" snapshot "$bt_pending" 2>/dev/null) ||
    { bt_error bt_pending_metadata; return 2; }
  [ "$pending_meta" = "$bt_uid:600:0" ] || bt_error bt_invalid_pending_file
}

# Те же ключи и проверка клиентов, что в supervise.sh перед запуском Pulsar.
clear_dmix() {
  segs=$(ipcs -m 2>/dev/null) || return 0
  busy=0
  for k in 400 401 8e5 8e6; do
    n=$(printf '%s\n' "$segs" | awk -v k="0x00000$k" '$1 == k { print $6; exit }')
    if [ "$n" = 0 ]; then ipcrm -M "0x$k" || return 1
    elif [ -n "$n" ]; then busy=1
    fi
  done
  for k in 400 8e5; do
    if [ "$busy" = 0 ] && ipcs -s 2>/dev/null | awk -v k="0x00000$k" '$1 == k { f = 1 } END { exit !f }'; then
      ipcrm -S "0x$k" || return 1
    fi
  done
}

bt_restore() {
  bt_read_owner || return
  bt_pending=$bt_owner.pending
  if [ "$bt_owner" = "$bt_legacy" ]; then
    # В общем /tmp не создаём новый маркер и не трогаем чужие файлы.
    if bt_exists "$bt_pending"; then
      bt_uid=$(id -u) || return 1
      if bt_meta=$("$D/pulsar-meta" uid "$bt_pending" 2>/dev/null); then
        [ "$bt_meta" = "$bt_uid" ] || bt_pending=
      elif [ "$?" = 3 ] || ! bt_exists "$bt_pending"; then
        bt_pending=
      else
        bt_error bt_marker_owner
        return 2
      fi
    else
      bt_pending=
    fi
  fi
  if [ -z "$bt_flags" ]; then
    [ -n "$bt_pending" ] && { [ -e "$bt_pending" ] || [ -L "$bt_pending" ]; } || return 0
    bt_uid=$(id -u) || return 1
    bt_restore_pending && bt_stopped "${1-}" && rm -f "$bt_pending"
    return
  fi
  bt_stopped "${1-}" || return 1
  if [ -n "$bt_pending" ]; then
    if [ "$bt_owner" != "$bt_legacy" ] && [ ! -e "$bt_pending" ] && [ ! -L "$bt_pending" ]; then
      (umask 077; set -C; : > "$bt_pending") ||
        { bt_error bt_create_pending; return 1; }
    fi
    bt_restore_pending || return
  fi

  # Пространство пути подменяется только для изолированной проверки протокола.
  bt_init=${PULSAR_BT_INIT:-/etc/init.d/S53bluealsa-aplay}
  if [ "${bt_flags##* }" = 1 ]; then
    bt_player=$(readlink -f /usr/bin/bluealsa-aplay) &&
      [ -x "$bt_player" ] && [ -x "$bt_init" ] && [ -d "$bt_proc" ] ||
      { bt_error bt_player_unavailable; return 1; }
  fi
  bt_discover=${bt_flags#* }
  bt_pin_bluez &&
    bt_restore_flag Pairable "${bt_flags%% *}" &&
    bt_restore_flag Discoverable "${bt_discover%% *}" || return 1
  if [ "${bt_flags##* }" = 1 ] && ! bt_player_running; then
    if [ "${1-}" != --self ] && [ "$bt_owner" != "$bt_test_owner" ]; then
      clear_dmix || { bt_error bt_clear_dmix; return 1; }
    fi
    bt_same_bluez || return 1
    # Init-скрипт не должен передать блокировки запущенному проигрывателю.
    "$bt_init" start 7>&- 8>&- 9>&- || { bt_error bt_player_start; return 1; }
    bt_wait=0
    while ! bt_player_running; do
      [ "$bt_wait" -lt 3 ] || { bt_error bt_player_absent; return 1; }
      sleep 1
      bt_wait=$((bt_wait + 1))
    done
  fi
  # В том числе если BlueZ сменился, пока поднимался штатный player.
  bt_same_bluez || return 1
  # При остановке между удалениями остаётся безопасный пустой маркер.
  rm -f "$bt_owner" && { [ -z "$bt_pending" ] || rm -f "$bt_pending"; } ||
    bt_error bt_restore_incomplete
}

rollback_resume() {
  [ ! -f "$D/enabled" ] || start_supervisor_locked ||
    { msg rollback_start_failed >&2; return 1; }
}

rollback_locked() (
  cd "$D" || exit 1
  # Пока копия не готова, рабочую службу не останавливаем.
  rb=$(mktemp .pulsar-rollback.XXXXXX) || exit 1
  trap 'rm -f "$rb"' EXIT
  cp -p pulsar.prev "$rb" && [ -x "$rb" ] || exit 1
  stop_service_locked || exit 1
  if ! bt_for_owners bt_restore; then
    # Бинарь ещё не заменён. Supervisor повторит незавершённый возврат.
    rollback_resume
    exit 1
  fi
  # Перед повторным использованием временного пути закрепляем действующий запрет захвата.
  if [ pulsar -ef pulsar.bt-blocked.next ]; then
    mv -f pulsar.bt-blocked.next pulsar.bt-blocked || { rollback_resume; exit 1; }
  fi
  # Сохраняем текущий бинарь, не снимая его с рабочего пути до атомарной замены.
  if { [ pulsar -ef pulsar.bad ] || ln -f pulsar pulsar.bad; } &&
    rm -f pulsar.bt-blocked.next && ln "$rb" pulsar.bt-blocked.next &&
    [ "$rb" -ef pulsar.bt-blocked.next ] &&
    mv -f "$rb" pulsar; then
    # Пока запрет не перенесён на постоянный путь, supervisor учтёт временный.
    mv -f pulsar.bt-blocked.next pulsar.bt-blocked
    sync
    rollback_resume || exit 1
    if [ -f "$D/enabled" ]; then msg supervisor_reloaded
    else msg supervisor_stopped; fi
  else
    rm -f pulsar.bt-blocked.next
    msg rollback_replace_failed >&2
    rollback_resume
    exit 1
  fi
)

rollback() {
  command -v flock >/dev/null 2>&1 ||
    { msg rollback_flock_required >&2; return 1; }
  service_try_locked rollback_locked
}

valid_key() { # 44 base64 chars (32 bytes + one '='), and 32 bytes when a decoder exists
  case "$1" in
    *[!A-Za-z0-9+/=]*) return 1 ;;
  esac
  [ ${#1} -eq 44 ] || return 1
  case "$1" in *=) ;; *) return 1 ;; esac
  if command -v base64 >/dev/null 2>&1; then
    [ "$(printf '%s' "$1" | base64 -d 2>/dev/null | wc -c)" -eq 32 ] || return 1
  fi
}

case "$1" in
  disable|restart|reload|rollback) require_meta || exit 1 ;;
  api-key) [ -z "${2-}" ] || require_meta || exit 1 ;;
  bt-restore)
    case "$#:${2-}" in
      1:|2:--self|2:--test|2:--hide|2:--test-check|2:--owner-lock-path|2:--owner-lock|2:--check)
        require_meta || exit 1 ;;
    esac ;;
esac

case "$1" in
  enable)
    enable_ready && bt_retry_metadata enable_preflight || exit 1
    if [ ! -x "$D/pulsar" ] || [ ! -x "$D/supervise.sh" ]; then
      msg missing_executable "$D" >&2
      exit 1
    fi
    service_locked enable_locked || { msg supervisor_start_failed >&2; exit 1; }
    enable_wait
    ;;
  disable)
    service_locked disable_locked
    ;;
  restart)
    bt_retry_metadata bt_service_clear || exit 1
    if restart_daemon; then
      restarted
    else
      msg daemon_did_not_exit >&2
      exit 1
    fi
    ;;
  reload)
    case "$#:${2-}" in 1:|2:--stop) ;; *) exit 2 ;; esac
    bt_service_clear || exit 1
    stop_service || exit 1
    if [ "${2-}" = --stop ]; then
      # 75: остановка подтверждена, не удалось только скрыть окно Bluetooth.
      service_locked bt_for_owners bt_hide && exit 0
      exit 75
    fi
    if [ -f "$D/enabled" ] && [ -x "$D/supervise.sh" ]; then
      # Новый supervisor дождётся возврата владения или перезапустит демон для
      # восстановления BlueZ. Ошибка закрытия окна не должна оставить сервис выключенным.
      service_locked bt_for_owners bt_hide || msg hide_failed >&2
      start_supervisor || { msg supervisor_start_failed >&2; exit 1; }
      msg supervisor_reloaded
    else
      service_locked bt_for_owners bt_hide || exit 1
      msg supervisor_stopped
    fi
    ;;
  rollback)
    [ "$#" -eq 1 ] || exit 2
    bt_service_clear || exit 1
    rollback
    ;;
  boot-check)
    require_meta && bt_service_clear
    ;;
  status)
    if [ -f "$D/enabled" ]; then msg status_mode pulsar; else msg status_mode yandex; fi
    msg status_pids "$(pidof pulsar)" "$(pidof quasar_launcher2 maind)"
    ;;
  log)
    if [ -f "$D/boot-error" ]; then
      cat "$D/boot-error"
      [ -f /tmp/pulsar.log ] || exit 0
    fi
    tail -n "${2:-50}" /tmp/pulsar.log
    ;;
  api-key)
    case "${2-}" in
      "")
        if [ -s "$D/api_key" ]; then msg api_key_present; else msg api_key_absent; fi
        ;;
      clear)
        bt_service_clear || exit 1
        rm -f "$D/api_key"
        msg api_key_removed
        restart_daemon || { msg daemon_did_not_exit >&2; exit 1; }
        restarted
        ;;
      *)
        valid_key "$2" || { msg api_key_invalid >&2; exit 1; }
        bt_service_clear || exit 1
        (umask 077; printf '%s' "$2" > "$D/api_key.tmp") && chmod 600 "$D/api_key.tmp" && mv "$D/api_key.tmp" "$D/api_key" \
          || { rm -f "$D/api_key.tmp"; msg api_key_write_failed "$D" >&2; exit 1; }
        msg api_key_set
        restart_daemon || { msg daemon_did_not_exit >&2; exit 1; }
        restarted
        ;;
    esac
    ;;
  bt-restore)
    case "$#:${2-}" in
      1:) service_try_locked bt_for_owners bt_restore ;;
      2:--self)
        if [ "${PULSAR_BT_OWNER:-}" = "$bt_test_owner" ]; then
          bt_test_ctl && bt_lock=$(bt_owner_lock_path) && bt_locked "$bt_lock" bt_restore --self
        else
          bt_for_owners bt_restore --self
        fi ;;
      2:--test-check)
        PULSAR_BT_OWNER=$bt_test_owner bt_owner_lock_capable ;;
      2:--test)
        PULSAR_BT_OWNER=$bt_test_owner
        bt_test_ctl && bt_lock=$(bt_owner_lock_path) && bt_locked "$bt_lock" bt_restore ;;
      2:--hide) service_try_locked bt_for_owners bt_hide ;;
      2:--owner-path) bt_owner_path ;;
      2:--supported) : ;;
      2:--owner-lock-path) bt_owner_lock_path ;;
      2:--owner-lock)
        bt_owner_lock_capable && printf '%s\n' pulsar-bt-owner-lock/2 ;;
      2:--check) bt_owner_lock_capable ;;
      *) exit 2 ;;
    esac
    ;;
  *)
    msg usage "$0"
    exit 1
    ;;
esac
