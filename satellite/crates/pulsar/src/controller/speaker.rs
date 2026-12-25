//! Только контроллер знает границы принятого run, владельца Assist и завершение звуков.
use super::{Controller, Phase, SOUNDS, SPEAKER_UNKNOWN, Tk, logic};
use pulsar_audio::speaker::{
    self, ENROLL_EXPIRE_MS, EnrollNote as Note, EnrollSound, EnrollView, Match, Operation,
    SpeakerEvent, Ticket,
};
use pulsar_core::now_ms;
use pulsar_esphome::{TextSensorId, VaEvent};
use pulsar_media::{Channel, PlayId, PlayState};
use serde_json::{Value, json};
use std::time::{Duration, Instant};

use super::voice::QuestionKind;

const VERIFY_WAIT_MS: u64 = 2500;

// Конец аудиопотока не означает согласия на сохранение: «Стоп» может прийти
// после STT_VAD_END. Даже после RUN_END ждём решения для этого вопроса.
struct SampleRun {
    generation: u64,
    attempt: u64,
    token: String,
    dialog: u64,
    seq: u64,
    stt: Option<bool>,
    run_ended: bool,
    decision: Option<bool>,
}

#[derive(Default)]
pub(super) struct Identity {
    seq: u64,
    ended: bool,
    text: bool,
    intent: bool,
    published: bool,
    result: Option<Option<Match>>,
    context: Option<String>,
    pending: Vec<Ticket>,
}
impl Identity {
    fn bind(&mut self, context: String) -> bool {
        if self.seq == 0 || !self.text || !self.intent || context.is_empty() || context.len() > 128
        {
            return false;
        }
        if let Some(old) = &self.context {
            return old == &context;
        }
        self.context = Some(context);
        true
    }
    fn accept(&mut self, seq: u64, found: Option<Match>) -> bool {
        if self.seq == 0 || self.seq != seq || self.result.is_some() {
            return false;
        }
        self.result = Some(found);
        true
    }
    fn publish(&mut self) -> Option<&str> {
        if self.published || !self.text {
            return None;
        }
        let m = self.result.as_ref()?.as_ref()?;
        self.published = true;
        Some(&m.name)
    }
    fn response(&self) -> Value {
        let mut response = match_response(self.seq, self.result.as_ref().and_then(Option::as_ref));
        response["context"] = json!(self.context);
        response
    }
}

fn match_response(seq: u64, found: Option<&Match>) -> Value {
    json!({
        "seq": seq, "profile_id": found.map(|m| &m.id), "name": found.map(|m| &m.name),
        "revision": found.map(|m| m.revision)
    })
}

// Результат воркера и запрос HA могут прийти с любой стороны от RUN_END.
// Этот захват не участвует в обычном current и не обновляет датчик Speaker.
pub(super) struct Verification {
    client: u64,
    token: String,
    dialog: u64,
    seq: u64,
    text: bool,
    run_ended: bool,
    result: Option<Option<Match>>,
    pending: Option<Ticket>,
    deadline: Option<Instant>,
}

impl Verification {
    fn owns(&self, client: u64, token: &str) -> bool {
        self.client == client && self.token == token
    }

    fn expired(&self, now: Instant) -> bool {
        self.deadline.is_some_and(|until| now >= until)
    }

    fn request(&mut self, ticket: Ticket, token: &str, now: Instant) -> Result<(), &'static str> {
        if !self.owns(ticket.client, token) || self.pending.is_some() || self.expired(now) {
            return Err("stale");
        }
        self.pending = Some(ticket);
        Ok(())
    }

    fn accept_text(&mut self, dialog: u64) -> bool {
        if dialog != self.dialog || self.text {
            return false;
        }
        self.text = true;
        true
    }

    fn run_end(&mut self, dialog: u64) {
        if dialog == self.dialog && self.text {
            self.run_ended = true;
        }
    }

    fn accept(&mut self, seq: u64, found: Option<Match>) -> bool {
        if self.seq != seq || !self.text || self.result.is_some() {
            return false;
        }
        self.result = Some(found);
        true
    }

    fn take_ready(&mut self, now: Instant) -> Option<(Ticket, Value)> {
        if !self.run_ended || self.expired(now) {
            return None;
        }
        let found = self.result.as_ref()?.as_ref();
        let ticket = self.pending.take()?;
        let mut response = match_response(self.seq, found);
        response["token"] = json!(self.token);
        Some((ticket, response))
    }
}

