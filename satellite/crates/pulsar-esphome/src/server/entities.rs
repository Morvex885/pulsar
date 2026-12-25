//! Entities: DeviceInfo, ListEntities, the cached states (replayed on SubscribeStates, pushed to
//! subscribers on every publish) and the 60 s diagnostics.

use std::net::Ipv4Addr;
use std::sync::Arc;

use pulsar_core::model::LedLayout;
use tokio::time::Instant;

use super::{Client, ESPHOME_VERSION, PROJECT_NAME, Server, msg};
use crate::proto::Writer;
use crate::types::{
    BinarySensorId, EventId, LightState, MediaState, NumberId, SelectId, SensorId, SwitchId,
    TextId, TextSensorId, UpdateState,
};

/// Entity keys (fixed32), stable across restarts: HA keys its entities by them.
pub(super) mod key {
    pub const MEDIA: u32 = 1;
    pub const SW_MICROPHONES: u32 = 2;
    pub const SW_CLOCK: u32 = 3;
    pub const BS_HW_MIC_MUTE: u32 = 4;
    pub const SENSOR_LUX: u32 = 5;
    pub const NUMBER_CLOCK_BRI: u32 = 6;
    pub const LIGHT_RING: u32 = 7;
    pub const EVENT_BUTTON: u32 = 8;
    pub const BUTTON_RESTART: u32 = 9;
    pub const SENSOR_RSSI: u32 = 10;
    pub const SENSOR_UPTIME: u32 = 11;
    pub const TEXT_IP: u32 = 12;
    pub const TEXT_VERSION: u32 = 13;
    pub const TEXT_CLOCK: u32 = 14;
    pub const SELECT_CLOCK_FACE: u32 = 15;
    pub const NUMBER_CLOCK_SCROLL: u32 = 16;
    pub const ACTION_CLOCK_TEXT: u32 = 17;
    pub const ACTION_CLOCK_FACE: u32 = 18;
    pub const UPDATE: u32 = 19;
    pub const SW_AUTO_UPDATE: u32 = 20;
    pub const SELECT_ZIGBEE_MODE: u32 = 21;
    pub const BUTTON_ZIGBEE_JOIN: u32 = 22;
    pub const BUTTON_ZIGBEE_LEAVE: u32 = 23;
    pub const TEXT_ZIGBEE: u32 = 24;
    pub const SW_NEAREST_ANSWERS: u32 = 25;
    pub const SELECT_MUSIC_VIZ: u32 = 26;
    pub const NUMBER_LED_SPEED: u32 = 27;
    pub const SW_VOICE_INDICATION: u32 = 28;
    pub const SELECT_CASE_COLOR: u32 = 29;
    pub const ACTION_LED_SHOW: u32 = 30;
    pub const SELECT_CLOCK_MUSIC: u32 = 31;
    // 32 — бывший switch «Command right after wake word»; не переиспользовать: HA помнит
    // сущность по ключу.
    pub const SW_CLOCK_AUTO_BRI: u32 = 33;
    pub const NUMBER_FOLLOWUP_DURATION: u32 = 34;
    pub const SELECT_CLOCK_FORMAT: u32 = 35;
    pub const NUMBER_COMMAND_OFFSET: u32 = 36;
    pub const SW_CLOCK_SPOKEN_NUMBERS: u32 = 37;
    pub const NUMBER_MIC_GAIN: u32 = 38;
    pub const SW_WAKE_SOUND: u32 = 39;
    pub const SW_CLOCK_COLON_BLINK: u32 = 40;
    pub const SW_BLUETOOTH: u32 = 41;
    pub const TEXT_BLUETOOTH: u32 = 42;
    pub const ACTION_BT: u32 = 43;
    pub const EVENT_VOICE_COMMAND: u32 = 44;
    pub const SELECT_LANGUAGE: u32 = 45;
    pub const SELECT_THINKING_SOUND: u32 = 46;
    pub const NUMBER_ASSIST_GAIN: u32 = 47;
    // 48..=53 и 55..=57 — бывшие сущности управления голосовыми профилями.
    pub const TEXT_SPEAKER: u32 = 54;
    /// Text «Custom wake word» (custom_wake): одно слово за раз, до 18 символов.
    pub const TEXT_CUSTOM_WAKE: u32 = 67;
    pub const ADD_WAKE: u32 = 68;
    pub const DELETE_WAKE: u32 = 69;
    pub const WAKE_CATALOG: u32 = 66;
}

/// aioesphomeapi VoiceAssistantFeature: voice assistant, API audio, timers, announce, start
/// conversation.
pub(super) const VOICE_FEATURES: u32 = 1 | 4 | 8 | 16 | 32;
/// HA MediaPlayerEntityFeature: pause, volume set / mute / step, play media, stop, play,
/// media announce.
const MEDIA_FEATURES: u32 = 1 | 4 | 8 | 512 | 1024 | 4096 | 16384 | 1_048_576;
const ENTITY_CATEGORY_CONFIG: u32 = 1;
const ENTITY_CATEGORY_DIAGNOSTIC: u32 = 2;
const COLOR_MODE_RGB: u32 = 35;
const STATE_CLASS_MEASUREMENT: u32 = 1;
const STATE_CLASS_TOTAL_INCREASING: u32 = 2;
const NUMBER_MODE_SLIDER: u32 = 2;
const FORMAT_PURPOSE_DEFAULT: u32 = 0;
const FORMAT_PURPOSE_ANNOUNCEMENT: u32 = 1;
/// api.proto ServiceArgType.
const SERVICE_ARG_INT: u32 = 1;
const SERVICE_ARG_STRING: u32 = 3;
/// Text «Clock text» max_length, UTF-8 characters.
pub(super) const CLOCK_TEXT_MAX: usize = 64;
/// Text «Custom wake word» max_length: одно слово custom_wake, до 18 символов.
pub(super) const CUSTOM_WAKE_MAX: usize = 18;
/// Number «LED speed».
pub(super) const LED_SPEED_MIN: f32 = 0.25;
pub(super) const LED_SPEED_MAX: f32 = 4.0;
/// Wi-Fi signal, uptime and IP refresh.
pub(super) const DIAG_PERIOD_MS: u64 = 60_000;

/// Clamps to 0..1; NaN passes through, as in the C++ server.
pub(super) fn clamp01(v: f32) -> f32 {
    v.clamp(0.0, 1.0)
}

/// A publish_* call of the handle, applied by the actor.
pub(crate) enum Publish {
    Media(MediaState, f32, bool),
    Switch(SwitchId, bool),
    BinarySensor(BinarySensorId, bool),
    Sensor(SensorId, f32),
    Number(NumberId, f32),
    Text(TextId, String),
    Select(SelectId, String),
    TextSensor(TextSensorId, String),
    Light(LightState),
    Event(EventId, String),
    Update(Box<UpdateState>),
}

