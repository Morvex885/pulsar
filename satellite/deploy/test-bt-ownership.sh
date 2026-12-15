#!/bin/sh
# Запуск из любого каталога: sh satellite/deploy/test-bt-ownership.sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
station_scripts=$here/station
station=$here/../../tools/station.sh
BT_FIXTURE=$(mktemp -d /tmp/pulsar-bt-test.XXXXXX)
fixture_process_start() (
  case "$1" in ''|*[!0-9]*) exit 1 ;; esac
  IFS= read -r fields < "/proc/$1/stat" || exit 1
  set -- ${fields##*) }
  [ "${1-}" != Z ] && [ "${1-}" != X ] && printf '%s\n' "${20-}"
)
cleanup() {
  touch "$BT_FIXTURE/stop-release" "$BT_FIXTURE/restore-release"
  if [ -s "$BT_FIXTURE/launch-shell" ]; then
    read -r p < "$BT_FIXTURE/launch-shell"
    if [ "$("$REAL_READLINK" "/proc/$p/fd/9" 2>/dev/null)" = "$BT_FIXTURE/data/.station-test.lock" ]; then
      kill -KILL "$p" 2>/dev/null || :
    fi
  fi
  if [ -L "$BT_FIXTURE/test/test-launch" ]; then
    identity=$("$REAL_READLINK" "$BT_FIXTURE/test/test-launch")
    p=${identity%%:*}
    case "$identity" in
      "$p:"?*)
        if [ "$identity" = "$p:$(fixture_process_start "$p" 2>/dev/null)" ]; then
          kill -KILL "$p" 2>/dev/null || :
          i=0
          while [ "$identity" = "$p:$(fixture_process_start "$p" 2>/dev/null)" ]; do
            [ "$i" -lt 100 ] || { echo "fixture child still running: $BT_FIXTURE" >&2; return 1; }
            "$REAL_SLEEP" 0.01
            i=$((i + 1))
          done
        fi ;;
    esac
  fi
  touch "$BT_FIXTURE/register-release" "$BT_FIXTURE/exec-release"
  if [ -f "$BT_FIXTURE/metadata-supervisor-active" ]; then
    rm -f "$PULSAR_DIR/enabled"
    touch "$BT_FIXTURE/metadata-retry-release"
    await_file "$BT_FIXTURE/metadata-supervisor-exited"
  fi
  p=${test_pid_for_cleanup:-}
  if [ -s "$BT_FIXTURE/test/pid" ]; then read -r p < "$BT_FIXTURE/test/pid"; fi
  if [ -n "$p" ] && [ "$("$REAL_READLINK" "/proc/$p/exe" 2>/dev/null)" = "$BT_FIXTURE/test/pulsar" ]; then
    kill -KILL "$p"
  fi
  rm -rf "$BT_FIXTURE"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
REAL_READLINK=$(command -v readlink)
REAL_CP=$(command -v cp)
REAL_SLEEP=$(command -v sleep)
REAL_MV=$(command -v mv)
REAL_DATE=$(command -v date)
REAL_PIDOF=$(command -v pidof)
REAL_MKTEMP=$(command -v mktemp)
REAL_FLOCK=$(command -v flock)
REAL_LN=$(command -v ln)
REAL_ENV=$(command -v env)
export REAL_LN REAL_ENV
export BT_FIXTURE REAL_READLINK REAL_SLEEP REAL_MV REAL_CP
export REAL_DATE REAL_PIDOF REAL_MKTEMP
export REAL_FLOCK
export PULSAR_DIR=$BT_FIXTURE/data PULSAR_LOG=$BT_FIXTURE/supervise.log PULSAR_Q=$BT_FIXTURE/bin/quasar
export PULSAR_BT_OWNER=$BT_FIXTURE/owner PULSAR_BT_PROC=$BT_FIXTURE/proc PULSAR_BT_INIT=$BT_FIXTURE/bin/init
export PULSAR_TAG=isolated PULSAR_LITE2=station.invalid PULSAR_LANG=en
export XDG_CONFIG_HOME=$BT_FIXTURE/config
unset PULSAR_BT_MANAGED PULSAR_LONG
mkdir -p "$BT_FIXTURE/bin" "$BT_FIXTURE/test" "$BT_FIXTURE/lock" "$PULSAR_BT_PROC" "$PULSAR_DIR"
chmod 700 "$BT_FIXTURE/test"
printf '%s\n' isolated > "$BT_FIXTURE/lock/owner"
events=$BT_FIXTURE/events
: > "$events"
: > "$BT_FIXTURE/bluealsa-aplay"
chmod +x "$BT_FIXTURE/bluealsa-aplay"

fixture_cc() (
  # CC может быть путём с пробелами или командой с аргументами (например, zig cc).
  compiler=${CC:-cc}
  if command -v "$compiler" >/dev/null 2>&1; then
    "$compiler" "$@"
  else
    set -f
    $compiler "$@"
  fi
)
fixture_cc -std=c99 -Wall -Wextra -Werror "$here/pulsar-meta.c" -o "$BT_FIXTURE/pulsar-meta"
sh "$here/test-pulsar-meta.sh" "$BT_FIXTURE/pulsar-meta" "$BT_FIXTURE"

cat > "$BT_FIXTURE/bin/readlink" <<'EOF'
#!/bin/sh
if [ "$*" = '-f /usr/bin/bluealsa-aplay' ]; then
  echo "$BT_FIXTURE/bluealsa-aplay"
else
  exec "$REAL_READLINK" "$@"
fi
EOF
cat > "$BT_FIXTURE/bin/stat" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$BT_FIXTURE/stat-called"
exit 127
EOF
cat > "$PULSAR_DIR/pulsar-meta" <<'EOF'
#!/bin/sh
# Имитируем другой UID без root и chown на тестовом хосте.
if [ "$2" = "${FAIL_META_PATH:-}" ]; then exit 1; fi
if [ "$2" = "${GONE_META_PATH:-}" ]; then exit 3; fi
if [ "$1:$2" = "identity:$PULSAR_DIR" ]; then
  if [ "${FAIL_ENABLE_META:-0}" = 1 ] && ! "$REAL_FLOCK" -n "$PULSAR_DIR/.pulsar-launch-lock" true; then
    echo 'identity:failed:enable' >> "$BT_FIXTURE/events"
    exit 1
  fi
  if [ "${FAIL_BOOT_CHECK:-0}" = 1 ] && [ -f "$BT_FIXTURE/boot-wait-crossed" ]; then exit 1; fi
fi
if [ "$1" = identity ] && [ "$2" = "${FAIL_IDENTITY_ONCE:-}" ] && [ ! -e "$BT_FIXTURE/identity-failed" ]; then
  touch "$BT_FIXTURE/identity-failed"
  exit 1
fi
if [ "$1:$2" = "uid:$BT_FIXTURE/legacy-owner.pending" ] && [ "${FAIL_PENDING_UID:-0}" = 1 ] &&
   [ ! -e "$PULSAR_DIR/enabled" ] && [ ! -e "$BT_FIXTURE/pending-uid-failed" ]; then
  touch "$BT_FIXTURE/pending-uid-failed"
  exit 1
fi
if [ "$1:$2" = "mode:$PULSAR_DIR/.pulsar-bt-lock" ] && [ "${FAIL_LOCK_MODE:-0}" = 1 ] &&
   [ ! -e "$PULSAR_DIR/enabled" ] && [ ! -e "$BT_FIXTURE/lock-mode-failed" ]; then
  touch "$BT_FIXTURE/lock-mode-failed"
  exit 1
fi
if [ "$1:$2" = "uid:$BT_FIXTURE/legacy-owner" ] && [ "${FAIL_RESUME_UID:-0}" = 1 ] &&
   grep -qx 'supervisor:stop' "$BT_FIXTURE/events"; then
  if [ ! -e "$BT_FIXTURE/late-uid-failed" ]; then
    touch "$BT_FIXTURE/late-uid-failed"
    exit 1
  elif [ ! -e "$BT_FIXTURE/resume-uid-failed" ]; then
    touch "$BT_FIXTURE/resume-uid-failed"
    exit 1
  fi
fi
if [ "$1" = uid ] && [ "$2" = "${FAIL_UID_ONCE:-}" ] && [ ! -e "$BT_FIXTURE/uid-failed" ]; then
  touch "$BT_FIXTURE/uid-failed"
  exit 1
fi
if [ "$1:$2" = "uid:$BT_FIXTURE/legacy-owner" ] && [ "${FAIL_LATE_UID:-0}" = 1 ]; then
  if [ -e "$BT_FIXTURE/late-owner-check" ]; then
    rm "$BT_FIXTURE/late-owner-check"
    exit 1
  fi
  touch "$BT_FIXTURE/late-owner-check"
fi
if [ "$1:$2" = "mode:$BT_FIXTURE/test" ] && [ -n "${FAIL_MODE_STAGE:-}" ] &&
   [ ! -e "$BT_FIXTURE/mode-$FAIL_MODE_STAGE" ]; then
  case "$FAIL_MODE_STAGE" in
    enable-first) "$REAL_FLOCK" -n "$PULSAR_DIR/.pulsar-launch-lock" true ;;
    enable) ! "$REAL_FLOCK" -n "$PULSAR_DIR/.pulsar-launch-lock" true ;;
    enable-after-stop) grep -qx 'quasar:stop' "$BT_FIXTURE/events" ;;
    disable) [ ! -e "$PULSAR_DIR/enabled" ] && [ ! -e "$PULSAR_BT_OWNER" ] &&
      ! "$REAL_FLOCK" -n "$PULSAR_DIR/.pulsar-launch-lock" true ;;
    give-back) [ -f "$PULSAR_DIR/enabled" ] && [ ! -e "$PULSAR_BT_OWNER" ] &&
      grep -qx 'Discoverable:false' "$BT_FIXTURE/events" ;;
  esac && {
    touch "$BT_FIXTURE/mode-$FAIL_MODE_STAGE"
    printf 'mode:failed:%s\n' "$FAIL_MODE_STAGE" >> "$BT_FIXTURE/events"
    exit 1
  }
fi
if [ "$1" = size ] && [ "${FAIL_SIZE_ONCE:-0}" = 1 ] && [ ! -e "$BT_FIXTURE/size-failed" ]; then
  touch "$BT_FIXTURE/size-failed"
  exit 1
fi
if [ "$1:$2" = "mode:$BT_FIXTURE/test" ] && [ "${FAIL_MODE_AFTER_HANDOFF:-0}" = 1 ] &&
   [ ! -f "$BT_FIXTURE/metadata-retry-release" ] && grep -qx 'quasar:stop' "$BT_FIXTURE/events"; then
  exit 1
fi
if [ "$1" != identity ] &&
   { { [ "${FOREIGN_OWNER:-0}" = 1 ] && [ "$2" = "${FOREIGN_MARKER:-$PULSAR_BT_OWNER}" ]; } ||
     { [ "${FOREIGN_TEST_DIR:-0}" = 1 ] && [ "$2" = "$BT_FIXTURE/test" ]; }; }; then
  meta=$("$BT_FIXTURE/pulsar-meta" "$@") || exit 1
  case "$meta" in *:*) echo "4294967294:${meta#*:}" ;; *) echo 4294967294 ;; esac
else
  exec "$BT_FIXTURE/pulsar-meta" "$@"
fi
EOF
cat > "$BT_FIXTURE/bin/dbus-send" <<'EOF'
#!/bin/sh
set -eu
if [ "$*" = '--system --print-reply --reply-timeout=2000 --dest=org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus.GetNameOwner string:org.bluez' ]; then
  owner=:1.41
  if [ -f "$BT_FIXTURE/bluez-owner" ]; then read -r owner < "$BT_FIXTURE/bluez-owner"; fi
  printf 'method return time=0 sender=org.freedesktop.DBus -> destination=:1.99 serial=3 reply_serial=2\n   string "%s"\n' "$owner"
  exit 0
fi
case "$4" in --dest=:1.41|--dest=:1.42) ;; *) exit 2 ;; esac
[ "$*" = "--system --print-reply --reply-timeout=2000 $4 /org/bluez/hci0 org.freedesktop.DBus.Properties.Set string:org.bluez.Adapter1 $8 $9" ]
prop=${8#string:}
value=${9#variant:boolean:}
if [ -n "${CHECK_REGISTERED_STOP_PID:-}" ] &&
   awk '{ sub(/^.*\) /, ""); exit ($1 == "Z" || $1 == "X") }' "/proc/$CHECK_REGISTERED_STOP_PID/stat" 2>/dev/null; then
  exit 1
fi
printf '%s:%s\n' "$prop" "$value" >> "$BT_FIXTURE/events"
if [ "$prop" = Pairable ] && { [ "${HOLD_RESTORE:-0}" = 1 ] ||
   { [ "${FAIL_START_AND_RETURN_YANDEX:-0}" = startup-crash ] && [ "$value" = true ]; }; }; then
  : > "$BT_FIXTURE/restore-held"
  i=0
  while [ ! -f "$BT_FIXTURE/restore-release" ]; do
    [ "$i" -lt 100 ] || exit 1
    "$REAL_SLEEP" 0.05
    i=$((i + 1))
  done
fi
if [ "${TRACE_DBUS_ROUTES:-0}" = 1 ]; then printf '%s:%s\n' "${4#--dest=}" "$prop" >> "$BT_FIXTURE/dbus-routes"; fi
if [ "$prop" = "${SHIFT_BLUEZ_AT-}" ]; then echo :1.42 > "$BT_FIXTURE/bluez-owner"; fi
if [ "$prop" = "${FAIL_FLAG-}" ] && { [ -z "${FAIL_VALUE-}" ] || [ "$value" = "$FAIL_VALUE" ]; }; then
  if [ "${FAIL_FLAG_ONCE:-0}" = 1 ]; then
    [ ! -e "$BT_FIXTURE/flag-failed" ] || exit 0
    touch "$BT_FIXTURE/flag-failed"
  fi
  exit 1
fi
EOF
cat > "$PULSAR_BT_INIT" <<'EOF'
#!/bin/sh
set -eu
printf 'init:%s\n' "$1" >> "$BT_FIXTURE/events"
p=$PULSAR_BT_PROC/101
case "$1" in
  stop) [ "${FAIL_STOP:-0}" = 0 ] && rm -rf "$p" ;;
  start)
    if [ "${CHECK_RESTORE_LOCK:-0}" = 1 ]; then
      [ ! -e "/proc/$$/fd/9" ] && ! flock -n "$PULSAR_DIR/.station-test.lock" true || exit 1
    fi
    if [ "${FAIL_START_ONCE:-0}" = 1 ] && [ ! -e "$BT_FIXTURE/start-failed" ]; then
      touch "$BT_FIXTURE/start-failed"
      exit 1
    fi
    [ "${FAIL_START:-0}" = 0 ] || exit 1
    [ "${NO_SPAWN:-0}" = 0 ] || exit 0
    mkdir -p "$p"
    uid=$(id -u)
    printf 'Uid:\t%s\t%s\t%s\t%s\n' "$uid" "$uid" "$uid" "$uid" > "$p/status"
    printf '%s\n' bluealsa-aplay > "$p/comm"
    ln -s "$BT_FIXTURE/bluealsa-aplay" "$p/exe"
    ;;
  *) exit 2 ;;
