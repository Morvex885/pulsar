#!/bin/sh
set -eu
script=$(dirname "$0")/ha-release-notes.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
notice='**Важно: повторно запустите pulsar-install. / Important: run pulsar-install again.**'
full=$tmp/full
printf '%s\n\n' "$notice" > "$full"
printf '%*s' "$((16384 - $(wc -c < "$full")))" x >> "$full"
sh "$script" "$notice" "$full" > "$tmp/ha"
cmp "$full" "$tmp/ha"

printf 'x' >> "$full"
sh "$script" "$notice" "$full" > "$tmp/short"
[ "$(wc -c < "$full")" -eq 16385 ]
[ "$(wc -c < "$tmp/short")" -le 16384 ]
[ "$(head -n 1 "$tmp/short")" = "$notice" ]
printf '%s\n\n%s\n' "$notice" 'Полный список изменений — по ссылке на релиз. / See the release for the full list of changes.' > "$tmp/expected"
for lang in ru en; do
    PULSAR_LANG=$lang sh "$script" "$notice" "$full" > "$tmp/ha"
    cmp "$tmp/expected" "$tmp/ha"
done
max=$(printf '%255s' x | sed 's/ /я/g')
LC_ALL=C sh "$script" "$max" "$full" > /dev/null
if LC_ALL=C sh "$script" "${max}я" "$full" >/dev/null 2>&1; then exit 1; fi
for image in '![x][ref]' '<IMG src="https://example.org/x">' '```mermaid' '~~~mermaid'; do
    printf '%s\n\n%s\n' "$notice" "$image" > "$full"
    sh "$script" "$notice" "$full" > "$tmp/ha"
    cmp "$tmp/short" "$tmp/ha"
    if sh "$script" "$image" "$full" >/dev/null 2>&1; then exit 1; fi
done
