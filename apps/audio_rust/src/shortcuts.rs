//! Push-to-talk and stop keys (ADR 0016), matching `orvane_audio.shortcuts`.
//!
//! Preference: `ORVANE_SHORTCUTS=auto|portal|terminal` (default auto tries the
//! portal, then a focused terminal's Space/Esc/d). Mic mode: `ORVANE_MIC_MODE=ptt|open`.

use std::env;
use std::io::{self, Read};
use std::os::fd::AsRawFd;
use std::sync::mpsc::{self, Receiver, Sender, TryRecvError};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};
use tracing::{info, warn};

#[cfg(any(feature = "portal", test))]
const PTT_ID: &str = "orvane.ptt";
#[cfg(any(feature = "portal", test))]
const DICTATE_ID: &str = "orvane.dictate";
#[cfg(any(feature = "portal", test))]
const STOP_ID: &str = "orvane.stop";
const FOLLOW_UP_S: f64 = 30.0;

/// How the microphone starts and ends turns.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MicMode {
    /// Only while the talk key is held (portal) or toggled on (terminal).
    Ptt,
    /// Voice activity starts turns whenever the process is connected.
    Open,
}

/// What the user pressed or released.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ShortcutKind {
    PttDown,
    PttUp,
    DictateDown,
    DictateUp,
    Stop,
}

/// One press or release the audio client must act on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ShortcutEvent {
    pub kind: ShortcutKind,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Preference {
    Auto,
    Portal,
    Terminal,
}

/// Return the configured microphone mode; unknown values become push-to-talk.
pub fn mic_mode() -> MicMode {
    match env::var("ORVANE_MIC_MODE").as_deref() {
        Ok("open") => MicMode::Open,
        Ok("ptt") | Err(_) => MicMode::Ptt,
        Ok(other) => {
            warn!(value = other, "audio.mic_mode_unknown; using ptt");
            MicMode::Ptt
        }
    }
}

fn shortcut_preference() -> Preference {
    match env::var("ORVANE_SHORTCUTS").as_deref() {
        Ok("portal") => Preference::Portal,
        Ok("terminal") => Preference::Terminal,
        Ok("auto") | Err(_) => Preference::Auto,
        Ok(other) => {
            warn!(
                value = other,
                "audio.shortcuts_preference_unknown; using auto"
            );
            Preference::Auto
        }
    }
}

/// Map one terminal byte to a shortcut, or None if it is not a bound key.
pub fn decode_terminal_key(byte: u8, talking: bool, dictating: bool) -> Option<ShortcutEvent> {
    match byte {
        b' ' | b'\r' | b'\n' => Some(ShortcutEvent {
            kind: if talking {
                ShortcutKind::PttUp
            } else {
                ShortcutKind::PttDown
            },
        }),
        b'd' | b'D' => Some(ShortcutEvent {
            kind: if dictating {
                ShortcutKind::DictateUp
            } else {
                ShortcutKind::DictateDown
            },
        }),
        0x1b => Some(ShortcutEvent {
            kind: ShortcutKind::Stop,
        }),
        _ => None,
    }
}

#[cfg(any(feature = "portal", test))]
fn decode_portal_id(shortcut_id: &str, activated: bool) -> Option<ShortcutEvent> {
    match shortcut_id {
        PTT_ID => Some(ShortcutEvent {
            kind: if activated {
                ShortcutKind::PttDown
            } else {
                ShortcutKind::PttUp
            },
        }),
        DICTATE_ID => Some(ShortcutEvent {
            kind: if activated {
                ShortcutKind::DictateDown
            } else {
                ShortcutKind::DictateUp
            },
        }),
        STOP_ID if activated => Some(ShortcutEvent {
            kind: ShortcutKind::Stop,
        }),
        _ => None,
    }
}

/// Follow-up window after a reply where ambient speech may start a turn (blueprint §13).
pub struct FollowUp {
    until: Option<Instant>,
}

impl FollowUp {
    pub fn new() -> Self {
        Self { until: None }
    }