esac
EOF
cat > "$BT_FIXTURE/bin/flock" <<'EOF'
#!/bin/sh
if [ "${LATE_PENDING:-0}" = 1 ] && [ "$*" = '-xn 7' ] && [ ! -e "$BT_FIXTURE/late-pending" ]; then
  "$REAL_FLOCK" "$@" || exit 1
  (umask 077; printf 'v2 1 0 0\n' > "$PULSAR_BT_OWNER"; : > "$PULSAR_BT_OWNER.pending") || exit 1
  touch "$BT_FIXTURE/late-pending"
  exit
fi
exec "$REAL_FLOCK" "$@"
EOF
cat > "$BT_FIXTURE/bin/pidof" <<'EOF'
#!/bin/sh
case "$*" in
  pulsar)
    if [ -n "${SELF_PID-}" ]; then echo "$SELF_PID ${EXTRA_PIDS-}"; exit 0; fi
    if [ -f "$BT_FIXTURE/pulsar-running" ]; then echo "501 ${EXTRA_PIDS-}"; exit 0; fi
    if [ "${MOCK_ENABLE_START:-0}" = 1 ] && [ -f "$BT_FIXTURE/supervisor-running" ]; then echo 501; exit 0; fi
    if [ -n "${EXTRA_PIDS-}" ]; then echo "$EXTRA_PIDS"; exit 0; fi
    if [ -s "$BT_FIXTURE/test/pid" ]; then
      read -r p < "$BT_FIXTURE/test/pid"
      if [ "$(readlink "/proc/$p/exe" 2>/dev/null)" = "$BT_FIXTURE/test/pulsar" ]; then echo "$p"; exit 0; fi
    fi ;;
  supervise.sh)
    if [ "${MOCK_ENABLE_EXIT:-0}" = 1 ] && [ -f "$BT_FIXTURE/supervisor-running" ] &&
       "$REAL_FLOCK" -n "$PULSAR_DIR/.pulsar-launch-lock" true; then
      rm "$BT_FIXTURE/supervisor-running"
      exit 1
    fi
    if [ "${START_PROD_AFTER_TEST_RESERVES:-0}" = 1 ] && [ -L "$BT_FIXTURE/test/bt-reserved" ]; then
      touch "$BT_FIXTURE/supervisor-running"
    fi
    if [ -f "$BT_FIXTURE/supervisor-running" ]; then echo 502; exit 0; fi ;;
  quasar_launcher2) [ ! -f "$BT_FIXTURE/quasar-running" ] || { echo 503; exit 0; } ;;
  'quasar_launcher2 maind') [ ! -f "$BT_FIXTURE/quasar-running" ] || { echo 503; exit 0; } ;;
esac
exit 1
EOF
cat > "$BT_FIXTURE/bin/killall" <<'EOF'
#!/bin/sh
case "$*" in
  pulsar|supervise.sh)
    if [ "${CHECK_LEGACY_STOP_LOCK:-0}" = 1 ] &&
       [ -e "/proc/$$/fd/9" ] && ! flock -n "$PULSAR_DIR/.station-test.lock" true; then
      printf '%s\n' "$1" >> "$BT_FIXTURE/legacy-stop-lock"
    fi ;;
esac
case "$*" in
  pulsar|'-9 pulsar')
    if [ -n "${LATE_ACQUIRE-}" ] && [ -f "$BT_FIXTURE/pulsar-running" ]; then
      (umask 077; printf '%s\n' "$LATE_ACQUIRE" > "$PULSAR_BT_OWNER") || exit 1
      "$PULSAR_BT_INIT" stop || exit 1
    fi
    rm -f "$BT_FIXTURE/pulsar-running" ;;
  supervise.sh|'-9 supervise.sh')
    if [ "${FAIL_RESUME_UID:-0}" = 1 ]; then printf '%s\n' supervisor:stop >> "$BT_FIXTURE/events"; fi
    rm -f "$BT_FIXTURE/supervisor-running" ;;
  *) exit 2 ;;
esac
EOF
cat > "$PULSAR_Q" <<'EOF'
#!/bin/sh
printf 'quasar:%s\n' "$1" >> "$BT_FIXTURE/events"
if [ "$1:${ADD_RESERVATION_ON_STOP:-0}" = stop:1 ]; then touch "$BT_FIXTURE/test/bt-reserved"; fi
EOF
cat > "$BT_FIXTURE/bin/sleep" <<'EOF'
#!/bin/sh
# Готовность тестового процесса подтверждает сигнал ниже, а не эта задержка.
if [ "$1" = 2 ] && [ "${HOLD_TEST_EXEC:-0}" = 1 ]; then
  touch "$BT_FIXTURE/launcher-held"
  i=0
  while [ ! -e "$BT_FIXTURE/exec-release" ] && [ "$i" -lt 500 ]; do
    "$REAL_SLEEP" 0.01
    i=$((i + 1))
  done
fi
if [ "$1" = 1 ] && [ "${HOLD_TEST_REGISTER:-0}" = 1 ]; then
  exec "$REAL_SLEEP" 1
fi
if [ "$1:${FAIL_BOOT_CHECK:-0}" = 1:1 ]; then
  touch "$BT_FIXTURE/boot-wait-crossed" "$BT_FIXTURE/quasar-running"
fi
if [ "$1:${HOLD_METADATA_RETRY:-0}" = 3:1 ]; then
  touch "$BT_FIXTURE/metadata-retry-held"
  i=0
  while [ ! -e "$BT_FIXTURE/metadata-retry-release" ] && [ "$i" -lt 100 ]; do
    "$REAL_SLEEP" 0.05
    i=$((i + 1))
  done
fi
case "$1" in 60|2) exec "$REAL_SLEEP" 0.15 ;; 1|3|6|12|24|30) exec "$REAL_SLEEP" 0.01 ;; esac
EOF
cat > "$BT_FIXTURE/bin/ln" <<'EOF'
#!/bin/sh
if [ "${HOLD_TEST_REGISTER:-0}" = 1 ] && [ "$#" = 3 ] && [ "$3" = "$BT_FIXTURE/test/test-launch" ]; then
  [ -e "/proc/$$/fd/9" ] || exit 1
  touch "$BT_FIXTURE/register-held"
  i=0
  while [ ! -e "$BT_FIXTURE/register-release" ] && [ "$i" -lt 500 ]; do
    "$REAL_SLEEP" 0.01
    i=$((i + 1))
  done
fi
exec "$REAL_LN" "$@"
EOF
cat > "$BT_FIXTURE/bin/env" <<'EOF'
#!/bin/sh
if [ "${HOLD_TEST_EXEC:-0}" = 1 ] && [ "${1:-}" = PULSAR_PORT_OFFSET=10000 ]; then
  [ ! -e "/proc/$$/fd/9" ] || exit 1
  [ ! -e "/proc/$$/fd/8" ] && flock -n "${PULSAR_BT_OWNER%/*}/.pulsar-bt-lock" true || exit 1
  touch "$BT_FIXTURE/exec-held"
  i=0
  while [ ! -e "$BT_FIXTURE/exec-release" ] && [ "$i" -lt 500 ]; do
    "$REAL_SLEEP" 0.01
    i=$((i + 1))
  done
fi
exec "$REAL_ENV" "$@"
EOF
cat > "$BT_FIXTURE/bin/ipcs" <<'EOF'
#!/bin/sh
if [ "$1" = -m ] && [ -n "${CHECK_DMIX_AFTER_PID:-}" ]; then
  if [ "$("$REAL_READLINK" "/proc/$CHECK_DMIX_AFTER_PID/exe" 2>/dev/null)" != "$BT_FIXTURE/test/pulsar" ]; then
    echo 'dmix:clear' >> "$BT_FIXTURE/events"
  fi
fi
if [ "${HOLD_TEST_STOP:-0}" = 1 ]; then
  touch "$BT_FIXTURE/stop-held"
  i=0
  while [ ! -e "$BT_FIXTURE/stop-release" ] && [ "$i" -lt 1000 ]; do
    "$REAL_SLEEP" 0.01
    i=$((i + 1))
  done
fi
exit 1
EOF
cat > "$BT_FIXTURE/bin/mktemp" <<'EOF'
#!/bin/sh
case "$*" in
  "$PULSAR_DIR"/.bt-probe.*)
    if [ "${FAIL_PROBE_TEMP:-0}" = 1 ] && [ ! -e "$BT_FIXTURE/probe-temp-failed" ]; then
      touch "$BT_FIXTURE/probe-temp-failed"
      exit 1
    fi ;;
esac
exec "$REAL_MKTEMP" "$@"
EOF
cat > "$BT_FIXTURE/bin/date" <<'EOF'
#!/bin/sh
if [ "${SHADOW_AT_START:-0}" = 1 ] && [ -e "$BT_FIXTURE/late-replacement" ]; then
  "$REAL_MV" "$BT_FIXTURE/late-replacement" "$PULSAR_DIR/pulsar" || exit 1
  echo 'install:renamed' >> "$BT_FIXTURE/events"
fi
exec "$REAL_DATE" "$@"
EOF
cat > "$BT_FIXTURE/bin/setsid" <<'EOF'
#!/bin/sh
[ "$*" = "$PULSAR_DIR/supervise.sh" ] || exit 2
if [ "${CHECK_START_LOCK:-0}" = 1 ]; then
  if [ -e "/proc/$$/fd/9" ] || flock -n "$PULSAR_DIR/.station-test.lock" true; then
    exit 1
  fi
fi
if [ "${FAIL_MODE_AFTER_HANDOFF:-0}" = 1 ]; then touch "$BT_FIXTURE/metadata-supervisor-active"; fi
echo 'supervisor:start' >> "$BT_FIXTURE/events"
touch "$BT_FIXTURE/supervisor-running"
if [ "${FAIL_MODE_AFTER_HANDOFF:-0}" = 1 ]; then
  "$@" || :
  rm "$BT_FIXTURE/supervisor-running" "$BT_FIXTURE/metadata-supervisor-active"
  touch "$BT_FIXTURE/metadata-supervisor-exited"
fi
EOF
cat > "$BT_FIXTURE/bin/mv" <<'EOF'
#!/bin/sh
if [ "${FAIL_REPLACE:-0}" = 1 ]; then
  case "$*" in '-f .pulsar-rollback.'*' pulsar') exit 1 ;; esac
fi
if [ "${FAIL_STATION_REPLACE:-0}" = 1 ]; then
  case "$*" in '-f .station-upload.'*' pulsar'|'-f .station-replace.'*'/pulsar pulsar') exit 1 ;; esac
fi
if [ "${CHECK_PUSH_LOCK:-0}" = 1 ]; then
  case "$2" in ./.upload.*)
    [ "$(pwd -P)" = "$BT_FIXTURE/test" ] &&
      ! flock -n "$PULSAR_DIR/.station-test.lock" true || exit 1 ;;
  esac
fi
exec "$REAL_MV" "$@"
EOF
cat > "$BT_FIXTURE/bin/cp" <<'EOF'
#!/bin/sh
if [ "${FAIL_STATION_COPY:-0}" = 1 ]; then
  case "$*" in '-p pulsar.orig .station-replace.'*) exit 1 ;; esac
fi
exec "$REAL_CP" "$@"
EOF
cat > "$BT_FIXTURE/bin/df" <<'EOF'
#!/bin/sh
printf '%s\n' 'Filesystem 1024-blocks Used Available Capacity Mounted on' 'fixture 100000 0 100000 0% /data'
EOF
cat > "$BT_FIXTURE/bin/ssh" <<'EOF'
#!/bin/sh
set -eu
while [ "$1" = -o ]; do shift 2; done
[ "$1" = station.invalid ]
shift
system_stat="s|/bin/stat /usr/bin/stat|$BT_FIXTURE/system-stat-bin $BT_FIXTURE/system-stat-usr|g"
[ "$(printf '%s' "$*" | wc -c)" -le 9000 ] || { echo 'Dropbear: MAX_CMD_LEN' >&2; exit 1; }
paths="$system_stat; s|/tmp/pulsar-agent.lock|$BT_FIXTURE/lock|g; s|/tmp/pulsar-test|$BT_FIXTURE/test|g; s|/data/pulsar|$PULSAR_DIR|g; s|/tmp/pulsar-bt-owner|$BT_FIXTURE/legacy-owner|g; s|/tmp/pulsar.log|$PULSAR_LOG|g"
if [ "$1" = sh ]; then
  for arg do
    shift
    case "$arg" in /tmp/pulsar-test) arg=$BT_FIXTURE/test ;; /data/pulsar) arg=$PULSAR_DIR ;; esac
    set -- "$@" "$arg"
  done
  if [ "${HOLD_TEST_STOP:-0}" = 1 ]; then printf '%s\n' "$$" > "$BT_FIXTURE/stop-shell"; fi
  if [ "${HOLD_TEST_REGISTER:-0}" = 1 ] || [ "${HOLD_TEST_EXEC:-0}" = 1 ]; then
    printf '%s\n' "$$" > "$BT_FIXTURE/launch-shell"
  fi
  snippet=$(mktemp "$BT_FIXTURE/ssh-snippet.XXXXXX")
  sed "$paths" > "$snippet"
  exec 3< "$snippet"
  rm -f "$snippet"
  exec "$@" <&3 3<&-
