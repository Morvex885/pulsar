#!/bin/sh
set -eu
script=$(dirname "$0")/ha-release-notes.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
notice='**Важно: нужна переустановка.**'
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
for image in '![x][ref]' '<IMG src="https://example.org/x">' '```mermaid' '~~~mermaid'; do
    printf '%s\n\n%s\n' "$notice" "$image" > "$full"
    sh "$script" "$notice" "$full" > "$tmp/ha"
    cmp "$tmp/short" "$tmp/ha"
    if sh "$script" "$image" "$full" >/dev/null 2>&1; then exit 1; fi
done
