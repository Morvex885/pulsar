//! Узнавание говорящего по голосу: ECAPA-TDNN из прошивки (`bio_lingware`, грузится со станции,
//! в репозиторий не копируется). Контракт модели — docs/voice.md, «Голосовая биометрия».
//!
//! Звук держим только в памяти, на диск идут только отпечатки.

mod enroll;
#[allow(unsafe_code)]
mod ffi;
mod gallery;
mod probe;
pub use probe::files_present;

mod worker;
pub use worker::{Operation, SpeakerEvent, SpeakerHandle, Ticket, spawn};

pub use enroll::{
    ENROLL_EXPIRE_MS, ENROLL_UTTERANCES, EnrollNote, EnrollSound, EnrollView, prompt,
};
pub use gallery::{EMBEDDING_DIM, MAX_NAME_CHARS, Match, valid_name};

const BODY: &str =
    "/system/vendor/quasar/bio_lingware/tflite-online-ecapa-tdnn-frontend/body.tflite";
const HEAD: &str =
    "/system/vendor/quasar/bio_lingware/tflite-online-ecapa-tdnn-frontend/head.tflite";

const SAMPLE_RATE: f32 = 16000.0;
// bio_lingware/features_config.json: окно 40 мс, шаг 24 мс, БПФ до степени двойки.
const FRAME_LEN: usize = 640;
const FRAME_SHIFT: usize = 384;
const FFT_LEN: usize = 1024;
const MEL_BINS: usize = 80;
const PREEMPHASIS: f32 = 0.97;
// Минимальное положительное float: как energy floor в Kaldi. Им же ограничена снизу энергия кадра:
// при пороге в 1 отсчёт² цифровая тишина в паузах тихой речи (VQE_OMNI без «Microphone gain»)
// оказывалась ближе 30 дБ к пику и шла в отпечаток как речь.
pub(crate) const LOG_FLOOR: f32 = 1.192_092_9e-7;
// Вход body.tflite: 20 кадров fbank; выход — 20 кадров по 128 признаков.
const BODY_FRAMES: usize = 20;
const BODY_DIM: usize = 128;
// "head-window-frames-size": 300 — 7,2 с речи.
const MAX_SPEECH_FRAMES: usize = 300;
// Запись профиля и повторная проверка перед удалением требуют более длинной реплики.
const REFERENCE_FRAMES: usize = 25;
// Кадры тише пика на столько дБ не речь: пауза и фон иначе смещают нормализацию.
const SPEECH_RANGE_DB: f32 = 30.0;
// И громче фона хотя бы на столько дБ: так из звука после начала речи уходят фон до неё и пауза до
// VAD_END. Больше нельзя: на Миди речь всего на 5-16 дБ громче фона, и при 10 дБ от команды
// в 1,2 с оставалось 0,4 с (поле 2026-11-15). Фон — 10-й процентиль энергии кадров.
const SPEECH_OVER_NOISE_DB: f32 = 4.0;
// Энергия кадра цифровой тишины: 10·lg(LOG_FLOOR).
const SILENCE_DB: f32 = -69.24;

/// Логарифмы мел-энергий по кадрам и энергия каждого кадра в дБ.
#[derive(Debug, PartialEq)]
pub struct Features {
    pub frames: Vec<[f32; MEL_BINS]>,
    pub energy_db: Vec<f32>,
}

struct Mel {
    /// (первый бин БПФ, веса) для каждого мел-фильтра.
    filters: Vec<(usize, Vec<f32>)>,
}

fn mel_scale(hz: f32) -> f32 {
    1127.0 * (1.0 + hz / 700.0).ln()
}

