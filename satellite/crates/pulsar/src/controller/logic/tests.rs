use super::*;

#[test]
fn port_offset() {
    let base = ports(None).unwrap();
    assert_eq!(
        base,
        Ports {
            offset: 0,
            api: 6053,
            sendspin: 8928,
            deconz: 6638,
            arbiter: 6054,
        }
    );
    let test = ports(Some(OsStr::new("10000"))).unwrap();
    assert_eq!(
        (test.api, test.sendspin, test.deconz, test.arbiter),
        (16053, 18928, 16638, 16054)
    );
    assert_eq!(ports(Some(OsStr::new("0"))), Some(base));
    for bad in ["", "abc", "-1", "65536", "1e4", " 5", "60000"] {
        assert_eq!(ports(Some(OsStr::new(bad))), None, "{bad:?}");
    }
    // 8928 + 56607 = 65535 still fits, 56608 overflows the Sendspin port.
    assert!(ports(Some(OsStr::new("56607"))).is_some());
    assert_eq!(ports(Some(OsStr::new("56608"))), None);
    assert_eq!(ports(Some(OsStr::from_bytes(b"1\xff"))), None);
}

#[test]
fn state_dir_as_cxx() {
    let d = |p: &str| state_dir(OsStr::new(p));
    assert_eq!(
        d("/data/pulsar/state.conf"),
        std::path::Path::new("/data/pulsar")
    );
    assert_eq!(d("state.conf"), std::path::Path::new("."));
    assert_eq!(d("/state.conf"), std::path::Path::new(""));
    assert_eq!(
        in_dir(&d("/state.conf"), "api_key"),
        std::path::Path::new("/api_key")
    );
    assert_eq!(
        in_dir(&d("state.conf"), "sendspin"),
        std::path::Path::new("./sendspin")
    );
    assert_eq!(
        in_dir(&d("/data/pulsar/state.conf"), "zigbee-router.ybl"),
        std::path::Path::new("/data/pulsar/zigbee-router.ybl")
    );
}

#[test]
fn identity_from_mac() {
    let midi = pulsar_core::model::model_from_compatible(b"yandex,cucumber\0").unwrap();
    let lite = pulsar_core::model::model_from_compatible(b"yandex,plum\0").unwrap();
    let id = identity(midi, "aa:bb:cc:dd:Ee:0f", "v1.2.3", "Jan  1 2026, 00:00:00");
    assert_eq!(
        id,
        DeviceIdentity {
            name: "yandex-midi-ddee0f".into(),
            friendly_name: "Яндекс Станция Миди".into(),
            mac: "AA:BB:CC:DD:EE:0F".into(),
            model: "Yandex Station Midi".into(),
            board: "cucumber".into(),
            manufacturer: "Yandex".into(),
            project_version: "v1.2.3".into(),
            compilation_time: "Jan  1 2026, 00:00:00".into(),
        }
    );
    let id = identity(lite, "00:11:22:33:44:55", "unknown", "unknown");
    assert_eq!(
        (id.name.as_str(), id.board.as_str()),
        ("yandex-lite2-334455", "plum")
    );
    // No wlan0: the prefix alone, an empty MAC.
    let id = identity(lite, "", "v1", "t");
    assert_eq!((id.name.as_str(), id.mac.as_str()), ("yandex-lite2-", ""));
    assert_eq!(identity(lite, "a:b", "v1", "t").name, "yandex-lite2-ab");
}

#[test]
fn volume_migration() {
    let from_legacy = |v: f32| v * 2.0;
    // volume2= is authoritative.
    assert_eq!(
        initial_volume(true, 0.4, 0.9, false, 0.7, from_legacy),
        (0.4, false)
    );
    // volume= of an earlier build: the same raw level on the stock curve, persisted.
    assert_eq!(
        initial_volume(false, 0.5, 0.2, false, 0.7, from_legacy),
        (0.4, true)
    );
    // volume_curve=2: volume= was already on the stock curve (at most 1).
    assert_eq!(
        initial_volume(false, 0.5, 0.2, true, 0.7, from_legacy),
        (0.2, true)
    );
    assert_eq!(
        initial_volume(false, 0.5, 1.5, true, 0.7, from_legacy),
        (1.0, true)
    );
    // Neither: the mixer's volume, never above 0.3.
    assert_eq!(
        initial_volume(false, 0.5, -1.0, false, 0.7, from_legacy),
        (0.3, false)
    );
    assert_eq!(
        initial_volume(false, 0.5, -1.0, false, 0.2, from_legacy),
        (0.2, false)
    );
}

#[test]
fn led_show_colour() {
    let rgb = |r, g, b| Some(Rgb { r, g, b });
    assert_eq!(parse_led_color(""), rgb(255, 255, 255));
    assert_eq!(parse_led_color("#FF8000"), rgb(255, 128, 0));
    assert_eq!(parse_led_color("0a0B0c"), rgb(10, 11, 12));
    for bad in [
        "#", "#ff800", "#ff80001", "#gg0000", "+f8000", "##ff8000", " ff8000", "фф80",
    ] {
        assert_eq!(parse_led_color(bad), None, "{bad:?}");
    }
}

