"""Claude Code adapter — ``<home-base>/.claude/settings.json``.

Config mechanism (verified against the installed Claude Code client's
documented settings/env contract — the settings.json ``env`` block and the
gateway environment variables):

* ``~/.claude/settings.json`` supports an ``"env"`` block whose entries are
  applied to the harness process at startup (they take precedence over the
  inherited shell environment — stale values must be removed when switching).
* Relevant variables: ``ANTHROPIC_BASE_URL``, ``ANTHROPIC_AUTH_TOKEN``,
  ``ANTHROPIC_CUSTOM_HEADERS``, ``ANTHROPIC_MODEL``. Gateway deployments pair
  ``ANTHROPIC_BASE_URL`` with ``ANTHROPIC_AUTH_TOKEN`` (sent as a bearer
  token); header-auth endpoints deliver their credential through
  ``ANTHROPIC_CUSTOM_HEADERS`` (a literal string without environment
  interpolation).
* The client calls the Anthropic messages API at
  ``{ANTHROPIC_BASE_URL}/v1/messages`` (the Anthropic API convention — the
  version segment is part of the request path the client appends, verified
  against the client's model-catalog discovery, which likewise queries
  ``{base}/v1/models``). The provider specification's ``base_url`` is an
  OpenAI-style root that usually already ends in ``/v1``, so the base URL
  written here is the provider's *messages* URL minus that ``/v1/messages``
  suffix (e.g. base_url ``https://gw.example/api/v1`` with a working
  ``https://gw.example/api/v1/messages`` → ``ANTHROPIC_BASE_URL =
  https://gw.example/api``).

Anthropic messages API gating: whether the provider serves the messages API
at all is probed at run time (``httpcheck.check_anthropic_messages``, once
per provider on the host) and stored on the provider profile.

* Probe succeeded → the settings below are written from the proven messages
  URL, plus ``ANTHROPIC_MODEL`` = the default selection's model so the first
  session works even when the gateway serves different model names.
* Probe failed → the provider cannot serve claude code: nothing is written
  (a manual note explains why).
* Probe skipped (``--no-verify``) → optimistic configuration: the base URL
  is derived heuristically from ``base_url`` (a trailing ``/v1`` is stripped
  so the client lands on ``{base_url}/messages``), and a note says the
  messages API was not verified.

Key handling — per-provider reality:

* Bearer providers: ``ANTHROPIC_AUTH_TOKEN`` is read from the process
  environment, so we deliberately do NOT write it into settings.json. The
  adapter declares an env alias (``env_aliases``) so the managed env file
  exports ``ANTHROPIC_AUTH_TOKEN="$<api_key_env>"`` — a reference expanded
  at source time, so the key value is still persisted exactly once. The
  alias exists only when claude is actually configured (probe supported or
  skipped); when the probe ruled the provider out, the token must not be
  exported (it would override a first-party sign-in and fail). A stale
  literal ``ANTHROPIC_AUTH_TOKEN`` in the settings env block is removed
  (with a warning) because the settings block would otherwise override the
  delivered environment value. env-ref mode.
* Header-auth providers (e.g. an Azure APIM gateway): the endpoint
  authenticates via the custom ``auth_header`` header, which
  ``ANTHROPIC_CUSTOM_HEADERS`` must carry as a literal string. The key is
  written into settings.json in plaintext. Literal-key mode: the report and
  summary flag the file as containing a plaintext secret.

Single-provider constraint: Claude Code has exactly one active endpoint, so
only the first selected provider (the default) is written into settings.json;
a second selected provider is still fully configured for the other harnesses
and its key is present in the managed env file, but switching Claude Code to
it requires editing settings.json (reported as a manual note).
"""

from __future__ import annotations

from typing import Any, Dict

from ..httpcheck import ANTHROPIC_MESSAGES_SUFFIX, anthropic_base_url_for
from ..providers import AUTH_BEARER, AUTH_HEADER, ProviderProfile
from . import _base
from ._base import AdapterReport


def heuristic_anthropic_base_url(profile: ProviderProfile) -> str:
    """Best-guess client base URL from the spec ``base_url`` (probe skipped).

    The client appends ``/v1/messages`` to ``ANTHROPIC_BASE_URL``; an
    OpenAI-style ``base_url`` ending in ``/v1`` must therefore lose that
    segment for the requests to land on ``{base_url}/messages``. Used only
    when the messages probe did not run (``--no-verify``).
    """
    base = profile.base_url.rstrip("/")
    if base.endswith("/v1"):
        return base[: -len("/v1")]
    return base


