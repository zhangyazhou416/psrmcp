"""MCP prompts (DESIGN.md 5.2): workflow guides, never hardcoded CLI commands."""

from __future__ import annotations

from dataclasses import dataclass

from .errors import invalid_input, not_found

from mcp.types import Prompt, PromptArgument, PromptMessage, TextContent


@dataclass(frozen=True)
class PromptDef:
    description: str
    arguments: tuple[tuple[str, str, bool], ...]  # (name, description, required)
    template: str  # .format(**kwargs) applied to user-supplied values


_DEFS: dict[str, PromptDef] = {
    "reduce_observation": PromptDef(
        description="Guide through a single-observation reduction: inspect -> dedisperse -> RFI -> standard profile -> measure",
        arguments=(
            ("archive", "Path or artifact ID of the input archive", True),
            ("pulsar_name", "Pulsar name (J name), used to fetch catalog parameters", False),
            ("dm", "Known dispersion measure in pc cm^-3; inferred from data header/catalog if omitted", False),
            ("rfi_policy", "RFI policy: conservative|aggressive|skip, default conservative", False),
        ),
        template=(
            "Please perform a full pulsar reduction on the observation {archive}.\n"
            "{pulsar_name_line}{dm_line}"
            "RFI policy: {rfi_policy}.\n\n"
            "Requirements:\n"
            "1. Start with plan_processing (goal=reduce) on the input to obtain a validated workflow_run step plan; execute it with workflow_run. Consult pulsar://docs/handbook when in doubt.\n"
            "2. Confirm backend availability and data metadata; before dedispersing confirm the DM source (header / catalog / user-supplied); ask when unsure.\n"
            "3. For RFI use the quality-first recommended workflow: preserve the time/sub-integration axis (never tscrunch before cleaning); rfi_scan (method=psrchive_median, threshold_sigma=3, scan_subints=true) -> rfi_clean on the same archive with zero_channels from suggested_mask.channels, threshold_sigma=3, weighting=inverse_variance -> rfi_zap only for flagged bad subints/edges or nsub=1 archives. Record the mask and compare before/after S/N.\n"
            "4. After the run call quality_check on the cleaned archive and act on its recommendations (e.g. low S/N -> profile_optimize/pdmp).\n"
            "5. Reference all products by artifact ID; report the key numbers from structured results at each step; never invent unmeasured values."
        ),
    ),
    "timing_analysis": PromptDef(
        description="Guide through par+tim timing fits, residual checks, and parameter interpretation",
        arguments=(
            ("par", "Path or artifact ID of the initial .par file", True),
            ("tim", "Path or artifact ID of the TOA .tim file", True),
            ("backend", "Fit backend: pint (default) or tempo2", False),
        ),
        template=(
            "Please run a timing analysis on par={par} and tim={tim} (backend: {backend}).\n\n"
            "Requirements:\n"
            "1. Check inputs with quality_check (par/tim) first, then fit with timing_fit; report n_toas, chi2/dof, RMS/WRMS, and the fitted parameters with uncertainties.\n"
            "2. Run timing_diagnose: outliers, JUMPs, DM information, residual distribution; watch for anomalous reduced chi2; consult pulsar://docs/handbook.\n"
            "3. Clean the data following the diagnostics recommendations and refit, comparing RMS before and after.\n"
            "4. When interpreting parameters, give physical reasoning (spin/proper motion/binary) and note which parameters are held fixed without fitting.\n"
            "5. Reference all intermediate products (par/residuals/plot) by artifact ID."
        ),
    ),
    "diagnose_rfi": PromptDef(
        description="Guide through bad-channel analysis and zap strategy selection",
        arguments=(("archive", "Path or artifact ID of the archive to analyze", True),),
        template=(
            "Please analyze the radio-frequency interference in {archive}.\n\n"
            "Requirements:\n"
            "1. Run rfi_scan first (method=psrchive_median, threshold_sigma=3, scan_subints=true, generate_plot=true); report the bad-channel fraction, suggested mask and bad subints.\n"
            "2. Follow the quality-first recommended RFI workflow: keep the time axis intact (never tscrunch before cleaning) and use rfi_clean on the same archive with zero_channels from suggested_mask.channels, threshold_sigma=3, weighting=inverse_variance; use rfi_zap only for flagged bad subints (subints=subint_scan.bad_subints or tfzap), narrow-band/edge masks, or an nsub=1 archive where time-aware cleaning is impossible.\n"
            "3. Discuss astronomical plausibility: broadband bursts, persistent narrowband signals, on-pulse vs off-pulse differences; explain the chosen threshold and why.\n"
            "4. Compare before/after S/N and width (profile_measure generate_plot=true on the uncleaned baseline and cleaned archive) and run quality_check; honestly report where the statistics are limiting."
        ),
    ),
    "catalog_to_ephemeris": PromptDef(
        description="Fetch parameters from the catalog and export a .par file",
        arguments=(
            ("name", "Pulsar name", True),
            ("format", "par format: tempo1 (default) or tempo2", False),
        ),
        template=(
            "Please export a {format} ephemeris file for pulsar {name}.\n\n"
            "Requirements:\n"
            "1. Query the catalog for parameters and report key values (RA/Dec/DM/period).\n"
            "2. Export the .par and check the parameters it contains; if binary parameters are missing, advise on handling the W_BINARY_PARAMS_INCOMPLETE warning.\n"
            "3. State which downstream processing the par suits (dedispersion/timing) and its limitations (no proper motion, etc.)."
        ),
    ),
    "expert_workflow": PromptDef(
        description="Plan, run and verify a complex processing task (plan_processing -> workflow_run -> quality_check)",
        arguments=(
            ("goal", "Processing goal: fold|reduce|timing|polarization|single_pulse|stability|rfi_clean", True),
            ("input", "Input data file or artifact ID", True),
            ("pulsar_name", "Pulsar name (optional; inferred when omitted)", False),
        ),
        template=(
            "Please execute a complex pulsar processing task: goal={goal}, input={input}.\n"
            "{pulsar_name_line}\n"
            "Requirements:\n"
            "1. Call plan_processing with the goal and input (and pulsar_name if given); present the returned step plan, rationale, key assumptions, inputs/outputs and planned tool/command steps.\n"
            "2. STOP and ask the user to confirm or modify the plan. Do NOT call workflow_run or any state-changing/long processing tool until the user explicitly confirms (e.g. '确认', '开始', '执行', 'ok', 'go'). If the plan's required inputs are missing, ask for them first; if the user modifies the plan, show the updated plan and ask again.\n"
            "3. After confirmation, execute the plan in VISIBLE stages with workflow_run: before each stage/output write a short status line (stage/step number, what will run, how many items, expected output); after each response summarize what was done, key artifact IDs and what is next. Parallelize independent items with foreach + parallel=true + max_concurrency (and optional per-item `steps` sub-workflows); never hide the whole plan inside one silent long workflow. If a job_id is returned, explain what is running and poll job_get with wait_s=30 while reporting updates. The server writes ./processed/ in the directory where Claude was launched (PWD/CLAUDE_PROJECT_DIR, else server cwd) (summary.md, structure.md, steps/, scripts/ key processing Python scripts, artifacts/, reproduction.sh); point the user there.\n"
            "4. If the request concerns RFI (消干扰/消除RFI/clean RFI), follow the quality-first RFI order from pulsar://docs/rfi: preserve the time/sub-integration axis (never tscrunch before cleaning), rfi_scan -> rfi_clean on the same archive (zero_channels from scan.suggested_mask.channels, threshold_sigma=3, weighting=inverse_variance) -> rfi_zap only for flagged bad subints/edges or nsub=1 archives; for multi-subband, per-subband time merge keeping subints -> parallel scan/clean -> cross-subband frequency merge (append_frequency=true + const_phase=true). Put this recommended order in the plan even if the user wording suggests compressing time first, and explain why.\n"
            "5. Call quality_check on the final archive (and standard_profile/par/tim when available); act on error-level issues and explain warning-level ones.\n"
            "6. Report artifacts by ID, the final summary, the reproduction commands, the validation checks that passed or failed, and point to the process directory summary.md (default ./processed/summary.md with structure.md, steps/, scripts/, artifacts/ and reproduction.sh). Consult pulsar://docs/handbook for parameter choices."
        ),
    ),
    "compare_timing_models": PromptDef(
        description="Fit the same par+tim with PINT and tempo2 separately and compare the results",
        arguments=(
            ("par", "Timing model .par", True),
            ("tim", "TOA .tim", True),
        ),
        template=(
            "Please fit par={par} and tim={tim} with both PINT and tempo2, and compare the results.\n\n"
            "Requirements:\n"
            "1. Call compare_timing_models with par and tim; report per-backend fit statistics (reduced chi2, RMS, WRMS) from `pint` and `tempo2`.\n"
            "2. Comparison table: the common parameters and their differences (PINT - tempo2), plus the residual RMS/WRMS differences.\n"
            "3. Discuss the sources of differences (time ephemerides, solar-system ephemeris, weighting) and recommend a backend with reasons."
        ),
    ),
}


