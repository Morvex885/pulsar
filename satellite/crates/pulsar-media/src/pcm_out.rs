//! ANNOUNCE output: the channel's playbin decodes into an fdsink writing one end of a
//! socketpair, a reader thread per item moves that PCM into a bounded feed, and one writer thread
//! plays it on the model's playback PCM (`Model::playback_pcm`, the dmix the other outputs share).
//!
//! Why not alsasink (GStreamer 1.14.5, measured on a Midi with the speaker loopback): HA streams
//! an answer at about the speaking rate; queue2 drops its first buffering message (uridecodebin
//! sets use-buffering before the queue has a parent), so playback started at once, then queue2
//! reported < 100 % ~0.25 s in and the channel paused for ~1.8 s (until playsink's 1 s queue and
//! queue2 had filled). alsasink has no pause: PLAYING -> PAUSED is snd_pcm_drop, ~200 ms of the
//! answer were lost each time. Without the pauses a clock-synced sink drops whatever arrives late.
//! Here every sample plays in order: a stream that stalls is silent for as long as it stalls,
//! nothing is skipped, and Done waits until the last sample has been played.
//!
//! Why fdsink: the Midi's libquasar_gstreamer.so exports neither the appsink API nor
//! gst_buffer_map; parse_launch, g_object_get / g_object_set and gst_bin_get_by_name are there on
//! every model.

use std::collections::VecDeque;
use std::io::Read as _;
use std::os::fd::{AsRawFd as _, RawFd};
use std::os::unix::net::UnixStream;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use log::{debug, error, info, warn};
use pulsar_alsa::{Format, HwRequest, Pcm};
use pulsar_core::i18n::language;
use pulsar_core::model::Model;

use crate::messages;

/// The format playsink converts to (capsfilter before the fdsink) and the PCM is opened with.
pub(crate) const CAPS: &str = "audio/x-raw,format=S16LE,layout=interleaved,rate=48000,channels=2";
const RATE: u32 = 48_000;
const CHANNELS: u32 = 2;
const FRAME_BYTES: usize = 4;
const fn ms_bytes(ms: usize) -> usize {
    RATE as usize * FRAME_BYTES * ms / 1000
}
/// Output starts (and starts again after a stall) once this much is queued, or at the end of the
/// item: 150 ms late chunks of a stream paced at the speaking rate then play without a gap.
const PRIME_BYTES: usize = ms_bytes(200);
/// A stall: no PCM queued and the device holds less than this many periods. The writer then
/// keeps the device fed with silence until it primed again: a dmix that runs dry and restarts
/// lost ~60 ms of the samples written next (Midi, measured).
const LOW_PERIODS: usize = 2;
/// The reader stops taking from the socket above this, so decoding waits for the output.
const FEED_MAX_BYTES: usize = ms_bytes(1000);
/// Silence written after the last sample; the item has played out once snd_pcm_delay() reports
/// the pad played too. On the Midi the delay reads ~70 ms short of what is still to be heard, so
/// closing at the last sample's delay cut the end of every answer.
const PAD_FRAMES: usize = RATE as usize * 100 / 1000;
/// Poll period of the writer while an item is active.
const SLICE: Duration = Duration::from_millis(10);
/// Added to the PCM buffer duration as the longest wait for the play-out after the last sample.
const DRAIN_SLACK: Duration = Duration::from_millis(500);

/// Writer progress of an output item, reported on the GLib thread.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum OutEvent {
    /// PCM открыт и готов к выводу (для первого запуска или подтверждённого Resume).
    Started(u64, u64),
    /// The last sample has been played.
    PlayedOut(u64),
    /// The PCM could not be opened or failed for good.
    Failed(u64),
}

#[derive(Default)]
struct FeedState {
    // После EOS хвост ответа остаётся у писателя, хотя Output уже отпустил элемент.
    assist_gain: Option<Arc<AtomicU32>>,
    limiter: Limiter,
    data: VecDeque<u8>,
    eof: bool,
    cancelled: bool,
}

impl FeedState {
    fn pcm_gain(&self, channel_gain: f32) -> f32 {
        let assist = self
            .assist_gain
            .as_ref()
            .map_or(1.0, |g| f32::from_bits(g.load(Ordering::Relaxed)));
        channel_gain * assist
    }

    fn writable(&self, gain: f32) -> usize {
        let frames = self.data.len() / FRAME_BYTES;
        if gain <= 1.0 {
            return frames;
        }
        let remaining = BLOCK - self.limiter.offset;
        if !self.eof && frames < remaining + BLOCK {
            return 0;
        }
        frames.min(remaining)
    }
}

// 5 мс на плавное снижение перед пиком следующего блока. Оба канала идут с одной
// огибающей. Запас в 1 дБ до полной шкалы оставляем только при усилении.
const BLOCK: usize = RATE as usize / 200;
const CEILING: f32 = 29204.0;

#[derive(Default)]
struct Limiter {
    start: f32,
    end: f32,
    offset: usize,
    planned: bool,
}

