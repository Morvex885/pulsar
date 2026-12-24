use super::*;
use crate::types::VaEvent;

fn start_speaker(
    supported: bool,
    key: Option<PathBuf>,
) -> (ApiHandle, UnboundedReceiver<ApiEvent>, u16) {
    let mut cfg = config(key);
    cfg.has_speaker_id = supported;
    let listener = bind(0).unwrap();
    let port = listener.port();
    let (h, events) = crate::spawn(identity(), cfg, listener);
    (h, events, port)
}

fn provisioned_key(dir: &TmpDir) -> PathBuf {
    let path = dir.path().join("api_key");
    std::fs::write(&path, format!("{KEY_B64}\n")).unwrap();
    path
}

async fn secured_peer(port: u16) -> Peer {
    Peer::noise(port, &crate::key::decode_psk(KEY_B64.as_bytes()).unwrap())
        .await
        .unwrap()
}

fn request(call: u32, payload: &[u8]) -> Writer {
    let mut arg = Writer::new();
    arg.bytes(4, payload, true);
    let mut w = Writer::new();
    w.fixed32(1, 0x5053_5001, false);
    w.msg(2, &arg);
    w.u32(3, call, false);
    w.boolean(4, true, false);
    w
}

async fn error(p: &mut Peer, call: u32, code: &str) {
    let reply = p.expect(131).await;
    assert_eq!(field(&reply, 1).unwrap().u32(), call);
    assert!(!field(&reply, 2).is_some_and(|f| f.boolean()));
    assert_eq!(field(&reply, 3).unwrap().data, code.as_bytes());
    assert!(field(&reply, 4).is_none());
}

async fn accepted(
    events: &mut UnboundedReceiver<ApiEvent>,
    call: u32,
    expected_payload: &[u8],
) -> u64 {
    let ApiEvent::SpeakerRequest {
        client,
        call_id,
        encrypted,
        payload,
    } = event(events).await
    else {
        panic!("expected speaker request");
    };
    assert_eq!(call_id, call);
    assert!(encrypted);
    assert_eq!(payload.as_bytes(), expected_payload);
    client
}

