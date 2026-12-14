"""pipeline_timing (TOOLS.md 5.42): multi-archive timing pipeline.

ephemeris (export if a pulsar name) -> standard profile (given or built from
the first archive) -> pat TOA extraction for every archive -> merged .tim ->
timing_fit -> timing_diagnose. Per-archive TOA failures are reported and
tolerated while at least one archive yields TOAs; every artifact stays
available in the result.
"""

from __future__ import annotations

import asyncio
import time

from mcp.types import ToolAnnotations

from ..errors import ErrorCode, PsrmcpError
from ..execution.workspace import utcnow
from ..models.common import ErrorBody, WarningInfo
from ..models.inputs import (
    EphemerisExportInput,
    PipelineTimingInput,
    ProfileStandardizeInput,
    TimingDiagnoseInput,
    TimingFitInput,
    ToaExtractInput,
    ToaMergeInput,
)
from ..models.results import (
    DiagnoseSummary,
    Finding,
    FitStats,
    ParameterRow,
    PipelineTimingResult,
    TimingArchiveReport,
)
from . import catalog as catalog_tools
from . import profile as profile_tools
from . import timing as timing_tools
from ._common import AppContext
from .registry import ToolRegistry, ToolSpec


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="pipeline_timing",
        description="Multi-archive timing pipeline: ephemeris (par path/artifact or pulsar name "
                    "auto-exported) -> standard profile (given, or built from the first archive) "
                    "-> pat TOA extraction for every archive -> merged .tim (toa_merge) -> "
                    "timing_fit (PINT/tempo2) -> timing_diagnose. Per-archive TOA failures are "
                    "reported in `archives` and tolerated while at least one archive yields "
                    "TOAs; archives that give 0 TOAs are excluded with a warning. Returns the "
                    "standard profile, exported par, merged tim, post-fit par, fit statistics, "
                    "residual artifacts and diagnostics. Long task; supports async and "
                    "cancellation.",
        input_model=PipelineTimingInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_run,
        long_task=True,
    ))


def _looks_like_par_ref(value: str | None) -> bool:
    if not value:
        return False
    return value.startswith("art_") or value.endswith(".par") or "/" in value


def _error_body(exc: PsrmcpError) -> ErrorBody:
    return ErrorBody.model_validate(exc.as_dict())