impl Limiter {
    fn level(&self, frame: usize) -> f32 {
        self.start + (self.end - self.start) * (frame as f32 / BLOCK as f32)
    }

    fn plan(&mut self, data: &VecDeque<u8>, gain: f32) {
        // Не сдвигаем границу частично записанного блока: иначе будущий пик
        // попадёт в текущий блок и оборвёт плавное снижение. Новое усиление
        // подхватим на следующей границе (не позже чем через 5 мс звука).
        if self.planned {
            return;
        }
        let mut bytes = data
            .iter()
            .copied()
            .take(data.len() / FRAME_BYTES * FRAME_BYTES);
        let mut peak_limit = || {
            let mut peak = 0;
            for _ in 0..BLOCK * CHANNELS as usize {
                let (Some(lo), Some(hi)) = (bytes.next(), bytes.next()) else {
                    break;
                };
                peak = peak.max(i16::from_le_bytes([lo, hi]).unsigned_abs());
            }
            gain.min(CEILING / f32::from(peak.max(1)))
        };
        let current = peak_limit();
        let next = peak_limit();
        // При усилении безопасный уровень всегда положительный, ноль — первый блок.
        self.start = if self.end == 0.0 {
            current
        } else {
            self.end.min(current)
        };
        // Отпускаем ограничение постепенно (около 100 мс), не выше безопасного
        // уровня ни текущего, ни следующего блока.
        self.end = (self.start + (gain - self.start) * 0.05)
            .min(current)
            .min(next);
        self.planned = true;
    }

    fn advance(&mut self, written: usize) {
        self.offset = (self.offset + written) % BLOCK;
        self.planned = self.offset != 0;
    }
}

#[allow(clippy::cast_possible_truncation, reason = "выход в шкале PCM i16")]
fn scale(sample: i16, gain: f32) -> i16 {
    (f32::from(sample) * gain) as i16
}

/// PCM of one item between its reader and the writer.
struct Feed {
    state: Mutex<FeedState>,
    space: Condvar,
}

impl Feed {
    fn lock(&self) -> MutexGuard<'_, FeedState> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn cancel(&self) {
        let mut st = self.lock();
        st.cancelled = true;
        st.data.clear();
        drop(st);
        self.space.notify_all();
    }
}

enum Cmd {
    Start(u64, Arc<Feed>),
    Pause,
    Resume(u64),
    Flush,
    Quit,
}

enum RecentChunk {
    Audio(VecDeque<u8>),
    Silence(usize),
}

/// Буфер последних сырых (до усиления) кадров аудио и вставок тишины, записанных в ALSA,
/// чтобы при Pause вернуть только непрозвучавшие кадры аудио обратно в начало Feed.
#[derive(Default)]
struct RecentAudio {
    chunks: VecDeque<RecentChunk>,
    total_frames: usize,
}

impl RecentAudio {
    fn clear(&mut self) {
        self.chunks.clear();
        self.total_frames = 0;
    }

    fn trim_to(&mut self, max_frames: usize) {
        let mut excess = self.total_frames.saturating_sub(max_frames);
        while excess > 0 {
            let Some(front) = self.chunks.front_mut() else {
                self.total_frames = 0;
                return;
            };
            match front {
                RecentChunk::Silence(n) => {
                    if *n <= excess {
                        excess -= *n;
                        self.total_frames -= *n;
                        self.chunks.pop_front();
                    } else {
                        *n -= excess;
                        self.total_frames -= excess;
                        excess = 0;
                    }
                }
                RecentChunk::Audio(buf) => {
                    let frames = buf.len() / FRAME_BYTES;
                    if frames <= excess {
                        excess -= frames;
                        self.total_frames -= frames;
                        self.chunks.pop_front();
                    } else {
                        buf.drain(..excess * FRAME_BYTES);
                        self.total_frames -= excess;
                        excess = 0;
                    }
                }
            }
        }
    }

    fn push_audio(&mut self, bytes: impl ExactSizeIterator<Item = u8>, max_frames: usize) {
        if max_frames == 0 {
            self.clear();
            return;
        }
        let incoming_frames = bytes.len() / FRAME_BYTES;
        if incoming_frames == 0 {
            return;
        }
        let usable_bytes = incoming_frames * FRAME_BYTES;
        if incoming_frames >= max_frames {
            self.clear();
            let skip = (incoming_frames - max_frames) * FRAME_BYTES;
            let buf: VecDeque<u8> = bytes.take(usable_bytes).skip(skip).collect();
            self.total_frames = max_frames;
            self.chunks.push_back(RecentChunk::Audio(buf));
            return;
        }
        match self.chunks.back_mut() {
            Some(RecentChunk::Audio(buf)) => buf.extend(bytes.take(usable_bytes)),
            _ => self
                .chunks
                .push_back(RecentChunk::Audio(bytes.take(usable_bytes).collect())),
        }
        self.total_frames += incoming_frames;
        self.trim_to(max_frames);
    }

