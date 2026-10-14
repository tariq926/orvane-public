import pytest
from assertions import assert_unchained
from hypothesis import given
from hypothesis import strategies as st

from orvane.kernel.canonical import canonical_json, decode_json

PRIVATE = "hunter2-private-value"

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(),
    lambda children: st.lists(children) | st.dictionaries(st.text(), children),
    max_leaves=20,
)


def test_key_order_does_not_change_the_encoding():
    assert canonical_json({"b": 1, "a": 2}) == canonical_json({"a": 2, "b": 1})


def test_encoding_is_compact_utf8():
    assert canonical_json({"name": "Zoë", "n": [1, 2]}) == '{"n":[1,2],"name":"Zoë"}'.encode()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_floats_are_rejected(value):
    with pytest.raises(ValueError, match="finite"):
        canonical_json({"x": value})


def test_lone_surrogates_are_rejected():
    with pytest.raises(ValueError, match="UTF-8"):
        canonical_json("\ud800")


@pytest.mark.parametrize(
    "value", [PRIVATE + "\ud800", {"x": float("nan"), "secret": PRIVATE}], ids=["surrogate", "nan"]
)
def test_encoding_errors_do_not_carry_the_value(value):
    with pytest.raises(ValueError) as caught:
        canonical_json(value)
    assert_unchained(caught.value, PRIVATE)


def test_circular_values_are_rejected_for_what_they_are():
    value: list[object] = []
    value.append(value)
    with pytest.raises(ValueError, match="must not contain themselves"):
        canonical_json(value)


def test_non_json_types_are_rejected():
    with pytest.raises(TypeError):
        canonical_json({"when": object()})


def test_invalid_json_bytes_are_rejected_on_decode():
    with pytest.raises(ValueError, match="JSON"):
        decode_json(b"\xff")


@pytest.mark.parametrize(
    "data",
    [PRIVATE.encode() + b"\xff", b'{"secret": "' + PRIVATE.encode() + b'"'],
    ids=["utf8", "json"],
)
def test_decoding_errors_do_not_carry_the_data(data):
    with pytest.raises(ValueError, match="not valid JSON") as caught:
        decode_json(data)
    assert_unchained(caught.value, PRIVATE)


@given(json_values)
def test_encoding_round_trips(value):
    assert decode_json(canonical_json(value)) == value


@given(json_values)
def test_encoding_is_stable_across_round_trips(value):
    encoded = canonical_json(value)

    assert canonical_json(decode_json(encoded)) == encoded
