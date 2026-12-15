#!/bin/sh
# Station helper (docs/stations.md). Never commit station addresses.
# PULSAR_TAG: free-form tag of the work holding the lock (one word, no spaces).
set -eu
lang=${PULSAR_LANG:-}
case "${lang%%[-_]*}" in [Ee][Nn]) lang=en ;; *) lang=ru ;; esac

msg_format() {
  key=$1
  case "$key:$lang" in
    # i18n-begin
    usage:ru) fmt='Использование: PULSAR_TAG=<метка> %s midi|lite2|mini lock MINUTES|unlock|break-lock|stop|start|push FILE...|test-start [--bt]|test-stop|test-log [N]|swap BINARY|restore|cleanup|status|log [N]\n' ;;
    usage:en) fmt='usage: PULSAR_TAG=<tag> %s midi|lite2|mini lock MINUTES|unlock|break-lock|stop|start|push FILE...|test-start [--bt]|test-stop|test-log [N]|swap BINARY|restore|cleanup|status|log [N]\n' ;;
    host_one_line:ru) fmt='заблокирован: в %s ожидается одна строка с SSH-назначением\n' ;;
    host_one_line:en) fmt='blocked: expected one line with an SSH destination in %s\n' ;;
    host_missing:ru) fmt='заблокирован: нет %s и локального SSH-назначения для %s\n' ;;
    host_missing:en) fmt='blocked: neither %s nor a local SSH destination is set for %s\n' ;;
    host_invalid:ru) fmt='заблокирован: некорректное SSH-назначение для %s\n' ;;
    host_invalid:en) fmt='blocked: invalid SSH destination for %s\n' ;;
    push_recovery_pending:ru) fmt='восстановление тестового Bluetooth не завершено: сохраните текущий тестовый ctl.sh; перед заменой запустите pulsar-install --no-enable\n' ;;
    push_recovery_pending:en) fmt='test Bluetooth recovery pending: keep the current test ctl.sh; to replace it, first run pulsar-install --no-enable\n' ;;
    transfer_size:ru) fmt='ошибка передачи: ожидалось %s байт, получено %s\n' ;;
    transfer_size:en) fmt='transfer corrupted: expected %s bytes, got %s\n' ;;
    transfer_hash:ru) fmt='ошибка передачи: SHA-256 не совпадает\n' ;;
    transfer_hash:en) fmt='transfer corrupted: SHA-256 mismatch\n' ;;
    transfer_no_hash:ru) fmt='предупреждение: на станции нет sha256sum, проверен только размер\n' ;;
    transfer_no_hash:en) fmt='warning: no sha256sum on station, only size verified\n' ;;
    tag_missing:ru) fmt='не задана переменная PULSAR_TAG\n' ;;
    tag_missing:en) fmt='PULSAR_TAG is not set\n' ;;
    tag_invalid:ru) fmt='PULSAR_TAG должен состоять из одного слова\n' ;;
    tag_invalid:en) fmt='PULSAR_TAG must be one word\n' ;;
    lock_not_owned:ru) fmt='нет блокировки с меткой %s\n' ;;
    lock_not_owned:en) fmt='no lock held by %s\n' ;;
    lock_busy:ru) fmt='станция занята: %s\n' ;;
    lock_busy:en) fmt='station busy: %s\n' ;;
    lock_now:ru) fmt='сейчас %s\n' ;;
    lock_now:en) fmt='now %s\n' ;;
    lock_no_owner:ru) fmt='блокировка без владельца\n' ;;
    lock_no_owner:en) fmt='lock without owner\n' ;;
    lock_not_expired:ru) fmt='блокировки нет или её срок не истёк\n' ;;
    lock_not_expired:en) fmt='lock missing or not expired\n' ;;
    lock_missing:ru) fmt='нет блокировки\n' ;;
    lock_missing:en) fmt='no lock\n' ;;
    dmix_removed:ru) fmt='снята зависшая блокировка ALSA dmix (%s)\n' ;;
    dmix_removed:en) fmt='removed stale ALSA dmix lock (%s)\n' ;;
    meta_unavailable:ru) fmt='pulsar-meta недоступен: запустите актуальный установщик Pulsar, прежде чем менять состояние станции\n' ;;
    meta_unavailable:en) fmt='pulsar-meta unavailable: run the current Pulsar installer before changing the station\n' ;;
    bt_legacy_hint:ru) fmt='Bluetooth на старой установке: сохраните тестовый ctl.sh, поддерживающий блокировку владения без pulsar-meta, или запустите актуальный установщик Pulsar\n' ;;
    bt_legacy_hint:en) fmt='Bluetooth on a legacy install: keep a test ctl.sh that supports ownership locking without pulsar-meta, or run the current Pulsar installer\n' ;;
    test_dir_metadata:ru) fmt='не удалось прочитать метаданные тестового каталога\n' ;;
    test_dir_metadata:en) fmt='could not read test directory metadata\n' ;;
    test_dir_legacy:ru) fmt='тестовый каталог старого формата: если тест завершён и восстанавливать Bluetooth не нужно, переименуйте %s, оставьте его для проверки и загрузите новые файлы\n' ;;
    test_dir_legacy:en) fmt='legacy test directory: if no test or Bluetooth recovery is pending, move %s to an unused name, keep it for inspection, and push fresh files\n' ;;
    test_dir_unsafe:ru) fmt='небезопасный тестовый каталог: ожидается закрытый каталог, принадлежащий пользователю SSH\n' ;;
    test_dir_unsafe:en) fmt='unsafe test directory: expected a private directory owned by the SSH user\n' ;;
    test_lock_busy:ru) fmt='блокировка тестового стенда недоступна: дождитесь завершения другой команды и повторите попытку\n' ;;
    test_lock_busy:en) fmt='test lifecycle lock unavailable: retry after the other command ends\n' ;;
    test_bt_pending:ru) fmt='тестовый Bluetooth не восстановлен: выполните test-stop\n' ;;
    test_bt_pending:en) fmt='test Bluetooth not restored: run test-stop\n' ;;
    test_launch_pending:ru) fmt='не удалена отметка о запуске теста: выполните test-stop\n' ;;
    test_launch_pending:en) fmt='test launch not cleared: run test-stop\n' ;;
    prod_bt_marker:ru) fmt='не удалось прочитать маркер Bluetooth установленного сервиса; сервис оставлен без изменений\n' ;;
    prod_bt_marker:en) fmt='could not read installed Bluetooth marker; leaving service untouched\n' ;;
    prod_restart_failed:ru) fmt='не удалось перезапустить установленный супервизор\n' ;;
    prod_restart_failed:en) fmt='installed supervisor did not restart\n' ;;
    prod_bt_window:ru) fmt='не удалось скрыть окно Bluetooth установленного сервиса; бинарные файлы оставлены без изменений\n' ;;
    prod_bt_window:en) fmt='installed Bluetooth window not hidden; leaving binaries untouched\n' ;;
    prod_stop_failed:ru) fmt='не удалось корректно остановить установленный сервис; бинарные файлы оставлены без изменений\n' ;;
    prod_stop_failed:en) fmt='installed service did not stop cleanly; leaving binaries untouched\n' ;;
    prod_bt_restore_failed:ru) fmt='Bluetooth установленного сервиса не восстановлен; бинарные файлы оставлены без изменений\n' ;;
    prod_bt_restore_failed:en) fmt='installed Bluetooth not restored; leaving binaries untouched\n' ;;
    prod_bt_snapshot:ru) fmt='снимок Bluetooth установленного сервиса ещё существует: %s; восстановите его актуальным ctl.sh; бинарные файлы оставлены без изменений\n' ;;
    prod_bt_snapshot:en) fmt='installed Bluetooth snapshot still present: %s; use the current ctl.sh to recover it; leaving binaries untouched\n' ;;
    prod_bt_unknown:ru) fmt='не удалось определить текущий снимок Bluetooth; бинарные файлы оставлены без изменений\n' ;;
    prod_bt_unknown:en) fmt='cannot identify current Bluetooth snapshot; leaving binaries untouched\n' ;;
    boot_id_invalid:ru) fmt='некорректный ID загрузки; бинарные файлы оставлены без изменений\n' ;;
    boot_id_invalid:en) fmt='invalid boot id; leaving binaries untouched\n' ;;
    prod_bt_marker_path:ru) fmt='не удалось прочитать маркер Bluetooth установленного сервиса: %s; бинарные файлы оставлены без изменений\n' ;;
    prod_bt_marker_path:en) fmt='could not read installed Bluetooth marker: %s; leaving binaries untouched\n' ;;
    binary_replace_failed:ru) fmt='не удалось заменить установленный бинарный файл; прежний файл сохранён\n' ;;
    binary_replace_failed:en) fmt='replacement failed; keeping the installed binary\n' ;;
    binary_rollback_failed:ru) fmt='не удалось восстановить прежний бинарный файл для отката\n' ;;
    binary_rollback_failed:en) fmt='could not restore the previous rollback binary\n' ;;
    yandex_mode:ru) fmt='станция в режиме Яндекса (нет %s); операция отклонена\n' ;;
    yandex_mode:en) fmt='Yandex mode (no %s): refusing\n' ;;
    stopped:ru) fmt='остановлено\n' ;;
    stopped:en) fmt='stopped\n' ;;
    test_stop_first:ru) fmt='сначала выполните stop\n' ;;
    test_stop_first:en) fmt='run stop first\n' ;;
    test_pulsar_running:ru) fmt='pulsar ещё работает: сначала выполните stop или test-stop\n' ;;
    test_pulsar_running:en) fmt='pulsar still running: run stop or test-stop first\n' ;;
    test_push_first:ru) fmt='сначала загрузите pulsar командой push\n' ;;
    test_push_first:en) fmt='push pulsar first\n' ;;
    test_stock_running:ru) fmt='станция в режиме Яндекса или работает стек Яндекса: тест Bluetooth отклонён\n' ;;
    test_stock_running:en) fmt='Yandex mode or stack running: Bluetooth test refused\n' ;;
    test_ctl_required:ru) fmt='для теста Bluetooth отдельно загрузите satellite/deploy/station/ctl.sh с блокировкой владения Bluetooth\n' ;;
    test_ctl_required:en) fmt='Bluetooth test needs a separately pushed satellite/deploy/station/ctl.sh with Bluetooth ownership locking\n' ;;
    prod_ctl_required:ru) fmt='для теста Bluetooth установите ctl.sh с блокировкой владения Bluetooth\n' ;;
    prod_ctl_required:en) fmt='Bluetooth test needs an installed ctl.sh with Bluetooth ownership locking\n' ;;
    prod_bt_lock_busy:ru) fmt='блокировка владения Bluetooth установленного сервиса недоступна: дождитесь завершения восстановления и повторите попытку\n' ;;
    prod_bt_lock_busy:en) fmt='installed Bluetooth ownership lock unavailable: retry after restore ends\n' ;;
    test_bt_reserved:ru) fmt='тестовый Bluetooth уже зарезервирован: выполните test-stop\n' ;;
    test_bt_reserved:en) fmt='test Bluetooth already reserved: run test-stop\n' ;;
    test_mini_alsa:ru) fmt='для Мини нужен /data/pulsar/asound.conf (satellite/deploy/asound.conf)\n' ;;
    test_mini_alsa:en) fmt='Mini needs /data/pulsar/asound.conf (satellite/deploy/asound.conf)\n' ;;
    test_launch_unconfirmed:ru) fmt='не удалось подтвердить запуск теста: проверьте test-log и выполните test-stop\n' ;;
    test_launch_unconfirmed:en) fmt='could not confirm test launch: check test-log and run test-stop\n' ;;
    test_started:ru) fmt='запущено\n' ;;
    test_started:en) fmt='started\n' ;;
    test_not_running:ru) fmt='тестовый pulsar не работает: проверьте test-log и выполните test-stop\n' ;;
    test_not_running:en) fmt='test pulsar not running: check test-log and run test-stop\n' ;;
    test_launch_active:ru) fmt='test-start ещё запускает демон\n' ;;
    test_launch_active:en) fmt='test-start is still launching the daemon\n' ;;
    test_child_pending:ru) fmt='дочерний процесс test-start ещё не запустил демон: повторите test-stop\n' ;;
    test_child_pending:en) fmt='test-start child has not executed the daemon yet: retry test-stop\n' ;;
    test_stop_running:ru) fmt='тестовый pulsar ещё работает, Bluetooth не восстановлен\n' ;;
    test_stop_running:en) fmt='test pulsar still running, Bluetooth not restored\n' ;;
    test_bt_restore_failed:ru) fmt='тестовый Bluetooth не восстановлен: сохраните тестовые файлы, не запускайте установленный сервис\n' ;;
    test_bt_restore_failed:en) fmt='test Bluetooth not restored: keep the test files, do not start the installed service\n' ;;
    test_bt_recovery_ctl:ru) fmt='тестовый Bluetooth не восстановлен: загрузите актуальный satellite/deploy/station/ctl.sh и повторите test-stop\n' ;;
    test_bt_recovery_ctl:en) fmt='test Bluetooth not restored: push the current satellite/deploy/station/ctl.sh and retry test-stop\n' ;;
    test_bt_dont_start:ru) fmt='не запускайте установленный сервис, пока тестовый Bluetooth не восстановлен\n' ;;
    test_bt_dont_start:en) fmt='do not start the installed service until test Bluetooth is restored\n' ;;
    disk_space:ru) fmt='в %s свободно менее 30 МБ\n' ;;
    disk_space:en) fmt='less than 30 MB free in %s\n' ;;
    binary_orig_missing:ru) fmt='нет pulsar.orig\n' ;;
    binary_orig_missing:en) fmt='no pulsar.orig\n' ;;
    binary_backups_left:ru) fmt='бинарный файл восстановлен, но не удалось удалить резервные копии\n' ;;
    binary_backups_left:en) fmt='restored the binary but could not remove swap backups\n' ;;
    test_cleanup_running:ru) fmt='тестовый экземпляр работает: сначала выполните test-stop\n' ;;
    test_cleanup_running:en) fmt='test instance running: test-stop first\n' ;;
    # i18n-end
    *) return 1 ;;
  esac
}
msg() {
  msg_format "$1" || return 1
  shift
  printf "$fmt" "$@"
}
usage() {
  msg usage "$0" >&2
  exit 2
}
[ $# -ge 2 ] || usage
case "$1" in
  midi) var=PULSAR_MIDI; H=${PULSAR_MIDI-} ;;
  lite2) var=PULSAR_LITE2; H=${PULSAR_LITE2-} ;;
  mini) var=PULSAR_MINI; H=${PULSAR_MINI-} ;;
  *) usage ;;
