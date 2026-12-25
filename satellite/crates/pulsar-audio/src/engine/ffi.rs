//! libyandex_evil.so through dlopen: every symbol is resolved once into [`Lib`]; the wrappers
//! below are the only callers of those pointers.
//!
//! Signatures recovered by reverse engineering maind, verified on the device:
//! - VQE functions return a `YandexVqeC_Error*` (null on success);
//! - spotter functions take a trailing `spotter_error**`, set on failure;
//! - VQE I/O is float in [-1, 1], frame-interleaved; Process consumes GetInputChunkSize() frames
//!   (Midi: 3072 @ 96 kHz, Lite 2: 1536 @ 48 kHz, Mini 3 and Mini: 768 @ 48 kHz) and yields
//!   GetProcessingFrame() samples (512 @ 16 kHz, 256 on the Mini 3 and Mini) per output channel;
//!   output channel types follow voicetech.AudioInputChannelType;
//! - spotter input is s16le interleaved in the channel order given to
//!   spotter_create_multichannel.

use std::error::Error as _;
use std::ffi::{CStr, CString, c_char, c_int, c_long, c_void};
use std::os::unix::ffi::OsStrExt as _;
use std::path::Path;
use std::ptr::{self, NonNull};
use std::sync::LazyLock;

use pulsar_core::i18n::language;

use super::SPOTTER_TYPES;
use crate::messages as msg;

use libloading::os::unix::{Library, RTLD_GLOBAL, RTLD_NOW};

// Highest voicetech.AudioInputChannelType value passed to GetOutputChannelData.
const MAX_CHANNEL_TYPE: i32 = 16;

const ICONV: &str = "/system/vendor/quasar/libs/libiconv.so";
const TFLITE: &str = "/system/vendor/quasar/libs/libtflite.so";
const EVIL: &str = "/system/vendor/quasar/libs/libyandex_evil.so";

type P = *mut c_void;

/// The library's C API as function pointers; the library is never unloaded, so they stay valid
/// for the life of the process.
#[derive(Clone, Copy)]
pub struct Lib {
    cfg_create: unsafe extern "C" fn(*const c_char, *mut P) -> P,
    cfg_free: unsafe extern "C" fn(P),
    cfg_chunk: unsafe extern "C" fn(P) -> c_int,
    cfg_frame: unsafe extern "C" fn(P) -> c_int,
    cfg_output_count: Option<unsafe extern "C" fn(P, c_int, *mut c_int) -> P>,
    vqe_create: unsafe extern "C" fn(P, *const c_char, usize, *const c_void, *mut P) -> P,
    vqe_free: unsafe extern "C" fn(P),
    vqe_process: unsafe extern "C" fn(P, *const f32, usize, *const f32, usize) -> P,
    vqe_out: unsafe extern "C" fn(P, c_int, usize, *mut *const f32, *mut usize) -> P,
    vqe_errmsg: unsafe extern "C" fn(P) -> *const c_char,
    vqe_errfree: unsafe extern "C" fn(P),
    sp_conf_read: unsafe extern "C" fn(*const c_char, *mut P) -> P,
    sp_conf_free: unsafe extern "C" fn(P, *mut P),
    sp_custom: Option<unsafe extern "C" fn(P, *const c_char, *mut P) -> c_int>,
    sp_conf_rate: unsafe extern "C" fn(P, *mut P) -> c_int,
    sp_conf_chans: unsafe extern "C" fn(P, c_long, *mut P) -> c_long,
    sp_create: unsafe extern "C" fn(P, c_int, c_int, *const c_int, bool, *mut P) -> P,
    sp_destroy: unsafe extern "C" fn(P, *mut P),
    sp_submit: unsafe extern "C" fn(P, *const c_void, usize, *mut P),
    sp_next: unsafe extern "C" fn(P, *mut P) -> c_int,
    sp_phrase: unsafe extern "C" fn(P, *mut P) -> *const c_char,
    sp_errmsg: unsafe extern "C" fn(P) -> *const c_char,
    sp_errfree: unsafe extern "C" fn(P),
    // ww_offline печатает имена событий; демон сверяет по ним номера 2/5 перед чтением якоря,
    // без символа пре-ролла нет.
    event_name: Option<unsafe extern "C" fn(c_int) -> *const c_char>,
    // Байты входа после точки хита; необязателен (без него нет пре-ролла после wake word). Читать
    // только сразу после подтверждения, иначе библиотека делает abort.
    // см. docs/hardware.md, «Библиотеки Яндекса (C API)»
    sp_unhandled: Option<unsafe extern "C" fn(P, *mut P) -> c_int>,
}

