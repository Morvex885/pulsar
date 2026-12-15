#!/bin/sh
# Keeps pulsar running while /data/pulsar/enabled exists.
# Log: /tmp/pulsar.log (tmpfs, rotated at 1 MB, one .1 kept).
#
# Exit status of the daemon: 0 = deliberate exit (SIGTERM from ctl.sh restart, the "Restart" button
# in Home Assistant): restart after 1 s, neither counted nor forgiven as a crash unless it ran
# < MINUP seconds. Anything else (non-zero, killed by a signal, e.g. 139 = SIGSEGV) is a crash.
# A "short crash" is one after a run of < LONG seconds. CRASHES consecutive short crashes: swap in
# pulsar.prev (the bad binary is kept as .bad) and try again; if that crash-loops too,
# remove `enabled` and give the speaker back to the Yandex stack (same as `ctl.sh disable`).
# Only a run of >= LONG seconds resets the count. Restart delay after a crash: 3 s, doubling up
# to 30 s.
#
# Stale ALSA dmix lock: the firmware's alsa-lib (patched by Yandex, Midi and Lite 2) does not start
# the dmix slave PCM on open; the first client to start does, and the dmix shm segment (ipc_key
# 1024 = 0x400 from the firmware's asound config, 0x401 = its mix buffer, semaphore 0x400) counts
# the running clients. A client that dies while playing (crash, SIGKILL, a test's kill -SEGV) never
# decrements the count, and nobody removes the segment: every later open reuses it, the slave stays
# PREPARED (never triggered) and writers block forever on the dmix timer, i.e. silence until a
# reboot. Before each launch (no pulsar running) segments nobody is attached to are removed.
#
# PULSAR_DIR, PULSAR_LOG, PULSAR_Q override the device paths (local dry runs).
D=${PULSAR_DIR:-/data/pulsar}
LOG=${PULSAR_LOG:-/tmp/pulsar.log}
Q=${PULSAR_Q:-/system/vendor/quasar/q}
BIN=$D/pulsar
MAXLOG=1000000
LONG=${PULSAR_LONG:-300}
CRASHES=5
MINUP=5
BACKOFF_MIN=3
BACKOFF_MAX=30

