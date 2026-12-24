use super::{
    Embedder, EnrollNote, EnrollSound, EnrollView, Match, Mode,
    enroll::{Enrollment, Offer},
    gallery::{Gallery, Result},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::sync::{
    Arc,
    atomic::{AtomicBool, AtomicU8, AtomicU64, AtomicUsize, Ordering::Relaxed},
    mpsc::{Receiver, Sender, channel},
};
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};

#[derive(Clone, Copy)]
pub struct Ticket {
    pub client: u64,
    pub call_id: u32,
    pub encrypted: bool,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum Operation {
    Status {
        offset: usize,
    },
    Current {
        context: String,
    },
    QuestionOpen {
        token: String,
    },
    QuestionCancel {
        token: String,
    },
    VerifyOpen {
        token: String,
    },
    VerifyResult {
        token: String,
    },
    Begin {
        name: String,
        replace_id: Option<String>,
        replace_revision: Option<u64>,
        session: String,
    },
    SampleOpen {
        token: String,
        session: String,
        attempt: u64,
    },
    SampleResult {
        token: String,
        session: String,
        attempt: u64,
        accept: bool,
    },
    Cancel {
        session: String,
    },
    Rename {
        id: String,
        revision: u64,
        name: String,
    },
    Forget {
        id: String,
        revision: u64,
    },
    Drop {
        id: String,
        revision: u64,
    },
    Export {
        id: String,
        revision: u64,
    },
    Import {
        space: String,
        id: String,
        revision: u64,
        name: String,
        embedding: Vec<f32>,
    },
}

pub enum SpeakerEvent {
    Identified {
        seq: u64,
        found: Option<Match>,
    },
    VerificationOverflow {
        seq: u64,
    },
    Gallery,
    Reply(Ticket, Result<Value>),
    Started {
        ticket: Ticket,
        generation: u64,
        result: Result<EnrollView>,
    },
    SampleOverflow {
        generation: u64,
        attempt: u64,
    },
    Sample {
        generation: u64,
        attempt: u64,
        view: EnrollView,
    },
}

#[derive(Default)]
struct Shared {
    queued: AtomicUsize,
    populated: AtomicBool,
    active: AtomicU64,
    stopping: AtomicBool,
}

// Контроллер может отменить запись даже во время расчёта или подготовки файла.
#[derive(Default)]
struct CommitGate(AtomicU8);

impl CommitGate {
    const OPEN: u8 = 0;
    const CANCELLED: u8 = 1;
    const FINISHING: u8 = 2;

    fn cancel(&self) -> bool {
        self.0
            .compare_exchange(Self::OPEN, Self::CANCELLED, Relaxed, Relaxed)
            .is_ok()
    }

