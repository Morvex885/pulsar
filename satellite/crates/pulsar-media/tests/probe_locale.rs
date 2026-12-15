use std::process::Command;

#[test]
fn probe_locale() {
    let exe = env!("CARGO_BIN_EXE_player_probe");
    for (language, heading) in [("ru", "Использование:"), ("en", "usage:")] {
        let output = Command::new(exe)
            .env("PULSAR_LANG", language)
            .arg("--help")
            .output()
            .unwrap();
        assert_eq!(output.status.code(), Some(2));
        let help = String::from_utf8(output.stderr).unwrap();
        assert_eq!(
            help.trim_end(),
            format!("{heading} {exe} <music_uri> <announce_file> <http_base> [https_url]")
        );
    }
}
