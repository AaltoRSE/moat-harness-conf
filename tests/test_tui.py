"""Full-screen wizard tests (headless Textual pilot).

The app is exercised with ``App.run_test()`` (headless driver): screens can
be driven with ``pilot.press`` and the pipeline is replaced with a stub so
the tests stay hermetic — the real pipeline is covered end to end by the
plain-flow tests in ``test_cli.py``.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import List, Optional, Sequence

import pytest
from textual.containers import VerticalScroll
from textual.widgets import Input

from moat_harness_conf.cli import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION
from moat_harness_conf.home import EnvFileReport
from moat_harness_conf.models import AdapterReport, PipelineOutcome, ProviderProfile
from moat_harness_conf.ui import PlainUi
from moat_harness_conf.ui.reporting import harness_table_model, render_text_table
from moat_harness_conf.ui.tui import (
    HEADER_MIN_HEIGHT,
    HEADER_MIN_WIDTH,
    SummaryScreen,
    VerificationScreen,
    WizardApp,
)
from tests.conftest import ENV_GATEWAY, KEY_GATEWAY
from tests.test_interactions import _profile


class _Recorder:
    """Stub pipeline: records the call, renders the summary, returns.

    Mirrors the real pipeline's contract (``_configure_and_report`` renders
    ``ui.summary`` itself), so the wizard's summary panel is exercised.
    """

    def __init__(self, exit_code: int = EXIT_OK) -> None:
        self.calls: List[tuple] = []
        self.exit_code = exit_code

    def __call__(self, args, ui, home_base, selections, harness_names):
        self.calls.append((args, ui, home_base, list(selections), list(harness_names)))
        outcome = PipelineOutcome(
            exit_code=self.exit_code,
            home_base=home_base,
            reports=[
                AdapterReport(
                    harness="pi",
                    status="created",
                    provider_status={s.profile.name: "created" for s in selections},
                )
            ],
            configured_names=[s.profile.name for s in selections],
            env_report=EnvFileReport(
                path=home_base / ".config/moat-harness-conf/env.sh", status="created"
            ),
        )
        ui.summary(outcome, args.dry_run, args.verbose)
        return outcome


def _app(
    profiles: Sequence[ProviderProfile],
    recorder: _Recorder,
    home_base: Optional[str] = None,
    env_key: bool = True,
    monkeypatch: Optional[pytest.MonkeyPatch] = None,
) -> WizardApp:
    if monkeypatch is not None:
        if env_key:
            monkeypatch.setenv(ENV_GATEWAY, KEY_GATEWAY)
        else:
            monkeypatch.delenv(ENV_GATEWAY, raising=False)
    args = argparse.Namespace(
        home_base=home_base,
        init_home_dir=False,
        dry_run=True,
        no_verify=True,
        verbose=False,
        debug=False,
        plain=False,
    )
    return WizardApp(
        args=args,
        profiles=profiles,
        harness_names=["pi"],
        pipeline=recorder,
    )


async def _wait_for(predicate, timeout: float = 10.0) -> None:
    import asyncio

    for _ in range(int(timeout / 0.05)):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached before timeout")


async def test_intro_then_no_questions_when_home_base_given(monkeypatch) -> None:
    """Home base from the flag: intro → confirm → verification gate, no input UI."""
    recorder = _Recorder()
    app = _app([_profile()], recorder, home_base="/tmp/hb-given", monkeypatch=monkeypatch)
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro → worker starts
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm provider (key from the environment)
        await _wait_for(lambda: app.outcome is not None)
        assert isinstance(app.screen, VerificationScreen)
        await pilot.press("enter")  # verification gate → summary view
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate → exit
    assert app.return_value == EXIT_OK
    assert recorder.calls, "pipeline stub was not called"
    _args, _ui, home_base, selections, harnesses = recorder.calls[0]
    assert str(home_base) == "/tmp/hb-given"
    assert [s.profile.name for s in selections] == ["llm-gateway"]
    assert harnesses == ["pi"]
    assert app.outcome is not None and app.outcome.exit_code == EXIT_OK


async def test_home_base_question_when_unresolvable(monkeypatch) -> None:
    """No home base anywhere: the wizard asks, then continues with the answer."""
    recorder = _Recorder()
    app = _app([_profile()], recorder, home_base=None, monkeypatch=monkeypatch)
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro
        await _wait_for(
            lambda: (
                isinstance(app.screen, type(app.screen))
                and app.screen.__class__.__name__ == "HomeBaseScreen"
            )
        )
        app.screen.query_one("#hb-input", Input).value = "/tmp/hb-asked"
        await pilot.press("enter")
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm provider
        await _wait_for(lambda: app.outcome is not None)
        await pilot.press("enter")  # verification gate
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate
    _args, _ui, home_base, _selections, _harnesses = recorder.calls[0]
    assert str(home_base) == "/tmp/hb-asked"


async def test_key_screen_for_missing_env_key(monkeypatch) -> None:
    """No env key: the KeyScreen appears; the typed value reaches the pipeline."""
    recorder = _Recorder()
    profile = _profile(api_key_env=ENV_GATEWAY)
    app = _app([profile], recorder, home_base="/tmp/hb", env_key=False, monkeypatch=monkeypatch)
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm
        await _wait_for(lambda: app.screen.__class__.__name__ == "KeyScreen")
        key_input = app.screen.query_one("#key-input", Input)
        assert key_input.password is True
        key_input.value = KEY_GATEWAY
        await pilot.press("enter")
        await _wait_for(lambda: app.outcome is not None)
        await pilot.press("enter")  # verification gate
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate
    _args, _ui, _home, selections, _harnesses = recorder.calls[0]
    assert selections[0].key == KEY_GATEWAY


async def test_declined_provider_skips_pipeline_inputs(monkeypatch) -> None:
    """Declining the only provider: pipeline never runs, outcome is exit 0."""
    recorder = _Recorder()
    app = _app([_profile()], recorder, home_base="/tmp/hb", env_key=False, monkeypatch=monkeypatch)
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("n")  # decline
        await _wait_for(lambda: app.outcome is not None)
        progress = app.screen
        assert isinstance(progress, VerificationScreen)
        # the messages area carries the outcome message
        line_texts = [str(w.render()) for w in progress.query(".line")]
        assert any("No providers were configured" in t for t in line_texts)
        await pilot.press("enter")  # verification gate → summary view
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        summary = app.screen
        assert isinstance(summary, SummaryScreen)
        assert summary.providers_model is not None
        assert summary.providers_model.rows == [["llm-gateway", "skipped"]]
        await pilot.press("enter")  # summary gate → exit
    assert recorder.calls == []
    assert app.outcome is not None and app.outcome.exit_code == EXIT_OK


async def test_info_messages_render_inside_panels(monkeypatch) -> None:
    """question_message/api_key_message appear on their respective panels."""
    recorder = _Recorder()
    profile = _profile(
        api_key_env=ENV_GATEWAY,
        info_messages={
            "question_message": "question-note",
            "api_key_message": "key-note",
        },
    )
    app = _app([profile], recorder, home_base="/tmp/hb", env_key=False, monkeypatch=monkeypatch)
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await _wait_for(
            lambda: any("question-note" in str(w.render()) for w in app.screen.query(".panel-note"))
        )
        await pilot.press("enter")  # confirm
        await _wait_for(lambda: app.screen.__class__.__name__ == "KeyScreen")
        await _wait_for(
            lambda: any("key-note" in str(w.render()) for w in app.screen.query(".panel-note"))
        )
        app.screen.query_one("#key-input", Input).value = KEY_GATEWAY
        await pilot.press("enter")  # key submitted
        await _wait_for(lambda: app.outcome is not None)
        await pilot.press("enter")  # verification gate
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate


async def test_header_hidden_on_small_terminals(monkeypatch) -> None:
    """Below the minimum size the shared header is hidden; above, shown."""
    recorder = _Recorder()
    app = _app([_profile()], recorder, home_base="/tmp/hb", monkeypatch=monkeypatch)
    async with app.run_test(size=(HEADER_MIN_WIDTH - 10, 15)) as pilot:
        await pilot.press("enter")  # intro
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm (key from the environment)
        await _wait_for(lambda: app.outcome is not None)
        progress = app.screen
        assert isinstance(progress, VerificationScreen)
        assert progress.query_one("#moat-header").display is False
        await pilot.resize_terminal(HEADER_MIN_WIDTH + 10, HEADER_MIN_HEIGHT + 10)
        await pilot.pause()
        assert progress.query_one("#moat-header").display is True
        await pilot.press("enter")  # verification gate → summary
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate


async def test_tui_error_lines_collected_and_shown(monkeypatch) -> None:
    """Errors posted via the TuiUi appear on the board and are collected."""
    recorder = _Recorder(exit_code=EXIT_USAGE)

    def failing_pipeline(args, ui, home_base, selections, harness_names):
        ui.error("error: something failed")
        return PipelineOutcome(exit_code=EXIT_USAGE, home_base=home_base)

    app = _app([_profile()], recorder, home_base="/tmp/hb", monkeypatch=monkeypatch)
    app._pipeline = failing_pipeline  # test seam: swap the stub pipeline
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm (key from the environment)
        await _wait_for(lambda: app.outcome is not None)
        progress = app.screen
        assert isinstance(progress, VerificationScreen)
        line_texts = [str(w.render()) for w in progress.query(".line")]
        assert any("error: something failed" in t for t in line_texts)
        done_banner = progress.query_one("#done-banner")
        assert "exit code" in str(done_banner.render())
        await pilot.press("enter")  # verification gate
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate


async def test_intro_fits_without_scrolling_when_tall_enough(monkeypatch) -> None:
    """The intro panel hugs its content: no scrollbar once the terminal fits it.

    Below INTRO_MIN_HEIGHT the header is hidden first (buying a row for the
    body) and only then does the intro scroll; the verification screen keeps
    the normal HEADER_MIN_HEIGHT threshold.
    """
    from moat_harness_conf.ui.tui import INTRO_MIN_HEIGHT

    recorder = _Recorder()
    app = _app([_profile()], recorder, home_base="/tmp/hb", monkeypatch=monkeypatch)
    async with app.run_test(size=(100, INTRO_MIN_HEIGHT)) as pilot:
        await pilot.pause()
        scroll = app.screen.query_one("#intro-scroll", VerticalScroll)
        assert scroll.show_vertical_scrollbar is False
        assert app.screen.query_one("#moat-header").display is True

    recorder2 = _Recorder()
    app2 = _app([_profile()], recorder2, home_base="/tmp/hb", monkeypatch=monkeypatch)
    async with app2.run_test(size=(100, INTRO_MIN_HEIGHT - 1)) as pilot:
        await pilot.pause()
        intro = app2.screen
        # hiding the header frees one row: the body still fits (no scrollbar)
        assert intro.query_one("#moat-header").display is False
        assert intro.query_one("#intro-scroll", VerticalScroll).show_vertical_scrollbar is False

    recorder3 = _Recorder()
    app3 = _app([_profile()], recorder3, home_base="/tmp/hb", monkeypatch=monkeypatch)
    async with app3.run_test(size=(100, INTRO_MIN_HEIGHT - 2)) as pilot:
        await pilot.pause()
        intro = app3.screen
        assert intro.query_one("#moat-header").display is False
        assert intro.query_one("#intro-scroll", VerticalScroll).show_vertical_scrollbar is True


async def test_summary_view_shows_provider_and_harness_tables(monkeypatch) -> None:
    """The summary view carries the provider | status table and the summary.

    Same content as the plain flow: the provider table lists configured and
    skipped providers, the harness table carries the outcome, and no
    suppressed-detail hint is shown.
    """
    recorder = _Recorder()
    app = _app([_profile()], recorder, home_base="/tmp/hb", env_key=False, monkeypatch=monkeypatch)
    app.args.dry_run = False  # real run: the brief summary carries no hint extras
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm → KeyScreen (no env key)
        await _wait_for(lambda: app.screen.__class__.__name__ == "KeyScreen")
        app.screen.query_one("#key-input", Input).value = KEY_GATEWAY
        await pilot.press("enter")  # key submitted
        await _wait_for(lambda: app.outcome is not None)
        await pilot.press("enter")  # verification gate → summary view
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        # the summary waits: the gate's Enter must not trigger the summary's
        # exit binding from the same keypress (event left unconsumed)
        assert app.is_running
        summary = app.screen
        assert isinstance(summary, SummaryScreen)
        assert summary.providers_model is not None
        assert summary.providers_model.headers == ["provider", "status"]
        assert summary.providers_model.rows == [["llm-gateway", "configured"]]
        assert summary.harness_model is not None
        assert summary.harness_model.headers == ["harness", "status", "providers"]
        assert summary.harness_model.rows == [["pi", "created", "llm-gateway"]]
        assert summary.extras == []
        await pilot.press("enter")  # summary gate → exit
    assert app.return_value == EXIT_OK


async def test_verification_rows_seeded_skipped_with_no_verify(monkeypatch) -> None:
    """With --no-verify every selected provider's row starts skipped."""
    recorder = _Recorder()
    app = _app([_profile()], recorder, home_base="/tmp/hb", monkeypatch=monkeypatch)
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro → worker starts
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm (key from the environment)
        await _wait_for(lambda: app.outcome is not None)
        progress = app.screen
        assert isinstance(progress, VerificationScreen)
        expected = {"llm-gateway": "skipped (--no-verify)"}
        await _wait_for(lambda: progress.verification_rows == expected)
        await pilot.press("enter")  # verification gate → summary view
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate
    assert app.return_value == EXIT_OK