    fn finish(&self) -> bool {
        self.0
            .compare_exchange(Self::OPEN, Self::FINISHING, Relaxed, Relaxed)
            != Err(Self::CANCELLED)
    }
}

#[derive(Clone, Copy)]
enum CaptureKind {
    Identity,
    Verification,
    Sample { generation: u64, attempt: u64 },
}

enum Cmd {
    Begin(u64, CaptureKind),
    Audio(Vec<i16>),
    Vad,
    End(u64),
    FinishSample {
        seq: u64,
        accept: bool,
    },
    Abort(u64),
    Overflow(u64),
    Request(Ticket, Operation),
    Enroll {
        ticket: Ticket,
        generation: u64,
        name: String,
        replace: Option<(String, u64)>,
        gate: Arc<CommitGate>,
    },
    Cancel(u64),
}

pub struct SpeakerHandle {
    tx: Sender<Cmd>,
    shared: Arc<Shared>,
    seq: u64,
    capturing: bool,
    recording: Option<(u64, Arc<CommitGate>)>,
}
impl Drop for SpeakerHandle {
    fn drop(&mut self) {
        if let Some((_, gate)) = &self.recording {
            gate.cancel();
        }
        self.shared.stopping.store(true, Relaxed);
        // Закрытие tx разбудит поток, если в очереди больше нет команд.
    }
}

impl SpeakerHandle {
    fn send(&self, c: Cmd) {
        let _ = self.tx.send(c);
    }
    pub fn begin(&mut self, sample: Option<(u64, u64)>) -> u64 {
        self.begin_capture(
            sample.map_or(CaptureKind::Identity, |(generation, attempt)| {
                CaptureKind::Sample {
                    generation,
                    attempt,
                }
            }),
        )
    }
    pub fn begin_verification(&mut self) -> u64 {
        self.begin_capture(CaptureKind::Verification)
    }
    fn begin_capture(&mut self, kind: CaptureKind) -> u64 {
        self.seq += 1;
        self.shared.active.store(self.seq, Relaxed);
        self.capturing =
            matches!(kind, CaptureKind::Sample { .. }) || self.shared.populated.load(Relaxed);
        self.send(Cmd::Begin(self.seq, kind));
        self.seq
    }
    pub fn audio(&mut self, pcm: &[i16]) {
        if !self.capturing || pcm.is_empty() {
            return;
        }
        // Квота только на звук: отмена и границы фраз не могут потеряться за PCM.
        if self
            .shared
            .queued
            .try_update(Relaxed, Relaxed, |n| {
                n.checked_add(pcm.len()).filter(|&n| n <= 16000)
            })
            .is_err()
        {
            self.capturing = false;
            self.send(Cmd::Overflow(self.shared.active.load(Relaxed)));
            return;
        }
        self.send(Cmd::Audio(pcm.to_vec()));
    }
    pub fn speech_start(&self) {
        self.send(Cmd::Vad);
    }
    pub fn end(&mut self) {
        self.capturing = false;
        self.send(Cmd::End(self.shared.active.load(Relaxed)));
    }
    pub fn finish_sample(&mut self, seq: u64, accept: bool) {
        if self.shared.active.load(Relaxed) == seq {
            self.capturing = false;
            self.send(Cmd::FinishSample { seq, accept });
        }
    }
    pub fn abort(&mut self) {
        let seq = self.shared.active.swap(0, Relaxed);
        self.capturing = false;
        if seq != 0 {
            self.send(Cmd::Abort(seq));
        }
    }
    pub fn enroll(
        &mut self,
        ticket: Ticket,
        name: String,
        replace: Option<(String, u64)>,
        session: String,
    ) -> Result<(String, u64)> {
        if !valid_session(&session) {
            return Err("invalid");
        }
        // Внутреннее поколение не зависит от переданного клиентом ID.
        self.seq += 1;
        let generation = self.seq;
        let gate = Arc::<CommitGate>::default();
        self.recording = Some((generation, gate.clone()));
        self.send(Cmd::Enroll {
            ticket,
            generation,
            name,
            replace,
            gate,
        });
        Ok((session, generation))
    }
    pub fn cancel(&mut self, generation: u64) -> bool {
        let Some((current, gate)) = &self.recording else {
            return false;
        };
        if *current != generation || !gate.cancel() {
            return false;
        }
        self.recording = None;
        self.abort();
        self.send(Cmd::Cancel(generation));
        true
    }
    pub fn request(&self, ticket: Ticket, op: Operation) {
        self.send(Cmd::Request(ticket, op));
    }
}

fn valid_session(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

pub async fn spawn(
    store: PathBuf,
    space: String,
) -> Result<
    (
        SpeakerHandle,
        UnboundedReceiver<SpeakerEvent>,
        impl Future<Output = ()>,
    ),
    String,
> {
    let (tx, rx) = channel();
    let (ev_tx, ev_rx) = unbounded_channel();
    let (ready, started) = tokio::sync::oneshot::channel();
    let (done, stopped) = tokio::sync::oneshot::channel::<()>();
    let shared = Arc::<Shared>::default();
    let state = shared.clone();
    let thread = std::thread::Builder::new()
        .name("speaker".into())
        .spawn(move || {
            let _done = done;
            let mut embedder = match Embedder::open_checked() {
                Ok(e) if e.space == space => e,
                Ok(_) => {
                    let _ = ready.send(Err("space changed".to_string()));
                    return;
                }
                Err(e) => {
                    let _ = ready.send(Err(e));
                    return;
                }
            };
            let gallery = Gallery::load(&store, &space);
            state
                .populated
                .store(gallery.as_ref().is_ok_and(|g| !g.is_empty()), Relaxed);
            if ready.send(Ok(())).is_ok() {
                worker(&store, rx, &ev_tx, gallery, &state, |pcm, mode| {
                    embedder.extract(pcm, mode).ok().flatten()
                });
            }
        })
        .map_err(|e| e.to_string())?;
    // При тайм-ауте запуска не ждём чужой инициализатор: закрытый started не даст
    // потоку принимать команды, если он вернётся.
    started.await.map_err(|e| e.to_string())??;
    Ok((
        SpeakerHandle {
            tx,
            shared,
            seq: 0,
            capturing: false,
            recording: None,
        },
        ev_rx,
        async move {
            let _ = stopped.await;
            // Регистратор ждёт под общим watchdog; join не блокирует поток акторов.
            let _ = tokio::task::spawn_blocking(move || thread.join()).await;
        },
    ))
}

// В отличие от таймера бездействия, этот предел не сбрасывается при несовпадении голосов.
const MAX_ATTEMPTS: u64 = 12;

struct Recording {
    generation: u64,
    attempt: u64,
    replace: Option<(String, u64)>,
    voice: Enrollment,
    gate: Arc<CommitGate>,
}
impl Recording {
    fn sample(
        &mut self,
        g: &mut Gallery,
        path: &Path,
        embedding: Option<Vec<f32>>,
    ) -> Option<EnrollView> {
        use EnrollNote as N;
        let attempt = self.attempt;
        self.attempt += 1;
        let (note, sound) = match embedding {
            None => (N::TooShort, EnrollSound::Rejected),
            Some(v) => match self.voice.offer(v) {
                Offer::Done => {
                    let saved = self.voice.center().is_some_and(|v| {
                        let replace = self.replace.as_ref().map(|(id, rev)| (id.as_str(), *rev));
                        g.record_if(path, &self.voice.name, replace, v, || self.gate.finish())
                            .is_ok()
                    });
                    // Ошибка до rename тоже завершает запись, если отмена ещё не принята.
                    if !self.gate.finish() {
                        return None;
                    }
                    return Some(EnrollView {
                        active: None,
                        note: if saved {
                            N::Saved(self.voice.name.clone())
                        } else {
                            N::SaveFailed
                        },
                        sound: Some(if saved {
                            EnrollSound::Saved
                        } else {
                            EnrollSound::Rejected
                        }),
                    });
                }
                Offer::Accepted => {
                    let similar = self.voice.samples.last().is_some_and(|v| {
                        g.resembles_other(v, self.replace.as_ref().map(|(id, _)| id.as_str()))
                    });
                    (
                        if similar { N::Similar } else { N::None },
                        EnrollSound::Accepted,
                    )
                }
                Offer::Restarted => (N::Restarted, EnrollSound::Rejected),
                Offer::Rejected(_) => (N::Rejected, EnrollSound::Rejected),
            },
        };
        if attempt >= MAX_ATTEMPTS {
            return self.gate.finish().then_some(EnrollView {
                active: None,
                note: N::Limit,
                sound: Some(EnrollSound::Rejected),
            });
        }
        Some(EnrollView {
            active: Some((self.voice.name.clone(), self.voice.done())),
            note,
            sound: Some(sound),
        })
    }
}

struct Capture {
    seq: u64,
    kind: CaptureKind,
    pcm: Vec<i16>,
    start: Option<usize>,
    invalid: bool,
}
impl Capture {
    fn new(seq: u64, kind: CaptureKind) -> Self {
        Self {
            seq,
            start: None,
            kind,
            pcm: Vec::new(),
            invalid: false,
        }
    }

    fn audio(&mut self, pcm: &[i16]) -> Option<SpeakerEvent> {
        if self.invalid {
            return None;
        }
        if self.pcm.len() + pcm.len() > 30 * 16000 {
            return self.overflow();
        }
        self.pcm.extend_from_slice(pcm);
        None
    }

    fn overflow(&mut self) -> Option<SpeakerEvent> {
        if std::mem::replace(&mut self.invalid, true) {
            return None;
        }
        self.pcm = Vec::new();
        match self.kind {
            CaptureKind::Sample {
                generation,
                attempt,
            } => Some(SpeakerEvent::SampleOverflow {
                generation,
                attempt,
            }),
            CaptureKind::Verification => Some(SpeakerEvent::VerificationOverflow { seq: self.seq }),
            CaptureKind::Identity => None,
        }
    }

    fn vad(&mut self) {
        self.start
            .get_or_insert(self.pcm.len().saturating_sub(9600));
    }
    fn speech(&self) -> Option<&[i16]> {
        if self.invalid {
            return None;
        }
        // Assist может завершить STT без VAD_START. Для вопроса тогда берём
        // звук с открытия микрофона после сигнала. Для обычной команды — нет.
        let start = self
            .start
            .or_else(|| (!matches!(self.kind, CaptureKind::Identity)).then_some(0))?;
        self.pcm.get(start..).filter(|pcm| !pcm.is_empty())
    }
}

fn execute(
    g: &mut Gallery,
    path: &Path,
    op: Operation,
    encrypted: bool,
    busy: bool,
) -> Result<Value> {
    match op {
        Operation::Status { offset } => return g.status(offset),
        Operation::Import { .. } | Operation::Export { .. } if !encrypted => {
            return Err("encryption_required");
        }
        Operation::Export { id, revision } => return g.export(&id, revision),
        _ if busy => return Err("busy"),
        Operation::Import {
            space,
            id,
            name,
            revision,
            embedding,
        } => g.import(path, &space, id, name, revision, embedding)?,
        Operation::Rename { id, revision, name } => g.rename(path, &id, revision, name)?,
        Operation::Forget { id, revision } => g.remove(path, &id, revision, true)?,
        Operation::Drop { id, revision } => g.remove(path, &id, revision, false)?,
        _ => return Err("invalid"),
    }
    Ok(json!({}))
}

fn worker(
    store: &Path,
    rx: Receiver<Cmd>,
    tx: &UnboundedSender<SpeakerEvent>,
    mut gallery: Result<Gallery>,
    shared: &Shared,
    mut embed: impl FnMut(&[i16], Mode) -> Option<(Vec<f32>, usize)>,
) {
    let mut recording: Option<Recording> = None;
    let mut capture: Option<Capture> = None;
    let publish = |gallery: &Result<Gallery>| {
        shared
            .populated
            .store(gallery.as_ref().is_ok_and(|g| !g.is_empty()), Relaxed);
        let _ = tx.send(SpeakerEvent::Gallery);
    };
    publish(&gallery);
    for cmd in rx {
        if shared.stopping.load(Relaxed) {
            break;
        }
        match cmd {
            Cmd::Begin(seq, kind) => {
                capture = Some(Capture::new(seq, kind));
            }
            Cmd::Audio(pcm) => {
                shared.queued.fetch_sub(pcm.len(), Relaxed);
                if let Some(c) = &mut capture
                    && let Some(event) = c.audio(&pcm)
                {
                    let _ = tx.send(event);
                }
            }
            Cmd::Abort(seq) => {
                if capture.as_ref().is_some_and(|c| c.seq == seq) {
                    capture = None;
                }
            }
            Cmd::Overflow(seq) => {
                if let Some(c) = capture.as_mut().filter(|c| c.seq == seq)
                    && let Some(event) = c.overflow()
                {
                    let _ = tx.send(event);
                }
            }
            Cmd::Vad => {
                if let Some(c) = &mut capture {
                    c.vad();
                }
            }
            Cmd::End(seq) => {
                let current = || shared.active.load(Relaxed) == seq;
                if !current()
                    || !capture.as_ref().is_some_and(|c| {
                        c.seq == seq && !matches!(c.kind, CaptureKind::Sample { .. })
                    })
                {
                    continue;
                }
                let c = capture.take().unwrap();
                let mode = match c.kind {
                    CaptureKind::Identity => Mode::Command,
                    CaptureKind::Verification => Mode::Reference,
                    CaptureKind::Sample { .. } => unreachable!(),
                };
                let emb = c.speech().and_then(|pcm| embed(pcm, mode));
                if current() {
                    let found = emb.and_then(|(v, frames)| {
                        gallery.as_ref().ok()?.identify(&v, mode.threshold(frames))
                    });
                    let _ = tx.send(SpeakerEvent::Identified { seq, found });
                }
            }
            Cmd::FinishSample { seq, accept } => {
                let current = || shared.active.load(Relaxed) == seq;
                let Some(CaptureKind::Sample {
                    generation,
                    attempt,
                }) = capture
                    .as_ref()
                    .filter(|c| c.seq == seq && !c.invalid && current())
                    .map(|c| c.kind)
                else {
                    continue;
                };
                let (Some(r), Ok(g)) = (&mut recording, &mut gallery) else {
                    continue;
                };
                if r.generation != generation || r.attempt != attempt {
                    continue;
                }
                let c = capture.take().unwrap();
                let emb = if accept {
                    c.speech()
                        .and_then(|pcm| embed(pcm, Mode::Reference))
                        .map(|(v, _)| v)
                } else {
                    None
                };
                if !current() {
                    continue;
                }
                let Some(view) = r.sample(g, store, emb) else {
                    recording = None;
                    continue;
                };
                if view.active.is_none() {
                    recording = None;
                    if matches!(view.note, EnrollNote::Saved(_)) {
                        publish(&gallery);
                    }
                }
                let _ = tx.send(SpeakerEvent::Sample {
                    generation,
                    attempt,
                    view,
                });
            }
            Cmd::Enroll {
                ticket,
                generation,
                name,
                replace,
                gate,
            } => {
                let result = gallery
                    .as_ref()
                    .map_err(|e| *e)
                    .and_then(|g| {
                        g.validate_start(
                            &name,
                            replace.as_ref().map(|(id, rev)| (id.as_str(), *rev)),
                        )
                    })
                    .map(|_| {
                        recording = Some(Recording {
                            generation,
                            attempt: 1,
                            replace,
                            voice: Enrollment::new(name.clone()),
                            gate,
                        });
                        EnrollView {
                            active: Some((name, 0)),
                            note: EnrollNote::None,
                            sound: None,
                        }
                    });
                let _ = tx.send(SpeakerEvent::Started {
                    ticket,
                    generation,
                    result,
                });
            }
            Cmd::Cancel(generation) => {
                if recording
                    .as_ref()
                    .is_some_and(|r| r.generation == generation)
                {
                    recording = None;
                }
            }
            Cmd::Request(ticket, op) => {
                let change = !matches!(op, Operation::Status { .. } | Operation::Export { .. });
                let result = gallery
                    .as_mut()
                    .map_err(|e| *e)
                    .and_then(|g| execute(g, store, op, ticket.encrypted, recording.is_some()));
                if change && result.is_ok() {
                    capture = None;
                    publish(&gallery);
                }
                let _ = tx.send(SpeakerEvent::Reply(ticket, result));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::speaker::gallery;
    use std::time::Duration;

    const EVENT_LIMIT: Duration = Duration::from_secs(3);

    fn events_with_deadline(
        mut out: UnboundedReceiver<SpeakerEvent>,
    ) -> impl FnMut(&str) -> SpeakerEvent {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_time()
            .build()
            .unwrap();
        move |expected| {
            rt.block_on(async { tokio::time::timeout(EVENT_LIMIT, out.recv()).await })
                .unwrap_or_else(|_| panic!("timed out waiting for {expected}"))
                .unwrap_or_else(|| panic!("worker stopped before {expected}"))
        }
    }

    const SESSION: &str = "0123456789abcdef0123456789abcdef";
    const TICKET: Ticket = Ticket {
        client: 1,
        call_id: 2,
        encrypted: true,
    };

    #[test]
    fn questions_fall_back_to_the_opening_but_vad_trims_the_lead() {
        let pcm = vec![1; 20_000];
        let mut identification = Capture::new(1, CaptureKind::Identity);
        let _ = identification.audio(&pcm);
        assert!(identification.speech().is_none());

        let mut sample = Capture::new(
            2,
            CaptureKind::Sample {
                generation: 1,
                attempt: 1,
            },
        );
        let mut verification = Capture::new(3, CaptureKind::Verification);
        for capture in [&mut sample, &mut verification] {
            let _ = capture.audio(&pcm);
            assert_eq!(capture.speech().unwrap(), pcm.as_slice());
        }
        for capture in [&mut identification, &mut sample, &mut verification] {
            capture.vad();
            let _ = capture.audio(&[2; 42]);
            capture.vad();
            let speech = capture.speech().unwrap();
            assert_eq!(&speech[..9600], &pcm[..9600]);
            assert_eq!(&speech[9600..], &[2; 42]);
        }
    }

    #[test]
    fn sample_pcm_overflow_invalidates_the_entire_buffer_once() {
        let mut capture = Capture::new(
            3,
            CaptureKind::Sample {
                generation: 1,
                attempt: 2,
            },
        );
        let pcm = vec![1; 16_000];
        for _ in 0..30 {
            assert!(capture.audio(&pcm).is_none());
        }
        assert!(matches!(
            capture.audio(&[2]),
            Some(SpeakerEvent::SampleOverflow {
                generation: 1,
                attempt: 2
            })
        ));
        assert!(capture.audio(&pcm).is_none());
        assert!(capture.speech().is_none());
    }

    fn handle() -> (SpeakerHandle, Receiver<Cmd>) {
        let (tx, rx) = channel();
        (
            SpeakerHandle {
                tx,
                shared: Arc::default(),
                seq: 0,
                capturing: false,
                recording: None,
            },
            rx,
        )
    }

    fn begin_test(
        h: &mut SpeakerHandle,
        rx: &Receiver<Cmd>,
        id: String,
        revision: u64,
    ) -> Recording {
        let (_, generation) = h
            .enroll(TICKET, "A".into(), Some((id, revision)), SESSION.into())
            .unwrap();
        let Cmd::Enroll {
            gate,
            name,
            replace,
            ..
        } = rx.recv().unwrap()
        else {
            panic!("expected enrollment");
        };
        Recording {
            generation,
            attempt: 1,
            replace,
            voice: Enrollment::new(name),
            gate,
        }
    }

    #[test]
    fn cancellation_and_fifth_sample_preserve_the_winning_result() {
        let dir = std::env::temp_dir().join(gallery::new_id().unwrap());
        std::fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "space").unwrap();
        g.record_if(&path, "A", None, vec![1.; 512], || true)
            .unwrap();
        let id = g
            .identify(&vec![1. / 512_f32.sqrt(); 512], 0.75)
            .unwrap()
            .id;
        let before = std::fs::read(&path).unwrap();

        for cancel_first in [true, false] {
            let (mut handle, rx) = handle();
            let mut r = begin_test(&mut handle, &rx, id.clone(), 1);
            for samples in 1..=4 {
                let view = r.sample(&mut g, &path, Some(vec![1.; 512])).unwrap();
                assert_eq!(view.active, Some(("A".into(), samples)));
            }
            if cancel_first {
                assert!(handle.cancel(r.generation));
            }
            // FinishSample мог уже попасть к воркеру; решает отмена у границы rename.
            let result = r.sample(&mut g, &path, Some(vec![1.; 512]));
            let disk = Gallery::load(&path, "space").unwrap();
            if cancel_first {
                assert!(result.is_none());
                assert_eq!(std::fs::read(&path).unwrap(), before);
                assert!(disk.export(&id, 1).is_ok());
                assert!(g.export(&id, 1).is_ok());
            } else {
                // Итог ещё не доставлен контроллеру, тем более не сыгран сигнал.
                assert!(!handle.cancel(r.generation));
                assert_eq!(result.unwrap().note, EnrollNote::Saved("A".into()));
                assert!(disk.export(&id, 2).is_ok());
                assert!(g.export(&id, 2).is_ok());
            }
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn restarts_count_toward_limit_but_twelfth_sample_can_still_commit() {
        let dir = std::env::temp_dir().join(gallery::new_id().unwrap());
        std::fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "space").unwrap();
        let sample = |index| {
            let mut v = vec![0.; 512];
            v[index] = 1.;
            v
        };
        g.record_if(&path, "A", None, sample(0), || true).unwrap();
        let id = g.identify(&sample(0), 0.75).unwrap().id;
        let before = std::fs::read(&path).unwrap();

        for success in [false, true] {
            let (mut h, rx) = handle();
            let mut r = begin_test(&mut h, &rx, id.clone(), 1);
            for i in [1, 2, 2, 2, 1, 2, 2, 1, 2, 1, 1] {
                let result = r.sample(&mut g, &path, Some(sample(i))).unwrap();
                assert!(result.active.is_some());
            }
            let last = r.sample(&mut g, &path, success.then(|| sample(1))).unwrap();
            assert!(last.active.is_none());
            assert!(!h.cancel(r.generation));
            let disk = Gallery::load(&path, "space").unwrap();
            if success {
                assert_eq!(last.note, EnrollNote::Saved("A".into()));
                assert!(disk.export(&id, 2).is_ok());
            } else {
                assert_eq!(last.note, EnrollNote::Limit);
                assert_eq!(std::fs::read(&path).unwrap(), before);
                assert!(disk.export(&id, 1).is_ok());
            }
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn sample_rpc_requires_attempt_and_decision() {
        assert!(matches!(
            serde_json::from_value::<Operation>(json!({
                "op": "sample_open", "token": "a", "session": SESSION, "attempt": 2,
            })),
            Ok(Operation::SampleOpen { attempt: 2, .. })
        ));
        assert!(matches!(
            serde_json::from_value::<Operation>(json!({
                "op": "sample_result", "token": "a", "session": SESSION, "attempt": 2, "accept": false,
            })),
            Ok(Operation::SampleResult {
                attempt: 2,
                accept: false,
                ..
            })
        ));
        for bad in [
            json!({"op": "status"}),
            json!({"op": "begin", "name": "A"}),
            json!({"op": "sample_open", "token": "a", "session": SESSION}),
            json!({"op": "sample_result", "token": "a", "session": SESSION, "attempt": 2}),
            json!({"op": "verify_open"}),
            json!({"op": "verify_result", "token": "a", "profile_id": "injected"}),
        ] {
            assert!(serde_json::from_value::<Operation>(bad).is_err());
        }
    }

    #[test]
    fn verification_identifies_the_fresh_voice_without_vad_or_gallery_changes() {
        let dir = std::env::temp_dir().join(gallery::new_id().unwrap());
        std::fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "space").unwrap();
        let embedding = |index: usize| {
            let mut v = vec![0.; gallery::EMBEDDING_DIM];
            v[index] = 1.;
            v
        };
        g.record_if(&path, "A", None, embedding(0), || true)
            .unwrap();
        g.record_if(&path, "B", None, embedding(1), || true)
            .unwrap();
        let first = g.identify(&embedding(0), 0.75).unwrap().id;
        let second = g.identify(&embedding(1), 0.75).unwrap().id;
        g.rename(&path, &first, 1, "Eva".into()).unwrap();
        let before = std::fs::read(&path).unwrap();
        std::thread::scope(|scope| {
            let (mut h, rx) = handle();
            let shared = h.shared.clone();
            let (events, mut out) = unbounded_channel();
            let (entered, wait_for_embedding) = channel();
            let (release, wait_for_abort) = channel();
            let path = &path;
            scope.spawn(move || {
                worker(path, rx, &events, Ok(g), &shared, |pcm, _| match pcm[0] {
                    1 => Some((embedding(0), 40)),
                    2 => Some((embedding(1), 40)),
                    3 => Some((embedding(2), 40)),
                    5 => {
                        entered.send(()).unwrap();
                        wait_for_abort.recv().ok()?;
                        Some((embedding(0), 40))
                    }
                    _ => None,
                });
            });
            assert!(matches!(out.blocking_recv(), Some(SpeakerEvent::Gallery)));

            let mut previous = 0;
            for (verify, audio, expected) in [
                (false, 1, None),
                (
                    true,
                    1,
                    Some(Match {
                        id: first,
                        name: "Eva".into(),
                        revision: 2,
                    }),
                ),
                (
                    true,
                    2,
                    Some(Match {
                        id: second,
                        name: "B".into(),
                        revision: 1,
                    }),
                ),
                (true, 3, None),
                (true, 4, None),
            ] {
                let seq = if verify {
                    h.begin_verification()
                } else {
                    h.begin(None)
                };
                assert!(seq > previous);
                previous = seq;
                h.audio(&[audio; 10_000]);
                h.end();
                h.request(TICKET, Operation::Status { offset: 0 });
                let Some(SpeakerEvent::Identified { seq: actual, found }) = out.blocking_recv()
                else {
                    panic!("capture should be identified before handling the next request");
                };
                assert_eq!(actual, seq);
                assert_eq!(found, expected);
                assert!(matches!(
                    out.blocking_recv(),
                    Some(SpeakerEvent::Reply(_, Ok(_)))
                ));
            }

            h.begin_verification();
            h.audio(&[5; 10_000]);
            h.end();
            wait_for_embedding
                .recv_timeout(std::time::Duration::from_secs(3))
                .unwrap();
            h.abort();
            release.send(()).unwrap();
            h.request(TICKET, Operation::Status { offset: 0 });
            assert!(matches!(
                out.blocking_recv(),
                Some(SpeakerEvent::Reply(_, Ok(_)))
            ));
        });
        assert_eq!(std::fs::read(&path).unwrap(), before);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn session_is_required_and_internal_generation_is_not_reused() {
        let (mut h, _rx) = handle();
        for invalid in ["", &SESSION.to_uppercase()] {
            assert_eq!(
                h.enroll(TICKET, "A".into(), None, invalid.into()),
                Err("invalid")
            );
        }
        let (_, first) = h.enroll(TICKET, "A".into(), None, SESSION.into()).unwrap();
        assert!(h.cancel(first));
        let (_, next) = h.enroll(TICKET, "A".into(), None, SESSION.into()).unwrap();
        assert!(!h.cancel(first));
        assert!(h.cancel(next));
    }

    #[test]
    fn only_matching_finish_sample_applies_and_rejections_skip_embedding() {
        let dir = std::env::temp_dir().join(gallery::new_id().unwrap());
        std::fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let g = Gallery::load(&path, "space").unwrap();
        std::thread::scope(|scope| {
            let (mut h, rx) = handle();
            let shared = h.shared.clone();
            let (events, mut out) = unbounded_channel();
            let path = &path;
            scope.spawn(move || {
                worker(path, rx, &events, Ok(g), &shared, |pcm, _| {
                    assert_ne!(pcm.first(), Some(&-1));
                    (pcm.len() >= 10_000).then(|| (vec![1.; 512], 40))
                });
            });
            assert!(matches!(out.blocking_recv(), Some(SpeakerEvent::Gallery)));
            let (_, generation) = h.enroll(TICKET, "A".into(), None, SESSION.into()).unwrap();
            assert!(matches!(
                out.blocking_recv(),
                Some(SpeakerEvent::Started { result: Ok(_), .. })
            ));

            let mut prev_seq = 0;
            for (i, (pcm, accept)) in [
                (vec![-1; 10_000], false),
                (vec![], true),
                (vec![1; 200], true),
                (vec![1; 10_000], true),
            ]
            .into_iter()
            .enumerate()
            {
                let attempt = i as u64 + 1;
                let seq = h.begin(Some((generation, attempt)));
                h.audio(&pcm);
                h.send(Cmd::End(seq)); // Даже End с верным seq не завершает образец.
                h.send(Cmd::Abort(prev_seq));
                h.send(Cmd::FinishSample {
                    seq: prev_seq,
                    accept: true,
                });
                h.finish_sample(seq, accept);
                h.finish_sample(seq, !accept);
                let Some(SpeakerEvent::Sample {
                    attempt: finished,
                    view,
                    ..
                }) = out.blocking_recv()
                else {
                    panic!("expected one sample result");
                };
                assert_eq!(finished, attempt);
                let last = attempt == 4;
                assert_eq!(view.active, Some(("A".into(), u32::from(last))));
                assert_eq!(
                    view.note,
                    if last {
                        EnrollNote::None
                    } else {
                        EnrollNote::TooShort
                    }
                );
                prev_seq = seq;
            }

            // Принятие уже буферизованного звука не должно обходить переполнение.
            let seq = h.begin(Some((generation, 5)));
            h.audio(&[1; 10_000]);
            h.audio(&[2; 16_001]);
            h.finish_sample(seq, true);
            h.request(TICKET, Operation::Status { offset: 0 });
            assert!(matches!(
                out.blocking_recv(),
                Some(SpeakerEvent::SampleOverflow { generation: g, attempt: 5 }) if g == generation
            ));
            assert!(matches!(
                out.blocking_recv(),
                Some(SpeakerEvent::Reply(Ticket { call_id: 2, .. }, Ok(page)))
                    if page["profiles"] == json!([])
            ));
            assert!(h.cancel(generation));
        });
        assert!(!path.exists());
        std::fs::remove_dir_all(dir).unwrap();
    }

    enum Interruption {
        Abort,
        Overflow,
        Shutdown,
    }

    #[test]
    fn abort_during_fifth_embedding_leaves_the_existing_profile_on_disk() {
        interrupted_replacement(Interruption::Abort);
    }

    #[test]
    fn queue_overflow_on_fifth_sample_leaves_the_existing_profile_on_disk() {
        interrupted_replacement(Interruption::Overflow);
    }

    #[test]
    fn shutdown_during_fifth_embedding_leaves_the_existing_profile_on_disk() {
        interrupted_replacement(Interruption::Shutdown);
    }

    fn interrupted_replacement(interruption: Interruption) {
        let dir = std::env::temp_dir().join(gallery::new_id().unwrap());
        std::fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "space").unwrap();
        let mut embedding = vec![0.; 512];
        embedding[0] = 1.;
        g.record_if(&path, "A", None, embedding.clone(), || true)
            .unwrap();
        let id = g.identify(&embedding, 0.75).unwrap().id;
        g.record_if(&path, "A", Some((&id, 1)), embedding, || true)
            .unwrap();
        let prior = std::fs::read(&path).unwrap();
        let page = g.status(0).unwrap();
        std::thread::scope(|scope| {
            let (mut h, rx) = handle();
            let shared = h.shared.clone();
            let (events, out) = unbounded_channel();
            let mut next = events_with_deadline(out);
            let (entered, wait_for_embedding) = channel();
            let (release, wait_for_release) = channel();
            let path = &path;
            let block_on = if matches!(interruption, Interruption::Overflow) {
                6
            } else {
                5
            };
            scope.spawn(move || {
                worker(path, rx, &events, Ok(g), &shared, |pcm, _| {
                    if pcm[0] == block_on {
                        entered.send(()).unwrap();
                        wait_for_release.recv_timeout(EVENT_LIMIT).ok()?;
                    }
                    let mut embedding = vec![0.; 512];
                    embedding[1] = 1.;
                    Some((embedding, 40))
                });
            });
            assert!(matches!(next("Gallery"), SpeakerEvent::Gallery));
            let (_, stale) = h
                .enroll(TICKET, "A".into(), Some((id.clone(), 1)), SESSION.into())
                .unwrap();
            assert!(matches!(
                next("Started for stale revision"),
                SpeakerEvent::Started { generation, result: Err("stale"), .. }
                    if generation == stale
            ));
            let (_, generation) = h
                .enroll(TICKET, "A".into(), Some((id.clone(), 2)), SESSION.into())
                .unwrap();
            assert!(matches!(
                next("Started for current revision"),
                SpeakerEvent::Started { result: Ok(_), .. }
            ));
            for attempt in 1..=4 {
                let seq = h.begin(Some((generation, attempt)));
                h.audio(&[1; 10_000]);
                h.finish_sample(seq, true);
                assert!(
                    matches!(
                        next(&format!("Sample {attempt}")),
                        SpeakerEvent::Sample { attempt: current, .. } if current == attempt
                    ),
                    "expected Sample {attempt}"
                );
            }
            if matches!(interruption, Interruption::Overflow) {
                // Пока поток занят проверкой, обе порции пятого образца попадают в одну очередь.
                h.begin_verification();
                h.audio(&[6; 10_000]);
                h.end();
                wait_for_embedding.recv_timeout(EVENT_LIMIT).unwrap();
                let seq = h.begin(Some((generation, 5)));
                h.audio(&[5; 10_000]);
                h.audio(&[5; 7_000]);
                h.finish_sample(seq, true);
                release.send(()).unwrap();
                assert!(matches!(
                    next("SampleOverflow for attempt 5"),
                    SpeakerEvent::SampleOverflow { generation: current, attempt: 5 }
                        if current == generation
                ));
                assert!(h.cancel(generation));
            } else {
                let seq = h.begin(Some((generation, 5)));
                h.audio(&[5; 10_000]);
                h.finish_sample(seq, true);
                wait_for_embedding.recv_timeout(EVENT_LIMIT).unwrap();
                if matches!(interruption, Interruption::Shutdown) {
                    // Не начинать накопившуюся запись после закрытия handle.
                    h.request(
                        TICKET,
                        Operation::Forget {
                            id: id.clone(),
                            revision: 2,
                        },
                    );
                    drop(h);
                    release.send(()).unwrap();
                    return;
                }
                assert!(h.cancel(generation));
                release.send(()).unwrap();
            }
            h.request(TICKET, Operation::Status { offset: 0 });
            assert!(
                matches!(next("unchanged status"), SpeakerEvent::Reply(_, Ok(after)) if after == page)
            );
        });
        assert_eq!(std::fs::read(&path).unwrap(), prior);
        let disk = Gallery::load(&path, "space").unwrap();
        assert!(disk.export(&id, 2).is_ok());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn storage_error_on_fifth_sample_preserves_the_previous_gallery() {
        let dir = std::env::temp_dir().join(gallery::new_id().unwrap());
        std::fs::create_dir(&dir).unwrap();
        let path = dir.join("speakers.conf");
        let mut g = Gallery::load(&path, "space").unwrap();
        g.record_if(&path, "A", None, vec![1.; 512], || true)
            .unwrap();
        let before = std::fs::read(&path).unwrap();
        let page = g.status(0).unwrap();
        let id = page["profiles"][0]["id"].as_str().unwrap();

        let (mut h, rx) = handle();
        let mut r = begin_test(&mut h, &rx, id.into(), 1);
        for _ in 0..4 {
            r.sample(&mut g, &path, Some(vec![1.; 512])).unwrap();
        }
        let failed = r
            .sample(
                &mut g,
                &dir.join("missing/speakers.conf"),
                Some(vec![1.; 512]),
            )
            .unwrap();
        assert_eq!(failed.note, EnrollNote::SaveFailed);
        assert!(failed.active.is_none());
        assert!(!h.cancel(r.generation));
        assert_eq!(std::fs::read(&path).unwrap(), before);
        assert_eq!(g.status(0).unwrap(), page);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
