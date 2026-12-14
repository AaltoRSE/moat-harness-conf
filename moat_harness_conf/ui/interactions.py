"""Interaction layer: the questions the tool asks its user.

The question flow — home-base path, per-provider configuration confirmation,
hidden API-key entry — is abstracted behind :class:`Interactions` so the same
flow logic (``cli.collect_keys``, the home-base resolution in ``cli.run``)
works unchanged in every mode:

* :class:`PlainInteractions` — the classic terminal prompts (``input`` /
  ``getpass.getpass``), byte-identical to the historical output. Used by the
  plain flow, by the non-full-screen live flow, and as the fallback whenever
  there is no terminal (it is never *called* then: callers gate on TTYs).
* :class:`moat_harness_conf.ui.tui.TextualInteractions` — the same questions as
  full-screen panels (entered in the middle of the terminal).

Provider ``info_messages`` texts from the specification are rendered by the
implementations: printed around the plain prompts, displayed inside the
panels — implementations own *where* the message appears; the flow logic
owns *when* it is asked.
"""

from __future__ import annotations

import getpass
from typing import Optional, Protocol

from ..models import ProviderProfile
from . import Ui


def print_info_message(text: str, ui: Ui) -> None:
    """Print one provider ``info_messages`` text (skipped when blank).

    Empty and whitespace-only values print nothing, so providers without
    messages leave the output unchanged.
    """
    if text and text.strip():
        ui.say(text)


def _ask_yes_no(question: str, default: bool = True) -> bool:
    """Ask a yes/no question on stdin; bare Enter picks the default.

    Accepts ``y``/``yes``/``n``/``no`` case-insensitively; anything else
    re-asks. Never used in non-interactive runs (callers gate on the TTY
    check first, so this must never hang a pipeline).
    """
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        answer = input(f"{question} {hint}: ").strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer 'y' or 'n'.")


class Interactions(Protocol):
    """The questions the tool asks during a run (interactive modes only).

    Implementations are synchronous: a full-screen implementation blocks on
    a threading event until its panel is answered, so the calling flow logic
    needs no async awareness.
    """

    def ask_home_base(self) -> Optional[str]:
        """Ask for the home-base directory path; empty means unresolved."""
        ...

    def confirm_provider(self, profile: ProviderProfile) -> bool:
        """Ask whether to configure ``profile`` (False skips it)."""
        ...

    def ask_key(self, profile: ProviderProfile) -> Optional[str]:
        """Ask for the provider's API key (hidden input); empty/None skips."""
        ...


class PlainInteractions:
    """Classic terminal prompts — ``input``/``getpass``, historical output.

    ``confirm_fn``/``prompt_fn`` are injectable for tests; the defaults are
    :func:`_ask_yes_no` and :func:`getpass.getpass`.
    """

    def __init__(
        self,
        ui: Ui,
        confirm_fn=None,
        prompt_fn=None,
        home_base_fn=None,
    ) -> None:
        self._ui = ui
        self._confirm_fn = confirm_fn if confirm_fn is not None else _ask_yes_no
        self._prompt_fn = prompt_fn if prompt_fn is not None else getpass.getpass
        self._home_base_fn = home_base_fn if home_base_fn is not None else _input_home_base

    def ask_home_base(self) -> Optional[str]:
        """Prompt for the home-base directory path."""
        return self._home_base_fn()

    def confirm_provider(self, profile: ProviderProfile) -> bool:
        """Print the provider's ``question_message``, then ask y/n."""
        print_info_message(profile.info_messages.get("question_message", ""), self._ui)
        return self._confirm_fn(f"Configure provider '{profile.name}' ({profile.display_name})?")

    def ask_key(self, profile: ProviderProfile) -> Optional[str]:
        """Print the provider's ``api_key_message``, then prompt (hidden)."""
        print_info_message(profile.info_messages.get("api_key_message", ""), self._ui)
        return self._prompt_fn(
            f"API key for {profile.name} ({profile.api_key_env}) [leave empty to skip]: "
        ).strip()


def _input_home_base() -> Optional[str]:
    """Read the home-base path from stdin (the historical prompt)."""
    return input("Home base directory path: ")