async def test_verification_table_tracks_stages(monkeypatch) -> None:
    """Verification stage events update the per-provider endpoint table."""
    recorder = _Recorder()

    def verifying_pipeline(args, ui, home_base, selections, harness_names):
        ui.stage_start("validate", "llm-gateway")
        ui.stage_result("validate", "llm-gateway", "llm-gateway: /models OK (2 models)", ok=True)
        # the Anthropic probe is not part of the endpoint verification table
        ui.stage_result("anthropic", "llm-gateway", "anthropic: ok", ok=True)
        outcome = PipelineOutcome(
            exit_code=EXIT_OK,
            home_base=home_base,
            reports=[
                AdapterReport(
                    harness="pi", status="created", provider_status={"llm-gateway": "created"}
                )
            ],
            configured_names=["llm-gateway"],
        )
        ui.summary(outcome, args.dry_run, args.verbose)
        return outcome

    app = _app([_profile()], recorder, home_base="/tmp/hb", monkeypatch=monkeypatch)
    app.args.no_verify = False  # rows start pending, then verify via the stages
    app._pipeline = verifying_pipeline  # test seam: swap the stub pipeline
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro → worker starts
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm (key from the environment)
        await _wait_for(lambda: app.outcome is not None)
        progress = app.screen
        assert isinstance(progress, VerificationScreen)
        await _wait_for(lambda: progress.verification_rows == {"llm-gateway": "verified"})
        await pilot.press("enter")  # verification gate → summary view
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate


