# moat-harness-conf

**moat-harness-conf** is a companion tool for moat that makes it easy to
configure the agentic coding harnesses present in moat's default image —
**pi, oh-my-pi, Codex, OpenCode, Claude Code, aider, goose, and cline** —
plus the **VS Code / VSCodium** user settings (which need no provider or key).

You describe your LLM providers once in a small JSON file (endpoint URL, API-key
variable, model list); one command then writes each harness's global
configuration under a chosen **home base** directory. Adding or changing a
provider never requires a code change.

## Quick start

```sh
moat-harness-conf --provider-specification providers.json --home-base ~/moat-home
```

The tool will:

1. read the provider specification,
2. take each provider's API key from its environment variable, or ask for it
   with a hidden prompt (keys are never CLI arguments),
3. check that each endpoint is reachable (`--no-verify` to skip) and probe
   whether it also serves the Anthropic messages API (claude's protocol),
4. write every harness's configuration into the home base, plus a keyed env
   file that `.bashrc`/`.zshrc` in the base source.

Re-running with the same inputs changes nothing: existing files are backed up
once before their first modification, unrelated settings are preserved, and
unchanged files are not rewritten.

## The home base

moat launches each harness in a container and mounts the home base at the
user's home-directory path inside it. The files moat-harness-conf writes into the
base are therefore the harnesses' real global configuration at runtime —
`<base>/.codex/config.toml` *is* `~/.codex/config.toml` inside the container.
Host-side paths are never written into any config.

Pick the base with `--home-base PATH` (or `$MOAT_HARNESS_CONF_HOME_BASE`, or an
interactive prompt). To configure the real `$HOME` instead — for running
harnesses directly on the host — use `--init-home-dir`.

## Providers

Providers come from a JSON **provider specification file**, located via (in
order of precedence):

1. `--provider-specification PATH`
2. the `MOAT_HARNESS_CONF_PROVIDERS` environment variable
3. neither set → usage error

Ready-made examples are in [`examples/`](examples/) — start from
`providers-minimal.json` (one OpenAI-compatible gateway),
`providers-discovery.json` (model catalog discovered from the endpoint), or
`providers.json` (two providers using every field). The full schema:

```json
{
  "providers": [
    {
      "name": "my-gateway",
      "display_name": "My OpenAI-compatible Gateway",
      "base_url": "https://gateway.example.org/api/v1",
      "api_key_env": "MY_GATEWAY_API_KEY",
      "auth": "bearer",
      "default_model": "acme/model-7b",
      "models": [
        {"id": "acme/model-7b", "display_name": "Acme 7B",
         "context_window": 131072, "max_output_tokens": 8192}
      ],
      "adapter_settings": {
        "pi": {"api": "openai-completions", "input": ["text", "image"]},
        "opencode": {"npm": "@ai-sdk/openai-compatible", "input": ["text", "image"]},
        "codex": {"disable_response_storage": false, "profile": "my-gateway"}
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
  (`bearer` or `header`); `auth_header` is required for `header` auth. The
  remaining fields are optional. `adapter_settings` collects the
  harness-specific settings under the adapter that consumes them (omitted
  settings fall back to defaults): `pi.api` (the pi/oh-my-pi `api` field,
  default `openai-completions`), `pi.input` (the pi/oh-my-pi default model
  input modalities, `text` and/or `image`, written to models that declare
  no `input` of their own — default `["text", "image"]`),
  `opencode.npm` (the opencode npm package,
  default `@ai-sdk/openai-compatible`), `opencode.input` (the opencode
  default model input modalities, `text` and/or `image`, written to models
  that declare no `modalities.input` of their own — default
  `["text", "image"]`), and `codex.disable_response_storage`
  (default `false`) + `codex.profile` — the name under which the provider is
  selectable in codex via `codex -p <name>` (it defaults to `name` and must
  be unique across the specification).
- `info_messages` holds optional texts shown around the interactive prompts:
  `question_message` is printed before the "Configure provider …?" question
  and `api_key_message` above the hidden API-key prompt — the latter only
  when the key must actually be entered (not when it comes from the
  environment, and never in non-interactive runs). Missing, empty, or
  whitespace-only values mean no extra output.
- Validation is strict: unknown keys, missing fields, bad types, duplicate
  names, and a `default_model` missing from an explicit `models` list are
  usage errors that name the offending key.
- **Discovery mode:** omit `models` (and `default_model`) and moat-harness-conf
  queries `GET {base_url}/models` with the key after the keys are collected,
  then configures the models the endpoint reports. The first discovered
  model is the default unless the specification sets `default_model` (which
  must then be offered by the endpoint). Limit metadata (`context_window`,
  `max_output_tokens`) is taken from the response when the gateway provides
  it and treated as unknown otherwise (harnesses keep their own defaults).
  A failed discovery aborts the run (exit code 3) — unless `--no-verify` is
  given and the specification names a `default_model`, in which case only
  that model is configured (with a warning). A successful discovery also
  validates the endpoint, so no second `/models` call is made.
- The order of the `providers` array is the default order: the first entry
  becomes each harness's default provider; later entries are still fully
  configured where the harness supports multiple endpoints.

## Keys

- In an interactive run each provider is first offered for configuration
  (`Configure provider '<name>' (<display name>)? [Y/n]` — bare Enter
  defaults to yes; answering no skips it). Keys are then taken from the
  provider's environment variable if set, otherwise via an interactive
  hidden prompt. **Keys are never accepted as CLI arguments.** If stdin is
  not a TTY nothing is asked: a missing env var is a hard error.
- An empty answer at the key prompt skips that provider (the rest proceed);
  a note explains that re-running the tool after retrieving the key will
  configure it. If every provider is skipped, nothing is written.
- Each key is persisted exactly once, in the managed env file
  `<base>/.config/moat-harness-conf/env.sh` (mode 0600), which is sourced by a
  guarded block appended to `.bashrc` and `.zshrc` in the base. A few
  harnesses cannot use env-var indirection and get the literal key written
  into their config instead — those files are chmod 0600 and flagged in the
  `--verbose` warnings.
- Key values never appear in the output: entries are listed by variable name
  only, fully masked as `***`.

## Supported harnesses

| Harness | Config written under the base |
|---|---|
| `pi` | `.pi/agent/models.json` + `.pi/agent/settings.json` (default provider/model) |
| `oh-my-pi` | `.omp/agent/models.json` + `.omp/agent/settings.json` (default provider/model) |
| `codex` | `.codex/config.toml` + per-provider catalogs (`.codex/moat-models.json` for the default, `.codex/moat-models-<name>.json` for the rest) + Profile-V2 overlays `.codex/<codex_profile>.config.toml` — switch with `codex -p <profile>` |
| `opencode` | `.config/opencode/opencode.json` |
| `claude` | `.claude/settings.json` (`env` block); only when the default provider exposes the Anthropic messages API (probed at run time) |
| `aider` | `.aider.conf.yml` |
| `goose` | `.config/goose/config.yaml` |
| `cline` | `.cline/data/settings/providers.json` |
| `vscode` | `.config/Code/User/settings.json` (editor settings, e.g. `window.dialogStyle`; no provider/key needed) |
| `vscodium` | `.config/VSCodium/User/settings.json` (same as vscode) |

Select a subset with `--harness=pi,codex,…`. Moat-written entries are merged
into existing configs: unrelated settings, other providers, and safety
policies are preserved; YAML configs keep their comments. When a harness
supports only one active endpoint (claude, aider, goose), only the default
provider is written and the rest are reported as manual-action notes.

## Command-line reference

```
moat-harness-conf [--provider-specification=PATH] [--provider=NAME[,NAME…]]
             [--harness=NAME[,NAME…]] [--init-home-dir] [--home-base=PATH]
             [--no-verify] [--dry-run] [--verbose] [--debug] [--plain]
             [--version] [--help]
```

| Flag | Meaning |
|---|---|
| `--provider-specification PATH` | Path to the JSON provider specification (wins over `$MOAT_HARNESS_CONF_PROVIDERS`) |
| `--provider` | Comma-separated subset of the providers in the specification (default: all, in specification order) |
| `--harness` | Comma-separated subset of the harnesses (default: all) |
| `--home-base PATH` | Home base directory; wins over `$MOAT_HARNESS_CONF_HOME_BASE` and `--init-home-dir` |
| `--init-home-dir` | Use the real `$HOME` as home base |
| `--no-verify` | Skip the endpoint reachability check and the Anthropic messages probe |
| `--dry-run` | Perform everything except writes; print the plan |
| `--verbose` | Print the full summary table, warnings, and manual-action notes |
| `--debug` | Verbose decision trace on stderr (all secrets masked); implies `--plain` |
| `--plain` | Disable the full-screen wizard and live view; use the classic line-by-line output |
| `--version` | Print the version string and exit |

By default the run shows a `provider | status` table right after the key
prompts (`configured`/`skipped` for every selected provider), then a brief
summary: the `Providers:` line (default marked) and the harness table
(`harness | status | providers`). `--verbose` replaces it with the full
per-provider table plus warnings, manual-action notes, and the
env-file/rc-file status lines. A failed endpoint check skips that provider's configs and exits
with code 3 (see below) unless `--no-verify` is given.

### Output modes

The tool has three ways of presenting the same information (same messages,
same masking rules, same exit codes):

* **Full-screen wizard** — selected automatically when the command runs in
  a real terminal. It captures the whole terminal window (the previous
  content is restored on exit) and walks through one centered panel per
  step: the intro, the home-base question, one confirm/key panel per
  provider, and an endpoint verification view while the endpoints are probed
  and the harnesses are configured — one row per provider shows whether its
  endpoint was verified, failed, or skipped (`--no-verify`); the view stops
  at a completion gate; continuing
  shows the bordered summary view (provider and harness tables) whose Enter
  exits the app. A shared header banner is shown only when the terminal exceeds a
  minimum size. Quit with `ctrl+q`.
* **Live view** — a status panel that updates in place as model discovery,
  the Anthropic probe, endpoint validation, and the harness adapters
  progress; each stage goes from a spinner to its outcome, and the final
  summary is rendered as a table. This is the *backup* for terminals where
  the wizard is not desired.
* **Plain view** — the classic line-by-line flow: one message per line,
  summary as text. This is the second backup: it is used automatically
  whenever stdout or stdin is not a terminal (pipes, redirection,
  automation) and can be forced with `--plain` (it is also implied by
  `--debug`, whose trace would fight any in-place redraw).

All three flows can be used interchangeably; a piped run records exactly
the messages a terminal user sees.

### Anthropic messages API (claude)

Claude Code speaks Anthropic's native messages protocol, not the
OpenAI-compatible one the other harnesses use. For each selected provider
(and when `claude` is among the selected harnesses), moat-harness-conf probes
`POST {base_url}/messages` with a minimal completion (`max_tokens: 1`) and
the provider's key. If the endpoint answers, the provider's `settings.json`
gets `ANTHROPIC_BASE_URL` (the working messages URL minus the `/v1/messages`
path the client appends — for a `base_url` ending in `/v1`, the base URL
without that segment), `ANTHROPIC_MODEL` (the provider's default model), and
the env file exports `ANTHROPIC_AUTH_TOKEN` as a reference to the provider's
managed key variable. If the probe fails, claude is left unconfigured with a
note (the run itself still succeeds); with `--no-verify` the probe is skipped
and claude is configured optimistically from the spec's `base_url`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Usage / argument error (including missing non-interactive key) |
| 2 | Missing dependency |
| 3 | Provider validation failed |
| 4 | Config read/write/parse failure for at least one file |

## Install

```sh
pipx install <path-or-git-url>   # or: pip install .
moat-harness-conf --help
```

For machines where you cannot install Python packages, the tool can be frozen
into a single executable with PyInstaller (`pyinstaller --onefile --name
moat-harness-conf --hiddenimport certifi --runtime-hook=hooks/pyi_rth_ca_certs.py
moat_harness_conf/__main__.py`). Linux binaries must be built against the oldest
glibc you target: PyInstaller bundles `libpython` from the build interpreter,
which records the newest glibc symbol versions it references — a binary built
on a newer host fails on older glibc (`GLIBC_2.35 not found`). The release
workflow therefore builds Linux binaries inside the `manylinux_2_34`
containers (glibc 2.34, RHEL 9 floor), compiling its build interpreter there
via pyenv with `--enable-shared` (PyInstaller requires a shared `libpython`,
which the CPython builds bundled in the container lack; compiling inside the
container keeps the glibc guarantee).
The frozen
binary carries its own CA bundle: `certifi` (collected by PyInstaller's
built-in hook) plus a start-up hook that points OpenSSL at it via
`SSL_CERT_FILE`, so TLS validation also works on hosts without a system
certificate store. The specification file is not bundled — pass it at runtime.

## Development

```sh
uv venv .venv && uv pip install -e . --group dev
.venv/bin/pytest                # tests (no network; HTTP is mocked)
pre-commit run --all-files      # ruff + pyright
```

## Safety notes

- The endpoint check runs on the host; containers inherit host networking, so
  a passing check implies in-container reachability.
- Codex configs are created with `approval_policy = "on-request"`; existing
  safety settings are never overwritten.
- Codex is granted `sandbox_mode = "danger-full-access"` only when the home
  base is a container home (default): moat provides containment, so full
  access *within* the container is safe. With `--init-home-dir` (real host
  home) the grant is never written, and a previously written value is
  removed with a warning.
- Codex's daemon is disabled in container homes: `[features]
  daemon_auto_start = false` is written when absent so the app-server daemon
  does not auto-start inside the container. With `--init-home-dir` the
  setting is left untouched.
- Files containing plaintext secrets (the env file always; claude's and
  cline's configs in literal-key mode) are written with mode 0600.
