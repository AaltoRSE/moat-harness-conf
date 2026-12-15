# AGENTS.md — moat-harness-conf

Instructions for an implementing agent working on **moat-harness-conf**: a Python
CLI that configures agentic coding harnesses ("harnesses") to talk to one or
more LLM providers ("profiles") defined in a **provider specification file**
(§5), given API keys.

The system described here is **implemented**; this document is its
authoritative description. Keep it in sync with the code: when you change the
architecture, update the matching section here. The design is **prescriptive**
— do not invent a different architecture. New facts (a harness changing its
config format, a new harness, a new provider) must be verified before coding:
ask the user whether they want to provide a link/reference before doing any
web research — never crawl or browse on your own initiative without
permission.

---

## 1. Goal

One command configures any subset of ten harnesses to talk to one or more
providers from the provider specification (§5), writing each harness's
**global user configuration** under a chosen **home base** directory. Keys are
supplied via environment variables or an interactive hidden prompt — never as
CLI arguments. Provider facts live in the specification file, not the code
base: adding or changing a provider never requires a code change. Two of the
harnesses (``vscode``/``vscodium``) configure an editor's user settings
(no provider, no key — see the §7 table).

### Runtime context — why a home base

The harnesses are not run directly on the host. They are launched through a
container runner ("moat") that starts each harness in a container (Apptainer or
Docker) and **bind-mounts the home base at the user's home-directory path inside
the container**. At runtime, the home base *is* `$HOME`: `<base>/.codex/config.toml`
is read as `~/.codex/config.toml`, `<base>/.bashrc` is `~/.bashrc`, and so on.
Design every write from that perspective:

- The home base is not a scratch or test directory — it is the harnesses' real
  runtime home.
- Host-side absolute paths of the base must never be baked into harness configs:
  inside the container the base lives at the container's home path, not at its
  host path. Use `$HOME`-style or config-file-relative references instead.
- Host environment variables are passed into containers by default, so a key
  exported on the host reaches the harness inside the container too (a second
  key-delivery channel — see §9).

## 2. Non-goals (do not build)

- Per-project configuration (only harness *global* config paths, rooted at home base).
- Installing or detecting harnesses. No `which`/PATH checks. `--harness` is the only filter.
- Cursor support (dropped).
- Keys passed as CLI parameters (forbidden outright — shell history / `ps` leakage).
- CI configuration.
- Automatic `git commit` (see §11).
- Creating or modifying environments/config for the container runner (that is the
  user's `env create -H <base>` step, done outside this script). This script only
  prepares the directory such an environment points at.

## 3. CLI specification

The `moat-harness-conf` command is provided via pyproject.toml `[project.scripts]`:

```toml
[project.scripts]
moat-harness-conf = "moat_harness_conf.cli:main"
```

All CLI code (argument parsing, orchestration, exit codes) lives in
`moat_harness_conf/cli.py` (`run()` returns the exit code, `main()` wraps it in
`sys.exit`); `moat_harness_conf/__main__.py` is a thin delegator so
`python -m moat_harness_conf` also works from a source checkout.

```
moat-harness-conf [--provider-specification=PATH] [--provider=NAME[,NAME…]]
             [--harness=NAME[,NAME…]] [--init-home-dir] [--home-base=PATH]
             [--no-verify] [--dry-run] [--verbose] [--debug] [--version] [--help]
```

| Flag | Semantics |
|---|---|
| `--provider-specification PATH` | Path to the JSON provider specification (§5). Wins over the `MOAT_HARNESS_CONF_PROVIDERS` environment variable. Missing/invalid file → usage error (exit 1). |
| `--provider` | Comma-separated subset of the providers defined in the specification. Default: all, in specification order. Order matters (see §5 default-model rule). Unknown name → usage error listing the valid names from the specification. |
| `--harness` | Comma-separated subset of `aider,claude,cline,codex,goose,oh-my-pi,opencode,pi,vscode,vscodium`. Default: all ten. Validated against the adapter registry. |
| `--init-home-dir` | Use the user's real `$HOME` as home base — i.e. configure the host home for running harnesses directly on the host instead of inside containers. Host mode also disables container-mode sandbox relaxation (Codex `sandbox_mode`; §7/§8). |
| `--home-base PATH` | Explicit home base; wins over `$MOAT_HARNESS_CONF_HOME_BASE` and over `--init-home-dir`. |
| `--no-verify` | Skip the `/models` endpoint validation and the Anthropic messages probe (§8). Does not skip model discovery (§5): a discovery-mode provider still needs the endpoint for its catalog, falling back to a spec'd `default_model` alone if discovery fails. |
| `--dry-run` | Perform everything except writes: resolve paths, collect keys, run validation, run every adapter in dry-run mode (they load/merge but write nothing), and print the plan (home base; with `--verbose` also the masked env-file entries and the rc-file plan). Would-create/would-update statuses follow the `--verbose` rules. |
| `--verbose` | Print the full summary table (per harness × provider statuses, files, key mode, backups, parse check), warnings, manual-action notes, and the resolution plan (masked env-file entries, rc-file plan). Default output is the brief summary (§11). |
| `--debug` | Verbose trace of every decision: path resolution, merge steps, HTTP calls, file creation, backups, rc-file edits. Emitted through Python `logging` at DEBUG level on the `moat_harness_conf` logger (see §11 Logging); **all secrets must be masked** in debug output. Implies `--plain` (the trace and an in-place redraw fight over the terminal). |
| `--plain` | Disable the live-updating view (`ui/live.py`); use the classic line-by-line output. Also selected automatically when stdin or stdout is not a TTY. |
| `--version` | Print the version string (`moat-harness-conf <version>`) and exit 0. Resolved from the installed distribution metadata, falling back to `moat_harness_conf.__version__` when unavailable. |

### Key input rules

- In interactive runs (stdin a TTY) each selected provider — including one
  whose key is already in the environment — is first offered for
  configuration (`Configure provider '<name>' (<display_name>)? [Y/n]`,
  bare Enter = yes; declining skips it like an empty key). A confirmed
  provider takes its key from (in order):
  1. The provider's environment variable, if already set and non-empty (no
     key prompt).
  2. Interactive hidden prompt (`getpass.getpass`), labelled with the env var
     name and a `[leave empty to skip]` reminder.
