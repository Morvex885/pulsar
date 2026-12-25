//! Entities: the golden bytes of the C++ api_selftest configuration, the command parsers at
//! their limits, publishing.

use super::*;
use crate::server::entities::key;
use crate::types::*;
use pulsar_core::{i18n::Language, model::LedLayout};

const RAW: &str = include_str!("../../../tests/golden/selftest_raw.txt");

/// The C++ api_selftest's identity and configuration (satellite/tools/api_selftest.cpp, tag rust-port-base).
fn selftest(compilation_time: &str) -> (DeviceIdentity, ApiConfig) {
    let s = |v: &[&str]| v.iter().map(|s| (*s).to_owned()).collect::<Vec<_>>();
    let ww = |id: &str, phrase: &str| WakeWordInfo {
        id: id.into(),
        phrase: phrase.into(),
        languages: s(&["ru"]),
    };
    let id = DeviceIdentity {
        name: "pulsar-selftest".into(),
        friendly_name: "Яндекс Станция Миди (selftest)".into(),
        mac: "02:00:00:C0:FF:EE".into(),
        model: "Yandex Station Midi".into(),
        board: "cucumber".into(),
        manufacturer: "Yandex".into(),
        project_version: "0.1.0".into(),
        compilation_time: compilation_time.into(),
    };
    let cfg = ApiConfig {
        wake_words: vec![ww("alisa", "Алиса"), ww("yandex", "Яндекс")],
        active_wake_words: s(&["alisa"]),
        light_effects: s(&["Rainbow", "Pulse"]),
        clock_faces: s(&["None", "Smiley"]),
        music_styles: s(&["Off", "All styles", "Spectrum"]),
        thinking_sounds: s(&["Off", "Wood", "Drop"]),
        case_colors: s(&["None", "blue"]),
        clock_music_styles: s(&["Off", "Levels"]),
        clock_formats: s(&["24h", "12h"]),
        station_languages: Language::ALL
            .iter()
            .map(|lang| lang.label().into())
            .collect(),
        zigbee_modes: s(&["Coordinator", "Router"]),
        bluetooth: false, // golden-дампе соответствия C++ selftest: BT-сущностей в нём нет
        led_layout: Default::default(),
        has_clock: true,
        has_lux: true,
        has_hw_mic_mute: true,
        has_buttons: true,
        has_speaker_id: false,
        has_custom_wake: false,
        has_auto_brightness: true,
        key_path: None,
    };
    (id, cfg)
}

fn publish_selftest_states(h: &ApiHandle) {
    h.publish_media(MediaState::Idle, 0.5, false);
    h.publish_switch(SwitchId::Microphones, true);
    h.publish_switch(SwitchId::Clock, true);
    h.publish_switch(SwitchId::VoiceIndication, true);
    h.publish_number(NumberId::LedSpeed, 1.0);
    h.publish_select(SelectId::MusicViz, "All styles");
    h.publish_select(SelectId::ThinkingSound, "Off");
    h.publish_select(SelectId::CaseColor, "None");
    h.publish_select(SelectId::ClockMusic, "Off");
    h.publish_select(SelectId::ClockFormat, "24h");
    h.publish_select(SelectId::Language, "Русский");
    h.publish_binary_sensor(BinarySensorId::HwMicMute, false);
    h.publish_number(NumberId::ClockBrightness, 50.0);
    h.publish_light(&LightState {
        on: true,
        brightness: 0.8,
        r: 0.0,
        g: 0.5,
        b: 1.0,
        effect: String::new(),
    });
    h.publish_number(NumberId::ClockScroll, 400.0);
    h.publish_text(TextId::ClockText, "");
    h.publish_select(SelectId::ClockFace, "None");
    h.publish_select(SelectId::ZigbeeMode, "Coordinator");
    h.publish_text_sensor(TextSensorId::Zigbee, "coordinator: PAN 0x1234, channel 15");
}

fn start_with(id: DeviceIdentity, cfg: ApiConfig) -> (ApiHandle, UnboundedReceiver<ApiEvent>, u16) {
    let listener = bind(0).unwrap();
    let port = listener.port();
    let s = spawn(id, cfg, listener);
    let h = ApiHandle {
        cmds: s.cmds,
        shared: s.shared,
    };
    (h, s.events, port)
}

/// Message type and fixed32 key of a state message (field 1), for the masked comparison.
fn state_key(m: &[u8]) -> Option<u32> {
    field(m, 1)
        .filter(|f| f.wt == WireType::Fixed32)
        .map(|f| f.u32())
}

#[tokio::test]
async fn selftest_matches_cxx_golden_bytes() {
    let golden: Vec<(u32, Vec<u8>)> = RAW
        .lines()
        .filter(|l| !l.starts_with('#'))
        .map(|l| {
            let (t, hex) = l.split_once(' ').unwrap();
            (t.parse().unwrap(), unhex(hex))
        })
        .collect();
    // compilation_time is the C++ build's __DATE__ / __TIME__.
    let info = &golden
        .iter()
        .find(|(t, _)| *t == msg::DEVICE_INFO_RESP)
        .unwrap()
        .1;
    let built = field(info, 5).unwrap().str();
    local()
        .run_until(async {
            let (id, cfg) = selftest(&built);
            let (h, _rx, port) = start_with(id, cfg);
            publish_selftest_states(&h);
            let mut p = Peer::connect(port).await;
            let mut got = Vec::new();
            let mut w = Writer::new();
            w.str(1, "raw", false);
            w.u32(2, 1, false);
            w.u32(3, 10, false);
            p.send(msg::HELLO_REQ, &w).await;
            got.push(p.recv().await.unwrap());
            got.push(p.recv().await.unwrap());
            for req in [
                msg::DEVICE_INFO_REQ,
                msg::DEVICE_CAPS_REQ,
                msg::VA_CONFIG_REQ,
            ] {
                p.send(req, &Writer::new()).await;
                got.push(p.recv().await.unwrap());
            }
            p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
            loop {
                let m = p.recv().await.unwrap();
                let done = m.0 == msg::LIST_DONE;
                got.push(m);
                if done {
                    break;
                }
            }
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            while got.len() < golden.len() {
                got.push(p.recv().await.unwrap());
            }
            assert!(p.sync().await.is_empty());
            assert_eq!(got.len(), golden.len());
            for (i, (g, r)) in golden.iter().zip(&got).enumerate() {
                assert_eq!(g.0, r.0, "message {i}");
                // Diagnostics of the host: Wi-Fi signal, uptime, IP.
                let k = state_key(&g.1);
                let host_dependent = matches!(
                    (g.0, k),
                    (
                        msg::SENSOR_STATE,
                        Some(key::SENSOR_RSSI | key::SENSOR_UPTIME)
                    ) | (msg::TEXT_SENSOR_STATE, Some(key::TEXT_IP))
                );
                if host_dependent {
                    assert_eq!(k, state_key(&r.1), "message {i}");
                } else {
                    assert_eq!(
                        crate::proto::golden::hex(&g.1),
                        crate::proto::golden::hex(&r.1),
                        "message {i} type {}",
                        g.0
                    );
                }
            }
        })
        .await;
}

struct Cmd<'a> {
    p: &'a mut Peer,
}

impl Cmd<'_> {
    async fn send(&mut self, t: u32, w: Writer) {
        self.p.send(t, &w).await;
    }
}

fn kv(k: u32, f: impl FnOnce(&mut Writer)) -> Writer {
    let mut w = Writer::new();
    w.fixed32(1, k, true);
    f(&mut w);
    w
}

/// Every event that came, after a round trip.
async fn drain(p: &mut Peer, rx: &mut UnboundedReceiver<ApiEvent>) -> Vec<ApiEvent> {
    p.sync().await;
    let mut v = Vec::new();
    while let Ok(e) = rx.try_recv() {
        v.push(e);
    }
    v
}

