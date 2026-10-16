//! Turn endpointing from speech probabilities (Python `endpoint` port).

use crate::protocol::FRAME_SAMPLES;

const FRAME_US: u64 = FRAME_SAMPLES as u64 * 1_000_000 / 16_000;

#[derive(Debug, Clone)]
pub struct EndpointConfig {
    pub start_threshold: f32,
    pub end_threshold: f32,
    pub start_frames: u32,
    pub end_frames: u32,
    pub barge_in_threshold: f32,
    pub barge_in_frames: u32,
    pub preroll_frames: usize,
    pub max_turn_frames: u32,
}

impl Default for EndpointConfig {
    fn default() -> Self {
        Self {
            start_threshold: 0.5,
            end_threshold: 0.35,
            start_frames: 3,
            end_frames: 15,
            barge_in_threshold: 0.8,
            barge_in_frames: 9,
            preroll_frames: 12,
            max_turn_frames: 937,
        }
    }
}

impl EndpointConfig {
    pub fn echo_cancelled() -> Self {
        Self {
            barge_in_threshold: 0.6,
            barge_in_frames: 5,
            ..Self::default()
        }
    }

    /// Echo-cancelled settings; open mic waits longer after speech and starts a bit firmer.
    pub fn for_mode(open_mic: bool) -> Self {
        let base = Self::echo_cancelled();
        if !open_mic {
            return base;
        }
        let start_frames = 4;
        Self {
            start_threshold: 0.55,
            start_frames,
            end_frames: 25,
            preroll_frames: base
                .preroll_frames
                .max(base.barge_in_frames as usize)
                .max(start_frames as usize),
            ..base
        }
    }
}

#[derive(Debug)]
pub enum EndpointEvent {
    TurnStarted,
    TurnEnded { endpoint_us: u64 },
}

pub struct Endpointer {
    config: EndpointConfig,
    speaking: bool,
    run: u32,
    turn_frames: u32,
    extra_end_frames: u32,
}

impl Endpointer {
    pub fn new(config: EndpointConfig) -> Self {
        Self {
            config,
            speaking: false,
            run: 0,
            turn_frames: 0,
            extra_end_frames: 0,
        }
    }

    pub fn speaking(&self) -> bool {
        self.speaking
    }

    pub fn reset(&mut self) {
        self.speaking = false;
        self.run = 0;
        self.turn_frames = 0;
        self.extra_end_frames = 0;
    }

    pub fn set_extra_end_frames(&mut self, frames: u32) {
        self.extra_end_frames = frames;
    }

    pub fn push(&mut self, probability: f32, playing: bool) -> Option<EndpointEvent> {
        if self.speaking {
            return self.push_in_turn(probability);
        }
        self.push_outside(probability, playing)
    }

    fn push_outside(&mut self, probability: f32, playing: bool) -> Option<EndpointEvent> {
        let threshold = if playing {
            self.config.barge_in_threshold
        } else {
            self.config.start_threshold
        };
        let needed = if playing {
            self.config.barge_in_frames
        } else {
            self.config.start_frames
        };
        self.run = if probability >= threshold {
            self.run + 1
        } else {
            0
        };
        if self.run < needed {
            return None;
        }
        self.speaking = true;
        self.run = 0;
        self.turn_frames = 0;
        Some(EndpointEvent::TurnStarted)
    }

    fn push_in_turn(&mut self, probability: f32) -> Option<EndpointEvent> {
        self.turn_frames += 1;
        self.run = if probability < self.config.end_threshold {
            self.run + 1
        } else {
            0
        };
        let needed = self.config.end_frames + self.extra_end_frames;
        if self.run >= needed
            || self.turn_frames + self.config.preroll_frames as u32 >= self.config.max_turn_frames
        {
            let endpoint_us = u64::from(self.run) * FRAME_US;
            self.reset();
            return Some(EndpointEvent::TurnEnded { endpoint_us });
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn starts_after_enough_speech_frames() {
        let mut ep = Endpointer::new(EndpointConfig::default());
        assert!(ep.push(0.9, false).is_none());
        assert!(ep.push(0.9, false).is_none());
        match ep.push(0.9, false) {
            Some(EndpointEvent::TurnStarted) => {}
            other => panic!("expected start, got {other:?}"),
        }
    }
}
