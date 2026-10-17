//! Lock-free queues between the real-time audio callbacks and the engine's control thread.
//!
//! The callbacks run on the audio driver's thread and must never block, lock or allocate
//! (`.claude/rules/50-rust-audio.md`). Each direction is one single-producer single-consumer
//! ring buffer (`rtrb`), whose push and pop are wait-free:
//!
//! - **Playback.** The control thread writes 16 kHz speech; the output callback reads it. Speech
//!   longer than the ring waits in a backlog on the control thread and is topped up whenever the
//!   engine plays or asks whether it is playing, so nothing is cut off and nobody waits.
//!   `cancel` cannot empty the ring from the producer side, so it raises a flush request that
//!   the callback carries out, skipping everything queued in O(1).
//! - **Capture.** The input callback downmixes and resamples into scratch buffers reserved up
//!   front, then pushes 16 kHz samples; the control thread pops whole VAD frames. A full ring
//!   drops the newest samples and counts them, for the control thread to report.

use crate::protocol::{FRAME_BYTES, FRAME_SAMPLES, SAMPLE_RATE};
use rtrb::{Consumer, Producer, RingBuffer};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;

/// Two seconds of 16 kHz audio each way: far more than one callback, small enough to keep warm.
pub const RING_SAMPLES: usize = 2 * SAMPLE_RATE as usize;
/// Device frames handled per block in the input callback; its scratch buffers hold this many.
pub const CAPTURE_BLOCK_FRAMES: usize = 4096;
/// Resampled samples one capture block can produce, from any device rate of 8 kHz or more.
const CAPTURE_BLOCK_OUT: usize = 2 * CAPTURE_BLOCK_FRAMES + 2;
const FULL_SCALE: f32 = 32768.0;

/// Flush requests from the control thread, and the last one the callback carried out.
#[derive(Debug, Default)]
struct Flush {
    requested: AtomicU64,
    done: AtomicU64,
}

impl Flush {
    fn pending(&self) -> bool {
        self.requested.load(Ordering::Acquire) != self.done.load(Ordering::Acquire)
    }
}

/// The playback queue: `(writer for the control thread, reader for the output callback)`.
///
/// `device_rate` is the output device's sample rate; the reader holds or skips 16 kHz samples
/// to match it.
pub fn playback(capacity: usize, device_rate: u32) -> (PlaybackWriter, PlaybackReader) {
    let (ring, consumer) = RingBuffer::new(capacity);
    let flush = Arc::new(Flush::default());
    let writer = PlaybackWriter {
        ring,
        backlog: VecDeque::new(),
        flush: Arc::clone(&flush),
    };
    let reader = PlaybackReader {
        ring: consumer,
        flush,
        ratio: f64::from(device_rate) / f64::from(SAMPLE_RATE),
        phase: 0.0,
    };
    (writer, reader)
}

/// The control thread's end of playback.
#[derive(Debug)]
pub struct PlaybackWriter {
    ring: Producer<f32>,
    backlog: VecDeque<f32>,
    flush: Arc<Flush>,
}

impl PlaybackWriter {
    /// Queue 16 kHz mono s16le speech after whatever is already playing.
    pub fn play_s16le(&mut self, pcm: &[u8]) {
        self.backlog.extend(
            pcm.as_chunks::<2>()
                .0
                .iter()
                .map(|pair| f32::from(i16::from_le_bytes(*pair)) / FULL_SCALE),
        );
        self.pump();
    }

    /// Stop playback now: drop the backlog and ask the callback to skip what it has queued.
    pub fn cancel(&mut self) {
        self.backlog.clear();
        self.flush.requested.fetch_add(1, Ordering::AcqRel);
    }

    /// Whether speech is still queued; also tops the ring up from the backlog.
    pub fn playing(&mut self) -> bool {
        self.pump();
        if self.flush.pending() {
            return !self.backlog.is_empty();
        }
        !self.backlog.is_empty() || self.ring.slots() < self.ring.buffer().capacity()
    }

    /// Move as much backlog into the ring as fits. While a flush is pending nothing moves, so
    /// speech queued after a cancel is never skipped with what came before it.
    fn pump(&mut self) {
        if self.flush.pending() {
            return;
        }
        let room = self.ring.slots().min(self.backlog.len());
        for sample in self.backlog.drain(..room) {
            // `room` slots were free and only this thread pushes, so this cannot fail.
            let _ = self.ring.push(sample);
        }
    }
}

/// The output callback's end of playback. Every method is wait-free and allocation-free.
#[derive(Debug)]
pub struct PlaybackReader {
    ring: Consumer<f32>,
    flush: Arc<Flush>,
    ratio: f64,
    phase: f64,
}

impl PlaybackReader {
    /// Carry out a pending cancel; call once at the start of each callback.
    pub fn service_flush(&mut self) {
        let requested = self.flush.requested.load(Ordering::Acquire);
        if requested == self.flush.done.load(Ordering::Acquire) {
            return;
        }
        let queued = self.ring.slots();
        if let Ok(chunk) = self.ring.read_chunk(queued) {
            chunk.commit_all();
        }
        self.phase = 0.0;
        self.flush.done.store(requested, Ordering::Release);
    }

