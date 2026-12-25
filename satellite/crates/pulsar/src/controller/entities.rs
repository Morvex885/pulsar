//! HA connection and entities, buttons, the light sensor, Zigbee and updates (controller.cpp
//! "HA connection", "entities", "updates").

use log::{error, info, warn};
use pulsar_audio::ModelId;
use pulsar_bt::{BtAction, BtEvent};
use pulsar_core::i18n::{Language, language, set_language};
use pulsar_core::now_ms;
use pulsar_esphome::{
    ActionId, ApiEvent, BinarySensorId, ButtonId, EventId, LightState, NumberId, SelectId,
    SensorId, SwitchId, TextId, TextSensorId, UpdateCommand, UpdateState,
};
use pulsar_hw::{Button, InputEvent, Press};
use pulsar_media::Channel;
use pulsar_update::UpdateEvent;
use pulsar_zigbee::{Mode, ZigbeeEvent};

use super::logic::{self, AutoUpdate, cxx_clamp, cxx_max, cxx_min};
use super::{
    Controller, ExitReason, Tk, UPDATE_IDLE_RETRY_MS, clock_face_index, light_rgb, model_dir,
};
use crate::messages;
use crate::version::VERSION;

impl Controller {
    pub(super) fn on_api(&mut self, ev: ApiEvent) {
        // Уже распознанный «Стоп» должен опередить подтверждение образца и Done.
        // Для отключения микрофона и других команд API приоритет над PCM сохраняется.
        if self.sample_pending()
            && matches!(
                ev,
                ApiEvent::SpeakerRequest { .. } | ApiEvent::VoiceEvent { .. }
            )
        {
            let pending = self.rx.frontend.as_ref().map_or(0, |rx| rx.len());
            for _ in 0..pending {
                let Some(event) = self.rx.frontend.as_mut().and_then(|rx| rx.try_recv().ok())
                else {
                    break;
                };
                self.on_frontend(event);
            }
        }
        match ev {
            ApiEvent::ClientConnected { client_info } => self.on_client_connected(&client_info),
            ApiEvent::ClientDisconnected => {
                warn!("{}", messages::ha_disconnected(language()));
                self.voice_link_lost();
            }
            ApiEvent::VoiceSubscribed(s) => self.on_voice_subscribed(s),
            ApiEvent::SpeakerRequest {
                client,
                call_id,
                encrypted,
                payload,
            } => self.speaker_request(
                pulsar_audio::speaker::Ticket {
                    client,
                    call_id,
                    encrypted,
                },
                &payload,
            ),
            ApiEvent::VoiceEvent { event, data } => self.on_voice_event(event, &data),
            ApiEvent::Announce(req) => self.on_announce(req),
            ApiEvent::Timer(t) => self.on_timer_event(t),
            ApiEvent::ActiveWakeWords {
                request,
                id,
                second,
            } => self.on_active_wake_words(request, id, second),
            ApiEvent::MediaCommand(cmd) => self.on_media_command(cmd),
            ApiEvent::Switch(id, on) => self.on_switch(id, on),
            ApiEvent::Button(id) => self.on_button(id),
            ApiEvent::Light {
                state,
                transition_ms,
            } => self.on_light(state, transition_ms),
            ApiEvent::Number(id, v) => self.on_number(id, v),
            ApiEvent::Text(id, s) => self.on_text(id, s),
            ApiEvent::Select(id, s) => self.on_select(id, s),
            ApiEvent::Action { id, value, seconds } => self.on_action(id, value, seconds),
            ApiEvent::LedShow {
                effect,
                color,
                seconds,
            } => self.on_led_show(effect, &color, seconds),
            ApiEvent::Bt { action } => self.on_bt_action(&action),
            ApiEvent::Time { epoch, posix_tz } => self.on_time(epoch, &posix_tz),
            ApiEvent::Restart => self.on_restart(),
            ApiEvent::VoiceStartFailed { run } => self.on_voice_start_failed(run),
            ApiEvent::VoiceAudioOverflow { run } => self.on_voice_audio_overflow(run),
            ApiEvent::Update(cmd) => self.on_update(cmd),
            ApiEvent::MdnsTxtChanged(txt) => {
                if let Some(m) = &self.mdns {
                    m.set_txt("_esphomelib._tcp", txt);
                }
            }
        }
    }

