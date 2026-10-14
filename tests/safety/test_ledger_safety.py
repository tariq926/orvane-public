"""Ledger safety tests: each proves an unsafe path is blocked (AGENTS.md invariants 4 and 6)."""

import os
import sqlite3
import stat
from datetime import timedelta

import pytest

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import LedgerError, ReservedEventTypeError, SecretDataRefusedError
from orvane.kernel.events import NewEvent, SessionId, SubjectId

PLAINTEXT = "correct horse battery staple"


def private_event(**overrides) -> NewEvent:
    fields = {
        "session": "ses_1",
        "actor": "user",
        "type": "chat.message",
        "data_class": DataClass.SENSITIVE,
        "payload": {"text": PLAINTEXT},
        "undo": {"restore": PLAINTEXT},
    }
    fields.update(overrides)
    return NewEvent(**fields)


def database_bytes(ledger_path) -> bytes:
    files = [ledger_path, ledger_path.with_name(ledger_path.name + "-wal")]
    return b"".join(path.read_bytes() for path in files if path.exists())


@pytest.mark.parametrize(
    "statement",
    ["UPDATE events SET type = 'forged' WHERE seq = 1", "DELETE FROM events WHERE seq = 1"],
)
def test_database_rejects_updates_and_deletes_of_events(ledger, ledger_path, statement):
    ledger.append(private_event())
    raw = sqlite3.connect(ledger_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw.execute(statement)
    finally:
        raw.close()


def test_plaintext_never_reaches_the_disk(ledger, ledger_path):
    ledger.append(private_event())

    assert PLAINTEXT.encode() not in database_bytes(ledger_path)


def wrapped_key(ledger_path, key_id) -> bytes:
    raw = sqlite3.connect(ledger_path)
    try:
        (blob,) = raw.execute(
            "SELECT wrapped FROM subject_keys WHERE key_id = ?", (key_id,)
        ).fetchone()
    finally:
        raw.close()
    return blob


def test_no_key_material_remains_on_disk_after_forgetting(ledger, ledger_path, master_keys):
    record = ledger.append(private_event())
    blob = wrapped_key(ledger_path, record.event.key_id)

    ledger.forget_subject(SubjectId("ses_1"), session=SessionId("ses_1"), actor="user")

    on_disk = database_bytes(ledger_path)
    assert blob not in on_disk
    assert master_keys.key.material not in on_disk


def test_no_key_material_remains_on_disk_after_retention_at_open(open_ledger, ledger_path, clock):
    first = open_ledger()
    record = first.append(private_event())
    first.close()
    blob = wrapped_key(ledger_path, record.event.key_id)
    clock.advance(timedelta(days=8))

    open_ledger()

    assert blob not in database_bytes(ledger_path)


def test_secret_data_never_enters_the_ledger(ledger, ledger_path):
    with pytest.raises(SecretDataRefusedError):
        ledger.append(private_event(data_class=DataClass.SECRET))

    assert PLAINTEXT.encode() not in database_bytes(ledger_path)


def test_redaction_records_cannot_be_forged_by_callers(ledger):
    with pytest.raises(ReservedEventTypeError):
        ledger.append(private_event(type="redaction"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_database_file_is_private_to_the_user(ledger, ledger_path):
    assert stat.S_IMODE(ledger_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(ledger_path.parent.stat().st_mode) == 0o700


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_loose_permissions_on_an_existing_file_are_tightened(open_ledger, ledger_path):
    open_ledger().close()
    ledger_path.chmod(0o644)

    open_ledger()

    assert stat.S_IMODE(ledger_path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_a_loose_existing_directory_is_made_private(open_ledger, ledger_path):
    ledger_path.parent.mkdir()
    ledger_path.parent.chmod(0o777)

    open_ledger()

    assert stat.S_IMODE(ledger_path.parent.stat().st_mode) == 0o700


@pytest.mark.skipif(os.name != "posix", reason="hard links")
def test_a_hard_linked_database_is_refused(open_ledger, ledger_path, tmp_path):
    open_ledger().close()
    os.link(ledger_path, tmp_path / "copy-elsewhere.db")

    with pytest.raises(LedgerError, match="hard-linked"):
        open_ledger()


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_a_planted_sqlite_side_file_is_refused(open_ledger, ledger_path, tmp_path, suffix):
    ledger_path.parent.mkdir(mode=0o700)
    (tmp_path / "attacker-controlled").touch()
    ledger_path.with_name(ledger_path.name + suffix).symlink_to(tmp_path / "attacker-controlled")

    with pytest.raises(LedgerError, match="regular files"):
        open_ledger()


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_symlinked_directory_is_refused(open_ledger, ledger_path, tmp_path):
    real = tmp_path / "real-dir"
    real.mkdir()
    ledger_path.parent.symlink_to(real)

    with pytest.raises(LedgerError, match="symlink"):
        open_ledger()


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_symlinked_database_path_is_refused(open_ledger, ledger_path, tmp_path):
    target = tmp_path / "elsewhere.db"
    target.touch()
    ledger_path.parent.mkdir(parents=True)
    ledger_path.symlink_to(target)

    with pytest.raises(LedgerError, match="symlink"):
        open_ledger()


def test_errors_never_echo_payload_content(ledger):
    with pytest.raises(LedgerError) as caught:
        ledger.append(private_event(payload={"text": PLAINTEXT, "bad": float("nan")}))

    assert PLAINTEXT not in str(caught.value)