    fn push_silence(&mut self, frames: usize, max_frames: usize) {
        if frames == 0 {
            return;
        }
        if max_frames == 0 {
            self.clear();
            return;
        }
        if frames >= max_frames {
            self.clear();
            self.chunks.push_back(RecentChunk::Silence(max_frames));
            self.total_frames = max_frames;
            return;
        }
        match self.chunks.back_mut() {
            Some(RecentChunk::Silence(n)) => *n = n.saturating_add(frames),
            _ => self.chunks.push_back(RecentChunk::Silence(frames)),
        }
        self.total_frames += frames;
        self.trim_to(max_frames);
    }

    fn restore_unplayed(&mut self, queued_frames: usize, st: &mut FeedState) -> usize {
        let mut rem = queued_frames.min(self.total_frames);
        let mut restored = 0;
        // Обходим историю от самых свежих кадров к более старым: тишину (keep_alive / drain pad)
        // пропускаем, а непрозвучавшие кадры аудио возвращаем в начало очереди Feed.
        for chunk in self.chunks.iter().rev() {
            if rem == 0 {
                break;
            }
            match chunk {
                RecentChunk::Silence(n) => {
                    rem = rem.saturating_sub(*n);
                }
                RecentChunk::Audio(buf) => {
                    let avail = buf.len() / FRAME_BYTES;
                    let take = rem.min(avail);
                    if take > 0 {
                        let start = (avail - take) * FRAME_BYTES;
                        for b in buf.range(start..avail * FRAME_BYTES).rev().copied() {
                            st.data.push_front(b);
                        }
                        restored += take;
                        rem -= take;
                    }
                }
            }
        }
        if restored > 0 {
            st.limiter = Limiter::default();
        }
        self.clear();
        restored
    }
}

struct Item {
    /// The end the fdsink writes; dropping it is the item's end of stream for the reader.
    #[allow(dead_code, reason = "held for its drop only")]
    sink_end: UnixStream,
    feed: Arc<Feed>,
}

/// Owned by the GLib thread's backend.
pub(crate) struct Output {
    tag: &'static str,
    cmds: Sender<Cmd>,
    /// f32 bits of the channel gain the writer applies (playsink's volume would act on PCM that
    /// is already queued, up to ~2 s late).
    gain: Arc<AtomicU32>,
    item: Option<Item>,
    thread: Option<JoinHandle<()>>,
}

impl Output {
    /// Starts the writer thread on the model's playback PCM; `notify` runs on that thread.
    pub(crate) fn spawn(
        model: &'static Model,
        tag: &'static str,
        notify: Box<dyn Fn(OutEvent) + Send>,
    ) -> Option<Output> {
        let (cmds, rx) = mpsc::channel();
        let gain = Arc::new(AtomicU32::new(1.0f32.to_bits()));
        let w = Writer {
            model,
            notify,
            gain: Arc::clone(&gain),
            scratch: Vec::new(),
            low_frames: 0,
            cur: None,
            pcm: None,
            phase: Phase::Priming,
            paused: false,
            started: false,
            start_seq: 0,
            drain_deadline: None,
            pad_left: 0,
            buffer_frames: 0,
            period_frames: 0,
            silence: Vec::new(),
            recent: RecentAudio::default(),
        };
        let thread = std::thread::Builder::new()
            .name(format!("{tag}-out"))
            .spawn(move || w.run(&rx))
            .inspect_err(|e| error!("{}", messages::announce_thread(language(), e)))
            .ok()?;
        Some(Output {
            tag,
            cmds,
            gain,
            item: None,
            thread: Some(thread),
        })
    }

    /// Item `item` starts (any previous one is dropped); returns the fd for the fdsink.
    pub(crate) fn begin(
        &mut self,
        item: u64,
        assist_gain: Option<Arc<AtomicU32>>,
    ) -> Option<RawFd> {
        self.flush();
        let (src, sink_end) = UnixStream::pair()
            .inspect_err(|e| error!("{}", messages::announce_socketpair(language(), e)))
            .ok()?;
        // Non-blocking: a full socket makes the fdsink wait in its GstPoll, which a state change
        // to NULL interrupts, instead of in write().
        sink_end
            .set_nonblocking(true)
            .inspect_err(|e| error!("{}", messages::announce_socket(language(), e)))
            .ok()?;
        let feed = Arc::new(Feed {
            state: Mutex::new(FeedState {
                assist_gain,
                ..FeedState::default()
            }),
            space: Condvar::new(),
        });
        let reader_feed = Arc::clone(&feed);
        std::thread::Builder::new()
            .name(format!("{}-rd", self.tag))
            .spawn(move || read_feed(src, &reader_feed))
            .inspect_err(|e| error!("{}", messages::announce_reader_thread(language(), e)))
            .ok()?;
        let _ = self.cmds.send(Cmd::Start(item, Arc::clone(&feed)));
        let fd = sink_end.as_raw_fd();
        self.item = Some(Item { sink_end, feed });
        Some(fd)
    }

    /// The pipeline reached EOS, everything decoded is in the socket: the reader sees its end
    /// once it has read the rest, and the writer reports PlayedOut after playing it.
    pub(crate) fn end(&mut self) {
        self.item = None;
    }

