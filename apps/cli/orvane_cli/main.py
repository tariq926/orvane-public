"""Entry point for the `orvane` CLI."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Final, NoReturn, TextIO

import httpx
import keyring

from orvane.action.reporting import (
    NOTHING_TO_UNDO,
    cannot_undo_message,
    held_message,
    stopped_message,
    unconfirmed_message,
)
from orvane.action.types import Rollback
from orvane.cloud_router.settings import CloudSettings
from orvane.glassbox import egress_gate
from orvane.glassbox.egress_gate import Purpose
from orvane.kernel.risk import Reversibility
from orvane.models.manifest import ModelFile, ModelManifest
from orvane.models.store import ModelStore
from orvane_daemon.auth import load_or_create_client_token

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8741
DEFAULT_HTTP_TIMEOUT: Final = 30.0
SYSTEM_PASSWORD_TIMEOUT: Final = 150.0
"""Longer than an approval stays open (120 s), so the dialog is never cut short by the CLI."""
_FACTOR_NEEDS: Final = {
    "code": "needs the code on the Orvane screen",
    "system": "needs your system password",
}
DEFAULT_CHAT_TIMEOUT: Final = 180.0


def _base_url() -> str:
    host = os.environ.get("ORVANE_DAEMON_HOST", DEFAULT_HOST)
    port = int(os.environ.get("ORVANE_DAEMON_PORT", str(DEFAULT_PORT)))
    return f"http://{host}:{port}"


def _auth_headers() -> dict[str, str]:
    token = load_or_create_client_token(keyring)
    return {"Authorization": f"Bearer {token}"}


def _chat_timeout() -> float:
    raw = os.environ.get("ORVANE_CHAT_TIMEOUT", str(DEFAULT_CHAT_TIMEOUT))
    return float(raw)


def _request_json(
    method: str,
    path: str,
    *,
    payload: object | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> dict[str, object]:
    """Call the daemon and return a JSON object, with friendly errors on failure."""
    try:
        with egress_gate.client(
            Purpose.DAEMON_API, base_url=_base_url(), timeout=httpx.Timeout(timeout)
        ) as client:
            if method == "GET":
                response = client.get(path, headers=_auth_headers())
            else:
                response = client.post(path, headers=_auth_headers(), json=payload)
            response.raise_for_status()
            data = response.json()
    except httpx.ConnectError:
        print(
            "Cannot reach the Orvane daemon. Start it with `orvane-daemon` and retry.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    except httpx.ReadTimeout:
        print(
            "Timed out waiting for the daemon (often the first Ollama call while the model loads). "
            "Retry, or set ORVANE_CHAT_TIMEOUT=300.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    except httpx.TimeoutException:
        print("Timed out waiting for the daemon.", file=sys.stderr)
        raise SystemExit(1) from None
    except httpx.HTTPStatusError as err:
        print(f"Daemon returned HTTP {err.response.status_code}.", file=sys.stderr)
        raise SystemExit(1) from None
    if not isinstance(data, dict):
        raise TypeError("expected a JSON object")
    return data


def _try_request_json(
    method: str, path: str, *, timeout: float = DEFAULT_HTTP_TIMEOUT
) -> dict[str, object] | None:
    """Call the daemon like `_request_json`, but return None when it is not running."""
    try:
        with egress_gate.client(
            Purpose.DAEMON_API, base_url=_base_url(), timeout=httpx.Timeout(timeout)
        ) as client:
            client.get("/v1/health", headers=_auth_headers())
    except httpx.ConnectError:
        return None
    return _request_json(method, path, timeout=timeout)


def _post(
    path: str,
    payload: object,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> dict[str, object]:
    return _request_json("POST", path, payload=payload, timeout=timeout)


def cmd_chat(args: argparse.Namespace) -> None:
    """Send one utterance to the daemon."""
    text = args.text or sys.stdin.read().strip()
    payload: dict[str, object] = {"text": text}
    if args.cloud:
        payload["cloud"] = True
    data = _post("/v1/utterance", payload, timeout=_chat_timeout())
    if args.json:
        print(json.dumps(data, allow_nan=False))
        return
    kind = data.get("kind")
    if kind == "reply":
        print(data.get("text", ""))
    elif kind == "action":
        print(json.dumps(data.get("result"), allow_nan=False))
    elif kind == "no_match":
        print("No match.", file=sys.stderr)
        raise SystemExit(1)
    elif kind == "unconfirmed":
        _report_unconfirmed(data)
    elif kind == "held":
        _report_held(data)
    elif kind == "stopped":
        _print_stopped(data)
    elif kind == "approval":
        print(_card_text(data))
        if data.get("window"):
            print("A window has opened on your screen to approve or decline it.")
        print("Approve with: orvane approve", data.get("approval"))
    elif kind == "declined":
        print("Declined; it will not run.")
    else:
        print(json.dumps(data, allow_nan=False))


def _report_held(data: dict[str, object]) -> None:
    """Say a delayable action is waiting in the Outbox, in the words voice uses."""
    seconds = data.get("seconds")
    print(held_message(seconds if isinstance(seconds, int) else 0))


def _report_unconfirmed(data: dict[str, object]) -> NoReturn:
    """Say an action could not be confirmed, in the words voice uses, and exit nonzero."""
    try:
        rollback = Rollback(str(data.get("rollback")))
    except ValueError:
        rollback = Rollback.NOT_POSSIBLE
    print(unconfirmed_message(rollback), file=sys.stderr)
    raise SystemExit(1)


def cmd_undo(args: argparse.Namespace) -> None:
    """Undo the most recent action, a listed one by id, or list what can be undone."""
    if args.list:
        _print_undo_list(_request_json("GET", "/v1/undo"))
        return
    data = _post("/v1/undo", {} if args.action is None else {"action": args.action})
    kind = data.get("kind")
    if kind == "unconfirmed":
        _report_unconfirmed(data)
    if kind == "cannot_undo":
        _report_cannot_undo(data)
    print(json.dumps(data, allow_nan=False))


def _print_undo_list(data: dict[str, object]) -> None:
    """Print one line per undoable action, most recent first, with the id to pass to undo."""
    actions = data.get("actions")
    if not isinstance(actions, list) or not actions:
        print(NOTHING_TO_UNDO)
        return
    for action in actions:
        if not isinstance(action, dict):
            continue
        mark = "" if action.get("undoable") else "  (cannot be undone)"
        arguments = json.dumps(action.get("args"), allow_nan=False, sort_keys=True)
        print(f"{action.get('action')}  {action.get('tool')} {arguments}{mark}")


def _report_cannot_undo(data: dict[str, object]) -> NoReturn:
    """Say why nothing was undone, in the words voice uses, and exit nonzero."""
    tool = data.get("tool")
    try:
        reversibility = Reversibility(str(data.get("reversibility")))
    except ValueError:
        reversibility = None
    message = cannot_undo_message(tool if isinstance(tool, str) else None, reversibility)
    print(message, file=sys.stderr)
    raise SystemExit(1)


def cmd_doctor(args: argparse.Namespace) -> None:
    """Check this machine and its models, or with `--security` audit the installation."""
    if args.security:
        _security_audit()
        return
    from orvane_cli import doctor
    from orvane_daemon.stack import default_data_dir

    status = doctor.run(
        config_dir=Path(os.environ.get("ORVANE_CONFIG", "config")).resolve(),
        data_dir=default_data_dir(),
        benchmark_speed=args.benchmark,
        apply=args.apply,
    )
    raise SystemExit(status)


def _security_audit() -> None:
    """Print the daemon's full self-audit, or the checks that need no daemon if it is down."""
    data = _try_request_json("GET", "/v1/doctor/security", timeout=120.0)
    if data is None:
        print("The daemon is not running: checking what can be checked without it.\n")
        data = _local_audit()
    findings = data.get("findings")
    for finding in findings if isinstance(findings, list) else []:
        if isinstance(finding, dict):
            print(_finding_text(finding))
    status = data.get("status")
    print(f"\nOverall: {str(status).upper()}")
    if status == "fail":
        raise SystemExit(1)


