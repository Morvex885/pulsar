//! The API server actor: TCP transport (plaintext or Noise, chosen by the client's first
//! byte), connection limits and keepalive, the voice pipeline owner among several clients, the
//! log stream, the encryption key; entity messages are in `server/entities.rs` and
//! `server/commands.rs`.

use std::cell::{Cell, RefCell};
use std::collections::VecDeque;
use std::fmt::Write as _;
use std::future::poll_fn;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, Shutdown, SocketAddr};
use std::rc::Rc;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::Duration;

use log::{Level, error, info, warn};
use pulsar_core::i18n::{Language, language};
use pulsar_core::{Timers, actors};
use socket2::{Domain, SockRef, Socket, TcpKeepalive, Type};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::Notify;
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};
#[cfg(test)]
use tokio::sync::oneshot;
use tokio::time::Instant;

use crate::frame::{
    self, DecryptError, EncryptError, HandshakeError, NOISE_PROTOCOL, Noise, NoiseFrame,
    NoiseReject, Plain,
};
use crate::key::{self, Key, SetKey, os_error_text};
use crate::messages as m;
use crate::proto::{Reader, WireType, Writer, zigzag32};
use crate::types::{AnnounceRoute, ApiConfig, ApiEvent, DeviceIdentity, WakeWordInfo};

/// API version announced in HelloResponse. 1.15 = DeviceCapabilitiesRequest/Response supported.
const API_MAJOR: u32 = 1;
const API_MINOR: u32 = 15;
pub(crate) const ESPHOME_VERSION: &str = "2026.9.0";
pub(crate) const PROJECT_NAME: &str = "pulsar.satellite";

/// Message ids (api.proto `option (id)`).
mod msg {
    pub const HELLO_REQ: u32 = 1;
    pub const HELLO_RESP: u32 = 2;
    pub const DISCONNECT_REQ: u32 = 5;
    pub const DISCONNECT_RESP: u32 = 6;
    pub const PING_REQ: u32 = 7;
    pub const PING_RESP: u32 = 8;
    pub const DEVICE_INFO_REQ: u32 = 9;
    pub const DEVICE_INFO_RESP: u32 = 10;
    pub const LIST_ENTITIES_REQ: u32 = 11;
    pub const LIST_BINARY_SENSOR: u32 = 12;
    pub const LIST_LIGHT: u32 = 15;
    pub const LIST_SENSOR: u32 = 16;
    pub const LIST_SWITCH: u32 = 17;
    pub const LIST_TEXT_SENSOR: u32 = 18;
    pub const LIST_DONE: u32 = 19;
    pub const SUBSCRIBE_STATES_REQ: u32 = 20;
    pub const BINARY_SENSOR_STATE: u32 = 21;
    pub const LIGHT_STATE: u32 = 24;
    pub const SENSOR_STATE: u32 = 25;
    pub const SWITCH_STATE: u32 = 26;
    pub const TEXT_SENSOR_STATE: u32 = 27;
    pub const SUBSCRIBE_LOGS_REQ: u32 = 28;
    pub const SUBSCRIBE_LOGS_RESP: u32 = 29;
    pub const LIGHT_CMD: u32 = 32;
    pub const SWITCH_CMD: u32 = 33;
    pub const SUBSCRIBE_HA_SERVICES_REQ: u32 = 34;
    pub const GET_TIME_REQ: u32 = 36;
    pub const GET_TIME_RESP: u32 = 37;
    pub const SUBSCRIBE_HA_STATES_REQ: u32 = 38;
    pub const LIST_SERVICES: u32 = 41;
    pub const EXECUTE_SERVICE_REQ: u32 = 42;
    pub const LIST_NUMBER: u32 = 49;
    pub const NUMBER_STATE: u32 = 50;
    pub const NUMBER_CMD: u32 = 51;
    pub const LIST_SELECT: u32 = 52;
    pub const SELECT_STATE: u32 = 53;
    pub const SELECT_CMD: u32 = 54;
    pub const LIST_BUTTON: u32 = 61;
    pub const BUTTON_CMD: u32 = 62;
    pub const LIST_MEDIA_PLAYER: u32 = 63;
    pub const MEDIA_PLAYER_STATE: u32 = 64;
    pub const MEDIA_PLAYER_CMD: u32 = 65;
    pub const SUBSCRIBE_VA_REQ: u32 = 89;
    pub const VA_REQUEST: u32 = 90;
    pub const VA_RESPONSE: u32 = 91;
    pub const VA_EVENT_RESP: u32 = 92;
    pub const LIST_TEXT: u32 = 97;
    pub const TEXT_STATE: u32 = 98;
    pub const TEXT_CMD: u32 = 99;
    pub const VA_AUDIO: u32 = 106;
    pub const LIST_EVENT: u32 = 107;
    pub const EVENT_RESP: u32 = 108;
    pub const VA_TIMER_EVENT_RESP: u32 = 115;
    pub const LIST_UPDATE: u32 = 116;
    pub const UPDATE_STATE: u32 = 117;
    pub const UPDATE_CMD: u32 = 118;
    pub const VA_ANNOUNCE_REQ: u32 = 119;
    pub const VA_ANNOUNCE_FINISHED: u32 = 120;
    pub const VA_CONFIG_REQ: u32 = 121;
    pub const VA_CONFIG_RESP: u32 = 122;
    pub const VA_SET_CONFIG: u32 = 123;
    pub const NOISE_SET_KEY_REQ: u32 = 124;
    pub const NOISE_SET_KEY_RESP: u32 = 125;
    pub const EXECUTE_SERVICE_RESP: u32 = 131;
    pub const DEVICE_CAPS_REQ: u32 = 149;
    pub const DEVICE_CAPS_RESP: u32 = 150;
}

mod commands;
mod entities;
mod speaker_rpc;

pub(crate) use entities::Publish;
use entities::{Cache, DIAG_PERIOD_MS};

/// End the voice run when the socket is this far behind: a hole in the utterance would make HA
/// transcribe garbage.
const AUDIO_BACKLOG_LIMIT: usize = 256 << 10;
/// Give up on a client that stopped reading.
const MAX_BACKLOG: usize = 8 << 20;
#[cfg(test)]
thread_local! {
    /// Largest `rbuf` seen by `read_into` on this thread.
    static MAX_RBUF: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    /// Позволяет тесту отправить ACK строго после TCP EOF.
    static CLIENT_EOF: RefCell<Option<oneshot::Sender<()>>> = const { RefCell::new(None) };
}
/// Per wake-up and client, so a flooding peer cannot starve the runtime (capture hand-off,
/// timers) or grow its buffer without bound before it is parsed.
const READ_PER_WAKEUP: usize = 64 << 10;
/// HA plus e.g. the ESPHome dashboard log viewer or aioesphomeapi tools.
const MAX_CLIENTS: usize = 4;
/// Connections that have not sent a valid hello yet.
const MAX_PENDING: usize = 4;
const HELLO_TIMEOUT: Duration = Duration::from_secs(15);
const IDLE_PING: Duration = Duration::from_secs(45);
const IDLE_DROP: Duration = Duration::from_secs(100);
const TIME_RESYNC: Duration = Duration::from_secs(6 * 3600);
const TICK_MS: u64 = 5000;
/// The SetKey reply goes out on the old session before the key file is reloaded.
const KEY_RELOAD_MS: u64 = 100;
/// Compact the write buffer once this much of it has been sent and that is most of it.
const WBUF_COMPACT: usize = 64 << 10;
/// Client buffers keep at most this much capacity once they drain after growing past
/// BUF_SHRINK_ABOVE (a burst must not pin megabytes on the Lite 2's 237 MB).
const BUF_KEEP: usize = 64 << 10;
const BUF_SHRINK_ABOVE: usize = 256 << 10;
/// Accepting is paused this long after an accept error (EMFILE, ENFILE, ENOBUFS, ENOMEM):
/// the listener stays ready, so retrying at once would spin.
const ACCEPT_RETRY_MS: u64 = 500;
/// Inside an input batch, replies are flushed early once this much is pending.
const BATCH_FLUSH: usize = 64 << 10;
/// Parsing of one read batch stops once its replies exceed this (e.g. a client asking for the
/// entity list over and over); the rest is parsed on a later wake-up, after other clients.
const BATCH_YIELD: usize = 256 << 10;

