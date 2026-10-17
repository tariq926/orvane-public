//! Real device I/O via `cpal`, resampled to 16 kHz mono s16le.
//!
//! The callbacks only talk to the lock-free queues in `queues`: no locks, no allocation.

use super::queues::{
    self, CaptureReader, CaptureWriter, PlaybackReader, PlaybackWriter, RING_SAMPLES,
};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{SampleFormat, Stream, StreamConfig};
use thiserror::Error;
use tracing::warn;

#[derive(Debug, Error)]
pub enum DeviceError {
    #[error("no default input device")]
    NoInput,
    #[error("no default output device")]
    NoOutput,
    #[error("cpal: {0}")]
    Cpal(String),
}

pub struct Capture {
    _stream: Stream,
    queue: CaptureReader,
}

impl Capture {
    pub fn open() -> Result<Self, DeviceError> {
        let host = cpal::default_host();
        let device = host.default_input_device().ok_or(DeviceError::NoInput)?;
        let config = device
            .default_input_config()
            .map_err(|e| DeviceError::Cpal(e.to_string()))?;
        let sample_rate = config.sample_rate().0;
        let channels = config.channels() as usize;
        let (writer, queue) = queues::capture(RING_SAMPLES, sample_rate);
        let stream = match config.sample_format() {
            SampleFormat::F32 => build_input::<f32>(&device, &config.into(), channels, writer)?,
            SampleFormat::I16 => build_input::<i16>(&device, &config.into(), channels, writer)?,
            SampleFormat::U16 => build_input::<u16>(&device, &config.into(), channels, writer)?,
            other => {
                return Err(DeviceError::Cpal(format!(
                    "unsupported input format {other:?}"
                )))
            }
        };
        stream
            .play()
            .map_err(|e| DeviceError::Cpal(e.to_string()))?;
        Ok(Self {
            _stream: stream,
            queue,
        })
    }

    /// Pop one detection frame when enough PCM is buffered.
    pub fn next_frame(&mut self) -> Option<Vec<u8>> {
        let dropped = self.queue.take_overruns();
        if dropped > 0 {
            warn!(samples = dropped, "audio.capture_overrun");
        }
        self.queue.next_frame()
    }
}

pub struct Player {
    _stream: Stream,
    queue: PlaybackWriter,
}

impl Player {
    pub fn open() -> Result<Self, DeviceError> {
        let host = cpal::default_host();
        let device = host.default_output_device().ok_or(DeviceError::NoOutput)?;
        let config = device
            .default_output_config()
            .map_err(|e| DeviceError::Cpal(e.to_string()))?;
        let sample_rate = config.sample_rate().0;
        let channels = config.channels() as usize;
        let (queue, reader) = queues::playback(RING_SAMPLES, sample_rate);
        let stream = match config.sample_format() {
            SampleFormat::F32 => build_output::<f32>(&device, &config.into(), channels, reader)?,
            SampleFormat::I16 => build_output::<i16>(&device, &config.into(), channels, reader)?,
            other => {
                return Err(DeviceError::Cpal(format!(
                    "unsupported output format {other:?}"
                )))
            }
        };
        stream
            .play()
            .map_err(|e| DeviceError::Cpal(e.to_string()))?;
        Ok(Self {
            _stream: stream,
            queue,
        })
    }

    pub fn play_s16le_16k(&mut self, pcm: &[u8]) {
        self.queue.play_s16le(pcm);
    }

    pub fn cancel(&mut self) {
        self.queue.cancel();
    }

    pub fn playing(&mut self) -> bool {
        self.queue.playing()
    }
}

/// The input callback: downmix, resample and queue, without locking or allocating.
fn build_input<T>(
    device: &cpal::Device,
    config: &StreamConfig,
    channels: usize,
    mut writer: CaptureWriter,
) -> Result<Stream, DeviceError>
where
    T: cpal::SizedSample + Send + 'static,
    f32: cpal::FromSample<T>,
{
    let err_fn = |e| tracing::error!("input stream error: {e}");
    let stream = device
        .build_input_stream(
            config,
            move |data: &[T], _| {
                let frames = data.len() / channels;
                writer.write(frames, |i| {
                    let frame = &data[i * channels..(i + 1) * channels];
                    let sum: f32 = frame.iter().map(|s| s.to_sample::<f32>()).sum();
                    sum / channels as f32
                });
            },
            err_fn,
            None,
        )
        .map_err(|e| DeviceError::Cpal(e.to_string()))?;
    Ok(stream)
}

/// The output callback: one queued sample per frame on every channel, without locking.
fn build_output<T>(
    device: &cpal::Device,
    config: &StreamConfig,
    channels: usize,
    mut reader: PlaybackReader,
) -> Result<Stream, DeviceError>
where
    T: cpal::SizedSample + cpal::FromSample<f32> + Send + 'static,
{
    let err_fn = |e| tracing::error!("output stream error: {e}");
    let stream = device
        .build_output_stream(
            config,
            move |data: &mut [T], _| {
                reader.service_flush();
                for frame in data.chunks_mut(channels) {
                    let sample = T::from_sample(reader.next_sample());
                    for ch in frame.iter_mut() {
                        *ch = sample;
                    }
                }
            },
            err_fn,
            None,
        )
        .map_err(|e| DeviceError::Cpal(e.to_string()))?;
    Ok(stream)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::FRAME_BYTES;
    use std::time::{Duration, Instant};

    /// Opens the real default devices: `cargo test --features hardware real_devices -- --ignored`.
    /// It plays only near-silent samples and keeps nothing it hears.
    #[test]
    #[ignore = "needs a microphone and speakers"]
    fn real_devices_capture_frames_and_drain_playback() {
        let mut capture = Capture::open().expect("default input device");
        let mut player = Player::open().expect("default output device");

        let deadline = Instant::now() + Duration::from_secs(3);
        let mut frames = 0;
        while frames < 20 && Instant::now() < deadline {
            match capture.next_frame() {
                Some(frame) => {
                    assert_eq!(frame.len(), FRAME_BYTES);
                    frames += 1;
                }
                None => std::thread::sleep(Duration::from_millis(5)),
            }
        }
        assert_eq!(frames, 20, "the microphone delivered too few frames");

        let quiet: Vec<u8> = (0..8_000).flat_map(|i| [(i % 2) as u8, 0]).collect();
        player.play_s16le_16k(&quiet);
        assert!(player.playing());
        let deadline = Instant::now() + Duration::from_secs(3);
        while player.playing() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(10));
        }
        assert!(!player.playing(), "half a second of audio did not drain");

        player.play_s16le_16k(&quiet);
        player.cancel();
        assert!(!player.playing());
    }
}
