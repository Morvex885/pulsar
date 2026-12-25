//! Решения контроллера, зависящие только от входов (controller.cpp), вынесены отдельно ради
//! хостовых тестов. Исключение — `wake_word_names`: читает каталог моделей, тест — на временном
//! каталоге.

use std::collections::BTreeMap;
use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt as _;
use std::path::Path;

use log::warn;
use pulsar_audio::ModelId;
use pulsar_audio::engine::MODEL_FILES;

use pulsar_core::i18n::language;
use pulsar_core::model::Model;
use pulsar_esphome::{DeviceIdentity, MediaState, VaEvent};
use pulsar_hw::{InputEvent, Rgb};
use pulsar_media::PlayState;

use crate::messages;
use crate::settings::Settings;

/// After the wake word a stock command ("Алиса, громче") is handled locally if it is heard
/// within this window; the HA pipeline is then cancelled.
pub const COMMAND_AFTER_WAKE_MS: i64 = 2500;

/// Music paused on this station, or whose Sendspin stream ended (pause or stop in Music
/// Assistant), stays its own this long: without the wake word the transport and volume words
/// still act on it.
pub const PAUSED_MUSIC_MS: i64 = 2 * 60 * 60 * 1000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Idle,
    Listening,
    Processing,
    Speaking,
}

/// C++ `std::min`: `b < a ? b : a` (a NaN `b` gives `a`).
pub fn cxx_min(a: f32, b: f32) -> f32 {
    if b < a { b } else { a }
}

/// C++ `std::max`: `a < b ? b : a` (a NaN `b` gives `a`).
pub fn cxx_max(a: f32, b: f32) -> f32 {
    if a < b { b } else { a }
}

/// C++ `std::clamp`: a NaN passes through.
pub fn cxx_clamp(v: f32, lo: f32, hi: f32) -> f32 {
    if v < lo {
        lo
    } else if hi < v {
        hi
    } else {
        v
    }
}

/// Base ports and `PULSAR_PORT_OFFSET` (a test instance next to the running daemon).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Ports {
    pub offset: u16,
    pub api: u16,
    pub sendspin: u16,
    pub deconz: u16,
    pub arbiter: u16,
}

pub const API_PORT: u16 = 6053;
pub const SENDSPIN_PORT: u16 = 8928;
/// deCONZ-protocol Zigbee coordinator (ZHA socket:// / Zigbee2MQTT tcp://); 6638 is the port
/// network Zigbee coordinators conventionally use.
pub const DECONZ_PORT: u16 = 6638;
pub const ARBITER_PORT: u16 = 6054;

/// `offset`: the variable's value, None when unset. None: not a u16, or a port overflows.
pub fn ports(offset: Option<&OsStr>) -> Option<Ports> {
    let offset = match offset {
        None => 0,
        Some(s) => s.to_str()?.parse::<u16>().ok()?,
    };
    Some(Ports {
        offset,
        api: API_PORT.checked_add(offset)?,
        sendspin: SENDSPIN_PORT.checked_add(offset)?,
        deconz: DECONZ_PORT.checked_add(offset)?,
        arbiter: ARBITER_PORT.checked_add(offset)?,
    })
}

/// C++ `state_path_.substr(0, rfind('/'))`, "." without a slash.
pub fn state_dir(state_path: &OsStr) -> std::path::PathBuf {
    let b = state_path.as_bytes();
    match b.iter().rposition(|&c| c == b'/') {
        Some(i) => OsStr::from_bytes(&b[..i]).into(),
        None => ".".into(),
    }
}

/// `<dir>/<name>` as the C++ string concatenation (`dir + "/" + name`).
pub fn in_dir(dir: &std::path::Path, name: &str) -> std::path::PathBuf {
    let mut s = dir.as_os_str().to_owned();
    s.push("/");
    s.push(name);
    s.into()
}