    fn on_client_connected(&mut self, client_info: &str) {
        info!("{}", messages::ha_connected(language(), client_info));
        self.error_shown = false;
        self.publish_media();
        self.publish_microphones();
        let api = &self.api;
        api.publish_switch(SwitchId::Clock, self.st.clock_on);
        api.publish_switch(SwitchId::ClockColonBlink, self.st.clock_colon_blink);
        api.publish_switch(SwitchId::ClockAutoBrightness, self.st.clock_auto_brightness);
        api.publish_switch(SwitchId::ClockSpokenNumbers, self.st.clock_spoken_numbers);
        api.publish_switch(SwitchId::AutoUpdate, self.st.auto_update);
        api.publish_switch(SwitchId::NearestAnswers, self.st.nearest_answers);
        api.publish_switch(SwitchId::VoiceIndication, self.st.voice_indication);
        api.publish_switch(SwitchId::WakeSound, self.st.wake_sound);
        self.publish_update();
        let api = &self.api;
        api.publish_binary_sensor(BinarySensorId::HwMicMute, self.hw_mic_muted);
        api.publish_number(NumberId::ClockBrightness, self.st.clock_brightness * 100.0);
        api.publish_number(NumberId::ClockScroll, self.st.clock_scroll_ms as f32);
        api.publish_text(TextId::ClockText, &self.clock_text);
        api.publish_text(
            TextId::CustomWakeWord,
            &logic::local_phrase(&self.wake_draft),
        );
        api.publish_select(SelectId::ClockFace, &self.clock_face);
        api.publish_number(NumberId::LedSpeed, self.st.led_speed);
        api.publish_number(
            NumberId::FollowupDuration,
            self.st.followup_duration_s as f32,
        );
        api.publish_number(
            NumberId::CommandOffset,
            self.st.command_start_offset_ms as f32,
        );
        api.publish_number(NumberId::MicGain, self.st.mic_gain_db as f32);
        api.publish_number(NumberId::AssistGain, self.st.assist_gain_db as f32);
        api.publish_select(SelectId::MusicViz, &self.st.music_viz);
        api.publish_select(SelectId::ThinkingSound, self.st.thinking_sound_label());
        api.publish_select(SelectId::ClockMusic, &self.st.clock_music);
        api.publish_select(SelectId::ClockFormat, &self.st.clock_format);
        api.publish_select(SelectId::Language, self.st.language.label());
        api.publish_select(SelectId::CaseColor, self.case_color_option());
        if let Some(z) = &self.zigbee {
            api.publish_select(
                SelectId::ZigbeeMode,
                pulsar_zigbee::role(self.st.zigbee_role).label,
            );
            // Not through the "zigbee: …" dedup of Changed: its cache stays as it is.
            api.publish_text_sensor(TextSensorId::Zigbee, &z.status());
        }
        if let Some(bt) = &self.bt {
            let state = bt.state();
            api.publish_switch(SwitchId::Bluetooth, state.enabled);
            api.publish_text_sensor(TextSensorId::Bluetooth, &state.status);
        }
        api.publish_light(&self.st.light);
        if self.last_lux_published >= 0.0 {
            api.publish_sensor(SensorId::Illuminance, self.last_lux_published);
        }
    }

    fn case_color_option(&self) -> &str {
        if self.st.led_case_color.is_empty() {
            "None"
        } else {
            &self.st.led_case_color
        }
    }

    fn on_time(&mut self, epoch: u32, tz: &str) {
        if !tz.is_empty() {
            // Only on a change: setenv races with threads reading the environment (GLib).
            if tz != self.applied_tz {
                pulsar_core::tz::set_tz(tz);
                self.applied_tz = tz.to_owned();
            }
            if tz != self.st.tz {
                self.st.tz = tz.to_owned();
                self.persist();
            }
        }
        info!("{}", messages::ha_time(language(), epoch, tz));
    }

    fn on_restart(&mut self) {
        // A restart cuts the upload short (the shutdown watchdog does not wait ~25 s); the radio
        // would be written again on the next start, but stays without Zigbee meanwhile.
        if self.zigbee_flashing() {
            warn!("{}", messages::ha_restart_refused(language()));
            return;
        }
        warn!("{}", messages::ha_restart(language()));
        self.exit = Some(ExitReason::Restart);
    }