esac
if [ -z "$H" ]; then
  if [ -n "${XDG_CONFIG_HOME:-${HOME:-}}" ]; then
    file=${XDG_CONFIG_HOME:-$HOME/.config}/pulsar/stations/$1
    if [ -f "$file" ] && [ -r "$file" ]; then
      {
        IFS= read -r H || :
        if IFS= read -r extra || [ -n "$extra" ]; then
          msg host_one_line "$file" >&2
          exit 2
        fi
      } < "$file"
    fi
  fi
  if [ -z "$H" ]; then
    msg host_missing "$var" "$1" >&2
    exit 2
  fi
fi
case "$H" in
  -*|*[[:space:]]*)
    msg host_invalid "$1" >&2
    exit 2 ;;
esac
station=$1
cmd=$2
shift 2
L=/tmp/pulsar-agent.lock
T=/tmp/pulsar-test
D=/data/pulsar
BT_OWNER=/tmp/pulsar-bt-owner
r() { ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 "$H" "$@"; }
# У Dropbear лимит команды 9000 байт. Группа не начнёт подмену до получения всего скрипта.
run_script() {
  printf '{\n%s\n}\n' "$1" | r sh -s
}
# Имя файла передаётся в команду SSH, содержимое — без преобразований через stdin.
shell_quote() {
  word=$1
  printf "'"
  while case "$word" in *"'"*) true ;; *) false ;; esac; do
    printf '%s' "${word%%\'*}" "'\\''"
    word=${word#*\'}
  done
  printf "%s'" "$word"
}
# Передаём только выбранные статические форматы, а данные остаются аргументами printf.
remote_print() {
  msg_format "$1" || return 1
  printf 'printf '
  shell_quote "$fmt"
}
# Для литеральных heredoc передаём форматы отдельно, не раскрывая тело на хосте.
remote_messages() {
  for key do
    printf 'msg_%s() { ' "$key"
    remote_print "$key" || return 1
    printf '%s\n' ' "$@"; }'
  done
}
up() {
  src=$1 dir=$2 name=$3
  prepare= check= guard=
  if [ "$dir" = "$T" ]; then
    prepare="$TEST_LOCK
      test_lifecycle_lock '$D'
      $TEST_DIR_CHECK
      meta_ready '$D' || exit 1
      if [ ! -e \"\$dir\" ] && [ ! -L \"\$dir\" ]; then (umask 077; mkdir \"\$dir\") || exit 1; fi
      test_dir_check \"\$dir\" || exit 1"
    check='test_dir_check . || exit 1
      parent=$(cd -P "${dir%/*}" && pwd -P) || exit 1
      [ "$(pwd -P)" = "$parent/${dir##*/}" ] || exit 1'
    guard="if [ -n \"\$meta_stat\" ] && [ \"\$dest\" = ./ctl.sh ] &&
        { [ -e \"\$dest\" ] || [ -L \"\$dest\" ]; } &&
        { [ -e ./bt-reserved ] || [ -L ./bt-reserved ] ||
          [ -e ./bt-owner ] || [ -L ./bt-owner ] ||
          [ -e ./bt-owner.pending ] || [ -L ./bt-owner.pending ]; }; then
      legacy_bt_ctl_hint
      $(remote_print push_recovery_pending) >&2
      exit 1
    fi"
  fi
  size=$(wc -c < "$src") || return 1
  if command -v sha256sum >/dev/null 2>&1; then hash=$(sha256sum < "$src") || return 1
  else hash=$(shasum -a 256 < "$src") || return 1; fi
  hash=${hash%% *}
  r "dir='$dir'
    $prepare
    cd -P \"\$dir\" || exit 1
    $check
    dest=$(shell_quote "./$name")
    $guard
    [ ! -d \"\$dest\" ] || exit 1
    tmp=\$(mktemp ./.upload.XXXXXX) || exit 1
    trap 'rm -f \"\$tmp\"' EXIT
    cat > \"\$tmp\" || exit 1
    got=\$(wc -c < \"\$tmp\") || exit 1
    if [ \"\$got\" -ne $(shell_quote "$size") ]; then
      $(remote_print transfer_size) $(shell_quote "$size") \"\$got\" >&2
      exit 1
    fi
    if command -v sha256sum >/dev/null 2>&1; then
      got=\$(sha256sum < \"\$tmp\") || exit 1
      if [ \"\${got%% *}\" != $(shell_quote "$hash") ]; then
        $(remote_print transfer_hash) >&2
        exit 1
      fi
    else
      $(remote_print transfer_no_hash) >&2
    fi
    chmod 755 \"\$tmp\" && mv -f \"\$tmp\" \"\$dest\"" < "$src"
}
# State-changing commands run only under this tag's own lock.
own() {
  require_tag
  r "read -r o _ 2>/dev/null < $L/owner && [ \"\$o\" = $tag_arg ]" ||
    { msg lock_not_owned "$tag" >&2; exit 1; }
}
require_tag() {
  tag=${PULSAR_TAG:-}
  [ -n "$tag" ] || { msg tag_missing >&2; exit 2; }
  tag_arg=$(shell_quote "$tag")
}
# Remote snippet: remove a stale ALSA dmix lock (shm 0x400/0x401 or the Mini's 0x8e5/0x8e6
# nobody is attached to, then its semaphore) left by a process killed while playing; without it
# the station stays silent until a reboot (satellite/deploy/station/supervise.sh header). Run where no
# pulsar is playing.
DMIX=$(remote_messages dmix_removed; cat <<'EOF'
r= b=0 s=$(ipcs -m 2>/dev/null)
for k in 400 401 8e5 8e6; do
  n=$(echo "$s" | awk -v k=0x00000$k '$1 == k { print $6; exit }')
  if [ "$n" = 0 ]; then ipcrm -M 0x$k && r="$r shm 0x$k"; elif [ -n "$n" ]; then b=1; fi
done
for k in 400 8e5; do
  if [ $b = 0 ] && ipcs -s 2>/dev/null | awk -v k=0x00000$k '$1 == k { f = 1 } END { exit !f }'; then
    ipcrm -S 0x$k && r="$r sem 0x$k"
  fi
done
if [ -n "$r" ]; then msg_dmix_removed "${r# }"; fi
EOF
)
# Из /tmp запускаем код только из закрытого каталога текущего SSH-пользователя.
TEST_DIR_CHECK=$(remote_messages meta_unavailable bt_legacy_hint test_dir_metadata test_dir_legacy test_dir_unsafe; cat <<'EOF'
# Не используем PATH или содержимое тестового каталога для проверки доверия.
meta_ready() {
  meta_helper=$1/pulsar-meta
  if [ -e "$meta_helper" ] || [ -L "$meta_helper" ]; then
    meta_stat=
    if [ ! -L "$meta_helper" ] && meta_id=$("$meta_helper" identity "$1" 2>/dev/null); then
      case "$meta_id" in *[!0-9:]*|:*|*:|*:*:*) ;; *:*) return 0 ;; esac
    fi
  else
    for meta_stat in /bin/stat /usr/bin/stat; do
      if [ -x "$meta_stat" ] && "$meta_stat" -c '%u:%a' "$1" >/dev/null 2>&1; then return 0; fi
    done
  fi
  msg_meta_unavailable >&2
  return 1
}
legacy_bt_ctl_hint() {
  msg_bt_legacy_hint >&2
}
test_owner_protocol() {
  PULSAR_BT_OWNER="$1/bt-owner" "$1/ctl.sh" bt-restore --owner-lock
}
legacy_recovery_protocol() {
  proto=$(test_owner_protocol "$1") || return 1
  case "$proto" in pulsar-bt-owner-lock/1|pulsar-bt-owner-lock/2) return 0 ;; *) return 1 ;; esac
}
legacy_recovery_controller() {
  # Пустой .pending можно снять под flock даже без dbus-send.
  if lock_path=$(PULSAR_BT_OWNER="$1/bt-owner" "$1/ctl.sh" bt-restore --owner-lock-path) &&
     [ "$lock_path" = "$1/.pulsar-bt-lock" ]; then return 0; fi
  legacy_recovery_protocol "$1"
}
station_meta() {
  if [ -n "$meta_stat" ]; then
    case "$1" in mode) fmt='%u:%a' ;; uid) fmt='%u' ;; *) return 2 ;; esac
    "$meta_stat" -c "$fmt" "$2"
  else
    "$meta_helper" "$@"
  fi
}
test_dir_check() {
  if [ -d "$1" ] && [ ! -L "$1" ] && uid=$(id -u); then
    if ! mode=$(station_meta mode "$1"); then
      msg_test_dir_metadata >&2
      return 1
    fi
    case "$mode" in
      "$uid:700") return 0 ;;
      "$uid:755")
        msg_test_dir_legacy "$1" >&2 ;;
    esac
  fi
  msg_test_dir_unsafe >&2
  return 1
}
EOF
)
# Один inode на весь жизненный цикл стенда. cleanup не удаляет его вместе с тестовыми файлами.
# flock доступен на станциях и сам отпускает блокировку при гибели последнего владельца FD.
TEST_LOCK=$(remote_messages test_lock_busy; cat <<'EOF'
test_lifecycle_lock() {
  exec 9>> "$1/.station-test.lock" || exit 1
  flock -n 9 || { msg_test_lock_busy >&2; exit 1; }
}
# Обёртка удерживает блокировку до возврата ctl, не передавая её демонам.
test_lifecycle_child() (
  "$@" 9>&-
  exit $?
)
# Поле starttime отличает повторно использованный PID; зомби уже не запустит код.
test_process_start() {
  awk '{ sub(/^.*\) /, ""); if ($1 != "Z" && $1 != "X") print $20 }' "/proc/$1/stat" 2>/dev/null
}
EOF
)
# Не запускать установленный сервис и не удалять стенд, пока не возвращён тестовый BT.
test_bt_restored() {
  printf '%s\n' "$TEST_DIR_CHECK
  meta_ready '$D' || exit 1
  if [ -e '$T' ] || [ -L '$T' ]; then test_dir_check '$T' || exit 1; fi
  if [ -e '$T/bt-reserved' ] || [ -L '$T/bt-reserved' ] ||
    [ -e '$T/bt-owner' ] || [ -L '$T/bt-owner' ] ||
    [ -e '$T/bt-owner.pending' ] || [ -L '$T/bt-owner.pending' ]; then
    $(remote_print test_bt_pending) >&2
    exit 1
  fi
  if [ -e '$T/test-launch' ] || [ -L '$T/test-launch' ]; then
    $(remote_print test_launch_pending) >&2
    exit 1
  fi"
}
test_handoff() {
  printf '%s\n' "$TEST_LOCK" "test_lifecycle_lock '$D'"
  test_bt_restored
}
# Сначала остановить обоих: работающий pulsar ещё может записать снимок и захватить player.
PROD_BT_CTL="'$D/ctl.sh' bt-restore --supported >/dev/null 2>&1 ||
  '$D/ctl.sh' bt-restore --check >/dev/null 2>&1"
