"""Summary content shared by every UI mode, plus its plain-text rendering.

The *content* of the tables (providers, harnesses) is built once here as
:class:`TableModel` value objects; each UI mode renders them its own way
(aligned text for the plain flow, Rich tables for the live view and the
full-screen wizard's summary panel). This keeps the flows harmonized: the
same rows and columns everywhere, only the rendering differs.

No Rich import here — the plain flow and this module work without it; the
Rich renderers live in ``ui/live.py``/``ui/tui.py`` which already require it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Sequence, Tuple

from ..home import mask_key
from ..models import AdapterReport, PipelineOutcome, ProviderProfile


@dataclass
class TableModel:
    """Content of one table: headers plus rows of plain strings."""

    headers: List[str]
    rows: List[List[str]] = field(default_factory=list)


def render_text_table(model: TableModel) -> str:
    """Render a :class:`TableModel` as an aligned plain-text table."""
    widths = [len(header) for header in model.headers]
    for row in model.rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    header_line = "  ".join(
        header.ljust(width) for header, width in zip(model.headers, widths)
    ).rstrip()
    separator = "  ".join("-" * width for width in widths)
    lines = [header_line, separator]
    for row in model.rows:
        lines.append("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    return "\n".join(lines)


def providers_table_model(
    profiles: Sequence[Any],
    configured_names: Sequence[str],
) -> TableModel:
    """``provider | status`` for every selected provider (specification order).

    ``profiles`` are the selected provider profiles (anything with a
    ``name`` attribute — duck-typed so tests can pass lightweight stand-ins).
    """
    configured = set(configured_names)
    return TableModel(
        headers=["provider", "status"],
        rows=[
            [profile.name, "configured" if profile.name in configured else "skipped"]
            for profile in profiles
        ],
    )


def harness_table_model(
    reports: Sequence[AdapterReport],
    selected_providers: Sequence[str],
    dry_run: bool,
    verbose: bool,
) -> TableModel:
    """One row per harness (brief) or one per harness x provider (verbose).

    Brief columns: ``harness | status | providers``. Verbose columns:
    ``harness | provider | status | key mode | parse | files / backups``.
    Failed harnesses get a ``FAILED`` row carrying the error. Statuses are
    ``WOULD ``-prefixed in dry runs.
    """
    prefix = "WOULD " if dry_run else ""
    if not verbose:
        rows = []
        for report in reports:
            if not report.ok:
                rows.append([report.harness, "FAILED", report.error or ""])
                continue
            configured = ", ".join(report.provider_status) or "-"
            rows.append([report.harness, f"{prefix}{report.status}", configured])
        return TableModel(headers=["harness", "status", "providers"], rows=rows)
    rows = []
    for report in reports:
        if not report.ok:
            rows.append([report.harness, "(all)", "FAILED", "-", "-", report.error or ""])
            continue
        files = "; ".join(report.files_created + report.files_updated + report.files_unchanged)
        backups = "; ".join(report.backups)
        detail = files + (f" [backup: {backups}]" if backups else "")
        for provider in selected_providers:
            status = report.provider_status.get(provider, "-")
            rows.append(
                [
                    report.harness,
                    provider,
                    f"{prefix}{status}",
                    report.key_mode,
                    report.parse_check,
                    detail,
                ]
            )
    return TableModel(
        headers=["harness", "provider", f"{prefix}status", "key mode", "parse", "files / backups"],
        rows=rows,
    )


def env_rc_status_lines(outcome: PipelineOutcome, dry_run: bool) -> List[str]:
    """Env-file and rc-file status lines (verbose detail; empty in dry runs)."""
    if dry_run or outcome.env_report is None:
        return []
    var_names = ", ".join(var for var, _masked in outcome.env_report.entries)
    lines = [
        f"env file: {env_status_label(outcome.env_report.status)}: "
        f"{outcome.env_report.path} (sets {var_names})",
        "rc files in the home base:",
    ]
    lines.extend(f"  {rc.path}: {rc_status_label(rc.status)}" for rc in outcome.rc_reports)
    return lines


def render_summary(
    reports: Sequence[AdapterReport],
    selected_providers: Sequence[str],
    dry_run: bool,
) -> str:
    """Render the full summary table and notes as text (plain verbose block)."""
    lines: List[str] = [""]
    lines.append(f"=== moat-harness-conf summary{' (dry run)' if dry_run else ''} ===")
    lines.append(
        render_text_table(harness_table_model(reports, selected_providers, dry_run, verbose=True))
    )

    warnings = [w for r in reports for w in r.warnings]
    notes = [n for r in reports for n in r.manual_notes]
    if warnings:
        lines.append("")
        lines.append("Warnings:")
        for w in warnings:
            lines.append(f"  ! {w}")
    if notes:
        lines.append("")
        lines.append("Manual actions:")
        for n in notes:
            lines.append(f"  * {n}")

    return "\n".join(lines)


def render_brief_summary(
    reports: Sequence[AdapterReport],
    selected_providers: Sequence[str],
    dry_run: bool,
) -> str:
    """Render the concise default summary: what was configured, nothing more.

    The home base is announced before the key prompts, so it is not repeated
    here. The ``Providers:`` line marks the default; the harness table (one
    row per harness with the providers actually configured for it and the
    aggregate status) carries the outcome. Failures are always shown.
    Warnings, manual-action notes, and per-provider detail are ``--verbose``
    material.
    """
    lines: List[str] = [""]
    lines.append(f"=== moat-harness-conf summary{' (dry run)' if dry_run else ''} ===")
    lines.append(
        "Providers: "
        + ", ".join(
            f"{name} (default)" if i == 0 else name for i, name in enumerate(selected_providers)
        )
    )
    lines.append("")
    lines.append(
        render_text_table(harness_table_model(reports, selected_providers, dry_run, verbose=False))
    )
    return "\n".join(lines)


_RC_STATUS_LABELS = {
    "created": "created",
    "appended": "modified (source block appended)",
    "no-change": "no-change (source block already present)",
    "would-create": "would create",
    "would-append": "would modify (append source block)",
}

_ENV_STATUS_LABELS = {
    "created": "created",
    "updated": "modified",
    "no-change": "no-change",
    "would-create": "would create",
    "would-update": "would modify",
}


def env_status_label(status: str) -> str:
    """Human-readable status for the managed env file (created/modified/…)."""
    return _ENV_STATUS_LABELS.get(status, status)


def rc_status_label(status: str) -> str:
    """Human-readable status for an rc file (created/modified in the home base)."""
    return _RC_STATUS_LABELS.get(status, status)


def print_key_sources(selections: Sequence[Tuple[ProviderProfile, str]]) -> str:
    """Human-readable, masked list of which env vars carry which keys."""
    out = []
    for profile, key in selections:
        out.append(f"  {profile.api_key_env}={mask_key(key)} ({profile.name})")
    return "\n".join(out)
