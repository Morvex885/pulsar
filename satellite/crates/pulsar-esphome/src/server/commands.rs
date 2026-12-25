//! Messages of the entities and the voice assistant: commands from HA, validated as the C++
//! server did, become `ApiEvent`s.

use std::collections::HashMap;
use std::time::Duration;

use log::{debug, info, warn};
use pulsar_core::i18n::{Language, language};
use tokio::time::Instant;

use super::entities::{
    CLOCK_TEXT_MAX, CUSTOM_WAKE_MAX, LED_SPEED_MAX, LED_SPEED_MIN, clamp01, key,
};
use super::speaker_rpc::SPEAKER_SERVICE_KEY;
use super::{Server, Timer, msg};
use crate::messages as m;
use crate::proto::{Reader, WireType, zigzag32};
use crate::types::{
    ActionId, AnnounceRequest, ApiEvent, ButtonId, LightState, MediaCommand, MediaCommandRequest,
    NumberId, SelectId, SwitchId, TextId, TimerEvent, TimerInfo, UpdateCommand, VaEvent,
};

/// LightCommandRequest without a transition: ESPHome's default_transition_length. Longer ones
/// are cut to a minute (frames run for the whole fade).
const DEFAULT_TRANSITION_MS: u32 = 1000;
const MAX_TRANSITION_MS: u32 = 60_000;

// См. docs/voice.md, «Голосовой ассистент HA (ESPHome)»: ответ должен успеть до таймаута HA.
const WAKE_CONFIG_TIMEOUT_MS: u64 = 3_000;
const MAX_WAKE_CONFIG_READS: u8 = 16;

fn lossy(b: &[u8]) -> String {
    String::from_utf8_lossy(b).into_owned()
}

/// Text input: at most `max` characters of what the controller will get (the
/// lossy decoding, where each invalid sequence is one U+FFFD).
fn text_input(b: &[u8], max: usize) -> Option<String> {
    let s = lossy(b);
    if s.chars().count() > max {
        return None;
    }
    Some(s)
}

fn clock_text(b: &[u8]) -> Option<String> {
    let s = lossy(b);
    let n = s.chars().count();
    if n > CLOCK_TEXT_MAX {
        warn!("{}", m::clock_text_too_long(language(), n));
        return None;
    }
    Some(s)
}

fn va_event(v: u32) -> VaEvent {
    let e = VaEvent::from_code(v);
    if let VaEvent::Unknown(_) = e {
        debug!("{}", m::unknown_voice_event(language(), v));
    }
    e
}

fn media_command(v: u32) -> Option<MediaCommand> {
    use MediaCommand::*;
    Some(match v {
        0 => Play,
        1 => Pause,
        2 => Stop,
        3 => Mute,
        4 => Unmute,
        5 => Toggle,
        6 => VolumeUp,
        7 => VolumeDown,
        8 => Enqueue,
        9 => RepeatOne,
        10 => RepeatOff,
        11 => ClearPlaylist,
        12 => TurnOn,
        13 => TurnOff,
        _ => return None,
    })
}

fn timer_event(v: u32) -> Option<TimerEvent> {
    Some(match v {
        0 => TimerEvent::Started,
        1 => TimerEvent::Updated,
        2 => TimerEvent::Cancelled,
        3 => TimerEvent::Finished,
        _ => return None,
    })
}