prod_bt_restore() {
  printf '%s\n' "
for marker in '$BT_OWNER' '$BT_OWNER.pending'; do
  [ -e \"\$marker\" ] || [ -L \"\$marker\" ] || continue
  station_meta uid \"\$marker\" >/dev/null ||
    { [ \"\$?\" = 3 ] && [ -z \"\$meta_stat\" ] && continue
      if [ -e \"\$marker\" ] || [ -L \"\$marker\" ]; then
        $(remote_print prod_bt_marker) >&2
        exit 1
      fi; }
done
installed_stopped=0
resume_installed() {
  if [ \"\$installed_stopped\" = 1 ] && [ -f '$D/enabled' ]; then
    test_lifecycle_child '$D/ctl.sh' restart || $(remote_print prod_restart_failed) >&2
  fi
}
if $PROD_BT_CTL; then
  '$D/ctl.sh' reload --stop || {
    stop_status=\$?
    # ctl подтверждает остановку кодом 75, если не удалось только скрыть окно.
    if [ \"\$stop_status\" -eq 75 ]; then
      installed_stopped=1
      $(remote_print prod_bt_window) >&2
      resume_installed
    else
      $(remote_print prod_stop_failed) >&2
    fi
    exit \"\$stop_status\"
  }
  installed_stopped=1
  if ! test_lifecycle_child '$D/ctl.sh' bt-restore; then
    $(remote_print prod_bt_restore_failed) >&2
    resume_installed
    exit 1
  fi
fi
# Старый ctl может сообщить об успехе, не восстановив один из путей снимка.
reject_bt_marker() {
  $(remote_print prod_bt_snapshot) \"\$1\" >&2
  exit 1
}
IFS= read -r boot < /proc/sys/kernel/random/boot_id ||
  { $(remote_print prod_bt_unknown) >&2; exit 1; }
case \"\$boot\" in ''|*[!0-9a-f-]*)
  $(remote_print boot_id_invalid) >&2; exit 1 ;;
esac
for owner in '$D'/.pulsar-bt-owner.\"\$boot\" \"\${PULSAR_BT_OWNER:-}\"; do
  [ -n \"\$owner\" ] || continue
  for marker in \"\$owner\" \"\$owner.pending\"; do
    if [ -e \"\$marker\" ] || [ -L \"\$marker\" ]; then reject_bt_marker \"\$marker\"; fi
  done
done
uid=\$(id -u) || exit 1
for marker in '$BT_OWNER' '$BT_OWNER.pending'; do
  [ -e \"\$marker\" ] || [ -L \"\$marker\" ] || continue
  if owner=\$(station_meta uid \"\$marker\"); then
    [ \"\$owner\" != \"\$uid\" ] || reject_bt_marker \"\$marker\"
  elif { [ \"\$?\" != 3 ] || [ -n \"\$meta_stat\" ]; } && { [ -e \"\$marker\" ] || [ -L \"\$marker\" ]; }; then
    $(remote_print prod_bt_marker_path) \"\$marker\" >&2
    resume_installed
    exit 1
  fi
done"
}
# Готовим файлы до остановки сервиса. Сохраняем прежний слот отката и защиту
# по inode, пока не обновлены метаданные и не переименован исполняемый файл.
prod_replace() {
  printf '%s\n' "stage_replace() {
  stage=\$(mktemp -d .station-replace.XXXXXX) || exit 1
  trap 'rm -rf -- \"\$stage\"' EXIT
  [ ! -e pulsar.prev ] || ln pulsar.prev \"\$stage/prev.old\" || exit 1
}
stage_guard() {
  [ -f \"\$stage/guard\" ] || return 0
  if [ pulsar -ef pulsar.bt-blocked.next ]; then
    mv -f pulsar.bt-blocked.next pulsar.bt-blocked || return 1
  fi
  mv -f \"\$stage/guard\" pulsar.bt-blocked.next
}
replace_pulsar() {
  prev_changed=0
  if { if [ -f \"\$stage/prev\" ]; then mv -f \"\$stage/prev\" pulsar.prev; else rm -f pulsar.prev; fi; } &&
     { prev_changed=1; stage_guard; } &&
     mv -f \"\$1\" pulsar; then
    if [ pulsar -ef pulsar.bt-blocked.next ]; then
      mv -f pulsar.bt-blocked.next pulsar.bt-blocked
    fi
    return 0
  fi
  $(remote_print binary_replace_failed) >&2
  if ! [ pulsar -ef pulsar.bt-blocked.next ]; then rm -f pulsar.bt-blocked.next; fi
  if [ \"\$prev_changed\" = 1 ]; then
    if [ -f \"\$stage/prev.old\" ]; then mv -f \"\$stage/prev.old\" pulsar.prev
    else rm -f pulsar.prev; fi || $(remote_print binary_rollback_failed) >&2
  fi
  [ ! -f enabled ] || test_lifecycle_child ./ctl.sh restart
  exit 1
}"
}
case "$cmd" in
  lock)
    [ $# -eq 1 ] || usage
    require_tag
    case "$tag" in *[[:space:]]*) msg tag_invalid >&2; exit 2 ;; esac
    case "$1" in '' | *[!0-9]*) usage ;; esac
    { [ "$1" -ge 1 ] && [ "$1" -le 180 ]; } || usage
    # The owner file appears complete or not at all (a lock dir without one is a crashed lock).
    r "mkdir $L 2>/dev/null && printf '%s %s %s\\n' $tag_arg \"\$(date +%s)\" '$1' > $L/owner.tmp && mv $L/owner.tmp $L/owner" \
      || { msg lock_busy "$(r "cat $L/owner; $(remote_print lock_now) \"\$(date +%s)\"")" >&2; exit 1; } ;;
  unlock) own; r "rm -rf $L" ;;
  break-lock)
    r "if [ ! -f $L/owner ]; then [ -d $L ] && $(remote_print lock_no_owner) && rm -rf $L
       else read -r o t m < $L/owner && [ \$(date +%s) -gt \$((t + m * 60 + 1800)) ] && cat $L/owner && rm -rf $L; fi" \
      || { msg lock_not_expired >&2; exit 1; } ;;
  stop)
    own
    r "[ -f $D/enabled ] || { $(remote_print yandex_mode) '$D/enabled' >&2; exit 1; }
       $(test_handoff)
       if $PROD_BT_CTL; then
         '$D/ctl.sh' reload --stop || exit 1
       else
         killall supervise.sh 2>/dev/null; killall pulsar 2>/dev/null
         i=0; while [ \$i -lt 10 ] && pidof pulsar >/dev/null; do sleep 1; i=\$((i+1)); done
         pidof pulsar >/dev/null && killall -9 pulsar
         i=0; while [ \$i -lt 5 ] && pidof supervise.sh >/dev/null; do sleep 1; i=\$((i+1)); done
         pidof supervise.sh >/dev/null && killall -9 supervise.sh
         sleep 1
       fi
       $DMIX
       ! pidof pulsar supervise.sh >/dev/null && $(remote_print stopped)" ;;
  start)
    own
    r "$(test_handoff)
       test_lifecycle_child '$D/ctl.sh' reload" ;;
  push)
    [ $# -ge 1 ] || usage
    own
    for f; do up "$f" "$T" "${f##*/}"; done ;;
  test-start)
    case "$#:${1-}" in
      0:) bt=0 ;;
      1:--bt) bt=1 ;;
      *) usage ;;
    esac
    own
    # Один уровень для всех моделей: у Мини громкость программная, по той же шкале в дБ.
    vol=0.2
    # A quoted heredoc: no local shell expansion and no nested quotes in the remote command.
    {
      printf '%s\n' "$TEST_LOCK" "$TEST_DIR_CHECK"
      remote_messages test_stop_first test_pulsar_running test_bt_pending test_launch_pending \
        test_push_first test_stock_running test_ctl_required prod_ctl_required prod_bt_lock_busy \
        test_bt_reserved test_mini_alsa test_launch_unconfirmed test_started test_not_running
      cat <<'EOF'
T=$1
D=$2
vol=$3
station=$4
bt=$5
test_lifecycle_lock "$D"
meta_ready "$D" || exit 1
test_dir_check "$T" || exit 1
production_stopped() {
  ! pidof supervise.sh >/dev/null || { msg_test_stop_first >&2; return 1; }
  ! pidof pulsar >/dev/null || { msg_test_pulsar_running >&2; return 1; }
}
production_stopped || exit 1
[ ! -e "$T/bt-reserved" ] && [ ! -L "$T/bt-reserved" ] &&
  [ ! -e "$T/bt-owner" ] && [ ! -L "$T/bt-owner" ] &&
  [ ! -e "$T/bt-owner.pending" ] && [ ! -L "$T/bt-owner.pending" ] ||
  { msg_test_bt_pending >&2; exit 1; }
[ ! -e "$T/test-launch" ] && [ ! -L "$T/test-launch" ] ||
  { msg_test_launch_pending >&2; exit 1; }
[ -x "$T/pulsar" ] || { msg_test_push_first >&2; exit 1; }
if [ "$bt" = 1 ]; then
  stock_stopped() {
    [ -f "$D/enabled" ] && ! pidof quasar_launcher2 maind >/dev/null ||
      { msg_test_stock_running >&2; return 1; }
  }
  stock_stopped || exit 1
  if ! test_protocol=$(test_owner_protocol "$T") || [ "$test_protocol" != pulsar-bt-owner-lock/2 ]; then
    if [ -n "$meta_stat" ]; then legacy_bt_ctl_hint
    else msg_test_ctl_required >&2; fi
    exit 1
  fi
  if ! production_lock=$("$D/ctl.sh" bt-restore --owner-lock-path 2>/dev/null) ||
     [ -z "$production_lock" ]; then
    msg_prod_ctl_required >&2
    exit 1
  fi
  # Прямой bt-restore должен закончиться до публикации резерва.
  saved_umask=$(umask) || exit 1
  umask 077
  exec 8>> "$production_lock" || exit 1
  umask "$saved_umask" || exit 1
  flock -n 8 || { msg_prod_bt_lock_busy >&2; exit 1; }
  # Одним ln публикуем резерв и PID начала запуска. test-stop не снимает
  # резерв, пока этот shell может ещё запустить процесс.
  started=$(test_process_start "$$") || exit 1
  [ -n "$started" ] || exit 1
  ln -s "$$:$started" "$T/bt-reserved" ||
    { msg_test_bt_reserved >&2; exit 1; }
  trap 'rm -f "$T/bt-reserved"' EXIT
  # Supervisor, появившийся до резерва, побеждает; появившийся после
  # увидит резерв сам. Не изменяем тестовый state.conf при отказе.
  production_stopped && stock_stopped || exit 1
  exec 8>&-
fi
# api_key не копируется: тестовый экземпляр отдаёт plaintext API, ключ клиенту не нужен.
if [ "$bt" = 1 ]; then set -- -e '^zigbee_role='; else set --; fi
grep -v -e '^volume=' -e '^volume2=' -e '^volume_curve=' -e '^muted=' -e '^auto_update=' -e '^update_attempt=' \
  "$@" "$D/state.conf" > "$T/state.conf" 2>/dev/null || true
printf 'volume2=%s\nmuted=0\nauto_update=0\n' "$vol" >> "$T/state.conf" || exit 1
if [ "$bt" = 1 ]; then
  # Миди не должна открывать радио или применять его образ в Bluetooth-тесте.
  printf 'zigbee_role=off\n' >> "$T/state.conf" || exit 1
else
  for z in "$D"/zigbee-*.ybl; do [ -f "$z" ] && cp "$z" "$T/"; done
fi
cd "$T" || exit 1
if [ "$station" = mini ]; then
  [ -f "$D/asound.conf" ] || { msg_test_mini_alsa >&2; exit 1; }
fi
rm -f "$T/pid" || exit 1
# После этой точки резерв снимает только test-stop, даже если запуск оборвётся.
trap '' HUP
trap - EXIT
launch=$(cat <<'LAUNCH'
T=$1
bt=$2
starter=$3
# Отдельный shell знает свой PID. Унаследованный fd защищает и промежуток
# до регистрации, если управляющий shell уже погиб.
started=$(awk '{ sub(/^.*\) /, ""); print $20 }' "/proc/$$/stat") || exit 1
[ -n "$started" ] && ln -s "$$:$started" "$T/test-launch" || exit 1
i=0
while ! { IFS= read -r ack < "$T/pid" && [ "$ack" = "$$" ]; } 2>/dev/null; do
  [ "$i" -lt 5 ] && kill -0 "$starter" 2>/dev/null || exit 1
  sleep 1
  i=$((i + 1))
done
# Допуск подтверждён. До exec test-stop защищает записанная идентичность,
# а самому демону блокировка больше не нужна.
exec 9>&-
exec env PULSAR_PORT_OFFSET=10000 PULSAR_BT_MANAGED="$bt" PULSAR_BT_OWNER="$T/bt-owner" \
  ./pulsar "$T/state.conf"
LAUNCH
) || exit 1
sh -c "$launch" pulsar-test-launch "$T" "$bt" "$$" < /dev/null >> "$T/log" 2>&1 &
p=$!
i=0
while [ ! -L "$T/test-launch" ] && kill -0 "$p" 2>/dev/null && [ "$i" -lt 5 ]; do
  sleep 1 9>&-
  i=$((i + 1))
done
started=$(test_process_start "$p")
if [ -z "$started" ] || [ "$(readlink "$T/test-launch")" != "$p:$started" ] ||
   ! { printf '%s\n' "$p" > "$T/.pid-launch" && mv -f "$T/.pid-launch" "$T/pid"; }; then
  msg_test_launch_unconfirmed >&2
  exit 1
fi
sleep 2 9>&-
if [ "$(readlink "/proc/$p/exe" 2>/dev/null)" = "$T/pulsar" ]; then
  msg_test_started
else
  msg_test_not_running >&2
  exit 1
fi
EOF
    } | r sh -s -- "$T" "$D" "$vol" "$station" "$bt"
    ;;
  test-stop)
    own
    {
      printf '%s\n' "$TEST_LOCK" "$TEST_DIR_CHECK" 'clear_dmix() {' "$DMIX" '}'
      remote_messages test_launch_active test_child_pending test_stop_running test_bt_restore_failed \
        test_bt_recovery_ctl test_bt_dont_start
      cat <<'EOF'
T=$1
test_lifecycle_lock "$2"
meta_ready "$2" || exit 1
if [ -e "$T" ] || [ -L "$T" ]; then test_dir_check "$T" || exit 1; fi
test_bt_pending() {
  test_bt_snapshot || [ -e "$T/bt-owner.pending" ] || [ -L "$T/bt-owner.pending" ]
}
test_bt_snapshot() {
  [ -e "$T/bt-owner" ] || [ -L "$T/bt-owner" ]
}
legacy_can_stop() {
  if ! test_bt_snapshot && test_bt_pending; then
    legacy_recovery_controller "$T"
  else
    legacy_recovery_protocol "$T"
  fi
}
reserved=0
if [ -e "$T/bt-reserved" ] || [ -L "$T/bt-reserved" ]; then reserved=1; fi
if [ -L "$T/bt-reserved" ]; then
  starter=$(readlink "$T/bt-reserved") || exit 1
  owner=${starter%%:*}
  case "$owner" in ''|*[!0-9]*) ;; *)
    if [ "$starter" = "$owner:$(test_process_start "$owner")" ]; then
      msg_test_launch_active >&2
      exit 1
    fi ;;
  esac
fi
test_running() {
  case "$(readlink "/proc/$p/exe" 2>/dev/null)" in
    "$T/pulsar"|"$T/pulsar (deleted)") return 0 ;;
    *) return 1 ;;
  esac
}
if [ -e "$T/test-launch" ] || [ -L "$T/test-launch" ]; then
  launch=$(readlink "$T/test-launch") || exit 1
  p=${launch%%:*}
  case "$p" in ''|*[!0-9]*) ;; *)
    if [ "$launch" = "$p:$(test_process_start "$p")" ] && ! test_running; then
      msg_test_child_pending >&2
      exit 1
    fi ;;
  esac
