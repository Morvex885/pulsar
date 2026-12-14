#!/bin/sh
# Первым абзацем полного описания уже идёт аннотация тега, если она задана.
set -eu
notice=$1
full=$2
case "$notice" in
    *'!['*|*'<'*|*'```'*|*'~~~'*) echo 'Unsafe markup in release notice' >&2; exit 1 ;;
esac

# Не передаём в HA HTML и изображения Markdown даже из заголовков PR.
if [ "$(wc -c < "$full")" -le 16384 ]; then
    body=$(cat "$full")
    case "$body" in
        *'!['*|*'<'*|*'```'*|*'~~~'*) ;;
        *) cat "$full"; exit 0 ;;
    esac
fi

short='Полный список изменений — по ссылке на релиз.'
if [ -n "$notice" ]; then
    short=$(printf '%s\n\n%s' "$notice" "$short")
fi
if [ "$(printf '%s\n' "$short" | wc -c)" -gt 16384 ]; then
    echo 'Release notice exceeds the size limit for Home Assistant' >&2
    exit 1
fi
printf '%s\n' "$short"
