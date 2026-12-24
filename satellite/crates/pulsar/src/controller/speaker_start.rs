use pulsar_audio::speaker::{self, SpeakerEvent, SpeakerHandle};
use std::path::PathBuf;
use std::process::Stdio;
use std::time::Duration;
use tokio::{io::AsyncReadExt, process::Command, sync::mpsc::UnboundedReceiver, time::timeout};

const LIMIT: Duration = Duration::from_secs(5);

// Чужой резолвер может оборвать процесс до возврата из C API.
async fn check(cmd: &mut Command, limit: Duration) -> Result<String, String> {
    let mut child = cmd
        .kill_on_drop(true)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| e.to_string())?;
    let mut out = String::new();
    let mut err = String::new();
    let result = timeout(limit, async {
        let mut stdout = child.stdout.take().unwrap().take(1024);
        let mut stderr = child.stderr.take().unwrap().take(4096);
        tokio::try_join!(
            child.wait(),
            stdout.read_to_string(&mut out),
            stderr.read_to_string(&mut err)
        )
    })
    .await;
    let Ok(done) = result else {
        let _ = child.kill().await;
        let _ = child.wait().await;
        return Err("--speaker-check timeout".into());
    };
    let (status, _, _) = done.map_err(|e| e.to_string())?;
    let space = out.trim();
    if !status.success() || space.len() != 64 || !space.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(format!("--speaker-check: {status} {}", err.trim()));
    }
    Ok(space.to_owned())
}

pub(super) async fn start(
    store: PathBuf,
) -> Result<(SpeakerHandle, UnboundedReceiver<SpeakerEvent>), String> {
    if !speaker::files_present() {
        return Err("bio_lingware/libtflite.so".into());
    }
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let space = check(Command::new(exe).arg("--speaker-check"), LIMIT).await?;
    let (handle, events, join) = timeout(LIMIT, speaker::spawn(store, space))
        .await
        .map_err(|e| e.to_string())??;
    pulsar_core::actors::spawn_actor("speaker", join);
    Ok((handle, events))
}

#[tokio::test]
async fn isolated_failure() {
    for script in ["exit 1", "kill -TERM $$", "exec sleep 10", "echo invalid"] {
        assert!(
            check(
                Command::new("sh").args(["-c", script]),
                Duration::from_millis(100)
            )
            .await
            .is_err()
        );
    }
    assert_eq!(
        check(Command::new("echo").arg("a".repeat(64)), LIMIT)
            .await
            .unwrap(),
        "a".repeat(64)
    );
}