/// Accept failed for want of descriptors or memory (the listener stays ready), not because of
/// the one connection being accepted.
fn accept_exhausted(e: &io::Error) -> bool {
    matches!(
        e.raw_os_error(),
        Some(libc::EMFILE | libc::ENFILE | libc::ENOBUFS | libc::ENOMEM)
    )
}

#[cfg(test)]
thread_local! {
    /// Test seam: while set, every accept fails with EMFILE and the listener stays ready.
    pub(crate) static FAIL_ACCEPT: Cell<bool> = const { Cell::new(false) };
    /// Accept errors returned by the seam.
    pub(crate) static ACCEPT_ERRORS: Cell<u32> = const { Cell::new(0) };
}

fn poll_accept(
    listener: &TcpListener,
    cx: &mut Context<'_>,
) -> Poll<io::Result<(TcpStream, SocketAddr)>> {
    #[cfg(test)]
    if FAIL_ACCEPT.get() {
        ACCEPT_ERRORS.set(ACCEPT_ERRORS.get() + 1);
        return Poll::Ready(Err(io::Error::from_raw_os_error(libc::EMFILE)));
    }
    listener.poll_accept(cx)
}

/// State the handle reads; the actor updates it before sending the matching event.
pub(crate) struct Shared {
    pub connected: Cell<bool>,
    pub voice_subscribed: Cell<bool>,
    pub mdns_txt: RefCell<Vec<String>>,
    /// Last voice run id handed out (written by the handle only).
    pub run_seq: Cell<u64>,
}

pub(crate) enum Cmd {
    VoiceRequestStart {
        run: u64,
        phrase: String,
        announce: Option<AnnounceRoute>,
    },
    VoiceRequestStop,
    VoiceSendAudio(Vec<i16>),
    VoiceAnnounceFinished {
        route: AnnounceRoute,
        success: bool,
    },
    VoiceAnswerFinished(bool),
    SpeakerQuestionInterrupted {
        client: u64,
        token: String,
    },
    SpeakerReply {
        client: u64,
        call_id: u32,
        result: Result<Vec<u8>, String>,
    },
    RegisterWakeWord(WakeWordInfo),
    RemoveWakeWord(String),
    SetActiveWakeWords {
        request: Option<u64>,
        ids: Vec<String>,
        recovered: Option<WakeWordInfo>,
    },
    Publish(Publish),
}

pub(crate) struct Spawned {
    pub cmds: UnboundedSender<Cmd>,
    pub shared: Rc<Shared>,
    pub events: UnboundedReceiver<ApiEvent>,
}

pub(crate) fn spawn(id: DeviceIdentity, cfg: ApiConfig, listener: ApiListener) -> Spawned {
    let (server, handle) = new_server(id, cfg, listener);
    actors::spawn_actor("api", server.run());
    handle
}

fn new_server(id: DeviceIdentity, mut cfg: ApiConfig, listener: ApiListener) -> (Server, Spawned) {
    let ApiListener { socket, port } = listener;
    info!("{}", m::listening(language(), port, &id.name));
    // An empty path means "no encryption", as in the C++ configuration.
    cfg.key_path = cfg.key_path.filter(|p| !p.as_os_str().is_empty());
    let key = key::load_key(cfg.key_path.as_deref());
    let shared = Rc::new(Shared {
        connected: Cell::new(false),
        voice_subscribed: Cell::new(false),
        mdns_txt: RefCell::new(txt_records(&id, cfg.key_path.is_some(), key.has_key)),
        run_seq: Cell::new(0),
    });
    let (cmd_tx, cmd_rx) = unbounded_channel();
    let (ev_tx, ev_rx) = unbounded_channel();
    let mut timers = Timers::new();
    timers.set_repeating(Timer::Tick, TICK_MS, TICK_MS);
    timers.set_repeating(Timer::Diag, DIAG_PERIOD_MS, DIAG_PERIOD_MS);
    let mut server = Server {
        mac_plain: mac_plain(&id.mac),
        id,
        cfg,
        shared: shared.clone(),
        events: ev_tx,
        cmds: cmd_rx,
        listener: socket,
        timers,
        log_notify: Arc::new(Notify::new()),
        clients: Vec::new(),
        next_client: 0,
        rr: 0,
        key,
        voice_seq: 0,
        voice_epoch: 0,
        run: 0,
        wake_request_seq: 0,
        pending_wake_request: None,
        audio_overflowed: false,
        tx_scratch: Vec::new(),
        rx_scratch: Vec::new(),
        accept_paused: false,
        accept_failing: false,
        batch: None,
        batch_out: 0,
        voice_stale: false,
        cache: Cache::new(),
    };
    // Diagnostics for the first SubscribeStates; the Diag timer keeps them fresh.
    server.refresh_diagnostics(false);
    (
        server,
        Spawned {
            cmds: cmd_tx,
            shared,
            events: ev_rx,
        },
    )
}

/// Сокет уже слушает; передача в `spawn` не требует повторной привязки.
pub struct ApiListener {
    socket: TcpListener,
    port: u16,
}

impl ApiListener {
    /// Фактический порт, в том числе при привязке к порту 0.
    pub fn port(&self) -> u16 {
        self.port
    }
}

/// Открывает порт на всех интерфейсах IPv4 до запуска API-актора.
pub fn bind(port: u16) -> Result<ApiListener, String> {
    bind_localized(port, language())
}

fn bind_localized(port: u16, lang: Language) -> Result<ApiListener, String> {
    fn fail(message: impl std::fmt::Display) -> String {
        let message = message.to_string();
        error!("{message}");
        message
    }
    let sock = Socket::new(Domain::IPV4, Type::STREAM.nonblocking(), None)
        .map_err(|e| fail(m::socket(lang, os_error_text(&e))))?;
    let _ = sock.set_reuse_address(true);
    let addr = SocketAddr::from((Ipv4Addr::UNSPECIFIED, port));
    if let Err(e) = sock.bind(&addr.into()).and_then(|()| sock.listen(4)) {
        return Err(fail(m::bind_listen(lang, port, os_error_text(&e))));
    }
    let socket =
        TcpListener::from_std(sock.into()).map_err(|e| fail(m::socket(lang, os_error_text(&e))))?;
    let port = socket
        .local_addr()
        .map_err(|e| fail(m::bound_address(lang, os_error_text(&e))))?
        .port();
    Ok(ApiListener { socket, port })
}

/// "aabbccddeeff", as ESPHome puts it in mDNS TXT and the Noise server hello.
fn mac_plain(mac: &str) -> String {
    mac.chars()
        .filter(|&c| c != ':')
        .map(|c| {
            if ('A'..='F').contains(&c) {
                c.to_ascii_lowercase()
            } else {
                c
            }
        })
        .collect()
}

/// TXT records of `_esphomelib._tcp`.
pub(crate) fn txt_records(id: &DeviceIdentity, key_supported: bool, has_key: bool) -> Vec<String> {
    let mut txt = vec![
        format!("friendly_name={}", id.friendly_name),
        format!("version={ESPHOME_VERSION}"),
        format!("mac={}", mac_plain(&id.mac)),
        "platform=host".to_owned(),
        format!("board={}", id.board),
        "network=wifi".to_owned(),
        format!("project_name={PROJECT_NAME}"),
        format!("project_version={}", id.project_version),
    ];
    // HA reads these to ask for a key / offer to provision one before connecting.
    if key_supported {
        let field = if has_key {
            "api_encryption"
        } else {
            "api_encryption_supported"
        };
        txt.push(format!("{field}={NOISE_PROTOCOL}"));
    }
    txt
}