#[test]
fn timer_choice() {
    let run = |end_ms| HaTimer {
        active: true,
        end_ms,
        seconds_left: 0,
    };
    let paused = |seconds_left| HaTimer {
        active: false,
        end_ms: 0,
        seconds_left,
    };
    let now = 1_000_000;
    let mut t = BTreeMap::new();
    assert_eq!(pick_timer(&t, now), None);
    t.insert("b".to_owned(), paused(30));
    t.insert("a".to_owned(), paused(60));
    assert_eq!(pick_timer(&t, now), Some(("b", paused(30), 30_000)));
    // A running timer beats any paused one, even with more time left.
    t.insert("c".to_owned(), run(now + 90_000));
    assert_eq!(pick_timer(&t, now), Some(("c", run(now + 90_000), 90_000)));
    t.insert("d".to_owned(), run(now + 10_000));
    assert_eq!(pick_timer(&t, now), Some(("d", run(now + 10_000), 10_000)));
    // Ran out locally: skipped until HA's FINISHED removes it.
    t.insert("0".to_owned(), run(now));
    assert_eq!(pick_timer(&t, now).unwrap().0, "d");
    // Ties: the smallest id (std::map order).
    t.insert("e".to_owned(), run(now + 10_000));
    assert_eq!(pick_timer(&t, now).unwrap().0, "d");
    t.insert("1".to_owned(), run(now + 10_000));
    assert_eq!(pick_timer(&t, now).unwrap().0, "1");
    // Paused with nothing left counts as run out too.
    let mut p = BTreeMap::new();
    p.insert("x".to_owned(), paused(0));
    assert_eq!(pick_timer(&p, now), None);
}

#[test]
fn command_words() {
    use VoiceCommand::*;
    for (w, c) in [
        ("стоп", Stop),
        ("хватит", Stop),
        ("пауза", Pause),
        ("продолжи", Resume),
        ("играй", Resume),
        ("лайк", Like),
        ("дизлайк", Dislike),
        ("громче", Louder),
        ("тише", Quieter),
        ("дальше", Next),
        ("следующий", Next),
        ("назад", Prev),
    ] {
        assert_eq!(command_of(w), Some(c), "{w}");
    }
    for w in [
        "",
        "включи свет",
        "вверх",
        "Стоп",
        "стоп ",
        "stop",
        "нравится",
        "поставь лайк",
    ] {
        assert_eq!(command_of(w), None, "{w:?}");
    }
}

#[test]
fn bluetooth_voice_commands_require_the_exact_phrase_and_wake() {
    for (phrase, on) in [("включи блютуз", true), ("выключи блютуз", false)]
    {
        let command = VoiceCommand::Bluetooth(on);
        assert_eq!(command_of(phrase), Some(command));
        assert!(command_allowed(command, true, false, false, false));
        assert!(!command_allowed(command, false, false, false, false));
        assert!(!command_allowed(command, false, false, true, true));
        assert!(!command_allowed(command, false, true, true, true));
    }
    for phrase in ["блютуз", "включи bluetooth", "выключи блютуз пожалуйста"]
    {
        assert_eq!(command_of(phrase), None);
    }
}

#[test]
fn bluetooth_voice_window_is_single_use_and_separate_from_ha_dialog() {
    let bt = Some(VoiceCommand::Bluetooth(true));
    let now = COMMAND_AFTER_WAKE_MS - 1;
    let mut until = 0;
    assert!(!command_wake(bt, true, &mut until, now));
    until = COMMAND_AFTER_WAKE_MS;
    assert!(command_wake(bt, false, &mut until, now));
    assert!(!command_wake(bt, false, &mut until, now));
    until = COMMAND_AFTER_WAKE_MS;
    assert!(!command_wake(bt, false, &mut until, COMMAND_AFTER_WAKE_MS));

    for other in [
        VoiceCommand::Resume,
        VoiceCommand::Like,
        VoiceCommand::Dislike,
    ] {
        until = COMMAND_AFTER_WAKE_MS;
        let wake = command_wake(Some(other), false, &mut until, now);
        assert!(!command_allowed(other, wake, false, false, true));
        assert!(!command_wake(bt, false, &mut until, now));
        until = COMMAND_AFTER_WAKE_MS;
        let wake = command_wake(Some(other), false, &mut until, COMMAND_AFTER_WAKE_MS);
        assert!(command_allowed(other, wake, false, false, true));
    }
    until = COMMAND_AFTER_WAKE_MS;
    assert!(!command_wake(None, false, &mut until, now));
    assert!(!command_wake(bt, false, &mut until, now));

    let pause = VoiceCommand::Pause;
    until = COMMAND_AFTER_WAKE_MS;
    let wake = command_wake(Some(pause), false, &mut until, now);
    assert!(command_allowed(pause, wake, false, false, true));
    assert!(!command_allowed(pause, wake, false, false, false));
    assert!(!command_wake(bt, false, &mut until, now));
}

