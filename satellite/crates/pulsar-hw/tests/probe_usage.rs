use std::process::Command;

#[test]
fn probe_usage_uses_environment_without_changing_cli_syntax() {
    const SYNTAX: &str = "hw_probe leds [state_ms=2000] | input [seconds=15] | clock [state_ms=2000] | light [seconds=10] | all [input_seconds=15] [state_ms=2000]";
    for (lang, prefix) in [
        (None, "Использование"),
        (Some("EN_us"), "usage"),
        (Some("RU-ru"), "Использование"),
        (Some("unsupported"), "Использование"),
    ] {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_hw_probe"));
        if let Some(lang) = lang {
            cmd.env("PULSAR_LANG", lang);
        } else {
            cmd.env_remove("PULSAR_LANG");
        }
        let out = cmd.args(["clock", "invalid-ms"]).output().unwrap();
        assert_eq!(out.status.code(), Some(2));
        assert!(out.stdout.is_empty());
        assert_eq!(
            String::from_utf8(out.stderr).unwrap(),
            format!("{prefix}: {SYNTAX}\n")
        );
    }
}