msg() {
  key=$1
  shift
  lang=ru
  # При каждом сообщении читаем последнее значение, не исполняя файл.
  { while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in
        language=*)
          line=${line#language=}
          case "${line%%[-_]*}" in [Ee][Nn]) lang=en ;; *) lang=ru ;; esac ;;
      esac
    done < "$D/state.conf"; } 2>/dev/null
  case "$key:$lang" in
    # i18n-begin
    meta_unavailable:ru) fmt='pulsar-meta недоступен: повторно запустите установщик Pulsar' ;;
    meta_unavailable:en) fmt='pulsar-meta unavailable: run the Pulsar installer again' ;;
    test_metadata:ru) fmt='Не удалось проверить метаданные тестового каталога Bluetooth' ;;
    test_metadata:en) fmt='Could not check the Bluetooth test directory metadata' ;;
    test_not_restored:ru) fmt='Bluetooth тестового экземпляра не восстановлен: выполните test-stop' ;;
    test_not_restored:en) fmt='Bluetooth ownership for the test instance has not been restored: run test-stop' ;;
    yandex_running:ru) fmt='Штатный стек уже запущен: для передачи управления выполните ctl.sh enable' ;;
    yandex_running:en) fmt='The Yandex stack is already running: run ctl.sh enable to hand over control' ;;
    marker_owner:ru) fmt='Не удалось определить владельца маркера Bluetooth: %s' ;;
    marker_owner:en) fmt='could not read Bluetooth marker owner: %s' ;;
    restore_failed:ru) fmt='Не удалось восстановить Bluetooth; другой бинарь и стек Яндекса не запускаются' ;;
    restore_failed:en) fmt='Bluetooth restore failed; not starting another binary or the Yandex stack' ;;
    marker_left:ru) fmt='После восстановления Bluetooth остался маркер владения' ;;
    marker_left:en) fmt='Bluetooth restore left an ownership marker in place' ;;
    no_binary:ru) fmt='Нет рабочего бинаря; Pulsar отключён, запускается стек Яндекса' ;;
    no_binary:en) fmt='no usable binary; disabled, starting the Yandex stack' ;;
    dmix_removed:ru) fmt='=== alsa: удалена зависшая блокировка dmix (%s) %s\n' ;;
    dmix_removed:en) fmt='=== alsa: removed stale dmix lock (%s) %s\n' ;;
    binary_missing:ru) fmt='%s отсутствует или не исполняется' ;;
    binary_missing:en) fmt='%s missing or not executable' ;;
    prev_restored:ru) fmt='Восстановлен бинарь .prev' ;;
    prev_restored:en) fmt='restored .prev' ;;
    binary_identity:ru) fmt='Не удалось определить inode %s; повторяем попытку' ;;
    binary_identity:en) fmt='could not identify %s; retrying' ;;
    snapshot_size:ru) fmt='Не удалось определить размер снимка Bluetooth: %s' ;;
    snapshot_size:en) fmt='could not read Bluetooth snapshot size: %s' ;;
    daemon_running:ru) fmt='pulsar ещё работает (PID %s); второй экземпляр не запускается' ;;
    daemon_running:en) fmt='pulsar is still running (pid %s); not starting another instance' ;;
    register_child:ru) fmt='Не удалось зарегистрировать дочерний процесс pulsar' ;;
    register_child:en) fmt='could not register pulsar child' ;;
    daemon_exit:ru) fmt='=== exit %d через %d с %s\n' ;;
    daemon_exit:en) fmt='=== exit %d after %ds %s\n' ;;
    close_pairing:ru) fmt='Не удалось сбросить флаги сопряжения Bluetooth после выхода демона' ;;
    close_pairing:en) fmt='Bluetooth pairing flags could not be closed after daemon exit' ;;
    rollback:ru) fmt='Сбоев подряд за короткое время: %d; восстановлен .prev (неисправный бинарь сохранён как .bad)' ;;
    rollback:en) fmt='%d short crashes in a row, rolled back to .prev (bad binary kept as .bad)' ;;
    rollback_api_key:ru) fmt='Сбоев подряд за короткое время: %d; восстановлен .prev (неисправный бинарь сохранён как .bad); задан api_key: предыдущий бинарь может не поддерживать шифрование API, поэтому Home Assistant (где сохранён ключ) может не подключиться — удалите ключ в HA или добавьте устройство заново' ;;
    rollback_api_key:en) fmt='%d short crashes in a row, rolled back to .prev (bad binary kept as .bad); api_key is set: the previous binary may not support API encryption, so Home Assistant (which holds the key) may be unable to connect - remove the key in HA or re-add the device' ;;
    crashes_after_rollback:ru) fmt='Сбоев подряд за короткое время: %d, в том числе с восстановленным .prev; Pulsar отключён, запускается стек Яндекса' ;;
    crashes_after_rollback:en) fmt='%d short crashes in a row, also with the rolled-back .prev; disabled, starting the Yandex stack' ;;
    crashes_no_previous:ru) fmt='Сбоев подряд за короткое время: %d, нет другого предыдущего бинаря для отката; Pulsar отключён, запускается стек Яндекса' ;;
    crashes_no_previous:en) fmt='%d short crashes in a row, no different previous binary to fall back to; disabled, starting the Yandex stack' ;;
    # i18n-end
  esac
  printf "$fmt" "$@"
}

# Seconds since boot: unaffected by clock steps (NTP / time from Home Assistant).
uptime_s() { read -r u _ < /proc/uptime; echo "${u%%.*}"; }

# Copy-truncate: the daemon keeps its append-mode descriptor, so a rename would not stop growth.
rotate() {
  if [ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt $MAXLOG ]; then
    cp "$LOG" "$LOG.1" && : > "$LOG"
  fi
}