/// Why [`Lib::load`] failed.
#[derive(Clone, Debug)]
pub enum LoadError {
    /// dlerror() text.
    Open(String),
    /// The first required symbol the library does not export.
    Missing(&'static str),
}

fn dl_error(e: libloading::Error) -> String {
    // The source carries dlerror()'s text ("<file>: cannot open shared object file: ...").
    match e.source() {
        Some(src) => src.to_string(),
        None => e.to_string(),
    }
}

#[allow(
    clippy::useless_conversion,
    reason = "long is 32-bit on armhf, 64-bit on aarch64"
)]
fn from_long(v: c_long) -> i64 {
    i64::from(v)
}

/// Resolves `name` as a function pointer of type `T`.
///
/// # Safety
/// `T` must be the function pointer type matching the C prototype of `name`.
unsafe fn sym<T: Copy>(lib: &Library, name: &'static str) -> Result<T, LoadError> {
    // SAFETY: the caller guarantees T matches the symbol's prototype; the library is never
    // unloaded (Lib::load leaks its handle), so the pointer stays valid.
    unsafe { lib.get::<T>(name.as_bytes()) }
        .map(|s| *s)
        .map_err(|_| LoadError::Missing(name))
}

/// dlopen(path, RTLD_NOW | RTLD_GLOBAL), never unloaded. Err = dlerror text.
fn open_global(path: &str) -> Result<(), String> {
    // SAFETY: the firmware libraries' initialisers have no preconditions; they are never
    // unloaded.
    let lib = unsafe { Library::open(Some(path), RTLD_NOW | RTLD_GLOBAL) }.map_err(dl_error)?;
    let _handle = lib.into_raw();
    Ok(())
}

/// libyandex_evil.so needs libtflite.so and, on the Lite 2, libiconv.so from its own directory,
/// which is not on the loader's search path: both are loaded first (global, never unloaded), so
/// no LD_LIBRARY_PATH is needed. The C++ daemon found libiconv.so already loaded by GStreamer's
/// GLib (the player started before the microphone); the Midi's library does not need it and
/// its absence is not an error. Done once per process, like [`Lib::load`]. Err = dlerror text for
/// libtflite.so.
pub fn preload_deps() -> Result<(), String> {
    static DEPS: LazyLock<Result<(), String>> = LazyLock::new(|| {
        let _ = open_global(ICONV);
        open_global(TFLITE)
    });
    DEPS.clone()
}

impl Lib {
    /// dlopen("libyandex_evil.so", RTLD_NOW | RTLD_GLOBAL) and every symbol the daemon uses, once
    /// per process (later calls return the same outcome); the library stays loaded for the life
    /// of the process, as in the C++ daemon.
    pub fn load() -> Result<Lib, LoadError> {
        static LIB: LazyLock<Result<Lib, LoadError>> = LazyLock::new(Lib::open);
        LIB.clone()
    }

    pub(super) fn supports_phrases(&self) -> bool {
        self.sp_custom.is_some()
    }

    fn open() -> Result<Lib, LoadError> {
        // SAFETY: the library's initialisers have no preconditions; it is never unloaded.
        let lib = unsafe { Library::open(Some(EVIL), RTLD_NOW | RTLD_GLOBAL) }
            .map_err(|e| LoadError::Open(dl_error(e)))?;
        // SAFETY: `resolve` reads symbols of the library just opened.
        let resolved = unsafe { Self::resolve(&lib) };
        // Never unloaded, also after a missing symbol (as the C++ daemon).
        let _handle = lib.into_raw();
        resolved
    }