    pub fn arm(&mut self) {
        self.until = Some(Instant::now() + Duration::from_secs_f64(FOLLOW_UP_S));
    }

    pub fn clear(&mut self) {
        self.until = None;
    }

    pub fn active(&self) -> bool {
        self.until.is_some_and(|t| Instant::now() < t)
    }
}

impl Default for FollowUp {
    fn default() -> Self {
        Self::new()
    }
}

/// Delivers shortcut events from portal and/or terminal into the sync client loop.
pub struct ShortcutPump {
    rx: Receiver<ShortcutEvent>,
    _workers: Vec<JoinHandle<()>>,
}

impl ShortcutPump {
    /// Open portal GlobalShortcuts when possible, else terminal Space/Esc/d.
    pub fn open(mode: MicMode) -> Option<Self> {
        let mut preference = shortcut_preference();
        // Open mic still needs Esc for stop; prefer terminal when auto.
        if mode == MicMode::Open && preference == Preference::Auto {
            preference = Preference::Terminal;
        }
        let (tx, rx) = mpsc::channel();
        let mut workers = Vec::new();

        if matches!(preference, Preference::Auto | Preference::Portal) {
            match try_spawn_portal(tx.clone()) {
                Ok(handle) => {
                    workers.push(handle);
                    return Some(Self {
                        rx,
                        _workers: workers,
                    });
                }
                Err(err) => {
                    warn!(
                        error = %err,
                        "audio.portal_shortcuts_failed; falling back when a TTY is available"
                    );
                    if preference == Preference::Portal {
                        warn!(
                            advice = "set ORVANE_SHORTCUTS=terminal or ORVANE_MIC_MODE=open",
                            "audio.no_shortcuts"
                        );
                        return None;
                    }
                }
            }
        }

        if atty_stdin() {
            match spawn_terminal(tx) {
                Ok(handle) => {
                    workers.push(handle);
                    Some(Self {
                        rx,
                        _workers: workers,
                    })
                }
                Err(err) => {
                    warn!(error = %err, "audio.terminal_shortcuts_failed");
                    None
                }
            }
        } else {
            warn!(
                advice =
                    "set ORVANE_MIC_MODE=open or run orvane-audio-rust in a terminal for Space/Esc",
                "audio.no_shortcuts"
            );
            None
        }
    }

    /// Non-blocking poll for the next key event.
    pub fn try_recv(&self) -> Option<ShortcutEvent> {
        match self.rx.try_recv() {
            Ok(event) => Some(event),
            Err(TryRecvError::Empty | TryRecvError::Disconnected) => None,
        }
    }
}

/// A copy of the same key within this gap is the terminal's auto-repeat, not a new press
/// (matches `REPEAT_GAP_S` in `orvane_audio.shortcuts`; 0.25 s was too short in use).
const REPEAT_GAP: Duration = Duration::from_millis(700);

/// Drops the auto-repeat of a held key, so holding Space toggles talk only once.
///
/// A terminal reports no key releases, only characters, and holding a key floods it with
/// copies; each copy of a toggle key would start and end a turn. A copy that follows the same
/// key within `REPEAT_GAP` is dropped and restarts the gap, so a key held for any length
/// counts once.
#[derive(Debug, Default)]
struct KeyRepeatFilter {
    last: Option<(u8, Instant)>,
}

impl KeyRepeatFilter {
    fn new() -> Self {
        Self::default()
    }

    /// Whether `key`, arriving at `now`, is a new press rather than a repeat of the last key.
    fn accept(&mut self, key: u8, now: Instant) -> bool {
        let repeat = matches!(
            self.last,
            Some((last, at)) if last == key && now.saturating_duration_since(at) < REPEAT_GAP
        );
        self.last = Some((key, now));
        !repeat
    }
}

fn atty_stdin() -> bool {
    unsafe { libc::isatty(io::stdin().as_raw_fd()) == 1 }
}