#[derive(Clone, Copy, Default)]
pub(super) struct BoolState {
    has: bool,
    v: bool,
}

#[derive(Clone, Copy, Default)]
pub(super) struct FloatState {
    has: bool,
    v: f32,
}

#[derive(Clone, Default)]
pub(super) struct StrState {
    has: bool,
    v: String,
}

/// Entity states as last published (replayed on SubscribeStatesRequest).
pub(super) struct Cache {
    media_state: MediaState,
    media_volume: f32,
    media_muted: bool,
    sw_microphones: BoolState,
    sw_clock: BoolState,
    sw_clock_colon_blink: BoolState,
    sw_clock_auto_bri: BoolState,
    sw_clock_spoken_numbers: BoolState,
    sw_auto_update: BoolState,
    sw_nearest_answers: BoolState,
    sw_voice_indication: BoolState,
    sw_wake_sound: BoolState,
    sw_bluetooth: BoolState,
    bs_hw_mute: BoolState,
    update: UpdateState,
    update_has: bool,
    lux: FloatState,
    clock_bri: FloatState,
    clock_scroll: FloatState,
    led_speed: FloatState,
    followup_duration: FloatState,
    command_offset: FloatState,
    mic_gain: FloatState,
    assist_gain: FloatState,
    clock_text: StrState,
    custom_wake_word: StrState,
    clock_face: StrState,
    zigbee_mode: StrState,
    zigbee_status: StrState,
    bt_status: StrState,
    speaker: StrState,
    music_viz: StrState,
    thinking_sound: StrState,
    case_color: StrState,
    clock_music: StrState,
    clock_format: StrState,
    language: StrState,
    pub(super) light: LightState,
    rssi: FloatState,
    ip: Option<Ipv4Addr>,
    started: Instant,
}

impl Cache {
    pub(super) fn new() -> Self {
        Self {
            media_state: MediaState::Idle,
            media_volume: 0.0,
            media_muted: false,
            sw_microphones: BoolState::default(),
            sw_clock: BoolState::default(),
            sw_clock_colon_blink: BoolState::default(),
            sw_clock_auto_bri: BoolState::default(),
            sw_clock_spoken_numbers: BoolState::default(),
            sw_auto_update: BoolState::default(),
            sw_nearest_answers: BoolState::default(),
            sw_voice_indication: BoolState::default(),
            sw_wake_sound: BoolState::default(),
            sw_bluetooth: BoolState::default(),
            bs_hw_mute: BoolState::default(),
            update: UpdateState::default(),
            update_has: false,
            lux: FloatState::default(),
            clock_bri: FloatState::default(),
            clock_scroll: FloatState::default(),
            led_speed: FloatState::default(),
            followup_duration: FloatState::default(),
            command_offset: FloatState::default(),
            mic_gain: FloatState::default(),
            assist_gain: FloatState::default(),
            clock_text: StrState::default(),
            custom_wake_word: StrState::default(),
            clock_face: StrState::default(),
            zigbee_mode: StrState::default(),
            zigbee_status: StrState::default(),
            bt_status: StrState::default(),
            speaker: StrState::default(),
            music_viz: StrState::default(),
            thinking_sound: StrState::default(),
            case_color: StrState::default(),
            clock_music: StrState::default(),
            clock_format: StrState::default(),
            language: StrState::default(),
            light: LightState::default(),
            rssi: FloatState::default(),
            ip: None,
            started: Instant::now(),
        }
    }
}

/// wlan0 signal level in dBm from /proc/net/wireless ("wlan0: 0000   58.  -52.  -256 ...").
pub(super) fn parse_wireless(text: &str) -> Option<f32> {
    text.lines().find_map(|l| {
        let mut w = l.split_whitespace();
        if w.next()? != "wlan0:" {
            return None;
        }
        u32::from_str_radix(w.next()?, 16).ok()?;
        w.next()?.parse::<f32>().ok()?;
        w.next()?.parse::<f32>().ok()
    })
}

pub(super) fn new_phrase() -> &'static str {
    match pulsar_core::i18n::language() {
        pulsar_core::i18n::Language::Ru => "＋ Новая фраза",
        pulsar_core::i18n::Language::En => "＋ New phrase",
    }
}

fn entity_head(w: &mut Writer, object_id: &str, key: u32, name: &str) {
    w.str(1, object_id, true);
    w.fixed32(2, key, true);
    w.str(3, name, true);
}

/// `None`: every state subscriber; `Some(id)`: that client only (initial states).
type To = Option<u64>;

impl Server {
    pub(super) fn states_on(&self) -> bool {
        self.clients.iter().any(Client::subscribes_states)
    }

    fn for_each_state_subscriber(&mut self, mut f: impl FnMut(&mut Self, u64)) {
        self.for_each_client(|s, id| {
            if s.client(id).is_some_and(|c| c.subscribes_states()) {
                f(s, id);
            }
        });
    }

    /// State updates go to every client that subscribed to states.
    pub(super) fn broadcast(&mut self, msg_type: u32, w: &Writer) {
        self.for_each_state_subscriber(|s, id| s.send_msg(id, msg_type, w));
    }

    fn emit_state(&mut self, to: To, msg_type: u32, w: &Writer) {
        match to {
            Some(id) => self.send_msg(id, msg_type, w),
            None => self.broadcast(msg_type, w),
        }
    }

    pub(super) fn send_device_info(&mut self, id: u64) {
        let supported = self.cfg.key_path.is_some();
        let mut w = Writer::new();
        w.str(2, &self.id.name, true);
        w.str(3, &self.id.mac, true);
        w.str(4, ESPHOME_VERSION, true);
        w.str(5, &self.id.compilation_time, true);
        w.str(6, &self.id.model, true);
        w.str(8, PROJECT_NAME, true);
        w.str(9, &self.id.project_version, true);
        w.str(12, &self.id.manufacturer, true);
        w.str(13, &self.id.friendly_name, true);
        w.u32(17, VOICE_FEATURES, false);
        w.boolean(19, supported, false); // api_encryption_supported
        w.boolean(26, supported && !self.key.has_key, false); // api_encryption_provisionable
        self.send_msg(id, msg::DEVICE_INFO_RESP, &w);
    }

    pub(super) fn send_device_caps(&mut self, id: u64) {
        let mut va = Writer::new();
        va.u32(1, VOICE_FEATURES, false);
        let mut w = Writer::new();
        w.msg(2, &va);
        self.send_msg(id, msg::DEVICE_CAPS_RESP, &w);
    }

