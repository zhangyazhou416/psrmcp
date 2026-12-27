"""Expert decision layer (TOOLS.md 5.38/5.39): plan_processing and quality_check.

plan_processing turns a processing goal + actual input data into an executable
workflow_run step list (artifact placeholders included), with per-step
rationale and validation checkpoints. quality_check measures an archive's
quality (S/N, dimensions, RFI outlier fraction, DM consistency, TOA count) and
returns concrete next-step recommendations. Both are read-only.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from .. import flow
from ..errors import ErrorCode, PsrmcpError
from ..intent import direct_tool_for, match_request
from ..models.common import WarningInfo
from ..models.inputs import (
    ArchiveInspectInput,
    PlanProcessingInput,
    QualityCheckInput,
)
from ..models.results import (
    PlanProcessingResult,
    PlanStep,
    QualityCheckResult,
    QualityIssue,
)
from ._common import AppContext
from ._plot_common import commit_plot
from .archive import _inspect as _inspect_step
from .registry import ToolRegistry, ToolSpec

_NAME_RE = re.compile(r"((?:J|B)\d{4,5}[+-]\d{2,4})", re.IGNORECASE)
_DM_LINE = re.compile(r"^DM\s+([0-9.eE+-]+)", re.MULTILINE | re.IGNORECASE)


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="plan_processing",
        description="Expert planner + fuzzy intent matcher (read-only; runs no processing). "
                    "ONE call is enough to answer 'what's the plan / 怎么处理 / 方案': it "
                    "inspects the data itself and returns `plan_text` — a ready-to-present "
                    "numbered plan (key arguments, inputs, assumptions, checks, confirm prompt) "
                    "in the server language. Show `plan_text` directly and ask for confirmation; "
                    "do not call data_find/archive_inspect first. Pass goal (auto|fold|reduce|timing|"
                    "polarization|single_pulse|stability|rfi_scan|rfi_clean|search_mode) and `features` "
                    "explicitly when the request is clear (most reliable); use goal='auto' with "
                    "request=<verbatim wording> only when unsure (keyword fallback). Given the "
                    "input data and optionally `request`, it "
                    "fuzzy-matches vague Chinese/English requests (synonyms, negation, compound "
                    "goals) and returns intent + a ready-to-run workflow_run plan (steps with "
                    "${id.path} placeholders and a plan_id you can pass straight to "
                    "workflow_run(plan_id=...)) with rationale, validation and suggestions. "
                    "Directory inputs produce a parallel per-subband plan. RFI goals use the "
                    "quality-first order (preserve the time axis; rfi_scan -> rfi_clean, "
                    "zero_channels from scan, inverse-variance weights; rfi_zap only for bad "
                    "subints/narrow masks). PLAN-FIRST: on complex/multi-step/batch requests "
                    "present this plan to the user and wait for explicit confirmation before "
                    "workflow_run or any state-changing tool; if intent.ambiguous, ask a short "
                    "clarifying question first.",
        input_model=PlanProcessingInput,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_plan,
    ))
    reg.add(ToolSpec(
        name="quality_check",
        description="Assess processing quality of an archive (and optional standard profile / par / "
                    "tim): measures S/N, dimensions (nchan/npol/nsubint), RFI outlier fraction, "
                    "standard-profile chi^2, DM consistency against a par, and parseable TOA count. "
                    "Returns metrics, info/warning/error issues and concrete next-step "
                    "recommendations. Read-only; creates no artifacts.",
        input_model=QualityCheckInput,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_quality,
    ))


# ---------------------------------------------------------------------------
# plan_processing
# ---------------------------------------------------------------------------

def _infer_pulsar_name(*texts: str) -> str | None:
    for text in texts:
        m = _NAME_RE.search(text or "")
        if m:
            return m.group(1).upper()
    return None


def _looks_like_par_ref(value: str | None) -> bool:
    if not value:
        return False
    return value.startswith("art_") or value.endswith(".par") or "/" in value


def _resolve_directory(ctx: AppContext, reference: str,
                       root: str | None = None) -> tuple[Path, str] | None:
    """Resolve a directory reference under the configured read roots.
    Returns (resolved_dir, path_relative_to_root) or None when the reference
    is not an existing directory (e.g. it is a file/artifact)."""
    if not reference or reference.startswith("art_"):
        return None
    candidate = Path(reference)
    if ".." in candidate.parts:
        return None
    read_roots = [r.expanduser().resolve() for r in ctx.cfg.data.read_roots]
    if candidate.is_absolute():
        if not ctx.cfg.data.allow_absolute_paths:
            return None
        resolved = candidate.resolve()
        for base in read_roots:
            if resolved.is_relative_to(base) and resolved.is_dir():
                return resolved, resolved.relative_to(base).as_posix()
        return None
    if root is not None:
        read_roots = [r for r in read_roots if r.name == root or str(r) == root]
    matches: list[tuple[Path, Path]] = []
    for base in read_roots:
        resolved = (base / candidate).resolve()
        if resolved.is_relative_to(base) and resolved.is_dir():
            matches.append((base, resolved))
    if len(matches) != 1:
        return None
    base, resolved = matches[0]
    return resolved, resolved.relative_to(base).as_posix()


def _plan_multi_subband(_ctx: AppContext, inp: PlanProcessingInput, goal: str,
                        intent: dict[str, Any], dir_info: tuple[Path, str],
                        rfi_refused: bool = False) -> PlanProcessingResult:
    """Concrete parallel workflow for a directory of subband subdirectories:
    per-subband time merge (keeping subints) -> quality-first rfi_scan/rfi_clean
    -> frequency merge of cleaned subbands (rfi_clean already gives nsub=1) and
    an uncleaned time-compressed baseline for before/after comparison."""
    dir_path, rel_dir = dir_info
    warnings: list[WarningInfo] = []

    def has_archives(p: Path) -> bool:
        return any(p.glob("*.ar")) or any(p.glob("*.fits"))

    subdirs = sorted(p for p in dir_path.iterdir() if p.is_dir() and has_archives(p))
    if not subdirs:
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT,
            f"directory contains no subband subdirectories with .ar/.fits archives: {inp.input}",
            hint="point input at a directory of subband folders (e.g. J0332+5434) "
                 "or at a single archive file",
        )
    first = subdirs[0]
    ext = ".ar" if any(first.glob("*.ar")) else ".fits"
    counts = {p.name: sum(1 for _ in p.glob(f"*{ext}")) for p in subdirs}
    total_files = sum(counts.values())
    subband_names = [p.name for p in subdirs]
    base_name = re.sub(r"[^A-Za-z0-9+._-]+", "_", dir_path.name).strip("._-") or "subbands"
    base_name = base_name[:64]
    root_kw = {"root": inp.root} if inp.root else {}
    source_name = inp.pulsar_name or _infer_pulsar_name(dir_path.name, inp.input)

    summary: dict[str, Any] = {
        "input": inp.input,
        "format": "subband_directory",
        "folded": True,
        "directory": rel_dir,
        "n_subbands": len(subdirs),
        "subbands": subband_names[:64],
        "archives_per_subband": counts if len(counts) <= 32 else {
            "min": min(counts.values()), "max": max(counts.values()), "total": total_files},
        "n_archives": total_files,
    }
    if source_name:
        summary["source_name"] = source_name

    steps: list[PlanStep] = []
    rationale: list[str] = []
    validation: list[str] = []
    suggestions: list[str] = []

    def add(step: PlanStep, why: str) -> None:
        steps.append(step)
        rationale.append(why)

    items_json = json.dumps(subband_names, ensure_ascii=False)
    add(PlanStep(
        id="merges", foreach=items_json, item_var="subband",
        parallel=True, max_concurrency=4,
        steps=[{
            "id": "merge", "tool": "archive_merge",
            "args": {
                "archives": [f"{rel_dir}/${{subband}}/*{ext}"],
                "output_name": f"{base_name}_${{subband}}_raw",
                **root_kw,
            },
        }],
    ), "Step 1 (parallel per subband): archive_merge time files with globs while KEEPING "
       "all sub-integrations; never tscrunch/time-compress before RFI cleaning")

    if goal == "rfi_scan":
        add(PlanStep(
            id="scans", foreach="${merges[*].artifact.artifact_id}", item_var="raw",
            parallel=True, max_concurrency=4,
            steps=[{
                "id": "scan", "tool": "rfi_scan",
                "args": {
                    "archive": "${raw}", "method": "psrchive_median",
                    "threshold_sigma": 3.0, "scan_subints": True,
                    "generate_plot": True,
                },
            }],
        ), "Step 2 (parallel per subband): read-only rfi_scan with per-channel and per-subint "
           "statistics; review suggested_mask and bad_subints before any cleaning")
        validation.append("each scan reports suggested_mask.channels and subint_scan.bad_subints")
        suggestions.append("If cleaning is desired, rerun plan_processing(goal='rfi_clean', "
                           "input=...) for the quality-first rfi_scan -> rfi_clean plan")
        suggestions.append("Clean at the time-resolved stage; never tscrunch before cleaning")
        return PlanProcessingResult(
            goal=goal, input_summary=summary, steps=steps, rationale=rationale,
            validation=validation, suggestions=suggestions, intent=intent, warnings=warnings)

    wants_rfi = (goal == "rfi_clean"
                 or bool(intent.get("features", {}).get("rfi_clean"))
                 or bool(intent.get("features", {}).get("rfi_scan"))
                 or (goal == "reduce" and intent.get("auto_matched") is not True)) \
        and not (rfi_refused and goal != "rfi_clean")
    if not wants_rfi:
        # Plain merge + time accumulation; NO RFI steps unless the user asks.
        # Extend the per-subband foreach with a tscrunch substep so the subband
        # name stays available for output naming and unequal sub-int counts
        # across subbands cannot break the frequency merge.
        merges_step = steps[0]
        merges_step.steps.append({
            "id": "tsub", "tool": "archive_transform",
            "args": {"archive": "${merge.artifact.artifact_id}", "tscrunch_to": 1,
                     "output_name": f"{base_name}_${{subband}}_tacc"},
        })
        rationale.append("Step 1b (parallel per subband): time-accumulate each subband merge "
                         "to nsub=1 (archive_transform tscrunch_to=1; robust to unequal "
                         "sub-int counts across subbands)")
        add(PlanStep(
            id="final", tool="archive_merge",
            args={
                "archives": "${merges[*].artifact.artifact_id}",
                "append_frequency": True, "const_phase": True,
                "output_name": f"{base_name}_final_tacc",
                **root_kw,
            },
        ), "Step 2: merge the time-accumulated subbands across frequency "
           "(psradd -R -const_phase) -> final nsub=1 multi-channel product")
        add(PlanStep(
            id="quality", tool="quality_check",
            args={"archive": "${final.artifact.artifact_id}"},
        ), "Step 3: verify quality (S/N, dimensions, recommendations)")
        if intent.get("features", {}).get("per_channel"):
            add(PlanStep(
                id="channels", tool="archive_split",
                args={"archive": "${final.artifact.artifact_id}", "per_channel": 1,
                      "output_name": f"{base_name}_channel"},
            ), "Step 4b: split the final product per frequency channel")
            warnings.append(WarningInfo(
                code="W_PLAN_PER_CHANNEL_SPLIT",
                message="per-channel products mean one archive per frequency channel (many "
                        "files); if you only need the per-subband archives, drop the "
                        "channels step",
                severity="warning",
            ))
        if intent.get("features", {}).get("comparison"):
            suggestions.append("A before/after comparison needs an RFI-cleaning step to compare "
                               "against; no cleaning was requested, so no comparison products "
                               "are planned — add 消干扰/clean-RFI wording or goal='rfi_clean' "
                               "to get cleaning plus before/after plots")
        validation.append("each subband tscrunch output has one sub-integration; "
                          "final.artifact has nchan = sum of subband channels and nsub=1")
        suggestions.append("No RFI cleaning was requested: merge + time accumulation only. To "
                           "add quality-first cleaning (rfi_scan -> rfi_clean per subband while "
                           "the time axis is intact, with before/after comparison) say 消干扰 "
                           "or pass goal='rfi_clean'")
        suggestions.append("Use psrmcp tools only for execution (no ad-hoc shell/Python)")
        if intent.get("features", {}).get("per_channel"):
            suggestions.append("Confirm '每个通道' means the individual frequency channels or "
                               "the per-subband archives before running archive_split "
                               "per_channel=1")
        return PlanProcessingResult(
            goal=goal, input_summary=summary, steps=steps, rationale=rationale,
            validation=validation, suggestions=suggestions, intent=intent, warnings=warnings)

    add(PlanStep(
        id="cleaned", foreach="${merges[*].artifact.artifact_id}", item_var="raw",
        parallel=True, max_concurrency=4,
        steps=[
            {
                "id": "scan", "tool": "rfi_scan",
                "args": {
                    "archive": "${raw}", "method": "psrchive_median",
                    "threshold_sigma": 3.0, "scan_subints": True,
                    "generate_plot": False,
                },
            },
            {
                "id": "clean", "tool": "rfi_clean",
                "args": {
                    "archive": "${raw}",
                    "zero_channels": "${scan.suggested_mask.channels}",
                    "threshold_sigma": 3.0,
                    "weighting": "inverse_variance",
                },
            },
        ],
    ), "Step 2 (parallel per subband, quality-first RFI): rfi_scan on the time-resolved "
       "archive then rfi_clean (zero_channels from scan.suggested_mask.channels; "
       "inverse_variance weights). Clips time-domain outliers across sub-integrations and "
       "outputs one sub-integration per subband; add rfi_zap(subints=...bad_subints) before "
       "cleaning only when the scan reports bad subints")

    add(PlanStep(
        id="final", tool="archive_merge",
        args={
            "archives": "${cleaned[*].artifact.artifact_id}",
            "append_frequency": True, "const_phase": True,
            "output_name": f"{base_name}_final_clean",
            **root_kw,
        },
    ), "Step 3: merge cleaned subbands across frequency (psradd -R -const_phase) -> final "
       "nsub=1 multi-channel time-accumulated product")

    add(PlanStep(
        id="baseline", foreach="${merges[*].artifact.artifact_id}", item_var="raw",
        parallel=True, max_concurrency=4,
        steps=[{
            "id": "tscrunch", "tool": "archive_transform",
            "args": {"archive": "${raw}", "tscrunch_to": 1,
                     "output_name": f"{base_name}_before_rfi"},
        }],
    ), "Step 4 (for comparison): time-compress the UNCLEANED per-subband merges to nsub=1")

    add(PlanStep(
        id="before", tool="archive_merge",
        args={
            "archives": "${baseline[*].artifact.artifact_id}",
            "append_frequency": True, "const_phase": True,
            "output_name": f"{base_name}_before_rfi_combined",
            **root_kw,
        },
    ), "Step 5: merge uncleaned baseline subbands across frequency (same shape as final)")

    add(PlanStep(
        id="measure_before", tool="profile_measure",
        args={"archive": "${before.artifact.artifact_id}", "metrics": ["snr", "width"],
              "generate_plot": True, "plot_type": "profile"},
    ), "Step 6: measure before-RFI profile S/N+width and render its profile PNG")
    add(PlanStep(
        id="measure_clean", tool="profile_measure",
        args={"archive": "${final.artifact.artifact_id}", "metrics": ["snr", "width"],
              "generate_plot": True, "plot_type": "profile"},
    ), "Step 7: measure cleaned final profile S/N+width and render its profile PNG")
    add(PlanStep(
        id="mask_scan", tool="rfi_scan",
        args={"archive": "${before.artifact.artifact_id}", "method": "psrchive_median",
              "threshold_sigma": 3.0, "scan_subints": False, "generate_plot": True},
    ), "Step 8: render RFI channel-mask plot for the before/after comparison")
    add(PlanStep(
        id="quality", tool="quality_check",
        args={"archive": "${final.artifact.artifact_id}"},
    ), "Step 9: verify quality (S/N, dimensions, RFI fraction, recommendations)")

    if intent.get("features", {}).get("per_channel"):
        add(PlanStep(
            id="channels", tool="archive_split",
            args={"archive": "${final.artifact.artifact_id}", "per_channel": 1,
                  "output_name": f"{base_name}_clean_channel"},
        ), "Step 10: split the cleaned final archive into per-channel products")
        add(PlanStep(
            id="before_channels", tool="archive_split",
            args={"archive": "${before.artifact.artifact_id}", "per_channel": 1,
                  "output_name": f"{base_name}_before_channel"},
        ), "Step 11: split the uncleaned baseline per channel for cleaned-vs-before comparison")
        warnings.append(WarningInfo(
            code="W_PLAN_PER_CHANNEL_SPLIT",
            message="per-channel products mean one archive per frequency channel (e.g. "
                    "3328 files); if you only need the 26 per-subband cleaned archives, "
                    "drop the channels/before_channels steps",
            severity="warning",
        ))

    validation.append("merges -> cleaned: each per-subband rfi_clean output has one sub-integration "
                      "(time-accumulated) and inverse-variance weights; inputs untouched")
    validation.append("final.artifact has nchan = sum of subband channels (e.g. 26*128=3328), "
                      "nsub=1, and same dimensions/before archive as baseline")
    validation.append("measure_clean.metrics.snr >= measure_before.metrics.snr (or documented "
                      "reason); quality.issues has no error-level problems")
    suggestions.append("Quality-first RFI is built in: rfi_scan -> rfi_clean per subband with the "
                       "time/sub-integration axis intact; never tscrunch before cleaning. "
                       "If a subband's scan reports bad_subints, add rfi_zap(subints=[...]) or "
                       "mask.auto.method=tfzap before rfi_clean")
    suggestions.append("Parallel foreach default max_concurrency=4 (lower it if disk/memory is "
                       "tight; 351-file merges are I/O heavy)")
    suggestions.append("The cleansed result is the time-accumulated multi-channel product; "
                       "per-subband cleaned archives are intermediate artifacts of the cleaned step")
    suggestions.append("Use psrmcp tools only for execution (no ad-hoc shell/Python); inspect the "
                       "before/after profile plots and RFI mask plot from profile_measure/rfi_scan")
    if intent.get("features", {}).get("per_channel"):
        suggestions.append("Confirm '每个通道' means the 3328 individual frequency channels or the "
                           "26 subband cleaned products before running archive_split per_channel=1")

    return PlanProcessingResult(
        goal=goal, input_summary=summary, steps=steps, rationale=rationale,
        validation=validation, suggestions=suggestions, intent=intent, warnings=warnings)


# file references in free text: names, globs and relative paths keep their
# directory part (a bare "*.ar" could match a different set of files)
_FILE_TOKEN_RE = re.compile(
    r"/?(?:[A-Za-z0-9_.+*-]+/)*[A-Za-z0-9_.+*-]+\.(?:ar|fits|sf|dada|fil)(?![A-Za-z0-9_/])",
    re.IGNORECASE)


def _direct_call(tool: str, inp: PlanProcessingInput, root_kw: dict[str, Any]
                 ) -> tuple[dict[str, Any], list[str]]:
    """Exact arguments for a single-tool request, derived from the wording."""
    args: dict[str, Any] = {}
    notes: list[str] = []
    text = inp.request or ""
    low = text.lower()
    low_nf = _FILE_TOKEN_RE.sub("", text).lower()  # wording without file names
    if tool == "archive_merge":
        archives = [inp.input]
        base = re.sub(r"[^A-Za-z0-9_.+*-]+$", "", inp.input.rsplit("/", 1)[-1]).lower() or inp.input
        for tok in _FILE_TOKEN_RE.findall(text):
            same = tok.lower() == base or tok.lower() == inp.input.lower() or tok in archives
            if not same:
                archives.append(tok)
        args = {"archives": archives, **root_kw}
        notes.append(
            "the other archive names were taken from the request wording" if len(archives) > 1
            else "only the input file is known: add the other archives or a glob "
                 "(e.g. '4532/*.ar') to `archives`")
        notes.append("default merges in time keeping sub-integrations; append_frequency=true + "
                     "const_phase=true merges subbands across frequency")
    elif tool == "archive_convert":
        if any(k in low_nf for k in ("ascii", "txt", "text")):
            fmt = "ascii"
        elif any(k in low_nf for k in ("timer", "psrarchive", ".ar")):
            fmt = "psrarchive"
        else:
            fmt = "psrfits"
        args = {"archive": inp.input, "output_format": fmt, **root_kw}
        notes.append(f"output_format={fmt} inferred from the wording "
                     "(psrfits is recommended for downstream processing)")
    else:  # archive_split
        if any(k in low for k in ("subint", "子积分", "时间上拆", "每段")):
            args = {"archive": inp.input, "per_subint": 1, **root_kw}
        else:
            args = {"archive": inp.input, "per_channel": 1, **root_kw}
            if not any(k in low for k in ("chan", "通道", "频点")):
                notes.append("the wording does not say how to split: per_channel=1 assumed; "
                             "use per_subint=1 to split by sub-integration instead")
        notes.append("splitting into single channels/subints produces many files; use a larger "
                     "per_channel/per_subint for fewer, chunkier outputs")
    return args, notes


def _validated_direct_args(ctx: AppContext, tool: str, args: dict[str, Any],
                           inp: PlanProcessingInput) -> dict[str, Any]:
    """Never suggest a call that violates the tool's input schema."""
    reg = getattr(ctx, "registry", None)
    spec = reg.spec(tool) if reg is not None else None
    if spec is None:
        return args
    try:
        spec.input_model.model_validate(args)
        return args
    except Exception:  # noqa: BLE001 - fall back to the minimal valid call
        minimal: dict[str, dict[str, Any]] = {
            "archive_merge": {"archives": [inp.input]},
            "archive_convert": {"archive": inp.input, "output_format": "psrfits"},
            "archive_split": {"archive": inp.input, "per_channel": 1},
        }
        out = dict(minimal.get(tool, {}))
        if inp.root:
            out["root"] = inp.root
        return out


