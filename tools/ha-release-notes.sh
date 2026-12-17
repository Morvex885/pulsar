#!/bin/sh
# Первым абзацем полного описания уже идёт аннотация тега, если она задана.
set -eu
msg() {
    key=$1
    shift
    case ${PULSAR_LANG%%[-_]*} in
        [Ee][Nn]) lang=en ;;
        *) lang=ru ;;
    esac
    case "$key:$lang" in
        # i18n-begin
        unsafe:ru) fmt='Небезопасная разметка в предупреждении о релизе\n' ;;
        unsafe:en) fmt='Unsafe markup in release notice\n' ;;
        limit:ru) fmt='Предупреждение о релизе превышает лимит Home Assistant (%d символов)\n' ;;
        limit:en) fmt='Release notice exceeds the Home Assistant limit of %d characters\n' ;;
        # i18n-end
    esac
    printf "$fmt" "$@"
}
PULSAR_LANG=${PULSAR_LANG-}
notice=$1
full=$2
case "$notice" in
    *'!['*|*'<'*|*'```'*|*'~~~'*) msg unsafe >&2; exit 1 ;;
esac
if [ "$(printf '%s' "$notice" | LC_ALL=C.UTF-8 wc -m)" -gt 255 ]; then
    msg limit 255 >&2
    exit 1
fi

# Не передаём в HA HTML и изображения Markdown даже из заголовков PR.
if [ "$(wc -c < "$full")" -le 16384 ]; then
    body=$(cat "$full")
    case "$body" in
        *'!['*|*'<'*|*'```'*|*'~~~'*) ;;
        *) cat "$full"; exit 0 ;;
    esac
fi

short='Полный список изменений — по ссылке на релиз. / See the release for the full list of changes.'
if [ -n "$notice" ]; then
    short=$(printf '%s\n\n%s' "$notice" "$short")
fi
printf '%s\n' "$short"