/// The ESPHome device: `host_prefix` + the last 6 hex digits of the wlan0 MAC (lowercase), the
/// MAC itself in uppercase. `mac_line`: the first line of /sys/class/net/wlan0/address.
pub fn identity(
    model: &Model,
    mac_line: &str,
    version: &str,
    compilation_time: &str,
) -> DeviceIdentity {
    let mac = mac_line.to_ascii_uppercase();
    let plain: String = mac
        .chars()
        .filter(|&c| c != ':')
        .map(|c| c.to_ascii_lowercase())
        .collect();
    let suffix = if plain.len() >= 6 {
        &plain[plain.len() - 6..]
    } else {
        &plain[..]
    };
    DeviceIdentity {
        name: format!("{}{suffix}", model.host_prefix),
        friendly_name: model.friendly_name.into(),
        mac,
        model: model.model_name.into(),
        board: model.codename.into(),
        manufacturer: "Yandex".into(),
        project_version: version.into(),
        compilation_time: compilation_time.into(),
    }
}

/// The volume to start with and whether it was migrated from `volume=` of an earlier build
/// (then persisted). `volume2=` is authoritative; `volume=` keeps the raw level of the
/// pre-curve mapping (`from_legacy`), or of the stock curve for `volume_curve=2`. With neither,
/// the speaker's own volume, but never loud: on the Lite 2 the softvol control is at 0 dB
/// (100 %) after boot until the Yandex stack sets it; 0.3 is stock level 6 of 20.
pub fn initial_volume(
    has_volume: bool,
    volume: f32,
    volume_legacy: f32,
    legacy_on_stock: bool,
    mixer_volume: f32,
    from_legacy: impl Fn(f32) -> f32,
) -> (f32, bool) {
    if has_volume {
        (volume, false)
    } else if volume_legacy >= 0.0 {
        let v = if legacy_on_stock {
            cxx_min(1.0, volume_legacy)
        } else {
            from_legacy(volume_legacy)
        };
        (v, true)
    } else {
        (cxx_min(mixer_volume, 0.3), false)
    }
}

/// `led_show` colour: "" = white, else `#RRGGBB` or `RRGGBB`. None: malformed.
pub fn parse_led_color(color: &str) -> Option<Rgb> {
    if color.is_empty() {
        return Some(Rgb {
            r: 255,
            g: 255,
            b: 255,
        });
    }
    let hex = color.strip_prefix('#').unwrap_or(color);
    if hex.len() != 6 || !hex.bytes().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }
    let v = u32::from_str_radix(hex, 16).ok()?;
    Some(Rgb {
        r: (v >> 16) as u8,
        g: (v >> 8) as u8,
        b: v as u8,
    })
}

/// An HA voice timer as the controller keeps it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HaTimer {
    pub active: bool,
    /// While active.
    pub end_ms: i64,
    /// While paused.
    pub seconds_left: u32,
}

/// The timer the clock shows: the running one that ends first, else the paused one with the
/// least time left; ties go to the smallest id. Timers that ran out locally (HA's FINISHED
/// follows) are skipped. Returns its id, data and the ms left.
pub fn pick_timer(timers: &BTreeMap<String, HaTimer>, now: i64) -> Option<(&str, HaTimer, i64)> {
    let mut best: Option<(&str, HaTimer, i64)> = None;
    for (id, tm) in timers {
        let left = if tm.active {
            tm.end_ms - now
        } else {
            i64::from(tm.seconds_left) * 1000
        };
        if left <= 0 {
            continue;
        }
        let better = match &best {
            None => true,
            Some((_, b, bl)) => (tm.active && !b.active) || (tm.active == b.active && left < *bl),
        };
        if better {
            best = Some((id, *tm, left));
        }
    }
    best
}

/// Stock command spotter words.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum VoiceCommand {
    Stop,
    Pause,
    Resume,
    Like,
    Dislike,
    Louder,
    Quieter,
    Next,
    Prev,
    Bluetooth(bool),
}

