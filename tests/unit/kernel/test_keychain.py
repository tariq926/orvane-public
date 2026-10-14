import pytest
from fakes import FailingPasswordStore, ForgetfulPasswordStore, InMemoryPasswordStore
from keyring.errors import KeyringLocked, NoKeyringError

from orvane.kernel.crypto import SecretKey
from orvane.kernel.errors import KeychainUnavailableError, MasterKeyCorruptError
from orvane.kernel.keychain import MASTER_KEY_ENTRY, SERVICE_NAME, KeyringMasterKeySource


def test_first_load_creates_and_stores_a_key():
    store = InMemoryPasswordStore()

    key = KeyringMasterKeySource(store).load_or_create()

    assert SecretKey.from_text(store.entries[(SERVICE_NAME, MASTER_KEY_ENTRY)]) == key


def test_later_loads_return_the_same_key():
    store = InMemoryPasswordStore()

    first = KeyringMasterKeySource(store).load_or_create()
    second = KeyringMasterKeySource(store).load_or_create()

    assert first == second


def test_entry_name_is_versioned():
    assert MASTER_KEY_ENTRY == "ledger-master-key.v1"
    assert SERVICE_NAME == "orvane"


def test_corrupt_entry_is_reported_and_never_overwritten():
    store = InMemoryPasswordStore({(SERVICE_NAME, MASTER_KEY_ENTRY): "garbage"})

    with pytest.raises(MasterKeyCorruptError):
        KeyringMasterKeySource(store).load_or_create()

    assert store.entries[(SERVICE_NAME, MASTER_KEY_ENTRY)] == "garbage"


def test_backend_that_drops_writes_is_detected():
    with pytest.raises(KeychainUnavailableError):
        KeyringMasterKeySource(ForgetfulPasswordStore()).load_or_create()


@pytest.mark.parametrize("error", [NoKeyringError("none"), KeyringLocked("locked")])
def test_keyring_failures_become_keychain_unavailable(error):
    with pytest.raises(KeychainUnavailableError) as caught:
        KeyringMasterKeySource(FailingPasswordStore(error)).load_or_create()

    assert caught.value.__cause__ is error