def _finding_text(finding: dict[str, object]) -> str:
    line = f"{str(finding.get('status')).upper():5} {finding.get('check')}: {finding.get('detail')}"
    fix = finding.get("fix")
    return f"{line}\n      fix: {fix}" if fix and finding.get("status") != "ok" else line


def _local_audit() -> dict[str, object]:
    """Run the checks that need no daemon: files, keys, policy and models."""
    from orvane.glassbox.modes import ModesConfig
    from orvane.glassbox.self_audit import AuditFacts, audit
    from orvane_daemon.api import audit_body
    from orvane_daemon.doctor import keychain_facts, model_facts, path_facts
    from orvane_daemon.stack import default_data_dir

    config_dir = Path(os.environ.get("ORVANE_CONFIG", "config")).resolve()
    data_dir = default_data_dir()
    facts = AuditFacts(
        uid=os.getuid(),
        listeners=None,
        paths=path_facts(data_dir, config_dir),
        keys=keychain_facts(keyring),
        modes=ModesConfig.load(config_dir / "modes.yaml").modes,
        safe_mode=None,
        outbox_orphans=None,
        models=model_facts(config_dir, data_dir),
    )
    report: dict[str, object] = {}
    report.update(audit_body(audit(facts)))
    return report


def cmd_why(args: argparse.Namespace) -> None:
    """Explain why an action happened: the most recent, or one from `orvane undo --list`."""
    data = _post("/v1/why", {} if args.action is None else {"action": args.action})
    print(data.get("text", ""))


