//! Voice pipeline, wake word arbitration, announcements, HA timers and local voice commands
//! (controller.cpp "voice pipeline", "timers", on_command).

use std::collections::HashMap;

use log::{debug, info, warn};
use pulsar_audio::speaker::{
    ENROLL_EXPIRE_MS, Endpointer, EnrollNote, EnrollSound, EnrollView, PHRASE_MAX_MS, SpeakerEvent,
};
use pulsar_bt::{BtAction, BtHandle, Playback};
use pulsar_core::{ClockShot, UiState, now_ms};
use pulsar_esphome::{
    ActionId, AnnounceRequest, ButtonId, SensorId, TextSensorId, TimerEvent, TimerInfo, VaEvent,
};
use pulsar_lan::arbiter::Claim;
use pulsar_media::{Channel, PlayId, PlayState};
use pulsar_sendspin::Transport;

use super::logic::{self, COMMAND_AFTER_WAKE_MS, HaTimer, Phase, VoiceCommand};
use super::speech_numbers;
use super::{
    Controller, LISTEN_TIMEOUT_MS, PROCESS_TIMEOUT_MS, Pending, SOUNDS, SPEAKER_UNKNOWN,
    TIMER_RING_MAX_MS, Tk,
};

enum PipelineStart {
    Button,
    Automatic,
    WakeWord,
    Arbitrated(String),
}

/// Отзвук сигнала начала реплики в комнате после конца его воспроизведения, мс.
const SPEAKER_SOUND_TAIL_MS: i64 = 100;