    fn on_switch(&mut self, id: SwitchId, state: bool) {
        match id {
            SwitchId::Microphones => {
                self.st.mic_muted =
                    logic::sw_mute_after_switch(state, self.st.mic_muted, self.hw_mic_muted);
                if !state {
                    self.cut_microphone();
                }
                self.update_detection();
                self.update_ui();
                // The actual state, not the command: "on" under the button mute comes back off.
                self.publish_microphones();
                // Privacy: a mute must not be undone by a power cut right after it. A failed
                // write is logged and stays pending; the mute itself is in effect either way.
                let _ = self.persist_now();
                return;
            }
            SwitchId::Clock => {
                self.st.clock_on = state;
                self.clock.set_enabled(state);
                self.update_music();
            }
            SwitchId::ClockAutoBrightness => {
                self.st.clock_auto_brightness = state;
                self.clock.set_auto_brightness(state);
            }
            SwitchId::ClockColonBlink => {
                self.st.clock_colon_blink = state;
                self.clock.set_colon_blink(state);
            }
            SwitchId::WakeSound => self.st.wake_sound = state,
            SwitchId::ClockSpokenNumbers => {
                self.st.clock_spoken_numbers = state;
                if !state {
                    self.clear_speech_display();
                }
            }
            SwitchId::AutoUpdate => self.st.auto_update = state,
            SwitchId::NearestAnswers => self.st.nearest_answers = state,
            SwitchId::VoiceIndication => {
                self.st.voice_indication = state;
                self.leds.set_voice_indication(state);
                self.clock.set_voice_indication(state);
            }
            SwitchId::Bluetooth => return self.set_bluetooth(state),
        }
        self.api.publish_switch(id, state);
        self.persist();
        if id == SwitchId::AutoUpdate {
            self.maybe_auto_update();
        }
    }

    /// "Microphones" is on while the speaker listens: neither the mute from HA nor the mute
    /// button's.
    fn publish_microphones(&self) {
        self.api
            .publish_switch(SwitchId::Microphones, !self.mic_muted());
    }

    fn on_number(&mut self, id: NumberId, value: f32) {
        match id {
            NumberId::ClockBrightness => {
                self.st.clock_brightness = cxx_min(100.0, cxx_max(0.0, value)) / 100.0;
                self.clock.set_brightness(self.st.clock_brightness);
                self.api
                    .publish_number(id, self.st.clock_brightness * 100.0);
            }
            NumberId::ClockScroll => {
                // C++ int(lround(value / 50)) * 50 (Rust saturates where C++ is undefined).
                let steps = (value / 50.0).round() as i64 as i32;
                self.st.clock_scroll_ms = steps.wrapping_mul(50).clamp(100, 2000);
                self.clock.set_scroll_ms(self.st.clock_scroll_ms);
                self.api.publish_number(id, self.st.clock_scroll_ms as f32);
            }
            NumberId::FollowupDuration => {
                let Some(s) = pulsar_esphome::followup_duration_s(value) else {
                    return;
                };
                self.st.followup_duration_s = s;
                self.api.publish_number(id, s as f32);
                // Ожидание открыто и до STT_START, и без таймера: проверяется по флагу, не по Tk.
                if s == 0
                    && self.phase == logic::Phase::Listening
                    && self.followup.awaiting_speech()
                {
                    info!("{}", messages::followup_disabled(language()));
                    self.end_silent_followup();
                }
            }
            NumberId::LedSpeed => {
                self.st.led_speed = cxx_clamp(value, 0.25, 4.0);
                self.leds.set_speed(self.st.led_speed);
                self.api.publish_number(id, self.st.led_speed);
            }
            NumberId::CommandOffset => {
                let Some(ms) = pulsar_esphome::command_offset_ms(value) else {
                    return;
                };
                self.st.command_start_offset_ms = ms;
                self.mic.set_command_offset(ms);
                self.api.publish_number(id, ms as f32);
            }
            NumberId::MicGain => {
                let Some(db) = pulsar_esphome::mic_gain_db(value) else {
                    return;
                };
                self.st.mic_gain_db = db;
                self.mic.set_mic_gain(db);
                self.api.publish_number(id, db as f32);
            }
            NumberId::AssistGain => {
                let Some(db) = pulsar_esphome::assist_gain_db(value) else {
                    return;
                };
                self.st.assist_gain_db = db;
                self.player.set_assist_gain_db(db);
                self.api.publish_number(id, db as f32);
            }
        }
        self.persist();
    }

    fn on_text(&mut self, id: TextId, value: String) {
        if id == TextId::CustomWakeWord {
            self.wake_draft = value.trim().to_lowercase();
            self.api.publish_text(
                TextId::CustomWakeWord,
                &logic::local_phrase(&self.wake_draft),
            );
            self.api.publish_text_sensor(
                TextSensorId::WakeStatus,
                if pulsar_core::i18n::language() == pulsar_core::i18n::Language::Ru {
                    "Нажмите «Добавить» или «Удалить»"
                } else {
                    "Press Add or Delete"
                },
            );
            return;
        }
        self.clock.set_text(value.clone());
        self.api.publish_text(id, &value);
        // Text and face replace each other on the display; the clock already dropped the face.
        let clears_face = !value.is_empty() && self.clock_face != "None";
        self.clock_text = value;
        if clears_face {
            self.clock_face = "None".into();
            self.api
                .publish_select(SelectId::ClockFace, &self.clock_face);
        }
    }

