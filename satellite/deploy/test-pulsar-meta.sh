#!/bin/sh
# Контракт helper проверяется на хосте до запуска стенда Bluetooth.
set -eu
meta=$1
cd "$2"
mkdir -m 700 meta-contract
cd meta-contract
umask 077
uid=$(id -u)
printf '1 0 1\n' > '-dash name'
printf 'v2 1 0 1\n' > newer
: > pending
: > special
chmod 4600 special
ln -- '-dash name' hard
ln -s -- '-dash name' link
ln -s missing broken
expect() {
  expected=$1
  shift
  actual=$("$meta" "$@")
  [ "$actual" = "$expected" ] || { echo "metadata $*: expected $expected, got $actual" >&2; exit 1; }
}
expect "$uid" uid '-dash name'
expect "$uid:700" mode .
expect "$uid:600:6" snapshot '-dash name'
expect "$uid:600:9" snapshot newer
expect "$uid:600:0" snapshot pending
expect "$uid:4600" mode special
expect 9 size newer
expect 10 size link
expect 7 size broken
identity=$("$meta" identity '-dash name')
case "$identity" in *[!0-9:]*|:*|*:|*:*:* ) exit 1 ;; *:*) ;; *) exit 1 ;; esac
expect "$identity" identity hard
expect "$identity" identity link
[ "$identity" != "$("$meta" identity newer)" ] || { echo 'distinct files have the same identity' >&2; exit 1; }
reject_empty() {
  if out=$("$meta" "$@" 2>/dev/null); then echo "metadata unexpectedly available: $*" >&2; exit 1; fi
  [ -z "$out" ]
}
reject_empty identity broken
reject_empty snapshot missing
[ "$({ "$meta" identity broken 2>/dev/null || echo "$?"; })" = 3 ]
[ "$({ "$meta" snapshot missing 2>/dev/null || echo "$?"; })" = 3 ]
ln -s loop loop
[ "$({ "$meta" identity loop 2>/dev/null || echo "$?"; })" = 1 ]
reject_empty unknown pending
[ "$({ "$meta" unknown pending || echo "$?"; })" = 2 ]
[ "$({ "$meta" uid || echo "$?"; })" = 2 ]
if "$meta" uid newer >&-; then echo 'metadata write error was ignored' >&2; exit 1; fi