impl Server {
    /// Messages past the transport's own; false: return at once (the C++ server could be gone
    /// after the restart hook).
    pub(super) fn handle_entities(
        &mut self,
        id: u64,
        msg_type: u32,
        r: &mut Reader<'_>,
        len: usize,
    ) -> bool {
        match msg_type {
            msg::DEVICE_INFO_REQ => self.send_device_info(id),
            msg::DEVICE_CAPS_REQ => self.send_device_caps(id),
            msg::LIST_ENTITIES_REQ => self.list_entities(id),
            msg::SUBSCRIBE_STATES_REQ => {
                if let Some(c) = self.client(id) {
                    c.states = true;
                }
                self.send_all_states(id);
            }
            msg::SUBSCRIBE_HA_SERVICES_REQ | msg::SUBSCRIBE_HA_STATES_REQ => {}
            msg::MEDIA_PLAYER_CMD => self.on_media_cmd(r),
            msg::BUTTON_CMD => return self.on_button_cmd(id, r),
            msg::SWITCH_CMD => self.on_switch_cmd(r),
            msg::UPDATE_CMD => {
                let (mut key, mut cmd) = (0, 0);
                while let Some(f) = r.next() {
                    match f.num {
                        1 => key = f.u32(),
                        2 => cmd = f.u32(),
                        _ => {}
                    }
                }
                let cmd = match (key, cmd) {
                    (key::UPDATE, 0) => Some(UpdateCommand::None),
                    (key::UPDATE, 1) => self
                        .client(id)
                        .and_then(|c| c.update_offer.as_deref())
                        .map(|v| UpdateCommand::Install(v.to_owned())),
                    (key::UPDATE, 2) => Some(UpdateCommand::Check),
                    _ => None,
                };
                if let Some(cmd) = cmd {
                    self.emit(ApiEvent::Update(cmd));
                }
            }
            msg::NUMBER_CMD => self.on_number_cmd(r),
            msg::TEXT_CMD => self.on_text_cmd(r),
            msg::SELECT_CMD => self.on_select_cmd(r),
            msg::EXECUTE_SERVICE_REQ => self.on_execute_service(id, r),
            msg::LIGHT_CMD => self.on_light_cmd(r),
            msg::VA_EVENT_RESP => self.on_voice_event(id, r),
            msg::VA_TIMER_EVENT_RESP => self.on_timer_event(r),
            msg::VA_ANNOUNCE_REQ => {
                let mut a = AnnounceRequest::default();
                while let Some(f) = r.next() {
                    match f.num {
                        1 => a.media_id = f.str(),
                        2 => a.text = f.str(),
                        3 => a.preannounce_media_id = f.str(),
                        4 => a.start_conversation = f.boolean(),
                        _ => {}
                    }
                }
                a.route.client = id;
                if self.cfg.has_speaker_id
                    && a.start_conversation
                    && let Some(token) = a.text.strip_prefix("pulsar:speaker-question:")
                {
                    a.question_token = Some(token.to_owned());
                    a.text.clear();
                }
                if a.start_conversation && self.voice_client() == Some(id) {
                    // HA ждёт окончания объявления 5 минут. Сокращённый срок
                    // перехвата ответа относится только к вопросам Pulsar.
                    let secs = if a.question_token.is_some() { 60 } else { 300 };
                    a.route.voice =
                        Some((self.voice_epoch, Instant::now() + Duration::from_secs(secs)));
                }
                info!("{}", m::announce(language(), &a.text, &a.media_id));
                self.emit(ApiEvent::Announce(a));
            }
            msg::VA_CONFIG_REQ => self.on_va_config(id),
            msg::VA_SET_CONFIG => self.on_va_set_config(r),
            // HA -> device TTS audio over the API; SPEAKER is not advertised.
            msg::VA_AUDIO => {}
            _ => debug!("{}", m::message_ignored(language(), msg_type, len)),
        }
        true
    }

    fn on_button_cmd(&mut self, id: u64, r: &mut Reader<'_>) -> bool {
        let mut k = 0;
        while let Some(f) = r.next() {
            if f.num == 1 {
                k = f.u32();
            }
        }
        if r.error() {
            return true;
        }
        if self.cfg.has_custom_wake && matches!(k, key::ADD_WAKE | key::DELETE_WAKE) {
            self.emit(ApiEvent::Button(if k == key::ADD_WAKE {
                ButtonId::AddWake
            } else {
                ButtonId::DeleteWake
            }));
            return true;
        }
        let peer = self.client(id).map(|c| c.peer.clone()).unwrap_or_default();
        if k == key::BUTTON_ZIGBEE_JOIN || k == key::BUTTON_ZIGBEE_LEAVE {
            if self.cfg.zigbee_modes.is_empty() {
                return true;
            }
            info!("{}", m::zigbee_button(language(), k, &peer));
            let b = if k == key::BUTTON_ZIGBEE_JOIN {
                ButtonId::ZigbeeJoin
            } else {
                ButtonId::ZigbeeLeave
            };
            self.emit(ApiEvent::Button(b));
            return true;
        }
        if k != key::BUTTON_RESTART {
            return true;
        }
        warn!("{}", m::restart_requested(language(), &peer));
        self.emit(ApiEvent::Restart);
        false
    }

