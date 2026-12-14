"""Full-screen terminal wizard (Textual).

Selected when stdin *and* stdout are TTYs and neither ``--plain`` nor
``--debug`` was given (see ``cli._run_fullscreen``). The app captures the
whole terminal (alternate screen buffer — the previous content is restored
on exit) and walks through one panel per interaction, entered in the middle
of the screen:

1. :class:`IntroScreen` — the moat intro; Enter continues.
2. :class:`HomeBaseScreen` — home-base question (only when not resolvable
   from ``--home-base``/``--init-home-dir``/environment).
3. Per provider: :class:`ConfirmProviderScreen` (y/n; Enter = yes) and,
   when the key is not in the environment, :class:`KeyScreen` (hidden
   input; empty answer skips the provider). Provider ``info_messages``
   texts are displayed inside the respective panels.
4. :class:`VerificationScreen` — endpoint verification: the pipeline
   (discovery, Anthropic probe, validation, adapters, env/rc writes) runs
   in a Textual thread worker while the view shows one row per selected
   provider — verified, failed, or skipped (``--no-verify``) — plus a
   compact messages area for notes/warnings/errors; a completion banner
   gates the continuation.
5. :class:`SummaryScreen` — the summary view (provider/harness tables,
   extras) after the user continues; Enter exits the wizard.

A shared header banner is shown only when the terminal exceeds
``HEADER_MIN_WIDTH``/``HEADER_MIN_HEIGHT``; smaller terminals show the bare
panels. The summary lives entirely inside the wizard — after the app
exits, the alternate screen is restored and nothing is left behind.

Threading model: the pipeline runs as a Textual thread worker
(``run_worker(..., thread=True)``). All UI mutation goes through
``app.call_from_thread``; blocking questions push their screen on the UI
thread and wait on a ``threading.Event`` (``WizardApp.ask_blocking``) —
``push_screen(..., wait_for_dismiss=True)`` cannot be used from a thread
worker (it needs a running event loop). The worker imports the flow logic
(``collect_keys``, exit codes) from ``cli`` lazily: ``cli`` imports this
module only inside ``_run_fullscreen``, so there is no import cycle.
"""

from __future__ import annotations

import argparse
import contextlib
import threading
from pathlib import Path
from typing import Callable, ClassVar, Dict, List, Optional, Sequence

from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import Footer, Input, Static

from .home import resolve_home_base
from .live_ui import rich_table_from_model
from .logging_setup import get_logger
from .models import AdapterReport, PipelineOutcome, ProviderProfile
from .reporting import TableModel, env_rc_status_lines, harness_table_model
from .ui import _BANNER

logger = get_logger(__name__)

#: The shared header banner is only shown on terminals at least this large;
#: smaller windows see the bare panels.
HEADER_MIN_WIDTH = 60
HEADER_MIN_HEIGHT = 20

#: Smallest terminal (rows) where the intro panel fits without scrolling:
#: the banner renders 33 lines at the panel's text width, plus one hint line,
#: the panel borders and padding.
INTRO_MIN_HEIGHT = 39

HEADER_TEXT = "moat-harness-conf — configure coding harnesses for LLM providers"


class MoatScreen(Screen):
    """Base screen: size-gated header, centered panel body, footer.

    Subclasses implement :meth:`_body` (the widgets placed inside the
    centered panel). The header carries the shared banner and is hidden on
    terminals below the minimum size (``on_resize`` re-evaluates).
    """

    BINDINGS: ClassVar[List[BindingType]] = []

    #: Minimum terminal height for showing the shared header; screens with a
    #: taller body (the intro) override this so their content always fits
    #: without scrolling whenever the terminal can hold it all.
    _min_height: int = HEADER_MIN_HEIGHT

    def compose(self) -> ComposeResult:
        yield Static(HEADER_TEXT, id="moat-header")
        with Vertical(id="center"), Vertical(id="panel"):
            yield from self._body()
        yield Footer()

    def _body(self) -> ComposeResult:
        """The panel content (implemented by subclasses)."""
        yield Static("")

    def on_mount(self) -> None:
        self._update_header_visibility()

    def on_resize(self) -> None:
        self._update_header_visibility()

    def _update_header_visibility(self) -> None:
        """Show the shared header only on large-enough terminals."""
        try:
            header = self.query_one("#moat-header", Static)
        except NoMatches:
            return
        header.display = (
            self.size.height >= self._min_height and self.size.width >= HEADER_MIN_WIDTH
        )

    def _home_line(self, home_base: Optional[Path]) -> Optional[Static]:
        """A one-line reminder of where the configuration will be written."""
        if home_base is None:
            return None
        return Static(f"Home base: {home_base}", classes="panel-note")


