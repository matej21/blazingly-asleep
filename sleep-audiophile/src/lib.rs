//! Hardware-accelerated silence: plays SECONDS of digital silence on the default ALSA output
//! and returns once the device has drained it. There is deliberately no timer fallback.
//!
//! Binds the few libasound calls it needs directly against the runtime library
//! (`libasound.so.2`), so building needs no ALSA development headers.

use std::ffi::{CStr, c_char, c_int, c_uint, c_ulong, c_void};
use std::fmt;
use std::ptr;
use std::time::Duration;

#[derive(Debug)]
pub enum Error {
    /// No playback device could be opened.
    NoDevice,
    Alsa {
        call: &'static str,
        message: String,
    },
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::NoDevice => write!(f, "no audio output device found"),
            Error::Alsa { call, message } => write!(f, "audio output failed in {call}: {message}"),
        }
    }
}

impl std::error::Error for Error {}

const REQUESTED_RATE: c_uint = 48_000;
const REQUESTED_CHANNELS: c_uint = 2;
const LATENCY_US: c_uint = 50_000;
const CHUNK_FRAMES: u64 = 4_800;

/// Plays `duration` of silence; the frame count follows the rate the device actually runs at.
pub fn sleep(duration: Duration) -> Result<(), Error> {
    let pcm = Pcm::open_default()?;
    // SAFETY (all calls below): `pcm.0` is a valid open handle until `Pcm` is dropped.
    check("snd_pcm_set_params", unsafe {
        ffi::snd_pcm_set_params(
            pcm.0,
            ffi::SND_PCM_FORMAT_S16_LE,
            ffi::SND_PCM_ACCESS_RW_INTERLEAVED,
            REQUESTED_CHANNELS,
            REQUESTED_RATE,
            1,
            LATENCY_US,
        )
    })?;
    let (rate, channels) = pcm.current_rate_and_channels()?;
    let total_frames = frames_for(duration, rate);

    let chunk_len = usize::try_from(CHUNK_FRAMES * u64::from(channels)).unwrap_or(usize::MAX);
    let silence = vec![0_i16; chunk_len];
    let mut written = 0;
    while written < total_frames {
        let frames = (total_frames - written).min(CHUNK_FRAMES);
        let request = c_ulong::try_from(frames).unwrap_or(c_ulong::MAX);
        let result = unsafe { ffi::snd_pcm_writei(pcm.0, silence.as_ptr().cast(), request) };
        match u64::try_from(result) {
            Ok(n) => written += n,
            Err(_) => {
                // Underruns and suspends are recoverable; anything else is reported.
                let code = c_int::try_from(result).unwrap_or(c_int::MIN);
                check("snd_pcm_writei", unsafe {
                    ffi::snd_pcm_recover(pcm.0, code, 1)
                })?;
            }
        }
    }
    check("snd_pcm_drain", unsafe { ffi::snd_pcm_drain(pcm.0) })
}

/// Frames needed to play `duration` at `rate` Hz, rounded to the nearest frame.
fn frames_for(duration: Duration, rate: u32) -> u64 {
    let frames = (duration.as_nanos() * u128::from(rate) + 500_000_000) / 1_000_000_000;
    u64::try_from(frames).unwrap_or(u64::MAX)
}

struct Pcm(*mut ffi::snd_pcm_t);

impl Pcm {
    fn open_default() -> Result<Self, Error> {
        // ALSA reports failures through return codes too; keep its diagnostics off stderr.
        unsafe { ffi::snd_lib_error_set_local(Some(discard_alsa_message)) };
        let mut handle = ptr::null_mut();
        let result = unsafe {
            ffi::snd_pcm_open(
                &mut handle,
                c"default".as_ptr(),
                ffi::SND_PCM_STREAM_PLAYBACK,
                0,
            )
        };
        if result < 0 || handle.is_null() {
            return Err(Error::NoDevice);
        }
        Ok(Pcm(handle))
    }

    fn current_rate_and_channels(&self) -> Result<(u32, u32), Error> {
        let mut params = ptr::null_mut();
        check("snd_pcm_hw_params_malloc", unsafe {
            ffi::snd_pcm_hw_params_malloc(&mut params)
        })?;
        let (mut rate, mut channels, mut dir) = (0, 0, 0);
        let result = unsafe {
            let mut result = ffi::snd_pcm_hw_params_current(self.0, params);
            if result >= 0 {
                result = ffi::snd_pcm_hw_params_get_rate(params, &mut rate, &mut dir);
            }
            if result >= 0 {
                result = ffi::snd_pcm_hw_params_get_channels(params, &mut channels);
            }
            ffi::snd_pcm_hw_params_free(params);
            result
        };
        check("snd_pcm_hw_params_current", result)?;
        Ok((rate, channels))
    }
}