    fn on_select(&mut self, id: SelectId, option: String) {
        match id {
            SelectId::Language => {
                if let Some(lang) = Language::from_label(&option)
                    && lang != self.st.language
                {
                    self.st.language = lang;
                    set_language(lang);
                    let _ = self.persist_now();
                    // Повторный on_bt может включить звук и изменить источник аудио.
                    if let Some(status) = self.bt.as_ref().and_then(|bt| bt.error_status()) {
                        self.api
                            .publish_text_sensor(TextSensorId::Bluetooth, &status);
                    }
                    if let Some(status) = self.zigbee.as_ref().and_then(|z| z.error_status()) {
                        self.api.publish_text_sensor(TextSensorId::Zigbee, &status);
                        self.zigbee_status = status;
                    }
                }
                self.api.publish_select(id, self.st.language.label());
            }
            SelectId::ZigbeeMode => {
                if self.zigbee.is_none() {
                    return;
                }
                let role = pulsar_zigbee::ROLES
                    .iter()
                    .find(|r| r.label == option)
                    .map_or(self.st.zigbee_role, |r| r.mode);
                if role == self.st.zigbee_role {
                    return self.api.publish_select(id, pulsar_zigbee::role(role).label);
                }
                // The role starts with the daemon, which writes the radio firmware it needs; the
                // coordinator's mDNS advertisement is only made in that role.
                warn!(
                    "{}",
                    messages::zigbee_role(language(), pulsar_zigbee::role(role).name)
                );
                self.st.zigbee_role = role;
                self.st.zigbee_flash_failed = 0;
                // Before the restart: the next start acts on the role. A failed write stays
                // pending for the exit flush after run().
                let _ = self.persist_now();
                self.api.publish_select(id, pulsar_zigbee::role(role).label);
                self.exit = Some(ExitReason::ZigbeeRoleChanged);
            }
            SelectId::ThinkingSound => {
                if self.st.set_thinking_sound(&option) {
                    self.thinking_sound_changed();
                    self.persist();
                }
                self.api.publish_select(id, self.st.thinking_sound_label());
            }
            SelectId::MusicViz => {
                self.leds.set_music_style(option.clone());
                self.api.publish_select(id, &option);
                self.st.music_viz = option;
                self.persist();
                self.update_music();
            }
            SelectId::ClockMusic => {
                self.clock.set_music_style(option.clone());
                self.api.publish_select(id, &option);
                self.st.clock_music = option;
                self.persist();
                self.update_music();
            }
            SelectId::ClockFormat => {
                self.clock.set_time_format(option.clone());
                self.api.publish_select(id, &option);
                self.st.clock_format = option;
                self.persist();
            }
            SelectId::CaseColor => {
                let stem = if option == "None" { "" } else { &option };
                self.st.led_case_color = if self.leds.set_case_color(stem) {
                    stem.to_owned()
                } else {
                    String::new()
                };
                self.api.publish_select(id, self.case_color_option());
                self.persist();
            }
            SelectId::ClockFace => {
                self.clock.set_face(clock_face_index(&option));
                self.api.publish_select(id, &option);
                let clears_text = option != "None" && !self.clock_text.is_empty();
                self.clock_face = option;
                if clears_text {
                    self.clock_text.clear();
                    self.api.publish_text(TextId::ClockText, &self.clock_text);
                }
            }
        }
    }

