"""Entry point for the `orvane` CLI."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Final, NoReturn

import httpx
import keyring

from orvane_daemon.auth import load_or_create_client_token

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8741
DEFAULT_HTTP_TIMEOUT: Final = 30.0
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
        with httpx.Client(base_url=_base_url(), timeout=timeout) as client:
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
    data = _post("/v1/utterance", {"text": text}, timeout=_chat_timeout())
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
    else:
        print(json.dumps(data, allow_nan=False))


def cmd_undo(_: argparse.Namespace) -> None:
    """Undo the last R0 action."""
    data = _post("/v1/undo", {})
    print(json.dumps(data, allow_nan=False))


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


def main() -> NoReturn:
    """Parse arguments and run the selected subcommand."""
    parser = argparse.ArgumentParser(prog="orvane")
    sub = parser.add_subparsers(dest="command", required=True)
    chat = sub.add_parser("chat", help="Send one utterance to the daemon")
    chat.add_argument("text", nargs="?", help="Utterance text (otherwise stdin)")
    chat.add_argument("--json", action="store_true", help="Print the raw JSON response")
    chat.set_defaults(func=cmd_chat)
    sub.add_parser("undo", help="Undo the last R0 action").set_defaults(func=cmd_undo)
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
    args = parser.parse_args()
    args.func(args)
    raise SystemExit(0)


if __name__ == "__main__":
    main()