#[tokio::test]
async fn speaker_calls_follow_voice_events_and_replies_stay_with_the_owner_epoch() {
    local()
        .run_until(async {
            let dir = TmpDir::new("speaker-rpc-owner");
            let (h, mut rx, port) = start_speaker(true, Some(provisioned_key(&dir)));
            let mut a = secured_peer(port).await;
            let mut b = secured_peer(port).await;
            a.hello("Assist A").await;
            b.hello("Assist B").await;
            event(&mut rx).await;
            event(&mut rx).await;
            a.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));

            let payload = br#"{"op":"current","context":"one"}"#;
            let current = request(1, payload);
            b.send(42, &current).await;
            assert!(b.sync().await.is_empty());
            assert!(rx.try_recv().is_err());

            let mut intent = Writer::new();
            intent.u32(1, VaEvent::IntentStart.code(), false);
            a.send(msg::VA_EVENT_RESP, &intent).await;
            a.send(42, &current).await;
            assert!(matches!(
                event(&mut rx).await,
                ApiEvent::VoiceEvent {
                    event: VaEvent::IntentStart,
                    ..
                }
            ));
            let a_id = accepted(&mut rx, 1, payload).await;
            a.send(42, &current).await;
            assert!(a.sync().await.is_empty());
            assert!(rx.try_recv().is_err());
            let result =
                br#"{"context":"one","seq":2,"name":null,"profile_id":null,"revision":null}"#;
            h.speaker_reply(a_id, 1, Ok(result.to_vec()));
            let reply = a.expect(131).await;
            assert_eq!(field(&reply, 1).unwrap().u32(), 1);
            assert!(field(&reply, 2).unwrap().boolean());
            assert!(field(&reply, 3).is_none());
            assert_eq!(field(&reply, 4).unwrap().data, result);
            assert!(b.sync().await.is_empty());

            let open = br#"{"op":"sample_open","token":"t","session":"s","attempt":1}"#;
            let sample =
                br#"{"op":"sample_result","token":"t","session":"s","attempt":1,"accept":true}"#;
            let verify_open = br#"{"op":"verify_open","token":"fresh"}"#;
            let verify_result = br#"{"op":"verify_result","token":"fresh"}"#;
            let operations = [
                (2, open.as_slice()),
                (3, sample.as_slice()),
                (6, verify_open.as_slice()),
                (7, verify_result.as_slice()),
            ];
            for (call, payload) in operations {
                b.send(42, &request(call, payload)).await;
                assert!(b.sync().await.is_empty());
                assert!(rx.try_recv().is_err());
                a.send(42, &request(call, payload)).await;
                assert_eq!(accepted(&mut rx, call, payload).await, a_id);
            }
            b.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(false));
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            h.speaker_reply(a_id, 2, Ok(b"{}".to_vec()));
            h.speaker_reply(a_id, 7, Ok(b"{}".to_vec()));
            assert!(a.sync().await.is_empty());
            assert!(b.sync().await.is_empty());
            for (call, payload) in operations {
                b.send(42, &request(call, payload)).await;
                let b_id = accepted(&mut rx, call, payload).await;
                assert_ne!(b_id, a_id);
                h.speaker_reply(b_id, call, Ok(b"{}".to_vec()));
                let reply = b.expect(131).await;
                assert_eq!(field(&reply, 1).unwrap().u32(), call);
                assert!(field(&reply, 2).unwrap().boolean());
                assert_eq!(field(&reply, 4).unwrap().data, b"{}");
            }

            drop(b);
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(false));
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            h.speaker_reply(a_id, 3, Ok(b"{}".to_vec()));
            assert!(a.sync().await.is_empty());
            a.send(42, &request(4, payload)).await;
            assert_eq!(accepted(&mut rx, 4, payload).await, a_id);
            h.speaker_reply(a_id, 4, Err("stale".into()));
            error(&mut a, 4, "stale").await;
            a.send(42, &request(5, sample)).await;
            assert_eq!(accepted(&mut rx, 5, sample).await, a_id);
            h.speaker_reply(a_id, 5, Err("cancelled".into()));
            error(&mut a, 5, "cancelled").await;
        })
        .await;
}

