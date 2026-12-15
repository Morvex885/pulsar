pulsar_core::messages! {
    tokio_runtime(err: impl std::fmt::Display) { Ru => "не удалось запустить среду Tokio: {err}", En => "tokio runtime: {err}" }
    signals_unavailable { Ru => "не удалось настроить обработку сигналов", En => "signals unavailable" }
}
