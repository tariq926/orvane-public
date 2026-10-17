//! Unix-domain connection to the daemon voice socket.

use crate::protocol::{decode_daemon, write_audio, write_control, DaemonMessage, FromAudio};
use std::io::Write;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::time::Duration;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum TransportError {
    #[error("io: {0}")]
    Io(#[from] std::io::Error),
    #[error("protocol: {0}")]
    Protocol(#[from] crate::protocol::ProtocolError),
    #[error("voice socket missing at {0}")]
    Missing(PathBuf),
}

pub struct VoiceConnection {
    stream: UnixStream,
}

impl VoiceConnection {
    pub fn connect(socket: &Path) -> Result<Self, TransportError> {
        if !socket.exists() {
            return Err(TransportError::Missing(socket.to_path_buf()));
        }
        let stream = UnixStream::connect(socket)?;
        stream.set_read_timeout(Some(Duration::from_millis(50)))?;
        stream.set_write_timeout(Some(Duration::from_secs(5)))?;
        Ok(Self { stream })
    }

    pub fn send_control(&mut self, message: &FromAudio) -> Result<(), TransportError> {
        write_control(&mut self.stream, message)?;
        self.stream.flush()?;
        Ok(())
    }

    pub fn send_audio(&mut self, turn: i64, pcm: &[u8]) -> Result<(), TransportError> {
        write_audio(&mut self.stream, turn, pcm)?;
        Ok(())
    }

    /// Non-blocking-ish read: returns None on timeout.
    pub fn try_recv(&mut self) -> Result<Option<DaemonMessage>, TransportError> {
        match crate::protocol::read_frame(&mut self.stream) {
            Ok((kind, body)) => Ok(Some(decode_daemon(kind, &body)?)),
            Err(crate::protocol::ProtocolError::Io(err))
                if err.kind() == std::io::ErrorKind::WouldBlock
                    || err.kind() == std::io::ErrorKind::TimedOut =>
            {
                Ok(None)
            }
            Err(err) => Err(err.into()),
        }
    }
}

pub fn default_socket_path() -> PathBuf {
    let runtime = std::env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/tmp"));
    runtime.join("orvane").join("voice.sock")
}

pub fn silero_model_path() -> PathBuf {
    let data = std::env::var_os("ORVANE_DATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            dirs_fallback_home()
                .join(".local")
                .join("share")
                .join("orvane")
        });
    data.join("models")
        .join("silero-vad-v6")
        .join("silero_vad.onnx")
}

fn dirs_fallback_home() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}