fn spawn_terminal(tx: Sender<ShortcutEvent>) -> io::Result<JoinHandle<()>> {
    let fd = io::stdin().as_raw_fd();
    let saved = TermiosGuard::enter_cbreak(fd)?;
    info!(
        source = "terminal",
        ptt = "Space (toggle)",
        stop = "Esc",
        "audio.shortcuts"
    );
    Ok(thread::Builder::new()
        .name("orvane-keys".into())
        .spawn(move || {
            let _guard = saved;
            let mut talking = false;
            let mut dictating = false;
            let mut stdin = io::stdin().lock();
            let mut buf = [0u8; 1];
            let mut repeats = KeyRepeatFilter::new();
            loop {
                match stdin.read(&mut buf) {
                    Ok(0) => break,
                    Ok(_) if !repeats.accept(buf[0], Instant::now()) => {}
                    Ok(_) => {
                        if let Some(event) = decode_terminal_key(buf[0], talking, dictating) {
                            talking = matches!(event.kind, ShortcutKind::PttDown);
                            dictating = matches!(event.kind, ShortcutKind::DictateDown);
                            if tx.send(event).is_err() {
                                break;
                            }
                        }
                    }
                    Err(_) => break,
                }
            }
        })?)
}

struct TermiosGuard {
    fd: i32,
    saved: libc::termios,
}

impl TermiosGuard {
    fn enter_cbreak(fd: i32) -> io::Result<Self> {
        let mut saved = unsafe { std::mem::zeroed::<libc::termios>() };
        if unsafe { libc::tcgetattr(fd, &mut saved) } != 0 {
            return Err(io::Error::last_os_error());
        }
        let mut raw = saved;
        raw.c_lflag &= !(libc::ICANON | libc::ECHO);
        raw.c_cc[libc::VMIN] = 1;
        raw.c_cc[libc::VTIME] = 0;
        if unsafe { libc::tcsetattr(fd, libc::TCSADRAIN, &raw) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self { fd, saved })
    }
}

impl Drop for TermiosGuard {
    fn drop(&mut self) {
        unsafe {
            libc::tcsetattr(self.fd, libc::TCSADRAIN, &self.saved);
        }
    }
}

#[cfg(feature = "portal")]
fn try_spawn_portal(tx: Sender<ShortcutEvent>) -> Result<JoinHandle<()>, String> {
    let (ready_tx, ready_rx) = mpsc::channel();
    let handle = thread::Builder::new()
        .name("orvane-portal-keys".into())
        .spawn(move || {
            let runtime = match tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
            {
                Ok(rt) => rt,
                Err(err) => {
                    let _ = ready_tx.send(Err(err.to_string()));
                    return;
                }
            };
            runtime.block_on(async move {
                match portal_session(tx, ready_tx).await {
                    Ok(()) => {}
                    Err(err) => tracing::warn!(error = %err, "audio.portal_session_ended"),
                }
            });
        })
        .map_err(|e| e.to_string())?;

    match ready_rx.recv_timeout(Duration::from_secs(15)) {
        Ok(Ok(())) => Ok(handle),
        Ok(Err(err)) => Err(err),
        Err(_) => Err("portal bind timed out".into()),
    }
}

#[cfg(not(feature = "portal"))]
fn try_spawn_portal(_tx: Sender<ShortcutEvent>) -> Result<JoinHandle<()>, String> {
    Err("portal feature disabled".into())
}

