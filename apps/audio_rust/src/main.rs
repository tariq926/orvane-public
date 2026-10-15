//! Phase 2b scaffold for the Rust audio engine (docs/sdlc.md).
//!
//! Speaks the same 5-byte frame header as `orvane.voice.protocol` so the Python audio
//! process can be replaced behind the existing voice socket without changing the daemon.
//! Capture, VAD, AEC and shortcuts are not implemented here yet.

use byteorder::{BigEndian, WriteBytesExt};
use std::io::{self, Write};
use std::process::ExitCode;

const KIND_CONTROL: u8 = 1;
const KIND_AUDIO: u8 = 2;

fn main() -> ExitCode {
    eprintln!(
        "orvane-audio-rust: Phase 2b scaffold — wire framing only; use orvane-audio for capture"
    );
    if let Err(err) = demo_frame() {
        eprintln!("orvane-audio-rust: {err}");
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}

fn demo_frame() -> io::Result<()> {
    let body = br#"{"v":1,"turn":0,"type":"stop_heard"}"#;
    let mut out = Vec::new();
    write_frame(&mut out, KIND_CONTROL, body)?;
    // Length header must be big-endian u32 of the body only (protocol).
    assert_eq!(&out[..4], &(body.len() as u32).to_be_bytes());
    assert_eq!(out[4], KIND_CONTROL);
    let _ = KIND_AUDIO;
    Ok(())
}

fn write_frame<W: Write>(writer: &mut W, kind: u8, body: &[u8]) -> io::Result<()> {
    writer.write_u32::<BigEndian>(body.len() as u32)?;
    writer.write_all(&[kind])?;
    writer.write_all(body)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn control_frame_header_matches_python_protocol() {
        let body = b"{}";
        let mut out = Vec::new();
        write_frame(&mut out, KIND_CONTROL, body).unwrap();
        assert_eq!(out, [0, 0, 0, 2, KIND_CONTROL, b'{', b'}']);
    }
}