class IntroScreen(MoatScreen):
    """The moat intro: banner, tool description, Enter to continue."""

    BINDINGS: ClassVar[List[BindingType]] = [("enter", "continue", "Continue")]

    #: Terminals this short cannot hold the whole banner; hide the header so
    #: the intro fits (scrolling starts below INTRO_MIN_HEIGHT).
    _min_height = INTRO_MIN_HEIGHT

    def _body(self) -> ComposeResult:
        with VerticalScroll(id="intro-scroll"):
            yield Static(_BANNER)
        yield Static("Press Enter to continue", id="continue-hint")

    def action_continue(self) -> None:
        self.dismiss(True)


class HomeBaseScreen(MoatScreen):
    """Question panel: where the home base directory is."""

    def __init__(self) -> None:
        super().__init__()
        self.answer: Optional[str] = None

    def _body(self) -> ComposeResult:
        yield Static("Home base directory", id="panel-title")
        yield Static(
            "The harness configurations are written under this directory. "
            "It becomes $HOME inside the containers.",
            id="panel-note",
        )
        yield Input(placeholder="Path to the home base directory", id="hb-input")
        yield Static("Enter to confirm — leave empty to abort", id="panel-hint")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)


class ConfirmProviderScreen(MoatScreen):
    """Question panel: configure this provider? (Enter/y = yes, n = no)."""

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("enter", "yes", "Yes"),
        Binding("y", "yes", "Yes"),
        Binding("n", "no", "No"),
    ]

    def __init__(self, profile: ProviderProfile, home_base: Optional[Path]) -> None:
        super().__init__()
        self._profile = profile
        self._home_base = home_base

    def _body(self) -> ComposeResult:
        home_line = self._home_line(self._home_base)
        if home_line is not None:
            yield home_line
        message = self._profile.info_messages.get("question_message", "")
        if message and message.strip():
            yield Static(message, classes="panel-note")
        yield Static(
            f"Configure provider '{self._profile.name}' ({self._profile.display_name})? [Y/n]",
            id="panel-title",
        )

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class KeyScreen(MoatScreen):
    """Question panel: the provider's API key (hidden input; empty skips)."""

    def __init__(self, profile: ProviderProfile, home_base: Optional[Path]) -> None:
        super().__init__()
        self._profile = profile
        self._home_base = home_base

    def _body(self) -> ComposeResult:
        home_line = self._home_line(self._home_base)
        if home_line is not None:
            yield home_line
        message = self._profile.info_messages.get("api_key_message", "")
        if message and message.strip():
            yield Static(message, classes="panel-note")
        yield Static(
            f"API key for {self._profile.name} ({self._profile.api_key_env}) — leave empty to skip",
            id="panel-title",
        )
        yield Input(password=True, placeholder="paste the API key", id="key-input")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())


#: Style per verification status shown in the endpoint table.
_VERIFICATION_STYLES: Dict[str, str] = {
    "pending": "dim",
    "verifying…": "yellow",
    "verified": "green",
    "failed": "red",
    "skipped (--no-verify)": "dim",
}