#[cfg(feature = "portal")]
async fn portal_session(
    tx: Sender<ShortcutEvent>,
    ready: Sender<Result<(), String>>,
) -> Result<(), String> {
    use ashpd::desktop::global_shortcuts::{GlobalShortcuts, NewShortcut};
    use futures_util::StreamExt;

    let setup = async {
        let shortcuts = GlobalShortcuts::new()
            .await
            .map_err(|e| format!("GlobalShortcuts::new: {e}"))?;
        let session = shortcuts
            .create_session(Default::default())
            .await
            .map_err(|e| format!("CreateSession: {e}"))?;

        let bound = [
            NewShortcut::new(PTT_ID, "Hold to talk to Orvane").preferred_trigger("<Super>space"),
            NewShortcut::new(DICTATE_ID, "Hold to dictate into the focused app")
                .preferred_trigger("<Super><Shift>space"),
            NewShortcut::new(STOP_ID, "Stop Orvane speech and actions")
                .preferred_trigger("<Super>Escape"),
        ];
        shortcuts
            .bind_shortcuts(&session, &bound, None, Default::default())
            .await
            .map_err(|e| format!("BindShortcuts: {e}"))?
            .response()
            .map_err(|e| format!("BindShortcuts response: {e}"))?;
        Ok::<_, String>((shortcuts, session))
    }
    .await;

    let (shortcuts, _session) = match setup {
        Ok(pair) => pair,
        Err(err) => {
            let _ = ready.send(Err(err.clone()));
            return Err(err);
        }
    };

    info!(
        source = "portal",
        ptt = "Meta+Space (hold)",
        stop = "Meta+Esc",
        dictate = "Meta+Shift+Space (hold)",
        "audio.shortcuts"
    );
    let _ = ready.send(Ok(()));

    let mut activated = shortcuts
        .receive_activated()
        .await
        .map_err(|e| format!("receive_activated: {e}"))?;
    let mut deactivated = shortcuts
        .receive_deactivated()
        .await
        .map_err(|e| format!("receive_deactivated: {e}"))?;

    loop {
        tokio::select! {
            next = activated.next() => {
                let Some(event) = next else { break };
                if let Some(mapped) = decode_portal_id(event.shortcut_id(), true) {
                    if tx.send(mapped).is_err() {
                        break;
                    }
                }
            }
            next = deactivated.next() => {
                let Some(event) = next else { break };
                if let Some(mapped) = decode_portal_id(event.shortcut_id(), false) {
                    if tx.send(mapped).is_err() {
                        break;
                    }
                }
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_held_key_counts_once() {
        let start = Instant::now();
        let mut filter = KeyRepeatFilter::new();
        let copies: Vec<bool> = (0..30)
            .map(|i| filter.accept(b' ', start + Duration::from_millis(33 * i)))
            .collect();
        assert!(copies[0]);
        assert!(copies[1..].iter().all(|accepted| !accepted));
    }

    #[test]
    fn a_second_press_after_the_gap_counts() {
        let start = Instant::now();
        let mut filter = KeyRepeatFilter::new();
        assert!(filter.accept(b' ', start));
        assert!(filter.accept(b' ', start + REPEAT_GAP + Duration::from_millis(1)));
    }

    #[test]
    fn a_different_key_is_never_a_repeat() {
        let start = Instant::now();
        let mut filter = KeyRepeatFilter::new();
        assert!(filter.accept(b' ', start));
        assert!(filter.accept(0x1b, start + Duration::from_millis(10)));
    }

    #[test]
    fn terminal_space_toggles_talk() {
        assert_eq!(
            decode_terminal_key(b' ', false, false).unwrap().kind,
            ShortcutKind::PttDown
        );
        assert_eq!(
            decode_terminal_key(b' ', true, false).unwrap().kind,
            ShortcutKind::PttUp
        );
    }

    #[test]
    fn terminal_d_toggles_dictate() {
        assert_eq!(
            decode_terminal_key(b'd', false, false).unwrap().kind,
            ShortcutKind::DictateDown
        );
        assert_eq!(
            decode_terminal_key(b'D', false, true).unwrap().kind,
            ShortcutKind::DictateUp
        );
    }

    #[test]
    fn terminal_esc_stops() {
        assert_eq!(
            decode_terminal_key(0x1b, true, false).unwrap().kind,
            ShortcutKind::Stop
        );
    }

    #[test]
    fn portal_ids_map_activation() {
        assert_eq!(
            decode_portal_id(PTT_ID, true).unwrap().kind,
            ShortcutKind::PttDown
        );
        assert_eq!(
            decode_portal_id(PTT_ID, false).unwrap().kind,
            ShortcutKind::PttUp
        );
        assert_eq!(
            decode_portal_id(STOP_ID, true).unwrap().kind,
            ShortcutKind::Stop
        );
        assert!(decode_portal_id(STOP_ID, false).is_none());
    }
}
