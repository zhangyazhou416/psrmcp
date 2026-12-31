# psrmcp Feature Overview

English | [简体中文](FEATURES-zh.md)

psrmcp wraps the professional pulsar radio-astronomy processing stack (**dspsr / PSRCHIVE / tempo2 / psrcat / PINT**) as an MCP server, so AI assistants (Claude Code, Claude Desktop, etc.) can drive them directly and safely, covering the full pipeline from raw observation data to timing analysis reports. The AI does not need to memorize each package's command-line flags; instead it calls 31 task-oriented high-level tools, and every result is structured and traceable.

Design principles: **task-oriented, controlled parameters, structured results, full traceability** (architecture in [DESIGN.md](DESIGN.md), per-tool schemas in [TOOLS.md](TOOLS.md)).

## Six backends

| Backend | Purpose |
|---|---|
| PSRCHIVE | archive inspection/processing (vap / psrstat / psrconv / pam / psredit / psrsplit / psrdiff / pdmp / psrsmooth / psrspa / rmfit / psrmodel / pac / psrstability / psrpca / psrflux / pat / psradd / paz) |
| dspsr | dedispersion and folding of raw data (filterbank / PSRFITS) |
| tempo2 | pulsar timing (ephemerides, phase prediction) |
| psrcat | local queries of the ATNF pulsar catalogue and ephemeris export |
| PINT | Python timing fits and residual analysis |
| PRESTO | search-mode pipeline: RFI mask (rfifind), dedispersion (prepdata), periodic/acceleration search (accelsearch), single-pulse search, candidate folding (prepfold) |

Missing backends do not crash the server: `pulsar_environment` reports available/reason for each one, and tools that depend on a missing backend return `E_ENV_MISSING` with a hint.

## The 52 tools (grouped by processing pipeline)

**Environment and data discovery**

| Tool | Purpose |
|---|---|
| `pulsar_environment` | version detection and availability self-check across the six backends; reports workspace/limits |
| `data_find` | scans whitelisted read_roots directories to identify observation data (filterbank / PSRFITS / archive) |

**Catalogue and ephemerides**

| Tool | Purpose |
|---|---|
| `catalog_search` | query the ATNF catalogue by name, by criteria (p0, DM, orbital period, flux, galactic latitude), or by positional radius; extra psrcat columns via `fields` |
| `catalog_query` | power query with a raw psrcat `-l` expression (numeric conditions on any whitelisted column, e.g. `p0 < 0.005 && s1400 > 5`); local psrcat only |
| `catalog_get` | fetch the full parameter row for a single pulsar |
| `ephemeris_export` | export a TEMPO/TEMPO2-format par ephemeris (full binary model via local psrcat `-e`, with field overrides supported) |

**Archive processing**

| Tool | Purpose |
|---|---|
| `archive_inspect` | header info and dimensions (nbin/nchan/npol/nsubint/frequency band) |
| `archive_convert` | PSRFITS ↔ PSRARCHIVE ↔ filterbank format conversion |
| `archive_merge` | merge multiple archives (psradd); accepts glob patterns (up to 10000), `append_frequency` + `const_phase` for phase-preserving subband merging |
| `archive_transform` ⏱ | scrunch/clean-up: shrink channels/subints/phase bins, sum polarizations, remove baseline, centre (pam); integer factors derived automatically from target counts |
| `archive_edit` | psredit metadata query/edit (name, DM, frequency, bandwidth, sub-int MJD, etc.); edits are written to a new artifact |
| `archive_split` ⏱ | psrsplit chunking: group sub-integrations and/or channels per output file; every chunk is a provenance-linked artifact |
| `archive_compare` | psrdiff reduced chi^2 between two archives (weighted/unweighted, per polarization; optional pre-scrunching to reconcile dimensions) |

**Dedispersion**