async def _plan_impl(ctx: AppContext, inp: PlanProcessingInput, progress) -> PlanProcessingResult:
    warnings: list[WarningInfo] = []
    intent = dict(match_request(inp.request or ""))
    # Explicit features win over the keyword fallback: an unset flag is
    # inferred from the wording, true/false overrides it.
    explicit = inp.features.model_dump(exclude_none=True) if inp.features is not None else {}
    if explicit:
        intent["features"] = {**(intent.get("features") or {}), **explicit}
        intent["explicit_features"] = sorted(explicit)
    if inp.goal == "auto":
        if not (inp.request or "").strip():
            return PlanProcessingResult(
                goal="auto", steps=[], rationale=[], validation=[],
                suggestions=[
                    "Pass request=<the user's original wording (any language)> with goal='auto' "
                    "for fuzzy intent matching, or set goal explicitly to one of: fold, reduce, "
                    "timing, polarization, single_pulse, stability, rfi_scan, rfi_clean",
                ],
                intent=intent,
                warnings=[WarningInfo(
                    code="W_PLAN_NO_REQUEST",
                    message="goal='auto' needs request=<user's original wording> for intent matching",
                    severity="warning",
                )],
            )
        inferred = str(intent.get("matched_goal") or "auto")
        if inferred == "auto" and explicit.get("search_mode"):
            inferred = "search_mode"
        if inferred == "auto":
            return PlanProcessingResult(
                goal="auto", steps=[], rationale=[], validation=[],
                suggestions=list(intent.get("notes") or []) + [
                    "Present the matched candidates/alternatives to the user and ask a short "
                    "clarifying question; or pass goal explicitly.",
                ],
                intent=intent,
                warnings=[WarningInfo(
                    code="W_PLAN_AMBIGUOUS",
                    message="could not confidently match the request wording to a processing goal",
                    severity="warning",
                )],
            )
        goal = inferred
        intent["auto_matched"] = True
    else:
        goal = inp.goal
        intent["explicit_goal"] = goal
    feats0 = intent.get("features") or {}
    rfi_refused = "rfi_clean" in explicit and feats0.get("rfi_clean") is False \
        and feats0.get("rfi_scan") is not True

    dir_info = _resolve_directory(ctx, inp.input, inp.root)
    if dir_info is not None:
        if goal in ("reduce", "rfi_clean", "rfi_scan"):
            return _plan_multi_subband(ctx, inp, goal, intent, dir_info, rfi_refused)
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT,
            f"input is a directory; multi-subband planning supports goal=auto/reduce/"
            f"rfi_clean/rfi_scan, got goal={goal!r}",
            hint="pass a single archive file for this goal, or use goal='auto' with request=...",
        )
    resolved = ctx.resolver.resolve(inp.input, root=inp.root, what="input")
    summary: dict[str, Any] = {"input": inp.input}

    # inspect only makes sense for folded archives; raw data fails gracefully
    folded = False
    source_name = inp.pulsar_name
    nsub: int | None = None
    inspection = None
    try:
        inspection = await _inspect_step(
            ctx, ArchiveInspectInput(archive=inp.input, root=inp.root), progress)
    except PsrmcpError as exc:
        summary["inspect_error"] = exc.message[:200]
    if inspection is not None:
        folded = True
        summary["format"] = inspection.format
        d = inspection.dimensions
        summary.update(nsubint=d.nsubint, nchan=d.nchan, npol=d.npol, nbin=d.nbin)
        nsub = d.nsubint
        if inspection.source and inspection.source.name and inspection.source.name not in ("", "*") and not source_name:
            source_name = inspection.source.name
        obs = inspection.observation
        if obs is not None:
            if obs.freq_mhz is not None:
                summary["freq_mhz"] = obs.freq_mhz
            if obs.bandwidth_mhz is not None:
                summary["bandwidth_mhz"] = obs.bandwidth_mhz
        if inspection.timing is not None and inspection.timing.dm is not None:
            summary["dm"] = inspection.timing.dm
    summary["folded"] = folded
    if not source_name:
        source_name = _infer_pulsar_name(str(resolved.resolved), inp.input)
    if source_name:
        summary["source_name"] = source_name
    else:
        warnings.append(WarningInfo(
            code="W_PLAN_NO_PULSAR_NAME",
            message="could not infer the pulsar name from the data or filename; "
                    "set pulsar_name or ephemeris explicitly in the plan",
            severity="warning",
        ))

    root_kw = {"root": inp.root} if inp.root else {}
    steps: list[PlanStep] = []
    rationale: list[str] = []
    validation: list[str] = []
    suggestions: list[str] = []

    def add(step_id: str, tool: str, args: dict[str, Any], why: str) -> None:
        steps.append(PlanStep(id=step_id, tool=tool, args=args))
        rationale.append(why)

    def fold_args(ephemeris_ref: str | None = None) -> dict[str, Any]:
        args: dict[str, Any] = {"input": inp.input, **root_kw}
        eph = ephemeris_ref or inp.ephemeris or source_name
        if eph:
            args["ephemeris"] = eph
        if inp.dm is not None:
            args["dm_override"] = inp.dm
        args["nchan"] = inp.nchan or 1024
        args["nbin"] = inp.nbin or 1024
        if inp.cuda:
            args["cuda"] = inp.cuda
        return args

    def ensure_fold(ephemeris_ref: str | None = None) -> str:
        """Fold raw input if needed; returns the archive reference expression."""
        if folded:
            return inp.input
        if (ephemeris_ref or inp.ephemeris or source_name) is None and inp.dm is None:
            warnings.append(WarningInfo(
                code="W_PLAN_NO_DM_SOURCE",
                message="no ephemeris, pulsar name or DM was available for folding: "
                        "fill in the fold step's ephemeris or dm_override before running",
                severity="warning",
            ))
        add("fold", "dedisperse", fold_args(ephemeris_ref),
            "raw data must be folded with dspsr before archive-level processing")
        return "${fold.artifact.artifact_id}"

    def rfi_prepare(ref: str) -> str:
        """Compound requests (e.g. 消干扰后做计时): prepend the quality-first
        RFI stages before the downstream analysis when the wording asks for
        RFI cleaning/scanning."""
        feats = intent.get("features") or {}
        if not (feats.get("rfi_clean") or feats.get("rfi_scan")):
            return ref
        add("scan", "rfi_scan",
            {"archive": ref, "method": "psrchive_median", "threshold_sigma": 3.0,
             "scan_subints": True, **root_kw},
            "RFI cleaning was also requested: quality-first step 1 (rfi_scan on the "
            "time-resolved archive before any time accumulation)")
        if not feats.get("rfi_clean"):
            return ref
        add("clean", "rfi_clean",
            {"archive": ref, "zero_channels": "${scan.suggested_mask.channels}",
             "threshold_sigma": 3.0, "weighting": "inverse_variance", **root_kw},
            "quality-first step 2 (rfi_clean, zero_channels from the scan, inverse-variance "
            "weights) before the downstream analysis")
        return "${clean.artifact.artifact_id}"

    feats = intent.get("features") or {}
    wants_rfi = bool(feats.get("rfi_clean") or feats.get("rfi_scan"))
    direct = direct_tool_for(feats)
    if goal == "reduce" and direct and not wants_rfi:
        # Single archive-level operation (merge files / convert format / split):
        # a generic reduce chain would NOT perform it, so return the exact tool
        # call instead of a wrong plan.
        d_args, d_notes = _direct_call(direct, inp, root_kw)
        d_args = _validated_direct_args(ctx, direct, d_args, inp)
        if not folded:
            warnings.append(WarningInfo(
                code="W_PLAN_RAW_INPUT",
                message="input is raw data: fold it with dedisperse before this "
                        "archive-level operation",
                severity="warning"))
        return PlanProcessingResult(
            goal=goal, input_summary=summary, steps=[], rationale=[], validation=[],
            suggestions=d_notes, intent=intent, warnings=warnings,
            direct_tool=direct, direct_args=d_args)
    if (goal in ("reduce", "rfi_clean", "rfi_scan") and direct == "archive_merge"
            and not feats.get("multi_subband")
            and (wants_rfi or goal != "reduce")):
        warnings.append(WarningInfo(
            code="W_PLAN_OPERATION_NOT_IN_PLAN",
            message=f"the request also asks for {direct}; this plan processes only the given "
                    f"input — run {direct} separately (merge first, then re-plan on the merged "
                    "artifact)",
            severity="warning"))
    if (goal == "reduce" and not direct and not feats.get("multi_subband")
            and feats.get("time_accumulate") and intent.get("workflow") == "multi_subband_merge"):
        # single-archive time accumulation (the matcher cannot see the input type)
        intent["workflow"] = "time_accumulate"
        intent["recommended_tools"] = ["archive_transform", "profile_standardize",
                                       "profile_measure", "quality_check"]
        intent["notes"] = [
            "Single-archive time accumulation: archive_transform(tscrunch_to=1) on the folded "
            "archive, then the standard profile and measurements.",
            "No RFI removal was requested: no rfi_scan/rfi_clean steps are planned; cleaning "
            "must run while the time axis is intact, i.e. before any time accumulation.",
        ]

    if goal == "fold":
        if folded:
            warnings.append(WarningInfo(
                code="W_PLAN_ALREADY_FOLDED",
                message="input is already a folded archive; no dedisperse step is needed — "
                        "use goal=reduce/timing/polarization for downstream processing",
                severity="warning",
            ))
        else:
            ensure_fold()
            validation.append(
                f"fold.artifact exists; dimensions nchan={inp.nchan or 1024} "
                f"nbin={inp.nbin or 1024}; warnings empty")
        suggestions.append("If the folded S/N is low, run profile_optimize (pdmp) to refine period/DM")
        suggestions.append("Use cuda='0' for GPU folding when a CUDA device is available")

    elif goal == "rfi_scan":
        ref = ensure_fold()
        add("scan", "rfi_scan",
            {"archive": ref, "method": "psrchive_median", "threshold_sigma": 3.0,
             "scan_subints": True, **root_kw},
            "read-only RFI diagnosis: robust per-channel (snr/off:rms/off:rsd) and per-subint "
            "statistics while the time axis is intact")
        validation.append("scan.suggested_mask and scan.statistics.subint_scan reported")
        suggestions.append("If cleaning is desired, run plan_processing(goal='rfi_clean', input=...) "
                           "for the quality-first rfi_scan -> rfi_clean plan")
        suggestions.append("Never tscrunch before RFI scanning/cleaning")

    elif goal == "rfi_clean":
        ref = ensure_fold()
        add("scan", "rfi_scan",
            {"archive": ref, "method": "psrchive_median", "threshold_sigma": 3.0,
             "scan_subints": True, **root_kw},
            "quality-first RFI step 1: measure robust per-channel (snr/off:rms/off:rsd) and "
            "per-subint statistics while the time/sub-integration axis is intact "
            "(never tscrunch before cleaning)")
        add("clean", "rfi_clean",
            {"archive": ref, "zero_channels": "${scan.suggested_mask.channels}",
             "threshold_sigma": 3.0, "weighting": "inverse_variance", **root_kw},
            "quality-first RFI step 2 (primary cleaner): per-bin median/MAD clipping across "
            "sub-integrations, TSUBINT-weighted averaging to one sub-integration, and "
            "inverse-variance channel weights; zero_channels comes from scan.suggested_mask.channels")
        validation.append("scan.suggested_mask.n_channels/fraction recorded and scan statistics saved")
        validation.append("if scan.statistics.subint_scan.bad_subints is non-empty, optionally "
                          "zero-weight them first with rfi_zap(subints=[...]) or "
                          "mask.auto.method=tfzap; never tscrunch before cleaning")
        validation.append("clean.artifact exists with one sub-integration; clean.weights and "
                          "clean.median_keep_fraction recorded; input archive untouched")
        if direct in ("archive_convert", "archive_split"):
            # compound wording (e.g. 消干扰后转成 fits): apply the requested
            # operation to the cleaned archive instead of dropping it
            extra_args, _ = _direct_call(direct, inp, root_kw)
            extra_args["archive"] = "${clean.artifact.artifact_id}"
            add("after", direct, extra_args,
                f"the request also asks for {direct}: applied to the cleaned archive")
        suggestions.append("Threshold guide: conservative 4-5 sigma, default 3, aggressive 2.5")
        suggestions.append("Compare before/after S/N and width (profile_measure generate_plot=true on "
                           "the uncleaned baseline and cleaned archive); inspect the rfi_scan mask plot")
        suggestions.append("Use rfi_zap only as a supplement: bad subints (subints from "
                           "subint_scan.bad_subints), automatic methods channel_median/tfzap/"
                           "lawn_mow/snr_cutoff/mean_offset, narrow frequency_ranges_mhz/edge_percent "
                           "masks, or nsub=1 archives where channel-only zapping is the fallback")
        suggestions.append("Multi-subband data: archive_merge time files per subband with globs "
                           "while KEEPING subints -> parallel rfi_scan -> optional rfi_zap for bad "
                           "subints/edges -> rfi_clean per subband -> merge cleaned subbands with "
                           "append_frequency=true and const_phase=true (rfi_clean already outputs nsub=1)")

    elif goal == "reduce":
        ref = ensure_fold()
        wants_rfi = ((intent.get("auto_matched") is not True) or \
            bool(intent.get("features", {}).get("rfi_clean")
                 or intent.get("features", {}).get("rfi_scan"))) and not rfi_refused
        if wants_rfi:
            add("scan", "rfi_scan",
                {"archive": ref, "method": "psrchive_median", "threshold_sigma": 3.0,
                 "scan_subints": True, **root_kw},
                "quality-first RFI step 1: robust per-channel (snr/off:rms/off:rsd) and per-subint "
                "statistics on the time-resolved archive")
            add("clean", "rfi_clean",
                {"archive": ref, "zero_channels": "${scan.suggested_mask.channels}",
                 "threshold_sigma": 3.0, "weighting": "inverse_variance", **root_kw},
                "quality-first RFI step 2: time-domain per-bin clipping, TSUBINT averaging to one "
                "sub-integration, and inverse-variance channel weights")
            clean_ref = "${clean.artifact.artifact_id}"
            validation.append("clean.artifact exists with one sub-integration and recorded weights; "
                              "flagged fraction moderate (revisit RFI strategy if > 0.3)")
            suggestions.append("For bad subints reported in scan.statistics.subint_scan.bad_subints, "
                               "add rfi_zap(subints=[...]) or mask.auto.method=tfzap before rfi_clean; "
                               "never tscrunch before cleaning")
            suggestions.append("After measure, call quality_check on ${clean.artifact.artifact_id} "
                               "for a diagnostic report")
        else:
            # RFI cleaning was not requested: plain standardize + measure only
            clean_ref = ref
            suggestions.append("RFI cleaning was not requested, so no rfi_scan/rfi_clean steps "
                               "were planned; to include quality-first cleaning say 消干扰 or "
                               "pass goal='rfi_clean' (cleaning must run while the time axis is "
                               "intact, before any time accumulation)")
            if feats.get("time_accumulate"):
                if nsub is None or nsub > 1:
                    add("tacc", "archive_transform",
                        {"archive": ref, "tscrunch_to": 1, **root_kw},
                        "time accumulation was requested: archive_transform tscrunch_to=1 on "
                        "the folded archive (nsub=1 product)")
                    clean_ref = "${tacc.artifact.artifact_id}"
                else:
                    suggestions.append("time accumulation was requested, but the archive already "
                                       "has a single sub-integration")
        if feats.get("time_accumulate") and wants_rfi:
            suggestions.append("Time accumulation was requested: rfi_clean already averages the "
                               "kept samples into one sub-integration, so no separate tscrunch "
                               "step is needed")
        add("standard", "profile_standardize", {"archive": clean_ref},
            "build the standard/tscrunched profile used for TOAs and measurements")
        add("measure", "profile_measure",
            {"archive": clean_ref,
             "standard_profile": "${standard.artifact.artifact_id}",
             "metrics": ["snr", "width"]},
            "measure S/N and width of the archive")
        validation.append("measure.metrics.snr > 8; if lower, run profile_optimize (pdmp) "
                          "to refine period/DM or extend the integration")

    elif goal == "search_mode":
        if folded:
            warnings.append(WarningInfo(
                code="W_PLAN_ALREADY_FOLDED",
                message="input looks like a folded archive; search_mode expects raw "
                        "search-mode .fil/.fits data",
                severity="warning",
            ))
        if inp.dm is None:
            blind_args: dict[str, Any] = {
                "input": inp.input, "dm_min": inp.dm_min, "dm_max": inp.dm_max,
                "fold_best": True, **root_kw,
            }
            if inp.dm_step is not None:
                blind_args["dm_step"] = inp.dm_step
            add("search", "search_mode_process", blind_args,
                "DM is unknown: blind search with prepsubband over "
                f"DM {inp.dm_min:g}..{inp.dm_max:g} pc cm^-3 (auto step from the data "
                "header unless dm_step is given) -> per-DM accelsearch + "
                "single_pulse_search -> aggregate candidates by sigma -> fold the best "
                "candidate with prepfold and render the candidate plot")
            validation.append("best_candidate reports the candidate DM, period, Pdot and sigma; "
                              "candidates are sorted by sigma across all DM trials")
            validation.append("fold.best_profile reports period, DM, reduced chi^2 and noise sigma")
            validation.append("n_dm_trials and dm_step match the DM grid; many trials take longer")
            suggestions.append("Narrow dm_min/dm_max or increase dm_step for speed; set "
                               "max_dm_trials/dm_step explicitly for finer sampling")
            suggestions.append("If the source name is known, look up its DM with catalog_search "
                               "and use a single dm=... targeted search instead (much faster)")
            suggestions.append("Set zmax>0 (e.g. 200) for an acceleration search of binary pulsars")
            return PlanProcessingResult(
                goal=goal, input_summary=summary, steps=steps, rationale=rationale,
                validation=validation, suggestions=suggestions, intent=intent,
                warnings=warnings,
            )
        dm_value: Any = inp.dm
        add("rfifind", "presto_rfifind",
            {"input": inp.input, **root_kw},
            "search-mode RFI mask with rfifind on the .fil/.fits data; the binary .mask "
            "is passed to prepdata and prepfold")
        add("prepdata", "presto_prepdata",
            {"input": inp.input, "dm": dm_value,
             "mask": "${rfifind.mask_artifact.artifact_id}", **root_kw},
            "dedisperse at the target DM and turn the raw data into a time series "
            "(.dat/.sdat + .inf) with the RFI mask applied (-nobary by default)")
        add("cands", "presto_accelsearch",
            {"dat": "${prepdata.dat_artifact.artifact_id}",
             "inf": "${prepdata.inf_artifact.artifact_id}",
             "numharm": 8, "zmax": 0, "sigma": 2.0},
            "periodic/acceleration search on the dedispersed time series; zmax=0 is a "
            "fast Fourier search, increase zmax for accelerated (binary) systems")
        add("singlepulse", "presto_single_pulse_search",
            {"dat": "${prepdata.dat_artifact.artifact_id}",
             "inf": "${prepdata.inf_artifact.artifact_id}",
             "threshold": 5.0},
            "single-pulse search on the same time series (independent of the periodic search)")
        add("fold", "presto_prepfold",
            {"input": inp.input, "dm": dm_value,
             "accel_file": "${cands.accel_file_artifact.artifact_id}",
             "accel_cand": "${cands.best_candidate.candidate_number}",
             "inf": "${prepdata.inf_artifact.artifact_id}",
             "search": False, **root_kw},
            "fold the best accelsearch candidate from the original raw data into a "
            ".pfd archive with .bestprof statistics and a plot (search=false for fast "
            "fixed-parameter folding; set search=true to let prepfold refine period/pdot/DM)")
        validation.append("cands.best_candidate has the highest sigma in candidates; "
                          "cands.accel_file_artifact is the binary .cand file")
        validation.append("singlepulse.events lists single-pulse detections sorted by sigma")
        validation.append("fold.best_profile reports period, DM, reduced chi^2 and noise sigma "
                          "(inspect the .pfd/.bestprof and plot artifacts)")
        suggestions.append("For a faster one-call run use search_mode_process(input=..., dm=...) "
                           "which runs the same chain with per-step statuses")
        suggestions.append("Set zmax>0 (e.g. 200) for an acceleration search of binary pulsars")
        suggestions.append("Barycentering is disabled by default (-nobary/-topo); enable it "
                           "only when the classic tempo runtime is installed")

    elif goal == "timing":
        par_ref: str | None = None
        if _looks_like_par_ref(inp.ephemeris):
            par_ref = inp.ephemeris
        else:
            name = source_name or inp.ephemeris
            if name:
                add("par", "ephemeris_export", {"pulsar": name},
                    "export a timing ephemeris (.par) from the local psrcat catalogue")
                par_ref = "${par.artifact.artifact_id}"
        if par_ref is None:
            warnings.append(WarningInfo(
                code="W_PLAN_NO_EPHEMERIS",
                message="no ephemeris/pulsar name available for timing: set ephemeris "
                        "(par path/artifact) or pulsar_name before running the plan",
                severity="warning",
            ))
        ref = rfi_prepare(ensure_fold(par_ref))
        add("standard", "profile_standardize", {"archive": ref, **root_kw},
            "build the standard profile for TOA extraction")
        add("toa", "toa_extract",
            {"archive": ref, "standard_profile": "${standard.artifact.artifact_id}",
             "include_snr": True},
            "extract TOAs with pat against the standard profile (with per-TOA S/N)")
        add("fit", "timing_fit",
            {"par": par_ref or "<PAR_PATH>",
             "tim": "${toa.tim_artifact.artifact_id}", "backend": "pint"},
            "fit the timing model with PINT and produce the post-fit par")
        add("diag", "timing_diagnose",
            {"par": "${fit.par_artifact.artifact_id}",
             "tim": "${toa.tim_artifact.artifact_id}"},
            "check outliers, JUMPs, DM and residual distribution before refitting")
        validation.append("toa.n_toas > 0 (if pat reports 0 TOAs, check the standard/archive alignment)")
        validation.append("fit.fit.reduced_chi2 close to 1; large values -> review timing_diagnose "
                          "outliers/JUMPs, then refit")
        validation.append("diag.recommendations reviewed before accepting the solution")
        suggestions.append("Use include_snr/min_snr in toa_extract to drop noisy TOAs")
        suggestions.append("Compare PINT with tempo2 when validating marginal fits")

    elif goal == "polarization":
        ref = rfi_prepare(ensure_fold())
        if inp.calibrators or inp.model:
            cal_args: dict[str, Any] = {"archive": ref}
            if inp.calibrators:
                cal_args["calibrators"] = list(inp.calibrators)
            else:
                cal_args["model"] = inp.model
            add("cal", "polarization_calibrate", cal_args,
                "apply pac polarimetric (and flux when calibrators allow) calibration")
            calibrated_ref = "${cal.calibrated_archive.artifact_id}"
        else:
            warnings.append(WarningInfo(
                code="W_PLAN_NO_CALIBRATION",
                message="no calibrators/model supplied: assuming the archive is already "
                        "polarized-calibrated; add calibrators or model for a full chain",
                severity="warning",
            ))
            calibrated_ref = ref
        add("rm", "rotation_measure_fit",
            {"archive": calibrated_ref, "brute_force": True, "save_rm_archive": True},
            "fit the rotation measure on the calibrated archive and save the RM-corrected archive")
        add("rvm", "rvm_fit",
            {"archive": "${rm.rm_archive.artifact_id}", "residuals": "psi"},
            "fit the rotating vector model to the RM-corrected position angles")
        validation.append("cal.poln_calibrated true (when calibration was planned) and its warnings reviewed — "
                          "a 'P' suffix means flux calibration did not match")
        validation.append("rm.best_rm reported and rm.rm_archive exists")
        validation.append("rvm rvm_fit alpha/beta-zeta/psi0/phi0 and chi2 reported")
        suggestions.append("rvm_fit needs recoverable Stokes Q/U (npol>=4 or calibrated data)")
        suggestions.append("Use rvm_fit residuals='psi' or 'stokes' to inspect fit quality")

    elif goal == "single_pulse":
        ref = rfi_prepare(ensure_fold())
        add("spa", "single_pulse_analyze",
            {"archive": ref, "histograms": ["flux"], **root_kw},
            "produce phase-resolved single-pulse flux histograms with psrspa")
        validation.append("spa.single_pulse_analyze returns histogram/pulses artifacts")
        suggestions.append("Other modes: find_max_amplitude with phase_ranges, scatter_linear_pa, "
                           "or find_pulses for a giant-pulse search")
        if folded and nsub is not None and nsub < 2:
            suggestions.append("Single-pulse analysis usually needs many sub-integrations: fold "
                              "raw data with dedisperse single_pulse=true or archive_split chunks")

    elif goal == "stability":
        ref = rfi_prepare(ensure_fold())
        add("standard", "profile_standardize", {"archive": ref, **root_kw},
            "build a standard profile for the PCA comparison")
        add("pca", "profile_pca",
            {"archive": ref, "standard_profile": "${standard.artifact.artifact_id}"},
            "decompose sub-integration profile differences into principal components")
        if folded and nsub is not None and nsub < 2:
            warnings.append(WarningInfo(
                code="W_PLAN_FEW_SUBINTS",
                message=f"archive has {nsub} sub-integration(s): profile_pca needs multiple "
                        "sub-integrations — fold with multiple integrations (dedisperse "
                        "integration_turns/turns) or merge epochs first; for chunk-based "
                        "stability use archive_split(per_subint=1) + profile_stability",
                severity="warning",
            ))
        validation.append("pca.diffs_archive and pca.eigenvalues_artifact exist; inspect the "
                          "eigenvalue spectrum for significant components")
        suggestions.append("For chunked stability: archive_split(per_subint=1) then "
                           "profile_stability(archives=[...], turns=...)")

    _ = ctx
    if intent.get("workflow") == "multi_subband_quality_first_rfi":
        suggestions.append(
            "Request wording implies a multi-subband workflow; this is a single-archive plan. "
            "Pass the subband directory as input (with goal='auto' and request=<original wording>) "
            "to get the generated parallel per-subband merge -> rfi_scan/rfi_clean -> frequency "
            "merge -> before/after comparison plan"
        )
    return PlanProcessingResult(
        goal=goal,
        input_summary=summary,
        steps=steps,
        rationale=rationale,
        validation=validation,
        suggestions=suggestions,
        intent=intent,
        warnings=warnings,
    )