#[derive(Default)]
pub(super) struct Session {
    id: String,
    generation: u64,
    attempt: u64,
    owner: u64,
    ready: bool,
    sample: Option<SampleRun>,
    feedback: Option<(PlayId, EnrollView)>,
}
impl Session {
    fn owns(&self, client: u64, id: &str) -> bool {
        self.owner == client && !id.is_empty() && self.id == id
    }
    fn accepts(&self, client: u64, id: &str, attempt: u64) -> bool {
        self.owns(client, id) && self.ready && self.attempt == attempt
    }
    fn decide(
        &mut self,
        client: u64,
        id: &str,
        attempt: u64,
        token: &str,
        accept: bool,
    ) -> Result<(), &'static str> {
        if !self.owns(client, id) || self.attempt != attempt {
            return Err("stale");
        }
        let sample = self.sample.as_mut().ok_or("stale")?;
        if sample.generation != self.generation
            || sample.attempt != attempt
            || sample.token != token
            || sample.decision.is_some()
            || (accept && sample.stt != Some(true))
        {
            return Err("stale");
        }
        sample.decision = Some(accept);
        Ok(())
    }
    fn take_finished(&mut self) -> Option<(u64, bool)> {
        let sample = self.sample.as_ref()?;
        if !sample.run_ended {
            return None;
        }
        let (accept, text) = (sample.decision?, sample.stt?);
        let sample = self.sample.take()?;
        Some((sample.seq, accept && text))
    }
    fn finish_feedback(&mut self, id: PlayId, played: bool) -> Option<Result<EnrollView, ()>> {
        if self.feedback.as_ref()?.0 != id {
            return None;
        }
        self.feedback.take().map(|(_, view)| {
            // Ошибка последнего сигнала не отменяет уже сохранённый профиль.
            if !played && view.active.is_some() {
                Err(())
            } else {
                Ok(view)
            }
        })
    }
}