say() {
  {
    printf '=== supervise: '
    msg "$@"
    printf ' %s\n' "$(date)"
  } >> "$LOG"
}

meta_ready() {
  meta_id=$("$D/pulsar-meta" identity "$D" 2>/dev/null) || return 1
  case "$meta_id" in *[!0-9:]*|:*|*:|*:*:*) return 1 ;; *:*) return 0 ;; *) return 1 ;; esac
}
if ! meta_ready; then
  { printf '=== supervise: '; msg meta_unavailable; printf '\n'; } > "$D/boot-error"
  # boot и ctl могли уже остановить штатный стек после успешной проверки.
  while :; do
    [ -f "$D/enabled" ] && ! pidof quasar_launcher2 maind >/dev/null 2>&1 || exit 1
    sleep "$BACKOFF_MIN"
    [ -f "$D/enabled" ] || exit 1
    if meta_ready; then
      ! pidof quasar_launcher2 maind >/dev/null 2>&1 || exit 1
      break
    fi
  done
fi

# Старая ctl.sh не гарантирует возврат player при disable или откате.
bt_allowed=${PULSAR_BT_MANAGED:-1}
bt_owner=$("$D/ctl.sh" bt-restore --owner-path 2>/dev/null) || bt_owner=
bt_legacy=/tmp/pulsar-bt-owner
bt_blocked=$BIN.bt-blocked
bt_next=$bt_blocked.next
# Каталог /data/pulsar доверенный, как и ctl.sh. Запускаем закреплённый на эту
# загрузку inode; имя pulsar нужно для pidof.
boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
bt_runtime= bt_executable=
case "$boot_id" in
  ''|*[!0-9a-f-]*) boot_id= ;;
  *) bt_runtime=$D/.pulsar-bt-executable.$boot_id; bt_executable=$bt_runtime/pulsar ;;
esac

bt_blocked_now() { [ "$BIN" -ef "$bt_blocked" ] || [ "$BIN" -ef "$bt_next" ]; }
bt_pinned_now() { [ ! -L "$bt_executable" ] && [ "$BIN" -ef "$bt_executable" ]; }
bt_exists() { [ -e "$1" ] || [ -L "$1" ]; }
bt_pending() { [ -n "$bt_owner" ] && { bt_exists "$bt_owner" || bt_exists "$bt_owner.pending"; }; }

bt_test_reserved() {
  bt_exists "$bt_test_dir/bt-reserved" || bt_exists "$bt_test_dir/bt-owner" ||
    bt_exists "$bt_test_dir/bt-owner.pending"
}

bt_test_clear() {
  # Проверяем здесь, даже если установленная ctl.sh ещё не знает о тестовом снимке.
  bt_test_dir=/tmp/pulsar-test
  [ -d "$bt_test_dir" ] && [ ! -L "$bt_test_dir" ] || return 0
  bt_test_reserved || return 0
  bt_test_uid=$(id -u) || return 1
  bt_test_mode=$("$D/pulsar-meta" mode "$bt_test_dir" 2>/dev/null) || {
    [ "$?" = 3 ] && return 0
    bt_exists "$bt_test_dir" || return 0
    say test_metadata
    return 2
  }
  [ "$bt_test_mode" = "$bt_test_uid:700" ] && bt_test_reserved || return 0
  say test_not_restored
  return 1
}

bt_test_wait() {
  while :; do
    bt_test_clear
    case $? in 0) return 0 ;; 1) return 1 ;; esac
    [ -f "$D/enabled" ] || return 1
    sleep "$BACKOFF_MIN"
  done
}

deferred_handoff_clear() {
  if [ "${PULSAR_WAIT_BT_ADMISSION:-0}" = 1 ] && pidof quasar_launcher2 maind >/dev/null 2>&1; then
    say yandex_running
    # ctl сам берёт блокировку запуска перед возвратом снимка.
    exec 7>&-
    restore_legacy_bt && wait_restore_bt || return 1
    return 1
  fi
}