    fn switch_listed(&self, id: SwitchId) -> bool {
        match id {
            SwitchId::Clock | SwitchId::ClockColonBlink => self.cfg.has_clock,
            SwitchId::ClockAutoBrightness => self.cfg.has_clock && self.cfg.has_auto_brightness,
            SwitchId::ClockSpokenNumbers => self.cfg.has_clock,
            SwitchId::Microphones
            | SwitchId::AutoUpdate
            | SwitchId::NearestAnswers
            | SwitchId::VoiceIndication
            | SwitchId::WakeSound => true,
            SwitchId::Bluetooth => self.cfg.bluetooth,
        }
    }

    /// The entity list in the C++ order (HA keeps it per device; keys and object_ids must not
    /// move).
    pub(super) fn list_entities(&mut self, id: u64) {
        let mut out: Vec<(u32, Writer)> = Vec::with_capacity(40);
        let mut w = Writer::new();
        entity_head(&mut w, "media_player", key::MEDIA, "Media Player");
        w.boolean(8, true, false); // supports_pause (deprecated, for older clients)
        for (channels, purpose) in [
            (2, FORMAT_PURPOSE_DEFAULT),
            (1, FORMAT_PURPOSE_ANNOUNCEMENT),
        ] {
            let mut s = Writer::new();
            s.str(1, "flac", false);
            s.u32(2, 48000, false);
            s.u32(3, channels, false);
            s.u32(4, purpose, false);
            s.u32(5, 2, false); // 16-bit
            w.msg(9, &s);
        }
        w.u32(11, MEDIA_FEATURES, false);
        out.push((msg::LIST_MEDIA_PLAYER, w));
        let switch = |oid, key, name, icon, category: Option<u32>| {
            let mut w = Writer::new();
            entity_head(&mut w, oid, key, name);
            w.str(5, icon, false);
            if let Some(c) = category {
                w.u32(8, c, false);
            }
            (msg::LIST_SWITCH, w)
        };
        out.push(switch(
            "microphones",
            key::SW_MICROPHONES,
            "Microphones",
            "mdi:microphone",
            None,
        ));
        if self.switch_listed(SwitchId::Clock) {
            out.push(switch(
                "clock_display",
                key::SW_CLOCK,
                "Clock display",
                "mdi:clock-digital",
                None,
            ));
        }
        let cfg = Some(ENTITY_CATEGORY_CONFIG);
        if self.switch_listed(SwitchId::ClockColonBlink) {
            out.push(switch(
                "clock_colon_blink",
                key::SW_CLOCK_COLON_BLINK,
                "Clock colon blink",
                "mdi:dots-vertical",
                cfg,
            ));
        }
        if self.switch_listed(SwitchId::ClockAutoBrightness) {
            out.push(switch(
                "clock_auto_brightness",
                key::SW_CLOCK_AUTO_BRI,
                "Clock auto brightness",
                "mdi:brightness-auto",
                cfg,
            ));
        }
        if self.switch_listed(SwitchId::ClockSpokenNumbers) {
            out.push(switch(
                "clock_spoken_numbers",
                key::SW_CLOCK_SPOKEN_NUMBERS,
                "Clock spoken numbers",
                "mdi:numeric",
                cfg,
            ));
        }
        out.push(switch(
            "auto_update",
            key::SW_AUTO_UPDATE,
            "Auto update",
            "mdi:update",
            cfg,
        ));
        out.push(switch(
            "nearest_station_answers",
            key::SW_NEAREST_ANSWERS,
            "Nearest station answers",
            "mdi:speaker-multiple",
            cfg,
        ));
        out.push(switch(
            "voice_indication",
            key::SW_VOICE_INDICATION,
            "Voice indication",
            "mdi:led-on",
            cfg,
        ));
        out.push(switch(
            "wake_sound",
            key::SW_WAKE_SOUND,
            "Wake sound",
            "mdi:volume-high",
            cfg,
        ));
        if self.cfg.bluetooth {
            out.push(switch(
                "bluetooth",
                key::SW_BLUETOOTH,
                "Bluetooth speaker",
                "mdi:bluetooth",
                None,
            ));
        }
        let number = |oid, key, name, icon, (min, max, step): (f32, f32, f32), unit| {
            let mut w = Writer::new();
            entity_head(&mut w, oid, key, name);
            w.str(5, icon, false);
            w.flt(6, min, false);
            w.flt(7, max, false);
            w.flt(8, step, false);
            w.u32(10, ENTITY_CATEGORY_CONFIG, false);
            w.str(11, unit, false);
            w.u32(12, NUMBER_MODE_SLIDER, false);
            (msg::LIST_NUMBER, w)
        };
        out.push(number(
            "led_speed",
            key::NUMBER_LED_SPEED,
            "LED speed",
            "mdi:speedometer",
            (LED_SPEED_MIN, LED_SPEED_MAX, 0.05),
            "×",
        ));
        out.push(number(
            "followup_duration",
            key::NUMBER_FOLLOWUP_DURATION,
            "Follow-up duration",
            "mdi:microphone-message",
            (0.0, crate::FOLLOWUP_DURATION_MAX_S as f32, 1.0),
            "s",
        ));
        out.push(number(
            "command_start_offset",
            key::NUMBER_COMMAND_OFFSET,
            "Command start offset",
            "mdi:arrow-expand-horizontal",
            (
                crate::COMMAND_OFFSET_MIN_MS as f32,
                crate::COMMAND_OFFSET_MAX_MS as f32,
                10.0,
            ),
            "ms",
        ));
        out.push(number(
            "microphone_gain",
            key::NUMBER_MIC_GAIN,
            "Microphone gain",
            "mdi:microphone-plus",
            (0.0, crate::MIC_GAIN_MAX_DB as f32, 1.0),
            "dB",
        ));
        out.push(number(
            "assist_response_gain",
            key::NUMBER_ASSIST_GAIN,
            "Assist response gain",
            "mdi:account-voice",
            (
                crate::ASSIST_GAIN_MIN_DB as f32,
                crate::ASSIST_GAIN_MAX_DB as f32,
                1.0,
            ),
            "dB",
        ));
        let select = |oid, key, name, icon, options: &[String], category: Option<u32>| {
            let mut w = Writer::new();
            entity_head(&mut w, oid, key, name);
            w.str(5, icon, false);
            for o in options {
                w.str(6, o, true);
            }
            if let Some(c) = category {
                w.u32(8, c, false);
            }
            (msg::LIST_SELECT, w)
        };
        out.push(select(
            "music_visualization",
            key::SELECT_MUSIC_VIZ,
            "Music visualization",
            "mdi:equalizer",
            &self.cfg.music_styles,
            cfg,
        ));
        out.push(select(
            "thinking_sound",
            key::SELECT_THINKING_SOUND,
            "Thinking sound",
            "mdi:timer-sand",
            &self.cfg.thinking_sounds,
            cfg,
        ));
        if self.cfg.case_colors.len() > 1 {
            out.push(select(
                "case_color",
                key::SELECT_CASE_COLOR,
                "Case color",
                "mdi:palette",
                &self.cfg.case_colors,
                cfg,
            ));
        }
        if self.cfg.has_clock {
            out.push(select(
                "clock_music",
                key::SELECT_CLOCK_MUSIC,
                "Clock music",
                "mdi:equalizer-outline",
                &self.cfg.clock_music_styles,
                cfg,
            ));
            out.push(select(
                "clock_format",
                key::SELECT_CLOCK_FORMAT,
                "Clock format",
                "mdi:hours-24",
                &self.cfg.clock_formats,
                cfg,
            ));
        }
        if !self.cfg.station_languages.is_empty() {
            out.push(select(
                "language",
                key::SELECT_LANGUAGE,
                "Language",
                "mdi:translate",
                &self.cfg.station_languages,
                cfg,
            ));
        }
        let mut w = Writer::new();
        entity_head(&mut w, "firmware", key::UPDATE, "Firmware");
        w.u32(7, ENTITY_CATEGORY_CONFIG, false);
        w.str(8, "firmware", false);
        out.push((msg::LIST_UPDATE, w));
        if self.cfg.has_hw_mic_mute {
            let mut w = Writer::new();
            entity_head(
                &mut w,
                "hardware_mic_mute",
                key::BS_HW_MIC_MUTE,
                "Hardware mic mute",
            );
            w.str(8, "mdi:microphone-off", false);
            w.u32(9, ENTITY_CATEGORY_DIAGNOSTIC, false);
            out.push((msg::LIST_BINARY_SENSOR, w));
        }
        if self.cfg.has_lux {
            let mut w = Writer::new();
            entity_head(&mut w, "illuminance", key::SENSOR_LUX, "Illuminance");
            w.str(6, "lx", false);
            w.i32(7, 0, false);
            w.str(9, "illuminance", false);
            w.u32(10, STATE_CLASS_MEASUREMENT, false);
            out.push((msg::LIST_SENSOR, w));
        }
        if self.cfg.has_clock {
            out.push(number(
                "clock_brightness",
                key::NUMBER_CLOCK_BRI,
                "Clock brightness",
                "mdi:brightness-6",
                (0.0, 100.0, 1.0),
                "%",
            ));
        }
        let mut w = Writer::new();
        let (light_oid, light_name) = match self.cfg.led_layout {
            LedLayout::Ring => ("ring", "Ring"),
            LedLayout::Station2Panel => ("panel", "Panel"),
        };
        entity_head(&mut w, light_oid, key::LIGHT_RING, light_name);
        w.str(11, "None", true);
        for e in &self.cfg.light_effects {
            w.str(11, e, true);
        }
        w.packed_u32(12, &[COLOR_MODE_RGB]);
        w.str(14, "mdi:led-strip-variant", false);
        out.push((msg::LIST_LIGHT, w));
        if self.cfg.has_buttons {
            let mut w = Writer::new();
            entity_head(&mut w, "button", key::EVENT_BUTTON, "Button");
            w.str(5, "mdi:gesture-tap-button", false);
            w.str(8, "button", false);
            for t in ["action", "action_long", "volume_up", "volume_down"] {
                w.str(9, t, true);
            }
            out.push((msg::LIST_EVENT, w));
        }
        let mut w = Writer::new();
        entity_head(
            &mut w,
            "voice_command",
            key::EVENT_VOICE_COMMAND,
            "Voice command",
        );
        w.str(5, "mdi:account-voice", false);
        for t in ["like", "dislike"] {
            w.str(9, t, true);
        }
        out.push((msg::LIST_EVENT, w));
        let mut w = Writer::new();
        entity_head(&mut w, "restart", key::BUTTON_RESTART, "Restart");
        w.u32(7, ENTITY_CATEGORY_CONFIG, false);
        w.str(8, "restart", false);
        out.push((msg::LIST_BUTTON, w));
        let sensor = |oid, key, name, unit, class, state_class| {
            let mut w = Writer::new();
            entity_head(&mut w, oid, key, name);
            w.str(6, unit, false);
            w.str(9, class, false);
            w.u32(10, state_class, false);
            w.u32(13, ENTITY_CATEGORY_DIAGNOSTIC, false);
            (msg::LIST_SENSOR, w)
        };
        out.push(sensor(
            "wifi_signal",
            key::SENSOR_RSSI,
            "Wi-Fi signal",
            "dBm",
            "signal_strength",
            STATE_CLASS_MEASUREMENT,
        ));
        out.push(sensor(
            "uptime",
            key::SENSOR_UPTIME,
            "Uptime",
            "s",
            "duration",
            STATE_CLASS_TOTAL_INCREASING,
        ));
        let text = |oid, key, name, icon| {
            let mut w = Writer::new();
            entity_head(&mut w, oid, key, name);
            w.str(5, icon, false);
            w.u32(7, ENTITY_CATEGORY_DIAGNOSTIC, false);
            (msg::LIST_TEXT_SENSOR, w)
        };
        out.push(text(
            "ip_address",
            key::TEXT_IP,
            "IP address",
            "mdi:ip-network",
        ));
        out.push(text("version", key::TEXT_VERSION, "Version", "mdi:new-box"));
        if self.cfg.bluetooth {
            out.push(text(
                "bluetooth",
                key::TEXT_BLUETOOTH,
                "Bluetooth",
                "mdi:bluetooth",
            ));
        }
        if self.cfg.has_clock {
            out.push(number(
                "clock_text_speed",
                key::NUMBER_CLOCK_SCROLL,
                "Clock text speed",
                "mdi:speedometer",
                (100.0, 2000.0, 50.0),
                "ms",
            ));
            let mut w = Writer::new();
            entity_head(&mut w, "clock_text", key::TEXT_CLOCK, "Clock text");
            w.str(5, "mdi:form-textbox", false);
            w.u32(9, CLOCK_TEXT_MAX as u32, false); // max_length
            out.push((msg::LIST_TEXT, w));
            out.push(select(
                "clock_face",
                key::SELECT_CLOCK_FACE,
                "Clock face",
                "mdi:emoticon-outline",
                &self.cfg.clock_faces,
                None,
            ));
        }
        if !self.cfg.zigbee_modes.is_empty() {
            out.push(select(
                "zigbee_role",
                key::SELECT_ZIGBEE_MODE,
                "Zigbee role",
                "mdi:zigbee",
                &self.cfg.zigbee_modes,
                cfg,
            ));
            let button = |oid, key, name, icon| {
                let mut w = Writer::new();
                entity_head(&mut w, oid, key, name);
                w.str(5, icon, false);
                w.u32(7, ENTITY_CATEGORY_CONFIG, false);
                (msg::LIST_BUTTON, w)
            };
            out.push(button(
                "zigbee_join",
                key::BUTTON_ZIGBEE_JOIN,
                "Zigbee join network",
                "mdi:link-variant",
            ));
            out.push(button(
                "zigbee_leave",
                key::BUTTON_ZIGBEE_LEAVE,
                "Zigbee leave network",
                "mdi:link-variant-off",
            ));
            out.push(text("zigbee", key::TEXT_ZIGBEE, "Zigbee", "mdi:zigbee"));
        }
        if self.cfg.has_speaker_id && self.key.has_key {
            out.push(text(
                "speaker",
                key::TEXT_SPEAKER,
                "Speaker",
                "mdi:account-voice",
            ));
        }
        if self.cfg.has_custom_wake {
            let ru = pulsar_core::i18n::language() == pulsar_core::i18n::Language::Ru;
            // HA сортирует настройки по имени. Общее начало держит поле и действия рядом.
            let setting = |oid, key, name, icon| {
                let mut w = Writer::new();
                entity_head(&mut w, oid, key, name);
                w.str(5, icon, false);
                w.u32(7, ENTITY_CATEGORY_CONFIG, false);
                w
            };
            let mut choices = vec![new_phrase().to_owned()];
            choices.extend(
                self.cfg
                    .wake_words
                    .iter()
                    .filter(|w| w.id.starts_with("custom:"))
                    .map(|w| w.phrase.clone()),
            );
            out.push(select(
                "wake_catalog",
                key::WAKE_CATALOG,
                if ru {
                    "Слово Активации · 1. Ввод фразы"
                } else {
                    "Wake word · 1. Choose phrase"
                },
                "mdi:format-list-bulleted",
                &choices,
                cfg,
            ));
            let mut w = setting(
                "wake_phrase_input",
                key::TEXT_CUSTOM_WAKE,
                if ru {
                    "Слово Активации · 2. Текст фразы"
                } else {
                    "Wake word · 2. Phrase text"
                },
                "mdi:form-textbox",
            );
            w.u32(9, CUSTOM_WAKE_MAX as u32, false);
            out.push((msg::LIST_TEXT, w));
            out.push((
                msg::LIST_BUTTON,
                setting(
                    "wake_phrase_add",
                    key::ADD_WAKE,
                    if ru {
                        "Слово Активации · 3. Добавить"
                    } else {
                        "Wake word · 3. Add"
                    },
                    "mdi:plus-circle-outline",
                ),
            ));
            out.push((
                msg::LIST_BUTTON,
                setting(
                    "wake_phrase_delete",
                    key::DELETE_WAKE,
                    if ru {
                        "Слово Активации · 4. Удалить"
                    } else {
                        "Wake word · 4. Delete"
                    },
                    "mdi:delete-outline",
                ),
            ));
        }
        // User-defined actions (HA registers esphome.<device>_<name>; every argument is required).
        let action = |name, key, args: &[(&str, u32)]| {
            let mut w = Writer::new();
            w.str(1, name, true);
            w.fixed32(2, key, true);
            for &(arg, ty) in args {
                let mut a = Writer::new();
                a.str(1, arg, true);
                a.u32(2, ty, false);
                w.msg(3, &a);
            }
            (msg::LIST_SERVICES, w)
        };
        if self.cfg.has_clock {
            out.push(action(
                "clock_show_text",
                key::ACTION_CLOCK_TEXT,
                &[("text", SERVICE_ARG_STRING), ("seconds", SERVICE_ARG_INT)],
            ));
            out.push(action(
                "clock_show_face",
                key::ACTION_CLOCK_FACE,
                &[("face", SERVICE_ARG_STRING), ("seconds", SERVICE_ARG_INT)],
            ));
        }
        out.push(action(
            "led_show",
            key::ACTION_LED_SHOW,
            &[
                ("effect", SERVICE_ARG_STRING),
                ("color", SERVICE_ARG_STRING),
                ("seconds", SERVICE_ARG_INT),
            ],
        ));
        if self.cfg.bluetooth {
            // on|off|play|pause|stop|next|prev — разбирает контроллер (pulsar-bt).
            out.push(action(
                "bt",
                key::ACTION_BT,
                &[("action", SERVICE_ARG_STRING)],
            ));
        }
        out.push((msg::LIST_DONE, Writer::new()));
        for (t, w) in &out {
            self.send_msg(id, *t, w);
        }
    }