async def _run(ctx: AppContext, inp: PipelineTimingInput, progress) -> PipelineTimingResult:
    started = utcnow()
    t0 = time.monotonic()
    _ = started
    warnings: list[WarningInfo] = []
    reports: list[TimingArchiveReport] = []
    ephemeris_par = None
    standard_ref = None
    base = inp.output_name or "pipeline"

    # 1. ephemeris (par path/artifact, or export from a pulsar name)
    par_ref: str | None
    if _looks_like_par_ref(inp.ephemeris):
        par_ref = inp.ephemeris
    else:
        name = inp.ephemeris or inp.pulsar_name
        if not name:
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                "pipeline_timing needs ephemeris (.par path/artifact or pulsar name) or pulsar_name",
            )
        progress("exporting ephemeris", 0.05)
        export = await catalog_tools._export(
            ctx, EphemerisExportInput(pulsar=name), progress)
        par_ref = export.artifact.artifact_id
        ephemeris_par = export.artifact

    # 2. standard profile
    if inp.standard_profile:
        std_ref = inp.standard_profile
        if std_ref.startswith("art_"):
            try:
                standard_ref = ctx.store.get(std_ref)
            except PsrmcpError:
                standard_ref = None
        else:
            resolved = ctx.resolver.resolve(std_ref, root=inp.root, what="standard profile")
            if resolved.artifact_id:
                try:
                    standard_ref = ctx.store.get(resolved.artifact_id)
                except PsrmcpError:
                    standard_ref = None
    else:
        progress("building standard profile", 0.1)
        try:
            std_res = await profile_tools._standardize(
                ctx, ProfileStandardizeInput(archive=inp.archives[0], root=inp.root), progress)
        except PsrmcpError as exc:
            warnings.append(WarningInfo(
                code="W_TIMING_STANDARD_FAILED",
                message=f"standard profile failed: {exc.message[:250]}",
                severity="warning",
            ))
            return PipelineTimingResult(
                succeeded=False, n_archives=len(inp.archives), archives=reports,
                ephemeris_par=ephemeris_par, warnings=warnings,
            )
        std_ref = std_res.artifact.artifact_id
        standard_ref = std_res.artifact

    # 3. TOA extraction per archive — independent reads, so run them
    # concurrently with a bounded pool (order of reports is preserved).
    progress("extracting TOAs", 0.15)
    sem = asyncio.Semaphore(min(4, max(1, len(inp.archives))))

    async def extract_one(i: int, arch: str) -> tuple[TimingArchiveReport, str | None, PsrmcpError | None]:
        async with sem:
            try:
                res = await timing_tools._toa(ctx, ToaExtractInput(
                    archive=arch, root=inp.root, standard_profile=std_ref,
                    algorithm=inp.toa_algorithm, min_snr=inp.min_snr,
                    include_snr=inp.include_snr,
                    output_name=f"{base}_toas_{i}",
                ), progress)
            except PsrmcpError as exc:
                return (TimingArchiveReport(
                    archive=arch, status="failed", error=_error_body(exc)), None, exc)
        report = TimingArchiveReport(
            archive=arch, status="ok",
            tim_artifact=res.tim_artifact.artifact_id, n_toas=res.n_toas,
        )
        return report, (res.tim_artifact.artifact_id if res.n_toas > 0 else None), None

    extracted = await asyncio.gather(
        *(extract_one(i, arch) for i, arch in enumerate(inp.archives)))

    tim_ids: list[str] = []
    for arch, (report, tim_id, err) in zip(inp.archives, extracted):
        reports.append(report)
        if err is not None:
            warnings.append(WarningInfo(
                code="W_TIMING_ARCHIVE_FAILED",
                message=f"TOA extraction failed for {arch}: {err.message[:200]}",
                severity="warning",
            ))
            continue
        if report.n_toas == 0:
            warnings.append(WarningInfo(
                code="W_TIMING_NO_TOAS",
                message=f"pat produced 0 TOAs for {arch}; excluded from the merged tim",
                severity="warning",
            ))
        elif tim_id is not None:
            tim_ids.append(tim_id)

    if not tim_ids:
        warnings.append(WarningInfo(
            code="W_TIMING_NO_TOAS_ALL",
            message="no archive produced any TOAs; cannot merge or fit",
            severity="warning",
        ))
        return PipelineTimingResult(
            succeeded=False, n_archives=len(inp.archives), archives=reports,
            standard_profile=standard_ref, ephemeris_par=ephemeris_par,
            warnings=warnings,
        )

    # 4. merge tims
    progress("merging TOAs", 0.6)
    merged = await timing_tools._merge_toas(ctx, ToaMergeInput(
        tims=tim_ids, root=inp.root, output_name=f"{base}_toas"), progress)

    # 5. timing fit
    progress("fitting", 0.7)
    try:
        fit_res = await timing_tools._fit(ctx, TimingFitInput(
            par=par_ref, tim=merged.artifact.artifact_id, root=inp.root,
            backend=inp.backend, fit_params=inp.fit_params, weighting=inp.weighting,
            generate_plot=True, max_iterations=inp.max_iterations,
            output_name=f"{base}_postfit",
        ), progress)
    except PsrmcpError as exc:
        warnings.append(WarningInfo(
            code="W_TIMING_FIT_FAILED",
            message=f"timing fit failed: {exc.message[:250]}",
            severity="warning",
        ))
        return PipelineTimingResult(
            succeeded=False, n_archives=len(inp.archives), archives=reports,
            standard_profile=standard_ref, ephemeris_par=ephemeris_par,
            merged_tim_artifact=merged.artifact, warnings=warnings,
        )
    warnings.extend(fit_res.warnings)

    # 6. diagnostics
    progress("diagnosing", 0.88)
    diag_summary: DiagnoseSummary | None = None
    findings: list[Finding] = []
    recommendations: list[str] = []
    try:
        diag = await timing_tools._diagnose(ctx, TimingDiagnoseInput(
            par=fit_res.par_artifact.artifact_id, tim=merged.artifact.artifact_id,
            root=inp.root, backend="pint", generate_plot=True,
        ), progress)
        diag_summary = diag.summary
        findings = diag.findings
        recommendations = diag.recommendations
        warnings.extend(diag.warnings)
    except PsrmcpError as exc:
        warnings.append(WarningInfo(
            code="W_TIMING_DIAGNOSE_FAILED",
            message=f"timing_diagnose failed: {exc.message[:250]}",
            severity="warning",
        ))

    _ = t0
    progress("complete", 1.0)
    return PipelineTimingResult(
        succeeded=True,
        n_archives=len(inp.archives),
        archives=reports,
        standard_profile=standard_ref,
        ephemeris_par=ephemeris_par,
        merged_tim_artifact=merged.artifact,
        fit_par_artifact=fit_res.par_artifact,
        fit=fit_res.fit,
        parameters=fit_res.parameters,
        residuals_artifact=fit_res.residuals_artifact,
        plot_artifacts=fit_res.plot_artifacts,
        diagnose_summary=diag_summary,
        diagnose_findings=findings,
        diagnose_recommendations=recommendations,
        warnings=warnings,
    )