    /// The next device-rate output sample: silence when nothing is queued.
    ///
    /// At a device rate above 16 kHz each sample is held for `ratio` frames; at or below it,
    /// one sample is taken per frame (as the engine always has).
    pub fn next_sample(&mut self) -> f32 {
        if self.ratio <= 1.0 {
            return self.ring.pop().unwrap_or(0.0);
        }
        self.phase += 1.0;
        if self.phase >= self.ratio {
            self.phase -= self.ratio;
            return self.ring.pop().unwrap_or(0.0);
        }
        self.ring.peek().copied().unwrap_or(0.0)
    }
}

/// The capture queue: `(writer for the input callback, reader for the control thread)`.
pub fn capture(capacity: usize, device_rate: u32) -> (CaptureWriter, CaptureReader) {
    let (ring, consumer) = RingBuffer::new(capacity);
    let overruns = Arc::new(AtomicUsize::new(0));
    let writer = CaptureWriter {
        ring,
        device_rate,
        mono: Vec::with_capacity(CAPTURE_BLOCK_FRAMES),
        resampled: Vec::with_capacity(CAPTURE_BLOCK_OUT),
        overruns: Arc::clone(&overruns),
    };
    let reader = CaptureReader {
        ring: consumer,
        overruns,
        reported: 0,
    };
    (writer, reader)
}

/// The input callback's end of capture. `write` neither locks nor allocates.
#[derive(Debug)]
pub struct CaptureWriter {
    ring: Producer<i16>,
    device_rate: u32,
    mono: Vec<f32>,
    resampled: Vec<f32>,
    overruns: Arc<AtomicUsize>,
}

impl CaptureWriter {
    /// Take `frames` device frames, `mono_at(i)` being frame `i` downmixed to one sample in
    /// [-1, 1], and queue them as 16 kHz s16 samples.
    pub fn write(&mut self, frames: usize, mut mono_at: impl FnMut(usize) -> f32) {
        let mut start = 0;
        while start < frames {
            let end = (start + CAPTURE_BLOCK_FRAMES).min(frames);
            self.mono.clear();
            self.mono.extend((start..end).map(&mut mono_at));
            resample_into(&self.mono, self.device_rate, &mut self.resampled);
            let mut dropped = 0;
            for &sample in &self.resampled {
                let value = (sample.clamp(-1.0, 1.0) * 32767.0) as i16;
                if self.ring.push(value).is_err() {
                    dropped += 1;
                }
            }
            if dropped > 0 {
                self.overruns.fetch_add(dropped, Ordering::Relaxed);
            }
            start = end;
        }
    }

    /// The scratch capacity, which `write` never grows (checked in tests).
    #[cfg(test)]
    fn scratch_capacity(&self) -> (usize, usize) {
        (self.mono.capacity(), self.resampled.capacity())
    }
}

/// The control thread's end of capture.
#[derive(Debug)]
pub struct CaptureReader {
    ring: Consumer<i16>,
    overruns: Arc<AtomicUsize>,
    reported: usize,
}

impl CaptureReader {
    /// One VAD frame of s16le bytes, once that many samples are queued.
    pub fn next_frame(&mut self) -> Option<Vec<u8>> {
        let chunk = self.ring.read_chunk(FRAME_SAMPLES).ok()?;
        let (first, second) = chunk.as_slices();
        let mut frame = Vec::with_capacity(FRAME_BYTES);
        for sample in first.iter().chain(second) {
            frame.extend_from_slice(&sample.to_le_bytes());
        }
        chunk.commit_all();
        Some(frame)
    }

    /// Samples dropped because the ring was full, since the last call.
    pub fn take_overruns(&mut self) -> usize {
        let total = self.overruns.load(Ordering::Relaxed);
        let new = total.wrapping_sub(self.reported);
        self.reported = total;
        new
    }
}

