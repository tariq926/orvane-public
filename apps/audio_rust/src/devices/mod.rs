//! Microphone capture and speaker playback.
//!
//! Enable the `hardware` feature (requires ALSA headers on Linux: `libasound2-dev`) for
//! real `cpal` I/O. Without it, open() fails with a clear message so protocol/VAD/AEC
//! unit tests still compile in CI.

// The queues are plain Rust, so they are built and tested without ALSA; only the `hardware`
// backend uses them.
#[cfg_attr(not(feature = "hardware"), allow(dead_code))]
mod queues;

#[cfg(feature = "hardware")]
mod cpal_backend;
#[cfg(feature = "hardware")]
pub use cpal_backend::{Capture, DeviceError, Player};

#[cfg(not(feature = "hardware"))]
mod stub;
#[cfg(not(feature = "hardware"))]
pub use stub::{Capture, DeviceError, Player};