_MAX_PLANS = 32

_PLAN_LABELS = {
    "zh": {
        "title": "处理方案（{goal}，{n} 步）",
        "plan_id": "计划编号：{pid}（确认后可直接执行，无需复制步骤）",
        "input": "输入：{bits}",
        "steps": "步骤：",
        "foreach": "并行处理 {foreach}（{subs} 个子步骤：{tools}；并发 {conc}）",
        "confirm": "请确认或修改方案：回复“确认/开始”即按此执行；需要调整请直接说明。",
        "confirm_small": "请确认或修改方案：回复“确认/开始”后调用 run_plan(plan_id={pid}) 执行；需要调整请直接说明。",
        "direct": "这是单工具操作，不需要多步方案，请直接调用：{call}",
        "assumptions": "需确认/注意：",
        "checks": "检查点：",
        "no_plan": "暂时无法确定处理方案，请补充说明你想做什么。",
        "choices": "可选方向：{items}",
        "notes": "说明：",
    },
    "en": {
        "title": "Processing plan ({goal}, {n} step(s))",
        "plan_id": "plan_id: {pid} (run it directly after confirmation — no need to copy steps)",
        "input": "Input: {bits}",
        "steps": "Steps:",
        "foreach": "Parallel over {foreach} ({subs} substeps: {tools}; concurrency {conc})",
        "confirm": "Please confirm or modify the plan: reply 'confirm/go' to run it, "
                   "or tell me what to change.",
        "confirm_small": "Please confirm or modify the plan: after the user confirms, call "
                         "run_plan(plan_id={pid}); or tell me what to change.",
        "direct": "This is a single-tool request — no multi-step plan is needed. Call: {call}",
        "assumptions": "Confirm / notes:",
        "checks": "Checks:",
        "no_plan": "Could not determine a processing plan yet; please clarify what you want.",
        "choices": "Options: {items}",
        "notes": "Notes:",
    },
}