impl Drop for Pcm {
    fn drop(&mut self) {
        unsafe { ffi::snd_pcm_close(self.0) };
    }
}

fn check(call: &'static str, result: c_int) -> Result<(), Error> {
    if result >= 0 {
        return Ok(());
    }
    // SAFETY: snd_strerror returns a static NUL-terminated string for any code.
    let message = unsafe { CStr::from_ptr(ffi::snd_strerror(result)) }
        .to_string_lossy()
        .into_owned();
    Err(Error::Alsa { call, message })
}

unsafe extern "C" fn discard_alsa_message(
    _file: *const c_char,
    _line: c_int,
    _function: *const c_char,
    _err: c_int,
    _fmt: *const c_char,
    _args: *mut c_void,
) {
}

#[allow(non_camel_case_types)]
mod ffi {
    use std::ffi::{c_char, c_int, c_long, c_uint, c_ulong, c_void};

    #[repr(C)]
    pub struct snd_pcm_t {
        _private: [u8; 0],
    }
    #[repr(C)]
    pub struct snd_pcm_hw_params_t {
        _private: [u8; 0],
    }

    pub const SND_PCM_STREAM_PLAYBACK: c_int = 0;
    pub const SND_PCM_FORMAT_S16_LE: c_int = 2;
    pub const SND_PCM_ACCESS_RW_INTERLEAVED: c_int = 3;

    /// `snd_local_error_handler_t`; the trailing `va_list` is passed as a pointer on this ABI.
    pub type LocalErrorHandler = unsafe extern "C" fn(
        *const c_char,
        c_int,
        *const c_char,
        c_int,
        *const c_char,
        *mut c_void,
    );

    #[link(name = "libasound.so.2", kind = "dylib", modifiers = "+verbatim")]
    unsafe extern "C" {
        pub fn snd_lib_error_set_local(
            handler: Option<LocalErrorHandler>,
        ) -> Option<LocalErrorHandler>;
        pub fn snd_pcm_open(
            pcm: *mut *mut snd_pcm_t,
            name: *const c_char,
            stream: c_int,
            mode: c_int,
        ) -> c_int;
        pub fn snd_pcm_set_params(
            pcm: *mut snd_pcm_t,
            format: c_int,
            access: c_int,
            channels: c_uint,
            rate: c_uint,
            soft_resample: c_int,
            latency_us: c_uint,
        ) -> c_int;
        pub fn snd_pcm_hw_params_malloc(params: *mut *mut snd_pcm_hw_params_t) -> c_int;
        pub fn snd_pcm_hw_params_free(params: *mut snd_pcm_hw_params_t);
        pub fn snd_pcm_hw_params_current(
            pcm: *mut snd_pcm_t,
            params: *mut snd_pcm_hw_params_t,
        ) -> c_int;
        pub fn snd_pcm_hw_params_get_rate(
            params: *const snd_pcm_hw_params_t,
            rate: *mut c_uint,
            dir: *mut c_int,
        ) -> c_int;
        pub fn snd_pcm_hw_params_get_channels(
            params: *const snd_pcm_hw_params_t,
            channels: *mut c_uint,
        ) -> c_int;
        pub fn snd_pcm_writei(
            pcm: *mut snd_pcm_t,
            buffer: *const c_void,
            frames: c_ulong,
        ) -> c_long;
        pub fn snd_pcm_recover(pcm: *mut snd_pcm_t, err: c_int, silent: c_int) -> c_int;
        pub fn snd_pcm_drain(pcm: *mut snd_pcm_t) -> c_int;
        pub fn snd_pcm_close(pcm: *mut snd_pcm_t) -> c_int;
        pub fn snd_strerror(errnum: c_int) -> *const c_char;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_second_at_48_khz_is_48000_frames() {
        assert_eq!(frames_for(Duration::from_secs(1), 48_000), 48_000);
        assert_eq!(frames_for(Duration::from_millis(100), 44_100), 4_410);
        assert_eq!(frames_for(Duration::ZERO, 48_000), 0);
    }
}