    fn edit_wake(&mut self, add: bool) {
        use pulsar_audio::engine::{active_phrases, add_phrase, remove_phrase};
        let ru = pulsar_core::i18n::language() == pulsar_core::i18n::Language::Ru;
        let name = &self.wake_draft;
        let active =
            self.active_wake_word == super::CUSTOM_ID || self.st.wake_word == super::CUSTOM_ID;
        let status = if self.phase != super::Phase::Idle
            || self.announcing
            || self.arbitrating
            || self.wake_switch.pending()
        {
            if ru {
                "Колонка занята, повторите позже"
            } else {
                "Busy, retry later"
            }
        } else if add && matches!(name.as_str(), "алиса" | "яндекс") {
            if ru {
                "Выберите штатную фразу из списка"
            } else {
                "Select the built-in wake word"
            }
        } else if name.is_empty() {
            if ru {
                "Сначала заполните «Слова · Ввод фразы» и нажмите Enter"
            } else {
                "Enter a wake word"
            }
        } else if !add && active && active_phrases().contains(name) {
            if ru {
                "Сначала выберите другую фразу у ассистента"
            } else {
                "Select another wake word first"
            }
        } else if let Some(saved) = if add {
            add_phrase(name)
        } else {
            remove_phrase(name, active)
        } {
            self.wake_draft.clear();
            self.api.publish_text(TextId::CustomWakeWord, "");
            let info = super::local_word(saved);
            let status = match (ru, add) {
                (true, true) => "Сохранено. Выберите фразу у ассистента",
                (true, false) => "Слово удалено",
                (false, true) => "Saved. Select the wake word for an assistant",
                (false, false) => "Wake word deleted",
            };
            self.api
                .publish_text_sensor(TextSensorId::WakeStatus, status);
            if add {
                self.api.register_wake_word(info);
            } else {
                self.api.remove_wake_word(info.id);
            }
            return;
        } else {
            match (ru, add) {
                (true, true) => "Ошибка записи. Нужно 4–18 букв с пробелами, до 32 фраз",
                (true, false) => "Фраза не найдена или недоступна для удаления",
                (false, true) => "Cannot save. Use 4–18 Russian characters, up to 32 phrases",
                (false, false) => "Phrase not found or cannot be deleted",
            }
        };
        self.api
            .publish_text_sensor(TextSensorId::WakeStatus, status);
    }

    fn on_button(&mut self, id: ButtonId) {
        if matches!(id, ButtonId::AddWake | ButtonId::DeleteWake) {
            return self.edit_wake(id == ButtonId::AddWake);
        }
        let Some(z) = &self.zigbee else {
            return;
        };
        if z.mode() != Mode::Router {
            warn!("{}", messages::zigbee_router_only(language()));
            return;
        }
        match id {
            ButtonId::ZigbeeJoin => z.join(),
            ButtonId::ZigbeeLeave => z.leave(),
            ButtonId::AddWake | ButtonId::DeleteWake => unreachable!(),
        }
    }

    fn on_action(&mut self, id: ActionId, value: String, seconds: i32) {
        let text = id == ActionId::ClockShowText;
        if text {
            info!("{}", messages::clock_text(language(), &value, seconds));
            self.clock.show_temporary_text(value, seconds);
        } else {
            info!("{}", messages::clock_face(language(), &value, seconds));
            self.clock
                .show_temporary_face(clock_face_index(&value), seconds);
        }
    }

    fn on_led_show(&mut self, effect: String, color: &str, seconds: i32) {
        if effect.is_empty() && color.is_empty() {
            return self.leds.clear_temporary();
        }
        let Some(rgb) = logic::parse_led_color(color) else {
            warn!("{}", messages::led_bad_colour(language(), color));
            return;
        };
        info!(
            "{}",
            messages::led_show(language(), &effect, rgb.r, rgb.g, rgb.b, seconds)
        );
        self.leds.show_temporary(effect, rgb, seconds);
    }

    fn on_light(&mut self, l: LightState, transition_ms: u32) {
        let effect = if l.effect == "None" {
            String::new()
        } else {
            l.effect.clone()
        };
        self.leds
            .set_user_light(l.on, light_rgb(&l), l.brightness, effect, transition_ms);
        self.st.light = l;
        self.persist();
        self.update_music();
    }

    fn on_active_wake_words(&mut self, request: u64, id: String, second: Option<String>) {
        let names: Vec<_> = std::iter::once(&id)
            .chain(second.iter())
            .filter_map(|s| s.strip_prefix("custom:").map(str::to_owned))
            .collect();
        let id = if names.is_empty() {
            id
        } else {
            super::CUSTOM_ID.to_owned()
        };
        if self.mic.frame() == 0 {
            // Запоминаем явный выбор для следующего запуска, но активного спотера нет.
            if names.is_empty() && self.st.remember_wake_word(&id) {
                self.wake_word_changed(&id);
            }
            self.api
                .set_active_wake_words(Some(request), Vec::new(), None);
            return;
        }
        info!("{}", messages::wake_requested(language(), &id));
        let req = self.mic.select_model(model_dir(&id), names);
        self.wake_switch.requested(req, request);
    }

