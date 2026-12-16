use std::fs::File;
use std::io::{self, Write};
use std::os::fd::AsRawFd;

use log::warn;
use pulsar_core::Timers;
use pulsar_core::i18n::language;
use pulsar_media::{PlayId, PlayOutcome};

use super::{Controller, Phase, Tk};
use crate::messages;
use crate::settings::THINKING_SOUNDS;

const PERIOD_MS: u64 = 3_000;

#[derive(Default)]
pub(super) struct ThinkingSound {
    waves: [Option<File>; THINKING_SOUNDS.len()],
    playback: Option<(PlayId, usize)>,
}

#[derive(Debug, PartialEq, Eq)]
enum Cue {
    Preview,
    Tick,
}

impl Cue {
    fn allowed(self, phase: Phase, busy: bool) -> bool {
        !busy
            && matches!(
                (self, phase),
                (Self::Preview, Phase::Idle) | (Self::Tick, Phase::Processing)
            )
    }
}

impl ThinkingSound {
    fn playback_path(&mut self, index: usize) -> io::Result<String> {
        let slot = &mut self.waves[index];
        let wave = match slot {
            Some(wave) => wave,
            None => {
                let mut wave = crate::sys::memfd(c"pulsar-thinking-cue")?;
                wave.write_all(THINKING_SOUNDS[index].1)?;
                slot.insert(wave)
            }
        };
        // filesrc открывает WAV через procfs с собственной позицией чтения. Дескриптор
        // остаётся открыт всё время жизни контроллера, в том числе между сигналами.
        Ok(format!("/proc/self/fd/{}", wave.as_raw_fd()))
    }

    pub(super) fn is_playing(&self) -> bool {
        self.playback.is_some()
    }

    fn arm(timers: &mut Timers<Tk>, phase: Phase, selected: Option<usize>) {
        if phase == Phase::Processing && selected.is_some() {
            timers.set_repeating(Tk::ThinkingCue, PERIOD_MS, PERIOD_MS);
        }
    }

    pub(super) fn disarm(&mut self, timers: &mut Timers<Tk>) -> Option<PlayId> {
        timers.cancel(Tk::ThinkingCue);
        self.take_playback()
    }

    fn take_playback(&mut self) -> Option<PlayId> {
        self.playback.take().map(|(id, _)| id)
    }

    fn change(
        &mut self,
        timers: &mut Timers<Tk>,
        phase: Phase,
        selected: Option<usize>,
    ) -> (Option<PlayId>, bool) {
        if selected.is_none() {
            (self.disarm(timers), false)
        } else if phase == Phase::Idle {
            (self.take_playback(), true)
        } else {
            // Во время обработки сменится только следующий такт.
            (None, false)
        }
    }

    pub(super) fn complete(
        &mut self,
        id: PlayId,
        outcome: PlayOutcome,
        selected: Option<usize>,
        timers: &mut Timers<Tk>,
    ) -> bool {
        let Some((_, index)) = self.playback.take_if(|(active, _)| *active == id) else {
            return false;
        };
        // Ошибка старого файла не должна отменить уже выбранный новый сигнал.
        if outcome == PlayOutcome::Failed && selected == Some(index) {
            timers.cancel(Tk::ThinkingCue);
        }
        true
    }
}

impl Controller {
    pub(super) fn start_thinking_sound(&mut self) {
        ThinkingSound::arm(&mut self.timers, self.phase, self.st.thinking_sound);
    }

    pub(super) fn thinking_sound_changed(&mut self) {
        let (stop, preview) =
            self.thinking
                .change(&mut self.timers, self.phase, self.st.thinking_sound);
        if let Some(id) = stop {
            self.player.stop_announce(id);
        }
        if preview {
            self.try_cue(Cue::Preview);
        }
        // Не отпускать duck между пробами.
        self.update_duck();
    }

    pub(super) fn play_thinking_cue(&mut self) {
        self.try_cue(Cue::Tick);
        self.update_duck();
    }

    fn try_cue(&mut self, cue: Cue) {
        let Some(index) = self.st.thinking_sound else {
            return;
        };
        let busy = self.st.muted
            || self.arbitrating
            || self.announcing
            || self.timer_ringing
            || self.closing_earcon
            || self.thinking.is_playing();
        if !cue.allowed(self.phase, busy) {
            return;
        }
        match self.thinking.playback_path(index) {
            Ok(path) => {
                self.thinking.playback = self.player.play_idle_announce(path).map(|id| (id, index));
            }
            Err(err) => {
                self.timers.cancel(Tk::ThinkingCue);
                warn!("{}", messages::thinking_sound_error(language(), err));
            }
        }
    }

    pub(super) fn interrupt_thinking_cue(&mut self) {
        if let Some(id) = self.thinking.take_playback() {
            self.player.stop_announce(id);
            self.update_duck();
        }
    }