def cmd_approvals(_: argparse.Namespace) -> None:
    """List the actions waiting for approval, newest first."""
    cards = _approval_cards()
    if not cards:
        print("Nothing is waiting for approval.")
        return
    for card in cards:
        print(_card_text(card))


def cmd_approve(args: argparse.Namespace) -> None:
    """Grant an approval; for a tier 3 action, the code on the Orvane screen or your password."""
    card = _chosen_card(args.approval)
    code = args.code
    if card.get("factor") == "code" and code is None:
        code = _read_code(sys.stdin, getpass.getpass)
    payload: dict[str, object] = {"approval": card["approval"]}
    if code is not None:
        payload["code"] = code
    timeout = DEFAULT_HTTP_TIMEOUT
    if card.get("factor") == "system":
        print("Enter your system password in the dialog that opens.", file=sys.stderr)
        timeout = SYSTEM_PASSWORD_TIMEOUT
    _report(_post("/v1/approve", payload, timeout=timeout))


def _read_code(stdin: TextIO, prompt: Callable[[str], str]) -> str:
    """Ask for the code shown on the Orvane screen; exit cleanly if it cannot be typed.

    The code must be typed by a person, so without a terminal there is no one to type it and
    nothing is read from piped input.
    """
    if not stdin.isatty():
        print(
            "Approving this needs the code shown on the Orvane screen, typed in a terminal. "
            "Run `orvane approve` in a terminal, or pass --code.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    try:
        return prompt("Code shown on the Orvane screen: ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nNo code was given; nothing was approved.", file=sys.stderr)
        raise SystemExit(1) from None


def cmd_decline(args: argparse.Namespace) -> None:
    """Refuse an approval; its action will not run."""
    card = _chosen_card(args.approval)
    _report(_post("/v1/decline", {"approval": card["approval"]}))


def _approval_cards() -> list[dict[str, object]]:
    cards = _request_json("GET", "/v1/approvals").get("approvals")
    return [card for card in cards if isinstance(card, dict)] if isinstance(cards, list) else []


def _chosen_card(approval: str | None) -> dict[str, object]:
    """The approval named, or the newest one; exit if there is none."""
    cards = _approval_cards()
    chosen = next((c for c in cards if c.get("approval") == approval), None) if approval else None
    if approval is None and cards:
        chosen = cards[0]
    if chosen is None:
        print("Nothing is waiting for approval.", file=sys.stderr)
        raise SystemExit(1)
    return chosen


def _card_text(card: dict[str, object]) -> str:
    how = _FACTOR_NEEDS.get(str(card.get("factor")), "needs a yes")
    return f"{card.get('approval')}  {card.get('summary')}. {card.get('consequence')} ({how})"


def _report(data: dict[str, object]) -> None:
    """Print what happened to an approval in plain words, exiting nonzero if nothing ran."""
    kind = data.get("kind")
    if kind == "declined":
        print("Declined; it will not run.")
        return
    if kind == "held":
        _report_held(data)
        return
    if kind == "action":
        print("Done.")
        return
    reason = data.get("reason")
    print(_REFUSALS.get(str(reason), f"Not done: {reason}."), file=sys.stderr)
    raise SystemExit(1)


_REFUSALS: Final = {
    "WrongCodeError": "That code does not match.",
    "SecondFactorRequiredError": "This needs the code shown on the Orvane screen.",
    "NoSuchApprovalError": "That approval is no longer waiting (used, declined or stopped).",
    "ApprovalExpiredError": "That approval expired; ask for the action again.",
    "SafeModeError": "Safe mode is on. Type orvane resume to continue.",
    "StoppedError": "A stop came first, so it did not run.",
    "SystemAuthenticationFailedError": "Your password was not confirmed, so nothing was done.",
    "PolicyDeniedError": "The current mode does not allow it.",
    "InvalidArgumentsError": "That can never run: it is malformed or leaves your home folder.",
    "ProtectedPathError": "That is protected: Orvane's own data, settings and holding folders.",
    "NotOpenedByOrvaneError": "Orvane did not open that app, so it did not close it.",
    "CloseUnavailableError": "This desktop cannot close the app the way its close button does.",
    "FlowDeniedError": "Not done: part of it came from content you did not write.",
    "UnknownHandleError": "Not done: it referred to content Orvane was never given.",
    "HandleInterpolationError": "Not done: content from outside was mixed into the request.",
    "CannotHoldError": "Not deleted: it could not be held for undo there (a read-only disk?).",
}


def cmd_stop(_: argparse.Namespace) -> None:
    """Stop everything: refuse what was asked so far and cancel everything in the Outbox."""
    _print_stopped(_post("/v1/stop", {}))


def cmd_panic(_: argparse.Namespace) -> None:
    """Stop everything and enter safe mode until `orvane resume`."""
    _print_stopped(_post("/v1/panic", {}))


def cmd_resume(_: argparse.Namespace) -> None:
    """Leave safe mode. Only a typed command can; voice never can."""
    _post("/v1/resume", {})
    print("Safe mode is off.")


def _print_stopped(data: dict[str, object]) -> None:
    cancelled = data.get("cancelled")
    print(
        stopped_message(
            cancelled if isinstance(cancelled, int) else 0,
            safe_mode=data.get("safe_mode") is True,
        )
    )


def cmd_health(_: argparse.Namespace) -> None:
    """Check daemon health."""
    data = _request_json("GET", "/v1/health", timeout=5.0)
    print(json.dumps(data, allow_nan=False))


def cmd_ledger_verify(args: argparse.Namespace) -> None:
    """Verify the ledger hash chain (no decryption keys required)."""
    from orvane.kernel import store
    from orvane.kernel.hashchain import ChainVerifier
    from orvane.kernel.schema import open_database

    path = Path(args.path).expanduser()
    db = open_database(path)
    try:
        verifier = ChainVerifier()
        after_seq = 0
        page_size = 256
        while True:
            page = store.fetch_page(db, after_seq=after_seq, session=None, limit=page_size)
            for record in page:
                verifier.check(record)
            if len(page) < page_size:
                report = verifier.report()
                print(f"ok ({report.events_checked} events)")
                return
            after_seq = page[-1].seq
    finally:
        db.close()


def cmd_forget(args: argparse.Namespace) -> None:
    """Crypto-shred a session's keys through the daemon."""
    data = _post("/v1/forget", {"session": args.session})
    if args.json:
        print(json.dumps(data, allow_nan=False))
        return
    print(f"forgotten {data.get('session')} ({data.get('keys_shredded')} keys)")


def cmd_replay(args: argparse.Namespace) -> None:
    """Summarize recorded model calls for a session."""
    data = _post("/v1/replay", {"session": args.session})
    if args.json:
        print(json.dumps(data, allow_nan=False))
        return
    print(f"session {data.get('session')}: {data.get('model_calls')} model calls recorded")


def _model_store() -> ModelStore:
    from orvane.models.manifest import MANIFEST_FILENAME, load_manifest
    from orvane.models.store import MODELS_DIRNAME
    from orvane_daemon.stack import default_data_dir

    config_dir = Path(os.environ.get("ORVANE_CONFIG", "config")).resolve()
    manifest = load_manifest(config_dir / MANIFEST_FILENAME)
    return ModelStore(default_data_dir() / MODELS_DIRNAME, manifest)


def models_to_download(manifest: ModelManifest, requested: Sequence[str]) -> list[str]:
    """What `orvane models download` fetches: the models named, else every non-optional one.

    Optional models (large upgrades such as Whisper large-v3-turbo) are fetched only by name.
    """
    return list(requested) or [model.id for model in manifest.models if not model.optional]


def models_to_verify(store: ModelStore, requested: Sequence[str]) -> list[str]:
    """What `orvane models verify` checks: the models named, else the installed ones.

    That is the default set plus any optional model that is installed, so skipping an optional
    download is not a failure.
    """
    if requested:
        return list(requested)
    return [
        model.id
        for model in store.manifest.models
        if not model.optional or store.directory(model.id).exists()
    ]


def _announce(model_id: str, pinned: ModelFile) -> None:
    print(f"{model_id}: downloading {pinned.path} ({pinned.size} bytes)")


def cmd_models_download(args: argparse.Namespace) -> None:
    """Download and verify pinned models (every non-optional one unless ids are given)."""
    from orvane.models.download import download_client, fetch_model
    from orvane.models.errors import ModelSupplyError

    try:
        store = _model_store()
        with download_client() as client:
            for model_id in models_to_download(store.manifest, args.ids):
                fetch_model(store, model_id, client, on_download=partial(_announce, model_id))
                print(f"{model_id}: ok")
    except ModelSupplyError as err:
        print(f"error: {err}", file=sys.stderr)
        raise SystemExit(1) from None


def pin_runtime_models(
    config_dir: Path, *, transport: httpx.BaseTransport | None = None
) -> tuple[str, ...]:
    """Pin the configured models to the digests the runtime reports now; return what changed.

    Raises:
        httpx.HTTPError: The runtime cannot be reached.
        ValueError: The existing pins file is invalid.
    """
    from orvane.cognition.tiers import load_models_config
    from orvane.models.runtime_pins import (
        RUNTIME_PINS_FILENAME,
        configured_models,
        load_runtime_pins,
        pin_models,
        write_runtime_pins,
    )

    config = load_models_config(config_dir / "models.yaml")
    path = config_dir / RUNTIME_PINS_FILENAME
    with egress_gate.client(
        Purpose.LOCAL_MODEL,
        base_url=config.backend.base_url,
        timeout=httpx.Timeout(DEFAULT_HTTP_TIMEOUT),
        transport=transport,
    ) as ollama:
        pins, changes = pin_models(ollama, configured_models(config), load_runtime_pins(path))
    write_runtime_pins(path, pins)
    return changes


def cmd_models_pin(_: argparse.Namespace) -> None:
    """Pin the configured runtime models by digest (U20)."""
    config_dir = Path(os.environ.get("ORVANE_CONFIG", "config"))
    try:
        changes = pin_runtime_models(config_dir)
    except httpx.HTTPError:
        print(
            "Ollama is not running, so nothing could be pinned. Start it and retry.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    for change in changes:
        print(change)


def cmd_cloud_key(args: argparse.Namespace) -> None:
    """Store the cloud model's key in the OS keychain (typed, hidden), or delete it."""
    from orvane.cloud_router.keys import CLOUD_KEY_ENTRY
    from orvane.kernel.keychain import SERVICE_NAME

    if args.delete:
        with suppress(keyring.errors.PasswordDeleteError):
            keyring.delete_password(SERVICE_NAME, CLOUD_KEY_ENTRY)
        print("The cloud key is deleted.")
        return
    if not sys.stdin.isatty():
        print("Type the key in a terminal: it is never read from a pipe.", file=sys.stderr)
        raise SystemExit(1)
    try:
        key = getpass.getpass("Gemini API key (from aistudio.google.com): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nNo key was stored.", file=sys.stderr)
        raise SystemExit(1) from None
    if not key:
        print("No key was stored.", file=sys.stderr)
        raise SystemExit(1)
    keyring.set_password(SERVICE_NAME, CLOUD_KEY_ENTRY, key)
    print("Stored in your keychain. Restart orvane-daemon to use it.")


def cmd_cloud_status(_: argparse.Namespace) -> None:
    """Say whether the cloud is on, what may leave, and whether a key is set."""
    from orvane.cloud_router.keys import CLOUD_KEY_ENTRY
    from orvane.cloud_router.settings import resolve_cloud_settings
    from orvane.kernel.keychain import SERVICE_NAME

    config_dir = Path(os.environ.get("ORVANE_CONFIG", "config"))
    settings = resolve_cloud_settings(config_dir)
    has_key = bool(keyring.get_password(SERVICE_NAME, CLOUD_KEY_ENTRY))
    for line in cloud_status_lines(settings, has_key=has_key):
        print(line)


def cloud_status_lines(settings: CloudSettings, *, has_key: bool) -> tuple[str, ...]:
    """What `orvane cloud status` says: whether the cloud is on, what may leave, key and cap.

    Args:
        settings: This machine's cloud settings (`cloud.local.yaml` or `cloud.yaml`).
        has_key: Whether a cloud key is in the keychain.
    """
    on = f"Cloud: ON ({settings.provider} {settings.model})"
    if not settings.enabled:
        lines = ["Cloud: off. Nothing is sent to a cloud model (config/cloud.yaml)."]
    elif settings.allow_personal:
        lines = [
            f"{on}. Planning, including what you",
            "say, may be sent; Sensitive and Secret data never are.",
        ]
    elif settings.prefer_cloud_for_voice:
        lines = [
            f"{on}, for everything you say (voice-first) and",
            'for typed requests you mark ("ask gemini ...", orvane chat --cloud).',
            "If the cloud fails, it falls back to the local model.",
            "Sensitive and Secret data never leave this computer.",
        ]
    else:
        lines = [
            f"{on}, only for requests you mark",
            '("ask gemini ...", orvane chat --cloud), carrying Public data only.',
        ]
    lines.append(f"Key: {'set' if has_key else 'not set (orvane cloud key)'}.")
    lines.append(f"Daily cap: {settings.daily_request_cap} requests.")
    return tuple(lines)


def cmd_models_verify(args: argparse.Namespace) -> None:
    """Check stored models against their pins (the installed ones unless ids are given)."""
    from orvane.models.errors import ModelSupplyError

    failed = False
    try:
        store = _model_store()
        for model_id in models_to_verify(store, args.ids):
            try:
                store.verify(model_id)
            except ModelSupplyError as err:
                failed = True
                print(f"{model_id}: {err}", file=sys.stderr)
            else:
                print(f"{model_id}: ok")
    except ModelSupplyError as err:
        print(f"error: {err}", file=sys.stderr)
        raise SystemExit(1) from None
    if failed:
        raise SystemExit(1)


def _add_safety_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Stop, panic, resume, the self-audit and Explain-Why."""
    sub.add_parser("stop", help="Stop everything and cancel the Outbox").set_defaults(func=cmd_stop)
    sub.add_parser("panic", help="Stop everything and enter safe mode").set_defaults(func=cmd_panic)
    sub.add_parser("resume", help="Leave safe mode").set_defaults(func=cmd_resume)
    doctor = sub.add_parser("doctor", help="Check this installation")
    doctor.add_argument(
        "--security", action="store_true", help="Run the security self-audit (fails on problems)"
    )
    doctor.add_argument(
        "--benchmark", action="store_true", help="Time the configured model on this machine"
    )
    doctor.add_argument(
        "--apply", action="store_true", help="Write the recommended model to config/models.yaml"
    )
    doctor.set_defaults(func=cmd_doctor)
    why = sub.add_parser("why", help="Explain why an action happened (the latest by default)")
    why.add_argument("action", nargs="?", help="Action id from `orvane undo --list`")
    why.set_defaults(func=cmd_why)


def _add_approval_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """List, approve and decline actions waiting for approval."""
    sub.add_parser("approvals", help="List actions waiting for approval").set_defaults(
        func=cmd_approvals
    )
    approve = sub.add_parser("approve", help="Approve a waiting action (newest by default)")
    approve.add_argument("approval", nargs="?", help="Approval id from `orvane approvals`")
    approve.add_argument("--code", help="The code shown on the Orvane screen (else prompted)")
    approve.set_defaults(func=cmd_approve)
    decline = sub.add_parser("decline", help="Decline a waiting action (newest by default)")
    decline.add_argument("approval", nargs="?", help="Approval id from `orvane approvals`")
    decline.set_defaults(func=cmd_decline)


def main() -> NoReturn:
    """Parse arguments and run the selected subcommand."""
    parser = argparse.ArgumentParser(prog="orvane")
    sub = parser.add_subparsers(dest="command", required=True)
    chat = sub.add_parser("chat", help="Send one utterance to the daemon")
    chat.add_argument("text", nargs="?", help="Utterance text (otherwise stdin)")
    chat.add_argument("--json", action="store_true", help="Print the raw JSON response")
    chat.add_argument(
        "--cloud", action="store_true", help="Ask your cloud model (needs config/cloud.yaml on)"
    )
    chat.set_defaults(func=cmd_chat)
    undo = sub.add_parser("undo", help="Undo the most recent action, or one listed by id")
    undo.add_argument("action", nargs="?", help="Id of an action from `orvane undo --list`")
    undo.add_argument("--list", action="store_true", help="List the actions that can be undone")
    undo.set_defaults(func=cmd_undo)
    _add_safety_commands(sub)
    _add_approval_commands(sub)
    sub.add_parser("health", help="Check daemon health").set_defaults(func=cmd_health)
    verify = sub.add_parser("ledger", help="Ledger maintenance")
    verify_sub = verify.add_subparsers(dest="ledger_cmd", required=True)
    v = verify_sub.add_parser("verify", help="Verify the hash chain")
    v.add_argument("path", type=Path, help="Path to ledger.db")
    v.set_defaults(func=cmd_ledger_verify)
    forget = sub.add_parser("forget", help="Forget a session (crypto-shred)")
    forget.add_argument("session", help="Session id to forget, e.g. ses_abc")
    forget.add_argument("--json", action="store_true", help="Print the raw JSON response")
    forget.set_defaults(func=cmd_forget)
    replay = sub.add_parser("replay", help="Inspect recorded model calls for a session")
    replay.add_argument("session", help="Session id to replay")
    replay.add_argument("--json", action="store_true", help="Print the raw JSON response")
    replay.set_defaults(func=cmd_replay)
    models = sub.add_parser("models", help="Download and verify pinned local models")
    models_sub = models.add_subparsers(dest="models_cmd", required=True)
    download = models_sub.add_parser("download", help="Download models and check their pins")
    download.add_argument("ids", nargs="*", help="Model ids (default: every listed model)")
    download.set_defaults(func=cmd_models_download)
    check = models_sub.add_parser("verify", help="Check stored models against their pins")
    check.add_argument("ids", nargs="*", help="Model ids (default: every listed model)")
    check.set_defaults(func=cmd_models_verify)
    pin = models_sub.add_parser("pin", help="Pin the runtime's models by digest (Ollama)")
    pin.set_defaults(func=cmd_models_pin)
    cloud = sub.add_parser("cloud", help="Your own cloud model (off by default)")
    cloud_sub = cloud.add_subparsers(dest="cloud_cmd", required=True)
    key = cloud_sub.add_parser("key", help="Store or delete the cloud model's key")
    key.add_argument("--delete", action="store_true", help="Delete the stored key")
    key.set_defaults(func=cmd_cloud_key)
    status = cloud_sub.add_parser("status", help="What may leave, and whether a key is set")
    status.set_defaults(func=cmd_cloud_status)
    args = parser.parse_args()
    args.func(args)
    raise SystemExit(0)


if __name__ == "__main__":
    main()
