crate::messages! {
    actor_failed(name: &str, error: impl std::fmt::Display) {
        Ru => "Актор {name}: {error}", En => "actor {name}: {error}"
    }
    actor_timeout(name: &str) {
        Ru => "Актор {name} не остановился", En => "actor {name} did not stop"
    }
    unsupported_device(shown: &str, dt: &str) {
        Ru => "Устройство не поддерживается (devicetree compatible: {shown}, amlogic-dt-id: '{dt}')",
        En => "unsupported device (devicetree compatible: {shown}, amlogic-dt-id: '{dt}')"
    }
    dropped(count: usize) {
        Ru => "Пропущено строк журнала: {count}", En => "{count} log lines dropped"
    }
    repeated(count: u32) {
        Ru => "Повторов последнего сообщения: {count}", En => "last message repeated {count} times"
    }
}

#[test]
fn english_log_reports() {
    use crate::i18n::Language::En;
    assert_eq!(dropped(En, 88).to_string(), "88 log lines dropped");
    assert_eq!(repeated(En, 3).to_string(), "last message repeated 3 times");
}
