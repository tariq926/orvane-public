//! `orvane-audio-rust`: capture → Silero VAD → endpoint → voice socket; AEC on playback.

use orvane_audio::client::{warn_if_missing_model, AudioEngine};
use orvane_audio::transport::{default_socket_path, silero_model_path};
use std::env;
use std::path::PathBuf;
use std::process::ExitCode;
use tracing_subscriber::EnvFilter;

fn main() -> ExitCode {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .with_writer(std::io::stderr)
        .init();

    let socket = env::args()
        .nth(1)
        .map(PathBuf::from)
        .unwrap_or_else(default_socket_path);
    let silero = silero_model_path();
    warn_if_missing_model(&silero);

    let mut engine = match AudioEngine::open(&socket, &silero) {
        Ok(engine) => engine,
        Err(err) => {
            tracing::error!("failed to start audio engine: {err}");
            return ExitCode::FAILURE;
        }
    };
    if let Err(err) = engine.run() {
        tracing::error!("audio engine stopped: {err}");
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}
