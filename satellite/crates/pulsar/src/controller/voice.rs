//! Voice pipeline, wake word arbitration, announcements, HA timers and local voice commands
//! (controller.cpp "voice pipeline", "timers", on_command).

use std::collections::HashMap;
use std::time::{Duration, Instant};

use log::{debug, info, warn};
use pulsar_bt::{BtAction, BtHandle, Playback};
use pulsar_core::i18n::language;
use pulsar_core::{ClockShot, UiState, now_ms};
use pulsar_esphome::{AnnounceRequest, AnnounceRoute, EventId, TimerEvent, TimerInfo, VaEvent};
use pulsar_lan::arbiter::Claim;
use pulsar_media::{Channel, PlayState};
use pulsar_sendspin::Transport;

use super::logic::{self, COMMAND_AFTER_WAKE_MS, HaTimer, Phase, VoiceCommand};
use super::speech_numbers;
use super::{
    Controller, LISTEN_TIMEOUT_MS, PROCESS_TIMEOUT_MS, Pending, SOUNDS, TIMER_RING_MAX_MS, Tk,
};

use crate::messages;

pub(super) enum DialogFailure {
    NoProgress,
    StartRefused,
    SlowNetwork,
}

enum PipelineStart {
    Button,
    Automatic,
    Announcement {
        route: AnnounceRoute,
        question: Option<Question>,
    },
    WakeWord,
    Arbitrated(String),
}

const QUESTION_OPEN_TIMEOUT: Duration = Duration::from_secs(60);

#[derive(Clone, Copy)]
enum QuestionPhase {
    Armed(Instant),
    Playing { seq: u64, route: AnnounceRoute },
    Listening(u64),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum QuestionKind {
    Plain,
    Sample(u64, u64),
    Verification,
}

impl QuestionKind {
    fn is_sample(self) -> bool {
        matches!(self, Self::Sample(..))
    }
}

pub(super) struct Question {
    client: u64,
    token: String,
    phase: QuestionPhase,
    kind: QuestionKind,
}

impl Question {
    fn valid_token(token: &str) -> bool {
        token.len() == 32
            && token
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    }

    fn claim(
        &mut self,
        client: u64,
        token: &str,
        now: Instant,
        seq: u64,
        route: AnnounceRoute,
    ) -> bool {
        if self.client != client
            || self.token != token
            || !matches!(self.phase, QuestionPhase::Armed(until) if now < until)
        {
            return false;
        }
        self.phase = QuestionPhase::Playing { seq, route };
        true
    }