    /// # Safety
    /// `lib` must be libyandex_evil.so and stay loaded for the life of the process.
    unsafe fn resolve(lib: &Library) -> Result<Lib, LoadError> {
        // SAFETY: every type below is the prototype recovered from maind (module comment), with
        // size_t = usize, long = c_long, bool = C++ bool and the opaque handles as void*.
        unsafe {
            Ok(Lib {
                cfg_create: sym(lib, "YandexVqeC_Config_CreateFromPreset")?,
                cfg_free: sym(lib, "YandexVqeC_Config_Free")?,
                cfg_chunk: sym(lib, "YandexVqeC_Config_GetInputChunkSize")?,
                cfg_frame: sym(lib, "YandexVqeC_Config_GetProcessingFrame")?,
                cfg_output_count: sym(lib, "YandexVqeC_Config_GetOutputChannelCount").ok(),
                vqe_create: sym(lib, "YandexVqeC_Create")?,
                vqe_free: sym(lib, "YandexVqeC_Free")?,
                vqe_process: sym(lib, "YandexVqeC_Process")?,
                vqe_out: sym(lib, "YandexVqeC_GetOutputChannelData")?,
                vqe_errmsg: sym(lib, "YandexVqeC_Error_GetMessage")?,
                vqe_errfree: sym(lib, "YandexVqeC_Error_Free")?,
                sp_conf_read: sym(lib, "spotter_conf_read")?,
                sp_conf_free: sym(lib, "spotter_conf_free")?,
                sp_custom: sym(lib, "spotter_conf_set_custom_phrase").ok(),
                sp_conf_rate: sym(lib, "spotter_conf_native_sample_rate")?,
                sp_conf_chans: sym(lib, "spotter_conf_get_required_channel_count")?,
                sp_create: sym(lib, "spotter_create_multichannel")?,
                sp_destroy: sym(lib, "spotter_destroy")?,
                sp_submit: sym(lib, "spotter_submit_raw_data")?,
                sp_next: sym(lib, "spotter_get_next_event")?,
                sp_phrase: sym(lib, "spotter_get_current_phrase")?,
                sp_errmsg: sym(lib, "spotter_error_get_message")?,
                sp_errfree: sym(lib, "spotter_error_free")?,
                event_name: sym(lib, "event_id_to_str").ok(),
                sp_unhandled: sym(lib, "spotter_get_unhandled_nbytes").ok(),
            })
        }
    }

    /// event_id_to_str(ev); None when the library does not export it.
    pub fn event_name(&self, ev: i32) -> Option<String> {
        let f = self.event_name?;
        // SAFETY: plain lookup of a static name for any value.
        let s = unsafe { f(ev) };
        // SAFETY: null or a static NUL-terminated string.
        Some(unsafe { text(s) })
    }

    /// Есть ли `spotter_get_unhandled_nbytes` в этой сборке библиотеки.
    pub fn has_unhandled_bytes(&self) -> bool {
        self.sp_unhandled.is_some()
    }

    /// Message of a VQE error (freed here); Ok for null.
    fn vqe_result(&self, err: P) -> Result<(), String> {
        if err.is_null() {
            return Ok(());
        }
        // SAFETY: `err` is a live YandexVqeC_Error returned by the library; its message is copied
        // before the error is freed, exactly once.
        let msg = unsafe { text((self.vqe_errmsg)(err)) };
        // SAFETY: as above.
        unsafe { (self.vqe_errfree)(err) };
        Err(msg)
    }

    /// Message of a spotter error (freed here); None for null.
    fn sp_error(&self, err: P) -> Option<String> {
        if err.is_null() {
            return None;
        }
        // SAFETY: `err` is a live spotter_error set by the library; its message is copied before
        // the error is freed, exactly once.
        let msg = unsafe { text((self.sp_errmsg)(err)) };
        // SAFETY: as above.
        unsafe { (self.sp_errfree)(err) };
        Some(msg)
    }

