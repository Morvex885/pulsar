//! Замер узнавания голоса на станции: отпечатки WAV-файлов (16 кГц, моно, s16) и их попарное
//! сходство. Без файлов — только проверка модели, без доступа к микрофону.
#![deny(unsafe_code)]

use std::process::ExitCode;
use std::time::Instant;

use pulsar_audio::speaker::Embedder;
use pulsar_core::i18n::{init_from_env, language};

pulsar_core::messages! {
    bad_wav {
        Ru => "не WAV-файл",
        En => "not a WAV file"
    }
    riff_size {
        Ru => "неверный размер RIFF",
        En => "invalid RIFF size"
    }
    chunk_size {
        Ru => "неверный размер блока RIFF",
        En => "invalid RIFF chunk size"
    }
    pcm_format {
        Ru => "нужен PCM, моно, s16le, 16000 Гц",
        En => "expected PCM mono s16le 16000 Hz"
    }
    missing_data {
        Ru => "нет блока data",
        En => "no data chunk"
    }
    timing(seconds: f32, ms: u128) {
        Ru => "{seconds:.2} с аудио, {ms} мс",
        En => "{seconds:.2} s of audio, {ms} ms"
    }
    short {
        Ru => "меньше 20 кадров",
        En => "fewer than 20 frames"
    }
}

/// Отсчёты чанка `data`; заголовок разбирается только для такого WAV, как пишет отладка HA.
fn read_wav(path: &str) -> Result<Vec<i16>, String> {
    let b = std::fs::read(path).map_err(|e| format!("{path}: {e}"))?;
    if b.len() < 12 || &b[..4] != b"RIFF" || &b[8..12] != b"WAVE" {
        return Err(format!("{path}: {}", bad_wav(language())));
    }
    if u32::from_le_bytes(b[4..8].try_into().unwrap()) as usize != b.len() - 8 {
        return Err(format!("{path}: {}", riff_size(language())));
    }
    let mut fmt = false;
    let mut at = 12;
    while at + 8 <= b.len() {
        let size = u32::from_le_bytes([b[at + 4], b[at + 5], b[at + 6], b[at + 7]]) as usize;
        let body = at + 8;
        let end = body
            .checked_add(size)
            .filter(|&x| x <= b.len())
            .ok_or_else(|| format!("{path}: {}", chunk_size(language())))?;
        if &b[at..at + 4] == b"fmt " {
            fmt = size >= 16
                && b[body..body + 16] == [1, 0, 1, 0, 128, 62, 0, 0, 0, 125, 0, 0, 2, 0, 16, 0];
        }
        if &b[at..at + 4] == b"data" {
            if !fmt || !size.is_multiple_of(2) {
                return Err(format!("{path}: {}", pcm_format(language())));
            }
            let (samples, _) = b[body..end].as_chunks::<2>();
            return Ok(samples.iter().map(|&c| i16::from_le_bytes(c)).collect());
        }
        at = end.saturating_add(size & 1);
    }
    Err(format!("{path}: {}", missing_data(language())))
}

fn main() -> ExitCode {
    init_from_env();
    let files: Vec<String> = std::env::args().skip(1).collect();
    let start = Instant::now();
    let mut embedder = match Embedder::open_checked() {
        Ok(e) => e,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::FAILURE;
        }
    };
    println!(
        "ECAPA OK dim={} {} ms space={}",
        pulsar_audio::speaker::EMBEDDING_DIM,
        start.elapsed().as_millis(),
        embedder.space
    );
    let mut embeddings = Vec::new();
    for f in &files {
        let pcm = match read_wav(f) {
            Ok(p) => p,
            Err(e) => {
                eprintln!("{e}");
                return ExitCode::FAILURE;
            }
        };
        let t = Instant::now();
        match embedder.embed(&pcm) {
            Ok(Some(e)) => {
                println!(
                    "{f}: {}",
                    timing(
                        language(),
                        pcm.len() as f32 / 16000.0,
                        t.elapsed().as_millis()
                    )
                );
                embeddings.push((f, e));
            }
            Ok(None) => {
                eprintln!("{f}: {}", short(language()));
                return ExitCode::FAILURE;
            }
            Err(e) => {
                eprintln!("{f}: {e}");
                return ExitCode::FAILURE;
            }
        }
    }
    for (i, (a, ea)) in embeddings.iter().enumerate() {
        for (b, eb) in &embeddings[i + 1..] {
            let score: f32 = ea.iter().zip(eb).map(|(x, y)| x * y).sum();
            println!("{a} {b} {score:.3}");
        }
    }
    ExitCode::SUCCESS
}