impl Controller {
    fn reply(&self, t: Ticket, result: Result<Value, &str>) {
        self.api.speaker_reply(
            t.client,
            t.call_id,
            result
                .and_then(|v| serde_json::to_vec(&v).map_err(|_| "invalid"))
                .map_err(str::to_owned),
        );
    }
    pub(super) fn speaker_begin(&mut self, preroll: &[i16]) {
        if let Some(s) = &mut self.speaker {
            self.identity.seq = s.begin(None);
            s.audio(&preroll[preroll.len().saturating_sub(9600)..]);
        }
    }
    pub(super) fn start_verification(&mut self, client: u64, token: String, dialog: u64) -> bool {
        let Some(s) = &mut self.speaker else {
            return false;
        };
        self.mic.reset_voice();
        self.speaker_resume_ms = now_ms() + 100;
        self.verification = Some(Verification {
            client,
            token,
            dialog,
            seq: s.begin_verification(),
            text: false,
            run_ended: false,
            result: None,
            pending: None,
            deadline: None,
        });
        true
    }
    pub(super) fn verification_owns(&self, client: u64, token: &str) -> bool {
        self.verification
            .as_ref()
            .is_some_and(|v| v.owns(client, token))
    }
    pub(super) fn drop_verification(&mut self) {
        let Some(v) = self.verification.take() else {
            return;
        };
        self.timers.cancel(Tk::SpeakerVerify);
        if let Some(s) = &mut self.speaker {
            s.abort();
        }
        if let Some(ticket) = v.pending {
            self.reply(ticket, Err("stale"));
        }
    }
    pub(super) fn drop_unfinished_verification(&mut self) {
        if self.verification.as_ref().is_some_and(|v| !v.run_ended) {
            self.drop_verification();
        }
    }
    fn arm_verification_timeout(&mut self) {
        if let Some(v) = &mut self.verification
            && v.deadline.is_none()
        {
            v.deadline = Some(Instant::now() + Duration::from_millis(VERIFY_WAIT_MS));
            self.timers.set(Tk::SpeakerVerify, VERIFY_WAIT_MS);
        }
    }
    pub(super) fn verification_stt(&mut self) -> bool {
        let Some(v) = &mut self.verification else {
            return false;
        };
        if !self.run.run_active || !v.accept_text(self.dialog) {
            return false;
        }
        let Some(s) = &mut self.speaker else {
            return false;
        };
        s.end();
        self.arm_verification_timeout();
        true
    }
    pub(super) fn verification_run_end(&mut self) {
        if let Some(v) = &mut self.verification {
            v.run_end(self.dialog);
        }
        self.finish_interaction();
        self.try_finish_verification();
    }
    fn try_finish_verification(&mut self) {
        let now = Instant::now();
        let Some(v) = &mut self.verification else {
            return;
        };
        if v.expired(now) {
            return self.cancel_verification();
        }
        if let Some((ticket, response)) = v.take_ready(now) {
            self.verification = None;
            self.timers.cancel(Tk::SpeakerVerify);
            self.reply(ticket, Ok(response));
        }
    }
    pub(super) fn speaker_hears(&self) -> bool {
        self.speaker_hold.is_none() && now_ms() >= self.speaker_resume_ms
    }
    fn finish_current(&mut self, stale: bool) {
        self.timers.cancel(Tk::SpeakerCurrent);
        for t in std::mem::take(&mut self.identity.pending) {
            self.reply(
                t,
                if stale {
                    Err("stale")
                } else {
                    Ok(self.identity.response())
                },
            );
        }
    }
    pub(super) fn current_timeout(&mut self) {
        self.finish_current(false);
    }
    pub(super) fn identity_reset(&mut self, clear: bool) {
        self.finish_current(true);
        if let Some(s) = &mut self.speaker {
            if self.identity.seq != 0 {
                s.abort();
            }
            if clear {
                self.api
                    .publish_text_sensor(TextSensorId::Speaker, SPEAKER_UNKNOWN);
            }
        }
        self.identity = Identity::default();
    }
    fn publish_identity(&mut self) {
        if let Some(name) = self.identity.publish() {
            self.api.publish_text_sensor(TextSensorId::Speaker, name);
        }
        if self.identity.result.is_some() {
            self.finish_current(false);
        }
    }
    pub(super) fn identity_event(&mut self, ev: VaEvent, text: &str) {
        if self.identity.seq == 0 {
            return;
        }
        let Some(s) = &mut self.speaker else {
            return;
        };
        match ev {
            VaEvent::SttVadStart if !self.identity.ended => s.speech_start(),
            VaEvent::SttVadEnd | VaEvent::SttEnd => {
                if !self.identity.ended {
                    s.end();
                    self.identity.ended = true;
                }
                if ev == VaEvent::SttEnd {
                    if text.trim().is_empty() || logic::stt_stop(text) {
                        return self.identity_reset(true);
                    }
                    self.identity.text = true;
                    self.publish_identity();
                }
            }
            VaEvent::IntentStart => self.identity.intent = true,
            VaEvent::IntentEnd => {
                self.identity.intent = false;
                self.finish_current(true);
            }
            VaEvent::Error => self.identity_reset(true),
            VaEvent::RunEnd => self.identity_reset(false),
            _ => {}
        }
    }
    pub(super) fn speaker_request(&mut self, t: Ticket, payload: &str) {
        let Ok(op) = serde_json::from_str::<Operation>(payload) else {
            return self.reply(t, Err("invalid"));
        };
        if self.speaker.is_none() && !matches!(&op, Operation::QuestionCancel { .. }) {
            return self.reply(t, Err("unavailable"));
        }
        match op {
            Operation::QuestionOpen { token } => {
                let result = self
                    .open_question(t.client, token, QuestionKind::Plain)
                    .map(|()| json!({}));
                self.reply(t, result);
            }
            Operation::VerifyOpen { token } => {
                let result = self
                    .open_question(t.client, token, QuestionKind::Verification)
                    .map(|()| json!({}));
                self.reply(t, result);
            }
            Operation::VerifyResult { token } => {
                let result = self
                    .verification
                    .as_mut()
                    .ok_or("stale")
                    .and_then(|v| v.request(t, &token, Instant::now()));
                if let Err(e) = result {
                    return self.reply(t, Err(e));
                }
                self.arm_verification_timeout();
                self.try_finish_verification();
            }
            Operation::QuestionCancel { token } => {
                let result = self.cancel_question(t.client, &token).map(|()| json!({}));
                self.reply(t, result);
            }
            Operation::Current { context } => {
                if !self.identity.bind(context) {
                    return self.reply(t, Err("stale"));
                }
                if self.identity.result.is_some() {
                    return self.reply(t, Ok(self.identity.response()));
                }
                if self.identity.pending.is_empty() {
                    self.timers.set(Tk::SpeakerCurrent, 400);
                }
                self.identity.pending.push(t);
            }
            Operation::Begin {
                name,
                replace_id,
                replace_revision,
                session,
            } => {
                let replace = match (replace_id, replace_revision) {
                    (None, None) => None,
                    (Some(id), Some(revision)) if revision > 0 => Some((id, revision)),
                    _ => return self.reply(t, Err("invalid")),
                };
                self.begin_enrollment(t, name, replace, session);
            }
            Operation::Cancel { session } => {
                if !self.recording.owns(t.client, &session) || !self.try_cancel_enrollment(false) {
                    return self.reply(t, Err("stale"));
                }
                self.reply(t, Ok(json!({})));
            }
            Operation::SampleOpen {
                session,
                attempt,
                token,
            } => {
                if !self.enroll_active || !self.recording.accepts(t.client, &session, attempt) {
                    return self.reply(t, Err("stale"));
                }
                let sample = QuestionKind::Sample(self.recording.generation, attempt);
                if let Err(e) = self.open_question(t.client, token, sample) {
                    return self.reply(t, Err(e));
                }
                self.recording.ready = false;
                self.reply(t, Ok(json!({})));
            }
            Operation::SampleResult {
                session,
                attempt,
                token,
                accept,
            } => {
                if let Err(e) = self
                    .recording
                    .decide(t.client, &session, attempt, &token, accept)
                {
                    return self.reply(t, Err(e));
                }
                self.try_finish_sample();
                self.reply(t, Ok(json!({})));
            }
            _ => {
                if !matches!(&op, Operation::Status { .. } | Operation::Export { .. }) {
                    // Воркер может сохранить изменение до доставки его события Gallery.
                    self.cancel_verification();
                }
                if let Some(s) = &self.speaker {
                    s.request(t, op);
                }
            }
        }
    }
    fn begin_enrollment(
        &mut self,
        t: Ticket,
        name: String,
        replace: Option<(String, u64)>,
        session: String,
    ) {
        if self.enroll_active
            || self.question_busy()
            || self.phase != Phase::Idle
            || self.mic_muted()
            || self.st.muted
            || self.timer_ringing
            || self.announcing
            || self.arbitrating
        {
            return self.reply(t, Err("busy"));
        }
        self.cancel_verification();
        let Some(s) = &mut self.speaker else {
            return;
        };
        match s.enroll(t, name, replace, session) {
            Ok((id, generation)) => {
                self.recording = Session {
                    id,
                    generation,
                    owner: t.client,
                    attempt: 1,
                    ..Session::default()
                };
                self.enroll_active = true;
                self.enroll_view = None;
                self.timers.set(Tk::EnrollExpire, ENROLL_EXPIRE_MS);
                self.update_duck();
            }
            Err(e) => self.reply(t, Err(e)),
        }
    }
    pub(super) fn enroll_wake(&mut self, level_db: f32) {
        // Даже не открывая образец, занимаем этот wake: соседям не нужна учебная фраза.
        self.cancel_arbitration();
        if self.arbitration_on() {
            self.arbiter.claim(
                &logic::arbiter_key(&self.active_wake_word, ""),
                level_db,
                true,
                false,
            );
        }
    }
    pub(super) fn start_sample(
        &mut self,
        generation: u64,
        attempt: u64,
        token: String,
        dialog: u64,
    ) -> bool {
        if !self.enroll_active
            || self.recording.generation != generation
            || self.recording.attempt != attempt
            || self.recording.ready
            || self.sample_pending()
        {
            return false;
        }
        let Some(s) = &mut self.speaker else {
            return false;
        };
        self.mic.reset_voice();
        self.speaker_resume_ms = now_ms() + 100;
        self.recording.sample = Some(SampleRun {
            generation,
            attempt,
            token,
            dialog,
            seq: s.begin(Some((generation, attempt))),
            stt: None,
            run_ended: false,
            decision: None,
        });
        true
    }
    pub(super) fn sample_pending(&self) -> bool {
        self.recording.sample.is_some()
    }
    pub(super) fn sample_cancel_token(&self, client: u64, token: &str) -> bool {
        self.recording.owner == client
            && self
                .recording
                .sample
                .as_ref()
                .is_some_and(|s| s.token == token)
    }
    pub(super) fn sample_stt(&mut self, valid: bool) {
        if let Some(s) = &mut self.recording.sample
            && s.dialog == self.dialog
            && !s.run_ended
        {
            s.stt = Some(valid);
        }
    }
    pub(super) fn sample_run_end(&mut self) -> bool {
        let Some(s) = &mut self.recording.sample else {
            return false;
        };
        if s.dialog != self.dialog || s.stt.is_none() {
            self.cancel_enrollment(false);
            return false;
        }
        s.run_ended = true;
        self.try_finish_sample();
        true
    }
    fn try_finish_sample(&mut self) {
        if let Some((seq, accept)) = self.recording.take_finished()
            && let Some(s) = &mut self.speaker
        {
            s.finish_sample(seq, accept);
        }
    }
    fn note(&mut self, note: Note) {
        self.enroll_view = Some(EnrollView {
            active: None,
            note,
            sound: None,
        });
    }
    pub(super) fn cancel_enrollment(&mut self, expired: bool) {
        self.try_cancel_enrollment(expired);
    }
    fn try_cancel_enrollment(&mut self, expired: bool) -> bool {
        if !self.enroll_active
            || !self
                .speaker
                .as_mut()
                .is_some_and(|s| s.cancel(self.recording.generation))
        {
            return false;
        }
        drop(self.stop_enrollment());
        self.note(if expired {
            Note::Expired
        } else {
            Note::Cancelled
        });
        true
    }
    fn stop_enrollment(&mut self) -> Option<EnrollView> {
        // Кнопка или RPC могут обогнать Wake и звук отменённого образца.
        if self.sample_pending() {
            self.mic.reset_voice();
        }
        self.enroll_active = false;
        self.recording.ready = false;
        self.timers.cancel(Tk::EnrollExpire);
        self.recording.sample = None;
        self.stop_recording_question();
        let feedback = self.recording.feedback.take();
        if let Some((id, _)) = &feedback {
            self.player.stop_announce(*id);
        }
        self.update_duck();
        feedback.map(|(_, view)| view)
    }
    pub(super) fn speaker_sound_done(&mut self, id: PlayId, ok: bool) {
        if self.speaker_hold == Some(id) {
            self.speaker_hold = None;
            self.speaker_resume_ms = now_ms() + 100;
        }
        if let Some(result) = self.recording.finish_feedback(id, ok) {
            let Ok(view) = result else {
                return self.cancel_enrollment(false);
            };
            self.finish_attempt(view);
        }
    }
    fn finish_attempt(&mut self, view: EnrollView) {
        self.recording.attempt += 1;
        self.enroll_active = view.active.is_some();
        self.recording.ready = self.enroll_active;
        if !self.enroll_active {
            self.timers.cancel(Tk::EnrollExpire);
        }
        self.enroll_view = Some(view);
        self.update_duck();
    }
    fn progress(&self) -> u32 {
        self.enroll_view.as_ref().map_or(0, |v| {
            if matches!(v.note, Note::Saved(_)) {
                5
            } else {
                v.active.as_ref().map_or(0, |(_, n)| *n)
            }
        })
    }
    fn enrollment(&self) -> Value {
        if self.recording.id.is_empty() {
            return Value::Null;
        }
        let note = match self.enroll_view.as_ref().map(|v| &v.note) {
            Some(Note::Saved(_)) => "saved",
            Some(Note::Cancelled) => "cancelled",
            Some(Note::Expired) => "expired",
            Some(Note::SaveFailed) => "storage",
            Some(Note::TooShort) => "too_short",
            Some(Note::Rejected) => "rejected",
            Some(Note::Restarted) => "restarted",
            Some(Note::Similar) => "similar",
            Some(Note::Limit) => "limit",
            _ => "",
        };
        let prompt = self
            .enroll_view
            .as_ref()
            .map(|view| speaker::prompt(view, logic::wake_word_phrase(&self.active_wake_word)));
        json!({
            "session": self.recording.id, "attempt": self.recording.attempt,
            "done": self.progress(), "ready": self.recording.ready, "note": note,
            "active": self.enroll_active, "prompt": prompt
        })
    }
    pub(super) fn speaker_lost(&mut self) {
        self.cancel_verification();
        self.identity_reset(true);
        if !self.try_cancel_enrollment(false) && self.enroll_active {
            // Потеря рабочего потока не отменяет уже завершённое сохранение.
            self.enroll_view = self.stop_enrollment().filter(|view| view.active.is_none());
        }
        self.rx.speaker = None;
        self.speaker = None;
    }
    pub(super) fn on_speaker(&mut self, event: SpeakerEvent) {
        match event {
            SpeakerEvent::Identified { seq, found } => {
                if let Some(v) = &mut self.verification
                    && v.seq == seq
                {
                    if v.accept(seq, found) {
                        self.try_finish_verification();
                    }
                } else if self.identity.accept(seq, found) {
                    self.publish_identity();
                }
            }
            SpeakerEvent::VerificationOverflow { seq } => {
                if self.verification.as_ref().is_some_and(|v| v.seq == seq) {
                    self.cancel_verification();
                }
            }
            SpeakerEvent::Gallery => {
                self.cancel_verification();
                self.identity_reset(true);
            }
            SpeakerEvent::Reply(t, mut result) => {
                if let Ok(data) = &mut result
                    && data.get("profiles").is_some()
                {
                    data["encrypted"] = t.encrypted.into();
                    data["enrollment"] = self.enrollment();
                }
                self.reply(t, result);
            }
            SpeakerEvent::Started {
                ticket,
                generation,
                result,
            } => {
                if generation != self.recording.generation || !self.enroll_active {
                    return self.reply(ticket, Err("stale"));
                }
                match result {
                    Ok(view) => {
                        self.recording.ready = true;
                        self.enroll_view = Some(view);
                        self.reply(ticket, Ok(json!({"session":self.recording.id})));
                    }
                    Err(e) => {
                        self.stop_enrollment();
                        self.recording = Session::default();
                        self.reply(ticket, Err(e));
                    }
                }
            }
            SpeakerEvent::SampleOverflow {
                generation,
                attempt,
            } => {
                if self.recording.generation == generation && self.recording.attempt == attempt {
                    self.cancel_enrollment(false);
                }
            }
            SpeakerEvent::Sample {
                generation,
                attempt,
                view,
            } => {
                if !self.enroll_active
                    || generation != self.recording.generation
                    || attempt != self.recording.attempt
                {
                    return;
                }
                if view.active.is_none() {
                    // После фиксации записи отмена уже не сработает, но за
                    // это время канал могло занять новое объявление.
                    if self.announcing
                        || self.timer_ringing
                        || self.phase != Phase::Idle
                        || self.player.state(Channel::Announce) != PlayState::Idle
                    {
                        return self.finish_attempt(view);
                    }
                    self.timers.cancel(Tk::EnrollExpire);
                } else if view.note != Note::TooShort {
                    self.timers.set(Tk::EnrollExpire, ENROLL_EXPIRE_MS);
                }
                let one = |name: &str| format!("{SOUNDS}{name}");
                let paths = match view.sound {
                    Some(EnrollSound::Accepted) => vec![one(self.model.volume_sound)],
                    Some(EnrollSound::Saved) => {
                        vec![one(self.model.volume_sound), one(self.model.volume_sound)]
                    }
                    _ => vec![one(self.model.cancel_sound)],
                };
                let id = self.player.play(Channel::Announce, paths);
                self.recording.feedback = Some((id, view));
                self.update_duck();
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn final_only_same_run_and_context() {
        for text_first in [true, false] {
            let mut i = Identity {
                seq: 2,
                text: text_first,
                ..Identity::default()
            };
            assert!(!i.bind("ctx".into()));
            assert!(i.publish().is_none());
            let m = Match {
                id: "1".into(),
                name: "Eva".into(),
                revision: 3,
            };
            assert!(!i.accept(1, Some(m.clone())));
            assert!(i.accept(2, Some(m)));
            if !text_first {
                assert!(i.publish().is_none());
                i.text = true;
            }
            assert_eq!(i.publish(), Some("Eva"));
            assert!(i.publish().is_none());
            i.intent = true;
            assert!(i.bind("ctx".into()));
            assert_eq!(
                i.response(),
                json!({"seq": 2, "context": "ctx", "profile_id": "1", "name": "Eva", "revision": 3})
            );
            assert!(!i.bind("other".into()));
            i.intent = false;
            assert!(!i.bind("ctx".into()));
            assert!(!Identity::default().accept(2, None));
        }
    }

    fn verification() -> Verification {
        Verification {
            client: 5,
            token: "confirm".into(),
            dialog: 10,
            seq: 41,
            text: false,
            run_ended: false,
            result: None,
            pending: None,
            deadline: None,
        }
    }

    const VERIFY_TICKET: Ticket = Ticket {
        client: 5,
        call_id: 2,
        encrypted: true,
    };

    #[test]
    fn verification_reply_waits_for_all_three_inputs_in_any_order() {
        let now = Instant::now();
        for order in [
            [0, 1, 2],
            [0, 2, 1],
            [1, 0, 2],
            [1, 2, 0],
            [2, 0, 1],
            [2, 1, 0],
        ] {
            let mut proof = verification();
            assert!(!proof.accept(41, None));
            assert!(!proof.accept_text(9));
            assert!(proof.accept_text(10));
            for (step, event) in order.into_iter().enumerate() {
                match event {
                    0 => {
                        assert_eq!(proof.request(VERIFY_TICKET, "old", now), Err("stale"));
                        let other = Ticket {
                            client: 6,
                            ..VERIFY_TICKET
                        };
                        assert_eq!(proof.request(other, "confirm", now), Err("stale"));
                        assert_eq!(proof.request(VERIFY_TICKET, "confirm", now), Ok(()));
                        assert_eq!(proof.request(VERIFY_TICKET, "confirm", now), Err("stale"));
                    }
                    1 => {
                        proof.run_end(9);
                        assert!(proof.take_ready(now).is_none());
                        proof.run_end(10);
                    }
                    _ => {
                        assert!(!proof.accept(40, None));
                        assert!(proof.accept(
                            41,
                            Some(Match {
                                id: "profile".into(),
                                name: "Eva".into(),
                                revision: 9,
                            })
                        ));
                        assert!(!proof.accept(41, None));
                    }
                }
                let reply = proof.take_ready(now);
                if step == 2 {
                    let (ticket, data) = reply.unwrap();
                    assert_eq!(ticket.call_id, VERIFY_TICKET.call_id);
                    assert_eq!(
                        data,
                        json!({
                            "token": "confirm", "seq": 41, "profile_id": "profile",
                            "name": "Eva", "revision": 9
                        })
                    );
                } else {
                    assert!(reply.is_none());
                }
            }
            assert!(proof.take_ready(now).is_none());
        }
    }

    #[test]
    fn verification_unknown_requires_clean_stt_and_expires() {
        let now = Instant::now();
        let mut empty = verification();
        assert_eq!(empty.request(VERIFY_TICKET, "confirm", now), Ok(()));
        empty.run_end(10);
        assert!(!empty.accept(41, None));
        assert!(empty.take_ready(now).is_none());

        for expired in [false, true] {
            let mut proof = verification();
            assert_eq!(proof.request(VERIFY_TICKET, "confirm", now), Ok(()));
            assert!(proof.accept_text(10));
            assert!(proof.accept(41, None));
            assert!(proof.take_ready(now).is_none());
            proof.run_end(10);
            let until = now + Duration::from_millis(VERIFY_WAIT_MS);
            proof.deadline = Some(until);
            if expired {
                assert!(proof.take_ready(until).is_none());
            } else {
                let (_, data) = proof.take_ready(now).unwrap();
                assert_eq!(
                    data,
                    json!({
                        "token": "confirm", "seq": 41, "profile_id": null, "name": null, "revision": null
                    })
                );
            }
        }
    }

    #[test]
    fn attempt_is_single_use_and_belongs_to_owner() {
        let mut s = Session {
            owner: 5,
            ready: true,
            id: "a".into(),
            attempt: 2,
            ..Session::default()
        };
        assert!(!s.owns(6, "a"));
        assert!(!s.owns(5, "b"));
        assert!(!s.accepts(5, "a", 1));
        assert!(!s.accepts(6, "a", 2));
        assert!(s.accepts(5, "a", 2));
        s.ready = false;
        assert!(!s.accepts(5, "a", 2));
        assert!(s.owns(5, "a"));
    }

    fn fifth() -> Session {
        Session {
            id: "profile-session".into(),
            owner: 5,
            generation: 7,
            attempt: 6,
            sample: Some(SampleRun {
                generation: 7,
                attempt: 6,
                dialog: 10,
                seq: 41,
                token: "token".into(),
                stt: None,
                decision: None,
                run_ended: false,
            }),
            ..Session::default()
        }
    }

    #[test]
    fn fifth_needs_text_clean_end_and_exact_decision_once_in_either_order() {
        for ended_first in [true, false] {
            let mut s = fifth();
            let id = "profile-session";
            assert!(s.take_finished().is_none());
            assert_eq!(s.decide(5, id, 6, "token", true), Err("stale"));
            s.sample.as_mut().unwrap().stt = Some(true);
            for (owner, session, attempt, token) in [
                (4, id, 6, "token"),
                (5, "old", 6, "token"),
                (5, id, 5, "token"),
                (5, id, 6, "previous"),
            ] {
                assert_eq!(s.decide(owner, session, attempt, token, true), Err("stale"));
            }
            if ended_first {
                s.sample.as_mut().unwrap().run_ended = true;
            }
            assert!(s.take_finished().is_none());
            s.decide(5, id, 6, "token", true).unwrap();
            assert_eq!(s.decide(5, id, 6, "token", false), Err("stale"));
            if !ended_first {
                assert!(s.take_finished().is_none());
                s.sample.as_mut().unwrap().run_ended = true;
            }
            assert_eq!(s.take_finished(), Some((41, true)));
            assert!(s.take_finished().is_none());
            assert_eq!(s.decide(5, id, 6, "token", true), Err("stale"));
        }
    }

    #[test]
    fn rejected_answer_never_authorizes_an_embedding() {
        for text in [false, true] {
            let mut s = fifth();
            let run = s.sample.as_mut().unwrap();
            run.stt = Some(text);
            run.run_ended = true;
            if !text {
                assert_eq!(
                    s.decide(5, "profile-session", 6, "token", true),
                    Err("stale")
                );
            }
            s.decide(5, "profile-session", 6, "token", false).unwrap();
            assert_eq!(s.take_finished(), Some((41, false)));
        }
    }

    #[test]
    fn interrupted_final_feedback_does_not_undo_saved_result() {
        let saved = EnrollView {
            active: None,
            note: Note::Saved("Eva".into()),
            sound: Some(EnrollSound::Saved),
        };
        let mut s = Session {
            feedback: Some((PlayId(2), saved.clone())),
            ..Session::default()
        };
        assert!(s.finish_feedback(PlayId(1), true).is_none());
        assert_eq!(s.finish_feedback(PlayId(2), false), Some(Ok(saved)));
        assert!(s.finish_feedback(PlayId(2), true).is_none());

        s.feedback = Some((
            PlayId(3),
            EnrollView {
                active: Some(("Eva".into(), 4)),
                note: Note::None,
                sound: Some(EnrollSound::Accepted),
            },
        ));
        assert_eq!(s.finish_feedback(PlayId(3), false), Some(Err(())));
    }
}
