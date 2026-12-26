//! Шёпот оцениваем только после подтверждения слова. Громкость зависит от расстояния,
//! поэтому ищем частые переходы через среднее и отсутствие устойчивого основного тона.
use super::{LEVEL_SAMPLES, PrerollRing};

const WINDOW: usize = 20;
const ACTIVE: usize = 8;

fn periodicity(block: &[i16], mean: f32) -> f32 {
    // После усреднения до 4 кГц сдвиги 10..56 покрывают примерно 71..400 Гц.
    let mut low = [0.0; LEVEL_SAMPLES / 4];
    for (out, group) in low.iter_mut().zip(block.as_chunks::<4>().0) {
        *out = group.iter().map(|&x| f32::from(x)).sum::<f32>() * 0.25 - mean;
    }
    let mut best = 0.0_f32;
    for lag in 10..=56 {
        let (mut cross, mut power) = (0.0, 0.0);
        for (&a, &b) in low.iter().zip(&low[lag..]) {
            cross += a * b;
            power += a * a + b * b;
        }
        if power > 0.0 {
            best = best.max(2.0 * cross / power);
        }
    }
    best
}

pub(super) fn detect(ring: &PrerollRing, after: Option<usize>) -> bool {
    let Some(after) = after.filter(|&n| n <= ring.stored()) else {
        return false;
    };
    let data = ring.tail(WINDOW * LEVEL_SAMPLES + after);
    let samples = &data[..data.len() - after];
    let mut frames = [(0.0_f32, 0.0_f32, &[][..]); WINDOW];
    for (entry, block) in frames.iter_mut().zip(samples.rchunks_exact(LEVEL_SAMPLES)) {
        let mean = block.iter().map(|&x| f32::from(x)).sum::<f32>() / LEVEL_SAMPLES as f32;
        let power = block.iter().map(|&x| (f32::from(x) - mean).powi(2)).sum();
        *entry = (power, mean, block);
    }
    frames.sort_unstable_by(|a, b| b.0.total_cmp(&a.0));
    let floor = (frames[0].0 * 0.01).max(LEVEL_SAMPLES as f32);
    let (mut count, mut tones, mut periodic, mut zcr) = (0, 0, 0.0, 0.0);
    for (power, mean, block) in frames.into_iter().take(ACTIVE) {
        if power < floor {
            break;
        }
        if block.iter().any(|&v| matches!(v, i16::MIN | i16::MAX)) {
            return false;
        }
        count += 1;
        let score = periodicity(block, mean);
        // Единичный тон длиной 32 мс возможен на фоне шёпота. Для остальных
        // фрагментов в таком случае требуем более уверенных признаков шёпота.
        if score >= 0.80 {
            tones += 1;
            if tones > 1 {
                return false;
            }
            continue;
        }
        periodic += score;
        zcr += block
            .windows(2)
            .filter(|p| (f32::from(p[0]) < mean) != (f32::from(p[1]) < mean))
            .count() as f32
            / (LEVEL_SAMPLES - 1) as f32;
    }
    let n = (count - tones) as f32;
    let (limit, crossings) = if tones == 0 {
        (0.48, 0.23)
    } else {
        (0.43, 0.28)
    };
    n >= 5.0 && periodic < limit * n && zcr > crossings * n
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn short_tone_and_command_after_anchor() {
        let mut ring = PrerollRing::new(WINDOW + 4, LEVEL_SAMPLES);
        let mut seed = 41_u32;
        for _ in 0..WINDOW {
            let noise: [_; LEVEL_SAMPLES] = std::array::from_fn(|_| {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                (seed >> 16) as f32 / 65536.0 - 0.5
            });
            ring.push(&noise, 0.05);
        }
        assert!(detect(&ring, Some(0)));
        let tone: [_; LEVEL_SAMPLES] =
            std::array::from_fn(|i| if i % 80 < 40 { 0.05 } else { -0.05 });
        ring.push(&tone, 1.0);
        assert!(detect(&ring, Some(0)));
        ring.push(&tone, 1.0);
        assert!(!detect(&ring, Some(0)));
        assert!(detect(&ring, Some(2 * LEVEL_SAMPLES)));
        assert!(!detect(&ring, None));
        assert!(!detect(&ring, Some(ring.stored() + 1)));
        ring.clear();
        assert!(!detect(&ring, Some(0)));
    }
}
