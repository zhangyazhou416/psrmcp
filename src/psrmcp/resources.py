"""MCP resources (DESIGN.md 5.1): environment, catalog, ephemeris, artifact, job, docs.

Large archives are never returned through resources — only metadata and text
byproducts; tools reference artifacts by ID (DESIGN.md 5.1 note).
"""

from __future__ import annotations

import base64

from mcp.types import BlobResourceContents, Resource, TextResourceContents

from .errors import ErrorCode, PsrmcpError, not_found
from . import flow
from .models.inputs import CatalogGetInput, EphemerisExportInput, PulsarEnvironmentInput
from .tools._common import DEFAULT_PROGRESS, AppContext
from .tools.catalog import _export, _get
from .tools.system import run as run_environment

MIME_JSON = "application/json"
MIME_TEXT = "text/plain"
MIME_MD = "text/markdown"
MIME_PNG = "image/png"

_DOCS: dict[str, str] = {
    "reduction": (
        "# Single-observation pulsar reduction workflow\n\n"
        "1. `data_find` locates raw data; `archive_inspect` inspects metadata.\n"
        "2. `dedisperse` dedisperses (DM required: from the archive header, an ephemeris, or dm_override).\n"
        "3. Quality-first RFI: keep the time axis intact and run `rfi_scan` (robust per-channel snr/off:rms/off:rsd + subint_scan), then `rfi_clean` on the same archive with zero_channels from `suggested_mask.channels` (per-bin time-domain clipping + TSUBINT-weighted time accumulation + inverse-variance weights); add `rfi_zap` only for bad subints (subints from subint_scan.bad_subints or tfzap), narrow-band masks, or single-subint archives. Never tscrunch before cleaning.\n"
        "4. `profile_standardize` produces the standardized profile; `profile_measure` measures S/N and width.\n"
        "5. Reference all products by artifact ID; for long tasks use execution_mode=auto; if a job_id is returned, call job_get with wait_s (e.g. 30) instead of rapid polling.\n\n"
        "Safety constraint: inputs may only be workspace whitelisted paths or artifact IDs; do not pass absolute paths to files outside read_roots."
    ),
    "timing": (
        "# Timing analysis workflow\n\n"
        "1. `ephemeris_export` exports a .par from the catalog (or use an existing par artifact).\n"
        "2. `toa_extract` extracts TOAs from each archive against the standard profile and merges them into a .tim.\n"
        "3. `timing_fit` (backend=pint recommended) fits; inspect parameters and reduced chi2.\n"
        "4. `timing_diagnose` checks outliers/JUMPs/DM/residual distribution; clean per recommendations and refit.\n\n"
        "uniform weighting changes the statistics (W_UNIFORM_WEIGHTING warning); the default is 1/sigma^2.\n\n"
        "Use `compare_timing_models` to fit with both PINT and tempo2 and compare parameters/residuals; "
        "`session_summary` summarizes the session's artifacts and reusable products.\n\n"
        "For multiple epochs/archives use `pipeline_timing` (ephemeris -> standard profile -> "
        "pat TOA extraction per archive -> toa_merge -> timing_fit -> timing_diagnose; per-archive "
        "failures are tolerated). To combine existing .tim artifacts use `toa_merge`."
    ),
    "rfi": (
        "# RFI handling guide\n\n"
        "## Recommended default (quality-first, use whenever the user says 消干扰/消除RFI/clean RFI)\n"
        "1. Preserve the time/sub-integration axis until cleaning is done: never tscrunch/time-compress a multi-subint archive before `rfi_scan`/`rfi_clean`.\n"
        "2. `rfi_scan` (method=psrchive_median, threshold_sigma=3, scan_subints=true): per-channel `snr`/`off:rms`/`off:rsd` + bad_subints; keep suggested_mask.channels and subint_scan.bad_subints.\n"
        "3. `rfi_clean` on the SAME archive with zero_channels=scan.suggested_mask.channels, threshold_sigma=3, weighting=inverse_variance: per-bin median/MAD clipping across sub-integrations, TSUBINT-weighted averaging to one sub-integration (time-accumulated product), inverse-variance channel weights.\n"
        "4. `rfi_zap` only as a supplement: zero flagged bad subints (`subints=scan.statistics.subint_scan.bad_subints`, `paz -w`) or use `mask.auto.method=tfzap` for time-frequency RFI; mask band edges/frequency_ranges_mhz; for nsub=1 archives channel zapping is the fallback (scan first). Never replace time-aware rfi_clean with channel-only zapping.\n"
        "5. Multi-subband (only when RFI removal is requested): per subband `archive_merge` time archives with globs while KEEPING sub-integrations, then parallel (`workflow_run` foreach parallel=true) `rfi_scan` -> optional `rfi_zap` for bad subints/edges -> `rfi_clean`; combine cleaned subbands with `archive_merge` append_frequency=true + const_phase=true. Each `rfi_clean` output is already nsub=1 multi-channel time-accumulated data. For merge/time-accumulate requests WITHOUT RFI wording, run merge + archive_transform(tscrunch_to=1) per subband + frequency merge only — no cleaning steps.\n"
        "6. Validate before/after: `profile_measure` S/N+width on uncleaned baseline vs cleaned archive (generate_plot=true for both profile plots), `rfi_scan generate_plot=true` for the mask plot, and `quality_check`; optimize for the best final S/N/profile.\n"
        "7. Use psrmcp tools only — never ad-hoc shell/Python for RFI cleaning.\n\n"
        "## Tool details\n"
        "- `rfi_scan` (default method=psrchive_median) measures per-channel `snr`, `off:rms` and "
        "`off:rsd` in ONE psrstat chan-loop call and flags dead/missing channels plus robust MAD "
        "high outliers of `off:rms` (falls back to S/N MAD if off:rms is unavailable). For "
        "multi-subint archives it also scans per-subint statistics and reports "
        "`statistics.subint_scan.bad_subints`. `spectral_kurtosis` requires the clfd backend; "
        "`bandpass` is unsupported in this PSRCHIVE build.\n"
        "- `rfi_zap` manual masks: explicit `channels` (from suggested_mask.channels), "
        "`frequency_ranges_mhz` (`paz -F`), `subints` (`paz -w`), `edge_percent` (`paz -E`), "
        "`variable_baseline` (`-b`), `negative_dropouts` (`-o`).\n"
        "- `rfi_zap` automatic methods (`mask.auto.method`): `psrchive_median` (same robust "
        "channel scan), `channel_median` (median-smoothed bandpass `paz -r`, optional `window`, "
        "`-R`), `tfzap` (PSRCHIVE time-frequency outlier zapper via psrsh `zap tfzap`; zeros "
        "outlier subint/channel weights), `lawn_mow` (phase-bin spike replacement `paz -L`), "
        "`snr_cutoff` (`paz -C` with threshold_sigma as cutoff), `mean_offset` (`paz -d`).\n"
        "- Zapping is a weight write producing a new archive; the input is untouched. Validate "
        "on a small range before a full run; the product provenance records the exact command.\n"
        "- `rfi_clean` performs robust per-bin cleaning: per (pol, channel, phase bin) median/MAD "
        "clipping across sub-integrations (threshold_sigma * 1.4826 * MAD), TSUBINT-weighted "
        "averaging to one sub-integration, and per-channel inverse-variance weights from the "
        "cleaned off-pulse noise (or weighting=uniform). Pass `zero_channels` from "
        "rfi_scan.suggested_mask.channels; `off_phase_ranges` are [start,end] turns (empty = "
        "auto-detect off-pulse). Output is a single-subint PSRFITS archive artifact. Respects "
        "existing zero-weight channels/subints.\n"
        "- Multi-subband workflow: `archive_merge` accepts globs in `archives` (e.g. "
        "\"4532/*.ar\", up to 10000 files) to merge time/archives per subband; scan/zap/clean with "
        "the methods above; merge subbands with `archive_merge` append_frequency=true + "
        "const_phase=true (`psradd -R -const_phase`) (rfi_clean already averages subints to 1). "
        "Use psrmcp tools instead of ad-hoc shell/Python for these steps."
    ),
    "workflows": (
        "# Composing tools with workflow_run\n\n"
        "For multi-step tasks use `workflow_run` with ordered `{id, tool, args}` steps. "
        "Plan-first: for complex/multi-step/batch requests present the plan and wait for "
        "explicit user confirmation before calling workflow_run. "
        "Later steps reference earlier structured results with `${id.path}` placeholders "
        "(whole-string placeholder keeps the JSON type; list indices are numeric). "
        "Steps run in order, long-running tools run inline, the first failure stops the "
        "chain (remaining steps reported as skipped) and completed steps keep their "
        "artifacts/results. For complex/multi-step/batch work, present the workflow plan "
        "(tool steps, command lines, inputs/outputs, assumptions) and get explicit user "
        "confirmation before calling workflow_run; simple single-tool requests run directly.\n\n"
        "## Fold raw data, clean RFI, standard profile, measure\n"
        "```json\n"
        "{\n"
        "  \"steps\": [\n"
        "    {\"id\": \"fold\", \"tool\": \"dedisperse\", \"args\": {\"input\": \"J0437-4715.dada\", \"ephemeris\": \"J0437-4715\", \"nchan\": 1024, \"cuda\": \"0\"}},\n"
        "    {\"id\": \"scan\", \"tool\": \"rfi_scan\", \"args\": {\"archive\": \"${fold.artifact.artifact_id}\", \"method\": \"psrchive_median\", \"threshold_sigma\": 3.0, \"scan_subints\": true, \"generate_plot\": false}},\n"
        "    {\"id\": \"clean\", \"tool\": \"rfi_clean\", \"args\": {\"archive\": \"${fold.artifact.artifact_id}\", \"zero_channels\": \"${scan.suggested_mask.channels}\", \"threshold_sigma\": 3.0, \"weighting\": \"inverse_variance\"}},\n"
        "    {\"id\": \"std\", \"tool\": \"profile_standardize\", \"args\": {\"archive\": \"${clean.artifact.artifact_id}\"}},\n"
        "    {\"id\": \"measure\", \"tool\": \"profile_measure\", \"args\": {\"archive\": \"${clean.artifact.artifact_id}\", \"standard_profile\": \"${std.artifact.artifact_id}\"}}\n"
        "  ]\n"
        "}\n"
        "```\n"
        "Quality-first RFI order: scan -> clean while the time axis is intact; add rfi_zap only for "
        "flagged bad subints/narrow masks or nsub=1 archives. Never tscrunch before rfi_scan/rfi_clean.\n\n"
        "## Ephemeris, standard profile, TOAs, timing fit, diagnostics\n"
        "```json\n"
        "{\n"
        "  \"steps\": [\n"
        "    {\"id\": \"par\", \"tool\": \"ephemeris_export\", \"args\": {\"pulsar\": \"J0437-4715\"}},\n"
        "    {\"id\": \"std\", \"tool\": \"profile_standardize\", \"args\": {\"archive\": \"obs.ar\"}},\n"
        "    {\"id\": \"toa\", \"tool\": \"toa_extract\", \"args\": {\"archive\": \"obs.ar\", \"standard_profile\": \"${std.artifact.artifact_id}\"}},\n"
        "    {\"id\": \"fit\", \"tool\": \"timing_fit\", \"args\": {\"par\": \"${par.artifact.artifact_id}\", \"tim\": \"${toa.tim_artifact.artifact_id}\"}},\n"
        "    {\"id\": \"diag\", \"tool\": \"timing_diagnose\", \"args\": {\"par\": \"${fit.par_artifact.artifact_id}\", \"tim\": \"${toa.tim_artifact.artifact_id}\"}}\n"
        "  ]\n"
        "}\n"
        "```\n\n"
        "## Split into sub-integrations and study profile stability\n"
        "```json\n"
        "{\n"
        "  \"steps\": [\n"
        "    {\"id\": \"split\", \"tool\": \"archive_split\", \"args\": {\"archive\": \"obs.ar\", \"per_subint\": 1}},\n"
        "    {\"id\": \"stab\", \"tool\": \"profile_stability\", \"args\": {\"archives\": [\"${split.archives.0.artifact_id}\", \"${split.archives.1.artifact_id}\"], \"turns\": 1}}\n"
        "  ]\n"
        "}\n"
        "```\n\n"
        "## Multi-subband batch reduction (many folded archives per subband)\n"
        "- Use `data_find`/`archive_inspect` to enumerate subband directories and dimensions, then per subband "
        "`archive_merge` with `archives: [\"4532/*.ar\"]` (glob patterns are expanded and sorted; "
        "up to 10000 files) to combine the time integrations, KEEPING all sub-integrations "
        "(do NOT tscrunch before RFI cleaning).\n"
        "- Recommended quality-first RFI order per subband: `rfi_scan` "
        "(method=psrchive_median, threshold_sigma=3, scan_subints=true; gives per-channel "
        "snr/off:rms/off:rsd + bad_subints) -> optional `rfi_zap` only for flagged bad subints "
        "(`subints`) / narrow-band `frequency_ranges_mhz`/`edge_percent` / automatic methods "
        "(`channel_median|tfzap|lawn_mow|snr_cutoff|mean_offset`) -> `rfi_clean` on the "
        "time-resolved archive with `zero_channels: ${scan.suggested_mask.channels}`, "
        "threshold_sigma=3, weighting=inverse_variance. `rfi_clean` clips per-bin outliers "
        "across sub-integrations, TSUBINT-averages to one sub-integration (time-accumulated "
        "product), and writes inverse-variance channel weights. Never replace it with "
        "channel-only zapping when multiple subints exist.\n"
        "- Combine cleaned subbands with `archive_merge` `append_frequency=true` + `const_phase=true` (`psradd -R -const_phase`) to get the final nsub=1 multi-channel product.\n"
        "- Before/after comparison: build the uncleaned time-compressed baseline of the same shape, run `profile_measure` with generate_plot=true (S/N, width) on before and after, `rfi_scan` generate_plot=true for the RFI mask plot, and `quality_check`; choose parameters for the best final S/N/profile.\n"
        "- Do not replace these steps with ad-hoc shell/Python unless psrmcp lacks a required "
        "operation; if a gap exists, report it explicitly.\n"
        "- Parallel execution: independent items (subbands, channels, epochs, archive groups) "
        "should run concurrently. Use `foreach` + `parallel: true` + `max_concurrency` "
        "(default 8). `foreach` also accepts a literal JSON list string. For a multi-step chain per item, give the foreach step `steps` (a "
        "per-item sub-workflow); inner placeholders can use `${item}` and earlier substep "
        "ids, the outer result is the list of each item's final substep result, and all "
        "substep artifacts are reported. Example parallel subband merge+clean:\n"
        "```json\n"
        "{\n"
        "  \"steps\": [\n"
        "    {\"id\": \"list\", \"tool\": \"artifact_list\", \"args\": {\"kind\": \"archive\"}},\n"
        "    {\"id\": \"grp\", \"foreach\": \"${list.artifacts[*].artifact_id}\", \"item_var\": \"art\",\n"
        "     \"parallel\": true, \"max_concurrency\": 8,\n"
        "     \"steps\": [\n"
        "       {\"id\": \"scan\", \"tool\": \"rfi_scan\", \"args\": {\"archive\": \"${art}\", \"generate_plot\": false}},\n"
        "       {\"id\": \"clean\", \"tool\": \"rfi_clean\", \"args\": {\"archive\": \"${art}\", \"zero_channels\": \"${scan.suggested_mask.channels}\"}}\n"
        "     ]}\n"
        "  ]\n"
        "}\n"
        "```\n"
        "- Process files: psrmcp automatically updates the process directory (default "
        "`processed_<YYYYMMDD-HHMMSS>_<sid>/` in the workspace (`[server] workspace`), config: `[server] "
        "process_dir`, absolute overrides, empty disables) "

        "after every tool call: `summary.md` (structure, step explanations, final summary, "
        "reproduction commands), `structure.md`, `process.jsonl`, `steps/NNN_<tool>.md`, "
        "`scripts/NNN_<stage>.py` + `scripts/run_flow.py` (per-stage reproducible "
        "Python scripts), `artifacts/` symlinks (readable filenames), `work/` temp "
        "symlinks and `reproduction.sh`.\n\n"
        "Tip: inspect a step's structured result names in TOOLS.md to build placeholder paths; "
        "any artifact id is at `<ref>.artifact_id` (e.g. `fold.artifact.artifact_id`, "
        "`smooth.smoothed_archive.artifact_id`, `toa.tim_artifact.artifact_id`).\n\n"
        "## Advanced step controls\n"
        "- Wildcard lists: `\"archives\": \"${split.archives[*].artifact_id}\"` expands a field "
        "over every list element.\n"
        "- `when`: `\"when\": \"${scan.suggested_mask.n_channels} > 0\"` skips the step when false "
        "(conditions: `${id.path}` operands, `== != > >= < <=`, `and`/`or`).\n"
        "- `expect`: `\"expect\": \"${measure.metrics.snr} > 8\"` fails the step when the assertion "
        "is false.\n"
        "- `foreach` + `item_var`: run one tool per list element, e.g. "
        "`{\"id\": \"meas\", \"tool\": \"profile_measure\", \"foreach\": \"${split.archives[*].artifact_id}\", "
        "\"args\": {\"archive\": \"${item}\"}}`; the step result is the list of per-element results.\n"
        "- `on_error`: `stop` (default) | `skip` (tolerated failure, chain continues) | `retry` "
        "with `retries`.\n"
        "- The run state is saved in the result's `run_artifact`; `workflow_resume` with "
        "`state_artifact` and optional `step_args` continues a stopped run from its failed/skipped steps."
    ),
}