#[tokio::test]
async fn commands_are_validated_like_cxx() {
    local()
        .run_until(async {
            let (id, mut cfg) = selftest("now");
            cfg.has_speaker_id = true;
            let (h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            let mut c = Cmd { p: &mut p };

            // Numbers: NaN dropped, values clamped to each entity's range.
            for (k, v) in [
                (key::NUMBER_CLOCK_BRI, f32::NAN),
                (key::NUMBER_CLOCK_BRI, 150.0),
                (key::NUMBER_CLOCK_BRI, -5.0),
                (key::NUMBER_CLOCK_SCROLL, 50.0),
                (key::NUMBER_CLOCK_SCROLL, 5000.0),
                (key::NUMBER_LED_SPEED, 0.1),
                (key::NUMBER_LED_SPEED, 9.0),
                (999, 1.0),
            ] {
                c.send(msg::NUMBER_CMD, kv(k, |w| w.flt(2, v, true))).await;
            }
            assert_eq!(
                drain(c.p, &mut rx).await,
                [
                    ApiEvent::Number(NumberId::ClockBrightness, 100.0),
                    ApiEvent::Number(NumberId::ClockBrightness, 0.0),
                    ApiEvent::Number(NumberId::ClockScroll, 100.0),
                    ApiEvent::Number(NumberId::ClockScroll, 2000.0),
                    ApiEvent::Number(NumberId::LedSpeed, 0.25),
                    ApiEvent::Number(NumberId::LedSpeed, 4.0),
                ]
            );

            // Text: at most 64 characters, counted on the bytes as sent (as C++ did).
            let text = |b: Vec<u8>| kv(key::TEXT_CLOCK, |w| w.bytes(2, &b, true));
            c.send(msg::TEXT_CMD, text("я".repeat(64).into_bytes()))
                .await;
            c.send(msg::TEXT_CMD, text("я".repeat(65).into_bytes()))
                .await;
            // Counted on the decoded text: "a" + 63 stray continuation bytes is 64 characters
            // (63 U+FFFD), one more is too long.
            let mut odd = b"a".to_vec();
            odd.extend_from_slice(&[0x80; 63]);
            c.send(msg::TEXT_CMD, text(odd.clone())).await;
            let mut too_odd = odd.clone();
            too_odd.push(0x80);
            c.send(msg::TEXT_CMD, text(too_odd)).await;
            assert_eq!(
                drain(c.p, &mut rx).await,
                [
                    ApiEvent::Text(TextId::ClockText, "я".repeat(64)),
                    ApiEvent::Text(
                        TextId::ClockText,
                        String::from_utf8_lossy(&odd).into_owned()
                    ),
                ]
            );

            // Selects: only the entity's options; switches: known keys only.
            let select = |k, s: &str| kv(k, |w| w.str(2, s, true));
            c.send(msg::SELECT_CMD, select(key::SELECT_CLOCK_FACE, "Smiley"))
                .await;
            c.send(msg::SELECT_CMD, select(key::SELECT_CLOCK_FACE, "Frown"))
                .await;
            c.send(msg::SELECT_CMD, select(key::SELECT_MUSIC_VIZ, "Spectrum"))
                .await;
            c.send(msg::SELECT_CMD, select(key::SELECT_CASE_COLOR, "Spectrum"))
                .await;
            c.send(msg::SELECT_CMD, select(key::SELECT_ZIGBEE_MODE, "Router"))
                .await;
            c.send(msg::SELECT_CMD, select(key::SELECT_CLOCK_MUSIC, "Levels"))
                .await;
            c.send(msg::SELECT_CMD, select(key::SELECT_CLOCK_FORMAT, "12h"))
                .await;
            c.send(msg::SELECT_CMD, select(key::SELECT_CLOCK_FORMAT, "13h"))
                .await;
            c.send(
                msg::SWITCH_CMD,
                kv(key::SW_NEAREST_ANSWERS, |w| w.boolean(2, true, true)),
            )
            .await;
            c.send(msg::SWITCH_CMD, kv(key::SW_VOICE_INDICATION, |_| {}))
                .await;
            // Ключ бывшего «Command right after wake word»: команда от старой сущности HA
            // отбрасывается.
            c.send(msg::SWITCH_CMD, kv(32, |w| w.boolean(2, true, true)))
                .await;
            c.send(
                msg::SWITCH_CMD,
                kv(key::SW_CLOCK_AUTO_BRI, |w| w.boolean(2, true, true)),
            )
            .await;
            c.send(
                msg::SWITCH_CMD,
                kv(key::SW_CLOCK_SPOKEN_NUMBERS, |w| w.boolean(2, true, true)),
            )
            .await;
            c.send(
                msg::SWITCH_CMD,
                kv(key::MEDIA, |w| w.boolean(2, true, true)),
            )
            .await;
            assert_eq!(
                drain(c.p, &mut rx).await,
                [
                    ApiEvent::Select(SelectId::ClockFace, "Smiley".into()),
                    ApiEvent::Select(SelectId::MusicViz, "Spectrum".into()),
                    ApiEvent::Select(SelectId::ZigbeeMode, "Router".into()),
                    ApiEvent::Select(SelectId::ClockMusic, "Levels".into()),
                    ApiEvent::Select(SelectId::ClockFormat, "12h".into()),
                    ApiEvent::Switch(SwitchId::NearestAnswers, true),
                    ApiEvent::Switch(SwitchId::VoiceIndication, false),
                    ApiEvent::Switch(SwitchId::ClockAutoBrightness, true),
                    ApiEvent::Switch(SwitchId::ClockSpokenNumbers, true),
                ]
            );

            // Media: volume clamped, unknown command values dropped, fields only when set.
            c.send(
                msg::MEDIA_PLAYER_CMD,
                kv(key::MEDIA, |w| {
                    w.boolean(4, true, false);
                    w.flt(5, 1.5, false);
                    w.boolean(2, true, false);
                    w.u32(3, 99, false);
                }),
            )
            .await;
            c.send(
                msg::MEDIA_PLAYER_CMD,
                kv(key::MEDIA, |w| {
                    w.boolean(6, true, false);
                    w.str(7, "http://x/a.mp3", false);
                    w.boolean(8, true, false);
                    w.boolean(9, true, false);
                    w.boolean(2, true, false); // command PLAY (0 = absent field)
                }),
            )
            .await;
            assert_eq!(
                drain(c.p, &mut rx).await,
                [
                    ApiEvent::MediaCommand(MediaCommandRequest {
                        command: None,
                        volume: Some(1.0),
                        media_url: None,
                        announcement: None,
                    }),
                    ApiEvent::MediaCommand(MediaCommandRequest {
                        command: Some(MediaCommand::Play),
                        volume: None,
                        media_url: Some("http://x/a.mp3".into()),
                        announcement: Some(true),
                    }),
                ]
            );

            // Check/None не требуют предложения; неверные ключи и команды игнорируются.
            for (k, cmd) in [
                (key::UPDATE, 2),
                (key::UPDATE, 0),
                (key::UPDATE, 3),
                (key::MEDIA, 2),
            ] {
                c.send(msg::UPDATE_CMD, kv(k, |w| w.u32(2, cmd, false)))
                    .await;
            }
            assert_eq!(
                drain(c.p, &mut rx).await,
                [
                    ApiEvent::Update(UpdateCommand::Check),
                    ApiEvent::Update(UpdateCommand::None),
                ]
            );

            // Actions: argument counts, sint32 and legacy int arguments, effect and face checks.
            let action = |k, args: &[(Option<&str>, Option<i32>, Option<i32>)]| {
                let mut w = Writer::new();
                w.fixed32(1, k, true);
                for (s, sint, legacy) in args {
                    let mut a = Writer::new();
                    if let Some(s) = s {
                        a.str(4, s, true);
                    }
                    if let Some(i) = *sint {
                        a.u32(5, ((i << 1) ^ (i >> 31)) as u32, true);
                    }
                    if let Some(i) = *legacy {
                        a.i32(2, i, true);
                    }
                    w.msg(2, &a);
                }
                w
            };
            let s = |v| (Some(v), None, None);
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(key::ACTION_CLOCK_TEXT, &[s("Hi"), (None, Some(-5), None)]),
            )
            .await;
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(key::ACTION_CLOCK_TEXT, &[s("Hi")]),
            )
            .await;
            let long = "x".repeat(65);
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(key::ACTION_CLOCK_TEXT, &[s(&long), (None, Some(1), None)]),
            )
            .await;
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(
                    key::ACTION_CLOCK_FACE,
                    &[s("Smiley"), (None, None, Some(7))],
                ),
            )
            .await;
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(key::ACTION_CLOCK_FACE, &[s("Frown"), (None, None, Some(7))]),
            )
            .await;
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(key::ACTION_CLOCK_FACE, &[s(""), (None, None, Some(0))]),
            )
            .await;
            // Старые публичные действия не работают даже с поддержкой профилей.
            for k in [56, 57] {
                c.send(msg::EXECUTE_SERVICE_REQ, action(k, &[s("Мама")]))
                    .await;
            }
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(
                    key::ACTION_LED_SHOW,
                    &[s("None"), s("#ff0000"), (None, Some(3), None)],
                ),
            )
            .await;
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(
                    key::ACTION_LED_SHOW,
                    &[s("Strobe"), s("#ff0000"), (None, Some(3), None)],
                ),
            )
            .await;
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(
                    key::ACTION_LED_SHOW,
                    &[s("Pulse"), s("red"), (None, Some(3), None)],
                ),
            )
            .await;
            // Действие `bt` с верными аргументами, но адаптера нет в selftest-конфиге — сервер
            // его не объявляет и команды дропает.
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(key::ACTION_BT, &[s("pause")]),
            )
            .await;
            c.send(
                msg::EXECUTE_SERVICE_REQ,
                action(key::ACTION_BT, &[s("a"), s("b")]),
            )
            .await;
            c.send(msg::EXECUTE_SERVICE_REQ, action(999, &[s("a"), s("b")]))
                .await;
            // Сохранённые в HA кнопки и поле имени больше не управляют профилями.
            for k in 49..=51 {
                c.send(msg::BUTTON_CMD, kv(k, |_| {})).await;
            }
            c.send(msg::TEXT_CMD, kv(48, |w| w.str(2, "Мама", false)))
                .await;
            let act = |id, v: &str, seconds| ApiEvent::Action {
                id,
                value: v.into(),
                seconds,
            };
            let show = |e: &str, color: &str| ApiEvent::LedShow {
                effect: e.into(),
                color: color.into(),
                seconds: 3,
            };
            assert_eq!(
                drain(c.p, &mut rx).await,
                [
                    act(ActionId::ClockShowText, "Hi", -5),
                    act(ActionId::ClockShowFace, "Smiley", 7),
                    act(ActionId::ClockShowFace, "", 0),
                    show("", "#ff0000"),
                    show("Pulse", "red"),
                ]
            );

            // Light: rgb scaled by color_brightness, effect "None" -> "", transition default and
            // cap; the server echoes the normalised state to state subscribers.
            c.send(
                msg::LIGHT_CMD,
                kv(key::LIGHT_RING, |w| {
                    w.boolean(2, true, false);
                    w.boolean(3, true, false);
                    w.boolean(6, true, false);
                    w.flt(7, 1.0, false);
                    w.flt(8, 0.5, false);
                    w.flt(9, 2.0, false);
                    w.boolean(20, true, false);
                    w.flt(21, 0.5, false);
                    w.boolean(18, true, false);
                    w.str(19, "None", false);
                }),
            )
            .await;
            c.send(
                msg::LIGHT_CMD,
                kv(key::LIGHT_RING, |w| {
                    w.boolean(20, true, false);
                    w.flt(21, 1.0, false);
                    w.boolean(14, true, false);
                    w.u32(15, 600_000, false);
                }),
            )
            .await;
            let light = |r, g, b, transition_ms| ApiEvent::Light {
                state: LightState {
                    on: true,
                    brightness: 1.0,
                    r,
                    g,
                    b,
                    effect: String::new(),
                },
                transition_ms,
            };
            assert_eq!(
                drain(c.p, &mut rx).await,
                [light(0.5, 0.25, 0.5, 1000), light(1.0, 0.5, 1.0, 60_000)]
            );

            // Buttons: Zigbee (entities exist here) and Restart.
            c.send(msg::BUTTON_CMD, kv(key::BUTTON_ZIGBEE_LEAVE, |_| {}))
                .await;
            c.send(msg::BUTTON_CMD, kv(key::BUTTON_RESTART, |_| {}))
                .await;
            c.send(msg::BUTTON_CMD, kv(key::MEDIA, |_| {})).await;
            assert_eq!(
                drain(c.p, &mut rx).await,
                [ApiEvent::Button(ButtonId::ZigbeeLeave), ApiEvent::Restart]
            );

            // Voice assistant configuration: one known wake word.
            let mut w = Writer::new();
            for ww in ["nope", "yandex", "alisa"] {
                w.str(1, ww, true);
            }
            c.send(msg::VA_SET_CONFIG, w).await;
            let mut w = Writer::new();
            w.str(1, "nope", true);
            c.send(msg::VA_SET_CONFIG, w).await;
            // Timers: unknown event values dropped.
            for ev in [3, 9] {
                let mut w = Writer::new();
                w.u32(1, ev, false);
                w.str(2, "t1", false);
                w.u32(5, 42, false);
                w.boolean(6, true, false);
                c.send(msg::VA_TIMER_EVENT_RESP, w).await;
            }
            // Pipeline events only from the voice owner (nobody here).
            let mut w = Writer::new();
            w.u32(1, 1, false);
            c.send(msg::VA_EVENT_RESP, w).await;
            let mut w = Writer::new();
            w.str(1, "http://x/a.mp3", false);
            w.str(2, "Привет", false);
            w.boolean(4, true, false);
            c.send(msg::VA_ANNOUNCE_REQ, w).await;
            assert_eq!(
                drain(c.p, &mut rx).await,
                [
                    ApiEvent::ActiveWakeWords {
                        second: None,
                        request: 1,
                        id: "yandex".into(),
                    },
                    ApiEvent::Timer(TimerInfo {
                        event: TimerEvent::Finished,
                        id: "t1".into(),
                        name: String::new(),
                        total_seconds: 0,
                        seconds_left: 42,
                        is_active: true,
                    }),
                    ApiEvent::Announce(AnnounceRequest {
                        media_id: "http://x/a.mp3".into(),
                        text: "Привет".into(),
                        question_token: None,
                        preannounce_media_id: String::new(),
                        start_conversation: true,
                        route: AnnounceRoute {
                            client: 1,
                            voice: None,
                        },
                    }),
                ]
            );
            drop(h);
        })
        .await;
}