    pub(super) fn send_va_config(&mut self, id: u64) {
        let mut w = Writer::new();
        for ww in &self.cfg.wake_words {
            let mut s = Writer::new();
            s.str(1, &ww.id, false);
            s.str(2, &ww.phrase, false);
            for l in &ww.languages {
                s.str(3, l, true);
            }
            w.msg(1, &s);
        }
        for a in &self.cfg.active_wake_words {
            w.str(2, a, true);
        }
        w.u32(3, if self.cfg.has_custom_wake { 2 } else { 1 }, false); // max_active_wake_words
        self.send_msg(id, msg::VA_CONFIG_RESP, &w);
    }

    // ------------------------------------------------------------ states

    fn send_media(&mut self, to: To) {
        let c = &self.cache;
        let mut w = Writer::new();
        w.fixed32(1, key::MEDIA, true);
        w.u32(2, c.media_state as u32, false);
        w.flt(3, c.media_volume, false);
        w.boolean(4, c.media_muted, false);
        self.emit_state(to, msg::MEDIA_PLAYER_STATE, &w);
    }

    /// SwitchStateResponse and BinarySensorStateResponse differ in the missing_state field.
    fn send_bool(&mut self, msg_type: u32, key: u32, s: BoolState, to: To) {
        let mut w = Writer::new();
        w.fixed32(1, key, true);
        w.boolean(2, s.v, false);
        let missing = if msg_type == msg::SWITCH_STATE { 4 } else { 3 };
        w.boolean(missing, !s.has, false);
        self.emit_state(to, msg_type, &w);
    }