- If stdin is not a TTY nothing is asked (non-interactive mode must never
  hang): the confirmation is skipped and a missing env var is a hard error
  for that provider.
- An empty answer at the interactive key prompt **skips that provider**: it is not
  configured (no adapter entry, no validation, no env-file entry) and a note
  tells the user they can re-run the tool after retrieving the key. The next
  configured provider becomes the default. If every selected provider is
  skipped, nothing is written and the run exits 0.
- **Never** accept keys as flags/positional args. There is no `--key` option; do not add one.
- Keys must never appear in logs, debug output, error messages, or the summary —
  they are masked **fully** as `***` (no key material, not even last characters;
  `moat_harness_conf.home.mask_key` is the single masking helper).

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success (including partial success where a provider's validation failed only with `--no-verify`… see §8) |
| 1 | Usage / argument error (including missing non-interactive key) |
| 2 | Missing dependency (see §10) |
| 3 | Provider validation failed (no `--no-verify`) |
| 4 | Config read/write/parse failure for at least one file |

## 4. Home base resolution

Resolve in this order (`moat_harness_conf.home.resolve_home_base`): `--home-base` →
`--init-home-dir` (`$HOME`) → `$MOAT_HARNESS_CONF_HOME_BASE` → if it is unset,
interactively prompt for the path (only when stdin is a TTY; otherwise a
usage error).

- Create the home base directory (and parents) if it does not exist (skipped in dry-run).
- All harness config paths are the harness's usual **global** config path, but
  relative to home base — see the per-harness table in §7. A container
  environment is later pointed at this directory and it becomes `$HOME` at
  runtime (§1), so the standard global locations relative to the base are
  exactly what the harnesses will read.
- **User-facing output:** all presentation goes through a `Ui` implementation
  (the `moat_harness_conf/ui` package): `PlainUi` (classic line-by-line, byte-compatible
  with the historical output — the fallback for pipes/non-TTY runs and for
  `--plain`/`--debug`), `LiveUi` (`moat_harness_conf/ui/live.py`, Rich-based,
  an in-place status panel for the discovery/probe/validation/adapter stages
  plus the same summary as a table), or `TuiUi` (`moat_harness_conf/ui/tui.py`,
  driving the full-screen wizard's endpoint verification view and summary
  content). Three interaction surfaces:
  the full-screen Textual wizard (selected automatically when stdin and stdout
  are both TTYs and neither `--plain` nor `--debug` is given — it captures the
  whole terminal via the alternate screen, shows one centered panel per
  question behind a size-gated shared header, runs the pipeline in a thread
  worker, shows an endpoint verification view while it runs (one row per
  selected provider: verified / failed / skipped with `--no-verify`, plus a
  compact messages area for notes/warnings/errors), stops at a completion
  gate, and then shows the bordered summary view (provider/harness tables,
  extras) whose Enter exits the app),
  the live panel, and the classic line-by-line flow. All flows carry the same
  content; only rendering differs. The questions themselves (home-base path,
  provider confirmation, hidden key entry) are abstracted behind
  `moat_harness_conf.ui.interactions.Interactions` (`PlainInteractions` = the
  classic prompts, `TextualInteractions` = the wizard's panels). Every run
  starts with a fixed ASCII-art banner
  (`moat_harness_conf.cli._BANNER`) and a short description of what the tool does,
  including the per-provider configuration confirmation and the empty-key-skip
  rule — purely presentational. The resolved home
  base is then announced (`Home base: …`) **before** the API-key prompts, so
  the user knows where the configuration will be written before entering any
  secrets; it is printed exactly once per run. After that, the
  *default* output is a description of what
  was configured — a ``provider | status`` table (``configured``/``skipped``,
  every selected provider in specification order, shown right after the key
  prompts), then the brief summary: the ``Providers:`` line (default marked)
  and the harness table (``harness | status | providers``, one row per
  harness). Warnings, manual-action notes, the env/rc file status lines, and
  the full per-provider table appear only with `--verbose`. Failures are
  always shown. The
  table *content* is shared: every mode renders the same models from
  ``ui/reporting.py`` (plain: aligned text; live view and the wizard's summary
  panel: Rich tables — which wrap instead of eliding). Apart from the banner's
  brief mention that the tool is designed for the moat container runner (with
  the `--init-home-dir` escape hatch for direct host use), no output talks
  about containerization (the mechanics of §1/§9 are documented in README and
  code docstrings instead).
- Write shell startup files (`.bashrc`, `.zshrc`) inside the base, not on the
  host — at container runtime these are the `$HOME` startup files the harnesses'
  shells read.

## 5. Provider specification (`moat_harness_conf/providers.py`)

The specification's value objects live in `moat_harness_conf/models.py`
(`ModelInfo`, `AdapterSetting`, `ProviderProfile`, `ProviderRegistry`); the
embedded JSON Schema and its key vocabularies live in
`moat_harness_conf/schemas.py`. `adapter_settings` blocks are stored verbatim
on the profile as `AdapterSetting` objects — defaults for settings a provider
does not declare are applied by the consuming adapters (e.g. the codex
overlay name defaults to the provider name in `adapters/codex.py`), not by
the loader.

Provider facts are **not hard-coded** in the code base. They are read from a
JSON **provider specification file**, located via (in order of precedence,
`moat_harness_conf.cli.resolve_specification_path`):

1. `--provider-specification PATH`
2. the `MOAT_HARNESS_CONF_PROVIDERS` environment variable
3. neither set → usage error (exit 1) with a remedy message

`load_provider_specification(path)` parses and strictly validates the file and
returns a `ProviderRegistry` (`profiles` dict + `order` tuple). Validation is
strict so spec typos fail loudly: structure, types, and allowed keys are
validated with the `jsonschema` package (Draft 2020-12; the schema is embedded
in `schemas.py` as `SPEC_SCHEMA`), and cross-field / cross-provider
invariants JSON Schema cannot express are checked in code: unknown keys (top level, provider, model)
are rejected; required fields must be present; when an explicit `models`
list is given, `default_model` must be present and a member of it;
`auth_header` is required for `auth: "header"`; names must match
`^[a-z0-9][a-z0-9_-]*$` (they become TOML/JSON/YAML keys in harness configs);
duplicate names and empty model lists are rejected. All problems raise
`SpecificationError` with a message identifying the file and the offending
key (surfaced as exit code 1).

**Discovery mode:** a provider may omit `models` (and `default_model`) — its
catalog is then not known at load time (`ProviderProfile.needs_discovery`).
After the keys are collected, `moat-harness-conf` queries `GET {base_url}/models`
with the key (`httpcheck.discover_models`) and builds the catalog from the
response: model ids from `id` (fallbacks `model`/`name`), `display_name` when
offered, and context/output limits under their common spellings
(`context_window`, `context_length`, `max_model_len`, `max_output_tokens`,
`max_completion_tokens`, …). Metadata the gateway does not provide is
**unknown**, represented as `0`; adapters omit unknown metadata instead of
writing zeroes (pi `contextWindow`/`maxTokens`, opencode `limit`, codex
`context_window` — pre-existing values are preserved). Codex is the
exception for `truncation_policy`: codex-cli (verified against 0.167.0)
requires it on every catalog entry and fails to parse the catalog
otherwise, so it is always written — limit `min(context_window, 500_000)`
when known, `500_000` when unknown (never a zero limit).
The default model is the spec's `default_model` when given (it must be
offered by the endpoint, else discovery fails) or the first discovered model.
A successful discovery also proves the endpoint works with the key, so the
separate validation call (§8) is skipped for that provider — one `/models`
call per provider, never two. If discovery fails: error, exit code 3 —
except with `--no-verify` **and** a spec'd `default_model`, in which case a
single-model catalog (metadata unknown) is configured with a warning.

Schema (all fields shown; optional ones noted):

```json
{
  "providers": [
    {
      "name": "llm-gateway",
      "display_name": "Example LLM Gateway",
      "base_url": "https://llm-gateway.example/api/v1",
      "api_key_env": "LLM_GATEWAY_KEY",
      "auth": "bearer",
      "default_model": "example-org/model-a",
      "models": [
        {"id": "example-org/model-a", "display_name": "Model A",
         "context_window": 1048576, "max_output_tokens": 65536}
      ],
      "adapter_settings": {
        "pi": {"api": "openai-completions", "input": ["text", "image"]},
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
```

- Required provider fields: `name`, `base_url`, `api_key_env`, `auth`
  (`bearer` or `header`). Optional: `display_name` (defaults to `name`),
  `auth_header` (required for `header` auth), `adapter_settings`
  (harness-specific settings keyed by adapter name, using each harness's own
  terminology: `pi.api` — the pi/oh-my-pi `api` field, default
  `openai-completions`, applies to the whole pi family; `pi.input` — the
  default model input modalities (`text`/`image`) written to models that
  declare no `input` of their own, default `["text", "image"]`;
  `opencode.npm` —
  default `@ai-sdk/openai-compatible`; `opencode.input` — the default model
  input modalities (`text`/`image`) written to models that declare no
  `modalities.input` of their own, default `["text", "image"]`;
  `codex.disable_response_storage` —
  default `false`; `codex.profile` — the name under which the provider is
  selectable in codex via `codex -p <name>`; defaults to `name`, must be
  unique across the specification), `info_messages` (optional texts shown
  around the interactive prompts: `question_message` is printed before the
  configure-provider question, `api_key_message` above the hidden API-key
  prompt — only when the key must actually be entered, never when it comes
  from the environment; missing/empty values mean no extra output),
  `models` + `default_model` (explicit
  catalog; both required together — omitting `models` switches the provider
  to discovery mode, see above; an explicit empty `models: []` is rejected as
  a likely typo).
- Required model fields: `id`, `display_name`, `context_window`,
  `max_output_tokens` (positive integers).
- The order of the `providers` array is the default selection order; the
  first entry becomes each harness's default provider (the default-model
  rule in §7).
