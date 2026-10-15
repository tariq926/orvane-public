//! Stub devices when the `hardware` feature is off (no ALSA / cpal link).

use crate::protocol::FRAME_BYTES;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum DeviceError {
    #[error(
        "audio hardware support not compiled in; install libasound2-dev and rebuild with \
         --features hardware"
    )]
    Unavailable,
}

pub struct Capture;

impl Capture {
    pub fn open() -> Result<Self, DeviceError> {
        Err(DeviceError::Unavailable)
    }

    pub fn next_frame(&self) -> Option<Vec<u8>> {
        let _ = FRAME_BYTES;
        None
    }
}

pub struct Player;

impl Player {
    pub fn open() -> Result<Self, DeviceError> {
        Err(DeviceError::Unavailable)
    }

    pub fn play_s16le_16k(&self, _pcm: &[u8]) {}

    pub fn cancel(&self) {}

    pub fn playing(&self) -> bool {
        false
    }
}
