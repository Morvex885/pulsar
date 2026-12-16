use std::process::Command;

#[test]
fn probe_locale() {
    for (language, heading, port_error) in [
        ("ru", "Использование:", "неверный порт:"),
        ("en", "usage:", "port:"),
    ] {
        for (arg, prefix) in [("--help", heading), ("bad-port", port_error)] {
            let output = Command::new(env!("CARGO_BIN_EXE_sendspin_probe"))
                .env("PULSAR_LANG", language)
                .arg(arg)
                .output()
                .unwrap();
            assert_eq!(output.status.code(), Some(2));
            let stderr = String::from_utf8(output.stderr).unwrap();
            assert!(stderr.starts_with(prefix), "{stderr}");
            if arg == "--help" {
                assert!(stderr.contains("[port=18928]"), "{stderr}");
            }
        }
    }
}
