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
        description="Reduce one observation: plan it with plan_processing(goal=reduce), confirm, run it",
        arguments=(
            ("archive", "Path or artifact ID of the input archive", True),
            ("pulsar_name", "Pulsar name (J name), used to fetch catalog parameters", False),
            ("dm", "Known dispersion measure in pc cm^-3; inferred from data header/catalog if omitted", False),
            ("rfi_policy", "RFI policy: conservative|aggressive|skip, default conservative", False),
        ),
        template=(
            "Reduce {archive}.\n{pulsar_name_line}{dm_line}RFI policy: {rfi_policy}.\n"
            "Call plan_processing with goal='reduce' and the inputs above (set "
            "features.rfi_clean=false only for rfi_policy=skip), show plan_text, wait for the "
            "user's confirmation, then run workflow_run(plan_id=...) and quality_check."
        ),
    ),
    "timing_analysis": PromptDef(
        description="Fit par+tim with timing_fit, diagnose residuals, interpret the parameters",
        arguments=(
            ("par", "Path or artifact ID of the initial .par file", True),
            ("tim", "Path or artifact ID of the TOA .tim file", True),
            ("backend", "Fit backend: pint (default) or tempo2", False),
        ),
        template=(
            "Run a timing analysis on par={par} and tim={tim} (backend: {backend}).\n"
            "Fit with timing_fit, run timing_diagnose, refit if the diagnostics call for it, "
            "and report n_toas, chi2/dof, RMS/WRMS and the fitted parameters with uncertainties."
        ),
    ),
    "diagnose_rfi": PromptDef(
        description="Diagnose RFI in an archive and clean it (rfi_scan -> rfi_clean via plan_processing)",
        arguments=(("archive", "Path or artifact ID of the archive to analyze", True),),
        template=(
            "Diagnose the radio-frequency interference in {archive}.\n"
            "Call plan_processing with goal='rfi_clean' and input={archive}, show plan_text, "
            "wait for the user's confirmation, then run workflow_run(plan_id=...); report the "
            "bad-channel fraction, the mask and the before/after S/N and width."
        ),
    ),
    "catalog_to_ephemeris": PromptDef(
        description="Fetch parameters from the catalog and export a .par file",
        arguments=(
            ("name", "Pulsar name", True),
            ("format", "par format: tempo1 (default) or tempo2", False),
        ),
        template=(
            "Export a {format} ephemeris for pulsar {name}.\n"
            "Look the pulsar up with catalog_get and export it with ephemeris_export; report "
            "the key parameters and any warnings."
        ),
    ),
    "expert_workflow": PromptDef(
        description="Plan, run and verify a processing task (plan_processing -> confirm -> run_plan/workflow_run -> quality_check)",
        arguments=(
            ("goal", "Processing goal: fold|reduce|timing|polarization|single_pulse|stability|rfi_clean", True),
            ("input", "Input data file or artifact ID", True),
            ("pulsar_name", "Pulsar name (optional; inferred when omitted)", False),
        ),
        template=(
            "Execute a processing task: goal={goal}, input={input}.\n{pulsar_name_line}"
            "Call plan_processing with that goal and input, show plan_text, wait for the user's "
            "confirmation, then execute the plan (workflow_run(plan_id=...) or run_plan(plan_id=...)) "
            "and finish with quality_check on the final archive."
        ),
    ),
    "compare_timing_models": PromptDef(
        description="Fit the same par+tim with PINT and tempo2 separately and compare the results",
        arguments=(
            ("par", "Timing model .par", True),
            ("tim", "TOA .tim", True),
        ),
        template=(
            "Fit par={par} and tim={tim} with both PINT and tempo2 and compare the results.\n"
            "Call compare_timing_models and report per-backend fit statistics (reduced chi2, "
            "RMS, WRMS), the parameter differences and a recommendation with reasons."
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