    /// Запоминаем первую загруженную модель или применённый выбор HA, независимо от ACK.
    pub(super) fn on_wake_model(&mut self, req: Option<ModelId>, id: String, ok: bool) {
        if !ok && (req.is_some() || id.is_empty()) {
            warn!("{}", messages::wake_model_failed(language(), &id));
        }
        let (request, changed) = self.wake_switch.report(&mut self.st, req, &id, ok);
        if self.active_wake_word != id {
            self.active_wake_word.clone_from(&id);
        }
        if changed {
            self.wake_word_changed(&id);
        }
        let recovered = if self
            .unlisted_wake_word
            .as_ref()
            .is_some_and(|word| word.id == id)
        {
            self.unlisted_wake_word.take()
        } else {
            None
        };
        self.api.set_active_wake_words(
            request,
            if id.is_empty() {
                Vec::new()
            } else if id == super::CUSTOM_ID
                && model_dir(&id) == std::path::Path::new(super::CUSTOM_DIR)
            {
                pulsar_audio::engine::active_phrases()
                    .into_iter()
                    .map(|name| super::local_word(name).id)
                    .collect()
            } else {
                vec![id]
            },
            recovered,
        );
    }

    fn wake_word_changed(&mut self, id: &str) {
        info!("{}", messages::wake_changed(language(), id));
        self.persist();
    }

    fn cut_microphone(&mut self) {
        // Отключённый микрофон не должен ни завершать образец, ни публиковать совпадение.
        self.cancel_arbitration();
        self.cancel_enrollment(false);
        self.discard_question();
        self.identity_reset(true);
        if self.phase == logic::Phase::Listening {
            self.finish_interaction();
        }
    }

    // ---------------- buttons, sensors, Zigbee ----------------

    pub(super) fn on_input(&mut self, ev: InputEvent) {
        match ev {
            InputEvent::BluetoothPairing => self.set_bluetooth(true),
            InputEvent::PlayPause => self.bluetooth_play_pause_button(),
            InputEvent::Mute(m) | InputEvent::MuteSync(m) => {
                self.hw_mic_muted = m;
                if m {
                    self.cut_microphone();
                }
                info!("{}", messages::hardware_mic_mute(language(), u8::from(m)));
                self.api.publish_binary_sensor(BinarySensorId::HwMicMute, m);
                let sw_muted = logic::sw_mute_after_hw_event(self.st.mic_muted, ev);
                if sw_muted != self.st.mic_muted {
                    info!("{}", messages::ha_mic_unmute(language()));
                    self.st.mic_muted = sw_muted;
                    // A lost write leaves the speaker muted after a restart (the safe side).
                    self.persist();
                }
                self.publish_microphones();
                self.update_detection();
                self.update_ui();
            }
            InputEvent::MuteToggle => {
                let muted = !self.mic_muted();
                info!(
                    "{}",
                    if muted {
                        messages::mic_button_muted(language())
                    } else {
                        messages::mic_button_unmuted(language())
                    }
                );
                self.st.mic_muted = muted;
                if muted {
                    self.cut_microphone();
                }
                self.update_detection();
                self.update_ui();
                self.publish_microphones();
                // A write cut short by a power loss must not unmute the station.
                let _ = self.persist_now();
            }
            InputEvent::Button(Button::Action, p) => {
                self.api.fire_event(
                    EventId::Button,
                    if p == Press::Long {
                        "action_long"
                    } else {
                        "action"
                    },
                );
                if p == Press::Long {
                    return; // exposed to HA automations only
                }
                self.action_button();
            }
            InputEvent::Button(b, _) => {
                let up = b == Button::VolumeUp;
                self.api.fire_event(
                    EventId::Button,
                    if up { "volume_up" } else { "volume_down" },
                );
                self.set_volume(
                    pulsar_core::volume::step_level(self.model, self.st.volume, up),
                    true,
                );
            }
        }
    }

    pub(super) fn on_lux(&mut self, lux: f32) {
        self.clock.set_ambient_lux(lux);
        self.leds.set_ambient_lux(lux);
        let now = now_ms();
        if logic::publish_lux(lux, self.last_lux_published, self.last_lux_ms, now) {
            self.api.publish_sensor(SensorId::Illuminance, lux);
            self.last_lux_published = lux;
            self.last_lux_ms = now;
        }
    }

    /// Сразу после join()/leave() статус ещё может быть прежним.
    pub(super) fn on_zigbee(&mut self, ev: ZigbeeEvent) {
        match ev {
            ZigbeeEvent::Changed => {
                let Some(z) = &self.zigbee else {
                    return;
                };
                let s = z.status();
                if s == self.zigbee_status {
                    return;
                }
                info!("zigbee: {s}");
                self.api.publish_text_sensor(TextSensorId::Zigbee, &s);
                self.zigbee_status = s;
            }
            ZigbeeEvent::FlashOutcome { failed_version } => {
                if failed_version == self.st.zigbee_flash_failed {
                    return;
                }
                self.st.zigbee_flash_failed = failed_version;
                // An image the radio refused is not written again after a crash or restart. A
                // failed write stays pending (logged).
                let _ = self.persist_now();
            }
        }
    }

