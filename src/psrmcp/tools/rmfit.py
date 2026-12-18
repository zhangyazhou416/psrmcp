"""rotation_measure_fit (TOOLS.md 5.25) + rvm_fit (5.26): rmfit/psrmodel fitting."""

from __future__ import annotations

import shutil
import time

from mcp.types import ToolAnnotations

from ..adapters import psrchive as psa
from ..errors import ErrorCode, PsrmcpError
from ..execution.runner import CancelHook
from ..execution.workspace import utcnow
from ..models.common import ArtifactKind, WarningInfo
from ..models.inputs import RvmFitInput, RotationMeasureFitInput
from ..models.results import RotationMeasureFitResult, RvmFitResult
from ._common import AppContext, log_artifact_from_stderr, make_provenance
from ._plot_common import commit_plot, load_products_for_plot, plot_warning
from .archive import _tool as _psrchive_tool
from .registry import ToolRegistry, ToolSpec


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="rotation_measure_fit",
        description="Fit the rotation measure (rmfit) of a calibrated, tscrunched, dedispersed "
                    "archive: brute-force search over trial RMs, iterative two-halves-of-band "
                    "refinement, or the quadratic (Noutsos+2008) method. Optionally writes a new "
                    "archive artifact with the per-sub-int auxiliary RM applied. Long task; "
                    "supports async and cancellation.",
        input_model=RotationMeasureFitInput,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_rm_fit,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="rvm_fit",
        description="Fit the rotating vector model (psrmodel) to the position-angle swing of a "
                    "polarimetric archive: returns alpha (magnetic-axis colatitude), beta/zeta "
                    "(impact angle / line-of-sight colatitude), psi0, phi0 and the fit chi^2. "
                    "Requires recoverable Stokes Q/U (npol>=4 or calibrated data); optional "
                    "include/exclude/opm pulse-longitude ranges in degrees. Optionally saves the "
                    "post-fit PA or Q/U residuals as a text artifact.",
        input_model=RvmFitInput,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_rvm_fit,
    ))