    /// `spotter_conf_read` возвращает ошибку, текст которой можно прочитать, но
    /// `spotter_error_free` на ней роняет процесс.
    // см. docs/hardware.md, «Библиотеки Яндекса (C API)»
    fn sp_conf_error(&self, err: NonNull<c_void>) -> String {
        // SAFETY: `err` — живая spotter_error от spotter_conf_read; читается только текст.
        unsafe { text((self.sp_errmsg)(err.as_ptr())) }
    }
}

/// Copies a C string; "" for null.
///
/// # Safety
/// `p` is null or points to a NUL-terminated string that stays valid during the call.
unsafe fn text(p: *const c_char) -> String {
    if p.is_null() {
        return String::new();
    }
    // SAFETY: forwarded caller guarantee.
    unsafe { CStr::from_ptr(p) }.to_string_lossy().into_owned()
}

fn path_cstr(p: &Path) -> Result<CString, String> {
    CString::new(p.as_os_str().as_bytes())
        .map_err(|_| msg::nul_path(language(), p.display()).to_string())
}

/// The step of [`Vqe::new`] that failed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum VqeStep {
    /// YandexVqeC_Config_CreateFromPreset
    Config,
    /// YandexVqeC_Create
    Create,
}

/// A VQE instance with its config; both freed on drop (instance first).
pub struct Vqe {
    lib: Lib,
    cfg: P,
    vqe: P,
    chunk: i32,
    frame: i32,
    /// Expected sample counts of one Process call: chunk × mic / speaker channels.
    mic_samples: usize,
    spk_samples: usize,
    /// Outputs exist only after a successful Process.
    processed: bool,
}

// SAFETY: the VQE is used by one thread at a time (Vqe is not Sync and every call that runs the
// engine takes &mut self or happens on the owning thread); the C++ daemon created it on the main
// thread and ran it on the processing thread the same way.
unsafe impl Send for Vqe {}

impl Vqe {
    /// YandexVqeC_Config_CreateFromPreset(preset) + YandexVqeC_Create(cfg, models, 0, NULL).
    /// `nmic` / `nspk`: the preset's channel counts (the model's mic / speaker channels); every
    /// `process` call must bring exactly one chunk of them.
    pub fn new(
        lib: &Lib,
        preset: &str,
        models: &Path,
        nmic: usize,
        nspk: usize,
    ) -> Result<Vqe, (VqeStep, String)> {
        let preset = CString::new(preset).map_err(|_| {
            (
                VqeStep::Config,
                msg::nul_preset(language(), preset).to_string(),
            )
        })?;
        let models = path_cstr(models).map_err(|e| (VqeStep::Create, e))?;
        if nmic == 0 || nspk == 0 {
            return Err((
                VqeStep::Config,
                msg::vqe_channel_counts(language(), nmic, nspk).to_string(),
            ));
        }
        let mut v = Vqe {
            lib: *lib,
            cfg: ptr::null_mut(),
            vqe: ptr::null_mut(),
            chunk: 0,
            frame: 0,
            mic_samples: 0,
            spk_samples: 0,
            processed: false,
        };
        // SAFETY: NUL-terminated preset, out-pointer to a field; a config set despite an error is
        // freed by Drop, as the C++ engine's destructor did.
        let err = unsafe { (lib.cfg_create)(preset.as_ptr(), &mut v.cfg) };
        lib.vqe_result(err).map_err(|e| (VqeStep::Config, e))?;
        if v.cfg.is_null() {
            return Err((VqeStep::Config, msg::no_config(language()).into()));
        }
        // SAFETY: valid config.
        v.chunk = unsafe { (lib.cfg_chunk)(v.cfg) };
        // SAFETY: valid config.
        v.frame = unsafe { (lib.cfg_frame)(v.cfg) };
        let chunk = usize::try_from(v.chunk).unwrap_or(0);
        v.mic_samples = chunk * nmic;
        v.spk_samples = chunk * nspk;
        // SAFETY: valid config, NUL-terminated models directory, no extra settings (0, NULL),
        // out-pointer to a field.
        let err = unsafe { (lib.vqe_create)(v.cfg, models.as_ptr(), 0, ptr::null(), &mut v.vqe) };
        lib.vqe_result(err).map_err(|e| (VqeStep::Create, e))?;
        if v.vqe.is_null() {
            return Err((VqeStep::Create, msg::no_instance(language()).into()));
        }
        Ok(v)
    }