    /// Channel gain 0..1, applied to what is written from now on.
    pub(crate) fn set_gain(&self, gain: f64) {
        #[allow(clippy::cast_possible_truncation, reason = "a gain 0..1")]
        self.gain.store((gain as f32).to_bits(), Ordering::Relaxed);
    }

    /// Ставит вывод на паузу: возвращает непрозвучавшие кадры в очередь и закрывает PCM.
    pub(crate) fn pause(&self) {
        let _ = self.cmds.send(Cmd::Pause);
    }

    /// Возобновляет вывод после паузы с токеном подтверждения `seq`.
    pub(crate) fn resume(&self, seq: u64) {
        let _ = self.cmds.send(Cmd::Resume(seq));
    }

    /// Drops the current item: queued PCM is discarded and the device stops at once.
    pub(crate) fn flush(&mut self) {
        if let Some(item) = self.item.take() {
            item.feed.cancel();
        }
        let _ = self.cmds.send(Cmd::Flush);
    }
}

impl Drop for Output {
    fn drop(&mut self) {
        self.flush();
        let _ = self.cmds.send(Cmd::Quit);
        if let Some(t) = self.thread.take()
            && t.join().is_err()
        {
            error!("{}", messages::announce_panicked(language()));
        }
    }
}

/// Socket -> feed until the fdsink's end is closed; discards once the item is cancelled.
fn read_feed(mut src: UnixStream, feed: &Feed) {
    let mut chunk = [0u8; 4096];
    loop {
        let n = match src.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => n,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(e) => {
                warn!("{}", messages::announce_read(language(), e));
                break;
            }
        };
        let mut st = feed.lock();
        while st.data.len() >= FEED_MAX_BYTES && !st.cancelled {
            st = feed.space.wait(st).unwrap_or_else(PoisonError::into_inner);
        }
        if !st.cancelled {
            st.data.extend(&chunk[..n]);
        }
    }
    feed.lock().eof = true;
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    /// Waiting for PRIME_BYTES (or the end of the item) before writing.
    Priming,
    Playing,
    /// Everything is written (plus the silence pad); waiting for the device to play it.
    Draining,
}

struct Writer {
    model: &'static Model,
    notify: Box<dyn Fn(OutEvent) + Send>,
    gain: Arc<AtomicU32>,
    /// Gain-scaled PCM on its way to the device.
    scratch: Vec<u8>,
    /// Device fill below which an empty feed is a stall.
    low_frames: usize,
    cur: Option<(u64, Arc<Feed>)>,
    pcm: Option<Pcm>,
    phase: Phase,
    paused: bool,
    /// Started was reported for the current open PCM session.
    started: bool,
    /// Поколение текущего запуска/возобновления для подтверждения в OutEvent::Started.
    start_seq: u64,
    drain_deadline: Option<Instant>,
    /// Frames of the end pad still to write.
    pad_left: usize,
    /// PCM buffer and period, frames.
    buffer_frames: usize,
    period_frames: usize,
    /// One period of silence.
    silence: Vec<u8>,
    recent: RecentAudio,
}

impl Writer {
    fn run(mut self, rx: &Receiver<Cmd>) {
        loop {
            let cmd = if self.cur.is_some() && !self.paused {
                match rx.recv_timeout(SLICE) {
                    Ok(c) => Some(c),
                    Err(RecvTimeoutError::Timeout) => None,
                    Err(RecvTimeoutError::Disconnected) => break,
                }
            } else {
                match rx.recv() {
                    Ok(c) => Some(c),
                    Err(_) => break,
                }
            };
            if let Some(mut c) = cmd {
                loop {
                    match c {
                        Cmd::Start(item, feed) => {
                            self.reset();
                            self.cur = Some((item, feed));
                        }
                        Cmd::Pause => {
                            self.paused = true;
                            self.started = false;
                            self.phase = Phase::Priming;
                            self.drain_deadline = None;
                            self.pad_left = 0;
                            if let Some(mut pcm) = self.pcm.take() {
                                let queued = pcm
                                    .delay()
                                    .ok()
                                    .and_then(|d| usize::try_from(d).ok())
                                    .or_else(|| {
                                        pcm.avail_update()
                                            .ok()
                                            .map(|a| self.buffer_frames.saturating_sub(a))
                                    })
                                    .unwrap_or(0);
                                if let Some((_, feed)) = self.cur.as_ref() {
                                    let mut st = feed.lock();
                                    if !st.cancelled {
                                        self.recent.restore_unplayed(queued, &mut st);
                                    }
                                }
                                self.recent.clear();
                                let _ = pcm.drop_frames();
                                debug!("{}", messages::announce_closed(language()));
                            } else {
                                self.recent.clear();
                            }
                        }
                        Cmd::Resume(seq) => {
                            self.paused = false;
                            self.start_seq = seq;
                        }
                        Cmd::Flush => self.reset(),
                        Cmd::Quit => {
                            self.reset();
                            return;
                        }
                    }
                    match rx.try_recv() {
                        Ok(next) => c = next,
                        Err(_) => break,
                    }
                }
            }
            self.service();
        }
        self.reset();
    }

