//! Sendspin-плеер без демона, для tools/sendspin_server.py (запускать при остановленном сервисе
//! станции).
//! usage: sendspin_probe [port=18928] [name=pulsar-test] [seconds=120] [state_dir=/tmp/pulsar-test/sendspin]
//!
//! Запускает сервис и печатает его события (stdout; сервис пишет лог в stderr). Через 3 с после
//! подключения сервера один раз шлёт транспортную команду NEXT. На моделях с аппаратной громкостью
//! «Master Playback Volume» устройства на время прогона ограничивается raw 82 (0.2 по шкале Mixer,
//! см. AGENTS.md, «Безопасность станций») и затем восстанавливается; у Мини такого контрола нет, и
//! та же программная громкость 0.2 идёт через dmix-sink модели.
#![deny(unsafe_code)]
#![deny(unsafe_op_in_unsafe_fn)]

use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use pulsar_alsa::{Ctl, Pcm, Stream};
use pulsar_core::i18n::{init_from_env, language};
use pulsar_core::model::Model;
use pulsar_core::{MusicFrame, actors};
use pulsar_sendspin::{SendspinConfig, SendspinEvent, Transport};
use tokio::signal::unix::{SignalKind, signal};
use tokio::time::Instant;

#[path = "messages/sendspin_probe.rs"]
mod messages;

const MASTER: &str = "Master Playback Volume";
const MAX_RAW: i64 = 82;
const TRANSPORT_AFTER: Duration = Duration::from_secs(3);

struct Args {
    port: u16,
    name: String,
    seconds: u64,
    state_dir: PathBuf,
}

fn parse_args() -> Result<Args, String> {
    let a: Vec<String> = std::env::args().skip(1).collect();
    if a.len() > 4 || a.first().is_some_and(|s| s == "-h" || s == "--help") {
        return Err(messages::usage(language()).into());
    }
    let arg = |i: usize, default: &str| a.get(i).map_or(default, String::as_str).to_owned();
    Ok(Args {
        port: arg(0, "18928")
            .parse()
            .map_err(|e| messages::invalid_port(language(), e).to_string())?,
        name: arg(1, "pulsar-test"),
        seconds: arg(2, "120")
            .parse()
            .map_err(|e| messages::invalid_seconds(language(), e).to_string())?,
        state_dir: PathBuf::from(arg(3, "/tmp/pulsar-test/sendspin")),
    })
}

/// "Master Playback Volume" capped for the run, restored on drop.
struct VolumeCap {
    ctl: Ctl,
    orig: [i64; 2],
}

impl VolumeCap {
    /// Ok(None): no such control (the Mini's software volume), nothing to cap.
    fn apply(model: &Model) -> Result<Option<Self>, String> {
        if model.software_volume {
            println!("{}", messages::software_volume(language()));
            return Ok(None);
        }
        let ctl = match Ctl::open("hw:0") {
            Ok(ctl) => ctl,
            Err(e) => {
                println!(
                    "{}",
                    messages::control_open_failed(language(), pulsar_alsa::strerror(e))
                );
                return Ok(None);
            }
        };
        if !ctl.mixer_exists(MASTER) {
            // Однократное открытие PCM со softvol создаёт регулятор.
            drop(Pcm::open(model.master_pcm, Stream::Playback, true));
            if !ctl.mixer_exists(MASTER) {
                println!("{}", messages::control_missing(language(), MASTER));
                return Ok(None);
            }
        }
        let read = |i| {
            ctl.read_integer(MASTER, i).map_err(|e| {
                messages::control_read(language(), pulsar_alsa::strerror(e)).to_string()
            })
        };
        let orig = [read(0)?, read(1)?];
        let capped = orig.map(|v| v.min(MAX_RAW));
        ctl.write_integers(MASTER, &capped).map_err(|e| {
            messages::control_write(language(), pulsar_alsa::strerror(e)).to_string()
        })?;
        println!(
            "{}",
            messages::volume_cap(language(), orig[0], orig[1], capped[0], capped[1])
        );
        Ok(Some(Self { ctl, orig }))
    }
}

impl Drop for VolumeCap {
    fn drop(&mut self) {
        match self.ctl.write_integers(MASTER, &self.orig) {
            Ok(()) => println!(
                "{}",
                messages::volume_restored(language(), self.orig[0], self.orig[1])
            ),
            Err(e) => println!(
                "{}",
                messages::restore_failed(language(), pulsar_alsa::strerror(e))
            ),
        }
    }
}

#[derive(Default)]
struct Counts {
    starts: u32,
    ends: u32,
    volume: u32,
    mute: u32,
    music: u32,
    transport: Option<bool>,
}