remember_bt_executable() {
  [ -n "$bt_executable" ] && [ -n "$bt_owner" ] || return 1
  bt_pinned_now && return 0
  # При замене бинаря не перепривязываем снимок к чужому inode.
  bt_protocol_inode= bt_protocol=
  bt_pending && return 1
  if [ -z "${PULSAR_BT_OWNER:-}" ]; then
    # Новый boot_id не должен применять флаги от предыдущей загрузки.
    for old in "$D"/.pulsar-bt-owner.*; do
      [ "$old" = "$bt_owner" ] || [ "$old" = "$bt_owner.pending" ] || rm -f "$old" || return 1
    done
  fi
  for old in "$D"/.pulsar-bt-executable.*; do
    if [ -d "$old" ]; then
      rm -f "$old/pulsar" && rmdir "$old" || return 1
    else
      rm -f "$old" || return 1
    fi
  done
  mkdir "$bt_runtime" && ln "$BIN" "$bt_executable"
}

bt_protocol_supported() {
  probe_inode=$("$D/pulsar-meta" identity "$bt_executable") || return 2
  if [ "$probe_inode" != "$bt_protocol_inode" ]; then
    # Первый аргумент --version безопасен и для старого демона.
    probe_output=$(mktemp "$D/.bt-probe.XXXXXX") || return 2
    probe_result=2
    if "$bt_executable" --version --supervisor-protocol > "$probe_output" 2>/dev/null; then
      if printf 'pulsar-bt-managed/1\n' | cmp -s "$probe_output" -; then
        probe_result=0
      elif awk 'NR == 1 && /^pulsar [^[:space:]]+$/ { version = 1 }
        END { exit !(NR == 1 && version) }' "$probe_output"; then
        probe_result=1
      fi
    fi
    rm -f "$probe_output" || return 2
    [ "$probe_result" != 2 ] &&
      [ "$probe_inode" = "$("$D/pulsar-meta" identity "$bt_executable")" ] || return 2
    bt_protocol_inode=$probe_inode bt_protocol=$probe_result
  fi
  return "$bt_protocol"
}

# 1: маркер исчез или принадлежит другому UID; 2: существующий маркер не проверен.
our_marker() {
  bt_exists "$1" || return 1
  marker_uid=$("$D/pulsar-meta" uid "$1" 2>/dev/null) || {
    [ "$?" = 3 ] && return 1
    bt_exists "$1" || return 1
    say marker_owner "$1"
    return 2
  }
  [ "$marker_uid" = "$2" ]
}

restore_bt() {
  restore_owner=${1:-$bt_owner}
  if [ -n "$restore_owner" ] && { bt_exists "$restore_owner" || bt_exists "$restore_owner.pending"; }; then
    if ! PULSAR_BT_OWNER=$restore_owner "$D/ctl.sh" bt-restore >> "$LOG" 2>&1; then
      say restore_failed
      return 1
    fi
    # Старый ctl мог вернуть успех, не зная о снимке или маркере передачи.
    restore_uid=$(id -u) || return 1
    for marker in "$restore_owner" "$restore_owner.pending"; do
      our_marker "$marker" "$restore_uid"
      case $? in
        0) say marker_left; return 1 ;;
        2) return 1 ;;
      esac
    done
  fi
  return 0
}

# Не запускать ни один стек, пока владение не возвращено. При disable решение
# о запуске штатного стека принимает ctl.sh, а не ожидающий supervisor.
wait_restore_bt() {
  restore_delay=$BACKOFF_MIN
  while [ -f "$D/enabled" ]; do
    bt_test_wait || return 1
    if restore_bt "$@"; then
      [ -f "$D/enabled" ]
      return
    fi
    sleep "$restore_delay"
    restore_delay=$((restore_delay * 2))
    [ "$restore_delay" -le "$BACKOFF_MAX" ] || restore_delay=$BACKOFF_MAX
  done
  return 1
}