_DOCS["search_mode"] = """# PRESTO search-mode pipeline (targeted or blind DM search)

Input is search-mode raw data: .fil (SIGPROC filterbank) or .fits (PSRFITS).
Pass `dm=<pc cm^-3>` for a fast single-DM targeted search, or omit `dm` and set
`dm_min`/`dm_max`/`dm_step` (step auto-computed DDplan-style from the data
header when omitted) for a blind search: prepsubband builds the DM trial grid,
each trial is searched with accelsearch + single_pulse_search in parallel
(`workers`, default limits.max_threads), candidates are
aggregated/deduped by sigma, the best candidate is folded at its DM and the
candidate plot (PNG by default, PDF with plot_format='pdf'; PS only with keep_ps=true) is generated. `max_dm_trials` caps the grid (auto coarsens +
warns; explicit dm_step over the cap is rejected).

## One-call composite
`search_mode_process(input=<.fil/.fits>, dm=<pc cm^-3>)` runs:
1. `presto_rfifind` (optional, use_rfifind=true) -> binary .mask + parsed zap summary
2. `presto_prepdata` (input, dm, mask) -> .dat + .inf time series
3. `presto_accelsearch` (dat, inf) -> candidates + binary .cand file
4. `presto_single_pulse_search` (dat, inf) -> .singlepulse events
5. `presto_prepfold` (input, dm, accel_file=.cand, accel_cand=N, inf=.inf) -> .pfd + .bestprof + candidate PNG (from .pfd.ps via Ghostscript + pdftoppm; .ps kept as ps_artifact)

Per-step statuses are reported; completed steps survive a later failure.

## Fine-grained tools
- `presto_rfifind`: mask artifact (for prepdata/prepfold mask=...). Its companion .stats
  file is stored beside the mask so PRESTO can compute padding values.
- `presto_prepdata`: dedisperse/downsample to .dat/.sdat + .inf (-nobary by default).
- `presto_accelsearch`: Fourier/acceleration search; `zmax=0` fast periodic search,
  `zmax>0` (e.g. 200) acceleration search for binary pulsars. Returns candidates sorted
  by sigma, `accel_file_artifact` (binary .cand) and `cands.best_candidate`.
- `presto_single_pulse_search`: threshold on single pulses; events sorted by sigma.
- `presto_prepfold`: fold a known period (period_s/period_dot) or a candidate
  (accel_file + accel_cand + inf); returns .pfd archive, .bestprof stats and candidate PNG/PDF
  (`plot_format`; `.ps` kept only with keep_ps=true or as fallback).
- `presto_candidate_plot`: generate a candidate diagnostic PNG/PDF from a folded
  `.pfd` and/or `.bestprof`; reuses PRESTO's `.pfd.ps` plot or renders a matplotlib
  best-profile + statistics fallback.

Barycentering uses classic tempo (`barycenter=true` / `topocentric=false`) and is off
by default (-nobary/-topo). Use plan_processing(goal='search_mode') to generate a
workflow_run plan with these steps.
"""

