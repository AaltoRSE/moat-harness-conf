"""Interaction-layer tests: PlainInteractions prompts and collect_keys flow.

The full-screen interaction implementation is tested in ``test_tui.py``;
these tests pin the classic prompts (byte-identical to the historical
output) and the selection/skip logic of ``cli.collect_keys``.
"""

from __future__ import annotations

from typing import List, Optional

import pytest

import moat_harness_conf.ui.interactions as interactions_mod
from moat_harness_conf.cli import collect_keys
from moat_harness_conf.models import ProviderProfile, ProviderSelection
from moat_harness_conf.ui import PlainUi
from moat_harness_conf.ui.interactions import PlainInteractions, print_info_message
from tests.conftest import ENV_AZURE, ENV_GATEWAY, KEY_GATEWAY


def _profile(**overrides) -> ProviderProfile:
    from moat_harness_conf.providers import _build_profile
    from tests.conftest import TEST_SPEC

    spec = dict(TEST_SPEC["providers"][0])
    spec.update(overrides)
    return _build_profile(spec)


class _FakeInteractions:
    """Scripted answers; records which questions were asked."""

    def __init__(
        self,
        confirms: Optional[List[bool]] = None,
        keys: Optional[List[Optional[str]]] = None,
    ) -> None:
        self.confirms = list(confirms or [])
        self.keys = list(keys or [])
        self.asked_confirms: List[str] = []
        self.asked_keys: List[str] = []

    def ask_home_base(self) -> Optional[str]:
        return None

    def confirm_provider(self, profile: ProviderProfile) -> bool:
        self.asked_confirms.append(profile.name)
        return self.confirms.pop(0)

    def ask_key(self, profile: ProviderProfile) -> Optional[str]:
        self.asked_keys.append(profile.name)
        return self.keys.pop(0)


# ----------------------------------------------------------------------
# PlainInteractions
# ----------------------------------------------------------------------


def test_print_info_message_skips_blank(capsys) -> None:
    """print_info_message prints non-blank text and nothing for empty values."""
    ui = PlainUi()
    print_info_message("hello", ui)
    print_info_message("", ui)
    print_info_message("   \n\t ", ui)
    assert capsys.readouterr().out == "hello\n"


