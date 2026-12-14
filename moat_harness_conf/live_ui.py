"""Live-updating terminal view (Rich).

Selected by :func:`moat_harness_conf.ui.select_ui` when stdin and stdout are
both TTYs and neither ``--plain`` nor ``--debug`` was given. A status panel
at the bottom of the terminal updates in place as discovery, the Anthropic
messages probe, endpoint validation, and the harness adapters progress —
each stage/adapter becomes one row that goes from a spinner to its outcome.
Static messages (notes, the verbose plan) print above the panel; the final
summary is rendered as a Rich table.

Content parity guarantee: every message the plain flow prints also reaches
the user here — as lines above the panel or in the summary tables. Only the
*rendering* differs; no information is dropped or added. Secrets are never
handled by this module (it receives masked strings and reports only).

Rich is imported at module top: this module is loaded lazily by
``select_ui`` so the plain flow and the startup dependency guard keep
working without it.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import List, Optional, Sequence

from rich.console import Console, RenderableType
from rich.live import Live
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from .models import AdapterReport, PipelineOutcome
from .reporting import TableModel, env_rc_status_lines, harness_table_model
from .ui import _BANNER


def rich_table_from_model(model: TableModel, title: Optional[str] = None) -> Table:
    """Render a :class:`reporting.TableModel` as a Rich table.

    Shared by the live view and the wizard's summary panel so both show the
    same columns and rows as the plain flow's text tables. Columns fold
    (wrap) instead of eliding when the terminal is narrow, so cell content
    stays fully visible.
    """
    table = Table(title=title, title_justify="left")
    for header in model.headers:
        table.add_column(header, overflow="fold")
    for row in model.rows:
        table.add_row(*row)
    return table


#: Style for each aggregate adapter status in the panel and the tables.
_STATUS_STYLES = {
    "created": "green",
    "updated": "cyan",
    "no-change": "dim",
    "failed": "red",
}


@dataclass
class _Entry:
    """One row of the live status panel."""

    stage: str
    subject: str
    line: str = ""
    status: str = "running"
    style: str = "dim"
    done: bool = False


class LiveUi:
    """Rich-powered UI: an in-place status panel plus table summaries.

    Implements the :class:`moat_harness_conf.ui.Ui` protocol. The ``Live``
    region starts lazily on the first progress event (all interactive
    prompts happen before any HTTP stage, so prompts never race the panel)
    and is stopped before the summary, before error output, and by
    :meth:`finish` — the last panel state remains in the scrollback.
    """

    def __init__(self, console: Optional[Console] = None) -> None:
        self.console = console if console is not None else Console()
        self._entries: List[_Entry] = []
        self._live: Optional[Live] = None

    # -- panel management --------------------------------------------------

    def _index(self, stage: str, subject: str) -> Optional[int]:
        for i, entry in enumerate(self._entries):
            if entry.stage == stage and entry.subject == subject:
                return i
        return None

    def _ensure_live(self) -> None:
        """Start the live region on first use (idempotent)."""
        if self._live is None:
            self._live = Live(
                self._panel(),
                console=self.console,
                refresh_per_second=4,
                transient=False,
            )
            self._live.start()

    def _refresh(self) -> None:
        if self._live is not None:
            self._live.update(self._panel())

    def _panel(self) -> Table:
        """Rebuild the status panel from the current entries."""
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="dim")
        grid.add_column(style="bold")
        grid.add_column()
        grid.add_column()
        for entry in self._entries:
            status_cell: RenderableType
            if not entry.done:
                status_cell = Spinner("dots", text=Text("running", style="dim"))
            else:
                status_cell = Text(entry.status, style=entry.style)
            grid.add_row(entry.stage, entry.subject, status_cell, Text(entry.line))
        return grid

    def _stop(self) -> None:
        """Stop the live region; the last panel state stays in scrollback."""
        if self._live is not None:
            self._live.stop()
            self._live = None

    def _upsert(self, entry: _Entry) -> None:
        """Insert or replace the row identified by (stage, subject)."""
        index = self._index(entry.stage, entry.subject)
        if index is None:
            self._entries.append(entry)
        else:
            self._entries[index] = entry

    # -- lines (printed above the panel) ------------------------------------

    def banner(self) -> None:
        """Print the startup banner (same text as the plain flow)."""
        self.console.print(Text(_BANNER))

    def say(self, line: str = "") -> None:
        """Print one line above the panel (or like print, if not started)."""
        self.console.print(Text(line))

    def error(self, line: str) -> None:
        """Stop the panel, then print one error line on stderr."""
        self._stop()
        print(line, file=sys.stderr)

    def plan(self, lines: Sequence[str]) -> None:
        """Print the resolution-plan lines above the panel."""
        for line in lines:
            self.console.print(Text(line))

    # -- progress events (panel rows) ---------------------------------------

    def stage_start(self, stage: str, subject: str) -> None:
        """Add a running (spinner) row for the stage."""
        self._ensure_live()
        self._upsert(_Entry(stage=stage, subject=subject))
        self._refresh()

    def stage_result(self, stage: str, subject: str, line: str, ok: bool) -> None:
        """Complete a stage row with its outcome; the line is also printed."""
        self._ensure_live()
        self._upsert(
            _Entry(
                stage=stage,
                subject=subject,
                line=line,
                status="ok" if ok else "failed",
                style="green" if ok else "red",
                done=True,
            )
        )
        self._refresh()

    def stage_failed(self, stage: str, subject: str) -> None:
        """Mark a stage failed (detail arrives via error())."""
        self._ensure_live()
        self._upsert(_Entry(stage=stage, subject=subject, status="failed", style="red", done=True))
        self._refresh()

    def harness_start(self, name: str) -> None:
        """Add a running row for the ``name`` adapter."""
        self._ensure_live()
        self._upsert(_Entry(stage="configure", subject=name))
        self._refresh()

    def harness_end(self, report: AdapterReport) -> None:
        """Complete the adapter row: status plus configured providers."""
        self._ensure_live()
        if report.ok:
            line = ", ".join(report.provider_status) or "-"
            style = _STATUS_STYLES.get(report.status, "green")
        else:
            line = report.error or ""
            style = "red"
        self._upsert(
            _Entry(
                stage="configure",
                subject=report.harness,
                line=line,
                status=report.status,
                style=style,
                done=True,
            )
        )
        self._refresh()

    # -- final output --------------------------------------------------------

    def table(self, model: TableModel) -> None:
        """Print a content table as a Rich table above the panel."""
        self.console.print(rich_table_from_model(model))

    def summary(self, outcome: PipelineOutcome, dry_run: bool, verbose: bool) -> None:
        """Stop the panel and print the summary block as Rich tables.

        Same content as the plain renderers (they share the
        ``reporting.py`` table models): the ``Providers:`` line and the
        harness table by default; the full per-provider table plus warnings,
        manual-action notes, and the env/rc lines with ``verbose``.
        """
        self._stop()
        title = "moat-harness-conf summary" + (" (dry run)" if dry_run else "")
        if not verbose:
            providers_line = ", ".join(
                f"{name} (default)" if i == 0 else name
                for i, name in enumerate(outcome.configured_names)
            )
            self.console.print(Text(f"Providers: {providers_line}"))
            self.console.print(
                rich_table_from_model(
                    harness_table_model(
                        outcome.reports, outcome.configured_names, dry_run, verbose=False
                    ),
                    title=title,
                )
            )
            return
        self.console.print(
            rich_table_from_model(
                harness_table_model(
                    outcome.reports, outcome.configured_names, dry_run, verbose=True
                ),
                title=title,
            )
        )
        warnings = [w for r in outcome.reports for w in r.warnings]
        notes = [n for r in outcome.reports for n in r.manual_notes]
        if warnings:
            self.console.print(Text(""))
            self.console.print(Text("Warnings:"))
            for warning in warnings:
                self.console.print(Text(f"  ! {warning}"))
        if notes:
            self.console.print(Text(""))
            self.console.print(Text("Manual actions:"))
            for note in notes:
                self.console.print(Text(f"  * {note}"))
        for line in env_rc_status_lines(outcome, dry_run):
            self.console.print(Text(line))

    def finish(self) -> None:
        """Release the terminal (idempotent)."""
        self._stop()
