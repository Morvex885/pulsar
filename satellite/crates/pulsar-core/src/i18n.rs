//! Язык новых сообщений процесса, независимо от системной локали и языка Assist.
use std::sync::atomic::{AtomicU8, Ordering};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(u8)]
pub enum Language {
    #[default]
    Ru,
    En,
}

impl Language {
    pub const ALL: [Self; 2] = [Self::Ru, Self::En];

    pub const fn code(self) -> &'static str {
        match self {
            Self::Ru => "ru",
            Self::En => "en",
        }
    }

    pub const fn label(self) -> &'static str {
        match self {
            Self::Ru => "Русский",
            Self::En => "English",
        }
    }

    pub fn from_code(value: &str) -> Option<Self> {
        let base = value.split(['-', '_']).next()?;
        Self::ALL
            .into_iter()
            .find(|l| l.code().eq_ignore_ascii_case(base))
    }

    pub fn from_label(value: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|l| l.label() == value)
    }
}

static CURRENT: AtomicU8 = AtomicU8::new(Language::Ru as u8);

pub fn language() -> Language {
    Language::ALL[CURRENT.load(Ordering::Relaxed) as usize]
}

pub fn set_language(lang: Language) {
    CURRENT.store(lang as u8, Ordering::Relaxed);
}

/// Только для утилит: демон читает настройку станции из state.conf.
pub fn init_from_env() {
    set_language(
        std::env::var("PULSAR_LANG")
            .ok()
            .as_deref()
            .and_then(Language::from_code)
            .unwrap_or_default(),
    );
}

/// Исчерпывающий match и явные аргументы write! проверяют каждый перевод при сборке.
#[macro_export]
macro_rules! messages {
    ($($(#[$attr:meta])* $name:ident $(($($arg:ident: $ty:ty),+ $(,)?))? { $($body:tt)* })*) => {
        $($(#[$attr])* $crate::messages!(@entry $name $(($($arg: $ty),+))? { $($body)* });)*
    };
    (@entry $name:ident { $($variant:ident => $text:literal),+ $(,)? }) => {
        pub const fn $name(lang: $crate::i18n::Language) -> &'static str {
            match lang { $($crate::i18n::Language::$variant => $text),+ }
        }
    };
    (@entry $name:ident ($($arg:ident: $ty:ty),+) $body:tt) => {
        pub fn $name(lang: $crate::i18n::Language, $($arg: $ty),+) -> impl ::std::fmt::Display {
            ::std::fmt::from_fn(move |f| $crate::messages!(@render f lang ($($arg),+) $body))
        }
    };
    (@render $f:ident $lang:ident $args:tt { $($variant:ident => $text:literal),+ $(,)? }) => {
        match $lang { $($crate::i18n::Language::$variant => $crate::messages!(@write $f $text $args)),+ }
    };
    (@write $f:ident $text:literal ($($arg:ident),+)) => {
        ::std::write!($f, $text, $($arg = $arg),+)
    };
}