#[test]
fn stt_stop_words() {
    for text in [
        "стоп",
        " Хватит! ",
        "СТОП.",
        "«стоп»",
        "‹стоп›",
        "“Хватит!”",
        "стоп, стоп",
        "стоп-стоп",
        "Хватит, стоп!",
        "Алиса\u{2010}стоп",
        "стоп\u{2027}стоп",
        "Алиса, стоп!",
        "Яндекс хватит…",
        "Алиса—стоп",
        "Яндекс – «стоп».",
        "Алиса, стоп, стоп",
        "Alice, STOP, stop!",
        "Alisa, stop!",
        "Yandex, stop!",
        "Yasmina, стоп!",
        "Ясмина, stop!",
        "stop, хватит",
    ] {
        assert!(stt_stop(text), "{text:?}");
    }
    for text in [
        "",
        "…",
        "Алиса",
        "Алиса, Алиса, стоп",
        "Стоп, Алиса",
        "алисастоп",
        "хватит ли времени",
        "не стоп",
        "стопка",
        "сколько стоит стоп кран",
        "стоп-кран",
        "погода",
        "стоп музыку",
        "«стоп музыку»",
        "Алиса—стоп—музыку",
        "«хватит ли времени»",
        "пауза",
        "Алиса, громче",
        "стоп, пауза",
        "stop the music",
        "don't stop",
        "stopwatch",
        "cancel",
        "enough",
        "Alice",
        "Alice, Alisa, stop!",
    ] {
        assert!(!stt_stop(text), "{text:?}");
    }
}

#[test]
fn command_gating() {
    // Окно wake word: 2,5 с в LISTENING / PROCESSING.
    assert!(after_wake(Phase::Listening, true, 12_499, 10_000));
    assert!(!after_wake(Phase::Listening, true, 12_500, 10_000));
    assert!(after_wake(Phase::Processing, true, 12_499, 10_000));
    assert!(!after_wake(Phase::Processing, true, 12_500, 10_000));
    assert!(!after_wake(Phase::Idle, true, 10_001, 10_000));
    assert!(!after_wake(Phase::Speaking, true, 10_001, 10_000));
    // Кнопка, продолжение диалога и HA открывают диалог без wake word: окна нет.
    assert!(!after_wake(Phase::Listening, false, 10_000, 10_000));
    assert!(!after_wake(Phase::Processing, false, 10_000, 10_000));
}

#[test]
fn music_ownership() {
    use PlayState as P;
    let now = 10 * PAUSED_MUSIC_MS;
    let own = |m, paused, ss, conn, ended| owns_music(now, m, paused, ss, conn, ended);
    assert!(own(P::Playing, None, false, false, None));
    assert!(own(P::Loading, None, false, false, None));
    assert!(own(P::Idle, None, true, true, None));
    assert!(!own(P::Idle, None, false, true, None));
    // Paused / ended music stays this station's for PAUSED_MUSIC_MS.
    assert!(own(
        P::Paused,
        Some(now - PAUSED_MUSIC_MS + 1),
        false,
        false,
        None
    ));
    assert!(!own(
        P::Paused,
        Some(now - PAUSED_MUSIC_MS),
        false,
        false,
        None
    ));
    assert!(!own(P::Paused, None, false, false, None));
    assert!(own(
        P::Idle,
        None,
        false,
        true,
        Some(now - PAUSED_MUSIC_MS + 1)
    ));
    assert!(!own(
        P::Idle,
        None,
        false,
        true,
        Some(now - PAUSED_MUSIC_MS)
    ));
    // An ended Sendspin stream counts only while its server is connected.
    assert!(!own(P::Idle, None, false, false, Some(now - 1000)));
    // A pause time does not make a stopped player's music its own.
    assert!(!own(P::Idle, Some(now - 1000), false, false, None));
}

#[test]
fn command_permission() {
    use VoiceCommand::*;
    for c in [
        Stop, Pause, Resume, Like, Dislike, Louder, Quieter, Next, Prev,
    ] {
        assert_eq!(
            command_allowed(c, true, false, false, true),
            !matches!(c, Resume | Like | Dislike),
            "{c:?} after the wake word"
        );
        assert!(
            command_allowed(c, false, false, false, true),
            "{c:?} with own music"
        );
        // Silent, no music of its own: only "стоп".
        assert_eq!(
            command_allowed(c, false, false, false, false),
            c == Stop,
            "{c:?} silent"
        );
        // Answer / announcement / ring, no music: "стоп" and volume.
        assert_eq!(
            command_allowed(c, false, false, true, false),
            matches!(c, Stop | Louder | Quieter),
            "{c:?} sounding"
        );
        // A dialog past the window: only "стоп", whatever sounds or plays.
        assert_eq!(
            command_allowed(c, false, true, true, true),
            c == Stop,
            "{c:?} in a dialog"
        );
        assert_eq!(
            command_allowed(c, false, true, false, false),
            c == Stop,
            "{c:?} in a silent dialog"
        );
    }
}

#[test]
fn music_assist_words_do_not_preempt_commands_held_during_arbitration() {
    for word in ["играй", "продолжи", "лайк", "дизлайк"] {
        let command = command_of(word);
        assert!(hold_command(false, "", command));
        assert!(hold_command(true, "", command));
        assert!(!hold_command(false, "стоп", command));
        assert!(!hold_command(true, "стоп", command));
        assert!(hold_command(false, word, command_of("стоп")));
        assert!(!hold_command(true, word, command_of("включи блютуз")));

        for phase in [Phase::Listening, Phase::Processing] {
            for ms in [COMMAND_AFTER_WAKE_MS - 1, COMMAND_AFTER_WAKE_MS] {
                let wake = after_wake(phase, true, ms, 0);
                assert!(!command_allowed(command.unwrap(), wake, !wake, true, true));
            }
        }
    }
}

