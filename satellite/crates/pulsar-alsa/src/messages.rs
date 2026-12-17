pulsar_core::messages! {
    load_failed(err: impl std::fmt::Display) {
        Ru => "alsa: не удалось загрузить libasound: {err}", En => "alsa: {err}"
    }
    error_number(err: i32) {
        Ru => "ошибка {err}", En => "error {err}"
    }
    amp_write(path: &str) {
        Ru => "усилитель: не удалось записать в '{path}'", En => "amp: cannot write '{path}'"
    }
}
