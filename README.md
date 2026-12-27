# psrmcp

English | [简体中文](https://github.com/zhangyazhou416/psrmcp/blob/main/README.zh-CN.md)

An MCP (Model Context Protocol) server wrapping the pulsar astronomy software stack (dspsr / psrchive / tempo2 / psrcat / PINT): task-oriented tools, controlled parameters, structured results, and full provenance.

Repositories: <https://github.com/zhangyazhou416/psrmcp>

- Overview: [docs/FEATURES.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/FEATURES.md) (what it does, all 45 tools)
- Tutorial: [docs/TUTORIAL.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/TUTORIAL.md) (setup, MCP clients, a full processing-chain walkthrough)
- Design: [docs/DESIGN.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/DESIGN.md)
- Tool contracts: [docs/TOOLS.md](https://github.com/zhangyazhou416/psrmcp/blob/main/docs/TOOLS.md) (input/output schemas for all 45 tools)
- One-click software stack installer (separate repo): [pulsar-installer](https://github.com/zhangyazhou416/pulsar-installer) — if you have not installed the pulsar software yet, use it to build the whole stack (dspsr / psrchive / tempo2 / pgplot / psrcat / ...) from source into `~/Pulsar`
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

## Plots

All plotting is handled by matplotlib inside the tools (no PGPLOT); every figure is delivered as a workspace plot artifact with provenance. Supported formats: PNG / PDF (and SVG for profile plots).

### What can be plotted

| Tool | Plot artifact |
|---|---|
| `profile_measure` | Single profile / phase-frequency map; multi-subband grid or separate figures (PNG/PDF/SVG); polarization profile |
| `rfi_clean` | Before/after RFI-cleaning pulse-profile comparison |
| `profile_measure(compare_archive=...)` / `archive_compare` | Normalized profile overlay + difference; phase-frequency difference |
| `single_pulse_analyze` | Single-pulse stack with detections; histogram / PA-scatter plots |
| `dynamic_spectra` | Time–frequency dynamic spectrum + mean spectrum |
| `rvm_fit` / `rotation_measure_fit` / `polarization_calibrate` | Polarization profile with RVM curve + PA residuals; PA–λ² RM fit; calibrated polarization profile |
| `profile_pca` / `profile_stability` | Eigenvalue spectrum + decomposition; running-profile heatmap + RMS |
| `timing_fit` / `timing_diagnose` | Residual diagnostics: vs MJD, vs frequency, histogram (prefit/postfit overlay supported) |
| `quality_check` | Compact metrics + issue summary |
| `rfi_scan` | RFI channel mask |

### Multi-subband profiles

`profile_measure(plot_type="subbands")` renders one panel per subband — summed profile strip above an `afmhot` phase-frequency image. Options include combined grid or separate figures, shared colour scale, channel-weight overlay, phase/off-pulse ranges, standard-profile overlay, S/N and FWHM annotations.

| Combined multi-subband grid | Single subband detail |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/subbands_combined.png" alt="Combined multi-subband grid" width="620"/> | <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/subband_single.png" alt="Single subband panel" width="300"/> |
| All subbands in one figure grid | S/N, FWHM and channel-weight overlay |

### Polarization, RFI comparison and single pulses

| Polarization profile + RVM fit<br/>`rvm_fit` / `profile_measure(plot_type="polarization")` | RFI cleaning: before vs after<br/>`rfi_clean` |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/polarization_rvm.png" alt="Polarization profile with RVM fit" width="400"/> | <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/rfi_before_after.png" alt="RFI cleaning before/after profile comparison" width="400"/> |
| Stokes I/Q/U/V/L, PA swing, RVM curve and PA residuals | Peak-normalized before/after profiles (dashed blue = before, red = after) |

| Single-pulse stack<br/>`single_pulse_analyze` | Dynamic spectrum<br/>`dynamic_spectra` |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/pulse_stack.png" alt="Single-pulse stack with detections" width="400"/> | <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/dynamic_spectrum.png" alt="Dynamic spectrum heatmap and mean spectrum" width="400"/> |
| Sub-integration vs phase with detected pulses / max amplitude | Sub-integration vs frequency heatmap and time-averaged spectrum |

### Analysis plots

| Profile PCA<br/>`profile_pca` | Timing residual diagnostics<br/>`timing_fit` / `timing_diagnose` |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/profile_pca.png" alt="Profile PCA eigenvalues and decomposition" width="420"/> | <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/timing_residuals.png" alt="Timing residual diagnostics" width="420"/> |
| Eigenvalue spectrum, cumulative fraction and decomposition | Residual vs MJD, residual vs frequency and residual histogram |

<p align="center">
  <img src="https://raw.githubusercontent.com/zhangyazhou416/psrmcp/main/docs/images/quality_check.png" alt="Quality check summary" width="760"/><br/>
  <sub><b>Quality check summary</b> — compact metric table and severity-coloured issue list</sub>
</p>

> Demo images use real J0332+5434 multi-subband (4532–7732 MHz, NANSHAN) archives where applicable; the RFI before/after and histogram demos use synthetic data for illustration.

## Quick start

### 1. Install

```bash
pip install psrmcp        # Python ≥ 3.12; library + the psrmcp CLI entry point
# or install the CLI standalone, without touching your current Python:
uv tool install psrmcp    # or: pipx install psrmcp
```

### 2. Initialize the config

```bash
psrmcp --init-config ~/.psrmcp.toml    # writes the default config template; never overwrites an existing file
```

The server reads `~/.psrmcp.toml` by default — **no environment variables needed** (set `PSRMCP_CONFIG=<path>` or `--config <path>` only for a different location). Two entries are worth editing before first use:

- `[data] read_roots` — the whitelist of directories the server may read;
- `[backends]` — absolute paths to dspsr / tempo2 / psrcat (after installing the stack below, copy them from `~/Pulsar/env.sh` and `selfcheck.json`; the defaults are fine if the binaries are already on `PATH`).

### 3. Connect an MCP client

**Claude Code**, one line:

```bash
claude mcp add psrmcp -s user -- psrmcp
```

**OpenAI Codex CLI**:

```bash
codex mcp add psrmcp -- psrmcp
```

equivalent to this entry in `~/.codex/config.toml`:

```toml
[mcp_servers.psrmcp]
command = "psrmcp"
```

**Other clients** (Claude Desktop and similar) use the generic JSON config:

```json
{
  "mcpServers": {
    "psrmcp": {
      "command": "psrmcp"
    }
  }
}
```

> - In a virtualenv, point `command` at the absolute `<venv>/bin/psrmcp` path.
> - psrmcp speaks stdio only — the client spawns the process locally, so run the client on the **server that holds the data** (SSH in).
> - Custom config path: add `"env": {"PSRMCP_CONFIG": "/path/to/psrmcp.toml"}` to the JSON (`claude mcp add ... -e PSRMCP_CONFIG=...`), or `env = { PSRMCP_CONFIG = "/path/to/psrmcp.toml" }` in Codex's TOML.

### 4. Install the pulsar software stack (optional)

The server starts without it: missing backends degrade gracefully and are reported one by one via `pulsar_environment`.

If you have not installed the pulsar software yet, refer to [pulsar-installer](https://github.com/zhangyazhou416/pulsar-installer) — a one-command source-build installer that puts the whole stack (dspsr / psrchive / tempo2 / tempo / pgplot / psrcat / fftw / cfitsio, optional presto) into `~/Pulsar`, with pinned versions, resumable stages and an offline mode:

```bash
git clone https://github.com/zhangyazhou416/pulsar-installer.git
cd pulsar-installer
python3 install_pulsar_stack.py --dry-run   # preview the full plan, zero side effects
python3 install_pulsar_stack.py --yes       # full stack built from source into ~/Pulsar
# optional: add --with-presto to build PRESTO as well
```

Afterwards, fill the absolute paths from `$PREFIX/env.sh` and `selfcheck.json` into `[backends]` — no need to `source env.sh`.

### Run from source (uv)

```bash
uv sync
uv run psrmcp --init-config ~/.psrmcp.toml
```

Point the client at the uv-managed entry point:

```json
{
  "mcpServers": {
    "psrmcp": {
      "command": "uv",
      "args": ["--directory", "/path/to/psrmcp", "run", "psrmcp"]
    }
  }
}
```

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

Automatic via CI (PyPI Trusted Publishing / OIDC — no long-lived tokens): [.github/workflows/publish.yml](https://github.com/zhangyazhou416/psrmcp/blob/main/.github/workflows/publish.yml).

```bash
git tag v0.1.0 && git push origin v0.1.0    # a tag triggers build & upload (keep tag in sync with version)
```

One-time setup: register a pending publisher on pypi.org (Owner `zhangyazhou416`, Repository `psrmcp`, Workflow `publish.yml`) — see the workflow file header for details. Manual publishing: `uv build && uv publish`.

## Status

v0.1.8 — MVP (Phase 0–2): environment introspection, data discovery, catalog queries, archive inspect/convert/merge, dedispersion, quality-first RFI, standard profiles, TOA extraction, PINT timing fits and diagnostics. Recent additions: fuzzy intent matching and faster plans, actionable errors, per-stage reproducible pipeline scripts, and the full-capability small-model profile (`model_profile = "small"`).

## License

[MIT](https://github.com/zhangyazhou416/psrmcp/blob/main/LICENSE)
