use std::fs::File;
use std::io::{self, Write};
use std::os::fd::AsRawFd;

use log::warn;
use pulsar_media::PlayId;

use super::{Controller, Phase, Tk};

const PERIOD_MS: u64 = 3_000;
const CUE_WAV: &[u8] = include_bytes!("../../assets/thinking-cue.wav");

#[derive(Default)]
pub(super) struct ThinkingSound {
    wave: Option<File>,
    playback: Option<PlayId>,
}

impl ThinkingSound {
    fn prepare(&mut self) -> io::Result<()> {
        if self.wave.is_none() {
            let mut wave = crate::sys::memfd(c"pulsar-thinking-cue")?;
            wave.write_all(CUE_WAV)?;
            self.wave = Some(wave);
        }
        Ok(())
    }

    fn playback_path(&self) -> Option<String> {
        // filesrc открывает WAV через procfs с собственной позицией чтения. Дескриптор
        // остаётся открыт всё время жизни контроллера, в том числе между сигналами.
        self.wave
            .as_ref()
            .map(|wave| format!("/proc/self/fd/{}", wave.as_raw_fd()))
    }

    pub(super) fn clear_playback(&mut self) {
        self.playback = None;
    }
}

impl Controller {
    pub(super) fn start_thinking_sound(&mut self) {
        if self.phase != Phase::Processing || !self.st.thinking_sound {
            return;
        }
        if let Err(e) = self.thinking.prepare() {
            warn!("thinking sound: {e}");
            return;
        }
        self.timers
            .set_repeating(Tk::ThinkingCue, PERIOD_MS, PERIOD_MS);
    }

    pub(super) fn play_thinking_cue(&mut self) {
        if self.phase != Phase::Processing
            || self.st.muted
            || self.announcing
            || self.timer_ringing
            || self.closing_earcon
        {
            return;
        }
        if let Some(path) = self.thinking.playback_path()
            && let Some(id) = self.player.play_idle_announce(path)
        {
            self.thinking.playback = Some(id);
        }
    }

    pub(super) fn stop_thinking_sound(&mut self) {
        self.timers.cancel(Tk::ThinkingCue);
        if let Some(id) = self.thinking.playback.take() {
            self.player.stop_announce(id);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn embedded_wav_can_be_reopened_from_the_start() {
        let mut cue = ThinkingSound::default();
        cue.prepare().unwrap();
        let path = cue.playback_path().unwrap();

        // Два цикла filesrc должны прочитать один и тот же WAV целиком.
        for _ in 0..2 {
            assert_eq!(std::fs::read(&path).unwrap(), CUE_WAV);
        }
        cue.prepare().unwrap();
        assert_eq!(cue.playback_path().as_deref(), Some(path.as_str()));
    }
}