    fn send_float(&mut self, msg_type: u32, key: u32, s: FloatState, to: To) {
        let mut w = Writer::new();
        w.fixed32(1, key, true);
        w.flt(2, s.v, false);
        w.boolean(3, !s.has, false);
        self.emit_state(to, msg_type, &w);
    }

    /// TextSensorState, TextState and SelectState share the layout key / state / missing_state.
    fn send_str(&mut self, msg_type: u32, key: u32, s: &str, has: bool, to: To) {
        let mut w = Writer::new();
        w.fixed32(1, key, true);
        w.str(2, s, false);
        w.boolean(3, !has, false);
        self.emit_state(to, msg_type, &w);
    }

    fn send_wake_choice(&mut self, value: &str, to: To) {
        let saved = self
            .cfg
            .wake_words
            .iter()
            .any(|w| w.id.starts_with("custom:") && w.phrase == value);
        self.send_str(
            msg::SELECT_STATE,
            key::WAKE_CATALOG,
            if saved { value } else { new_phrase() },
            true,
            to,
        );
    }

    fn send_cached_str(&mut self, msg_type: u32, key: u32, get: fn(&Cache) -> &StrState, to: To) {
        let s = get(&self.cache);
        let (v, has) = (s.v.clone(), s.has);
        self.send_str(msg_type, key, &v, has, to);
    }