- Example specification files are tracked in `examples/` and contain only
  generic placeholders (`example.org` domains, made-up model ids) — never real
  endpoints, institutional hostnames, or key material. Keep the shipped
  examples in sync when the schema changes, and keep them passing
  `load_provider_specification` validation. Real (deployment-specific)
  specifications live outside the repository.

Catalogs come either from the specification (explicit `models`) or, in
discovery mode, from a runtime `GET {base_url}/models` query (see above) —
never from any other source.

**Default-model rule when both providers are configured into one harness:** the
provider listed first in `--provider` (or the default order when omitted) is the
harness's default provider; its `default_model` becomes the harness default
model (`adapter.default_selection` is the first selection). The other provider
is still fully configured and switchable — except in single-endpoint harnesses
(claude, aider, goose), where only the default is written and the rest are
reported as manual-action notes (§7).

## 6. Architecture

```
.
├── AGENTS.md
├── README.md               # user-facing docs
├── LICENSE                 # MIT
├── examples/               # tracked example provider specification files (generic placeholders) + README
├── hooks/                  # PyInstaller hooks for the frozen binary
│   └── pyi_rth_ca_certs.py # runtime hook: SSL_CERT_FILE -> bundled certifi CA file
├── pyproject.toml          # packaging: metadata, deps, dev group (PEP 735), [project.scripts]; ruff/pytest/pyright config
├── .pre-commit-config.yaml
├── .secrets.baseline       # detect-secrets baseline used by the pre-commit hook (tracked)
├── .gitignore
├── moat_harness_conf/
│   ├── __init__.py
│   ├── cli.py              # CLI parsing, orchestration, exit codes (the [project.scripts] target)
│   ├── __main__.py         # thin delegator to cli.main() → python -m moat_harness_conf
│   ├── models.py           # value objects: ModelInfo, AdapterSetting,
│   │                       # ProviderProfile, ProviderRegistry (leaf)
│   ├── schemas.py          # §5 spec-file JSON Schema + key vocabularies (leaf)
│   ├── providers.py        # §5 spec-file loading/validation/error rendering
│   ├── home.py             # home-base resolution, managed env file (incl. aliases), rc source lines, mask_key
│   ├── httpcheck.py        # /models validation + model discovery + Anthropic messages probe (stdlib urllib; no requests)
│   ├── logging_setup.py    # logging standard: package logger, setup_logging(), get_logger()
│   ├── ui/                 # presentation layer (§4)
│   │   ├── __init__.py     # Ui protocol, PlainUi (classic flow), select_ui, _BANNER
│   │   ├── reporting.py    # summary table content shared by every UI mode (statuses/files/key mode)
│   │   ├── interactions.py # question flow: Interactions protocol, PlainInteractions
│   │   ├── live.py         # Rich live view (in-place status panel + table summaries)
│   │   └── tui.py          # full-screen Textual wizard (panels, worker, TuiUi)
│   ├── merge.py            # generic deep_merge + JSON/TOML load-serialize helpers
│   └── adapters/
│       ├── __init__.py     # registry: name → adapter class; build_adapters()
│       ├── _base.py        # Adapter ABC (§7 contract); ProviderSelection and
│       │                   # AdapterReport live in models.py
│       ├── _yaml.py        # ruamel.yaml round-trip helpers (aider/goose)
│       ├── pi.py           # PiFamilyAdapter base + PiAdapter (.pi/agent)
│       ├── oh_my_pi.py     # OhMyPiAdapter (.omp/agent), same schema as pi
│       ├── codex.py        # config.toml + derived moat-models.json catalog
│       ├── opencode.py     # opencode.json, `provider` (singular)
│       ├── claude.py       # settings.json env block
│       ├── aider.py        # .aider.conf.yml (YAML round-trip)
│       ├── goose.py        # .config/goose/config.yaml (YAML round-trip)
│       └── cline.py        # .cline/data/settings/providers.json
└── tests/
    ├── conftest.py         # tmp home-base fixture, HTTP mocking (mock_validate), key-masking checks
    ├── fixtures/           # sample pre-existing configs per harness
    ├── test_providers.py   # spec-file loading/validation
    ├── test_merge.py       # deep-merge semantics
    ├── test_home.py        # home-base resolution, env/rc file handling
    ├── test_httpcheck.py   # endpoint validation
    ├── test_logging_setup.py  # logging standard: setup, traces, secret masking
    ├── test_ui.py           # UI selection, PlainUi output, LiveUi content parity
    ├── test_interactions.py # PlainInteractions prompts + collect_keys flow
    ├── test_tui.py          # full-screen wizard (headless Textual pilot tests)
    ├── test_cli.py         # end-to-end CLI runs, exit codes, dry-run, secret masking
    └── adapters/           # test_<name>.py — one per adapter
```