/// None: TV navigation, "включи свет" etc., left to Home Assistant.
pub fn command_of(word: &str) -> Option<VoiceCommand> {
    Some(match word {
        "стоп" | "хватит" => VoiceCommand::Stop,
        "пауза" => VoiceCommand::Pause,
        "продолжи" | "играй" => VoiceCommand::Resume,
        "лайк" => VoiceCommand::Like,
        "дизлайк" => VoiceCommand::Dislike,
        "громче" => VoiceCommand::Louder,
        "тише" => VoiceCommand::Quieter,
        "дальше" | "следующий" => VoiceCommand::Next,
        "назад" => VoiceCommand::Prev,
        "включи блютуз" => VoiceCommand::Bluetooth(true),
        "выключи блютуз" => VoiceCommand::Bluetooth(false),
        _ => return None,
    })
}

pub(super) fn command_cancels_wake(command: VoiceCommand) -> bool {
    !matches!(
        command,
        VoiceCommand::Resume | VoiceCommand::Like | VoiceCommand::Dislike
    )
}

pub(super) fn hold_command(has_bt: bool, held: &str, command: Option<VoiceCommand>) -> bool {
    if has_bt {
        return held.is_empty();
    }
    command.is_some_and(|c| {
        command_cancels_wake(c) || !command_of(held).is_some_and(command_cancels_wake)
    })
}

/// Стоп-команда в готовом тексте STT — запасной путь, когда командный спотер пропустил слово.
/// Фраза сверяется целиком: «хватит ли времени» остаётся запросом к HA. Повтор («стоп, стоп») —
/// тоже команда; одно обращение впереди допускается на случай, если wake word попал в звук.
pub fn stt_stop(text: &str) -> bool {
    let text = text.to_lowercase();
    let sep = |c: char| {
        c.is_whitespace()
            || c.is_ascii_punctuation()
            || matches!(c, '«' | '»' | '\u{2010}'..='\u{2027}' | '‹' | '›')
    };
    let mut words = text.split(sep).filter(|w| !w.is_empty()).peekable();
    words.next_if(|w| {
        matches!(
            *w,
            "алиса" | "яндекс" | "alisa" | "alice" | "yandex" | "yasmina" | "ясмина"
        )
    });
    words.peek().is_some() && words.all(|w| matches!(w, "стоп" | "хватит" | "stop"))
}

/// Окно после wake word, открывшего этот диалог (у диалога от кнопки, продолжения и HA окна нет).
/// PROCESSING входит: HA может завершить короткую фразу «Алиса, громче» раньше подтверждения
/// командного спотера.
pub fn after_wake(phase: Phase, wake_dialog: bool, now: i64, listen_started_ms: i64) -> bool {
    wake_dialog
        && matches!(phase, Phase::Listening | Phase::Processing)
        && now - listen_started_ms < COMMAND_AFTER_WAKE_MS
}

/// Первое слово расходует окно Bluetooth. Для слов Assist даже окно Bluetooth без Assist
/// считается wake: иначе «Алиса, продолжи» могло бы стать отдельной локальной командой.
pub(super) fn command_wake(
    command: Option<VoiceCommand>,
    voice_wake: bool,
    bluetooth_until_ms: &mut i64,
    now_ms: i64,
) -> bool {
    let bluetooth_wake = now_ms < std::mem::take(bluetooth_until_ms);
    match command {
        Some(VoiceCommand::Bluetooth(_)) => bluetooth_wake,
        Some(c) => voice_wake || (bluetooth_wake && !command_cancels_wake(c)),
        None => false,
    }
}

/// Music of this station: playing or loading on the HA media channel or as a Sendspin stream, or
/// paused / ended less than PAUSED_MUSIC_MS ago (Sendspin: its server still connected).
/// `*_since`: when the media channel paused / the Sendspin stream ended; None = not since start.
pub fn owns_music(
    now: i64,
    music: PlayState,
    music_paused_since: Option<i64>,
    sendspin_streaming: bool,
    sendspin_connected: bool,
    sendspin_ended_since: Option<i64>,
) -> bool {
    let recent = |t: Option<i64>| t.is_some_and(|t| now - t < PAUSED_MUSIC_MS);
    matches!(music, PlayState::Playing | PlayState::Loading)
        || (music == PlayState::Paused && recent(music_paused_since))
        || sendspin_streaming
        || (sendspin_connected && recent(sendspin_ended_since))
}