    pub(super) fn send_light(&mut self, to: To) {
        // HA expects rgb normalised to max 1 with the scale carried in color_brightness.
        let l = &self.cache.light;
        let m = l.r.max(l.g).max(l.b);
        let norm = |v: f32| if m > 0.0 { v / m } else { 1.0 };
        let mut w = Writer::new();
        w.fixed32(1, key::LIGHT_RING, true);
        w.boolean(2, l.on, false);
        w.flt(3, l.brightness, false);
        w.flt(10, if m > 0.0 { m } else { 1.0 }, false);
        w.u32(11, COLOR_MODE_RGB, false);
        w.flt(4, norm(l.r), false);
        w.flt(5, norm(l.g), false);
        w.flt(6, norm(l.b), false);
        w.str(
            9,
            if l.effect.is_empty() {
                "None"
            } else {
                &l.effect
            },
            false,
        );
        self.emit_state(to, msg::LIGHT_STATE, &w);
    }

    fn send_update(&mut self, to: To) {
        let (u, has) = (&self.cache.update, self.cache.update_has);
        let mut w = Writer::new();
        w.fixed32(1, key::UPDATE, true);
        w.boolean(2, !has, false); // missing_state
        w.boolean(3, u.in_progress, false);
        w.boolean(4, u.has_progress, false);
        w.flt(5, u.progress, false);
        w.str(6, &u.current_version, false);
        w.str(7, &u.latest_version, false);
        w.str(8, &u.title, false);
        w.str(9, &u.release_summary, false);
        w.str(10, &u.release_url, false);

        let offer = (has && !u.latest_version.is_empty() && u.latest_version != u.current_version)
            .then(|| Arc::from(u.latest_version.as_str()));
        let send = |s: &mut Self, id| {
            s.send_msg_with(id, msg::UPDATE_STATE, &w, |c| c.queue_update_offer(&offer));
        };
        match to {
            Some(id) => send(self, id),
            None => self.for_each_state_subscriber(send),
        }
    }

    fn send_ip(&mut self, to: To) {
        let ip = self.cache.ip;
        let s = ip.map(|a| a.to_string()).unwrap_or_default();
        self.send_str(msg::TEXT_SENSOR_STATE, key::TEXT_IP, &s, ip.is_some(), to);
    }

    fn send_uptime(&mut self, to: To) {
        let secs = self.cache.started.elapsed().as_secs();
        let s = FloatState {
            has: true,
            v: secs as f32,
        };
        self.send_float(msg::SENSOR_STATE, key::SENSOR_UPTIME, s, to);
    }

    pub(super) fn send_all_states(&mut self, id: u64) {
        let to = Some(id);
        let (has_clock, has_lux) = (self.cfg.has_clock, self.cfg.has_lux);
        let c = &self.cache;
        let (mic, clock, auto_bri, spoken, auto, nearest, voice, wake_sound, bt, hw) = (
            c.sw_microphones,
            c.sw_clock,
            c.sw_clock_auto_bri,
            c.sw_clock_spoken_numbers,
            c.sw_auto_update,
            c.sw_nearest_answers,
            c.sw_voice_indication,
            c.sw_wake_sound,
            c.sw_bluetooth,
            c.bs_hw_mute,
        );
        let colon_blink = c.sw_clock_colon_blink;
        let (lux, bri, scroll, speed) = (c.lux, c.clock_bri, c.clock_scroll, c.led_speed);
        self.send_media(to);
        self.send_bool(msg::SWITCH_STATE, key::SW_MICROPHONES, mic, to);
        if self.switch_listed(SwitchId::Clock) {
            self.send_bool(msg::SWITCH_STATE, key::SW_CLOCK, clock, to);
        }
        if self.switch_listed(SwitchId::ClockColonBlink) {
            self.send_bool(
                msg::SWITCH_STATE,
                key::SW_CLOCK_COLON_BLINK,
                colon_blink,
                to,
            );
        }
        if self.switch_listed(SwitchId::ClockAutoBrightness) {
            self.send_bool(msg::SWITCH_STATE, key::SW_CLOCK_AUTO_BRI, auto_bri, to);
        }
        if self.switch_listed(SwitchId::ClockSpokenNumbers) {
            self.send_bool(msg::SWITCH_STATE, key::SW_CLOCK_SPOKEN_NUMBERS, spoken, to);
        }
        self.send_bool(msg::SWITCH_STATE, key::SW_AUTO_UPDATE, auto, to);
        self.send_bool(msg::SWITCH_STATE, key::SW_NEAREST_ANSWERS, nearest, to);
        self.send_bool(msg::SWITCH_STATE, key::SW_VOICE_INDICATION, voice, to);
        self.send_bool(msg::SWITCH_STATE, key::SW_WAKE_SOUND, wake_sound, to);
        if self.cfg.bluetooth {
            self.send_bool(msg::SWITCH_STATE, key::SW_BLUETOOTH, bt, to);
        }
        self.send_update(to);
        if self.cfg.has_hw_mic_mute {
            self.send_bool(msg::BINARY_SENSOR_STATE, key::BS_HW_MIC_MUTE, hw, to);
        }
        if has_lux {
            self.send_float(msg::SENSOR_STATE, key::SENSOR_LUX, lux, to);
        }
        if has_clock {
            self.send_float(msg::NUMBER_STATE, key::NUMBER_CLOCK_BRI, bri, to);
        }
        self.send_light(to);
        let rssi = self.cache.rssi;
        self.send_float(msg::SENSOR_STATE, key::SENSOR_RSSI, rssi, to);
        self.send_uptime(to);
        self.send_ip(to);
        let version = self.id.project_version.clone();
        self.send_str(
            msg::TEXT_SENSOR_STATE,
            key::TEXT_VERSION,
            &version,
            true,
            to,
        );
        if has_clock {
            self.send_float(msg::NUMBER_STATE, key::NUMBER_CLOCK_SCROLL, scroll, to);
            self.send_cached_str(msg::TEXT_STATE, key::TEXT_CLOCK, |c| &c.clock_text, to);
            self.send_cached_str(
                msg::SELECT_STATE,
                key::SELECT_CLOCK_FACE,
                |c| &c.clock_face,
                to,
            );
        }
        if self.cfg.has_custom_wake {
            let value = self.cache.custom_wake_word.v.clone();
            self.send_wake_choice(&value, to);
            self.send_cached_str(
                msg::TEXT_STATE,
                key::TEXT_CUSTOM_WAKE,
                |c| &c.custom_wake_word,
                to,
            );
        }
        self.send_float(msg::NUMBER_STATE, key::NUMBER_LED_SPEED, speed, to);
        self.send_float(
            msg::NUMBER_STATE,
            key::NUMBER_FOLLOWUP_DURATION,
            self.cache.followup_duration,
            to,
        );
        self.send_float(
            msg::NUMBER_STATE,
            key::NUMBER_COMMAND_OFFSET,
            self.cache.command_offset,
            to,
        );
        self.send_float(
            msg::NUMBER_STATE,
            key::NUMBER_MIC_GAIN,
            self.cache.mic_gain,
            to,
        );
        self.send_float(
            msg::NUMBER_STATE,
            key::NUMBER_ASSIST_GAIN,
            self.cache.assist_gain,
            to,
        );
        self.send_cached_str(
            msg::SELECT_STATE,
            key::SELECT_MUSIC_VIZ,
            |c| &c.music_viz,
            to,
        );
        self.send_cached_str(
            msg::SELECT_STATE,
            key::SELECT_THINKING_SOUND,
            |c| &c.thinking_sound,
            to,
        );
        if self.cfg.case_colors.len() > 1 {
            self.send_cached_str(
                msg::SELECT_STATE,
                key::SELECT_CASE_COLOR,
                |c| &c.case_color,
                to,
            );
        }
        if has_clock {
            self.send_cached_str(
                msg::SELECT_STATE,
                key::SELECT_CLOCK_MUSIC,
                |c| &c.clock_music,
                to,
            );
            self.send_cached_str(
                msg::SELECT_STATE,
                key::SELECT_CLOCK_FORMAT,
                |c| &c.clock_format,
                to,
            );
        }
        if !self.cfg.station_languages.is_empty() {
            self.send_cached_str(msg::SELECT_STATE, key::SELECT_LANGUAGE, |c| &c.language, to);
        }
        if !self.cfg.zigbee_modes.is_empty() {
            self.send_cached_str(
                msg::SELECT_STATE,
                key::SELECT_ZIGBEE_MODE,
                |c| &c.zigbee_mode,
                to,
            );
            self.send_cached_str(
                msg::TEXT_SENSOR_STATE,
                key::TEXT_ZIGBEE,
                |c| &c.zigbee_status,
                to,
            );
        }
        if self.cfg.bluetooth {
            self.send_cached_str(
                msg::TEXT_SENSOR_STATE,
                key::TEXT_BLUETOOTH,
                |c| &c.bt_status,
                to,
            );
        }
        if self.cfg.has_speaker_id && self.key.has_key {
            self.send_cached_str(
                msg::TEXT_SENSOR_STATE,
                key::TEXT_SPEAKER,
                |c| &c.speaker,
                to,
            );
        }
    }

