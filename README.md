# psrmcp

English | [简体中文](https://github.com/zhangyazhou416/psrmcp/blob/main/README.zh-CN.md)

An MCP (Model Context Protocol) server wrapping the pulsar astronomy software stack (dspsr / psrchive / tempo2 / psrcat / PINT): task-oriented tools, controlled parameters, structured results, and full provenance.

Repositories: <https://github.com/zhangyazhou416/psrmcp>

- Overview: [docs/FEATURES.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/FEATURES.md) (what it does, all 45 tools)
- Tutorial: [docs/TUTORIAL.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/TUTORIAL.md) (setup, MCP clients, a full processing-chain walkthrough)
- Design: [docs/DESIGN.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/DESIGN.md)
- Tool contracts: [docs/TOOLS.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/TOOLS.md) (input/output schemas for all 45 tools)
- One-click software stack installer: [scripts/install_pulsar_stack.sh](https://github.com/zhangyazhou416/psrmcp/blob/main/scripts/install_pulsar_stack.sh) (builds everything into `~/.pulsar`, see [docs/INSTALL.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/INSTALL.md))
- Chinese versions of all five docs live alongside as `docs/*-zh.md`

## Why psrmcp?

Same question — *"How many pulsars have P < 5 ms and DM > 200 pc cm⁻³?"* — asked to a general-purpose LLM with web search, and to Claude Code connected to psrmcp:

| | General LLM (web search) | Claude Code + psrmcp |
|---|---|---|
| Answer | "no exact number available" — and a suggestion to go query the ATNF catalogue yourself | **54** — computed from the local catalogue, full result set, no truncation |
| Basis | Anecdotes scattered across papers and web pages | A live catalogue query executed at answer time |
| Follow-up value | — | Breakdown by population (32 in Terzan 5, 9 from galactic-plane surveys…), extremes (fastest 1.4 ms, DM up to 540), astrophysical interpretation |

| General LLM (web search) | Claude Code + psrmcp |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/query-deepseek.png" alt="DeepSeek: cannot give an exact number, suggests querying ATNF yourself" width="400"/> | <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/query-psrmcp.png" alt="psrmcp: 54 pulsars, with population breakdown and extremes" width="430"/> |

The difference is not model intelligence — it is **where the answer comes from**: recalled from training data (frozen, unverifiable, wrong for anything off the beaten track) versus computed from the live catalogue through a contract-tested tool, with the domain CLI knowledge (flags, column names, file formats) already encoded.

### psrmcp vs. ad-hoc CLI / Python scripts

A strong model with Bash and the native pulsar stack can often complete a one-off task without psrmcp — for example by writing custom astropy/PSRCHIVE scripts that clip outliers, reweight channels and call `psradd`. psrmcp is not a replacement for that raw capability; it makes the work **repeatable, auditable, safe and portable across models and clients**:

- **Reproducibility and provenance**: exact argv, cwd, env, exit code, duration, backend version, parameter snapshots, artifact sha256/parents, terminal `调用流程` / `复现命令` / `处理流程` blocks, `pulsar://calls`, and persisted `workflow_run` state with `workflow_resume`.
- **Safety boundaries**: whitelisted `read_roots`, no shell (argv arrays only), no overwriting inputs, immutable workspace artifacts, quota/rlimit/timeout/cancellation handling, and trash-based deletion. Ad-hoc scripts can write anywhere or silently overwrite source data.
- **Encoded domain knowledge**: 45 schema-validated tools with uniform errors/warnings, verified PSRCHIVE/dspsr/tempo2/PINT flag contracts, expert tools (`plan_processing`, `quality_check`, `session_summary`, `pipeline_reduce`, `pipeline_timing`, `compare_timing_models`) and reusable RFI functions (`rfi_scan`, `rfi_zap`, `rfi_clean`) instead of per-dataset hard-coded masks or phase windows.
- **Async jobs and concurrency**: persisted SQLite job queue, `job_get(wait_s=...)`, cancellation, progress, parallel probes/scans/fits — hard to reproduce consistently in ad-hoc scripts.
- **Cross-client consistency and regression safety**: any MCP client/model gets the same contracts, resources and prompts; schema-contract, unit and golden tests guard behavior.

**Honest boundaries**: for one-off, highly bespoke research code (arbitrary FITS edits, exploratory algorithms), a direct CLI/Python session can be faster and more flexible, and a strong model may not need MCP at all. psrmcp's advantage grows with repeated processing, many archives/steps, shared reproducibility, non-expert users, sensitive data, or automated systems. See [docs/DESIGN.md](docs/DESIGN.md) §1.4 for the detailed positioning.

## Quick start

### Install from PyPI

```bash
pip install psrmcp        # library + the psrmcp CLI entry point
# standalone CLI instead: uv tool install psrmcp  /  pipx install psrmcp

psrmcp --init-config ~/.psrmcp.toml
PSRMCP_CONFIG=~/.psrmcp.toml psrmcp
```

The pulsar software stack is installed separately (below); without it the server still starts and reports missing backends.

### Run from source

```bash
# 1. Install the pulsar software stack (optional; without it the server degrades
#    gracefully and reports each missing backend via pulsar_environment)
bash scripts/install_pulsar_stack.sh          # add --with-presto to also build PRESTO

# 2. Set up the MCP server environment
uv sync

# 3. Generate a default config and start (stdio)
uv run psrmcp --init-config ~/.psrmcp.toml
PSRMCP_CONFIG=~/.psrmcp.toml uv run psrmcp
```

### Connect an MCP client (e.g. Claude Code / Claude Desktop)

```json
{
  "mcpServers": {
    "psrmcp": {
      "command": "uv",
      "args": ["--directory", "/path/to/psrmcp", "run", "psrmcp"],
      "env": {"PSRMCP_CONFIG": "~/.psrmcp.toml"}
    }
  }
}
```

**Installed from PyPI** (`pip install psrmcp`), the entry point is the `psrmcp` command — or one line in Claude Code:

```bash
claude mcp add psrmcp -s user -e PSRMCP_CONFIG=$HOME/.psrmcp.toml -- psrmcp
```

```json
{
  "mcpServers": {
    "psrmcp": {
      "command": "psrmcp",
      "env": {"PSRMCP_CONFIG": "/home/you/.psrmcp.toml"}
    }
  }
}
```

> In a virtualenv, point `command` at `<venv>/bin/psrmcp`. psrmcp speaks stdio only — the client spawns the process locally, so run the client on the server that holds the data (SSH in). Missing backends degrade gracefully with per-item reasons.

### Small-model deployment (optional, `model_profile = "small"`)

Standard mode (the default) targets top models with all 45 tools and the full instructions. For small models, enable the small profile in the config — no client changes needed:

```toml
[server]
model_profile = "small"
```

- **Same capability as the standard profile**: all 45 tools and all arguments are kept (a small model can call `archive_merge`, `archive_transform`, `rfi_clean`, ... directly), plus one minimal extra tool `run_plan(plan_id)` that executes a plan produced by `plan_processing` and confirmed by the user;
- **Decisions live on the server**: one `plan_processing` call does the intent matching (synonyms, negation, compound goals) and data inspection, and returns a ready-to-present `plan_text`; single-tool requests (merge, convert, split) return the exact tool call (`direct_tool` / `direct_args`) instead of a wrong multi-step plan;
- **Shorter instructions**: ~2k characters, keeping only the main line: ask for a plan -> `plan_processing` -> show `plan_text` -> confirm -> `run_plan` -> `quality_check`;
- **Actionable errors**: a misspelled tool or argument returns the closest names, every error and the allowed values, so one retry fixes it.

## Development

```bash
uv run pytest -q                                  # unit tests (no backends required)
PSRMCP_CONTRACT=1 uv run pytest tests/contract    # contract tests (needs the installed stack)

# golden workflow regression: fixed data + expected constraints (offline case always runs)
PSRMCP_GOLDEN_ARCHIVE=/path/to/archive.ar \
  PSRMCP_GOLDEN_PAR=/path/to/pulsar.par PSRMCP_GOLDEN_COMPARE=1 \
  uv run pytest tests/golden -q
```

Golden env vars: `PSRMCP_GOLDEN_ARCHIVE` (required, a folded archive), `PSRMCP_GOLDEN_PAR` (optional, enables the `pipeline_timing` scenario), `PSRMCP_GOLDEN_COMPARE=1` (optional, also runs the PINT-vs-tempo2 comparison), `PSRMCP_CONFIG` (optional, default `~/.psrmcp.toml`).

## Publishing to PyPI

Automatic via CI (PyPI Trusted Publishing / OIDC — no long-lived tokens): [.github/workflows/publish.yml](https://github.com/zhangyazhou416/psrmcp/blob/main/.github/workflows/publish.yml) is the primary channel, [.gitlab-ci.yml](https://github.com/zhangyazhou416/psrmcp/blob/main/.gitlab-ci.yml) kept as a fallback.

```bash
git tag v0.1.0 && git push origin v0.1.0    # a tag triggers build & upload (keep tag in sync with version)
```

One-time setup: register a pending publisher on pypi.org (Owner `zhangyazhou416`, Repository `psrmcp`, Workflow `publish.yml`) — see the workflow file header for details. Manual publishing: `uv build && uv publish`.

## Status

v0.1.0 — MVP (Phase 0–2): environment introspection, data discovery, catalog queries, archive inspect/convert/merge, dedispersion, RFI, standard profiles, TOA extraction, PINT timing fits and diagnostics.

## License

[MIT](https://github.com/zhangyazhou416/psrmcp/blob/main/LICENSE)