#[test]
fn media_player_state() {
    use MediaState as M;
    use PlayState as P;
    for (announcing, music, ss, want) in [
        (true, P::Playing, true, M::Announcing),
        (true, P::Idle, false, M::Announcing),
        (false, P::Playing, false, M::Playing),
        (false, P::Loading, false, M::Playing),
        (false, P::Paused, false, M::Paused),
        (false, P::Paused, true, M::Playing),
        (false, P::Idle, false, M::Idle),
        (false, P::Idle, true, M::Playing),
        (false, P::Error, false, M::Idle),
        (false, P::Error, true, M::Playing),
    ] {
        assert_eq!(
            media_state(announcing, music, ss),
            want,
            "{announcing} {music:?} {ss}"
        );
    }
}

#[test]
fn ducking() {
    assert!(!want_duck(Phase::Idle, false, false, false, false));
    for phase in [Phase::Listening, Phase::Processing, Phase::Speaking] {
        assert!(want_duck(phase, false, false, false, false));
    }
    assert!(want_duck(Phase::Idle, true, false, false, false));
    assert!(want_duck(Phase::Idle, false, true, false, false));
    assert!(want_duck(Phase::Idle, false, false, true, false));
    assert!(want_duck(Phase::Idle, false, false, false, true));
}

#[test]
fn wake_cue_table() {
    assert_eq!(wake_cue(false, true), WakeCue::Sound);
    assert_eq!(wake_cue(false, false), WakeCue::Keep);
    assert_eq!(wake_cue(true, true), WakeCue::Sound);
    assert_eq!(wake_cue(true, false), WakeCue::Cut);
}

#[test]
fn no_reply_cue_respects_setting_and_current_audio() {
    assert!(want_no_reply_cue(
        Phase::Listening,
        true,
        false,
        false,
        false
    ));
    assert!(want_no_reply_cue(
        Phase::Processing,
        true,
        false,
        false,
        false
    ));
    for (phase, wake_sound, announcing, ringing, closing) in [
        (Phase::Processing, false, false, false, false),
        (Phase::Processing, true, true, false, false),
        (Phase::Processing, true, false, true, false),
        (Phase::Processing, true, false, false, true),
        (Phase::Speaking, true, false, false, false),
    ] {
        assert!(!want_no_reply_cue(
            phase, wake_sound, announcing, ringing, closing,
        ));
    }
}

#[test]
fn volume_click_gating() {
    let click =
        |before, after, phase| want_volume_click(before, after, phase, false, false, false, false);
    let step = ((0.15, false), (0.1, false));
    // Outside the microphone's STT window and with ANNOUNCE free.
    for phase in [Phase::Idle, Phase::Processing] {
        assert!(click(step.0, step.1, phase), "{phase:?}");
    }
    // LISTENING streams to STT (and plays the wake earcon), SPEAKING plays the answer.
    for phase in [Phase::Listening, Phase::Speaking] {
        assert!(!click(step.0, step.1, phase), "{phase:?}");
    }
    // A held key at the top or bottom; older builds saved 7.45e-9 for 0 to state.conf.
    assert!(!click((1.0, false), (1.0, false), Phase::Idle));
    assert!(!click((7.45e-9, false), (0.0, false), Phase::Idle));
    // A key at 0 while muted unmutes: that is a change.
    assert!(click((0.0, true), (0.0, false), Phase::Idle));
    // Arbitrating, announcement, timer ring, closing earcon.
    let (b, a, idle) = (step.0, step.1, Phase::Idle);
    assert!(!want_volume_click(b, a, idle, true, false, false, false));
    assert!(!want_volume_click(b, a, idle, false, true, false, false));
    assert!(!want_volume_click(b, a, idle, false, false, true, false));
    assert!(!want_volume_click(b, a, idle, false, false, false, true));
}

#[test]
fn manual_update_tracks_the_offered_version() {
    let current = "v1.0.0";
    let offered = "v1.1.0";
    for (checked, install) in [(Some(offered), true), (Some("v1.2.0"), false), (None, true)] {
        let mut pending = Some(PendingCheck {
            id: 1,
            requested: None,
        });
        let request = |pending: &mut Option<PendingCheck>| {
            manual_update(pending, offered.into(), offered, current)
        };
        assert!(!request(&mut pending));
        assert!(!request(&mut pending));
        let requested = pending.take().unwrap().requested.unwrap();
        // При сетевой ошибке остаётся прежнее предложение.
        let latest = checked.unwrap_or(offered);
        assert_eq!(
            manual_update(&mut pending, requested, latest, current),
            install
        );
    }
    for (sent, latest) in [
        (offered, "v1.2.0"),
        (current, current),
        ("v0.9.0", "v0.9.0"),
        ("", ""),
    ] {
        assert!(!manual_update(&mut None, sent.into(), latest, current));
    }
}

