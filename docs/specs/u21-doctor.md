# `orvane doctor`: security self-audit and hardware check (Phase 3, increment 3.7)

**Phase:** P3 Glass · **Upgrades:** U21, U20 · **Catalog:** 94, 8

## 1. Security self-audit [94]

`orvane.glassbox.self_audit.audit(facts)` is a pure function over gathered facts. Probes in
`orvane_daemon.doctor` collect the facts, and fakes replace them in tests.

| Check | FAIL when | WARN when |
|---|---|---|
| `not_root` | Orvane runs as root | none |
| `loopback_only` | the daemon listens on any non-loopback address | none |
| `private_data` | the data folder, Ledger files or Outbox are readable by others or owned by someone else | none |
| `config_protected` | a config file or folder is writable by others (it sets policy) | none |
| `keys` | none | the Ledger master key or client token is missing from the keychain |
| `policy` | a mode allows tier 3 without confirmation | a mode lists tier 4 (it is denied anyway) |
| `models` | an installed model fails its pinned hash | its licence is not a known open licence |
| `safe_mode` | none | safe mode is on |
| `outbox_orphans` | none | the holding area keeps files no waiting action owns (from forgotten deletes) |

Every finding says what is wrong and how to fix it, and never contains a secret, a path's
contents or a key.

**At every start**, the daemon binds its server, cancels the Outbox, and runs the quick audit
(everything except model hashes, to keep start-up fast).
- **On any FAIL it does not start serving.** It logs each finding and exits nonzero. There is no
  override, in line with U21's "no exposure mode".
- **Warnings are logged, and the daemon runs.**
- **The result is the health badge.** `GET /v1/health` reports `audit: ok|warn|fail`.

**`orvane doctor --security`** asks the running daemon for a full audit, including model hashes
(`GET /v1/doctor/security`). It prints each finding and exits nonzero on FAIL. With no daemon
running, it runs the checks that need no daemon, and says which it skipped.

## 2. Hardware check and model choice [8]

- **Probe.** `orvane.models.hardware.probe()` reads CPU cores and AVX2 (`/proc/cpuinfo`), total and
  available RAM (`/proc/meminfo`), GPUs (`/sys/class/drm`, with NVIDIA VRAM from `nvidia-smi`
  under a timeout) and free disk in the data folder.
- **Tier**, following blueprint 20.3:

  | Tier | Hardware |
  |---|---|
  | Enthusiast | a discrete GPU with 8 GB VRAM or more, or 32 GB RAM or more |
  | Standard | 16 GB RAM or more |
  | Floor | 8 GB RAM or more |
  | Below floor | anything less (warned) |

- **Recommendation.** The planner model is chosen from the models installed in Ollama that
  report the `tools` capability, since the planner calls tools. It is the largest that fits:
  - on CPU, a tier size limit (Floor 2 GB, Standard 3 GB, Enthusiast 8 GB) and half the
    available RAM;
  - on a discrete GPU, 90% of VRAM.

  Sizes within 0.1 GB count as a tie, and the model already configured wins it, so a working
  setup is not churned. The speech-to-text model is Whisper small for Standard and above, and
  Moonshine base on Floor. A model that is not installed is never recommended.
- **`--benchmark`** times the configured reasoner on Ollama: tokens per second, and an estimated
  time to the first spoken sentence. It says plainly when that misses the tier's latency goal.
  (Measuring speech-to-text speed is a follow-up.)
- **`--apply`** writes the recommended model into `config/models.yaml`, changing only the
  `default_model` line. It refuses if that line is not found exactly once. It never downloads
  anything.

## Proof

- `tests/unit/glassbox/test_self_audit.py`: every check passing and failing; the worst status
  wins; findings never quote secrets.
- `tests/unit/test_doctor_probes.py`:
  - `/proc/net/tcp` and `tcp6` parsing, including loopback in IPv4, IPv6 and IPv4-mapped forms;
  - matching sockets to this process;
  - path permission facts.
- `tests/unit/models/test_hardware.py`: `/proc/meminfo` and `cpuinfo` parsing; tier boundaries;
  the recommendation within the memory budget and among installed models only; the
  `--apply` edit, and its refusals.
- `tests/integration/test_daemon_doctor.py`: the daemon refuses to start on a FAIL; it starts
  with warnings, and `/v1/health` shows the badge; `/v1/doctor/security` lists findings.
- `tests/safety/test_self_audit_safety.py`:
  - a non-loopback listener, root, world-writable config, a world-readable Ledger, and a mode
    allowing tier 3 unconfirmed each stop the daemon;
  - no finding carries a key.

## Threat check (sdlc 6.2)

1. **Untrusted input:** none. The audit reads local files and `/proc`, and `nvidia-smi` runs with
   a fixed argv and no shell.
2. **New sink:** `--apply` writes one line of `config/models.yaml`. It is typed by the user, and
   the value must be a model installed in Ollama.
3. **Worst case from a hijacked model:** none. The doctor is not a tool, and nothing in it is
   reachable from a model.
4. **Data class:** findings are structural (check, status, fixed text). Model ids and paths
   appear, but no contents and no keys.
5. **Undo:** `--apply` prints the previous value, so the change can be reversed.
