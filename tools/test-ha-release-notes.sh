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

marker='Pulsar-Release-Notes:'
cat > "$tmp/notes" <<'EOF'
## Звук

- **Громкость.** `Assist response gain` — $gain \ 0.

## Audio

- **Volume.**  `Assist response gain` — $gain \ 0.
EOF

from_tag() {
    sh "$script" --from-tag "$full" "$@" > "$tmp/ha"
}

for prefix in '' "$notice"; do
    printf '%s%s\n' "$marker" "${prefix:+ $prefix}" > "$tmp/body"
    cat "$tmp/notes" >> "$tmp/body"
    printf '\n' >> "$tmp/body"
    : > "$tmp/expected"
    if [ -n "$prefix" ]; then printf '%s\n\n' "$prefix" > "$tmp/expected"; fi
    cat "$tmp/notes" >> "$tmp/expected"
    from_tag < "$tmp/body"
    cmp "$tmp/expected" "$full"
    cmp "$tmp/expected" "$tmp/ha"
    from_tag false < "$tmp/body"
    cmp "$tmp/expected" "$tmp/ha"
    from_tag touch "$tmp/called" < "$tmp/body"
    test ! -e "$tmp/called"

    printf '## Changes\n\n- PR\n' > "$tmp/generated"
    : > "$tmp/expected"
    if [ -n "$prefix" ]; then printf '%s\n\n' "$prefix" > "$tmp/expected"; fi
    cat "$tmp/generated" >> "$tmp/expected"
    printf '%s\n\n' "$prefix" | from_tag cat "$tmp/generated"
    cmp "$tmp/expected" "$full"
    cmp "$tmp/expected" "$tmp/ha"
done
if from_tag false < /dev/null; then exit 1; fi
printf 'Важно\n  \nImportant\n' > "$tmp/legacy"
printf '## Changes\n\n![image](url)\n' > "$tmp/generated"
from_tag cat "$tmp/generated" < "$tmp/legacy"
printf 'Важно\nImportant\n\n' > "$tmp/expected"
cat "$tmp/generated" >> "$tmp/expected"
cmp "$tmp/expected" "$full"
{ printf 'Важно\nImportant\n\n'; tail -n 1 "$tmp/short"; } > "$tmp/expected"
cmp "$tmp/expected" "$tmp/ha"

for lang in ru en-US unknown; do
    case "$lang" in
        en-US) error='Invalid release annotation or missing release notes source' ;;
        *) error='Некорректная аннотация релиза или нет источника заметок' ;;
    esac
    if PULSAR_LANG=$lang from_tag < /dev/null 2>"$tmp/error"; then exit 1; fi
    test "$(cat "$tmp/error")" = "$error"
    if printf '%sbad\n' "$marker" | PULSAR_LANG=$lang from_tag false 2>"$tmp/error"; then exit 1; fi
    test "$(cat "$tmp/error")" = "$error"
done
for header in "$marker$notice" "$marker " "$marker  bad" "$marker ${max}я" "$marker <img>"; do
    if printf '%s\n## Notes\n' "$header" | from_tag cat "$tmp/generated" 2>/dev/null; then exit 1; fi
done
for missing in '' '   '; do
    if printf '%s\n%s\n' "$marker" "$missing" | from_tag cat "$tmp/generated" 2>/dev/null; then exit 1; fi
done

for reason in size markup; do
    if [ "$reason" = size ]; then
        printf '## Notes\n%16384s\n' x > "$tmp/notes"
    else
        printf '## Notes\n![image](url)\n' > "$tmp/notes"
    fi
    printf '%s\n\n' "$notice" > "$tmp/expected"
    cat "$tmp/notes" >> "$tmp/expected"
    { printf '%s %s\n' "$marker" "$notice"; cat "$tmp/notes"; } | from_tag
    cmp "$tmp/expected" "$full"
    cmp "$tmp/short" "$tmp/ha"
    sh "$script" "$notice" "$full" > "$tmp/preview"
    if cmp -s "$tmp/preview" "$full"; then exit 1; fi
done
