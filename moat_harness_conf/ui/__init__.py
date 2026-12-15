"""User-facing presentation layer: plain line-by-line output or a live view.

Every user-facing message goes through a :class:`Ui` implementation (the raw
interactive prompts are the only exception — they write to the terminal
directly, before any live view is active). Two implementations ship:

* :class:`PlainUi` — the classic line-by-line flow: one ``print()`` per
  message, byte-for-byte identical to the historical output. Used for
  non-TTY runs (pipes, redirection), with ``--plain``, and with ``--debug``
  (the debug trace and an in-place redraw fight over the terminal).
* :class:`moat_harness_conf.ui.live.LiveUi` — a Rich-powered view: a status
  panel that updates in place as discovery, the Anthropic probe, validation,
  and the adapters progress, plus the same summary content rendered as a
  table. Selected automatically when stdin and stdout are both TTYs.

The classic flow is deliberately kept as the fallback (pipes, CI-like use,
``--plain``): the program never *requires* a terminal. Selection logic lives
in :func:`select_ui`. Rich is imported lazily by :func:`select_ui` so that
the plain flow works even when the dependency check (which prints a remedy
and exits 2) has not run yet.
"""

from __future__ import annotations

import sys
from typing import Protocol, Sequence

from ..models import AdapterReport, PipelineOutcome
from .reporting import (
    TableModel,
    env_rc_status_lines,
    render_brief_summary,
    render_summary,
    render_text_table,
)

#: Printed once at the start of every run: ASCII art plus a short
#: description of what the tool does and how the key prompts behave
#: (an empty answer skips that provider). Pure presentation; moved here
#: from ``cli.py`` because it is presentation, not orchestration.
_BANNER = r"""
                                  |>>>
                                  |
                              _  _|_  _
                             |;|_|;|_|;|
                             \\.    .  /
                              \\:  .  /
                               ||:   |
                               ||:.  |
                               ||:  .|
                               ||: , |
                               ||:   |
                               ||: . |
                               ||: , |
                  __           ||:   |
                 |__|          ||: . |
    ~ ~~ ~ ~~ ~ ~~ ~ ~~ ~ ~~   ||: , |  ~ ~~ ~ ~~ ~ ~~ ~ ~~
                  m o a t - h a r n e s s - c o n f

   This tool configures agentic coding harnesses (pi, claude,
   codex, aider, goose, opencode, cline, oh-my-pi) for use with
   LLM providers, plus vscode/vscodium editor settings (no key).

   It has been designed to work with moat, that containerizes
   the agents. If you want to configure agents in your own home
   directory, run this tool with "--init-home-dir".

   Each provider is offered for configuration in turn; answer no
   to skip one. Keys are read from the environment when already
   set; otherwise the provider's key is requested once.
   Leave a key prompt empty to skip that provider. You can
   re-run the tool at any time to re-configure the harnesses.
"""