fn wake_selection(id: &str) -> Writer {
    let mut w = Writer::new();
    w.str(1, id, false);
    w
}

async fn wake_request(rx: &mut UnboundedReceiver<ApiEvent>, expected: &str) -> u64 {
    let ApiEvent::ActiveWakeWords { request, id, .. } = event(rx).await else {
        panic!("expected wake word selection");
    };
    assert_eq!(id, expected);
    request
}

async fn expect_wake_config(p: &mut Peer, ids: &[&str]) {
    let config = p.expect(msg::VA_CONFIG_RESP).await;
    assert_active_wake_words(&config, ids);
}

fn assert_active_wake_words(config: &[u8], ids: &[&str]) {
    let active: Vec<_> = fields(config)
        .into_iter()
        .filter(|f| f.num == 2)
        .map(|f| f.str())
        .collect();
    assert_eq!(active, ids);
}

async fn expect_wake_config_before_pong(p: &mut Peer, ids: &[&str]) {
    let replies = p.sync().await;
    let [(msg::VA_CONFIG_RESP, config)] = replies.as_slice() else {
        panic!("expected one config response before pong, got {replies:?}");
    };
    assert_active_wake_words(config, ids);
}

#[tokio::test]
async fn recovered_wake_word_is_advertised_and_selectable() {
    local()
        .run_until(async {
            let (id, mut cfg) = selftest("now");
            let recovered = cfg.wake_words.pop().unwrap();
            let (h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;

            h.set_active_wake_words(None, vec![recovered.id.clone()], Some(recovered));
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            let config = p.expect(msg::VA_CONFIG_RESP).await;
            assert_active_wake_words(&config, &["yandex"]);
            assert!(fields(&config).iter().filter(|f| f.num == 1).any(|f| {
                field(f.data, 1).is_some_and(|id| id.str() == "yandex")
                    && field(f.data, 2).is_some_and(|phrase| phrase.str() == "Яндекс")
            }));
            p.send(msg::VA_SET_CONFIG, &wake_selection("yandex")).await;
            wake_request(&mut rx, "yandex").await;
        })
        .await;
}

#[tokio::test]
async fn empty_wake_selection_keeps_the_active_model() {
    local()
        .run_until(async {
            let (id, cfg) = selftest("now");
            let (_h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;

            p.send(msg::VA_SET_CONFIG, &Writer::new()).await;
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            expect_wake_config_before_pong(&mut p, &["alisa"]).await;
            assert!(matches!(
                rx.try_recv(),
                Err(tokio::sync::mpsc::error::TryRecvError::Empty)
            ));
        })
        .await;
}

#[tokio::test(start_paused = true)]
async fn wake_config_read_waits_for_actual_selection() {
    without_clock_autoadvance(local().run_until(async {
        for actual in [&["yandex"][..], &["alisa"][..], &[][..]] {
            let (id, cfg) = selftest("now");
            let (h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;

            p.send(msg::VA_SET_CONFIG, &wake_selection("yandex")).await;
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            assert!(p.sync().await.is_empty());
            let request = wake_request(&mut rx, "yandex").await;
            h.set_active_wake_words(
                Some(request),
                actual.iter().map(|id| (*id).into()).collect(),
                None,
            );
            expect_wake_config_before_pong(&mut p, actual).await;
        }
    }))
    .await;
}

// Реальный TCP не должен автоматически двигать виртуальные часы между сообщениями.
// Если тест зависнет, сторож отпустит часы, и внешний тайм-аут завершит тест с ошибкой.
async fn without_clock_autoadvance(test: impl Future<Output = ()>) {
    let (release, guard) = std::sync::mpsc::channel::<()>();
    let task = tokio::task::spawn_blocking(move || guard.recv_timeout(Duration::from_secs(10)));
    let result = tokio::time::timeout(Duration::from_secs(30), test).await;
    drop(release);
    assert_eq!(
        task.await.unwrap(),
        Err(std::sync::mpsc::RecvTimeoutError::Disconnected)
    );
    result.expect("не завершился тест с виртуальными часами");
}

#[tokio::test(start_paused = true)]
async fn wake_config_half_close_waits_for_ack_or_timeout() {
    without_clock_autoadvance(local().run_until(async {
        for (ack, expected) in [(true, "yandex"), (false, "alisa")] {
            let (id, cfg) = selftest("now");
            let (h, mut rx, port) = start_with(id, cfg);
            let mut next = Peer::connect(port).await;
            next.hello("backup").await;
            event(&mut rx).await;
            next.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(false));
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            next.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            next.sync().await;
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            p.sync().await;

            let (eof_tx, eof_rx) = oneshot::channel();
            CLIENT_EOF.with(|slot| *slot.borrow_mut() = Some(eof_tx));
            p.send(msg::VA_SET_CONFIG, &wake_selection("yandex")).await;
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            p.send(msg::PING_REQ, &Writer::new()).await;
            p.s.shutdown().await.unwrap();

            // ACK должен попасть в сервер только после того, как сервер увидел FIN.
            eof_rx.await.unwrap();
            let request = wake_request(&mut rx, "yandex").await;
            p.expect(msg::PING_RESP).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(false));
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            h.voice_request_start("Алиса");
            next.expect(msg::VA_REQUEST).await;
            h.publish_switch(SwitchId::WakeSound, false);
            next.expect(msg::SWITCH_STATE).await;
            if ack {
                h.set_active_wake_words(Some(request), vec!["yandex".into()], None);
            } else {
                tokio::time::advance(Duration::from_millis(3_001)).await;
            }
            for _ in 0..2 {
                expect_wake_config(&mut p, &[expected]).await;
            }
            assert!(p.recv().await.is_none());
        }
    }))
    .await;
}

#[tokio::test(start_paused = true)]
async fn wake_config_requires_latest_ack_across_clients() {
    without_clock_autoadvance(local().run_until(async {
        let (id, cfg) = selftest("now");
        let (h, mut rx, port) = start_with(id, cfg);
        let mut a = Peer::connect(port).await;
        a.hello("a").await;
        event(&mut rx).await;
        let mut b = Peer::connect(port).await;
        b.hello("b").await;
        event(&mut rx).await;

        a.send(msg::VA_SET_CONFIG, &wake_selection("yandex")).await;
        a.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
        assert!(a.sync().await.is_empty());
        let first = wake_request(&mut rx, "yandex").await;
        b.send(msg::VA_SET_CONFIG, &wake_selection("alisa")).await;
        b.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
        assert!(b.sync().await.is_empty());
        let latest = wake_request(&mut rx, "alisa").await;
        b.send(msg::VA_SET_CONFIG, &wake_selection("unknown")).await;
        b.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
        assert!(b.sync().await.is_empty());

        h.set_active_wake_words(None, vec!["alisa".into()], None);
        h.set_active_wake_words(Some(first), vec!["yandex".into()], None);
        assert!(a.sync().await.is_empty());
        assert!(b.sync().await.is_empty());
        a.send(msg::DISCONNECT_REQ, &Writer::new()).await;
        a.expect(msg::DISCONNECT_RESP).await;
        assert!(a.recv().await.is_none());

        h.set_active_wake_words(Some(latest), vec!["alisa".into()], None);
        for _ in 0..2 {
            expect_wake_config(&mut b, &["alisa"]).await;
        }
        assert!(b.sync().await.is_empty());
    }))
    .await;
}

#[tokio::test(start_paused = true)]
async fn wake_config_timeout_keeps_the_first_deadline_and_last_confirmed_state() {
    without_clock_autoadvance(local().run_until(async {
        let (id, cfg) = selftest("now");
        let (h, mut rx, port) = start_with(id, cfg);
        let mut p = Peer::connect(port).await;
        p.hello("HA").await;
        event(&mut rx).await;

        p.send(msg::VA_SET_CONFIG, &wake_selection("yandex")).await;
        p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
        assert!(p.sync().await.is_empty());
        wake_request(&mut rx, "yandex").await;
        tokio::time::advance(Duration::from_secs(2)).await;
        p.send(msg::VA_SET_CONFIG, &wake_selection("yandex")).await;
        let request = wake_request(&mut rx, "yandex").await;
        assert!(p.sync().await.is_empty());
        tokio::time::advance(Duration::from_millis(1_001)).await;
        expect_wake_config_before_pong(&mut p, &["alisa"]).await;
        h.set_active_wake_words(Some(request), vec!["yandex".into()], None);
        assert!(p.sync().await.is_empty());
        p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
        expect_wake_config(&mut p, &["yandex"]).await;
    }))
    .await;
}

#[tokio::test(start_paused = true)]
async fn wake_config_read_overflow_closes_only_requesting_client() {
    without_clock_autoadvance(local().run_until(async {
        let (id, cfg) = selftest("now");
        let (h, mut rx, port) = start_with(id, cfg);
        let mut a = Peer::connect(port).await;
        a.hello("a").await;
        event(&mut rx).await;
        let mut b = Peer::connect(port).await;
        b.hello("b").await;
        event(&mut rx).await;

        b.send(msg::VA_SET_CONFIG, &wake_selection("yandex")).await;
        b.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
        assert!(b.sync().await.is_empty());
        let request = wake_request(&mut rx, "yandex").await;
        let mut reads = Vec::new();
        for _ in 0..16 {
            append_plain(&mut reads, msg::VA_CONFIG_REQ, &[]);
        }
        a.write(&reads).await;
        assert!(a.sync().await.is_empty());
        a.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
        assert!(a.recv().await.is_none());

        h.set_active_wake_words(Some(request), vec!["yandex".into()], None);
        expect_wake_config(&mut b, &["yandex"]).await;
        assert!(b.sync().await.is_empty());
    }))
    .await;
}

#[tokio::test]
async fn voice_events_come_from_the_owner() {
    local()
        .run_until(async {
            let (id, cfg) = selftest("now");
            let (_h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            p.subscribe_voice(true).await;
            assert_eq!(
                drain(&mut p, &mut rx).await[1..],
                [ApiEvent::VoiceSubscribed(true)]
            );
            let ev = |t: u32, data: &[(&str, &str)]| {
                let mut w = Writer::new();
                w.u32(1, t, false);
                for (k, v) in data {
                    let mut d = Writer::new();
                    d.str(1, k, false);
                    d.str(2, v, false);
                    w.msg(2, &d);
                }
                w
            };
            p.send(msg::VA_EVENT_RESP, &ev(4, &[("text", "a"), ("text", "b")]))
                .await;
            p.send(msg::VA_EVENT_RESP, &ev(13, &[])).await;
            p.send(msg::VA_EVENT_RESP, &ev(100, &[])).await;
            assert_eq!(
                drain(&mut p, &mut rx).await,
                [
                    ApiEvent::VoiceEvent {
                        event: VaEvent::SttEnd,
                        data: [("text".to_owned(), "b".to_owned())].into(),
                    },
                    // A type newer than this build still reaches the controller (watchdog).
                    ApiEvent::VoiceEvent {
                        event: VaEvent::Unknown(13),
                        data: Default::default(),
                    },
                    ApiEvent::VoiceEvent {
                        event: VaEvent::IntentProgress,
                        data: Default::default(),
                    },
                ]
            );
        })
        .await;
}

#[tokio::test]
async fn update_install_requires_an_offer_on_this_connection() {
    local()
        .run_until(async {
            let (h, mut rx, port) = start(None);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;

            let install = kv(key::UPDATE, |w| w.u32(2, 1, false));
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            let states = p.sync().await;
            let (_, state) = states
                .iter()
                .find(|(t, _)| *t == msg::UPDATE_STATE)
                .unwrap();
            assert!(field(state, 2).unwrap().boolean());
            p.send(msg::UPDATE_CMD, &install).await;
            assert!(drain(&mut p, &mut rx).await.is_empty());

            let publish = |latest_version: &str| {
                h.publish_update(&UpdateState {
                    current_version: "v1".into(),
                    latest_version: latest_version.into(),
                    ..UpdateState::default()
                });
            };
            publish("v2");
            assert_eq!(
                field(&p.expect(msg::UPDATE_STATE).await, 7).unwrap().str(),
                "v2"
            );
            p.send(msg::UPDATE_CMD, &install).await;
            assert_eq!(
                drain(&mut p, &mut rx).await,
                [ApiEvent::Update(UpdateCommand::Install("v2".into()))]
            );

            let mut other = Peer::connect(port).await;
            other.hello("other").await;
            event(&mut rx).await;
            other.send(msg::UPDATE_CMD, &install).await;
            assert!(drain(&mut other, &mut rx).await.is_empty());

            other.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            other.sync().await;
            other.send(msg::UPDATE_CMD, &install).await;
            assert_eq!(
                drain(&mut other, &mut rx).await,
                [ApiEvent::Update(UpdateCommand::Install("v2".into()))]
            );

            for no_offer in ["", "v1"] {
                publish("v3");
                p.expect(msg::UPDATE_STATE).await;
                p.send(msg::UPDATE_CMD, &install).await;
                assert_eq!(
                    drain(&mut p, &mut rx).await,
                    [ApiEvent::Update(UpdateCommand::Install("v3".into()))]
                );
                publish(no_offer);
                p.expect(msg::UPDATE_STATE).await;
                p.send(msg::UPDATE_CMD, &install).await;
                assert!(drain(&mut p, &mut rx).await.is_empty());
            }
        })
        .await;
}

#[tokio::test]
async fn install_before_flush_uses_the_previous_offer() {
    let (id, cfg) = selftest("now");
    let listener = bind(0).unwrap();
    let peer = Peer::connect(listener.port()).await;
    let (mut s, handle) = new_server(id, cfg, listener);
    let mut rx = handle.events;
    let (stream, addr) = s.listener.accept().await.unwrap();
    stream.writable().await.unwrap();
    s.on_accept(stream, addr);
    let id = s.next_client;
    let input = &mut s.client(id).unwrap().rbuf;
    append_plain(input, msg::HELLO_REQ, &[]);
    append_plain(input, msg::SUBSCRIBE_STATES_REQ, &[]);
    s.process(id, None);
    event(&mut rx).await;

    let publish = |s: &mut Server, version: &str| {
        s.publish(Publish::Update(Box::new(UpdateState {
            current_version: "v1".into(),
            latest_version: version.into(),
            ..UpdateState::default()
        })));
    };
    publish(&mut s, "v2");
    // Удерживаем новый кадр до конца пакета, не полагаясь на заполнение TCP-буфера.
    s.batch = Some(id);
    publish(&mut s, "v3");
    let install = kv(key::UPDATE, |w| w.u32(2, 1, false));
    for expected in ["v2", "v3"] {
        let input = &mut s.client(id).unwrap().rbuf;
        append_plain(input, msg::UPDATE_CMD, install.data());
        s.process(id, None);
        assert_eq!(
            event(&mut rx).await,
            ApiEvent::Update(UpdateCommand::Install(expected.into()))
        );
    }
    drop(peer);
}

#[tokio::test]
async fn update_install_uses_last_sent_offer_when_new_frame_is_dropped() {
    local()
        .run_until(async {
            let (h, mut rx, port) = start(None);
            let mut p = Peer::noise(port, &[0; 32]).await.unwrap();
            p.hello("HA").await;
            event(&mut rx).await;
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            p.sync().await;

            h.publish_update(&UpdateState {
                current_version: "v1".into(),
                latest_version: "v2".into(),
                ..UpdateState::default()
            });
            p.expect(msg::UPDATE_STATE).await;
            h.publish_update(&UpdateState {
                current_version: "v1".into(),
                latest_version: "v3".into(),
                release_summary: "x".repeat(1 << 16).into(),
                ..UpdateState::default()
            });
            // Фрейм не помещается в Noise; клиент всё ещё видел только v2.
            assert!(p.sync().await.is_empty());
            let install = kv(key::UPDATE, |w| w.u32(2, 1, false));
            p.send(msg::UPDATE_CMD, &install).await;
            assert_eq!(
                drain(&mut p, &mut rx).await,
                [ApiEvent::Update(UpdateCommand::Install("v2".into()))]
            );
        })
        .await;
}

#[tokio::test]
async fn states_go_to_subscribers_and_zigbee_entities_need_modes() {
    local()
        .run_until(async {
            let (id, mut cfg) = selftest("now");
            cfg.zigbee_modes.clear();
            cfg.station_languages.clear();
            let (h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            // Without a state subscription nothing is pushed, events are dropped.
            h.publish_switch(SwitchId::Microphones, true);
            h.fire_event(EventId::Button, "action");
            h.fire_event(EventId::VoiceCommand, "like");
            assert!(p.sync().await.is_empty());
            // No Zigbee entities, states or buttons.
            p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
            let mut keys = Vec::new();
            loop {
                let (t, m) = p.recv().await.unwrap();
                if t == msg::LIST_DONE {
                    break;
                }
                keys.push(field(&m, 2).unwrap().u32());
            }
            assert!(!keys.contains(&key::SELECT_ZIGBEE_MODE));
            assert!(!keys.contains(&key::TEXT_ZIGBEE));
            assert!(!keys.contains(&key::BUTTON_ZIGBEE_JOIN));
            assert!(!keys.contains(&45));
            h.publish_select(SelectId::Language, "Русский");
            assert!(!keys.contains(&key::TEXT_SPEAKER));
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            let states = p.sync().await;
            assert!(states.iter().all(|(t, _)| *t != msg::EVENT_RESP));
            // Cached value replayed; no Zigbee states.
            let mic = states
                .iter()
                .find(|(t, m)| *t == msg::SWITCH_STATE && state_key(m) == Some(key::SW_MICROPHONES))
                .unwrap();
            assert!(field(&mic.1, 2).unwrap().boolean());
            assert!(
                !states
                    .iter()
                    .any(|(_, m)| state_key(m) == Some(key::TEXT_ZIGBEE))
            );
            assert!(
                !states
                    .iter()
                    .any(|(t, m)| { *t == msg::SELECT_STATE && state_key(m) == Some(45) })
            );
            p.send(msg::SELECT_CMD, &kv(45, |w| w.str(2, "English", true)))
                .await;
            assert!(drain(&mut p, &mut rx).await.is_empty());
            h.publish_select(SelectId::Language, "English");
            assert!(p.sync().await.is_empty());
            // Subscribed: publishes and events arrive; the Zigbee text sensor still does not.
            h.publish_text_sensor(TextSensorId::Zigbee, "x");
            h.publish_sensor(SensorId::Illuminance, 12.5);
            h.fire_event(EventId::Button, "action_long");
            let notes = "**Важно: требуется переустановка через pulsar-install.**\n\n## Новое";
            let url = "https://github.com/owner/repo/releases/tag/v2";
            h.publish_update(&UpdateState {
                current_version: "v1".into(),
                latest_version: "v2".into(),
                release_summary: notes.into(),
                release_url: url.into(),
                ..UpdateState::default()
            });
            let got = p.sync().await;
            let types: Vec<u32> = got.iter().map(|(t, _)| *t).collect();
            assert_eq!(
                types,
                [msg::SENSOR_STATE, msg::EVENT_RESP, msg::UPDATE_STATE]
            );
            assert_eq!(field(&got[0].1, 2).unwrap().flt(), 12.5);
            assert_eq!(field(&got[1].1, 2).unwrap().str(), "action_long");
            assert_eq!(field(&got[2].1, 7).unwrap().str(), "v2");
            assert_eq!(field(&got[2].1, 9).unwrap().str(), notes);
            assert_eq!(field(&got[2].1, 10).unwrap().str(), url);

            h.publish_update(&UpdateState {
                current_version: "v2".into(),
                latest_version: "v2".into(),
                release_url: url.into(),
                ..UpdateState::default()
            });
            let got = p.sync().await;
            assert_eq!(got[0].0, msg::UPDATE_STATE);
            assert!(field(&got[0].1, 9).is_none());
            assert_eq!(field(&got[0].1, 10).unwrap().str(), url);
            // Zigbee buttons are ignored without the entities.
            p.send(msg::BUTTON_CMD, &kv(key::BUTTON_ZIGBEE_JOIN, |_| {}))
                .await;
            assert!(drain(&mut p, &mut rx).await.is_empty());
        })
        .await;
}

#[tokio::test]
async fn bluetooth_entities_are_gated_on_the_adapter_and_round_trip() {
    local()
        .run_until(async {
            // selftest-конфиг (`bluetooth: false`): нет ни состояний, ни команд.
            let (id, cfg) = selftest("now");
            let (h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            p.sync().await;
            h.publish_switch(SwitchId::Bluetooth, true);
            h.publish_text_sensor(TextSensorId::Bluetooth, "off");
            assert!(p.sync().await.is_empty());
            p.send(
                msg::SWITCH_CMD,
                &kv(key::SW_BLUETOOTH, |w| w.boolean(2, true, false)),
            )
            .await;
            let mut a = Writer::new();
            a.fixed32(1, key::ACTION_BT, true);
            let mut arg = Writer::new();
            arg.str(4, "pause", true);
            a.msg(2, &arg);
            p.send(msg::EXECUTE_SERVICE_REQ, &a).await;
            assert!(drain(&mut p, &mut rx).await.is_empty());

            // С адаптером: сущности в списке, команды и публикация состояний, replay новому
            // подписчику.
            let (id, mut cfg) = selftest("now");
            cfg.bluetooth = true;
            let (h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
            let mut keys = Vec::new();
            loop {
                let (t, m) = p.recv().await.unwrap();
                if t == msg::LIST_DONE {
                    break;
                }
                keys.push(field(&m, 2).unwrap().u32());
            }
            assert!(keys.contains(&key::SW_BLUETOOTH));
            assert!(keys.contains(&key::TEXT_BLUETOOTH));
            assert!(keys.contains(&key::ACTION_BT));
            p.send(
                msg::SWITCH_CMD,
                &kv(key::SW_BLUETOOTH, |w| w.boolean(2, true, false)),
            )
            .await;
            assert_eq!(
                event(&mut rx).await,
                ApiEvent::Switch(SwitchId::Bluetooth, true)
            );
            p.send(msg::EXECUTE_SERVICE_REQ, &a).await;
            assert_eq!(
                event(&mut rx).await,
                ApiEvent::Bt {
                    action: "pause".into()
                }
            );
            // Ошибка в конце внешнего поля или вложенного аргумента не применяет команду.
            let good = kv(key::SW_BLUETOOTH, |w| w.boolean(2, true, false));
            let mut broken = good.data().to_vec();
            broken.push(0x80);
            let mut frame = Vec::new();
            append_plain(&mut frame, msg::SWITCH_CMD, &broken);
            p.write(&frame).await;
            p.send(msg::SWITCH_CMD, &kv(key::SW_BLUETOOTH, |_| {}))
                .await;
            assert_eq!(
                event(&mut rx).await,
                ApiEvent::Switch(SwitchId::Bluetooth, false)
            );
            let mut broken_arg = arg.data().to_vec();
            broken_arg.push(0x80);
            let mut cmd = Writer::new();
            cmd.fixed32(1, key::ACTION_BT, true);
            cmd.bytes(2, &broken_arg, true);
            p.send(msg::EXECUTE_SERVICE_REQ, &cmd).await;
            assert!(drain(&mut p, &mut rx).await.is_empty());
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            // сливаем начальный дамп закэшированных состояний — ниже проверяем только публикации
            p.sync().await;
            h.publish_switch(SwitchId::Bluetooth, true);
            h.publish_text_sensor(TextSensorId::Bluetooth, "ready");
            let got = p.sync().await;
            assert_eq!(got.len(), 2, "{got:?}");
            assert_eq!(got[0].0, msg::SWITCH_STATE);
            assert_eq!(state_key(&got[0].1), Some(key::SW_BLUETOOTH));
            assert!(field(&got[0].1, 2).unwrap().boolean());
            assert_eq!(state_key(&got[1].1), Some(key::TEXT_BLUETOOTH));
            assert_eq!(field(&got[1].1, 2).unwrap().str(), "ready");
            // Новый подписчик получает закэшированные значения.
            let mut p2 = Peer::connect(port).await;
            p2.hello("HA2").await;
            event(&mut rx).await;
            p2.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            let replay = p2.sync().await;
            let sw = replay
                .iter()
                .find(|(_, m)| state_key(m) == Some(key::SW_BLUETOOTH))
                .unwrap();
            assert!(field(&sw.1, 2).unwrap().boolean());
            let tx = replay
                .iter()
                .find(|(_, m)| state_key(m) == Some(key::TEXT_BLUETOOTH))
                .unwrap();
            assert_eq!(field(&tx.1, 2).unwrap().str(), "ready");
        })
        .await;
}

#[tokio::test]
async fn speaker_id_exposes_only_the_last_recognized_name_on_supported_stations() {
    local()
        .run_until(async {
            let speaker_state = |messages: &[(u32, Vec<u8>)]| {
                messages
                    .iter()
                    .find(|(t, m)| {
                        *t == msg::TEXT_SENSOR_STATE && state_key(m) == Some(key::TEXT_SPEAKER)
                    })
                    .map(|(_, m)| field(m, 2).unwrap().str())
            };
            let mut basic_entities = std::collections::HashSet::new();
            let dir = TmpDir::new("entity-speaker");
            let path = dir.path().join("api_key");
            std::fs::write(&path, KEY_B64).unwrap();
            for (supported, secured) in [(false, false), (true, false), (true, true)] {
                let (_, mut cfg) = selftest("now");
                cfg.has_speaker_id = supported;
                cfg.key_path = secured.then(|| path.clone());
                let (h, mut rx, port) = start_with(identity(), cfg);
                let connect = || async {
                    if secured {
                        Peer::noise(port, &crate::key::decode_psk(KEY_B64.as_bytes()).unwrap())
                            .await
                            .unwrap()
                    } else {
                        Peer::connect(port).await
                    }
                };
                let mut p = connect().await;
                p.hello("HA").await;
                event(&mut rx).await;
                h.publish_text_sensor(TextSensorId::Speaker, "Мама");
                p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
                let mut keys = std::collections::HashSet::new();
                loop {
                    let (t, m) = p.recv().await.unwrap();
                    if t == msg::LIST_DONE {
                        break;
                    }
                    let k = field(&m, 2).unwrap().u32();
                    // Прежние сущности, действия и приватный RPC не объявляются в ESPHome.
                    assert!(!matches!(k, 48..=53 | 55..=57 | 0x5053_5001));
                    if k == key::TEXT_SPEAKER {
                        assert_eq!(t, msg::LIST_TEXT_SENSOR);
                        assert_eq!(field(&m, 1).unwrap().str(), "speaker");
                    }
                    assert!(keys.insert(k), "duplicate entity key {k}");
                }
                assert_eq!(keys.remove(&key::TEXT_SPEAKER), secured);
                if supported {
                    assert_eq!(keys, basic_entities);
                } else {
                    basic_entities = keys;
                }

                p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                assert_eq!(
                    speaker_state(&p.sync().await),
                    secured.then(|| "Мама".into())
                );
                h.publish_text_sensor(TextSensorId::Speaker, "unknown");
                assert_eq!(
                    speaker_state(&p.sync().await),
                    secured.then(|| "unknown".into())
                );

                let mut reconnect = connect().await;
                reconnect.hello("HA").await;
                event(&mut rx).await;
                reconnect
                    .send(msg::SUBSCRIBE_STATES_REQ, &Writer::new())
                    .await;
                assert_eq!(
                    speaker_state(&reconnect.sync().await),
                    secured.then(|| "unknown".into())
                );
            }
        })
        .await;
}

#[tokio::test]
async fn mini_has_no_clock_lux_mute_case_or_button_entities() {
    local()
        .run_until(async {
            let (id, mut cfg) = selftest("now");
            cfg.has_clock = false;
            cfg.has_lux = false;
            cfg.has_auto_brightness = false;
            cfg.has_hw_mic_mute = false;
            // Only a mute button: no «Button» event entity (Model::has_button_events).
            cfg.has_buttons = false;
            // The Mini's ledconfigs directory is empty; with_none() leaves just "None".
            cfg.case_colors = ["None"].iter().map(|v| (*v).to_owned()).collect();
            cfg.zigbee_modes.clear();
            let (h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
            let mut keys = std::collections::HashSet::new();
            loop {
                let (t, m) = p.recv().await.unwrap();
                if t == msg::LIST_DONE {
                    break;
                }
                let key = field(&m, 2).unwrap().u32();
                assert!(keys.insert(key), "duplicate entity key {key}");
                if key == 45 {
                    assert_eq!(t, msg::LIST_SELECT);
                    assert_eq!(field(&m, 1).unwrap().str(), "language");
                    assert_eq!(field(&m, 3).unwrap().str(), "Language");
                    assert_eq!(field(&m, 5).unwrap().str(), "mdi:translate");
                    let mut r = Reader::new(&m);
                    let mut options = Vec::new();
                    while let Some(f) = r.next() {
                        if f.num == 6 {
                            options.push(f.str());
                        }
                    }
                    assert_eq!(options, ["Русский", "English"]);
                    assert_eq!(field(&m, 8).unwrap().u32(), 1);
                }
            }
            // Включая сервис led_show; нет часов, Lux, аппаратного MUTE, цвета корпуса и
            // Button. Язык станции и звук ожидания доступны и без часов.
            assert_eq!(keys.len(), 23, "keys: {keys:?}");
            assert!(keys.contains(&45));
            assert!(keys.contains(&44));
            assert!(keys.contains(&key::SELECT_THINKING_SOUND));
            assert!(keys.contains(&key::NUMBER_FOLLOWUP_DURATION));
            assert!(keys.contains(&key::NUMBER_COMMAND_OFFSET));
            assert!(keys.contains(&key::NUMBER_MIC_GAIN));
            assert!(keys.contains(&key::NUMBER_ASSIST_GAIN));
            assert!(keys.contains(&key::ACTION_LED_SHOW));
            assert!(keys.contains(&key::SW_WAKE_SOUND));
            let absent = [
                key::SW_CLOCK,
                key::SW_CLOCK_COLON_BLINK,
                key::SW_CLOCK_AUTO_BRI,
                key::SW_CLOCK_SPOKEN_NUMBERS,
                key::NUMBER_CLOCK_BRI,
                key::NUMBER_CLOCK_SCROLL,
                key::TEXT_CLOCK,
                key::SELECT_CLOCK_FACE,
                key::SELECT_CLOCK_MUSIC,
                key::SELECT_CLOCK_FORMAT,
                key::ACTION_CLOCK_TEXT,
                key::ACTION_CLOCK_FACE,
                key::BS_HW_MIC_MUTE,
                key::SENSOR_LUX,
                key::SELECT_CASE_COLOR,
                key::EVENT_BUTTON,
            ];
            for k in absent {
                assert!(!keys.contains(&k), "unexpected entity key {k}");
            }
            // The initial states carry the listed entities only.
            publish_selftest_states(&h);
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            let language_state = |frames: Vec<(u32, Vec<u8>)>| {
                let (_, m) = frames
                    .iter()
                    .find(|(t, m)| *t == msg::SELECT_STATE && state_key(m) == Some(45))
                    .expect("language state");
                assert!(!field(m, 3).is_some_and(|f| f.boolean()));
                field(m, 2).unwrap().str()
            };
            let initial = p.sync().await;
            assert!(
                initial
                    .iter()
                    .any(|(_, m)| state_key(m) == Some(key::NUMBER_LED_SPEED))
            );
            for k in absent {
                assert!(
                    !initial.iter().any(|(_, m)| state_key(m) == Some(k)),
                    "unexpected state for key {k}"
                );
            }
            assert_eq!(language_state(initial), "Русский");

            let mut second = Peer::connect(port).await;
            second.hello("second").await;
            event(&mut rx).await;
            second.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            assert_eq!(language_state(second.sync().await), "Русский");
            for invalid in ["en", "english", "English "] {
                p.send(msg::SELECT_CMD, &kv(45, |w| w.str(2, invalid, true)))
                    .await;
            }
            p.send(msg::SELECT_CMD, &kv(45, |w| w.str(2, "English", true)))
                .await;
            assert_eq!(
                drain(&mut p, &mut rx).await,
                [ApiEvent::Select(SelectId::Language, "English".into())]
            );
            h.publish_select(SelectId::Language, "English");
            assert_eq!(language_state(p.sync().await), "English");
            assert_eq!(language_state(second.sync().await), "English");

            let mut reconnected = Peer::connect(port).await;
            reconnected.hello("reconnected").await;
            reconnected
                .send(msg::SUBSCRIBE_STATES_REQ, &Writer::new())
                .await;
            assert_eq!(language_state(reconnected.sync().await), "English");
            // The controller may still publish these cache values; the server must drop them.
            h.publish_switch(SwitchId::Clock, true);
            h.publish_switch(SwitchId::ClockAutoBrightness, true);
            h.publish_switch(SwitchId::ClockSpokenNumbers, true);
            h.publish_number(NumberId::ClockBrightness, 50.0);
            h.publish_number(NumberId::ClockScroll, 400.0);
            h.publish_text(TextId::ClockText, "x");
            h.publish_select(SelectId::ClockFace, "None");
            h.publish_select(SelectId::ClockMusic, "Off");
            h.publish_select(SelectId::ClockFormat, "24h");
            h.publish_select(SelectId::CaseColor, "None");
            h.publish_binary_sensor(BinarySensorId::HwMicMute, false);
            h.publish_sensor(SensorId::Illuminance, 12.5);
            h.fire_event(EventId::Button, "action");
            assert!(p.sync().await.is_empty());
            for ty in ["like", "dislike", "dislike"] {
                h.fire_event(EventId::VoiceCommand, ty);
                let got = p.sync().await;
                assert_eq!(got.len(), 1, "{got:?}");
                assert_eq!(got[0].0, msg::EVENT_RESP);
                assert_eq!(state_key(&got[0].1), Some(key::EVENT_VOICE_COMMAND));
                assert_eq!(field(&got[0].1, 2).unwrap().str(), ty);
            }
            // A listed entity still gets its state.
            h.publish_number(NumberId::LedSpeed, 2.0);
            let got = p.sync().await;
            assert_eq!(got.len(), 1, "{got:?}");
            assert_eq!(got[0].0, msg::NUMBER_STATE);
            assert_eq!(state_key(&got[0].1), Some(key::NUMBER_LED_SPEED));
        })
        .await;
}

#[tokio::test]
async fn panel_layout_names_the_light_panel() {
    local()
        .run_until(async {
            let (id, mut cfg) = selftest("now");
            cfg.led_layout = LedLayout::Station2Panel;
            let (_h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
            let mut light = None;
            loop {
                let (t, m) = p.recv().await.unwrap();
                if t == msg::LIST_DONE {
                    break;
                }
                if t == msg::LIST_LIGHT {
                    light = Some(m);
                }
            }
            let m = light.expect("no light entity");
            // Ключ тот же, меняются только object_id и имя.
            assert_eq!(field(&m, 2).unwrap().u32(), key::LIGHT_RING);
            assert_eq!(field(&m, 1).unwrap().str(), "panel");
            assert_eq!(field(&m, 3).unwrap().str(), "Panel");
        })
        .await;
}

#[tokio::test]
async fn clock_auto_brightness_needs_the_clock_and_the_light_sensor() {
    // A clock whose light sensor failed to open; a light sensor without a clock panel (a Mini 2
    // whose clock chip failed to probe). Illuminance stays listed in both.
    for (has_clock, has_auto_brightness) in [(true, false), (false, true)] {
        local()
            .run_until(async {
                let (id, mut cfg) = selftest("now");
                cfg.has_clock = has_clock;
                cfg.has_auto_brightness = has_auto_brightness;
                let (h, mut rx, port) = start_with(id, cfg);
                let mut p = Peer::connect(port).await;
                p.hello("HA").await;
                event(&mut rx).await;
                publish_selftest_states(&h);
                p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
                let mut keys = Vec::new();
                loop {
                    let (t, m) = p.recv().await.unwrap();
                    if t == msg::LIST_DONE {
                        break;
                    }
                    keys.push(field(&m, 2).unwrap().u32());
                }
                assert_eq!(keys.contains(&key::SW_CLOCK), has_clock);
                assert!(keys.contains(&key::SENSOR_LUX));
                assert!(!keys.contains(&key::SW_CLOCK_AUTO_BRI));
                p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                let states = p.sync().await;
                assert!(
                    !states
                        .iter()
                        .any(|(_, m)| state_key(m) == Some(key::SW_CLOCK_AUTO_BRI))
                );
                h.publish_switch(SwitchId::ClockAutoBrightness, false);
                h.publish_number(NumberId::LedSpeed, 2.0);
                let got = p.sync().await;
                assert_eq!(got.len(), 1);
                assert_eq!(state_key(&got[0].1), Some(key::NUMBER_LED_SPEED));
            })
            .await;
    }
}

#[tokio::test]
async fn entity_list_flood_yields_to_other_clients() {
    local()
        .run_until(async {
            let (id, cfg) = selftest("now");
            let (_h, mut rx, port) = start_with(id, cfg);
            let mut flood = Peer::connect(port).await;
            flood.hello("flood").await;
            let mut other = Peer::connect(port).await;
            other.hello("other").await;
            // 300 ListEntities requests in one write: ~1 MiB of replies, parsed in several
            // batches; the other client is served meanwhile and nothing is lost.
            let mut req = Vec::new();
            for _ in 0..300 {
                append_plain(&mut req, msg::LIST_ENTITIES_REQ, &[]);
            }
            flood.write(&req).await;
            assert!(other.sync().await.is_empty());
            let mut done = 0;
            while done < 300 {
                if flood.recv().await.unwrap().0 == msg::LIST_DONE {
                    done += 1;
                }
            }
            assert!(flood.sync().await.is_empty());
            assert!(other.sync().await.is_empty());
            while rx.try_recv().is_ok() {}
        })
        .await;
}

#[tokio::test]
async fn pending_batch_does_not_read_more_input() {
    local()
        .run_until(async {
            let (id, cfg) = selftest("now");
            let (_h, rx, port) = start_with(id, cfg);
            super::MAX_RBUF.with(|m| m.set(0));
            let sock = TcpSocket::new_v4().unwrap();
            sock.set_recv_buffer_size(4096).unwrap();
            let s = sock
                .connect(SocketAddr::from(([127, 0, 0, 1], port)))
                .await
                .unwrap();
            let mut p = Peer::with(s);
            p.hello("flood").await;
            let mut req = Vec::new();
            for _ in 0..1000 {
                append_plain(&mut req, msg::LIST_ENTITIES_REQ, &[]);
            }
            // Never reads; keeps sending until the server closes it or the writes block.
            for _ in 0..200 {
                let w = tokio::time::timeout(Duration::from_millis(100), p.s.write_all(&req));
                match w.await {
                    Ok(Ok(())) => {}
                    _ => break,
                }
                if !rx.is_empty() {
                    break;
                }
            }
            let max = super::MAX_RBUF.with(|m| m.get());
            assert!(max > 0);
            assert!(
                max <= READ_PER_WAKEUP + req.len(),
                "rbuf grew to {max} bytes"
            );
        })
        .await;
}

#[tokio::test]
async fn eof_with_pending_batch_still_answers_everything() {
    local()
        .run_until(async {
            let (id, cfg) = selftest("now");
            let (_h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("eof").await;
            event(&mut rx).await;
            p.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            let mut req = Vec::new();
            for _ in 0..300 {
                append_plain(&mut req, msg::LIST_ENTITIES_REQ, &[]);
            }
            let mut ev = Writer::new();
            ev.u32(1, 5, false);
            append_plain(&mut req, msg::VA_EVENT_RESP, ev.data());
            p.write(&req).await;
            p.s.shutdown().await.unwrap();
            let mut done = 0;
            while let Some((t, _)) = p.recv().await {
                if t == msg::LIST_DONE {
                    done += 1;
                }
            }
            assert_eq!(done, 300);
            assert!(matches!(
                event(&mut rx).await,
                ApiEvent::VoiceEvent {
                    event: VaEvent::IntentStart,
                    ..
                }
            ));
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(false));
        })
        .await;
}

async fn subscribe(server: &mut Server, port: u16, name: &str) -> (u64, Peer) {
    let mut p = Peer::connect(port).await;
    let (stream, addr) = server.listener.accept().await.unwrap();
    stream.writable().await.unwrap();
    server.on_accept(stream, addr);
    let id = server.next_client;
    let mut hello = Writer::new();
    hello.str(1, name, false);
    let input = &mut server.client(id).unwrap().rbuf;
    append_plain(input, msg::HELLO_REQ, hello.data());
    append_plain(input, msg::SUBSCRIBE_STATES_REQ, &[]);
    append_plain(input, msg::PING_REQ, &[]);
    server.process(id, None);
    while p.recv().await.expect("нет ответа на ping").0 != msg::PING_RESP {}
    (id, p)
}

#[tokio::test]
async fn provisioning_does_not_send_speaker_state_after_disconnect_request() {
    let dir = TmpDir::new("speaker-key-reload");
    let key_path = dir.path().join("api_key");
    let mut cfg = config(Some(key_path.clone()));
    cfg.has_speaker_id = true;
    let listener = bind(0).unwrap();
    let port = listener.port();
    let (mut s, _handle) = new_server(identity(), cfg, listener);
    let (id, mut plain) = subscribe(&mut s, port, "plain").await;
    std::fs::write(key_path, KEY_B64).unwrap();
    // Удерживаем DISCONNECT_REQ в буфере, как при временной неготовности сокета.
    s.batch = Some(id);
    s.reload_key();
    s.publish(Publish::TextSensor(TextSensorId::Speaker, "Eva".into()));
    s.batch = None;
    s.flush(id);
    plain.expect(msg::DISCONNECT_REQ).await;
    assert!(plain.closed().await.is_empty());
}

#[tokio::test]
async fn eof_batch_drains_voice_in_order_without_broadcasting_to_closed_peer() {
    for (already_subscribed, unsubscribe) in [(true, false), (true, true), (false, false)] {
        let (id, cfg) = selftest("now");
        let listener = bind(0).unwrap();
        let port = listener.port();
        let (mut s, handle) = new_server(id, cfg, listener);
        let mut rx = handle.events;
        let api = ApiHandle {
            cmds: handle.cmds,
            shared: handle.shared,
        };
        let (owner, mut p) = subscribe(&mut s, port, "owner").await;
        let (other, mut live) = subscribe(&mut s, port, "other").await;
        event(&mut rx).await;
        event(&mut rx).await;

        let mut wants_voice = Writer::new();
        wants_voice.boolean(1, true, false);
        if already_subscribed {
            append_plain(
                &mut s.client(owner).unwrap().rbuf,
                msg::SUBSCRIBE_VA_REQ,
                wants_voice.data(),
            );
            s.process(owner, None);
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
        }

        let input = &mut s.client(owner).unwrap().rbuf;
        let light = kv(key::LIGHT_RING, |w| {
            w.boolean(2, true, false);
            w.boolean(3, true, false);
        });
        append_plain(input, msg::LIGHT_CMD, light.data());
        append_plain(input, msg::PING_REQ, &[]);
        for _ in 0..300 {
            append_plain(input, msg::LIST_ENTITIES_REQ, &[]);
        }
        if unsubscribe {
            append_plain(input, msg::SUBSCRIBE_VA_REQ, &[]);
        } else if !already_subscribed {
            append_plain(input, msg::SUBSCRIBE_VA_REQ, wants_voice.data());
        }
        let mut ev = Writer::new();
        ev.u32(1, 5, false);
        append_plain(input, msg::VA_EVENT_RESP, ev.data());

        // Воспроизводим порядок проходов reactor, не полагаясь на порядок готовности TCP.
        s.process(owner, Some(ReadEnd::Eof));
        assert!(!api.voice_subscribed());
        assert!(s.client(owner).unwrap().pending_input);
        p.expect(msg::PING_RESP).await;
        live.expect(msg::LIGHT_STATE).await;
        assert!(matches!(event(&mut rx).await, ApiEvent::Light { .. }));
        s.close_client(other, m::closed_by_peer);
        while s.client(owner).is_some_and(|c| c.pending_input) {
            s.process(owner, None);
        }

        if !already_subscribed {
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
        }
        if !unsubscribe {
            assert!(matches!(
                event(&mut rx).await,
                ApiEvent::VoiceEvent {
                    event: VaEvent::IntentStart,
                    ..
                }
            ));
        }
        assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(false));
        while let Ok(ev) = rx.try_recv() {
            assert!(!matches!(ev, ApiEvent::VoiceEvent { .. }));
        }
    }
}

#[tokio::test]
async fn followup_duration_is_universal_config_and_replays_its_state() {
    for has_clock in [true, false] {
        local()
            .run_until(async {
                let (id, mut cfg) = selftest("now");
                cfg.has_clock = has_clock;
                let (h, mut rx, port) = start_with(id, cfg);
                let mut p = Peer::connect(port).await;
                p.hello("HA").await;
                event(&mut rx).await;
                p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
                let mut found = false;
                loop {
                    let (t, m) = p.recv().await.unwrap();
                    if t == msg::LIST_DONE {
                        break;
                    }
                    if t == msg::LIST_NUMBER
                        && field(&m, 2).unwrap().u32() == key::NUMBER_FOLLOWUP_DURATION
                    {
                        found = true;
                        assert_eq!(field(&m, 1).unwrap().str(), "followup_duration");
                        assert_eq!(field(&m, 3).unwrap().str(), "Follow-up duration");
                        assert_eq!(field(&m, 6).map_or(0.0, |f| f.flt()), 0.0);
                        assert_eq!(field(&m, 7).unwrap().flt(), FOLLOWUP_DURATION_MAX_S as f32);
                        assert_eq!(field(&m, 8).unwrap().flt(), 1.0);
                        assert_eq!(field(&m, 10).unwrap().u32(), 1); // категория config
                        assert_eq!(field(&m, 11).unwrap().str(), "s");
                    }
                }
                assert!(found);
                h.publish_number(NumberId::FollowupDuration, 10.0);
                p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                let initial = p.sync().await;
                let (_, m) = initial
                    .iter()
                    .find(|(t, m)| {
                        *t == msg::NUMBER_STATE
                            && state_key(m) == Some(key::NUMBER_FOLLOWUP_DURATION)
                    })
                    .unwrap();
                assert_eq!(field(m, 2).unwrap().flt(), 10.0);
                for (input, expected) in [
                    (-1.0, Some(0.0)),
                    (0.0, Some(0.0)),
                    (7.6, Some(8.0)),
                    (50.0, Some(10.0)),
                    (f32::NAN, None),
                    (f32::INFINITY, None),
                ] {
                    p.send(
                        msg::NUMBER_CMD,
                        &kv(key::NUMBER_FOLLOWUP_DURATION, |w| w.flt(2, input, true)),
                    )
                    .await;
                    let got = drain(&mut p, &mut rx).await;
                    assert_eq!(
                        got,
                        expected
                            .map(|v| ApiEvent::Number(NumberId::FollowupDuration, v))
                            .into_iter()
                            .collect::<Vec<_>>()
                    );
                }
                for value in [0.0, 7.0] {
                    h.publish_number(NumberId::FollowupDuration, value);
                    let pushed = p.sync().await;
                    let (_, m) = pushed
                        .iter()
                        .find(|(_, m)| state_key(m) == Some(key::NUMBER_FOLLOWUP_DURATION))
                        .unwrap();
                    assert_eq!(field(m, 2).map_or(0.0, |f| f.flt()), value);
                    p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                    let replayed = p.sync().await;
                    let (_, m) = replayed
                        .iter()
                        .find(|(_, m)| state_key(m) == Some(key::NUMBER_FOLLOWUP_DURATION))
                        .unwrap();
                    assert_eq!(field(m, 2).map_or(0.0, |f| f.flt()), value);
                }
            })
            .await;
    }
}

#[tokio::test]
async fn command_offset_is_universal_config_clamped_and_replayed() {
    for has_clock in [true, false] {
        local()
            .run_until(async {
                let (id, mut cfg) = selftest("now");
                cfg.has_clock = has_clock;
                let (h, mut rx, port) = start_with(id, cfg);
                let mut p = Peer::connect(port).await;
                p.hello("HA").await;
                event(&mut rx).await;
                p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                p.sync().await;
                for (input, expected) in [
                    (-150.0, Some(-100.0)),
                    (-30.0, Some(-30.0)),
                    (12.6, Some(13.0)),
                    (999.0, Some(200.0)),
                    (f32::NAN, None),
                    (f32::NEG_INFINITY, None),
                ] {
                    p.send(
                        msg::NUMBER_CMD,
                        &kv(key::NUMBER_COMMAND_OFFSET, |w| w.flt(2, input, true)),
                    )
                    .await;
                    assert_eq!(
                        drain(&mut p, &mut rx).await,
                        expected
                            .map(|v| ApiEvent::Number(NumberId::CommandOffset, v))
                            .into_iter()
                            .collect::<Vec<_>>(),
                        "{input}"
                    );
                }
                // Состояние уходит и на моделях без часов, и повторяется новому подписчику.
                h.publish_number(NumberId::CommandOffset, -30.0);
                let pushed = p.sync().await;
                let (_, m) = pushed
                    .iter()
                    .find(|(_, m)| state_key(m) == Some(key::NUMBER_COMMAND_OFFSET))
                    .unwrap();
                assert_eq!(field(m, 2).unwrap().flt(), -30.0);
                p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                let replayed = p.sync().await;
                let (_, m) = replayed
                    .iter()
                    .find(|(_, m)| state_key(m) == Some(key::NUMBER_COMMAND_OFFSET))
                    .unwrap();
                assert_eq!(field(m, 2).unwrap().flt(), -30.0);
            })
            .await;
    }
}

#[tokio::test]
async fn gains_are_universal_config_clamped_and_replayed() {
    for has_clock in [true, false] {
        local()
            .run_until(async {
                let (id, mut cfg) = selftest("now");
                cfg.has_clock = has_clock;
                let (h, mut rx, port) = start_with(id, cfg);
                let mut p = Peer::connect(port).await;
                p.hello("HA").await;
                event(&mut rx).await;
                p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                p.sync().await;
                for (key, id, value, cases) in [
                    (
                        key::NUMBER_MIC_GAIN,
                        NumberId::MicGain,
                        34.0,
                        &[(-3.0, 0.0), (33.6, 34.0), (99.0, 40.0)][..],
                    ),
                    (
                        key::NUMBER_ASSIST_GAIN,
                        NumberId::AssistGain,
                        -6.0,
                        &[
                            (-99.0, -12.0),
                            (-5.6, -6.0),
                            (0.0, 0.0),
                            (5.6, 6.0),
                            (99.0, 12.0),
                        ][..],
                    ),
                ] {
                    for &(input, expected) in cases {
                        p.send(msg::NUMBER_CMD, &kv(key, |w| w.flt(2, input, true)))
                            .await;
                        assert_eq!(
                            drain(&mut p, &mut rx).await,
                            [ApiEvent::Number(id, expected)],
                            "{input}"
                        );
                    }
                    for input in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
                        p.send(msg::NUMBER_CMD, &kv(key, |w| w.flt(2, input, true)))
                            .await;
                        assert!(drain(&mut p, &mut rx).await.is_empty());
                    }
                    h.publish_number(id, value);
                    let pushed = p.sync().await;
                    p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                    for frames in [pushed, p.sync().await] {
                        let (_, m) = frames
                            .iter()
                            .find(|(_, m)| state_key(m) == Some(key))
                            .unwrap();
                        assert_eq!(field(m, 2).unwrap().flt(), value);
                    }
                }
            })
            .await;
    }
}

#[tokio::test]
async fn thinking_sound_select_validates_options_and_replays_current_state() {
    local()
        .run_until(async {
            let (id, mut cfg) = selftest("now");
            cfg.station_languages.clear();
            let (h, mut rx, port) = start_with(id, cfg);
            h.publish_select(SelectId::ThinkingSound, "Off");
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;

            let k = key::SELECT_THINKING_SOUND;
            p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
            let mut found = false;
            loop {
                let (t, m) = p.recv().await.unwrap();
                if t == msg::LIST_DONE {
                    break;
                }
                if field(&m, 2).unwrap().u32() != k {
                    continue;
                }
                found = true;
                assert_eq!(t, msg::LIST_SELECT);
                assert_eq!(field(&m, 1).unwrap().str(), "thinking_sound");
                assert_eq!(field(&m, 3).unwrap().str(), "Thinking sound");
                assert_eq!(field(&m, 5).unwrap().str(), "mdi:timer-sand");
                assert_eq!(field(&m, 8).unwrap().u32(), 1);
                let mut r = Reader::new(&m);
                let mut options = Vec::new();
                while let Some(f) = r.next() {
                    if f.num == 6 {
                        options.push(f.str());
                    }
                }
                assert_eq!(options, ["Off", "Wood", "Drop"]);
            }
            assert!(found, "Thinking sound must be listed even without Language");

            let state = |frames: Vec<(u32, Vec<u8>)>| {
                let (_, m) = frames
                    .iter()
                    .find(|(t, m)| *t == msg::SELECT_STATE && state_key(m) == Some(k))
                    .expect("Thinking sound state");
                assert!(!field(m, 3).is_some_and(|f| f.boolean()));
                field(m, 2).unwrap().str()
            };
            p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            assert_eq!(state(p.sync().await), "Off");

            let select = |value: &str| kv(k, |w| w.str(2, value, true));
            for invalid in ["Original", "wood", "Wood ", ""] {
                p.send(msg::SELECT_CMD, &select(invalid)).await;
            }
            p.send(msg::SELECT_CMD, &select("Wood")).await;
            assert_eq!(
                drain(&mut p, &mut rx).await,
                [ApiEvent::Select(SelectId::ThinkingSound, "Wood".into())]
            );
            h.publish_select(SelectId::ThinkingSound, "Wood");
            assert_eq!(state(p.sync().await), "Wood");

            let mut second = Peer::connect(port).await;
            second.hello("second").await;
            event(&mut rx).await;
            second.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
            assert_eq!(state(second.sync().await), "Wood");

            p.send(msg::SELECT_CMD, &select("Off")).await;
            assert_eq!(
                drain(&mut p, &mut rx).await,
                [ApiEvent::Select(SelectId::ThinkingSound, "Off".into())]
            );
            h.publish_select(SelectId::ThinkingSound, "Off");
            assert_eq!(state(p.sync().await), "Off");
            assert_eq!(state(second.sync().await), "Off");
        })
        .await;
}

#[tokio::test]
async fn wake_sound_and_colon_blink_switches_are_config_and_replay_both_states() {
    for (sw, k, oid, name) in [
        (
            SwitchId::WakeSound,
            key::SW_WAKE_SOUND,
            "wake_sound",
            "Wake sound",
        ),
        (
            SwitchId::ClockColonBlink,
            key::SW_CLOCK_COLON_BLINK,
            "clock_colon_blink",
            "Clock colon blink",
        ),
    ] {
        local()
            .run_until(async {
                let (id, cfg) = selftest("now");
                let (h, mut rx, port) = start_with(id, cfg);
                let mut p = Peer::connect(port).await;
                p.hello("HA").await;
                event(&mut rx).await;
                p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
                let mut found = false;
                let mut keys = std::collections::HashSet::new();
                loop {
                    let (t, m) = p.recv().await.unwrap();
                    if t == msg::LIST_DONE {
                        break;
                    }
                    assert!(
                        keys.insert(field(&m, 2).unwrap().u32()),
                        "duplicate entity key"
                    );
                    if t == msg::LIST_SWITCH && field(&m, 2).unwrap().u32() == k {
                        found = true;
                        assert_eq!(field(&m, 1).unwrap().str(), oid);
                        assert_eq!(field(&m, 3).unwrap().str(), name);
                        assert_eq!(field(&m, 8).unwrap().u32(), 1);
                    }
                }
                assert!(found, "{name}");
                p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                p.sync().await;
                for on in [false, true] {
                    p.send(msg::SWITCH_CMD, &kv(k, |w| w.boolean(2, on, true)))
                        .await;
                    assert_eq!(drain(&mut p, &mut rx).await, [ApiEvent::Switch(sw, on)]);
                    h.publish_switch(sw, on);
                    let pushed = p.sync().await;
                    p.send(msg::SUBSCRIBE_STATES_REQ, &Writer::new()).await;
                    let replayed = p.sync().await;
                    for states in [pushed, replayed] {
                        let (_, m) = states
                            .iter()
                            .find(|(t, m)| *t == msg::SWITCH_STATE && state_key(m) == Some(k))
                            .unwrap();
                        assert_eq!(field(m, 2).is_some_and(|f| f.u32() != 0), on);
                    }
                }
            })
            .await;
    }
}

#[tokio::test]
async fn local_phrases_are_independently_selectable() {
    local()
        .run_until(async {
            let (id, mut cfg) = selftest("now");
            cfg.has_custom_wake = true;
            let (h, mut rx, port) = start_with(id, cfg);
            let mut p = Peer::connect(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.send(msg::LIST_ENTITIES_REQ, &Writer::new()).await;
            let mut keys = Vec::new();
            loop {
                let (t, m) = p.recv().await.unwrap();
                if t == msg::LIST_DONE {
                    break;
                }
                let k = field(&m, 2).unwrap().u32();
                if matches!(
                    k,
                    key::WAKE_CATALOG | key::TEXT_CUSTOM_WAKE | key::ADD_WAKE | key::DELETE_WAKE
                ) {
                    assert_eq!(
                        field(&m, if k == key::WAKE_CATALOG { 8 } else { 7 })
                            .unwrap()
                            .u32(),
                        1
                    );
                    keys.push(k);
                }
            }
            assert_eq!(
                keys,
                [
                    key::WAKE_CATALOG,
                    key::TEXT_CUSTOM_WAKE,
                    key::ADD_WAKE,
                    key::DELETE_WAKE
                ]
            );
            p.send(
                msg::TEXT_CMD,
                &kv(key::TEXT_CUSTOM_WAKE, |w| w.str(2, "аврора", false)),
            )
            .await;
            assert_eq!(
                event(&mut rx).await,
                ApiEvent::Text(TextId::CustomWakeWord, "аврора".into())
            );
            for (k, b) in [
                (key::ADD_WAKE, ButtonId::AddWake),
                (key::DELETE_WAKE, ButtonId::DeleteWake),
            ] {
                p.send(msg::BUTTON_CMD, &kv(k, |_| {})).await;
                assert_eq!(event(&mut rx).await, ApiEvent::Button(b));
            }
            for phrase in ["аврора", "тайлер"] {
                h.register_wake_word(WakeWordInfo {
                    id: format!("custom:{phrase}"),
                    phrase: phrase.into(),
                    languages: vec!["ru".into()],
                });
            }
            for (choice, expected) in [
                ("аврора", "аврора"),
                (crate::server::entities::new_phrase(), ""),
            ] {
                p.send(
                    msg::SELECT_CMD,
                    &kv(key::WAKE_CATALOG, |w| w.str(2, choice, true)),
                )
                .await;
                assert_eq!(
                    event(&mut rx).await,
                    ApiEvent::Text(TextId::CustomWakeWord, expected.into())
                );
            }
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            let config = p.expect(msg::VA_CONFIG_RESP).await;
            assert_eq!(field(&config, 3).unwrap().u32(), 2);
            for phrase in ["аврора", "тайлер"] {
                assert!(
                    fields(&config)
                        .iter()
                        .any(|f| f.num == 1 && field(f.data, 2).unwrap().str() == phrase)
                );
            }
            let mut w = wake_selection("custom:тайлер");
            w.str(1, "custom:аврора", false);
            p.send(msg::VA_SET_CONFIG, &w).await;
            let ApiEvent::ActiveWakeWords {
                request,
                id,
                second,
            } = event(&mut rx).await
            else {
                panic!()
            };
            assert_eq!(id, "custom:тайлер");
            assert_eq!(second.as_deref(), Some("custom:аврора"));
            h.set_active_wake_words(Some(request), vec![id, second.unwrap()], None);
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            expect_wake_config(&mut p, &["custom:тайлер", "custom:аврора"]).await;
            h.remove_wake_word("custom:аврора".into());
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            expect_wake_config(&mut p, &["custom:тайлер", "custom:аврора"]).await;
            h.set_active_wake_words(None, vec!["custom:тайлер".into()], None);
            h.remove_wake_word("custom:аврора".into());
            p.send(msg::VA_CONFIG_REQ, &Writer::new()).await;
            let config = p.expect(msg::VA_CONFIG_RESP).await;
            assert!(
                !fields(&config)
                    .iter()
                    .any(|f| f.num == 1 && field(f.data, 2).unwrap().str() == "аврора")
            );
        })
        .await;
}