_DOCS["handbook"] = """# Pulsar data processing handbook (expert playbook)

Golden loop for complex tasks: **plan_processing** (validated step plan for the goal and
actual data) -> **workflow_run** (execute the returned `steps`) -> **quality_check**
(diagnose the result and act on recommendations). **session_summary** gives the current
session's artifacts, reusable products and suggested next steps. `pulsar://docs/workflows`
has runnable step JSON examples. Use **compare_timing_models** to cross-check PINT and
tempo2 on the same par/tim.

**Plan-first protocol (complex/multi-step/batch requests)**: do not start processing on
the first turn. Use read-only tools (data_find, archive_inspect, rfi_scan,
plan_processing) to understand the data, then present a concrete numbered plan to the
user: tool/command lines per step, exact inputs/outputs (final and intermediate),
assumptions/choices needing confirmation (subband grouping, time vs frequency merge,
off-pulse phase ranges, zero channels/threshold, per-channel/comparison products), and
ask the user to confirm or modify. Do not call dedisperse, archive_merge,
archive_transform, archive_edit, archive_split, rfi_zap, rfi_clean, workflow_run,
pipeline_* or any state-changing/long_task tool until the user explicitly confirms
('确认'/'开始'/'执行'/'ok'/'go'). Simple single-tool requests (one fold, one S/N check,
one metadata/RFI scan) execute directly without planning.

**Step narration and process files**: while executing an approved/simple task,
narrate each step: before every tool call give the step number/total, purpose
and expected output; after the response summarize what happened and what is
next. Do not run several state-changing tools in a silent batch. psrmcp
automatically writes a human-readable process directory keyed by dataset
(`processed/<dataset-code>_<dataset>/<session>/` in the workspace
(`[server] workspace`); config
`[server] process_dir`: relative resolves there, absolute is the base dir, empty disables) after
every tool call: `summary.md` (structure, per-step explanations, final summary,
reproduction commands), `structure.md`, `process.jsonl`, `steps/NNN_<tool>.md`,
`scripts/NNN_<stage>.py` + `scripts/run_flow.py` (per-stage reproducible Python
scripts), `artifacts/` symlinks (readable filenames), `work/` temp symlinks and
`reproduction.sh`. Each dataset gets its own `<dataset-code>_<dataset>/` tree — the dataset
is the named data file (different files in one directory, e.g.
J0437-4715.dada vs uwl_190415_081128_20.sf, are separate datasets) or the
directory for batch/directory/glob references; when a call
references a different dataset the journal switches automatically and the
response carries `W_PROCESS_DATA_CHANGE` (informational: relay it, no user
confirmation needed). Calls that only reference artifacts inherit the
producing dataset's directory. `process_dir_new` starts a fresh session
sub-layer inside the current dataset's directory (manual, for a clean rerun).
Relay the summary.md
path; at the end include the final summary and reproduction commands in the
reply. Prefer parallel execution for independent items in a plan (workflow_run
`foreach` with `parallel=true` + `max_concurrency`, and optional per-item
`steps`). For an approved complex plan, execute in visible stages with a short
status line before/after each stage instead of hiding everything in one silent
long workflow or job.

## 1. Folding and dedispersion (dspsr / dedisperse)
- Raw voltage data (e.g. .dada) is coherently dedispersed; filterbank (.fil) input is
  incoherently dedispersed (mode=coherent is ignored with a warning).
- DM sources: `ephemeris` (.par path, par artifact, or pulsar name auto-exported from
  psrcat) or `dm_override`. Never fold with DM=0 by accident: if neither is known, fetch
  the ephemeris first (ephemeris_export) or query catalog_get.
- Output channels: `nchan=N` emits `-F N:D` (dedispersion during the filterbank);
  `filterbank_when` picks after/during/before; `inverse_filterbank` for -IF.
- GPU: `cuda="0"` (or "0,1") can be 10x faster than CPU; `threads` picks CPU threads.
- Time division: `integration_turns` (-turns, spin periods), `integration_length_s`
  (-L seconds), `single_pulse` (-s), `nsubint` (-nsub, integrations per output archive),
  `single_archive` (-A). These may emit multiple archives; the result lists all in
  `artifacts`.
- `output_format=psrfits` (recommended downstream) or `psrarchive`.
- Check after fold: dimensions match the request (nchan/nbin/npol), warnings empty.

## 2. RFI handling
**Quality-first RFI default (whenever the user asks 消干扰/消除RFI/clean RFI)**: keep the
time/sub-integration axis until cleaning is complete (never tscrunch first). Run
`rfi_scan` -> `rfi_clean` on the SAME archive (zero_channels from scan.suggested_mask.channels,
threshold_sigma=3, weighting=inverse_variance) -> `rfi_zap` only for flagged bad subints
(`subint_scan.bad_subints`), tfzap/band edges, or nsub=1 archives. For multi-subband:
per-subband time `archive_merge` keeping subints -> parallel scan/zap-if-needed/clean ->
cross-subband `archive_merge` append_frequency=true + const_phase=true; `rfi_clean` already
yields nsub=1. Validate before/after with profile_measure (S/N, width), RFI mask plot and
quality_check. Aim for the best result (not fewest calls) and use psrmcp tools only.
- `rfi_scan` (default psrchive_median) measures per-channel `snr`, `off:rms` and
  `off:rsd` in ONE psrstat chan-loop call and flags dead/missing channels plus robust
  MAD high outliers of `off:rms` (off-pulse RMS catches bandpass/RFI channels that S/N
  alone misses); if off:rms is unavailable it falls back to two-sided S/N MAD. For
  nsubint>1 it also scans per-subint statistics and returns
  `statistics.subint_scan.bad_subints`. Threshold guide: conservative 4-5, default 3,
  aggressive 2.5. spectral_kurtosis needs clfd (E_ENV_MISSING if absent); bandpass is
  unsupported in this PSRCHIVE build.
- `rfi_zap` manual masks: explicit `channels` (from `suggested_mask.channels`),
  `frequency_ranges_mhz` (-F), `subints` (-w), `edge_percent` (-E), `variable_baseline`
  (-b), `negative_dropouts` (-o). Automatic methods (`mask.auto.method`):
  `psrchive_median` (robust channel scan), `channel_median` (median-smoothed bandpass
  `paz -r`, optional `window`), `tfzap` (time-frequency outlier zapper via psrsh; zeros
  outlier subint/channel weights — strongest for pulsed/broadband RFI and multi-subint
  data), `lawn_mow` (phase-bin spike replacement `paz -L`), `snr_cutoff` (`paz -C`),
  `mean_offset` (`paz -d`). Zapping is a weight write producing a new archive; the
  input is never modified.
- `rfi_clean` is the robust temporal cleaning stage: per (pol, channel, phase bin)
  median/MAD clipping across sub-integrations at threshold_sigma (default 3),
  TSUBINT-weighted averaging to one sub-integration, and per-channel inverse-variance
  weights from the cleaned off-pulse noise (or uniform). Pass `zero_channels` from
  rfi_scan suggested_mask.channels; optional `off_phase_ranges` ([start,end] turns;
  empty = auto-detect). Works on PSRFITS or PSRARCHIVE (psrconv) and writes a new
  single-subint PSRFITS artifact.
- Multi-subband/batch: merge each subband's archive group with `archive_merge` using glob
  patterns in `archives` (e.g. "4532/*.ar", up to 10000 files) KEEPING sub-integrations;
  when RFI cleaning is requested, clean each subband in parallel with `rfi_scan` ->
  optional `rfi_zap` (bad subints/edges/tfzap) -> `rfi_clean` (time-aware clipping +
  TSUBINT averaging to nsub=1 + inverse-variance weights); do not tscrunch before
  cleaning; merge subbands with `archive_merge` append_frequency=true + const_phase=true
  (`psradd -R -const_phase`). When RFI cleaning is NOT requested, just tscrunch each
  subband merge to nsub=1 and merge across frequency — no cleaning steps.
- Sanity gates: flagged fraction > 50% is an error-level problem (band/receiver issue,
  not just RFI); 20-50% warning. Re-scan after zapping and compare S/N.

## 3. Profiles: standard, smoothing, measuring
- Standard profile for TOAs: `profile_standardize` (pam -T, tscrunch to one subint).
  Optionally `profile_smooth` first (sinc default or wavelet) to denoise.
- `profile_measure`: S/N, width, DM; `generate_plot=true` renders via psrplot PNG, or `plot_type="subbands"` for matplotlib subband profile + phase-frequency panels (combined grid or separate figures, PNG/PDF; `plot_archives` accepts paths/globs/directories, `plot_n_subbands` splits one archive's channels).
- S/N gates: >8 good; 4-8 low (try profile_optimize/pdmp, more data, lower RFI);
  <4 error. `profile_optimize` searches period/DM by maximizing S/N (read-only,
  returns corrections with errors).
- `archive_compare` gives the weighted reduced chi2 between two archives
  (e.g. archive vs standard); pre-scrunch flags p/f/t reconcile dimensions.

## 4. TOAs and timing
- Chain: ephemeris_export (par from psrcat) -> profile_standardize -> toa_extract
  (pat, algorithm default PGS; include_snr=true adds per-TOA S/N; min_snr filters)
  -> timing_fit (backend=pint recommended; weighting default 1/sigma^2) ->
  timing_diagnose.
- pat TOA algorithms: PGS (phase gradient, default), GIS, PIS, ZPS, SIS, FDM — pick a
  different algorithm if the default yields noisy TOAs or 0 TOAs.
- "pat: got 0 TOAs" means the standard profile does not match the archive (shape,
  alignment, or wrong file): rebuild the standard at the same nbin/nsub conventions.
- timing_fit outputs the post-fit par artifact (`par_artifact`), fit statistics
  (chi2/dof, RMS, WRMS) and parameters for both PINT and tempo2 (tempo2 parsing
  verified on 2026.09.1: -outpar/-residuals and the stdout parameter table). Use
  compare_timing_models to fit with both and compare parameters/residuals.
- timing_diagnose checks outliers (MAD), reduced chi2, JUMP parameters, DM info and
  residual distribution. Large reduced chi2 -> exclude outliers/JUMPs or add noise
  parameters, then refit. Uniform weighting changes the statistics (W_UNIFORM_WEIGHTING).

## 5. Polarization
- Prerequisites: full Stokes (npol>=4 or calibrated data); npol=2 archives give
  "incomplete polarization information" from psrmodel.
- Calibration chain: `calibrator_database` (optional summary) then
  `polarization_calibrate` with either `calibrators` (PolnCal/FluxCal scans) or `model`
  (pcm/pacv solution) — exactly one source. Model types: singleaxis (default), polar
  (-s), reception (-S). Matching criteria flags only relax pac's defaults.
- pac exits 0 even on per-file errors; the tool verifies the output file. A 'P' suffix
  means only polarization calibration matched (no flux calibrator); when
  flux_calibration=false this is expected and silent.
- `rotation_measure_fit` needs calibrated, tscrunched, dedispersed data; methods:
  brute force, rm_range search, refine, quadratic (Noutsos+2008); save_rm_archive
  writes the RM-corrected archive.
- `rvm_fit` fits the rotating vector model (psrmodel): alpha, beta or zeta, psi0, phi0,
  chi2. Use include/exclude/opm phase ranges to exclude orthogonal-mode regions.

## 6. Profile variability and single pulses
- `profile_pca`: PCA of sub-integration differences against a standard (needs multiple
  sub-integrations); products include difference/eigenvector archives and eigenvalue
  tables (one per phase bin).
- `profile_stability`: chunked running-mean study over per-sub-int archives
  (archive_split per_subint=1 first); n_profiles = n_archives - turns.
- `single_pulse_analyze`: psrspa histograms (flux/poldeg/...), find_max_amplitude in
  phase ranges, scatter_linear_pa, or find_pulses (giant-pulse search; exclusive of
  histogram modes).
- `dynamic_spectra`: psrflux per-pulse flux table (sub-int x channel ASCII).

## 7. Quality gates and common failures
- Low S/N -> profile_optimize (pdmp), longer integration, cleanup RFI (quality-first: rfi_scan -> rfi_clean while time axis intact), cuda for speed.
- High RFI fraction -> rfi_scan -> rfi_clean (plus rfi_zap only for bad subints/edges); re-check with quality_check.
- Single channel (nchan=1) -> re-fold with nchan=1024; single subint -> multiple
  integrations for timing/weights.
- DM mismatch between par and header > 1% -> refold at the par DM or edit the header.
- Signal processing errors: missing standard alignment (0 TOAs), npol<4 for polarization,
  no CAL info in archive (uncalibrated), psrstat chan loop resolves `snr`, `off:rms`,
  `off:rsd` but not `wt`.
- Every response carries a call-flow section (`**调用流程**` / `**Call flow**` in Chinese/English mode),
  a reproduction-commands section (`**复现命令**` / `**Reproduction commands**`) and a processing-flow
  section (`**处理流程**` / `**Processing flow**`); headings/labels follow server.language
  (auto/zh/en). Use the reproduction commands to reproduce any step manually.
"""