**Registry pattern:** each adapter module registers its adapter class in
`ADAPTERS` (keyed by harness name). `cli.py` contains **zero** harness-specific
branches: it resolves selections, iterates the registry, aggregates env aliases
(`collect_env_aliases`), and collects reports. Adding a harness = adding one
adapter module + its test + one registry entry. Enforce this: if you find
yourself writing `if harness == "codex"` outside `adapters/`, restructure.

## 7. Adapter contract

Every adapter subclasses `Adapter` (ABC in `_base.py`) and sets `name`/`label`:

- **Input:** home base path, ordered list of `ProviderSelection(profile, key)`, dry-run flag, and the container-mode flag (True unless `--init-home-dir` was given — the home base will be a container home and moat provides containment).
- **Logging:** each adapter logs at DEBUG level through its per-harness child
  logger (`self.log`; `dbg()` is a thin wrapper) — config paths, backups,
  chmods, unchanged/created/updated files, and the aggregate status.
- **Steps (mandatory, in order):**
  1. Resolve the harness's global config path(s) under home base.
  2. Load existing file(s) if present (tomlkit for TOML — round-trips comments;
     stdlib `json` for JSON; `adapters/_yaml.py` for YAML — round-trips comments).
  3. Merge: add/update **only** the moat provider entries, model list, and
     default-model selection. Preserve every unrelated setting, other providers,
     and approval/safety policies. If a moat-written entry already exists,
     update it in place — never duplicate.
  4. Key handling per §9 (env-ref or literal, decided per harness).
  5. Serialize and write (atomic tmp+rename via `_write_text`, which also
     detects no-change → reports "unchanged" and skips the write entirely).
     Before the **first** modification of a pre-existing file in a run, create
     a timestamped backup `<name>.bak-YYYYMMDD-HHMMSS` next to it (`_backup`).
  6. Re-read and parse the written file to prove validity (post-write parse
     check). Failure → failed report → exit code 4 path.
  7. Call `_finalize_status` to derive the aggregate status (and, when nothing
     was written, downgrade per-provider statuses to `no-change`).
