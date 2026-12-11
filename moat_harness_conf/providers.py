"""Loader for the JSON provider specification file.

Provider facts (base URLs, auth style, model catalogs, default models) are
**not** hard-coded in the code base. They are read from a JSON specification
file located via, in order of precedence:

1. ``--provider-specification PATH`` (CLI flag)
2. the ``MOAT_HARNESS_CONF_PROVIDERS`` environment variable

Specification file format (JSON)::

    {
      "providers": [
        {
          "name": "llm-gateway",
          "display_name": "Example LLM Gateway",
          "base_url": "https://llm-gateway.example/api/v1",
          "api_key_env": "LLM_GATEWAY_KEY",
          "auth": "bearer",
          "default_model": "model-a",
          "models": [
            {"id": "model-a", "display_name": "Model A",
             "context_window": 1048576, "max_output_tokens": 65536}
          ],
          "adapter_settings": {
            "pi": {"api": "openai-completions"},
            "opencode": {"npm": "@ai-sdk/openai-compatible"},
            "codex": {"disable_response_storage": false, "profile": "gateway"}
          },
          "info_messages": {
            "question_message": "Shown before the configure-provider question.",
            "api_key_message": "Shown above the hidden API-key prompt."
          }
        }
      ]
    }

``adapter_settings`` collects the harness-specific settings under the adapter
that consumes them, using each harness's own terminology. Settings are stored
verbatim on the profile (``AdapterSetting``); defaults for settings a provider
does not declare are applied by the consuming adapters:

* ``pi`` — ``api``: the pi/oh-my-pi ``api`` field for this endpoint (applies
  to the whole pi family — oh-my-pi is a pi fork with the same schema).
* ``opencode`` — ``npm``: the opencode ``provider.<id>.npm`` package.
* ``codex`` — ``disable_response_storage`` (for gateways that reject stored
  responses) and ``profile`` (the name under which the provider is selectable
  in codex via ``codex -p <name>``; defaults to the provider ``name`` and must
  be unique across the specification).

``info_messages`` holds optional texts shown around the interactive prompts:
``question_message`` is printed before the "Configure provider …?" question
and ``api_key_message`` above the hidden API-key prompt — the latter only
when the key must actually be entered (not when it comes from the
environment). Missing, empty, or whitespace-only values mean no extra output.

A provider may omit ``models`` (and ``default_model``) to run in **discovery
mode**: the model catalog is then fetched from ``GET {base_url}/models`` with
the provider key at run time (see ``httpcheck.discover_models``) — the first
discovered model becomes the default unless ``default_model`` names one that
the endpoint offers.

The order of the ``providers`` list is the default selection order: the first
entry becomes each harness's default provider (see the default-model rule in
AGENTS.md §5). See ``examples/`` for ready-made specification files.

The value objects produced by loading live in ``models.py``; the embedded
JSON Schema (Draft 2020-12) and its key vocabularies live in ``schemas.py``.

Validation: structure, types, and allowed keys are validated with the
``jsonschema`` package against the schema in ``schemas.py``. Invariants JSON
Schema cannot express are checked in code afterwards: an explicit ``models``
list requires a ``default_model`` that is a member of it, ``auth_header`` is
required for ``auth: "header"``, and provider names and codex profile names
are unique across the file. All errors raise :class:`SpecificationError` with
a message identifying the offending file, provider, and key.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from jsonschema.exceptions import ValidationError as JsonSchemaError
from jsonschema.exceptions import best_match

from .logging_setup import get_logger
from .models import (
    AUTH_HEADER,
    AdapterSetting,
    ModelInfo,
    ProviderProfile,
    ProviderRegistry,
)
from .schemas import (
    ADAPTER_SETTING_SCHEMAS,
    INFO_MESSAGE_KEYS,
    MODEL_KEYS,
    PROVIDER_KEYS,
    RENAMED_PROVIDER_KEYS,
    SPEC_VALIDATOR,
    TOP_LEVEL_KEYS,
)

#: Specification loading is traced at DEBUG level (see ``logging_setup.py``).
logger = get_logger(__name__)

#: Environment variable holding the path to the provider specification file.
SPEC_ENV_VAR = "MOAT_HARNESS_CONF_PROVIDERS"

#: ``$.providers[0]``, ``$.providers[1].models[2].id`` → index + remainder.
_PROVIDER_PATH_RE = re.compile(r"^\$\.providers\[(\d+)\](?P<rest>\..*)?$")
#: jsonschema additionalProperties message suffix, singular and plural.
_UNEXPECTED_KEYS_RE = re.compile(r"\((.*)\sw(?:as|ere) unexpected\)")
_QUOTED_RE = re.compile(r"'([^']*)'")


class SpecificationError(ValueError):
    """Raised when a provider specification file is missing or invalid."""


def load_provider_specification(path: Path) -> ProviderRegistry:
    """Load and validate a provider specification JSON file.

    Raises :class:`SpecificationError` with a precise message on any problem
    (missing file, bad JSON, schema violation, cross-field invariant failure).
    """
    path = Path(path)
    logger.debug("loading provider specification: %s", path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SpecificationError(f"cannot read provider specification {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SpecificationError(f"{path}: invalid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise SpecificationError(f"{path}: top level must be a JSON object")

    # A literal empty 'models' list is almost always a typo — reject it with a
    # pointer at discovery mode before the generic schema error fires.
    providers_raw = data.get("providers")
    if isinstance(providers_raw, list):
        for raw in providers_raw:
            if isinstance(raw, dict) and raw.get("models") == []:
                base_url = raw.get("base_url", "")
                base = base_url.rstrip("/") if isinstance(base_url, str) else ""
                raise SpecificationError(
                    f"{path}: provider {raw.get('name')!r}: 'models' must be a non-empty "
                    f"JSON array; to have the catalog discovered from GET {base}/models "
                    "instead, omit the 'models' key"
                )

    _validate_schema(path, data)

    profiles: Dict[str, ProviderProfile] = {}
    order: List[str] = []
    for index, raw in enumerate(data["providers"]):
        # Invariants the JSON Schema cannot express (they need sibling or
        # cross-provider access) are checked here, in specification vocabulary.
        where = f"{path}: provider {raw['name']!r}"
        if "models" in raw:
            if "default_model" not in raw:
                raise SpecificationError(
                    f"{where}: 'default_model' is required when 'models' is given"
                )
            default_model = raw["default_model"]
            if not default_model:
                raise SpecificationError(f"{where}: 'default_model' must be a non-empty string")
            model_ids = {m["id"] for m in raw["models"]}
            if default_model not in model_ids:
                raise SpecificationError(
                    f"{where}: 'default_model' {default_model!r} is not in "
                    f"models {sorted(model_ids)}"
                )
        if raw["auth"] == AUTH_HEADER and not str(raw.get("auth_header", "")).strip():
            raise SpecificationError(
                f"{where}: 'auth_header' is required when auth is {AUTH_HEADER!r}"
            )
        try:
            profile = _build_profile(raw)
        except ValueError as exc:
            raise SpecificationError(f"{where}: {exc}") from exc
        if profile.name in profiles:
            raise SpecificationError(
                f"{path}: provider #{index + 1}: duplicate name {profile.name!r}"
            )
        profiles[profile.name] = profile
        order.append(profile.name)
    profile_names: Dict[str, str] = {}
    for profile in profiles.values():
        # Effective codex -p name: explicit codex.profile or the provider name.
        codex_setting = profile.adapter_settings.get("codex")
        codex_profile = (
            codex_setting.values.get("profile") or profile.name if codex_setting else profile.name
        )
        previous = profile_names.get(codex_profile)
        if previous is not None:
            raise SpecificationError(
                f"{path}: providers {previous!r} and {profile.name!r} share the same "
                f"codex_profile {codex_profile!r}; codex -p names must be unique"
            )
        profile_names[codex_profile] = profile.name
    logger.debug("loaded %d provider(s) from %s: %s", len(order), path, ", ".join(order))
    return ProviderRegistry(profiles=profiles, order=tuple(order))


def _validate_schema(path: Path, data: Any) -> None:
    """Validate the document against the schema in ``schemas.py`` (Draft 2020-12).

    Raises :class:`SpecificationError` for the best-matching violation,
    rendered by :func:`_format_schema_error`.
    """
    error = best_match(SPEC_VALIDATOR.iter_errors(data))
    if error is not None:
        raise SpecificationError(_format_schema_error(path, error, data))


def _valid_keys_at(json_path: str) -> Optional[List[str]]:
    """Object keys allowed at ``json_path`` (hint for unknown-key errors).

    Returns ``None`` when the location is not an object with a known key set.
    """
    if json_path == "$":
        return sorted(TOP_LEVEL_KEYS)
    match = _PROVIDER_PATH_RE.match(json_path)
    if not match:
        return None
    rest = match.group("rest") or ""
    if rest == "":
        return sorted(PROVIDER_KEYS)
    if rest == ".adapter_settings":
        return sorted(ADAPTER_SETTING_SCHEMAS)
    if rest == ".info_messages":
        return sorted(INFO_MESSAGE_KEYS)
    adapter = re.fullmatch(r"\.adapter_settings\.([^.]+)", rest)
    if adapter and adapter.group(1) in ADAPTER_SETTING_SCHEMAS:
        return sorted(ADAPTER_SETTING_SCHEMAS[adapter.group(1)])
    if rest.startswith(".models"):
        return sorted(MODEL_KEYS)
    return None


def _format_schema_error(spec_path: Path, error: JsonSchemaError, data: Any) -> str:
    """Render one jsonschema error as a ``SpecificationError`` message.

    The message identifies the file and the offending location — naming the
    provider when the error is inside ``providers[i]`` — plus the cause.
    ``additionalProperties`` and ``required`` violations are phrased in the
    specification's own vocabulary ("unknown key(s) …; valid keys: …" and
    "missing required key(s) …"), and old flat adapter keys get a migration
    hint pointing at their ``adapter_settings`` location.
    """
    json_path = error.json_path
    where = f"{spec_path}: {json_path}"
    match = _PROVIDER_PATH_RE.match(json_path)
    if match:
        index = int(match.group(1))
        label = f"provider #{index + 1}"
        providers = data.get("providers") if isinstance(data, dict) else None
        if (
            isinstance(providers, list)
            and index < len(providers)
            and isinstance(providers[index], dict)
        ):
            name = providers[index].get("name")
            if isinstance(name, str) and name:
                label += f" ({name!r})"
        where = f"{spec_path}: {label}{match.group('rest') or ''}"

    message = error.message
    if error.validator == "additionalProperties":
        found = _UNEXPECTED_KEYS_RE.search(message)
        keys = _QUOTED_RE.findall(found.group(1)) if found else []
        prefix = "unknown top-level key(s)" if json_path == "$" else "unknown key(s)"
        message = f"{prefix} {', '.join(keys)}"
        valid = _valid_keys_at(json_path)
        if valid:
            message += f"; valid keys: {', '.join(valid)}"
        hints = [
            f"{key!r} moved into '{RENAMED_PROVIDER_KEYS[key]}'"
            for key in keys
            if key in RENAMED_PROVIDER_KEYS
        ]
        if hints:
            message += "; " + "; ".join(hints)
    elif error.validator == "required":
        keys = _QUOTED_RE.findall(message)
        if len(keys) == 1:
            message = f"missing required key {keys[0]!r}"
        else:
            message = f"missing required key(s) {', '.join(keys)}"
    return f"{where}: {message}"


def _build_profile(raw: Dict[str, Any]) -> ProviderProfile:
    """Build a ``ProviderProfile`` from one schema-validated provider object."""
    # Store each adapter_settings block verbatim; defaults are applied by the
    # consuming adapters (see models.AdapterSetting).
    adapter_settings = {
        adapter: AdapterSetting(adapter=adapter, values=dict(settings))
        for adapter, settings in raw.get("adapter_settings", {}).items()
    }
    return ProviderProfile(
        name=raw["name"],
        base_url=raw["base_url"],
        api_key_env=raw["api_key_env"],
        auth=raw["auth"],
        auth_header=raw.get("auth_header", ""),
        models=tuple(ModelInfo(**model) for model in raw.get("models", [])),
        default_model=raw.get("default_model", ""),
        adapter_settings=adapter_settings,
        info_messages=dict(raw.get("info_messages", {})),
        display_name=raw.get("display_name", "") or raw["name"],
    )


#: Hint shown when endpoint validation fails (reachability requirements are
#: deployment-specific — some gateways live on private networks or behind VPN).
NETWORK_HINT = (
    "Note: the provider endpoint may only be reachable from a specific network or via VPN."
)