def list_resources(ctx: AppContext) -> list[Resource]:
    """Static entries plus artifacts from the current session."""
    items: list[Resource] = [
        Resource(
            uri="pulsar://environment",
            name="Environment and backend status",
            description="Backend availability, versions, workspace, and limits",
            mimeType=MIME_JSON,
        ),
        Resource(
            uri="pulsar://calls",
            name="Session call flow",
            description="Terminal-friendly flow of every tool call made in this session "
                        "(inputs -> tool -> outputs) plus the step-by-step processing chain; read after chaining tools to "
                        "review the pipeline as executed",
            mimeType=MIME_MD,
        ),
    ]
    for topic, text in _DOCS.items():
        items.append(Resource(
            uri=f"pulsar://docs/{topic}",
            name=f"Guide: {topic}",
            description=text.splitlines()[0].lstrip("# "),
            mimeType=MIME_MD,
        ))
    for ref in ctx.store.iter_index():
        items.append(Resource(
            uri=f"pulsar://artifact/{ref.artifact_id}",
            name=ref.path.rsplit("/", 1)[-1],
            description=f"{ref.kind.value} / {ref.format}",
            mimeType=MIME_PNG if ref.format == "png" else MIME_JSON,
        ))
    return items


async def read_resource(ctx: AppContext, uri: str) -> list[TextResourceContents | BlobResourceContents]:
    scheme, sep, rest = uri.partition("://")
    if scheme != "pulsar" or not sep:
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT, f"unsupported resource scheme: {scheme or uri}",
            hint="use pulsar://environment, pulsar://artifact/{id}, etc.",
        )
    parts = [p for p in rest.split("/") if p]

    if uri == "pulsar://environment":
        result = await run_environment(ctx, PulsarEnvironmentInput(), DEFAULT_PROGRESS)
        return [TextResourceContents(uri=uri, mimeType=MIME_JSON, text=result.model_dump_json(indent=2))]

    if uri == "pulsar://calls":
        lang = flow.resolve_language(getattr(ctx.cfg.server, "language", "auto"))
        md = flow.session_diagram(ctx.flow_log, lang=lang)
        steps = flow.steps_diagram(ctx.flow_log, lang=lang)
        if steps:
            heading = flow.get_text("steps_resource_heading", lang)
            md += f"\n\n## {heading}\n\n" + steps
        return [TextResourceContents(uri=uri, mimeType=MIME_MD, text=md)]

    if parts and parts[0] == "docs":
        topic = parts[1] if len(parts) > 1 else ""
        if topic not in _DOCS:
            raise not_found(f"unknown docs topic: {topic} (available: {', '.join(_DOCS)})")
        return [TextResourceContents(uri=uri, mimeType=MIME_MD, text=_DOCS[topic])]

    if parts and parts[0] == "catalog":
        if len(parts) != 2:
            raise PsrmcpError(ErrorCode.INVALID_INPUT, "usage: pulsar://catalog/{name}")
        res = await _get(ctx, CatalogGetInput(name=parts[1]), DEFAULT_PROGRESS)
        return [TextResourceContents(uri=uri, mimeType=MIME_JSON, text=res.record.model_dump_json(indent=2))]

    if parts and parts[0] == "ephemeris":
        if len(parts) != 2:
            raise PsrmcpError(ErrorCode.INVALID_INPUT, "usage: pulsar://ephemeris/{name}")
        res = await _export(
            ctx, EphemerisExportInput(pulsar=parts[1]), DEFAULT_PROGRESS
        )
        path = ctx.ws.root / res.artifact.path
        return [TextResourceContents(uri=uri, mimeType=MIME_TEXT, text=path.read_text(encoding="utf-8"))]

    if parts and parts[0] == "artifact":
        if len(parts) not in (2, 3):
            raise PsrmcpError(ErrorCode.INVALID_INPUT, "usage: pulsar://artifact/{id}[/{log|preview}]")
        ref = ctx.store.get(parts[1])
        if len(parts) == 2:
            return [TextResourceContents(uri=uri, mimeType=MIME_JSON, text=ref.model_dump_json(indent=2))]
        sub = parts[2]
        path = ctx.ws.root / ref.path
        if sub == "log":
            if ref.kind != "log":
                raise PsrmcpError(
                    ErrorCode.NOT_FOUND, f"artifact {ref.artifact_id} is not a log ({ref.kind.value})"
                )
            return [TextResourceContents(uri=uri, mimeType=MIME_TEXT, text=path.read_text(errors="replace"))]
        if sub == "preview":
            if ref.format != "png":
                # DESIGN 5.1: never base64 large binaries; only previews blob out.
                raise PsrmcpError(
                    ErrorCode.FORMAT_UNSUPPORTED,
                    f"artifact {ref.artifact_id} has no preview ({ref.format}); reference the artifact ID and process it with tools",
                )
            return [BlobResourceContents(
                uri=uri, mimeType=MIME_PNG,
                blob=base64.b64encode(path.read_bytes()).decode("ascii"),
            )]
        raise PsrmcpError(ErrorCode.INVALID_INPUT, f"unknown artifact sub-resource: {sub}")

    if parts and parts[0] == "job":
        if len(parts) != 2:
            raise PsrmcpError(ErrorCode.INVALID_INPUT, "usage: pulsar://job/{id}")
        return [TextResourceContents(
            uri=uri, mimeType=MIME_JSON, text=ctx.jobs.get(parts[1]).model_dump_json(indent=2),
        )]

    raise not_found(f"unknown resource: {uri}")