fi
cmd=$(printf '%s\n' "$1" | sed "$paths")
exec sh -c "$cmd"
EOF
chmod +x "$BT_FIXTURE"/bin/*
export PATH=$BT_FIXTURE/bin:$PATH
for script in ctl.sh supervise.sh; do
  sed "s|/tmp/pulsar-test|$BT_FIXTURE/test|g; s|/tmp/pulsar-bt-owner|$BT_FIXTURE/legacy-owner|g; s|/tmp/pulsar.log|$PULSAR_LOG|g" \
    "$station_scripts/$script" > "$PULSAR_DIR/$script"
done
chmod +x "$PULSAR_DIR/ctl.sh" "$PULSAR_DIR/supervise.sh"
chmod +x "$PULSAR_DIR/pulsar-meta"
ctl() { "$PULSAR_DIR/ctl.sh" "$@"; }
supervise() { sh "$PULSAR_DIR/supervise.sh" "$@"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
reject() { if "$@"; then fail "expected failure: $*"; fi; }
expect() { [ "$(cat "$events")" = "$1" ] || fail "expected [$1]; got [$(cat "$events")]"; }
marker() { (umask 077; printf '%s\n' "$1" > "$PULSAR_BT_OWNER"); }
trace() { : > "$events"; }
await_file() {
  i=0
  while [ ! -f "$1" ] && [ "$i" -lt 100 ]; do
    "$REAL_SLEEP" 0.05
    i=$((i + 1))
  done
  [ -f "$1" ] || fail "not reached: $1"
}
await_test_ready() {
  await_file "$BT_FIXTURE/test-ready"
  rm "$BT_FIXTURE/test-ready"
}
install_fixture() {
  cp "$1" "$PULSAR_DIR/pulsar.new"
  mv -f "$PULSAR_DIR/pulsar.new" "$PULSAR_DIR/pulsar"
}

await_test_lock_release() {
  i=0
  while ! flock -n "$PULSAR_DIR/.station-test.lock" true; do
    [ "$i" -lt 100 ] || fail 'test lifecycle lock survived termination'
    "$REAL_SLEEP" 0.01
    i=$((i + 1))
  done
}

fake_pulsar() {
  p=$PULSAR_BT_PROC/$1
  mkdir -p "$p"
  printf 'Uid:\t%s\t%s\t%s\t%s\n' "$2" "$2" "$2" "$2" > "$p/status"
  ln -s "$3" "$p/exe"
}

# SSH-адрес из окружения имеет приоритет; без него читается только одна строка файла.
mkdir -p "$XDG_CONFIG_HOME/pulsar/stations"
station_file=$XDG_CONFIG_HOME/pulsar/stations/lite2
printf '%s\n' 'not-the-env-host.invalid' > "$station_file"
sh "$station" lite2 status >/dev/null
printf '%s\n' station.invalid > "$station_file"
PULSAR_LITE2= sh "$station" lite2 status >/dev/null
printf '%s\n' station.invalid extra > "$station_file"
invalid=$(PULSAR_LANG=ru PULSAR_LITE2= sh "$station" lite2 status 2>&1) && fail 'accepted a multi-line destination'
case "$invalid" in *'ожидается одна строка с SSH-назначением'*) ;; *) fail "$invalid" ;; esac

# Пробник и восстановление без снимка ничего не мутируют.
ctl bt-restore --supported
ctl bt-restore --check
ctl bt-restore
expect ''
marker '1 0 1'
FAIL_META_PATH="$PULSAR_BT_OWNER" reject ctl bt-restore
[ "$(cat "$PULSAR_BT_OWNER")" = '1 0 1' ] || fail 'unreadable snapshot changed'
touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
FAIL_META_PATH="$PULSAR_BT_OWNER" reject ctl reload
[ -f "$PULSAR_DIR/enabled" ] && [ -f "$BT_FIXTURE/pulsar-running" ] &&
  [ -f "$BT_FIXTURE/supervisor-running" ] || fail 'unreadable snapshot stopped the running service'
rm "$PULSAR_DIR/enabled" "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
expect ''
chmod 644 "$PULSAR_BT_OWNER"
reject ctl bt-restore
reject ctl disable
expect ''
chmod 600 "$PULSAR_BT_OWNER"
printf '1 0 1\nextra\n' > "$PULSAR_BT_OWNER"
reject ctl bt-restore
expect ''
[ -f "$PULSAR_BT_OWNER" ]
printf '1 0 10' > "$PULSAR_BT_OWNER"
reject ctl bt-restore
expect ''
marker '0 1 0'
fake_pulsar 501 "$(id -u)" "$PULSAR_DIR/pulsar (deleted)"
fake_pulsar 504 "$(($(id -u) + 1))" "$PULSAR_DIR/pulsar"
fake_pulsar 505 "$(id -u)" "$BT_FIXTURE/unrelated/pulsar"
touch "$BT_FIXTURE/pulsar-running"
reject ctl bt-restore
reject ctl bt-restore --self
rm "$BT_FIXTURE/pulsar-running"
expect ''
EXTRA_PIDS='504 505' sh -c '
  p=$PULSAR_BT_PROC/$$
  mkdir "$p" && cp "/proc/$$/status" "$p/status" &&
    ln -s "$PULSAR_DIR/pulsar" "$p/exe" || exit 1
  SELF_PID=$$ "$1" bt-restore --self
  rc=$?
  rm -rf "$p"
  exit "$rc"
' fixture "$PULSAR_DIR/ctl.sh"
expect 'Pairable:false
Discoverable:true'
trace
marker '0 1 0'
EXTRA_PIDS='504 505' ctl bt-restore
expect 'Pairable:false
Discoverable:true'
[ ! -e "$PULSAR_BT_OWNER" ] || fail 'unrelated processes blocked stock restoration'
trace
# Параллельный возврат не должен применить снимок во второй раз.
marker '0 1 0'
HOLD_RESTORE=1 ctl bt-restore &
first=$!
await_file "$BT_FIXTURE/restore-held"
if flock -n "${PULSAR_BT_OWNER%/*}/.pulsar-bt-lock" true; then
  fail 'adapter restore is not holding the ownership lock'
fi
ctl bt-restore &
second=$!
: > "$BT_FIXTURE/restore-release"
wait "$first"
wait "$second" || ctl bt-restore
expect 'Pairable:false
Discoverable:true'
[ ! -e "$PULSAR_BT_OWNER" ] || fail 'serialized restore left its snapshot'
trace
# Зарегистрированный ребёнок ещё не виден в pidof, но его нужно остановить до скрытия адаптера.
(
  "$REAL_SLEEP" 30 &
  p=$!
  trap 'kill "$p" 2>/dev/null || :' EXIT
  started=$(awk '{ sub(/^.*\) /, ""); print $20 }' "/proc/$p/stat")
  (umask 077; printf '%s %s\n' "$p" "$((started + 1))" > "$PULSAR_DIR/.pulsar-daemon")
  ctl reload --stop
  kill -0 "$p" 2>/dev/null || fail 'stop signaled a reused production PID'
  [ ! -e "$PULSAR_DIR/.pulsar-daemon" ] || fail 'stop left stale production registration'
  expect ''
  (umask 077; printf '%s %s\n' "$p" "$started" > "$PULSAR_DIR/.pulsar-daemon")
  marker '0 1 0'
  CHECK_REGISTERED_STOP_PID="$p" ctl reload --stop
  [ ! -e "$PULSAR_DIR/.pulsar-daemon" ] || fail 'stop left production registration after child exit'
  if wait "$p" 2>/dev/null; then fail 'registered production child was not stopped'; fi
  trap - EXIT
  expect 'Discoverable:false
Pairable:false'
  rm "$PULSAR_BT_OWNER"
)
trace
# Пустой маркер без снимка не требует мутаций, подменённый маркер не читаем.
ln -s "$events" "$PULSAR_BT_OWNER.pending"
marker '1 0 0'
reject ctl bt-restore
expect ''
[ -f "$PULSAR_BT_OWNER" ] && [ -L "$PULSAR_BT_OWNER.pending" ] ||
  fail 'restore touched a symlink pending marker'
rm "$PULSAR_BT_OWNER" "$PULSAR_BT_OWNER.pending"
(umask 077; : > "$PULSAR_BT_OWNER.pending")
ctl bt-restore
expect ''
[ ! -e "$PULSAR_BT_OWNER.pending" ] || fail 'restore left an orphan pending marker'

# Если имя BlueZ перешло другому процессу, обе записи адресованы прежнему
# владельцу, а снимок остаётся до повторной попытки.
marker '1 0 1'
reject env TRACE_DBUS_ROUTES=1 SHIFT_BLUEZ_AT=Pairable "$PULSAR_DIR/ctl.sh" bt-restore
expect 'Pairable:true
Discoverable:false'
[ "$(cat "$BT_FIXTURE/dbus-routes")" = ':1.41:Pairable
:1.41:Discoverable' ] && [ -f "$PULSAR_BT_OWNER" ] && [ -f "$PULSAR_BT_OWNER.pending" ] ||
  fail 'restore mixed BlueZ owners or consumed the recovery state after an owner change'
trace
: > "$BT_FIXTURE/dbus-routes"
TRACE_DBUS_ROUTES=1 ctl bt-restore
expect 'Pairable:true
Discoverable:false
init:start'
[ "$(cat "$BT_FIXTURE/dbus-routes")" = ':1.42:Pairable
:1.42:Discoverable' ] && [ ! -e "$PULSAR_BT_OWNER" ] && [ ! -e "$PULSAR_BT_OWNER.pending" ] ||
  fail 'restore did not complete recovery against the new BlueZ owner'
"$PULSAR_BT_INIT" stop
rm "$BT_FIXTURE/bluez-owner"
trace
: > "$BT_FIXTURE/dbus-routes"
marker '1 0 0'
reject env TRACE_DBUS_ROUTES=1 SHIFT_BLUEZ_AT=Discoverable "$PULSAR_DIR/ctl.sh" bt-restore --hide
expect 'Discoverable:false
Pairable:false'
[ "$(cat "$BT_FIXTURE/dbus-routes")" = ':1.41:Discoverable
:1.41:Pairable' ] && [ -f "$PULSAR_BT_OWNER" ] ||
  fail 'hide mixed BlueZ owners or consumed the snapshot'
rm "$BT_FIXTURE/bluez-owner" "$PULSAR_BT_OWNER"
trace

# Обычный рестарт не применяет снимок. Disable возвращает только исходные флаги/процесс.
marker 'v2 0 1 0'
touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
ctl restart
expect ''
[ -f "$PULSAR_BT_OWNER" ]
touch "$BT_FIXTURE/pulsar-running"
reject env FAIL_FLAG=Discoverable "$PULSAR_DIR/ctl.sh" reload --stop
expect 'Discoverable:false
Pairable:false'
[ ! -e "$BT_FIXTURE/supervisor-running" ] || fail 'failed stop restarted production'
trace
FAIL_FLAG=Discoverable ctl reload
expect 'Discoverable:false
Pairable:false
supervisor:start'
[ -f "$BT_FIXTURE/supervisor-running" ] || fail 'ordinary reload stranded production'
trace
ctl reload --stop
expect 'Discoverable:false
Pairable:false'
trace
[ -f "$PULSAR_BT_OWNER" ]
[ -f "$PULSAR_DIR/enabled" ]
touch "$BT_FIXTURE/pulsar-running"
ctl disable
expect 'Pairable:false
Discoverable:true
quasar:start'
[ ! -e "$PULSAR_BT_OWNER" ] && [ ! -e "$PULSAR_DIR/enabled" ] || fail 'disable left ownership pending'

# Правдоподобный снимок чужого UID нельзя использовать или удалять при возврате в сток.
marker '1 0 1'
trace
touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
FOREIGN_OWNER=1 ctl disable
expect 'quasar:start'
[ "$(cat "$PULSAR_BT_OWNER")" = '1 0 1' ] && [ ! -e "$PULSAR_DIR/enabled" ] ||
  fail 'disable removed or honored a foreign marker'
trace
touch "$PULSAR_DIR/enabled"
reject env FOREIGN_OWNER=1 "$PULSAR_DIR/supervise.sh"
expect 'quasar:start'
[ "$(cat "$PULSAR_BT_OWNER")" = '1 0 1' ] && [ ! -e "$PULSAR_DIR/enabled" ] ||
  fail 'automatic fallback removed or honored a foreign marker'
rm "$PULSAR_BT_OWNER"
ln -s "$BT_FIXTURE/nonexistent" "$PULSAR_BT_OWNER"
trace
FOREIGN_OWNER=1 ctl disable
expect 'quasar:start'
[ -L "$PULSAR_BT_OWNER" ] || fail 'disable removed a foreign symlink'
rm "$PULSAR_BT_OWNER"

# После неудачного stop запущенный исходный экземпляр не дублируется при возврате.
"$PULSAR_BT_INIT" start
marker '1 0 1'
reject env FAIL_STOP=1 "$PULSAR_BT_INIT" stop
trace
ctl bt-restore
expect 'Pairable:true
Discoverable:false'
[ -d "$PULSAR_BT_PROC/101" ]
"$PULSAR_BT_INIT" stop
trace

# Ни чужой exe, ни тот же exe под чужим UID не являются штатным player.
mkdir -p "$PULSAR_BT_PROC/102"
printf '%s\n' bluealsa-aplay > "$PULSAR_BT_PROC/102/comm"
ln -s /elsewhere/bluealsa-aplay "$PULSAR_BT_PROC/102/exe"
mkdir -p "$PULSAR_BT_PROC/103"
printf '%s\n' bluealsa-aplay > "$PULSAR_BT_PROC/103/comm"
ln -s "$BT_FIXTURE/bluealsa-aplay" "$PULSAR_BT_PROC/103/exe"
other_uid=$(($(id -u) + 1))
printf 'Uid:\t%s\t%s\t%s\t%s\n' "$other_uid" "$other_uid" "$other_uid" "$other_uid" > "$PULSAR_BT_PROC/103/status"
marker '1 0 1'
reject env FAIL_FLAG=Pairable "$PULSAR_DIR/ctl.sh" disable
expect 'Pairable:true'
[ -f "$PULSAR_BT_OWNER" ]
trace
reject env NO_SPAWN=1 "$PULSAR_DIR/ctl.sh" disable
expect 'Pairable:true
Discoverable:false
init:start'
[ -f "$PULSAR_BT_OWNER" ]
trace
ctl disable
expect 'Pairable:true
Discoverable:false
init:start
quasar:start'
[ -d "$PULSAR_BT_PROC/101" ] && [ -d "$PULSAR_BT_PROC/102" ] && [ -d "$PULSAR_BT_PROC/103" ] &&
  [ ! -e "$PULSAR_BT_OWNER" ] || fail 'stock process not restored or unrelated process affected'

# Краш-цикл меняет бинарь только после восстановления, не возвращая player между попытками.
cat > "$PULSAR_DIR/pulsar" <<'EOF'
#!/bin/sh
if [ "${1-}" = --version ]; then
  [ "$*" = '--version --supervisor-protocol' ] || exit 2
  [ "$0" != "$PULSAR_DIR/pulsar" ] || exit 2
  echo probe >> "$BT_FIXTURE/probes"
  echo pulsar-bt-managed/1
  exit 0
fi
if [ ! -e "$PULSAR_BT_OWNER" ]; then
  (umask 077; printf 'v2 1 1 1\n' > "$PULSAR_BT_OWNER") || exit 2
  "$PULSAR_BT_INIT" stop || exit 2
fi
printf 'new:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
exit 1
EOF
cp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/new"
cat > "$PULSAR_DIR/pulsar.prev" <<'EOF'
#!/bin/sh
printf 'prev:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
if [ -f "$BT_FIXTURE/prev-restarted" ]; then
  mv "$BT_FIXTURE/corrected" "$PULSAR_DIR/pulsar"
else
  touch "$BT_FIXTURE/prev-restarted"
fi
touch "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
"$PULSAR_DIR/ctl.sh" restart </dev/null >/dev/null 2>&1 &
wait "$!"
EOF
cat > "$BT_FIXTURE/corrected" <<'EOF'
#!/bin/sh
if [ "${1-}" = --version ]; then echo pulsar-bt-managed/1; exit 0; fi
printf 'corrected:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
rm -f "$PULSAR_DIR/enabled" "$BT_FIXTURE/supervisor-running"
EOF
chmod +x "$PULSAR_DIR/pulsar" "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/corrected"
loops=$(for i in 1 2 3 4 5; do printf 'new:1\nDiscoverable:false\nPairable:false\n'; done)
trace
touch "$PULSAR_DIR/enabled"
FAIL_START_ONCE=1 supervise
expect "init:stop
$loops
Pairable:true
Discoverable:true
init:start
Pairable:true
Discoverable:true
init:start
prev:0
prev:0
corrected:1"
[ ! -e "$PULSAR_BT_OWNER" ]
[ "$(cat "$BT_FIXTURE/probes")" = probe ] || fail 'repeated capability probe for the same inode'

# Ручной откат (в т.ч. из установщика): отказ копии не гасит текущий сервис,
# отказ замены после возврата Bluetooth запускает незаменённый бинарь.
cat > "$PULSAR_DIR/pulsar.prev" <<'EOF'
#!/bin/sh
printf 'manual-prev:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
rm -f "$PULSAR_DIR/enabled"
EOF
chmod +x "$PULSAR_DIR/pulsar.prev"
cp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-manual"
ln "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-manual-inode"
touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/supervisor-running" "$BT_FIXTURE/pulsar-running"
marker '1 0 0'
mv "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/manual-prev"
trace
reject ctl rollback
expect ''
[ -f "$BT_FIXTURE/pulsar-running" ] && [ -f "$BT_FIXTURE/supervisor-running" ] ||
  fail 'rollback stopped the service before its replacement was ready'
mv "$BT_FIXTURE/manual-prev" "$PULSAR_DIR/pulsar.prev"
reject env FAIL_FLAG=Discoverable "$PULSAR_DIR/ctl.sh" rollback
expect 'Pairable:true
Discoverable:false
supervisor:start'
[ -f "$BT_FIXTURE/supervisor-running" ] && [ -f "$PULSAR_DIR/enabled" ] &&
  [ -f "$PULSAR_BT_OWNER" ] && [ -f "$PULSAR_BT_OWNER.pending" ] &&
  [ "$PULSAR_DIR/pulsar" -ef "$BT_FIXTURE/before-manual-inode" ] ||
  fail 'failed manual restore stranded the service, lost recovery state or changed the inode'
trace
reject env FAIL_REPLACE=1 "$PULSAR_DIR/ctl.sh" rollback
expect 'Pairable:true
Discoverable:false
supervisor:start'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-manual"
[ ! -e "$PULSAR_BT_OWNER" ]
trace
marker '1 0 0'
rm -f "$BT_FIXTURE/restore-held" "$BT_FIXTURE/restore-release"
HOLD_RESTORE=1 ctl rollback &
rolling_back=$!
await_file "$BT_FIXTURE/restore-held"
reject ctl rollback
touch "$BT_FIXTURE/restore-release"
wait "$rolling_back"
(set -- "$PULSAR_DIR"/.pulsar-rollback.*; [ "$#" -eq 1 ] && [ ! -e "$1" ]) ||
  fail 'rollback left a staged executable'
expect 'Pairable:true
Discoverable:false
supervisor:start'
[ "$PULSAR_DIR/pulsar" -ef "$PULSAR_DIR/pulsar.bt-blocked" ]
trace
reject env FAIL_REPLACE=1 "$PULSAR_DIR/ctl.sh" rollback
expect 'supervisor:start'
[ "$PULSAR_DIR/pulsar" -ef "$PULSAR_DIR/pulsar.bt-blocked" ] ||
  fail 'failed second rollback lost the current Bluetooth guard'
rm "$BT_FIXTURE/supervisor-running"
trace
supervise
expect 'manual-prev:0'
install_fixture "$BT_FIXTURE/before-manual"
trace
touch "$PULSAR_DIR/enabled"
PULSAR_BT_MANAGED=0 supervise
expect 'corrected:0'

# Ветка give_back без пригодной .prev использует тот же протокол.
rm -f "$PULSAR_DIR/pulsar" "$PULSAR_DIR/pulsar.prev"
marker '0 0 0'
trace
touch "$PULSAR_DIR/enabled"
chmod 755 "$BT_FIXTURE/test"
touch "$BT_FIXTURE/test/bt-reserved"
FAIL_MODE_STAGE=give-back reject supervise
rm "$BT_FIXTURE/test/bt-reserved"
chmod 700 "$BT_FIXTURE/test"
expect 'Pairable:false
Discoverable:false
mode:failed:give-back
quasar:start'
[ ! -e "$PULSAR_BT_OWNER" ] && [ ! -e "$PULSAR_DIR/enabled" ] || fail 'give_back left ownership pending'

# Без flock неуправляемый Pulsar должен запуститься и через ctl, и из supervisor.
no_flock=$BT_FIXTURE/no-flock
mkdir "$no_flock"
for command in awk cat date grep id ipcs killall mv pidof rm setsid sleep touch wc; do
  ln -s "$(command -v "$command")" "$no_flock/$command"
done
cat > "$BT_FIXTURE/no-flock-binary" <<'EOF'
#!/bin/sh
if [ "${FAIL_START_AND_RETURN_YANDEX:-0}" = startup-crash ]; then
  if [ "$*" = '--version --supervisor-protocol' ]; then echo pulsar-bt-managed/1; exit 0; fi
  [ "$PULSAR_BT_MANAGED" = 1 ] || exit 2
  (umask 077; printf 'v2 1 1 1\n' > "$PULSAR_BT_OWNER") || exit 2
  "$PULSAR_BT_INIT" stop || exit 2
  echo 'managed:crash' >> "$BT_FIXTURE/events"
  touch "$BT_FIXTURE/quasar-running"
  exit 1
fi
[ "$PULSAR_BT_MANAGED" = 0 ] || exit 2
echo 'unmanaged:no-flock' >> "$BT_FIXTURE/events"
rm "$PULSAR_DIR/enabled"
EOF
chmod +x "$BT_FIXTURE/no-flock-binary"
install_fixture "$BT_FIXTURE/no-flock-binary"
trace
touch "$BT_FIXTURE/test/bt-reserved"
printf 'language=ru\nlanguage=EN_gb' > "$PULSAR_DIR/state.conf"
: > "$PULSAR_LOG"
msg=$(GONE_META_PATH="$BT_FIXTURE/test" MOCK_ENABLE_START=1 PATH="$no_flock" ctl enable)
[ "$msg" = enabled ] || fail "expected English enable result: $msg"
GONE_META_PATH="$BT_FIXTURE/test" PATH="$no_flock" /bin/sh "$PULSAR_DIR/supervise.sh"
expect 'quasar:stop
supervisor:start
unmanaged:no-flock'
grep -q '^=== start ' "$PULSAR_LOG"
grep -q '^=== exit 0 after [0-9][0-9]*s ' "$PULSAR_LOG"
printf 'language=rU-RU\n' > "$PULSAR_DIR/state.conf"
msg=$(PATH="$no_flock" ctl api-key)
[ "$msg" = 'Ключ API: не задан (API без шифрования)' ] || fail "expected Russian API key status: $msg"
rm "$PULSAR_DIR/state.conf"
rm -f "$BT_FIXTURE/supervisor-running"
rm "$BT_FIXTURE/test/bt-reserved"
for identity_path in "$PULSAR_DIR" "$PULSAR_DIR/pulsar"; do
  rm -f "$BT_FIXTURE/identity-failed"
  touch "$PULSAR_DIR/enabled"
  trace
  FAIL_IDENTITY_ONCE="$identity_path" PATH="$no_flock" /bin/sh "$PULSAR_DIR/supervise.sh"
  expect 'unmanaged:no-flock'
  [ -f "$BT_FIXTURE/identity-failed" ] || fail 'identity retry was not exercised'
done
trace
rm "$BT_FIXTURE/identity-failed"
touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/quasar-running"
FAIL_IDENTITY_ONCE="$PULSAR_DIR" reject supervise
expect ''
[ -f "$BT_FIXTURE/identity-failed" ] && [ -f "$PULSAR_DIR/enabled" ] ||
  fail 'supervisor should leave the running Yandex stack in place'
rm "$BT_FIXTURE/quasar-running"

# Отсутствие или поломка поставляемого helper не должны отключать рабочий стек.
printf 'yandex,pickle\0' > "$BT_FIXTURE/compatible"
sed "s|/data/pulsar|$PULSAR_DIR|g; s|/tmp/pulsar-boot.lock|$BT_FIXTURE/boot.lock|g; s|/proc/device-tree/compatible|$BT_FIXTURE/compatible|g; s|/proc/device-tree/amlogic-dt-id|$BT_FIXTURE/amlogic-dt-id|g; s|/system/vendor/quasar/|$BT_FIXTURE/bin/|g; s|$BT_FIXTURE/bin/q stop|$PULSAR_Q stop|g" \
  "$station_scripts/boot.sh" > "$BT_FIXTURE/boot.sh"
rm -f "$PULSAR_DIR/pulsar.bad"
cp "$PULSAR_DIR/pulsar" "$PULSAR_DIR/pulsar.prev"
mv "$PULSAR_DIR/pulsar-meta" "$BT_FIXTURE/meta.saved"
printf '%s\n' 'existing test key' > "$PULSAR_DIR/api_key"
for absent in missing non-executable empty-executable; do
  meta_text='pulsar-meta недоступен: повторно запустите установщик Pulsar'
  boot_text='штатный стек оставлен'
  case "$absent" in
    non-executable)
      cp "$BT_FIXTURE/meta.saved" "$PULSAR_DIR/pulsar-meta"
      chmod 644 "$PULSAR_DIR/pulsar-meta"
      printf 'language=EN-GB\n' > "$PULSAR_DIR/state.conf"
      meta_text='pulsar-meta unavailable: run the Pulsar installer again'
      boot_text='left the Yandex stack running' ;;
    empty-executable)
      : > "$PULSAR_DIR/pulsar-meta"
      chmod 755 "$PULSAR_DIR/pulsar-meta"
      printf '%s\n' 'language=en' "language=\$(touch '$BT_FIXTURE/state-executed')" \
        "extra=\$(touch '$BT_FIXTURE/state-executed')" > "$PULSAR_DIR/state.conf" ;;
  esac
  trace
  rm -f "$PULSAR_DIR/enabled"
  reject ctl enable
  [ ! -e "$PULSAR_DIR/enabled" ] || fail 'enable changed state without metadata'
  touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
  marker '1 0 0'
  for action in disable reload restart rollback bt-restore; do reject ctl "$action"; done
  reject ctl api-key clear
  reject ctl api-key AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
  [ "$(cat "$PULSAR_DIR/api_key")" = 'existing test key' ] || fail 'broken helper changed API key'
  rc=0
  msg=$(PATH="$no_flock" ctl boot-check 2>&1) || rc=$?
  [ "$rc" = 1 ] && [ "$msg" = "$meta_text" ] || fail "boot-check: $rc ($msg)"
  rm -f "$PULSAR_DIR/boot-error"
  rm -f "$BT_FIXTURE/metadata-retry-held" "$BT_FIXTURE/metadata-retry-release"
  HOLD_METADATA_RETRY=1 PATH="$no_flock" /bin/sh "$PULSAR_DIR/supervise.sh" &
  waiting_supervisor=$!
  await_file "$BT_FIXTURE/metadata-retry-held"
  kill -0 "$waiting_supervisor" || fail 'supervisor exited instead of waiting for metadata'
  [ "$(cat "$PULSAR_DIR/boot-error")" = "=== supervise: $meta_text" ] ||
    fail 'supervisor localized its missing helper diagnostic incorrectly'
  rm "$PULSAR_DIR/enabled"
  touch "$BT_FIXTURE/metadata-retry-release"
  rc=0
  wait "$waiting_supervisor" || rc=$?
  [ "$rc" = 1 ] || fail "supervisor status after disable: $rc"
  touch "$PULSAR_DIR/enabled"
  rc=0
  PATH="$no_flock" /bin/sh "$BT_FIXTURE/boot.sh" || rc=$?
  [ "$rc" = 1 ] && [ "$(cat "$PULSAR_DIR/boot-error")" = "=== boot: $boot_text: $meta_text" ] ||
    fail "boot status or localized diagnostic: $rc ($(cat "$PULSAR_DIR/boot-error"))"
  ctl status >/dev/null
  ctl api-key >/dev/null
  [ -f "$PULSAR_DIR/enabled" ] && [ -f "$BT_FIXTURE/pulsar-running" ] &&
    [ -f "$BT_FIXTURE/supervisor-running" ] && [ ! -e "$BT_FIXTURE/boot.lock" ] ||
    fail 'broken helper changed running state or acquired boot lock'
  [ "$(cat "$PULSAR_BT_OWNER")" = '1 0 0' ] && [ ! -e "$PULSAR_DIR/pulsar.bad" ] ||
    fail 'broken helper changed ownership or rollback state'
  cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/no-flock-binary"
  cmp "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/no-flock-binary"
  expect ''
done
[ ! -e "$BT_FIXTURE/state-executed" ] || fail 'station script executed contents of state.conf'
rm -f "$PULSAR_LOG"
printf 'language=en\n' > "$PULSAR_DIR/state.conf"
expected_log=$(cat "$PULSAR_DIR/boot-error")
[ "$(ctl log 1)" = "$expected_log" ] || fail 'ctl log changed the boot diagnostic'
[ "$(sh "$station" lite2 log 1)" = "$expected_log" ] || fail 'station log changed the boot diagnostic'
rm "$PULSAR_DIR/state.conf"
mv -f "$BT_FIXTURE/meta.saved" "$PULSAR_DIR/pulsar-meta"
rm "$PULSAR_BT_OWNER" "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running" "$PULSAR_DIR/api_key"
touch "$BT_FIXTURE/test/bt-reserved"
FAIL_META_PATH="$BT_FIXTURE/test" reject sh "$BT_FIXTURE/boot.sh"
grep -q 'Не удалось проверить метаданные тестового каталога Bluetooth' "$PULSAR_DIR/boot-error"
rm "$BT_FIXTURE/test/bt-reserved"
[ ! -e "$BT_FIXTURE/boot.lock" ] || fail 'boot took lock before checking test metadata'
legacy_marker=$BT_FIXTURE/legacy-owner
(umask 077; printf '1 0 0\n' > "$legacy_marker")
PULSAR_BT_OWNER= FAIL_META_PATH="$legacy_marker" reject sh "$BT_FIXTURE/boot.sh"
grep -q 'Не удалось проверить владельца маркера Bluetooth' "$PULSAR_DIR/boot-error"
rm "$PULSAR_DIR/enabled"
PULSAR_BT_OWNER= FAIL_META_PATH="$legacy_marker" reject ctl enable
[ ! -e "$PULSAR_DIR/enabled" ] && [ ! -e "$BT_FIXTURE/boot.lock" ] &&
  [ "$(cat "$legacy_marker")" = '1 0 0' ] || fail 'unreadable legacy marker did not block startup'
rm "$legacy_marker"
touch "$PULSAR_DIR/enabled"
trace
FAIL_BOOT_CHECK=1 reject sh "$BT_FIXTURE/boot.sh"
expect ''
[ -f "$BT_FIXTURE/boot-wait-crossed" ] && [ -f "$BT_FIXTURE/quasar-running" ] &&
  grep -q 'pulsar-meta недоступен' "$PULSAR_DIR/boot-error" ||
  fail 'boot stopped Yandex after metadata became unavailable'
[ ! -e "$BT_FIXTURE/boot.lock" ] || fail 'late boot rejection kept the lock'
rm "$BT_FIXTURE/quasar-running"
expect ''
sh "$BT_FIXTURE/boot.sh"
expect 'quasar:stop
supervisor:start'
rm "$BT_FIXTURE/supervisor-running"

# Снимок появился между первичной проверкой и блокировкой запуска.
trace
touch "$PULSAR_DIR/enabled"
printf 'stale diagnostic\n' > "$PULSAR_DIR/boot-error"
PULSAR_BT_MANAGED=0 LATE_PENDING=1 supervise
expect 'Pairable:true
Discoverable:false
unmanaged:no-flock'
[ ! -e "$PULSAR_BT_OWNER.pending" ] || fail 'supervisor launched before late Bluetooth recovery'
[ ! -e "$PULSAR_DIR/boot-error" ] || fail 'supervisor launch left a stale startup error'

# При пустом стенде ctl не читает права каталога; при резерве повторяет
# проверку до остановки Яндекса или после возврата владения соответственно.
trace
FAIL_META_PATH="$BT_FIXTURE/test" MOCK_ENABLE_START=1 ctl enable
expect 'quasar:stop
supervisor:start'
rm -f "$BT_FIXTURE/supervisor-running" "$PULSAR_DIR/enabled"
trace
FAIL_ENABLE_META=1 reject ctl enable
expect 'identity:failed:enable
identity:failed:enable
identity:failed:enable'
[ ! -e "$PULSAR_DIR/enabled" ] && [ ! -e "$BT_FIXTURE/supervisor-running" ] ||
  fail 'enable changed state after the locked metadata check failed'
chmod 755 "$BT_FIXTURE/test"
touch "$BT_FIXTURE/test/bt-reserved"
trace
FAIL_MODE_STAGE=enable-first MOCK_ENABLE_START=1 ctl enable
expect 'mode:failed:enable-first
quasar:stop
supervisor:start'
rm -f "$BT_FIXTURE/supervisor-running" "$PULSAR_DIR/enabled"
trace
FAIL_MODE_STAGE=enable MOCK_ENABLE_START=1 ctl enable
expect 'mode:failed:enable
quasar:stop
supervisor:start'
rm -f "$BT_FIXTURE/supervisor-running" "$PULSAR_DIR/enabled"
trace
FAIL_MODE_STAGE=enable-after-stop MOCK_ENABLE_START=1 ctl enable
expect 'quasar:stop
mode:failed:enable-after-stop
supervisor:start'
marker '0 0 0'
trace
FAIL_MODE_STAGE=disable ctl disable
expect 'Pairable:false
Discoverable:false
mode:failed:disable
quasar:start'
rm "$BT_FIXTURE/test/bt-reserved"
chmod 700 "$BT_FIXTURE/test"
trace
ADD_RESERVATION_ON_STOP=1 reject ctl enable
expect 'quasar:stop'
[ ! -e "$BT_FIXTURE/supervisor-running" ] || fail 'enable ignored a reservation created during stop'
rm -f "$BT_FIXTURE/test/bt-reserved" "$PULSAR_DIR/enabled"
trace
msg=$(MOCK_ENABLE_EXIT=1 ctl enable 2>&1) && fail 'enable reported success after supervisor exited'
case "$msg" in *'Супервизор завершился до запуска Pulsar'*) ;; *) fail "$msg" ;; esac
expect 'quasar:stop
supervisor:start'
rm -f "$PULSAR_DIR/enabled"

for reservation in kept removed yandex startup-crash legacy; do
  trace
  rm -f "$BT_FIXTURE/metadata-retry-held" "$BT_FIXTURE/metadata-retry-release" \
    "$BT_FIXTURE/metadata-supervisor-exited"
  launch_path=$no_flock
  owner_override=$PULSAR_BT_OWNER
  if [ "$reservation" = kept ]; then
    printf 'language=ru\n' > "$PULSAR_DIR/state.conf"
    : > "$PULSAR_LOG"
  fi
  if [ "$reservation" = legacy ]; then launch_path=$PATH; owner_override=; fi
  if [ "$reservation" = startup-crash ]; then
    launch_path=$PATH
    rm -f "$BT_FIXTURE/restore-held" "$BT_FIXTURE/restore-release"
  fi
  rc=0
  msg=$(ADD_RESERVATION_ON_STOP=1 FAIL_MODE_AFTER_HANDOFF=1 HOLD_METADATA_RETRY=1 PULSAR_BT_OWNER="$owner_override" \
    FAIL_START_AND_RETURN_YANDEX="$reservation" PATH="$launch_path" ctl enable 2>&1) || rc=$?
  [ "$rc" = 76 ] || fail "enable status while waiting: $rc ($msg)"
  case "$msg" in *'Запуск Pulsar ещё не подтверждён'*) ;; *) fail "$msg" ;; esac
  await_file "$BT_FIXTURE/metadata-retry-held"
  expect 'quasar:stop
supervisor:start'
  [ -f "$PULSAR_DIR/enabled" ] && [ -f "$BT_FIXTURE/test/bt-reserved" ] ||
    fail 'supervisor did not wait for Bluetooth metadata with the reservation in place'
  if [ "$reservation" = kept ]; then
    grep -q '^=== supervise: Не удалось проверить метаданные тестового каталога Bluetooth' "$PULSAR_LOG"
    printf 'language=en\n' > "$PULSAR_DIR/state.conf.new"
    mv "$PULSAR_DIR/state.conf.new" "$PULSAR_DIR/state.conf"
  else
    rm "$BT_FIXTURE/test/bt-reserved"
  fi
  if [ "$reservation" = yandex ]; then touch "$BT_FIXTURE/quasar-running"; fi
  if [ "$reservation" = legacy ]; then
    (umask 077; printf '1 1 1\n' > "$BT_FIXTURE/legacy-owner")
    "$PULSAR_BT_INIT" stop
    touch "$BT_FIXTURE/quasar-running"
  fi
  touch "$BT_FIXTURE/metadata-retry-release"
  if [ "$reservation" = startup-crash ]; then
    await_file "$BT_FIXTURE/restore-held"
    msg=$(ctl enable 2>&1) && fail 'enable reported success while the old supervisor was returning Bluetooth'
    case "$msg" in *'дождитесь завершения перехода'*) ;; *) fail "$msg" ;; esac
    [ -f "$BT_FIXTURE/quasar-running" ] || fail 'enable stopped Yandex during Bluetooth recovery'
    touch "$BT_FIXTURE/restore-release"
  fi
  await_file "$BT_FIXTURE/metadata-supervisor-exited"
  case "$reservation" in
    kept)
    expect 'quasar:stop
supervisor:start'
    grep -q '^=== supervise: Bluetooth ownership for the test instance has not been restored: run test-stop' "$PULSAR_LOG"
    [ -f "$BT_FIXTURE/test/bt-reserved" ] || fail 'supervisor removed the active reservation'
    rm "$BT_FIXTURE/test/bt-reserved" "$PULSAR_DIR/enabled" "$PULSAR_DIR/state.conf" ;;
    removed)
    expect 'quasar:stop
supervisor:start
unmanaged:no-flock' ;;
    yandex)
    expect 'quasar:stop
supervisor:start'
    [ -f "$BT_FIXTURE/quasar-running" ] || fail 'deferred launch interfered with Yandex restart'
    rm "$BT_FIXTURE/quasar-running" "$PULSAR_DIR/enabled" ;;
    legacy)
    expect 'quasar:stop
supervisor:start
init:stop
Pairable:true
Discoverable:true
init:start'
    [ ! -e "$BT_FIXTURE/legacy-owner" ] && [ -f "$BT_FIXTURE/quasar-running" ] ||
      fail 'deferred launch did not return legacy ownership to Yandex'
    rm "$BT_FIXTURE/quasar-running" "$PULSAR_DIR/enabled" ;;
    startup-crash)
    expect 'quasar:stop
supervisor:start
init:stop
managed:crash
Discoverable:false
Pairable:false
Pairable:true
Discoverable:true
init:start'
    [ -f "$BT_FIXTURE/quasar-running" ] && [ ! -e "$PULSAR_BT_OWNER" ] &&
      [ ! -e "$PULSAR_BT_OWNER.pending" ] || fail 'startup retry did not return Bluetooth to Yandex'
    rm "$BT_FIXTURE/quasar-running" "$PULSAR_DIR/enabled"
    trace
    MOCK_ENABLE_START=1 ctl enable
    expect 'quasar:stop
supervisor:start'
    rm "$BT_FIXTURE/supervisor-running" "$PULSAR_DIR/enabled" ;;
  esac
done
trace
(umask 077; : > "$BT_FIXTURE/legacy-owner.pending")
(umask 077; : > "$PULSAR_DIR/.pulsar-bt-lock")
touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
PULSAR_BT_OWNER= FAIL_PENDING_UID=1 FAIL_LOCK_MODE=1 ctl disable
expect 'quasar:start'
[ -f "$BT_FIXTURE/lock-mode-failed" ] && [ -f "$BT_FIXTURE/pending-uid-failed" ] &&
  [ ! -e "$BT_FIXTURE/legacy-owner.pending" ] ||
  fail 'disable did not complete legacy recovery after transient metadata failure'

# Обычное переименование при обновлении из HA может установить старый бинарь без служебных флагов Bluetooth.
cat > "$BT_FIXTURE/replacing" <<'EOF'
#!/bin/sh
if [ "${1-}" = --version ]; then echo pulsar-bt-managed/1; exit 0; fi
[ "$PULSAR_BT_MANAGED" = 1 ] || exit 2
(umask 077; printf 'v2 1 0 1\n' > "$PULSAR_BT_OWNER") || exit 2
"$PULSAR_BT_INIT" stop || exit 2
mv "$BT_FIXTURE/stable.new" "$PULSAR_DIR/pulsar" || exit 2
printf 'updated\n' >> "$BT_FIXTURE/events"
EOF
cat > "$BT_FIXTURE/stable" <<'EOF'
#!/bin/sh
if [ "${1-}" = --version ]; then
  [ "$0" != "$PULSAR_DIR/pulsar" ] || exit 2
  printf 'pulsar legacy\n'
  exit 0
fi
[ "$#" = 1 ] && [ "$1" = "$PULSAR_DIR/state.conf" ] &&
  [ "$0" = "$PULSAR_DIR/pulsar" ] && [ "$PULSAR_BT_MANAGED" = 0 ] &&
  [ -z "$PULSAR_INSTALLED_BINARY" ] &&
  [ ! -e "$PULSAR_BT_OWNER" ] && [ -d "$PULSAR_BT_PROC/101" ] || exit 2
printf 'stable\n' >> "$BT_FIXTURE/events"
rm -f "$PULSAR_DIR/enabled"
EOF
chmod +x "$BT_FIXTURE/replacing" "$BT_FIXTURE/stable"
for fail_flag in '' Pairable; do
  install_fixture "$BT_FIXTURE/replacing"
  cp "$BT_FIXTURE/stable" "$BT_FIXTURE/stable.new"
  trace
  touch "$PULSAR_DIR/enabled"
  if [ -n "$fail_flag" ]; then
    FAIL_FLAG="$fail_flag" FAIL_VALUE=true FAIL_FLAG_ONCE=1 supervise
    expect 'init:stop
updated
Discoverable:false
Pairable:false
Pairable:true
Pairable:true
Discoverable:false
init:start
stable'
  else
    supervise
    expect 'init:stop
updated
Discoverable:false
Pairable:false
Pairable:true
Discoverable:false
init:start
stable'
  fi
done

# Новый supervisor возвращает снимок неизвестного происхождения, повторяет временно
# неудавшиеся операции и ждёт штатный player перед запуском нового бинаря.
install_fixture "$BT_FIXTURE/stable"
"$PULSAR_BT_INIT" stop
marker '1 0 1'
rm "$BT_FIXTURE/flag-failed"
trace
touch "$PULSAR_DIR/enabled"
FAIL_FLAG=Pairable FAIL_FLAG_ONCE=1 supervise
expect 'Pairable:true
Pairable:true
Discoverable:false
init:start
stable'

# Перезапуск supervisor с тем же бинарём не должен возвращать штатный тракт.
cat > "$BT_FIXTURE/same" <<'EOF'
#!/bin/sh
set -eu
if [ "${1-}" = --version ]; then echo pulsar-bt-managed/1; exit 0; fi
if [ ! -e "$PULSAR_BT_OWNER" ]; then
  (umask 077; printf 'v2 1 0 1\n' > "$PULSAR_BT_OWNER")
  "$PULSAR_BT_INIT" stop
fi
[ ! -e "$PULSAR_BT_PROC/101" ]
printf 'same:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
rm "$PULSAR_DIR/enabled"
EOF
chmod +x "$BT_FIXTURE/same"
install_fixture "$BT_FIXTURE/same"
trace
touch "$PULSAR_DIR/enabled"
supervise
expect 'init:stop
same:1
Discoverable:false
Pairable:false'
trace
touch "$PULSAR_DIR/enabled"
supervise
expect 'same:1
Discoverable:false
Pairable:false'
# Тот же inode после неоконченного возврата всё равно ждёт штатный player.
reject env FAIL_FLAG=Pairable "$PULSAR_DIR/ctl.sh" bt-restore
trace
touch "$PULSAR_DIR/enabled"
supervise
expect 'Pairable:true
Discoverable:false
init:start
init:stop
same:1
Discoverable:false
Pairable:false'
[ ! -e "$PULSAR_BT_OWNER.pending" ] || fail 'supervisor left unfinished stock recovery pending'
ctl bt-restore

# Временная ошибка mktemp или самого запуска не должна отравить тот же inode.
# Завершённый ответ старого бинаря, напротив, достаточно спросить один раз.
cat > "$BT_FIXTURE/probe-retry" <<'EOF'
#!/bin/sh
if [ "${1-}" = --version ]; then
  echo probe >> "$BT_FIXTURE/retry-probes"
  if [ "${FAIL_PROBE_RUN:-0}" = 1 ] && [ ! -e "$BT_FIXTURE/probe-run-failed" ]; then
    touch "$BT_FIXTURE/probe-run-failed"
    echo 'pulsar legacy'
    exit 1
  fi
  if [ "${PROBE_OLD:-0}" = 1 ]; then echo 'pulsar legacy'; else echo pulsar-bt-managed/1; fi
  exit 0
fi
printf 'probe-launch:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
if [ "$PULSAR_BT_MANAGED" = 1 ] ||
  { [ "${PROBE_OLD:-0}" = 1 ] && [ -e "$BT_FIXTURE/probe-old-launched" ]; }; then
  rm "$PULSAR_DIR/enabled"
fi
touch "$BT_FIXTURE/probe-old-launched"
exit 1
EOF
chmod +x "$BT_FIXTURE/probe-retry"
for probe_failure in FAIL_PROBE_TEMP FAIL_PROBE_RUN PROBE_OLD; do
  install_fixture "$BT_FIXTURE/probe-retry"
  rm -f "$BT_FIXTURE/probe-old-launched"
  : > "$BT_FIXTURE/retry-probes"
  trace
  touch "$PULSAR_DIR/enabled"
  env "$probe_failure=1" "$PULSAR_DIR/supervise.sh"
  if [ "$probe_failure" = PROBE_OLD ]; then
    expect 'probe-launch:0
probe-launch:0'
  else
    expect 'probe-launch:0
probe-launch:1'
  fi
  if [ "$probe_failure" = FAIL_PROBE_RUN ]; then
    [ "$(cat "$BT_FIXTURE/retry-probes")" = 'probe
probe' ] || fail 'transient probe execution was cached'
  else
    [ "$(cat "$BT_FIXTURE/retry-probes")" = probe ] || fail 'expected exactly one completed probe'
  fi
done

# Ошибка чтения живого снимка не должна завершить supervisor между перезапусками.
install_fixture "$BT_FIXTURE/probe-retry"
trace
touch "$PULSAR_DIR/enabled"
supervise
expect 'probe-launch:1'
marker '1 0 0'
trace
touch "$PULSAR_DIR/enabled"
FAIL_SIZE_ONCE=1 supervise
expect 'Pairable:true
Discoverable:false
probe-launch:1'
[ -f "$BT_FIXTURE/size-failed" ] && [ ! -e "$PULSAR_BT_OWNER" ] ||
  fail 'snapshot was not recovered after the metadata retry'

# Новый supervisor со старым ctl не даёт демону захватывать проигрыватель.
mv "$PULSAR_DIR/ctl.sh" "$BT_FIXTURE/ctl-new"
printf '#!/bin/sh\nexit 1\n' > "$PULSAR_DIR/ctl.sh"
chmod +x "$PULSAR_DIR/ctl.sh"
cat > "$BT_FIXTURE/legacy" <<'EOF'
#!/bin/sh
printf 'legacy-ctl:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
rm -f "$PULSAR_DIR/enabled"
EOF
chmod +x "$BT_FIXTURE/legacy"
install_fixture "$BT_FIXTURE/legacy"
trace
touch "$PULSAR_DIR/enabled"
supervise
expect 'legacy-ctl:0'
mv "$BT_FIXTURE/ctl-new" "$PULSAR_DIR/ctl.sh"

# Тестовый запуск использует отдельный ctl и снимок. Настоящих SSH и демона здесь нет.
t=$BT_FIXTURE/test
cp /bin/sh "$t/pulsar"
cat > "$PULSAR_DIR/state.conf" <<'EOF'
zigbee_role=pulsar-coordinator
set -eu
printf 'test:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
if [ "$PULSAR_BT_MANAGED" = 1 ]; then
  [ -d "$PULSAR_BT_PROC/101" ]
  umask 077
  printf 'v2 1 0 1\n' > "$PULSAR_BT_OWNER.part"
  mv "$PULSAR_BT_OWNER.part" "$PULSAR_BT_OWNER"
  "$PULSAR_BT_INIT" stop
  [ ! -e "$PULSAR_BT_PROC/101" ]
fi
: > "$BT_FIXTURE/test-ready"
while :; do "$REAL_SLEEP" 0.1; done
EOF
touch "$PULSAR_DIR/zigbee-coordinator.ybl"
trace
touch "$PULSAR_DIR/enabled"
reject sh "$station" lite2 test-start --bt
sh "$station" lite2 test-start
await_test_ready
sh "$station" lite2 test-stop
expect 'test:0'
[ ! -e "$t/bt-owner" ]
grep -qx 'zigbee_role=pulsar-coordinator' "$t/state.conf"
[ -f "$t/zigbee-coordinator.ybl" ]
rm "$t/zigbee-coordinator.ybl"
cp "$PULSAR_DIR/ctl.sh" "$t/ctl.sh"
chmod +x "$t/ctl.sh"
rm "$t/state.conf"
# Старый тестовый ctl не сможет безопасно восстановить новый снимок.
mv "$t/ctl.sh" "$BT_FIXTURE/test-ctl-with-owner-lock"
cat > "$t/ctl.sh" <<'EOF'
#!/bin/sh
[ "$*" = 'bt-restore --owner-lock' ] || exit 1
printf '%s\n' pulsar-bt-owner-lock/1
EOF
chmod +x "$t/ctl.sh"
msg=$(sh "$station" lite2 test-start --bt 2>&1) && fail 'accepted obsolete test ownership protocol'
case "$msg" in *'needs a separately pushed satellite/deploy/station/ctl.sh'*) ;; *) fail "$msg" ;; esac
[ ! -L "$t/bt-reserved" ] && [ ! -e "$t/state.conf" ] || fail 'obsolete test ctl acquired a reservation'
mv "$BT_FIXTURE/test-ctl-with-owner-lock" "$t/ctl.sh"
rm "$PULSAR_DIR/enabled"
trace
reject sh "$station" lite2 test-start --bt
[ ! -e "$t/state.conf" ] && [ ! -e "$t/bt-owner" ] && [ ! -e "$t/pid" ] ||
  fail 'Bluetooth test changed state while production was disabled'
touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/quasar-running"
reject sh "$station" lite2 test-start --bt
[ ! -e "$t/state.conf" ] && [ ! -e "$t/bt-owner" ] && [ ! -e "$t/pid" ] ||
  fail 'Bluetooth test changed state while Yandex was running'
rm "$BT_FIXTURE/quasar-running"
chmod 755 "$t"
touch "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
msg=$(sh "$station" lite2 stop 2>&1) && fail 'stop accepted a legacy test directory'
case "$msg" in *'legacy test directory:'*) ;; *) fail "$msg" ;; esac
msg=$(FOREIGN_TEST_DIR=1 sh "$station" lite2 stop 2>&1) && fail 'stop accepted a foreign test directory'
case "$msg" in *'legacy test directory:'*) fail "$msg" ;; esac
msg=$(FAIL_META_PATH="$t" sh "$station" lite2 stop 2>&1) && fail 'stop accepted unreadable test metadata'
case "$msg" in *'could not read test directory metadata'*) ;; *) fail "$msg" ;; esac
touch "$t/bt-reserved"
FAIL_META_PATH="$t" reject ctl restart
rm "$t/bt-reserved"
cat > "$t/pulsar-meta" <<'EOF'
#!/bin/sh
touch "$BT_FIXTURE/untrusted-meta-ran"
printf '1:2\n'
EOF
chmod +x "$t/pulsar-meta"
mv "$PULSAR_DIR/pulsar-meta" "$BT_FIXTURE/meta.saved"
# У старой установки без helper разрешён только системный stat.
msg=$(PULSAR_LANG=En-gB sh "$station" lite2 stop 2>&1) && fail 'stop proceeded without a metadata provider'
case "$msg" in *'pulsar-meta unavailable:'*) ;; *) fail "$msg" ;; esac
[ -f "$BT_FIXTURE/pulsar-running" ] && [ -f "$BT_FIXTURE/supervisor-running" ] ||
  fail 'stop changed service state without a metadata provider'
cat > "$BT_FIXTURE/system-stat-usr" <<'EOF'
#!/bin/sh
[ "$#" = 3 ] && [ "$1" = -c ] || exit 2
case "$2" in '%u') field=uid ;; '%u:%a') field=mode ;; *) exit 2 ;; esac
exec "$BT_FIXTURE/pulsar-meta" "$field" "$3"
EOF
chmod +x "$BT_FIXTURE/system-stat-usr"
msg=$(sh "$station" lite2 stop 2>&1) && fail 'legacy stat accepted 0755'
case "$msg" in *'legacy test directory:'*) ;; *) fail "$msg" ;; esac
chmod 700 "$t"
printf 'legacy log read\n' > "$t/log"
[ "$(sh "$station" lite2 test-log 1)" = 'legacy log read' ] || fail 'old install could not use system stat'
rm "$t/log"
mv "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/legacy-pulsar-running"
mv "$BT_FIXTURE/supervisor-running" "$BT_FIXTURE/legacy-supervisor-running"
msg=$(sh "$station" lite2 test-start --bt 2>&1) && fail 'fresh ctl started BT without installed helper'
case "$msg" in *'Bluetooth on a legacy install:'*) ;; *) fail "$msg" ;; esac
ln -s '0:0' "$t/bt-reserved"
sh "$station" lite2 test-stop
[ ! -L "$t/bt-reserved" ] || fail 'test-stop did not clear the abandoned reservation'
(umask 077; printf '1 0 0\n' > "$t/bt-owner")
printf '0\n' > "$t/pid"
msg=$(sh "$station" lite2 test-stop 2>&1) && fail 'test-stop accepted a controller that cannot restore'
case "$msg" in *'Bluetooth on a legacy install:'*) ;; *) fail "$msg" ;; esac
[ -f "$t/pid" ] && [ -f "$t/bt-owner" ] || fail 'incompatible recovery changed test state'
cp -p "$t/ctl.sh" "$t/ctl.fresh"
mkdir "$BT_FIXTURE/legacy-recovery"
cat > "$BT_FIXTURE/legacy-recovery/ctl.sh" <<'EOF'
#!/bin/sh
case "$*" in
  'bt-restore --owner-lock')
    [ ! -e "$BT_FIXTURE/test/bt-owner.pending" ] || exit 1
    echo pulsar-bt-owner-lock/1 ;;
  'bt-restore --owner-lock-path')
    [ -e "$BT_FIXTURE/test/bt-owner.pending" ] || exit 1
    printf '%s\n' "$BT_FIXTURE/test/.pulsar-bt-lock" ;;
  'bt-restore --test') rm -f "$BT_FIXTURE/test/bt-owner" "$BT_FIXTURE/test/bt-owner.pending" ;;
  *) exit 2 ;;
esac
EOF
msg=$(sh "$station" lite2 push "$BT_FIXTURE/legacy-recovery/ctl.sh" 2>&1) &&
  fail 'push replaced a controller whose recovery capability could not be verified'
case "$msg" in *'test Bluetooth recovery pending:'*'pulsar-install --no-enable'*) ;; *) fail "$msg" ;; esac
cmp "$t/ctl.sh" "$t/ctl.fresh"
cp -p "$BT_FIXTURE/meta.saved" "$PULSAR_DIR/pulsar-meta"
sh "$station" lite2 push "$BT_FIXTURE/legacy-recovery/ctl.sh"
rm "$PULSAR_DIR/pulsar-meta"
msg=$(sh "$station" lite2 push "$PULSAR_DIR/ctl.sh" 2>&1) && fail 'push replaced legacy recovery controller'
case "$msg" in *'test Bluetooth recovery pending:'*) ;; *) fail "$msg" ;; esac
sh "$station" lite2 test-stop
[ ! -e "$t/bt-owner" ] || fail 'legacy recovery controller was not used'
sh "$station" lite2 test-start
await_test_ready
(umask 077; : > "$t/bt-owner.pending")
msg=$(sh "$station" lite2 push "$PULSAR_DIR/ctl.sh" 2>&1) && fail 'push replaced pending-only legacy controller'
case "$msg" in *'test Bluetooth recovery pending:'*) ;; *) fail "$msg" ;; esac
sh "$station" lite2 test-stop
[ ! -e "$t/bt-owner.pending" ] || fail 'legacy controller could not recover without the acquisition probe'
[ ! -e "$t/pid" ] || fail 'test-stop did not stop the live legacy fixture'
rm "$t/state.conf" "$t/zigbee-coordinator.ybl"
trace
mv -f "$t/ctl.fresh" "$t/ctl.sh"
mv "$BT_FIXTURE/legacy-pulsar-running" "$BT_FIXTURE/pulsar-running"
mv "$BT_FIXTURE/legacy-supervisor-running" "$BT_FIXTURE/supervisor-running"
# Битая ссылка не разрешает даже fallback, не говоря об утилите из /tmp.
ln -s "$PULSAR_DIR/missing-helper" "$PULSAR_DIR/pulsar-meta"
msg=$(sh "$station" lite2 stop 2>&1) && fail 'stop fell back from a dangling helper'
case "$msg" in *'pulsar-meta unavailable:'*) ;; *) fail "$msg" ;; esac
msg=$(sh "$station" lite2 test-start --bt 2>&1) && fail 'test-start fell back from a dangling helper'
case "$msg" in *'pulsar-meta unavailable:'*) ;; *) fail "$msg" ;; esac
rm "$PULSAR_DIR/pulsar-meta"
: > "$PULSAR_DIR/pulsar-meta"
chmod 755 "$PULSAR_DIR/pulsar-meta"
msg=$(sh "$station" lite2 stop 2>&1) && fail 'stop accepted an empty helper'
case "$msg" in *'pulsar-meta unavailable:'*) ;; *) fail "$msg" ;; esac
[ ! -e "$BT_FIXTURE/untrusted-meta-ran" ] || fail 'test directory helper was executed'
mv -f "$BT_FIXTURE/meta.saved" "$PULSAR_DIR/pulsar-meta"
rm "$t/pulsar-meta"
chmod 755 "$t"
mv "$t" "$t.real"
ln -s "$t.real" "$t"
msg=$(sh "$station" lite2 stop 2>&1) && fail 'stop accepted a symlink test directory'
case "$msg" in *'legacy test directory:'*) fail "$msg" ;; esac
rm "$t"
mv "$t.real" "$t"
[ -f "$BT_FIXTURE/pulsar-running" ] && [ -f "$BT_FIXTURE/supervisor-running" ] ||
  fail 'unsafe test directory stranded production'
rm "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
reject sh "$station" lite2 push "$PULSAR_DIR/ctl.sh"
reject sh "$station" lite2 test-start --bt
reject sh "$station" lite2 test-stop
reject sh "$station" lite2 cleanup
[ -x "$t/ctl.sh" ] && [ ! -e "$t/state.conf" ] || fail 'unsafe test directory was modified'
chmod 700 "$t"
expect ''
# Проверяем именно окно до создания снимка: запуск первым видит резерв,
# а тест уступает, если supervisor появился до его повторной проверки.
started=$(awk '{ sub(/^.*\) /, ""); print $20 }' "/proc/$$/stat")
ln -s "$$:$started" "$t/bt-reserved"
reject ctl restart
reject ctl bt-restore
reject ctl bt-restore --test
reject supervise
reject sh "$station" lite2 start
reject sh "$station" lite2 cleanup
expect ''
reject sh "$station" lite2 test-stop
[ -L "$t/bt-reserved" ] || fail 'test-stop released a reservation during launch'
rm "$t/bt-reserved"
ln -s dead "$t/bt-reserved"
sh "$station" lite2 test-stop
[ ! -L "$t/bt-reserved" ] || fail 'test-stop left a reservation without a snapshot'
reject env START_PROD_AFTER_TEST_RESERVES=1 sh "$station" lite2 test-start --bt
[ -f "$BT_FIXTURE/supervisor-running" ] && [ ! -L "$t/bt-reserved" ] &&
  [ ! -e "$t/bt-owner" ] && [ ! -e "$t/state.conf" ] ||
  fail 'test did not yield to a supervisor already starting'
rm "$BT_FIXTURE/supervisor-running"
expect ''
# Прямой производственный возврат не может пересечь публикацию резерва.
rm -f "$BT_FIXTURE/restore-held" "$BT_FIXTURE/restore-release"
marker '0 1 0'
HOLD_RESTORE=1 ctl bt-restore &
restoring=$!
await_file "$BT_FIXTURE/restore-held"
msg=$(sh "$station" lite2 test-start --bt 2>&1) && fail 'test-start allowed during production restore'
case "$msg" in *'installed Bluetooth ownership lock unavailable'*) ;; *) fail "$msg" ;; esac
[ ! -L "$t/bt-reserved" ] && [ ! -e "$t/test-launch" ] && [ ! -e "$t/state.conf" ] ||
  fail 'test-start published state during production restore'
touch "$BT_FIXTURE/restore-release"
wait "$restoring"
expect 'Pairable:false
Discoverable:true'
trace
# Один test-stop держит резерв до завершения очистки.
# Смерть управляющего shell не оставляет lock навсегда и не отпускает его,
# пока дочерняя команда ещё выполняется.
ln -s dead "$t/bt-reserved"
HOLD_TEST_STOP=1 sh "$station" lite2 test-stop > "$BT_FIXTURE/stopping.log" 2>&1 &
stopping=$!
await_file "$BT_FIXTURE/stop-held"
read -r stop_shell < "$BT_FIXTURE/stop-shell"
expect_test_lock() {
  msg=$(sh "$station" lite2 "$@" 2>&1) && fail "allowed concurrent $*"
  case "$msg" in *'test lifecycle lock unavailable'*) ;; *) fail "$msg" ;; esac
}
expect_test_lock test-stop
expect_test_lock test-start --bt
expect_test_lock cleanup
expect_test_lock start
expect_test_lock stop
expect_test_lock swap "$t/pulsar"
expect_test_lock restore
expect_test_lock push "$PULSAR_DIR/ctl.sh"
[ "$(readlink "$t/bt-reserved")" = dead ] || fail 'a competing command changed the reservation'
kill -KILL "$stop_shell"
expect_test_lock test-stop
touch "$BT_FIXTURE/stop-release"
if wait "$stopping"; then fail 'interrupted test-stop returned success'; fi
await_test_lock_release
sh "$station" lite2 test-stop
[ ! -L "$t/bt-reserved" ] || fail 'repair did not clear the abandoned reservation'
# Управляющий shell погиб до регистрации ребёнка. Пока helper держит fd,
# test-stop не снимает резерв; без подтверждения ребёнок не запускает демона.
HOLD_TEST_REGISTER=1 sh "$station" lite2 test-start --bt > "$BT_FIXTURE/launching.log" 2>&1 &
starting=$!
await_file "$BT_FIXTURE/register-held"
read -r launch_shell < "$BT_FIXTURE/launch-shell"
kill -KILL "$launch_shell"
if wait "$starting"; then fail 'interrupted test-start returned success'; fi
expect_test_lock test-stop
expect_test_lock start
[ -L "$t/bt-reserved" ] && [ ! -L "$t/test-launch" ] && [ ! -e "$t/pid" ] ||
  fail 'unregistered launch lost its reservation or received approval'
touch "$BT_FIXTURE/register-release"
await_test_lock_release
sh "$station" lite2 test-stop
[ ! -L "$t/bt-reserved" ] && [ ! -L "$t/test-launch" ] && [ ! -e "$t/bt-owner" ] ||
  fail 'unapproved launch took ownership or left its registration'
expect ''

# После подтверждения, но до exec, fd уже закрыт. От преждевременного
# возврата защищает идентичность ребёнка из /proc/<pid>/stat, даже после SIGKILL shell.
HOLD_TEST_EXEC=1 sh "$station" lite2 test-start --bt > "$BT_FIXTURE/launching.log" 2>&1 &
starting=$!
await_file "$BT_FIXTURE/launcher-held"
await_file "$BT_FIXTURE/exec-held"
read -r launch_shell < "$BT_FIXTURE/launch-shell"
kill -KILL "$launch_shell"
if wait "$starting"; then fail 'interrupted confirmed test-start returned success'; fi
msg=$(sh "$station" lite2 test-stop 2>&1) && fail 'test-stop accepted pending exec'
case "$msg" in *'child has not executed the daemon yet'*) ;; *) fail "$msg" ;; esac
reject sh "$station" lite2 start
[ -L "$t/bt-reserved" ] && [ -L "$t/test-launch" ] && [ ! -e "$t/bt-owner" ] ||
  fail 'test-stop changed the reservation while the child could still exec'
touch "$BT_FIXTURE/exec-release"
await_test_ready
read -r p < "$t/pid"
CHECK_DMIX_AFTER_PID="$p" sh "$station" lite2 test-stop
[ ! -L "$t/bt-reserved" ] && [ ! -L "$t/test-launch" ] && [ ! -e "$t/bt-owner" ] ||
  fail 'test-stop did not finish confirmed launch recovery'
expect 'test:1
init:stop
dmix:clear
Pairable:true
Discoverable:false
init:start'
trace
# Относительное переименование под тем же lock сохраняет имя и байты файла.
probe="probe's \$data.bin"
printf 'abc\000xyz\n' > "$BT_FIXTURE/$probe"
CHECK_PUSH_LOCK=1 sh "$station" lite2 push "$BT_FIXTURE/$probe"
cmp "$BT_FIXTURE/$probe" "$t/$probe"
[ -x "$t/$probe" ]
# Производственный reload удерживает блокировку, но не передаёт её supervisor.
CHECK_START_LOCK=1 sh "$station" lite2 start
expect 'supervisor:start'
rm "$BT_FIXTURE/supervisor-running"
trace
# Снимок старого теста защищён и восстанавливается даже без резерва.
(umask 077; printf '0 0 0\n' > "$t/bt-owner")
reject ctl bt-restore
sh "$station" lite2 test-stop
expect 'Pairable:false
Discoverable:false'
[ ! -e "$t/bt-owner" ] || fail 'test-stop did not restore a legacy test marker'
# Старый ctl может удалить только снимок и сообщить об успехе, оставив .pending.
mv "$t/ctl.sh" "$BT_FIXTURE/test-ctl-current"
cat > "$t/ctl.sh" <<'EOF'
#!/bin/sh
[ "$*" = 'bt-restore --test' ] && rm -f "$BT_FIXTURE/test/bt-owner"
EOF
chmod +x "$t/ctl.sh"
ln -s dead "$t/bt-reserved"
(umask 077; printf '0 0 0\n' > "$t/bt-owner"; : > "$t/bt-owner.pending")
msg=$(sh "$station" lite2 test-stop 2>&1) && fail 'accepted incomplete restore from an old test ctl'
case "$msg" in *'push the current satellite/deploy/station/ctl.sh and retry test-stop'*) ;; *) fail "$msg" ;; esac
[ ! -e "$t/bt-owner" ] && [ -f "$t/bt-owner.pending" ] &&
  [ "$(readlink "$t/bt-reserved")" = dead ] || fail 'test-stop released an unfinished restore'
reject sh "$station" lite2 start
mv "$BT_FIXTURE/test-ctl-current" "$t/ctl.sh"
sh "$station" lite2 test-stop
[ ! -e "$t/bt-owner.pending" ] && [ ! -L "$t/bt-reserved" ] ||
  fail 'current test ctl did not finish the restore'
marker '0 1 0'
trace
sh "$station" lite2 test-start --bt
await_test_ready
[ -L "$t/bt-reserved" ] && [ -f "$t/bt-owner" ] && [ ! -e "$PULSAR_BT_PROC/101" ] ||
  fail 'test did not reserve and take Bluetooth ownership'
[ "$(grep '^zigbee_role=' "$t/state.conf")" = 'zigbee_role=off' ]
[ ! -e "$t/zigbee-coordinator.ybl" ]
read -r p < "$t/pid"
test_pid_for_cleanup=$p
: > "$t/pid"
reject sh "$station" lite2 test-stop
[ -f "$t/bt-owner" ] && [ -f "$t/pid" ] || fail 'test-stop ignored a live process with no recorded PID'
kill -KILL "$p"
i=0
while [ "$("$REAL_READLINK" "/proc/$p/exe" 2>/dev/null)" = "$t/pulsar" ]; do
  [ "$i" -lt 100 ] || fail 'test process did not exit after SIGKILL'
  "$REAL_SLEEP" 0.01
  i=$((i + 1))
done
reject env FAIL_START=1 sh "$station" lite2 test-stop
[ -L "$t/bt-reserved" ] && [ -f "$t/bt-owner" ] ||
  fail 'failed test restore released Bluetooth ownership'
reject env FOREIGN_OWNER=1 FOREIGN_MARKER="$t/bt-owner" sh "$station" lite2 test-stop
[ -f "$t/bt-owner" ] || fail 'test-stop consumed a foreign test snapshot'
reject sh "$station" lite2 start
reject sh "$station" lite2 cleanup
CHECK_RESTORE_LOCK=1 sh "$station" lite2 test-stop
[ ! -e "$t/pid" ] || fail 'test-stop left the empty PID file behind'
expect 'test:1
init:stop
Pairable:true
Discoverable:false
init:start
Pairable:true
Discoverable:false
init:start'
[ ! -L "$t/bt-reserved" ] && [ ! -e "$t/bt-owner" ] && [ "$(cat "$PULSAR_BT_OWNER")" = '0 1 0' ] ||
  fail 'test restore did not isolate the ownership markers'

# Подмена и восстановление установленного бинаря ждут возврата его BT-владения.
cat > "$BT_FIXTURE/swap" <<'EOF'
#!/bin/sh
[ "$*" = --version ]
EOF
cp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
cp "$BT_FIXTURE/stable" "$BT_FIXTURE/before-prev"
cp "$BT_FIXTURE/before-prev" "$PULSAR_DIR/pulsar.prev"
ln -f "$PULSAR_DIR/pulsar" "$PULSAR_DIR/pulsar.bt-blocked"
trace
sh "$station" lite2 stop
expect 'Discoverable:false
Pairable:false'
rm "$PULSAR_BT_OWNER"
touch "$PULSAR_DIR/enabled" "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
trace
reject env FAIL_STATION_COPY=1 sh "$station" lite2 swap "$BT_FIXTURE/swap"
expect ''
[ -f "$BT_FIXTURE/pulsar-running" ] && [ -f "$BT_FIXTURE/supervisor-running" ] ||
  fail 'swap stopped the service before staging its replacement'
marker 'v2 0 1 0'
reject env FAIL_FLAG=Discoverable FAIL_VALUE=false sh "$station" lite2 swap "$BT_FIXTURE/swap"
expect 'Discoverable:false
Pairable:false
supervisor:start'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
cmp "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/before-prev"
[ "$(cat "$PULSAR_BT_OWNER")" = 'v2 0 1 0' ] && [ -f "$BT_FIXTURE/supervisor-running" ] ||
  fail 'failed hide did not restart the supervisor with the original state'
rm "$PULSAR_BT_OWNER"
touch "$BT_FIXTURE/pulsar-running"
trace
reject env LATE_ACQUIRE='v2 0 1 1' FAIL_FLAG=Discoverable FAIL_VALUE=true sh "$station" lite2 swap "$BT_FIXTURE/swap"
expect 'init:stop
Discoverable:false
Pairable:false
Pairable:false
Discoverable:true
supervisor:start'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
[ -f "$PULSAR_BT_OWNER" ] && [ ! -e "$BT_FIXTURE/pulsar-running" ] && [ -e "$BT_FIXTURE/supervisor-running" ] ||
  fail 'failed swap did not restart the supervisor with the original state'
trace
reject env FAIL_STATION_REPLACE=1 sh "$station" lite2 swap "$BT_FIXTURE/swap"
expect 'Discoverable:false
Pairable:false
Pairable:false
Discoverable:true
init:start
supervisor:start'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
cmp "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/before-prev"
[ "$PULSAR_DIR/pulsar" -ef "$PULSAR_DIR/pulsar.bt-blocked" ]
trace
(umask 077; printf '1 0 1\n' > "$BT_FIXTURE/legacy-owner")
msg=$(PULSAR_BT_OWNER= FAIL_RESUME_UID=1 FOREIGN_OWNER=1 FOREIGN_MARKER="$BT_FIXTURE/legacy-owner" \
  sh "$station" lite2 swap "$BT_FIXTURE/swap" 2>&1) && fail 'swap accepted unreadable legacy marker'
case "$msg" in *'could not read installed Bluetooth marker:'*) ;; *) fail "$msg" ;; esac
expect 'supervisor:stop
supervisor:start'
[ -f "$BT_FIXTURE/supervisor-running" ] || fail 'late metadata failure left service stopped'
[ -f "$BT_FIXTURE/resume-uid-failed" ] || fail 'restart admission failure was not exercised'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
cmp "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/before-prev"
[ "$(cat "$BT_FIXTURE/legacy-owner")" = '1 0 1' ] || fail 'late metadata failure changed marker'
rm "$BT_FIXTURE/legacy-owner"
trace
PULSAR_LANG=ru CHECK_START_LOCK=1 sh "$station" lite2 swap "$BT_FIXTURE/swap"
expect 'supervisor:start'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/swap"
touch "$BT_FIXTURE/pulsar-running"
trace
reject env FAIL_STATION_COPY=1 sh "$station" lite2 restore
expect ''
[ -f "$BT_FIXTURE/pulsar-running" ] && [ -f "$BT_FIXTURE/supervisor-running" ] ||
  fail 'restore stopped the service before staging its replacement'
reject env LATE_ACQUIRE='v2 1 0 1' FAIL_FLAG=Pairable FAIL_VALUE=true sh "$station" lite2 restore
expect 'init:stop
Discoverable:false
Pairable:false
Pairable:true
supervisor:start'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/swap"
[ -f "$PULSAR_BT_OWNER" ] && [ -f "$PULSAR_DIR/pulsar.orig" ] && [ -e "$BT_FIXTURE/supervisor-running" ] ||
  fail 'failed restore did not restart the supervisor with the original state'
trace
reject env FAIL_STATION_REPLACE=1 sh "$station" lite2 restore
expect 'Discoverable:false
Pairable:false
Pairable:true
Discoverable:false
init:start
supervisor:start'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/swap"
cmp "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/before-swap"
! [ "$PULSAR_DIR/pulsar" -ef "$PULSAR_DIR/pulsar.bt-blocked" ] ||
  fail 'failed restore changed the current Bluetooth guard'
trace
PULSAR_LANG=ru CHECK_START_LOCK=1 sh "$station" lite2 restore
expect 'supervisor:start'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
cmp "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/before-prev"
[ "$PULSAR_DIR/pulsar" -ef "$PULSAR_DIR/pulsar.bt-blocked" ] ||
  fail 'station restore lost the original Bluetooth guard'
[ ! -e "$PULSAR_BT_OWNER" ] && [ ! -e "$PULSAR_DIR/pulsar.orig" ] ||
  fail 'successful restore left ownership or backup pending'

# С ctl без поддержки Bluetooth подмена по-прежнему использует старый restart.
cat > "$PULSAR_DIR/ctl.sh" <<'EOF'
#!/bin/sh
[ "$*" = restart ] || exit 1
printf 'legacy:restart\n' >> "$BT_FIXTURE/events"
EOF
trace
sh "$station" lite2 swap "$BT_FIXTURE/swap"
sh "$station" lite2 restore
expect 'legacy:restart
legacy:restart'
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
trace
(umask 077; printf '1 0 1\n' > "$BT_FIXTURE/legacy-owner")
msg=$(FAIL_LATE_UID=1 sh "$station" lite2 swap "$BT_FIXTURE/swap" 2>&1) &&
  fail 'legacy swap accepted unreadable ownership'
case "$msg" in *'could not read installed Bluetooth marker:'*) ;; *) fail "$msg" ;; esac
expect ''
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
rm "$BT_FIXTURE/legacy-owner"

# Старый stop удерживает lock при killall и до конца очистки ALSA.
rm -f "$BT_FIXTURE/stop-held" "$BT_FIXTURE/stop-release"
touch "$BT_FIXTURE/pulsar-running" "$BT_FIXTURE/supervisor-running"
HOLD_TEST_STOP=1 CHECK_LEGACY_STOP_LOCK=1 sh "$station" lite2 stop > "$BT_FIXTURE/stopping.log" 2>&1 &
stopping=$!
await_file "$BT_FIXTURE/stop-held"
[ "$(cat "$BT_FIXTURE/legacy-stop-lock")" = 'supervise.sh
pulsar' ] || fail 'legacy killall ran without the lifecycle lock'
expect_test_lock test-stop
expect_test_lock test-start --bt
touch "$BT_FIXTURE/stop-release"
wait "$stopping"

# Старый ctl говорит об успехе, но оставляет снимок или .pending. Нельзя
# менять ни рабочий бинарь, ни откат, даже если путь снимка переопределён.
cat > "$PULSAR_DIR/ctl.sh" <<'EOF'
#!/bin/sh
case "$*" in
  'bt-restore --check'|'reload --stop'|bt-restore|restart) exit 0 ;;
  *) exit 1 ;;
esac
EOF
trace
sh "$station" lite2 swap "$BT_FIXTURE/swap"
cp "$BT_FIXTURE/swap" "$BT_FIXTURE/swap-next"
printf '# Другой бинарь для повторной подмены\n' >> "$BT_FIXTURE/swap-next"
boot=$(cat /proc/sys/kernel/random/boot_id)
for owner in "$PULSAR_DIR/.pulsar-bt-owner.$boot" "$PULSAR_BT_OWNER" "$BT_FIXTURE/legacy-owner"; do
  for marker_path in "$owner" "$owner.pending"; do
    (umask 077; printf '1 0 1\n' > "$marker_path")
    msg=$(sh "$station" lite2 swap "$BT_FIXTURE/swap-next" 2>&1) && fail "swap accepted $marker_path"
    case "$msg" in *"snapshot still present: $marker_path"*) ;; *) fail "$msg" ;; esac
    msg=$(sh "$station" lite2 restore 2>&1) && fail "restore accepted $marker_path"
    case "$msg" in *"snapshot still present: $marker_path"*) ;; *) fail "$msg" ;; esac
    [ "$(cat "$marker_path")" = '1 0 1' ] || fail "marker changed: $marker_path"
    cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/swap"
    cmp "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/before-swap"
    cmp "$PULSAR_DIR/pulsar.orig" "$BT_FIXTURE/before-swap"
    cmp "$PULSAR_DIR/pulsar.prev.orig" "$BT_FIXTURE/before-prev"
    rm "$marker_path"
  done
done
sh "$station" lite2 restore
cmp "$PULSAR_DIR/pulsar" "$BT_FIXTURE/before-swap"
cmp "$PULSAR_DIR/pulsar.prev" "$BT_FIXTURE/before-prev"
expect ''

# Новый путь не зависит от коллизии в /tmp и не применяет снимок от прошлой загрузки.
(
  export PULSAR_DIR=$BT_FIXTURE/production PULSAR_BT_OWNER=
  mkdir "$PULSAR_DIR"
  legacy=$BT_FIXTURE/legacy-owner
  for script in ctl.sh supervise.sh; do
    sed "s|/tmp/pulsar-bt-owner|$legacy|g; s|/tmp/pulsar-test|$BT_FIXTURE/test|g" "$station_scripts/$script" > "$PULSAR_DIR/$script"
    chmod +x "$PULSAR_DIR/$script"
  done
  cp "$BT_FIXTURE/data/pulsar-meta" "$PULSAR_DIR/pulsar-meta"
  owner=$(ctl bt-restore --owner-path)
  case "$owner" in "$PULSAR_DIR"/.pulsar-bt-owner.*) ;; *) fail "unexpected owner path: $owner" ;; esac
  stale=$PULSAR_DIR/.pulsar-bt-owner.previous-boot
  (umask 077; printf '1 0 0\n' > "$legacy"; printf '1 1 0\n' > "$stale")
  cat > "$PULSAR_DIR/pulsar" <<'EOF'
#!/bin/sh
if [ "${1-}" = --version ]; then echo pulsar-bt-managed/1; exit 0; fi
printf 'managed:%s\n' "$PULSAR_BT_MANAGED" >> "$BT_FIXTURE/events"
printf '%s\n' "$PULSAR_BT_OWNER" > "$PULSAR_DIR/owner-path"
rm -f "$PULSAR_DIR/enabled"
EOF
  chmod +x "$PULSAR_DIR/pulsar"
  trace
  touch "$PULSAR_DIR/enabled"
  FAIL_UID_ONCE="$legacy" supervise
  [ -f "$BT_FIXTURE/uid-failed" ] || fail 'legacy owner failure was not exercised'
  expect 'Pairable:true
Discoverable:false
managed:1'
  [ "$(cat "$PULSAR_DIR/owner-path")" = "$owner" ] && [ ! -e "$legacy" ] && [ ! -e "$stale" ] ||
    fail 'supervisor did not switch to the current boot owner path'
  (umask 077; printf '1 1 0\n' > "$legacy")
  trace
  touch "$PULSAR_DIR/enabled"
  FOREIGN_OWNER=1 FOREIGN_MARKER="$legacy" sh "$PULSAR_DIR/supervise.sh"
  expect 'managed:1'
  [ "$(cat "$legacy")" = '1 1 0' ] || fail 'foreign legacy marker was modified'
  (umask 077; printf '0 1 0\n' > "$owner"; printf '1 0 1\n' > "$stale")
  trace
  FOREIGN_OWNER=1 FOREIGN_MARKER="$legacy" ctl bt-restore
  expect 'Pairable:false
Discoverable:true'
  [ ! -e "$owner" ] && [ -f "$stale" ] ||
    fail 'restore used a snapshot outside this boot'
  rm "$legacy" "$stale"

  # Установленная служба не работает поверх тестового снимка и не вызывает
  # тестовый ctl. Снимок из общего, чужого или подменённого каталога не доверенный.
  (umask 077; printf '1 0 0\n' > "$t/bt-owner"; printf '0 1 0\n' > "$owner")
  printf '#!/bin/sh\necho test-ctl:called >> "$BT_FIXTURE/events"\n' > "$t/ctl.sh"
  touch "$PULSAR_DIR/enabled"
  trace
  for action in enable restart reload rollback disable bt-restore; do reject ctl "$action"; done
  reject ctl bt-restore --hide
  reject "$PULSAR_DIR/supervise.sh"
  mv "$PULSAR_DIR/pulsar" "$PULSAR_DIR/pulsar.saved"
  reject "$PULSAR_DIR/supervise.sh"
  mv "$PULSAR_DIR/pulsar.saved" "$PULSAR_DIR/pulsar"
  expect ''
  [ -f "$PULSAR_DIR/enabled" ] && [ -f "$owner" ] && [ -f "$t/bt-owner" ] ||
    fail 'production mutated state over a pending test snapshot'
  chmod 755 "$t"
  reject env PULSAR_BT_OWNER="$t/bt-owner" "$PULSAR_DIR/ctl.sh" bt-restore
  ctl disable
  expect 'Pairable:false
Discoverable:true
quasar:start'
  chmod 700 "$t"
  trace
  touch "$PULSAR_DIR/enabled"
  FOREIGN_TEST_DIR=1 supervise
  expect 'managed:1'
  mv "$t" "$t.real"
  ln -s "$t.real" "$t"
  trace
  ctl disable
  expect 'quasar:start'
  rm "$t"
  mv "$t.real" "$t"
  [ -f "$t/bt-owner" ] || fail 'production attempted to consume the test snapshot'
  rm "$t/bt-owner"

  # Подменяем рабочий путь после последней сверки inode. Даже первый запуск
  # должен исполнить закреплённый ELF с именем pulsar и рабочим путём обновления.
  cat > "$BT_FIXTURE/pinned.c" <<'EOF'
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc == 3 && !strcmp(argv[1], "--version") && !strcmp(argv[2], "--supervisor-protocol")) {
        if (getenv("FIXTURE_EXTRA_NEWLINE")) return puts("pulsar-bt-managed/1\n") < 0;
        return puts("pulsar-bt-managed/1") < 0;
    }
    if (argc != 2) return 2;
    char pid[32];
    snprintf(pid, sizeof pid, "%ld", (long)getpid());
    if (setenv("FIXTURE_PINNED_PID", pid, 1) != 0) return 2;
    pid_t child = fork();
    if (child == 0) {
        execl("/bin/sh", "sh", argv[1], (char *)NULL);
        _exit(2);
    }
    int status;
    return child > 0 && waitpid(child, &status, 0) == child && WIFEXITED(status)
        ? WEXITSTATUS(status) : 2;
}
EOF
  fixture_cc "$BT_FIXTURE/pinned.c" -o "$BT_FIXTURE/pinned"
  install_fixture "$BT_FIXTURE/pinned"
  ln "$PULSAR_DIR/pulsar" "$BT_FIXTURE/pre-rename"
  cat > "$PULSAR_DIR/state.conf" <<'EOF'
set -eu
exe=$("$REAL_READLINK" "/proc/$FIXTURE_PINNED_PID/exe")
case "$exe" in "$PULSAR_DIR"/.pulsar-bt-executable.*/pulsar) ;; *) exit 2 ;; esac
[ "$PULSAR_BT_MANAGED" = 1 ] && [ "$exe" -ef "$BT_FIXTURE/pre-rename" ] || exit 2
[ "$PULSAR_INSTALLED_BINARY" = "$PULSAR_DIR/pulsar" ] || exit 2
case " $("$REAL_PIDOF" pulsar) " in *" $FIXTURE_PINNED_PID "*) ;; *) exit 2 ;; esac
if [ ! -e "$PULSAR_BT_OWNER" ]; then
  # Без подмены оставляем снимок для следующего запуска.
  (umask 077; printf 'v2 1 0 1\n' > "$PULSAR_BT_OWNER")
  "$PULSAR_BT_INIT" stop
  echo pinned:first >> "$BT_FIXTURE/events"
  if [ "$exe" -ef "$PULSAR_INSTALLED_BINARY" ]; then rm "$PULSAR_DIR/enabled"; fi
