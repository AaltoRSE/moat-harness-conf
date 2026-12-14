"""OpenCode adapter — ``<home-base>/.config/opencode/opencode.json``.

Config mechanism (verified against the locally installed opencode and its real
config file, plus https://opencode.ai/config.json schema):

* Providers are declared under the top-level ``"provider"`` key (singular —
  the outdated plural ``"providers"`` spelling is not part of the schema).
* Each provider entry: ``npm`` package implementing the API flavour
  (``@ai-sdk/openai-compatible`` for OpenAI-style endpoints,
  ``@ai-sdk/openai`` for Azure-style endpoints), ``name``, ``options``
  (``baseURL``, ``apiKey``, optional ``headers``), and a ``models`` map with
  per-model ``name``/``limit`` metadata.
* API-key references use ``{env:VAR}`` interpolation, and the provider may
  also list required variables in ``options``/``env``. We use ``{env:VAR}``
  (env-ref mode) so no key value is persisted here.
* Header-auth profiles write ``options.apiKey`` as an empty string and put the
  credential into ``options.headers`` (``{env:VAR}``). Verified against the
  installed ``@ai-sdk/openai-compatible`` provider source: the SDK emits
  ``Authorization: Bearer <apiKey>`` only when ``apiKey`` is truthy and merges
  ``options.headers`` afterwards, so an empty ``apiKey`` yields exactly the
  credential header and no bogus ``Bearer`` header.
* Top-level ``"model"`` (``<provider>/<model>``) selects the default model and
  is treated as moat-managed (set from the first selected provider).
* Model input modalities are declared per model with a ``modalities`` block
  (``{"input": [...], "output": [...]}``; values ``text``/``audio``/``image``/
  ``video``/``pdf``). Verified against the opencode source (v2.5.1) and the
  installed distribution (v2.4.5, ``opencode debug config``):

  - the legacy provider config schema accepts ``modalities``
    (``packages/core/src/v1/config/provider.ts``) and its v1→v2 migration
    turns ``modalities.input``/``modalities.output`` into the model's
    ``capabilities.input``/``capabilities.output``
    (``packages/core/src/v1/config/migrate.ts``, ``migrateModel``);
  - the request builder gates media on ``capabilities.input``
    (``packages/core/src/session/model-request.ts``) — without ``image``
    there, attachments are replaced with "this model does not support
    image input";
  - the older ``attachment: true`` spelling is dropped as an unsupported
    legacy setting (``packages/core/src/config/normalize.ts``,
    ``unsupportedModel`` — verified in the installed v2.4.5 binary), so
    ``modalities`` is the only spelling that reaches the harness.

  moat-harness-conf writes ``modalities.input`` explicitly: per provider
  from ``adapter_settings.opencode.input`` in the specification, falling
  back to ``["text", "image"]`` (models are assumed multimodal unless the
  specification says otherwise — same rationale as the pi adapter); a
  pre-existing per-model ``modalities.input`` always wins. ``output`` is
  left for opencode to default (text).

Container-runtime key delivery: opencode interpolates ``{env:VAR}`` at
startup from its process environment — provided by the guarded rc block in
the home base and/or host env passthrough.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ..models import AUTH_BEARER, AUTH_HEADER
from . import _base
from ._base import AdapterReport, ProviderSelection

#: Default for the ``npm`` provider field when the specification declares no
#: ``adapter_settings.opencode.npm`` (defaults are applied here, adapter-side).
DEFAULT_NPM = "@ai-sdk/openai-compatible"

#: Default for each model's ``modalities.input`` (the modalities opencode may
#: send the model) when neither a pre-existing model entry nor the
#: specification (``adapter_settings.opencode.input``) declares one. Defaults
#: to both text and image — institutional gateways typically front multimodal
#: models; a text-only catalog can opt out per provider via the specification.
DEFAULT_INPUT = ["text", "image"]


class OpencodeAdapter(_base.Adapter):
    """OpenCode harness (see module docstring)."""

    name = "opencode"
    label = "opencode"

    def run(self) -> AdapterReport:
        report = AdapterReport(harness=self.name, key_mode="env-ref")
        try:
            path = self.home_base / ".config" / "opencode" / "opencode.json"
            self.dbg(f"config path: {path}")
            doc: Dict[str, Any] = self._load_json(path) if path.exists() else {}
            # $schema is opencode's own key — set it only when absent so we
            # never stomp a user-pinned schema version.
            doc.setdefault("$schema", "https://opencode.ai/config.json")

            providers = doc.get("provider")
            if not isinstance(providers, dict):
                providers = {}
                doc["provider"] = providers

            for sel in self.selections:
                self._merge_provider(providers, sel, report)

            default_sel = self.default_selection
            doc["model"] = f"{default_sel.profile.name}/{default_sel.profile.default_model}"

            content = self._dump_json(doc)
            self._write_text(path, content, report, parse_check=self._parse_check)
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

        setting = profile.adapter_settings.get(self.name)
        entry["npm"] = setting.values.get("npm", DEFAULT_NPM) if setting else DEFAULT_NPM
        entry["name"] = profile.display_name
        options = entry.get("options")
        if not isinstance(options, dict):
            options = {}
        options["baseURL"] = profile.base_url
        if profile.auth == AUTH_BEARER:
            options["apiKey"] = "{env:" + profile.api_key_env + "}"
            options.pop("headers", None)
        elif profile.auth == AUTH_HEADER:
            # The credential travels in `headers` ({env:VAR}); the SDK emits a
            # Bearer header only for a truthy apiKey, so an empty value avoids
            # a bogus `Authorization: Bearer …` header (verified against the
            # installed @ai-sdk/openai-compatible source).
            options["apiKey"] = ""
            headers = options.get("headers")
            if not isinstance(headers, dict):
                headers = {}
            headers[profile.auth_header] = "{env:" + profile.api_key_env + "}"
            options["headers"] = headers
        entry["options"] = options

        models = entry.get("models")
        if not isinstance(models, dict):
            models = {}
        # Default input modalities for this provider's models: the spec's
        # adapter_settings.opencode.input when declared, else DEFAULT_INPUT.
        # Copied so the spec's list (or the module default) is never aliased
        # into several model entries.
        default_input: List[str] = (
            list(setting.values["input"])
            if setting and "input" in setting.values
            else list(DEFAULT_INPUT)
        )
        for model in profile.models:
            existing = models.get(model.id)
            if not isinstance(existing, dict):
                existing = {}
            existing.setdefault("name", model.display_name)
            # Pre-existing per-model modalities.input declarations always win;
            # the provider default (spec or DEFAULT_INPUT) fills the rest.
            modalities = existing.get("modalities")
            if not isinstance(modalities, dict):
                modalities = {}
            modalities.setdefault("input", default_input)
            existing["modalities"] = modalities
            # Discovered catalogs may lack limit metadata (0 = unknown): omit
            # the limit block rather than writing zeroes — opencode then
            # applies its own defaults, and an existing limit stays untouched.
            if model.context_window and model.max_output_tokens:
                existing["limit"] = {
                    "context": model.context_window,
                    "output": model.max_output_tokens,
                }
            models[model.id] = existing
        entry["models"] = models

        providers[profile.name] = entry
        report.provider_status[profile.name] = "updated" if existed else "created"

    @staticmethod
    def _parse_check(raw_path: str) -> None:
        import json

        with open(raw_path, encoding="utf-8") as fh:
            json.load(fh)
