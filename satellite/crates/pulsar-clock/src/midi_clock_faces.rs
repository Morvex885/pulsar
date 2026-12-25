//! Расположение дополнительных сегментов Миди по наблюдениям на заводской прошивке.
//! Карта каналов: dimap/yapanel-web docs/support/midi-clock-map.factory-9.json
//! blob 926d6d3189f35469ece64fec4bd32082ae1e5800.
//! Рисунки и анимации созданы отдельно от YAPanel.
use crate::clock_fx::{self, Anim, Frame};
use crate::font;
pub const EXTRA_NAMES: [&str; 14] = [
    "h1", "h2", "l1", "l2", "m1", "m2", "p1", "p2", "p4", "p5", "q1", "q2", "q4", "q5",
];
const H1: usize = 0;
const H2: usize = 1;
const L1: usize = 2;
const L2: usize = 3;
const M1: usize = 4;
const M2: usize = 5;
const P1: usize = 6;
const P2: usize = 7;
const P4: usize = 8;
const P5: usize = 9;
const Q1: usize = 10;
const Q2: usize = 11;
const Q4: usize = 12;
const Q5: usize = 13;

const A: u8 = 1;
const B: u8 = 2;
const C: u8 = 4;
const D: u8 = 8;
const E: u8 = 16;
const F: u8 = 32;
const G: u8 = 64;
fn shape(g: [u8; 4], extra: &[usize]) -> Frame {
    let mut frame = Frame::default();
    for (dst, mask) in frame.seg.iter_mut().zip(g) {
        for (i, v) in dst.iter_mut().enumerate() {
            *v = if mask & (1 << i) != 0 { 255 } else { 0 };
        }
    }
    for &i in extra {
        frame.midi_extra[i] = 255;
    }
    frame
}
fn face_static(id: i32) -> Frame {
    match id {
        // Порядок совпадает с FACE_NAMES, чтобы сохранить выбор Home Assistant.
        0 => shape([0, E | D, D | C, 0], &[P1, P5, L1, L2]), // Smiley
        1 => shape([0, F | A, A | B, 0], &[P1, P5, H1, H2]), // Sad
        2 => shape([0, G, G, 0], &[P1, P5, M1, M2]),         // Neutral
        3 => shape([A | B | F, 0, 0, A | B | F], &[P1, P5, H1, H2, L1, L2]), // Surprised
        4 => shape([B | F, G, G, B | F], &[P1, P5, M1, M2]), // Angry
        5 => shape([0, E | D, D | C, G], &[P1, L1, L2]),     // Wink
        6 => shape([0, F | E | D, D | C | B, 0], &[P1, P5, H1, H2, L1, L2]), // Big Smile
        7 => shape([G, 0, 0, G], &[M1, M2]),                 // Sleepy
        8 => shape([B | C | E | F, D, D, B | C | E | F], &[Q1, Q5, L1, L2]), // Dead
        9 => shape([A | B | F, E | D, D | C, A | B | F], &[L1, L2]), // Cool
        10 => shape(
            [A | F | B, E | D, D | C, A | F | B],
            &[P1, P5, Q1, Q5, L1, L2],
        ), // Love
        11 => shape(
            [A | B | C | D | E | F, G, G, A | B | C | D | E | F],
            &[P1, P5, M1, M2],
        ), // Robot
        12 => shape([E | D | C, 0, 0, E | D | C], &[Q2, Q4, M1, M2]), // UwU
        13 => shape([E | D | C, 0, 0, E | D | C], &[L1, L2]), // UwU thin
        14 => shape([A | B | F, E | D, D | C, A | B | F], &[L1, L2, P2, P4]), // UwU happy
        15 => shape(
            [A | B | C | D | E | F, 0, 0, A | B | C | D | E | F],
            &[P1, P5, M1, M2],
        ), // OwO
        16 => shape([B | C | G, E | D, D | C, E | F | G], &[L1, L2]), // >w<
        _ => Frame::default(),
    }
}
pub fn face(id: i32, t: i64) -> Frame {
    let t = t.max(0);
    if id == font::FACE_ALL {
        return face_static(((t / font::FACE_CYCLE_MS) % i64::from(font::FACE_BLINK)) as i32);
    }
    if id == font::FACE_BLINK {
        return if t % 3000 < 2800 {
            face_static(0)
        } else {
            shape([G, E | D, D | C, G], &[L1, L2])
        };
    }
    face_static(id)
}
pub fn render(a: Anim, t: i64) -> Frame {
    let t = t.max(0);
    let phase = t % clock_fx::duration_ms(a);
    match a {
        // Яркость задаёт общий регулятор тока, сегменты только включаются и выключаются.
        Anim::Listening => {
            if phase < 500 {
                shape([0, 0, 0, 0], &[P1, P5, M1, M2])
            } else {
                shape([0, 0, 0, 0], &[P1, P5, Q2, Q4])
            }
        }
        Anim::Thinking => {
            let dot = [P1, P2, M1, M2, P4, P5][(phase * 6 / clock_fx::duration_ms(a)) as usize];
            shape([0, 0, 0, 0], &[dot])
        }
        Anim::Speaking => {
            if (phase / 220) % 2 == 0 {
                shape([0, 0, 0, 0], &[P1, P5, M1, M2])
            } else {
                shape([0, E | D, D | C, 0], &[P1, P5, H1, H2, L1, L2])
            }
        }
        Anim::Boot => {
            if t >= clock_fx::duration_ms(a) {
                Frame::default()
            } else {
                face(font::FACE_BLINK, t)
            }
        }
        // Для таймера и плеера достаточно штатных сегментов.
        _ => clock_fx::render(a, t),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn catalog_is_distinct_and_bounded() {
        let mut all = Vec::new();
        for id in 0..font::FACE_BLINK {
            let f = face(id, 0);
            assert_ne!(f, Frame::default());
            assert!(f.midi_extra.contains(&255));
            assert_eq!(f.colon, 0);
            assert_eq!(f.center, 0);
            assert!(!all.contains(&f), "duplicate face {id}");
            all.push(f);
        }
        assert_eq!(face(-1, 0), Frame::default());
        assert_eq!(face(font::FACE_ALL, 34000), face(0, 0));
        assert_ne!(face(font::FACE_BLINK, 0), face(font::FACE_BLINK, 2800));
        assert_eq!(face(font::FACE_BLINK, 3000), face(font::FACE_BLINK, 0));
    }
    #[test]
    fn voice_states_loop_and_are_distinct() {
        for a in [Anim::Listening, Anim::Thinking, Anim::Speaking] {
            assert_eq!(render(a, 0), render(a, clock_fx::duration_ms(a)));
            assert!(render(a, 0).midi_extra.contains(&255));
            assert_ne!(
                render(a, 0),
                render(a, if a == Anim::Speaking { 300 } else { 600 })
            );
        }
        assert_ne!(render(Anim::Listening, 0), render(Anim::Thinking, 0));
        assert_eq!(render(Anim::Boot, 4880), Frame::default());
    }
    #[test]
    fn preserves_ringing_and_media() {
        for a in [Anim::Ringing, Anim::Pause, Anim::Next, Anim::Previous] {
            for t in [0, 200, 480, 800, 2000, 5000] {
                assert_eq!(render(a, t), clock_fx::render(a, t));
            }
        }
    }
    #[test]
    fn no_colliding_sysfs_names() {
        let unique: std::collections::HashSet<_> = EXTRA_NAMES.iter().collect();
        assert_eq!(unique.len(), 14);
        assert!(!EXTRA_NAMES.contains(&"p3"));
        assert!(!EXTRA_NAMES.contains(&"q3"));
        assert!(!EXTRA_NAMES.contains(&"deg"));
    }
}
