//! Wire frames matching `orvane.voice.protocol` (Python).

use byteorder::{BigEndian, ReadBytesExt, WriteBytesExt};
use serde::{Deserialize, Serialize};
use std::io::{self, Read, Write};
use thiserror::Error;

pub const SAMPLE_RATE: u32 = 16_000;
pub const SAMPLE_BYTES: usize = 2;
pub const FRAME_SAMPLES: usize = 512;
pub const FRAME_BYTES: usize = FRAME_SAMPLES * SAMPLE_BYTES;
pub const KIND_CONTROL: u8 = 1;
pub const KIND_AUDIO: u8 = 2;
pub const PROTOCOL_VERSION: u32 = 1;

#[derive(Debug, Error)]
pub enum ProtocolError {
    #[error("io: {0}")]
    Io(#[from] io::Error),
    #[error("json: {0}")]
    Json(#[from] serde_json::Error),
    #[error("unknown frame kind {0}")]
    Kind(u8),
    #[error("frame body too large")]
    TooLarge,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum FromAudio {
    SpeechStarted { v: u32, turn: i64 },
    SpeechEnded { v: u32, turn: i64, endpoint_us: u64 },
    BargeIn { v: u32, turn: i64 },
    StopHeard { v: u32, turn: i64 },
    PlaybackFinished { v: u32, turn: i64 },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum FromDaemon {
    CancelSpeech { v: u32, turn: i64 },
    ReplyEnded { v: u32, turn: i64 },
    TranscriptPartial { v: u32, turn: i64, text: String },
    TranscriptFinal { v: u32, turn: i64, text: String },
    ReplyText { v: u32, turn: i64, text: String },
}

pub fn write_frame<W: Write>(writer: &mut W, kind: u8, body: &[u8]) -> Result<(), ProtocolError> {
    writer.write_u32::<BigEndian>(body.len() as u32)?;
    writer.write_all(&[kind])?;
    writer.write_all(body)?;
    Ok(())
}

pub fn write_control<W: Write>(writer: &mut W, message: &FromAudio) -> Result<(), ProtocolError> {
    let body = serde_json::to_vec(message)?;
    write_frame(writer, KIND_CONTROL, &body)
}

pub fn write_audio<W: Write>(writer: &mut W, turn: i64, pcm: &[u8]) -> Result<(), ProtocolError> {
    let mut body = Vec::with_capacity(8 + pcm.len());
    body.write_i64::<BigEndian>(turn)?;
    body.extend_from_slice(pcm);
    write_frame(writer, KIND_AUDIO, &body)
}

pub fn read_frame<R: Read>(reader: &mut R) -> Result<(u8, Vec<u8>), ProtocolError> {
    let len = reader.read_u32::<BigEndian>()? as usize;
    if len > 4 * 1024 + 8 + SAMPLE_RATE as usize * SAMPLE_BYTES {
        return Err(ProtocolError::TooLarge);
    }
    let mut kind = [0u8; 1];
    reader.read_exact(&mut kind)?;
    let mut body = vec![0u8; len];
    reader.read_exact(&mut body)?;
    Ok((kind[0], body))
}

pub fn decode_daemon(kind: u8, body: &[u8]) -> Result<DaemonMessage, ProtocolError> {
    match kind {
        KIND_CONTROL => Ok(DaemonMessage::Control(serde_json::from_slice(body)?)),
        KIND_AUDIO => {
            if body.len() < 8 {
                return Err(ProtocolError::TooLarge);
            }
            let mut cursor = io::Cursor::new(body);
            let turn = cursor.read_i64::<BigEndian>()?;
            let mut pcm = Vec::new();
            cursor.read_to_end(&mut pcm)?;
            Ok(DaemonMessage::Audio { turn, pcm })
        }
        other => Err(ProtocolError::Kind(other)),
    }
}

#[derive(Debug)]
pub enum DaemonMessage {
    Control(FromDaemon),
    Audio { turn: i64, pcm: Vec<u8> },
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip_control() {
        let msg = FromAudio::StopHeard {
            v: PROTOCOL_VERSION,
            turn: 3,
        };
        let mut buf = Vec::new();
        write_control(&mut buf, &msg).unwrap();
        let (kind, body) = read_frame(&mut buf.as_slice()).unwrap();
        assert_eq!(kind, KIND_CONTROL);
        let back: FromAudio = serde_json::from_slice(&body).unwrap();
        match back {
            FromAudio::StopHeard { turn, .. } => assert_eq!(turn, 3),
            _ => panic!("wrong variant"),
        }
    }
}