fn main() -> ExitCode {
    init_from_env();
    pulsar_core::init_logger();
    pulsar_core::add_own_target(module_path!());
    let args = match parse_args() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::from(2);
        }
    };
    let Some(model) = pulsar_core::model::detect_model() else {
        return ExitCode::FAILURE;
    };
    pulsar_alsa::init(model);
    // As in the daemon (the player sets it): alsa-lib's own messages only at debug level.
    pulsar_alsa::quiet_error_handler();
    let cap = match VolumeCap::apply(model) {
        Ok(cap) => cap,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::FAILURE;
        }
    };
    let rt = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .max_blocking_threads(4)
        .build()
    {
        Ok(rt) => rt,
        Err(e) => {
            eprintln!("{}", messages::runtime(language(), e));
            return ExitCode::FAILURE;
        }
    };
    let local = tokio::task::LocalSet::new();
    let result = local.block_on(&rt, run(&args, model));
    local.block_on(&rt, actors::join_all(Duration::from_secs(3)));
    drop(local);
    rt.shutdown_timeout(Duration::from_secs(1));
    drop(cap);
    match result {
        Ok(c) => {
            let lang = language();
            println!(
                "{}",
                messages::summary(
                    lang,
                    c.starts,
                    c.ends,
                    c.volume,
                    c.mute,
                    c.music,
                    transport_result(lang, c.transport)
                )
            );
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}

fn transport_result(lang: pulsar_core::i18n::Language, outcome: Option<bool>) -> &'static str {
    match outcome {
        Some(true) => messages::sent(lang),
        Some(false) => messages::not_offered(lang),
        None => messages::not_tried(lang),
    }
}

async fn run(args: &Args, model: &'static Model) -> Result<Counts, String> {
    if let Some(parent) = args.state_dir.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|e| messages::create_state_dir(language(), parent.display(), e).to_string())?;
    }
    let cfg = SendspinConfig {
        name: args.name.clone(),
        product_name: "pulsar sendspin_probe".into(),
        manufacturer: "pulsar".into(),
        software_version: "probe".into(),
        mac: String::new(),
        state_dir: args.state_dir.clone(),
        model,
        port: args.port,
    };
    let volume = 0.2;
    let master = pulsar_core::volume::master_gain(model, volume);
    let (handle, mut events) = pulsar_sendspin::spawn(cfg, volume, false, master)?;
    let mut term = signal(SignalKind::terminate())
        .map_err(|e| messages::install_signal(language(), e).to_string())?;
    let mut int = signal(SignalKind::interrupt())
        .map_err(|e| messages::install_signal(language(), e).to_string())?;
    println!(
        "{}",
        messages::listening(language(), args.port, &args.name, args.seconds)
    );

    let t0 = Instant::now();
    let stamp = || t0.elapsed().as_secs_f64();
    let end = tokio::time::sleep(Duration::from_secs(args.seconds));
    tokio::pin!(end);
    let mut tick = tokio::time::interval(Duration::from_millis(100));
    let mut c = Counts::default();
    let mut connected = false;
    let mut connected_at: Option<Instant> = None;
    let (mut second, mut frames, mut beats) = (Instant::now(), 0u32, 0u32);
    let mut last_frame: Option<MusicFrame> = None;
    loop {
        tokio::select! {
            () = &mut end => break,
            _ = term.recv() => break,
            _ = int.recv() => break,
            ev = events.recv() => match ev {
                None => break,
                Some(SendspinEvent::Stream(order)) => {
                    let on = order.is_some();
                    if on { c.starts += 1 } else { c.ends += 1 }
                    let lang = language();
                    println!("{}", messages::stream(lang, stamp(), if on { messages::stream_start(lang) } else { messages::stream_end(lang) }, handle.streaming()));
                }
                Some(SendspinEvent::Volume(v)) => {
                    c.volume += 1;
                    println!("{}", messages::volume(language(), stamp(), v));
                }
                Some(SendspinEvent::Mute(m)) => {
                    c.mute += 1;
                    println!("{}", messages::mute(language(), stamp(), u8::from(m)));
                }
                Some(SendspinEvent::PairingCode(code)) => println!("{}", messages::pairing_code(language(), stamp(), &code)),
                Some(SendspinEvent::PairingWindow(open)) => {
                    let lang = language();
                    let ts = stamp();
                    println!("{}", messages::pairing_window(lang, ts, if open { messages::open(lang) } else { messages::closed(lang) }));
                }
                Some(SendspinEvent::Music(f)) => {
                    c.music += 1;
                    frames += 1;
                    beats += u32::from(f.beat);
                    last_frame = Some(f);
                }
            },
            _ = tick.tick() => {
                let now = handle.connected();
                if now != connected {
                    connected = now;
                    let lang = language();
                    println!("{}", messages::connection(lang, stamp(), if now { messages::connected(lang) } else { messages::disconnected(lang) }));
                    if now && connected_at.is_none() {
                        connected_at = Some(Instant::now());
                    }
                }
                if c.transport.is_none() && connected && connected_at.is_some_and(|t| t.elapsed() >= TRANSPORT_AFTER) {
                    let ok = handle.transport(Transport::Next);
                    c.transport = Some(ok);
                    let lang = language();
                    println!("{}", messages::transport_next(lang, stamp(), transport_result(lang, Some(ok))));
                }
                if second.elapsed() >= Duration::from_secs(1) {
                    if let Some(f) = last_frame.take() {
                        let bands: Vec<String> = f.bands.iter().map(|b| format!("{b:.2}")).collect();
                        println!("{}", messages::music(language(), stamp(), frames, beats, f.loudness, bands.join(" ")));
                    }
                    (second, frames, beats) = (Instant::now(), 0, 0);
                }
            }
        }
    }
    println!(
        "{}",
        messages::stopping(language(), stamp(), handle.streaming(), handle.connected())
    );
    Ok(c)
}