    /// Reads RSSI and the IP into the cache (once at start, then on the 60 s timer only: a
    /// client flooding SubscribeStates must not cost getifaddrs and /proc reads each time; the
    /// C++ server refreshed on every subscription). RSSI and uptime go out every period, the IP
    /// when it changed; `publish` false only fills the cache.
    pub(super) fn refresh_diagnostics(&mut self, publish: bool) {
        let dbm = std::fs::read_to_string("/proc/net/wireless")
            .ok()
            .and_then(|t| parse_wireless(&t));
        self.cache.rssi = FloatState {
            has: dbm.is_some(),
            v: dbm.unwrap_or(self.cache.rssi.v),
        };
        // getifaddrs failing keeps the address we had.
        let ip = match pulsar_core::net::best_interface_checked() {
            Ok(iface) => iface.map(|i| i.addr),
            Err(()) => self.cache.ip,
        };
        let ip_changed = ip != self.cache.ip;
        self.cache.ip = ip;
        if !publish || !self.states_on() {
            return;
        }
        let rssi = self.cache.rssi;
        self.send_float(msg::SENSOR_STATE, key::SENSOR_RSSI, rssi, None);
        self.send_uptime(None);
        if ip_changed {
            self.send_ip(None);
        }
    }

    // ------------------------------------------------------------ publish (handle commands)

