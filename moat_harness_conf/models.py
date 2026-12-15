"""Value objects shared across moat-harness-conf.

The provider-side dataclasses (``ModelInfo``, ``AdapterSetting``,
``ProviderProfile``, ``ProviderRegistry``) mirror the JSON provider
specification file — see ``providers.py`` for the file format and the
loading/validation rules. ``AdapterSetting`` holds one adapter's
harness-specific settings verbatim; consuming adapters apply their own
defaults for settings a provider did not declare. ``ProviderSelection``
pairs a provider profile with its API key for one run (the unit adapters
consume); ``AdapterReport`` is the uniform outcome of one adapter run (see
``adapters/_base.py`` for the adapter contract).

This module is a leaf: it depends only on the standard library.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:  # circular-import-free typing for the outcome fields
    from .home import EnvFileReport, RcReport

# Auth styles
AUTH_BEARER = "bearer"  # key sent as ``Authorization: Bearer <key>``
AUTH_HEADER = "header"  # key sent via a custom header (see ``auth_header``)


@dataclass(frozen=True)
class ModelInfo:
    """One model in a provider's catalog, with the metadata harnesses need."""

    id: str
    display_name: str
    context_window: int
    max_output_tokens: int


@dataclass(frozen=True)
class AdapterSetting:
    """Harness-specific settings for one adapter, verbatim from the spec.

    ``adapter`` is the registry key of the adapter the settings belong to
    (e.g. ``"pi"`` — the whole pi family shares this namespace);
    ``values`` maps setting names to values using the harness's own
    terminology (validated by ``schemas.ADAPTER_SETTING_SCHEMAS``).
    """

    adapter: str
    values: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderProfile:
    """Declarative description of one institutional provider.

    Attributes mirror what the adapters need:

    * ``name`` — registry key used as the provider id in every harness config.
    * ``base_url`` — API root; ``GET {base_url}/models`` must validate.
    * ``api_key_env`` — environment variable holding the API key.
    * ``auth`` — ``AUTH_BEARER`` or ``AUTH_HEADER``.
    * ``auth_header`` — custom header name when ``auth == AUTH_HEADER``.
    * ``models`` — ordered model catalog; ``default_model`` must be a member.
      An empty tuple means **discovery mode**: the catalog is fetched from
      ``GET {base_url}/models`` at run time (see ``needs_discovery`` and
      ``httpcheck.discover_models``).
    * ``adapter_settings`` — harness-specific settings verbatim from the
      specification (``adapter_settings.<adapter>`` blocks), keyed by adapter
      name; absent settings are defaulted by the consuming adapter.
    * ``info_messages`` — optional interactive-prompt texts from the
      specification's ``info_messages`` block, keyed as in the file:
      ``question_message`` is printed before the configure-provider question
      and ``api_key_message`` above the hidden API-key prompt (only when the
      key must be entered interactively). Missing/empty values mean no extra
      output; the CLI ignores whitespace-only values.
    * ``anthropic_messages`` — *runtime probe result, never set by the
      specification loader*: whether the provider also serves the Anthropic
      messages API (``POST {base_url}/messages``), probed with the provider
      key after model discovery (see ``httpcheck.check_anthropic_messages``).
      ``True`` = supported, ``False`` = not supported (claude code is then
      left unconfigured), ``None`` = not probed (``--no-verify``) — adapters
      configure optimistically.
    * ``anthropic_messages_url`` — the working messages endpoint URL when
      the probe succeeded (empty otherwise); the claude adapter derives its
      base URL from it.
    """

    name: str
    base_url: str
    api_key_env: str
    auth: str
    models: Tuple[ModelInfo, ...] = ()
    default_model: str = ""
    auth_header: str = ""
    adapter_settings: Dict[str, AdapterSetting] = field(default_factory=dict)
    info_messages: Dict[str, str] = field(default_factory=dict)
    display_name: str = ""
    anthropic_messages: Optional[bool] = None
    anthropic_messages_url: str = ""

    def __post_init__(self) -> None:
        model_ids = {m.id for m in self.models}
        if self.models and self.default_model not in model_ids:
            raise ValueError(
                f"provider {self.name!r}: default_model {self.default_model!r} "
                f"is not in models {sorted(model_ids)}"
            )
        if self.auth == AUTH_HEADER and not self.auth_header:
            raise ValueError(f"provider {self.name!r}: auth=header requires auth_header")
        if not self.display_name:
            # display_name is derived, stored via object.__setattr__ (frozen dataclass)
            object.__setattr__(self, "display_name", self.name)

    def model(self, model_id: str) -> ModelInfo:
        """Return catalog metadata for ``model_id`` (raises KeyError if absent)."""
        for m in self.models:
            if m.id == model_id:
                return m
        raise KeyError(f"provider {self.name!r} has no model {model_id!r}")

    @property
    def needs_discovery(self) -> bool:
        """True when the specification omitted the catalog.

        The model list must then be discovered from ``GET {base_url}/models``
        with the provider key before any adapter runs (see
        ``httpcheck.discover_models`` and the orchestration in ``cli.py``).
        """
        return not self.models


@dataclass(frozen=True)
class ProviderRegistry:
    """The parsed provider specification: profiles plus default selection order."""

    profiles: Dict[str, ProviderProfile]
    order: Tuple[str, ...]  # file order; first entry is the global default

    def get(self, name: str) -> ProviderProfile:
        """Return the profile for ``name`` (raises KeyError if absent)."""
        return self.profiles[name]

    def names(self) -> Tuple[str, ...]:
        """All provider names in file order."""
        return self.order


@dataclass
class ProviderSelection:
    """One selected provider together with its API key."""

    profile: ProviderProfile
    key: str


@dataclass
class AdapterReport:
    """Uniform outcome of one adapter run."""

    harness: str
    status: str = "no-change"  # created | updated | no-change | failed
    files_created: List[str] = field(default_factory=list)
    files_updated: List[str] = field(default_factory=list)
    files_unchanged: List[str] = field(default_factory=list)
    backups: List[str] = field(default_factory=list)
    key_mode: str = "env-ref"  # env-ref | literal | n/a (no keys involved)
    parse_check: str = "not-run"  # ok | failed:<reason> | skipped (dry-run)
    provider_status: Dict[str, str] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    manual_notes: List[str] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass
class PipelineOutcome:
    """Everything one pipeline run produced that the summary needs.

    Returned by ``cli._configure`` so the summary can be rendered after the
    fact — immediately (plain/live flows) or inside the full-screen wizard's
    summary view (the content is stored on the app by ``TuiUi`` while the
    pipeline runs and rendered before the exit gate).
    """

    exit_code: int
    home_base: Optional[Path] = None
    reports: List[AdapterReport] = field(default_factory=list)
    configured_names: List[str] = field(default_factory=list)
    env_report: Optional[EnvFileReport] = None
    rc_reports: List[RcReport] = field(default_factory=list)