    /// YandexVqeC_Config_GetInputChunkSize: capture frames per Process call.
    pub fn chunk(&self) -> i32 {
        self.chunk
    }

    /// YandexVqeC_Config_GetProcessingFrame: output samples per channel and chunk.
    pub fn frame(&self) -> i32 {
        self.frame
    }

    /// Маска выходов из пресета или, если её не удалось прочитать, из пробного чанка.
    // см. docs/hardware.md, «Библиотеки Яндекса (C API)»
    pub(super) fn output_mask(&mut self) -> Result<u32, String> {
        if let Some(count) = self.lib.cfg_output_count {
            let mut mask = 0;
            let result = (0..=MAX_CHANNEL_TYPE).try_for_each(|ty| {
                let mut n = 0;
                // SAFETY: живой cfg, допустимый тип канала, выходной указатель на c_int.
                let err = unsafe { count(self.cfg, ty, &mut n) };
                self.lib.vqe_result(err)?;
                if n > 0 {
                    mask |= 1 << ty;
                }
                Ok::<(), String>(())
            });
            match result {
                Ok(()) => return Ok(mask),
                Err(e) => log::warn!("{}", msg::probe_vqe_outputs(language(), e)),
            }
        }
        let silence = vec![0.0; self.mic_samples.max(self.spk_samples)];
        self.process(&silence[..self.mic_samples], &silence[..self.spk_samples])?;
        let mut mask = 0;
        for ty in 0..=MAX_CHANNEL_TYPE {
            if self.output(ty).is_ok_and(|d| !d.is_empty()) {
                mask |= 1 << ty;
            }
        }
        Ok(mask)
    }

    /// One chunk: `mics` / `spk` frame-interleaved, `chunk()` frames each of the preset's
    /// channels; other lengths are refused without calling the library.
    pub fn process(&mut self, mics: &[f32], spk: &[f32]) -> Result<(), String> {
        if mics.len() != self.mic_samples || spk.len() != self.spk_samples || mics.is_empty() {
            return Err(msg::vqe_sample_counts(
                language(),
                mics.len(),
                spk.len(),
                self.mic_samples,
                self.spk_samples,
            )
            .to_string());
        }
        // SAFETY: valid instance; both buffers are live for the call and hold exactly one chunk
        // of the preset's channels (checked above), the counts the library is given.
        let err = unsafe {
            (self.lib.vqe_process)(self.vqe, mics.as_ptr(), mics.len(), spk.as_ptr(), spk.len())
        };
        self.processed = false;
        self.lib.vqe_result(err)?;
        self.processed = true;
        Ok(())
    }

    /// Output channel `ty` (voicetech.AudioInputChannelType, 0..=16) of the last chunk; empty
    /// when the preset has no such output, for any other type and before the first `process`.
    /// Valid until the next `process`.
    pub fn output(&self, ty: i32) -> Result<&[f32], String> {
        if !self.processed || !(0..=MAX_CHANNEL_TYPE).contains(&ty) {
            return Ok(&[]);
        }
        let mut d: *const f32 = ptr::null();
        let mut n = 0usize;
        // SAFETY: valid instance, out-pointers to locals.
        let err = unsafe { (self.lib.vqe_out)(self.vqe, ty, 0, &mut d, &mut n) };
        self.lib.vqe_result(err)?;
        if d.is_null() || n == 0 {
            return Ok(&[]);
        }
        // SAFETY: the library hands out `n` floats of its output buffer for this channel; it is
        // rewritten only by the next YandexVqeC_Process, which needs &mut self, so the slice
        // cannot outlive it. Outputs of several channels are held at once, as the C++ engine did.
        Ok(unsafe { std::slice::from_raw_parts(d, n) })
    }
}

