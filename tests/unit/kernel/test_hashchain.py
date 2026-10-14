from dataclasses import replace

import pytest

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import ChainBreak, LedgerTamperedError
from orvane.kernel.events import EventId, KeyId, SealedEvent, SessionId
from orvane.kernel.hashchain import GENESIS_HASH, ChainVerifier, link


def sealed(n: int, **overrides) -> SealedEvent:
    fields = {
        "id": EventId(f"evt_{n:032x}"),
        "ts_us": 1_760_000_000_000_000 + n,
        "session": SessionId("ses_1"),
        "actor": "user",
        "type": "chat.message",
        "data_class": DataClass.PERSONAL,
        "key_id": KeyId(f"key_{1:032x}"),
        "payload_ct": f"ciphertext-{n}".encode(),
        "undo_ct": None,
        "meta": {"n": n},
        "caused_by": None,
        "taint": (),
    }
    fields.update(overrides)
    return SealedEvent(**fields)


def build_chain(length: int):
    records, prev = [], GENESIS_HASH
    for seq in range(1, length + 1):
        record = link(seq, sealed(seq), prev)
        records.append(record)
        prev = record.hash
    return records


def verify(records):
    verifier = ChainVerifier()
    for record in records:
        verifier.check(record)
    return verifier.report()


def test_intact_chain_verifies():
    records = build_chain(5)

    report = verify(records)

    assert report.events_checked == 5
    assert report.head_hash == records[-1].hash


def test_empty_chain_verifies_with_genesis_head():
    report = verify([])

    assert report.events_checked == 0
    assert report.head_hash == GENESIS_HASH


def test_hash_is_deterministic_hex_sha256():
    first = link(1, sealed(1), GENESIS_HASH)
    second = link(1, sealed(1), GENESIS_HASH)

    assert first.hash == second.hash
    assert len(first.hash) == 64
    int(first.hash, 16)


@pytest.mark.parametrize(
    "tamper",
    [
        {"payload_ct": b"edited"},
        {"undo_ct": b"injected"},
        {"meta": {"n": 999}},
        {"type": "action.executed"},
        {"actor": "system"},
        {"data_class": DataClass.PUBLIC},
        {"taint": ("untrusted:web",)},
        {"ts_us": 1},
        {"caused_by": EventId(f"evt_{7:032x}")},
        {"key_id": KeyId(f"key_{2:032x}")},
        {"session": SessionId("ses_2")},
    ],
)
def test_any_edit_to_a_hashed_field_is_detected(tamper):
    records = build_chain(3)
    records[1] = replace(records[1], event=replace(records[1].event, **tamper))

    with pytest.raises(LedgerTamperedError) as caught:
        verify(records)

    assert caught.value.seq == 2
    assert caught.value.reason is ChainBreak.HASH_MISMATCH


def test_rehashed_edit_breaks_the_next_link():
    records = build_chain(3)
    records[1] = link(2, replace(records[1].event, payload_ct=b"edited"), records[0].hash)

    with pytest.raises(LedgerTamperedError) as caught:
        verify(records)

    assert caught.value.seq == 3
    assert caught.value.reason is ChainBreak.PREV_HASH_MISMATCH


def test_missing_event_is_a_sequence_gap():
    records = build_chain(4)
    del records[1]

    with pytest.raises(LedgerTamperedError) as caught:
        verify(records)

    assert caught.value.seq == 3
    assert caught.value.reason is ChainBreak.SEQUENCE_GAP


def test_reordered_events_are_detected():
    records = build_chain(3)
    records[1], records[2] = records[2], records[1]

    with pytest.raises(LedgerTamperedError) as caught:
        verify(records)

    assert caught.value.reason is ChainBreak.SEQUENCE_GAP


def test_dropping_the_first_event_and_renumbering_the_rest_is_detected():
    records = build_chain(2)
    forged = replace(records[1], seq=1, prev_hash=GENESIS_HASH)

    with pytest.raises(LedgerTamperedError) as caught:
        verify([forged])

    assert caught.value.seq == 1
    assert caught.value.reason is ChainBreak.HASH_MISMATCH


def test_tampered_error_message_names_position_not_content():
    records = build_chain(2)
    records[0] = replace(records[0], event=replace(records[0].event, payload_ct=b"secret-ish"))

    with pytest.raises(LedgerTamperedError) as caught:
        verify(records)

    assert "secret-ish" not in str(caught.value)
    assert "1" in str(caught.value)