class Ui(Protocol):
    """Presentation interface implemented by every UI mode.

    The split between the methods mirrors the two kinds of information the
    tool emits: *lines* (banner, notes, errors, the plan, the summary) and
    *progress events* (stages such as discovery/validation per provider,
    adapters per harness) that a live view can render as updating rows.
    Plain implementations ignore the progress events; live implementations
    print the lines and animate the events.
    """

    def banner(self) -> None:
        """Print the startup banner (ASCII art + tool description)."""

    def say(self, line: str = "") -> None:
        """Print one user-facing line on stdout (notes, status lines, …)."""

    def error(self, line: str) -> None:
        """Print one error line on stderr."""

    def stage_start(self, stage: str, subject: str) -> None:
        """Mark a stage as started for ``subject`` (a provider or harness).

        ``stage`` is one of ``"discover"``, ``"anthropic"``, ``"validate"``,
        or ``"configure"``; ``subject`` is the provider/harness name.
        """

    def stage_result(self, stage: str, subject: str, line: str, ok: bool) -> None:
        """Complete a stage row; ``line`` is the human-readable outcome.

        Implementations that print lines must print ``line`` here — it is
        the only record of the outcome in the plain flow.
        """

    def stage_failed(self, stage: str, subject: str) -> None:
        """Mark a stage failed when no per-stage line is printed.

        The failure detail reaches the user via :meth:`error` instead, so
        line-printing implementations show nothing here.
        """

    def harness_start(self, name: str) -> None:
        """Mark the ``name`` adapter as running."""

    def harness_end(self, report: AdapterReport) -> None:
        """Record an adapter's finished report."""

    def plan(self, lines: Sequence[str]) -> None:
        """Print the resolution-plan lines (verbose mode)."""

    def table(self, model: TableModel) -> None:
        """Render a content table (e.g. the provider status table).

        Tables are built once in ``reporting.py`` and rendered in each
        mode's style — this is what keeps the flows harmonized.
        """

    def summary(self, outcome: PipelineOutcome, dry_run: bool, verbose: bool) -> None:
        """Render the final summary block (table + extras).

        ``outcome`` carries the reports, the configured providers, and the
        env/rc reports; ``dry_run``/``verbose`` select the WOULD prefixes
        and the brief-vs-verbose form.
        """

    def finish(self) -> None:
        """Release the terminal, if the implementation holds it."""


class PlainUi:
    """Classic line-by-line output — thin wrappers around ``print()``.

    Byte-for-byte identical to the historical output; used as the fallback
    for pipes/non-TTY runs and with ``--plain``/``--debug``.
    """

    def banner(self) -> None:
        """Print the startup banner."""
        print(_BANNER)

    def say(self, line: str = "") -> None:
        """Print one line on stdout."""
        print(line)

    def error(self, line: str) -> None:
        """Print one line on stderr."""
        print(line, file=sys.stderr)

    def stage_start(self, stage: str, subject: str) -> None:
        """No-op: the classic flow has no in-progress rows."""

    def stage_result(self, stage: str, subject: str, line: str, ok: bool) -> None:
        """Print the outcome line (the only record of it in this flow)."""
        print(line)

    def stage_failed(self, stage: str, subject: str) -> None:
        """No-op: the failure detail is printed by the caller via error()."""

    def harness_start(self, name: str) -> None:
        """No-op: adapter results appear in the final summary."""

    def harness_end(self, report: AdapterReport) -> None:
        """No-op: adapter results appear in the final summary."""

    def plan(self, lines: Sequence[str]) -> None:
        """Print the plan lines."""
        for line in lines:
            print(line)

    def table(self, model: TableModel) -> None:
        """Print the table as aligned plain text."""
        print(render_text_table(model))

    def summary(self, outcome: PipelineOutcome, dry_run: bool, verbose: bool) -> None:
        """Print the brief (default) or full verbose summary block."""
        if verbose:
            print(render_summary(outcome.reports, outcome.configured_names, dry_run))
            for line in env_rc_status_lines(outcome, dry_run):
                print(line)
        else:
            print(render_brief_summary(outcome.reports, outcome.configured_names, dry_run))

    def finish(self) -> None:
        """No-op: nothing to release."""


def select_ui(stdin_tty: bool, stdout_tty: bool, debug: bool, plain: bool) -> Ui:
    """Choose the UI mode.

    Live view only when stdin *and* stdout are TTYs, ``--debug`` was not
    given (the trace and the live redraw fight over the terminal) and
    ``--plain`` was not given. Everything else — pipes, redirection,
    automation — gets the classic plain flow.

    Rich is imported lazily so a missing installation surfaces through the
    startup dependency guard (exit code 2 with a remedy) instead of an
    import-time traceback; if it is still unreachable here, fall back to
    :class:`PlainUi`.
    """
    if debug or plain or not (stdin_tty and stdout_tty):
        return PlainUi()
    try:
        from .live import LiveUi
    except ImportError:
        return PlainUi()
    return LiveUi()
