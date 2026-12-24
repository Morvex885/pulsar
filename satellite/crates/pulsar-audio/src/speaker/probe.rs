use super::{BODY, Embedder, HEAD, ffi, gallery};
use ring::digest::{Context, SHA256};
use std::io::Read;
use std::path::Path;

const CONFIG: &str = "/system/vendor/quasar/bio_lingware/features_config.json";

pulsar_core::messages! {
    bad_output {
        Ru => "некорректный результат модели ECAPA",
        En => "invalid ECAPA output"
    }
}

#[must_use]
pub fn files_present() -> bool {
    [BODY, HEAD, CONFIG, ffi::TFLITE]
        .iter()
        .all(|p| Path::new(p).is_file())
}

fn compatible(config: &serde_json::Value) -> bool {
    config["window-type"] == "hamming"
        && [
            ("sample-frequency", 16000.),
            ("frame-length", 40.),
            ("frame-shift", 24.),
            ("num-mel-bins", 80.),
            ("preemphasis-coefficient", 0.97),
        ]
        .iter()
        .all(|&(key, value)| config[key].as_f64() == Some(value))
}

fn space() -> std::io::Result<String> {
    let mut id = Context::new(&SHA256);
    id.update(b"pulsar-ecapa-cmn-v1\0");
    let mut buf = [0; 8192];
    for path in [BODY, HEAD] {
        let mut file = std::fs::File::open(path)?;
        let mut hash = Context::new(&SHA256);
        loop {
            let n = file.read(&mut buf)?;
            if n == 0 {
                break;
            }
            hash.update(&buf[..n]);
        }
        id.update(hash.finish().as_ref());
    }
    use std::fmt::Write;
    let mut result = String::with_capacity(64);
    for b in id.finish().as_ref() {
        let _ = write!(result, "{b:02x}");
    }
    Ok(result)
}

impl Embedder {
    pub fn open_checked() -> Result<Self, String> {
        let data = std::fs::read(CONFIG).map_err(|e| e.to_string())?;
        if !compatible(&serde_json::from_slice(&data).map_err(|e| e.to_string())?) {
            return Err("features_config.json".into());
        }
        let mut model = Self {
            space: space().map_err(|e| e.to_string())?,
            body: ffi::Interp::open(Path::new(BODY))?,
            head: ffi::Interp::open(Path::new(HEAD))?,
        };
        let mut hidden = vec![0.; 40 * 128];
        let mut input = [0.; 20 * 80];
        for (block, out) in hidden
            .as_chunks_mut::<{ 20 * 128 }>()
            .0
            .iter_mut()
            .enumerate()
        {
            for (i, x) in input.iter_mut().enumerate() {
                *x = (f32::from(((block * 1600 + i) % 31) as u8) - 15.) / 16.;
            }
            model.body.run(&[1, 20, 80], &input, out)?;
        }
        let mut output = vec![0.; gallery::EMBEDDING_DIM];
        model.head.run(&[1, 40, 128], &hidden, &mut output)?;
        gallery::normalized(output).ok_or_else(|| bad_output(pulsar_core::i18n::language()))?;
        Ok(model)
    }
}

#[test]
fn feature_contract() {
    let mut c = serde_json::json!({"window-type":"hamming","frame-length":40.0,"frame-shift":24,"num-mel-bins":80,"preemphasis-coefficient":0.97,"sample-frequency":16000,"extra":true});
    assert!(compatible(&c));
    c["frame-shift"] = 10.into();
    assert!(!compatible(&c));
    c["frame-shift"] = "24".into();
    assert!(!compatible(&c));
}