    /// Drops the current item and stops the device at once.
    fn reset(&mut self) {
        // A reader still waiting for space (the item was replaced after EOS, with the feed full)
        // must not wait forever.
        if let Some((_, feed)) = self.cur.take() {
            feed.cancel();
        }
        self.phase = Phase::Priming;
        self.paused = false;
        self.started = false;
        self.start_seq = 0;
        self.drain_deadline = None;
        self.pad_left = 0;
        self.recent.clear();
        if let Some(mut pcm) = self.pcm.take() {
            let _ = pcm.drop_frames();
            debug!("{}", messages::announce_closed(language()));
        }
    }

    fn finish(&mut self, ev: OutEvent) {
        self.reset();
        (self.notify)(ev);
    }

    fn service(&mut self) {
        if self.paused {
            return;
        }
        let Some((item, feed)) = self.cur.as_ref().map(|(g, f)| (*g, Arc::clone(f))) else {
            return;
        };
        let mut st = feed.lock();
        if self.phase == Phase::Priming {
            let len = st.data.len();
            if len >= PRIME_BYTES || (st.eof && len >= FRAME_BYTES) {
                if self.pcm.is_none() {
                    // Not under the feed lock: the GLib thread takes it to cancel the item.
                    drop(st);
                    match self.open() {
                        Ok(pcm) => self.pcm = Some(pcm),
                        Err((step, e)) => {
                            error!(
                                "{}",
                                messages::announce_open_failed(
                                    language(),
                                    self.model.playback_pcm,
                                    step,
                                    pulsar_alsa::strerror(e)
                                )
                            );
                            self.finish(OutEvent::Failed(item));
                            return;
                        }
                    }
                    st = feed.lock();
                }
                self.phase = Phase::Playing;
                if !self.started {
                    self.started = true;
                    (self.notify)(OutEvent::Started(item, self.start_seq));
                }
            } else if st.eof {
                // Nothing left to write: play out what the device holds, if it is open.
                drop(st);
                if self.pcm.is_some() {
                    self.start_drain();
                } else {
                    self.finish(OutEvent::PlayedOut(item));
                }
                return;
            } else {
                drop(st);
                if self.keep_alive().is_err() {
                    self.finish(OutEvent::Failed(item));
                }
                return;
            }
        }
        if self.phase == Phase::Playing {
            let wrote = match self.write(&mut st) {
                Ok(w) => w,
                Err(()) => {
                    drop(st);
                    self.finish(OutEvent::Failed(item));
                    return;
                }
            };
            let done = st.eof && st.data.len() < FRAME_BYTES;
            let empty =
                st.writable(st.pcm_gain(f32::from_bits(self.gain.load(Ordering::Relaxed)))) == 0;
            drop(st);
            if wrote {
                feed.space.notify_all();
            }
            if done {
                self.start_drain();
            } else if empty && self.fill().is_some_and(|f| f < self.low_frames) {
                info!("{}", messages::announce_stalled(language()));
                self.phase = Phase::Priming;
                if self.keep_alive().is_err() {
                    self.finish(OutEvent::Failed(item));
                }
            }
            return;
        }
        drop(st);
        self.drain(item);
    }

    /// Frames queued in the device; None when that cannot be read.
    fn fill(&mut self) -> Option<usize> {
        let avail = self.pcm.as_mut()?.avail_update().ok()?;
        Some(self.buffer_frames.saturating_sub(avail))
    }

    /// While stalled: tops the device up with silence so it never runs dry.
    fn keep_alive(&mut self) -> Result<(), ()> {
        let Some(pcm) = self.pcm.as_mut() else {
            return Ok(());
        };
        let avail = match pcm.avail_update() {
            Ok(n) => n,
            Err(e) => return self.recover(e),
        };
        let fill = self.buffer_frames.saturating_sub(avail);
        if fill >= self.low_frames || avail < self.period_frames {
            return Ok(());
        }
        match pcm.writei(&self.silence, self.period_frames) {
            Ok(w) => {
                self.recent.push_silence(w, self.buffer_frames);
                Ok(())
            }
            Err(e) => self.recover(e),
        }
    }