- **Path rule (hard constraint):** never serialize the host-side absolute path
  of the home base into a harness config. Inside the container the base is
  mounted at the home path, so host paths are invalid there. Reference companion
  files relative to the config file (e.g. Codex's `model_catalog_json =
  "moat-models.json"`) or via `$HOME`-style references only.
- **Output:** an `AdapterReport` dataclass: harness name, aggregate `status`
  (created/updated/no-change/failed), files created/updated/unchanged, backup
  paths, `key_mode` (`env-ref`/`literal`/`mixed`), `parse_check` result,
  per-provider `provider_status`, warnings, manual-action notes, `error`.
- **Env aliases:** adapters may declare `env_aliases(default_profile)` — extra
  managed env-file exports (§9) for harnesses that read ecosystem-standard
  variables. The CLI aggregates them before validation so dry-run plans and
  writes stay consistent.

### Per-harness facts (all verified — sources in each adapter's docstring)

Each adapter's docstring documents its harness's config mechanism, the verified
findings (with file paths/sources), and how the configuration reaches the
harness at container runtime (which env vars must be present at launch, and
whether they come from the rc-sourced env file, passed-through host env, or
literal-key mode):

| Harness | Config path under base | Mechanism | Key mode |
|---|---|---|---|
| **pi** | `.pi/agent/models.json` + `.pi/agent/settings.json` | `providers.<id>` with `baseUrl`, `api`, `apiKey` (`$ENV` interpolation), optional `headers`, `models[]` (agent dir defaults to `~/.pi/agent` — note: *not* `agents`); `settings.json` gets `defaultProvider`/`defaultModel` from the default selection — pi pins the startup model only when both are set (verified against the installed distribution, `model-resolver.js`); existing values overridden, other keys preserved | env-ref |
| **oh-my-pi** | `.omp/agent/models.json` + `.omp/agent/settings.json` | pi fork; identical schema (incl. `settings.json` default selection) at the omp agent dir | env-ref |
| **codex** | `.codex/config.toml` + per-provider catalogs `.codex/moat-models.json` (default) / `.codex/moat-models-<name>.json` + Profile-V2 overlays `.codex/<codex_profile>.config.toml` | `[model_providers.<id>]` (`wire_api = "responses"` for both profiles), `env_key`/`env_http_headers`; catalog JSON **derived at write time** per provider and referenced by bare filename — the codex catalog is process-global and provider-agnostic (verified codex-cli 0.172.0 + git source: `ModelInfo` has no `provider` field, `ThreadModelCatalog` binds one catalog to the active provider), so the default catalog holds only the default provider's models, and each provider gets a profile overlay (`model`, `model_provider`, `model_catalog_json`, `disable_response_storage`) so `codex -p <codex_profile>` switches provider and catalog together; catalog entries require `base_instructions` (legacy deserializer rejects entries without it) and `truncation_policy`, and carry only parsed `ModelInfo` fields (`shell_type` canonical `"unified_exec"`); legacy `profile = "<name>"` / `[profiles.<name>]` selectors in config.toml make `codex -p` refuse to start — warned about; conservative `approval_policy = "on-request"` only on create; `sandbox_mode = "danger-full-access"` only on create in container mode (moat is the sandbox; never set in host mode, where a previously written value is removed with a warning); `[features] daemon_auto_start = false` only when absent in container mode (no daemon auto-start inside the container; never set, never removed in host mode); `disable_response_storage = true` when the default provider's specification sets it and the key is absent | env-ref |
| **opencode** | `.config/opencode/opencode.json` | `provider` (singular) map; `npm` package per API flavour; `options.baseURL` + `apiKey` as `{env:VAR}` (azure: `apiKey: ""` + `options.headers`); per-model `limit` blocks; per-model `modalities.input` (`adapter_settings.opencode.input`, default `["text", "image"]`; a pre-existing per-model `modalities.input` wins); top-level `model` = `<provider>/<model>` | env-ref |
| **claude** | `.claude/settings.json` | `env` block: `ANTHROPIC_BASE_URL` (the provider's working messages URL minus the `/v1/messages` suffix the client appends — for a spec base_url ending in `/v1` that is the base URL without the version segment), `ANTHROPIC_MODEL` (default selection's model); settings env **overrides** process env, so a stale `ANTHROPIC_AUTH_TOKEN` is removed (with warning) when delivering the token via the env file; one active endpoint — only the default provider is written, and only when the Anthropic messages probe (§8) succeeded or was skipped (`--no-verify` → optimistic base URL, trailing `/v1` stripped heuristically); a failed probe leaves the harness unconfigured with a manual note | env-ref (gateway; `ANTHROPIC_AUTH_TOKEN="$<api_key_env>"` alias) / **literal** (azure: `ANTHROPIC_CUSTOM_HEADERS`, file chmod 0600) |
| **aider** | `.aider.conf.yml` | top-level `model: openai/<model-id>` + `openai-api-base` (openai-compatible flow); YAML merged with ruamel round-trip; single endpoint — default provider only | env-ref (`OPENAI_API_KEY` alias); azure default → warning (APIM header not expressible via env) |
| **goose** | `.config/goose/config.yaml` | `active_provider: openai` + `providers.openai.{enabled, model, configured}` + `OPENAI_BASE_URL` (goose normalizes `/v1`-suffixed URLs); **keys never in config.yaml**; single active provider — default only | env-ref (`OPENAI_API_KEY` alias; azure also `OPENAI_CUSTOM_HEADERS` alias) |
| **cline** | `.cline/data/settings/providers.json` | `{version: 1, lastUsedProvider, providers: {<instance>: {settings, updatedAt, tokenSource}}}`; both selected providers written as distinct `moat-<name>` instances (user instances preserved); built-in `openai-compatible` provider resolves `OPENAI_API_KEY` when no literal `apiKey` is stored; `updatedAt` only refreshed when settings actually change (idempotency) | env-ref (gateway) / **literal** (azure `headers`, file chmod 0600) → `mixed` when both |
| **vscode** | `.config/Code/User/settings.json` | user `settings.json` — moat-owned keys re-asserted (currently only `window.dialogStyle = "custom"`; `MANAGED_SETTINGS` in `adapters/vscode.py`); a file already holding every managed value is left **byte-for-byte untouched** (comments and all); a pre-existing file is parsed as JSONC (VS Code tolerates comments/trailing commas, `src/vs/base/common/json.ts`) and, only when a change must be written, comments/trailing commas are stripped with a warning (the timestamped backup preserves the original); unparseable files fail the adapter without writing; single flat config — not provider-bound, provider selections are ignored, `provider_status` stays empty | none (`key_mode` `n/a`; no providers, no keys) |
| **vscodium** | `.config/VSCodium/User/settings.json` | identical to vscode, VSCodium's user-data dir (product name `VSCodium`) | none (as vscode) |

## 8. Validation, idempotency, safety

- **Endpoint validation:** for each selected provider, call `GET {base_url}/models`
  with the key **once per provider** (never per harness), using stdlib `urllib`
  (`httpcheck.check_provider`). On failure: report the error (including the
  generic reachability hint — some endpoints are only reachable from a
  specific network or via VPN), skip that provider's
  configs, exit code 3 — unless `--no-verify`, in which case proceed with a
  warning. Respect `--dry-run` (validation allowed; writes forbidden). The
  dry-run plan is printed **before** validation (after discovery and the
  Anthropic messages probe, whose results the plan's env-file entries
  include), so a failure never hides what was already resolved. Validation
  runs on the host; containers inherit host networking, so a passing check
  implies in-container reachability too (network reachability requirements
  are deployment-specific).
  *Known caveat:* the Azure APIM returns 404 for unknown/invalid-key requests
  (it hides routes), so `GET /v1/openai/models` may fail even with a valid key;
  the 404 error message explains this and points at `--no-verify`.
  *Discovery-mode providers* (§5) fetch their catalog from the same endpoint
  after key collection and before validation; a successful discovery counts
  as validation and no second call is made. A failed discovery aborts with
  exit code 3 regardless of `--no-verify`, unless a spec'd `default_model`
  allows the single-model fallback (see §5).
- **Anthropic messages probe:** when claude is among the selected harnesses
  and `--no-verify` is not given, each selected provider is probed once
  (`httpcheck.check_anthropic_messages`) for the Anthropic messages API —
  claude code's native protocol — at `POST {base_url}/messages` (and, when
  `base_url` does not end in `/v1`, also `{base_url}/v1/messages`). The
  probe sends a minimal real completion (`max_tokens: 1`, the provider's
  default model) with the provider's auth style, so success proves endpoint,
  key, and model routing end to end. It runs after model discovery (the
  probe names the discovered default model) and before the `/models`
  validation, and its result is stored on the provider profile
  (`anthropic_messages`). A failed probe never fails the run: the claude
  adapter simply leaves the harness unconfigured with a manual note, and no
  `ANTHROPIC_AUTH_TOKEN` env alias is exported. With `--no-verify` the probe
  is skipped and the claude adapter configures optimistically (base URL
  derived heuristically from `base_url`, trailing `/v1` stripped) with a
  note that the messages API was not verified.
- **Idempotency:** running twice with the same inputs must not duplicate
  providers, models, rc source lines, env-file header lines, or backups.
  Unchanged files are detected by content comparison and not rewritten; the
  second run reports `no-change` everywhere and creates zero backups.
- **Safety defaults are semantic content:** preserve user approval/safety
  settings (e.g. Codex `approval_policy`) on merge; when creating files from
  scratch, mirror the conservative values (Codex `approval_policy =
  "on-request"` — read-only-ish on shared HPC). The Codex
  `sandbox_mode = "danger-full-access"` grant is container-mode only: without
  `--init-home-dir` moat provides containment, so it is set when absent;
  `--init-home-dir` (host mode) never sets it and removes a previously
  written value with a warning. Codex's `[features] daemon_auto_start =
  false` likewise applies only in container mode (the daemon must not
  auto-start inside the container; set when absent, user value preserved);
  host mode leaves it untouched — it is a restriction, not a grant.
- **Dry-run output** must enumerate: home base and per-harness
  would-create/would-update statuses; the masked env-file entries (including
  `<derived>` aliases) and the rc-file plan appear only when `--verbose` is
  also given.

## 9. Key storage (per-harness reality check)

Each adapter declares its key mode (see the table in §7):

- **env-ref** — the config references the env var **name only** (`$VAR`,
  `{env:VAR}`, `env_key`, or by omitting the key so the harness resolves its
  standard variable at runtime); the key value is persisted exactly once in
  the managed env file.
- **literal** — the harness cannot use env indirection for that auth style
  (claude azure header, cline azure header): the adapter writes the literal
  key, chmods the file 0600, and the report/summary flags the file as
  containing a plaintext secret (`mixed` when a harness uses both modes).

**Managed env file:** `<base>/.config/moat-harness-conf/env.sh` with `export
VAR=value` lines for each selected provider's key, plus **derived aliases** —
double-quoted exports referencing managed variables, e.g.
`export OPENAI_API_KEY="$LLM_GATEWAY_KEY"` — for harnesses that resolve
ecosystem-standard variables (aider/goose/cline read `OPENAI_API_KEY`; claude
reads `ANTHROPIC_AUTH_TOKEN` when its default provider is bearer-auth and the
Anthropic messages probe did not rule it out; goose with a header-auth default
also needs
`OPENAI_CUSTOM_HEADERS="Ocp-Apim-Subscription-Key=$AZURE_APIM_KEY"`).
Aliases expand at source time, so each key value is still persisted exactly
once. (Deliberately *not* under `.config/moat/` — that directory name belongs
to the container runner's own config and must not be polluted.) Unknown
pre-existing lines in the env file are preserved verbatim; the file is created
with mode 0600.

Rc integration: append an idempotently-guarded block to `.bashrc` and `.zshrc`
under home base (create if absent) — at container runtime these are the `$HOME`
startup files (§1):

```
# >>> moat-harness-conf >>>
. "$HOME/.config/moat-harness-conf/env.sh"
# <<< moat-harness-conf <<<
```

The `$HOME`-relative source line is correct in both contexts: on the host and
inside a container where the base is mounted as home.

**Key delivery into containers** (documented in each adapter's docstring and
the README, not printed to users;
don't overpromise):

1. *Startup files:* if the harness is launched via a shell inside the container,
   the rc block above exports the keys. Not guaranteed for harnesses exec'd
   directly without a sourcing shell — each adapter's docstring documents the
   reality for its harness.
2. *Passed-through host env:* the runner passes host environment variables into
   containers by default, so keys exported on the host also arrive in-container.
3. *Literal keys:* adapters in literal-key mode are immune to both caveats — one
   reason literal mode exists.

Check for the guard markers before appending. Keys enter this file from env vars
or the hidden prompt (§3); they are never echoed back.

## 10. Packaging & dependencies

The project is a proper installable package so end users can install it with
**pipx**:

- `pyproject.toml` carries full project metadata: `name`, `version`,
  `requires-python = ">=3.9"`, `dependencies = ["tomlkit>=0.11",
  "ruamel.yaml>=0.17", "jsonschema>=4.18", "rich>=13", "textual>=8"]` (loose
  pins; textual requires-python is `>=3.9,<4.0`, matching the project floor),
  and `[project.scripts]` per §3. Build backend: hatchling (auto-discovers the
  `moat_harness_conf` package; no manifests to maintain).
- User installation: `pipx install <path-or-git-url>` — pipx creates an isolated
  venv, resolves the dependencies automatically, and puts `moat-harness-conf` on
  PATH. Verify the packaging during development with `uv tool install .` (or
  `pipx install .` / `pip install -e .` in a dev venv) followed by
  `moat-harness-conf --help`.
- Development dependencies live in the `dev` dependency group (PEP 735;
  `pytest`, `ruff`, `pyright`, `pyinstaller`, plus `certifi` — build-time only, bundled
  into the frozen binary for TLS, see the freeze bullet below): `pip install
  -e . --group dev` (or `uv pip install -e . --group dev`).
- Distribution for machines without pip/pipx: freeze a single-file executable
  with PyInstaller (`pyinstaller --onefile --name moat-harness-conf
  --hiddenimport certifi --runtime-hook=hooks/pyi_rth_ca_certs.py
  moat_harness_conf/__main__.py`). **Linux builds must run in an old-glibc
  container** — PyInstaller bundles `libpython` from the build interpreter,
  and that library records the newest versioned glibc symbols it references,
  so a binary built on a newer host fails on older glibc (`GLIBC_2.35 not
  found`). The release workflow builds Linux binaries inside the
  `quay.io/pypa/manylinux_2_34_{x86_64,aarch64}` containers (glibc 2.34 =
  RHEL 9 floor), compiling the build interpreter there with pyenv
  (`PYTHON_CONFIGURE_OPTS="--enable-shared"` — PyInstaller requires a shared
  libpython and the CPython builds shipped in the container's `/opt/python`
  are static-only; compiling inside the container preserves the old-glibc
  guarantee; the container lacks CPython's build libraries, so the workflow
  installs the matching `-devel` packages via `yum` first); macOS builds run
  directly on the runner. The
  frozen binary
  carries its own CA bundle: `--hiddenimport certifi` pulls in `certifi`, whose
  `cacert.pem` is collected by PyInstaller's built-in `hook-certifi`, and the
  custom runtime hook `hooks/pyi_rth_ca_certs.py` points OpenSSL at it via
  `SSL_CERT_FILE` at start-up (required because `urllib`'s TLS context only
  consults OpenSSL's default verify paths, never the frozen archive).
  `certifi` is a build-time-only dependency; the source package itself keeps
  stdlib-only HTTP. The generated `*.spec` file and `build/`/`dist/` outputs
  are gitignored — always build via CLI flags. The provider specification is
  not bundled; it is passed at runtime.
- Runtime import guard: declared dependencies are resolved at install time, so
  they are normally guaranteed; keep the startup import check anyway as a
  safety net for source checkouts. If `tomlkit`, `ruamel.yaml`, or `jsonschema`
  is missing, print a clear warning with the exact remedy (e.g. `pipx reinstall
  moat-harness-conf` / `pip install tomlkit ruamel.yaml jsonschema`) and **exit
  with code 2**.
- No other third-party runtime deps beyond the five above (HTTP via stdlib
  `urllib`; YAML via `ruamel.yaml` because aider and goose need
  comment-preserving merges — justified in `adapters/_yaml.py` and both
  adapters' docstrings; JSON-Schema validation of the provider specification
  via `jsonschema` — justified in `providers.py`; the terminal UI via `rich`
  and the full-screen wizard via `textual` — justified in the `ui` package
  (`__init__.py`/`live.py`/`tui.py`), imported lazily so the plain flow and the
  dependency guard work without them; PyInstaller ships hooks for
  `jsonschema`, `jsonschema_specifications`, and `rich`, so frozen builds
  collect them automatically — verify a frozen build still enters the wizard
  after changing the TUI).

## 11. Coding standards & process rules

- **Type hints:** PEP 484 style throughout, including tests. `pyright` runs in
  pre-commit (configured in `pyproject.toml` with `venvPath`/`venv`); code must
  type-check cleanly.
- **Docstrings:** PEP 257 style on every module, class, and public function;
  each adapter's docstring documents its harness's config mechanism, the
  verified findings (with sources), and the container-runtime key-delivery
  reality.
- **Lint/format/secrets:** `ruff` (lint + format) plus pyright run via
  `pre-commit`, together with the base `pre-commit-hooks` (check-yaml,
  end-of-file-fixer, trailing-whitespace) and `detect-secrets` with the tracked
  baseline `.secrets.baseline` (refresh it with `detect-secrets scan --baseline
  .secrets.baseline` when secret-shaped strings are added intentionally).
  `pyproject.toml` carries the ruff/pytest/pyright config. Code must pass
  `pre-commit run --all-files` (ruff check, ruff format, pyright, hooks above).
- **Logging:** all debugging output goes through Python's `logging` module —
  never `print()` to stderr. Each module creates its logger once with
  `get_logger(__name__)` from `moat_harness_conf.logging_setup`; adapters get a
  per-harness child logger (`self.log`, e.g. `moat_harness_conf.adapters.pi`).
  `cli.run()` calls `setup_logging(args.debug)` once per run: `--debug` sets
  the `moat_harness_conf` logger to DEBUG (records prefixed `[debug] ` on stderr);
  without it the level is WARNING and debug records are dropped. File
  creation, backups, chmods, HTTP connections (method/URL/timeout/auth style —
  never headers), env/rc writes, and merge decisions are all DEBUG-traced.
  Secrets must never appear in log messages; `moat_harness_conf.home.mask_key` is
  the single masking helper, guarded by tests (`test_debug_masks_secrets`,
  `tests/test_logging_setup.py`).
- **Tests:** `pytest`, no network (mock `httpcheck` via the `mock_validate`
  fixture), no writes outside `tmp_path`:
  - `test_merge.py`: merge preserves unrelated keys/other providers; idempotent re-merge; moat entry updated in place.
  - Per-adapter (`tests/adapters/test_<name>.py`): fixture of a pre-existing config → assert merged output parses, preserves comments/unrelated settings, and contains expected provider/models/default; fresh home → created-from-scratch output matches the expected shape; idempotent second run → `no-change`, zero backups; dry-run → no writes.
  - `test_home.py`: home-base resolution precedence; env-file + rc guard idempotency; alias references (no duplicated secret values).
  - `test_httpcheck.py`: auth header construction; urllib mocking; error masking; Anthropic messages probe (candidate URLs, suffix derivation, auth/mask).
  - `test_cli.py`: flag parsing, validation errors, per-provider configuration confirmation (declined → skipped even with the env key present; bare Enter = yes; confirmed + env key → no key prompt), key-from-env vs prompt (mock `getpass` + `input`), startup banner + prompt skip hint, non-TTY without env var → error, empty prompt answer → provider skipped (next configured provider promoted to default; all skipped → nothing written, exit 0), exit codes (incl. 2 and 4), `--dry-run` writes nothing (fs snapshot), end-to-end full run into a temp home base with mocked HTTP → assert every file, the env file (incl. aliases), rc lines, the summary, and an idempotent re-run; Anthropic messages probe (once per provider, before validation, skipped with `--no-verify` or without claude; failure leaves claude unconfigured without the alias).
  - Secret-masking checks: `assert_no_secret_outside_env_file` (with an `exempt` list for deliberately-literal files such as cline's azure header).
- **Git discipline:** never `git commit` automatically. Make changes in the
  working tree and let the user review and commit.
- **Research etiquette:** before verifying any new external fact, ask the user
  whether they want to provide a link/reference. Do not web crawl or browse
  without explicit permission. If no link is provided and the fact cannot be
  verified offline (installed binaries/docs count as offline-verifiable), treat
  it as a research dead-end.
- **Stop-and-ask triggers:** a harness's config mechanism cannot be verified,
  a merge would need to destroy unrelated user data, or a requested behavior
  conflicts with this document.
- **Final summary output** (normal runs): the resolved home base is announced
  once, before the API-key prompts; *default* is then the brief summary —
  providers (default marked), one line per harness naming the
  providers actually configured for it and the aggregate status
  (created/updated/no-change/failed, `WOULD `-prefixed in dry-run; failures
  inline with the error). `--verbose` prints the full table instead — one row
  per harness × provider with files, key mode, backup paths, parse-check
  result — plus the Warnings and Manual actions sections and the env-file
  line (status, path, and the names of the env vars it sets — values are
  never printed) with the rc-file lines (`.bashrc`/`.zshrc` created or
  modified in the home base). No containerization details are printed.

## 12. Adding a harness or provider

1. **New harness:** add `moat_harness_conf/adapters/<name>.py` (subclass `Adapter`,
   set `name`, implement `run()`, declare `env_aliases` if it reads
   ecosystem-standard variables), document the verified config mechanism in the
   module docstring, register it in `adapters/__init__.py`, add
   `tests/adapters/test_<name>.py` plus a pre-existing-config fixture, and
   extend the table in §7 and the README.
2. **New provider:** no code change — add an entry to the provider
   specification file (§5). Only if a provider needs *new kinds* of metadata
   do you extend the `ProviderProfile`/`ModelInfo` dataclasses and the
   schema validation in `schemas.py` (strict: new keys must be added to the
   allowed-key sets), plus a `test_providers.py` case. Adapters must never
   hard-code provider facts.
3. **Changing a config format:** re-verify the mechanism (per the research
   etiquette above), update the adapter + its fixture + tests, and keep the
   merge non-destructive (§7).