#[test]
fn idle_and_auto_update() {
    let idle = |phase, a, r, m, ss, z| idle_for_update(phase, a, r, m, ss, false, z, false);
    assert!(!idle_for_update(
        Phase::Idle,
        false,
        false,
        PlayState::Idle,
        false,
        false,
        false,
        true
    ));
    assert!(idle(
        Phase::Idle,
        false,
        false,
        PlayState::Idle,
        false,
        false
    ));
    assert!(idle(
        Phase::Idle,
        false,
        false,
        PlayState::Paused,
        false,
        false
    ));
    assert!(idle(
        Phase::Idle,
        false,
        false,
        PlayState::Loading,
        false,
        false
    ));
    assert!(!idle(
        Phase::Speaking,
        false,
        false,
        PlayState::Idle,
        false,
        false
    ));
    assert!(!idle(
        Phase::Idle,
        true,
        false,
        PlayState::Idle,
        false,
        false
    ));
    assert!(!idle(
        Phase::Idle,
        false,
        true,
        PlayState::Idle,
        false,
        false
    ));
    assert!(!idle(
        Phase::Idle,
        false,
        false,
        PlayState::Playing,
        false,
        false
    ));
    assert!(!idle(
        Phase::Idle,
        false,
        false,
        PlayState::Idle,
        true,
        false
    ));
    assert!(!idle(
        Phase::Idle,
        false,
        false,
        PlayState::Idle,
        false,
        true
    ));
    assert!(!idle_for_update(
        Phase::Idle,
        false,
        false,
        PlayState::Idle,
        false,
        true,
        false,
        false
    ));

    use AutoUpdate::*;
    let cur = "v1.0.0";
    assert_eq!(auto_update(true, "v1.1.0", false, cur, "", true), Install);
    assert_eq!(auto_update(true, "v1.1.0", false, cur, "", false), WaitIdle);
    assert_eq!(auto_update(false, "v1.1.0", false, cur, "", true), No);
    assert_eq!(auto_update(true, "", false, cur, "", true), No);
    assert_eq!(auto_update(true, "v1.1.0", true, cur, "", true), No);
    assert_eq!(auto_update(true, "v1.0.0", false, cur, "", true), No);
    assert_eq!(auto_update(true, "v0.9.0", false, cur, "", true), No);
    // Rolled back by supervise.sh: that tag is skipped, a newer one is not.
    assert_eq!(auto_update(true, "v1.1.0", false, cur, "v1.1.0", true), No);
    assert_eq!(
        auto_update(true, "v1.2.0", false, cur, "v1.1.0", true),
        Install
    );
    // A build whose version does not parse never updates itself.
    assert_eq!(auto_update(true, "v1.1.0", false, "unknown", "", true), No);
    assert_eq!(
        auto_update(true, "v1.1.0", false, "v1.0.0-3-gabcdef0", "", true),
        Install
    );
}

#[test]
fn deleted_binary_path() {
    let s = |p: &str| strip_deleted(OsStr::new(p)).to_str().unwrap().to_owned();
    assert_eq!(s("/data/pulsar/pulsar"), "/data/pulsar/pulsar");
    assert_eq!(s("/data/pulsar/pulsar (deleted)"), "/data/pulsar/pulsar");
    assert_eq!(s(" (deleted)"), " (deleted)");
    assert_eq!(s("x (deleted) "), "x (deleted) ");
}

#[test]
fn cxx_min_max_clamp() {
    assert_eq!(cxx_min(1.0, f32::NAN), 1.0);
    assert!(cxx_min(f32::NAN, 1.0).is_nan());
    assert_eq!(cxx_max(0.0, f32::NAN), 0.0);
    assert!(cxx_clamp(f32::NAN, 0.25, 4.0).is_nan());
    assert_eq!(cxx_clamp(9.0, 0.25, 4.0), 4.0);
    assert_eq!(cxx_clamp(0.0, 0.25, 4.0), 0.25);
    // set_volume: a NaN from HA ends at 0, as std::min(1, std::max(0, v)).
    assert_eq!(cxx_min(1.0, cxx_max(0.0, f32::NAN)), 0.0);
}

#[test]
fn lux_throttle() {
    assert!(publish_lux(0.0, -1.0, 0, 0)); // first reading
    assert!(!publish_lux(5.9, 5.0, 0, 1000)); // within 1 lx
    assert!(publish_lux(6.1, 5.0, 0, 1000));
    assert!(!publish_lux(109.0, 100.0, 0, 1000)); // within 10 %
    assert!(publish_lux(111.0, 100.0, 0, 1000));
    assert!(!publish_lux(100.0, 100.0, 0, 60_000));
    assert!(publish_lux(100.0, 100.0, 0, 60_001)); // 60 s after the last one
}