restore_legacy_bt() {
  [ -z "${PULSAR_BT_OWNER:-}" ] || return 0
  legacy_uid=$(id -u) || return 1
  for legacy_marker in "$bt_legacy" "$bt_legacy.pending"; do
    while [ -f "$D/enabled" ]; do
      our_marker "$legacy_marker" "$legacy_uid"
      case $? in
        0)
          # Старый снимок не связан с новым путём и не должен пережить новый захват.
          wait_restore_bt "$bt_legacy"
          return ;;
        1) break ;;
        2) rotate; sleep "$BACKOFF_MIN" ;;
      esac
    done
  done
}

install_prev() {
  # Запрет на захват для текущего бинаря действует до замены рабочего пути.
  if [ "$BIN" -ef "$bt_next" ]; then mv -f "$bt_next" "$bt_blocked" || return 1; fi
  rm -f "$BIN.tmp" "$bt_next" && cp -p "$BIN.prev" "$BIN.tmp" &&
    ln "$BIN.tmp" "$bt_next" && mv -f "$BIN.tmp" "$BIN" ||
    { rm -f "$BIN.tmp" "$bt_next"; return 1; }
}

give_back() { # Возврат стека Яндекса, как в ctl.sh disable.
  wait_restore_bt || exit 0
  bt_test_wait || exit 1
  # Не прерываем переход из-за временной ошибки после снятия enabled.
  [ -f "$D/enabled" ] && rm -f "$D/enabled" || exit 1
  say "$@"
  pidof quasar_launcher2 >/dev/null 2>&1 || "$Q" start >/dev/null 2>&1
  exit 1
}

clear_dmix() {
  segs=$(ipcs -m 2>/dev/null) || return 0
  removed= busy=0
  # 0x400/0x401: the firmware's speakers dmix; 0x8e5/0x8e6: the Mini's minidmix.
  for k in 400 401 8e5 8e6; do
    n=$(echo "$segs" | awk -v k="0x00000$k" '$1 == k { print $6; exit }')
    if [ "$n" = 0 ]; then
      ipcrm -M "0x$k" && removed="$removed shm 0x$k"
    elif [ -n "$n" ]; then
      busy=1
    fi
  done
  for k in 400 8e5; do
    if [ $busy = 0 ] && ipcs -s 2>/dev/null | awk -v k="0x00000$k" '$1 == k { f = 1 } END { exit !f }'; then
      ipcrm -S "0x$k" && removed="$removed sem 0x$k"
    fi
  done
  [ -z "$removed" ] || msg dmix_removed "${removed# }" "$(date)" >> "$LOG"
}

# Запись находится в доверенном $D; starttime отличает ребёнка от повторно
# использованного PID. Ребёнок не проходит до exec без этой записи.
daemon_record=$D/.pulsar-daemon
launch_lock=$D/.pulsar-launch-lock

process_start() (
  case "$1" in ''|*[!0-9]*) return 1 ;; esac
  IFS= read -r ps_stat < "/proc/$1/stat" || return 1
  set -- ${ps_stat##*) }
  [ "$1" != Z ] && [ "$1" != X ] && [ -n "${20-}" ] && printf '%s\n' "${20}"
)

registered_daemon() {
  [ -f "$daemon_record" ] &&
    IFS=' ' read -r daemon_pid daemon_start daemon_extra < "$daemon_record" &&
    [ -z "$daemon_extra" ] && [ -n "$daemon_start" ] &&
    [ "$(process_start "$daemon_pid" 2>/dev/null)" = "$daemon_start" ]
}

launch_daemon() {
  # Сбросить унаследованную блокировку родителя и дождаться регистрации.
  exec 7>&-
  if [ "$have_flock" = 1 ]; then
    exec 7>>"$launch_lock" && flock -x 7 || exit 1
  fi
  IFS=' ' read -r child_pid _ < /proc/self/stat || exit 1
  while ! registered_daemon || [ "$daemon_pid" != "$child_pid" ]; do
    [ "$have_flock" = 0 ] &&
      [ "$(process_start "$$" 2>/dev/null)" = "$supervisor_start" ] || exit 1
    sleep 1
  done
  exec 7>&-
  # После новой попытки запуска причину отказа нужно искать в логе демона.
  [ ! -e "$D/boot-error" ] || rm -f "$D/boot-error"
  PULSAR_BT_MANAGED=$bt_managed PULSAR_BT_OWNER=$bt_owner PULSAR_INSTALLED_BINARY=$installed_binary \
    exec "$launch" "$D/state.conf"
}