impl Drop for Vqe {
    fn drop(&mut self) {
        if !self.vqe.is_null() {
            // SAFETY: created by YandexVqeC_Create, freed once.
            unsafe { (self.lib.vqe_free)(self.vqe) };
        }
        if !self.cfg.is_null() {
            // SAFETY: created by YandexVqeC_Config_CreateFromPreset, freed once, after the
            // instance built from it.
            unsafe { (self.lib.cfg_free)(self.cfg) };
        }
    }
}

pub(super) enum ConfReadError {
    Path(String),
    Rejected(String),
    NoConfig,
}

/// A spotter model config (spotter_conf_read); freed on drop.
pub struct SpotterConf {
    lib: Lib,
    conf: NonNull<c_void>,
}

// SAFETY: as Vqe: one thread at a time.
unsafe impl Send for SpotterConf {}

impl SpotterConf {
    /// spotter_conf_read(dir). Err(None): no config and no error message.
    pub fn read(lib: &Lib, dir: &Path) -> Result<SpotterConf, Option<String>> {
        Self::read_for_engine(lib, dir).map_err(|e| match e {
            ConfReadError::Path(e) | ConfReadError::Rejected(e) => Some(e),
            ConfReadError::NoConfig => None,
        })
    }

    pub(super) fn read_for_engine(lib: &Lib, dir: &Path) -> Result<Self, ConfReadError> {
        let dir = path_cstr(dir).map_err(ConfReadError::Path)?;
        let mut err = ptr::null_mut();
        // SAFETY: NUL-terminated directory, out-pointer to a local.
        let conf = unsafe { (lib.sp_conf_read)(dir.as_ptr(), &mut err) };
        if let Some(err) = NonNull::new(err) {
            // Конфиг, возвращённый вместе с ошибкой, недостоверен: C++-демон тоже не вызывал
            // для него spotter_conf_free.
            return Err(ConfReadError::Rejected(lib.sp_conf_error(err)));
        }
        NonNull::new(conf)
            .map(|conf| SpotterConf { lib: *lib, conf })
            .ok_or(ConfReadError::NoConfig)
    }

    pub(super) fn set_phrase(&mut self, phrase: &str) -> bool {
        let Some(set) = self.lib.sp_custom else {
            return false;
        };
        let Ok(name) = CString::new(phrase) else {
            return false;
        };
        let mut err = ptr::null_mut();
        // SAFETY: конфигурация ещё не передана спотеру. Библиотека копирует строку
        // до возврата, указатель ошибки принадлежит этому вызову.
        let ok = unsafe { set(self.conf.as_ptr(), name.as_ptr(), &mut err) };
        self.lib.sp_error(err).is_none() && ok == 1
    }

    /// spotter_conf_get_required_channel_count(conf, ty).
    pub fn channel_count(&self, ty: i64) -> Result<i64, String> {
        if !(0..SPOTTER_TYPES as i64).contains(&ty) {
            return Err(msg::channel_type_out_of_range(language(), ty).to_string());
        }
        // Lossless: 0..SPOTTER_TYPES fits any C long.
        let ty = ty as c_long;
        let mut err = ptr::null_mut();
        // SAFETY: valid config, out-pointer to a local.
        let n = unsafe { (self.lib.sp_conf_chans)(self.conf.as_ptr(), ty, &mut err) };
        match self.lib.sp_error(err) {
            Some(e) => Err(e),
            None => Ok(from_long(n)),
        }
    }

    /// spotter_conf_native_sample_rate: the value and the error, if any (the C++ daemon logged
    /// both).
    pub fn native_rate(&self) -> (i32, Option<String>) {
        let mut err = ptr::null_mut();
        // SAFETY: valid config, out-pointer to a local.
        let rate = unsafe { (self.lib.sp_conf_rate)(self.conf.as_ptr(), &mut err) };
        (rate, self.lib.sp_error(err))
    }
}

impl Drop for SpotterConf {
    fn drop(&mut self) {
        let mut err = ptr::null_mut();
        // SAFETY: created by spotter_conf_read, freed once; out-pointer to a local.
        unsafe { (self.lib.sp_conf_free)(self.conf.as_ptr(), &mut err) };
        if let Some(e) = self.lib.sp_error(err) {
            log::error!("spotter_conf_free: {e}");
        }
    }
}