else
  ! [ "$exe" -ef "$PULSAR_INSTALLED_BINARY" ] || exit 2
  [ ! -d "$PULSAR_BT_PROC/101" ]
  echo pinned:restart >> "$BT_FIXTURE/events"
fi
EOF
  cp "$BT_FIXTURE/stable" "$BT_FIXTURE/late-replacement"
  trace
  touch "$PULSAR_DIR/enabled"
  SHADOW_AT_START=1 supervise
  expect 'install:renamed
init:stop
pinned:first
Discoverable:false
Pairable:false
Pairable:true
Discoverable:false
init:start
stable'
  [ ! -e "$owner" ] || fail 'first launch did not restore before executing its replacement'

  ln -f "$BT_FIXTURE/pre-rename" "$PULSAR_DIR/pulsar"
  trace
  touch "$PULSAR_DIR/enabled"
  supervise
  expect 'init:stop
pinned:first
Discoverable:false
Pairable:false'
  cp "$BT_FIXTURE/stable" "$BT_FIXTURE/late-replacement"
  trace
  touch "$PULSAR_DIR/enabled"
  SHADOW_AT_START=1 supervise
  expect 'install:renamed
pinned:restart
Discoverable:false
Pairable:false
Pairable:true
Discoverable:false
init:start
stable'
  [ ! -e "$owner" ] || fail 'replacement launched before restoring ownership'
  ln -f "$BT_FIXTURE/pre-rename" "$PULSAR_DIR/pulsar"
  cat > "$PULSAR_DIR/state.conf" <<'EOF'
set -eu
[ "$("$REAL_READLINK" "/proc/$FIXTURE_PINNED_PID/exe")" = "$PULSAR_DIR/pulsar" ]
[ "$PULSAR_BT_MANAGED" = 0 ] && [ -z "$PULSAR_INSTALLED_BINARY" ] || exit 2
echo legacy:canonical >> "$BT_FIXTURE/events"
rm "$PULSAR_DIR/enabled"
EOF
  trace
  touch "$PULSAR_DIR/enabled"
  FIXTURE_EXTRA_NEWLINE=1 supervise
  expect 'legacy:canonical'
)
[ ! -e "$BT_FIXTURE/stat-called" ] || fail "external stat used: $(cat "$BT_FIXTURE/stat-called")"
echo 'Bluetooth ownership tests passed'