    fn on_media_cmd(&mut self, r: &mut Reader<'_>) {
        let mut k = 0;
        let (mut has_cmd, mut cmd) = (false, 0);
        let (mut has_vol, mut vol) = (false, 0.0);
        let (mut has_url, mut url) = (false, String::new());
        let (mut has_ann, mut ann) = (false, false);
        while let Some(f) = r.next() {
            match f.num {
                1 => k = f.u32(),
                2 => has_cmd = f.boolean(),
                3 => cmd = f.u32(),
                4 => has_vol = f.boolean(),
                5 => vol = f.flt(),
                6 => has_url = f.boolean(),
                7 => url = f.str(),
                8 => has_ann = f.boolean(),
                9 => ann = f.boolean(),
                _ => {}
            }
        }
        if k != key::MEDIA {
            return;
        }
        let command = if has_cmd {
            let c = media_command(cmd);
            if c.is_none() {
                debug!("{}", m::unknown_media_command(language(), cmd));
            }
            c
        } else {
            None
        };
        self.emit(ApiEvent::MediaCommand(MediaCommandRequest {
            command,
            volume: has_vol.then(|| clamp01(vol)),
            media_url: has_url.then_some(url),
            announcement: has_ann.then_some(ann),
        }));
    }

    fn on_switch_cmd(&mut self, r: &mut Reader<'_>) {
        let (mut k, mut state) = (0, false);
        let mut bt_valid = true;
        while let Some(f) = r.next() {
            match f.num {
                1 => {
                    k = f.u32();
                    bt_valid &= f.wt == WireType::Fixed32;
                }
                2 => {
                    state = f.boolean();
                    bt_valid &= f.wt == WireType::Varint;
                }
                _ => {}
            }
        }
        let id = match k {
            key::SW_MICROPHONES => SwitchId::Microphones,
            key::SW_CLOCK => SwitchId::Clock,
            key::SW_CLOCK_AUTO_BRI => SwitchId::ClockAutoBrightness,
            key::SW_CLOCK_SPOKEN_NUMBERS => SwitchId::ClockSpokenNumbers,
            key::SW_AUTO_UPDATE => SwitchId::AutoUpdate,
            key::SW_NEAREST_ANSWERS => SwitchId::NearestAnswers,
            key::SW_VOICE_INDICATION => SwitchId::VoiceIndication,
            key::SW_WAKE_SOUND => SwitchId::WakeSound,
            key::SW_CLOCK_COLON_BLINK => SwitchId::ClockColonBlink,
            key::SW_BLUETOOTH => SwitchId::Bluetooth,
            _ => return,
        };
        if id == SwitchId::Bluetooth && (!self.cfg.bluetooth || !bt_valid || r.error()) {
            return;
        }
        self.emit(ApiEvent::Switch(id, state));
    }