| Tool | Purpose |
|---|---|
| `dedisperse` ⏱ | dspsr folding with the complete dspsr option set (filterbanks `-F N:D`, GPU `-cuda`, threads, memory limits, spectral-kurtosis RFI, cyclic spectroscopy, detection, folding, time division, output archive options); DM from an ephemeris file or `dm_override`, ephemeris resolved automatically from an artifact ID or pulsar name; multiple output archives are all returned |

**Search mode (PRESTO)**

| Tool | Purpose |
|---|---|
| `presto_rfifind` ⏱ | time/frequency RFI mask for search-mode .fil/.fits data (binary .mask + parsed zap summary + PS plot) |
| `presto_prepdata` ⏱ | dedisperse/downsample raw search-mode data at a DM into a time series (.dat/.sdat + .inf), optional mask/downsampling/zero-DM |
| `presto_accelsearch` ⏱ | Fourier/acceleration search on a time series; structured candidates sorted by sigma, JSON candidate artifact and binary .cand file for folding |
| `presto_single_pulse_search` ⏱ | single-pulse search on a time series; events sorted by sigma plus raw .singlepulse table |
| `presto_prepfold` ⏱ | fold raw data or a candidate (accel_file + accel_cand + inf) or a known period; returns .pfd archive, .bestprof statistics and candidate plot (PNG default or PDF via `plot_format`; `.ps` kept only with `keep_ps=true`) |
| `presto_candidate_plot` | generate a candidate diagnostic PNG/PDF from a folded .pfd and/or .bestprof: reuses PRESTO's .pfd.ps candidate plot or falls back to a matplotlib best-profile + statistics figure |
| `search_mode_process` ⏱ | one-call composite pipeline: rfifind -> prepdata -> accelsearch -> single_pulse_search -> prepfold best candidate, with per-step statuses. Omit `dm` for blind DM search: prepsubband over a DM grid (auto step from the data header), parallel per-DM search (workers=limits.max_threads), aggregate/dedupe candidates by sigma, fold the best and render the candidate plot |

**Radio-frequency interference (RFI)**

| Tool | Purpose |
|---|---|
| `rfi_scan` | robust per-channel scan (snr/off:rms/off:rsd via psrstat chan loop) plus per-subint outlier scan (`bad_subints`) |
| `rfi_zap` | RFI cleaning via channels/frequency ranges/subints/band edges and automatic methods (`psrchive_median`, `channel_median`, `tfzap`, `lawn_mow`, `snr_cutoff`, `mean_offset`; paz/psrsh) |
| `rfi_clean` | robust per-bin median/MAD clipping across sub-integrations, TSUBINT-weighted averaging, per-channel inverse-variance weights (or uniform), optional zero_channels and off_phase_ranges; writes a single-subint PSRFITS archive |

**Profile analysis**

| Tool | Purpose |
|---|---|
| `profile_standardize` | normalize/align to a standard profile and output a profile plot |
| `profile_measure` | measurements such as SNR, W50/W10 pulse widths, and peak flux, with a matplotlib profile plot |
| `profile_optimize` ⏱ | pdmp search for the best period and DM (maximizing S/N); reports corrections with errors; input stays read-only |
| `profile_smooth` ⏱ | psrsmooth adaptive denoising (sinc/wavelet) before TOA extraction or timing; output is a new artifact |
| `single_pulse_analyze` ⏱ | psrspa single-pulse analysis: phase-resolved flux/polarisation histograms (one per phase bin, bundled into one text artifact), max amplitude in phase ranges, giant-pulse search |
| `dynamic_spectra` ⏱ | psrflux per-pulse flux dynamic spectrum (sub-int x channel ASCII table) — base data for modulation-index and pulse-energy studies |
| `rotation_measure_fit` ⏱ | rmfit rotation-measure fit (brute force / band-half refinement / Noutsos+2008 quadratic) for calibrated data; can write an RM-corrected archive |
| `rvm_fit` | psrmodel rotating-vector-model fit: alpha/beta-or-zeta/psi0/phi0 with chi^2; include/exclude phase ranges; optional PA or Q/U residual table |
| `polarization_calibrate` ⏱ | pac polarimetric (+ flux) calibration: match PolnCal/FluxCal scans or apply a pcm/pacv solution; SingleAxis/Polar/Reception models, relaxable matching criteria |
| `calibrator_database` ⏱ | pac calibrator database summary (database.txt) built from calibrator scans, entries indexed and returned inline |
| `profile_stability` ⏱ | psrstability running-mean stability study over per-sub-int chunks (chain archive_split); one averaged-profile artifact per chunk beyond `turns` |
| `profile_pca` ⏱ | psrpca eigen-decomposition of sub-int profile differences against a standard; difference/eigenvector archives plus eigenvalue tables |