class VerificationScreen(MoatScreen):
    """Endpoint verification view: one row per selected provider.

    Shows whether each provider's endpoint was verified (the ``/models``
    call during model discovery or validation), failed, or was skipped
    because ``--no-verify`` was given. The pipeline (discovery, Anthropic
    probe, validation, adapters, env/rc writes) runs in a Textual thread
    worker and updates the rows through :class:`TuiUi`; notes, warnings,
    and errors stream to a compact messages area below the table. When the
    pipeline finishes, the view stops at a completion gate; Enter continues
    to the summary view (:class:`SummaryScreen`). Updates may arrive from
    the pipeline worker before the screen is mounted; they are queued
    (``_when_ready``) and replayed on mount.
    """

    def __init__(self) -> None:
        super().__init__()
        self._pending: List[Callable[[], None]] = []
        self._order: List[str] = []
        self._rows: Dict[str, str] = {}
        self.finished = False
        self.exit_code: Optional[int] = None

    def compose(self) -> ComposeResult:
        yield Static(HEADER_TEXT, id="moat-header")
        with Vertical(id="center"), Vertical(id="panel"):
            yield Static("Endpoint verification", id="panel-title")
            yield Static("", id="verify-table")
            yield VerticalScroll(id="messages")
        yield Static("", id="done-banner")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#done-banner", Static).display = False
        for op in self._pending:
            op()
        self._pending.clear()
        self._update_header_visibility()

    # -- worker-facing operations (called on the UI thread) ----------------

    def _when_ready(self, op: Callable[[], None]) -> None:
        """Run ``op`` now if mounted, otherwise queue it for on_mount."""
        if self.is_mounted:
            op()
        else:
            self._pending.append(op)

    # -- endpoint verification rows ------------------------------------------

    def set_providers(self, names: Sequence[str], no_verify: bool) -> None:
        """Pre-seed one row per selected provider (specification order).

        Rows start as ``skipped (--no-verify)`` when ``--no-verify`` was
        given (no endpoint call will be made), ``pending`` otherwise.
        """
        self._order = list(names)
        self._rows = {name: ("skipped (--no-verify)" if no_verify else "pending") for name in names}
        self._rebuild()

    def row_verifying(self, name: str) -> None:
        """Mark the provider's endpoint check as in progress."""
        self._set_row(name, "verifying…")

    def row_verified(self, name: str) -> None:
        """Mark the provider's endpoint as verified."""
        self._set_row(name, "verified")

    def row_failed(self, name: str) -> None:
        """Mark the provider's endpoint check as failed."""
        self._set_row(name, "failed")

    @property
    def verification_rows(self) -> Dict[str, str]:
        """Current verification status per provider row (the table's state)."""
        return dict(self._rows)

    def _set_row(self, name: str, status: str) -> None:
        if name not in self._rows:
            self._order.append(name)
        self._rows[name] = status
        self._rebuild()

    def _rebuild(self) -> None:
        """Re-render the endpoint table from the current row state."""
        if not self.is_mounted:
            return
        holder = self.query_one("#verify-table", Static)
        table = Table(box=None, padding=(0, 2))
        table.add_column("provider")
        table.add_column("status")
        for name in self._order:
            status = self._rows.get(name, "pending")
            table.add_row(name, Text(status, style=_VERIFICATION_STYLES.get(status, "")))
        holder.update(table)

    # -- messages and the completion gate ------------------------------------

    def add_line(self, text: str, style: str = "") -> None:
        """Append one message line (note, warning, error) below the table."""
        container = self.query_one("#messages", VerticalScroll)
        container.mount(Static(Text(text, style=style if style else Style()), classes="line"))
        container.scroll_end(animate=False)

    def finish(self, code: int) -> None:
        """Show the completion banner and arm the continue-to-summary gate."""
        self.exit_code = code
        ok = code == 0
        banner = self.query_one("#done-banner", Static)
        text = (
            "Finished — press Enter to continue"
            if ok
            else f"Finished with errors (exit code {code}) — press Enter to continue"
        )
        banner.update(Text(text, style="green" if ok else "red"))
        banner.display = True
        self.finished = True

    def on_key(self, event) -> None:
        """Continue to the summary view once the pipeline has finished (Enter).

        The event is consumed: an unconsumed Enter keeps dispatching and
        would activate the summary screen's ``enter → exit`` binding from
        the same keypress — the summary would be dismissed the instant it
        appears instead of waiting for the user.
        """
        if self.finished and event.key == "enter" and self.exit_code is not None:
            app = self.app
            if isinstance(app, WizardApp):
                event.stop()
                event.prevent_default()
                app.continue_to_summary()


