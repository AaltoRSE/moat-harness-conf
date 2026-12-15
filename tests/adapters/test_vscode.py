"""vscode adapter: fresh-home creation, merge into existing, JSONC handling,
idempotency, dry-run."""

from __future__ import annotations

import json
from pathlib import Path

from moat_harness_conf.adapters.vscode import VscodeAdapter, _strip_jsonc
from tests.conftest import KEY_GATEWAY, assert_no_secret_outside_env_file

FIXTURE = Path(__file__).parent.parent / "fixtures/vscode_settings_existing.json"


def _run(home: Path, selections, dry_run=False):
    return VscodeAdapter(home, selections, dry_run=dry_run).run()


def _settings_path(home: Path) -> Path:
    return home / ".config/Code/User/settings.json"


def test_fresh_home_creates_settings(home_base: Path, selections) -> None:
    report = _run(home_base, selections)
    assert report.ok
    assert report.status == "created"
    path = _settings_path(home_base)
    assert path.exists()
    doc = json.loads(path.read_text("utf-8"))
    assert doc == {"window.dialogStyle": "custom"}
    assert report.parse_check == "ok"
    assert report.key_mode == "n/a"
    assert report.provider_status == {}
    # the adapter writes no keys at all
    assert_no_secret_outside_env_file(home_base, KEY_GATEWAY)


def test_merge_preserves_unrelated_settings(home_base: Path, selections) -> None:
    target = _settings_path(home_base)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(FIXTURE.read_text("utf-8"), encoding="utf-8")
    report = _run(home_base, selections)
    assert report.ok
    assert str(target) in report.files_updated
    doc = json.loads(target.read_text("utf-8"))
    # moat-managed key set, every unrelated key preserved
    assert doc["window.dialogStyle"] == "custom"
    assert doc["editor.fontSize"] == 14
    assert doc["workbench.colorTheme"] == "Default Dark Modern"
    assert doc["[python]"]["editor.defaultFormatter"] == "ms-python.python"
    assert report.backups, "pre-existing file must be backed up before first change"


def test_already_applied_file_untouched(home_base: Path, selections) -> None:
    """A JSONC file already holding the target value is left byte-for-byte
    untouched: no rewrite, no backup, no comment-stripping warning."""
    original = (
        "// my prefs\n"
        "{\n"
        '    "window.dialogStyle": "custom", // keep\n'
        '    "editor.fontSize": 12,\n'
        "}\n"
    )
    target = _settings_path(home_base)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(original, encoding="utf-8")
    report = _run(home_base, selections)
    assert report.ok
    assert report.status == "no-change"
    assert not report.warnings
    assert not report.backups
    assert target.read_text("utf-8") == original


def test_jsonc_stripped_with_warning_when_change_needed(home_base: Path, selections) -> None:
    """A JSONC file without the managed setting is rewritten as plain JSON;
    the warning points at the backup, which preserves the original text."""
    original = (
        "// my prefs\n"
        "{\n"
        '    "editor.fontSize": 12, /* keep */\n'
        '    "[python]": {\n'
        '        "editor.formatOnSave": true,\n'
        "    },\n"
        "}\n"
    )
    target = _settings_path(home_base)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(original, encoding="utf-8")
    report = _run(home_base, selections)
    assert report.ok
    assert str(target) in report.files_updated
    doc = json.loads(target.read_text("utf-8"))
    assert doc["window.dialogStyle"] == "custom"
    assert doc["editor.fontSize"] == 12
    assert doc["[python]"]["editor.formatOnSave"] is True
    assert any("JSONC" in w for w in report.warnings)
    assert report.backups, "backup must preserve the original JSONC text"
    assert report.backups[0].endswith(".bak-") or ".bak-" in report.backups[0]
    assert Path(report.backups[0]).read_text("utf-8") == original


def test_trailing_comma_only_also_warns(home_base: Path, selections) -> None:
    """No comments, but a trailing comma: stripped too (with warning)."""
    original = '{\n    "editor.fontSize": 12,\n}\n'
    target = _settings_path(home_base)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(original, encoding="utf-8")
    report = _run(home_base, selections)
    assert report.ok
    doc = json.loads(target.read_text("utf-8"))
    assert doc["window.dialogStyle"] == "custom"
    assert doc["editor.fontSize"] == 12
    assert report.warnings


def test_unparseable_file_fails_without_writing(home_base: Path, selections) -> None:
    """A corrupt settings file fails the adapter; the file is not touched."""
    original = "{ not json at all ]"
    target = _settings_path(home_base)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(original, encoding="utf-8")
    report = _run(home_base, selections)
    assert not report.ok
    assert report.status == "failed"
    assert report.error and "settings.json" in report.error
    assert target.read_text("utf-8") == original
    assert not report.backups


def test_changed_value_is_reasserted(home_base: Path, selections) -> None:
    """A manually changed managed value is set back on the next run."""
    target = _settings_path(home_base)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"window.dialogStyle": "native"}), encoding="utf-8")
    report = _run(home_base, selections)
    assert report.ok
    assert json.loads(target.read_text("utf-8"))["window.dialogStyle"] == "custom"


def test_idempotent_second_run(home_base: Path, selections) -> None:
    _run(home_base, selections)
    snapshot = _settings_path(home_base).read_bytes()
    second = _run(home_base, selections)
    assert second.status == "no-change"
    assert not second.backups
    assert _settings_path(home_base).read_bytes() == snapshot


def test_dry_run_writes_nothing(home_base: Path, selections) -> None:
    report = _run(home_base, selections, dry_run=True)
    assert report.ok
    assert not _settings_path(home_base).exists()


def test_strip_jsonc_preserves_strings() -> None:
    """Comment markers and trailing-comma patterns inside string values
    survive the stripper."""
    text = '{"a": "x // y /* z */, ", "b": [1, 2,], } // tail\n'
    assert json.loads(_strip_jsonc(text)) == {"a": "x // y /* z */, ", "b": [1, 2]}