/// Event binding to the dialog's run: (action, event, accepted, binding after).
#[test]
fn run_binding_table() {
    use VaEvent::*;
    #[derive(Clone, Copy)]
    enum Step {
        Start,
        Ev(VaEvent, bool),
        Reset,
    }
    use Step::*;
    let b = |awaiting_run_start, run_active, stale_run_end| RunBinding {
        awaiting_run_start,
        run_active,
        stale_run_end,
    };
    let scenarios: &[(&str, &[(Step, RunBinding)])] = &[
        (
            "normal run",
            &[
                (Start, b(true, false, false)),
                (Ev(RunStart, true), b(false, true, false)),
                (Ev(SttEnd, true), b(false, true, false)),
                (Ev(TtsEnd, true), b(false, true, false)),
                (Ev(RunEnd, true), b(false, false, false)),
            ],
        ),
        (
            "barge-in: the replaced run's events and RUN_END come first",
            &[
                (Start, b(true, false, false)),
                (Ev(RunStart, true), b(false, true, false)),
                (Start, b(true, true, true)),
                (Ev(TtsEnd, false), b(true, true, true)),
                (Ev(Unknown(77), false), b(true, true, true)),
                (Ev(RunEnd, false), b(true, false, false)),
                (Ev(RunStart, true), b(false, true, false)),
                (Ev(SttEnd, true), b(false, true, false)),
                (Ev(RunEnd, true), b(false, false, false)),
            ],
        ),
        (
            "HA ends the request without a run",
            &[
                (Start, b(true, false, false)),
                (Ev(RunEnd, true), b(false, false, false)),
            ],
        ),
        (
            "an event type newer than the build counts like any other",
            &[
                (Start, b(true, false, false)),
                (Ev(Unknown(200), false), b(true, false, false)),
                (Ev(RunStart, true), b(false, true, false)),
                (Ev(Unknown(200), true), b(false, true, false)),
            ],
        ),
        (
            "voice link lost",
            &[
                (Start, b(true, false, false)),
                (Ev(RunStart, true), b(false, true, false)),
                (Start, b(true, true, true)),
                (Reset, b(false, false, false)),
                (Ev(RunEnd, true), b(false, false, false)),
            ],
        ),
        (
            "events with no dialog pass (the phase check drops them)",
            &[
                (Ev(SttEnd, true), b(false, false, false)),
                (Ev(RunStart, true), b(false, true, false)),
            ],
        ),
    ];
    for (name, steps) in scenarios {
        let mut rb = RunBinding::default();
        for (i, (step, want)) in steps.iter().enumerate() {
            match *step {
                Start => rb.start(),
                Reset => rb.reset(),
                Ev(ev, accepted) => assert_eq!(rb.accept(ev), accepted, "{name}: step {i}"),
            }
            assert_eq!(rb, *want, "{name}: step {i}");
        }
    }
}

#[test]
fn microphones_mutes() {
    // (on, software mute, button mute) -> software mute
    for (on, sw, hw, want) in [
        (false, false, false, true),
        (false, true, false, true),
        (false, false, true, true),
        (false, true, true, true),
        (true, true, false, false),
        (true, false, false, false),
        // The button's mute: HA's "on" changes nothing.
        (true, true, true, true),
        (true, false, true, false),
    ] {
        assert_eq!(
            sw_mute_after_switch(on, sw, hw),
            want,
            "on={on} sw={sw} hw={hw}"
        );
    }
}

#[test]
fn recovering_hardware_mute_preserves_ha_mute() {
    for sw_muted in [false, true] {
        let lost = sw_mute_after_hw_event(sw_muted, InputEvent::MuteSync(true));
        assert_eq!(lost, sw_muted);
        let recovered = sw_mute_after_hw_event(lost, InputEvent::MuteSync(false));
        assert_eq!(recovered, sw_muted);
        let blocked = sw_mute_after_hw_event(recovered, InputEvent::Mute(true));
        assert_eq!(blocked, sw_muted);
        assert!(!sw_mute_after_hw_event(blocked, InputEvent::Mute(false)));
    }
}

#[test]
fn followup_needs_ha_request_success_and_nonzero_duration() {
    let mut f = Followup::default();
    assert!(!f.should_continue(true, 10, false));
    f.on_event(VaEvent::IntentEnd, true);
    assert!(f.should_continue(true, 10, false));
    assert!(!f.should_continue(true, 0, false));
    assert!(!f.should_continue(false, 10, false));
    assert!(!f.should_continue(true, 10, true)); // звонит таймер или микрофон выключен
    f.on_event(VaEvent::IntentEnd, false);
    assert!(!f.should_continue(true, 10, false));
}

#[test]
fn followup_error_after_true_cannot_reopen_after_successful_tts() {
    let mut f = Followup::default();
    f.on_event(VaEvent::IntentEnd, true);
    f.on_event(VaEvent::Error, false);
    assert!(!f.should_continue(true, 10, false));
    f.on_event(VaEvent::IntentEnd, true); // поздний INTENT_END ошибку не отменяет
    assert!(!f.should_continue(true, 10, false));
    f.on_event(VaEvent::RunStart, false);
    f.on_event(VaEvent::IntentEnd, true);
    assert!(f.should_continue(true, 10, false));
}

fn run(f: &mut Followup, events: &[VaEvent]) {
    for &ev in events {
        f.on_event(ev, true);
    }
}