    pub(super) fn on_bt(&mut self, BtEvent::Changed { connection }: BtEvent) {
        let Some(bt) = &self.bt else { return };
        let state = bt.state();
        self.api.publish_switch(SwitchId::Bluetooth, state.enabled);
        self.api
            .publish_text_sensor(TextSensorId::Bluetooth, &state.status);
        if self.bt_connection != connection {
            self.bt_connection = connection;
            let connected = connection.is_some();
            self.leds.show_bt_link(connected);
            self.clock.play(if connected {
                pulsar_core::ClockShot::BluetoothConnected
            } else {
                pulsar_core::ClockShot::BluetoothDisconnected
            });
            self.play_bluetooth_cue(connected);
        }
        if state.admitted && self.bt_starts != state.starts {
            self.bt_starts = state.starts;
            if state.starts > self.audio_start {
                let bt = bt.clone();
                self.audio_start = state.starts;
                self.bluetooth_takes_audio();
                bt.admit(state.starts);
            } else {
                bt.preempt_before(self.audio_start);
            }
        }
        self.update_ui();
    }

    pub(super) fn set_bluetooth(&mut self, enabled: bool) {
        let Some(bt) = &self.bt else { return };
        bt.set_enabled(enabled);
        if self.st.bluetooth_enabled != enabled {
            self.st.bluetooth_enabled = enabled;
            let _ = self.persist_now();
        }
    }

    /// Аргумент "action" действия `bt`: on|off — тот же режим, что switch; остальное — AVRCP
    /// подключённому источнику.
    fn on_bt_action(&mut self, action: &str) {
        match action {
            "on" => self.set_bluetooth(true),
            "off" => self.set_bluetooth(false),
            _ => match (self.bt.as_ref(), BtAction::parse(action)) {
                (Some(bt), Some(a)) => bt.avr(a),
                (_, None) => warn!("{}", messages::bluetooth_unknown_action(language())),
                (None, _) => {}
            },
        }
    }

    // ---------------- updates ----------------

    pub(super) fn publish_update(&self) {
        let release = self.release.as_ref();
        let version = release.map_or("", |r| r.version.as_str());
        // latest == current hides the offer: nothing newer, or not checked yet.
        let offer = !version.is_empty() && pulsar_update::release_newer(version, VERSION).0;
        self.api.publish_update(&UpdateState {
            in_progress: self.update_installing,
            has_progress: self.update_installing,
            progress: self.update_progress,
            current_version: VERSION.into(),
            latest_version: if offer { version } else { VERSION }.into(),
            title: "pulsar".into(),
            release_summary: release
                // Не дублируем до 16 КиБ заметок на каждый процент в очереди голосового API.
                .filter(|_| offer && !self.update_installing)
                .map(|r| r.release_summary.clone())
                .unwrap_or_default(),
            release_url: release.map_or_else(String::new, |r| r.url.clone()),
        });
    }

    pub(super) fn check_update(&mut self) {
        // До обработки Checked нельзя потерять связь запроса установки с показанным тегом.
        if self.pending_check.is_none()
            && let Some(id) = self.updater.check()
        {
            self.pending_check = Some(logic::PendingCheck {
                id,
                requested: None,
            });
        }
    }

    fn release_version(&self) -> &str {
        self.release.as_ref().map_or("", |r| r.version.as_str())
    }

    fn idle_for_update(&self) -> bool {
        logic::idle_for_update(
            self.phase,
            self.announcing,
            self.timer_ringing,
            self.player.state(Channel::Music),
            self.sendspin_streaming(),
            self.bt.as_ref().is_some_and(|bt| bt.playing()),
            self.zigbee_flashing(),
            self.enroll_active || self.question_busy(),
        )
    }

    pub(super) fn maybe_auto_update(&mut self) {
        self.timers.cancel(Tk::UpdateRetry);
        match logic::auto_update(
            self.st.auto_update,
            self.release_version(),
            self.update_installing,
            VERSION,
            &self.st.update_attempt,
            self.idle_for_update(),
        ) {
            AutoUpdate::No => {}
            AutoUpdate::WaitIdle => self.timers.set(Tk::UpdateRetry, UPDATE_IDLE_RETRY_MS),
            AutoUpdate::Install => self.install_update(true),
        }
    }