/// У командных слов нет арбитража между станциями: каждая станция, что их слышит, действует.
/// Без wake-слова станция принимает «стоп» (останавливает только то, что играет сама), слова
/// громкости — пока звучит (ответ, объявление, звонок таймера) или владеет музыкой, и транспорт —
/// только для своей музыки, оценки — только для активного потока Sendspin без звука Bluetooth.
/// «Играй», «продолжи» и оценки после wake-слова оставляем Assist. В диалоге за пределами окна (`in_dialog`:
/// LISTENING / PROCESSING без `after_wake`) проходит только «стоп» и отменяет диалог:
/// остальные слова — часть запроса. Принятый компромисс: «стоп»-слово внутри запроса
/// («хватит ли …») тоже отменяет диалог.
/// Для Bluetooth передаётся только отдельное подтверждённое wake-окно, а не окно диалога HA.
pub fn command_allowed(
    c: VoiceCommand,
    wake: bool,
    in_dialog: bool,
    sounding: bool,
    music_source_matches: bool,
) -> bool {
    if wake {
        return command_cancels_wake(c);
    }
    if in_dialog {
        return c == VoiceCommand::Stop;
    }
    match c {
        VoiceCommand::Bluetooth(_) => false,
        VoiceCommand::Stop => true,
        VoiceCommand::Louder | VoiceCommand::Quieter => sounding || music_source_matches,
        VoiceCommand::Pause
        | VoiceCommand::Resume
        | VoiceCommand::Next
        | VoiceCommand::Prev
        | VoiceCommand::Like
        | VoiceCommand::Dislike => music_source_matches,
    }
}

/// HA media player state. ANNOUNCING only for HA announcements, not for earcons, timer alarms or
/// pipeline TTS on the same channel.
pub fn media_state(announcing: bool, music: PlayState, sendspin_streaming: bool) -> MediaState {
    if announcing {
        return MediaState::Announcing;
    }
    match music {
        PlayState::Playing | PlayState::Loading => MediaState::Playing,
        PlayState::Paused if sendspin_streaming => MediaState::Playing,
        PlayState::Paused => MediaState::Paused,
        _ if sendspin_streaming => MediaState::Playing,
        _ => MediaState::Idle,
    }
}

/// Проба звука ожидания приглушает музыку и вне диалога.
pub fn want_duck(
    phase: Phase,
    announcing: bool,
    timer_ringing: bool,
    closing_earcon: bool,
    thinking_sound: bool,
) -> bool {
    phase != Phase::Idle || announcing || timer_ringing || closing_earcon || thinking_sound
}

/// Что вход в LISTENING делает с каналом ANNOUNCE.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WakeCue {
    /// Не трогать канал при автоматическом старте с выключенным звуком.
    Keep,
    /// Звук активации; его play() обрывает то, что ещё звучит.
    Sound,
    /// Звук активации выключен: то, что ещё звучит (earcon ошибки или отмены), обрывается,
    /// иначе оно попадёт в запись для STT.
    Cut,
}

pub fn wake_cue(explicit: bool, wake_sound: bool) -> WakeCue {
    match (explicit, wake_sound) {
        (_, true) => WakeCue::Sound,
        (true, false) => WakeCue::Cut,
        (false, false) => WakeCue::Keep,
    }
}

/// Сигнал отсутствия ответа не должен обрывать объявление, ответ, звонок или другой earcon.
pub fn want_no_reply_cue(
    phase: Phase,
    wake_sound: bool,
    announcing: bool,
    timer_ringing: bool,
    closing_earcon: bool,
) -> bool {
    wake_sound && phase != Phase::Speaking && !announcing && !timer_ringing && !closing_earcon
}