async def _rm_fit(ctx: AppContext, inp: RotationMeasureFitInput, progress) -> RotationMeasureFitResult:
    started = utcnow()
    t0 = time.monotonic()
    psr_info = await ctx.backends.require("psrchive")
    binary = _psrchive_tool(ctx, "rmfit")
    resolved = ctx.resolver.resolve(inp.archive, root=inp.root, what="archive")

    # rmfit writes rmfit.out / <source>.data / the -x unload next to the
    # input file; run on a copy inside the job tmp to keep them contained
    job_tmp = ctx.ws.new_job_tmp(f"rmfit_{time.time_ns()}")
    local_src = job_tmp / "rm_src.ar"
    shutil.copy2(resolved.resolved, local_src)

    rm_range = (inp.rm_range[0], inp.rm_range[1], int(inp.rm_range[2])) if inp.rm_range else None
    argv = psa.rmfit_cmd(
        binary, str(local_src),
        brute_force=inp.brute_force,
        rm_range=rm_range,
        refine=inp.refine,
        quadratic_window=(inp.quadratic_window[0], inp.quadratic_window[1]) if inp.quadratic_window else None,
        quadratic_per_bin=(inp.quadratic_per_bin[0], inp.quadratic_per_bin[1]) if inp.quadratic_per_bin else None,
        threshold_sigma=inp.threshold_sigma,
        rm_max_upper=inp.rm_max_upper,
        rm_per_dm=inp.rm_per_dm,
        rm_initial=inp.rm_initial,
        save_rm_ext="rmfit" if inp.save_rm_archive else None,
    )
    progress("fitting", 0.3)
    run = await ctx.runner.run(
        argv, cwd=job_tmp, timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook()
    )
    if run.exit_code != 0:
        log_id = log_artifact_from_stderr(ctx, job_key="rmfit", stderr=run.stderr_tail(), argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"rmfit failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )

    # rmfit reports on both streams (Best RM on stdout, iteration chatter on
    # stderr); parse the combined text
    parsed = psa.parse_rmfit(run.stdout_text + "\n" + run.stderr_text)
    warnings: list[WarningInfo] = []
    if not parsed:
        warnings.append(WarningInfo(
            code="W_RMFIT_UNPARSED",
            message="no RM values could be parsed from rmfit output; inspect the log "
                    "artifact of a re-run with execution_mode=sync",
            severity="warning",
        ))

    prov = make_provenance(
        tool="rotation_measure_fit",
        backend="rmfit",
        backend_version=psr_info.version,
        params=inp.model_dump(mode="json"),
        started=started,
        duration_s=time.monotonic() - t0,
        command=argv,
    )
    parents = [resolved.artifact_id] if resolved.artifact_id else None

    rm_archive = None
    if inp.save_rm_archive:
        out_path = job_tmp / "rm_src.rmfit"
        if out_path.exists():
            rm_archive = ctx.store.commit(
                src_path=out_path,
                filename=(inp.output_name or "rm_calibrated") + ".ar",
                kind=ArtifactKind.ARCHIVE,
                format_name="PSRARCHIVE",
                provenance=prov,
                parents=parents,
            )
        else:
            warnings.append(WarningInfo(
                code="W_RMFIT_NO_ARCHIVE",
                message="save_rm_archive=true but rmfit did not write the RM-corrected archive",
                severity="warning",
            ))

    data_artifacts = []
    side_files = (sorted(job_tmp.glob("rmfit.out"))
                  + sorted(job_tmp.glob("rmfit_results.out"))   # quadratic method table
                  + sorted(job_tmp.glob("all_bestRMs.out"))     # quadratic per-bin RMs
                  + sorted(job_tmp.glob("*.data")))             # refine path: <source>.data
    for extra in side_files:
        data_artifacts.append(ctx.store.commit(
            src_path=extra,
            filename=extra.name,
            kind=ArtifactKind.OTHER,
            format_name="text",
            provenance=prov,
            parents=parents,
        ))

    plot_artifact = None
    if inp.generate_plot:
        try:
            from ..plotting.polarization_plots import plot_rm_swing

            ptmp = job_tmp / "plot"
            ptmp.mkdir(exist_ok=True)
            products = await load_products_for_plot(
                ctx, resolved.resolved, ptmp, "rm_plot", tool_fn=_psrchive_tool)
            rm_value = (parsed.get("refined_rm") if parsed.get("refined_rm") is not None
                        else parsed.get("best_rm") if parsed.get("best_rm") is not None
                        else parsed.get("search_rm"))
            out_path = ptmp / f"{resolved.resolved.stem}_rm_fit.png"
            plot_rm_swing(products, out_path, rm=rm_value)
            plot_artifact = commit_plot(
                ctx, out_path, out_path.name, tool="rotation_measure_fit",
                params={"plot": "rm_swing", "rm": rm_value},
                parents=parents,
            )
        except Exception as exc:  # noqa: BLE001
            plot_warning(warnings, f"RM fit plot unavailable: {exc}")

    progress("complete", 1.0)
    return RotationMeasureFitResult(
        best_rm=parsed.get("best_rm"),
        best_rm_error=parsed.get("best_rm_error"),
        search_rm=parsed.get("search_rm"),
        search_rm_error=parsed.get("search_rm_error"),
        refined_rm=parsed.get("refined_rm"),
        converged_iterations=parsed.get("converged_iterations"),
        chi2_reduced=parsed.get("chi2_reduced"),
        rm_archive=rm_archive,
        data_artifacts=data_artifacts,
        plot_artifact=plot_artifact,
        warnings=warnings,
    )


async def _rvm_fit(ctx: AppContext, inp: RvmFitInput, progress) -> RvmFitResult:
    started = utcnow()
    t0 = time.monotonic()
    psr_info = await ctx.backends.require("psrchive")
    binary = _psrchive_tool(ctx, "psrmodel")
    resolved = ctx.resolver.resolve(inp.archive, root=inp.root, what="archive")

    # psrmodel writes the residual text files into the process cwd; run on a
    # staged copy. The binary swallows per-file errors and STILL EXITS 0 —
    # success is signalled by the "chisq=..." line, not the exit code (e.g.
    # npol<4 archives fail with "incomplete polarization information").
    job_tmp = ctx.ws.new_job_tmp(f"rvm_{time.time_ns()}")
    local_src = job_tmp / "rvm_src.ar"
    shutil.copy2(resolved.resolved, local_src)

    argv = psa.psrmodel_cmd(
        binary, str(local_src),
        threshold_sigma=inp.threshold_sigma,
        guess_smooth_bins=inp.guess_smooth_bins,
        include=inp.include or None,
        exclude=inp.exclude or None,
        opm=inp.opm or None,
        ortho=inp.ortho,
        ml_gain=inp.ml_gain,
        use_beta=inp.use_beta,
    )
    progress("fitting RVM", 0.3)
    run = await ctx.runner.run(
        argv, cwd=job_tmp, timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook()
    )
    parsed = psa.parse_psrmodel(run.stderr_text + "\n" + run.stdout_text)
    warnings: list[WarningInfo] = []
    if parsed.get("chisq") is None:
        if parsed.get("poln_incomplete"):
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                "archive has incomplete polarization information: the RVM fit "
                "needs recoverable Stokes Q/U (npol>=4 or calibrated data)",
            )
        log_id = log_artifact_from_stderr(ctx, job_key="rvm", stderr=run.stderr_tail(), argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"psrmodel produced no RVM fit (exit code {run.exit_code}): "
            f"{run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )
    if run.exit_code != 0:
        # fit output present but the process complained — surface it
        warnings.append(WarningInfo(
            code="W_RVM_EXIT_NONZERO",
            message=f"psrmodel exited {run.exit_code} after producing a fit: "
                    f"{run.stderr_tail(200)}",
            severity="warning",
        ))

    residuals_artifact = None
    resid_glob = {
        "psi": ["psrmodel_psi_residuals.txt"],
        "stokes": ["psrmodel_QU_residuals.txt"],
    }.get(inp.residuals, [])
    prov = make_provenance(
        tool="rvm_fit",
        backend="psrmodel",
        backend_version=psr_info.version,
        params=inp.model_dump(mode="json"),
        started=started,
        duration_s=time.monotonic() - t0,
        command=argv,
    )
    parents = [resolved.artifact_id] if resolved.artifact_id else None
    for pattern in resid_glob:
        for extra in sorted(job_tmp.glob(pattern)):
            residuals_artifact = ctx.store.commit(
                src_path=extra,
                filename="rvm_psi_residuals.txt" if inp.residuals == "psi"
                else "rvm_qu_residuals.txt",
                kind=ArtifactKind.OTHER,
                format_name="text",
                provenance=prov,
                parents=parents,
            )
            break

    plot_artifact = None
    if inp.generate_plot:
        try:
            from ..plotting.polarization_plots import plot_polarization_profile

            ptmp = job_tmp / "plot"
            ptmp.mkdir(exist_ok=True)
            products = await load_products_for_plot(
                ctx, resolved.resolved, ptmp, "rvm_plot", tool_fn=_psrchive_tool)
            fit = {
                "psi0_deg": parsed.get("psi0_deg"),
                "phi0_deg": parsed.get("phi0_deg"),
                "alpha_deg": parsed.get("alpha_deg"),
                "beta_deg": parsed.get("beta_deg"),
                "zeta_deg": parsed.get("zeta_deg"),
            }
            out_path = ptmp / f"{resolved.resolved.stem}_rvm_fit.png"
            plot_polarization_profile(products, out_path, rvm=fit)
            plot_artifact = commit_plot(
                ctx, out_path, out_path.name, tool="rvm_fit",
                params={"plot": "rvm_polarization", **fit},
                parents=parents,
            )
        except Exception as exc:  # noqa: BLE001
            plot_warning(warnings, f"RVM fit plot unavailable: {exc}")

    progress("complete", 1.0)
    return RvmFitResult(
        psi0_deg=parsed.get("psi0_deg"),
        phi0_deg=parsed.get("phi0_deg"),
        alpha_deg=parsed.get("alpha_deg"),
        beta_deg=parsed.get("beta_deg"),
        zeta_deg=parsed.get("zeta_deg"),
        chisq=parsed.get("chisq"),
        nfree=parsed.get("nfree"),
        reduced_chisq=parsed.get("reduced_chisq"),
        residuals_artifact=residuals_artifact,
        plot_artifact=plot_artifact,
        warnings=warnings,
    )