async def test_verification_failure_marks_row_and_keeps_detail(monkeypatch) -> None:
    """A failed validation marks the row failed and keeps the detail line."""
    recorder = _Recorder()

    def failing_pipeline(args, ui, home_base, selections, harness_names):
        ui.stage_start("validate", "llm-gateway")
        ui.stage_result(
            "validate",
            "llm-gateway",
            "llm-gateway: cannot reach https://gateway.example/v1/models (network hint)",
            ok=False,
        )
        ui.error("error: provider validation failed; refusing to write configs")
        return PipelineOutcome(exit_code=EXIT_VALIDATION, home_base=home_base)

    app = _app([_profile()], recorder, home_base="/tmp/hb", monkeypatch=monkeypatch)
    app.args.no_verify = False
    app._pipeline = failing_pipeline  # test seam: swap the stub pipeline
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("enter")  # intro → worker starts
        await _wait_for(lambda: app.screen.__class__.__name__ == "ConfirmProviderScreen")
        await pilot.press("enter")  # confirm (key from the environment)
        await _wait_for(lambda: app.outcome is not None)
        progress = app.screen
        assert isinstance(progress, VerificationScreen)
        await _wait_for(lambda: progress.verification_rows == {"llm-gateway": "failed"})
        line_texts = [str(w.render()) for w in progress.query(".line")]
        assert any("cannot reach" in t for t in line_texts)
        assert any("refusing to write configs" in t for t in line_texts)
        done_banner = progress.query_one("#done-banner")
        assert "exit code" in str(done_banner.render())
        await pilot.press("enter")  # verification gate → summary view
        await _wait_for(lambda: isinstance(app.screen, SummaryScreen))
        await pilot.press("enter")  # summary gate


def test_plain_summary_parity_with_wizard_models(capsys) -> None:
    """The plain block and the wizard's tables carry the same content."""
    outcome = PipelineOutcome(
        exit_code=EXIT_OK,
        home_base=Path("/tmp/hb"),
        reports=[
            AdapterReport(
                harness="pi", status="created", provider_status={"llm-gateway": "created"}
            )
        ],
        configured_names=["llm-gateway"],
    )
    PlainUi().summary(outcome, dry_run=False, verbose=False)
    out = capsys.readouterr().out
    assert "=== moat-harness-conf summary ===" in out
    assert "pi" in out and "created" in out
    assert "harness" in out and "providers" in out  # header row
    model = harness_table_model(
        outcome.reports, outcome.configured_names, dry_run=False, verbose=False
    )
    assert render_text_table(model) in out  # the wizard renders the same rows
