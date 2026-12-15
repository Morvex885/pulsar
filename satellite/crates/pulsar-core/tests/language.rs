use pulsar_core::i18n::{Language, language, set_language};

#[test]
fn switch_process_language() {
    assert_eq!(language(), Language::Ru);
    for lang in Language::ALL.into_iter().chain([Language::Ru]) {
        set_language(lang);
        assert_eq!(language(), lang);
        assert_eq!(Language::from_label(lang.label()), Some(lang));
        assert_eq!(Language::from_code(lang.code()), Some(lang));
    }
    assert_eq!(Language::from_code("EN-gb"), Some(Language::En));
    assert_eq!(Language::from_code("RU_ru"), Some(Language::Ru));
    assert_eq!(Language::from_code("xx"), None);
    assert_eq!(Language::from_label("english"), None);
}
