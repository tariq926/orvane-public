//! Voice client loop: capture → VAD → endpoint → socket; play daemon audio with AEC.
//!
//! Push-to-talk and stop keys (ADR 0016) gate turns the same way as Python `orvane-audio`.

use crate::aec::SoftwareEchoCanceller;
use crate::devices::{Capture, Player};
use crate::endpoint::{EndpointConfig, EndpointEvent, Endpointer};
use crate::protocol::{FromAudio, FRAME_BYTES, PROTOCOL_VERSION};
use crate::shortcuts::{FollowUp, MicMode, ShortcutEvent, ShortcutKind, ShortcutPump};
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
    /// Whether the current `turn` is open on the voice socket.
    in_turn: bool,
    reply_turn: Option<i64>,
    preroll: VecDeque<Vec<u8>>,
    preroll_max: usize,
    mode: MicMode,
    shortcuts: Option<ShortcutPump>,
    /// Talk key is down (portal) or toggled on (terminal); kept for parity with Python.
    #[allow(dead_code)]
    ptt_held: bool,
    follow_up: FollowUp,
}

impl AudioEngine {
    pub fn open(socket: &Path, silero: &Path) -> Result<Self, Box<dyn std::error::Error>> {
        let mode = crate::shortcuts::mic_mode();
        let mut effective = mode;
        let shortcuts = ShortcutPump::open(mode);
        if mode == MicMode::Ptt && shortcuts.is_none() {
            warn!(
                advice = "falling back to open mic; ambient speech may start turns",
                "audio.ptt_without_keys"
            );
            effective = MicMode::Open;
        }
        let capture = Capture::open()?;
        let player = Player::open()?;
        let vad = SileroVad::load(silero)?;
        let config = EndpointConfig::for_mode(effective == MicMode::Open);
        let preroll_max = config.preroll_frames;
        let conn = VoiceConnection::connect(socket)?;
        info!(?socket, ?effective, "connected to daemon voice socket");
        announce(effective, shortcuts.is_some());
        Ok(Self {
            capture,
            player,
            vad,
            endpointer: Endpointer::new(config),
            aec: SoftwareEchoCanceller::new(),
            conn,
            turn: 0,
            in_turn: false,
            reply_turn: None,
            preroll: VecDeque::with_capacity(preroll_max),
            preroll_max,
            mode: effective,
            shortcuts,
            ptt_held: false,
            follow_up: FollowUp::new(),
        })
    }

    pub fn run(&mut self) -> Result<(), Box<dyn std::error::Error>> {
        loop {
            while let Some(msg) = self.conn.try_recv()? {
                self.on_daemon(msg);
            }
            let key_events: Vec<ShortcutEvent> = self
                .shortcuts
                .as_ref()
                .map(|pump| {
                    let mut batch = Vec::new();
                    while let Some(event) = pump.try_recv() {
                        batch.push(event);
                    }
                    batch
                })
                .unwrap_or_default();
            for event in key_events {
                self.on_shortcut(event)?;
            }
            let Some(mut frame) = self.capture.next_frame() else {
                std::thread::sleep(Duration::from_millis(5));
                continue;
            };
            frame = self.aec.process(&frame);
            let probability = self.vad.probability(&frame)?;
            let playing = self.player.playing();
            let event = self.endpointer.push(probability, playing);

            if self.in_turn {
                self.conn.send_audio(self.turn, &frame)?;
                if self.mode == MicMode::Open {
                    if let Some(EndpointEvent::TurnEnded { endpoint_us }) = event {
                        self.end_turn(endpoint_us)?;
                    }
                }
                continue;
            }

            self.preroll.push_back(frame.clone());
            if self.preroll.len() > self.preroll_max {
                self.preroll.pop_front();
            }

            if let Some(EndpointEvent::TurnStarted) = event {
                // Push-to-talk: ambient speech starts a turn only to barge in, or in the
                // follow-up window after a reply (blueprint feature 13).
                if self.mode == MicMode::Ptt && !playing && !self.follow_up.active() {
                    continue;
                }
                self.start_turn(playing)?;
                self.conn.send_audio(self.turn, &frame)?;
            }
        }
    }

    fn on_shortcut(&mut self, event: ShortcutEvent) -> Result<(), Box<dyn std::error::Error>> {
        match event.kind {
            ShortcutKind::PttDown => {
                self.ptt_held = true;
                if !self.in_turn {
                    let barging = self.player.playing();
                    self.start_turn(barging)?;
                }
            }
            ShortcutKind::PttUp => {
                self.ptt_held = false;
                if self.in_turn {
                    self.end_turn(0)?;
                }
            }
            ShortcutKind::DictateDown => {
                // Dictate Anywhere typing stays Python-side; treat as hold-to-talk for STT.
                self.ptt_held = true;
                if !self.in_turn {
                    let barging = self.player.playing();
                    self.start_turn(barging)?;
                }
            }
            ShortcutKind::DictateUp => {
                self.ptt_held = false;
                if self.in_turn {
                    self.end_turn(0)?;
                }
            }
            ShortcutKind::Stop => self.stop()?,
        }
        Ok(())
    }

    fn stop(&mut self) -> Result<(), Box<dyn std::error::Error>> {
        self.player.cancel();
        self.ptt_held = false;
        self.follow_up.clear();
        self.endpointer.reset();
        let turn = if self.in_turn {
            self.turn
        } else {
            self.reply_turn.unwrap_or(0)
        };
        self.in_turn = false;
        self.reply_turn = None;
        self.conn.send_control(&FromAudio::StopHeard {
            v: PROTOCOL_VERSION,
            turn,
        })?;
        Ok(())
    }

    fn start_turn(&mut self, barging: bool) -> Result<(), Box<dyn std::error::Error>> {
        self.follow_up.clear();
        self.turn += 1;
        self.in_turn = true;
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
        if !self.in_turn {
            return Ok(());
        }
        let turn = self.turn;
        self.in_turn = false;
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
                        self.follow_up.arm();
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

fn announce(mode: MicMode, has_keys: bool) {
    let how = match (mode, has_keys) {
        (MicMode::Ptt, true) => {
            "focus this terminal, press Space to start, talk, Space again to send; Esc stops \
             (or hold Meta+Space via portal)"
        }
        (MicMode::Ptt, false) => {
            "push-to-talk has no keys; set ORVANE_MIC_MODE=open or ORVANE_SHORTCUTS=terminal"
        }
        (MicMode::Open, _) => "open mic — speak and pause; Esc stops if keys are bound",
    };
    info!(%how, "audio.ready");
}

pub fn warn_if_missing_model(path: &Path) {
    if !path.exists() {
        warn!(
            ?path,
            "Silero VAD model missing; download with: orvane models download silero-vad-v6"
        );
    }
}
