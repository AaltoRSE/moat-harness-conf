"""CLI parsing, orchestration, and exit codes.

The ``moat-harness-conf`` entry point (``[project.scripts]`` in pyproject.toml and
``python -m moat-harness-conf`` via ``__main__.py``). Contains zero
harness-specific branches: everything is driven by the provider registry
(``providers.py``) and the adapter registry (``adapters/__init__.py``).

All user-facing output goes through a :class:`moat_harness_conf.ui.Ui`
implementation (see the ``ui`` package): the classic line-by-line flow (``PlainUi`",
the fallback for pipes/non-TTY runs and for ``--plain``/``--debug``) or the
live-updating Rich view (``ui/live.py``, selected automatically when stdin
and stdout are both TTYs). This module owns *what* is communicated; the UI
implementations own *how* it is rendered. The only direct terminal writes
left here are the raw interactive prompts, which run before any live view
is active.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import List, Optional, Sequence, Set, Tuple

from . import __version__
from .adapters import ADAPTERS, ProviderSelection, adapter_names, build_adapters
from .home import (
    EnvFileReport,
    RcReport,
    plan_env_entries,
    rc_paths,
    resolve_home_base,
    update_rc_file,
    write_env_file,
)
from .httpcheck import check_anthropic_messages, check_provider, discover_models
from .logging_setup import get_logger, setup_logging
from .models import AdapterReport, ModelInfo, PipelineOutcome, ProviderProfile
from .providers import (
    SPEC_ENV_VAR,
    ProviderRegistry,
    SpecificationError,
    load_provider_specification,
)
from .ui import (  # noqa: F401 — _BANNER re-exported; tests reference cli._BANNER
    _BANNER,
    PlainUi,
    Ui,
    select_ui,
)
from .ui.interactions import Interactions, PlainInteractions
from .ui.reporting import providers_table_model

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_MISSING_DEP = 2
EXIT_VALIDATION = 3
EXIT_CONFIG_WRITE = 4

#: All debugging output goes through Python's ``logging`` (see
#: ``logging_setup.py``); ``--debug`` switches this logger to DEBUG level.
logger = get_logger(__name__)


# ----------------------------------------------------------------------
# Startup import guard (safety net for source checkouts)
# ----------------------------------------------------------------------


def _check_dependencies() -> Optional[str]:
    missing = []
    for module, pip_name in (
        ("tomlkit", "tomlkit"),
        ("ruamel.yaml", "ruamel.yaml"),
        ("jsonschema", "jsonschema"),
        ("rich", "rich"),
        ("textual", "textual"),
    ):
        try:
            __import__(module)
        except ImportError:
            missing.append(pip_name)
    if missing:
        names = " ".join(missing)
        return (
            f"moat-harness-conf requires the {names} package(s) but they are not "
            "importable.\n"
            "Remedy: if installed via pipx run  pipx reinstall moat-harness-conf\n"
            f"        otherwise run       pip install {names}"
        )
    return None


# ----------------------------------------------------------------------
# Argument parsing
# ----------------------------------------------------------------------


def _version_string() -> str:
    """Return the project version for ``--version``.

    Prefers the installed distribution's metadata (authoritative for pipx/uv/pip
    installs); falls back to ``moat_harness_conf.__version__`` when the distribution
    metadata is unavailable (source checkout without install, frozen binary).
    """
    try:
        return importlib.metadata.version("moat-harness-conf")
    except importlib.metadata.PackageNotFoundError:
        return __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="moat-harness-conf",
        description=(
            "Configure agentic coding harnesses to use the providers defined in "
            "the provider specification file, writing each harness's global "
            "user configuration under a home-base directory."
        ),
    )
    parser.add_argument(
        "--provider-specification",
        default=None,
        metavar="PATH",
        help=(
            "path to the JSON provider specification file (wins over the "
            f"{SPEC_ENV_VAR} environment variable)"
        ),
    )
    parser.add_argument(
        "--provider",
        default=None,
        metavar="NAME[,NAME…]",
        help=(
            "comma-separated subset of the providers defined in the provider "
            "specification (default: all, in specification order; the first "
            "provider listed becomes each harness's default)"
        ),
    )
    parser.add_argument(
        "--harness",
        default=None,
        metavar="NAME[,NAME…]",
        help=(
            "comma-separated subset of "
            f"{','.join(adapter_names())} (default: all implemented harnesses)"
        ),
    )
    parser.add_argument(
        "--init-home-dir",
        action="store_true",
        help="use the real $HOME as home base (configure the host home directly)",
    )
    parser.add_argument(
        "--home-base",
        default=None,
        metavar="PATH",
        help=(
            "explicit home base directory (wins over $MOAT_HARNESS_CONF_HOME_BASE "
            "and --init-home-dir)"
        ),
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="skip the /models endpoint validation",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="perform everything except writes; print the full plan",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help=(
            "print the full summary table (per-provider statuses, files, key "
            "mode, backups, parse check), warnings, and manual-action notes"
        ),
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="verbose trace of every decision (all secrets masked)",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help=(
            "disable the live-updating view; use the classic line-by-line "
            "output (also implied by --debug and by non-terminal output)"
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_version_string()}",
        help="print the version string and exit",
    )
    return parser


def _parse_csv(
    raw: Optional[str],
    valid: Sequence[str],
    option: str,
) -> List[str]:
    """Parse a comma-separated list against a registry; raise UsageError."""
    if raw is None:
        return list(valid)
    names = [part.strip() for part in raw.split(",") if part.strip()]
    if not names:
        raise UsageError(f"{option}: no names given")
    invalid = [name for name in names if name not in valid]
    if invalid:
        raise UsageError(
            f"{option}: unknown name(s) {', '.join(invalid)}; valid names: {', '.join(valid)}"
        )
    if len(set(names)) != len(names):
        raise UsageError(f"{option}: duplicate names given")
    return names


class UsageError(Exception):
    """Raised for argument/usage errors (exit code 1)."""


# ----------------------------------------------------------------------
# Key collection
# ----------------------------------------------------------------------


def collect_keys(
    profiles: Sequence[ProviderProfile],
    stdin_is_tty: bool,
    interactions: Optional[Interactions] = None,
    ui: Optional[Ui] = None,
) -> Tuple[List[ProviderSelection], List[Tuple[ProviderProfile, str]]]:
    """Offer each provider for configuration, then gather its key.

    In interactive runs (stdin a TTY) every provider — including one whose
    key is already in the environment — is first offered for configuration:
    declining skips it exactly like an empty key answer. A confirmed
    provider takes its key from its environment variable when set (no key
    prompt) and otherwise from :meth:`Interactions.ask_key`. Keys are never
    accepted as CLI arguments. In non-interactive mode nothing is asked: the
    confirmation is skipped and a missing env var is a hard error for that
    provider. An empty answer at the key prompt skips the provider too.

    The questions themselves are asked through ``interactions`` — classic
    prompts (:class:`PlainInteractions`) or full-screen panels — which also
    render the provider's ``info_messages`` texts: ``question_message``
    around the configure-provider question, ``api_key_message`` with the
    hidden key prompt (the latter only when the key must actually be
    entered, not when it comes from the environment, and never in
    non-interactive runs, where nothing is asked).

    Returns ``(selections, skipped)`` where ``skipped`` holds
    ``(profile, reason)`` pairs with reason ``"declined"`` (no at the
    confirmation prompt) or ``"empty-key"`` (empty answer at the key
    prompt), so the caller can print an accurate note for each.
    """
    if interactions is None:
        interactions = PlainInteractions(ui=ui if ui is not None else PlainUi())
    selections: List[ProviderSelection] = []
    skipped: List[Tuple[ProviderProfile, str]] = []
    for profile in profiles:
        if stdin_is_tty:
            logger.debug("asking whether to configure provider '%s'", profile.name)
            if not interactions.confirm_provider(profile):
                logger.debug(
                    "provider '%s' skipped: declined at the confirmation prompt", profile.name
                )
                skipped.append((profile, "declined"))
                continue
        key = os.environ.get(profile.api_key_env, "").strip()
        if key:
            logger.debug("provider '%s': key taken from $%s", profile.name, profile.api_key_env)
            selections.append(ProviderSelection(profile=profile, key=key))
            continue
        if not stdin_is_tty:
            raise UsageError(
                f"missing API key for provider '{profile.name}': set "
                f"{profile.api_key_env} or run interactively to be prompted"
            )
        logger.debug("prompting for provider '%s' key (hidden input)", profile.name)
        key = interactions.ask_key(profile)
        if not key:
            logger.debug("provider '%s' skipped: empty answer at key prompt", profile.name)
            skipped.append((profile, "empty-key"))
            continue
        logger.debug("provider '%s': key received from interactive prompt", profile.name)
        selections.append(ProviderSelection(profile=profile, key=key))
    return selections, skipped


#: Printed when every selected provider was skipped (declined or empty key).
NO_PROVIDERS_MESSAGE = (
    "No providers were configured, so no endpoints were set up. "
    "Re-run moat-harness-conf to configure them."
)


def announce_provider_status(
    profiles: Sequence[ProviderProfile],
    selections: Sequence[ProviderSelection],
    skipped: Sequence[Tuple[ProviderProfile, str]],
    ui: Ui,
) -> None:
    """Show every selected provider's status as the ``provider | status`` table.

    Replaces the historical per-provider note lines: one row per selected
    provider (specification order), ``configured`` or ``skipped``. The skip
    reasons remain on the debug log; the startup banner already explains the
    re-run behavior.
    """
    ui.table(providers_table_model(profiles, [sel.profile.name for sel in selections]))
    for profile, reason in skipped:
        if reason == "declined":
            logger.debug("provider '%s' skipped: declined at the confirmation prompt", profile.name)
        else:
            logger.debug("provider '%s' skipped: no API key entered", profile.name)


# ----------------------------------------------------------------------
# Orchestration
# ----------------------------------------------------------------------


def collect_env_aliases(harness_names: List[str], default_profile: ProviderProfile) -> dict:
    """Aggregate env aliases declared by the selected adapters.

    Aliases are derived env-file exports (e.g. ``OPENAI_API_KEY`` →
    ``$GATEWAY_API_KEY``) that harnesses resolve from the process
    environment; the key value itself is still persisted exactly once.
    """
    aliases: dict = {}
    for name in harness_names:
        for var, template in ADAPTERS[name].env_aliases(default_profile).items():
            aliases.setdefault(var, template)
    return aliases


def resolve_specification_path(specification_flag: Optional[str]) -> Optional[Path]:
    """Resolve the provider specification file path.

    Precedence: ``--provider-specification`` → ``$MOAT_HARNESS_CONF_PROVIDERS``.
    Returns ``None`` when neither is set (the caller turns that into a usage
    error — providers are no longer hard-coded in the code base).
    """
    if specification_flag:
        path = Path(specification_flag).expanduser()
        logger.debug("provider specification: %s (from --provider-specification)", path)
        return path
    env_value = os.environ.get(SPEC_ENV_VAR, "").strip()
    if env_value:
        path = Path(env_value).expanduser()
        logger.debug("provider specification: %s (from $%s)", path, SPEC_ENV_VAR)
        return path
    return None


def discover_selection_models(
    selections: List[ProviderSelection],
    no_verify: bool,
    ui: Optional[Ui] = None,
) -> Tuple[List[ProviderSelection], Set[str], List[str]]:
    """Discover model catalogs for providers whose specification omits ``models``.

    For each such provider, ``GET {base_url}/models`` is queried with the
    provider key and the response becomes the profile's model catalog; the
    first discovered model is the default unless the specification named a
    ``default_model`` (which must then be offered by the endpoint). A
    successful discovery also proves the endpoint works with the key, so the
    caller can skip the separate validation call for that provider (one
    ``/models`` call per provider, never two).

    With ``--no-verify`` and a specification-provided ``default_model``, a
    failed discovery falls back to configuring exactly that one model (with
    unknown metadata) instead of failing the run.

    Returns ``(selections, discovery_validated, failures)``: the possibly
    rebuilt selection list, the names of providers whose ``/models`` call
    already succeeded (validation can be skipped for them), and human-readable
    failure details for providers that could not be resolved.
    """
    ui = ui if ui is not None else PlainUi()
    resolved: List[ProviderSelection] = []
    discovery_validated: Set[str] = set()
    failures: List[str] = []
    for sel in selections:
        profile = sel.profile
        if not profile.needs_discovery:
            resolved.append(sel)
            continue
        logger.debug(
            "discovering models for provider '%s' via GET %s/models",
            profile.name,
            profile.base_url,
        )
        ui.stage_start("discover", profile.name)
        ok, detail, models, default_model = discover_models(profile, sel.key)
        if ok:
            ui.stage_result("discover", profile.name, f"discover: {detail}", ok=True)
            discovery_validated.add(profile.name)
            resolved.append(
                ProviderSelection(
                    profile=replace(profile, models=models, default_model=default_model),
                    key=sel.key,
                )
            )
            continue
        if no_verify and profile.default_model:
            # Escape hatch: the endpoint is unreachable from here, but the
            # specification names the model to use — configure exactly that
            # one model (metadata unknown, hence omitted by the adapters).
            fallback = ModelInfo(
                id=profile.default_model,
                display_name=profile.default_model,
                context_window=0,
                max_output_tokens=0,
            )
            ui.say(
                f"warning: model discovery failed for provider '{profile.name}' ({detail}); "
                f"configuring only the specification's default_model "
                f"'{profile.default_model}' with unknown metadata (--no-verify)"
            )
            ui.stage_failed("discover", profile.name)
            resolved.append(
                ProviderSelection(profile=replace(profile, models=(fallback,)), key=sel.key)
            )
            continue
        ui.stage_failed("discover", profile.name)
        failures.append(detail)
    return resolved, discovery_validated, failures


def probe_anthropic_messages(
    selections: List[ProviderSelection],
    ui: Optional[Ui] = None,
) -> List[ProviderSelection]:
    """Probe each provider for the Anthropic messages API (claude's protocol).

    Runs once per provider, after model discovery (the minimal probe
    completion names the provider's default model) and before the /models
    validation. The result is stored on the profile (``anthropic_messages``
    via ``dataclasses.replace``, like discovery does for catalogs): True =
    supported, False = not supported — the claude adapter then leaves the
    harness unconfigured and its ``ANTHROPIC_AUTH_TOKEN`` env alias is
    omitted. A failed probe never fails the run.
    """
    ui = ui if ui is not None else PlainUi()
    probed: List[ProviderSelection] = []
    for sel in selections:
        profile = sel.profile
        logger.debug(
            "probing provider '%s' for the Anthropic messages API",
            profile.name,
        )
        ui.stage_start("anthropic", profile.name)
        ok, detail, messages_url = check_anthropic_messages(profile, sel.key)
        ui.stage_result("anthropic", profile.name, f"anthropic: {detail}", ok=ok)
        if not ok:
            ui.say(
                f"note: claude will not be configured for provider '{profile.name}' "
                "(no Anthropic messages API)"
            )
        probed.append(
            ProviderSelection(
                profile=replace(
                    profile,
                    anthropic_messages=ok,
                    anthropic_messages_url=messages_url,
                ),
                key=sel.key,
            )
        )
    return probed


def run(argv: Optional[Sequence[str]] = None) -> int:
    """Run moat-harness-conf; returns the process exit code."""
    # UI selection before the banner (the banner is user-facing output too).
    # The flags are not parsed yet, so selection assumes the terminal default;
    # --plain/--debug downgrade right after parsing — safe because no live
    # region starts before the first HTTP stage, so nothing has been drawn.
    ui = select_ui(sys.stdin.isatty(), sys.stdout.isatty(), debug=False, plain=False)
    ui.banner()

    dep_problem = _check_dependencies()
    if dep_problem:
        ui.error(dep_problem)
        return EXIT_MISSING_DEP

    parser = build_parser()
    args = parser.parse_args(argv)
    # Logging standard: configure the package logger once, right after the
    # flags are known (--debug ⇒ DEBUG level, otherwise WARNING).
    setup_logging(args.debug)
    if args.debug or args.plain:
        ui = PlainUi()

    # Load the provider specification first: everything downstream (provider
    # name validation, key collection, validation, adapters) derives from it.
    spec_path = resolve_specification_path(args.provider_specification)
    if spec_path is None:
        ui.error(
            "error: no provider specification given; pass --provider-specification "
            f"PATH or set ${SPEC_ENV_VAR} (see the examples/ folder for the format)"
        )
        return EXIT_USAGE
    try:
        registry = load_provider_specification(spec_path)
    except SpecificationError as exc:
        ui.error(f"error: {exc}")
        return EXIT_USAGE

    try:
        provider_names = _parse_csv(args.provider, registry.names(), "--provider")
        harness_names = _parse_csv(args.harness, adapter_names(), "--harness")
    except UsageError as exc:
        ui.error(f"error: {exc}")
        return EXIT_USAGE
    logger.debug(
        "selection: providers=[%s] harnesses=[%s] dry-run=%s",
        ", ".join(provider_names),
        ", ".join(harness_names),
        args.dry_run,
    )

    # Full-screen mode: the Textual wizard captures the whole terminal for
    # the rest of the run (intro, questions, endpoint verification, summary
    # view, exit gate); all output stays inside the Textual view. The
    # pre-flight checks above deliberately stay on plain stderr — a broken
    # specification or argument must not require a UI to be readable.
    if sys.stdin.isatty() and sys.stdout.isatty() and not args.debug and not args.plain:
        return _run_fullscreen(args, registry, provider_names, harness_names)

    # Plain/live flows ask their questions through PlainInteractions (the
    # prompts are unchanged, byte for byte). Never prompts in non-interactive
    # runs: an interactions object is only attached when stdin is a TTY.
    interactions: Optional[Interactions] = None
    if sys.stdin.isatty():
        interactions = PlainInteractions(ui=ui)

    # Resolve the home base before asking for keys and announce it: the user
    # should know where the configuration will be written before entering any
    # secrets.
    try:
        home_base = resolve_home_base(
            args.home_base,
            args.init_home_dir,
            prompt=interactions.ask_home_base if interactions is not None else None,
        )
    except RuntimeError as exc:
        ui.error(f"error: {exc}")
        return EXIT_USAGE
    ui.say(f"Home base: {home_base}")

    try:
        selections, skipped_profiles = collect_keys(
            [registry.get(name) for name in provider_names],
            stdin_is_tty=sys.stdin.isatty(),
            interactions=interactions,
            ui=ui,
        )
    except UsageError as exc:
        ui.error(f"error: {exc}")
        return EXIT_USAGE

    # A provider is skipped entirely (no adapter entry, no validation, no
    # env-file entry) when it is declined at the confirmation prompt or its
    # key prompt is answered empty; the provider | status table shows it.
    announce_provider_status(
        [registry.get(name) for name in provider_names], selections, skipped_profiles, ui
    )
    if not selections:
        ui.say(NO_PROVIDERS_MESSAGE)
        return EXIT_OK

    if not args.dry_run:
        home_base.mkdir(parents=True, exist_ok=True)

    # Discovery, probing, validation, adapters, env/rc writes, and the
    # summary — everything that can hold the live view. Wrapped so the view
    # always releases the terminal, even on unexpected errors. The summary
    # itself is rendered inside _configure_and_report (same call path for
    # every UI mode).
    outcome = _configure_and_report(args, ui, home_base, selections, harness_names)
    return outcome.exit_code


def _rc_plan_action(rc: Path, dry_run: bool) -> str:
    """Describe what will happen to one rc file (a verbose plan line)."""
    if not rc.exists():
        return "create" if not dry_run else "would create"
    guarded = ""
    with contextlib.suppress(OSError):
        guarded = rc.read_text(encoding="utf-8")
    if "# >>> moat-harness-conf >>>" in guarded:
        return "source block already present"
    return "append source block" if not dry_run else "would append source block"


def _configure_and_report(
    args: argparse.Namespace,
    ui: Ui,
    home_base: Path,
    selections: List[ProviderSelection],
    harness_names: List[str],
) -> PipelineOutcome:
    """Run the post-key pipeline, then render the summary, on every path.

    Every UI mode renders the final block here — the plain/live flows print
    it to stdout, the full-screen wizard's ``TuiUi`` draws it into the
    summary panel before the exit gate. ``ui.finish()`` is guaranteed even
    when the pipeline raises.
    """
    try:
        outcome = _configure(args, ui, home_base, selections, harness_names)
        ui.summary(outcome, args.dry_run, args.verbose)
        return outcome
    finally:
        ui.finish()


def _configure(
    args: argparse.Namespace,
    ui: Ui,
    home_base: Path,
    selections: List[ProviderSelection],
    harness_names: List[str],
) -> PipelineOutcome:
    """Discover, probe, validate, configure, and write — the post-key pipeline.

    Called by :func:`_configure_and_report` once the keys are collected;
    carries the run from model discovery through the env/rc writes. All
    progress output goes through ``ui``; ``args`` supplies the
    ``--dry-run``/``--verbose``/``--no-verify`` behavior. Selections are
    replaced in place as discovery and the Anthropic probe refine the
    profiles. The summary itself is rendered by the caller from the returned
    :class:`PipelineOutcome`.
    """
    # Providers whose specification omits the model catalog get it discovered
    # from the /models endpoint now, after the keys are known (see §5/§8 of
    # AGENTS.md). This must happen before the adapters run. A failed discovery
    # aborts the run (exit 3) — without a model catalog there is nothing to
    # configure — except the --no-verify escape hatch with a spec'd default.
    reports: List[AdapterReport] = []
    selections, discovered_validated, discovery_failures = discover_selection_models(
        selections, no_verify=args.no_verify, ui=ui
    )
    if discovery_failures:
        for failure in discovery_failures:
            ui.error(f"error: {failure}")
        ui.error(
            "error: model discovery failed; refusing to write configs (a provider "
            "without a model catalog cannot be configured — check the endpoint/key, "
            "give the provider an explicit 'models' list in the specification, or "
            "set its 'default_model' and use --no-verify to configure just that model)"
        )
        return PipelineOutcome(
            exit_code=EXIT_VALIDATION,
            home_base=home_base,
            reports=reports,
            configured_names=[sel.profile.name for sel in selections],
        )

    # Probe whether the providers also expose the Anthropic messages API
    # (claude's native protocol), once per provider. Runs after discovery (the
    # minimal probe completion names the provider's default model) and before
    # the /models validation, so the dry-run plan — whose env-file entries
    # include the probe-gated claude env alias — still prints before
    # validation. Skipped with --no-verify (the claude adapter then configures
    # optimistically) and when claude is not among the selected harnesses.
    if "claude" in harness_names and not args.no_verify:
        selections = probe_anthropic_messages(selections, ui=ui)
    else:
        logger.debug(
            "skipping the Anthropic messages probe (%s)",
            "claude not selected" if "claude" not in harness_names else "--no-verify",
        )

    # Print the resolution plan. The home base is already announced before
    # the key prompts (see above); the env-file and rc-file plan sections are
    # verbose-level detail: the default output already reports the env/rc
    # outcomes after the run. Printed after discovery and the messages probe
    # (the plan depends on their results via derived env aliases) and before
    # the /models validation, so a validation failure never hides what was
    # already resolved.
    sel_pairs = [(s.profile, s.key) for s in selections]  # resolved catalogs
    aliases = collect_env_aliases(harness_names, selections[0].profile)
    if args.verbose:
        env_plan: EnvFileReport = plan_env_entries(home_base, sel_pairs, aliases)
        plan_lines = ["Env file entries (values fully masked):"]
        plan_lines.extend(f"  export {var}={masked}" for var, masked in env_plan.entries)
        plan_lines.append("RC files:")
        for rc in rc_paths(home_base):
            plan_lines.append(f"  {rc}: {_rc_plan_action(rc, args.dry_run)}")
        ui.plan(plan_lines)

    # Validate each selected provider once (host-side; containers inherit
    # host networking). Providers whose catalog was just discovered skip the
    # second /models call — discovery already validated them.
    if not args.no_verify:
        all_ok = True
        for sel in selections:
            if sel.profile.name in discovered_validated:
                logger.debug(
                    "provider '%s': /models already fetched during discovery; "
                    "skipping re-validation",
                    sel.profile.name,
                )
                continue
            logger.debug(
                "validating provider '%s' via GET %s/models",
                sel.profile.name,
                sel.profile.base_url,
            )
            ui.stage_start("validate", sel.profile.name)
            ok, detail = check_provider(sel.profile, sel.key)
            ui.stage_result("validate", sel.profile.name, f"validate: {detail}", ok=ok)
            if not ok:
                all_ok = False
        if not all_ok:
            ui.error(
                "error: provider validation failed; refusing to write configs "
                "(use --no-verify to proceed anyway)"
            )
            return PipelineOutcome(
                exit_code=EXIT_VALIDATION,
                home_base=home_base,
                reports=reports,
                configured_names=[sel.profile.name for sel in selections],
            )
    else:
        ui.say("skipping endpoint validation (--no-verify)")

    # Configure harnesses via the registry (zero harness-specific branches).
    # Container mode unless --init-home-dir: the moat runner mounts the home
    # base at the container's home path, so the container is the sandbox.
    adapters = build_adapters(
        harness_names,
        home_base,
        selections,
        dry_run=args.dry_run,
        container_mode=not args.init_home_dir,
    )
    reports = []
    for adapter in adapters:
        logger.debug("running adapter: %s", adapter.name)
        ui.harness_start(adapter.name)
        report = adapter.run()
        ui.harness_end(report)
        reports.append(report)

    # Managed env file + rc integration (real writes only when not dry-run).
    env_report = write_env_file(home_base, sel_pairs, aliases=aliases, dry_run=args.dry_run)
    rc_reports: List[RcReport] = []
    for rc in rc_paths(home_base):
        rc_reports.append(update_rc_file(rc, dry_run=args.dry_run))

    # Summaries cover the providers actually configured: a key-skipped
    # provider has no statuses and must not shift the default marker.
    configured_names = [sel.profile.name for sel in selections]
    exit_code = EXIT_CONFIG_WRITE if any(not r.ok for r in reports) else EXIT_OK
    return PipelineOutcome(
        exit_code=exit_code,
        home_base=home_base,
        reports=reports,
        configured_names=configured_names,
        env_report=env_report,
        rc_reports=rc_reports,
    )


def _run_fullscreen(
    args: argparse.Namespace,
    registry: ProviderRegistry,
    provider_names: List[str],
    harness_names: List[str],
) -> int:
    """Run the whole flow inside the full-screen Textual wizard.

    The app captures the terminal (alternate screen) for the intro, the
    questions (home base, provider confirmations, key entry), and the
    endpoint verification view; the pipeline itself runs in a Textual thread
    worker, driving a :class:`moat_harness_conf.ui.tui.TuiUi`. The final summary is
    rendered into the wizard's summary panel before the exit gate — in the
    UI flow all outputs go to the Textual view, nothing is reprinted to the
    restored terminal.
    """
    from .ui.tui import WizardApp  # late import: plain flows never pay for it

    profiles = [registry.get(name) for name in provider_names]
    app = WizardApp(
        args=args,
        profiles=profiles,
        harness_names=harness_names,
        pipeline=_configure_and_report,
    )
    code = app.run()
    return code if code is not None else EXIT_OK


def main() -> None:
    """Console-script entry point."""
    sys.exit(run())


if __name__ == "__main__":  # pragma: no cover
    main()
