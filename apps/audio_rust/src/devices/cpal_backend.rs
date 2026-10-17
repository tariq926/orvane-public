//! Real device I/O via `cpal`, resampled to 16 kHz mono s16le.

use crate::protocol::{FRAME_BYTES, SAMPLE_RATE};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{SampleFormat, Stream, StreamConfig};
use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use thiserror::Error;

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
    buffer: Arc<Mutex<VecDeque<u8>>>,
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
        let buffer = Arc::new(Mutex::new(VecDeque::<u8>::new()));
        let buf = Arc::clone(&buffer);
        let stream = match config.sample_format() {
            SampleFormat::F32 => {
                build_input::<f32>(&device, &config.into(), sample_rate, channels, buf)?
            }
            SampleFormat::I16 => {
                build_input::<i16>(&device, &config.into(), sample_rate, channels, buf)?
            }
            SampleFormat::U16 => {
                build_input::<u16>(&device, &config.into(), sample_rate, channels, buf)?
            }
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
            buffer,
        })
    }

    /// Pop one detection frame when enough PCM is buffered.
    pub fn next_frame(&self) -> Option<Vec<u8>> {
        let mut guard = self.buffer.lock().ok()?;
        if guard.len() < FRAME_BYTES {
            return None;
        }
        Some(guard.drain(..FRAME_BYTES).collect())
    }
}

pub struct Player {
    _stream: Stream,
    queue: Arc<Mutex<VecDeque<f32>>>,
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
        let queue = Arc::new(Mutex::new(VecDeque::<f32>::new()));
        let q = Arc::clone(&queue);
        let stream = match config.sample_format() {
            SampleFormat::F32 => {
                build_output::<f32>(&device, &config.into(), sample_rate, channels, q)?
            }
            SampleFormat::I16 => {
                build_output::<i16>(&device, &config.into(), sample_rate, channels, q)?
            }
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

    pub fn play_s16le_16k(&self, pcm: &[u8]) {
        let samples: Vec<f32> = pcm
            .as_chunks::<2>()
            .0
            .iter()
            .map(|pair| f32::from(i16::from_le_bytes(*pair)) / 32768.0)
            .collect();
        if let Ok(mut q) = self.queue.lock() {
            q.extend(samples);
        }
    }

    pub fn cancel(&self) {
        if let Ok(mut q) = self.queue.lock() {
            q.clear();
        }
    }

    pub fn playing(&self) -> bool {
        self.queue.lock().map(|q| !q.is_empty()).unwrap_or(false)
    }
}

fn build_input<T>(
    device: &cpal::Device,
    config: &StreamConfig,
    sample_rate: u32,
    channels: usize,
    buffer: Arc<Mutex<VecDeque<u8>>>,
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
                let mono: Vec<f32> = data
                    .chunks(channels)
                    .map(|frame| {
                        let sum: f32 = frame.iter().map(|s| s.to_sample::<f32>()).sum();
                        sum / channels as f32
                    })
                    .collect();
                let resampled = resample_to_16k(&mono, sample_rate);
                if let Ok(mut buf) = buffer.lock() {
                    for s in resampled {
                        let v = (s.clamp(-1.0, 1.0) * 32767.0) as i16;
                        buf.extend(v.to_le_bytes());
                    }
                }
            },
            err_fn,
            None,
        )
        .map_err(|e| DeviceError::Cpal(e.to_string()))?;
    Ok(stream)
}

fn build_output<T>(
    device: &cpal::Device,
    config: &StreamConfig,
    sample_rate: u32,
    channels: usize,
    queue: Arc<Mutex<VecDeque<f32>>>,
) -> Result<Stream, DeviceError>
where
    T: cpal::SizedSample + cpal::FromSample<f32> + Send + 'static,
{
    let err_fn = |e| tracing::error!("output stream error: {e}");
    let ratio = sample_rate as f64 / f64::from(SAMPLE_RATE);
    let phase = Arc::new(Mutex::new(0.0_f64));
    let stream = device
        .build_output_stream(
            config,
            move |data: &mut [T], _| {
                let mut q = queue.lock().unwrap();
                let mut phase_guard = phase.lock().unwrap();
                for frame in data.chunks_mut(channels) {
                    let sample = if ratio <= 1.0 {
                        q.pop_front().unwrap_or(0.0)
                    } else {
                        *phase_guard += 1.0;
                        if *phase_guard >= ratio {
                            *phase_guard -= ratio;
                            q.pop_front().unwrap_or(0.0)
                        } else {
                            *q.front().unwrap_or(&0.0)
                        }
                    };
                    for ch in frame.iter_mut() {
                        *ch = T::from_sample(sample);
                    }
                }
            },
            err_fn,
            None,
        )
        .map_err(|e| DeviceError::Cpal(e.to_string()))?;
    Ok(stream)
}

fn resample_to_16k(input: &[f32], from_rate: u32) -> Vec<f32> {
    if from_rate == SAMPLE_RATE || input.is_empty() {
        return input.to_vec();
    }
    let ratio = f64::from(SAMPLE_RATE) / f64::from(from_rate);
    let out_len = ((input.len() as f64) * ratio) as usize;
    let mut out = Vec::with_capacity(out_len);
    for i in 0..out_len {
        let src = i as f64 / ratio;
        let idx = src.floor() as usize;
        let frac = (src - idx as f64) as f32;
        let a = input[idx.min(input.len() - 1)];
        let b = input[(idx + 1).min(input.len() - 1)];
        out.push(a + (b - a) * frac);
    }
    out
}
