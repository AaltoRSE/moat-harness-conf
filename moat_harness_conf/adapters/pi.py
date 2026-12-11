"""pi adapter — configures pi via its agent-directory ``models.json``.

RESEARCH findings (verified offline against the installed pi distribution and
its bundled docs):

* pi's user-level configuration lives in the *agent directory*, which defaults
  to ``~/.pi/agent`` (the ``PI_CODING_AGENT_DIR`` environment variable can move
  it; we do not set it). Documentation:
  ``pi-coding-agent/docs/configuration.md`` ("The agent directory ... defaults
  to ``~/.pi/agent``").
* Compatible endpoints are declared in ``<agent-dir>/models.json`` with a
  top-level ``providers`` map (``models.md`` § "Configure a compatible
  endpoint"). Each provider entry supports ``baseUrl``, ``api`` (one of
  ``openai-completions``, ``openai-responses``, ...), ``apiKey`` (literal,
  ``$NAME``/``${NAME}`` environment interpolation, or ``!command``), optional
  ``headers``, and a ``models`` list.
* Therefore: ``<home-base>/.pi/agent/models.json``.
* Header-auth profiles carry the credential in ``headers`` (``$NAME``
  interpolation) and write ``apiKey`` as an empty string. Verified against the
  installed pi distribution (bundled models-config code): an entry with only
  ``baseUrl`` + ``headers`` + ``models`` passes provider validation, and the
  auth check accepts a *present* ``apiKey`` with no ``$ENV`` references — an
  empty string resolves to ``""`` and never throws — while an absent ``apiKey``
  would leave the provider unconfigured ("No API key for …").
* Model entries carry an ``input`` field — the modalities pi may send the
  model; the bundled model schema accepts exactly ``["text", "image"]``
  (unknown values fail models.json validation) and defaults to
  ``["text"]`` when a model omits it. moat-harness-conf writes ``input``
  explicitly: per provider from ``adapter_settings.pi.input`` in the
  specification, falling back to ``["text", "image"]`` (models are assumed
  multimodal unless the specification says otherwise); a pre-existing
  per-model ``input`` always wins.
* The startup model selection lives in ``<agent-dir>/settings.json``:
  ``defaultProvider`` (a provider id from ``models.json``) and ``defaultModel``
  (a model id). Verified against the installed pi distribution (bundled
  ``docs/settings.md`` settings reference; ``dist/core/model-resolver.js``
  ``findInitialModel()``): the startup model is pinned only when *both* keys
  are set — otherwise pi falls back to "first available model with valid API
  key". Both keys are therefore always written together, derived from the
  first configured provider (``default_selection``) and its ``default_model``.

Container-runtime key delivery: pi resolves ``$VAR``-style ``apiKey`` values
from its own process environment, so the key must be exported before launch —
satisfied by the guarded rc block in the home base (sourced when the harness
is launched via a shell) and/or by host environment passthrough. pi supports
env-var indirection, so key_mode is always "env-ref" and no key value is ever
written to ``models.json``.

Merge behaviour: only ``providers.<profile-name>`` entries listed in the
selection are added/updated in place; all other top-level keys (settings-like
``modelOverrides``, unrelated providers) are preserved. In ``settings.json``
only ``defaultProvider``/``defaultModel`` are managed — existing values are
overridden (the specification order stays authoritative, consistent with the
other harnesses whose defaults are rewritten on every run) and every other
key is preserved.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ..merge import ensure_table
from ..models import AUTH_BEARER, AUTH_HEADER
from . import _base
from ._base import AdapterReport, ProviderSelection

#: Default for the ``api`` provider field when the specification declares no
#: ``adapter_settings.pi.api`` (defaults are applied here, adapter-side).
DEFAULT_API = "openai-completions"

#: Default for each model's ``input`` field (the modalities pi may send the
#: model) when neither a pre-existing model entry nor the specification
#: (``adapter_settings.pi.input``) declares one. Defaults to both text and
#: image — institutional gateways typically front multimodal models; a
#: text-only catalog can opt out per provider via the specification. pi
#: accepts only these two values, so nothing else is ever written.
DEFAULT_INPUT = ["text", "image"]


class PiFamilyAdapter(_base.Adapter):
    """Shared implementation for pi-compatible harnesses (pi, oh-my-pi)."""

    #: Agent-directory path relative to the home base (e.g. ".pi/agent").
    agent_dir: str = ".pi/agent"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self.name:
            raise ValueError(f"{type(self).__name__} must set a harness name")

    def run(self) -> AdapterReport:
        report = AdapterReport(harness=self.name, key_mode="env-ref")
        try:
            path = self.home_base / self.agent_dir / "models.json"
            self.dbg(f"config path: {path}")
            doc: Dict[str, Any] = self._load_json(path) if path.exists() else {}
            providers = ensure_table(doc, "providers")

            for sel in self.selections:
                self._merge_provider(providers, sel, report)

            content = self._dump_json(doc)
            self._write_text(
                path,
                content,
                report,
                parse_check=self._parse_check,
            )
            if not report.error:
                self._merge_settings(report)
        except Exception as exc:
            report.error = str(exc)
            report.status = "failed"
        self._finalize_status(report)
        return report

    # ------------------------------------------------------------------

    def _merge_provider(
        self,
        providers: Dict[str, Any],
        sel: ProviderSelection,
        report: AdapterReport,
    ) -> None:
        profile = sel.profile
        existed = isinstance(providers.get(profile.name), dict)
        entry = providers.get(profile.name)
        if not isinstance(entry, dict):
            entry = {}
        # Own fields are set deterministically; unknown sibling keys inside the
        # provider entry (e.g. "compat") are preserved.
        entry["baseUrl"] = profile.base_url
        # pi settings apply to the whole pi family, under the "pi" settings
        # namespace (oh-my-pi shares it; see schemas.ADAPTER_SETTING_SCHEMAS).
        setting = profile.adapter_settings.get("pi")
        entry["api"] = setting.values.get("api", DEFAULT_API) if setting else DEFAULT_API
        # Default input modalities for this provider's models: the spec's
        # adapter_settings.pi.input when declared, else DEFAULT_INPUT. Copied
        # so the spec's list (or the module default) is never aliased into
        # several model entries.
        default_input: List[str] = (
            list(setting.values["input"])
            if setting and "input" in setting.values
            else list(DEFAULT_INPUT)
        )
        if profile.auth == AUTH_BEARER:
            entry["apiKey"] = "$" + profile.api_key_env
        elif profile.auth == AUTH_HEADER:
            # The credential travels in `headers` ($ENV interpolation); apiKey
            # must merely be present for pi's auth check — an empty value is
            # valid (verified against the installed pi distribution), so no
            # placeholder text is written here.
            entry["apiKey"] = ""
            raw_headers = entry.get("headers")
            headers: Dict[str, Any] = dict(raw_headers) if isinstance(raw_headers, dict) else {}
            headers[profile.auth_header] = "$" + profile.api_key_env
            entry["headers"] = headers
        providers[profile.name] = entry

        # Merge model list by id: update matching entries in place, append new
        # ones in catalog order, preserve unknown sibling fields per model.
        existing_models: List[Dict[str, Any]] = [
            m for m in entry.get("models", []) if isinstance(m, dict)
        ]
        by_id = {m.get("id"): m for m in existing_models}
        merged: List[Dict[str, Any]] = []
        for model in profile.models:
            target = by_id.get(model.id, {})
            target["id"] = model.id
            target.setdefault("name", model.display_name)
            # Pre-existing per-model input declarations always win; the
            # provider default (spec or DEFAULT_INPUT) fills the rest.
            target.setdefault("input", default_input)
            # Discovered catalogs may lack limit metadata (0 = unknown): omit
            # the fields rather than writing zeroes — pi then applies its own
            # defaults, and values already present in an existing entry stay.
            if model.context_window:
                target["contextWindow"] = model.context_window
            if model.max_output_tokens:
                target["maxTokens"] = model.max_output_tokens
            merged.append(target)
        entry["models"] = merged

        report.provider_status[profile.name] = "updated" if existed else "created"

    def _merge_settings(self, report: AdapterReport) -> None:
        """Merge the default selection into ``<agent-dir>/settings.json``.

        pi pins the startup model only when *both* ``defaultProvider`` and
        ``defaultModel`` are set (verified against the installed pi
        distribution: ``findInitialModel()`` in ``model-resolver.js``), so the
        two keys are always written together, derived from the first
        configured provider and its ``default_model``. Existing values are
        overridden; every other key is preserved.
        """
        default = self.default_selection.profile
        if not default.default_model:
            report.warnings.append(
                f"{self.label}: provider '{default.name}' has no default model; "
                f"{self.agent_dir}/settings.json not written"
            )
            return
        path = self.home_base / self.agent_dir / "settings.json"
        self.dbg(f"settings path: {path}")
        doc: Dict[str, Any] = self._load_json(path) if path.exists() else {}
        doc["defaultProvider"] = default.name
        doc["defaultModel"] = default.default_model
        self._write_text(path, self._dump_json(doc), report, parse_check=self._parse_check)

    @staticmethod
    def _parse_check(raw_path: str) -> None:
        import json

        with open(raw_path, encoding="utf-8") as fh:
            json.load(fh)


class PiAdapter(PiFamilyAdapter):
    """pi harness (see module docstring for research findings)."""

    name = "pi"
    label = "pi"
    agent_dir = ".pi/agent"