class ClaudeAdapter(_base.Adapter):
    """Claude Code harness (see module docstring)."""

    name = "claude"
    label = "claude"

    @classmethod
    def env_aliases(cls, default_profile: ProviderProfile) -> Dict[str, str]:
        """``ANTHROPIC_AUTH_TOKEN`` alias when the default provider is bearer.

        Only bearer providers qualify (header-auth providers get the literal
        ``ANTHROPIC_CUSTOM_HEADERS`` treatment inside settings.json instead),
        and only while claude is actually configured: when the messages
        probe ruled the provider out, exporting the token would point a
        first-party sign-in at the gateway and fail.
        """
        if default_profile.auth != AUTH_BEARER:
            return {}
        if default_profile.anthropic_messages is False:
            return {}
        return {"ANTHROPIC_AUTH_TOKEN": "$" + default_profile.api_key_env}

    def run(self) -> AdapterReport:
        report = AdapterReport(harness=self.name)
        try:
            profile = self.default_selection.profile
            supported = profile.anthropic_messages

            if supported is False:
                # The probe ruled this provider out for claude: write nothing.
                self.dbg(
                    f"{profile.name}: no Anthropic messages API detected; leaving the "
                    "harness unconfigured"
                )
                report.manual_notes.append(
                    f"claude was not configured: provider '{profile.name}' does not "
                    "expose the Anthropic messages API "
                    f"({profile.anthropic_messages_url or profile.base_url + '/messages'} "
                    "was probed and rejected the request)"
                )
                self._finalize_status(report)
                return report

            if supported is True:
                messages_url = profile.anthropic_messages_url
                base_url = anthropic_base_url_for(messages_url)
                if base_url is None:
                    # The endpoint answered, but not at a path the client can
                    # reach by appending /v1/messages to any base URL.
                    self.dbg(
                        f"{profile.name}: messages endpoint {messages_url} is not "
                        "reachable via a base URL"
                    )
                    report.manual_notes.append(
                        f"claude was not configured: the Anthropic messages endpoint "
                        f"{messages_url} does not end in {ANTHROPIC_MESSAGES_SUFFIX}, "
                        "so no ANTHROPIC_BASE_URL can point the client at it"
                    )
                    self._finalize_status(report)
                    return report
            else:
                # Probe skipped (--no-verify): configure optimistically.
                base_url = heuristic_anthropic_base_url(profile)
                report.manual_notes.append(
                    "Anthropic messages API not verified (--no-verify): "
                    f"ANTHROPIC_BASE_URL set to {base_url}, assuming the standard "
                    f"{ANTHROPIC_MESSAGES_SUFFIX} layout under it"
                )

            path = self.home_base / ".claude" / "settings.json"
            self.dbg(f"config path: {path}")
            doc: Dict[str, Any] = self._load_json(path) if path.exists() else {}
            env = doc.get("env")
            if not isinstance(env, dict):
                env = {}
                doc["env"] = env

            default = self.default_selection

            # Only the default provider can be active in Claude Code.
            env["ANTHROPIC_BASE_URL"] = base_url
            env["ANTHROPIC_MODEL"] = default.profile.default_model
            report.provider_status[profile.name] = (
                "updated" if existed(env, "ANTHROPIC_BASE_URL") else "created"
            )

            if profile.auth == AUTH_BEARER:
                # Token is delivered via the managed env file, not the config.
                if "ANTHROPIC_AUTH_TOKEN" in env:
                    del env["ANTHROPIC_AUTH_TOKEN"]
                    report.warnings.append(
                        "removed stale ANTHROPIC_AUTH_TOKEN from settings.json env "
                        "block (it would override the token delivered via the "
                        "managed env file)"
                    )
                report.key_mode = "env-ref"
                report.manual_notes.append(
                    "claude reads ANTHROPIC_AUTH_TOKEN from the environment; it is "
                    f"exported by the managed env file as a reference to "
                    f"{profile.api_key_env}. Make sure the rc block in the home "
                    "base is sourced (shell launch) or export it on the host (env "
                    "passthrough)."
                )
            elif profile.auth == AUTH_HEADER:
                # ANTHROPIC_CUSTOM_HEADERS is literal-only → plaintext secret.
                env["ANTHROPIC_CUSTOM_HEADERS"] = f"{profile.auth_header}: {default.key}"
                report.key_mode = "literal"
                report.warnings.append(
                    "settings.json contains a plaintext API key "
                    f"(ANTHROPIC_CUSTOM_HEADERS for {profile.name}); the file is "
                    "mode 0600 and the key is masked in all logs"
                )
                if "ANTHROPIC_AUTH_TOKEN" in env:
                    del env["ANTHROPIC_AUTH_TOKEN"]
                    report.warnings.append(
                        "removed stale ANTHROPIC_AUTH_TOKEN from settings.json env block"
                    )

            if len(self.selections) > 1:
                other = ", ".join(s.profile.name for s in self.selections[1:])
                report.manual_notes.append(
                    f"claude supports one active endpoint; only '{profile.name}' is "
                    f"configured. To switch to {other}, edit "
                    "<base>/.claude/settings.json env block."
                )

            content = self._dump_json(doc)
            self._write_text(path, content, report, parse_check=self._parse_check)
            if report.key_mode == "literal" and not self.dry_run and path.exists():
                self.dbg(f"chmod 0600 (file contains a plaintext secret): {path}")
                path.chmod(0o600)  # plaintext secret inside
        except Exception as exc:
            report.error = str(exc)
            report.status = "failed"
        self._finalize_status(report)
        return report

    @staticmethod
    def _parse_check(raw_path: str) -> None:
        import json

        with open(raw_path, encoding="utf-8") as fh:
            json.load(fh)


def existed(env: Dict[str, Any], key: str) -> bool:
    """True if ``key`` was already present in ``env`` before this run's merge."""
    return key in env