**Composite pipeline**

| Tool | Purpose |
|---|---|
| `pipeline_reduce` ⏱ | one-call reduction: inspect -> fold (dspsr) -> RFI scan/auto-zap -> standard profile -> measure; per-step statuses and artifacts, failed runs keep completed steps for retry |
| `pipeline_timing` ⏱ | multi-archive timing pipeline: ephemeris -> standard profile -> pat TOA extraction per archive -> toa_merge -> timing_fit -> timing_diagnose; per-archive failures tolerated |
| `workflow_run` ⏱ | general ordered multi-tool workflow: steps with ${id.path} placeholders chaining artifacts/results; `foreach` supports `parallel=true` + `max_concurrency` and per-item `steps` sub-workflows; failure stops the chain while completed steps stay available |
| process journal | every tool call mirrors a human-readable run directory keyed by dataset (`process_dir`, tree `processed/<dataset-code>_<dataset>/<session>/` inside the workspace — the dataset is the named data file (different files in one directory, e.g. J0437-4715.dada vs uwl_190415_081128_20.sf, are separate datasets), or the directory for batch/directory/glob references; one tree per dataset; a call referencing another dataset switches automatically with an informational `W_PROCESS_DATA_CHANGE`; `art_*`-only calls inherit the producing dataset's tree; `process_dir_unique=false` keeps one exact shared dir; a session sub-layer written within `process_dir_reuse_s` (default 6 h) is adopted across server restarts/subagents; `process_dir_new` starts a fresh sub-layer of the current dataset): `summary.md`, `structure.md`, `process.jsonl`, `steps/NNN_<tool>.md`, `scripts/` per-stage reproducible scripts (merge/scan/zap/clean/transform/compare/verify; `run_flow.py` runs them in order, `--skip-verify` skips optional metadata checks), `artifacts/` readable-filename symlinks, `work/` temp symlinks and `reproduction.sh` (paths reference processed/ symlinks, no internal IDs) |
| `workflow_resume` ⏱ | continue a stopped workflow_run from its failed/skipped steps, keeping completed results; step_args merges new arguments for a step before resuming |
| `plan_processing` | expert planner: inspects the input and returns a ready-to-run workflow_run step plan for a goal (fold/reduce/timing/polarization/...) with rationale, validation checkpoints and suggestions |
| `quality_check` | archive quality assessment: S/N, dimensions, RFI outlier fraction, standard-profile chi^2, par DM consistency, TOA count; returns issues and next-step recommendations |
| `session_summary` | session overview: artifact counts/recent list with provenance, latest reusable products, recent calls, rule-based next-step suggestions |

**Timing**

| Tool | Purpose |
|---|---|
| `toa_extract` ⏱ | batch TOA extraction with pat (standard profiles generated automatically); outputs .tim and .par artifacts |
| `toa_merge` | merge multiple TEMPO .tim files into one .tim artifact, sorted by MJD |
| `timing_fit` ⏱ | PINT weighted fit (1/σ² or uniform); outputs a parameter table, reduced χ², WRMS, a residual plot, and the post-fit par |
| `timing_diagnose` | residual diagnostics: outlier TOAs (MAD-based), high/low reduced χ², presence of JUMP parameters, DM information, distribution skewness/kurtosis, plus processing recommendations |
| `compare_timing_models` ⏱ | fit the same par/tim with PINT and tempo2, compare per-backend statistics, common parameters (PINT − tempo2) and residuals |

**Artifacts and job management**

| Tool | Purpose |
|---|---|
| `artifact_list` | list workspace artifacts (filterable by kind) |
| `artifact_delete` | delete an artifact (moves to a 7-day trash area; parent artifacts with derived children are protected) |
| `job_get` | query the status/result of an async job (`wait_s` blocks until done) |
| `job_cancel` | cancel a running job (at the process-group level) |

⏱ = long-running job: automatically switches to async above a threshold (returns a `job_id` to poll), supports cancellation, state persisted in SQLite; after a server restart, working becomes interrupted.

## Engineering features

- **Artifact provenance**: every result is an `art_xxx` artifact recording sha256 and full provenance (command argv, parameters, backend versions, parent/child lineage); tools chain pipelines together via artifact IDs.
- **Call-flow diagrams + reproducible commands**: every tool response ends with a terminal-friendly plain-text `调用流程` flow (📥 input → ⚙️ tool · backend → 📤 output/result) and a `复现命令` block (always present, with an explicit note when no shell command ran) listing the exact shell command lines executed (argv, cwd, env, exit code, duration), so users can reproduce any step by hand; a `处理流程` step-by-step chart shows what each processing step did (tool, outcome summary, key parameters), and the session-wide chronological view and step chart are available as the `pulsar://calls` resource; flow labels follow `server.language`/`PSRMCP_LANG` (auto/zh/en, default locale-based) and the client translates them to the user's language when needed.
- **Security sandbox**: path whitelist (rejects `..`/control characters/symlink escapes), commands passed only as argv arrays and never through a shell, rlimits, timeouts that SIGTERM then SIGKILL the process group, stderr tails written to log artifacts.
- **Structured output**: every tool returns a Markdown summary (content) plus structured JSON (structuredContent); errors use a uniform `code/message/hint/retryable/log_artifact_id` envelope, with no raw traceback exposed.
- **Plotting**: all plots use Python matplotlib and are delivered as PNG plot artifacts (profiles, residuals, etc.), with no PGPLOT dependency.
- **Resources and prompts**: `pulsar://environment` (a runtime environment snapshot consistent with the tools), `pulsar://docs/reduction` (the standard reduction workflow); 5 preset prompts: observation workflow, timing analysis, RFI diagnostics, catalogue-to-ephemeris conversion, timing model comparison.
- **Configuration**: `--init-config` generates a TOML template (five sections: server/data/backends/catalog/limits); the `PSRMCP_CONFIG` environment variable sets its path; on a stdio cold start without a shell environment, backends can still be configured directly via absolute paths.

## A complete processing chain

Tell the AI "process this batch of observation data" and it can do the following on its own:

```
pulsar_environment   confirm the backends are available
data_find            find ws/synth.fil
ephemeris_export     query psrcat for the full par ephemeris of J0437-4715
dedisperse           dspsr dedispersion and folding (-E ephemeris builds the phase predictor)
rfi_zap              remove the contaminated channels
profile_standardize  build the standard profile (SNR 133.9)
toa_extract          extract 128 TOAs
timing_fit           PINT fit, yielding reduced χ² and a residual plot
timing_diagnose      diagnose: outlier TOAs, whether DMX/JUMP are needed
```

The artifacts of every step (archives, .tim/.par, plots, logs) carry provenance — traceable and reproducible.

## Related documentation

- [TUTORIAL.md](TUTORIAL.md) — usage tutorial (from installation to a full processing-chain walkthrough)
- [DESIGN.md](DESIGN.md) — architecture and execution model
- [TOOLS.md](TOOLS.md) — complete JSON Schema contracts for all 52 tools
- [INSTALL.md](INSTALL.md) — one-click installation of the software stack
