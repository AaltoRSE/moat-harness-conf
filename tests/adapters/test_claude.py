"""claude adapter: settings.json env block, env-ref vs literal key modes."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from moat_harness_conf.adapters._base import ProviderSelection
from moat_harness_conf.adapters.claude import ClaudeAdapter, heuristic_anthropic_base_url
from moat_harness_conf.providers import ProviderRegistry
from tests.conftest import (
    KEY_AZURE,
    KEY_GATEWAY,
    assert_no_secret_outside_env_file,
)


def gateway_messages_selections(registry: ProviderRegistry, supported=True, unprobed=False):
    """llm-gateway selections carrying a messages-probe outcome.

    By default the probe succeeded (messages URL derived from the spec base
    URL, as the real probe would for a ``/v1``-suffixed base). ``unprobed``
    leaves the profile untouched (``--no-verify`` optimistic mode).
    """
    profile = registry.get("llm-gateway")
    if unprobed:
        return [ProviderSelection(profile, KEY_GATEWAY)]
    messages_url = f"{profile.base_url.rstrip('/')}/messages"
    if not supported:
        profile = replace(profile, anthropic_messages=False, anthropic_messages_url="")
    else:
        profile = replace(profile, anthropic_messages=True, anthropic_messages_url=messages_url)
    return [ProviderSelection(profile, KEY_GATEWAY)]


def test_gateway_uses_env_ref(home_base: Path, selections, registry) -> None:
    report = ClaudeAdapter(home_base, gateway_messages_selections(registry)).run()
    assert report.ok
    doc = json.loads((home_base / ".claude/settings.json").read_text("utf-8"))
    env = doc["env"]
    # base URL = proven messages URL minus the /v1/messages suffix the client
    # appends (the spec base_url itself ends in /v1)
    assert env["ANTHROPIC_BASE_URL"] == "https://llm-gateway.example/api"
    assert env["ANTHROPIC_MODEL"] == registry.get("llm-gateway").default_model
    assert "ANTHROPIC_AUTH_TOKEN" not in env  # delivered via env, never in file
    assert report.key_mode == "env-ref"
    assert_no_secret_outside_env_file(home_base, KEY_GATEWAY, KEY_AZURE)
    assert any("ANTHROPIC_AUTH_TOKEN" in n for n in report.manual_notes)


def test_gateway_unprobed_uses_heuristic_base(home_base: Path, registry) -> None:
    """--no-verify: optimistic configuration, /v1 stripped heuristically."""
    report = ClaudeAdapter(home_base, gateway_messages_selections(registry, unprobed=True)).run()
    assert report.ok
    doc = json.loads((home_base / ".claude/settings.json").read_text("utf-8"))
    env = doc["env"]
    assert env["ANTHROPIC_BASE_URL"] == heuristic_anthropic_base_url(registry.get("llm-gateway"))
    assert env["ANTHROPIC_BASE_URL"] == "https://llm-gateway.example/api"
    assert any("not verified" in n for n in report.manual_notes)


def test_probe_failure_leaves_harness_unconfigured(home_base: Path, registry) -> None:
    home = home_base / ".claude/settings.json"
    report = ClaudeAdapter(home_base, gateway_messages_selections(registry, supported=False)).run()
    assert report.ok and report.status == "no-change"
    assert not home.exists()  # nothing written
    assert not report.files_created and not report.files_updated
    assert any("does not expose the Anthropic messages API" in n for n in report.manual_notes)


def test_non_suffix_messages_url_leaves_harness_unconfigured(
    home_base: Path, registry: ProviderRegistry
) -> None:
    """A working endpoint outside /v1/messages cannot be addressed via a base URL."""
    profile = replace(
        registry.get("llm-gateway"),
        anthropic_messages=True,
        anthropic_messages_url="https://llm-gateway.example/api/messages",
    )
    report = ClaudeAdapter(home_base, [ProviderSelection(profile, KEY_GATEWAY)]).run()
    assert report.ok and report.status == "no-change"
    assert not (home_base / ".claude/settings.json").exists()
    assert any("does not end in /v1/messages" in n for n in report.manual_notes)


def test_azure_writes_literal_custom_header(home_base: Path, registry: ProviderRegistry) -> None:
    azure = registry.get("azure")
    profile = replace(
        azure,
        anthropic_messages=True,
        anthropic_messages_url=f"{azure.base_url.rstrip('/')}/v1/messages",
    )
    report = ClaudeAdapter(home_base, [ProviderSelection(profile, KEY_AZURE)]).run()
    assert report.ok
    doc = json.loads((home_base / ".claude/settings.json").read_text("utf-8"))
    env = doc["env"]
    # base URL = messages URL minus the /v1/messages suffix the client appends
    assert env["ANTHROPIC_BASE_URL"] == azure.base_url
    assert env["ANTHROPIC_CUSTOM_HEADERS"] == (f"Ocp-Apim-Subscription-Key: {KEY_AZURE}")
    assert report.key_mode == "literal"
    assert any("plaintext" in w for w in report.warnings)
    # literal-key file is deliberately exempt from the no-secret rule, but must
    # be 0600.
    mode = (home_base / ".claude/settings.json").stat().st_mode & 0o777
    assert mode == 0o600


def test_merge_preserves_settings_and_removes_stale_token(
    home_base: Path, registry: ProviderRegistry
) -> None:
    target = home_base / ".claude/settings.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    fixture = (Path(__file__).parent.parent / "fixtures/claude_settings_existing.json").read_text(
        "utf-8"
    )
    target.write_text(fixture, encoding="utf-8")

    selections = gateway_messages_selections(registry)
    selections.append(ProviderSelection(registry.get("azure"), KEY_AZURE))
    report = ClaudeAdapter(home_base, selections).run()
    assert report.ok and report.status == "updated"
    doc = json.loads(target.read_text("utf-8"))
    assert doc["theme"] == "dark"  # preserved
    assert doc["env"]["OTHER_VAR"] == "keep-me"  # preserved
    assert doc["env"]["ANTHROPIC_BASE_URL"] == "https://llm-gateway.example/api"  # updated
    assert "ANTHROPIC_AUTH_TOKEN" not in doc["env"]  # stale token removed
    assert any("stale" in w for w in report.warnings)
    assert report.backups


def test_second_provider_produces_manual_note(home_base: Path, registry: ProviderRegistry) -> None:
    selections = gateway_messages_selections(registry)
    selections.append(ProviderSelection(registry.get("azure"), KEY_AZURE))
    report = ClaudeAdapter(home_base, selections).run()
    assert any("azure" in n for n in report.manual_notes)


def test_idempotent_second_run(home_base: Path, registry) -> None:
    selections = gateway_messages_selections(registry)
    ClaudeAdapter(home_base, selections).run()
    snapshot = (home_base / ".claude/settings.json").read_bytes()
    second = ClaudeAdapter(home_base, selections).run()
    assert second.status == "no-change"
    assert not second.backups
    assert (home_base / ".claude/settings.json").read_bytes() == snapshot


def test_env_alias_gated_on_probe_outcome(registry) -> None:
    """ANTHROPIC_AUTH_TOKEN alias: bearer + configured; absent when ruled out."""
    from dataclasses import replace as dc_replace

    gateway = registry.get("llm-gateway")
    azure = registry.get("azure")

    # probe supported → alias referencing the managed variable
    ok_profile = dc_replace(gateway, anthropic_messages=True)
    assert ClaudeAdapter.env_aliases(ok_profile) == {"ANTHROPIC_AUTH_TOKEN": "$LLM_GATEWAY_KEY"}
    # probe skipped (--no-verify) → optimistic: alias present
    assert ClaudeAdapter.env_aliases(gateway) == {"ANTHROPIC_AUTH_TOKEN": "$LLM_GATEWAY_KEY"}
    # probe failed → no alias (claude is not configured at all)
    assert ClaudeAdapter.env_aliases(dc_replace(gateway, anthropic_messages=False)) == {}
    # header-auth → literal custom headers instead, never the alias
    assert ClaudeAdapter.env_aliases(dc_replace(azure, anthropic_messages=True)) == {}
