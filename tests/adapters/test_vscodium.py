"""vscodium adapter: mirrors the vscode adapter under ~/.config/VSCodium."""

from __future__ import annotations

import json
from pathlib import Path

from moat_harness_conf.adapters.vscodium import VscodiumAdapter
from tests.conftest import KEY_GATEWAY, assert_no_secret_outside_env_file

FIXTURE = Path(__file__).parent.parent / "fixtures/vscode_settings_existing.json"


def _run(home: Path, selections, dry_run=False):
    return VscodiumAdapter(home, selections, dry_run=dry_run).run()


def _settings_path(home: Path) -> Path:
    return home / ".config/VSCodium/User/settings.json"


def test_config_path_and_shape(home_base: Path, selections) -> None:
    report = _run(home_base, selections)
    assert report.ok
    path = _settings_path(home_base)
    assert path.exists()
    doc = json.loads(path.read_text("utf-8"))
    assert doc == {"window.dialogStyle": "custom"}
    assert report.parse_check == "ok"
    assert report.key_mode == "n/a"
    assert report.provider_status == {}
    assert_no_secret_outside_env_file(home_base, KEY_GATEWAY)


def test_merge_preserves_unrelated_settings(home_base: Path, selections) -> None:
    target = _settings_path(home_base)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(FIXTURE.read_text("utf-8"), encoding="utf-8")
    report = _run(home_base, selections)
    assert report.ok
    assert str(target) in report.files_updated
    doc = json.loads(target.read_text("utf-8"))
    assert doc["window.dialogStyle"] == "custom"
    assert doc["editor.fontSize"] == 14
    assert doc["workbench.colorTheme"] == "Default Dark Modern"
    assert report.backups, "pre-existing file must be backed up before first change"


def test_already_applied_file_untouched(home_base: Path, selections) -> None:
    original = '// prefs\n{\n    "window.dialogStyle": "custom",\n    "editor.fontSize": 12,\n}\n'
    target = _settings_path(home_base)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(original, encoding="utf-8")
    report = _run(home_base, selections)
    assert report.ok
    assert report.status == "no-change"
    assert not report.warnings
    assert not report.backups
    assert target.read_text("utf-8") == original


def test_idempotent(home_base: Path, selections) -> None:
    _run(home_base, selections)
    snapshot = _settings_path(home_base).read_bytes()
    second = _run(home_base, selections)
    assert second.status == "no-change"
    assert _settings_path(home_base).read_bytes() == snapshot


def test_dry_run_writes_nothing(home_base: Path, selections) -> None:
    report = _run(home_base, selections, dry_run=True)
    assert report.ok
    assert not _settings_path(home_base).exists()
