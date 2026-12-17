//! Every libc call of the binary outside the crash handler.

use std::ffi::CStr;
use std::fs::File;
use std::io;
use std::os::fd::{FromRawFd, RawFd};

/// Анонимный файл в памяти для встроенного WAV. Системный вызов не требует glibc 2.27.
pub fn memfd(name: &CStr) -> io::Result<File> {
    // SAFETY: name — живая строка с завершающим NUL; флаг соответствует ABI memfd_create.
    let fd = unsafe { libc::syscall(libc::SYS_memfd_create, name.as_ptr(), libc::MFD_CLOEXEC) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    #[allow(
        clippy::unnecessary_cast,
        clippy::cast_possible_truncation,
        reason = "syscall возвращает c_long, а успешный результат memfd_create — дескриптор типа int"
    )]
    let fd = fd as RawFd;
    // SAFETY: memfd_create вернул новый открытый дескриптор, и владельца у него пока нет.
    Ok(unsafe { File::from_raw_fd(fd) })
}

pub fn init_media_env() {
    // SAFETY: main вызывает это до загрузки библиотек, запуска рантайма и потоков.
    unsafe { pulsar_media::set_ssl_cert_file() };
}

/// Straight to fd 2, bypassing std's stderr lock (a hung teardown may hold it).
pub fn write_stderr(msg: &[u8]) {
    // SAFETY: the pointer and length describe a live byte slice.
    let _ = unsafe { libc::write(2, msg.as_ptr().cast(), msg.len()) };
}

/// Leaves without running exit handlers or destructors.
pub fn exit_now(status: i32) -> ! {
    // SAFETY: _exit has no preconditions.
    unsafe { libc::_exit(status) }
}
