import pytest
from assertions import assert_unchained

from orvane.kernel.crypto import KEY_BYTES, Purpose, SecretKey, associated_data, seal, unseal
from orvane.kernel.errors import AuthenticationFailedError

AD = associated_data(Purpose.EVENT_PAYLOAD, "evt_1", "key_1")


def test_sealed_data_opens_with_the_same_key_and_associated_data():
    key = SecretKey.generate()

    assert unseal(key, seal(key, b"hello", AD), AD) == b"hello"


def test_sealing_twice_produces_different_ciphertexts():
    key = SecretKey.generate()

    assert seal(key, b"hello", AD) != seal(key, b"hello", AD)


def test_ciphertext_does_not_contain_the_plaintext():
    key = SecretKey.generate()

    assert b"my bank pin" not in seal(key, b"my bank pin", AD)


def test_wrong_key_fails_authentication():
    sealed = seal(SecretKey.generate(), b"hello", AD)

    with pytest.raises(AuthenticationFailedError):
        unseal(SecretKey.generate(), sealed, AD)


@pytest.mark.parametrize(
    "other",
    [
        associated_data(Purpose.EVENT_PAYLOAD, "evt_2", "key_1"),
        associated_data(Purpose.EVENT_PAYLOAD, "evt_1", "key_2"),
        associated_data(Purpose.EVENT_UNDO, "evt_1", "key_1"),
    ],
)
def test_ciphertext_cannot_be_moved_to_another_context(other):
    key = SecretKey.generate()

    with pytest.raises(AuthenticationFailedError):
        unseal(key, seal(key, b"hello", AD), other)


def test_flipped_bit_fails_authentication():
    key = SecretKey.generate()
    sealed = bytearray(seal(key, b"hello", AD))
    sealed[-1] ^= 0x01

    with pytest.raises(AuthenticationFailedError):
        unseal(key, bytes(sealed), AD)


def test_truncated_ciphertext_fails_authentication():
    key = SecretKey.generate()

    with pytest.raises(AuthenticationFailedError):
        unseal(key, b"short", AD)


def test_associated_data_parts_cannot_be_shifted():
    assert associated_data(Purpose.EVENT_PAYLOAD, "ab", "c") != associated_data(
        Purpose.EVENT_PAYLOAD, "a", "bc"
    )


def test_keys_must_be_256_bits():
    with pytest.raises(ValueError, match="32 bytes"):
        SecretKey(b"too short")
    assert len(SecretKey.generate().material) == KEY_BYTES


def test_key_material_never_appears_in_repr_or_str():
    key = SecretKey.generate()

    assert key.material.hex() not in repr(key)
    assert str(key.material) not in str(key)
    assert "redacted" in repr(key)


def test_key_text_encoding_round_trips():
    key = SecretKey.generate()

    assert SecretKey.from_text(key.to_text()) == key


@pytest.mark.parametrize("text", ["not base64!", "", "c2hvcnQ="])
def test_malformed_key_text_is_rejected(text):
    with pytest.raises(ValueError, match="key"):
        SecretKey.from_text(text)


@pytest.mark.parametrize("damage", ["é", "!"], ids=["not-ascii", "not-base64"])
def test_malformed_key_text_errors_do_not_carry_the_key(damage):
    text = SecretKey.generate().to_text()
    with pytest.raises(ValueError, match="key") as caught:
        SecretKey.from_text(text[:-4] + damage + text[-3:])
    assert_unchained(caught.value, text[:-4])