#[test]
fn followup_window_needs_ha_speech_events() {
    assert_eq!(Followup::default().window_ms(7), None);

    let mut f = Followup::default();
    run(
        &mut f,
        &[
            VaEvent::RunStart,
            VaEvent::SttStart,
            VaEvent::SttVadStart,
            VaEvent::IntentEnd,
        ],
    );
    let mut f = f.next_turn();
    run(&mut f, &[VaEvent::RunStart, VaEvent::SttStart]);
    assert_eq!(f.window_ms(7), Some(8_000));
    assert_eq!(f.window_ms(0), None);
    f.on_event(VaEvent::SttVadStart, false);
    assert_eq!(f.window_ms(7), None);
    assert!(!f.awaiting_speech());

    // Распознаватель со своим VAD: STT_VAD_START не было, окно не ограничивается.
    let mut f = Followup::default();
    run(
        &mut f,
        &[VaEvent::RunStart, VaEvent::SttStart, VaEvent::IntentEnd],
    );
    let mut f = f.next_turn();
    f.on_event(VaEvent::RunStart, false);
    assert_eq!(f.window_ms(7), None);
    assert!(f.awaiting_speech());
}

#[test]
fn followup_silence_skips_error_indication_only_before_speech() {
    assert!(!Followup::default().silent("stt-no-text-recognized"));
    let mut f = Followup::default().next_turn();
    f.on_event(VaEvent::RunStart, false);
    assert!(f.silent("stt-no-text-recognized"));
    assert!(!f.silent("stt-stream-failed"));
    f.on_event(VaEvent::SttVadStart, false);
    assert!(!f.silent("stt-no-text-recognized"));
}

#[test]
fn no_reply_requires_empty_stt_result_in_this_run() {
    for followup in [false, true] {
        for vad in [false, true] {
            let mut f = Followup::default();
            if followup {
                f = f.next_turn();
            }
            run(&mut f, &[VaEvent::RunStart, VaEvent::SttStart]);
            if vad {
                f.on_event(VaEvent::SttVadStart, false);
            }
            let mut without_error = f;
            without_error.on_event(VaEvent::RunEnd, false);
            assert!(!without_error.ended_without_text());

            f.on_event(VaEvent::Error, false);
            f.record_error("stt-no-text-recognized");
            f.on_event(VaEvent::RunEnd, false);
            assert!(f.ended_without_text());
            assert!(!f.next_turn().ended_without_text());

            let mut next_run = f;
            next_run.on_event(VaEvent::RunStart, false);
            assert!(!next_run.ended_without_text());

            f.on_event(VaEvent::Error, false);
            f.record_error("stt-stream-failed");
            f.on_event(VaEvent::RunEnd, false);
            assert!(!f.ended_without_text());
        }
    }
}

/// Новый каталог во временном каталоге системы; удаляется при drop.
struct TmpDir(std::path::PathBuf);