fi

if [ -s "$T/pid" ]; then
  if ! IFS= read -r p < "$T/pid"; then p=; fi
  case "$p" in ''|*[!0-9]*) p=0 ;; esac
  if [ "$p" -gt 1 ] 2>/dev/null && test_running; then
    if [ -n "$meta_stat" ] && { [ "$reserved" = 1 ] || test_bt_pending; } &&
       ! legacy_can_stop; then
      legacy_bt_ctl_hint
      exit 1
    fi
    kill "$p" 2>/dev/null
    i=0
    while [ "$i" -lt 10 ] && test_running; do sleep 1; i=$((i + 1)); done
    if test_running; then
      kill -KILL "$p" 2>/dev/null
      i=0
      while [ "$i" -lt 5 ] && test_running; do sleep 1; i=$((i + 1)); done
    fi
  fi
fi
if [ -e "$T/pid" ] || [ -L "$T/test-launch" ] || [ "$reserved" = 1 ] || test_bt_pending; then
  for exe in /proc/[0-9]*/exe; do
    p=${exe%/exe}
    p=${p##*/}
    ! test_running || { msg_test_stop_running >&2; exit 1; }
  done
fi
# После выхода процесса, но до запуска штатного проигрывателя.
clear_dmix
if test_bt_pending; then
  if ! test_lifecycle_child "$T/ctl.sh" bt-restore --test; then
    if [ -n "$meta_stat" ]; then legacy_bt_ctl_hint; fi
    msg_test_bt_restore_failed >&2
    exit 1
  fi
  if test_bt_pending; then
    if [ -n "$meta_stat" ]; then legacy_bt_ctl_hint
    else msg_test_bt_recovery_ctl >&2; fi
    msg_test_bt_dont_start >&2
    exit 1
  fi
fi
EOF
      printf '%s\n' 'rm -f "$T/pid" "$T/.pid-launch" "$T/test-launch" || exit 1' '[ "$reserved" = 0 ] || rm -f "$T/bt-reserved"'
    } | r sh -s -- "$T" "$D"
    msg stopped ;;
  test-log)
    lines=$(shell_quote "${1:-50}")
    r "$TEST_DIR_CHECK; meta_ready '$D' && test_dir_check '$T' && tail -n $lines '$T/log'" ;;
  swap)
    [ $# -eq 1 ] || usage
    own
    # The installed binary is kept as pulsar.orig and serves as .prev meanwhile, so a rollback by
    # supervise.sh lands on it; the owner's .prev waits in pulsar.prev.orig.
    # df -P: busybox `df -k` переносит строку при длинном имени устройства.
    run_script "$(test_handoff)
       [ -f $D/enabled ] || { $(remote_print yandex_mode) '$D/enabled' >&2; exit 1; }
       [ \$(df -Pk $D | awk 'NR==2 {print \$4}') -gt 30000 ] || { $(remote_print disk_space) '$D' >&2; exit 1; }
       cd $D || exit 1
       if [ ! -f pulsar.orig ]; then
         $(prod_replace)
         stage_replace
         ln pulsar \"\$stage/orig\" && rm -f pulsar.orig.bt-blocked pulsar.prev.orig || exit 1
         if [ \"\$stage/orig\" -ef pulsar.bt-blocked ] || [ \"\$stage/orig\" -ef pulsar.bt-blocked.next ]; then
           ln \"\$stage/orig\" pulsar.orig.bt-blocked || exit 1
         fi
         if [ -f \"\$stage/prev.old\" ]; then ln \"\$stage/prev.old\" pulsar.prev.orig || exit 1; fi
         mv \"\$stage/orig\" pulsar.orig
       fi"
    upload=$(r "cd '$D' && umask 077 && mktemp .station-upload.XXXXXX") || exit 1
    upload_arg=$(shell_quote "$upload")
    discard_upload() { r "cd '$D' && rm -f -- $upload_arg"; }
    trap discard_upload EXIT
    up "$1" "$D" "$upload"
    run_script "$(test_handoff)
       cd $D && ./$upload_arg --version || exit 1
       $(prod_replace)
       stage_replace
       cp -p pulsar.orig \"\$stage/prev\" || exit 1
       $(prod_bt_restore)
       replace_pulsar $upload_arg
       sync && test_lifecycle_child ./ctl.sh restart" ;;
  restore)
    own
    # Если после краш-цикла supervise.sh удалил enabled (give_back), станцию возвращает ctl.sh enable.
    run_script "$(test_handoff)
       cd $D && [ -f pulsar.orig ] || { $(remote_print binary_orig_missing) >&2; exit 1; }
       $(prod_replace)
       stage_replace
       cp -p pulsar.orig \"\$stage/pulsar\" || exit 1
       if [ -f pulsar.prev.orig ]; then ln pulsar.prev.orig \"\$stage/prev\" || exit 1; fi
       if [ pulsar.orig -ef pulsar.orig.bt-blocked ]; then ln \"\$stage/pulsar\" \"\$stage/guard\" || exit 1; fi
       $(prod_bt_restore)
       replace_pulsar \"\$stage/pulsar\"
       rm -f pulsar.orig pulsar.orig.bt-blocked pulsar.prev.orig ||
         $(remote_print binary_backups_left) >&2
       sync
       if [ -f enabled ]; then test_lifecycle_child ./ctl.sh restart; else test_lifecycle_child ./ctl.sh enable; fi" ;;
  cleanup)
    own
    r "$TEST_LOCK
       test_lifecycle_lock '$D'
       $(test_bt_restored)
       if [ -f $T/pid ] && kill -0 \$(cat $T/pid) 2>/dev/null; then $(remote_print test_cleanup_running) >&2; exit 1; fi
       rm -rf $T || exit 1
       $DMIX" ;;
  status) r "$D/ctl.sh status; ls -l $D; df -Pk $D; cat $L/owner 2>/dev/null || $(remote_print lock_missing)" ;;
  log)
    lines=$(shell_quote "${1:-50}")
    r "'$D/ctl.sh' log $lines || tail -n $lines /tmp/pulsar.log" ;;
  *) usage ;;
esac