( while sleep 60; do rotate; done ) &
ROT=$!
# busybox ash does not run an EXIT trap on SIGTERM: clean up in the signal traps themselves.
trap 'kill $ROT 2>/dev/null; exit 143' TERM INT HUP
trap 'kill $ROT 2>/dev/null' EXIT

have_flock=0
if command -v flock >/dev/null 2>&1; then
  have_flock=1
else
  # Без flock ctl не может подтвердить BT-протокол. Регистрацию PID
  # всё равно надо дождаться: родитель может умереть до записи.
  supervisor_start=$(process_start "$$") || exit 1
fi

fails=0 swapped=0 backoff=$BACKOFF_MIN last_inode= bt_protocol_inode= bt_protocol=
bt_test_wait && deferred_handoff_clear || exit 1
restore_legacy_bt || exit 0
if [ -z "$bt_owner" ] && [ -n "$boot_id" ]; then
  # Если ctl заменили старой версией, снимок всё равно нельзя оставлять новому плееру.
  wait_restore_bt "$D/.pulsar-bt-owner.$boot_id" || exit 0
fi
while [ -f "$D/enabled" ]; do
  bt_test_wait && deferred_handoff_clear || exit 1
  if [ -n "$bt_owner" ] && bt_exists "$bt_owner.pending"; then wait_restore_bt || exit 0; fi
  rotate
  if [ ! -x "$BIN" ]; then
    say binary_missing "$BIN"
    if [ "$swapped" = 0 ] && [ -x "$BIN.prev" ]; then
      wait_restore_bt || exit 0
      [ ! -x "$BIN" ] || continue
      install_prev && swapped=1 && fails=0 && say prev_restored && continue
    fi
    give_back no_binary
  fi
  inode=$("$D/pulsar-meta" identity "$BIN") || {
    say binary_identity "$BIN"
    sleep "$BACKOFF_MIN"
    continue
  }
  clear_dmix
  bt_managed=0 launch=$BIN installed_binary=
  if bt_blocked_now; then
    wait_restore_bt || exit 0
    if [ "$BIN" -ef "$bt_next" ]; then mv -f "$bt_next" "$bt_blocked"; fi
  else
    rm -f "$bt_blocked" "$bt_next"
    if [ "$have_flock" = 1 ] && [ "$bt_allowed" = 1 ] &&
      bt_lock_protocol=$("$D/ctl.sh" bt-restore --owner-lock 2>/dev/null) &&
      [ "$bt_lock_protocol" = pulsar-bt-owner-lock/2 ]; then
      # Шестибайтный снимок умеет возвращать ctl без блокировки.
      if bt_exists "$bt_owner"; then
        if owner_size=$("$D/pulsar-meta" size "$bt_owner" 2>/dev/null); then
          if [ "$owner_size" = 6 ]; then wait_restore_bt || exit 0; fi
        elif [ "$?" != 3 ] && bt_exists "$bt_owner"; then
          say snapshot_size "$bt_owner"
          sleep "$BACKOFF_MIN"
          continue
        fi
      fi
      if ! bt_pinned_now; then
        wait_restore_bt || exit 0
        remember_bt_executable || :
      fi
      protocol=1
      if bt_pinned_now; then bt_protocol_supported; protocol=$?; fi
      case "$protocol" in
        0)
          bt_managed=1
          # Рабочий путь могут заменить после последней сверки inode. Старый
          # демон, напротив, запускаем только по нему: его обновление читает /proc/self/exe.
          launch=$bt_executable installed_binary=$BIN
          ;;
        1) wait_restore_bt || exit 0 ;;
        2)
          # Сбой пробы не доказывает несовместимость: не возвращаем захваченный
          # player и не запускаем демон без BT поверх существующего снимка.
          if bt_pending; then sleep "$BACKOFF_MIN"; continue; fi
          ;;
      esac
    else
      wait_restore_bt || exit 0
    fi
    # Появился другой бинарь — он получает собственную попытку отката.
    if [ "$swapped" = 1 ]; then swapped=0 fails=0 backoff=$BACKOFF_MIN; fi
  fi
  if [ "$have_flock" = 1 ]; then
    (umask 077; : >> "$launch_lock") || exit 1
    exec 7>>"$launch_lock" || exit 1
    if ! flock -xn 7; then
      exec 7>&-
      sleep 1
      continue
    fi
  fi
  [ -f "$D/enabled" ] || exit 0
  # Другой ctl мог начать возврат после первой проверки, но до flock.
  if [ -n "$bt_owner" ] && bt_exists "$bt_owner.pending"; then
    exec 7>&-
    continue
  fi
  if [ "$inode" != "$("$D/pulsar-meta" identity "$BIN")" ] ||
    { [ "$bt_managed" = 1 ] && ! bt_pinned_now; }; then
    exec 7>&-
    continue
  fi
  bt_test_clear
  case $? in
    1) exit 1 ;;
    2) exec 7>&-; sleep "$BACKOFF_MIN"; continue ;;
  esac
  deferred_handoff_clear || exit 1
  if registered_daemon; then
    say daemon_running "$daemon_pid"
    exit 1
  fi
  last_inode=$inode
  start_at=$(date)
  t0=$(uptime_s)
  echo "=== start $start_at" >> "$LOG"
  launch_daemon >> "$LOG" 2>&1 &
  child=$!
  if ! child_start=$(process_start "$child" 2>/dev/null) ||
    ! (umask 077; printf '%s %s\n' "$child" "$child_start" > "$daemon_record.tmp" &&
      mv -f "$daemon_record.tmp" "$daemon_record"); then
    kill -KILL "$child" 2>/dev/null
    wait "$child"
    say register_child
    exit 1
  fi
  exec 7>&-
  wait "$child"
  rc=$?
  up=$(($(uptime_s) - t0))
  msg daemon_exit "$rc" "$up" "$(date)" >> "$LOG"
  if bt_pending && ! bt_exists "$bt_owner.pending"; then
    "$D/ctl.sh" bt-restore --hide >> "$LOG" 2>&1 ||
      say close_pairing
  fi
  if [ $up -ge $LONG ]; then
    # Короткий сбой запуска не завершает отложенную передачу управления.
    PULSAR_WAIT_BT_ADMISSION=0
    fails=0 swapped=0 backoff=$BACKOFF_MIN
    [ $rc -eq 0 ] && sleep 1 || sleep $backoff
    continue
  fi
  if [ $rc -eq 0 ] && [ $up -ge $MINUP ]; then
    PULSAR_WAIT_BT_ADMISSION=0
    sleep 1
    continue
  fi
  fails=$((fails + 1))
  if [ $fails -ge $CRASHES ]; then
    if [ "$swapped" = 0 ] && [ -f "$BIN.prev" ] && ! cmp -s "$BIN" "$BIN.prev"; then
      wait_restore_bt || exit 0
      [ "$last_inode" = "$("$D/pulsar-meta" identity "$BIN")" ] || continue
      if { [ "$BIN" -ef "$BIN.bad" ] || ln -f "$BIN" "$BIN.bad"; } && install_prev; then
        swapped=1 fails=0 backoff=$BACKOFF_MIN
        if [ -f "$D/api_key" ]; then say rollback_api_key "$CRASHES"
        else say rollback "$CRASHES"; fi
        continue
      fi
    fi
    if [ "$swapped" = 1 ]; then give_back crashes_after_rollback "$CRASHES"
    else give_back crashes_no_previous "$CRASHES"; fi
  fi
  sleep $backoff
  backoff=$((backoff * 2))
  [ $backoff -gt $BACKOFF_MAX ] && backoff=$BACKOFF_MAX
done
exit 0