#[tokio::test]
async fn speaker_question_marker_and_interruption_preserve_the_announcement_protocol() {
    local()
        .run_until(async {
            const TOKEN: &str = "0123456789abcdef0123456789abcdef";
            let dir = TmpDir::new("speaker-rpc-question");
            let (h, mut rx, port) = start_speaker(true, Some(provisioned_key(&dir)));
            let mut p = secured_peer(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));

            for (call, op) in [(1, "question_open"), (2, "question_cancel")] {
                let payload = format!(r#"{{"op":"{op}","token":"{TOKEN}"}}"#);
                p.send(42, &request(call, payload.as_bytes())).await;
                let id = accepted(&mut rx, call, payload.as_bytes()).await;
                h.speaker_reply(id, call, Ok(b"{}".to_vec()));
                assert!(field(&p.expect(131).await, 2).unwrap().boolean());
            }

            let payload = format!(r#"{{"op":"question_open","token":"{TOKEN}"}}"#);
            p.send(42, &request(3, payload.as_bytes())).await;
            let id = accepted(&mut rx, 3, payload.as_bytes()).await;
            h.speaker_reply(id, 3, Ok(b"{}".to_vec()));
            assert!(field(&p.expect(131).await, 2).unwrap().boolean());
            h.speaker_question_interrupted(id, TOKEN.into());
            h.voice_request_start("Алиса");
            let notice = p.expect(131).await;
            assert!(field(&notice, 1).is_none());
            assert_eq!(
                field(&notice, 3).unwrap().data,
                format!("pulsar:speaker-question-cancelled:{TOKEN}").as_bytes()
            );
            let run = p.expect(msg::VA_REQUEST).await;
            assert!(field(&run, 1).unwrap().boolean());

            let marker = format!("pulsar:speaker-question:{TOKEN}");
            for (text, start, question) in [
                ("Как вас зовут?", true, false),
                (marker.as_str(), false, false),
                (marker.as_str(), true, true),
            ] {
                let mut w = Writer::new();
                w.str(1, "http://x/prompt.ogg", false);
                w.str(2, text, false);
                w.boolean(4, start, false);
                p.send(msg::VA_ANNOUNCE_REQ, &w).await;
                let ApiEvent::Announce(mut req) = event(&mut rx).await else {
                    panic!("expected announcement");
                };
                assert_eq!(req.media_id, "http://x/prompt.ogg");
                assert_eq!(req.text, if question { "" } else { text });
                assert_eq!(req.question_token.as_deref(), question.then_some(TOKEN));
                if start {
                    req.route.voice.as_mut().unwrap().1 -= Duration::from_secs(61);
                    let run = h.voice_request_start_after(req.route);
                    let ack = p.expect(msg::VA_ANNOUNCE_FINISHED).await;
                    if question {
                        assert!(ack.is_empty());
                        assert_eq!(event(&mut rx).await, ApiEvent::VoiceStartFailed { run });
                    } else {
                        assert!(field(&ack, 1).unwrap().boolean());
                        let start = p.expect(msg::VA_REQUEST).await;
                        assert!(field(&start, 1).unwrap().boolean());
                    }
                }
            }
        })
        .await;
}

#[tokio::test]
async fn speaker_rpc_rejects_bad_envelopes_payloads_and_unsupported_stations() {
    local()
        .run_until(async {
            let dir = TmpDir::new("speaker-rpc-payloads");
            let key_path = provisioned_key(&dir);
            let (h, mut rx, port) = start_speaker(true, Some(key_path.clone()));
            let mut p = secured_peer(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            let status = br#"{"op":"status","offset":0}"#;

            p.send(42, &request(0, status)).await;
            let mut no_reply = Writer::new();
            no_reply.fixed32(1, 0x5053_5001, false);
            let mut arg = Writer::new();
            arg.bytes(4, status, true);
            no_reply.msg(2, &arg);
            no_reply.u32(3, 1, false);
            p.send(42, &no_reply).await;
            let mut duplicate = request(1, status);
            duplicate.u32(3, 2, false);
            p.send(42, &duplicate).await;
            assert!(p.sync().await.is_empty());
            assert!(rx.try_recv().is_err());

            let mut wrong_key_type = Writer::new();
            wrong_key_type.u32(1, 0x5053_5001, false);
            wrong_key_type.u32(3, 3, false);
            wrong_key_type.boolean(4, true, false);
            p.send(42, &wrong_key_type).await;
            error(&mut p, 3, "invalid").await;
            let mut duplicate_arg = request(4, status);
            duplicate_arg.msg(2, &Writer::new());
            p.send(42, &duplicate_arg).await;
            error(&mut p, 4, "invalid").await;

            let large = vec![b' '; 32 * 1024 + 1];
            for (call, invalid) in [
                (5, &b"\xff"[..]),
                (6, &br#"{"op":"nonexistent"}"#[..]),
                (7, &br#"["status"]"#[..]),
                (8, &br#"{"op":"status","op":"export"}"#[..]),
                (9, &large[..]),
                (10, &br#"{"op":"begin","name":"Anna"}"#[..]),
                (11, &br#"{"op":"begin","session":"s"}"#[..]),
                (12, &br#"{"op":"capture","session":"s","attempt":1}"#[..]),
                (
                    13,
                    &br#"{"op":"sample_open","session":"s","attempt":1}"#[..],
                ),
                (
                    14,
                    &br#"{"op":"sample_open","token":"t","session":"s","attempt":-1}"#[..],
                ),
                (
                    15,
                    &br#"{"op":"sample_result","token":"t","session":"s","attempt":1}"#[..],
                ),
                (
                    16,
                    &br#"{"op":"sample_result","token":"t","session":"s","attempt":1,"accept":1}"#
                        [..],
                ),
                (18, &br#"{"op":"verify_open"}"#[..]),
                (19, &br#"{"op":"verify_result","token":1}"#[..]),
                (20, &br#"{"op":"status"}"#[..]),
                (
                    21,
                    &br#"{"op":"begin","name":"Anna","session":"s","replace_id":"p"}"#[..],
                ),
                (
                    22,
                    &br#"{"op":"begin","name":"Anna","session":"s","replace_revision":1}"#[..],
                ),
                (
                    23,
                    &br#"{"op":"begin","name":"Anna","session":"s","replace_id":"p","replace_revision":0}"#[..],
                ),
                (
                    24,
                    &br#"{"op":"begin","name":"Anna","session":"s","replace_id":"p","replace_revision":true}"#[..],
                ),
            ] {
                p.send(42, &request(call, invalid)).await;
                error(&mut p, call, "invalid").await;
            }
            assert!(rx.try_recv().is_err());
            let begin = r#"{"op":"begin","name":"Мама","session":"s"}"#.as_bytes();
            p.send(42, &request(17, begin)).await;
            let client = accepted(&mut rx, 17, begin).await;
            h.speaker_reply(client, 17, Ok(large));
            error(&mut p, 17, "invalid").await;

            let replace = br#"{"op":"begin","name":"Anna","session":"s","replace_id":"p","replace_revision":1}"#;
            p.send(42, &request(25, replace)).await;
            assert_eq!(accepted(&mut rx, 25, replace).await, client);

            let (_h, mut rx, port) = start_speaker(false, Some(key_path));
            let mut p = secured_peer(port).await;
            p.hello("HA").await;
            event(&mut rx).await;
            p.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            p.send(42, &request(1, status)).await;
            error(&mut p, 1, "unsupported").await;
            assert!(rx.try_recv().is_err());
        })
        .await;
}

#[tokio::test]
async fn speaker_rpc_requires_a_provisioned_noise_key() {
    local()
        .run_until(async {
            let export = br#"{"op":"export","id":"example","revision":1}"#;
            let import = br#"{"op":"import","embedding":[0.25,0.75]}"#;
            let status = br#"{"op":"status","offset":0}"#;
            let forget = br#"{"op":"forget","id":"example","revision":1}"#;
            let dir = TmpDir::new("speaker-rpc");
            let key_path = dir.path().join("api_key");
            let (_h, mut rx, port) = start_speaker(true, Some(key_path.clone()));
            let mut plain = Peer::connect(port).await;
            let mut provisioning = Peer::noise(port, &[0; 32]).await.unwrap();
            for (p, name) in [(&mut plain, "plain"), (&mut provisioning, "provisioning")] {
                p.hello(name).await;
                event(&mut rx).await;
                p.subscribe_voice(true).await;
                p.sync().await;
                while rx.try_recv().is_ok() {}
                for (call, payload) in [
                    (1, export.as_slice()),
                    (2, import.as_slice()),
                    (3, status.as_slice()),
                    (4, forget.as_slice()),
                ] {
                    p.send(42, &request(call, payload)).await;
                    error(p, call, "encryption_required").await;
                }
                assert!(rx.try_recv().is_err());
                assert!(p.sync().await.is_empty());
            }

            let (h, mut rx, port) = start_speaker(true, Some(provisioned_key(&dir)));
            let mut secured = secured_peer(port).await;
            secured.hello("HA").await;
            event(&mut rx).await;
            secured.subscribe_voice(true).await;
            assert_eq!(event(&mut rx).await, ApiEvent::VoiceSubscribed(true));
            secured.send(42, &request(1, export)).await;
            let client = accepted(&mut rx, 1, export).await;
            let vector = br#"{"embedding":[0.25,0.75]}"#;
            h.speaker_reply(client, 1, Ok(vector.to_vec()));
            let reply = secured.expect(131).await;
            assert!(field(&reply, 2).unwrap().boolean());
            assert_eq!(field(&reply, 4).unwrap().data, vector);
            secured.send(42, &request(2, import)).await;
            assert_eq!(accepted(&mut rx, 2, import).await, client);
            secured.send(42, &request(3, status)).await;
            assert_eq!(accepted(&mut rx, 3, status).await, client);
            secured.send(42, &request(4, forget)).await;
            assert_eq!(accepted(&mut rx, 4, forget).await, client);
        })
        .await;
}