    fn on_number_cmd(&mut self, r: &mut Reader<'_>) {
        let (mut k, mut v) = (0, 0.0f32);
        while let Some(f) = r.next() {
            match f.num {
                1 => k = f.u32(),
                2 => v = f.flt(),
                _ => {}
            }
        }
        if v.is_nan() {
            return;
        }
        let (id, v) = match k {
            key::NUMBER_CLOCK_BRI => (NumberId::ClockBrightness, v.clamp(0.0, 100.0)),
            key::NUMBER_CLOCK_SCROLL => (NumberId::ClockScroll, v.clamp(100.0, 2000.0)),
            key::NUMBER_LED_SPEED => (NumberId::LedSpeed, v.clamp(LED_SPEED_MIN, LED_SPEED_MAX)),
            key::NUMBER_FOLLOWUP_DURATION => {
                let Some(s) = crate::followup_duration_s(v) else {
                    return;
                };
                (NumberId::FollowupDuration, s as f32)
            }
            key::NUMBER_COMMAND_OFFSET => {
                let Some(ms) = crate::command_offset_ms(v) else {
                    return;
                };
                (NumberId::CommandOffset, ms as f32)
            }
            key::NUMBER_MIC_GAIN => {
                let Some(db) = crate::mic_gain_db(v) else {
                    return;
                };
                (NumberId::MicGain, db as f32)
            }
            key::NUMBER_ASSIST_GAIN => {
                let Some(db) = crate::assist_gain_db(v) else {
                    return;
                };
                (NumberId::AssistGain, db as f32)
            }
            _ => return,
        };
        self.emit(ApiEvent::Number(id, v));
    }

    fn on_text_cmd(&mut self, r: &mut Reader<'_>) {
        let (mut k, mut s): (u32, &[u8]) = (0, &[]);
        while let Some(f) = r.next() {
            match f.num {
                1 => k = f.u32(),
                2 => s = f.data,
                _ => {}
            }
        }
        if r.error() {
            return;
        }
        if k == key::TEXT_CLOCK {
            if let Some(s) = clock_text(s) {
                self.emit(ApiEvent::Text(TextId::ClockText, s));
            }
        } else if k == key::TEXT_CUSTOM_WAKE
            && self.cfg.has_custom_wake
            && let Some(s) = text_input(s, CUSTOM_WAKE_MAX)
        {
            self.emit(ApiEvent::Text(TextId::CustomWakeWord, s));
        }
    }

    fn is_clock_face(&self, s: &str) -> bool {
        self.cfg.clock_faces.iter().any(|o| o == s)
    }

    fn on_select_cmd(&mut self, r: &mut Reader<'_>) {
        let (mut k, mut s) = (0, String::new());
        while let Some(f) = r.next() {
            match f.num {
                1 => k = f.u32(),
                2 => s = f.str(),
                _ => {}
            }
        }
        if k == key::WAKE_CATALOG {
            if self.cfg.has_custom_wake && !r.error() {
                if s == super::entities::new_phrase() {
                    self.emit(ApiEvent::Text(TextId::CustomWakeWord, String::new()));
                } else if let Some(name) = self
                    .cfg
                    .wake_words
                    .iter()
                    .find(|w| w.phrase == s)
                    .and_then(|w| w.id.strip_prefix("custom:"))
                {
                    self.emit(ApiEvent::Text(TextId::CustomWakeWord, name.to_owned()));
                }
            }
            return;
        }
        let (id, options, what): (_, _, fn(Language) -> &'static str) = match k {
            key::SELECT_ZIGBEE_MODE => (
                SelectId::ZigbeeMode,
                &self.cfg.zigbee_modes,
                m::select_zigbee_role,
            ),
            key::SELECT_CLOCK_MUSIC => (
                SelectId::ClockMusic,
                &self.cfg.clock_music_styles,
                m::select_clock_music,
            ),
            key::SELECT_CLOCK_FORMAT => (
                SelectId::ClockFormat,
                &self.cfg.clock_formats,
                m::select_clock_format,
            ),
            key::SELECT_LANGUAGE => (
                SelectId::Language,
                &self.cfg.station_languages,
                m::select_language,
            ),
            key::SELECT_MUSIC_VIZ => (
                SelectId::MusicViz,
                &self.cfg.music_styles,
                m::select_music_viz,
            ),
            key::SELECT_THINKING_SOUND => (
                SelectId::ThinkingSound,
                &self.cfg.thinking_sounds,
                m::select_thinking_sound,
            ),
            key::SELECT_CASE_COLOR => (
                SelectId::CaseColor,
                &self.cfg.case_colors,
                m::select_case_color,
            ),
            key::SELECT_CLOCK_FACE => (
                SelectId::ClockFace,
                &self.cfg.clock_faces,
                m::select_clock_face,
            ),
            _ => return,
        };
        if !options.contains(&s) {
            let lang = language();
            warn!("{}", m::unknown_select_option(lang, what(lang), &s));
            return;
        }
        self.emit(ApiEvent::Select(id, s));
    }

