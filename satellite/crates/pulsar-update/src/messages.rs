pulsar_core::messages! {
    ca_load(path: impl std::fmt::Display) {
        Ru => "Не удалось загрузить {path}",
        En => "cannot load {path}"
    }
    tls_setup(err: impl std::fmt::Display) {
        Ru => "Настройка TLS: {err}",
        En => "TLS setup: {err}"
    }
    cancelled {
        Ru => "Операция отменена",
        En => "cancelled"
    }
    bad_url(url: &str) {
        Ru => "Не является URL HTTPS: {url}",
        En => "not an https URL: {url}"
    }
    resolve_service(host: &str) {
        Ru => "Поиск адреса {host}: неподдерживаемый порт",
        En => "resolve {host}: Servname not supported for ai_socktype"
    }
    resolve(host: &str, err: &str) {
        Ru => "Поиск адреса {host}: {err}",
        En => "resolve {host}: {err}"
    }
    connect_no_address(host: &str) {
        Ru => "Подключение к {host}: нет адреса",
        En => "connect {host}: no address"
    }
    connect_timeout(host: &str) {
        Ru => "Истекло время ожидания подключения к {host}",
        En => "connect {host}: Connection timed out"
    }
    connect(host: &str, err: impl std::fmt::Display) {
        Ru => "Подключение к {host}: {err}",
        En => "connect {host}: {err}"
    }
    tls_certificate(host: &str, reason: impl std::fmt::Display) {
        Ru => "TLS {host}: ошибка сертификата: {reason}",
        En => "TLS {host}: certificate: {reason}"
    }
    certificate_expired {
        Ru => "Срок действия сертификата истёк",
        En => "certificate has expired"
    }
    certificate_not_yet_valid {
        Ru => "Сертификат ещё не действует",
        En => "certificate is not yet valid"
    }
    certificate_wrong_host {
        Ru => "Имя хоста не совпадает с указанным в сертификате",
        En => "hostname mismatch"
    }
    certificate_unknown_issuer {
        Ru => "Не удалось найти сертификат издателя",
        En => "unable to get local issuer certificate"
    }
    certificate_bad_signature {
        Ru => "Недействительная подпись сертификата",
        En => "certificate signature failure"
    }
    certificate_revoked {
        Ru => "Сертификат отозван",
        En => "certificate revoked"
    }
    certificate_wrong_purpose {
        Ru => "Назначение сертификата не поддерживается",
        En => "unsupported certificate purpose"
    }
    request_write(err: impl std::fmt::Display) {
        Ru => "Запись: {err}",
        En => "write: {err}"
    }
    response_read(err: impl std::fmt::Display) {
        Ru => "Чтение: {err}",
        En => "read: {err}"
    }
    bad_status {
        Ru => "Некорректная строка статуса HTTP",
        En => "bad status line"
    }
    closed_in_header {
        Ru => "Соединение закрыто во время чтения заголовка ответа",
        En => "connection closed in the response header"
    }
    closed_in_body {
        Ru => "Соединение закрыто во время чтения тела ответа",
        En => "connection closed in the body"
    }
    too_large {
        Ru => "Ответ слишком большой",
        En => "response too large"
    }
    io_timeout {
        Ru => "Ресурс временно недоступен",
        En => "Resource temporarily unavailable"
    }
    no_release {
        Ru => "Релиз ещё не опубликован",
        En => "no release published yet"
    }
    bad_tag(location: &str) {
        Ru => "Неожиданный тег релиза в {location}",
        En => "unexpected release tag in {location}"
    }
    missing_sum(asset: &str) {
        Ru => "В SHA256SUMS нет записи для {asset}",
        En => "SHA256SUMS lists no {asset}"
    }
    checksum_mismatch(asset: &str) {
        Ru => "{asset}: контрольная сумма не совпадает",
        En => "{asset}: checksum mismatch"
    }
    write_file(path: impl std::fmt::Display, err: impl std::fmt::Display) {
        Ru => "Не удалось записать {path}: {err}",
        En => "cannot write {path}: {err}"
    }
    binary_version(asset: &str, version: &str, reports: impl std::fmt::Display) {
        Ru => "{asset} не запускается на этой станции как версия {version}{reports}",
        En => "{asset} does not run here as {version}{reports}"
    }
    reports(version: &str) {
        Ru => " (сообщает '{version}')",
        En => " (reports '{version}')"
    }
    keep_previous(err: impl std::fmt::Display) {
        Ru => "Не удалось сохранить текущий бинарник как .prev: {err}",
        En => "cannot keep the current binary as .prev: {err}"
    }
    replace_file(path: impl std::fmt::Display, err: impl std::fmt::Display) {
        Ru => "Не удалось заменить {path}: {err}",
        En => "cannot replace {path}: {err}"
    }
}
