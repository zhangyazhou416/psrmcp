"""toa_extract / timing_fit / timing_diagnose (TOOLS.md 5.29-5.31)."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from pathlib import Path

from mcp.types import ToolAnnotations

from ..adapters import pint as pint_bridge
from ..adapters import tempo2 as t2a
from ..errors import ErrorCode, PsrmcpError
from ..execution.runner import CancelHook
from ..execution.workspace import utcnow
from ..models.common import ArtifactKind, WarningInfo
from ..models.inputs import CompareTimingModelsInput, TimingDiagnoseInput, TimingFitInput, ToaExtractInput, ToaMergeInput
from ..models.results import (
    CompareTimingModelsResult,
    DiagnoseSummary,
    Finding,
    FitStats,
    ParameterDifference,
    ParameterRow,
    TimingDiagnoseResult,
    TimingFitResult,
    TimingModelSummary,
    ToaExtractResult,
    ToaMergeResult,
    ToaSnrStats,
)
from ._common import AppContext, log_artifact_from_stderr, make_provenance
from .registry import ToolRegistry, ToolSpec
from .archive import _tool as _psrchive_tool

# Tempo2-format TOA line: tokens containing MJD (50000-79999) and freq (100-100000).
_TOA_SPLIT = re.compile(r"\s+")


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="toa_extract",
        description="Extract TOAs from an archive against a standard profile (pat), producing a TEMPO-format .tim artifact. Long task.",
        input_model=ToaExtractInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_toa,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="timing_fit",
        description="PINT/tempo2 timing fit: par+tim -> new par, fit statistics, residuals, and residual plot. Long task.",
        input_model=TimingFitInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_fit,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="compare_timing_models",
        description="Fit the same par/tim with PINT and with tempo2 separately and compare "
                    "them: per-backend fit statistics (chi2/dof, RMS, WRMS), post-fit par and "
                    "residual artifacts, the parameters present in both outputs with their "
                    "differences (PINT - tempo2), and residual-statistics differences. "
                    "succeeded=false when either backend fails (the other backend's result "
                    "is still returned). Long task; supports async and cancellation.",
        input_model=CompareTimingModelsInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_compare,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="toa_merge",
        description="Merge TEMPO-format .tim files (paths or TIM artifact IDs) into one .tim "
                    "artifact, sorted by MJD by default. Empty inputs are skipped with a "
                    "warning; fails when no TOA is parseable. Read-only inputs.",
        input_model=ToaMergeInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_merge_toas,
    ))
    reg.add(ToolSpec(
        name="timing_diagnose",
        description="Residual and model diagnostics on par+tim (outliers/DM/JUMP/distribution) without re-fitting. Read-only.",
        input_model=TimingDiagnoseInput,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_diagnose,
    ))


def _resolve_par_tim(ctx: AppContext, par: str, tim: str, root: str | None) -> tuple[Path, Path, list[str]]:
    """Resolve par/tim refs; returns paths plus artifact ids (for provenance parents)."""
    ids: list[str] = []

    def one(ref: str) -> Path:
        if ref.startswith("art_"):
            p = ctx.store.lookup_id(ref)
            if p is None:
                raise PsrmcpError(ErrorCode.NOT_FOUND, f"unknown artifact: {ref}")
            ids.append(ref)
            return p
        return ctx.resolver.resolve(ref, root=root, what="par/tim").resolved

    return one(par), one(tim), ids


def _parse_toa_lines(text: str) -> list[dict]:
    """Defensive parse of tempo2-format TOA lines.

    Returns dicts with mjd / freq_mhz / amp (best-effort) plus the raw line so
    re-serialization never loses observatory/flag columns pat emitted.
    """
    toas: list[dict] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("FORMAT", "#", "MODE")):
            continue
        mjd = freq = amp = snr = None
        # pat -C snr appends "-snr <value>" to the tempo2 flag tail
        snr_match = re.search(r"(?:^|\s)-snr\s+([-\d.eE+]+)(?:\s|$)", stripped)
        if snr_match:
            try:
                snr = float(snr_match.group(1))
            except ValueError:
                snr = None
        for tok in _TOA_SPLIT.split(stripped):
            try:
                v = float(tok)
            except ValueError:
                continue
            # MJD: fractional value in a plausible epoch window.
            if mjd is None and 40000.0 < v < 80000.0 and "." in tok:
                mjd = v
                continue
            # Observing frequency: fractional MHz in a radio window.
            if freq is None and 100.0 < v < 100000.0 and abs(v - round(v)) > 1e-6:
                freq = v
                continue
            # Uncertainty/amp-ish column: last small positive fallback.
            if amp is None and 0.0 < v < 1e5:
                amp = v
        if mjd is not None:
            toas.append({"mjd": mjd, "freq_mhz": freq, "amp": amp, "snr": snr,
                         "raw": stripped})
    return toas


def _filter_toas(toas: list[dict], inp: ToaExtractInput) -> list[dict]:
    kept: list[dict] = []
    for t in toas:
        if inp.mjd_range is not None and not (inp.mjd_range[0] <= t["mjd"] <= inp.mjd_range[1]):
            continue
        if (
            inp.freq_range_mhz is not None
            and t["freq_mhz"] is not None
            and not (inp.freq_range_mhz[0] <= t["freq_mhz"] <= inp.freq_range_mhz[1])
        ):
            continue
        if inp.min_snr > 0:
            # with include_snr the real pat-reported S/N is available; the
            # amp-like column is only a heuristic fallback
            measured = t.get("snr") or t.get("amp")
            if measured is None or measured < inp.min_snr:
                continue
        kept.append(t)
    return kept


async def _toa(ctx: AppContext, inp: ToaExtractInput, progress) -> ToaExtractResult:  # noqa: ANN001
    started = utcnow()
    t0 = time.monotonic()
    psr_info = await ctx.backends.require("psrchive")
    binary = _psrchive_tool(ctx, "pat")
    resolved = ctx.resolver.resolve(inp.archive, root=inp.root, what="archive")
    std = ctx.resolver.resolve(inp.standard_profile, root=inp.root, what="standard_profile")

    from ..adapters.psrchive import pat_cmd

    argv = pat_cmd(binary, str(resolved.resolved), str(std.resolved), algorithm=inp.algorithm,
                   attributes=["snr"] if inp.include_snr else None)
    progress("extracting", 0.2)
    job_tmp = ctx.ws.new_job_tmp(f"pat_{time.time_ns()}")
    run = await ctx.runner.run(
        argv, cwd=job_tmp, timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook()
    )
    if run.exit_code != 0:
        log_id = log_artifact_from_stderr(ctx, job_key="pat", stderr=run.stderr_tail(), argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"pat failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            hint="confirm the archive and standard profile formats match (flags to be backfilled by TOOL contract tests)",
            log_artifact_id=log_id,
        )

    toas = _filter_toas(_parse_toa_lines(run.stdout_text), inp)
    tim_text = "FORMAT 1\n" + "".join(t["raw"] + "\n" for t in toas)
    tim_path = job_tmp / "toas.tim"
    tim_path.write_text(tim_text, encoding="utf-8")

    prov = make_provenance(
        tool="toa_extract",
        backend="pat",
        backend_version=psr_info.version,
        params=inp.model_dump(mode="json"),
        started=started,
        duration_s=time.monotonic() - t0,
        command=argv,
    )
    ref = ctx.store.commit(
        src_path=tim_path,
        filename=(inp.output_name or "toas") + ".tim",
        kind=ArtifactKind.TIM,
        format_name="tempo2",
        provenance=prov,
        parents=[p for p in (resolved.artifact_id, std.artifact_id) if p],
    )
    amps = sorted(t["snr"] if t["snr"] is not None else t["amp"]
                  for t in toas if (t["snr"] is not None or t["amp"] is not None))
    snr_stats = (
        ToaSnrStats(min=amps[0], median=amps[len(amps) // 2], max=amps[-1]) if amps else None
    )
    mjds = [t["mjd"] for t in toas]
    progress("complete", 1.0)
    return ToaExtractResult(
        tim_artifact=ref,
        n_toas=len(toas),
        mjd_range=[min(mjds), max(mjds)] if mjds else None,
        snr=snr_stats,
        warnings=[],
    )


def _stats_from_payload(payload: dict, warnings: list) -> FitStats:  # noqa: ANN001
    chi2 = payload.get("chi2")
    if chi2 is None:
        warnings.append(WarningInfo(code="W_FIT_CHI2_UNAVAILABLE", message="worker returned no finite chi2; recorded as 0"))
        chi2 = 0.0
    dof = int(payload.get("dof") or 0)
    red = payload.get("reduced_chi2")
    return FitStats(
        n_toas=int(payload.get("n_toas") or 0),
        chi2=float(chi2),
        dof=dof,
        reduced_chi2=float(red if red is not None else 0.0),
        rms_us=float(payload.get("rms_us") or 0.0),
        wrms_us=float(payload.get("wrms_us") or 0.0),
    )


def _winfo(code: str, message: str) -> WarningInfo:
    return WarningInfo(code=code, message=message)


async def _fit_pint(ctx: AppContext, inp: TimingFitInput, par_p: Path, tim_p: Path,
                    job_tmp: Path, warnings: list):  # noqa: ANN001
    """Run the PINT worker; returns (resp, argv)."""
    await ctx.backends.require("pint")
    out_par = job_tmp / "postfit.par"
    request = {
        "op": "fit",
        "par": str(par_p),
        "tim": str(tim_p),
        "out_par": str(out_par),
        "fit_params": inp.fit_params,
        "weighting": inp.weighting,
        "max_iterations": inp.max_iterations,
    }
    resp = await pint_bridge.call_worker(
        ctx.runner, request, cwd=job_tmp, python_exe=ctx.python_exe,
        timeout_s=ctx.cfg.server.job_timeout_s,
    )
    for w in resp.get("warnings", []):
        warnings.append(_winfo("W_FIT_WARNING", w))
    if inp.weighting == "uniform":
        warnings.append(_winfo("W_UNIFORM_WEIGHTING", "uniform weighting: all TOA errors set to the median; statistically different from 1/sigma^2"))
    return resp, out_par, ["pint-worker", "op=fit"]


async def _fit_tempo2(ctx: AppContext, inp: TimingFitInput, par_p: Path, tim_p: Path,
                      job_tmp: Path, warnings: list):  # noqa: ANN001
    """Run tempo2 (contract verified on 2026.09.1): `-outpar <name>` writes
    the post-fit par, `-residuals` writes residuals.dat, and stdout carries
    the stats lines and the parameter table. Returns (payload, postfit, argv)
    with the same payload shape as the PINT worker."""
    await ctx.backends.require("tempo2")
    binary = ctx.backends.resolve("tempo2")
    if binary is None:
        raise PsrmcpError(ErrorCode.ENV_MISSING, "failed to resolve the tempo2 path")
    outpar_name = "tempo2_postfit.par"
    argv = t2a.tempo2_fit_cmd(binary, str(par_p), str(tim_p), outpar=outpar_name)
    run = await ctx.runner.run(
        argv, cwd=job_tmp, timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook()
    )
    if run.exit_code != 0:
        log_id = log_artifact_from_stderr(ctx, job_key="tempo2", stderr=run.stderr_tail(), argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"tempo2 failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )
    parsed = t2a.parse_tempo2_output(run.stdout_text)
    parameters = t2a.parse_tempo2_parameters(run.stdout_text)
    resid_path = job_tmp / "residuals.dat"
    rows = (t2a.parse_tempo2_residuals(resid_path.read_text(encoding="utf-8", errors="replace"))
            if resid_path.is_file() else [])
    payload: dict[str, Any] = {
        "n_toas": parsed.get("n_toas") or len(rows),
        "chi2": parsed.get("chi2"),
        "dof": None,
        "reduced_chi2": None,
        "rms_us": parsed.get("rms_us"),
        "wrms_us": None,
        "parameters": parameters,
        "series": None,
    }
    if rows:
        res_us = [r * 1e6 for r, _e in rows]
        err_us = [e * 1e6 for _r, e in rows]
        n = len(rows)
        chi2_sum = 0.0
        wsum = 0.0
        for r_us, e_us in zip(res_us, err_us):
            if e_us > 0:
                w = 1.0 / (e_us * e_us)
                chi2_sum += w * r_us * r_us
                wsum += w
        n_fit = int(parsed.get("n_fit_params") or 1)
        dof = max(1, n - n_fit)
        payload.update(
            n_toas=n,
            chi2=chi2_sum,
            dof=dof,
            reduced_chi2=chi2_sum / dof,
            rms_us=math.sqrt(sum(r * r for r in res_us) / n) if n else 0.0,
            wrms_us=math.sqrt(chi2_sum / wsum) if wsum > 0 else 0.0,
        )
        toas = _parse_toa_lines(Path(tim_p).read_text(encoding="utf-8", errors="replace"))
        if len(toas) == n:
            payload["series"] = {
                "mjd": [t["mjd"] for t in toas],
                "res_us": res_us,
                "err_us": err_us,
                "freq_mhz": [t["freq_mhz"] for t in toas],
            }
    elif parsed.get("rms_us") is not None:
        # no residuals.dat: keep what tempo2 printed; no chi2 available
        payload.update(
            chi2=parsed.get("chi2") or 0.0,
            dof=0,
            reduced_chi2=0.0,
            wrms_us=parsed.get("rms_us"),
        )
    postfit = job_tmp / outpar_name
    if not postfit.is_file():
        postfit = job_tmp / "postfit.par"
        postfit.write_text(par_p.read_text(encoding="utf-8"), encoding="utf-8")
        warnings.append(_winfo("W_PAR_UNCHANGED", "tempo2 produced no post-fit par; returning the input par unchanged"))
    return payload, postfit, argv


async def _fit(ctx: AppContext, inp: TimingFitInput, progress) -> TimingFitResult:  # noqa: ANN001
    started = utcnow()
    t0 = time.monotonic()
    par_p, tim_p, parent_ids = _resolve_par_tim(ctx, inp.par, inp.tim, inp.root)
    warnings: list[WarningInfo] = []
    job_tmp = ctx.ws.new_job_tmp(f"fit_{time.time_ns()}")

    progress("fitting", 0.3)
    if inp.backend == "tempo2":
        payload, postfit, argv = await _fit_tempo2(ctx, inp, par_p, tim_p, job_tmp, warnings)
    else:
        payload, postfit, argv = await _fit_pint(ctx, inp, par_p, tim_p, job_tmp, warnings)

    stats = _stats_from_payload(payload, warnings)
    backend_info = await ctx.backends.get(inp.backend)
    prov = make_provenance(
        tool="timing_fit",
        backend=inp.backend,
        backend_version=backend_info.version if backend_info else None,
        params=inp.model_dump(mode="json"),
        started=started,
        duration_s=time.monotonic() - t0,
        command=argv,
    )

    base = inp.output_name or "postfit"
    par_ref = ctx.store.commit(
        src_path=postfit,
        filename=base + ".par",
        kind=ArtifactKind.PAR,
        format_name=inp.backend,
        provenance=prov,
        parents=parent_ids,
    )

    # Parameters table (PINT and tempo2 both populate payload['parameters']).
    parameters = [
        ParameterRow(
            name=p["name"], value=float(p["value"]), uncertainty=p.get("uncertainty"),
            units=p.get("units"), fitted=bool(p.get("fitted", False)),
        )
        for p in payload.get("parameters", [])
        if p.get("value") is not None
    ]

    # Residuals artifact + plot (both backends; tempo2 builds the series from residuals.dat).
    residuals_id = None
    plot_ids: list[str] = []
    series = payload.get("series")
    if series and series.get("mjd"):
        residuals_id = ctx.store.commit_text(
            text=json.dumps(series, ensure_ascii=False),
            filename=base + "_residuals.json",
            kind=ArtifactKind.RESIDUALS,
            format_name="json",
            provenance=prov,
            parents=[par_ref.artifact_id],
        ).artifact_id
        if inp.generate_plot:
            png = job_tmp / (base + "_residuals.png")
            try:
                from ..plotting.profile_plots import plot_residuals

                plot_residuals(series, png)
                plot_ids.append(ctx.store.commit(
                    src_path=png,
                    filename=png.name,
                    kind=ArtifactKind.PLOT,
                    format_name="png",
                    provenance=prov,
                    parents=[par_ref.artifact_id],
                ).artifact_id)
            except Exception as exc:  # plotting is best-effort, never fatal
                warnings.append(_winfo("W_PLOT_FAILED", f"residual plot generation failed: {exc}"))
            diag = job_tmp / (base + "_residuals_diag.png")
            try:
                from ..plotting.analysis_plots import plot_residual_diagnostics

                plot_residual_diagnostics(series, diag)
                plot_ids.append(ctx.store.commit(
                    src_path=diag,
                    filename=diag.name,
                    kind=ArtifactKind.PLOT,
                    format_name="png",
                    provenance=prov,
                    parents=[par_ref.artifact_id],
                ).artifact_id)
            except Exception as exc:  # noqa: BLE001
                warnings.append(_winfo("W_PLOT_FAILED", f"residual diagnostics plot failed: {exc}"))
    elif inp.backend == "tempo2":
        resid_file = job_tmp / "residuals.dat"
        if resid_file.is_file():
            residuals_id = ctx.store.commit(
                src_path=resid_file,
                filename=resid_file.name,
                kind=ArtifactKind.RESIDUALS,
                format_name="text",
                provenance=prov,
                parents=[par_ref.artifact_id],
            ).artifact_id
        else:
            warnings.append(_winfo("W_RESIDUALS_UNAVAILABLE", "tempo2 produced no residuals.dat"))

    progress("complete", 1.0)
    return TimingFitResult(
        par_artifact=par_ref,
        fit=stats,
        parameters=parameters,
        residuals_artifact=residuals_id,
        plot_artifacts=plot_ids,
        warnings=warnings,
    )


async def _diagnose(ctx: AppContext, inp: TimingDiagnoseInput, progress) -> TimingDiagnoseResult:  # noqa: ANN001
    started = utcnow()
    t0 = time.monotonic()
    pint_info = await ctx.backends.require("pint")
    par_p, tim_p, _parent_ids = _resolve_par_tim(ctx, inp.par, inp.tim, inp.root)
    warnings: list[WarningInfo] = []

    progress("diagnosing", 0.3)
    job_tmp = ctx.ws.new_job_tmp(f"diag_{time.time_ns()}")
    request = {
        "op": "diagnose",
        "par": str(par_p),
        "tim": str(tim_p),
        "checks": [c.value for c in inp.checks],
        "outlier_sigma": inp.outlier_sigma,
    }
    resp = await pint_bridge.call_worker(
        ctx.runner, request, cwd=job_tmp, python_exe=ctx.python_exe,
        timeout_s=ctx.cfg.server.job_timeout_s,
    )

    summary = DiagnoseSummary(
        n_toas=int(resp["summary"].get("n_toas") or 0),
        reduced_chi2=resp["summary"].get("reduced_chi2"),
        rms_us=resp["summary"].get("rms_us"),
        n_outliers=int(resp["summary"].get("n_outliers") or 0),
    )
    findings = [
        Finding(
            code=f["code"], severity=f["severity"], message=f["message"],
            details=f.get("details") or {},
        )
        for f in resp.get("findings", [])
    ]
    recommendations = [str(r) for r in resp.get("recommendations", [])]

    plots: list[str] = []
    series = resp.get("series")
    if inp.generate_plot and series and series.get("mjd"):
        prov = make_provenance(
            tool="timing_diagnose",
            backend="pint",
            backend_version=pint_info.version,
            params=inp.model_dump(mode="json"),
            started=started,
            duration_s=time.monotonic() - t0,
            command=None,
        )
        png = job_tmp / "diagnose_residuals.png"
        try:
            from ..plotting.profile_plots import plot_residuals

            plot_residuals(series, png)
            plots.append(ctx.store.commit(
                src_path=png,
                filename=png.name,
                kind=ArtifactKind.PLOT,
                format_name="png",
                provenance=prov,
                parents=_parent_ids,
            ).artifact_id)
        except Exception as exc:  # plotting is best-effort, never fatal
            warnings.append(_winfo("W_PLOT_FAILED", f"diagnostic plot generation failed: {exc}"))
        diag = job_tmp / "diagnose_residuals_diag.png"
        try:
            from ..plotting.analysis_plots import plot_residual_diagnostics

            plot_residual_diagnostics(series, diag,
                                      title="Timing residual diagnostics (diagnose)")
            plots.append(ctx.store.commit(
                src_path=diag,
                filename=diag.name,
                kind=ArtifactKind.PLOT,
                format_name="png",
                provenance=prov,
                parents=_parent_ids,
            ).artifact_id)
        except Exception as exc:  # noqa: BLE001
            warnings.append(_winfo("W_PLOT_FAILED", f"residual diagnostics plot failed: {exc}"))

    progress("complete", 1.0)
    return TimingDiagnoseResult(
        summary=summary,
        findings=findings,
        plots=plots,
        recommendations=recommendations,
        warnings=warnings,
    )


async def _merge_toas(ctx: AppContext, inp: ToaMergeInput, progress) -> ToaMergeResult:  # noqa: ANN001
    """Merge TEMPO-format .tim files into a single .tim artifact."""
    started = utcnow()
    t0 = time.monotonic()
    toas: list[dict] = []
    parents: list[str] = []
    warnings: list[WarningInfo] = []
    for ref in inp.tims:
        if ref.startswith("art_"):
            p = ctx.store.lookup_id(ref)
            if p is None:
                raise PsrmcpError(ErrorCode.NOT_FOUND, f"unknown artifact: {ref}")
            if ref not in parents:
                parents.append(ref)
        else:
            r = ctx.resolver.resolve(ref, root=inp.root, what="tim")
            p = r.resolved
            if r.artifact_id and r.artifact_id not in parents:
                parents.append(r.artifact_id)
        parsed = _parse_toa_lines(p.read_text(encoding="utf-8", errors="replace"))
        if not parsed:
            warnings.append(WarningInfo(
                code="W_TOA_MERGE_EMPTY",
                message=f"no parseable TOAs in {ref}; skipped",
                severity="warning",
            ))
            continue
        toas.extend(parsed)
    if not toas:
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT,
            "tim files contain no parseable TOAs",
            hint="check the toa_extract output (pat may report 0 TOAs when the standard does not match)",
        )
    if inp.sort_by_mjd:
        toas.sort(key=lambda t: t["mjd"])
    tim_text = "FORMAT 1\n" + "".join(t["raw"] + "\n" for t in toas)
    job_tmp = ctx.ws.new_job_tmp(f"toamerge_{time.time_ns()}")
    tim_path = job_tmp / "merged.tim"
    tim_path.write_text(tim_text, encoding="utf-8")
    prov = make_provenance(
        tool="toa_merge",
        backend="psrmcp",
        backend_version=None,
        params=inp.model_dump(mode="json"),
        started=started,
        duration_s=time.monotonic() - t0,
    )
    ref_out = ctx.store.commit(
        src_path=tim_path,
        filename=(inp.output_name or "merged") + ".tim",
        kind=ArtifactKind.TIM,
        format_name="tempo2",
        provenance=prov,
        parents=parents or None,
    )
    mjds = [t["mjd"] for t in toas]
    progress("complete", 1.0)
    return ToaMergeResult(
        artifact=ref_out,
        n_inputs=len(inp.tims),
        n_toas=len(toas),
        mjd_range=[min(mjds), max(mjds)],
        warnings=warnings,
    )


async def _compare(ctx: AppContext, inp: CompareTimingModelsInput, progress) -> CompareTimingModelsResult:  # noqa: ANN001
    """Run timing_fit with PINT and tempo2 on the same par/tim and compare."""
    warnings: list[WarningInfo] = []
    recommendations: list[str] = []

    async def run_backend(backend: str) -> TimingModelSummary | None:
        try:
            res = await _fit(ctx, TimingFitInput(
                par=inp.par, tim=inp.tim, root=inp.root, backend=backend,
                fit_params=inp.fit_params, weighting=inp.weighting,
                generate_plot=inp.generate_plot, max_iterations=inp.max_iterations,
                output_name=f"compare_{backend}",
            ), progress)
        except PsrmcpError as exc:
            warnings.append(WarningInfo(
                code="W_COMPARE_BACKEND_FAILED",
                message=f"{backend} fit failed: {exc.message[:250]}",
                severity="warning",
            ))
            return None
        return TimingModelSummary(
            backend=backend,
            n_toas=res.fit.n_toas,
            chi2=res.fit.chi2,
            dof=res.fit.dof,
            reduced_chi2=res.fit.reduced_chi2,
            rms_us=res.fit.rms_us,
            wrms_us=res.fit.wrms_us,
            par_artifact=res.par_artifact,
            residuals_artifact=res.residuals_artifact,
            plot_artifacts=res.plot_artifacts,
            parameters=res.parameters,
            warnings=res.warnings,
        )

    # Fits are independent subprocesses (PINT worker / tempo2): run both
    # concurrently so the faster backend doesn't wait for the slower one.
    pint, tempo2 = await asyncio.gather(
        run_backend("pint"), run_backend("tempo2"),
    )
    succeeded = pint is not None and tempo2 is not None

    diffs: list[ParameterDifference] = []
    rms_diff = wrms_diff = chi2_diff = None
    if pint is not None and tempo2 is not None:
        tmap = {p.name: p for p in tempo2.parameters}
        for pp in pint.parameters:
            tp = tmap.get(pp.name)
            if tp is None:
                continue
            diff = pp.value - tp.value
            denom = max(abs(pp.value), abs(tp.value), 1e-300)
            diffs.append(ParameterDifference(
                name=pp.name,
                pint_value=pp.value,
                tempo2_value=tp.value,
                difference=diff,
                relative_difference=abs(diff) / denom,
                pint_uncertainty=pp.uncertainty,
                tempo2_uncertainty=tp.uncertainty,
                units=pp.units or tp.units,
            ))
        if not diffs:
            warnings.append(WarningInfo(
                code="W_COMPARE_NO_COMMON_PARAMS",
                message="no common parameter names between the PINT and tempo2 tables",
                severity="warning",
            ))
        if pint.rms_us is not None and tempo2.rms_us is not None:
            rms_diff = pint.rms_us - tempo2.rms_us
            base = max(abs(pint.rms_us), abs(tempo2.rms_us), 1e-12)
            if abs(rms_diff) > 0.1 * base:
                recommendations.append(
                    "RMS residuals differ by more than 10% between PINT and tempo2; "
                    "check time system (TT/TDB), solar-system ephemeris, clock corrections "
                    "and TOA weighting")
        if pint.wrms_us is not None and tempo2.wrms_us is not None:
            wrms_diff = pint.wrms_us - tempo2.wrms_us
        if pint.reduced_chi2 is not None and tempo2.reduced_chi2 is not None:
            chi2_diff = pint.reduced_chi2 - tempo2.reduced_chi2
    if pint is not None and tempo2 is not None and not recommendations:
        recommendations.append(
            "PINT and tempo2 agree within the report thresholds; inspect the parameter "
            "differences and residual plots for any remaining systematics")

    progress("complete", 1.0)
    return CompareTimingModelsResult(
        succeeded=succeeded,
        pint=pint,
        tempo2=tempo2,
        parameter_differences=diffs,
        rms_difference_us=rms_diff,
        wrms_difference_us=wrms_diff,
        reduced_chi2_difference=chi2_diff,
        recommendations=recommendations,
        warnings=warnings,
    )