impl Mel {
    fn new() -> Mel {
        let low = mel_scale(0.0);
        let delta = (mel_scale(SAMPLE_RATE / 2.0) - low) / (MEL_BINS + 1) as f32;
        let filters = (0..MEL_BINS)
            .map(|b| {
                let (left, center, right) = (
                    low + b as f32 * delta,
                    low + (b + 1) as f32 * delta,
                    low + (b + 2) as f32 * delta,
                );
                let mut first = 0;
                let mut weights = Vec::new();
                for k in 0..=FFT_LEN / 2 {
                    let m = mel_scale(k as f32 * SAMPLE_RATE / FFT_LEN as f32);
                    if m > left && m < right {
                        if weights.is_empty() {
                            first = k;
                        }
                        weights.push(if m <= center {
                            (m - left) / (center - left)
                        } else {
                            (right - m) / (right - center)
                        });
                    }
                }
                (first, weights)
            })
            .collect();
        Mel { filters }
    }

    fn apply(&self, power: &[f32], out: &mut [f32; MEL_BINS]) {
        for (o, (first, weights)) in out.iter_mut().zip(&self.filters) {
            let sum: f32 = weights
                .iter()
                .zip(&power[*first..])
                .map(|(w, p)| w * p)
                .sum();
            *o = sum.max(LOG_FLOOR).ln();
        }
    }
}

/// БПФ по основанию 2 на месте; длина — степень двойки.
fn fft(re: &mut [f32], im: &mut [f32]) {
    let n = re.len();
    let mut j = 0;
    for i in 1..n {
        let mut bit = n >> 1;
        while j & bit != 0 {
            j ^= bit;
            bit >>= 1;
        }
        j ^= bit;
        if i < j {
            re.swap(i, j);
            im.swap(i, j);
        }
    }
    let mut len = 2;
    while len <= n {
        let angle = -2.0 * std::f32::consts::PI / len as f32;
        for start in (0..n).step_by(len) {
            for k in 0..len / 2 {
                let (s, c) = (angle * k as f32).sin_cos();
                let (a, b) = (start + k, start + k + len / 2);
                let tr = re[b] * c - im[b] * s;
                let ti = re[b] * s + im[b] * c;
                re[b] = re[a] - tr;
                im[b] = im[a] - ti;
                re[a] += tr;
                im[a] += ti;
            }
        }
        len <<= 1;
    }
}

/// Признаки как у Kaldi с параметрами bio_lingware/features_config.json, без dither (нули
/// отсекает [`select_speech`]). Шкала — отсчёты s16.
#[must_use]
pub fn fbank(pcm: &[i16]) -> Features {
    let mel = Mel::new();
    let window: Vec<f32> = (0..FRAME_LEN)
        .map(|i| {
            let x = 2.0 * std::f32::consts::PI * i as f32 / (FRAME_LEN - 1) as f32;
            0.54 - 0.46 * x.cos()
        })
        .collect();
    let count = pcm
        .len()
        .checked_sub(FRAME_LEN)
        .map_or(0, |rest| rest / FRAME_SHIFT + 1);
    let mut out = Features {
        frames: Vec::with_capacity(count),
        energy_db: Vec::with_capacity(count),
    };
    let mut re = vec![0.0f32; FFT_LEN];
    let mut im = vec![0.0f32; FFT_LEN];
    let mut power = vec![0.0f32; FFT_LEN / 2 + 1];
    for frame in pcm.windows(FRAME_LEN).step_by(FRAME_SHIFT) {
        let samples: Vec<f32> = frame.iter().map(|&s| f32::from(s)).collect();
        let mean = samples.iter().sum::<f32>() / FRAME_LEN as f32;
        let energy = samples.iter().map(|s| s * s).sum::<f32>() / FRAME_LEN as f32;
        re.fill(0.0);
        im.fill(0.0);
        let mut prev = samples[0] - mean;
        for i in 0..FRAME_LEN {
            let x = samples[i] - mean;
            re[i] = (x - PREEMPHASIS * prev) * window[i];
            prev = x;
        }
        fft(&mut re, &mut im);
        for (k, p) in power.iter_mut().enumerate() {
            *p = re[k] * re[k] + im[k] * im[k];
        }
        let mut bins = [0.0f32; MEL_BINS];
        mel.apply(&power, &mut bins);
        out.frames.push(bins);
        out.energy_db.push(10.0 * energy.max(LOG_FLOOR).log10());
    }
    out
}