class SummaryScreen(MoatScreen):
    """The summary view: provider/harness tables and extras, Enter exits.

    Pushed when the user continues past the verification view's gate. Rendered
    from the content ``TuiUi.table``/``TuiUi.summary`` stored on the app —
    the same table models the plain flow renders as text.
    """

    BINDINGS: ClassVar[List[BindingType]] = [("enter", "exit_app", "Exit")]

    def __init__(
        self,
        providers_model: Optional[TableModel],
        harness_model: Optional[TableModel],
        extras: Sequence[str],
        exit_code: int,
    ) -> None:
        super().__init__()
        self.providers_model = providers_model
        self.harness_model = harness_model
        self.extras = list(extras)
        self.exit_code = exit_code

    def _body(self) -> ComposeResult:
        with VerticalScroll(id="summary-scroll"):
            if self.providers_model is not None and self.providers_model.rows:
                yield Static(rich_table_from_model(self.providers_model), classes="summary-table")
            if self.harness_model is not None and self.harness_model.rows:
                yield Static(
                    rich_table_from_model(self.harness_model, title="moat-harness-conf summary"),
                    classes="summary-table",
                )
            if self.extras:
                text = Text("")
                for i, line in enumerate(self.extras):
                    if i:
                        text.append("\n")
                    text.append(
                        line,
                        style="dim" if line.startswith(("Warnings:", "Manual")) else None,
                    )
                yield Static(text, classes="summary-table")
        yield Static("Press Enter to exit", id="continue-hint")

    def action_exit_app(self) -> None:
        self.app.exit(self.exit_code)


class TextualInteractions:
    """The questions as full-screen panels; blocks the worker until answered."""

    def __init__(self, app: WizardApp) -> None:
        self._app = app

    def ask_home_base(self) -> Optional[str]:
        """Ask for the home-base path (empty answer = unresolved)."""
        result = self._app.ask_blocking(HomeBaseScreen())
        return result if isinstance(result, str) else None

    def confirm_provider(self, profile: ProviderProfile) -> bool:
        """Ask whether to configure ``profile`` (Enter/y = yes)."""
        result = self._app.ask_blocking(ConfirmProviderScreen(profile, self._app.home_base))
        return bool(result)

    def ask_key(self, profile: ProviderProfile) -> Optional[str]:
        """Ask for the API key (hidden input); empty answer skips."""
        result = self._app.ask_blocking(KeyScreen(profile, self._app.home_base))
        text = result if isinstance(result, str) else ""
        return text.strip() or None


class TuiUi:
    """:class:`moat_harness_conf.ui.Ui` for the full-screen wizard's two views.

    Used from the pipeline worker thread. Endpoint-verification stage events
    (``discover``/``validate``) update the :class:`VerificationScreen` table
    — one row per selected provider: verified, failed, or skipped
    (``--no-verify``). Notes, warnings, and errors stream to the screen's
    compact messages area (the verbose dry-run plan is a plain/live-flow
    feature and is not shown in the wizard). The tables
    (``table``/``summary``) are *stored* on the app; the
    :class:`SummaryScreen` renders them when the user continues past the
    verification view's gate. Nothing is reprinted to the restored
    terminal.
    """

    def __init__(self, screen: VerificationScreen, dry_run: bool, verbose: bool) -> None:
        self._screen = screen
        self._dry_run = dry_run
        self._verbose = verbose
        self.errors: List[str] = []

    def _post(self, method: Callable, *args) -> None:
        # RuntimeError here means the app is shutting down; the process is
        # exiting anyway, so dropping the update is safe.
        with contextlib.suppress(RuntimeError):
            self._screen.app.call_from_thread(self._screen._when_ready, lambda: method(*args))

    def _wizard_app(self) -> WizardApp:
        app = self._screen.app
        if isinstance(app, WizardApp):
            return app
        raise RuntimeError("TuiUi used outside the wizard app")

    def banner(self) -> None:
        """No-op: the intro screen already showed the banner."""

    def say(self, line: str = "") -> None:
        """Stream one note/warning line to the messages area."""
        self._post(self._screen.add_line, line)

    def error(self, line: str) -> None:
        """Stream one error line to the messages area (collected for tests/debug)."""
        self.errors.append(line)
        self._post(self._screen.add_line, line, "red")

    def stage_start(self, stage: str, subject: str) -> None:
        """Mark the provider's verification row in progress (discover/validate)."""
        if stage in ("discover", "validate"):
            self._post(self._screen.row_verifying, subject)

    def stage_result(self, stage: str, subject: str, line: str, ok: bool) -> None:
        """Complete the provider's verification row: verified or failed.

        A failed validation's detail exists only in ``line`` (the generic
        abort error is printed separately), so it is also posted to the
        messages area. Non-verification stages (the Anthropic probe) are
        ignored — their outcome surfaces in the summary via the claude
        adapter's manual notes.
        """
        if stage not in ("discover", "validate"):
            return
        if ok:
            self._post(self._screen.row_verified, subject)
        else:
            self._post(self._screen.row_failed, subject)
            self._post(self._screen.add_line, line, "red")

    def stage_failed(self, stage: str, subject: str) -> None:
        """Mark the verification row failed (detail arrives via error())."""
        if stage in ("discover", "validate"):
            self._post(self._screen.row_failed, subject)

    def harness_start(self, name: str) -> None:
        """No-op: harness outcomes are summary content, not log lines."""

    def harness_end(self, report: AdapterReport) -> None:
        """No-op: harness outcomes are rendered in the summary view."""

    def plan(self, lines: Sequence[str]) -> None:
        """No-op: the verbose dry-run plan is a plain/live-flow feature."""

    def set_verification_providers(self, names: Sequence[str], no_verify: bool) -> None:
        """Pre-seed the verification table with the selected providers."""
        self._post(self._screen.set_providers, list(names), no_verify)

    def table(self, model: TableModel) -> None:
        """Store the ``provider | status`` table for the summary view."""
        self._wizard_app().summary_providers_model = model

    def summary(self, outcome: PipelineOutcome, dry_run: bool, verbose: bool) -> None:
        """Store the summary content (harness table + extras).

        Same content as the plain flow's block: the harness table (brief or
        verbose), plus warnings/manual notes and the env/rc status lines
        (verbose).
        """
        extras: List[str] = []
        if verbose:
            warnings = [w for r in outcome.reports for w in r.warnings]
            notes = [n for r in outcome.reports for n in r.manual_notes]
            if warnings:
                extras.append("Warnings:")
                extras.extend(f"  ! {w}" for w in warnings)
            if notes:
                extras.append("Manual actions:")
                extras.extend(f"  * {n}" for n in notes)
            extras.extend(env_rc_status_lines(outcome, dry_run))
        app = self._wizard_app()
        app.summary_harness_model = harness_table_model(
            outcome.reports, outcome.configured_names, dry_run, verbose
        )
        app.summary_extras = extras

    def finish(self) -> None:
        """No-op: the summary stays until the user leaves the exit gate."""


