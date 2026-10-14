"""Tier configuration: the shipped file loads, and anything off-machine or ambiguous is refused."""

from pathlib import Path

import pytest

from orvane.cognition.errors import ModelConfigError, TierDisabledError
from orvane.cognition.tiers import DisabledTier, Tier, TierSettings, load_models_config

SHIPPED = Path(__file__).parents[3] / "config" / "models.yaml"
MODEL = "qwen3:4b-instruct"

TIERS = """\
tiers:
  router: {model: *m, temperature: 0.0, num_ctx: 4096}
  reasoner: {model: *m, temperature: 0.3, num_ctx: 16384}
  deep: {model: *m, temperature: 0.4, num_ctx: 32768}
  quarantine: {model: *m, temperature: 0, num_ctx: 16384}
  vision: {model: null}
"""


def config_text(
    *,
    base_url="http://127.0.0.1:11434",
    keep_alive="30m",
    trusted_users="[ollama]",
    tiers=TIERS,
) -> str:
    return (
        f"backend:\n  kind: ollama\n  base_url: {base_url}\n  keep_alive: {keep_alive}\n"
        f"  trusted_users: {trusted_users}\n"
        f"default_model: &m {MODEL}\n{tiers}"
    )


def load(tmp_path, text):
    path = tmp_path / "models.yaml"
    path.write_text(text, encoding="utf-8")
    return load_models_config(path)


def refused(tmp_path, text) -> str:
    with pytest.raises(ModelConfigError) as caught:
        load(tmp_path, text)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    return str(caught.value)


def test_the_shipped_configuration_loads():
    config = load_models_config(SHIPPED)
    assert config.backend.base_url == "http://127.0.0.1:11434"
    assert config.backend.trusted_users == ("ollama",)
    for tier in (Tier.ROUTER, Tier.REASONER, Tier.DEEP, Tier.QUARANTINE):
        assert config.settings(tier).model == config.default_model
    assert isinstance(config.tiers[Tier.VISION], DisabledTier)


def test_tiers_load_with_their_settings(tmp_path):
    config = load(tmp_path, config_text())
    assert config.settings(Tier.REASONER) == TierSettings(
        model=MODEL, temperature=0.3, num_ctx=16384
    )
    assert config.settings(Tier.QUARANTINE).temperature == 0.0


def test_disabled_tiers_refuse_to_give_settings(tmp_path):
    config = load(tmp_path, config_text())
    with pytest.raises(TierDisabledError, match="vision tier has no model"):
        config.settings(Tier.VISION)


@pytest.mark.parametrize("tier", list(Tier))
def test_each_tier_is_attributed_to_its_own_model_actor(tier):
    assert tier.actor == f"model:{tier.value}"


@pytest.mark.parametrize(
    "base_url", ["http://127.0.0.1:11434", "http://127.8.9.10", "http://[::1]:11434/"]
)
def test_loopback_addresses_are_accepted(tmp_path, base_url):
    assert load(tmp_path, config_text(base_url=base_url)).backend.base_url == base_url


@pytest.mark.parametrize(
    ("base_url", "problem"),
    [
        ("http://192.168.1.20:11434", "loopback IP address"),
        ("http://localhost:11434", "loopback IP address"),
        ("http://ollama.example:11434", "loopback IP address"),
        ("https://127.0.0.1:11434", "loopback IP address"),
        ("'ftp://127.0.0.1'", "loopback IP address"),
        ("http://127.0.0.1:0", "loopback IP address"),
        ("http://127.0.0.1:99999", "loopback IP address"),
        ("'http://127.0.0.1:'", "loopback IP address"),
        ("http://127.0.0.1:x", "loopback IP address"),
        ("'http://[::ffff:127.0.0.1]:11434'", "loopback IP address"),
        ("'http://[::2]:11434'", "loopback IP address"),
        ("'http://[::1%lo]:11434'", "loopback IP address"),
        ("'http://127.000.000.001:11434'", "loopback IP address"),
        ("' http://127.0.0.1:11434'", "loopback IP address"),
        ('"http://127.0.0.1:11434\\n"', "loopback IP address"),
        ('"\\thttp://127.0.0.1:11434"', "loopback IP address"),
        ("http:/127.0.0.1:11434", "path, query or fragment"),
        ("http://user:hunter2@127.0.0.1:11434", "credentials"),
        ("http://127.0.0.1:11434/api", "path, query or fragment"),
        ("http://127.0.0.1:11434/?x=1", "path, query or fragment"),
        ("http://127.0.0.1:11434/#x", "path, query or fragment"),
        ("http://127.0.0.1:11434?", "path, query or fragment"),
        ("'http://127.0.0.1:11434#'", "path, query or fragment"),
    ],
)
def test_backends_off_this_machine_are_refused(tmp_path, base_url, problem):
    message = refused(tmp_path, config_text(base_url=base_url))
    assert problem in message
    assert "hunter2" not in message
    assert "backend.base_url" in message


def test_the_runtime_may_be_trusted_to_no_one_but_the_user_running_orvane(tmp_path):
    assert load(tmp_path, config_text(trusted_users="[]")).backend.trusted_users == ()


@pytest.mark.parametrize(
    "trusted_users",
    ["ollama", "[Ollama]", "['']", "['ol lama']", "['-ollama']", "[1000]", "['" + "a" * 33 + "']"],
)
def test_trusted_users_are_a_list_of_system_account_names(tmp_path, trusted_users):
    assert "backend.trusted_users" in refused(tmp_path, config_text(trusted_users=trusted_users))


def test_at_most_eight_users_may_be_trusted(tmp_path):
    names = "[" + ", ".join(f"u{n}" for n in range(9)) + "]"
    assert "backend.trusted_users" in refused(tmp_path, config_text(trusted_users=names))


@pytest.mark.parametrize("keep_alive", ["'-1'", "'30'", "'5d'", "'1.5h'", "'0m'"])
def test_unknown_keep_alive_durations_are_refused(tmp_path, keep_alive):
    assert "backend.keep_alive" in refused(tmp_path, config_text(keep_alive=keep_alive))


@pytest.mark.parametrize(
    ("tiers", "location"),
    [
        (TIERS.replace("  vision: {model: null}\n", ""), "tiers missing: vision"),
        (TIERS + "  painter: {model: *m}\n", "tiers.painter"),
        (TIERS.replace("temperature: 0.3", "temperature: 2.5"), "tiers.reasoner"),
        (TIERS.replace("num_ctx: 4096", "num_ctx: 128"), "tiers.router"),
        (TIERS.replace("num_ctx: 4096", "num_ctx: 4096, top_k: 3"), "tiers.router"),
        (TIERS.replace("temperature: 0.0", "temperature: true"), "tiers.router"),
        (TIERS.replace("{model: null}", "{model: null, num_ctx: 4}"), "tiers.vision"),
    ],
)
def test_invalid_tiers_are_refused_by_location(tmp_path, tiers, location):
    assert location in refused(tmp_path, config_text(tiers=tiers))


def test_unknown_top_level_keys_are_refused(tmp_path):
    assert "cloud" in refused(tmp_path, config_text() + "cloud: {}\n")


def test_unreadable_configuration_is_a_config_error(tmp_path):
    assert "missing.yaml: cannot be read" in refused_path(tmp_path / "missing.yaml")


def test_ambiguous_documents_are_a_config_error(tmp_path):
    assert "duplicate key" in refused(tmp_path, config_text() + "default_model: other\n")


def refused_path(path: Path) -> str:
    with pytest.raises(ModelConfigError) as caught:
        load_models_config(path)
    assert caught.value.__context__ is None
    return str(caught.value)
