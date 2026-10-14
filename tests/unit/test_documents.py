"""Strict documents: configuration and manifests mean exactly one thing, or are refused."""

import json
import os
import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from yaml.resolver import Resolver

from orvane.common import documents
from orvane.common.documents import (
    MAX_DEPTH,
    MAX_DOCUMENT_CHARS,
    MAX_EXPANDED_CHARS,
    MAX_NODES,
    DocumentError,
    load_document,
    read_document,
)
from orvane.kernel.canonical import canonical_json

PRIVATE = "hunter2-private-value"


def refused(text: str) -> DocumentError:
    """Load `text`, require a content-free, unchained refusal, and return it."""
    with pytest.raises(DocumentError) as caught:
        load_document(text, source="m.yaml")
    error = caught.value
    assert PRIVATE not in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__
    return error


def nested_lists(depth: int) -> str:
    return "[" * depth + "1" + "]" * depth


# --- What loads ----------------------------------------------------------------------------------


def test_plain_yaml_loads_as_json_values():
    text = (
        "name: files\nrisk: 1\nratio: 0.5\nenabled: true\nnote: null\nempty:\ntools: [open, move]\n"
    )
    assert load_document(text, source="manifest.yaml") == {
        "name": "files",
        "risk": 1,
        "ratio": 0.5,
        "enabled": True,
        "note": None,
        "empty": None,
        "tools": ["open", "move"],
    }


def test_json_is_accepted_with_json_meaning():
    text = '{"risk": 2, "tags": ["a"], "big": 1e3, "neg": -0.5, "exp": 2E-2, "off": false}'
    assert load_document(text, source="m.json") == {
        "risk": 2,
        "tags": ["a"],
        "big": 1000.0,
        "neg": -0.5,
        "exp": 0.02,
        "off": False,
    }


@pytest.mark.parametrize(
    "text",
    ["30m", "127.0.0.1", "1.2.3", "v1", "yes-please", "http://127.0.0.1:11434", "qwen3:4b-q4_K_M"],
)
def test_plain_text_that_no_yaml_version_types_stays_text(text):
    assert load_document(f"value: {text}\n", source="m.yaml") == {"value": text}


def test_quoting_makes_any_value_text():
    text = "a: 'yes'\nb: \"0755\"\nc: '2026-10-14'\n'<<': 1\n'true': x\n"
    assert load_document(text, source="m.yaml") == {
        "a": "yes",
        "b": "0755",
        "c": "2026-10-14",
        "<<": 1,
        "true": "x",
    }


def test_escaped_surrogate_pairs_load_as_one_character_like_json():
    assert load_document('{"a": "\\ud83d\\ude00 ok"}', source="m.json") == {"a": "\U0001f600 ok"}


@pytest.mark.parametrize("escaped", ["\\ud800", "\\ude00", "\\ude00\\ud83d"])
def test_lone_surrogates_are_refused(escaped):
    error = refused(f'{{"a": "{PRIVATE}{escaped}"}}')
    assert str(error) == "m.yaml: line 1: text is not valid Unicode"


@pytest.mark.parametrize("character", ["\x85", "\u2028", "\u2029"])
def test_characters_only_yaml_reads_as_line_breaks_are_refused(character):
    error = refused(f'{{"a": "x {character} y"}}')
    assert str(error) == "m.yaml: contains a character YAML reads as a line break"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{}", {}),
        ("a: {}\n", {"a": {}}),
        ("a:\n  {}\n", {"a": {}}),
        ("a: &e {}\nb: *e\n", {"a": {}, "b": {}}),
        ('{"a": {}, "b": []}', {"a": {}, "b": []}),
    ],
)
def test_empty_mappings_load(text, expected):
    assert load_document(text, source="m.yaml") == expected


def test_anchors_and_aliases_expand_into_independent_copies():
    loaded = load_document("base: &m {model: x}\nrouter: *m\ndeep: *m\n", source="models.yaml")
    assert loaded == {"base": {"model": "x"}, "router": {"model": "x"}, "deep": {"model": "x"}}
    assert isinstance(loaded, dict)
    assert loaded["router"] is not loaded["deep"]


@pytest.mark.parametrize("value", [(1 << 63) - 1, -(1 << 63)])
def test_64_bit_integers_load(value):
    assert load_document(f"num: {value}\n", source="m.yaml") == {"num": value}


def test_tiny_floats_underflow_to_zero_like_json():
    assert load_document("f: 1e-999\n", source="m.yaml") == {"f": 0.0}


# --- Keys ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("risk: 3\nrisk: 0\n", 2),
        ("tools:\n  - name: send\n    risk: 2\n    risk: 0\n", 4),
        ('{"risk": 3, "risk": 0}', 1),
        ("risk: 3\n'risk': 0\n", 2),
        ("k: &k risk\n*k : 1\nrisk: 2\n", 3),
        ("k: &k risk\nrisk: 2\n\n\n*k : 1\n", 5),
    ],
)
def test_duplicate_keys_are_refused_at_their_line(text, line):
    with pytest.raises(DocumentError, match=rf"^m\.yaml: line {line}: duplicate key$"):
        load_document(text, source="m.yaml")