/// Linearly resample `input` from `from_rate` to 16 kHz into `out`, within `out`'s capacity.
///
/// `out` is cleared and never grown, so this never allocates; a block that would need more
/// room (a device rate under 8 kHz) is cut short rather than reallocated.
fn resample_into(input: &[f32], from_rate: u32, out: &mut Vec<f32>) {
    out.clear();
    if input.is_empty() {
        return;
    }
    if from_rate == SAMPLE_RATE {
        let n = input.len().min(out.capacity());
        out.extend_from_slice(&input[..n]);
        return;
    }
    let ratio = f64::from(SAMPLE_RATE) / f64::from(from_rate);
    let out_len = (((input.len() as f64) * ratio) as usize).min(out.capacity());
    let last = input.len() - 1;
    out.extend((0..out_len).map(|i| {
        let src = i as f64 / ratio;
        let idx = src.floor() as usize;
        let frac = (src - idx as f64) as f32;
        let a = input[idx.min(last)];
        let b = input[(idx + 1).min(last)];
        a + (b - a) * frac
    }));
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    fn s16le(samples: &[i16]) -> Vec<u8> {
        samples.iter().flat_map(|s| s.to_le_bytes()).collect()
    }

    fn drain(reader: &mut PlaybackReader, frames: usize) -> Vec<f32> {
        reader.service_flush();
        (0..frames).map(|_| reader.next_sample()).collect()
    }

    #[test]
    fn speech_plays_in_order_then_silence() {
        let (mut writer, mut reader) = playback(16, SAMPLE_RATE);
        writer.play_s16le(&s16le(&[16384, -16384]));

        assert_eq!(drain(&mut reader, 3), vec![0.5, -0.5, 0.0]);
        assert!(!writer.playing());
    }

    #[test]
    fn a_faster_device_holds_each_sample() {
        let (mut writer, mut reader) = playback(16, 48_000);
        writer.play_s16le(&s16le(&[16384, -16384]));

        assert_eq!(drain(&mut reader, 6), vec![0.5, 0.5, 0.5, -0.5, -0.5, -0.5]);
    }

    #[test]
    fn speech_longer_than_the_ring_is_never_cut_off() {
        let (mut writer, mut reader) = playback(8, SAMPLE_RATE);
        let speech: Vec<i16> = (1..=50).collect();
        writer.play_s16le(&s16le(&speech));

        let mut heard = Vec::new();
        while writer.playing() {
            heard.extend(drain(&mut reader, 3));
        }

        let expected: Vec<f32> = speech.iter().map(|&s| f32::from(s) / FULL_SCALE).collect();
        heard.retain(|&s| s != 0.0);
        assert_eq!(heard, expected);
    }

    #[test]
    fn cancel_stops_at_once_and_keeps_what_is_played_after_it() {
        let (mut writer, mut reader) = playback(64, SAMPLE_RATE);
        writer.play_s16le(&s16le(&[1000; 40]));

        writer.cancel();
        assert!(!writer.playing());
        writer.play_s16le(&s16le(&[16384]));
        assert!(writer.playing());

        assert_eq!(drain(&mut reader, 1), vec![0.0]);
        assert!(writer.playing());
        assert_eq!(drain(&mut reader, 2), vec![0.5, 0.0]);
        assert!(!writer.playing());
    }

    #[test]
    fn capture_resamples_to_16k_and_yields_whole_frames() {
        let (mut writer, mut reader) = capture(RING_SAMPLES, 48_000);
        writer.write(FRAME_SAMPLES * 3 - 3, |_| 0.25);
        assert_eq!(reader.next_frame(), None);

        writer.write(3, |_| 0.25);
        let frame = reader.next_frame().expect("a full frame");

        assert_eq!(frame.len(), FRAME_BYTES);
        let first = i16::from_le_bytes([frame[0], frame[1]]);
        assert_eq!(first, (0.25 * 32767.0) as i16);
        assert_eq!(reader.next_frame(), None);
    }

    #[test]
    fn a_full_capture_ring_drops_and_counts_instead_of_waiting() {
        let (mut writer, mut reader) = capture(100, SAMPLE_RATE);
        writer.write(130, |_| 0.0);

        assert_eq!(reader.take_overruns(), 30);
        assert_eq!(reader.take_overruns(), 0);
    }

    #[test]
    fn capture_never_grows_its_scratch_buffers() {
        let (mut writer, _reader) = capture(RING_SAMPLES, 44_100);
        let before = writer.scratch_capacity();

        writer.write(CAPTURE_BLOCK_FRAMES * 5 + 17, |i| (i as f32 / 1000.0).sin());

        assert_eq!(writer.scratch_capacity(), before);
    }

    #[test]
    fn samples_out_of_range_are_clamped() {
        let (mut writer, mut reader) = capture(RING_SAMPLES, SAMPLE_RATE);
        writer.write(FRAME_SAMPLES, |i| if i == 0 { 3.0 } else { -3.0 });
        let frame = reader.next_frame().expect("a full frame");

        assert_eq!(i16::from_le_bytes([frame[0], frame[1]]), 32767);
        assert_eq!(i16::from_le_bytes([frame[2], frame[3]]), -32767);
    }

    /// Per-callback cost on this machine: `cargo test --release callback_cost -- --ignored --nocapture`.
    #[test]
    #[ignore = "a measurement, not a check"]
    fn callback_cost() {
        let (mut writer, mut reader) = playback(RING_SAMPLES, 48_000);
        let (mut capture_writer, _capture_reader) = capture(RING_SAMPLES, 48_000);
        let rounds = 10_000;
        let started = Instant::now();
        for _ in 0..rounds {
            writer.play_s16le(&s16le(&[100; 160]));
            reader.service_flush();
            for _ in 0..480 {
                std::hint::black_box(reader.next_sample());
            }
        }
        let output = started.elapsed() / rounds;
        let started = Instant::now();
        for _ in 0..rounds {
            capture_writer.write(480, |i| i as f32 / 480.0);
        }
        let input = started.elapsed() / rounds;
        println!("per 480-frame callback (10 ms at 48 kHz): output {output:?}, input {input:?}");
    }
}