def docs_topics() -> list[str]:
    return sorted(_DOCS)


# ---------------------------------------------------------------------------
# generated doc: every dedisperse option that is reachable through `advanced`
# ---------------------------------------------------------------------------

def _option_type(annotation: Any) -> str:
    """Short human-readable type for one dspsr option."""
    import types
    import typing

    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType) and args:  # Optional / X | None
        inner = [a for a in args if a is not type(None)]
        return _option_type(inner[0]) if len(inner) == 1 else str(annotation)
    if origin is typing.Literal:
        return "one of " + "|".join(str(a) for a in args)
    if origin is not None:
        name = getattr(origin, "__name__", str(origin)).lower()
        return f"{name}[{', '.join(_option_type(a) for a in args)}]".replace("[]", "")
    return getattr(annotation, "__name__", str(annotation))


def dspsr_options_doc() -> str:
    """Markdown reference of all non-core dspsr options (generated from the
    validation model, so it cannot drift from the code)."""
    from .models.inputs import DEDISPERSE_TOP_LEVEL, DedisperseInput

    lines = [
        "# dspsr options for `dedisperse` → `advanced`",
        "",
        "Pass any option below by its parameter name inside `advanced`, e.g.",
        '`dedisperse(input="x.dada", ephemeris="J0437-4715", nchan=1024, '
        'advanced={"single_pulse": true, "nsubint": 4})`. Values are validated: a '
        "misspelled name is answered with the closest valid names. The core options "
        "(`input`, `ephemeris`, `dm_override`, `nchan`, `nbin`, `cuda`, `threads`, "
        "`output_format`) go at the top level, not in `advanced`.",
        "",
    ]
    for name, info in DedisperseInput.model_fields.items():
        if name in DEDISPERSE_TOP_LEVEL or name == "advanced":
            continue
        default = "" if info.is_required() else f"; default `{info.default!r}`"
        lines.append(f"- `{name}` ({_option_type(info.annotation)}{default}): {info.description}")
    return "\n".join(lines) + "\n"


_DOCS["dspsr_options"] = dspsr_options_doc()