/// A local volume change clicks on ANNOUNCE, which also carries the answer, announcements, the
/// timer ring, closing earcons and the wake earcon: a new play() there cuts whatever plays. In
/// LISTENING and while arbitrating the microphone audio goes to HA's speech-to-text. A level
/// that stayed put (held key at 0 or 1) does not click; levels compare in whole percent, since
/// builds before the level-grid steps saved drifted volumes such as 7.45e-9 (one 5 % step short
/// of 0) to state.conf. `before` / `after`: (volume, muted).
pub fn want_volume_click(
    before: (f32, bool),
    after: (f32, bool),
    phase: Phase,
    arbitrating: bool,
    announcing: bool,
    timer_ringing: bool,
    closing_earcon: bool,
) -> bool {
    let percent = |v: f32| (v * 100.0).round() as i32;
    (percent(before.0), before.1) != (percent(after.0), after.1)
        && matches!(phase, Phase::Idle | Phase::Processing)
        && !arbitrating
        && !announcing
        && !timer_ringing
        && !closing_earcon
}

/// The software mute (`mic_muted=`) after HA sets the "Microphones" switch (`on` = listening).
/// The mute button's mute does not depend on the network or HA, so HA cannot lift it: "on"
/// under it leaves the software mute as it was.
pub fn sw_mute_after_switch(on: bool, sw_muted: bool, hw_muted: bool) -> bool {
    if on && hw_muted { sw_muted } else { !on }
}

/// Только физическое снятие блокировки отменяет mute из HA; переоткрытие устройства — нет.
pub fn sw_mute_after_hw_event(sw_muted: bool, event: InputEvent) -> bool {
    sw_muted && !matches!(event, InputEvent::Mute(false))
}

pub(super) struct PendingCheck {
    pub id: u64,
    pub requested: Option<String>,
}

// ESPHome не передаёт версию в команде. Сверяем предложение соединения с последним
// результатом проверки, в том числе когда команда уже стояла в очереди контроллера.
pub(super) fn manual_update(
    pending: &mut Option<PendingCheck>,
    requested: String,
    release: &str,
    current: &str,
) -> bool {
    if requested != release || !pulsar_update::release_newer(release, current).0 {
        return false;
    }
    if let Some(check) = pending {
        check.requested = Some(requested);
        return false;
    }
    true
}