@pytest.mark.parametrize(
    "text", ["1: one\n", "[a]: one\n", "? {a: 1}\n: one\n", "null: x\n", "true: x\n", "~: x\n"]
)
def test_keys_must_be_text(text):
    assert "keys must be text" in str(refused(text))


def test_aliased_keys_are_reported_where_they_are_used():
    assert str(refused("k: &k [1]\n\n\n*k : 1\n")) == "m.yaml: line 4: keys must be text"


def test_merge_keys_are_refused_because_they_override_silently():
    error = refused("base: &b {risk: 3}\ntool:\n  <<: *b\n  risk: 0\n")
    assert str(error) == "m.yaml: line 3: plain value is not text in some YAML versions; quote it"


# --- Values whose meaning depends on the reader ---------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "yes",
        "no",
        "y",
        "N",
        "on",
        "off",
        "NO",
        "True",
        "FALSE",
        "Null",
        "NULL",
        "0755",
        "010",
        "0x1F",
        "0o17",
        "0b101",
        "1_000",
        "1:30",
        "+1",
        ".5",
        "1.",
        "+1e3",
        ".nan",
        ".NaN",
        "-.inf",
        ".Inf",
        "2026-10-14",
        "2026-10-14T10:00:00Z",
        "=",
    ],
)
def test_plain_values_some_yaml_version_types_are_refused(value):
    error = refused(f"key: {value}\n")
    assert str(error) == "m.yaml: line 1: plain value is not text in some YAML versions; quote it"


def test_resolvers_registered_elsewhere_do_not_change_typing(monkeypatch):
    widened = {first: list(rules) for first, rules in Resolver.yaml_implicit_resolvers.items()}
    widened.setdefault("o", []).append(("tag:yaml.org,2002:bool", re.compile("^orvane$")))
    monkeypatch.setattr(Resolver, "yaml_implicit_resolvers", widened)
    assert load_document("name: orvane\n", source="m.yaml") == {"name": "orvane"}


def test_ambiguous_plain_keys_are_refused_too():
    assert "quote it" in str(refused("on: push\n"))


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("num: 9223372036854775808\n", "integer out of the 64-bit range"),
        ("num: -9223372036854775809\n", "integer out of the 64-bit range"),
        ("num: " + "9" * 5000 + "\n", "integer out of the 64-bit range"),
        ("f: 1e999\n", "number out of range"),
        ("f: -1e999\n", "number out of range"),
    ],
)
def test_numbers_beyond_their_range_are_refused(text, problem):
    assert str(refused(text)) == f"m.yaml: line 1: {problem}"


# --- Tags ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        f"key: !!python/object/apply:os.system ['{PRIVATE}']\n",
        f"key: !custom {PRIVATE}\n",
        f"key: !!int {PRIVATE}\n",
        f"key: !!float {PRIVATE}\n",
        f"key: !!bool {PRIVATE}\n",
        f"key: !!timestamp {PRIVATE}\n",
        f"key: !!null {PRIVATE}\n",
        f"key: !!binary {PRIVATE}\n",
        "key: !!str 12\n",
        "key: ! 12\n",
        "key: ! [a]\n",
        "key: !!set {a}\n",
        "key: !!omap [a: 1]\n",
        "key: !!map {a: 1}\n",
        "? !!str a\n: 1\n",
        "key: &x !!int 3\n",
        f"%TAG !e! tag:example.com,2000:\n---\nkey: !e!thing {PRIVATE}\n",
    ],
)
def test_explicit_tags_are_refused_without_quoting_content(text):
    assert "explicit tags are not allowed" in str(refused(text))


# --- Malformed input -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        f"key: [{PRIVATE}\n",
        f"a: 1\n---\nb: {PRIVATE}\n",
        f"key: '{PRIVATE}\n",
        f"key: *{PRIVATE}\n",
        f"key:\n\t- {PRIVATE}\n",
    ],
)
def test_malformed_documents_are_refused_at_their_line(text):
    assert "malformed or unsupported YAML" in str(refused(text))


def test_characters_yaml_forbids_are_refused():
    assert str(refused(f"key: {PRIVATE}\x07\n")) == "m.yaml: malformed or unsupported YAML"


@pytest.mark.parametrize("text", ["", "# only a comment\n", "---\n", "~\n", "null\n"])
def test_empty_documents_are_refused(text):
    assert str(refused(text)) == "m.yaml: empty document"


# --- Size and shape bounds -----------------------------------------------------------------------


def test_oversized_documents_are_refused_before_parsing():
    assert "larger than" in str(refused("a: " + "x" * MAX_DOCUMENT_CHARS))