def list_prompts() -> list[Prompt]:
    return [
        Prompt(
            name=name,
            description=d.description,
            arguments=[
                PromptArgument(name=n, description=desc, required=req)
                for n, desc, req in d.arguments
            ],
        )
        for name, d in _DEFS.items()
    ]


def get_prompt(name: str, arguments: dict[str, str] | None) -> list[PromptMessage]:
    d = _DEFS.get(name)
    if d is None:
        raise not_found(f"unknown prompt: {name} (available: {', '.join(sorted(_DEFS))})")
    supplied = arguments or {}
    kwargs: dict[str, str] = {}
    for arg_name, _desc, required in d.arguments:
        val = str(supplied.get(arg_name, "")).strip()
        if not val:
            if required:
                raise invalid_input(f"prompt {name} missing required argument: {arg_name}")
            kwargs[arg_name] = "(not provided)"
        else:
            kwargs[arg_name] = val
    # Optional-context lines (only templates that mention them use these);
    # absent arguments must yield an empty line, not a KeyError.
    pname = kwargs.get("pulsar_name")
    kwargs["pulsar_name_line"] = (
        "" if not pname or pname == "(not provided)" else f"Pulsar: {pname}.\n"
    )
    dm = kwargs.get("dm")
    kwargs["dm_line"] = (
        "" if not dm or dm == "(not provided)" else f"DM: {dm} pc cm^-3.\n"
    )
    text = d.template.format(**kwargs)
    return [PromptMessage(role="user", content=TextContent(type="text", text=text))]


__all__ = ["list_prompts", "get_prompt"]