/// Restarting cuts off whatever plays: automatic installs wait for silence. Перезапуск сбросил бы
/// и идущую запись голоса: принятые фразы хранятся только в памяти.
#[allow(clippy::too_many_arguments)]
pub fn idle_for_update(
    phase: Phase,
    announcing: bool,
    timer_ringing: bool,
    music: PlayState,
    sendspin_streaming: bool,
    bluetooth_playing: bool,
    zigbee_flashing: bool,
    enrolling: bool,
) -> bool {
    phase == Phase::Idle
        && !enrolling
        && !announcing
        && !timer_ringing
        && music != PlayState::Playing
        && !sendspin_streaming
        && !bluetooth_playing
        && !zigbee_flashing
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AutoUpdate {
    No,
    /// Try again later (10 min): the speaker is busy.
    WaitIdle,
    Install,
}

/// `release`: latest release found, "" = none. Needs a parseable current version; a tag that
/// was rolled back (`update_attempt` still set to it) is skipped.
pub fn auto_update(
    enabled: bool,
    release: &str,
    installing: bool,
    current: &str,
    update_attempt: &str,
    idle: bool,
) -> AutoUpdate {
    if !enabled || release.is_empty() || installing {
        return AutoUpdate::No;
    }
    let (newer, current_known) = pulsar_update::release_newer(release, current);
    if !newer || !current_known || release == update_attempt {
        AutoUpdate::No
    } else if !idle {
        AutoUpdate::WaitIdle
    } else {
        AutoUpdate::Install
    }
}

/// A binary replaced under the running daemon (installer, manual mv) reads "<path> (deleted)":
/// the install location is still <path>.
pub fn strip_deleted(exe: &OsStr) -> &OsStr {
    const DELETED: &[u8] = b" (deleted)";
    let b = exe.as_bytes();
    if b.len() > DELETED.len() && b.ends_with(DELETED) {
        OsStr::from_bytes(&b[..b.len() - DELETED.len()])
    } else {
        exe
    }
}

/// Запас к окну follow-up на задержку STT_VAD_START: VAD HA шлёт его не раньше 0,3 с речи.
// см. docs/voice.md, «Голосовой ассистент HA (ESPHome)»
pub const FOLLOWUP_VAD_GRACE_MS: u64 = 1000;

/// Продолжение разговора: следующую реплику должен попросить HA, а ошибку run поздний
/// INTENT_END не отменяет.
#[derive(Clone, Copy, Debug, Default)]
pub struct Followup {
    /// INTENT_END этого run попросил ещё реплику, ошибок в run не было.
    requested: bool,
    /// В run была ошибка.
    failed: bool,
    /// Последняя ошибка run — STT не вернул текст, даже если VAD обнаружил речь.
    no_text: bool,
    /// В этом run пришёл STT_VAD_START.
    vad_seen: bool,
    /// Идёт follow-up-реплика, речь ещё не началась.
    awaiting_speech: bool,
    /// Окно этой реплики ограничено таймером. Только если в прошлом run пришёл STT_VAD_START:
    /// без него таймер нечем снять и он оборвал бы реплику, а тип VAD по STT_START на ESPHome
    /// не узнать.
    // см. docs/voice.md, «Голосовой ассистент HA (ESPHome)»
    timed: bool,
}

impl Followup {
    pub fn on_event(&mut self, event: VaEvent, continue_conversation: bool) {
        match event {
            // RUN_START follow-up-реплики приходит уже после `next_turn`: её флаги не трогаем.
            VaEvent::RunStart => {
                self.requested = false;
                self.failed = false;
                self.no_text = false;
                self.vad_seen = false;
            }
            VaEvent::IntentEnd => self.requested = continue_conversation && !self.failed,
            VaEvent::Error => {
                self.failed = true;
                self.requested = false;
            }
            VaEvent::SttVadStart => {
                self.vad_seen = true;
                self.awaiting_speech = false;
            }
            _ => {}
        }
    }

    /// Слушать ли следующую реплику после ответа.
    pub fn should_continue(&self, ok: bool, seconds: u32, blocked: bool) -> bool {
        ok && self.requested && !blocked && seconds > 0
    }

    /// Состояние для follow-up-реплики, начатой после этого run.
    pub fn next_turn(self) -> Self {
        Self {
            awaiting_speech: true,
            timed: self.vad_seen,
            ..Self::default()
        }
    }

    /// Таймер ожидания речи от STT_START follow-up-реплики, мс.
    pub fn window_ms(&self, seconds: u32) -> Option<u64> {
        (self.awaiting_speech && self.timed && seconds > 0)
            .then(|| u64::from(seconds) * 1000 + FOLLOWUP_VAD_GRACE_MS)
    }

    /// Молчание до начала речи в follow-up не включает индикацию ошибки.
    pub fn silent(&self, code: &str) -> bool {
        self.awaiting_speech && code == "stt-no-text-recognized"
    }

    pub fn record_error(&mut self, code: &str) {
        self.no_text = code == "stt-no-text-recognized";
    }

    pub fn ended_without_text(&self) -> bool {
        self.no_text
    }

    pub fn awaiting_speech(&self) -> bool {
        self.awaiting_speech
    }
}

/// Pipeline events carry no run id. HA ends a run it replaces (barge-in: our new start cancels
/// the old run) with a RUN_END sent before the new run's RUN_START, so until RUN_START every
/// event belongs to the replaced run.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RunBinding {
    /// This dialog's start request has no RUN_START yet.
    pub awaiting_run_start: bool,
    /// Some run is between RUN_START and RUN_END.
    pub run_active: bool,
    /// The RUN_END of a replaced run is still due.
    pub stale_run_end: bool,
}

impl RunBinding {
    /// A dialog sent its start request.
    pub fn start(&mut self) {
        self.stale_run_end = self.run_active;
        self.awaiting_run_start = true;
    }

