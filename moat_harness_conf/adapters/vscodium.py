"""vscodium adapter — mirrors the vscode adapter under ``~/.config/VSCodium``.

RESEARCH findings: VSCodium resolves the same user-data layout as VS Code
(``src/vs/platform/environment/node/userDataPath.ts`` in the vscode source),
with product name "VSCodium" — user settings at
``<home-base>/.config/VSCodium/User/settings.json`` (verified against an
installed VSCodium on the development machine). Settings semantics are
identical to vscode (see the ``vscode`` module docstring), including the
JSONC handling and the untouched-if-applied rule.
"""

from __future__ import annotations

from .vscode import VscodeFamilyAdapter


class VscodiumAdapter(VscodeFamilyAdapter):
    """vscodium harness (see ``vscode`` module docstring for research findings)."""

    name = "vscodium"
    label = "vscodium (codium)"
    settings_dir = ".config/VSCodium/User"
