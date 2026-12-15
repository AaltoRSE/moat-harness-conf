"""CLI: flags, exit codes, key handling, dry-run fs snapshot, e2e run."""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

import pytest
import tomlkit

import moat_harness_conf.cli as cli
import moat_harness_conf.ui.interactions as interactions_mod
from moat_harness_conf.cli import run
from moat_harness_conf.ui import PlainUi
from tests.conftest import KEY_AZURE, KEY_GATEWAY, TEST_SPEC, write_spec


@pytest.fixture(autouse=True)
def spec_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point $MOAT_HARNESS_CONF_PROVIDERS at a spec file for every test.

    Tests that exercise --provider-specification precedence monkeypatch this
    env var away (delenv) and pass the flag instead.
    """
    path = write_spec(tmp_path / "providers.json")
    monkeypatch.setenv("MOAT_HARNESS_CONF_PROVIDERS", str(path))
    return path


@pytest.fixture
def fs_snapshot(tmp_path: Path, home_base: Path):
    """Snapshot of all files under home_base for dry-run assertions."""
    files_before: dict = {}

    def take() -> dict:
        return {
            str(p.relative_to(home_base)): p.read_bytes()
            for p in sorted(home_base.rglob("*"))
            if p.is_file()
        }

    files_before.update(take())
    return files_before, take


# ----------------------------------------------------------------------
# Flag parsing / validation errors
# ----------------------------------------------------------------------


def test_unknown_provider_exits_1(keys_env) -> None:
    assert run(["--provider", "bogus", "--home-base", "/tmp/x", "--no-verify"]) == 1


def test_unknown_harness_exits_1(keys_env, home_base) -> None:
    assert run(["--harness", "bogus", "--home-base", str(home_base), "--no-verify"]) == 1


def test_version_flag_prints_and_exits_0(capsys) -> None:
    """--version prints the version string and exits 0 (after the banner)."""
    with pytest.raises(SystemExit) as excinfo:
        run(["--version"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    # Like --help, --version is handled by argparse after the startup banner.
    assert "m o a t - h a r n e s s - c o n f" in out
    assert re.search(r"moat-harness-conf \d+\.\d+\.\d+", out)


def test_missing_env_non_tty_exits_1(monkeypatch: pytest.MonkeyPatch, home_base) -> None:
    monkeypatch.delenv("LLM_GATEWAY_KEY", raising=False)
    monkeypatch.delenv("AZURE_APIM_KEY", raising=False)
    assert run(["--home-base", str(home_base), "--no-verify"]) == 1
    assert not (home_base / ".pi").exists()


def test_prompt_fallback(monkeypatch: pytest.MonkeyPatch, home_base) -> None:
    monkeypatch.delenv("LLM_GATEWAY_KEY", raising=False)
    monkeypatch.setenv("AZURE_APIM_KEY", KEY_AZURE)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(interactions_mod.getpass, "getpass", lambda prompt="": KEY_GATEWAY + "\n")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(["--home-base", str(home_base), "--no-verify", "--provider", "llm-gateway"])
    assert rc == 0
    env_file = home_base / ".config/moat-harness-conf/env.sh"
    assert f"export LLM_GATEWAY_KEY={KEY_GATEWAY}" in env_file.read_text("utf-8")


def test_prompt_mentions_empty_skip(monkeypatch: pytest.MonkeyPatch, home_base) -> None:
    """The key prompt itself tells the user that an empty answer skips."""
    monkeypatch.delenv("LLM_GATEWAY_KEY", raising=False)
    monkeypatch.setenv("AZURE_APIM_KEY", KEY_AZURE)
    seen: dict = {}

    def fake_prompt(prompt: str = "") -> str:
        seen["prompt"] = prompt
        return KEY_GATEWAY

    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(interactions_mod.getpass, "getpass", fake_prompt)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(["--home-base", str(home_base), "--no-verify", "--provider", "llm-gateway"])
    assert rc == 0
    assert "leave empty to skip" in seen["prompt"]


def test_startup_banner_printed(keys_env, home_base, mock_validate, capsys) -> None:
    """Every run starts with the ASCII-art banner and tool description."""
    rc = run(["--home-base", str(home_base), "--harness", "pi"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "m o a t - h a r n e s s - c o n f" in out
    assert "Leave a key" in out  # empty-key hint in the startup description
    assert "skip that provider" in out


def test_empty_prompt_skips_all_providers(
    monkeypatch: pytest.MonkeyPatch, home_base, capsys
) -> None:
    """An empty answer at every key prompt configures nothing; the user is
    told they can re-run the tool after retrieving the keys."""
    monkeypatch.delenv("LLM_GATEWAY_KEY", raising=False)
    monkeypatch.delenv("AZURE_APIM_KEY", raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(interactions_mod.getpass, "getpass", lambda prompt="": "\n")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(["--home-base", str(home_base), "--no-verify", "--harness", "pi"])
    assert rc == 0
    out = capsys.readouterr().out
    # the provider | status table replaces the old note lines
    assert "provider" in out and "status" in out
    assert "skipped" in out
    assert not (home_base / ".pi").exists()
    assert not (home_base / ".config/moat-harness-conf/env.sh").exists()


def test_empty_prompt_skips_only_that_provider(
    monkeypatch: pytest.MonkeyPatch, home_base, capsys
) -> None:
    """An empty prompt answer for one provider leaves it unconfigured while
    the remaining providers proceed; the summary lists only configured ones."""
    monkeypatch.setenv("LLM_GATEWAY_KEY", KEY_GATEWAY)
    monkeypatch.delenv("AZURE_APIM_KEY", raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(interactions_mod.getpass, "getpass", lambda prompt="": "\n")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(["--home-base", str(home_base), "--no-verify", "--harness", "pi,claude"])
    assert rc == 0
    out = capsys.readouterr().out
    # the provider | status table shows one configured, one skipped
    assert "llm-gateway" in out and "azure" in out
    assert "configured" in out and "skipped" in out
    assert "Providers: llm-gateway (default)" in out  # only configured providers
    doc = (home_base / ".pi/agent/models.json").read_text("utf-8")
    assert "llm-gateway" in doc
    assert "azure" not in doc
    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert f"export LLM_GATEWAY_KEY={KEY_GATEWAY}" in env_text
    assert "AZURE_APIM_KEY" not in env_text


def test_skipped_default_provider_promotes_next(
    monkeypatch: pytest.MonkeyPatch, home_base, capsys
) -> None:
    """When the first-listed provider is skipped, the next configured one
    becomes each harness's default provider (incl. derived env aliases)."""
    monkeypatch.delenv("LLM_GATEWAY_KEY", raising=False)
    monkeypatch.setenv("AZURE_APIM_KEY", KEY_AZURE)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(interactions_mod.getpass, "getpass", lambda prompt="": "\n")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(["--home-base", str(home_base), "--no-verify", "--harness", "pi,goose"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "llm-gateway" in out and "azure" in out
    assert "configured" in out and "skipped" in out  # provider | status table
    assert "Providers: azure (default)" in out
    doc = (home_base / ".pi/agent/models.json").read_text("utf-8")
    assert "azure" in doc
    assert "llm-gateway" not in doc
    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert 'export OPENAI_API_KEY="$AZURE_APIM_KEY"' in env_text
    assert "LLM_GATEWAY_KEY" not in env_text


def test_home_base_announced_before_key_prompt(
    monkeypatch: pytest.MonkeyPatch, home_base, capsys
) -> None:
    """The resolved home base is printed before the first API-key prompt."""
    monkeypatch.delenv("LLM_GATEWAY_KEY", raising=False)
    monkeypatch.setenv("AZURE_APIM_KEY", KEY_AZURE)
    captured_at_prompt: dict = {}

    def fake_prompt(prompt: str = "") -> str:
        # Snapshot stdout as it stands when the key prompt is about to show.
        captured_at_prompt["out"] = capsys.readouterr().out
        return KEY_GATEWAY

    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(interactions_mod.getpass, "getpass", fake_prompt)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(["--home-base", str(home_base), "--no-verify", "--provider", "llm-gateway"])
    assert rc == 0
    assert f"Home base: {home_base}" in captured_at_prompt["out"]


def test_confirmation_declined_skips_provider(
    monkeypatch: pytest.MonkeyPatch, home_base, capsys
) -> None:
    """Answering no at the confirmation prompt skips the provider entirely —
    even when its key is available in the environment."""
    monkeypatch.setenv("LLM_GATEWAY_KEY", KEY_GATEWAY)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(["--home-base", str(home_base), "--no-verify", "--harness", "pi"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "skipped" in out  # provider | status table
    assert not (home_base / ".pi").exists()
    assert not (home_base / ".config/moat-harness-conf/env.sh").exists()


def test_confirmation_default_yes_on_bare_enter(monkeypatch: pytest.MonkeyPatch, home_base) -> None:
    """Bare Enter at the confirmation prompt accepts (default yes); the key
    then comes from the environment without a key prompt."""
    monkeypatch.setenv("LLM_GATEWAY_KEY", KEY_GATEWAY)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(
        [
            "--home-base",
            str(home_base),
            "--no-verify",
            "--harness",
            "pi",
            "--provider",
            "llm-gateway",
        ]
    )
    assert rc == 0
    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert f"export LLM_GATEWAY_KEY={KEY_GATEWAY}" in env_text


def test_confirmed_env_key_skips_key_prompt(monkeypatch: pytest.MonkeyPatch, home_base) -> None:
    """A confirmed provider whose key is in the environment is configured
    from the env var and never shown a key prompt."""
    monkeypatch.setenv("LLM_GATEWAY_KEY", KEY_GATEWAY)

    def fail_prompt(prompt: str = "") -> str:
        raise AssertionError("key prompt must not be shown when the env key is set")

    monkeypatch.setattr(interactions_mod.getpass, "getpass", fail_prompt)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(
        [
            "--home-base",
            str(home_base),
            "--no-verify",
            "--harness",
            "pi",
            "--provider",
            "llm-gateway",
        ]
    )
    assert rc == 0
    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert f"export LLM_GATEWAY_KEY={KEY_GATEWAY}" in env_text


def _spec_with_info_messages(messages: dict) -> dict:
    """The default test spec with info_messages on the first provider."""
    spec = copy.deepcopy(TEST_SPEC)
    spec["providers"][0]["info_messages"] = messages
    return spec


QUESTION_MESSAGE = "Internal gateway — for the HPC project only."
KEY_MESSAGE = "The key is on the self-service portal."


def test_info_messages_shown_at_prompts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home_base, capsys
) -> None:
    """question_message precedes the configure-provider question and
    api_key_message precedes the hidden key prompt (which appears because
    the key is not in the environment)."""
    path = write_spec(
        tmp_path / "providers.json",
        _spec_with_info_messages(
            {"question_message": QUESTION_MESSAGE, "api_key_message": KEY_MESSAGE}
        ),
    )
    monkeypatch.setenv("MOAT_HARNESS_CONF_PROVIDERS", str(path))
    monkeypatch.delenv("LLM_GATEWAY_KEY", raising=False)
    stdout_at_question: dict = {}
    stdout_at_prompt: dict = {}

    def fake_input(prompt: str = "") -> str:
        # Snapshot stdout as it stands when the question is about to show.
        stdout_at_question["out"] = capsys.readouterr().out
        return "y"

    def fake_prompt(prompt: str = "") -> str:
        # Snapshot stdout as it stands when the key prompt is about to show
        # (the question-time snapshot was already consumed above).
        stdout_at_prompt["out"] = capsys.readouterr().out
        return KEY_GATEWAY

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(interactions_mod.getpass, "getpass", fake_prompt)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(
        [
            "--home-base",
            str(home_base),
            "--no-verify",
            "--harness",
            "pi",
            "--provider",
            "llm-gateway",
        ]
    )
    assert rc == 0
    # The question message was on stdout before the configure question was
    # posed; the key message only appeared afterwards, above the key prompt.
    assert QUESTION_MESSAGE in stdout_at_question["out"]
    assert KEY_MESSAGE not in stdout_at_question["out"]
    assert KEY_MESSAGE in stdout_at_prompt["out"]
    assert QUESTION_MESSAGE not in stdout_at_prompt["out"]


def test_api_key_message_not_shown_when_env_key_present(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home_base, capsys
) -> None:
    """api_key_message belongs to the key prompt: with the key already in
    the environment no key question is asked and the message stays hidden."""
    path = write_spec(
        tmp_path / "providers.json",
        _spec_with_info_messages(
            {"question_message": QUESTION_MESSAGE, "api_key_message": KEY_MESSAGE}
        ),
    )
    monkeypatch.setenv("MOAT_HARNESS_CONF_PROVIDERS", str(path))
    monkeypatch.setenv("LLM_GATEWAY_KEY", KEY_GATEWAY)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(
        [
            "--home-base",
            str(home_base),
            "--no-verify",
            "--harness",
            "pi",
            "--provider",
            "llm-gateway",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert QUESTION_MESSAGE in out  # the configure question was still posed
    assert KEY_MESSAGE not in out


def test_print_info_message_skips_blank(capsys) -> None:
    """_print_info_message prints non-blank text and nothing for empty or
    whitespace-only values (output unchanged without messages)."""
    ui = PlainUi()
    interactions_mod.print_info_message("hello", ui)
    interactions_mod.print_info_message("", ui)
    interactions_mod.print_info_message("   \n\t ", ui)
    assert capsys.readouterr().out == "hello\n"


def test_empty_info_messages_print_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home_base, capsys
) -> None:
    """Empty and whitespace-only values mean no extra output; the configure
    question is still posed as usual."""
    path = write_spec(
        tmp_path / "providers.json",
        _spec_with_info_messages({"question_message": "   ", "api_key_message": ""}),
    )
    monkeypatch.setenv("MOAT_HARNESS_CONF_PROVIDERS", str(path))
    monkeypatch.setenv("LLM_GATEWAY_KEY", KEY_GATEWAY)
    questions: list = []
    monkeypatch.setattr("builtins.input", lambda prompt="": questions.append(prompt) or "y")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = run(
        [
            "--home-base",
            str(home_base),
            "--no-verify",
            "--harness",
            "pi",
            "--provider",
            "llm-gateway",
        ]
    )
    assert rc == 0
    assert len(questions) == 1 and questions[0].startswith("Configure provider 'llm-gateway'")


def test_info_messages_absent_in_non_interactive_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home_base, capsys
) -> None:
    """Non-interactive runs ask nothing, so info messages never appear."""
    path = write_spec(
        tmp_path / "providers.json",
        _spec_with_info_messages(
            {"question_message": QUESTION_MESSAGE, "api_key_message": KEY_MESSAGE}
        ),
    )
    monkeypatch.setenv("MOAT_HARNESS_CONF_PROVIDERS", str(path))
    monkeypatch.setenv("LLM_GATEWAY_KEY", KEY_GATEWAY)
    rc = run(
        [
            "--home-base",
            str(home_base),
            "--no-verify",
            "--harness",
            "pi",
            "--provider",
            "llm-gateway",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert QUESTION_MESSAGE not in out
    assert KEY_MESSAGE not in out


def test_ask_yes_no_parsing(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """_ask_yes_no accepts y/yes/n/no, reprompts on junk, and bare Enter
    picks the default."""
    answers = iter(["maybe", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert interactions_mod._ask_yes_no("Configure?") is True
    assert "Please answer" in capsys.readouterr().out

    monkeypatch.setattr("builtins.input", lambda prompt="": "no")
    assert interactions_mod._ask_yes_no("Configure?") is False

    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    assert interactions_mod._ask_yes_no("Configure?", default=False) is False


def test_home_base_printed_exactly_once(keys_env, home_base, mock_validate, capsys) -> None:
    """The home-base line appears once per run, not duplicated in the plan
    block or the summary."""
    rc = run(["--home-base", str(home_base), "--harness", "pi", "--dry-run"])
    assert rc == 0
    assert capsys.readouterr().out.count("Home base:") == 1

    rc = run(["--home-base", str(home_base), "--harness", "pi"])
    assert rc == 0
    assert capsys.readouterr().out.count("Home base:") == 1


def test_duplicate_names_error(keys_env) -> None:
    assert (
        run(
            [
                "--provider",
                "llm-gateway,llm-gateway",
                "--home-base",
                "/tmp/x",
                "--no-verify",
            ]
        )
        == 1
    )


# ----------------------------------------------------------------------
# Validation exit codes
# ----------------------------------------------------------------------


def test_validation_failure_exits_3(keys_env, home_base, mock_validate) -> None:
    calls, outcomes = mock_validate
    outcomes.append((False, "llm-gateway: /models returned HTTP 500"))
    rc = run(["--home-base", str(home_base), "--provider", "llm-gateway"])
    assert rc == 3
    assert len(calls) == 1  # once per provider, never per harness
    assert not (home_base / ".pi").exists()  # no configs written


def test_no_verify_proceeds_with_warning(keys_env, home_base, mock_validate, capsys) -> None:
    _calls, outcomes = mock_validate
    outcomes.append((False, "llm-gateway: /models returned HTTP 500"))
    rc = run(["--home-base", str(home_base), "--provider", "llm-gateway", "--no-verify"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "skipping endpoint validation" in out
    assert (home_base / ".pi/agent/models.json").exists()


def test_validation_called_once_per_provider(keys_env, home_base, mock_validate) -> None:
    rc = run(["--home-base", str(home_base), "--harness", "pi,opencode"])
    assert rc == 0
    calls, _ = mock_validate
    assert sorted(name for name, _ in calls) == ["azure", "llm-gateway"]


# ----------------------------------------------------------------------
# Dry run: zero disk writes
# ----------------------------------------------------------------------


def test_dry_run_writes_nothing(keys_env, home_base, mock_validate, fs_snapshot) -> None:
    before, take = fs_snapshot
    rc = run(["--home-base", str(home_base), "--dry-run"])
    assert rc == 0
    assert take() == before


def test_dry_run_prints_plan(keys_env, home_base, mock_validate, capsys) -> None:
    """With --verbose, the dry-run plan enumerates the masked env entries and
    the rc-file plan."""
    rc = run(["--home-base", str(home_base), "--dry-run", "--verbose"])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"Home base: {home_base}" in out
    assert "export LLM_GATEWAY_KEY=***\n" in out  # fully masked
    assert "export AZURE_APIM_KEY=***\n" in out  # fully masked
    assert KEY_GATEWAY not in out
    assert KEY_AZURE not in out
    assert ".bashrc" in out
    assert "dry run" in out


def test_env_rc_plan_sections_are_verbose_only(keys_env, home_base, mock_validate, capsys) -> None:
    """The env-file and rc-file plan sections print only with --verbose."""
    rc = run(["--home-base", str(home_base), "--dry-run", "--harness", "pi"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Env file entries" not in out
    assert "RC files" not in out
    assert "export LLM_GATEWAY_KEY" not in out
    assert f"Home base: {home_base}" in out  # the dry-run home-base line stays

    rc = run(["--home-base", str(home_base), "--harness", "pi"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Env file entries" not in out
    assert "RC files" not in out
    assert "export LLM_GATEWAY_KEY" not in out


# ----------------------------------------------------------------------
# End-to-end: full run, then idempotent re-run
# ----------------------------------------------------------------------


ALL_HARNESSES = [
    "--harness",
    "codex,claude,opencode,pi,oh-my-pi,aider,goose,cline,vscode,vscodium",
]


def test_full_run_creates_everything(keys_env, home_base, mock_validate, capsys) -> None:
    rc = run(["--home-base", str(home_base), *ALL_HARNESSES])
    assert rc == 0
    out = capsys.readouterr().out

    # every harness file exists
    expected = [
        home_base / ".codex/config.toml",
        home_base / ".codex/moat-models.json",
        home_base / ".claude/settings.json",
        home_base / ".config/opencode/opencode.json",
        home_base / ".pi/agent/models.json",
        home_base / ".pi/agent/settings.json",
        home_base / ".omp/agent/models.json",
        home_base / ".omp/agent/settings.json",
        home_base / ".aider.conf.yml",
        home_base / ".config/goose/config.yaml",
        home_base / ".cline/data/settings/providers.json",
        home_base / ".config/Code/User/settings.json",
        home_base / ".config/VSCodium/User/settings.json",
        home_base / ".config/moat-harness-conf/env.sh",
        home_base / ".bashrc",
        home_base / ".zshrc",
    ]
    for path in expected:
        assert path.exists(), f"missing {path}"

    # codex gets full access within the container: moat is the sandbox;
    # its daemon must not auto-start inside the container
    codex_doc = tomlkit.loads((home_base / ".codex/config.toml").read_text("utf-8"))
    assert codex_doc["sandbox_mode"] == "danger-full-access"
    assert codex_doc["features"]["daemon_auto_start"] is False

    # env file has exactly both keys plus derived aliases
    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert f"export LLM_GATEWAY_KEY={KEY_GATEWAY}" in env_text
    assert f"export AZURE_APIM_KEY={KEY_AZURE}" in env_text
    assert 'export OPENAI_API_KEY="$LLM_GATEWAY_KEY"' in env_text
    assert env_text.count(KEY_GATEWAY) == 1  # value persisted exactly once

    # rc files source the env file exactly once, guarded
    for rc_name in (".bashrc", ".zshrc"):
        text = (home_base / rc_name).read_text("utf-8")
        assert text.count("# >>> moat-harness-conf >>>") == 1
        assert '. "$HOME/.config/moat-harness-conf/env.sh"' in text

    # summary mentions every harness; outside the startup banner (which
    # deliberately mentions the moat container runner) there is no
    # containerization talk
    for harness in (
        "codex",
        "claude",
        "opencode",
        "pi",
        "oh-my-pi",
        "aider",
        "goose",
        "cline",
        "vscode",
        "vscodium",
    ):
        assert harness in out
    assert "container" not in out.replace(cli._BANNER, "").lower()

    # secrets never appear outside the managed env file and cline's azure header
    from tests.conftest import assert_no_secret_outside_env_file

    assert_no_secret_outside_env_file(
        home_base,
        KEY_GATEWAY,
        KEY_AZURE,
        exempt=(
            (".cline/data/settings/providers.json", KEY_AZURE),
            (".claude/settings.json", KEY_AZURE),
        ),
    )


def test_rerun_is_in_place_no_new_backups(keys_env, home_base, mock_validate, capsys) -> None:
    run(["--home-base", str(home_base), *ALL_HARNESSES])
    first_backup_count = len(list(home_base.rglob("*.bak-*")))
    rc = run(["--home-base", str(home_base), *ALL_HARNESSES])
    assert rc == 0
    out = capsys.readouterr().out
    assert "no-change" in out
    assert len(list(home_base.rglob("*.bak-*"))) == first_backup_count == 0


def test_init_home_dir_no_codex_sandbox_grant(
    keys_env, tmp_path, monkeypatch, mock_validate, capsys
) -> None:
    """--init-home-dir: the real (monkeypatched) $HOME is configured — codex
    must not be granted danger-full-access there (no container isolation)."""
    host_home = tmp_path / "hosthome"
    monkeypatch.setenv("HOME", str(host_home))
    rc = run(["--init-home-dir", *ALL_HARNESSES])
    assert rc == 0
    capsys.readouterr()
    doc = tomlkit.loads((host_home / ".codex/config.toml").read_text("utf-8"))
    assert "sandbox_mode" not in doc
    # daemon_auto_start is container-mode only: never set (nor stripped) here
    assert "features" not in doc


# ----------------------------------------------------------------------
# Model discovery (providers whose specification omits 'models')
# ----------------------------------------------------------------------


@pytest.fixture
def discovery_spec_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point $MOAT_HARNESS_CONF_PROVIDERS at a catalog-less (discovery) spec."""
    from tests.conftest import DISCOVERY_SPEC

    path = write_spec(tmp_path / "providers-discovery.json", DISCOVERY_SPEC)
    monkeypatch.setenv("MOAT_HARNESS_CONF_PROVIDERS", str(path))
    return path


def test_discovery_configures_discovered_models(
    keys_env, discovery_spec_env, home_base, mock_discover, mock_validate, capsys
) -> None:
    """A catalog-less provider gets its models discovered from /models; the
    first discovered model becomes the default, and the discovered endpoint
    is not validated a second time (one /models call per provider)."""
    rc = run(["--home-base", str(home_base), "--harness", "pi,codex"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "discover: discovery-gw: 2 model(s) discovered via /models" in out
    assert "(default: discovered-model-1)" in out
    assert mock_discover[0] == [("discovery-gw", KEY_GATEWAY)]
    assert mock_validate[0] == []  # discovery replaced the validation call

    doc = (home_base / ".pi/agent/models.json").read_text("utf-8")
    parsed = json.loads(doc)
    provider = parsed["providers"]["discovery-gw"]
    assert [m["id"] for m in provider["models"]] == [
        "discovered-model-1",
        "discovered-model-2",
    ]
    model1 = next(m for m in provider["models"] if m["id"] == "discovered-model-1")
    assert model1["contextWindow"] == 8192  # known metadata is written
    model2 = next(m for m in provider["models"] if m["id"] == "discovered-model-2")
    assert "contextWindow" not in model2  # unknown metadata is omitted
    assert "maxTokens" not in model2

    # codex: catalog derived from the discovered models; default from the first
    catalog = json.loads((home_base / ".codex/moat-models.json").read_text("utf-8"))
    assert [m["slug"] for m in catalog["models"]] == [
        "discovered-model-1",
        "discovered-model-2",
    ]
    config_toml = (home_base / ".codex/config.toml").read_text("utf-8")
    assert 'model = "discovered-model-1"' in config_toml

    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert f"export LLM_GATEWAY_KEY={KEY_GATEWAY}" in env_text


def test_discovery_failure_exits_3(
    keys_env, discovery_spec_env, home_base, mock_discover, capsys
) -> None:
    """A failed discovery aborts the run (exit 3) before anything is written."""
    _calls, outcomes = mock_discover
    outcomes.append((False, "discovery-gw: /models returned HTTP 500", (), ""))
    rc = run(["--home-base", str(home_base), "--harness", "pi"])
    assert rc == 3
    assert not (home_base / ".pi").exists()
    assert not (home_base / ".config/moat-harness-conf/env.sh").exists()


def test_discovery_failure_no_verify_falls_back_to_default_model(
    keys_env, discovery_spec_env, home_base, mock_discover, monkeypatch, capsys
) -> None:
    """--no-verify + a spec'd default_model: a failed discovery falls back to
    configuring exactly that model (metadata unknown, hence omitted)."""
    from tests.conftest import DISCOVERY_SPEC

    spec = json.loads(json.dumps(DISCOVERY_SPEC))
    spec["providers"][0]["default_model"] = "known-good-model"
    monkeypatch.setenv("MOAT_HARNESS_CONF_PROVIDERS", str(write_spec(discovery_spec_env, spec)))
    _calls, outcomes = mock_discover
    outcomes.append((False, "discovery-gw: /models returned HTTP 500", (), ""))
    rc = run(["--home-base", str(home_base), "--harness", "pi", "--no-verify"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "warning: model discovery failed" in out
    assert "known-good-model" in out
    doc = (home_base / ".pi/agent/models.json").read_text("utf-8")
    parsed = json.loads(doc)
    assert [m["id"] for m in parsed["providers"]["discovery-gw"]["models"]] == ["known-good-model"]


def test_discovery_failure_no_verify_without_default_exits_3(
    keys_env, discovery_spec_env, home_base, mock_discover, capsys
) -> None:
    """--no-verify cannot help when there is neither a reachable /models
    endpoint nor a spec'd default model: nothing is configurable."""
    _calls, outcomes = mock_discover
    outcomes.append((False, "discovery-gw: cannot reach endpoint", (), ""))
    rc = run(["--home-base", str(home_base), "--harness", "pi", "--no-verify"])
    assert rc == 3
    assert not (home_base / ".pi").exists()


def test_explicit_catalog_skips_discovery(
    keys_env, home_base, mock_validate, mock_discover
) -> None:
    """Providers with an explicit catalog are never sent through discovery."""
    rc = run(["--home-base", str(home_base), "--harness", "pi"])
    assert rc == 0
    assert mock_discover[0] == []
    assert sorted(name for name, _ in mock_validate[0]) == ["azure", "llm-gateway"]


def test_discovery_rerun_is_idempotent(
    keys_env, discovery_spec_env, home_base, mock_discover, capsys
) -> None:
    """The discovered catalog is deterministic, so a re-run reports
    no-change everywhere with zero new backups."""
    run(["--home-base", str(home_base), "--harness", "pi"])
    rc = run(["--home-base", str(home_base), "--harness", "pi"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "no-change" in out
    assert len(list(home_base.rglob("*.bak-*"))) == 0


# ----------------------------------------------------------------------
# Output verbosity: brief by default, full details with --verbose
# ----------------------------------------------------------------------


def test_default_output_is_brief(keys_env, home_base, mock_validate, capsys) -> None:
    """Default output names what was configured; details are --verbose-only."""
    rc = run(["--home-base", str(home_base), *ALL_HARNESSES])
    assert rc == 0
    out = capsys.readouterr().out
    # names every harness and both providers
    for harness in (
        "codex",
        "claude",
        "opencode",
        "pi",
        "oh-my-pi",
        "aider",
        "goose",
        "cline",
        "vscode",
        "vscodium",
    ):
        assert harness in out
    assert "llm-gateway (default)" in out
    assert "azure" in out
    # no full summary table, no warnings, no manual actions
    assert "key mode" not in out
    assert "Warnings:" not in out
    assert "Manual actions:" not in out
    # no suppressed-detail hint either
    assert "hidden" not in out
    assert "--verbose" not in out
    # the key-delivery file details are --verbose-only
    assert "rc files in the home base:" not in out
    assert "env file:" not in out
    assert "env/rc file status lines" not in out


def test_verbose_output_shows_full_details(keys_env, home_base, mock_validate, capsys) -> None:
    """--verbose prints the full table plus warnings and manual actions."""
    rc = run(["--home-base", str(home_base), *ALL_HARNESSES, "--verbose"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "key mode" in out  # full table header
    assert "Warnings:" in out
    assert "Manual actions:" in out
    assert "hidden" not in out
    # env/rc status lines are verbose-level detail
    assert "rc files in the home base:" in out
    assert "env file:" in out


def test_rc_modified_label_when_preexisting(keys_env, home_base, mock_validate, capsys) -> None:
    """A pre-existing unguarded .bashrc is reported as modified, not created."""
    (home_base / ".bashrc").write_text("# my rc\n", encoding="utf-8")
    rc = run(["--home-base", str(home_base), "--harness", "pi", "--verbose"])
    assert rc == 0
    out = capsys.readouterr().out
    assert f"{home_base}/.bashrc: modified (source block appended)" in out
    assert f"{home_base}/.zshrc: created" in out


def test_dry_run_brief_output_has_would_prefix(keys_env, home_base, mock_validate, capsys) -> None:
    rc = run(["--home-base", str(home_base), "--harness", "pi", "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "harness" in out and "status" in out and "providers" in out  # header row
    assert "WOULD no-change" in out  # dry-run writes nothing, so no-change
    assert "Home base:" in out  # plan block still printed in dry-run


def test_partial_run_then_extend(keys_env, home_base, mock_validate) -> None:
    run(["--home-base", str(home_base), "--harness", "pi"])
    rc = run(["--home-base", str(home_base), "--harness", "codex"])
    assert rc == 0
    assert (home_base / ".pi/agent/models.json").exists()
    assert (home_base / ".codex/config.toml").exists()


def test_debug_masks_secrets(keys_env, home_base, mock_validate, capsys) -> None:
    rc = run(["--home-base", str(home_base), "--no-verify", "--debug"])
    err = capsys.readouterr().err
    assert rc == 0
    assert KEY_GATEWAY not in err
    assert KEY_AZURE not in err


def test_env_var_default_resolution(
    keys_env,
    mock_validate,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    base = tmp_path / "moat-home"
    monkeypatch.setenv("MOAT_HARNESS_CONF_HOME_BASE", str(base))
    rc = run(["--harness", "pi", "--no-verify"])
    assert rc == 0
    assert (base / ".pi/agent/models.json").exists()


def test_json_config_reparse_after_write(keys_env, home_base, mock_validate) -> None:
    """Written files must parse (post-write check guarantees validity)."""
    run(["--home-base", str(home_base), *ALL_HARNESSES])
    for rel in (
        ".pi/agent/models.json",
        ".omp/agent/models.json",
        ".config/opencode/opencode.json",
        ".claude/settings.json",
        ".codex/moat-models.json",
    ):
        json.loads((home_base / rel).read_text("utf-8"))


def test_unwritable_config_exits_4(keys_env, home_base, mock_validate, capsys) -> None:
    """A config file that cannot be parsed must produce exit code 4, not a crash."""
    target = home_base / ".pi/agent/models.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{not valid json", encoding="utf-8")
    rc = run(["--home-base", str(home_base), "--harness", "pi"])
    assert rc == 4
    out = capsys.readouterr().out
    assert "FAILED" in out


def test_missing_dependency_exits_2(
    keys_env, home_base, mock_validate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "tomlkit", None)
    rc = run(["--home-base", str(home_base), "--harness", "pi", "--no-verify"])
    assert rc == 2


# ----------------------------------------------------------------------
# Provider specification resolution
# ----------------------------------------------------------------------


def test_missing_specification_exits_1(
    keys_env, home_base, mock_validate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MOAT_HARNESS_CONF_PROVIDERS", raising=False)
    rc = run(["--home-base", str(home_base), "--no-verify"])
    assert rc == 1
    assert not (home_base / ".pi").exists()


def test_spec_flag_wins_over_env(
    keys_env, home_base, mock_validate, spec_env: Path, tmp_path: Path, capsys
) -> None:
    other = write_spec(tmp_path / "other.json")
    rc = run(
        [
            "--provider-specification",
            str(other),
            "--home-base",
            str(home_base),
            "--no-verify",
            "--harness",
            "pi",
        ]
    )
    assert rc == 0
    assert (home_base / ".pi/agent/models.json").exists()


def test_spec_env_var_used_without_flag(keys_env, home_base, mock_validate, spec_env) -> None:
    rc = run(["--home-base", str(home_base), "--no-verify", "--harness", "pi"])
    assert rc == 0


def test_spec_file_missing_exits_1(
    keys_env, home_base, mock_validate, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setenv("MOAT_HARNESS_CONF_PROVIDERS", "/nonexistent/spec.json")
    rc = run(["--home-base", str(home_base), "--no-verify"])
    assert rc == 1
    assert "cannot read" in capsys.readouterr().err


def test_spec_file_invalid_json_exits_1(
    keys_env, home_base, mock_validate, tmp_path: Path, capsys
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    rc = run(["--provider-specification", str(bad), "--home-base", str(home_base), "--no-verify"])
    assert rc == 1
    assert "invalid JSON" in capsys.readouterr().err


def test_provider_selection_validated_against_spec(keys_env, home_base, mock_validate) -> None:
    rc = run(["--home-base", str(home_base), "--provider", "not-in-spec", "--no-verify"])
    assert rc == 1


def test_spec_order_defines_default(
    keys_env, home_base, mock_validate, tmp_path: Path, capsys
) -> None:
    """A spec with azure first makes azure the default provider."""
    import copy

    from tests.conftest import TEST_SPEC

    spec = copy.deepcopy(TEST_SPEC)
    spec["providers"] = [spec["providers"][1], spec["providers"][0]]
    path = write_spec(tmp_path / "azure-first.json", spec)
    rc = run(
        [
            "--provider-specification",
            str(path),
            "--home-base",
            str(home_base),
            "--no-verify",
            "--harness",
            "pi",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "azure" in out
    doc = (home_base / ".pi/agent/models.json").read_text("utf-8")
    assert doc.index('"azure"') < doc.index('"llm-gateway"')


# ----------------------------------------------------------------------
# Anthropic messages probe (claude's protocol)
# ----------------------------------------------------------------------


def test_probe_runs_once_per_provider_before_validation(
    keys_env, home_base, mock_validate, mock_messages, monkeypatch, capsys
) -> None:
    """The probe runs once per provider, after discovery and before /models
    validation (the plan depends on its result via the claude env alias)."""
    order: list = []
    probe_calls, _ = mock_messages
    validate_calls, _ = mock_validate

    real_probe = cli.check_anthropic_messages
    real_check = cli.check_provider

    def wrapped_probe(profile, key, **kwargs):
        order.append(("probe", profile.name))
        return real_probe(profile, key, **kwargs)

    def wrapped_check(profile, key, **kwargs):
        order.append(("validate", profile.name))
        return real_check(profile, key, **kwargs)

    monkeypatch.setattr(cli, "check_anthropic_messages", wrapped_probe)
    monkeypatch.setattr(cli, "check_provider", wrapped_check)

    rc = run(["--home-base", str(home_base), *ALL_HARNESSES])
    assert rc == 0
    assert sorted(name for name, _ in probe_calls) == ["azure", "llm-gateway"]
    assert sorted(name for name, _ in validate_calls) == ["azure", "llm-gateway"]
    # both probes precede both validations
    assert [kind for kind, _ in order] == ["probe", "probe", "validate", "validate"]
    out = capsys.readouterr().out
    assert "anthropic: llm-gateway: Anthropic messages API supported at" in out
    assert "anthropic: azure: Anthropic messages API supported at" in out


def test_probe_skipped_when_claude_not_selected(
    keys_env, home_base, mock_validate, mock_messages
) -> None:
    rc = run(["--home-base", str(home_base), "--harness", "pi,opencode"])
    assert rc == 0
    calls, _ = mock_messages
    assert calls == []


def test_probe_skipped_with_no_verify(keys_env, home_base, mock_validate, mock_messages) -> None:
    """--no-verify skips the probe; claude is configured optimistically."""
    rc = run(["--home-base", str(home_base), "--harness", "claude", "--no-verify"])
    assert rc == 0
    calls, _ = mock_messages
    assert calls == []
    doc = json.loads((home_base / ".claude/settings.json").read_text("utf-8"))
    # heuristic mapping: spec base_url's trailing /v1 stripped
    assert doc["env"]["ANTHROPIC_BASE_URL"] == "https://llm-gateway.example/api"
    # the alias is present in the env file (optimistic configuration)
    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert 'export ANTHROPIC_AUTH_TOKEN="$LLM_GATEWAY_KEY"' in env_text


def test_probe_failure_leaves_claude_unconfigured(
    keys_env, home_base, mock_validate, mock_messages, capsys
) -> None:
    """A failed probe never fails the run — claude is just left unconfigured
    and gets no ANTHROPIC_AUTH_TOKEN alias."""
    _calls, outcomes = mock_messages
    outcomes.append(
        (
            False,
            "llm-gateway: no Anthropic messages API at "
            "https://llm-gateway.example/api/v1/messages (HTTP 404)",
            "",
        )
    )
    rc = run(["--home-base", str(home_base), "--harness", "claude,pi"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "claude will not be configured for provider 'llm-gateway'" in out
    assert (home_base / ".claude/settings.json").exists() is False
    # the pi config is still written
    assert (home_base / ".pi/agent/models.json").exists()
    # and the alias is omitted from the env file
    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert "ANTHROPIC_AUTH_TOKEN" not in env_text


def test_probe_supported_configures_derived_base_and_alias(
    keys_env, home_base, mock_validate, mock_messages
) -> None:
    """A supported provider drives the derived base URL and the env alias."""
    rc = run(["--home-base", str(home_base), "--harness", "claude"])
    assert rc == 0
    doc = json.loads((home_base / ".claude/settings.json").read_text("utf-8"))
    env = doc["env"]
    assert env["ANTHROPIC_BASE_URL"] == "https://llm-gateway.example/api"
    assert env["ANTHROPIC_MODEL"] == "example-org/model-a"
    env_text = (home_base / ".config/moat-harness-conf/env.sh").read_text("utf-8")
    assert 'export ANTHROPIC_AUTH_TOKEN="$LLM_GATEWAY_KEY"' in env_text
    assert env_text.count(KEY_GATEWAY) == 1  # alias is a reference, not a copy


def test_verbose_plan_lists_probe_gated_alias(
    keys_env, home_base, mock_validate, mock_messages, capsys
) -> None:
    """The verbose dry-run plan includes the ANTHROPIC_AUTH_TOKEN alias."""
    rc = run(["--home-base", str(home_base), "--harness", "claude", "--dry-run", "--verbose"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "export ANTHROPIC_AUTH_TOKEN=<derived>" in out
    assert KEY_GATEWAY not in out