/// A multichannel phrase spotter; destroyed on drop.
pub struct Spotter {
    lib: Lib,
    sp: NonNull<c_void>,
}

// SAFETY: as Vqe: one thread at a time.
unsafe impl Send for Spotter {}

impl Spotter {
    /// spotter_create_multichannel(conf, rate, types.len(), types, false): the spotter (if the
    /// library returned one) and the error (if it set one). Both can be present.
    pub fn create(
        conf: &SpotterConf,
        rate: i32,
        types: &[i32],
    ) -> (Option<Spotter>, Option<String>) {
        if let Some(t) = types
            .iter()
            .find(|&&t| !(0..SPOTTER_TYPES as i32).contains(&t))
        {
            return (
                None,
                Some(msg::channel_type_out_of_range(language(), t).to_string()),
            );
        }
        let Ok(n) = c_int::try_from(types.len()) else {
            return (
                None,
                Some(msg::spotter_channels(language(), types.len()).to_string()),
            );
        };
        let mut err = ptr::null_mut();
        // SAFETY: valid config; `types` holds `n` ints and outlives the call; out-pointer to a
        // local.
        let sp = unsafe {
            (conf.lib.sp_create)(conf.conf.as_ptr(), rate, n, types.as_ptr(), false, &mut err)
        };
        let lib = conf.lib;
        (
            NonNull::new(sp).map(|sp| Spotter { lib, sp }),
            lib.sp_error(err),
        )
    }

    /// spotter_submit_raw_data: s16 samples interleaved in the order of the creation types.
    pub fn submit(&mut self, pcm: &[i16]) -> Result<(), String> {
        let mut err = ptr::null_mut();
        // SAFETY: valid spotter; the byte count is that of `pcm`, live for the call; out-pointer
        // to a local.
        unsafe {
            (self.lib.sp_submit)(
                self.sp.as_ptr(),
                pcm.as_ptr().cast(),
                size_of_val(pcm),
                &mut err,
            )
        };
        self.lib.sp_error(err).map_or(Ok(()), Err)
    }

    /// spotter_get_next_event.
    pub fn next_event(&mut self) -> Result<i32, String> {
        let mut err = ptr::null_mut();
        // SAFETY: valid spotter, out-pointer to a local.
        let ev = unsafe { (self.lib.sp_next)(self.sp.as_ptr(), &mut err) };
        self.lib.sp_error(err).map_or(Ok(ev), Err)
    }

    /// spotter_get_current_phrase: the phrase (None for null) and the error, if any.
    pub fn phrase(&mut self) -> (Option<String>, Option<String>) {
        let mut err = ptr::null_mut();
        // SAFETY: valid spotter, out-pointer to a local.
        let p = unsafe { (self.lib.sp_phrase)(self.sp.as_ptr(), &mut err) };
        let phrase = if p.is_null() {
            None
        } else {
            // SAFETY: a NUL-terminated string owned by the spotter, copied before any other call
            // into it.
            Some(unsafe { text(p) })
        };
        (phrase, self.lib.sp_error(err))
    }

    /// spotter_get_unhandled_nbytes; None без символа. Только сразу после события 2/5 и phrase:
    /// без результата хита библиотека делает abort.
    pub fn unhandled_bytes(&mut self) -> Option<Result<i32, String>> {
        let f = self.lib.sp_unhandled?;
        let mut err = ptr::null_mut();
        // SAFETY: валидный спотер, out-указатель на локальную переменную; вызывающий читает сразу
        // после подтверждения, когда у спотера есть результат хита.
        let n = unsafe { f(self.sp.as_ptr(), &mut err) };
        Some(self.lib.sp_error(err).map_or(Ok(n), Err))
    }
}

impl Drop for Spotter {
    fn drop(&mut self) {
        let mut err = ptr::null_mut();
        // SAFETY: created by spotter_create_multichannel, destroyed once; out-pointer to a local.
        unsafe { (self.lib.sp_destroy)(self.sp.as_ptr(), &mut err) };
        if let Some(e) = self.lib.sp_error(err) {
            log::error!("spotter_destroy: {e}");
        }
    }
}
