"""Strict documents: configuration and manifests mean exactly one thing, or are refused."""

import pytest

from orvane.common.documents import (
    MAX_DEPTH,
    MAX_DOCUMENT_CHARS,
    MAX_NODES,
    DocumentError,
    load_document,
    read_document,
)

PRIVATE = "hunter2-private-value"


def test_plain_yaml_loads_as_json_values():
    text = "name: files\nrisk: 1\nratio: 0.5\nenabled: true\nnote: null\ntools: [open, move]\n"
    assert load_document(text, source="manifest.yaml") == {
        "name": "files",
        "risk": 1,
        "ratio": 0.5,
        "enabled": True,
        "note": None,
        "tools": ["open", "move"],
    }


def test_json_is_accepted_as_yaml():
    loaded = load_document('{"risk": 2, "tags": ["a"]}', source="m.json")
    assert loaded == {"risk": 2, "tags": ["a"]}


def test_anchors_and_aliases_expand_into_independent_copies():
    loaded = load_document("base: &m {model: x}\nrouter: *m\ndeep: *m\n", source="models.yaml")
    assert loaded == {"base": {"model": "x"}, "router": {"model": "x"}, "deep": {"model": "x"}}
    assert isinstance(loaded, dict)
    assert loaded["router"] is not loaded["deep"]


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("risk: 3\nrisk: 0\n", 2),
        ("tools:\n  - name: send\n    risk: 2\n    risk: 0\n", 4),
        ('{"risk": 3, "risk": 0}', 1),
        ("risk: 3\n'risk': 0\n", 2),
    ],
)
def test_duplicate_keys_are_refused_at_their_line(text, line):
    with pytest.raises(DocumentError, match=rf"m\.yaml: line {line}: duplicate key"):
        load_document(text, source="m.yaml")


def test_merge_keys_are_refused_because_they_override_silently():
    with pytest.raises(DocumentError, match="merge key"):
        load_document("base: &b {risk: 3}\ntool:\n  <<: *b\n  risk: 0\n", source="m.yaml")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("1: one\n", "keys must be text"),
        ("[a]: one\n", "keys must be text"),
        ("? {a: 1}\n: one\n", "keys must be text"),
        ("day: 2026-10-14\n", "not a plain JSON value"),
        ("blob: !!binary aGk=\n", "not a plain JSON value"),
        ("s: !!set {a}\n", "not a plain JSON value"),
        ("o: !!omap [a: 1]\n", "not a plain JSON value"),
        ("n: .nan\n", "not a plain JSON value"),
        ("n: -.inf\n", "not a plain JSON value"),
    ],
)
def test_values_that_are_not_plain_json_are_refused(text, problem):
    with pytest.raises(DocumentError, match=problem):
        load_document(text, source="m.yaml")


@pytest.mark.parametrize(
    "text",
    [
        f"key: !!python/object/apply:os.system ['{PRIVATE}']\n",
        f"key: !custom {PRIVATE}\n",
        f"key: [{PRIVATE}\n",
        f"a: 1\n---\nb: {PRIVATE}\n",
        f"key: '{PRIVATE}\n",
        f"key: {PRIVATE}\x07\n",
    ],
)
def test_malformed_or_unsafe_documents_are_refused_without_quoting_them(text):
    with pytest.raises(DocumentError) as caught:
        load_document(text, source="m.yaml")
    assert PRIVATE not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("text", ["", "# only a comment\n", "---\n"])
def test_empty_documents_are_refused(text):
    with pytest.raises(DocumentError, match="empty"):
        load_document(text, source="m.yaml")


def test_oversized_documents_are_refused_before_parsing():
    with pytest.raises(DocumentError, match="larger than"):
        load_document("a: " + "x" * MAX_DOCUMENT_CHARS, source="m.yaml")


def test_deep_nesting_is_refused():
    with pytest.raises(DocumentError, match="nested deeper"):
        load_document("[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1), source="m.yaml")


def test_alias_bombs_are_refused():
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]" for i in range(1, 9)]
    with pytest.raises(DocumentError, match=f"more than {MAX_NODES} values"):
        load_document("\n".join(lines) + "\n", source="m.yaml")


def test_recursive_aliases_are_refused():
    with pytest.raises(DocumentError):
        load_document("a: &a [*a]\n", source="m.yaml")


def test_documents_are_read_from_files(tmp_path):
    path = tmp_path / "models.yaml"
    path.write_text("tiers: {router: {temperature: 0.0}}\n", encoding="utf-8")
    assert read_document(path) == {"tiers": {"router": {"temperature": 0.0}}}


def test_control_characters_are_refused_as_yaml_errors():
    with pytest.raises(DocumentError, match=r"^m\.yaml: malformed or unsupported YAML$"):
        load_document("key: \x07", source="m.yaml")


def test_unreadable_files_are_reported_by_name(tmp_path):
    with pytest.raises(DocumentError, match=r"missing\.yaml: cannot be read"):
        read_document(tmp_path / "missing.yaml")


def test_files_that_are_not_utf8_are_refused(tmp_path):
    path = tmp_path / "latin.yaml"
    path.write_bytes(b"name: caf\xe9\n")
    with pytest.raises(DocumentError, match="not UTF-8"):
        read_document(path)