    /// No more events come for the current run (client gone, voice unsubscribed).
    pub fn reset(&mut self) {
        *self = Self::default();
    }

    /// Accounts for `ev`; false when it belongs to the run this dialog replaced.
    pub fn accept(&mut self, ev: VaEvent) -> bool {
        if ev == VaEvent::RunStart {
            self.run_active = true;
            self.awaiting_run_start = false;
        } else if self.awaiting_run_start {
            if ev != VaEvent::RunEnd || self.stale_run_end {
                if ev == VaEvent::RunEnd {
                    self.stale_run_end = false;
                    self.run_active = false;
                }
                return false;
            }
            // A RUN_END with no run to replace: HA ended our request without running it (it
            // intercepts the wake word while an automation waits for one).
            self.awaiting_run_start = false;
        } else if ev == VaEvent::RunEnd {
            self.run_active = false;
        }
        true
    }
}

/// Illuminance publishing: the first reading, a change by more than max(1 lx, 10 %), or 60 s
/// after the last one published. `last` < 0: none published yet.
pub fn publish_lux(lux: f32, last: f32, last_ms: i64, now: i64) -> bool {
    let diff = (lux - last).abs();
    last < 0.0 || diff > cxx_max(1.0, last * 0.1) || now - last_ms > 60_000
}

/// Предел длины id модели активации.
// см. docs/voice.md, «Арбитраж между станциями»
pub const WAKE_ID_MAX: usize = 15;

/// id модели (имя её каталога) уходит полем в claim арбитра и строкой в `state.conf`: там
/// годятся только короткие имена без пробелов и разделителей пути.
pub fn wake_word_id_ok(id: &str) -> bool {
    (1..=WAKE_ID_MAX).contains(&id.len())
        && id
            .bytes()
            .all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'_' | b'-'))
}

/// Модели активации в `models`: какие слова есть, решает прошивка. Модель — каталог со всеми
/// файлами `MODEL_FILES`; `alisa` первой, остальные по имени. Ошибки чтения пишутся в лог, а
/// модель сохранённого слова `saved` проверяется напрямую: урезанный ошибкой список не должен
/// сбросить уже выбранное слово.
pub fn wake_word_names(models: &Path, saved: &str) -> Vec<String> {
    wake_word_names_from(models, saved, std::fs::read_dir(models))
}

fn wake_word_names_from(
    models: &Path,
    saved: &str,
    entries: std::io::Result<std::fs::ReadDir>,
) -> Vec<String> {
    let present = |id: &str| {
        MODEL_FILES
            .iter()
            .all(|f| models.join(id).join(f).is_file())
    };
    let mut out = Vec::new();
    let rd = match entries {
        Ok(rd) => rd,
        Err(e) => {
            warn!(
                "{}",
                messages::activation_list_failed(language(), models.display(), e)
            );
            if wake_word_id_ok(saved) && present(saved) {
                out.push(saved.to_owned());
            }
            return out;
        }
    };
    for entry in rd {
        let e = match entry {
            Ok(e) => e,
            Err(e) => {
                warn!(
                    "{}",
                    messages::activation_read_failed(language(), models.display(), e)
                );
                continue;
            }
        };
        let dir = e.path();
        if let Some(f) = MODEL_FILES.iter().find(|f| !dir.join(f).is_file()) {
            if dir.is_dir() {
                warn!(
                    "{}",
                    messages::activation_model_incomplete(language(), dir.display(), f)
                );
            }
            continue;
        }
        match e.file_name().to_str() {
            Some(name) if wake_word_id_ok(name) => out.push(name.to_owned()),
            _ => warn!(
                "{}",
                messages::activation_model_bad_id(language(), &e.file_name(), WAKE_ID_MAX)
            ),
        }
    }
    if wake_word_id_ok(saved) && !out.iter().any(|id| id == saved) && present(saved) {
        out.push(saved.to_owned());
    }
    out.sort_by(|a, b| (a != "alisa", a).cmp(&(b != "alisa", b)));
    out
}

