"""vscode adapter — configures VS Code-family user ``settings.json``.

RESEARCH findings (verified against the vscode source in ``harness_src/vscode``):

* VS Code resolves its user-data directory on Linux as ``$XDG_CONFIG_HOME ||
  ~/.config`` joined with the product name (``nameShort`` from ``product.json``)
  — ``src/vs/platform/environment/node/userDataPath.ts``,
  ``getDefaultUserDataPath()``. User-level settings live at
  ``<user-data-dir>/User/settings.json`` (``environmentService.ts``:
  ``appSettingsHome = <userDataDir>/User``; ``userDataProfile.ts``: default
  profile ``settingsResource = joinPath(location, 'settings.json')``).
* Therefore: ``<home-base>/.config/Code/User/settings.json`` for VS Code
  (product name "Code") and — for the vscodium harness —
  ``<home-base>/.config/VSCodium/User/settings.json`` (product name
  "VSCodium"; both paths verified against installed copies on the development
  machine). Inside the moat container the home base is mounted at the home
  path, so these are exactly the files the editors read by default.
* ``window.dialogStyle`` is a registered user setting with enum values
  ``native``/``custom``, default ``native``, scope ``APPLICATION``
  (user-level only) — ``src/vs/workbench/electron-browser/desktop.contribution.ts``.
* VS Code parses ``settings.json`` as JSONC: line comments, block comments,
  and trailing commas are tolerated (``src/vs/base/common/json.ts``). Python's
  ``json`` is not. This adapter therefore:
  - leaves a file **byte-for-byte untouched** when every managed setting
    already holds its target value (comments and all — no backup, no rewrite);
  - otherwise parses it, stripping JSONC comments/trailing commas if strict
    JSON parsing fails, records a warning (the rewrite cannot preserve them;
    the timestamped backup created next to the file keeps the original), and
    rewrites the file as plain JSON;
  - fails without writing anything when the file cannot be parsed even after
    stripping (merging into an unparseable file could destroy user data).

This adapter configures a tool inside the moat container, not an LLM harness:
it takes no providers, writes no keys, and reports an empty provider table.
It rides the normal pipeline like every other adapter (the provider selections
are accepted and simply unused) and is configured whenever its harness name is
selected.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import _base
from ._base import AdapterReport

#: Settings the adapter owns, with their target values. Re-asserted on every
#: run; a file in which every managed setting already holds its target value
#: is left untouched. New settings for the VS Code family are added here.
MANAGED_SETTINGS: Dict[str, Any] = {"window.dialogStyle": "custom"}


def _strip_jsonc(text: str) -> str:
    """Return ``text`` with JSONC comments and trailing commas removed.

    VS Code tolerates JSONC in ``settings.json`` (line comments, block
    comments, trailing commas); Python's ``json`` does not. String literals
    are respected: comment markers inside strings are preserved. The result
    is only fed to ``json.loads`` by the caller, which validates it.
    """
    out: List[str] = []
    i = 0
    n = len(text)
    in_string = False
    in_line_comment = False
    in_block_comment = False
    #: Last significant (non-whitespace) character emitted in normal state —
    #: used to drop a comma immediately preceding a closing brace/bracket.
    last_significant = ""
    while i < n:
        ch = text[i]
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append(ch)
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and i + 1 < n and text[i + 1] == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
                last_significant = '"'
            i += 1
            continue
        # Normal state.
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            in_block_comment = True
            i += 2
            continue
        if ch in "}]":
            if last_significant == ",":
                # Trailing comma: remove it and any whitespace after it.
                while out and out[-1] in " \t\r\n":
                    out.pop()
                if out and out[-1] == ",":
                    out.pop()
            out.append(ch)
            last_significant = ch
            i += 1
            continue
        if not ch.isspace():
            last_significant = ch
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_settings(raw: str) -> Tuple[Dict[str, Any], bool]:
    """Parse ``settings.json`` content; return ``(document, stripped)``.

    ``stripped`` is True when the content only parsed after JSONC comments
    and trailing commas were removed — the caller must warn, because a
    rewrite of the document cannot preserve them. Raises ``ValueError`` when
    the content is not parseable even after stripping (the adapter then fails
    without writing anything).
    """
    if not raw.strip():
        return {}, False
    try:
        parsed = json.loads(raw)
    except ValueError:
        stripped_text = _strip_jsonc(raw)
        try:
            parsed = json.loads(stripped_text)
        except ValueError as exc:
            raise ValueError(
                f"unparseable even as JSONC (after comment/comma stripping): {exc}"
            ) from exc
        return _ensure_object(parsed), True
    return _ensure_object(parsed), False


def _ensure_object(parsed: Any) -> Dict[str, Any]:
    """Reject non-object top-level documents (settings.json must be an object)."""
    if not isinstance(parsed, dict):
        raise ValueError("expected a JSON object at the top level")
    return parsed


def _parse_check(raw_path: str) -> None:
    """Post-write parse check: the written file must be valid JSON."""
    with open(raw_path, encoding="utf-8") as fh:
        json.load(fh)


class VscodeFamilyAdapter(_base.Adapter):
    """Shared implementation for VS Code-family editors (vscode, vscodium)."""

    #: Settings directory relative to the home base (e.g. ".config/Code/User").
    settings_dir: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self.settings_dir:
            raise ValueError(f"{type(self).__name__} must set a settings directory")

    def run(self) -> AdapterReport:
        report = AdapterReport(harness=self.name, key_mode="n/a")
        try:
            path = self.home_base / self.settings_dir / "settings.json"
            self.dbg(f"config path: {path}")
            self._merge_settings(path, report)
        except Exception as exc:
            report.error = str(exc)
            report.status = "failed"
        self._finalize_status(report)
        return report

    # ------------------------------------------------------------------

    def _merge_settings(self, path: Path, report: AdapterReport) -> None:
        """Merge the managed settings into ``settings.json``.

        Managed keys are re-asserted (overridden) on every run — but only
        rewritten when their value actually differs. A file that already
        holds every managed value is left untouched (idempotent re-runs,
        comments preserved).
        """
        raw = path.read_text(encoding="utf-8") if path.exists() else ""
        if raw:
            try:
                doc, stripped = _parse_settings(raw)
            except ValueError as exc:
                # Refuse to write: merging into an unparseable file could
                # destroy user data; the user fixes the file manually.
                self.dbg(f"unparseable settings file, refusing to write: {path}")
                report.error = f"{path}: {exc}"
                return
            if all(doc.get(key) == value for key, value in MANAGED_SETTINGS.items()):
                self.dbg(f"unchanged (all managed settings already applied): {path}")
                report.files_unchanged.append(str(path))
                return
        else:
            doc = {}
            stripped = False
        for key, value in MANAGED_SETTINGS.items():
            doc[key] = value
        if stripped:
            message = (
                f"{self.label}: {path} contained JSONC syntax (comments and/or "
                "trailing commas) that plain JSON cannot preserve; it was removed "
                "to write the managed setting. The backup created next to the "
                "file preserves the original."
            )
            report.warnings.append(message)
            self.dbg(f"jsonc stripped before rewrite: {path}")
        self._write_text(path, self._dump_json(doc), report, parse_check=_parse_check)


class VscodeAdapter(VscodeFamilyAdapter):
    """VS Code harness (see module docstring for research findings)."""

    name = "vscode"
    label = "vscode"
    settings_dir = ".config/Code/User"
