"""dedisperse (TOOLS.md 5.14): dspsr folding with DM from ephemeris or override."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from mcp.types import ToolAnnotations

from ..adapters import dspsr as dsa
from ..errors import ErrorCode, PsrmcpError
from ..execution.runner import CancelHook
from ..execution.workspace import utcnow
from ..models.common import ArtifactKind, WarningInfo
from ..models.inputs import DedisperseInput
from ..models.results import DedisperseResult, Dimensions
from ._common import AppContext, log_artifact_from_stderr, make_provenance
from .registry import ToolRegistry, ToolSpec
from . import catalog as catalog_tools
from . import archive as archive_tools

_DM_LINE = re.compile(r"^DM\s+([0-9.eE+-]+)", re.MULTILINE | re.IGNORECASE)


def _tempo2_runtime(ctx: AppContext) -> str:
    """tempo2 runtime directory: the env var takes precedence, otherwise it is
    derived from the configured tempo2 binary ($PREFIX/bin/tempo2 ->
    $PREFIX/tempo2). Two runtime layouts exist: T2runtime rsynced as directory
    contents (observed layout, with clock/ observatory/ etc.) or a T2runtime
    subdirectory."""
    from_env = os.environ.get("TEMPO2")
    if from_env:
        return from_env
    binary = ctx.cfg.backends.tempo2
    if binary:
        p = Path(binary).expanduser().resolve()
        for parent in p.parents:
            t2 = parent / "tempo2"
            if t2.is_dir() and any(
                (t2 / marker).exists()
                for marker in ("T2runtime", "clock.dat", "clock", "observatory", "ephemeris")
            ):
                return str(t2)
    return ""


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="dedisperse",
        description="Dedisperse and fold raw data or an archive with dspsr, producing a new archive artifact. "
                    "For a plain fold request call this tool once: nchan=1024 emits -F 1024:D, nbin sets -b, "
                    "cuda='0' runs on GPU (-cuda 0, much faster when CUDA is available), threads sets -t; "
                    "ephemeris is a .par path/artifact or pulsar name (auto-exported) unless dm_override is given. "
                    "The full dspsr option set is exposed: input handling (seek/total_seconds/fits_scale_offset/...), "
                    "memory and processing (ram_limit/minram_mb/cpu_cores/fft_library/...), dispersion removal "
                    "(filterbank_when/inverse_filterbank/taper/fft_length/rotation_measure/...), source and clock "
                    "overrides, spectral-kurtosis RFI (sk_zap/...), cyclic spectroscopy, detection (npol/ndim/"
                    "fourth_moment), folding (folding_period_s/reference_phase/predictor/...), time division "
                    "(single_archive/integration_length_s/turns/single_pulse/...), and output archive options "
                    "(archive_class/filename_convention/psrsh_jobs/...). Long task; supports async and cancellation.",
        input_model=DedisperseInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_run,
        long_task=True,
    ))


async def _run(ctx: AppContext, inp: DedisperseInput, progress) -> DedisperseResult:  # noqa: ANN001
    started = utcnow()
    t0 = time.monotonic()
    dspsr_info = await ctx.backends.require("dspsr")
    binary = ctx.backends.resolve("dspsr")
    if binary is None:
        raise PsrmcpError(ErrorCode.ENV_MISSING, "failed to resolve the dspsr path")

    source = ctx.resolver.resolve(inp.input, root=inp.root, what="input")

    # Ephemeris: artifact / par path / pulsar name; omitted entirely when
    # folding with dm_override only (DM falls back to the input header).
    par_artifact_id: str | None = None
    par_path = None
    if inp.ephemeris and inp.ephemeris.startswith("art_"):
        par_path = ctx.store.lookup_id(inp.ephemeris)
        if par_path is None:
            raise PsrmcpError(ErrorCode.NOT_FOUND, f"unknown artifact: {inp.ephemeris}")
        par_artifact_id = inp.ephemeris
    elif inp.ephemeris:
        try:
            resolved_par = ctx.resolver.resolve(inp.ephemeris, root=inp.root, what="ephemeris")
            par_path = resolved_par.resolved
            par_artifact_id = resolved_par.artifact_id
        except PsrmcpError as exc:
            if exc.code != ErrorCode.NOT_FOUND:
                raise
            # Treat as pulsar name: fetch and materialise a par artifact first.
            export = await catalog_tools._export(ctx, _export_input(inp.ephemeris), progress)
            par_path = ctx.store.lookup_id(export.artifact.artifact_id)
            par_artifact_id = export.artifact.artifact_id

    dm = inp.dm_override
    dm_source = "override"
    if dm is None and par_path is not None:
        m = _DM_LINE.search(par_path.read_text(encoding="utf-8", errors="replace"))
        if m:
            dm = float(m.group(1))
            dm_source = "ephemeris"
    if dm is None:
        # Last resort: the DM recorded in the input archive header.
        meta = await _vap_meta(ctx, source.resolved)
        dm = meta.get("archive_dm")
        dm_source = "input_header"
    if dm is None:
        raise PsrmcpError(
            ErrorCode.EPHEMERIS_MISMATCH,
            "cannot determine DM: no DM line in the ephemeris and no DM in the input header",
            hint="provide a .par containing DM, or set it explicitly via dm_override",
        )

    warnings: list[WarningInfo] = []
    if inp.dm_override is not None:
        warnings.append(WarningInfo(
            code="W_DM_OVERRIDE",
            message=f"DM explicitly overridden to {dm:.6f} (source: {dm_source})",
            severity="warning",
        ))
    if inp.mode == "coherent" and source.resolved.suffix.lower() == ".fil":
        warnings.append(WarningInfo(
            code="W_COHERENT_UNAVAILABLE",
            message="filterbank input only supports incoherent dedispersion; mode=coherent is ignored",
            severity="warning",
        ))

    out_ext = "fits" if inp.output_format == "psrfits" else "ar"
    job_tmp = ctx.ws.new_job_tmp(f"dspsr_{int(time.time() * 1000)}")
    argv = dsa.dedisperse_cmd(
        binary,
        str(source.resolved),
        dm=dm,
        nbin=inp.nbin,
        nchan=inp.nchan,
        out_prefix=str(job_tmp / "dedispersed"),
        out_ext=out_ext,
        threads=min(inp.threads, ctx.cfg.limits.max_threads) if inp.threads else None,
        ephemeris=str(par_path) if par_path is not None else None,
        cuda=inp.cuda,
        chan_dedisperse=(inp.mode == "coherent"
                         and source.resolved.suffix.lower() != ".fil"),
        filterbank_when=inp.filterbank_when,
        filterbank_freq_res=inp.filterbank_freq_res,
        extra_args=dsa.option_args(inp.model_dump(mode="json")),
    )
    progress("dedispersing", 0.2)
    run = await ctx.runner.run(
        argv,
        cwd=job_tmp,
        env={"TEMPO2": _tempo2_runtime(ctx)},
        timeout_s=ctx.cfg.server.job_timeout_s,
        cancel=CancelHook(),
    )
    progress("writing", 0.8)
    produced = sorted(p for p in job_tmp.glob(f"*.{out_ext}") if p.is_file())
    if run.exit_code != 0 or not produced:
        log_id = log_artifact_from_stderr(ctx, job_key="dspsr", stderr=run.stderr_tail(), argv=argv)
        detail = f"exit code {run.exit_code}" if run.exit_code != 0 else "exit code 0 but no file produced"
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"dspsr failed ({detail}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )
    log_id = log_artifact_from_stderr(ctx, job_key="dspsr", stderr=run.stderr_tail(), argv=argv)

    nsub = inp.nsubint or 0
    dims = Dimensions(nsubint=nsub, nchan=inp.nchan or 0, npol=0, nbin=inp.nbin or 0)
    meta = await _vap_meta(ctx, produced[0])
    if meta:
        dims = Dimensions(
            nsubint=int(meta.get("nsubint") or dims.nsubint),
            nchan=int(meta.get("nchan") or dims.nchan),
            npol=int(meta.get("npol") or 0),
            nbin=int(meta.get("nbin") or dims.nbin),
        )

    prov = make_provenance(
        tool="dedisperse",
        backend="dspsr",
        backend_version=dspsr_info.version,
        params=inp.model_dump(mode="json") | {"dm_resolved": dm, "dm_source": dm_source},
        started=started,
        duration_s=time.monotonic() - t0,
        command=argv,
    )
    parents = [p for p in (source.artifact_id, par_artifact_id) if p]
    artifacts = []
    for i, path in enumerate(produced):
        if i == 0 and inp.output_name:
            filename = f"{inp.output_name}.{out_ext}"
        else:
            filename = path.name
        artifacts.append(ctx.store.commit(
            src_path=path,
            filename=filename,
            kind=ArtifactKind.ARCHIVE,
            format_name="PSRFITS" if out_ext == "fits" else "PSRARCHIVE",
            provenance=prov,
            parents=parents,
        ))
    progress("complete", 1.0)
    return DedisperseResult(
        artifact=artifacts[0],
        artifacts=artifacts,
        dm_used=dm,
        dimensions=dims,
        duration_s=time.monotonic() - t0,
        log_artifact=log_id,
        warnings=warnings,
    )


async def _vap_meta(ctx: AppContext, path: Path) -> dict:
    from ..adapters import psrchive as psa

    try:
        binary = archive_tools._tool(ctx, "vap")
        run = await ctx.runner.run(psa.vap_cmd(binary, str(path)), timeout_s=120.0)
        return psa.parse_vap(run.stdout_text)
    except PsrmcpError:
        return {}


def _export_input(name: str):
    from ..models.inputs import EphemerisExportInput

    return EphemerisExportInput(pulsar=name)