    fn on_execute_service(&mut self, id: u64, r: &mut Reader<'_>) {
        #[derive(Clone, Copy, Default)]
        struct Arg<'a> {
            s: &'a [u8],
            i: i32,
        }
        let start = r.clone();
        let mut k = 0;
        // Only the first three are kept: no action takes more, and the count decides.
        let mut args = [Arg::default(); 3];
        let mut n_args = 0usize;
        let mut bt_valid = true;
        while let Some(f) = r.next() {
            if f.num == 1 {
                k = f.u32();
                if k == SPEAKER_SERVICE_KEY {
                    self.on_speaker_request(id, start);
                    return;
                }
                bt_valid &= f.wt == WireType::Fixed32;
            }
            // 3/4 call_id / return_response: actions declare no response.
            if f.num != 2 {
                continue;
            }
            bt_valid &= f.wt == WireType::Len;
            let mut a = Arg { s: &[], i: 0 };
            let mut ar = Reader::new(f.data);
            while let Some(af) = ar.next() {
                match af.num {
                    4 => {
                        a.s = af.data;
                        bt_valid &= af.wt == WireType::Len;
                    }
                    5 => a.i = zigzag32(af.v),
                    2 => a.i = af.v as u32 as i32, // legacy_int
                    _ => {}
                }
            }
            bt_valid &= !ar.error();
            if let Some(arg) = args.get_mut(n_args) {
                *arg = a;
            }
            n_args += 1;
        }
        let want = match k {
            key::ACTION_LED_SHOW => 3,
            key::ACTION_BT => 1,
            _ => 2,
        };
        if !matches!(
            k,
            key::ACTION_CLOCK_TEXT | key::ACTION_CLOCK_FACE | key::ACTION_LED_SHOW | key::ACTION_BT
        ) || n_args != want
        {
            warn!("{}", m::bad_action(language(), k, n_args));
            return;
        }
        if k == key::ACTION_BT {
            if self.cfg.bluetooth
                && bt_valid
                && !r.error()
                && let Ok(action) = std::str::from_utf8(args[0].s)
                && !action.is_empty()
            {
                self.emit(ApiEvent::Bt {
                    action: action.to_owned(),
                });
            }
            return;
        }
        if k == key::ACTION_LED_SHOW {
            let effect = lossy(args[0].s);
            if !effect.is_empty() && effect != "None" && !self.cfg.light_effects.contains(&effect) {
                warn!("{}", m::unknown_led_effect(language(), &effect));
                return;
            }
            let effect = if effect == "None" {
                String::new()
            } else {
                effect
            };
            self.emit(ApiEvent::LedShow {
                effect,
                color: lossy(args[1].s),
                seconds: args[2].i,
            });
            return;
        }
        let (value, seconds) = (args[0].s, args[1].i);
        if k == key::ACTION_CLOCK_TEXT {
            let Some(value) = clock_text(value) else {
                return;
            };
            self.emit(ApiEvent::Action {
                id: ActionId::ClockShowText,
                value,
                seconds,
            });
        } else {
            let face = lossy(value);
            if !face.is_empty() && !self.is_clock_face(&face) {
                warn!("{}", m::unknown_clock_face(language(), &face));
                return;
            }
            self.emit(ApiEvent::Action {
                id: ActionId::ClockShowFace,
                value: face,
                seconds,
            });
        }
    }

    fn on_light_cmd(&mut self, r: &mut Reader<'_>) {
        let mut k = 0;
        let (mut has_state, mut state) = (false, false);
        let (mut has_bri, mut bri) = (false, 0.0f32);
        let (mut has_cbri, mut cbri) = (false, 1.0f32);
        let (mut has_rgb, mut rgb) = (false, [0.0f32; 3]);
        let (mut has_effect, mut effect) = (false, String::new());
        let (mut has_transition, mut transition) = (false, 0u32);
        while let Some(f) = r.next() {
            match f.num {
                1 => k = f.u32(),
                2 => has_state = f.boolean(),
                3 => state = f.boolean(),
                4 => has_bri = f.boolean(),
                5 => bri = f.flt(),
                20 => has_cbri = f.boolean(),
                21 => cbri = f.flt(),
                6 => has_rgb = f.boolean(),
                7 => rgb[0] = f.flt(),
                8 => rgb[1] = f.flt(),
                9 => rgb[2] = f.flt(),
                18 => has_effect = f.boolean(),
                19 => effect = f.str(),
                14 => has_transition = f.boolean(),
                15 => transition = f.u32(),
                _ => {}
            }
        }
        if k != key::LIGHT_RING {
            return;
        }
        // NaN would reach the LEDs as NaN (the C++ server let it through, clamp01 keeps it):
        // refused like a NaN number.
        if [bri, cbri, rgb[0], rgb[1], rgb[2]]
            .iter()
            .any(|v| v.is_nan())
        {
            warn!("{}", m::light_nan(language()));
            return;
        }
        let mut st: LightState = self.cache.light.clone();
        if has_state {
            st.on = state;
        }
        if has_bri {
            st.brightness = clamp01(bri);
        }
        if has_rgb {
            let scale = if has_cbri { clamp01(cbri) } else { 1.0 };
            st.r = clamp01(rgb[0]) * scale;
            st.g = clamp01(rgb[1]) * scale;
            st.b = clamp01(rgb[2]) * scale;
        } else if has_cbri {
            let m = st.r.max(st.g).max(st.b);
            let scale = if m > 0.0 { clamp01(cbri) / m } else { 0.0 };
            st.r *= scale;
            st.g *= scale;
            st.b *= scale;
        }
        if has_effect {
            st.effect = if effect == "None" {
                String::new()
            } else {
                effect
            };
        }
        let transition_ms = if has_transition {
            transition.min(MAX_TRANSITION_MS)
        } else {
            DEFAULT_TRANSITION_MS
        };
        self.emit(ApiEvent::Light {
            state: st.clone(),
            transition_ms,
        });
        self.cache.light = st;
        if self.states_on() {
            self.send_light(None);
        }
    }

    fn on_voice_event(&mut self, id: u64, r: &mut Reader<'_>) {
        // Pipeline events only count from the pipeline owner.
        if !self.client(id).is_some_and(|c| c.voice) {
            return;
        }
        let mut type_v = 0;
        let mut data = HashMap::new();
        while let Some(f) = r.next() {
            if f.num == 1 {
                type_v = f.u32();
            }
            if f.num == 2 && f.wt == WireType::Len {
                let (mut k, mut v) = (String::new(), String::new());
                let mut sr = Reader::new(f.data);
                while let Some(sf) = sr.next() {
                    match sf.num {
                        1 => k = sf.str(),
                        2 => v = sf.str(),
                        _ => {}
                    }
                }
                data.insert(k, v);
            }
        }
        debug!("{}", m::voice_event(language(), type_v));
        self.emit(ApiEvent::VoiceEvent {
            event: va_event(type_v),
            data,
        });
    }

    fn on_timer_event(&mut self, r: &mut Reader<'_>) {
        let mut t = TimerInfo::default();
        let mut event = 0;
        while let Some(f) = r.next() {
            match f.num {
                1 => event = f.u32(),
                2 => t.id = f.str(),
                3 => t.name = f.str(),
                4 => t.total_seconds = f.u32(),
                5 => t.seconds_left = f.u32(),
                6 => t.is_active = f.boolean(),
                _ => {}
            }
        }
        match timer_event(event) {
            Some(e) => {
                t.event = e;
                self.emit(ApiEvent::Timer(t));
            }
            None => debug!("{}", m::unknown_timer_event(language(), event)),
        }
    }

    fn on_va_config(&mut self, id: u64) {
        if self.pending_wake_request.is_none() {
            self.send_va_config(id);
        } else if let Some(c) = self.client(id) {
            if c.wake_config_reads < MAX_WAKE_CONFIG_READS {
                c.wake_config_reads += 1;
            } else {
                self.close_client(id, m::wake_reads_overflow);
            }
        }
    }

    pub(super) fn finish_wake_config(&mut self) {
        self.pending_wake_request = None;
        self.for_each_client(|s, id| {
            // После последнего ответа flush может закрыть клиента с EOF.
            while let Some(c) = s.client(id) {
                if c.wake_config_reads == 0 {
                    break;
                }
                c.wake_config_reads -= 1;
                s.send_va_config(id);
            }
        });
    }

    fn on_va_set_config(&mut self, r: &mut Reader<'_>) {
        let mut second = None;
        let mut id = None;
        let (mut ignored, mut first_ignored) = (0usize, String::new());
        while let Some(f) = r.next() {
            if f.num != 1 || f.wt != WireType::Len {
                continue;
            }
            let ww = f.str();
            let known = self.cfg.wake_words.iter().any(|w| w.id == ww);
            // Два локальных детектора используют общий аудиовход.
            if known && id.is_none() {
                id = Some(ww);
            } else if known
                && self.cfg.has_custom_wake
                && second.is_none()
                && ww.starts_with("custom:")
                && id
                    .as_ref()
                    .is_some_and(|first| first.starts_with("custom:") && first != &ww)
            {
                second = Some(ww);
            } else {
                if ignored == 0 {
                    first_ignored = ww;
                }
                ignored += 1;
            }
        }
        if r.error() {
            return;
        }
        // One line however many came (the C++ server logged each).
        if ignored > 0 {
            warn!(
                "{}",
                m::unknown_wake_words(language(), ignored, &first_ignored)
            );
        }
        // Пустой или неизвестный выбор не отменяет уже начатую смену.
        let Some(id) = id else {
            warn!("{}", m::no_known_wake_word(language()));
            return;
        };
        self.wake_request_seq = self.wake_request_seq.wrapping_add(1);
        let request = self.wake_request_seq;
        // Повторные SET не могут отодвигать ответы на GET бесконечно.
        if self.pending_wake_request.replace(request).is_none() {
            self.timers.set(Timer::WakeConfig, WAKE_CONFIG_TIMEOUT_MS);
        }
        self.emit(ApiEvent::ActiveWakeWords {
            request,
            id,
            second,
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clock_text_counts_what_the_controller_gets() {
        assert_eq!(
            clock_text("я".repeat(64).as_bytes())
                .unwrap()
                .chars()
                .count(),
            64
        );
        assert!(clock_text("я".repeat(65).as_bytes()).is_none());
        // Each stray continuation byte becomes one U+FFFD: "a" + 63 of them is 64 characters,
        // + 64 is too long (C++ counted 1 either way).
        let mut b = b"a".to_vec();
        b.extend_from_slice(&[0x80; 63]);
        assert_eq!(clock_text(&b).unwrap().chars().count(), 64);
        b.push(0x80);
        assert!(clock_text(&b).is_none());
    }

    #[test]
    fn enum_values_from_the_wire() {
        assert_eq!(va_event(100), VaEvent::IntentProgress);
        assert_eq!(va_event(13), VaEvent::Unknown(13));
        for code in [0, 1, 2, 12, 98, 99, 100, 13, 97, 101, 7777] {
            assert_eq!(VaEvent::from_code(code).code(), code);
        }
        assert_eq!(media_command(13), Some(MediaCommand::TurnOff));
        assert_eq!(media_command(14), None);
        assert_eq!(timer_event(3), Some(TimerEvent::Finished));
        assert_eq!(timer_event(4), None);
    }
}
