//! pulsar: Home Assistant voice satellite for Yandex Stations (Midi, Lite 2, Mini 2, Mini).
//! usage: pulsar [--version | state_file]
#![deny(unsafe_code)]
#![deny(unsafe_op_in_unsafe_fn)]
#![deny(clippy::undocumented_unsafe_blocks)]

mod controller;
#[allow(unsafe_code)]
mod crash;
mod messages;
mod settings;
#[allow(unsafe_code)]
mod sys;
mod version;

use std::ffi::OsStr;
use std::io::Write as _;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use log::{error, info};
use pulsar_core::actors;
use pulsar_core::i18n::language;

use controller::Controller;
use version::VERSION;

const DEFAULT_STATE: &str = "/data/pulsar/state.conf";

// Teardown (Sendspin threads, GStreamer, ALSA) has hung before: give it a few seconds, then
// leave with the status main was about to return (0 = deliberate exit for supervise.sh).
const TEARDOWN_SECS: u64 = 5;

fn arm_teardown_watchdog(status: i32) {
    let spawned = std::thread::Builder::new()
        .name("teardown-wd".into())
        .spawn(move || {
            std::thread::sleep(Duration::from_secs(TEARDOWN_SECS));
            sys::write_stderr(messages::teardown_timeout(language()).as_bytes());
            sys::exit_now(status);
        });
    if let Err(e) = spawned {
        error!("{}", messages::teardown_watchdog(language(), e));
    }
}

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let arg = args.next();
    if arg.as_deref() == Some(OsStr::new("--speaker-check")) {
        if args.next().is_some() {
            return ExitCode::FAILURE;
        }
        return match pulsar_audio::speaker::Embedder::open_checked() {
            Ok(model) if writeln!(std::io::stdout(), "{}", model.space).is_ok() => {
                ExitCode::SUCCESS
            }
            Err(reason) => {
                let _ = writeln!(std::io::stderr(), "{reason}");
                ExitCode::FAILURE
            }
            _ => ExitCode::FAILURE,
        };
    }
    if arg.as_deref() == Some(OsStr::new("--version")) {
        if args.next().as_deref() == Some(OsStr::new("--supervisor-protocol"))
            && args.next().is_none()
        {
            return match writeln!(std::io::stdout(), "pulsar-bt-managed/1") {
                Ok(()) => ExitCode::SUCCESS,
                Err(_) => ExitCode::FAILURE,
            };
        }
        // println! would panic (abort) on a closed pipe.
        let _ = writeln!(std::io::stdout(), "pulsar {VERSION}");
        return ExitCode::SUCCESS;
    }
    // The controller persists its settings there.
    let state = arg.map_or_else(|| PathBuf::from(DEFAULT_STATE), PathBuf::from);
    sys::init_media_env();

    pulsar_core::init_logger();
    crash::install();
    let mut st = settings::Settings::default();
    st.load(&state);
    pulsar_core::i18n::set_language(st.language);
    let Some(model) = pulsar_core::model::detect_model() else {
        return ExitCode::from(1);
    };
    // Before the runtime, threads and any audio library: ALSA_CONFIG_PATH and libasound.
    pulsar_alsa::init(model);

    let rt = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .max_blocking_threads(4)
        .build()
    {
        Ok(rt) => rt,
        Err(e) => {
            error!("{}", messages::tokio_runtime(language(), e));
            return ExitCode::from(1);
        }
    };
    let local = tokio::task::LocalSet::new();
    let status = local.block_on(&rt, async {
        let mut ctl = match Controller::start(model, state, st).await {
            Ok(c) => c,
            Err(e) => {
                error!("{e}");
                arm_teardown_watchdog(1);
                return 1;
            }
        };
        info!(
            "{}",
            messages::daemon_running(language(), VERSION, model.model_name, model.codename)
        );
        ctl.run().await;
        arm_teardown_watchdog(0);
        // Nothing changes the settings after run: a change still pending is written once, here.
        // Inside the watchdog, so a hung fsync cannot keep the daemon from exiting (a write cut
        // short leaves the previous state.conf).
        ctl.flush_settings();
        // The services stop as their handles go (the front-end joins its threads here).
        drop(ctl);
        0
    });

    local.block_on(&rt, actors::join_all(Duration::from_secs(3)));
    {
        // Actors still running are dropped inside the runtime, which their resources belong to.
        let _rt = rt.enter();
        drop(local);
    }
    // A plain drop would wait for spawn_blocking work without limit.
    rt.shutdown_timeout(Duration::from_secs(1));
    ExitCode::from(status)
}