/// Последний запрос смены wake word к фронтенду, который владеет состоянием спотера.
#[derive(Debug, Default)]
pub struct WakeSwitch {
    pending: Option<(ModelId, u64)>,
}

impl WakeSwitch {
    pub fn pending(&self) -> bool {
        self.pending.is_some()
    }
    pub fn requested(&mut self, req: ModelId, request: u64) {
        self.pending = Some((req, request));
    }

    /// Запоминаем фактически применённый выбор, даже если HA уже ждёт другого ответа.
    pub fn report(
        &mut self,
        settings: &mut Settings,
        req: Option<ModelId>,
        active: &str,
        loaded: bool,
    ) -> (Option<u64>, bool) {
        let ack = if self.pending.as_ref().is_some_and(|(r, _)| Some(*r) == req) {
            self.pending.take().map(|(_, request)| request)
        } else {
            None
        };
        let remember = !settings.has_wake_word || (req.is_some() && loaded);
        let changed = remember && !active.is_empty() && settings.remember_wake_word(active);
        (ack, changed)
    }
}

/// При сбое локального детектора на старте пробуем штатные модели.
/// Одноимённая модель прошивки сохраняет обычную семантику выбора.
pub fn startup_wake_words<'a>(
    saved: Option<&'a str>,
    available: &'a [String],
    local_id: Option<&'a str>,
) -> impl Iterator<Item = &'a str> + Clone {
    let fallback = local_id.is_some() && saved == local_id;
    initial_wake_words(saved, available).chain(
        initial_wake_words(None, available).filter(move |id| fallback && Some(*id) != local_id),
    )
}

/// Без сохранённого выбора перебираем модели прошивки, иначе пробуем только выбранную.
pub fn initial_wake_words<'a>(
    saved: Option<&'a str>,
    available: &'a [String],
) -> impl Iterator<Item = &'a str> + Clone {
    let (only, rest) = match saved {
        Some(id) => (wake_word_id_ok(id).then_some(id), &[][..]),
        None if available.is_empty() => (Some("alisa"), &[][..]),
        None => (None, available),
    };
    only.into_iter().chain(rest.iter().map(String::as_str))
}

/// См. docs/voice.md, «Голосовой ассистент HA (ESPHome)».
pub fn wake_word_phrase(id: &str) -> &str {
    match id {
        "alisa" => "Алиса",
        "yandex" => "Яндекс",
        "yasmina" => "Yasmina",
        other => other,
    }
}

/// Одно и то же написание для списка HA и начала голосового конвейера.
pub fn local_phrase(name: &str) -> String {
    // Assist сопоставляет по видимой строке. Старые каталоги могут содержать штатные имена.
    if matches!(name, "алиса" | "яндекс") {
        return format!(
            "{} (custom)",
            wake_word_phrase(if name == "алиса" {
                "alisa"
            } else {
                "yandex"
            })
        );
    }
    let mut chars = name.chars();
    let Some(first) = chars.next() else {
        return String::new();
    };
    first.to_uppercase().chain(chars).collect()
}

/// Ключ заявки в LAN-арбитраже. Штатные модели — сам id: поле `WAKE_FIELD`
/// в проводе ограничено 15 байтами, а `custom_wake` одинаков для всех фраз.
/// Для пользовательской фразы берём FNV-1a 64 нормализованной строки и
/// кладём младшие 40 бит в `cw` + 10 hex: 12 байт, детерминированно между
/// станциями и различает две активные фразы. Пустая фраза — голый id.
pub fn arbiter_key(active: &str, phrase: &str) -> String {
    if active != "custom_wake" {
        return active.to_owned();
    }
    let normalized = phrase.trim().to_lowercase();
    if normalized.is_empty() {
        return active.to_owned();
    }
    let mut hash: u64 = 0xcbf29ce484222325;
    for byte in normalized.bytes() {
        hash ^= u64::from(byte);
        hash = hash.wrapping_mul(0x100000001b3);
    }
    format!("cw{:010x}", hash & 0xffff_ffff_ffff)
}

#[cfg(test)]
mod tests;