/// POSIX TZ string for a ParsedTimezone (GetTimeResponse field 3) without DST rules, e.g.
/// "<+0300>-3". std_offset_seconds uses the POSIX sign convention (seconds west of UTC: MSK-3 =
/// -10800). "" when the zone has DST (not representable here) or the message is malformed.
fn posix_tz_from_parsed(p: &[u8]) -> String {
    let mut std_off: i32 = 0;
    let mut has_dst = false;
    let mut r = Reader::new(p);
    while let Some(f) = r.next() {
        if f.num == 1 {
            std_off = zigzag32(f.v);
        }
        if f.num == 3 || f.num == 4 {
            let mut rr = Reader::new(f.data);
            while let Some(rf) = rr.next() {
                // DSTRule.type != NONE
                if rf.num == 3 && rf.v != 0 {
                    has_dst = true;
                }
            }
        }
    }
    if has_dst || r.error() {
        return String::new();
    }
    let east = std_off.wrapping_neg();
    let a = east.unsigned_abs();
    let sign = if east < 0 { '-' } else { '+' };
    let mut tz = format!("<{sign}{:02}{:02}>", a / 3600, a / 60 % 60);
    // POSIX offset: west-positive hours[:mm[:ss]].
    let w = std_off.unsigned_abs();
    let west = if std_off < 0 { "-" } else { "" };
    let _ = if !w.is_multiple_of(60) {
        write!(tz, "{west}{}:{:02}:{:02}", w / 3600, w / 60 % 60, w % 60)
    } else if !w.is_multiple_of(3600) {
        write!(tz, "{west}{}:{:02}", w / 3600, w / 60 % 60)
    } else {
        write!(tz, "{west}{}", w / 3600)
    };
    tz
}

/// Our levels <-> ESPHome LogLevel (DEBUG 5, INFO 3, WARN 2, ERROR 1).
fn esphome_level(level: Level) -> u32 {
    match level {
        Level::Error => 1,
        Level::Warn => 2,
        Level::Info => 3,
        Level::Debug | Level::Trace => 5,
    }
}