impl Controller {
    fn arbitration_on(&self) -> bool {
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
            Pending::Announce { conv, seq } => {
                // Exactly once per announcement, also when cut short.
                self.api.voice_announce_finished(ok);
                if seq == self.announce_seq {
                    self.announcing = false;
                    if ok
                        && conv
                        && self.phase == Phase::Idle
                        && !self.timer_ringing
                        && !self.mic_muted()
                    {
                        self.start_pipeline(PipelineStart::Automatic, Vec::new());
                    }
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
            "voice assistant {}",
            if subscribed {
                "subscribed"
            } else {
                "unsubscribed"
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
        if matches!(self.phase, Phase::Listening | Phase::Processing) {
            self.finish_interaction();
        }
    }

    // ---------------- wake word ----------------

    pub(super) fn on_wake(&mut self, phrase: &str, level_db: f32, preroll: Vec<i16>) {
        if self.mic_muted() || self.active_wake_word.is_empty() {
            return;
        }
        info!("wake word '{phrase}', level {level_db:.1} dB");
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
        if self.enroll_active && self.phase != Phase::Listening && self.phase != Phase::Processing {
            return self.enroll_wake(level_db, preroll);
        }
        if matches!(self.phase, Phase::Listening | Phase::Processing) || self.arbitrating {
            return;
        }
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
            info!(
                "wake word: {} answers ({}{:.1} dB, ours {:.1} dB)",
                best.station,
                if best.busy { "busy, " } else { "" },
                best.level_db,
                self.arb_level
            );
            // Its command spotter would still act on "Алиса, громче" if it sounds or owns music.
            self.commands_blocked_until_ms = now_ms() + COMMAND_AFTER_WAKE_MS;
            self.update_ui();
            return;
        }
        info!("wake word: this station answers ({peers} other station(s) heard it)");
        if logic::command_of(&command).is_some() {
            // Подтверждённый wake допускает локальный Bluetooth даже без голосового клиента.
            self.open_bluetooth_voice_window();
            self.mic.set_streaming(false);
            self.update_ui();
            return self.on_command(&command, voice);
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
        if self.mic_muted() {
            return;
        }
        // The button, a continued conversation or HA's start_conversation win.
        self.cancel_arbitration();
        self.timers.cancel(Tk::FollowupWait);
        self.enroll_phrase_abort();
        if !self.api.voice_subscribed() {
            warn!("wake ignored: Home Assistant voice assistant not subscribed");
            self.show_ui(UiState::Error);
            self.timers.set(Tk::UiAfterNotSubscribed, 1500);
            return;
        }
        let explicit = !matches!(start, PipelineStart::Automatic);
        let phrase = match start {
            PipelineStart::WakeWord => logic::wake_word_phrase(&self.active_wake_word).to_owned(),
            PipelineStart::Arbitrated(phrase) => phrase,
            PipelineStart::Button | PipelineStart::Automatic => String::new(),
        };
        info!("starting voice pipeline (wake='{phrase}')");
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
        let wake_sound =
            self.st.wake_sound && (explicit || !self.announcing && !self.closing_earcon);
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
        self.voice_run = self.api.voice_request_start(phrase);
        self.speaker_begin(&preroll);
        // HA drops audio queued before the start and queues what follows it on the same
        // connection.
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
            info!("voice event {code}");
        }
        if !self.run.accept(ev) {
            debug!("voice event {code}: from the replaced run, ignored");
            return;
        }
        if self.phase == Phase::Idle {
            // The run of a dialog that already ended; it is being stopped. A TTS_START that got
            // out before the stop still leaves HA waiting for the answer's report.
            if ev == VaEvent::TtsStart {
                self.tts_report_owed = true;
                self.send_tts_report(false);
            }
            debug!("voice event {code}: dialog already ended, ignored");
            return;
        }
        self.followup
            .on_event(ev, get("continue_conversation") == "1");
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
                if let Some(speaker) = &self.speaker {
                    speaker.speech_start();
                }
            }
            VaEvent::SttVadEnd | VaEvent::SttEnd => {
                self.speaker_end();
                if ev == VaEvent::SttEnd
                    && matches!(self.phase, Phase::Listening | Phase::Processing)
                    && logic::stt_stop(get("text"))
                {
                    info!("voice command: stop word in STT text");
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
                let error = get("code");
                self.followup.record_error(error);
                // HA accepts one wake word phrase per 2 s across satellites: another one answers.
                if error == "duplicate_wake_up_detected" {
                    info!(
                        "pipeline: another satellite answers this wake word (HA duplicate wake-up)"
                    );
                    self.stop_streaming();
                } else if self.followup.silent(error) {
                    info!("follow-up: nothing said, conversation ends");
                    self.stop_streaming();
                } else {
                    warn!("pipeline error: {error} {}", get("message"));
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
                self.speaker_end();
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

    fn play_tts(&mut self) {
        if self.tts_played || self.tts_url.is_empty() {
            return;
        }
        self.tts_played = true;
        self.phase = Phase::Speaking;
        self.update_ui();
        let url = self.tts_url.clone();
        let dialog = self.dialog;
        self.play_announce(vec![url], Pending::Tts { dialog });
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
        info!("pipeline: answer finished reported to HA (ok={ok})");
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
    pub(super) fn abort_dialog(&mut self, why: &str) {
        warn!("voice pipeline: {why}");
        self.error_shown = true;
        self.show_ui(UiState::Error);
        self.finish_interaction();
    }

    pub(super) fn on_voice_start_failed(&mut self, run: u64) {
        if run != self.voice_run || !matches!(self.phase, Phase::Listening | Phase::Processing) {
            return;
        }
        self.run.awaiting_run_start = false; // no run follows
        self.abort_dialog("Home Assistant refused to start it");
    }

    pub(super) fn on_voice_audio_overflow(&mut self, run: u64) {
        if run != self.voice_run || !matches!(self.phase, Phase::Listening | Phase::Processing) {
            return;
        }
        self.stop_sent = true; // by the server itself
        self.abort_dialog("network too slow for the microphone audio");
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
            self.closing_earcon,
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
        info!(
            "announce: '{}'{}",
            req.text,
            if self.phase == Phase::Idle {
                ""
            } else {
                " (during a dialog)"
            }
        );
        let mut urls = Vec::with_capacity(2);
        if !req.preannounce_media_id.is_empty() {
            urls.push(req.preannounce_media_id);
        }
        urls.push(req.media_id);
        self.announcing = true;
        self.announce_seq += 1;
        let seq = self.announce_seq;
        self.update_duck();
        self.update_ui();
        self.publish_media();
        self.play_announce(
            urls,
            Pending::Announce {
                conv: req.start_conversation,
                seq,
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
            "timer {} '{}' ({}) left={} active={}",
            t.event as u32,
            t.name,
            t.id,
            t.seconds_left,
            u8::from(t.is_active)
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
    pub(super) fn on_command(&mut self, word: &str, held: bool) {
        // Слово из записываемой фразы — не команда.
        if self.mic_muted() || word.is_empty() || self.enroll_phrase.is_some() {
            return;
        }
        let now = now_ms();
        let command = logic::command_of(word)
            .filter(|c| !matches!(c, VoiceCommand::Bluetooth(_)) || self.bt.is_some());
        if command.is_none() && self.bt.is_none() {
            return;
        }
        if now < self.commands_blocked_until_ms {
            info!("voice command '{word}' ignored: another station answers this wake word");
            return;
        }
        if self.arbitrating {
            // Первое слово расходует одноразовое окно Bluetooth, даже если это другая команда.
            if (self.bt.is_some() && self.arb_command.is_empty())
                || (self.bt.is_none() && command.is_some())
            {
                self.arb_command = word.to_owned();
                info!("voice command '{word}' held until the wake arbitration ends");
            }
            return;
        }
        let after_wake =
            logic::after_wake(self.phase, self.wake_dialog, now, self.listen_started_ms);
        let voice_wake = held || after_wake;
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
        let owns_music = self.owns_music()
            || bluetooth_action.is_some()
            || (matches!(c, VoiceCommand::Louder | VoiceCommand::Quieter)
                && self.bluetooth_playback().is_some());
        if !logic::command_allowed(c, wake, in_dialog, sounding, owns_music) {
            if in_dialog {
                info!("voice command '{word}' ignored: part of the request");
            } else {
                info!("voice command '{word}' ignored: not for this station");
            }
            return;
        }
        info!(
            "voice command '{word}'{}",
            if after_wake {
                " (after wake word, HA pipeline cancelled)"
            } else if wake {
                " (after wake word)"
            } else if in_dialog {
                " (in a dialog)"
            } else {
                ""
            }
        );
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
                    info!("'{word}' ignored: no Sendspin queue to skip in");
                }
            }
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

// ---------------- speaker ----------------

impl Controller {
    /// Прошлого говорящего сбрасываем сразу, чтобы ответ не достался ему.
    fn speaker_begin(&mut self, preroll: &[i16]) {
        let Some(speaker) = &self.speaker else {
            return;
        };
        self.speaker_seq = speaker.begin();
        speaker.audio(preroll.to_vec());
        self.api
            .publish_text_sensor(TextSensorId::Speaker, SPEAKER_UNKNOWN);
    }

    /// Звук идёт в узнавание: сигнал начала реплики отзвучал. Иначе его остаток попадал и в
    /// образцы, и в узнавание, и почти тихая реплика совпадала с голосом на 0,9 (поле 2026-11-15).
    pub(super) fn speaker_hears(&self) -> bool {
        self.speaker_hold.is_none() && now_ms() >= self.speaker_resume_ms
    }

    /// Сигнал начала реплики отзвучал или прерван.
    pub(super) fn speaker_sound_done(&mut self, id: PlayId) {
        if self.speaker_hold == Some(id) {
            self.speaker_hold = None;
            self.speaker_resume_ms = now_ms() + SPEAKER_SOUND_TAIL_MS;
        }
    }

    fn speaker_end(&self) {
        if let Some(speaker) = &self.speaker {
            speaker.end();
        }
    }

    pub(super) fn on_speaker_action(&mut self, id: ActionId, name: String) {
        let Some(speaker) = &self.speaker else {
            return;
        };
        if !pulsar_audio::speaker::valid_name(&name) {
            warn!("speaker: bad name '{name}'");
            return;
        }
        info!("speaker: {id:?} '{name}'");
        if id == ActionId::SpeakerEnroll {
            speaker.enroll(name);
            self.enroll_active = true;
            self.timers.set(Tk::EnrollExpire, ENROLL_EXPIRE_MS);
        } else {
            speaker.forget(name);
        }
    }

    pub(super) fn on_voice_button(&mut self, id: ButtonId) {
        if self.speaker.is_none() {
            return;
        }
        if id == ButtonId::VoiceCancel {
            if let Some(speaker) = &self.speaker {
                speaker.cancel(false);
            }
            return;
        }
        if !pulsar_audio::speaker::valid_name(&self.voice_name) {
            warn!("speaker: bad name '{}'", self.voice_name);
            return self.enroll_publish(EnrollView {
                active: self.enroll_view.as_ref().and_then(|v| v.active.clone()),
                note: EnrollNote::BadName,
                sound: None,
            });
        }
        let action = if id == ButtonId::VoiceStart {
            ActionId::SpeakerEnroll
        } else {
            ActionId::SpeakerForget
        };
        self.on_speaker_action(action, self.voice_name.clone());
    }

    /// Фраза идёт в образец, а не в конвейер HA: агент не выполняет сказанное. Как при звонке
    /// таймера, станция занимает очередь, чтобы соседние не начали диалог.
    fn enroll_wake(&mut self, level_db: f32, preroll: Vec<i16>) {
        if self.enroll_phrase.is_some() {
            return;
        }
        self.cancel_arbitration();
        if self.arbitration_on() {
            self.arbiter
                .claim(&self.st.wake_word, level_db, true, false);
        }
        if self.phase == Phase::Speaking {
            // Иначе поздний Done ответа завершит диалог и выключит микрофон посреди фразы.
            self.interrupt_speech();
            self.finish_interaction();
        } else if self.announcing {
            self.interrupt_speech();
        }
        let Some(speaker) = &self.speaker else {
            return;
        };
        self.speaker_seq = speaker.begin_sample();
        let mut endpointer = Endpointer::new();
        endpointer.feed(&preroll);
        speaker.audio(preroll);
        self.enroll_phrase = Some(endpointer);
        self.mic.set_streaming(true);
        self.timers.set(Tk::EnrollPhrase, PHRASE_MAX_MS);
        let sound = format!("{SOUNDS}{}", self.model.wake_sound);
        self.speaker_hold = Some(self.player.play(Channel::Announce, vec![sound]));
        self.update_duck();
        self.update_ui();
    }

    pub(super) fn enroll_audio(&mut self, pcm: Vec<i16>) {
        let hears = self.speaker_hears();
        let Some(endpointer) = &mut self.enroll_phrase else {
            return;
        };
        let ended = endpointer.feed(&pcm);
        if let Some(speaker) = &self.speaker
            && hears
        {
            speaker.audio(pcm);
        }
        if ended {
            self.enroll_phrase_end();
        }
    }

    pub(super) fn enroll_phrase_end(&mut self) {
        if self.enroll_phrase.is_none() {
            return;
        }
        self.enroll_phrase_abort();
        self.speaker_end();
    }

    /// Законченный образец решит рабочий поток, незаконченный отбросится при следующем начале.
    pub(super) fn enroll_phrase_abort(&mut self) {
        if self.enroll_phrase.take().is_none() {
            return;
        }
        self.timers.cancel(Tk::EnrollPhrase);
        self.mic.set_streaming(self.arbitrating);
        self.update_duck();
        self.update_ui();
    }

    /// Сбрасываем и здесь: рабочий поток мог уже завершиться, и ответа от него не будет.
    pub(super) fn enroll_expired(&mut self) {
        if let Some(speaker) = &self.speaker {
            speaker.cancel(true);
        }
        self.enroll_active = false;
        self.enroll_phrase_abort();
    }

    /// Рабочий поток завершился: записи больше нет, активационное слово снова идёт в диалог.
    pub(super) fn speaker_lost(&mut self) {
        self.rx.speaker = None;
        self.speaker = None;
        self.enroll_active = false;
        self.timers.cancel(Tk::EnrollExpire);
        self.enroll_phrase_abort();
    }

    fn enroll_publish(&mut self, view: EnrollView) {
        let wake = if self.st.wake_word == "yandex" {
            "Яндекс"
        } else {
            "Алиса"
        };
        let text = pulsar_audio::speaker::prompt(&view, wake);
        let done = view.active.as_ref().map_or(0, |(_, done)| *done);
        self.api
            .publish_text_sensor(TextSensorId::VoicePrompt, &text);
        #[allow(clippy::cast_precision_loss)]
        self.api
            .publish_sensor(SensorId::VoiceProgress, done as f32);
        self.enroll_view = Some(view);
    }

    fn enroll_sound(&mut self, sound: EnrollSound) {
        let one = |name: &str| format!("{SOUNDS}{name}");
        let paths = match sound {
            EnrollSound::Accepted => vec![one(self.model.volume_sound)],
            EnrollSound::Saved => vec![one(self.model.volume_sound), one(self.model.volume_sound)],
            EnrollSound::Rejected => vec![one(self.model.cancel_sound)],
        };
        self.closing_earcon = true;
        self.earcon_seq += 1;
        let seq = self.earcon_seq;
        self.play_announce(paths, Pending::Earcon { seq });
        self.update_duck();
    }

    pub(super) fn on_speaker(&mut self, ev: SpeakerEvent) {
        match ev {
            SpeakerEvent::Identified { seq, found, detail } => {
                if seq != self.speaker_seq {
                    return;
                }
                let name = found.as_ref().map_or(SPEAKER_UNKNOWN, |m| m.name.as_str());
                info!("speaker: {name} ({detail})");
                self.api.publish_text_sensor(TextSensorId::Speaker, name);
            }
            SpeakerEvent::Early { seq, found } => {
                if seq == self.speaker_seq {
                    let name = found.as_ref().map_or(SPEAKER_UNKNOWN, |m| m.name.as_str());
                    self.api.publish_text_sensor(TextSensorId::Speaker, name);
                }
            }
            SpeakerEvent::Status(text) => {
                self.api
                    .publish_text_sensor(TextSensorId::SpeakerStatus, &text);
            }
            SpeakerEvent::Enroll(view) => {
                self.enroll_active = view.active.is_some();
                if self.enroll_active {
                    // Сам wake word и слишком короткая фраза срок не продлевают: иначе телевизор
                    // держал бы запись открытой, и станция не отвечала бы на фразы.
                    if view.sound.is_some() && view.note != EnrollNote::TooShort {
                        self.timers.set(Tk::EnrollExpire, ENROLL_EXPIRE_MS);
                    }
                } else {
                    self.timers.cancel(Tk::EnrollExpire);
                    self.enroll_phrase_abort();
                }
                if let Some(sound) = view.sound {
                    self.enroll_sound(sound);
                }
                self.enroll_publish(view);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn voice_name_limit_matches_the_gallery() {
        assert_eq!(
            pulsar_esphome::VOICE_NAME_MAX_CHARS as usize,
            pulsar_audio::speaker::MAX_NAME_CHARS
        );
    }
}