    pub(super) fn stop_thinking_sound(&mut self) {
        self.timers.cancel(Tk::ThinkingCue);
        self.interrupt_thinking_cue();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::time::{Duration, Instant, advance};

    #[test]
    fn embedded_wavs_reopen_from_the_start() {
        let mut cue = ThinkingSound::default();
        let paths: Vec<_> = (0..THINKING_SOUNDS.len())
            .map(|i| cue.playback_path(i).unwrap())
            .collect();
        for (i, path) in paths.iter().enumerate() {
            assert_eq!(cue.playback_path(i).unwrap(), *path);
            for _ in 0..2 {
                assert_eq!(std::fs::read(path).unwrap(), THINKING_SOUNDS[i].1);
            }
        }
    }

    #[test]
    fn preview_and_tick_do_not_interrupt_voice() {
        for phase in [
            Phase::Idle,
            Phase::Listening,
            Phase::Processing,
            Phase::Speaking,
        ] {
            assert_eq!(Cue::Preview.allowed(phase, false), phase == Phase::Idle);
            assert_eq!(Cue::Tick.allowed(phase, false), phase == Phase::Processing);
            assert!(!Cue::Preview.allowed(phase, true));
            assert!(!Cue::Tick.allowed(phase, true));
        }
    }

    #[tokio::test(start_paused = true)]
    async fn ticks_follow_intent_not_playback_or_selection() {
        let mut timers = Timers::new();
        let mut cue = ThinkingSound::default();
        ThinkingSound::arm(&mut timers, Phase::Processing, None);
        assert!(!timers.is_set(Tk::ThinkingCue));
        ThinkingSound::arm(&mut timers, Phase::Processing, Some(0));
        assert_eq!(
            cue.change(&mut timers, Phase::Processing, None),
            (None, false)
        );
        assert_eq!(
            cue.change(&mut timers, Phase::Processing, Some(0)),
            (None, false)
        );
        assert!(!timers.is_set(Tk::ThinkingCue));
        let start = Instant::now();
        ThinkingSound::arm(&mut timers, Phase::Processing, Some(0));
        advance(Duration::from_millis(2999)).await;
        tokio::select! {
            biased;
            key = timers.next() => panic!("early {key:?}"),
            _ = std::future::ready(()) => {}
        }
        assert_eq!(timers.next().await, Tk::ThinkingCue);
        assert_eq!(start.elapsed(), Duration::from_secs(3));
        assert!(!Cue::Tick.allowed(Phase::Processing, true));
        assert_eq!(timers.next().await, Tk::ThinkingCue);
        assert_eq!(start.elapsed(), Duration::from_secs(6));
        cue.playback = Some((PlayId(1), 0));
        assert_eq!(
            cue.change(&mut timers, Phase::Processing, Some(1)),
            (None, false)
        );
        assert!(cue.complete(PlayId(1), PlayOutcome::Failed, Some(1), &mut timers));
        assert_eq!(timers.next().await, Tk::ThinkingCue);
        assert_eq!(start.elapsed(), Duration::from_secs(9));
        cue.playback = Some((PlayId(2), 1));
        cue.disarm(&mut timers);
        assert!(!cue.is_playing());
        assert!(!timers.is_set(Tk::ThinkingCue));
        assert!(!cue.complete(PlayId(2), PlayOutcome::Played, Some(1), &mut timers));
    }

    #[test]
    fn preview_replaces_only_its_own_playback_and_off_stops_it() {
        let mut timers = Timers::new();
        let mut cue = ThinkingSound::default();
        assert_eq!(cue.change(&mut timers, Phase::Idle, Some(0)), (None, true));
        cue.playback = Some((PlayId(7), 0));
        assert_eq!(
            cue.change(&mut timers, Phase::Idle, Some(1)),
            (Some(PlayId(7)), true)
        );
        cue.playback = Some((PlayId(8), 1));
        assert!(!cue.complete(PlayId(7), PlayOutcome::Interrupted, Some(1), &mut timers));
        assert!(cue.is_playing());
        assert_eq!(
            cue.change(&mut timers, Phase::Idle, None),
            (Some(PlayId(8)), false)
        );
        assert!(!cue.is_playing());
        ThinkingSound::arm(&mut timers, Phase::Processing, Some(1));
        cue.playback = Some((PlayId(9), 1));
        assert_eq!(
            cue.change(&mut timers, Phase::Processing, None),
            (Some(PlayId(9)), false)
        );
        assert!(!timers.is_set(Tk::ThinkingCue));
    }

    #[test]
    fn only_a_current_failure_disarms_repeats() {
        let mut timers = Timers::new();
        let mut cue = ThinkingSound::default();
        ThinkingSound::arm(&mut timers, Phase::Processing, Some(1));
        for outcome in [
            PlayOutcome::Played,
            PlayOutcome::Interrupted,
            PlayOutcome::Failed,
        ] {
            cue.playback = Some((PlayId(2), 1));
            assert!(!cue.complete(PlayId(1), PlayOutcome::Failed, Some(1), &mut timers));
            assert!(cue.is_playing());
            assert!(cue.complete(PlayId(2), outcome, Some(1), &mut timers));
            assert!(!cue.is_playing());
            assert_eq!(
                timers.is_set(Tk::ThinkingCue),
                outcome != PlayOutcome::Failed
            );
        }
    }
}
