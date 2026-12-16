use std::process::Command;

#[test]
fn probe_locale() {
    for (language, heading) in [
        (None, "Использование:"),
        (Some("xx"), "Использование:"),
        (Some("RU_ru"), "Использование:"),
        (Some("EN-gb"), "usage:"),
    ] {
        let mut command = Command::new(env!("CARGO_BIN_EXE_lan_probe"));
        match language {
            Some(value) => command.env("PULSAR_LANG", value),
            None => command.env_remove("PULSAR_LANG"),
        };
        let output = command.arg("--help").output().unwrap();
        assert_eq!(output.status.code(), Some(2));
        let help = String::from_utf8(output.stderr).unwrap();
        assert!(help.starts_with(heading), "{help}");
        assert!(help.contains("lan_probe listen <port> <seconds>"), "{help}");
    }
}
