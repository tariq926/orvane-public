//! Phase 2b Rust real-time audio engine for the Orvane voice socket.
//!
//! Speaks the same framing as `orvane.voice.protocol` so this binary can replace
//! `orvane-audio` behind the existing daemon voice socket.

pub mod aec;
pub mod client;
pub mod devices;
pub mod endpoint;
pub mod protocol;
pub mod shortcuts;
pub mod transport;
pub mod vad;