    /// Пишет доступные устройству кадры. Ошибка означает, что восстановить PCM не удалось.
    fn write(&mut self, st: &mut FeedState) -> Result<bool, ()> {
        let mut wrote = false;
        loop {
            let gain = st.pcm_gain(f32::from_bits(self.gain.load(Ordering::Relaxed)));
            let frames = st.writable(gain);
            if frames == 0 {
                return Ok(wrote);
            }
            let Some(pcm) = self.pcm.as_mut() else {
                return Err(());
            };
            let avail = match pcm.avail_update() {
                Ok(n) => n,
                Err(e) => {
                    self.recover(e)?;
                    continue;
                }
            };
            if avail == 0 {
                return Ok(wrote);
            }
            let n = frames.min(avail);
            if gain > 1.0 {
                st.limiter.plan(&st.data, gain);
            }
            let (head, tail) = st.data.as_slices();
            let head_frames = head.len() / FRAME_BYTES;
            let res = if gain == 1.0 && head_frames > 0 {
                let n = n.min(head_frames);
                pcm.writei(&head[..n * FRAME_BYTES], n)
            } else {
                // Scaled (or a frame across the ring's wrap): copied into scratch.
                self.scratch.clear();
                let mut bytes = head.iter().chain(tail).copied();
                for frame in 0..n {
                    let level = if gain > 1.0 {
                        st.limiter.level(st.limiter.offset + frame)
                    } else {
                        gain
                    };
                    for _ in 0..CHANNELS {
                        let sample =
                            i16::from_le_bytes([bytes.next().unwrap(), bytes.next().unwrap()]);
                        self.scratch
                            .extend_from_slice(&scale(sample, level).to_le_bytes());
                    }
                }
                pcm.writei(&self.scratch, n)
            };
            match res {
                Ok(0) => return Ok(wrote),
                Ok(w) => {
                    // ALSA может принять лишь часть блока. Не сдвигаем огибающую
                    // по кадрам, которые остались в очереди.
                    if gain > 1.0 {
                        st.limiter.advance(w);
                    } else {
                        st.limiter = Limiter::default();
                    }
                    self.recent
                        .push_audio(st.data.drain(..w * FRAME_BYTES), self.buffer_frames);
                    wrote = true;
                }
                Err(e) => self.recover(e)?,
            }
        }
    }

    fn start_drain(&mut self) {
        self.phase = Phase::Draining;
        let buffer = Duration::from_micros(self.buffer_frames as u64 * 1_000_000 / u64::from(RATE));
        self.drain_deadline = Some(Instant::now() + buffer + DRAIN_SLACK);
        self.pad_left = PAD_FRAMES;
    }

    fn drain(&mut self, item: u64) {
        let Some(pcm) = self.pcm.as_mut() else {
            self.finish(OutEvent::PlayedOut(item));
            return;
        };
        while self.pad_left > 0 {
            let n = match pcm.avail_update() {
                Ok(a) => a.min(self.pad_left).min(self.period_frames),
                Err(_) => break,
            };
            if n == 0 {
                break;
            }
            match pcm.writei(&self.silence[..n * FRAME_BYTES], n) {
                Ok(w) => {
                    self.pad_left -= w;
                    self.recent.push_silence(w, self.buffer_frames);
                }
                Err(_) => break,
            }
        }
        let played = match pcm.delay() {
            Ok(d) => self.pad_left == 0 && d <= 0,
            // Ran dry (xrun): nothing left to play.
            Err(_) => true,
        };
        if played || self.drain_deadline.is_some_and(|t| Instant::now() >= t) {
            if !played {
                warn!("{}", messages::announce_timeout(language()));
            }
            self.finish(OutEvent::PlayedOut(item));
        }
    }

    fn open(&mut self) -> Result<Pcm, (&'static str, i32)> {
        let mut pcm = pulsar_alsa::open_playback(self.model).map_err(|e| ("open", e))?;
        let hw = pcm
            .set_hw_params(&HwRequest {
                format: Format::S16Le,
                channels: CHANNELS,
                rate: RATE,
                rate_exact: true,
                period_frames: None,
                buffer_frames: None,
            })
            .map_err(|e| ("hw_params", e))?;
        let period = hw.period_frames.max(1);
        pcm.set_sw_params(period, period)
            .map_err(|e| ("sw_params", e))?;
        pcm.prepare().map_err(|e| ("prepare", e))?;
        self.buffer_frames = usize::try_from(hw.buffer_frames).unwrap_or(usize::MAX);
        self.period_frames = usize::try_from(period).unwrap_or(usize::MAX);
        self.silence.resize(self.period_frames * FRAME_BYTES, 0);
        // Never more than half the buffer: a fuller device is not stalling.
        self.low_frames = (LOW_PERIODS * self.period_frames).min(self.buffer_frames / 2);
        debug!(
            "{}",
            messages::announce_open(
                language(),
                self.model.playback_pcm,
                period,
                hw.buffer_frames
            )
        );
        Ok(pcm)
    }

