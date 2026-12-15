pulsar_core::messages! {
    load(err: impl std::fmt::Display) {
        Ru => "загрузка libasound: {err}", En => "load libasound: {err}"
    }
    open_null(err: impl std::fmt::Display) {
        Ru => "открытие PCM null: {err}", En => "open null PCM: {err}"
    }
    failed_step(step: &str, err: impl std::fmt::Display) {
        Ru => "сбой настройки PCM ({step}): {err}", En => "{step}: {err}"
    }
}
