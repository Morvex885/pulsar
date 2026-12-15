use std::sync::atomic::{AtomicU32, Ordering};

use super::*;
use crate::test_server::{End, Reply, Server, data, ok, raw, redirect};

/// Scratch directory, removed on drop.
struct TempDir(PathBuf);

impl TempDir {
    fn new() -> TempDir {
        static N: AtomicU32 = AtomicU32::new(0);
        let dir = std::env::temp_dir().join(format!(
            "pulsar-update-test-{}-{}",
            std::process::id(),
            N.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir_all(&dir).expect("temp dir");
        TempDir(dir)
    }

    fn join(&self, name: &str) -> PathBuf {
        self.0.join(name)
    }

    fn names(&self) -> Vec<String> {
        let mut names: Vec<String> = fs::read_dir(&self.0)
            .expect("read dir")
            .map(|e| e.expect("entry").file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        names
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// A release "binary": answers `--version` like pulsar.
fn script(version: &str) -> Vec<u8> {
    format!("#!/bin/sh\necho 'pulsar {version}'\n").into_bytes()
}

/// The same with 300 kB of comments after an exit, so that it arrives over many reads.
fn big_script(version: &str) -> Vec<u8> {
    let mut s = format!("#!/bin/sh\necho 'pulsar {version}'\nexit 0\n").into_bytes();
    for _ in 0..3000 {
        s.extend_from_slice(format!("# {}\n", "x".repeat(97)).as_bytes());
    }
    s
}

fn spawn_test(server: &Server) -> (UpdaterHandle, UnboundedReceiver<UpdateEvent>) {
    spawn_with(Config {
        repo: "owner/repo".into(),
        user_agent: "User-Agent: pulsar/v1.0.0".into(),
        current_version: "v1.0.0".into(),
        ca_bundle: data("ca.pem"),
        origin: server.url("/"),
    })
}

async fn local<F: Future>(f: F) -> F::Output {
    tokio::task::LocalSet::new().run_until(f).await
}

#[test]
fn tags_and_sums() {
    assert!(safe_tag("v1.2.3"));
    assert!(safe_tag("v1.2.3-rc.1+build_7"));
    assert!(safe_tag(&"v".repeat(64)));
    assert!(!safe_tag(&"v".repeat(65)));
    assert!(!safe_tag(""));
    assert!(!safe_tag("v1/2"));
    assert!(!safe_tag("v1.2.3?x"));
    assert!(!safe_tag("v1 2"));
    assert!(!safe_tag("vé"));

    let a = "a".repeat(64);
    let b = "b".repeat(64);
    let sums = format!(
        "{a}  pulsar-armhf.bin\r\n{b} *pulsar-aarch64.bin\n{}  short.bin\n{a}  zigbee router.ybl\n{b}  last.bin",
        &a[..63]
    );
    let sums = sums.as_bytes();
    assert_eq!(expected_sha(sums, "pulsar-armhf.bin"), Some(a.as_bytes()));
    assert_eq!(expected_sha(sums, "pulsar-aarch64.bin"), Some(b.as_bytes()));
    assert_eq!(expected_sha(sums, "zigbee router.ybl"), Some(a.as_bytes()));
    assert_eq!(expected_sha(sums, "last.bin"), Some(b.as_bytes()));
    assert_eq!(expected_sha(sums, "short.bin"), None);
    assert_eq!(expected_sha(sums, "pulsar-host.bin"), None);
    assert_eq!(expected_sha(sums, "*pulsar-aarch64.bin"), None);
    assert_eq!(expected_sha(format!("{a} ").as_bytes(), ""), None);
    assert_eq!(expected_sha(b"", "x"), None);
    assert_eq!(arch(), "host");
    assert_eq!(
        binary_dir(Path::new("/data/pulsar/pulsar")),
        Path::new("/data/pulsar")
    );
    assert_eq!(binary_dir(Path::new("pulsar")), Path::new("."));
    assert_eq!(binary_dir(Path::new("/pulsar")), Path::new("/"));
}

const NOTES_PATH: &str = "/owner/repo/releases/download/v1.2.3/release-notes.md";
const SUMS_PATH: &str = "/owner/repo/releases/download/v1.2.3/SHA256SUMS";

fn notes_sums(body: &[u8]) -> Reply {
    ok(format!("{}  release-notes.md\n", sha256_hex(body)).as_bytes())
}

async fn checked_release(
    up: &UpdaterHandle,
    events: &mut UnboundedReceiver<UpdateEvent>,
) -> Release {
    let id = up.check().expect("idle");
    let Some(UpdateEvent::Checked { id: got, result }) = events.recv().await else {
        panic!("no Checked");
    };
    assert_eq!(got, id);
    result.expect("notes do not affect the release check")
}

#[tokio::test]
async fn check_finds_the_latest_release() {
    local(async {
        let s = Server::start().await;
        let (up, mut events) = spawn_test(&s);
        s.route(
            "/owner/repo/releases/latest",
            redirect(&s.url("/owner/repo/releases/tag/v1.2.3")),
        );
        let text = "## Новое\n\n> [!WARNING]\n> Перезапуск\n\n- **Звук**: [описание][docs]\n\n[docs]: https://example.invalid/notes";
        let notes = format!("{text}\r\n");
        s.route(NOTES_PATH, redirect(&s.url("/asset")));
        s.route("/asset", ok(notes.as_bytes()));
        s.route(SUMS_PATH, notes_sums(notes.as_bytes()));
        assert!(!up.busy());
        assert_eq!(up.check(), Some(1));
        assert!(up.busy());
        // Busy: refused without an event.
        assert_eq!(up.check(), None);
        assert_eq!(
            up.install(release(&s, "v1"), PathBuf::from("/nonexistent/pulsar")),
            None
        );
        let Some(UpdateEvent::Checked { id, result }) = events.recv().await else {
            panic!("no Checked");
        };
        assert!(!up.busy());
        let base = s.url("/owner/repo/releases/");
        assert_eq!(id, 1);
        assert_eq!(
            result.expect("release"),
            Release {
                version: "v1.2.3".into(),
                url: format!("{base}tag/v1.2.3"),
                release_summary: text.into(),
                bin_url: format!("{base}download/v1.2.3/pulsar-host.bin"),
                sums_url: format!("{base}download/v1.2.3/SHA256SUMS"),
            }
        );
        let head = s.requests.borrow()[0].clone();
        assert!(
            head.starts_with("GET /owner/repo/releases/latest HTTP/1.1\r\n"),
            "{head}"
        );
        assert!(head.contains("\r\nUser-Agent: pulsar/v1.0.0\r\n"), "{head}");

        let mut check = async |reply: Reply| {
            s.route("/owner/repo/releases/latest", reply);
            let id = up.check().expect("idle");
            match events.recv().await {
                Some(UpdateEvent::Checked { id: got, result }) if got == id => {
                    result.map_err(|e| e.render(Language::En).to_string())
                }
                other => panic!("{other:?}"),
            }
        };
        // The redirect is not followed (max_redirects 0).
        assert_eq!(
            check(redirect(&s.url("/owner/repo/releases"))).await,
            Err("no release published yet".into())
        );
        let odd = s.url("/owner/repo/releases/tag/v1%202");
        assert_eq!(
            check(redirect(&odd)).await,
            Err(format!("unexpected release tag in {odd}"))
        );
        assert_eq!(check(ok(b"page")).await, Err("github.com: HTTP 200".into()));
        assert_eq!(
            check(raw("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")).await,
            Err("github.com: HTTP 404".into())
        );
        assert_eq!(
            check(raw("garbage\r\n\r\n")).await,
            Err("bad status line".into())
        );
        // Ids count on across requests.
        assert_eq!(up.check(), Some(7));
    })
    .await;
}

#[tokio::test]
async fn check_release_notes_optional() {
    local(async {
        let s = Server::start().await;
        let (up, mut events) = spawn_test(&s);
        let url = s.url("/owner/repo/releases/tag/v1.2.3");
        s.route("/owner/repo/releases/latest", redirect(&url));
        let notes = b"## Notes\r\n";
        for (body, sums) in [
            (None, None),
            (Some(notes.as_slice()), None),
            (Some(notes.as_slice()), Some(ok(b"no notes digest"))),
            (Some(notes.as_slice()), Some(notes_sums(b"## Notes"))),
            (Some(b"".as_slice()), Some(notes_sums(b""))),
            (Some(b"\xff".as_slice()), Some(notes_sums(b"\xff"))),
        ] {
            if let Some(body) = body {
                s.route(NOTES_PATH, ok(body));
            }
            if let Some(sums) = sums {
                s.route(SUMS_PATH, sums);
            }
            let release = checked_release(&up, &mut events).await;
            assert_eq!(release.version, "v1.2.3");
            assert_eq!(release.url, url);
            assert!(release.release_summary.is_empty(), "{body:?}");
        }

        for version in ["v1.0.0", "v0.9.0"] {
            s.requests.borrow_mut().clear();
            let url = s.url(&format!("/owner/repo/releases/tag/{version}"));
            s.route("/owner/repo/releases/latest", redirect(&url));
            let release = checked_release(&up, &mut events).await;
            assert_eq!(release.version, version);
            assert_eq!(release.url, url);
            assert!(release.release_summary.is_empty());
            let requests = s.requests.borrow();
            assert_eq!(requests.len(), 1);
            assert!(requests[0].starts_with("GET /owner/repo/releases/latest "));
        }
    })
    .await;
}

#[tokio::test]
async fn check_release_notes_limit_counts_raw_bytes() {
    local(async {
        let s = Server::start().await;
        let (up, mut events) = spawn_test(&s);
        let url = s.url("/owner/repo/releases/tag/v1.2.3");
        s.route("/owner/repo/releases/latest", redirect(&url));

        let mut notes = "я".repeat(8 * 1024 - 1);
        notes.push_str("\r\n");
        s.route(NOTES_PATH, ok(notes.as_bytes()));
        s.route(SUMS_PATH, notes_sums(notes.as_bytes()));
        let release = checked_release(&up, &mut events).await;
        assert_eq!(release.release_summary.as_ref(), notes.trim());

        notes.push('\n');
        s.route(NOTES_PATH, ok(notes.as_bytes()));
        s.route(SUMS_PATH, notes_sums(notes.as_bytes()));
        let release = checked_release(&up, &mut events).await;
        assert!(release.release_summary.is_empty());
    })
    .await;
}

#[tokio::test]
async fn check_release_notes_rejects_images() {
    local(async {
        let s = Server::start().await;
        let (up, mut events) = spawn_test(&s);
        let url = s.url("/owner/repo/releases/tag/v1.2.3");
        s.route("/owner/repo/releases/latest", redirect(&url));

        for notes in [
            "![alt](https://example.invalid/image.png)",
            "![alt][pic]\n\n[pic]: https://example.invalid/image.png",
            "![pic][]\n\n[pic]: https://example.invalid/image.png",
            "![pic]\n\n[pic]: https://example.invalid/image.png",
            "[![alt](//example.invalid/image.png)](https://example.invalid/)",
            "![alt](&#x68;ttps://example.invalid/image.png)",
            "<ImG\nSrC='https://example.invalid/image.png'>",
            "<picture><source srcset='//example.invalid/image.png'></picture>",
            "```mermaid\nflowchart LR\nA@{img: \"https://example.invalid/x\"}\n```",
            "~~~mermaid\nflowchart LR\nA --> B\n~~~",
        ] {
            s.route(NOTES_PATH, ok(notes.as_bytes()));
            s.route(SUMS_PATH, notes_sums(notes.as_bytes()));
            let release = checked_release(&up, &mut events).await;
            assert!(release.release_summary.is_empty(), "{notes:?}");
        }
    })
    .await;
}

#[tokio::test]
async fn check_release_notes_timeout() {
    for stalled in [NOTES_PATH, SUMS_PATH] {
        local(async {
            let s = Server::start().await;
            let (up, mut events) = spawn_test(&s);
            let url = s.url("/owner/repo/releases/tag/v1.2.3");
            s.route("/owner/repo/releases/latest", redirect(&url));
            let mut notes = ok(b"notes");
            notes.end = End::DelayedByte(Duration::from_secs(3), notes.bytes.pop().unwrap());
            s.route(NOTES_PATH, notes);
            s.route(
                stalled,
                Reply {
                    bytes: b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\n".to_vec(),
                    end: End::Hang,
                },
            );
            let id = up.check().expect("idle");
            tokio::time::timeout(Duration::from_secs(6), async {
                while !s
                    .requests
                    .borrow()
                    .iter()
                    .any(|head| head.contains(stalled))
                {
                    tokio::time::sleep(Duration::from_millis(1)).await;
                }
            })
            .await
            .expect("stalled request");
            // На контрольную сумму остаются две секунды из пяти, а не новый срок.
            let limit = if stalled == SUMS_PATH { 3 } else { 6 };
            tokio::time::pause();
            let Some(UpdateEvent::Checked { id: got, result }) =
                tokio::time::timeout(Duration::from_secs(limit), events.recv())
                    .await
                    .expect("notes timeout")
            else {
                panic!("no Checked");
            };
            tokio::time::resume();
            let release = result.expect("notes cannot block the update offer");
            assert_eq!(got, id);
            assert_eq!(release.version, "v1.2.3");
            assert_eq!(release.url, url);
            assert!(release.release_summary.is_empty());
        })
        .await;
    }
}

fn release(s: &Server, version: &str) -> Release {
    Release {
        version: version.into(),
        url: String::new(),
        release_summary: Default::default(),
        bin_url: s.url(&format!("/dl/{version}/pulsar-host.bin")),
        sums_url: s.url(&format!("/dl/{version}/SHA256SUMS")),
    }
}

struct Installed {
    result: Result<(), UpdateError>,
    progress: Vec<f32>,
}

fn render_install(result: Result<(), UpdateError>) -> Result<(), (String, bool)> {
    result.map_err(|e| (e.render(Language::En).to_string(), e.is_fatal()))
}

async fn install(
    up: &UpdaterHandle,
    events: &mut UnboundedReceiver<UpdateEvent>,
    r: Release,
    binary: &Path,
) -> Installed {
    let id = up.install(r, binary.to_path_buf()).expect("idle");
    let mut progress = Vec::new();
    loop {
        match events.recv().await {
            Some(UpdateEvent::Progress { id: got, value }) if got == id => progress.push(value),
            Some(UpdateEvent::Installed { id: got, result }) if got == id => {
                assert!(!up.busy());
                return Installed { result, progress };
            }
            other => panic!("{other:?}"),
        }
    }
}

/// The install tests exec freshly written files: a fork by a parallel test while one of them is
/// still open for writing would fail the exec with ETXTBSY.
static EXEC: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

#[tokio::test]
async fn install_swaps_binary_and_extras() {
    let _exec = EXEC.lock().await;
    local(async {
        let s = Server::start().await;
        let dir = TempDir::new();
        let binary = dir.join("pulsar");
        fs::write(&binary, script("v1.0.0")).expect("binary");
        let new = big_script("v9.9.9");
        let router = b"router image".to_vec();
        s.route("/dl/v9.9.9/pulsar-host.bin", ok(&new));
        // The assets of a release redirect to another host on GitHub.
        s.route("/dl/v9.9.9/zigbee-router.ybl", redirect("/cdn/router"));
        s.route("/cdn/router", ok(&router));
        s.route(
            "/dl/v9.9.9/SHA256SUMS",
            ok(format!(
                "{}  pulsar-host.bin\n{}  zigbee-router.ybl\n",
                sha256_hex(&new),
                sha256_hex(&router)
            )
            .as_bytes()),
        );
        let (up, mut events) = spawn_test(&s);
        up.add_extra_asset("zigbee-router.ybl", dir.join("zigbee-router.ybl"));
        // Not in this release (404): installed without it.
        up.add_extra_asset("zigbee-coordinator.ybl", dir.join("zigbee-coordinator.ybl"));
        let done = install(&up, &mut events, release(&s, "v9.9.9"), &binary).await;
        done.result.expect("installed");
        // got * 95 / total per read, each value once.
        assert!(done.progress.len() > 3, "{:?}", done.progress);
        assert_eq!(done.progress.last(), Some(&95.0));
        assert!(done.progress.windows(2).all(|w| w[0] < w[1]));
        assert_eq!(fs::read(&binary).expect("binary"), new);
        assert_eq!(
            fs::read(dir.join("pulsar.prev")).expect(".prev"),
            script("v1.0.0")
        );
        assert_eq!(
            fs::read(dir.join("zigbee-router.ybl")).expect("extra"),
            router
        );
        let mode = |name: &str| {
            fs::metadata(dir.join(name))
                .expect("metadata")
                .permissions()
                .mode()
                & 0o777
        };
        assert_eq!(
            (
                mode("pulsar"),
                mode("pulsar.prev"),
                mode("zigbee-router.ybl")
            ),
            (0o755, 0o755, 0o644)
        );
        assert_eq!(dir.names(), ["pulsar", "pulsar.prev", "zigbee-router.ybl"]);
        let heads = s.requests.borrow();
        assert!(
            heads
                .iter()
                .all(|h| h.contains("\r\nUser-Agent: pulsar/v1.0.0\r\n"))
        );
    })
    .await;
}

#[tokio::test]
async fn install_refuses_bad_releases() {
    let _exec = EXEC.lock().await;
    local(async {
        let s = Server::start().await;
        let dir = TempDir::new();
        let binary = dir.join("pulsar");
        let old = script("v1.0.0");
        fs::write(&binary, &old).expect("binary");
        let (up, mut events) = spawn_test(&s);
        up.add_extra_asset("zigbee-router.ybl", dir.join("zigbee-router.ybl"));
        let mut attempt = async |bin: Option<&[u8]>, sums: Option<String>, extra: Option<Reply>| {
            let v = "v9.9.9";
            let routes = [
                ("pulsar-host.bin", bin.map(ok)),
                ("SHA256SUMS", sums.map(|t| ok(t.as_bytes()))),
                ("zigbee-router.ybl", extra),
            ];
            for (name, reply) in routes {
                let reply = reply
                    .unwrap_or_else(|| raw("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"));
                s.route(&format!("/dl/{v}/{name}"), reply);
            }
            let done = install(&up, &mut events, release(&s, v), &binary).await;
            // Nothing changed, nothing left behind.
            assert_eq!(fs::read(&binary).expect("binary"), old);
            assert_eq!(dir.names(), ["pulsar"]);
            done.result.expect_err("rejected install")
        };
        let good = script("v9.9.9");
        let sum = |data: &[u8], name: &str| format!("{}  {name}\n", sha256_hex(data));
        let fatal = |err: UpdateError, text: &str| {
            assert!(err.is_fatal(), "{err:?}");
            assert_eq!(err.render(Language::En).to_string(), text);
        };

        fatal(attempt(None, None, None).await, "pulsar-host.bin: HTTP 404");
        fatal(
            attempt(Some(&good), None, None).await,
            "SHA256SUMS: HTTP 404",
        );
        fatal(
            attempt(Some(&good), Some(sum(&good, "pulsar-armhf.bin")), None).await,
            "SHA256SUMS lists no pulsar-host.bin",
        );
        fatal(
            attempt(Some(&good), Some(sum(b"other", "pulsar-host.bin")), None).await,
            "pulsar-host.bin: checksum mismatch",
        );
        let wrong = script("v1.0.0");
        fatal(
            attempt(Some(&wrong), Some(sum(&wrong, "pulsar-host.bin")), None).await,
            "pulsar-host.bin does not run here as v9.9.9 (reports 'pulsar v1.0.0')",
        );
        let silent = b"#!/bin/sh\nexit 3\n".to_vec();
        fatal(
            attempt(Some(&silent), Some(sum(&silent, "pulsar-host.bin")), None).await,
            "pulsar-host.bin does not run here as v9.9.9",
        );
        let sums = sum(&good, "pulsar-host.bin") + &sum(b"router", "zigbee-router.ybl");
        let checksum_error = attempt(Some(&good), Some(sums.clone()), Some(ok(b"tampered"))).await;
        assert_eq!(
            checksum_error.render(Language::Ru).to_string(),
            "zigbee-router.ybl: контрольная сумма не совпадает"
        );
        fatal(checksum_error, "zigbee-router.ybl: checksum mismatch");
        fatal(
            attempt(
                Some(&good),
                Some(sum(&good, "pulsar-host.bin")),
                Some(ok(b"router")),
            )
            .await,
            "SHA256SUMS lists no zigbee-router.ybl",
        );
        // Not the release's fault: worth retrying.
        let transport = attempt(
            Some(&good),
            Some(sums.clone()),
            Some(raw("HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\nshort")),
        )
        .await;
        assert!(!transport.is_fatal());
        assert_eq!(
            transport.render(Language::Ru).to_string(),
            "zigbee-router.ybl: Соединение закрыто во время чтения тела ответа"
        );
        assert_eq!(
            transport.render(Language::En).to_string(),
            "zigbee-router.ybl: connection closed in the body"
        );
        let busy = attempt(
            Some(&good),
            Some(sums),
            Some(raw("HTTP/1.1 503 Busy\r\nContent-Length: 0\r\n\r\n")),
        )
        .await;
        assert!(!busy.is_fatal());
        assert_eq!(
            busy.render(Language::En).to_string(),
            "zigbee-router.ybl: HTTP 503"
        );
    })
    .await;
}

#[tokio::test]
async fn install_reports_file_errors() {
    let _exec = EXEC.lock().await;
    local(async {
        let s = Server::start().await;
        let dir = TempDir::new();
        let good = script("v9.9.9");
        s.route("/dl/v9.9.9/pulsar-host.bin", ok(&good));
        s.route(
            "/dl/v9.9.9/SHA256SUMS",
            ok(format!("{}  pulsar-host.bin\n", sha256_hex(&good)).as_bytes()),
        );
        let (up, mut events) = spawn_test(&s);
        let missing = dir.join("nodir").join("pulsar");
        let done = install(&up, &mut events, release(&s, "v9.9.9"), &missing).await;
        let staged = dir.join("nodir").join("pulsar.new");
        assert_eq!(
            render_install(done.result),
            Err((
                format!(
                    "cannot write {}: No such file or directory",
                    staged.display()
                ),
                false
            ))
        );
        // The running binary is gone: no .prev, nothing replaced.
        let binary = dir.join("pulsar");
        let done = install(&up, &mut events, release(&s, "v9.9.9"), &binary).await;
        assert_eq!(
            render_install(done.result),
            Err((
                "cannot keep the current binary as .prev: No such file or directory".into(),
                false
            ))
        );
        assert_eq!(dir.names(), Vec::<String>::new());
    })
    .await;
}

#[tokio::test]
async fn dropping_the_handles_stops_a_download() {
    local(async {
        let s = Server::start().await;
        s.route(
            "/dl/v9.9.9/pulsar-host.bin",
            Reply {
                bytes: b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npartial".to_vec(),
                end: End::Hang,
            },
        );
        let (up, mut events) = spawn_test(&s);
        let id = up.install(release(&s, "v9.9.9"), PathBuf::from("/nonexistent/pulsar"));
        assert_eq!(id, Some(1));
        assert!(matches!(
            events.recv().await,
            Some(UpdateEvent::Progress { .. })
        ));
        drop(up);
        let start = Instant::now();
        assert!(pulsar_core::actors::join_all(Duration::from_secs(3)).await);
        assert!(start.elapsed() < Duration::from_secs(1));
        // The cancelled install reports nothing.
        assert!(events.recv().await.is_none());
    })
    .await;
}

/// Starts an install of `bin`, drops the handles once `ready` holds, then checks that the
/// install stopped without touching anything: no pulsar.new, no .prev, the binary as before, no
/// result event.
async fn cancel_after_download(
    bin: Vec<u8>,
    extra: Option<Reply>,
    ready: impl Fn(&Server, &TempDir) -> bool,
) {
    let s = Server::start().await;
    let dir = TempDir::new();
    let binary = dir.join("pulsar");
    let old = script("v1.0.0");
    fs::write(&binary, &old).expect("binary");
    s.route("/dl/v9.9.9/pulsar-host.bin", ok(&bin));
    let mut sums = format!("{}  pulsar-host.bin\n", sha256_hex(&bin));
    let (up, mut events) = spawn_test(&s);
    if let Some(extra) = extra {
        sums += &format!("{}  zigbee-router.ybl\n", sha256_hex(b"router"));
        s.route("/dl/v9.9.9/zigbee-router.ybl", extra);
        up.add_extra_asset("zigbee-router.ybl", dir.join("zigbee-router.ybl"));
    }
    s.route("/dl/v9.9.9/SHA256SUMS", ok(sums.as_bytes()));
    assert_eq!(up.install(release(&s, "v9.9.9"), binary.clone()), Some(1));
    let start = Instant::now();
    while !ready(&s, &dir) {
        assert!(
            start.elapsed() < Duration::from_secs(10),
            "{:?}",
            dir.names()
        );
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    drop(up);
    let cancelled = Instant::now();
    assert!(pulsar_core::actors::join_all(Duration::from_secs(3)).await);
    assert!(cancelled.elapsed() < Duration::from_secs(1));
    while let Some(ev) = events.recv().await {
        assert!(matches!(ev, UpdateEvent::Progress { .. }), "{ev:?}");
    }
    assert_eq!(dir.names(), ["pulsar"]);
    assert_eq!(fs::read(&binary).expect("binary"), old);
}

#[tokio::test]
async fn cancel_stops_install_during_version_run() {
    let _exec = EXEC.lock().await;
    // Answers --version only after 5 s: cancelled while it runs (pulsar.new is written then).
    let slow = b"#!/bin/sh\nsleep 5\necho 'pulsar v9.9.9'\n".to_vec();
    local(cancel_after_download(slow, None, |_, d| {
        d.names().contains(&"pulsar.new".to_owned())
    }))
    .await;
}

#[tokio::test]
async fn cancel_stops_install_before_swap() {
    let _exec = EXEC.lock().await;
    // The binary passes --version; the extra after it never finishes, so the cancel comes
    // between the checks and the swap.
    let hang = Reply {
        bytes: b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nro".to_vec(),
        end: End::Hang,
    };
    local(cancel_after_download(
        script("v9.9.9"),
        Some(hang),
        |s, _| {
            s.requests
                .borrow()
                .iter()
                .any(|h| h.starts_with("GET /dl/v9.9.9/zigbee-router.ybl "))
        },
    ))
    .await;
}