    /// Ok when the PCM can be written again (after an underrun or a suspend).
    fn recover(&mut self, err: i32) -> Result<(), ()> {
        if err == -libc::EINTR || err == -libc::EAGAIN {
            return Ok(());
        }
        let Some(pcm) = self.pcm.as_mut() else {
            return Err(());
        };
        let mut err = err;
        if err == -libc::EPIPE || err == -libc::ESTRPIPE {
            let mut r = if err == -libc::ESTRPIPE {
                pcm.resume()
            } else {
                Err(-1)
            };
            if r.is_err() {
                // При xrun или неуспешном resume буфер ALSA сбрасывается prepare().
                self.recent.clear();
                r = pcm.prepare();
            }
            match r {
                Ok(()) => return Ok(()),
                Err(e) => err = e,
            }
        }
        error!(
            "{}",
            messages::announce_error(language(), pulsar_alsa::strerror(err))
        );
        Err(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn speech_tracks_master_and_live_gain() {
        let mini = pulsar_core::model::model_from_dt_id(b"axg_s420_v03").unwrap();
        let gain = Arc::new(AtomicU32::new(10.0_f32.powf(0.3).to_bits()));
        let st = FeedState {
            assist_gain: Some(Arc::clone(&gain)),
            ..FeedState::default()
        };
        let output = |v| {
            let master = pulsar_core::volume::master_gain(mini, v);
            let sample = scale(10000, st.pcm_gain(master));
            assert!((f32::from(sample) - 10000.0 * master * 1.995262).abs() <= 1.0);
            sample
        };
        assert!(output(0.5) > output(0.1));
        gain.store(10.0_f32.powf(-0.3).to_bits(), Ordering::Relaxed);
        assert_eq!(scale(10000, st.pcm_gain(1.0)), 5011);
        gain.store(10.0_f32.powf(0.6).to_bits(), Ordering::Relaxed);
        assert_eq!(scale(i16::MIN, st.pcm_gain(0.0)), 0);
        assert_eq!(scale(30000, FeedState::default().pcm_gain(0.5)), 15000);
    }

    #[test]
    #[allow(clippy::cast_possible_truncation)]
    fn neutral_gain_preserves_every_sample() {
        let st = FeedState {
            assist_gain: Some(Arc::new(AtomicU32::new(1.0_f32.to_bits()))),
            ..FeedState::default()
        };
        for master in [1.0, 0.5] {
            let gain = st.pcm_gain(master);
            for s in i16::MIN..=i16::MAX {
                assert_eq!(scale(s, gain), (f32::from(s) * master) as i16);
            }
        }
    }

    #[test]
    fn limiter_anticipates_stereo_peak_and_recovers_slowly() {
        let mut st = FeedState::default();
        let gain = 10.0_f32.powf(0.6);
        for right in [1000_i16, i16::MIN, 1000, 1000] {
            for _ in 0..BLOCK {
                st.data.extend(1000_i16.to_le_bytes());
                st.data.extend(right.to_le_bytes());
            }
        }
        st.limiter.plan(&st.data, gain);
        assert_eq!(scale(1000, st.limiter.level(0)), 3981);
        let middle = st.limiter.level(BLOCK / 2);
        st.limiter.plan(&st.data, gain);
        assert_eq!(st.limiter.level(BLOCK / 2), middle);
        assert!(middle < gain && middle > 1.0);
        let boundary = st.limiter.level(BLOCK);
        assert_eq!(scale(i16::MIN, boundary), -29204);
        for n in [37, BLOCK - 37, BLOCK] {
            st.data.drain(..n * FRAME_BYTES);
            st.limiter.advance(n);
            st.limiter.plan(&st.data, gain);
            if n == 37 {
                assert_eq!(st.limiter.level(BLOCK / 2), middle);
                assert_eq!(st.writable(gain), BLOCK - 37);
            } else {
                assert_eq!(st.limiter.level(0), boundary);
            }
        }
        assert!(st.limiter.end > boundary && st.limiter.end < 1.1);
    }

    #[test]
    fn lowering_gain_after_peak_preserves_release_even_mid_block() {
        let mut limiter = Limiter::default();
        let mut data = VecDeque::new();
        data.extend(i16::MIN.to_le_bytes());
        data.extend(0_i16.to_le_bytes());
        for _ in 1..3 * BLOCK {
            data.extend(7000_i16.to_le_bytes());
            data.extend(7000_i16.to_le_bytes());
        }
        limiter.plan(&data, 10.0_f32.powf(0.6));
        limiter.advance(BLOCK);
        data.drain(..BLOCK * FRAME_BYTES);
        limiter.plan(&data, 10.0_f32.powf(0.55));
        assert_eq!(scale(7000, limiter.level(0)), 6238);
        let halfway = limiter.level(BLOCK / 2);
        assert!(halfway > limiter.start && halfway < limiter.end);
        limiter.advance(BLOCK / 2);
        data.drain(..BLOCK / 2 * FRAME_BYTES);
        limiter.plan(&data, 10.0_f32.powf(0.5));
        assert_eq!(limiter.level(limiter.offset), halfway);
    }

    #[test]
    fn changing_gain_before_peak_keeps_the_attack_boundary() {
        let mut st = FeedState::default();
        for right in [1000_i16, i16::MIN, 1000] {
            for _ in 0..BLOCK {
                st.data.extend(1000_i16.to_le_bytes());
                st.data.extend(right.to_le_bytes());
            }
        }
        st.limiter.plan(&st.data, 10.0_f32.powf(0.55));
        let level = st.limiter.level(64);
        st.data.drain(..64 * FRAME_BYTES);
        st.limiter.advance(64);
        let gain = 10.0_f32.powf(0.6);
        st.limiter.plan(&st.data, gain);
        assert_eq!(st.writable(gain), BLOCK - 64);
        assert_eq!(st.limiter.level(st.limiter.offset), level);
        assert!(level > 2.8);
        st.data.drain(..(BLOCK - 64) * FRAME_BYTES);
        st.limiter.advance(BLOCK - 64);
        st.limiter.plan(&st.data, gain);
        assert_eq!(scale(i16::MIN, st.limiter.level(0)), -29204);
    }

    #[test]
    fn short_stream_waits_for_lookahead_but_drains_final_peak() {
        let mut st = FeedState::default();
        st.data.extend(i16::MAX.to_le_bytes());
        st.data.extend(0_i16.to_le_bytes());
        st.data.push_back(1);
        assert_eq!(st.writable(4.0), 0);
        assert_eq!(st.writable(1.0), 1);
        st.eof = true;
        assert_eq!(st.writable(4.0), 1);
        st.limiter.plan(&st.data, 4.0);
        assert!(scale(i16::MAX, st.limiter.level(0)).abs_diff(29204) <= 1);
    }

    fn frame_bytes(ids: &[u16]) -> Vec<u8> {
        let mut out = Vec::with_capacity(ids.len() * FRAME_BYTES);
        for &id in ids {
            out.extend_from_slice(&id.to_le_bytes());
            out.extend_from_slice(&id.to_le_bytes());
        }
        out
    }

    #[test]
    fn pause_restores_unplayed_tail_before_remaining_feed() {
        let mut recent = RecentAudio::default();
        let mut st = FeedState::default();
        st.data.extend(frame_bytes(&[1, 2, 3, 4, 5, 6]));
        // В ALSA ушли кадры 1..=4, в очереди Feed остались 5..=6.
        recent.push_audio(st.data.drain(..4 * FRAME_BYTES), 8);
        // Непрозвучавшими в буфере ALSA остаются последние 2 кадра (3, 4).
        let restored = recent.restore_unplayed(2, &mut st);
        assert_eq!(restored, 2);
        let got: Vec<u8> = st.data.iter().copied().collect();
        assert_eq!(got, frame_bytes(&[3, 4, 5, 6]));
    }

    #[test]
    fn pause_during_drain_restores_unplayed_audio_excluding_pad_silence() {
        let mut recent = RecentAudio::default();
        let mut st = FeedState {
            eof: true,
            ..FeedState::default()
        };
        st.data.extend(frame_bytes(&[10, 11, 12, 13]));
        recent.push_audio(st.data.drain(..4 * FRAME_BYTES), 8);
        assert!(st.data.is_empty());
        // Во время drain дописаны 3 кадра тишины; всего в ALSA остаётся 5 кадров (2 аудио + 3 тишины).
        recent.push_silence(3, 8);
        let restored = recent.restore_unplayed(5, &mut st);
        assert_eq!(restored, 2);
        let got: Vec<u8> = st.data.iter().copied().collect();
        assert_eq!(got, frame_bytes(&[12, 13]));

        // Если в ALSA осталась только тишина (queued <= tail_silence), аудио не возвращается.
        recent.push_audio(frame_bytes(&[20, 21]).into_iter(), 8);
        recent.push_silence(4, 8);
        st.data.clear();
        assert_eq!(recent.restore_unplayed(3, &mut st), 0);
        assert!(st.data.is_empty());
    }

    #[test]
    fn keep_alive_silence_between_audio_chunks_does_not_replay_played_audio() {
        let mut recent = RecentAudio::default();
        let mut st = FeedState::default();
        // Аудио A (4 кадра), затем keep_alive тишина S (2 кадра), затем аудио B (2 кадра).
        recent.push_audio(frame_bytes(&[1, 2, 3, 4]).into_iter(), 8);
        recent.push_silence(2, 8);
        recent.push_audio(frame_bytes(&[5, 6]).into_iter(), 8);
        // В ALSA остались только S (2) + B (2) = 4 кадра; A уже прозвучало.
        let restored = recent.restore_unplayed(4, &mut st);
        assert_eq!(restored, 2);
        let got: Vec<u8> = st.data.iter().copied().collect();
        assert_eq!(got, frame_bytes(&[5, 6]));

        // Если осталось 5 кадров (последний кадр A + S + B), восстанавливаются [4, 5, 6] без S.
        recent.push_audio(frame_bytes(&[1, 2, 3, 4]).into_iter(), 8);
        recent.push_silence(2, 8);
        recent.push_audio(frame_bytes(&[5, 6]).into_iter(), 8);
        st.data.clear();
        let restored = recent.restore_unplayed(5, &mut st);
        assert_eq!(restored, 3);
        let got: Vec<u8> = st.data.iter().copied().collect();
        assert_eq!(got, frame_bytes(&[4, 5, 6]));
    }

    #[test]
    fn recent_audio_caps_retained_history_to_buffer_size() {
        let mut recent = RecentAudio::default();
        let mut st = FeedState::default();
        recent.push_audio(frame_bytes(&[1, 2, 3, 4, 5]).into_iter(), 3);
        let restored = recent.restore_unplayed(10, &mut st);
        assert_eq!(restored, 3);
        let got: Vec<u8> = st.data.iter().copied().collect();
        assert_eq!(got, frame_bytes(&[3, 4, 5]));
    }
}