    fn install_update(&mut self, automatic: bool) {
        // A check not handled yet would still replace the release (C++ busy() until then).
        if self.updater.busy() || self.update_installing || self.pending_check.is_some() {
            return;
        }
        if self.zigbee_flashing() {
            // The install ends with a restart.
            warn!("{}", messages::update_zigbee_busy(language()));
            return;
        }
        let binary = if let Some(path) =
            std::env::var_os("PULSAR_INSTALLED_BINARY").filter(|path| !path.is_empty())
        {
            use std::os::unix::fs::MetadataExt as _;

            // Супервизор может запустить бинарь через жёсткую ссылку, пока установщик
            // меняет рабочий путь. Со старого inode обновление запускать нельзя.
            let same_inode = std::fs::metadata("/proc/self/exe").and_then(|running| {
                let installed = std::fs::metadata(&path)?;
                Ok((installed.dev(), installed.ino()) == (running.dev(), running.ino()))
            });
            if !matches!(same_inode, Ok(true)) {
                warn!("{}", messages::update_binary_mismatch(language()));
                return;
            }
            std::path::PathBuf::from(path)
        } else {
            let Ok(exe) = std::fs::read_link("/proc/self/exe") else {
                error!("{}", messages::update_missing_binary(language()));
                return;
            };
            std::path::PathBuf::from(logic::strip_deleted(exe.as_os_str()))
        };
        let Some(r) = self.release.clone() else {
            return;
        };
        if automatic {
            warn!("{}", messages::install_automatic(language(), &r.version));
        } else {
            warn!("{}", messages::install_requested(language(), &r.version));
        }
        let previous = std::mem::replace(&mut self.st.update_attempt, r.version.clone());
        // On disk before the updater can replace the binary: still set under another version
        // after a restart, it tells that the release was rolled back. Without it a bad release
        // would carry no marker and automatic updates would install it again.
        if !self.persist_now() {
            warn!(
                "{}",
                messages::update_attempt_not_saved(language(), &r.version)
            );
            self.st.update_attempt = previous;
            self.install_failed();
            return;
        }
        self.update_installing = true;
        self.clock.set_updating(true);
        self.update_progress = 0.0;
        self.publish_update();
        self.install_version.clone_from(&r.version);
        if let Some(id) = self.updater.install(r, binary) {
            self.install_id = Some(id);
        }
    }

    fn on_update(&mut self, cmd: UpdateCommand) {
        match cmd {
            UpdateCommand::Check => self.check_update(),
            UpdateCommand::Install(requested) => {
                let release = self.release.as_ref().map_or("", |r| r.version.as_str());
                if logic::manual_update(&mut self.pending_check, requested, release, VERSION) {
                    self.install_update(false);
                }
            }
            UpdateCommand::None => {}
        }
    }

    pub(super) fn on_updater(&mut self, ev: UpdateEvent) {
        match ev {
            UpdateEvent::Checked { id, result } => {
                let Some(check) = self.pending_check.take_if(|check| check.id == id) else {
                    return;
                };
                let checked = match result {
                    Err(e) => {
                        let lang = language();
                        info!("{}", messages::update_check_failed(lang, e.render(lang)));
                        false
                    }
                    Ok(r) => {
                        if r.version != self.release_version() {
                            info!(
                                "{}",
                                messages::latest_release(language(), &r.version, VERSION)
                            );
                        }
                        self.release = Some(r);
                        self.publish_update();
                        true
                    }
                };
                if let Some(requested) = check.requested {
                    self.on_update(UpdateCommand::Install(requested));
                }
                if checked && !self.update_installing {
                    self.maybe_auto_update();
                }
            }
            UpdateEvent::Progress { value, .. } => {
                self.update_progress = value;
                self.publish_update();
            }
            UpdateEvent::Installed { id, result } => {
                if self.install_id == Some(id) {
                    self.install_id = None;
                }
                let version = std::mem::take(&mut self.install_version);
                match result {
                    Ok(()) => {
                        warn!("{}", messages::release_installed(language(), &version));
                        self.update_progress = 100.0;
                        self.publish_update();
                        self.timers.set(Tk::UpdateExit, 500);
                    }
                    Err(err) => {
                        let lang = language();
                        error!(
                            "{}",
                            messages::update_failed(lang, &version, err.render(lang))
                        );
                        if !err.is_fatal() {
                            // A network failure: the next check tries again.
                            self.st.update_attempt.clear();
                            // Left set by a crash, it would make automatic updates skip it. A
                            // failed write stays pending (logged).
                            let _ = self.persist_now();
                        }
                        self.install_failed();
                    }
                }
            }
        }
    }

    /// Без замены бинаря возвращаем обычную индикацию, в том числе активный таймер.
    fn install_failed(&mut self) {
        self.update_installing = false;
        self.clock.set_updating(false);
        self.publish_update();
    }
}