class WizardApp(App):
    """The moat-harness-conf full-screen wizard."""

    CSS = """
    #moat-header {
        dock: top;
        height: 1;
        content-align: center middle;
        background: $panel;
        color: $text-muted;
        text-style: bold;
    }
    #center {
        height: 1fr;
        align: center middle;
    }
    #panel {
        width: 80;
        max-width: 95%;
        height: auto;
        max-height: 100%;
        border: round $accent;
        padding: 1 2;
        background: $surface;
    }
    #panel-title {
        text-style: bold;
        margin-bottom: 1;
    }
    .panel-note, #panel-hint, #continue-hint {
        color: $text-muted;
        margin-bottom: 1;
    }
    #panel-hint {
        margin-top: 1;
    }
    #intro-scroll {
        height: auto;
        max-height: 1fr;
    }
    #verify-table {
        margin-bottom: 1;
    }
    #messages {
        height: auto;
        max-height: 10;
    }
    #summary-scroll {
        height: auto;
        max-height: 1fr;
    }
    .summary-table {
        margin-bottom: 1;
    }
    #done-banner {
        height: 1;
        content-align: center middle;
        background: $panel;
    }
    """

    def __init__(
        self,
        *,
        args: argparse.Namespace,
        profiles: Sequence[ProviderProfile],
        harness_names: Sequence[str],
        pipeline: Callable[[argparse.Namespace, TuiUi, Path, List, List[str]], PipelineOutcome],
    ) -> None:
        super().__init__()
        self.args = args
        self.profiles = list(profiles)
        self.harness_names = list(harness_names)
        self._pipeline = pipeline
        self.outcome: Optional[PipelineOutcome] = None
        self.home_base: Optional[Path] = None
        self._verification: Optional[VerificationScreen] = None
        #: Summary content stored by TuiUi.table/TuiUi.summary from the worker
        #: thread; the summary view renders it when the user continues.
        self.summary_providers_model: Optional[TableModel] = None
        self.summary_harness_model: Optional[TableModel] = None
        self.summary_extras: List[str] = []

    def continue_to_summary(self) -> None:
        """Leave the verification gate: show the summary view, or exit directly.

        When there is nothing to summarize (e.g. the home-base question
        aborted the run before any output), the app exits with the pipeline's
        exit code instead of showing an empty summary box.
        """
        from .cli import EXIT_OK  # late import: cli owns the exit codes

        code = self.outcome.exit_code if self.outcome is not None else EXIT_OK
        providers = self.summary_providers_model
        harness = self.summary_harness_model
        extras = self.summary_extras
        has_content = (
            (providers is not None and bool(providers.rows))
            or (harness is not None and bool(harness.rows))
            or bool(extras)
        )
        if not has_content:
            self.exit(code)
            return
        self.push_screen(SummaryScreen(providers, harness, extras, code))

    def on_mount(self) -> None:
        """Show the intro; the pipeline worker starts when it is dismissed."""

        def _start_worker(_result: object) -> None:
            self.run_worker(self._pipeline_worker, thread=True, exclusive=True, exit_on_error=False)

        self.push_screen(IntroScreen(), callback=_start_worker)

    # -- blocking questions (worker thread -> UI thread) --------------------

    def ask_blocking(self, screen: Screen) -> object:
        """Push ``screen`` and block the caller until it is dismissed.

        Runs in the pipeline worker thread: the push happens on the UI
        thread (``call_from_thread``), the answer arrives via the dismiss
        callback, and a ``threading.Event`` bridges the wait. Returns
        ``None`` if the app is shutting down before an answer arrives.
        """
        done = threading.Event()
        box: Dict[str, object] = {}

        def _callback(result: object) -> None:
            box["result"] = result
            done.set()

        self.call_from_thread(self.push_screen, screen, _callback)
        while not done.wait(0.2):
            if not self.is_running:
                return None
        return box.get("result")

    # -- the pipeline worker --------------------------------------------------

    def _pipeline_worker(self) -> None:
        """Run resolve → questions → pipeline; show the exit gate afterwards.

        Everything here runs in a Textual thread worker. UI mutations go
        through ``call_from_thread`` (via :class:`TuiUi` and
        :class:`TextualInteractions`); the flow logic (home-base resolution,
        ``collect_keys``) is the same code the plain flow uses.
        """
        from .cli import (  # late import: cli owns the flow logic (no import cycle)
            EXIT_CONFIG_WRITE,
            EXIT_OK,
            EXIT_USAGE,
            NO_PROVIDERS_MESSAGE,
            UsageError,
            announce_provider_status,
            collect_keys,
        )

        tui: Optional[TuiUi] = None
        try:
            verification = VerificationScreen()
            self._verification = verification
            self.call_from_thread(self.push_screen, verification)
            tui = TuiUi(verification, dry_run=self.args.dry_run, verbose=self.args.verbose)
            interactions = TextualInteractions(self)

            home_base = resolve_home_base(
                self.args.home_base,
                self.args.init_home_dir,
                prompt=interactions.ask_home_base,
            )
            self.home_base = home_base
            selections, skipped = collect_keys(
                self.profiles, stdin_is_tty=True, interactions=interactions
            )
            announce_provider_status(self.profiles, selections, skipped, tui)
            tui.set_verification_providers(
                [sel.profile.name for sel in selections], self.args.no_verify
            )
            if not selections:
                tui.say(NO_PROVIDERS_MESSAGE)
                outcome = PipelineOutcome(exit_code=EXIT_OK, home_base=home_base)
            else:
                if not self.args.dry_run:
                    home_base.mkdir(parents=True, exist_ok=True)
                outcome = self._pipeline(self.args, tui, home_base, selections, self.harness_names)
        except RuntimeError as exc:  # home base unresolved (empty answer)
            if tui is None:
                raise
            tui.error(f"error: {exc}")
            outcome = PipelineOutcome(exit_code=EXIT_USAGE)
        except UsageError as exc:
            if tui is None:
                raise
            tui.error(f"error: {exc}")
            outcome = PipelineOutcome(exit_code=EXIT_USAGE)
        except Exception as exc:  # unexpected — surface it, keep the app alive
            logger.debug("pipeline worker failed", exc_info=True)
            if tui is None:
                raise
            tui.error(f"error: {exc}")
            outcome = PipelineOutcome(exit_code=EXIT_CONFIG_WRITE)
        self.call_from_thread(self._pipeline_finished, outcome)

    def _pipeline_finished(self, outcome: PipelineOutcome) -> None:
        """Record the outcome and arm the exit gate (UI thread)."""
        self.outcome = outcome
        if self._verification is not None:
            self._verification.finish(outcome.exit_code)
