#!/bin/sh
# Проверка готового описания: <предупреждение> <файл>. Сборка: --from-tag <файл> [генератор ...].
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
        invalid:ru) fmt='Некорректная аннотация релиза или нет источника заметок\n' ;;
        invalid:en) fmt='Invalid release annotation or missing release notes source\n' ;;
        unsafe:ru) fmt='Небезопасная разметка в предупреждении о релизе\n' ;;
        unsafe:en) fmt='Unsafe markup in release notice\n' ;;
        limit:ru) fmt='Предупреждение о релизе превышает лимит Home Assistant (%d символов)\n' ;;
        limit:en) fmt='Release notice exceeds the Home Assistant limit of %d characters\n' ;;
        # i18n-end
    esac
    printf "$fmt" "$@"
}
invalid() {
    msg invalid >&2
    exit 1
}

PULSAR_LANG=${PULSAR_LANG-}
full=$2
if [ "$1" = --from-tag ]; then
    shift 2
    marker='Pulsar-Release-Notes:'
    text=''
    IFS= read -r first || :
    case "$first" in
        "$marker"|"$marker "[![:space:]]*)
            notice=${first#"$marker"}
            notice=${notice# }
            # git for-each-ref добавляет ещё один LF после тела аннотации.
            text=$(cat)
            lf='
'
            case "${text%%"$lf"*}" in
                *[![:space:]]*) ;;
                *) invalid ;;
            esac
            ;;
        "$marker"*) invalid ;;
        *)
            [ "$#" -gt 0 ] || invalid
            rest=$(cat)
            notice=$(printf '%s\n' "$first" "$rest" | sed '/^[[:space:]]*$/d')
            ;;
    esac
    {
        if [ -n "$notice" ]; then
            printf '%s\n\n' "$notice"
        fi
        if [ -n "$text" ]; then
            printf '%s\n' "$text"
        else
            "$@"
        fi
    } > "$full"
else
    notice=$1
fi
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