    pub(super) fn publish(&mut self, p: Publish) {
        let on = self.states_on();
        // Entities the device does not list get no states; the config is fixed for the process,
        // so most of them skip the cache too (the clock text and the switches other than the
        // clock's are still cached).
        let (has_clock, has_lux) = (self.cfg.has_clock, self.cfg.has_lux);
        let switch_listed = match &p {
            Publish::Switch(id, _) => self.switch_listed(*id),
            _ => false,
        };
        let c = &mut self.cache;
        match p {
            Publish::Media(st, volume, muted) => {
                c.media_state = st;
                c.media_volume = clamp01(volume);
                c.media_muted = muted;
                if on {
                    self.send_media(None);
                }
            }
            Publish::Switch(id, v) => {
                if id == SwitchId::Clock && !self.cfg.has_clock {
                    return;
                }
                let (s, key) = match id {
                    SwitchId::Microphones => (&mut c.sw_microphones, key::SW_MICROPHONES),
                    SwitchId::Clock => (&mut c.sw_clock, key::SW_CLOCK),
                    SwitchId::ClockColonBlink => {
                        (&mut c.sw_clock_colon_blink, key::SW_CLOCK_COLON_BLINK)
                    }
                    SwitchId::ClockAutoBrightness => {
                        (&mut c.sw_clock_auto_bri, key::SW_CLOCK_AUTO_BRI)
                    }
                    SwitchId::ClockSpokenNumbers => {
                        (&mut c.sw_clock_spoken_numbers, key::SW_CLOCK_SPOKEN_NUMBERS)
                    }
                    SwitchId::AutoUpdate => (&mut c.sw_auto_update, key::SW_AUTO_UPDATE),
                    SwitchId::NearestAnswers => {
                        (&mut c.sw_nearest_answers, key::SW_NEAREST_ANSWERS)
                    }
                    SwitchId::VoiceIndication => {
                        (&mut c.sw_voice_indication, key::SW_VOICE_INDICATION)
                    }
                    SwitchId::WakeSound => (&mut c.sw_wake_sound, key::SW_WAKE_SOUND),
                    SwitchId::Bluetooth => (&mut c.sw_bluetooth, key::SW_BLUETOOTH),
                };
                *s = BoolState { has: true, v };
                let s = *s;
                if on && switch_listed {
                    self.send_bool(msg::SWITCH_STATE, key, s, None);
                }
            }
            Publish::BinarySensor(BinarySensorId::HwMicMute, v) => {
                if !self.cfg.has_hw_mic_mute {
                    return;
                }
                c.bs_hw_mute = BoolState { has: true, v };
                let s = c.bs_hw_mute;
                if on {
                    self.send_bool(msg::BINARY_SENSOR_STATE, key::BS_HW_MIC_MUTE, s, None);
                }
            }
            Publish::Sensor(SensorId::Illuminance, v) => {
                if !self.cfg.has_lux {
                    return;
                }
                c.lux = FloatState { has: true, v };
                let s = c.lux;
                if on && has_lux {
                    self.send_float(msg::SENSOR_STATE, key::SENSOR_LUX, s, None);
                }
            }
            Publish::Number(id, v) => {
                if matches!(id, NumberId::ClockBrightness | NumberId::ClockScroll)
                    && !self.cfg.has_clock
                {
                    return;
                }
                let (s, key) = match id {
                    NumberId::ClockBrightness => (&mut c.clock_bri, key::NUMBER_CLOCK_BRI),
                    NumberId::ClockScroll => (&mut c.clock_scroll, key::NUMBER_CLOCK_SCROLL),
                    NumberId::LedSpeed => (&mut c.led_speed, key::NUMBER_LED_SPEED),
                    NumberId::FollowupDuration => {
                        (&mut c.followup_duration, key::NUMBER_FOLLOWUP_DURATION)
                    }
                    NumberId::CommandOffset => (&mut c.command_offset, key::NUMBER_COMMAND_OFFSET),
                    NumberId::MicGain => (&mut c.mic_gain, key::NUMBER_MIC_GAIN),
                    NumberId::AssistGain => (&mut c.assist_gain, key::NUMBER_ASSIST_GAIN),
                };
                *s = FloatState { has: true, v };
                let s = *s;
                if on
                    && (has_clock
                        || matches!(
                            id,
                            NumberId::LedSpeed
                                | NumberId::FollowupDuration
                                | NumberId::CommandOffset
                                | NumberId::MicGain
                                | NumberId::AssistGain
                        ))
                {
                    self.send_float(msg::NUMBER_STATE, key, s, None);
                }
            }
            Publish::Text(TextId::ClockText, v) => {
                if on && has_clock {
                    self.send_str(msg::TEXT_STATE, key::TEXT_CLOCK, &v, true, None);
                }
                self.cache.clock_text = StrState { has: true, v };
            }
            Publish::Text(TextId::CustomWakeWord, v) => {
                if on && self.cfg.has_custom_wake {
                    self.send_wake_choice(&v, None);
                    self.send_str(msg::TEXT_STATE, key::TEXT_CUSTOM_WAKE, &v, true, None);
                }
                self.cache.custom_wake_word = StrState { has: true, v };
            }
            Publish::Select(id, v) => {
                if matches!(
                    id,
                    SelectId::ClockFace | SelectId::ClockMusic | SelectId::ClockFormat
                ) && !self.cfg.has_clock
                {
                    return;
                }
                if id == SelectId::CaseColor && self.cfg.case_colors.len() <= 1 {
                    return;
                }
                if id == SelectId::ZigbeeMode && self.cfg.zigbee_modes.is_empty() {
                    return;
                }
                if id == SelectId::Language && self.cfg.station_languages.is_empty() {
                    return;
                }
                let key = match id {
                    SelectId::ClockFace => key::SELECT_CLOCK_FACE,
                    SelectId::ZigbeeMode => key::SELECT_ZIGBEE_MODE,
                    SelectId::MusicViz => key::SELECT_MUSIC_VIZ,
                    SelectId::ThinkingSound => key::SELECT_THINKING_SOUND,
                    SelectId::CaseColor => key::SELECT_CASE_COLOR,
                    SelectId::ClockMusic => key::SELECT_CLOCK_MUSIC,
                    SelectId::ClockFormat => key::SELECT_CLOCK_FORMAT,
                    SelectId::Language => key::SELECT_LANGUAGE,
                };
                if on
                    && (has_clock
                        || !matches!(
                            id,
                            SelectId::ClockFace | SelectId::ClockMusic | SelectId::ClockFormat
                        ))
                {
                    self.send_str(msg::SELECT_STATE, key, &v, true, None);
                }
                let c = &mut self.cache;
                let s = match id {
                    SelectId::ClockFace => &mut c.clock_face,
                    SelectId::ZigbeeMode => &mut c.zigbee_mode,
                    SelectId::MusicViz => &mut c.music_viz,
                    SelectId::ThinkingSound => &mut c.thinking_sound,
                    SelectId::CaseColor => &mut c.case_color,
                    SelectId::ClockMusic => &mut c.clock_music,
                    SelectId::ClockFormat => &mut c.clock_format,
                    SelectId::Language => &mut c.language,
                };
                *s = StrState { has: true, v };
            }
            Publish::TextSensor(TextSensorId::Zigbee, v) => {
                if !self.cfg.zigbee_modes.is_empty() {
                    if on {
                        self.send_str(msg::TEXT_SENSOR_STATE, key::TEXT_ZIGBEE, &v, true, None);
                    }
                    self.cache.zigbee_status = StrState { has: true, v };
                }
            }
            Publish::TextSensor(TextSensorId::Bluetooth, v) => {
                if self.cfg.bluetooth {
                    if on {
                        self.send_str(msg::TEXT_SENSOR_STATE, key::TEXT_BLUETOOTH, &v, true, None);
                    }
                    self.cache.bt_status = StrState { has: true, v };
                }
            }
            Publish::TextSensor(TextSensorId::Speaker, v) => {
                if self.cfg.has_speaker_id && self.key.has_key {
                    if on {
                        self.send_str(msg::TEXT_SENSOR_STATE, key::TEXT_SPEAKER, &v, true, None);
                    }
                    self.cache.speaker = StrState { has: true, v };
                }
            }
            Publish::Light(st) => {
                c.light = st;
                if on {
                    self.send_light(None);
                }
            }
            Publish::Event(id, event_type) => {
                if !on {
                    return;
                }
                let key = match id {
                    EventId::Button if self.cfg.has_buttons => key::EVENT_BUTTON,
                    EventId::Button => return,
                    EventId::VoiceCommand => key::EVENT_VOICE_COMMAND,
                };
                let mut w = Writer::new();
                w.fixed32(1, key, true);
                w.str(2, &event_type, true);
                self.broadcast(msg::EVENT_RESP, &w);
            }
            Publish::Update(st) => {
                c.update = *st;
                c.update_has = true;
                if on {
                    self.send_update(None);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wireless_level() {
        let text = "Inter-| sta-|   Quality        |   Discarded packets\n \
                    face | tus | link level noise |  nwid  crypt\n \
                    wlan0: 0000   58.  -52.  -256        0      0\n";
        assert_eq!(parse_wireless(text), Some(-52.0));
        assert_eq!(parse_wireless("  eth0: 0000 1. -3. -256\n"), None);
        assert_eq!(parse_wireless("  wlan0: zz 1. -3.\n"), None);
        assert_eq!(parse_wireless(""), None);
    }

    #[test]
    fn clamp01_keeps_nan() {
        assert_eq!(clamp01(-1.0), 0.0);
        assert_eq!(clamp01(2.0), 1.0);
        assert_eq!(clamp01(0.25), 0.25);
        assert!(clamp01(f32::NAN).is_nan());
    }
}