impl TmpDir {
    fn new() -> Self {
        static N: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
        let p = std::env::temp_dir().join(format!(
            "pulsar-wake-{}-{}",
            std::process::id(),
            N.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        Self(p)
    }

    fn model(&self, name: &str) {
        let d = self.0.join(name);
        std::fs::create_dir_all(&d).unwrap();
        for f in MODEL_FILES {
            std::fs::write(d.join(f), b"").unwrap();
        }
    }
}

impl Drop for TmpDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn strings(l: &[&str]) -> Vec<String> {
    l.iter().map(|s| (*s).to_owned()).collect()
}

#[test]
fn wake_word_id_format() {
    for id in ["alisa", "a", "x_1-2", "abcdefghijklmno"] {
        assert!(wake_word_id_ok(id), "{id}");
    }
    for id in [
        "",
        "abcdefghijklmnop",
        "Alisa",
        "a b",
        "../alisa",
        ".x",
        "ясмина",
    ] {
        assert!(!wake_word_id_ok(id), "{id}");
    }
}

#[test]
fn wake_word_names_lists_valid_models_alisa_first() {
    let t = TmpDir::new();
    for m in ["yandex", "alisa", "yasmina", "Bad Name"] {
        t.model(m);
    }
    std::fs::create_dir(t.0.join("empty")).unwrap();
    // Без flags.txt `spotter_conf_read` возвращает ошибку: каталог не модель.
    std::fs::create_dir(t.0.join("noflags")).unwrap();
    std::fs::write(t.0.join("noflags/acoustic_model.nnet"), b"").unwrap();
    std::fs::write(t.0.join("readme"), b"").unwrap();
    assert_eq!(
        wake_word_names(&t.0, "yasmina"),
        strings(&["alisa", "yandex", "yasmina"])
    );
    // Сохранённое слово без годной модели или с негодным id в список не попадает.
    assert_eq!(
        wake_word_names(&t.0, "noflags"),
        strings(&["alisa", "yandex", "yasmina"])
    );
    assert_eq!(
        wake_word_names(&t.0, "Bad Name"),
        strings(&["alisa", "yandex", "yasmina"])
    );

    let t = TmpDir::new();
    t.model("yasmina");
    t.model("yandex");
    assert_eq!(wake_word_names(&t.0, ""), strings(&["yandex", "yasmina"]));

    assert!(wake_word_names(&t.0.join("missing"), "alisa").is_empty());
}

#[test]
fn wake_word_names_keeps_the_saved_model_when_listing_fails() {
    let t = TmpDir::new();
    t.model("yasmina");
    let names = wake_word_names_from(
        &t.0,
        "yasmina",
        Err(std::io::ErrorKind::PermissionDenied.into()),
    );
    assert_eq!(names, strings(&["yasmina"]));
}

#[test]
fn wake_word_labels_preserve_legacy_ha_bindings() {
    assert_eq!(wake_word_phrase("alisa"), "Алиса");
    assert_eq!(wake_word_phrase("yandex"), "Яндекс");
    assert_eq!(wake_word_phrase("yasmina"), "Yasmina");
    assert_eq!(wake_word_phrase("other_word"), "other_word");
}

#[test]
fn initial_wake_word_never_replaces_a_saved_selection() {
    let all = strings(&["alisa", "yandex", "yasmina"]);
    for (saved, available, expected) in [
        (Some("yandex"), all.as_slice(), &["yandex"][..]),
        (Some("gone"), all.as_slice(), &["gone"][..]),
        (Some("yandex"), &[][..], &["yandex"][..]),
        (Some("../bad"), all.as_slice(), &[][..]),
        (None, all.as_slice(), &["alisa", "yandex", "yasmina"][..]),
        (None, &all[2..], &["yasmina"][..]),
    ] {
        assert_eq!(
            initial_wake_words(saved, available).collect::<Vec<_>>(),
            expected
        );
    }
}

#[test]
fn wake_switch_keeps_last_loaded_word_when_a_newer_selection_fails() {
    let mut w = WakeSwitch::default();
    let mut st = Settings::default();
    st.parse(b"wake_word=alisa\n");
    w.requested(ModelId(1), 10);
    // HA успел запросить другую модель до обработки успешной смены на «Яндекс».
    w.requested(ModelId(2), 11);
    assert_eq!(
        w.report(&mut st, Some(ModelId(1)), "yandex", true),
        (None, true)
    );
    assert_eq!(w.report(&mut st, None, "", false), (None, false));
    assert_eq!(
        w.report(&mut st, Some(ModelId(2)), "yandex", false),
        (Some(11), false)
    );

    let mut restarted = Settings::default();
    restarted.parse(st.serialize().as_bytes());
    assert!(restarted.has_wake_word);
    assert_eq!(restarted.wake_word, "yandex");
}

#[test]
fn wake_switch_remembers_first_model_restored_after_a_failed_switch() {
    let mut w = WakeSwitch::default();
    let mut st = Settings::default();
    assert_eq!(w.report(&mut st, None, "", false), (None, false));
    w.requested(ModelId(1), 10);
    assert_eq!(
        w.report(&mut st, Some(ModelId(1)), "yandex", false),
        (Some(10), true)
    );
    let mut restarted = Settings::default();
    restarted.parse(st.serialize().as_bytes());
    assert!(restarted.has_wake_word);
    assert_eq!(restarted.wake_word, "yandex");
}

#[test]
fn custom_phrase_label_matches_assist() {
    assert_ne!(local_phrase("алиса"), wake_word_phrase("alisa"));
    assert_ne!(local_phrase("яндекс"), wake_word_phrase("yandex"));
    assert_eq!(local_phrase("тайлер"), "Тайлер");
    assert_eq!(local_phrase("какая погода"), "Какая погода");
    assert_eq!(local_phrase("ёлочка"), "Ёлочка");
    assert_eq!(local_phrase(""), "");
}

#[test]
fn startup_fallback_only_for_local_detector() {
    let all = strings(&["alisa", "yandex"]);
    let local = Some("custom_wake");
    for (saved, models, id, expected) in [
        (
            local,
            all.as_slice(),
            local,
            &["custom_wake", "alisa", "yandex"][..],
        ),
        (local, &[][..], local, &["custom_wake", "alisa"][..]),
        (local, all.as_slice(), None, &["custom_wake"][..]),
        (None, all.as_slice(), local, &["alisa", "yandex"][..]),
        (Some(""), all.as_slice(), local, &[][..]),
        (Some("yandex"), all.as_slice(), local, &["yandex"][..]),
    ] {
        assert_eq!(
            startup_wake_words(saved, models, id).collect::<Vec<_>>(),
            expected
        );
    }
}

#[test]
fn arbiter_key_distinguishes_custom_phrases() {
    // Штатные модели — сам id, фраза не имеет значения.
    assert_eq!(arbiter_key("alisa", "Алиса"), "alisa");
    assert_eq!(arbiter_key("yandex", ""), "yandex");
    // Пустая/пробельная фраза — голый id.
    assert_eq!(arbiter_key("custom_wake", ""), "custom_wake");
    assert_eq!(arbiter_key("custom_wake", "  "), "custom_wake");
    // Две активные фразы различаются, регистр и пробелы не меняют ключ.
    let tyler = arbiter_key("custom_wake", "тайлер");
    let tyler_upper = arbiter_key("custom_wake", "  ТАЙЛЕР ");
    let tyanka = arbiter_key("custom_wake", "тянка");
    assert_eq!(tyler, tyler_upper);
    assert_ne!(tyler, tyanka);
    // Ключ помещается в WAKE_FIELD (15 байт) и не содержит пробелов.
    for key in [tyler, tyanka] {
        assert!(key.len() <= 15, "{key}");
        assert!(!key.contains(char::is_whitespace), "{key}");
    }
}
