//! Приватный ExecuteServiceRequest: не объявляется среди действий ESPHome.

use serde::Deserialize;

use super::{Proto, Server, msg};
use crate::proto::{Reader, WireType, Writer};
use crate::types::ApiEvent;

pub(super) const SPEAKER_SERVICE_KEY: u32 = 0x5053_5001;
const MAX_PAYLOAD: usize = 32 * 1024;
const MAX_CALLS: usize = 32;

// Сервер проверяет форму запроса, но оставляет разбор значений контроллеру.
#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
#[allow(dead_code)]
enum Op {
    Status {
        offset: usize,
    },
    Begin {
        name: String,
        session: String,
        replace_id: Option<String>,
        replace_revision: Option<u64>,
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
    Cancel,
    Rename,
    Forget,
    Export,
    Import,
    Drop,
    Current,
    QuestionOpen,
    QuestionCancel,
    VerifyOpen {
        token: String,
    },
    VerifyResult {
        token: String,
    },
}

fn argument(bytes: &[u8]) -> Option<&str> {
    let mut r = Reader::new(bytes);
    let f = r.next()?;
    if (f.num, f.wt) != (4, WireType::Len)
        || f.data.len() > MAX_PAYLOAD
        || r.next().is_some()
        || r.error()
    {
        return None;
    }
    std::str::from_utf8(f.data).ok()
}

fn envelope(mut r: Reader<'_>) -> Option<(u32, Option<&str>)> {
    let (mut key, mut arg, mut call_id, mut reply) = (false, None, None, false);
    let (mut seen, mut valid) = (0u8, true);
    while let Some(f) = r.next() {
        if !(1..=4).contains(&f.num) {
            valid = false;
            continue;
        }
        let bit = 1 << (f.num - 1);
        if seen & bit != 0 {
            // При двух идентификаторах запроса нельзя однозначно адресовать даже ошибку.
            if f.num == 3 {
                return None;
            }
            valid = false;
            continue;
        }
        seen |= bit;
        match (f.num, f.wt) {
            (1, WireType::Fixed32) => key = f.u32() == SPEAKER_SERVICE_KEY,
            (2, WireType::Len) => arg = argument(f.data),
            (3, WireType::Varint) => call_id = u32::try_from(f.v).ok().filter(|&v| v != 0),
            (4, WireType::Varint) => reply = f.v == 1,
            _ => valid = false,
        }
    }
    let call_id = call_id.filter(|_| reply)?;
    let arg = if key && valid && !r.error() {
        arg
    } else {
        None
    };
    Some((call_id, arg))
}

impl Server {
    pub(super) fn on_speaker_request(&mut self, id: u64, r: Reader<'_>) {
        let Some(owner) = self
            .voice_owner()
            .filter(|c| c.id == id && c.read_end.is_none() && !c.close_after_flush)
        else {
            return;
        };
        let Some((call_id, payload)) = envelope(r) else {
            return;
        };
        if owner.speaker_calls.iter().any(|&(call, _)| call == call_id) {
            return;
        }
        let result = (|| {
            // До установки ключа Noise может работать с общеизвестным нулевым PSK.
            if !self.key.has_key || owner.proto != Proto::Noise {
                return Err("encryption_required");
            }
            if !self.cfg.has_speaker_id {
                return Err("unsupported");
            }
            let payload = payload
                .filter(|s| s.trim_start().starts_with('{'))
                .ok_or("invalid")?;
            let op: Op = serde_json::from_str(payload).map_err(|_| "invalid")?;
            if let Op::Begin {
                replace_id,
                replace_revision,
                ..
            } = op
                && (replace_id.is_some() != replace_revision.is_some()
                    || replace_revision == Some(0))
            {
                return Err("invalid");
            }
            if owner.speaker_calls.len() >= MAX_CALLS {
                return Err("busy");
            }
            Ok(payload)
        })();
        match result {
            Ok(payload) => {
                let epoch = self.voice_epoch;
                if let Some(c) = self.client(id) {
                    c.speaker_calls.push((call_id, epoch));
                }
                self.emit(ApiEvent::SpeakerRequest {
                    client: id,
                    call_id,
                    encrypted: true,
                    payload: payload.to_owned(),
                });
            }
            Err(code) => self.send_speaker_response(id, call_id, Err(code)),
        }
    }

    pub(super) fn speaker_reply(&mut self, id: u64, call_id: u32, result: Result<Vec<u8>, String>) {
        let epoch = self.voice_epoch;
        let Some(c) = self.client(id) else { return };
        let Some(index) = c
            .speaker_calls
            .iter()
            .position(|&(call, _)| call == call_id)
        else {
            return;
        };
        let (_, requested_epoch) = c.speaker_calls.swap_remove(index);
        if requested_epoch != epoch || !c.voice || c.read_end.is_some() || c.close_after_flush {
            return;
        }
        let result = match result.as_deref() {
            Ok(data) if data.len() <= MAX_PAYLOAD => Ok(data),
            Err(code) => Err(match code.as_str() {
                "unsupported"
                | "busy"
                | "invalid"
                | "conflict"
                | "not_found"
                | "unavailable"
                | "encryption_required"
                | "storage"
                | "stale"
                | "cancelled" => code.as_str(),
                _ => "invalid",
            }),
            Ok(_) => Err("invalid"),
        };
        self.send_speaker_response(id, call_id, result);
    }

    pub(super) fn speaker_question_interrupted(&mut self, id: u64, token: &str) {
        if self.key.has_key
            && self.voice_owner().is_some_and(|c| {
                c.id == id
                    && c.proto == Proto::Noise
                    && c.read_end.is_none()
                    && !c.close_after_flush
            })
        {
            // call_id=0 зарезервирован для уведомления, а не ответа на запрос.
            // AnnounceFinished здесь мог бы завершить другое объявление HA.
            let message = format!("pulsar:speaker-question-cancelled:{token}");
            self.send_speaker_response(id, 0, Err(&message));
        }
    }

    fn send_speaker_response(&mut self, id: u64, call_id: u32, result: Result<&[u8], &str>) {
        let mut w = Writer::new();
        w.u32(1, call_id, false);
        match result {
            Ok(data) => {
                w.boolean(2, true, false);
                w.bytes(4, data, false);
            }
            Err(code) => w.str(3, code, false),
        }
        self.send_msg(id, msg::EXECUTE_SERVICE_RESP, &w);
    }
}
