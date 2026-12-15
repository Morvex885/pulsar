pulsar_core::messages! {
    usage(argv0: &str) {
        Ru => "Использование: {argv0} versions | get <url> | check [owner/repo] | install <version> <bin_url> <sums_url> <binary>",
        En => "usage: {argv0} versions | get <url> | check [owner/repo] | install <version> <bin_url> <sums_url> <binary>"
    }
    runtime(err: impl std::fmt::Display) {
        Ru => "Среда выполнения Tokio: {err}",
        En => "tokio runtime: {err}"
    }
    response(status: i32, size: usize, hash: &str, error: impl std::fmt::Display) {
        Ru => "Статус {status}, байт: {size}, sha256 {hash}{error}",
        En => "status {status}, {size} bytes, sha256 {hash}{error}"
    }
    response_error(err: impl std::fmt::Display) {
        Ru => ", ошибка: {err}",
        En => ", error: {err}"
    }
    check_error(err: impl std::fmt::Display) {
        Ru => "Ошибка: {err}",
        En => "error: {err}"
    }
    installed {
        Ru => "Установлено",
        En => "installed"
    }
    install_error(fatal: u8, err: impl std::fmt::Display) {
        Ru => "Ошибка (fatal={fatal}): {err}",
        En => "error (fatal={fatal}): {err}"
    }
}
