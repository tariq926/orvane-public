//! Voice client loop: capture → VAD → endpoint → socket; play daemon audio with AEC.

use crate::aec::SoftwareEchoCanceller;
use crate::devices::{Capture, Player};
use crate::endpoint::{EndpointConfig, EndpointEvent, Endpointer};
use crate::protocol::{FromAudio, FRAME_BYTES, PROTOCOL_VERSION};
use crate::transport::VoiceConnection;
use crate::vad::SileroVad;
use std::collections::VecDeque;
use std::path::Path;
use std::time::Duration;
use tracing::{info, warn};

pub struct AudioEngine {
    capture: Capture,
    player: Player,
    vad: SileroVad,
    endpointer: Endpointer,
    aec: SoftwareEchoCanceller,
    conn: VoiceConnection,
    turn: i64,
    reply_turn: Option<i64>,
    preroll: VecDeque<Vec<u8>>,
    preroll_max: usize,
}

impl AudioEngine {
    pub fn open(socket: &Path, silero: &Path) -> Result<Self, Box<dyn std::error::Error>> {
        let capture = Capture::open()?;
        let player = Player::open()?;
        let vad = SileroVad::load(silero)?;
        let config = EndpointConfig::echo_cancelled();
        let preroll_max = config.preroll_frames;
        let conn = VoiceConnection::connect(socket)?;
        info!(?socket, "connected to daemon voice socket");
        Ok(Self {
            capture,
            player,
            vad,
            endpointer: Endpointer::new(config),
            aec: SoftwareEchoCanceller::new(),
            conn,
            turn: 0,
            reply_turn: None,
            preroll: VecDeque::with_capacity(preroll_max),
            preroll_max,
        })
    }

    pub fn run(&mut self) -> Result<(), Box<dyn std::error::Error>> {
        loop {
            while let Some(msg) = self.conn.try_recv()? {
                self.on_daemon(msg);
            }
            let Some(mut frame) = self.capture.next_frame() else {
                std::thread::sleep(Duration::from_millis(5));
                continue;
            };
            frame = self.aec.process(&frame);
            let probability = self.vad.probability(&frame)?;
            let playing = self.player.playing();
            let event = self.endpointer.push(probability, playing);
            match event {
                Some(EndpointEvent::TurnStarted) => {
                    self.start_turn(playing)?;
                    self.conn.send_audio(self.turn, &frame)?;
                }
                Some(EndpointEvent::TurnEnded { endpoint_us }) => {
                    self.conn.send_audio(self.turn, &frame)?;
                    self.end_turn(endpoint_us)?;
                }
                None if self.endpointer.speaking() => {
                    self.conn.send_audio(self.turn, &frame)?;
                }
                None => {
                    self.preroll.push_back(frame);
                    if self.preroll.len() > self.preroll_max {
                        self.preroll.pop_front();
                    }
                }
            }
        }
    }

    fn start_turn(&mut self, barging: bool) -> Result<(), Box<dyn std::error::Error>> {
        self.turn += 1;
        let turn = self.turn;
        if barging {
            self.player.cancel();
            self.reply_turn = None;
            self.conn.send_control(&FromAudio::BargeIn {
                v: PROTOCOL_VERSION,
                turn,
            })?;
        } else {
            self.conn.send_control(&FromAudio::SpeechStarted {
                v: PROTOCOL_VERSION,
                turn,
            })?;
        }
        let preroll: Vec<u8> = self.preroll.drain(..).flatten().collect();
        for chunk in preroll.chunks(FRAME_BYTES.max(1)) {
            if !chunk.is_empty() {
                self.conn.send_audio(turn, chunk)?;
            }
        }
        Ok(())
    }

    fn end_turn(&mut self, endpoint_us: u64) -> Result<(), Box<dyn std::error::Error>> {
        let turn = self.turn;
        self.reply_turn = Some(turn);
        self.conn.send_control(&FromAudio::SpeechEnded {
            v: PROTOCOL_VERSION,
            turn,
            endpoint_us,
        })?;
        Ok(())
    }

    fn on_daemon(&mut self, message: crate::protocol::DaemonMessage) {
        match message {
            crate::protocol::DaemonMessage::Audio { turn, pcm } => {
                if self.reply_turn == Some(turn) {
                    self.aec.push_reference(&pcm);
                    self.player.play_s16le_16k(&pcm);
                }
            }
            crate::protocol::DaemonMessage::Control(ctrl) => match ctrl {
                crate::protocol::FromDaemon::CancelSpeech { turn, .. } => {
                    if self.reply_turn == Some(turn) {
                        self.player.cancel();
                        self.reply_turn = None;
                    }
                }
                crate::protocol::FromDaemon::ReplyEnded { turn, .. } => {
                    if self.reply_turn == Some(turn) {
                        let _ = self.conn.send_control(&FromAudio::PlaybackFinished {
                            v: PROTOCOL_VERSION,
                            turn,
                        });
                        self.reply_turn = None;
                    }
                }
                crate::protocol::FromDaemon::TranscriptPartial { text, .. }
                | crate::protocol::FromDaemon::TranscriptFinal { text, .. }
                | crate::protocol::FromDaemon::ReplyText { text, .. } => {
                    tracing::debug!(%text, "display");
                }
            },
        }
    }
}

pub fn warn_if_missing_model(path: &Path) {
    if !path.exists() {
        warn!(
            ?path,
            "Silero VAD model missing; download with: orvane models download silero-vad-v6"
        );
    }
}