/// Кадры речи: не тише [`SPEECH_RANGE_DB`] от 95-го процентиля энергии и громче фона на
/// [`SPEECH_OVER_NOISE_DB`], не больше [`MAX_SPEECH_FRAMES`]; без вычитания среднего.
fn speech_frames(f: &Features) -> Vec<[f32; MEL_BINS]> {
    if f.frames.is_empty() {
        return Vec::new();
    }
    let mut sorted = f.energy_db.clone();
    sorted.sort_by(f32::total_cmp);
    let peak = sorted[(sorted.len() - 1) * 95 / 100];
    // При коротком ответе после долгой паузы даже 95-й процентиль может
    // оказаться цифровой тишиной. Нули не должны добирать длину реплики.
    let noise = sorted[(sorted.len() - 1) / 10];
    let mut threshold = (peak - SPEECH_RANGE_DB).max(SILENCE_DB + 1.0);
    if noise > SILENCE_DB + 1.0 {
        threshold = threshold.max(noise + SPEECH_OVER_NOISE_DB);
    }
    f.frames
        .iter()
        .zip(&f.energy_db)
        .filter(|(_, e)| **e > threshold)
        .map(|(frame, _)| *frame)
        .take(MAX_SPEECH_FRAMES)
        .collect()
}

/// Кадры речи команды (см. [`speech_frames`]) за вычетом среднего (CMN). Без CMN отпечаток зависит от
/// громкости и канала: замер — docs/voice.md, «Голосовая биометрия». None — речи слишком мало.
#[must_use]
pub fn select_speech(f: &Features) -> Option<Vec<[f32; MEL_BINS]>> {
    let speech = speech_frames(f);
    (speech.len() >= BODY_FRAMES).then(|| centered(speech))
}

fn centered(mut speech: Vec<[f32; MEL_BINS]>) -> Vec<[f32; MEL_BINS]> {
    let mut mean = [0.0f32; MEL_BINS];
    for frame in &speech {
        for (m, v) in mean.iter_mut().zip(frame) {
            *m += v;
        }
    }
    for m in &mut mean {
        *m /= speech.len() as f32;
    }
    for frame in &mut speech {
        for (v, m) in frame.iter_mut().zip(&mean) {
            *v -= m;
        }
    }
    speech
}

#[derive(Clone, Copy)]
enum Mode {
    Command,
    Reference,
}

impl Mode {
    fn threshold(self, frames: usize) -> f32 {
        match self {
            // На коротких командах сходство с чужими голосами выше.
            Self::Command => 0.774 + 0.001 * 50usize.saturating_sub(frames) as f32,
            Self::Reference => 0.75,
        }
    }
}

type Hidden = [f32; BODY_DIM];

// Последнее окно прижато к концу команды. В зоне тройного перекрытия нельзя усреднять
// попарно: тогда последнее окно получило бы вдвое больший вес, чем каждое из предыдущих.
fn command_features(
    speech: &[[f32; MEL_BINS]],
    mut run: impl FnMut(&[f32], &mut [f32]) -> Result<(), String>,
) -> Result<Vec<Hidden>, String> {
    let last = speech.len() - BODY_FRAMES;
    let mut hidden = vec![[0.; BODY_DIM]; speech.len()];
    let mut counts = [0u8; MAX_SPEECH_FRAMES];
    let mut window = [[0.; BODY_DIM]; BODY_FRAMES];
    for start in (0..last).step_by(BODY_FRAMES / 2).chain([last]) {
        let range = start..start + BODY_FRAMES;
        run(
            speech[range.clone()].as_flattened(),
            window.as_flattened_mut(),
        )?;
        for ((sum, count), values) in hidden[range.clone()]
            .iter_mut()
            .zip(&mut counts[range])
            .zip(&window)
        {
            *count += 1;
            for (dst, value) in sum.iter_mut().zip(values) {
                *dst += value;
            }
        }
    }
    for (frame, count) in hidden.iter_mut().zip(counts) {
        if count > 1 {
            for value in frame {
                *value /= f32::from(count);
            }
        }
    }
    Ok(hidden)
}