def test_plain_confirm_prints_question_message(monkeypatch, capsys) -> None:
    """The provider's question_message precedes the y/n prompt."""
    profile = _profile(
        info_messages={"question_message": "Shown before the question."},
        api_key_env=ENV_GATEWAY,
    )
    prompts: List[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return "y"

    monkeypatch.setattr("builtins.input", fake_input)
    ok = PlainInteractions(PlainUi()).confirm_provider(profile)
    assert ok is True
    assert "Shown before the question." in capsys.readouterr().out
    assert "Configure provider 'llm-gateway' (Example LLM Gateway)? [Y/n]: " in prompts[0]


def test_plain_confirm_blank_message_prints_nothing(monkeypatch, capsys) -> None:
    """Without a question_message the prompt output is unchanged."""
    profile = _profile(api_key_env=ENV_GATEWAY)
    prompts: List[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return "n"

    monkeypatch.setattr("builtins.input", fake_input)
    ok = PlainInteractions(PlainUi()).confirm_provider(profile)
    assert ok is False
    assert capsys.readouterr().out == ""
    assert "Configure provider 'llm-gateway' (Example LLM Gateway)? [Y/n]: " in prompts[0]


def test_plain_ask_key_prints_api_key_message(monkeypatch, capsys) -> None:
    """The provider's api_key_message precedes the hidden prompt."""
    profile = _profile(
        info_messages={"api_key_message": "Shown above the key prompt."},
        api_key_env=ENV_GATEWAY,
    )
    monkeypatch.setattr(
        interactions_mod.getpass, "getpass", lambda _prompt: " " + KEY_GATEWAY + "\n"
    )
    key = PlainInteractions(PlainUi()).ask_key(profile)
    assert key == KEY_GATEWAY  # stripped
    assert "Shown above the key prompt." in capsys.readouterr().out


def test_plain_ask_home_base(monkeypatch) -> None:
    """The home-base prompt reads a path from stdin."""
    prompts: List[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return "/tmp/some-base"

    monkeypatch.setattr("builtins.input", fake_input)
    assert PlainInteractions(PlainUi()).ask_home_base() == "/tmp/some-base"
    assert prompts == ["Home base directory path: "]


# ----------------------------------------------------------------------
# collect_keys with an interactions implementation
# ----------------------------------------------------------------------


def test_collect_keys_confirmed_env_key_no_key_prompt(monkeypatch) -> None:
    """A confirmed provider with the env var set never sees ask_key."""
    profile = _profile(api_key_env=ENV_GATEWAY)
    fake = _FakeInteractions(confirms=[True])
    monkeypatch.setenv(ENV_GATEWAY, KEY_GATEWAY)
    selections, skipped = collect_keys([profile], stdin_is_tty=True, interactions=fake)
    assert [s.profile.name for s in selections] == ["llm-gateway"]
    assert fake.asked_keys == []
    assert skipped == []


def test_collect_keys_declined_is_skipped(monkeypatch) -> None:
    """Declining the confirmation skips the provider like an empty key."""
    profile = _profile(api_key_env=ENV_GATEWAY)
    monkeypatch.delenv(ENV_GATEWAY, raising=False)
    fake = _FakeInteractions(confirms=[False], keys=["should-not-be-asked"])
    selections, skipped = collect_keys([profile], stdin_is_tty=True, interactions=fake)
    assert selections == []
    assert [profile.name for profile, _reason in skipped] == ["llm-gateway"]
    assert skipped[0][1] == "declined"
    assert fake.asked_keys == []


def test_collect_keys_empty_key_answer_skips(monkeypatch) -> None:
    """An empty answer at the key prompt skips the provider."""
    profile = _profile(api_key_env=ENV_GATEWAY)
    monkeypatch.delenv(ENV_GATEWAY, raising=False)
    fake = _FakeInteractions(confirms=[True], keys=[None])
    selections, skipped = collect_keys([profile], stdin_is_tty=True, interactions=fake)
    assert selections == []
    assert skipped and skipped[0][1] == "empty-key"


def test_collect_keys_order_preserved(monkeypatch) -> None:
    """Selections keep the specification order (the default-model rule)."""
    from moat_harness_conf.providers import _build_profile
    from tests.conftest import KEY_AZURE

    gateway = _profile(api_key_env=ENV_GATEWAY)
    azure_spec = dict(TEST_SPEC_AZURE)
    azure = _build_profile(azure_spec)
    monkeypatch.setenv(ENV_GATEWAY, KEY_GATEWAY)
    monkeypatch.delenv(ENV_AZURE, raising=False)
    fake = _FakeInteractions(confirms=[True, True], keys=[KEY_AZURE])
    selections, skipped = collect_keys([gateway, azure], stdin_is_tty=True, interactions=fake)
    assert [s.profile.name for s in selections] == ["llm-gateway", "azure-apim"]
    assert skipped == []
    assert fake.asked_keys == ["azure-apim"]  # gateway key came from the environment


TEST_SPEC_AZURE = {
    "name": "azure-apim",
    "display_name": "Azure APIM",
    "base_url": "https://azure.example/v1/openai",
    "api_key_env": ENV_AZURE,
    "auth": "header",
    "auth_header": "Ocp-Apim-Subscription-Key",
    "models": [
        {"id": "gpt-x", "display_name": "GPT X", "context_window": 8192, "max_output_tokens": 2048}
    ],
    "default_model": "gpt-x",
}


def test_collect_keys_non_tty_missing_key_raises(monkeypatch) -> None:
    """Non-interactive runs never ask; a missing env var is a hard error."""
    profile = _profile(api_key_env=ENV_GATEWAY)
    monkeypatch.delenv(ENV_GATEWAY, raising=False)
    fake = _FakeInteractions(confirms=[True], keys=["never"])
    with pytest.raises(Exception, match="missing API key"):
        collect_keys([profile], stdin_is_tty=False, interactions=fake)
    assert fake.asked_confirms == []
    assert fake.asked_keys == []


def test_collect_keys_default_interactions(monkeypatch) -> None:
    """Without an interactions object the plain prompts are used."""
    profile = _profile(api_key_env=ENV_GATEWAY)
    monkeypatch.setenv(ENV_GATEWAY, KEY_GATEWAY)
    monkeypatch.setattr("builtins.input", lambda _prompt: "y")
    selections, _skipped = collect_keys([profile], stdin_is_tty=True)
    assert len(selections) == 1
    assert isinstance(selections[0], ProviderSelection)
    assert selections[0].key == KEY_GATEWAY