/// Wi-Fi drops leave half-open connections that never see a FIN. Keepalive probes detect an
/// idle dead peer in ~35 s and TCP_USER_TIMEOUT a stalled one (e.g. during mic streaming) in
/// 30 s, well before the API-level ping timeout.
fn configure_socket(stream: &TcpStream) {
    let s = SockRef::from(stream);
    let _ = s.set_tcp_nodelay(true);
    let keepalive = TcpKeepalive::new()
        .with_time(Duration::from_secs(20))
        .with_interval(Duration::from_secs(5))
        .with_retries(3);
    let _ = s.set_tcp_keepalive(&keepalive);
    let _ = s.set_tcp_user_timeout(Some(Duration::from_millis(30_000)));
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Timer {
    Tick,
    KeyReload,
    AcceptResume,
    Diag,
    WakeConfig,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Proto {
    Unknown,
    Plain,
    Noise,
}

/// What the voice owner choice and the eviction rank look at.
#[derive(Clone, Copy, Debug)]
struct Standing {
    id: u64,
    hello: bool,
    voice: bool,
    drained: bool,
    voice_wanted: u64,
    last_rx: Instant,
}

/// The voice pipeline belongs to the client that subscribed most recently among those still
/// subscribed: HA reconnecting after a Wi-Fi drop takes it from its dead socket at once, and a
/// probe or second HA that subscribes and goes away hands it back to the one before it.
fn voice_choice(clients: impl Iterator<Item = Standing>) -> Option<u64> {
    let mut want: Option<Standing> = None;
    for c in clients {
        if c.hello && c.voice_wanted != 0 && want.is_none_or(|w| c.voice_wanted > w.voice_wanted) {
            want = Some(c);
        }
    }
    want.map(|w| w.id)
}

/// При заполнении лимита сначала вытесняем клиента с разобранным вводом после EOF, затем
/// без подписки на голос, затем подписчика, затем владельца. При равном ранге — самый давний
/// по последнему входу. Возвращает кандидата и число клиентов с завершённым Hello.
fn eviction_victim(clients: impl Iterator<Item = Standing>) -> (Option<u64>, usize) {
    let rank = |c: &Standing| {
        if c.drained {
            0
        } else if c.voice {
            3
        } else if c.voice_wanted != 0 {
            2
        } else {
            1
        }
    };
    let mut victim: Option<Standing> = None;
    let mut established = 0;
    for c in clients.filter(|c| c.hello) {
        established += 1;
        if victim
            .is_none_or(|v| rank(&c) < rank(&v) || (rank(&c) == rank(&v) && c.last_rx < v.last_rx))
        {
            victim = Some(c);
        }
    }
    (victim.map(|v| v.id), established)
}

enum ReadEnd {
    Eof,
    Error,
}

struct Client {
    id: u64,
    stream: TcpStream,
    peer: String,
    rbuf: Vec<u8>,
    wbuf: Vec<u8>,
    woff: usize,
    /// Waiting for the socket to take more of `wbuf`.
    want_out: bool,
    hello: bool,
    wake_config_reads: u8,
    /// Subscribed to entity states.
    states: bool,
    update_offer: Option<Arc<str>>,
    /// Изменения предложения в очереди; смещение конца фрейма в `wbuf`.
    pending_update_offers: VecDeque<(usize, Option<Arc<str>>)>,
    /// Input left in `rbuf` by a batch that yielded (BATCH_YIELD).
    pending_input: bool,
    /// Ввод закончен; осталось разобрать уже прочитанные фреймы.
    read_end: Option<ReadEnd>,
    /// Owns the voice pipeline.
    voice: bool,
    /// Order of its SubscribeVoiceAssistant(true), 0 = not subscribed.
    voice_wanted: u64,
    /// (call_id, поколение владельца) запросов, на которые ещё отвечает контроллер.
    speaker_calls: Vec<(u32, u64)>,
    /// Close once `wbuf` is out; further input is ignored.
    close_after_flush: bool,
    connected_at: Instant,
    last_rx: Instant,
    ping_outstanding: bool,
    last_time_req: Instant,
    /// SubscribeLogsRequest level (ESPHome LogLevel), 0 = none.
    log_level: u32,
    proto: Proto,
    noise: Noise,
}

impl Client {
    fn standing(&self) -> Standing {
        Standing {
            id: self.id,
            hello: self.hello,
            voice: self.voice,
            drained: matches!(self.read_end, Some(ReadEnd::Eof)) && !self.pending_input,
            voice_wanted: if self.read_end.is_none() {
                self.voice_wanted
            } else {
                0
            },
            last_rx: self.last_rx,
        }
    }

    fn subscribes_states(&self) -> bool {
        self.hello && self.states && self.read_end.is_none() && !self.close_after_flush
    }

    fn backlog(&self) -> usize {
        self.wbuf.len() - self.woff
    }

    fn queue_update_offer(&mut self, offer: &Option<Arc<str>>) {
        let last = self
            .pending_update_offers
            .back()
            .map_or(&self.update_offer, |(_, offer)| offer);
        if last != offer {
            self.pending_update_offers
                .push_back((self.wbuf.len(), offer.clone()));
        }
    }

    fn commit_written_update_offers(&mut self) {
        while self
            .pending_update_offers
            .front()
            .is_some_and(|(end, _)| *end <= self.woff)
        {
            self.update_offer = self.pending_update_offers.pop_front().unwrap().1;
        }
    }

    /// The write buffer for appending, emptied first when everything in it went out.
    fn out(&mut self) -> &mut Vec<u8> {
        if self.woff != 0 && self.woff == self.wbuf.len() {
            self.wbuf.clear();
            self.woff = 0;
        }
        &mut self.wbuf
    }
}

/// Кодирует сообщение; возвращает `false`, если фрейм не добавлен в очередь.
fn append_frame(c: &mut Client, msg_type: u32, msg: &[u8], scratch: &mut Vec<u8>) -> bool {
    c.out();
    if c.proto != Proto::Noise {
        frame::append_plain(&mut c.wbuf, msg_type, msg);
        return true;
    }
    match c
        .noise
        .append_encrypted(&mut c.wbuf, msg_type, msg, scratch)
    {
        Ok(()) => return true,
        Err(EncryptError::NotReady) => {}
        Err(EncryptError::TooLarge) => error!(
            "{}",
            m::noise_frame_too_large(language(), msg_type, msg.len())
        ),
        Err(EncryptError::Failed) => error!("{}", m::noise_encrypt_failed(language())),
    }
    false
}

/// Finds a client whose socket is ready, starting after the one served last so that every
/// client gets its turn.
fn poll_clients(
    clients: &[Client],
    rr: &mut usize,
    cx: &mut Context<'_>,
) -> Poll<(u64, bool, bool)> {
    let n = clients.len();
    for k in 0..n {
        let i = (*rr + k) % n;
        let c = &clients[i];
        let writable = c.want_out && c.stream.poll_write_ready(cx).is_ready();
        let readable = c.read_end.is_none() && c.stream.poll_read_ready(cx).is_ready();
        // Input left over from a batch that yielded counts as readable.
        if readable || writable || c.pending_input {
            *rr = i + 1;
            return Poll::Ready((c.id, readable || c.pending_input, writable));
        }
    }
    Poll::Pending
}

enum Wake {
    Timer(Timer),
    Cmd(Cmd),
    Closed,
    Logs,
    Accept(io::Result<(TcpStream, SocketAddr)>),
    Io {
        id: u64,
        readable: bool,
        writable: bool,
    },
}

struct Server {
    id: DeviceIdentity,
    cfg: ApiConfig,
    mac_plain: String,
    shared: Rc<Shared>,
    events: UnboundedSender<ApiEvent>,
    cmds: UnboundedReceiver<Cmd>,
    listener: TcpListener,
    timers: Timers<Timer>,
    /// Log lines come from any thread; the sink only wakes the actor through this.
    log_notify: Arc<Notify>,
    /// All connections in accept order. A connection counts against MAX_CLIENTS only after a
    /// valid HelloRequest (after the Noise handshake when encrypted), and only then may it
    /// evict an established client, so port scanners and garbage cannot knock HA off.
    clients: Vec<Client>,
    next_client: u64,
    /// Round-robin start of `poll_clients`.
    rr: usize,
    key: Key,
    /// Orders voice subscriptions (`Client::voice_wanted`).
    voice_seq: u64,
    /// Меняется даже если тот же сокет позже вновь получит Assist.
    voice_epoch: u64,
    /// Run id of the last voice_request_start: the run the voice events belong to.
    run: u64,
    wake_request_seq: u64,
    pending_wake_request: Option<u64>,
    /// Mic audio stopped for this run (backlog).
    audio_overflowed: bool,
    /// Plaintext of the Noise frame being encrypted.
    tx_scratch: Vec<u8>,
    /// Decrypted Noise message being handled.
    rx_scratch: Vec<u8>,
    /// The accept branch is off until Timer::AcceptResume.
    accept_paused: bool,
    /// An accept error was logged; cleared by the next accepted connection.
    accept_failing: bool,
    /// The client whose input is being processed: replies collect in its buffer and leave in
    /// one flush at the end.
    batch: Option<u64>,
    /// Reply bytes produced by the current batch.
    batch_out: usize,
    /// The voice owner changed since the last voice_request_start: audio and stops still
    /// queued for the previous run are dropped instead of reaching the new owner (in C++ the
    /// controller ended the run inside the hook, before anything else was sent).
    voice_stale: bool,
    /// Entity states as last published.
    cache: Cache,
}

impl Server {
    async fn run(mut self) {
        loop {
            // Timers first (see pulsar_core::Timers); commands before socket work.
            let wake = tokio::select! {
                biased;
                t = self.timers.next() => Wake::Timer(t),
                cmd = self.cmds.recv() => cmd.map_or(Wake::Closed, Wake::Cmd),
                () = self.log_notify.notified() => Wake::Logs,
                r = poll_fn(|cx| poll_accept(&self.listener, cx)), if !self.accept_paused => {
                    Wake::Accept(r)
                }
                (id, readable, writable) = poll_fn(|cx| poll_clients(&self.clients, &mut self.rr, cx)) => {
                    Wake::Io { id, readable, writable }
                }
            };
            match wake {
                Wake::Timer(Timer::Tick) => self.tick(),
                Wake::Timer(Timer::KeyReload) => self.reload_key(),
                Wake::Timer(Timer::AcceptResume) => self.accept_paused = false,
                Wake::Timer(Timer::Diag) => self.refresh_diagnostics(true),
                Wake::Timer(Timer::WakeConfig) => self.finish_wake_config(),
                Wake::Cmd(cmd) => self.command(cmd),
                Wake::Closed => break,
                Wake::Logs => self.drain_logs(),
                Wake::Accept(r) => self.accept_queued(r).await,
                Wake::Io {
                    id,
                    readable,
                    writable,
                } => {
                    if writable {
                        self.flush(id);
                    }
                    if readable && self.client(id).is_some() {
                        // Buffered input from a yielded batch is parsed first; the socket
                        // is read again only once rbuf is drained (TCP backpressure).
                        let pending = self.client(id).is_some_and(|c| c.pending_input);
                        let end = if pending { None } else { self.read_into(id) };
                        self.process(id, end);
                    }
                }
            }
        }
        self.teardown();
    }

    // ------------------------------------------------------------ clients

    fn client(&mut self, id: u64) -> Option<&mut Client> {
        self.clients.iter_mut().find(|c| c.id == id)
    }

    fn ready(&self) -> bool {
        self.clients.iter().any(|c| c.hello)
    }

    fn voice_owner(&self) -> Option<&Client> {
        self.clients.iter().find(|c| c.hello && c.voice)
    }

    fn voice_client(&self) -> Option<u64> {
        self.voice_owner()
            .filter(|c| c.read_end.is_none())
            .map(|c| c.id)
    }

    /// Runs `f` for every client in accept order. `f` may close the client it is given, and
    /// no other.
    fn for_each_client(&mut self, mut f: impl FnMut(&mut Self, u64)) {
        let mut i = 0;
        while let Some(id) = self.clients.get(i).map(|c| c.id) {
            f(self, id);
            if self.clients.get(i).is_some_and(|c| c.id == id) {
                i += 1;
            }
        }
    }

    /// Updates what the handle's getters read, then sends the event.
    fn emit(&self, ev: ApiEvent) {
        self.shared.connected.set(self.ready());
        self.shared
            .voice_subscribed
            .set(self.voice_client().is_some());
        let _ = self.events.send(ev);
    }

    /// The owner changed: what the controller still sends for the old run is dropped until it
    /// starts a new one.
    fn voice_owner_event(&mut self, owner: bool) {
        if !owner {
            self.voice_epoch += 1;
        }
        self.voice_stale = true;
        self.emit(ApiEvent::VoiceSubscribed(owner));
    }

    /// Takes every queued connection in one wake-up, like the C++ accept4 loop. The accept
    /// branch comes before client I/O in the select, so a client that keeps its socket ready
    /// cannot keep HA from reconnecting; in turn accepting cannot starve the clients: the batch
    /// ends at the listen backlog (4) or tokio's per-task budget, whichever comes first (the
    /// budget makes poll_accept report Pending).
    async fn accept_queued(&mut self, mut r: io::Result<(TcpStream, SocketAddr)>) {
        loop {
            match r {
                Ok((stream, addr)) => {
                    self.accept_failing = false;
                    self.on_accept(stream, addr);
                }
                // A connection that failed on its way in (ECONNABORTED, EPROTO, EPERM, …):
                // log it and skip it, as the C++ accept loop did.
                Err(e) if !accept_exhausted(&e) => {
                    warn!("{}", m::accept(language(), os_error_text(&e)));
                }
                Err(e) => {
                    // Out of descriptors / memory: the listener stays ready, so polling it again
                    // at once would spin. Established clients keep being served meanwhile.
                    if !self.accept_failing {
                        warn!("{}", m::accept(language(), os_error_text(&e)));
                    }
                    self.accept_failing = true;
                    self.accept_paused = true;
                    self.timers.set(Timer::AcceptResume, ACCEPT_RETRY_MS);
                    return;
                }
            }
            match poll_fn(|cx| Poll::Ready(poll_accept(&self.listener, cx))).await {
                Poll::Ready(next) => r = next,
                Poll::Pending => return,
            }
        }
    }

    fn on_accept(&mut self, stream: TcpStream, addr: SocketAddr) {
        if self.clients.iter().filter(|c| !c.hello).count() >= MAX_PENDING
            && let Some(oldest) = self.clients.iter().find(|c| !c.hello).map(|c| c.id)
        {
            self.close_client(oldest, m::superseded);
        }
        configure_socket(&stream);
        let now = Instant::now();
        let peer = addr.to_string();
        info!("{}", m::connection(language(), &peer));
        self.next_client += 1;
        self.clients.push(Client {
            id: self.next_client,
            stream,
            peer,
            rbuf: Vec::new(),
            wbuf: Vec::new(),
            woff: 0,
            want_out: false,
            hello: false,
            wake_config_reads: 0,
            states: false,
            update_offer: None,
            pending_update_offers: VecDeque::new(),
            pending_input: false,
            read_end: None,
            voice: false,
            voice_wanted: 0,
            speaker_calls: Vec::new(),
            close_after_flush: false,
            connected_at: now,
            last_rx: now,
            ping_outstanding: false,
            last_time_req: now,
            log_level: 0,
            proto: Proto::Unknown,
            noise: Noise::ClientHello,
        });
    }

    fn close_client(&mut self, id: u64, why: fn(Language) -> &'static str) {
        let Some(i) = self.clients.iter().position(|c| c.id == id) else {
            return;
        };
        let c = self.clients.remove(i);
        let Client {
            stream,
            peer,
            hello,
            voice,
            log_level,
            ..
        } = c;
        drop(stream);
        let lang = language();
        if hello {
            info!("{}", m::client_disconnected(lang, &peer, why(lang)));
        } else {
            info!("{}", m::client_dropped(lang, &peer, why(lang)));
        }
        if log_level != 0 {
            self.update_log_sink();
        }
        if !hello {
            return;
        }
        if voice {
            self.voice_owner_event(false);
        }
        self.update_voice_owner();
        if !self.ready() {
            self.emit(ApiEvent::ClientDisconnected);
        }
    }

    /// Hands the pipeline to `voice_choice`'s client; events see false before true on every
    /// hand-over.
    fn update_voice_owner(&mut self) {
        let cur = self.voice_owner().map(|c| c.id);
        let want = voice_choice(self.clients.iter().map(|c| {
            let mut standing = c.standing();
            // FIN не меняет порядок уже принятых событий. Отписка, напротив, действует сразу.
            if self.batch == Some(c.id) || (c.voice && c.pending_input) {
                standing.voice_wanted = c.voice_wanted;
            }
            standing
        }));
        if cur == want {
            return;
        }
        if let Some(cur) = cur {
            let want_peer = want.and_then(|w| self.client(w)).map(|c| c.peer.clone());
            let Some(c) = self.client(cur) else { return };
            c.voice = false;
            if let Some(want_peer) = want_peer {
                info!("{}", m::voice_owner_moved(language(), &c.peer, &want_peer));
            }
            self.voice_owner_event(false);
        }
        // Unlike the C++ hook, the event cannot close clients in between.
        if let Some(c) = want.and_then(|w| self.client(w)) {
            if cur.is_none() {
                info!("{}", m::voice_owner(language(), &c.peer));
            }
            c.voice = true;
            self.voice_owner_event(true);
        }
    }

    fn make_room(&mut self) {
        let (victim, established) = eviction_victim(self.clients.iter().map(Client::standing));
        if established >= MAX_CLIENTS
            && let Some(victim) = victim
        {
            self.close_client(victim, m::replaced);
        }
    }

    // ------------------------------------------------------------ input

    /// Читает до READ_PER_WAKEUP байт; EOF и ошибки прекращают дальнейшее чтение.
    fn read_into(&mut self, id: u64) -> Option<ReadEnd> {
        let c = self.client(id)?;
        let mut buf = [0u8; 16384];
        let mut got = 0;
        let mut end = None;
        while got < READ_PER_WAKEUP {
            match c.stream.try_read(&mut buf) {
                Ok(0) => {
                    #[cfg(test)]
                    CLIENT_EOF.with(|slot| {
                        if let Some(tx) = slot.borrow_mut().take() {
                            let _ = tx.send(());
                        }
                    });
                    end = Some(ReadEnd::Eof);
                    break;
                }
                Ok(n) => {
                    c.rbuf.extend_from_slice(&buf[..n]);
                    #[cfg(test)]
                    MAX_RBUF.with(|m| m.set(m.get().max(c.rbuf.len())));
                    got += n;
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                Err(e) => {
                    warn!("{}", m::recv(language(), os_error_text(&e)));
                    end = Some(ReadEnd::Error);
                    break;
                }
            }
        }
        if got > 0 {
            c.last_rx = Instant::now();
            c.ping_outstanding = false;
        }
        end
    }

    /// Handles what `read_into` collected. Replies collect in the client's buffer and leave in
    /// one flush at the end, or earlier once BATCH_FLUSH bytes are pending (so the backlog
    /// limits in flush still bound memory); parsing stops when the client is closed.
    fn process(&mut self, id: u64, end: Option<ReadEnd>) {
        let Some(c) = self.client(id) else { return };
        let lost_logs = end.is_some() && c.log_level != 0;
        let lost_voice = end.is_some() && c.voice;
        if end.is_some() {
            c.read_end = end;
        }
        if lost_voice {
            self.shared.voice_subscribed.set(false);
        }
        if lost_logs {
            self.update_log_sink();
        }
        self.batch = Some(id);
        self.batch_out = 0;
        self.parse_input(id);
        self.batch = None;
        let Some(c) = self.client(id) else { return };
        let drained = c.read_end.is_some() && !c.pending_input;
        let read_error = drained && matches!(c.read_end, Some(ReadEnd::Error));
        if drained {
            c.rbuf = Vec::new();
            if c.voice {
                self.update_voice_owner();
            }
        }
        self.flush(id);
        if read_error {
            self.close_client(id, m::closed_by_peer);
        }
    }

    fn parse_input(&mut self, id: u64) {
        let has_key = self.key.has_key;
        let Some(c) = self.client(id) else { return };
        let buf = std::mem::take(&mut c.rbuf);
        let mut pos = 0;
        let mut yielded = false;
        while pos < buf.len() {
            let Some(c) = self.client(id) else { return };
            if c.close_after_flush {
                break;
            }
            if c.proto == Proto::Unknown {
                match buf[pos] {
                    0x01 => c.proto = Proto::Noise,
                    0x00 if !has_key => c.proto = Proto::Plain,
                    0x00 => {
                        // aioesphomeapi reports "requires encryption".
                        self.noise_reject(id, NoiseReject::BadIndicator);
                        break;
                    }
                    _ => {
                        self.close_client(id, m::bad_frame_preamble);
                        return;
                    }
                }
            }
            let used = if c.proto == Proto::Noise {
                self.noise_frame(id, &buf[pos..])
            } else {
                self.plain_frame(id, &buf[pos..])
            };
            if used == 0 {
                // Incomplete, or the client was closed / rejected.
                break;
            }
            pos += used;
            if self.batch_out > BATCH_YIELD {
                yielded = true;
                break;
            }
        }
        let Some(c) = self.client(id) else { return };
        if !c.close_after_flush {
            c.rbuf = buf;
            c.rbuf.drain(..pos);
            if c.rbuf.is_empty() && c.rbuf.capacity() > BUF_SHRINK_ABOVE {
                c.rbuf.shrink_to(BUF_KEEP);
            }
        }
        c.pending_input = yielded && !c.rbuf.is_empty();
    }

    /// Each *_frame returns the bytes consumed, 0 if the frame is incomplete or the client is
    /// gone.
    fn plain_frame(&mut self, id: u64, p: &[u8]) -> usize {
        match frame::parse_plain(p) {
            Plain::Incomplete => 0,
            Plain::BadPreamble => {
                self.close_client(id, m::bad_frame_preamble);
                0
            }
            Plain::MalformedHeader => {
                self.close_client(id, m::malformed_frame_header);
                0
            }
            Plain::TooLarge => {
                self.close_client(id, m::frame_too_large);
                0
            }
            Plain::Frame {
                msg_type,
                msg,
                used,
            } => {
                self.handle(id, msg_type, msg);
                used
            }
        }
    }

    fn noise_frame(&mut self, id: u64, p: &[u8]) -> usize {
        let Some(c) = self.client(id) else { return 0 };
        let in_handshake = c.noise.in_handshake();
        let client_hello = matches!(c.noise, Noise::ClientHello);
        match frame::parse_noise(p, in_handshake) {
            NoiseFrame::Incomplete => 0,
            NoiseFrame::BadIndicator => {
                self.noise_reject(id, NoiseReject::BadIndicator);
                0
            }
            NoiseFrame::BadHandshakeLen => {
                self.noise_reject(id, NoiseReject::BadHandshakeLen);
                0
            }
            NoiseFrame::Frame { body, used } => {
                if client_hello {
                    self.noise_start(id, body);
                } else if in_handshake {
                    self.noise_handshake(id, body);
                } else {
                    self.noise_data(id, body);
                }
                used
            }
        }
    }

    fn noise_start(&mut self, id: u64, body: &[u8]) {
        let Some(i) = self.clients.iter().position(|c| c.id == id) else {
            return;
        };
        let c = &mut self.clients[i];
        c.out();
        if let Err(e) = c.noise.start(
            body,
            &self.key.psk,
            &self.id.name,
            &self.mac_plain,
            &mut c.wbuf,
        ) {
            error!("{}", m::noise_setup(language(), e));
            self.close_client(id, m::noise_setup_failed);
        }
    }

    fn noise_handshake(&mut self, id: u64, body: &[u8]) {
        let has_key = self.key.has_key;
        let reject_all = self.key.reject_all;
        let Some(c) = self.client(id) else { return };
        if reject_all {
            warn!("{}", m::noise_wrong_key(language(), &c.peer));
            self.noise_reject(id, NoiseReject::MacFailure);
            return;
        }
        c.out();
        match c.noise.handshake(body, &mut c.wbuf) {
            Ok(()) if has_key => info!("{}", m::noise_device_key(language(), &c.peer)),
            Ok(()) => info!("{}", m::noise_provisioning_key(language(), &c.peer)),
            Err(HandshakeError::Reject(reason)) => self.noise_reject(id, reason),
            Err(HandshakeError::ReadFailed { mac: true }) => {
                warn!("{}", m::noise_wrong_key(language(), &c.peer));
                self.noise_reject(id, NoiseReject::MacFailure);
            }
            Err(HandshakeError::ReadFailed { mac: false }) => {
                warn!("{}", m::noise_protocol_error(language(), &c.peer));
                self.noise_reject(id, NoiseReject::HandshakeError);
            }
            Err(HandshakeError::SplitFailed) => self.close_client(id, m::noise_split_failed),
        }
    }

    fn noise_data(&mut self, id: u64, body: &[u8]) {
        let mut buf = std::mem::take(&mut self.rx_scratch);
        if let Some(c) = self.client(id) {
            match c.noise.decrypt(body, &mut buf) {
                Ok((msg_type, range)) => self.handle(id, msg_type, &buf[range]),
                Err(err) => self.close_client(
                    id,
                    match err {
                        DecryptError::Failed => m::noise_decrypt_failed,
                        DecryptError::ShortMessage => m::noise_message_short,
                        DecryptError::BadLength => m::noise_message_length,
                    },
                ),
            }
        }
        self.rx_scratch = buf;
    }

    /// Explicit handshake rejection (status byte 0x01 + reason), then close once flushed
    /// (process() flushes after the input batch).
    fn noise_reject(&mut self, id: u64, reason: NoiseReject) {
        let Some(c) = self.client(id) else { return };
        let lang = language();
        let explanation = match reason {
            NoiseReject::BadIndicator => m::noise_bad_indicator,
            NoiseReject::BadHandshakeLen => m::noise_bad_handshake_length,
            NoiseReject::EmptyHandshake => m::noise_empty_handshake,
            NoiseReject::BadHandshakeStatus => m::noise_bad_handshake_status,
            NoiseReject::MacFailure => m::noise_handshake_mac_failure,
            NoiseReject::HandshakeError => m::noise_handshake_error,
        };
        info!("{}", m::noise_rejected(lang, &c.peer, explanation(lang)));
        frame::append_noise_raw(c.out(), &[b"\x01", reason.wire().as_bytes()]);
        c.close_after_flush = true;
    }

    // ------------------------------------------------------------ output

    fn send_msg(&mut self, id: u64, msg_type: u32, w: &Writer) {
        self.send_msg_with(id, msg_type, w, |_| {});
    }

    fn send_msg_with(
        &mut self,
        id: u64,
        msg_type: u32,
        w: &Writer,
        on_frame: impl FnOnce(&mut Client),
    ) {
        let Some(c) = self.clients.iter_mut().find(|c| c.id == id) else {
            return;
        };
        if !append_frame(c, msg_type, w.data(), &mut self.tx_scratch) {
            return;
        }
        on_frame(c);
        if self.batch == Some(id) {
            self.batch_out += w.data().len();
        }
        // Replies to input go out together when process() flushes after the batch, unless they
        // pile up: requests that each produce a lot (repeated hellos, entity lists) must still
        // meet the backlog limit of flush within one batch.
        if self.batch != Some(id) || c.backlog() >= BATCH_FLUSH {
            self.flush(id);
        }
    }

    fn flush(&mut self, id: u64) {
        let parsing = self.batch == Some(id);
        let Some(c) = self.client(id) else { return };
        while c.woff < c.wbuf.len() {
            match c.stream.try_write(&c.wbuf[c.woff..]) {
                Ok(0) => {
                    warn!("{}", m::send_zero(language()));
                    self.close_client(id, m::write_error);
                    return;
                }
                Ok(n) => c.woff += n,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    if c.backlog() > MAX_BACKLOG {
                        self.close_client(id, m::client_not_reading);
                        return;
                    }
                    c.commit_written_update_offers();
                    if c.woff > WBUF_COMPACT && c.woff * 2 > c.wbuf.len() {
                        c.wbuf.drain(..c.woff);
                        for (end, _) in &mut c.pending_update_offers {
                            *end -= c.woff;
                        }
                        c.woff = 0;
                    }
                    c.want_out = true;
                    return;
                }
                Err(e) => {
                    warn!("{}", m::send(language(), os_error_text(&e)));
                    self.close_client(id, m::write_error);
                    return;
                }
            }
        }
        c.commit_written_update_offers();
        c.wbuf.clear();
        if c.wbuf.capacity() > BUF_SHRINK_ABOVE {
            c.wbuf.shrink_to(BUF_KEEP);
        }
        c.woff = 0;
        c.want_out = false;
        if c.close_after_flush {
            self.close_client(id, m::disconnect_requested);
        } else if matches!(c.read_end, Some(ReadEnd::Eof))
            && !parsing
            && !c.pending_input
            && c.wake_config_reads == 0
        {
            self.close_client(id, m::closed_by_peer);
        }
    }

    // ------------------------------------------------------------ timers

    fn tick(&mut self) {
        let now = Instant::now();
        self.for_each_client(|s, id| {
            let Some(c) = s.client(id) else { return };
            if !c.hello {
                if now.saturating_duration_since(c.connected_at) > HELLO_TIMEOUT {
                    s.close_client(id, m::no_hello);
                }
                return;
            }
            let idle = now.saturating_duration_since(c.last_rx);
            if idle > IDLE_DROP {
                s.close_client(id, m::keepalive_timeout);
                return;
            }
            if c.read_end.is_some() {
                return;
            }
            if idle > IDLE_PING && !c.ping_outstanding {
                c.ping_outstanding = true;
                s.send_msg(id, msg::PING_REQ, &Writer::new());
            }
            if s.client(id)
                .is_some_and(|c| now.saturating_duration_since(c.last_time_req) >= TIME_RESYNC)
            {
                s.request_time(id);
            }
        });
    }

    fn request_time(&mut self, id: u64) {
        let Some(c) = self.client(id) else { return };
        c.last_time_req = Instant::now();
        self.send_msg(id, msg::GET_TIME_REQ, &Writer::new());
    }

    /// NoiseEncryptionSetKeyRequest: an empty key clears it. Like ESPHome, the reply goes out
    /// on the old session, then every connection is closed so that only clients holding the
    /// new key (or plaintext ones, after a clear) get back in.
    fn set_key(&mut self, b64: &[u8]) -> bool {
        match key::set_key(self.cfg.key_path.as_deref(), b64, &self.key) {
            SetKey::Rejected => false,
            SetKey::Unchanged => true,
            SetKey::Changed => {
                self.timers.set(Timer::KeyReload, KEY_RELOAD_MS);
                true
            }
        }
    }

    fn reload_key(&mut self) {
        self.key = key::load_key(self.cfg.key_path.as_deref());
        let txt = txt_records(&self.id, self.cfg.key_path.is_some(), self.key.has_key);
        self.shared.mdns_txt.replace(txt.clone());
        self.emit(ApiEvent::MdnsTxtChanged(txt));
        warn!("{}", m::key_changed_disconnect(language()));
        self.for_each_client(|s, id| {
            let Some(c) = s.client(id) else { return };
            if c.hello {
                c.close_after_flush = true;
                s.send_msg(id, msg::DISCONNECT_REQ, &Writer::new());
            } else {
                s.close_client(id, m::key_changed);
            }
        });
    }

    // ------------------------------------------------------------ logs

    fn update_log_sink(&self) {
        let want = self
            .clients
            .iter()
            .filter(|c| c.hello && c.read_end.is_none())
            .map(|c| c.log_level)
            .max()
            .unwrap_or(0);
        let min = match want {
            0 => return pulsar_core::set_log_sink(None, None),
            5.. => Level::Debug,
            3 | 4 => Level::Info,
            2 => Level::Warn,
            1 => Level::Error,
        };
        pulsar_core::set_log_sink(Some(min), Some(self.log_notify.clone()));
    }

    fn drain_logs(&mut self) {
        for line in pulsar_core::take_log_lines() {
            let level = esphome_level(line.level);
            let mut w = Writer::new();
            w.u32(1, level, true);
            w.str(3, &line.text, true);
            self.for_each_client(|s, id| {
                if s.client(id)
                    .is_some_and(|c| c.hello && c.read_end.is_none() && c.log_level >= level)
                {
                    s.send_msg(id, msg::SUBSCRIBE_LOGS_RESP, &w);
                }
            });
        }
    }

    // ------------------------------------------------------------ dispatch

    fn handle(&mut self, id: u64, msg_type: u32, p: &[u8]) {
        let mut r = Reader::new(p);
        let Some(c) = self.client(id) else { return };
        if !c.hello
            && !matches!(
                msg_type,
                msg::HELLO_REQ | msg::DISCONNECT_REQ | msg::PING_REQ
            )
        {
            warn!("{}", m::before_hello(language(), msg_type));
            self.close_client(id, m::protocol_violation);
            return;
        }
        match msg_type {
            msg::HELLO_REQ => {
                let mut info = String::new();
                let (mut major, mut minor) = (0, 0);
                while let Some(f) = r.next() {
                    match f.num {
                        1 => info = f.str(),
                        2 => major = f.u32(),
                        3 => minor = f.u32(),
                        _ => {}
                    }
                }
                let first = !c.hello;
                let mut w = Writer::new();
                w.u32(1, API_MAJOR, false);
                w.u32(2, API_MINOR, false);
                w.str(3, &format!("pulsar {}", self.id.project_version), true);
                w.str(4, &self.id.name, true);
                if first {
                    self.make_room();
                }
                self.send_msg(id, msg::HELLO_RESP, &w);
                let Some(c) = self.client(id) else { return };
                info!("{}", m::hello(language(), &info, major, minor, &c.peer));
                if first {
                    c.hello = true;
                    self.emit(ApiEvent::ClientConnected { client_info: info });
                    self.request_time(id);
                }
            }
            msg::DISCONNECT_REQ => {
                c.close_after_flush = true;
                self.send_msg(id, msg::DISCONNECT_RESP, &Writer::new());
            }
            msg::DISCONNECT_RESP => self.close_client(id, m::disconnect_acknowledged),
            msg::PING_REQ => self.send_msg(id, msg::PING_RESP, &Writer::new()),
            msg::PING_RESP => {}
            msg::SUBSCRIBE_LOGS_REQ => {
                let mut level = 0;
                while let Some(f) = r.next() {
                    if f.num == 1 {
                        level = f.u32();
                    }
                }
                info!("{}", m::log_subscription(language(), &c.peer, level));
                c.log_level = level;
                self.update_log_sink();
            }
            msg::GET_TIME_RESP => {
                let mut epoch = 0;
                let mut tz = String::new();
                let mut parsed = None;
                while let Some(f) = r.next() {
                    if f.num == 1 {
                        epoch = f.u32();
                    }
                    if f.num == 2 {
                        tz = f.str();
                    }
                    if f.num == 3 && f.wt == WireType::Len {
                        parsed = Some(f.data);
                    }
                }
                if tz.is_empty()
                    && let Some(parsed) = parsed
                {
                    tz = posix_tz_from_parsed(parsed);
                }
                info!("{}", m::time(language(), epoch, &tz));
                if epoch != 0 {
                    self.emit(ApiEvent::Time {
                        epoch,
                        posix_tz: tz,
                    });
                }
            }
            msg::SUBSCRIBE_VA_REQ => {
                let mut sub = false;
                let mut flags = 0;
                while let Some(f) = r.next() {
                    if f.num == 1 {
                        sub = f.boolean();
                    }
                    if f.num == 2 {
                        flags = f.u32();
                    }
                }
                let seq = if sub {
                    info!("{}", m::voice_subscribed(language(), &c.peer, flags));
                    self.voice_seq += 1;
                    self.voice_seq
                } else {
                    info!("{}", m::voice_unsubscribed(language(), &c.peer, flags));
                    0
                };
                if let Some(c) = self.client(id) {
                    c.voice_wanted = seq;
                }
                self.update_voice_owner();
            }
            msg::VA_RESPONSE => {
                // Answers to our requests only come from the pipeline owner.
                if !c.voice {
                    return;
                }
                let mut port = 0;
                let mut failed = false;
                while let Some(f) = r.next() {
                    if f.num == 1 {
                        port = f.u32();
                    }
                    if f.num == 2 {
                        failed = f.boolean();
                    }
                }
                if failed {
                    warn!("{}", m::voice_pipeline_failed(language()));
                    self.emit(ApiEvent::VoiceStartFailed { run: self.run });
                } else {
                    let via = if port != 0 { "UDP" } else { "API" };
                    info!("{}", m::voice_pipeline_started(language(), via));
                }
            }
            msg::NOISE_SET_KEY_REQ => {
                let mut b64: &[u8] = &[];
                while let Some(f) = r.next() {
                    if f.num == 1 {
                        b64 = f.data;
                    }
                }
                let mut w = Writer::new();
                w.boolean(1, self.set_key(key::trim(b64)), false);
                self.send_msg(id, msg::NOISE_SET_KEY_RESP, &w);
            }
            _ => {
                if !self.handle_entities(id, msg_type, &mut r, p.len()) {
                    // Restart: the C++ server could already be gone here.
                    return;
                }
            }
        }
        if r.error() {
            warn!("{}", m::malformed_payload(language(), msg_type));
        }
    }

    // ------------------------------------------------------------ voice (handle commands)

    fn command(&mut self, cmd: Cmd) {
        match cmd {
            Cmd::VoiceRequestStart {
                run,
                phrase,
                announce,
            } => {
                if let Some(route) = announce {
                    let allowed = route.voice.is_some_and(|(epoch, expires)| {
                        epoch == self.voice_epoch
                            && Instant::now() < expires
                            && self.voice_client() == Some(route.client)
                    });
                    self.voice_announce_finished(route.client, allowed);
                    // send_msg может закрыть соединение уже после проверки.
                    if !allowed || self.voice_client() != Some(route.client) {
                        self.voice_stale = true;
                        self.emit(ApiEvent::VoiceStartFailed { run });
                        return;
                    }
                }
                self.voice_request_start(run, &phrase);
            }
            // Stale: meant for the run of the previous owner.
            Cmd::VoiceRequestStop | Cmd::VoiceSendAudio(_) | Cmd::VoiceAnswerFinished(_)
                if self.voice_stale => {}
            Cmd::VoiceRequestStop => self.voice_request_stop(),
            Cmd::VoiceSendAudio(pcm) => self.voice_send_audio(&pcm),
            Cmd::VoiceAnnounceFinished { route, success } => {
                self.voice_announce_finished(route.client, success);
            }
            Cmd::VoiceAnswerFinished(success) => {
                if let Some(client) = self.voice_client() {
                    self.voice_announce_finished(client, success);
                }
            }
            Cmd::RemoveWakeWord(id) => {
                if self.cfg.has_custom_wake
                    && id.starts_with("custom:")
                    && !self.cfg.active_wake_words.contains(&id)
                {
                    self.cfg.wake_words.retain(|w| w.id != id);
                    if let Some(client) = self.voice_client() {
                        self.close_client(client, m::superseded);
                    }
                }
            }
            Cmd::RegisterWakeWord(word) => {
                if self.cfg.has_custom_wake
                    && !self
                        .cfg
                        .wake_words
                        .iter()
                        .any(|w| w.id == word.id || w.phrase == word.phrase)
                {
                    self.cfg.wake_words.push(word);
                    // HA запрашивает каталог при подписке и после VA_SET_CONFIG.
                    if let Some(client) = self.voice_client() {
                        self.close_client(client, m::superseded);
                    }
                }
            }
            Cmd::SetActiveWakeWords {
                request,
                ids,
                recovered,
            } => {
                if let Some(word) = recovered
                    && !self.cfg.wake_words.iter().any(|known| known.id == word.id)
                {
                    self.cfg.wake_words.push(word);
                }
                let late = self.cfg.has_custom_wake
                    && request == Some(self.wake_request_seq)
                    && self.pending_wake_request.is_none()
                    && self.cfg.active_wake_words != ids;
                self.cfg.active_wake_words = ids;
                if late && let Some(client) = self.voice_client() {
                    self.close_client(client, m::superseded);
                }
                if request.is_some() && request == self.pending_wake_request {
                    self.timers.cancel(Timer::WakeConfig);
                    self.finish_wake_config();
                }
            }
            Cmd::SpeakerQuestionInterrupted { client, token } => {
                self.speaker_question_interrupted(client, &token);
            }
            Cmd::SpeakerReply {
                client,
                call_id,
                result,
            } => self.speaker_reply(client, call_id, result),
            Cmd::Publish(p) => self.publish(p),
        }
    }

    /// `phrase` empty: started by the button or to continue a conversation.
    fn voice_request_start(&mut self, run: u64, phrase: &str) {
        self.run = run;
        self.voice_stale = false;
        let Some(vc) = self.voice_client() else {
            warn!("{}", m::voice_no_subscriber(language()));
            return;
        };
        let mut audio = Writer::new();
        audio.u32(1, 0, false); // noise_suppression_level
        audio.u32(2, 0, false); // auto_gain
        audio.flt(3, 1.0, false); // volume_multiplier
        let mut w = Writer::new();
        w.boolean(1, true, false); // start
        w.u32(3, 0, false); // flags: wake word handled on the device, VAD in HA
        w.msg(4, &audio);
        w.str(5, phrase, false);
        self.audio_overflowed = false;
        self.send_msg(vc, msg::VA_REQUEST, &w);
    }

    fn voice_request_stop(&mut self) {
        let Some(vc) = self.voice_client() else {
            return;
        };
        let mut w = Writer::new();
        w.boolean(1, false, false);
        self.send_msg(vc, msg::VA_REQUEST, &w);
    }

    /// 16 kHz mono S16LE while the pipeline listens.
    fn voice_send_audio(&mut self, pcm: &[i16]) {
        let Some(vc) = self.voice_client() else {
            return;
        };
        if pcm.is_empty() || self.audio_overflowed {
            return;
        }
        // A hole in the utterance would make HA transcribe garbage: end the run instead.
        if self
            .client(vc)
            .is_some_and(|c| c.backlog() > AUDIO_BACKLOG_LIMIT)
        {
            warn!("{}", m::voice_backlog(language()));
            self.audio_overflowed = true;
            self.voice_request_stop();
            self.emit(ApiEvent::VoiceAudioOverflow { run: self.run });
            return;
        }
        let mut w = Writer::new();
        w.pcm16(1, pcm);
        self.send_msg(vc, msg::VA_AUDIO, &w);
    }

    fn voice_announce_finished(&mut self, client: u64, success: bool) {
        let mut w = Writer::new();
        w.boolean(1, success, false);
        self.send_msg(client, msg::VA_ANNOUNCE_FINISHED, &w);
    }

    // ------------------------------------------------------------ teardown

    /// The handles are gone (daemon exit): no events from here.
    fn teardown(&mut self) {
        pulsar_core::set_log_sink(None, None);
        for mut c in std::mem::take(&mut self.clients) {
            if !c.hello {
                continue;
            }
            // Best effort, the runtime is shutting down: with a DisconnectRequest HA treats
            // the close as expected and reconnects quietly once the daemon is back.
            append_frame(&mut c, msg::DISCONNECT_REQ, &[], &mut self.tx_scratch);
            let Ok(mut s) = c.stream.into_std() else {
                continue;
            };
            let _ = s.write(&c.wbuf[c.woff..]);
            let _ = s.shutdown(Shutdown::Write);
            // Unread input at close() makes the kernel send RST, which may discard what was
            // just sent.
            let mut buf = [0u8; 4096];
            while matches!(s.read(&mut buf), Ok(n) if n > 0) {}
        }
    }
}

#[cfg(test)]
mod tests;