def test_nesting_up_to_the_limit_loads():
    loaded = load_document(nested_lists(MAX_DEPTH), source="m.yaml")
    for _ in range(MAX_DEPTH):
        assert isinstance(loaded, list)
        (loaded,) = loaded
    assert loaded == 1


@pytest.mark.parametrize(
    "text",
    [
        nested_lists(MAX_DEPTH + 1),
        nested_lists(5000),
        "- " * 5000 + "1\n",
    ],
    ids=["one-too-deep", "deep-flow", "deep-block"],
)
def test_deep_nesting_is_refused_without_exhausting_the_stack(text):
    assert str(refused(text)).endswith(f"nests deeper than {MAX_DEPTH} levels")


def test_aliases_cannot_nest_values_past_the_limit():
    inner = nested_lists(MAX_DEPTH - 2)
    load_document(f"a: &a {inner}\nb: [*a]\n", source="m.yaml")
    assert "nests deeper" in str(refused(f"a: &a {inner}\nb: [[*a]]\n"))


def test_documents_with_too_many_values_stop_while_composing():
    text = "[" + "1," * MAX_NODES + "1]"
    assert len(text) <= MAX_DOCUMENT_CHARS
    assert str(refused(text)) == f"m.yaml: holds more than {MAX_NODES} values"


def test_alias_bombs_are_refused():
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]" for i in range(1, 9)]
    assert str(refused("\n".join(lines) + "\n")) == (
        f"m.yaml: expands to more than {MAX_NODES} values"
    )


def test_aliases_of_long_text_are_refused():
    long_text = "x" * (MAX_DOCUMENT_CHARS // 2)
    text = f"s: &s {long_text}\na: [{', '.join(['*s'] * 10)}]\n"
    assert len(text) <= MAX_DOCUMENT_CHARS
    assert str(refused(text)) == f"m.yaml: expands to more than {MAX_EXPANDED_CHARS} characters"


@pytest.mark.parametrize("text", ["a: &a [*a]\n", "a: &a {b: *a}\n", "a: &a [[1, *a]]\n"])
def test_values_containing_themselves_are_refused(text):
    assert "an alias refers to a value that contains it" in str(refused(text))


@settings(max_examples=500, deadline=None)
@given(
    st.text(alphabet=st.sampled_from(list("{}[]:,-?&*!|>'\"#%@`~ \n\tab01.eyn<=\\\u2028")))
    | st.text()
)
def test_any_text_loads_as_json_or_is_refused_with_a_document_error(text):
    try:
        loaded = load_document(text, source="m.yaml")
    except DocumentError as error:
        assert error.__cause__ is None
        assert error.__context__ is None or error.__suppress_context__
    else:
        assert json.loads(canonical_json(loaded)) == loaded


@pytest.mark.parametrize("character", ["\x7f", "\x9f", "\ufffe", "\uffff"])
def test_characters_yaml_forbids_are_refused_even_inside_json_strings(character):
    assert "malformed or unsupported YAML" in str(refused(f'{{"a": "{PRIVATE}{character}"}}'))


# --- Files ---------------------------------------------------------------------------------------


def test_documents_are_read_from_files(tmp_path):
    path = tmp_path / "models.yaml"
    path.write_text("tiers: {router: {temperature: 0.0}}\n", encoding="utf-8")
    assert read_document(path) == {"tiers": {"router": {"temperature": 0.0}}}


def test_unreadable_files_are_reported_by_name(tmp_path):
    with pytest.raises(DocumentError, match=r"^missing\.yaml: cannot be read$"):
        read_document(tmp_path / "missing.yaml")


def test_files_that_are_not_utf8_are_refused(tmp_path):
    path = tmp_path / "latin.yaml"
    path.write_bytes(b"name: caf\xe9\n")
    with pytest.raises(DocumentError, match=r"^latin\.yaml: not UTF-8 text$"):
        read_document(path)


def test_oversized_files_are_refused_without_reading_them_whole(tmp_path):
    path = tmp_path / "huge.yaml"
    with path.open("wb") as file:
        file.truncate(64 * MAX_DOCUMENT_CHARS)
    with pytest.raises(DocumentError, match=r"^huge\.yaml: larger than"):
        read_document(path)


def test_directories_are_refused(tmp_path):
    with pytest.raises(DocumentError, match=r"not a regular file$"):
        read_document(tmp_path)


def test_fifos_are_refused_without_blocking(tmp_path):
    path = tmp_path / "pipe.yaml"
    os.mkfifo(path)
    with pytest.raises(DocumentError, match=r"^pipe\.yaml: not a regular file$"):
        read_document(path)


def test_read_failures_are_reported_by_name(tmp_path, monkeypatch):
    path = tmp_path / "flaky.yaml"
    path.write_text("a: 1\n", encoding="utf-8")

    def failing_read(fd: int, size: int) -> bytes:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(documents.os, "read", failing_read)
    with pytest.raises(DocumentError, match=r"^flaky\.yaml: cannot be read$") as caught:
        read_document(path)
    assert caught.value.__suppress_context__