    fn take_playing(question: &mut Option<Self>, seq: u64) -> Option<Self> {
        match question.as_ref()?.phase {
            QuestionPhase::Playing { seq: playing, .. } if playing == seq => question.take(),
            _ => None,
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
enum SampleEvent {
    Continue,
    SpeechStart,
    StopAudio,
    Text(bool),
    End,
    Cancel,
}

impl SampleEvent {
    fn from_voice(ev: VaEvent, text: &str, error: &str) -> Self {
        match ev {
            VaEvent::SttVadStart => Self::SpeechStart,
            VaEvent::SttVadEnd => Self::StopAudio,
            VaEvent::SttEnd if logic::stt_stop(text) => Self::Cancel,
            VaEvent::SttEnd => Self::Text(!text.trim().is_empty()),
            VaEvent::Error if error == "stt-no-text-recognized" => Self::Text(false),
            VaEvent::RunEnd => Self::End,
            VaEvent::Error
            | VaEvent::IntentStart
            | VaEvent::IntentProgress
            | VaEvent::IntentEnd
            | VaEvent::TtsStart
            | VaEvent::TtsEnd
            | VaEvent::TtsStreamStart
            | VaEvent::TtsStreamEnd => Self::Cancel,
            _ => Self::Continue,
        }
    }
}

impl Controller {
    pub(super) fn question_busy(&self) -> bool {
        self.question.as_ref().is_some_and(
            |q| !matches!(q.phase, QuestionPhase::Armed(until) if Instant::now() >= until),
        )
    }

    pub(super) fn open_question(
        &mut self,
        client: u64,
        token: String,
        kind: QuestionKind,
    ) -> Result<(), &'static str> {
        if !Question::valid_token(&token) {
            return Err("invalid");
        }
        if (kind.is_sample() && !self.enroll_active) || self.verification_owns(client, &token) {
            return Err("stale");
        }
        if (!kind.is_sample() && self.enroll_active)
            || self.announcing
            || self.arbitrating
            || self.mic_muted()
            || self.st.muted
            || self.timer_ringing
            || self.phase != Phase::Idle
            || self.question_busy()
        {
            return Err("busy");
        }
        self.drop_verification();
        self.question = Some(Question {
            client,
            token,
            phase: QuestionPhase::Armed(Instant::now() + QUESTION_OPEN_TIMEOUT),
            kind,
        });
        Ok(())
    }

    pub(super) fn cancel_question(&mut self, client: u64, token: &str) -> Result<(), &'static str> {
        if !Question::valid_token(token) {
            return Err("invalid");
        }
        let question = self
            .question
            .as_ref()
            .filter(|q| q.client == client && q.token == token);
        if self.sample_cancel_token(client, token) || question.is_some_and(|q| q.kind.is_sample()) {
            self.cancel_enrollment(false);
        } else if self.verification_owns(client, token) {
            self.cancel_verification();
        } else if let Some(q) = question {
            if matches!(q.phase, QuestionPhase::Armed(_)) {
                self.question = None;
            } else {
                self.discard_question();
            }
        }
        Ok(())
    }

    fn claim_question_announce(&mut self, req: &AnnounceRequest) -> Option<bool> {
        let Some(token) = req.question_token.as_deref() else {
            return Some(false);
        };
        let client = req.route.client_id();
        let mic_muted = self.mic_muted();
        // Запоздавший или повторный маркер не владеет отдельным подтверждением.
        let q = self.question.as_mut().filter(|q| {
            q.client == client && q.token == token && matches!(q.phase, QuestionPhase::Armed(_))
        })?;
        if !req.start_conversation
            || self.phase != Phase::Idle
            || mic_muted
            || self.st.muted
            || self.arbitrating
            || self.timer_ringing
            || self.announcing
            || self.enroll_active != q.kind.is_sample()
            || !q.claim(
                client,
                token,
                Instant::now(),
                self.announce_seq + 1,
                req.route,
            )
        {
            let sample = q.kind.is_sample();
            self.question = None;
            self.api.voice_announce_finished(req.route, false);
            if sample {
                self.cancel_enrollment(false);
            }
            return None;
        }
        Some(true)
    }

    fn playing_question(&self) -> bool {
        self.question.as_ref().is_some_and(
            |q| matches!(q.phase, QuestionPhase::Playing { seq, .. } if seq == self.announce_seq),
        )
    }

    fn listening_question(&self) -> bool {
        self.question.as_ref().is_some_and(
            |q| matches!(q.phase, QuestionPhase::Listening(dialog) if dialog == self.dialog),
        )
    }

    fn listening_sample(&self) -> bool {
        self.listening_question() && self.question.as_ref().is_some_and(|q| q.kind.is_sample())
    }

    fn verification_question(&self) -> bool {
        self.question
            .as_ref()
            .is_some_and(|q| q.kind == QuestionKind::Verification)
    }

    pub(super) fn cancel_verification(&mut self) {
        if self.verification_question() {
            self.discard_question();
        } else {
            self.drop_verification();
        }
    }

    // Запись уже инвалидирована. Чужой вопрос и чужое воспроизведение не трогаем.
    pub(super) fn stop_recording_question(&mut self) {
        if self.question.as_ref().is_some_and(|q| q.kind.is_sample()) {
            self.discard_question();
        }
    }

    pub(super) fn discard_question(&mut self) {
        self.drop_verification();
        let Some(q) = self.question.take() else {
            return;
        };
        match q.phase {
            QuestionPhase::Armed(_) => {
                self.api.speaker_question_interrupted(q.client, q.token);
            }
            QuestionPhase::Playing { seq, route } => {
                // Done прерванного объявления уже не владеет подтверждением.
                self.api.voice_announce_finished(route, false);
                if let Some(id) = self.pending.iter().find_map(|(&id, p)| {
                    matches!(p, Pending::Announce { seq: pending, .. } if *pending == seq)
                        .then_some(id)
                }) {
                    self.pending.remove(&id);
                    self.player.stop_announce(id);
                }
                if seq == self.announce_seq {
                    self.announce_seq += 1;
                    self.announcing = false;
                    self.end_announce();
                }
            }
            QuestionPhase::Listening(dialog) if dialog == self.dialog => self.finish_interaction(),
            _ => {}
        }
    }

    pub(super) fn arbitration_on(&self) -> bool {
        self.st.nearest_answers && self.arbiter.ok()
    }

    /// Plays `urls` on ANNOUNCE; `done` runs on its end.
    fn play_announce(&mut self, urls: Vec<String>, done: Pending) {
        let id = self.player.play(Channel::Announce, urls);
        self.pending.insert(id, done);
    }

    /// The C++ completion callbacks of `play()`.
    pub(super) fn play_done(&mut self, p: Pending, ok: bool) {
        match p {
            Pending::Tts { dialog } => {
                if dialog == self.dialog && self.phase == Phase::Speaking {
                    self.tts_finished(ok);
                }
                self.resume_ring();
            }
            Pending::Earcon { seq } => {
                if seq != self.earcon_seq {
                    return;
                }
                self.closing_earcon = false;
                self.update_duck();
            }
            Pending::Announce {
                conv,
                seq,
                voice_run,
                route,
                question,
            } => {
                let current = seq == self.announce_seq;
                let claimed = if question {
                    Question::take_playing(&mut self.question, seq)
                } else {
                    None
                };
                let owed = !question || claimed.is_some();
                if current {
                    self.announcing = false;
                }
                // Вытесненный ответ тоже меняет dialog при завершении.
                // Перехват ответа мог забрать только новый запуск Assist.
                if owed
                    && ok
                    && conv
                    && current
                    && voice_run == self.voice_run
                    && self.phase == Phase::Idle
                    && !self.timer_ringing
                    && !self.mic_muted()
                    && (!question || !self.st.muted)
                    && self.api.voice_subscribed()
                {
                    // Подтверждение объявления заменяет отчёт прошлого ответа,
                    // иначе прежний AnnounceFinished завершит ожидание нового.
                    self.tts_report_owed = false;
                    self.start_pipeline(
                        PipelineStart::Announcement {
                            route,
                            question: claimed,
                        },
                        Vec::new(),
                    );
                } else if owed {
                    // Если HA ждал автоматический вопрос, без готового захвата
                    // надо сразу отпустить перехват STT.
                    self.api.voice_announce_finished(route, ok && !conv);
                    if claimed.is_some_and(|q| q.kind.is_sample()) {
                        self.cancel_enrollment(false);
                    }
                }
                if current {
                    self.end_announce();
                }
                self.resume_ring();
            }
            Pending::MediaAnnounce { seq } => {
                if seq == self.announce_seq {
                    self.announcing = false;
                    self.end_announce();
                }
                self.resume_ring();
            }
            Pending::Ring => {
                if self.timer_ringing && !self.timers.is_set(Tk::RingTick) {
                    self.timers.set(Tk::RingTick, 300);
                }
            }
        }
    }

    // ---------------- connection ----------------

    pub(super) fn on_voice_subscribed(&mut self, subscribed: bool) {
        info!(
            "{}",
            if subscribed {
                messages::voice_subscribed(language())
            } else {
                messages::voice_unsubscribed(language())
            }
        );
        if !subscribed {
            self.voice_link_lost();
        }
    }

    /// No more events come for the current run, and a stop would reach whichever client
    /// subscribes next. A dialog still listening or thinking ends now. An answer already playing
    /// is fetched over HTTP independently of the API link, so it plays out (still ducked) and its
    /// end closes the dialog; a stream that dies with HA ends it through the player instead. The
    /// AnnounceFinished owed for the answer belongs to the lost client: the next one could be
    /// waiting for an announcement, which that message would end.
    pub(super) fn voice_link_lost(&mut self) {
        self.run.reset();
        self.followup = logic::Followup::default();
        self.tts_report_owed = false;
        self.identity_reset(true);
        self.cancel_enrollment(false);
        self.discard_question();
        if matches!(self.phase, Phase::Listening | Phase::Processing) {
            self.finish_interaction();
        }
    }

    // ---------------- wake word ----------------

    pub(super) fn on_wake(&mut self, phrase: &str, level_db: f32, preroll: Vec<i16>) {
        if self.mic_muted() || self.active_wake_word.is_empty() {
            return;
        }
        info!("{}", messages::wake_detected(language(), phrase, level_db));
        self.assist_words_until_ms = now_ms() + COMMAND_AFTER_WAKE_MS;
        if self.timer_ringing {
            // The wake word works as a stop word while ringing. A ringing station takes the
            // turn so that its neighbours do not start a dialog.
            self.cancel_arbitration();
            if self.arbitration_on() {
                self.arbiter
                    .claim(&self.active_wake_word, level_db, true, false);
            }
            return self.stop_timer_ring();
        }
        if self.enroll_active {
            return self.enroll_wake(level_db);
        }
        self.cancel_verification();
        if self.playing_question() || self.listening_question() {
            self.discard_question();
        }
        if matches!(self.phase, Phase::Listening | Phase::Processing) || self.arbitrating {
            return;
        }
        self.interrupt_thinking_cue();
        let voice = self.api.voice_subscribed();
        self.bt_voice_until_ms = 0;
        // Станция, проигравшая прошлый арбитраж, может ответить на новый wake.
        self.commands_blocked_until_ms = 0;
        if !self.arbitration_on() || (!voice && self.bt.is_none()) {
            return self.answer_wake(PipelineStart::WakeWord, preroll, voice);
        }
        self.arbitrating = true;
        self.arb_phrase.clear();
        self.arb_phrase
            .push_str(logic::wake_word_phrase(&self.active_wake_word));
        self.arb_captures_voice = voice;
        self.arb_audio = if voice { preroll } else { Vec::new() };
        self.arb_command.clear();
        if voice {
            self.mic.set_streaming(true);
        }
        self.update_ui();
        self.arb_level = level_db;
        self.arb_claim = Some(if voice {
            let busy = self.phase == Phase::Speaking || self.announcing;
            self.arbiter
                .claim(&self.active_wake_word, level_db, busy, true)
        } else {
            self.arbiter
                .claim_bluetooth(&self.active_wake_word, level_db)
        });
    }

    fn answer_wake(&mut self, start: PipelineStart, preroll: Vec<i16>, voice: bool) {
        if self.mic_muted() {
            return;
        }
        if self.timer_ringing {
            return self.stop_timer_ring();
        }
        if matches!(self.phase, Phase::Listening | Phase::Processing) {
            return;
        }
        if voice || self.bt.is_none() {
            if self.phase == Phase::Speaking || self.announcing {
                self.interrupt_speech(); // barge-in: cut the answer short
            }
            self.start_pipeline(start, preroll);
        }
        self.open_bluetooth_voice_window();
    }

    fn open_bluetooth_voice_window(&mut self) {
        if self.bt.is_some() {
            self.bt_voice_until_ms = now_ms() + COMMAND_AFTER_WAKE_MS;
        }
    }

    pub(super) fn arbitration_done(&mut self, won: bool, best: &Claim, peers: usize) {
        self.arbitrating = false;
        self.arb_claim = None;
        let voice = std::mem::take(&mut self.arb_captures_voice) && self.api.voice_subscribed();
        let audio = std::mem::take(&mut self.arb_audio);
        let command = std::mem::take(&mut self.arb_command);
        if !won {
            self.bt_voice_until_ms = 0;
            self.mic.set_streaming(false);
            if best.busy {
                info!(
                    "{}",
                    messages::wake_peer_busy(
                        language(),
                        &best.station,
                        best.level_db,
                        self.arb_level
                    )
                );
            } else {
                info!(
                    "{}",
                    messages::wake_peer_answers(
                        language(),
                        &best.station,
                        best.level_db,
                        self.arb_level
                    )
                );
            }
            // Its command spotter would still act on "Алиса, громче" if it sounds or owns music.
            self.commands_blocked_until_ms = now_ms() + COMMAND_AFTER_WAKE_MS;
            self.update_ui();
            return;
        }
        info!("{}", messages::wake_local_answers(language(), peers));
        if logic::command_of(&command).is_some_and(logic::command_cancels_wake) {
            // Подтверждённый wake допускает локальный Bluetooth даже без голосового клиента.
            self.open_bluetooth_voice_window();
            self.mic.set_streaming(false);
            self.update_ui();
            return self.on_command(&command, self.arb_level, voice);
        }
        // Capture keeps streaming into the new dialog: switching it off here could drop the
        // chunk between the preroll and live audio.
        let phrase = std::mem::take(&mut self.arb_phrase);
        self.answer_wake(PipelineStart::Arbitrated(phrase), audio, voice);
        if !command.is_empty() {
            // Другая фраза уже заняла окно, но осталась запросом к HA.
            self.bt_voice_until_ms = 0;
        }
        if self.phase != Phase::Listening {
            self.mic.set_streaming(false); // no dialog started (e.g. HA gone)
            if self.bt.is_some() && !voice {
                self.update_ui();
            }
        }
    }

    pub(super) fn cancel_arbitration(&mut self) {
        self.bt_voice_until_ms = 0;
        if !self.arbitrating {
            return;
        }
        self.arbiter.cancel();
        self.arbitrating = false;
        self.arb_captures_voice = false;
        self.arb_claim = None;
        self.arb_audio.clear();
        self.arb_command.clear();
        if self.phase != Phase::Listening {
            self.mic.set_streaming(false);
        }
    }

    // ---------------- pipeline ----------------

    /// The only way into LISTENING (the watchdog bounds it).
    fn start_pipeline(&mut self, start: PipelineStart, preroll: Vec<i16>) {
        let (announce, question, explicit, phrase) = match start {
            PipelineStart::Announcement { route, question } => {
                (Some(route), question, false, String::new())
            }
            PipelineStart::WakeWord => (
                None,
                None,
                true,
                logic::wake_word_phrase(&self.active_wake_word).to_owned(),
            ),
            PipelineStart::Arbitrated(phrase) => (None, None, true, phrase),
            PipelineStart::Button => (None, None, true, String::new()),
            PipelineStart::Automatic => (None, None, false, String::new()),
        };
        let kind = question.as_ref().map_or(QuestionKind::Plain, |q| q.kind);
        if self.mic_muted() {
            return;
        }
        // Любой запуск, кроме принятого вопроса для этого образца, вытесняет запись.
        self.cancel_arbitration();
        self.timers.cancel(Tk::FollowupWait);
        if !kind.is_sample() {
            self.cancel_enrollment(false);
        }
        self.identity_reset(kind != QuestionKind::Verification);
        if !self.api.voice_subscribed() {
            if let Some(route) = announce {
                self.api.voice_announce_finished(route, false);
                self.cancel_enrollment(false);
            } else {
                warn!("{}", messages::wake_without_subscription(language()));
                self.show_ui(UiState::Error);
                self.timers.set(Tk::UiAfterNotSubscribed, 1500);
            }
            return;
        }
        self.stop_thinking_sound();
        let is_question = question.is_some();
        if let Some((route, mut q)) = announce.zip(question) {
            let dialog = self.dialog + 1;
            let started = match kind {
                QuestionKind::Sample(generation, attempt) => {
                    // После запуска токен нужен даже после очистки вопроса в RUN_END.
                    self.start_sample(generation, attempt, std::mem::take(&mut q.token), dialog)
                }
                QuestionKind::Verification => {
                    self.start_verification(q.client, std::mem::take(&mut q.token), dialog)
                }
                QuestionKind::Plain => {
                    self.mic.reset_voice();
                    true
                }
            };
            if !started {
                self.api.voice_announce_finished(route, false);
                self.cancel_enrollment(false);
                return;
            }
            q.phase = QuestionPhase::Listening(dialog);
            self.question = Some(q);
        } else {
            self.discard_question();
        }
        if kind == QuestionKind::Plain {
            self.thinking.begin_request(self.st.thinking_sound);
        }
        info!("{}", messages::voice_start(language(), &phrase));
        self.commands_blocked_until_ms = 0;
        self.phase = Phase::Listening;
        self.dialog += 1;
        self.run.start();
        self.stop_sent = false;
        self.listen_started_ms = now_ms();
        self.wake_dialog = !phrase.is_empty();
        self.tts_url.clear();
        self.tts_played = false;
        self.clear_speech_display();
        self.followup = logic::Followup::default();
        self.update_duck();
        // Автоматическое приглашение не должно обрывать объявление или сигнал завершения:
        // ошибка старого run может прийти раньше уже поставленного в очередь Done объявления.
        self.speaker_hold = None;
        // У вопроса знакомства сигнал уже прозвучал после подсказки
        // и до открытия микрофона, независимо от пользовательской настройки.
        let wake_sound = !is_question
            && self.st.wake_sound
            && (explicit || !self.announcing && !self.closing_earcon);
        match logic::wake_cue(explicit, wake_sound) {
            logic::WakeCue::Keep => {}
            logic::WakeCue::Sound => {
                let sound = format!("{SOUNDS}{}", self.model.wake_sound);
                self.speaker_hold = Some(self.player.play(Channel::Announce, vec![sound]));
            }
            logic::WakeCue::Cut => self.player.stop(Channel::Announce),
        }
        // HA applies AnnounceFinished by forcing idle: an answer's report must not arrive over
        // the new dialog's listening state.
        self.send_tts_report(false);
        // A failed send comes back as VoiceStartFailed / VoiceAudioOverflow of this run.
        self.voice_run = match announce {
            Some(route) => self.api.voice_request_start_after(route),
            None => self.api.voice_request_start(phrase),
        };
        if kind == QuestionKind::Plain {
            self.speaker_begin(&preroll);
        }
        // Для вопроса нет pre-roll; HA принимает только звук после запроса запуска.
        for chunk in preroll.chunks(512) {
            self.api.voice_send_audio(chunk.to_vec());
        }
        self.mic.set_streaming(true);
        self.arm_watchdog();
        self.update_ui();
    }

    fn stop_streaming(&mut self) {
        self.timers.cancel(Tk::FollowupWait);
        // A wake word heard meanwhile keeps its audio.
        self.mic.set_streaming(self.arbitrating);
        if self.phase == Phase::Listening {
            self.phase = Phase::Processing;
        }
    }

    pub(super) fn on_voice_event(&mut self, ev: VaEvent, data: &HashMap<String, String>) {
        let get = |k: &str| data.get(k).map_or("", String::as_str);
        let code = ev.code();
        if ev != VaEvent::IntentProgress {
            info!("{}", messages::voice_event(language(), code));
        }
        let replaced = ev == VaEvent::RunStart && !self.run.awaiting_run_start;
        if !self.run.accept(ev) {
            debug!("{}", messages::voice_replaced_event(language(), code));
            return;
        }
        if replaced && self.sample_pending() {
            // Запись относится к прежнему run: не посылать stop новому.
            self.stop_sent = true;
            return self.cancel_enrollment(false);
        }
        if replaced && (self.verification_question() || self.verification.is_some()) {
            self.stop_sent = true;
            return self.cancel_verification();
        }
        if self.phase == Phase::Idle {
            // The run of a dialog that already ended; it is being stopped. A TTS_START that got
            // out before the stop still leaves HA waiting for the answer's report.
            if ev == VaEvent::TtsStart {
                self.tts_report_owed = true;
                self.send_tts_report(false);
            }
            debug!("{}", messages::voice_late_event(language(), code));
            return;
        }
        if self.listening_sample() {
            return self.on_sample_event(ev, get("text"), get("code"), get("message"));
        }
        if self.listening_question() && self.verification_question() {
            return self.on_verification_event(ev, get("text"), get("code"));
        }
        self.followup
            .on_event(ev, get("continue_conversation") == "1");
        self.identity_event(ev, get("text"));
        match ev {
            VaEvent::RunStart => {
                self.tts_url = get("url").to_owned();
                self.tts_played = false;
            }
            VaEvent::SttStart => {
                if self.phase == Phase::Listening
                    && let Some(ms) = self.followup.window_ms(self.st.followup_duration_s)
                {
                    self.timers.set(Tk::FollowupWait, ms);
                }
            }
            VaEvent::SttVadStart => {
                self.timers.cancel(Tk::FollowupWait);
            }
            VaEvent::SttVadEnd | VaEvent::SttEnd => {
                if ev == VaEvent::SttEnd
                    && matches!(self.phase, Phase::Listening | Phase::Processing)
                    && logic::stt_stop(get("text"))
                {
                    info!("{}", messages::voice_stt_stop(language()));
                    // Во фразе только стоп-слова: отдавать HA нечего, диалог кончается и при
                    // звонке таймера. Прозвучало ли слово сразу после wake word, по событиям HA не
                    // узнать, поэтому слово всегда действует как «стоп» посреди диалога: музыку на
                    // паузу не ставит.
                    // см. docs/voice.md, «Голосовой ассистент HA (ESPHome)»
                    if self.timer_ringing {
                        self.stop_timer_ring();
                    }
                    return self.cancel_dialog();
                }
                self.stop_streaming();
                self.update_ui();
            }
            VaEvent::IntentStart => {
                if self.phase == Phase::Listening {
                    self.stop_streaming();
                }
                self.start_thinking_sound();
                self.update_ui();
            }
            VaEvent::IntentProgress => {
                if get("tts_start_streaming") == "1" {
                    self.play_tts();
                }
            }
            VaEvent::IntentEnd | VaEvent::TtsStart => {
                let text = if ev == VaEvent::TtsStart {
                    self.tts_report_owed = true;
                    get("text")
                } else {
                    get("speech")
                };
                // Выключенный «Clock spoken numbers»: текст не разбирается, часы не трогаются.
                if self.st.clock_spoken_numbers {
                    self.speech_display.text(text);
                    self.update_speech_number();
                }
            }
            VaEvent::TtsEnd => {
                if !get("url").is_empty() {
                    self.tts_url = get("url").to_owned();
                }
                self.play_tts();
            }
            VaEvent::Error => {
                self.stop_thinking_sound();
                let error = get("code");
                self.followup.record_error(error);
                // HA accepts one wake word phrase per 2 s across satellites: another one answers.
                if error == "duplicate_wake_up_detected" {
                    info!("{}", messages::pipeline_duplicate_wake(language()));
                    self.stop_streaming();
                } else if self.followup.silent(error) {
                    info!("{}", messages::followup_silent(language()));
                    self.stop_streaming();
                } else {
                    warn!(
                        "{}",
                        messages::pipeline_failed(language(), error, get("message"))
                    );
                    self.stop_streaming();
                    self.error_shown = true;
                    self.show_ui(UiState::Error);
                    if !self.followup.ended_without_text() {
                        let sound = format!("{SOUNDS}{}", self.model.error_sound);
                        self.play_closing_earcon(sound);
                    }
                }
            }
            VaEvent::RunEnd => {
                self.stop_thinking_sound();
                self.stop_streaming();
                if !self.tts_played {
                    if self.followup.ended_without_text() {
                        self.play_no_reply_cue();
                    }
                    // При молчании в follow-up часы могут дочитать предыдущий ответ.
                    if self.followup.awaiting_speech() && !self.error_shown {
                        self.end_silent_followup();
                    } else {
                        self.finish_interaction();
                    }
                }
            }
            // Any other type, including one newer than this build, only re-arms the watchdog.
            _ => {}
        }
        self.arm_watchdog();
    }

    fn on_sample_event(&mut self, ev: VaEvent, text: &str, error: &str, message: &str) {
        match SampleEvent::from_voice(ev, text, error) {
            SampleEvent::SpeechStart => {
                if self.phase == Phase::Listening
                    && let Some(s) = &mut self.speaker
                {
                    s.speech_start();
                }
            }
            SampleEvent::StopAudio => {
                self.stop_streaming();
                self.update_ui();
            }
            SampleEvent::Text(valid) => {
                self.stop_streaming();
                self.sample_stt(valid);
                self.update_ui();
            }
            SampleEvent::End => {
                self.stop_streaming();
                // RUN_END уже принят RunBinding, поэтому очистка не посылает HA новый stop.
                // Саму попытку может завершить решение HA после смены dialog.
                if self.sample_run_end() {
                    self.finish_interaction();
                }
                return;
            }
            SampleEvent::Cancel => {
                match ev {
                    VaEvent::SttEnd => info!("{}", messages::voice_stt_stop(language())),
                    VaEvent::Error => {
                        warn!("{}", messages::pipeline_failed(language(), error, message));
                    }
                    _ => {}
                }
                return self.cancel_enrollment(false);
            }
            SampleEvent::Continue => {}
        }
        self.arm_watchdog();
    }

    fn on_verification_event(&mut self, ev: VaEvent, text: &str, error: &str) {
        if matches!(ev, VaEvent::WakeWordStart | VaEvent::WakeWordEnd) {
            return self.cancel_verification();
        }
        match SampleEvent::from_voice(ev, text, error) {
            SampleEvent::SpeechStart => {
                if self.phase == Phase::Listening
                    && let Some(s) = &mut self.speaker
                {
                    s.speech_start();
                }
            }
            SampleEvent::StopAudio => {
                self.stop_streaming();
                self.update_ui();
            }
            SampleEvent::Text(true) => {
                self.stop_streaming();
                if !self.verification_stt() {
                    return self.cancel_verification();
                }
                self.update_ui();
            }
            SampleEvent::End => {
                self.stop_streaming();
                return self.verification_run_end();
            }
            SampleEvent::Text(false) | SampleEvent::Cancel => return self.cancel_verification(),
            SampleEvent::Continue => {}
        }
        self.arm_watchdog();
    }

    fn play_tts(&mut self) {
        if self.tts_played || self.tts_url.is_empty() {
            return;
        }
        // Сам ответ заменит сигнал в ANNOUNCE, включая PCM, уже поставленный в очередь.
        self.thinking.disarm(&mut self.timers);
        self.update_duck();
        self.tts_played = true;
        self.phase = Phase::Speaking;
        self.update_ui();
        let url = self.tts_url.clone();
        let dialog = self.dialog;
        let id = self.player.play_speech(url);
        self.pending.insert(id, Pending::Tts { dialog });
    }

    pub(super) fn clear_speech_display(&mut self) {
        self.timers.cancel(Tk::SpeechNumber);
        if let Some(text) = self.speech_display.clear() {
            self.clock.set_speech_number(text);
        }
    }

    pub(super) fn update_speech_number(&mut self) {
        let now = now_ms();
        if let Some(text) = self
            .speech_display
            .tick(now, i64::from(self.st.clock_scroll_ms))
        {
            let hour12 = self.st.clock_format == "12h";
            self.clock
                .set_speech_number(speech_numbers::clock_text(text, hour12));
        }
        if let Some(until) = self.speech_display.wake() {
            self.timers
                .set(Tk::SpeechNumber, (until - now).max(1) as u64);
        } else {
            self.timers.cancel(Tk::SpeechNumber);
        }
    }

    /// A cut-short or failed answer does not reopen the microphone, nor does a ringing timer.
    fn tts_finished(&mut self, ok: bool) {
        self.send_tts_report(ok);
        let followup = self.followup;
        if followup.should_continue(
            ok,
            self.st.followup_duration_s,
            self.timer_ringing || self.mic_muted(),
        ) {
            // Продолжение слушает, пока часы дочитывают предыдущий ответ.
            let display = std::mem::take(&mut self.speech_display);
            self.start_pipeline(PipelineStart::Automatic, Vec::new());
            self.speech_display = display;
            self.speech_display.followup();
            self.update_speech_number();
            if self.phase == Phase::Listening {
                self.followup = followup.next_turn();
            }
            return;
        }
        self.end_interaction(ok);
    }

    /// Sends the AnnounceFinished owed since the run's TTS_START, at most once. Dropped while an
    /// assist announcement's completion is pending (also when cut short): its own
    /// AnnounceFinished ends HA's wait as well, and one more would end the announcement's wait
    /// early. Media player announcements send none.
    fn send_tts_report(&mut self, ok: bool) {
        if !std::mem::take(&mut self.tts_report_owed)
            || self
                .pending
                .values()
                .any(|p| matches!(p, Pending::Announce { .. }))
        {
            return;
        }
        info!("{}", messages::answer_finished(language(), ok));
        self.api.voice_answer_finished(ok);
    }

    pub(super) fn finish_interaction(&mut self) {
        self.end_interaction(false);
    }

    /// Follow-up-реплика кончилась без речи: числа прошлого ответа дочитываются, как после
    /// обычного конца ответа. Отмена (кнопка, стоп-слово, мьют) гасит их через finish_interaction.
    pub(super) fn end_silent_followup(&mut self) {
        // Текст нового ответа без воспроизведения уже сбросил очередь (распознаватель со своим
        // VAD не шлёт STT_VAD_START): старое число без таймера на часах не оставлять.
        let keep = self.speech_display.started();
        self.end_interaction(keep);
    }

    fn end_interaction(&mut self, keep_numbers: bool) {
        if self.listening_question() {
            self.question = None;
        }
        self.drop_unfinished_verification();
        self.identity_reset(false);
        self.stop_thinking_sound();
        self.timers.cancel(Tk::FollowupWait);
        // The dialog may end before its run does (answer cut short, cancel, timeout): stop the
        // run so HA does not go on generating; whatever it still sends is dropped while idle.
        if (self.run.run_active || self.run.awaiting_run_start) && !self.stop_sent {
            self.api.voice_request_stop();
            self.stop_sent = true;
        }
        self.run.awaiting_run_start = false;
        if !keep_numbers {
            self.clear_speech_display();
        }
        self.send_tts_report(false);
        self.mic
            .set_streaming(self.arbitrating && self.arb_captures_voice);
        self.phase = Phase::Idle;
        self.dialog += 1;
        self.tts_played = false;
        self.tts_url.clear();
        self.followup = logic::Followup::default();
        self.update_duck();
        self.arm_watchdog();
        if self.error_shown {
            self.error_shown = false;
            self.timers.set(Tk::UiAfterError, 1200);
        } else {
            self.update_ui();
        }
    }

    /// The dialog failed without a pipeline run to end it: error ring, then idle.
    pub(super) fn abort_dialog(&mut self, failure: DialogFailure) {
        warn!(
            "{}",
            match failure {
                DialogFailure::NoProgress => messages::pipeline_no_progress(language()),
                DialogFailure::StartRefused => messages::pipeline_start_refused(language()),
                DialogFailure::SlowNetwork => messages::pipeline_slow_network(language()),
            }
        );
        if self.listening_sample() {
            return self.cancel_enrollment(false);
        }
        if self.verification_question() {
            return self.cancel_verification();
        }
        self.error_shown = true;
        self.show_ui(UiState::Error);
        self.finish_interaction();
    }

    pub(super) fn on_voice_start_failed(&mut self, run: u64) {
        if run != self.voice_run || !matches!(self.phase, Phase::Listening | Phase::Processing) {
            return;
        }
        self.run.awaiting_run_start = false; // no run follows
        self.abort_dialog(DialogFailure::StartRefused);
    }

    pub(super) fn on_voice_audio_overflow(&mut self, run: u64) {
        if run != self.voice_run || !matches!(self.phase, Phase::Listening | Phase::Processing) {
            return;
        }
        self.stop_sent = true; // by the server itself
        self.abort_dialog(DialogFailure::SlowNetwork);
    }

    /// Without it a run HA never ends (lost connection state, a hung agent) would leave the ring
    /// listening, the microphone streaming and the wake word ignored.
    fn arm_watchdog(&mut self) {
        self.timers.cancel(Tk::Watchdog);
        let ms = match self.phase {
            Phase::Listening => LISTEN_TIMEOUT_MS,
            Phase::Processing => PROCESS_TIMEOUT_MS,
            _ => return,
        };
        self.timers.set(Tk::Watchdog, ms);
    }

    /// Cuts the TTS answer or HA announcement short. An interrupted announcement ends here (its
    /// completion then only reports to HA); the dialog of an interrupted answer is ended or
    /// replaced by the caller, otherwise by the TTS completion.
    pub(super) fn interrupt_speech(&mut self) {
        if self.playing_question() {
            self.cancel_enrollment(false);
            self.discard_question();
        }
        self.player.stop(Channel::Announce);
        if self.announcing {
            self.announcing = false;
            self.announce_seq += 1;
        }
    }

    /// Error and cancel sounds outlive the dialog they close; music stays ducked until they end.
    pub(super) fn play_closing_earcon(&mut self, path: String) {
        self.closing_earcon = true;
        self.earcon_seq += 1;
        let seq = self.earcon_seq;
        self.play_announce(vec![path], Pending::Earcon { seq });
    }

    pub(super) fn play_no_reply_cue(&mut self) {
        if logic::want_no_reply_cue(
            self.phase,
            self.st.wake_sound,
            self.announcing,
            self.timer_ringing,
            self.closing_earcon || self.enroll_active,
        ) {
            self.play_closing_earcon(format!("{SOUNDS}{}", self.model.cancel_sound));
        }
    }

    /// Отменяет диалог LISTENING / PROCESSING: короткое нажатие кнопки действия, «стоп» спотера
    /// вне окна wake word и стоп-слова из текста STT. Объявление, играющее поверх диалога,
    /// обрывается вместе с ним.
    fn cancel_dialog(&mut self) {
        self.interrupt_speech();
        self.play_closing_earcon(format!("{SOUNDS}{}", self.model.cancel_sound));
        self.finish_interaction();
    }

    /// The Button's short press.
    pub(super) fn action_button(&mut self) {
        self.bt_voice_until_ms = 0;
        if self.timer_ringing {
            return self.stop_timer_ring();
        }
        if self.enroll_active {
            self.cancel_enrollment(false);
            return;
        }
        if self.question_busy() || self.verification.is_some() {
            return self.discard_question();
        }
        if self.sendspin_pairing_prompt
            && let Some(ss) = &self.sendspin
        {
            return ss.confirm_pairing_window();
        }
        if matches!(self.phase, Phase::Listening | Phase::Processing) {
            return self.cancel_dialog();
        }
        if self.phase == Phase::Speaking || self.announcing {
            self.interrupt_speech();
            return self.finish_interaction();
        }
        self.start_pipeline(PipelineStart::Button, Vec::new());
    }

    // ---------------- announcements ----------------

    /// Announcements do not take over the dialog phase, and their end leaves any dialog alone. HA
    /// cancels its own running pipeline before it announces (assist_satellite
    /// async_internal_announce), so a dialog still active here is either ending (its RUN_END or
    /// the watchdog follows) or was started by HA after the announcement.
    pub(super) fn on_announce(&mut self, req: AnnounceRequest) {
        let Some(question) = self.claim_question_announce(&req) else {
            return;
        };
        if !question {
            self.cancel_enrollment(false);
            self.discard_question();
        }
        if self.phase == Phase::Idle {
            info!("{}", messages::announce(language(), &req.text));
        } else {
            info!(
                "{}",
                messages::announce_during_dialog(language(), &req.text)
            );
        }
        let mut urls = Vec::with_capacity(
            1 + usize::from(question) + usize::from(!req.preannounce_media_id.is_empty()),
        );
        if !req.preannounce_media_id.is_empty() {
            urls.push(req.preannounce_media_id);
        }
        urls.push(req.media_id);
        if question {
            urls.push(format!("{SOUNDS}{}", self.model.wake_sound));
        }
        self.announcing = true;
        self.announce_seq += 1;
        let seq = self.announce_seq;
        self.update_duck();
        self.update_ui();
        self.publish_media();
        let id = self.player.play(Channel::Announce, urls);
        self.pending.insert(
            id,
            Pending::Announce {
                conv: req.start_conversation,
                seq,
                voice_run: self.voice_run,
                route: req.route,
                question,
            },
        );
    }

    pub(super) fn end_announce(&mut self) {
        self.update_duck();
        self.update_ui();
        self.publish_media();
    }

    // ---------------- timers ----------------

    pub(super) fn on_timer_event(&mut self, t: TimerInfo) {
        info!(
            "{}",
            messages::timer_event(
                language(),
                t.event as u32,
                &t.name,
                &t.id,
                t.seconds_left,
                u8::from(t.is_active)
            )
        );
        let data = HaTimer {
            active: t.is_active,
            end_ms: now_ms() + i64::from(t.seconds_left) * 1000,
            seconds_left: t.seconds_left,
        };
        match t.event {
            TimerEvent::Started => {
                if !self.ha_timers.contains_key(&t.id) {
                    self.leds.show_timer_started();
                }
                self.ha_timers.insert(t.id, data);
            }
            TimerEvent::Updated => {
                self.ha_timers.insert(t.id, data);
            }
            TimerEvent::Cancelled => {
                self.ha_timers.remove(&t.id);
            }
            TimerEvent::Finished => {
                self.ha_timers.remove(&t.id);
                if !self.timer_ringing {
                    self.timer_ringing = true;
                    self.timer_ring_started_ms = now_ms();
                    self.update_duck();
                    self.update_ui();
                    self.ring_timer();
                }
            }
        }
        self.show_timers();
    }

    /// The clock counts a running timer down by itself, so it is set only when the choice or the
    /// timer's data changes, and looked at again when the shown one runs out.
    pub(super) fn show_timers(&mut self) {
        self.timers.cancel(Tk::TimerTick);
        let Some((id, best, left)) = logic::pick_timer(&self.ha_timers, now_ms()) else {
            if !self.shown_timer.is_empty() {
                self.clock.set_timer(0, true);
            }
            self.shown_timer.clear();
            return;
        };
        let same = id == self.shown_timer
            && best.active == self.shown.active
            && if best.active {
                best.end_ms == self.shown.end_ms
            } else {
                best.seconds_left == self.shown.seconds_left
            };
        if !same {
            self.clock.set_timer(left, best.active);
            self.shown_timer = id.to_owned();
            self.shown = best;
        }
        if best.active {
            self.timers.set(Tk::TimerTick, left as u64);
        }
    }

    /// The ring gives the ANNOUNCE channel to speech (TTS answer, HA announcement) and resumes
    /// after it.
    pub(super) fn ring_timer(&mut self) {
        self.timers.cancel(Tk::RingTick);
        if !self.timer_ringing {
            return;
        }
        self.cancel_enrollment(false);
        self.discard_question();
        if now_ms() - self.timer_ring_started_ms > TIMER_RING_MAX_MS {
            return self.stop_timer_ring();
        }
        if self.announcing || self.phase == Phase::Speaking {
            self.ring_yielded = true;
            return;
        }
        let sound = format!("{SOUNDS}{}", self.model.timer_sound);
        self.play_announce(vec![sound], Pending::Ring);
    }

    fn resume_ring(&mut self) {
        if !self.ring_yielded {
            return;
        }
        self.ring_yielded = false;
        self.ring_timer();
    }

    pub(super) fn stop_timer_ring(&mut self) {
        self.timer_ringing = false;
        self.ring_yielded = false;
        self.timers.cancel(Tk::RingTick);
        self.interrupt_speech(); // the ring, or the speech it yielded to
        self.update_duck();
        self.update_ui();
    }

    // ---------------- local commands ----------------

    /// Командный спотер включён и во время диалога, если микрофон не выключен.
    /// Допуск конкретной команды определяет `logic::command_allowed`.
    pub(super) fn update_commands(&self) {
        self.mic.set_commands(!self.mic_muted());
    }

    fn owns_music(&self) -> bool {
        logic::owns_music(
            now_ms(),
            self.player.state(Channel::Music),
            self.music_paused_ms,
            self.sendspin_streaming(),
            self.sendspin.as_ref().is_some_and(|ss| ss.connected()),
            self.sendspin_ended_ms,
        )
    }

    fn bluetooth_playback(&self) -> Option<Playback> {
        self.bt.as_ref()?.state().playback
    }

    fn bluetooth_transport_source(&self) -> Option<&BtHandle> {
        let bt = self.bt.as_ref()?;
        let state = bt.state();
        let last_started = state.starts != 0 && state.starts == self.audio_start;
        (state.connected() && (last_started || !self.owns_music())).then_some(bt)
    }

    pub(super) fn bluetooth_play_pause_button(&self) {
        if self.timer_ringing
            || self.phase != Phase::Idle
            || self.announcing
            || self.arbitrating
            || self.sendspin_pairing_prompt
        {
            return;
        }
        let Some(bt) = self.bluetooth_transport_source() else {
            return;
        };
        match self.bluetooth_playback() {
            Some(Playback::Playing) => bt.avr(BtAction::Pause),
            Some(Playback::Paused) => bt.avr(BtAction::Play),
            None => {}
        }
    }

    /// True when something was playing. Reads the player and Sendspin states before the
    /// commands (neither changes them synchronously, as in C++).
    fn music_pause(&self) -> bool {
        if let Some(bt) = self.bt.as_ref().filter(|bt| bt.playing()) {
            bt.avr(BtAction::Pause);
            return true;
        }
        let mut paused = false;
        if matches!(
            self.player.state(Channel::Music),
            PlayState::Playing | PlayState::Loading
        ) {
            self.player.pause(Channel::Music);
            paused = true;
        }
        if let Some(ss) = &self.sendspin
            && ss.streaming()
        {
            ss.transport(Transport::Pause);
            paused = true;
        }
        paused
    }

    fn music_resume(&mut self) {
        if self.player.state(Channel::Music) == PlayState::Paused {
            self.resume_local_music();
        } else if let Some(ss) = &self.sendspin {
            ss.transport(Transport::Play);
        }
    }

    /// `held`: the word came during a wake arbitration this station won, right after its wake
    /// word.
    pub(super) fn on_command(&mut self, word: &str, level_db: f32, held: bool) {
        if self.mic_muted() || word.is_empty() {
            return;
        }
        let command = logic::command_of(word)
            .filter(|c| !matches!(c, VoiceCommand::Bluetooth(_)) || self.bt.is_some());
        if self.enroll_active {
            // Во время образца только «стоп» и «хватит» относятся к записи.
            // Отмена не трогает ни музыку, ни посторонние объявления.
            if matches!(command, Some(VoiceCommand::Stop)) {
                self.cancel_enrollment(false);
            }
            return;
        }
        if matches!(command, Some(VoiceCommand::Stop))
            && (self.question_busy() || self.verification.is_some())
        {
            return self.discard_question();
        }
        let now = now_ms();
        if command.is_none() && self.bt.is_none() {
            return;
        }
        if now < self.commands_blocked_until_ms {
            info!("{}", messages::command_other_station(language(), word));
            return;
        }
        if let Some(c @ (VoiceCommand::Louder | VoiceCommand::Quieter)) = command
            && self.house_volume(self.st.volume_words_house)
        {
            // До удержания через арбитраж: удержанное слово отменило бы запрос в HA.
            return self.house_volume_word(word, c == VoiceCommand::Louder, level_db, now);
        }
        if self.arbitrating {
            // Первое слово расходует одноразовое окно Bluetooth, даже если это другая команда.
            if logic::hold_command(self.bt.is_some(), &self.arb_command, command) {
                self.arb_command = word.to_owned();
                info!("{}", messages::command_held(language(), word));
            }
            return;
        }
        let after_wake =
            logic::after_wake(self.phase, self.wake_dialog, now, self.listen_started_ms);
        let voice_wake = held
            || after_wake
            || (now < self.assist_words_until_ms
                && command.is_some_and(|c| !logic::command_cancels_wake(c)));
        let wake = logic::command_wake(command, voice_wake, &mut self.bt_voice_until_ms, now);
        let Some(c) = command else {
            return;
        };
        if self.timer_ringing && matches!(c, VoiceCommand::Bluetooth(_)) {
            return;
        }
        // Без wake word или после его окна слова относятся к запросу, кроме «стоп».
        let in_dialog = matches!(self.phase, Phase::Listening | Phase::Processing) && !after_wake;
        let sounding = self.phase == Phase::Speaking || self.announcing || self.timer_ringing;
        let bluetooth_action = match c {
            VoiceCommand::Pause => Some(BtAction::Pause),
            VoiceCommand::Resume => Some(BtAction::Play),
            VoiceCommand::Next => Some(BtAction::Next),
            VoiceCommand::Prev => Some(BtAction::Previous),
            _ => None,
        }
        .filter(|_| self.bluetooth_transport_source().is_some());
        let music_source_matches = if matches!(c, VoiceCommand::Like | VoiceCommand::Dislike) {
            self.sendspin
                .as_ref()
                .is_some_and(|ss| ss.stream_is_current(self.audio_start))
                && !self.bt.as_ref().is_some_and(BtHandle::playing)
        } else {
            bluetooth_action.is_some()
                || self.owns_music()
                || (matches!(c, VoiceCommand::Louder | VoiceCommand::Quieter)
                    && self.bluetooth_playback().is_some())
        };
        if !logic::command_allowed(c, wake, in_dialog, sounding, music_source_matches) {
            if in_dialog {
                info!("{}", messages::command_in_request(language(), word));
            } else {
                info!("{}", messages::command_wrong_station(language(), word));
            }
            return;
        }
        if after_wake {
            info!("{}", messages::command_cancelled_pipeline(language(), word));
        } else if wake {
            info!("{}", messages::command_after_wake(language(), word));
        } else if in_dialog {
            info!("{}", messages::command_during_dialog(language(), word));
        } else {
            info!("{}", messages::command(language(), word));
        }
        // Слово в окне самого диалога сначала завершает диалог; удержанное через арбитраж в
        // SPEAKING / IDLE оставляет ответ играть. Слово, распознанное уже после barge-in, отменяет
        // новый диалог; см. docs/voice.md, «Командный спотер».
        if after_wake {
            self.finish_interaction();
        }
        if let Some(action) = bluetooth_action
            && let Some(bt) = &self.bt
        {
            bt.avr(action);
            return;
        }
        match c {
            VoiceCommand::Bluetooth(on) => self.set_bluetooth(on),
            VoiceCommand::Stop => self.stop_word(in_dialog),
            VoiceCommand::Pause => {
                if self.music_pause() {
                    self.clock.play(ClockShot::Pause);
                }
            }
            VoiceCommand::Resume => self.music_resume(),
            VoiceCommand::Like => self.api.fire_event(EventId::VoiceCommand, "like"),
            VoiceCommand::Dislike => self.api.fire_event(EventId::VoiceCommand, "dislike"),
            VoiceCommand::Louder | VoiceCommand::Quieter => {
                let up = c == VoiceCommand::Louder;
                self.set_volume(pulsar_core::volume::step_alice(self.st.volume, up), true);
            }
            VoiceCommand::Next | VoiceCommand::Prev => {
                let (t, shot) = if c == VoiceCommand::Next {
                    (Transport::Next, ClockShot::Next)
                } else {
                    (Transport::Previous, ClockShot::Previous)
                };
                if self.sendspin.as_ref().is_some_and(|ss| ss.transport(t)) {
                    self.clock.play(shot);
                } else {
                    info!("{}", messages::command_no_queue(language(), word));
                }
            }
        }
    }

    /// «громче» / «тише» при включённом «Volume words control house».
    fn house_volume_word(&mut self, word: &str, up: bool, level_db: f32, now: i64) {
        // Вне арбитража слово, как и любое первое, расходует одноразовое окно Bluetooth.
        self.bt_voice_until_ms = 0;
        // Диалог мог закончиться раньше, чем спотер подтвердил слово (HA уже ответил или отклонил
        // повтор другой станции): фраза ушла в HA, событие изменило бы громкость второй раз.
        let after_wake = now < self.assist_words_until_ms
            || logic::after_wake(self.phase, self.wake_dialog, now, self.listen_started_ms);
        match logic::house_word(
            self.arbitrating || after_wake,
            matches!(self.phase, Phase::Listening | Phase::Processing),
            self.phase == Phase::Speaking || self.announcing || self.timer_ringing,
            self.owns_music() || self.bluetooth_playback().is_some(),
        ) {
            logic::HouseWord::LeaveToHa => {
                info!("{}", messages::command_left_to_ha(language(), word));
            }
            // Громкость дома общая: из станций, услышавших слово, шаг отправляет одна, ближайшая.
            logic::HouseWord::Event if self.arbitration_on() => {
                let id = self
                    .arbiter
                    .claim(logic::house_claim_word(up), level_db, false, true);
                self.house_claim = Some((id, up));
            }
            logic::HouseWord::Event => self.fire_house_volume(up),
            logic::HouseWord::InRequest => {
                info!("{}", messages::command_in_request(language(), word));
            }
            logic::HouseWord::WrongStation => {
                info!("{}", messages::command_wrong_station(language(), word));
            }
        }
    }

    /// Решение по заявке слова громкости; чужие и отменённые номера не подходят.
    pub(super) fn house_claim_done(&mut self, claim_id: u64, won: bool, best: &Claim) {
        let Some((_, up)) = self.house_claim.take_if(|(id, _)| *id == claim_id) else {
            return;
        };
        if won {
            self.fire_house_volume(up);
        } else {
            info!(
                "{}",
                messages::house_volume_peer(language(), &best.station, best.level_db)
            );
        }
    }

    /// «стоп» / «хватит» от спотера.
    fn stop_word(&mut self, in_dialog: bool) {
        if self.timer_ringing {
            self.stop_timer_ring();
        } else if in_dialog {
            self.cancel_dialog();
        } else if self.phase == Phase::Speaking {
            self.interrupt_speech();
            self.finish_interaction();
        } else if self.announcing {
            // A dialog listening meanwhile goes on.
            self.interrupt_speech();
            self.update_duck();
            self.update_ui();
        } else if self.music_pause() {
            // «стоп» = пауза, как в стоке; см. docs/voice.md, «Командный спотер».
            self.clock.play(ClockShot::Pause);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn question_playback_consumes_only_its_own_token_and_completion() {
        let now = Instant::now();
        let route = AnnounceRoute::default();
        let make = |token: &str, attempt| Question {
            client: 42,
            token: token.to_owned(),
            phase: QuestionPhase::Armed(now + QUESTION_OPEN_TIMEOUT),
            kind: QuestionKind::Sample(11, attempt),
        };
        let mut q = Some(make("old", 1));
        let old = q.as_mut().unwrap();
        assert!(!old.claim(41, "old", now, 1, route));
        assert!(!old.claim(42, "other", now, 1, route));
        assert!(!old.claim(42, "old", now + QUESTION_OPEN_TIMEOUT, 1, route));
        assert!(old.claim(42, "old", now, 1, route));
        assert!(!old.claim(42, "old", now, 1, route));

        // Прерывание забирает право на подтверждение до прихода Done.
        assert!(Question::take_playing(&mut q, 1).is_some());
        q = Some(make("new", 2));
        let new = q.as_mut().unwrap();
        assert!(!new.claim(42, "old", now, 2, route));
        assert!(new.claim(42, "new", now, 2, route));
        assert!(Question::take_playing(&mut q, 1).is_none());
        let new = Question::take_playing(&mut q, 2).unwrap();
        assert_eq!(new.kind, QuestionKind::Sample(11, 2));
    }

    #[test]
    fn sample_vad_end_stops_only_audio_and_stt_stop_still_cancels() {
        assert_eq!(
            SampleEvent::from_voice(VaEvent::SttVadEnd, "", ""),
            SampleEvent::StopAudio
        );
        assert_eq!(
            SampleEvent::from_voice(VaEvent::SttEnd, "Стоп!", ""),
            SampleEvent::Cancel
        );
        assert_eq!(
            SampleEvent::from_voice(VaEvent::SttEnd, "Транскрипция с ошибкой", ""),
            SampleEvent::Text(true)
        );
    }

    #[test]
    fn sample_silence_is_distinct_from_stt_failure_or_a_non_stt_pipeline() {
        assert_eq!(
            SampleEvent::from_voice(VaEvent::SttEnd, " \t", ""),
            SampleEvent::Text(false)
        );
        assert_eq!(
            SampleEvent::from_voice(VaEvent::Error, "", "stt-no-text-recognized"),
            SampleEvent::Text(false)
        );
        for ev in [VaEvent::Error, VaEvent::IntentStart, VaEvent::TtsStart] {
            assert_eq!(
                SampleEvent::from_voice(ev, "", "stt-stream-failed"),
                SampleEvent::Cancel
            );
        }
    }
}
