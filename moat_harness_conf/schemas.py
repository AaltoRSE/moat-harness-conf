"""JSON Schema of the provider specification file (see ``providers.py``).

Structure, types, and allowed keys are expressed here as a Draft 2020-12
schema validated with the ``jsonschema`` package. Invariants JSON Schema
cannot express (cross-field / cross-provider) are checked in code by the
loader (``providers.load_provider_specification``), which also renders
errors using the key vocabularies below — they mirror the schema's allowed
keys and drive the "unknown key / missing key" phrasing.

This module depends only on ``jsonschema``, the standard library, and the
domain constants in ``models.py``.
"""

from __future__ import annotations

from typing import Any, Dict

from jsonschema import Draft202012Validator

from .models import AUTH_BEARER, AUTH_HEADER

#: Provider names become TOML/JSON/YAML keys in harness configs — keep them
#: conservative. jsonschema applies ``pattern`` with ``re.search``, so the
#: schema uses explicit ``\A``/``\Z`` anchors for full-string matching.
_NAME_BODY = r"[a-z0-9][a-z0-9_-]*"
_NAME_SCHEMA_PATTERN = rf"\A{_NAME_BODY}\Z"

#: A string containing at least one non-whitespace character — the schema
#: equivalent of the ``str.strip()`` non-empty checks.
_NONEMPTY_PATTERN = r"\S"

TOP_LEVEL_KEYS = frozenset({"providers"})
PROVIDER_KEYS = frozenset(
    {
        "name",
        "display_name",
        "base_url",
        "api_key_env",
        "auth",
        "auth_header",
        "models",
        "default_model",
        "adapter_settings",
        "info_messages",
    }
)

#: Optional per-provider texts shown around the interactive prompts
#: (``question_message`` before the configure-provider question,
#: ``api_key_message`` above the hidden API-key prompt). Empty/missing →
#: no extra output.
INFO_MESSAGE_KEYS = frozenset({"question_message", "api_key_message"})
MODEL_KEYS = frozenset({"id", "display_name", "context_window", "max_output_tokens"})

#: Old flat per-provider keys (pre-``adapter_settings``) and their new home —
#: used to turn their rejection into a migration hint instead of a bare error.
RENAMED_PROVIDER_KEYS = {
    "pi_api": "adapter_settings.pi.api",
    "opencode_npm": "adapter_settings.opencode.npm",
    "codex_disable_response_storage": "adapter_settings.codex.disable_response_storage",
    "codex_profile": "adapter_settings.codex.profile",
}

#: Model input modalities pi accepts on a model entry's ``input`` field
#: (verified against pi's bundled model schema). The spec's
#: ``adapter_settings.pi.input`` may list any non-empty subset, in any order.
PI_INPUT_MODALITIES = ["text", "image"]

#: Model input modalities accepted in the spec's ``adapter_settings.opencode.input``
#: — the subset of opencode's ``modalities.input`` values (it also accepts
#: audio/video/pdf) that matters for coding gateways, mirroring pi's vocabulary.
OPENCODE_INPUT_MODALITIES = ["text", "image"]

#: Harness-specific settings accepted in ``adapter_settings``, keyed by adapter
#: name. ``pi`` settings apply to the whole pi family (oh-my-pi shares the
#: schema); setting names use the harness's own terminology.
ADAPTER_SETTING_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "pi": {
        "api": {"type": "string", "pattern": _NONEMPTY_PATTERN},
        "input": {
            "type": "array",
            "items": {"enum": PI_INPUT_MODALITIES},
            "minItems": 1,
            "uniqueItems": True,
        },
    },
    "opencode": {
        "npm": {"type": "string", "pattern": _NONEMPTY_PATTERN},
        "input": {
            "type": "array",
            "items": {"enum": OPENCODE_INPUT_MODALITIES},
            "minItems": 1,
            "uniqueItems": True,
        },
    },
    "codex": {
        "disable_response_storage": {"type": "boolean"},
        "profile": {"type": "string", "pattern": _NAME_SCHEMA_PATTERN},
    },
}

_MODEL_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "pattern": _NONEMPTY_PATTERN},
        "display_name": {"type": "string", "pattern": _NONEMPTY_PATTERN},
        "context_window": {"type": "integer", "exclusiveMinimum": 0},
        "max_output_tokens": {"type": "integer", "exclusiveMinimum": 0},
    },
    "required": ["id", "display_name", "context_window", "max_output_tokens"],
    "additionalProperties": False,
}

_PROVIDER_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "pattern": _NAME_SCHEMA_PATTERN},
        "display_name": {"type": "string"},
        "base_url": {"type": "string", "pattern": _NONEMPTY_PATTERN},
        "api_key_env": {"type": "string", "pattern": _NONEMPTY_PATTERN},
        "auth": {"enum": [AUTH_BEARER, AUTH_HEADER]},
        "auth_header": {"type": "string"},
        "default_model": {"type": "string"},
        "models": {"type": "array", "minItems": 1, "items": _MODEL_SCHEMA},
        "adapter_settings": {
            "type": "object",
            "properties": {
                adapter: {"type": "object", "properties": settings, "additionalProperties": False}
                for adapter, settings in ADAPTER_SETTING_SCHEMAS.items()
            },
            "additionalProperties": False,
        },
        "info_messages": {
            "type": "object",
            "properties": {key: {"type": "string"} for key in INFO_MESSAGE_KEYS},
            "additionalProperties": False,
        },
    },
    "required": ["name", "base_url", "api_key_env", "auth"],
    "additionalProperties": False,
}

SPEC_SCHEMA: Dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "moat-harness-conf provider specification",
    "type": "object",
    "properties": {
        "providers": {"type": "array", "minItems": 1, "items": _PROVIDER_SCHEMA},
    },
    "required": ["providers"],
    "additionalProperties": False,
}

#: The schema never changes at run time — build the validator once.
SPEC_VALIDATOR = Draft202012Validator(SPEC_SCHEMA)
