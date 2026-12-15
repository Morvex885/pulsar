#!/bin/sh
# Boot hook, started in background by /etc/init.d/S99zpulsar (written by pulsar-install), which rcS
# runs after the firmware's S97quasar / S99quasar (onboot.sh: adbd, quasar in background). Stations
# set up by older installers may also start it from /data/quasar/rootkeeper.sh.
# If /data/pulsar/enabled exists: stop the Yandex stack started by onboot.sh and run
# pulsar under a restart loop. adbd and dropbear are never touched.
D=/data/pulsar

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
    stack_left:ru) fmt='=== boot: штатный стек оставлен: %s\n' ;;
    stack_left:en) fmt='=== boot: left the Yandex stack running: %s\n' ;;
    # i18n-end
  esac
  printf "$fmt" "$@"
}

[ -f "$D/enabled" ] || exit 0
# Never stop the Yandex stack when there is nothing to replace it with.
[ -x "$D/pulsar" ] && [ -x "$D/supervise.sh" ] || exit 0
boot_admitted() {
  if detail=$(PULSAR_DIR=$D "$D/ctl.sh" boot-check 2>&1); then return 0; fi
  # В общем /tmp нельзя безопасно открыть новый лог из root-скрипта.
  msg stack_left "$detail" > "$D/boot-error"
  return 1
}
boot_admitted || exit 1
# Once per boot: two hooks (S99zpulsar and a leftover rootkeeper.sh line) may start this at the same
# time, and both would pass the pidof checks below before either supervisor exists.
boot_lock=/tmp/pulsar-boot.lock
mkdir "$boot_lock" 2>/dev/null || exit 0
pidof pulsar >/dev/null 2>&1 && exit 0
pidof supervise.sh >/dev/null 2>&1 && exit 0  # never two supervisors
# Supported models only (see satellite/crates/pulsar-core/src/model.rs); anything else keeps the
# Yandex stack. The first-generation Mini has no yandex,* compatibility entry: the Amlogic S420
# board id alone is not Yandex-specific, so quasar.cfg must also name the yandexmini device.
if ! tr '\0' '\n' </proc/device-tree/compatible | grep -qxE 'yandex,(cucumber|plum|prune|station-micro|station-mini2|bergamot|pickle|station-midi)'; then
  [ "$(tr -d '\0' </proc/device-tree/amlogic-dt-id 2>/dev/null)" = axg_s420_v03 ] &&
    grep -qE '"deviceType"[[:space:]]*:[[:space:]]*"yandexmini"' /system/vendor/quasar/quasar.cfg 2>/dev/null ||
    exit 0
fi

# onboot.sh has started quasar in background before S99zpulsar runs; wait for it, then stop it.
i=0
while [ $i -lt 30 ] && ! pidof quasar_launcher2 >/dev/null 2>&1; do
  sleep 1
  i=$((i + 1))
done
# За время ожидания Яндекса состояние файлов могло измениться.
if [ ! -f "$D/enabled" ]; then rmdir "$boot_lock"; exit 0; fi
boot_admitted || { rmdir "$boot_lock"; exit 1; }
rm -f "$D/boot-error"
/system/vendor/quasar/q stop >/dev/null 2>&1

exec setsid "$D/supervise.sh" </dev/null >/dev/null 2>&1