_INPUT_KEYS = ("input", "format", "source_name", "pulsar_name", "nsubint", "nchan",
               "npol", "nbin", "freq_mhz", "n_subbands", "n_archives")
_ARG_SKIP = {"root", "output_name", "execution_mode"}


def _brief_args(args: dict[str, Any], limit: int = 4) -> str:
    parts: list[str] = []
    for key, value in (args or {}).items():
        if key in _ARG_SKIP or value is None or value == {} or value == []:
            continue
        if isinstance(value, bool):
            if value:
                parts.append(key)
        elif isinstance(value, (int, float, str)):
            text = str(value)
            if len(text) > 48:
                text = text[:45] + "..."
            parts.append(f"{key}={text}")
        if len(parts) >= limit:
            break
    return ", ".join(parts)


def _clip(text: str, limit: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _render_plan_text(result: PlanProcessingResult, lang: str,
                      small: bool = False) -> str:
    """Compact, ready-to-present plan: the assistant can show this directly
    instead of re-deriving and re-formatting the plan from structured fields."""
    lab = _PLAN_LABELS.get(lang, _PLAN_LABELS["en"])
    lines: list[str] = []
    if not result.steps and result.direct_tool:
        call_args = ", ".join(
            f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in (result.direct_args or {}).items())
        lines.append(lab["direct"].format(call=f"{result.direct_tool}({call_args})"))
        for note in (result.suggestions or [])[:3]:
            lines.append(f"- {_clip(note)}")
        for w in result.warnings:
            lines.append(f"- ⚠ {_clip(w.message)}")
        return "\n".join(lines)
    if not result.steps:
        lines.append(lab["no_plan"])
        notes = list((result.intent or {}).get("notes") or [])
        if not notes:
            notes = list(result.suggestions)
        for note in notes[:4]:
            lines.append(f"- {_clip(note)}")
        choices = [
            f"{a.get('goal')}({a.get('score')})"
            for a in ((result.intent or {}).get("alternatives") or [])
        ]
        if choices:
            lines.append(lab["choices"].format(items=", ".join(choices[:5])))
        if result.plan_id:
            lines.append(lab["plan_id"].format(pid=result.plan_id))
        return "\n".join(lines)

    lines.append(lab["title"].format(goal=result.goal, n=len(result.steps)))
    if result.plan_id:
        lines.append(lab["plan_id"].format(pid=result.plan_id))
    bits = [f"{k}={v}" for k, v in (result.input_summary or {}).items()
            if k in _INPUT_KEYS and v is not None]
    if bits:
        lines.append(lab["input"].format(bits=", ".join(bits)))
    lines.append(lab["steps"])
    for i, step in enumerate(result.steps, 1):
        why = result.rationale[i - 1] if i - 1 < len(result.rationale) else ""
        if step.tool:
            brief = _brief_args(step.args or {})
            head = f"{i}. {step.tool}" + (f" ({brief})" if brief else "")
        else:
            subs = step.steps or []
            tools = " -> ".join(str(s.get("tool", "?")) for s in subs)
            head = f"{i}. " + lab["foreach"].format(
                foreach=step.foreach or "?", subs=len(subs), tools=tools,
                conc=step.max_concurrency)
        lines.append(head + (f" — {_clip(why)}" if why else ""))
    assumptions: list[str] = []
    for note in (result.intent or {}).get("notes") or []:
        text = _clip(note)
        if text not in assumptions:
            assumptions.append(text)
    for w in result.warnings:
        text = _clip(w.message)
        if text not in assumptions:
            assumptions.append(text)
    if assumptions:
        lines.append(lab["assumptions"])
        lines.extend(f"- {a}" for a in assumptions[:4])
    if result.validation:
        lines.append(lab["checks"])
        lines.extend(f"- {_clip(v)}" for v in result.validation[:4])
    if small and result.plan_id:
        lines.append(lab["confirm_small"].format(pid=result.plan_id))
    else:
        lines.append(lab["confirm"])
    return "\n".join(lines)


def _remember_plan(ctx: AppContext, result: PlanProcessingResult) -> PlanProcessingResult:
    """Store a non-empty plan under a short plan_id so workflow_run can run it
    via plan_id instead of the client copying the full step list, and attach a
    ready-to-present plan_text in the server language."""
    lang = flow.resolve_language(getattr(ctx.cfg.server, "language", "auto"))
    small = str(getattr(ctx.cfg.server, "model_profile", "standard")) == "small"
    if result.steps:
        pid = "plan_" + uuid.uuid4().hex[:10]
        plans = getattr(ctx, "plans", None)
        if plans is None:
            plans = {}
            ctx.plans = plans
        plans[pid] = {
            "steps": [s.model_dump(mode="json") for s in result.steps],
            "goal": result.goal,
            "input": (result.input_summary or {}).get("input"),
        }
        while len(plans) > _MAX_PLANS:
            plans.pop(next(iter(plans)))
        result.plan_id = pid
    result.plan_text = _render_plan_text(result, lang, small=small)
    return result


async def _plan(ctx: AppContext, inp: PlanProcessingInput, progress) -> PlanProcessingResult:
    return _remember_plan(ctx, await _plan_impl(ctx, inp, progress))

# ---------------------------------------------------------------------------
# quality_check
# ---------------------------------------------------------------------------

def _error_from_result(res) -> PsrmcpError:
    err = (res.structured_content or {}).get("error") or {}
    try:
        code = ErrorCode(err.get("code", ""))
    except ValueError:
        code = ErrorCode.PROCESS_FAILED
    return PsrmcpError(
        code,
        err.get("message", "tool call failed"),
        hint=err.get("hint"),
        retryable=bool(err.get("retryable", False)),
        details=err.get("details") or {},
        log_artifact_id=err.get("log_artifact_id"),
    )


async def _quality(ctx: AppContext, inp: QualityCheckInput, progress) -> QualityCheckResult:
    reg = ctx.registry
    if reg is None:
        raise PsrmcpError(ErrorCode.INTERNAL, "quality_check requires the tool registry")

    issues: list[QualityIssue] = []
    recommendations: list[str] = []
    metrics: dict[str, Any] = {}
    warnings: list[WarningInfo] = []
    root_kw = {"root": inp.root} if inp.root else {}

    async def call(tool: str, args: dict[str, Any]):
        return await reg.dispatch(tool, args, with_flow=False)

    # 1-4. independent read-only probes: run them concurrently and fold the
    # results in the original order (inspect errors are still fatal).
    pending = [
        call("archive_inspect", {"archive": inp.archive, **root_kw}),
        call("profile_measure", {
            "archive": inp.archive, **root_kw,
            "metrics": ["snr", "width", "dm"], "generate_plot": False,
        }),
        call("rfi_scan", {
            "archive": inp.archive, **root_kw, "generate_plot": False,
        }),
    ]
    if inp.standard_profile:
        pending.append(call("archive_compare", {
            "archive": inp.archive, "reference": inp.standard_profile, **root_kw,
        }))
    gathered = await asyncio.gather(*pending)
    insp, meas, scan = gathered[0], gathered[1], gathered[2]
    cmp_res = gathered[3] if inp.standard_profile else None

    if insp.is_error:
        raise _error_from_result(insp)
    data = insp.structured_content or {}
    dims = data.get("dimensions") or {}
    metrics.update(
        source=(data.get("source") or {}).get("name"),
        nsubint=dims.get("nsubint"),
        nchan=dims.get("nchan"),
        npol=dims.get("npol"),
        nbin=dims.get("nbin"),
    )
    obs = data.get("observation") or {}
    metrics["freq_mhz"] = obs.get("freq_mhz")
    metrics["bandwidth_mhz"] = obs.get("bandwidth_mhz")
    width_hint = data.get("timing") or {}
    metrics["dm"] = width_hint.get("dm")

    # 2. profile measurement (soft)
    if meas.is_error:
        err = _error_from_result(meas)
        warnings.append(WarningInfo(
            code="W_QC_MEASURE_FAILED",
            message=f"profile_measure failed: {err.message[:200]}",
            severity="warning",
        ))
    else:
        m = (meas.structured_content or {}).get("metrics") or {}
        metrics["snr"] = m.get("snr")
        width = m.get("width") or {}
        metrics["fwhm_bins"] = width.get("fwhm_bins")

    # 3. RFI outlier fraction (soft)
    if scan.is_error:
        err = _error_from_result(scan)
        warnings.append(WarningInfo(
            code="W_QC_RFI_SCAN_FAILED",
            message=f"rfi_scan failed: {err.message[:200]}",
            severity="warning",
        ))
    else:
        sm = (scan.structured_content or {}).get("suggested_mask") or {}
        metrics["rfi_bad_channels"] = sm.get("n_channels")
        metrics["rfi_fraction"] = sm.get("fraction")
        sstats = (scan.structured_content or {}).get("statistics") or {}
        subscan = sstats.get("subint_scan") or {}
        if subscan.get("bad_subints"):
            metrics["rfi_bad_subints"] = subscan["bad_subints"]

    # 4. optional standard-profile comparison (soft)
    if cmp_res is not None:
        if cmp_res.is_error:
            err = _error_from_result(cmp_res)
            warnings.append(WarningInfo(
                code="W_QC_COMPARE_FAILED",
                message=f"archive_compare failed: {err.message[:200]}",
                severity="warning",
            ))
        else:
            metrics["standard_chi2"] = (cmp_res.structured_content or {}).get("reduced_chisq")

    # 5. optional par DM consistency
    if inp.par:
        try:
            r = ctx.resolver.resolve(inp.par, root=inp.root, what="ephemeris")
            text = Path(r.resolved).read_text(encoding="utf-8", errors="replace")
            m = _DM_LINE.search(text)
            par_dm = float(m.group(1)) if m else None
            metrics["par_dm"] = par_dm
            hdr_dm = metrics.get("dm")
            if par_dm is None:
                issues.append(QualityIssue(
                    severity="info", code="W_QC_PAR_NO_DM",
                    message="par file has no DM line; timing fit will use the archive/TOA DM",
                ))
            elif hdr_dm:
                rel = abs(par_dm - hdr_dm) / max(abs(hdr_dm), 1e-12)
                if rel > 0.01:
                    issues.append(QualityIssue(
                        severity="warning", code="W_QC_DM_MISMATCH",
                        message=f"par DM {par_dm:g} differs from archive header DM {hdr_dm:g} "
                                f"by {rel * 100:.1f}%",
                        suggestion="re-fold with the par DM (dedisperse dm_override / par) or "
                                   "update the header via archive_edit",
                    ))
        except PsrmcpError as exc:
            issues.append(QualityIssue(
                severity="warning", code="W_QC_PAR_UNREADABLE",
                message=f"could not read par: {exc.message[:200]}",
            ))

    # 6. optional tim TOA count
    if inp.tim:
        try:
            from .timing import _parse_toa_lines

            r = ctx.resolver.resolve(inp.tim, root=inp.root, what="tim")
            toas = _parse_toa_lines(Path(r.resolved).read_text(encoding="utf-8", errors="replace"))
            metrics["n_toas"] = len(toas)
            if not toas:
                issues.append(QualityIssue(
                    severity="error", code="E_QC_NO_TOAS",
                    message="tim file contains no parseable TOAs",
                    suggestion="check toa_extract (pat may report 0 TOAs when the standard "
                               "profile does not match the archive)",
                ))
        except PsrmcpError as exc:
            issues.append(QualityIssue(
                severity="warning", code="W_QC_TIM_UNREADABLE",
                message=f"could not read tim: {exc.message[:200]}",
            ))

    # --- rule-based assessment -------------------------------------------
    snr = metrics.get("snr")
    if snr is not None:
        if snr < 4:
            issues.append(QualityIssue(
                severity="error", code="W_QC_VERY_LOW_SNR",
                message=f"S/N={snr:.1f} is very low",
                suggestion="run profile_optimize (pdmp) to refine period/DM, or fold a longer "
                           "integration / more data",
            ))
        elif snr < 8:
            issues.append(QualityIssue(
                severity="warning", code="W_QC_LOW_SNR",
                message=f"S/N={snr:.1f} is low",
                suggestion="try profile_optimize (pdmp) for period/DM refinement or combine more data",
            ))

    nchan = metrics.get("nchan") or 0
    if 0 < nchan <= 1:
        issues.append(QualityIssue(
            severity="warning", code="W_QC_SINGLE_CHANNEL",
            message="single-channel archive: frequency-dependent effects and narrow-band RFI are invisible",
            suggestion="fold with an output filterbank, e.g. dedisperse nchan=1024 (-F 1024:D)",
        ))
    npol = metrics.get("npol") or 0
    if 0 < npol < 4:
        issues.append(QualityIssue(
            severity="info", code="W_QC_NO_FULL_STOKES",
            message=f"npol={npol}: no full Stokes polarization information",
            suggestion="polarization_calibrate / rotation_measure_fit / rvm_fit need full Stokes "
                       "(npol>=4 or calibrated data)",
        ))
    nsub = metrics.get("nsubint") or 0
    if 0 < nsub < 2:
        issues.append(QualityIssue(
            severity="info", code="W_QC_SINGLE_SUBINT",
            message="single sub-integration: per-subint weights/residuals and profile PCA are unavailable",
            suggestion="fold with multiple integrations (dedisperse nsubint/integration_turns) or "
                       "merge epochs",
        ))
    frac = metrics.get("rfi_fraction")
    if frac is not None:
        if frac > 0.5:
            issues.append(QualityIssue(
                severity="error", code="W_QC_MOSTLY_RFI",
                message=f"{frac * 100:.0f}% of channels flagged as RFI outliers",
                suggestion="inspect the band edges/receiver; keep the time axis intact, run "
                           "rfi_scan then rfi_clean (zero_channels from scan, inverse-variance "
                           "weights); add rfi_zap only for bad subints/edges",
            ))
        elif frac > 0.2:
            issues.append(QualityIssue(
                severity="warning", code="W_QC_MANY_RFI",
                message=f"{frac * 100:.0f}% of channels flagged as RFI outliers",
                suggestion="quality-first: rfi_scan -> rfi_clean (keep subints; zero_channels "
                           "from scan, inverse-variance weights); inspect the mask plot and "
                           "raise the threshold if over-flagging; rfi_zap only for bad "
                           "subints/edges (tfzap/channel_median available)",
            ))
    bad_subints = metrics.get("rfi_bad_subints") or []
    if bad_subints:
        issues.append(QualityIssue(
            severity="warning", code="W_QC_TIME_RFI",
            message=f"{len(bad_subints)} sub-integration(s) flagged by the per-subint RFI scan",
            suggestion="keep time resolution; rfi_clean (inverse_variance) clips time outliers "
                       "across subints; optionally zero-weight them first with rfi_zap "
                       "subints=[...] (paz -w) or use rfi_zap mask.auto.method=tfzap",
        ))
    chi2 = metrics.get("standard_chi2")
    if chi2 is not None and chi2 > 2:
        issues.append(QualityIssue(
            severity="warning", code="W_QC_STANDARD_MISMATCH",
            message=f"standard-profile weighted reduced chi^2 = {chi2:.3g}",
            suggestion="check profile alignment/phase and the archive/standard bin counts; "
                       "re-standardize with profile_standardize",
        ))

    if not inp.standard_profile:
        recommendations.append("build a standard profile with profile_standardize before toa_extract")
    if not inp.par:
        recommendations.append("pass par=... to check DM consistency between the header and the timing model")
    if not inp.tim:
        recommendations.append("pass tim=... to verify the TOA count before timing_fit")
    recommendations.append("after cleaning, re-run quality_check and compare S/N and RFI fraction")

    ok = not any(issue.severity == "error" for issue in issues)
    plot_artifact = None
    if inp.generate_plot:
        try:
            import time as _time

            from ..plotting.analysis_plots import plot_quality_summary

            ptmp = ctx.ws.new_job_tmp(f"qcplot_{_time.time_ns()}")
            out_png = ptmp / "quality_check.png"
            plot_quality_summary(metrics, issues, out_png)
            plot_artifact = commit_plot(
                ctx, out_png, out_png.name, tool="quality_check",
                params={"plot": "quality_summary",
                        "n_issues": len(issues), "ok": ok},
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append(WarningInfo(
                code="W_PLOT_UNAVAILABLE",
                message=f"quality summary plot unavailable: {exc}",
                severity="info",
            ))
    return QualityCheckResult(
        ok=ok,
        metrics=metrics,
        issues=issues,
        recommendations=recommendations,
        plot_artifact=plot_artifact,
        warnings=warnings,
    )