/// Модели прошивки: звук -> голосовой отпечаток единичной длины.
pub struct Embedder {
    body: ffi::Interp,
    head: ffi::Interp,
    pub space: String,
}

impl Embedder {
    /// Отпечаток команды. Ok(None) — в звуке слишком мало речи.
    pub fn embed(&mut self, pcm: &[i16]) -> Result<Option<Vec<f32>>, String> {
        Ok(self.extract(pcm, Mode::Command)?.map(|(v, _)| v))
    }

    fn extract(&mut self, pcm: &[i16], mode: Mode) -> Result<Option<(Vec<f32>, usize)>, String> {
        let features = fbank(pcm);
        let mut run = |input: &[f32], out: &mut [f32]| {
            self.body
                .run(&[1, BODY_FRAMES as i32, MEL_BINS as i32], input, out)
        };
        let hidden = match mode {
            Mode::Command => {
                let Some(speech) = select_speech(&features) else {
                    return Ok(None);
                };
                command_features(&speech, run)?
            }
            Mode::Reference => {
                // Пространство сохранённых профилей: CMN по всей фразе, затем полные блоки.
                let speech = speech_frames(&features);
                if speech.len() < REFERENCE_FRAMES {
                    return Ok(None);
                }
                let speech = centered(speech);
                let (chunks, _) = speech.as_chunks::<BODY_FRAMES>();
                let mut hidden = vec![[0.; BODY_DIM]; chunks.len() * BODY_FRAMES];
                let (outputs, _) = hidden.as_chunks_mut::<BODY_FRAMES>();
                for (chunk, out) in chunks.iter().zip(outputs) {
                    run(chunk.as_flattened(), out.as_flattened_mut())?;
                }
                hidden
            }
        };
        let frames = i32::try_from(hidden.len()).map_err(|e| e.to_string())?;
        let mut embedding = vec![0.0f32; EMBEDDING_DIM];
        self.head.run(
            &[1, frames, BODY_DIM as i32],
            hidden.as_flattened(),
            &mut embedding,
        )?;
        Ok(gallery::normalized(embedding).map(|v| (v, hidden.len())))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tone(hz: f32, secs: f32, amp: f32) -> Vec<i16> {
        (0..(secs * SAMPLE_RATE) as usize)
            .map(|i| {
                let t = i as f32 / SAMPLE_RATE;
                ((2.0 * std::f32::consts::PI * hz * t).sin() * amp) as i16
            })
            .collect()
    }

    #[test]
    fn frame_count_follows_snip_edges() {
        assert!(fbank(&[0; FRAME_LEN - 1]).frames.is_empty());
        assert_eq!(fbank(&[0; FRAME_LEN]).frames.len(), 1);
        assert_eq!(fbank(&[0; FRAME_LEN + FRAME_SHIFT]).frames.len(), 2);
    }

    #[test]
    fn tone_peaks_in_the_mel_bin_of_its_frequency() {
        let frames = fbank(&tone(1000.0, 0.1, 8000.0)).frames;
        let frame = &frames[0];
        let top = (0..MEL_BINS)
            .max_by(|&a, &b| frame[a].total_cmp(&frame[b]))
            .unwrap();
        let (first, weights) = &Mel::new().filters[top];
        let bin_1k = (1000.0 * FFT_LEN as f32 / SAMPLE_RATE) as usize;
        assert!((*first..first + weights.len()).contains(&bin_1k));
    }

    #[test]
    fn fft_matches_the_dft_of_an_impulse_and_a_cosine() {
        let mut re = vec![0.0; 8];
        let mut im = vec![0.0; 8];
        re[0] = 1.0;
        fft(&mut re, &mut im);
        assert!(re.iter().all(|v| (v - 1.0).abs() < 1e-6));
        let mut re: Vec<f32> = (0..8)
            .map(|i| (std::f32::consts::FRAC_PI_4 * i as f32).cos())
            .collect();
        let mut im = vec![0.0; 8];
        fft(&mut re, &mut im);
        assert!((re[1] - 4.0).abs() < 1e-5 && (re[7] - 4.0).abs() < 1e-5);
        assert!(re[3].abs() < 1e-5);
    }

    #[test]
    fn short_or_empty_speech_gives_nothing() {
        assert!(select_speech(&fbank(&[])).is_none());
        assert!(select_speech(&fbank(&tone(300.0, 0.5, 8000.0))).is_none());
        let mut pcm = vec![0; 8 * 16000];
        assert!(select_speech(&fbank(&pcm)).is_none());
        pcm.extend(tone(300.0, 0.3, 8000.0));
        pcm.resize(10 * 16000, 0);
        assert!(select_speech(&fbank(&pcm)).is_none());
    }

    #[test]
    fn command_requires_one_full_window_of_speech() {
        let mut features = Features {
            frames: vec![[0.; MEL_BINS]; 30],
            energy_db: vec![SILENCE_DB; 30],
        };
        features.energy_db[..19].fill(10.);
        assert!(select_speech(&features).is_none());
        features.energy_db[19] = 10.;
        assert_eq!(select_speech(&features).unwrap().len(), 20);
    }

    #[test]
    fn overlapping_windows_keep_the_tail_and_weight_each_prediction_equally() {
        for (length, starts) in [
            (20, &[0][..]),
            (21, &[0, 1]),
            (30, &[0, 10]),
            (35, &[0, 10, 15]),
            (40, &[0, 10, 20]),
        ] {
            let speech: Vec<_> = (0..length).map(|i| [i as f32; MEL_BINS]).collect();
            let hidden = command_features(&speech, |input, output| {
                let (frames, _) = input.as_chunks::<MEL_BINS>();
                let (rows, _) = output.as_chunks_mut::<BODY_DIM>();
                for (frame, row) in frames.iter().zip(rows) {
                    row.fill(frame[0] + input[0]);
                }
                Ok(())
            })
            .unwrap();
            assert_eq!(hidden.len(), length);
            for (i, frame) in hidden.iter().enumerate() {
                let mut total = 0;
                let mut count = 0;
                for &start in starts {
                    if (start..start + 20).contains(&i) {
                        total += start + i;
                        count += 1;
                    }
                }
                assert_eq!(*frame, [total as f32 / count as f32; BODY_DIM]);
            }
        }
    }

    #[test]
    fn short_commands_require_a_closer_match_but_verification_is_unchanged() {
        for (n, threshold) in [(20, 0.804), (35, 0.789), (50, 0.774), (300, 0.774)] {
            assert!((Mode::Command.threshold(n) - threshold).abs() < 1e-6);
            assert_eq!(Mode::Reference.threshold(n), 0.75);
        }
    }

    #[test]
    fn silence_db_is_the_energy_floor() {
        assert!((SILENCE_DB - 10.0 * LOG_FLOOR.log10()).abs() < 0.01);
    }

    /// Шум размаха `amp`, `secs` секунд.
    fn noise(amp: f32, secs: f32) -> Vec<i16> {
        let mut seed = 7u32;
        (0..(secs * SAMPLE_RATE) as usize)
            .map(|_| {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                (((seed >> 8) as f32 / (1u32 << 24) as f32 - 0.5) * amp).round() as i16
            })
            .collect()
    }

    /// Реплика с одним активационным словом при «Microphone gain» 0 (поле 2026-11-15): конец
    /// слова в пре-ролле и 14 с фона на 23 дБ тише речи. Фон — не речь, отпечатка нет.
    #[test]
    fn background_after_a_wake_word_is_not_speech() {
        let mut pcm = tone(300.0, 0.25, 37.0);
        pcm.extend(noise(6.2, 14.0));
        assert!(select_speech(&fbank(&pcm)).is_none());
        // Та же речь на том же фоне — речь.
        let mut pcm = noise(6.2, 1.0);
        pcm.extend(tone(300.0, 2.0, 37.0));
        pcm.extend(noise(6.2, 1.0));
        let speech = select_speech(&fbank(&pcm)).unwrap();
        assert!((70..=90).contains(&speech.len()), "{}", speech.len());
    }

    #[test]
    fn speech_selection_drops_silence_caps_length_and_centers() {
        let mut pcm = vec![0i16; 16000];
        pcm.extend(tone(300.0, 2.0, 8000.0));
        pcm.extend(vec![0i16; 16000]);
        let speech = select_speech(&fbank(&pcm)).unwrap();
        // 2 с речи при шаге 24 мс — около 83 кадров, краевые кадры могут попасть.
        assert!((70..=90).contains(&speech.len()), "{}", speech.len());
        let mean: f32 = speech.iter().map(|f| f[5]).sum::<f32>() / speech.len() as f32;
        assert!(mean.abs() < 1e-3);
        // Реплика без единого тихого кадра нереальна: фоном тогда сочлась бы сама речь. В жизни
        // до команды есть пауза после сигнала станции, после — пауза до VAD_END.
        let mut long = vec![0i16; 3 * 16000];
        long.extend(tone(300.0, 20.0, 8000.0));
        let long = select_speech(&fbank(&long)).unwrap();
        assert_eq!(long.len(), MAX_SPEECH_FRAMES);
    }
    /// Слоги по 0,3 с через 0,2 с пауз, с шумом размаха `noise_amp`.
    fn syllables(voice_amp: f32, noise_amp: f32) -> Vec<i16> {
        let mut seed = 1u32;
        (0..4 * 16000)
            .map(|i| {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                let noise = (seed >> 8) as f32 / (1u32 << 24) as f32 - 0.5;
                let t = i as f32 / SAMPLE_RATE;
                let voice = if (t % 0.5) < 0.3 {
                    (2.0 * std::f32::consts::PI * 220.0 * t).sin()
                        + (2.0 * std::f32::consts::PI * 1800.0 * t).sin() * 0.3
                } else {
                    0.0
                };
                (voice * voice_amp + noise * noise_amp).round() as i16
            })
            .collect()
    }

    /// После #81 в узнавание идёт VQE_OMNI с «Microphone gain»: на Миди при 0 дБ речь около
    /// -62 dBFS (rms ~26), фон около -85 dBFS, а голоса записаны на прежнем выходе, в 50 раз
    /// громче. Кадры речи те же, признаки после CMN почти совпадают.
    #[test]
    fn quiet_speech_gives_the_features_of_loud_speech() {
        let quiet = select_speech(&fbank(&syllables(37.0, 6.2))).unwrap();
        let loud = select_speech(&fbank(&syllables(37.0 * 50.0, 6.2 * 50.0))).unwrap();
        assert_eq!(quiet.len(), loud.len());
        let diffs: Vec<f32> = quiet
            .iter()
            .zip(&loud)
            .flat_map(|(q, l)| q.iter().zip(l).map(|(a, b)| (a - b).abs()))
            .collect();
        let mean = diffs.iter().sum::<f32>() / diffs.len() as f32;
        assert!(mean < 0.15, "{mean}");
    }

    /// Цифровая тишина в паузах тихой речи — не речь, как и в паузах громкой.
    #[test]
    fn digital_silence_after_quiet_speech_is_not_speech() {
        let quiet = select_speech(&fbank(&syllables(37.0, 0.0))).unwrap();
        let loud = select_speech(&fbank(&syllables(37.0 * 50.0, 0.0))).unwrap();
        assert_eq!(quiet.len(), loud.len());
    }
}
