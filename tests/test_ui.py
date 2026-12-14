"""UI layer tests: mode selection, PlainUi output, LiveUi content parity.

The plain flow must stay byte-compatible with the historical print() output
(the existing cli/reporting tests pin that end to end); these tests pin the
selection rules and check that the live view carries the same *content*
(rendering may differ). LiveUi is exercised with a non-terminal console, so
Rich renders plain text into a buffer: transient lines appear immediately,
the panel on stop().
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace as Namespace

import pytest
from rich.console import Console

from moat_harness_conf.home import EnvFileReport
from moat_harness_conf.models import AdapterReport, PipelineOutcome
from moat_harness_conf.ui import PlainUi, select_ui
from moat_harness_conf.ui.live import LiveUi
from moat_harness_conf.ui.reporting import providers_table_model


def _buffer_console() -> tuple[Console, io.StringIO]:
    buffer = io.StringIO()
    return Console(file=buffer, width=120), buffer


def _report(**overrides) -> AdapterReport:
    """A representative successful report (pi, two providers)."""
    fields = {
        "harness": "pi",
        "status": "created",
        "files_created": [".pi/agent/models.json", ".pi/agent/settings.json"],
        "key_mode": "env-ref",
        "parse_check": "ok",
        "provider_status": {"llm-gateway": "created", "azure": "created"},
    }
    fields.update(overrides)
    return AdapterReport(**fields)


def _outcome(dry_run: bool = False, **report_overrides) -> PipelineOutcome:
    """A representative outcome (one successful pi report)."""
    return PipelineOutcome(
        exit_code=0,
        home_base=None,
        reports=[_report(**report_overrides)],
        configured_names=["llm-gateway", "azure"],
        env_report=EnvFileReport(
            path=Path("/tmp/base/.config/moat-harness-conf/env.sh"), status="created"
        ),
    )


# ----------------------------------------------------------------------
# select_ui
# ----------------------------------------------------------------------


def test_select_live_on_tty() -> None:
    """Both streams a TTY and no overrides → the live view."""
    assert isinstance(select_ui(True, True, debug=False, plain=False), LiveUi)


def test_select_plain_overrides() -> None:
    """--plain and --debug each force the plain flow."""
    assert isinstance(select_ui(True, True, debug=True, plain=False), PlainUi)
    assert isinstance(select_ui(True, True, debug=False, plain=True), PlainUi)
    assert isinstance(select_ui(True, True, debug=True, plain=True), PlainUi)


def test_select_plain_without_tty() -> None:
    """Pipes/redirects on either stream get the plain flow (backup path)."""
    assert isinstance(select_ui(False, True, debug=False, plain=False), PlainUi)
    assert isinstance(select_ui(True, False, debug=False, plain=False), PlainUi)
    assert isinstance(select_ui(False, False, debug=False, plain=False), PlainUi)


# ----------------------------------------------------------------------
# PlainUi
# ----------------------------------------------------------------------


def test_plain_banner_text(capsys) -> None:
    """The banner text is unchanged (ASCII art + description)."""
    PlainUi().banner()
    out = capsys.readouterr().out
    assert "m o a t - h a r n e s s - c o n f" in out
    assert "Leave a key prompt empty to skip that provider" in out


def test_plain_say_and_error_streams(capsys) -> None:
    """say() goes to stdout, error() to stderr."""
    ui = PlainUi()
    ui.say("hello")
    ui.say("")
    ui.error("error: boom")
    captured = capsys.readouterr()
    assert captured.out == "hello\n\n"
    assert captured.err == "error: boom\n"


def test_plain_stage_result_prints_line(capsys) -> None:
    """stage_result prints the outcome line; start/failed are silent (parity)."""
    ui = PlainUi()
    ui.stage_start("discover", "gateway")
    ui.stage_result("discover", "gateway", "discover: models: ok (3 models)", ok=True)
    ui.stage_failed("discover", "gateway")
    ui.stage_result("validate", "gateway", "validate: models: failed (401)", ok=False)
    assert capsys.readouterr().out == (
        "discover: models: ok (3 models)\nvalidate: models: failed (401)\n"
    )


def test_plain_plan_and_summary_match_renderers(capsys) -> None:
    """plan() prints its lines; summary() delegates to the text renderers."""
    ui = PlainUi()
    ui.plan(["RC files:", "  /x/.bashrc: create"])
    ui.summary(_outcome(dry_run=False), dry_run=False, verbose=True)
    out = capsys.readouterr().out
    assert "RC files:" in out
    assert "  /x/.bashrc: create" in out
    assert "=== moat-harness-conf summary ===" in out
    assert "llm-gateway" in out and "azure" in out
    assert "env-ref" in out and "parse" in out
    # verbose carries the env/rc status lines (real run)
    assert "env file: created:" in out and "rc files in the home base:" in out


def test_plain_summary_brief_carries_provider_table(capsys) -> None:
    """Brief summary: headered harness table, no suppressed-detail hint; table()."""
    ui = PlainUi()
    ui.table(
        providers_table_model(
            [Namespace(name="llm-gateway"), Namespace(name="azure")], ["llm-gateway"]
        )
    )
    ui.summary(_outcome(dry_run=True), dry_run=True, verbose=False)
    out = capsys.readouterr().out
    assert "provider" in out and "status" in out
    assert "configured" in out and "skipped" in out
    assert "harness" in out and "WOULD created" in out
    assert "hidden" not in out
    assert "env/rc file status lines" not in out
    # a wet-run brief with warnings/notes shows no hint either
    warned = _outcome(dry_run=False, warnings=["w1"], manual_notes=["n1"])
    PlainUi().summary(warned, dry_run=False, verbose=False)
    out = capsys.readouterr().out
    assert "hidden" not in out
    assert "--verbose" not in out


# ----------------------------------------------------------------------
# LiveUi (non-terminal console → plain text in a buffer)
# ----------------------------------------------------------------------


def test_live_lines_print_above_panel() -> None:
    """say() lines appear in order; the final panel state is left on stop()."""
    console, buffer = _buffer_console()
    ui = LiveUi(console=console)
    ui.banner()
    ui.say("Home base: /tmp/base")
    ui.stage_start("discover", "gateway")
    ui.stage_result("discover", "gateway", "discover: models: ok (3 models)", ok=True)
    ui.finish()
    out = buffer.getvalue()
    assert "m o a t - h a r n e s s - c o n f" in out
    assert "Home base: /tmp/base" in out
    assert "discover: models: ok (3 models)" in out  # panel row detail
    assert "discover" in out and "gateway" in out and "ok" in out


def test_live_harness_rows_and_summary_brief() -> None:
    """Adapter rows reach the panel; the brief summary table carries them."""
    console, buffer = _buffer_console()
    ui = LiveUi(console=console)
    ui.harness_start("pi")
    ui.harness_end(_report())
    ui.table(providers_table_model([Namespace(name="llm-gateway")], ["llm-gateway"]))
    ui.summary(_outcome(dry_run=False), dry_run=False, verbose=False)
    out = buffer.getvalue()
    assert "Providers: llm-gateway (default), azure" in out
    assert "moat-harness-conf summary" in out
    assert "pi" in out and "created" in out
    assert "llm-gateway, azure" in out  # providers actually configured
    assert "provider" in out and "configured" in out  # the providers table


def test_live_summary_verbose_and_dry_run() -> None:
    """Verbose table shows files/key mode; dry-run prefixes with WOULD."""
    console, buffer = _buffer_console()
    ui = LiveUi(console=console)
    ui.summary(_outcome(dry_run=True), dry_run=True, verbose=True)
    out = buffer.getvalue()
    assert "WOULD created" in out
    assert "env-ref" in out
    assert ".pi/agent/models.json" in out
    assert "(dry run)" in out


def test_live_summary_failed_report_and_notes() -> None:
    """Failed harnesses and (verbose) warnings/manual notes are not dropped."""
    console, buffer = _buffer_console()
    ui = LiveUi(console=console)
    failing = _report(harness="codex", status="failed", error="parse check failed: bad toml")
    failing.warnings.append("legacy profile block present")
    failing.manual_notes.append("add providers manually to .aider.conf.yml")
    ui.harness_start("codex")
    ui.harness_end(failing)
    failing_outcome = PipelineOutcome(
        exit_code=4,
        home_base=None,
        reports=[failing],
        configured_names=["llm-gateway"],
        env_report=EnvFileReport(
            path=Path("/tmp/base/.config/moat-harness-conf/env.sh"), status="created"
        ),
    )
    ui.summary(failing_outcome, dry_run=False, verbose=True)
    out = buffer.getvalue()
    assert "FAILED" in out
    assert "parse check failed: bad toml" in out
    assert "Warnings:" in out and "legacy profile block present" in out
    assert "Manual actions:" in out and "add providers manually" in out


def test_live_error_stops_panel_and_writes_stderr() -> None:
    """error() releases the terminal first, then prints on stderr."""
    console, buffer = _buffer_console()
    ui = LiveUi(console=console)
    ui.stage_start("validate", "gateway")
    ui.error("error: provider validation failed")
    out = buffer.getvalue()
    assert "error: provider validation failed" not in out  # stderr, not stdout
    assert "validate" in out  # the panel's last state remains
    ui2 = LiveUi(console=console)  # a fresh live region may start afterwards
    ui2.say("recovered")
    assert "recovered" in buffer.getvalue()


def test_live_upsert_replaces_row_for_same_stage() -> None:
    """Re-running a stage for the same subject updates one row, not two."""
    console, buffer = _buffer_console()
    ui = LiveUi(console=console)
    ui.stage_start("discover", "gateway")
    ui.stage_result("discover", "gateway", "discover: models: ok (3 models)", ok=True)
    ui.stage_start("discover", "gateway")
    ui.stage_result("discover", "gateway", "discover: models: ok (5 models)", ok=True)
    ui.finish()
    out = buffer.getvalue()
    assert "discover: models: ok (5 models)" in out
    assert "discover: models: ok (3 models)" not in out


# ----------------------------------------------------------------------
# Content parity between the two flows
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "exercise",
    ["stages", "summary"],
)
def test_plain_and_live_carry_the_same_content(exercise: str, capsys) -> None:
    """Every message of the plain flow also appears in the live flow."""
    plain = PlainUi()
    console, buffer = _buffer_console()
    live = LiveUi(console=console)

    def exercise_ui(ui) -> None:
        if exercise == "stages":
            ui.stage_result("validate", "gateway", "validate: models: ok", ok=True)
            ui.table(providers_table_model([Namespace(name="gateway")], ["gateway"]))
        else:
            ui.summary(_outcome(dry_run=False), dry_run=False, verbose=False)
        ui.finish()  # real runs always reach this (summary/error paths)

    exercise_ui(plain)
    plain_out = capsys.readouterr().out
    exercise_ui(live)
    live_out = buffer.getvalue()
    if exercise == "stages":
        expected = ["validate: models: ok", "configured"]
    else:
        expected = [
            "Providers: llm-gateway (default), azure",
            "moat-harness-conf summary",
            "created",
        ]
    for needle in expected:
        assert needle in plain_out
        assert needle in live_out
