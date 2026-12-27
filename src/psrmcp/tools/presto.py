"""PRESTO search-mode tools: rfifind, prepdata, accelsearch,
single_pulse_search, prepfold and the composite search_mode_process.

All outputs are immutable artifacts; inputs are never modified. Long-running
tools support execution_mode=auto/async/sync and cancellation through the
standard tool registry. Barycentering with classic tempo is opt-in
(barycenter/topocentric=False): the default uses PRESTO's -nobary/-topo so
the tools work without a tempo runtime.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import time
from pathlib import Path

from mcp.types import ToolAnnotations

from ..adapters import presto as pa
from ..errors import ErrorCode, PsrmcpError, env_missing, format_unsupported, invalid_input
from ..execution.runner import CancelHook
from ..execution.workspace import utcnow
from ..models.common import ArtifactKind, WarningInfo
from ..models.inputs import (
    PrestoAccelsearchInput,
    PrestoCandidatePlotInput,
    PrestoPrefoldInput,
    PrestoPrepdataInput,
    PrestoRfifindInput,
    PrestoSinglePulseSearchInput,
    SearchModeProcessInput,
)
from ..models.results import (
    PipelineStepReport,
    PipelineStepStatus,
    PrestoAccelsearchResult,
    PrestoAccelFile,
    PrestoBestProfile,
    PrestoCandidate,
    PrestoCandidatePlotResult,
    PrestoPrefoldResult,
    PrestoPrepdataResult,
    PrestoRfifindResult,
    PrestoSinglePulseEvent,
    PrestoSinglePulseSearchResult,
    SearchModeProcessResult,
)
from ._common import AppContext, log_artifact_from_stderr, make_provenance
from .registry import ToolRegistry, ToolSpec

_MAX_INLINE_CANDIDATES = 100
_MAX_INLINE_EVENTS = 200


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="presto_rfifind",
        description="PRESTO rfifind: build a time/frequency RFI mask for search-mode raw data "
                    "(.fil filterbank or .fits PSRFITS). Returns the binary .mask artifact "
                    "(for presto_prepdata/presto_prepfold mask=...), its parsed zap summary and "
                    "a PostScript mask plot. Long task; supports async and cancellation.",
        input_model=PrestoRfifindInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_rfifind,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="presto_prepdata",
        description="PRESTO prepdata: dedisperse search-mode raw data (.fil/.fits) at a DM into "
                    "a floating-point time series (.dat/.sdat) plus metadata (.inf), optionally "
                    "applying an rfifind mask, downsampling or zero-DM removal. Outputs both "
                    "artifacts for presto_accelsearch / presto_single_pulse_search / "
                    "presto_prepfold. Long task; supports async and cancellation.",
        input_model=PrestoPrepdataInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_prepdata,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="presto_accelsearch",
        description="PRESTO accelsearch: Fourier-domain periodic/acceleration search on a "
                    "dedispersed time series (.dat/.sdat + .inf). Returns parsed candidates "
                    "sorted by sigma, a JSON candidate artifact, the raw ACCEL text tables and "
                    "the binary .cand artifact (accel_file_artifact) to pass to "
                    "presto_prepfold(accel_file=..., accel_cand=...). Long task; supports async "
                    "and cancellation.",
        input_model=PrestoAccelsearchInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_accelsearch,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="presto_single_pulse_search",
        description="PRESTO single_pulse_search.py: search a dedispersed time series (.dat/.sdat + "
                    ".inf) for single pulses. Returns parsed events sorted by sigma (top 200), "
                    "the raw .singlepulse table and a JSON events artifact. Long task; supports "
                    "async and cancellation.",
        input_model=PrestoSinglePulseSearchInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_single_pulse_search,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="presto_prepfold",
        description="PRESTO prepfold: fold search-mode raw data (.fil/.fits) or a time series "
                    "(.dat/.sdat) at a known period (period_s/period_dot) or an accelsearch "
                    "candidate (accel_file=<binary .cand artifact> + accel_cand=<1-based "
                    "number>). Returns a folded .pfd archive artifact, the parsed .bestprof "
                    "header (period, DM, reduced chi^2, noise sigma, ...), the .bestprof text "
                    "artifact and a PostScript plot artifact. Long task; supports async and "
                    "cancellation.",
        input_model=PrestoPrefoldInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_prepfold,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="presto_candidate_plot",
        description="Generate a PRESTO candidate diagnostic image from a folded candidate "
                    "(.pfd and/or .bestprof artifact/path). Reuses PRESTO's own .pfd.ps "
                    "candidate plot when available (converted to PNG/PDF with Ghostscript + "
                    "pdftoppm, upright layout); otherwise renders the best profile and "
                    "statistics with matplotlib. Returns a plot artifact (PNG by default).",
        input_model=PrestoCandidatePlotInput,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_candidate_plot,
    ))
    reg.add(ToolSpec(
        name="search_mode_process",
        description="One-call PRESTO search-mode pipeline. With dm=<value>: single-DM "
                    "targeted search (rfifind -> prepdata -> accelsearch -> single_pulse_search "
                    "-> prepfold best candidate). Without dm: blind DM search (rfifind -> "
                    "prepsubband over dm_min..dm_max/dm_step (auto step from the data header) -> "
                    "parallel per-DM accelsearch + single_pulse_search (workers default "
                    "limits.max_threads) -> candidates aggregated/deduped by sigma -> prepfold "
                    "the best candidate at its DM). Input is .fil/.fits; "
                    "returns per-step statuses, candidate lists, single-pulse events, folded "
                    "archive, best-profile stats and candidate PNG plot. Long task; supports "
                    "async and cancellation.",
        input_model=SearchModeProcessInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_search_mode_process,
        long_task=True,
    ))


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------

def _tool(ctx: AppContext, name: str) -> str:
    path = ctx.backends.resolve_presto_tool(name)
    if path is None:
        raise env_missing("presto", f"PRESTO tool {name} not found")
    return path


def _presto_env(ctx: AppContext) -> dict[str, str]:
    """Runtime env PRESTO C tools expect (PRESTO data dir + PGPLOT_DIR)."""
    env: dict[str, str] = {}
    current = os.environ.get("PRESTO")
    if not (current and (Path(current) / "lib" / "pulsars.cat").is_file()):
        tool = ctx.backends.resolve_presto_tool("accelsearch")
        if tool:
            prefix = Path(tool).resolve().parent.parent
            for cand in (prefix, prefix.parent / "src" / "presto", prefix.parent / "presto"):
                if (cand / "lib" / "pulsars.cat").is_file():
                    env["PRESTO"] = str(cand)
                    break
    if not os.environ.get("PGPLOT_DIR"):
        bases: list[Path] = []
        for tool_name in ("prepfold",):
            tool = ctx.backends.resolve_presto_tool(tool_name)
            if tool:
                bases.append(Path(tool).resolve().parent.parent)
        if ctx.cfg.backends.psrchive_bin:
            bases.append(Path(str(ctx.cfg.backends.psrchive_bin)).expanduser().resolve().parent.parent)
        for base in bases:
            cand = base / "pgplot"
            if cand.is_dir():
                env["PGPLOT_DIR"] = str(cand)
                break
    return env


def _safe_stem(name: str | None, default: str) -> str:
    stem = Path(name).stem if name else default
    stem = re.sub(r"[^A-Za-z0-9_.+-]+", "_", stem).strip("._-")
    if not stem or stem.startswith("-"):
        stem = default
    return stem[:64]


def _label(name: str | None, default: str) -> str:
    stem = _safe_stem(name, default)
    return stem


def _raw_format(path: Path) -> str:
    fmt = pa.raw_data_format(path)
    if fmt is None:
        raise format_unsupported(
            f"unsupported search-mode input: {path.name}",
            hint="expected .fil (SIGPROC filterbank) or .fits (PSRFITS)",
        )
    return fmt


def _parents(*ids: str | None) -> list[str] | None:
    out = [i for i in ids if i]
    return out or None


def _commit_log(ctx: AppContext, *, job_key: str, run, argv: list[str]) -> str:
    return log_artifact_from_stderr(
        ctx, job_key=job_key,
        stderr=(run.stderr_tail() + "\n" + run.stdout_text[-2000:]).strip(),
        argv=argv,
    )


async def _render_ps_plot(
    ctx: AppContext, ps_input: Path, job_tmp: Path, label: str, *,
    fmt: str = "png", resolution: int = 120,
) -> tuple[Path | None, list[str], str | None]:
    """Convert a PRESTO candidate PostScript plot to PNG/PDF.

    PS -> PDF via Ghostscript (preserves the page orientation metadata) and
    PDF -> PNG via pdftoppm; returns (output_path, recorded_argv, error)."""
    gs_bin = shutil.which("gs")
    if not gs_bin:
        return None, [], "gs not found"
    pdf_path = job_tmp / f"{label}.pdf"
    gs_argv = pa.ps_to_pdf_cmd(gs_bin, str(ps_input), str(pdf_path))
    gs_run = await ctx.runner.run(
        gs_argv, cwd=job_tmp, timeout_s=min(300.0, ctx.cfg.server.job_timeout_s))
    if gs_run.exit_code != 0 or not pdf_path.is_file():
        return None, gs_argv, f"Ghostscript failed (exit {gs_run.exit_code})"
    if fmt == "pdf":
        return pdf_path, gs_argv, None
    pdftoppm_bin = shutil.which("pdftoppm")
    if not pdftoppm_bin:
        return None, gs_argv, "pdftoppm not found"
    prefix = job_tmp / label
    pop_argv = pa.pdf_to_png_cmd(
        pdftoppm_bin, str(pdf_path), str(prefix), resolution=resolution)
    pop_run = await ctx.runner.run(
        pop_argv, cwd=job_tmp, timeout_s=min(300.0, ctx.cfg.server.job_timeout_s))
    png_path = Path(str(prefix) + ".png")
    if pop_run.exit_code != 0 or not png_path.is_file():
        return None, gs_argv + ["&&"] + pop_argv, f"pdftoppm failed (exit {pop_run.exit_code})"
    return png_path, gs_argv + ["&&"] + pop_argv, None


def _stage_time_series(
    ctx: AppContext,
    dat_ref: str,
    inf_ref: str | None,
    *,
    root: str | None,
    job_tmp: Path,
    stem: str,
) -> tuple[Path, Path, Path, str | None, str | None]:
    """Copy a .dat/.sdat + .inf pair into job_tmp under a common stem."""
    dat_res = ctx.resolver.resolve(dat_ref, root=root, what="dat")
    dat_path = dat_res.resolved
    suf = dat_path.suffix.lower()
    if suf not in (".dat", ".sdat"):
        raise invalid_input(
            f"dat must be a .dat or .sdat time series (got {dat_path.name})",
            hint="create one with presto_prepdata",
        )
    if inf_ref:
        inf_res = ctx.resolver.resolve(inf_ref, root=root, what="inf")
        inf_path = inf_res.resolved
        if inf_path.suffix.lower() != ".inf":
            raise invalid_input(f"inf must be a .inf metadata file (got {inf_path.name})")
        inf_art = inf_res.artifact_id
    else:
        sibling = dat_path.with_suffix(".inf")
        if not sibling.is_file():
            raise invalid_input(
                "a matching .inf file is required alongside the time series",
                hint="pass inf=<presto_prepdata inf_artifact> when dat is an artifact ID",
            )
        inf_path = sibling
        inf_art = None
    local_dat = job_tmp / f"{stem}{suf}"
    local_inf = job_tmp / f"{stem}.inf"
    shutil.copy2(dat_path, local_dat)
    shutil.copy2(inf_path, local_inf)
    return local_dat, dat_res.resolved, inf_path, dat_res.artifact_id, inf_art


# ---------------------------------------------------------------------------
# presto_rfifind
# ---------------------------------------------------------------------------

async def _rfifind(ctx: AppContext, inp: PrestoRfifindInput, progress) -> PrestoRfifindResult:
    started = utcnow()
    t0 = time.monotonic()
    presto_info = await ctx.backends.require("presto")
    binary = _tool(ctx, "rfifind")
    resolved = ctx.resolver.resolve(inp.input, root=inp.root, what="input")
    data_format = _raw_format(resolved.resolved)

    job_tmp = ctx.ws.new_job_tmp(f"presto_rfi_{time.time_ns()}")
    # Relative output root (cwd is job_tmp): PRESTO's PGPLOT PostScript output
    # mangles long absolute plot paths, so keep the -o root short.
    out_prefix = "rfifind"
    argv = pa.rfifind_cmd(
        binary, str(resolved.resolved), out_prefix,
        data_format=data_format, time_s=inp.time_s, blocks=inp.blocks,
        clip_sigma=inp.clip_sigma, zerodm=inp.zerodm,
        threads=min(inp.threads, ctx.cfg.limits.max_threads) if inp.threads else None,
    )
    progress("rfifind", 0.2)
    run = await ctx.runner.run(
        argv, cwd=job_tmp, env=_presto_env(ctx),
        timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook(),
    )
    if run.exit_code != 0:
        log_id = _commit_log(ctx, job_key="presto_rfifind", run=run, argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"rfifind failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )
    mask_path = job_tmp / "rfifind_rfifind.mask"
    if not mask_path.is_file():
        log_id = _commit_log(ctx, job_key="presto_rfifind", run=run, argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            "rfifind completed but produced no .mask file",
            log_artifact_id=log_id,
        )

    prov = make_provenance(
        tool="presto_rfifind", backend="presto", backend_version=presto_info.version,
        params=inp.model_dump(mode="json"), started=started,
        duration_s=time.monotonic() - t0, command=argv,
    )
    parents = _parents(resolved.artifact_id)
    mask_info: dict | None = None
    warnings: list[WarningInfo] = []
    try:
        mask_info = pa.parse_mask_bytes(mask_path.read_bytes())
    except OSError:
        mask_info = None
    if mask_info is None:
        warnings.append(WarningInfo(
            code="W_PRESTO_MASK_UNPARSED",
            message="the rfifind mask was produced but its header could not be parsed",
            severity="info",
        ))
    mask_ref = ctx.store.commit(
        src_path=mask_path, filename=mask_path.name, kind=ArtifactKind.MASK,
        format_name="presto_mask", provenance=prov, parents=parents,
    )
    # prepdata/prepfold's read_mask -> determine_padvals opens "<root>.stats"
    # next to the mask file (chkfopen exits if missing): keep the companion
    # stats file in the same artifact directory as the mask.
    stats_path = job_tmp / "rfifind_rfifind.stats"
    mask_art_path = ctx.store.lookup_id(mask_ref.artifact_id)
    if stats_path.is_file() and mask_art_path is not None:
        shutil.copy2(stats_path, mask_art_path.parent / stats_path.name)

    inf_ref = None
    inf_path = job_tmp / "rfifind_rfifind.inf"
    if inf_path.is_file():
        inf_ref = ctx.store.commit(
            src_path=inf_path, filename=inf_path.name, kind=ArtifactKind.OTHER,
            format_name="presto_inf", provenance=prov, parents=parents,
        )
    plot_id = None
    ps_id = None
    ps_path = job_tmp / "rfifind_rfifind.ps"
    if ps_path.is_file():
        out_path, conv_argv, conv_err = await _render_ps_plot(
            ctx, ps_path, job_tmp, "rfifind_rfifind", fmt=inp.plot_format, resolution=120)
        if out_path is not None:
            backend = "ghostscript" if inp.plot_format == "pdf" else "ghostscript+pdftoppm"
            plot_prov = make_provenance(
                tool="presto_rfifind", backend=backend,
                backend_version=presto_info.version,
                params=inp.model_dump(mode="json"), started=started,
                duration_s=time.monotonic() - t0, command=conv_argv,
            )
            plot_id = ctx.store.commit(
                src_path=out_path, filename=f"rfifind_rfifind.{inp.plot_format}",
                kind=ArtifactKind.PLOT, format_name=inp.plot_format,
                provenance=plot_prov, parents=parents,
            ).artifact_id
            if inp.keep_ps:
                ps_id = ctx.store.commit(
                    src_path=ps_path, filename=ps_path.name, kind=ArtifactKind.PLOT,
                    format_name="ps", provenance=prov, parents=parents,
                ).artifact_id
        else:
            is_missing = conv_err in ("gs not found", "pdftoppm not found")
            warnings.append(WarningInfo(
                code="W_PRESTO_GS_MISSING" if is_missing else "W_PRESTO_PNG_CONVERSION_FAILED",
                message=(f"{conv_err}: returning the rfifind mask PostScript plot instead of "
                         f"{inp.plot_format.upper()}"
                         if is_missing else
                         f"could not convert the rfifind mask .ps plot to {inp.plot_format.upper()} "
                         "(Ghostscript + pdftoppm); returning the PostScript artifact"),
                severity="info",
            ))
            ps_id = ctx.store.commit(
                src_path=ps_path, filename=ps_path.name, kind=ArtifactKind.PLOT,
                format_name="ps", provenance=prov, parents=parents,
            ).artifact_id
            plot_id = ps_id

    from ..models.results import PrestoMaskInfo
    mask_model = PrestoMaskInfo(
        n_channels=mask_info["n_channels"], n_intervals=mask_info["n_intervals"],
        mjd=mask_info["mjd"], time_sigma=mask_info["time_sigma"],
        freq_sigma=mask_info["freq_sigma"], zap_channels=mask_info["zap_channels"],
        zap_intervals=mask_info["zap_intervals"],
        n_channels_zapped=mask_info["n_channels_zapped"],
        n_intervals_zapped=mask_info["n_intervals_zapped"],
    ) if mask_info is not None else None
    progress("rfifind", 1.0)
    return PrestoRfifindResult(
        mask_artifact=mask_ref, inf_artifact=inf_ref, plot_artifact=plot_id,
        ps_artifact=ps_id, mask=mask_model,
        duration_s=time.monotonic() - t0, warnings=warnings,
    )


# ---------------------------------------------------------------------------
# presto_prepdata
# ---------------------------------------------------------------------------

async def _prepdata(ctx: AppContext, inp: PrestoPrepdataInput, progress) -> PrestoPrepdataResult:
    started = utcnow()
    t0 = time.monotonic()
    presto_info = await ctx.backends.require("presto")
    binary = _tool(ctx, "prepdata")
    resolved = ctx.resolver.resolve(inp.input, root=inp.root, what="input")
    data_format = _raw_format(resolved.resolved)

    mask_path: str | None = None
    mask_art: str | None = None
    if inp.mask:
        mres = ctx.resolver.resolve(inp.mask, root=inp.root, what="mask")
        mask_path = str(mres.resolved)
        mask_art = mres.artifact_id

    job_tmp = ctx.ws.new_job_tmp(f"presto_prep_{time.time_ns()}")
    out_prefix = "ts"
    argv = pa.prepdata_cmd(
        binary, str(resolved.resolved), out_prefix, dm=inp.dm,
        data_format=data_format, mask=mask_path, downsamp=inp.downsamp,
        numout=inp.numout, shorts=inp.shorts, barycenter=inp.barycenter,
        zerodm=inp.zerodm,
        threads=min(inp.threads, ctx.cfg.limits.max_threads) if inp.threads else None,
    )
    progress("prepdata", 0.2)
    run = await ctx.runner.run(
        argv, cwd=job_tmp, env=_presto_env(ctx),
        timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook(),
    )
    if run.exit_code != 0:
        log_id = _commit_log(ctx, job_key="presto_prepdata", run=run, argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"prepdata failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )
    ext = ".sdat" if inp.shorts else ".dat"
    dat_path = job_tmp / f"ts{ext}"
    inf_path = job_tmp / "ts.inf"
    if not dat_path.is_file() or not inf_path.is_file():
        log_id = _commit_log(ctx, job_key="presto_prepdata", run=run, argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"prepdata completed but did not produce ts{ext} + ts.inf",
            log_artifact_id=log_id,
        )
    stats = pa.parse_prepdata_stats(run.stdout_text + "\n" + run.stderr_text)
    label = _label(inp.output_name, f"prepdata_dm{inp.dm:g}")
    prov = make_provenance(
        tool="presto_prepdata", backend="presto", backend_version=presto_info.version,
        params=inp.model_dump(mode="json"), started=started,
        duration_s=time.monotonic() - t0, command=argv,
    )
    parents = _parents(resolved.artifact_id, mask_art)
    dat_ref = ctx.store.commit(
        src_path=dat_path, filename=f"{label}{ext}", kind=ArtifactKind.OTHER,
        format_name=f"presto_{ext.lstrip('.')}", provenance=prov, parents=parents,
    )
    inf_ref = ctx.store.commit(
        src_path=inf_path, filename=f"{label}.inf", kind=ArtifactKind.OTHER,
        format_name="presto_inf", provenance=prov,
        parents=_parents(dat_ref.artifact_id, *(parents or [])),
    )
    progress("prepdata", 1.0)
    warnings: list[WarningInfo] = []
    if inp.barycenter:
        warnings.append(WarningInfo(
            code="W_PRESTO_BARYCENTER",
            message="barycentering requested; it requires the classic tempo binary and "
                    "runtime data on PATH/under $TEMPO",
            severity="info",
        ))
    return PrestoPrepdataResult(
        dat_artifact=dat_ref, inf_artifact=inf_ref, dm=inp.dm,
        n_samples=stats.get("n_samples"), n_padding_samples=stats.get("n_padding_samples"),
        mean=stats.get("mean"), std=stats.get("std"),
        min_value=stats.get("min_value"), max_value=stats.get("max_value"),
        duration_s=time.monotonic() - t0, warnings=warnings,
    )


# ---------------------------------------------------------------------------
# presto_accelsearch
# ---------------------------------------------------------------------------

async def _accelsearch(ctx: AppContext, inp: PrestoAccelsearchInput, progress) -> PrestoAccelsearchResult:
    started = utcnow()
    t0 = time.monotonic()
    presto_info = await ctx.backends.require("presto")
    binary = _tool(ctx, "accelsearch")
    job_tmp = ctx.ws.new_job_tmp(f"presto_accel_{time.time_ns()}")
    default_stem = _safe_stem(inp.output_name, "search")
    local_dat, dat_path, _inf_path, dat_art, inf_art = _stage_time_series(
        ctx, inp.dat, inp.inf, root=inp.root, job_tmp=job_tmp, stem=default_stem)
    stem = local_dat.stem

    argv = pa.accelsearch_cmd(
        binary, str(local_dat), numharm=inp.numharm, zmax=inp.zmax, wmax=inp.wmax,
        sigma=inp.sigma, rlo=inp.rlo, rhi=inp.rhi, flo=inp.flo, fhi=inp.fhi,
        threads=min(inp.threads, ctx.cfg.limits.max_threads) if inp.threads else None,
        noharmpolish=inp.noharmpolish, noharmremove=inp.noharmremove,
    )
    progress("accelsearch", 0.2)
    run = await ctx.runner.run(
        argv, cwd=job_tmp, env=_presto_env(ctx),
        timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook(),
    )
    if run.exit_code != 0:
        log_id = _commit_log(ctx, job_key="presto_accelsearch", run=run, argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"accelsearch failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )

    text_files = sorted(
        p for p in job_tmp.glob(f"{stem}_ACCEL*")
        if p.is_file() and not p.name.endswith((".cand", ".ps"))
        and re.match(rf"^{re.escape(stem)}_ACCEL_\d+$", p.name)
    )
    prov = make_provenance(
        tool="presto_accelsearch", backend="presto", backend_version=presto_info.version,
        params=inp.model_dump(mode="json"), started=started,
        duration_s=time.monotonic() - t0, command=argv,
    )
    parents = _parents(dat_art, inf_art)
    candidate_files: list[PrestoAccelFile] = []
    all_candidates: list[PrestoCandidate] = []
    json_files: list[dict] = []
    warnings: list[WarningInfo] = []
    for txt in text_files:
        raw_text = txt.read_text(encoding="utf-8", errors="replace")
        parsed = pa.parse_accel_candidates(raw_text, source_file=txt.name)
        cands = [PrestoCandidate(**c) for c in parsed]
        # ensure source_file reflects the candidate group
        for c in cands:
            c.source_file = txt.name
        text_ref = ctx.store.commit(
            src_path=txt, filename=txt.name, kind=ArtifactKind.OTHER,
            format_name="presto_accel", provenance=prov, parents=parents,
        )
        cand_path = txt.with_name(txt.name + ".cand")
        cand_ref = None
        if cand_path.is_file():
            cand_ref = ctx.store.commit(
                src_path=cand_path, filename=cand_path.name, kind=ArtifactKind.OTHER,
                format_name="presto_cand", provenance=prov, parents=_parents(text_ref.artifact_id, *(parents or [])),
            )
        candidate_files.append(PrestoAccelFile(
            text_artifact=text_ref, cand_artifact=cand_ref, candidates=cands,
        ))
        all_candidates.extend(cands)
        json_files.append({
            "text_file": txt.name,
            "candidates": [c.model_dump(mode="json") for c in cands],
        })

    all_candidates.sort(key=lambda c: (-c.sigma, c.source_file or "", c.candidate_number))
    n_candidates = len(all_candidates)
    best_candidate = all_candidates[0] if all_candidates else None
    accel_file_ref = None
    accel_text_ref = None
    if best_candidate is not None:
        for cf in candidate_files:
            if cf.text_artifact.path and Path(cf.text_artifact.path).name == best_candidate.source_file:
                accel_file_ref = cf.cand_artifact
                accel_text_ref = cf.text_artifact
                break
        if accel_file_ref is None:
            for cf in candidate_files:
                if cf.cand_artifact is not None:
                    accel_file_ref = cf.cand_artifact
                    accel_text_ref = cf.text_artifact
                    break
        if accel_file_ref is None:
            warnings.append(WarningInfo(
                code="W_PRESTO_NO_CAND_FILE",
                message="accelsearch produced candidate tables but no binary .cand file for prepfold",
                severity="warning",
            ))
    if n_candidates == 0:
        warnings.append(WarningInfo(
            code="W_PRESTO_NO_CANDIDATES",
            message="accelsearch found no periodic candidates at the requested sigma threshold",
            severity="info",
        ))

    payload = {
        "dat": dat_path.name,
        "numharm": inp.numharm, "zmax": inp.zmax, "wmax": inp.wmax,
        "sigma": inp.sigma, "n_candidates": n_candidates,
        "candidate_files": json_files,
    }
    candidates_ref = ctx.store.commit_text(
        text=json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        filename=f"{stem}_candidates.json", kind=ArtifactKind.JSON,
        format_name="json", provenance=prov, parents=parents,
    )
    progress("accelsearch", 1.0)
    return PrestoAccelsearchResult(
        candidate_files=candidate_files,
        candidates_artifact=candidates_ref,
        accel_file_artifact=accel_file_ref,
        accel_text_artifact=accel_text_ref,
        candidates=all_candidates[:_MAX_INLINE_CANDIDATES],
        best_candidate=best_candidate,
        n_candidates=n_candidates,
        duration_s=time.monotonic() - t0,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# presto_single_pulse_search
# ---------------------------------------------------------------------------

async def _single_pulse_search(
    ctx: AppContext, inp: PrestoSinglePulseSearchInput, progress
) -> PrestoSinglePulseSearchResult:
    started = utcnow()
    t0 = time.monotonic()
    presto_info = await ctx.backends.require("presto")
    python_exe = await ctx.backends.presto_python()
    script = _tool(ctx, "single_pulse_search.py")
    job_tmp = ctx.ws.new_job_tmp(f"presto_sps_{time.time_ns()}")
    stem = _safe_stem(inp.output_name, "search")
    local_dat, dat_path, _inf_path, dat_art, inf_art = _stage_time_series(
        ctx, inp.dat, inp.inf, root=inp.root, job_tmp=job_tmp, stem=stem)
    stem = local_dat.stem

    argv = pa.single_pulse_search_cmd(
        python_exe, script, str(local_dat),
        threshold=inp.threshold, maxwidth_s=inp.maxwidth_s,
        fast=inp.fast, nobadblocks=inp.nobadblocks,
    )
    progress("single_pulse_search", 0.2)
    run = await ctx.runner.run(
        argv, cwd=job_tmp, env=_presto_env(ctx),
        timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook(),
    )
    if run.exit_code != 0:
        log_id = _commit_log(ctx, job_key="presto_single_pulse_search", run=run, argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"single_pulse_search.py failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )

    sp_path = job_tmp / f"{stem}.singlepulse"
    sp_gz = job_tmp / f"{stem}.singlepulse.gz"
    warnings: list[WarningInfo] = []
    events: list[PrestoSinglePulseEvent] = []
    raw_text = ""
    if sp_gz.is_file():
        import gzip
        raw_text = gzip.decompress(sp_gz.read_bytes()).decode("utf-8", errors="replace")
    elif sp_path.is_file():
        raw_text = sp_path.read_text(encoding="utf-8", errors="replace")
    else:
        warnings.append(WarningInfo(
            code="W_PRESTO_NO_SINGLEPULSE_FILE",
            message="single_pulse_search.py completed but produced no .singlepulse output",
            severity="warning",
        ))
    for row in pa.parse_singlepulse(raw_text):
        events.append(PrestoSinglePulseEvent(
            dm=row["dm"], sigma=row["sigma"], time_s=row["time_s"],
            sample=row["sample"], downfactor=row["downfactor"],
        ))
    events.sort(key=lambda e: -e.sigma)
    n_events = len(events)
    max_sigma = events[0].sigma if events else None
    if n_events == 0:
        warnings.append(WarningInfo(
            code="W_PRESTO_NO_SINGLE_PULSES",
            message="single_pulse_search.py found no single pulses above threshold",
            severity="info",
        ))

    prov = make_provenance(
        tool="presto_single_pulse_search", backend="presto",
        backend_version=presto_info.version,
        params=inp.model_dump(mode="json"), started=started,
        duration_s=time.monotonic() - t0, command=argv,
    )
    parents = _parents(dat_art, inf_art)
    sp_ref = None
    if sp_path.is_file():
        sp_ref = ctx.store.commit(
            src_path=sp_path, filename=f"{stem}.singlepulse", kind=ArtifactKind.OTHER,
            format_name="presto_singlepulse", provenance=prov, parents=parents,
        )
    payload = {
        "dat": dat_path.name, "threshold": inp.threshold,
        "n_events": n_events, "events": [e.model_dump(mode="json") for e in events],
    }
    events_ref = ctx.store.commit_text(
        text=json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        filename=f"{stem}_singlepulse_events.json", kind=ArtifactKind.JSON,
        format_name="json", provenance=prov, parents=parents,
    )
    progress("single_pulse_search", 1.0)
    return PrestoSinglePulseSearchResult(
        singlepulse_artifact=sp_ref, events_artifact=events_ref,
        events=events[:_MAX_INLINE_EVENTS], n_events=n_events, max_sigma=max_sigma,
        duration_s=time.monotonic() - t0, warnings=warnings,
    )


# ---------------------------------------------------------------------------
# presto_prepfold
# ---------------------------------------------------------------------------

async def _prepfold(ctx: AppContext, inp: PrestoPrefoldInput, progress) -> PrestoPrefoldResult:
    started = utcnow()
    t0 = time.monotonic()
    presto_info = await ctx.backends.require("presto")
    binary = _tool(ctx, "prepfold")
    resolved = ctx.resolver.resolve(inp.input, root=inp.root, what="input")
    data_format = pa.raw_data_format(resolved.resolved)
    if data_format is None and resolved.resolved.suffix.lower() not in (".dat", ".sdat"):
        raise format_unsupported(
            f"unsupported prepfold input: {resolved.resolved.name}",
            hint="expected .fil, .fits, .dat or .sdat",
        )
    mask_path: str | None = None
    mask_art: str | None = None
    if inp.mask:
        mres = ctx.resolver.resolve(inp.mask, root=inp.root, what="mask")
        mask_path = str(mres.resolved)
        mask_art = mres.artifact_id

    job_tmp = ctx.ws.new_job_tmp(f"presto_fold_{time.time_ns()}")
    accel_local: str | None = None
    accel_art: str | None = None
    inf_art: str | None = None
    if inp.accel_file:
        ares = ctx.resolver.resolve(inp.accel_file, root=inp.root, what="accel_file")
        if ares.resolved.suffix.lower() != ".cand":
            raise invalid_input(
                f"accel_file must be a binary .cand file (got {ares.resolved.name})",
                hint="pass accel_file_artifact from presto_accelsearch (not the text ACCEL table)",
            )
        accel_local_path = job_tmp / ares.resolved.name
        shutil.copy2(ares.resolved, accel_local_path)
        accel_local = str(accel_local_path)
        accel_art = ares.artifact_id
        # prepfold locates candidate metadata by replacing the _ACCEL... part of
        # the accel file name with .inf; stage the matching .inf alongside it.
        base = re.split(r"_ACCEL", ares.resolved.name)[0]
        inf_src: Path | None = None
        if inp.inf:
            ires = ctx.resolver.resolve(inp.inf, root=inp.root, what="inf")
            inf_src = ires.resolved
            inf_art = ires.artifact_id
        else:
            sibling = ares.resolved.with_suffix(".inf")
            if sibling.is_file():
                inf_src = sibling
        if inf_src is None:
            raise invalid_input(
                "prepfold with accel_file needs the matching .inf metadata",
                hint="pass inf=<prepdata inf_artifact> alongside accel_file/accel_cand",
            )
        shutil.copy2(inf_src, job_tmp / f"{base}.inf")

    # Relative output root (cwd is job_tmp): PRESTO's PGPLOT plot filename is
    # derived from -o and long absolute paths get truncated/mangled.
    out_prefix = "fold"
    argv = pa.prepfold_cmd(
        binary, str(resolved.resolved), out_prefix, data_format=data_format,
        dm=inp.dm, period_s=inp.period_s, period_dot=inp.period_dot,
        period_dotdot=inp.period_dotdot, accel_file=accel_local,
        accel_cand=inp.accel_cand, mask=mask_path, nbin=inp.nbin, nsub=inp.nsub,
        npart=inp.npart, topocentric=inp.topocentric, zerodm=inp.zerodm,
        search=inp.search,
        threads=min(inp.threads, ctx.cfg.limits.max_threads) if inp.threads else None,
    )
    progress("prepfold", 0.2)
    run = await ctx.runner.run(
        argv, cwd=job_tmp, env=_presto_env(ctx),
        timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook(),
    )
    if run.exit_code != 0:
        log_id = _commit_log(ctx, job_key="presto_prepfold", run=run, argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"prepfold failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )
    pfds = sorted(p for p in job_tmp.glob("fold*.pfd") if p.is_file())
    if not pfds:
        log_id = _commit_log(ctx, job_key="presto_prepfold", run=run, argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            "prepfold completed but produced no .pfd archive",
            log_artifact_id=log_id,
        )
    pfd = pfds[0]
    bestprof_path = pfd.with_name(pfd.name + ".bestprof")
    ps_path = pfd.with_name(pfd.name + ".ps")
    warnings: list[WarningInfo] = []
    best_dict: dict = {}
    if bestprof_path.is_file():
        best_dict = pa.parse_bestprof(bestprof_path.read_text(encoding="utf-8", errors="replace"))
    else:
        warnings.append(WarningInfo(
            code="W_PRESTO_NO_BESTPROF",
            message="prepfold produced the .pfd archive but no .bestprof statistics file",
            severity="warning",
        ))
    best_profile = PrestoBestProfile(**{k: v for k, v in best_dict.items()
                                        if k in PrestoBestProfile.model_fields})
    if best_profile.noise_sigma is not None and best_profile.noise_sigma < 5.0:
        warnings.append(WarningInfo(
            code="W_PREPFOLD_LOW_SIGNIFICANCE",
            message=f"folded detection significance is low (~{best_profile.noise_sigma:.1f} sigma); "
                    "try optimizing period/DM (search=true) or inspect the candidate",
            severity="warning",
        ))

    prov = make_provenance(
        tool="presto_prepfold", backend="presto", backend_version=presto_info.version,
        params=inp.model_dump(mode="json"), started=started,
        duration_s=time.monotonic() - t0, command=argv,
    )
    parents = _parents(resolved.artifact_id, mask_art, accel_art, inf_art)
    label = _safe_stem(inp.output_name, "fold")
    pfd_ref = ctx.store.commit(
        src_path=pfd, filename=f"{label}.pfd", kind=ArtifactKind.ARCHIVE,
        format_name="presto_pfd", provenance=prov, parents=parents,
    )
    bp_ref = None
    if bestprof_path.is_file():
        bp_ref = ctx.store.commit(
            src_path=bestprof_path, filename=f"{label}.pfd.bestprof",
            kind=ArtifactKind.OTHER, format_name="presto_bestprof",
            provenance=prov, parents=_parents(pfd_ref.artifact_id, *(parents or [])),
        )
    else:
        bp_ref = ctx.store.commit_text(
            text="", filename=f"{label}.pfd.bestprof", kind=ArtifactKind.OTHER,
            format_name="presto_bestprof", provenance=prov,
            parents=_parents(pfd_ref.artifact_id, *(parents or [])),
        )
    ps_id = None
    plot_id = None
    if ps_path.is_file():
        # Render PRESTO's candidate diagnostic PostScript to an upright PNG
        # (gs PS->PDF preserves page orientation, pdftoppm -> PNG). The PS file
        # is committed only on conversion failure or keep_ps=true.
        out_path, conv_argv, conv_err = await _render_ps_plot(
            ctx, ps_path, job_tmp, f"{label}.pfd", fmt=inp.plot_format, resolution=120)
        if out_path is not None:
            backend = "ghostscript" if inp.plot_format == "pdf" else "ghostscript+pdftoppm"
            gs_prov = make_provenance(
                tool="presto_prepfold", backend=backend,
                backend_version=presto_info.version,
                params=inp.model_dump(mode="json"), started=started,
                duration_s=time.monotonic() - t0, command=conv_argv,
            )
            plot_id = ctx.store.commit(
                src_path=out_path, filename=f"{label}.pfd.{inp.plot_format}",
                kind=ArtifactKind.PLOT, format_name=inp.plot_format,
                provenance=gs_prov,
                parents=_parents(pfd_ref.artifact_id, *(parents or [])),
            ).artifact_id
            if inp.keep_ps:
                ps_id = ctx.store.commit(
                    src_path=ps_path, filename=f"{label}.pfd.ps",
                    kind=ArtifactKind.PLOT, format_name="ps", provenance=prov,
                    parents=_parents(pfd_ref.artifact_id, *(parents or [])),
                ).artifact_id
        elif conv_err:
            is_missing = conv_err in ("gs not found", "pdftoppm not found")
            warnings.append(WarningInfo(
                code="W_PRESTO_GS_MISSING" if is_missing else "W_PRESTO_PNG_CONVERSION_FAILED",
                message=(
                    f"{conv_err}: returning the candidate PostScript plot instead of "
                    f"{inp.plot_format.upper()}"
                    if is_missing else
                    f"could not convert the PRESTO candidate .ps plot to {inp.plot_format.upper()} "
                    "(Ghostscript + pdftoppm); the PostScript artifact is returned as plot_artifact"
                ),
                severity="info",
            ))
            ps_id = ctx.store.commit(
                src_path=ps_path, filename=f"{label}.pfd.ps",
                kind=ArtifactKind.PLOT, format_name="ps", provenance=prov,
                parents=_parents(pfd_ref.artifact_id, *(parents or [])),
            ).artifact_id
            plot_id = ps_id
    progress("prepfold", 1.0)
    return PrestoPrefoldResult(
        folded_artifact=pfd_ref, bestprof_artifact=bp_ref, plot_artifact=plot_id,
        ps_artifact=ps_id, best_profile=best_profile,
        duration_s=time.monotonic() - t0, warnings=warnings,
    )


# ---------------------------------------------------------------------------
# presto_candidate_plot
# ---------------------------------------------------------------------------

async def _candidate_plot(
    ctx: AppContext, inp: PrestoCandidatePlotInput, progress
) -> PrestoCandidatePlotResult:
    started = utcnow()
    t0 = time.monotonic()
    warnings: list[WarningInfo] = []
    pfd_path: Path | None = None
    pfd_art: str | None = None
    bp_path: Path | None = None
    bp_art: str | None = None
    if inp.pfd:
        res = ctx.resolver.resolve(inp.pfd, root=inp.root, what="pfd")
        pfd_path = res.resolved
        pfd_art = res.artifact_id
    if inp.bestprof:
        res = ctx.resolver.resolve(inp.bestprof, root=inp.root, what="bestprof")
        bp_path = res.resolved
        bp_art = res.artifact_id

    index = list(ctx.store.iter_index())

    def _child_of(parent_id: str | None, *, fmt: str | None = None,
                  suffix: str | None = None):
        if not parent_id:
            return None
        for ref in index:
            if parent_id not in (ref.parents or []):
                continue
            if fmt and ref.format != fmt:
                continue
            if suffix and not str(ref.path or "").endswith(suffix):
                continue
            return ref
        return None

    if pfd_art is None and bp_art is not None:
        bp_ref = next((r for r in index if r.artifact_id == bp_art), None)
        if bp_ref is not None:
            for pid in bp_ref.parents:
                pref = next((r for r in index if r.artifact_id == pid), None)
                if pref is not None and pref.format == "presto_pfd":
                    pfd_art = pid
                    pfd_path = ctx.store.lookup_id(pid)
                    break
    if bp_path is None and pfd_art is not None:
        ref = _child_of(pfd_art, fmt="presto_bestprof") or _child_of(
            pfd_art, suffix=".bestprof")
        if ref is not None:
            bp_art = ref.artifact_id
            bp_path = ctx.store.lookup_id(ref.artifact_id)
    if bp_path is None and pfd_path is not None:
        sib = pfd_path.with_name(pfd_path.name + ".bestprof")
        if sib.is_file():
            bp_path = sib
    if pfd_path is None and bp_path is not None and bp_path.name.endswith(".pfd.bestprof"):
        cand = bp_path.with_name(bp_path.name[:-len(".bestprof")])
        if cand.is_file():
            pfd_path = cand

    ps_path: Path | None = None
    ps_art_id: str | None = None
    for parent in (pfd_art, bp_art):
        ref = _child_of(parent, fmt="ps")
        if ref is not None:
            path = ctx.store.lookup_id(ref.artifact_id)
            if path is not None and path.is_file():
                ps_path = path
                ps_art_id = ref.artifact_id
                break
    if ps_path is None:
        for base in (pfd_path, bp_path):
            if base is None:
                continue
            pfd_base = base
            if pfd_base.name.endswith(".bestprof"):
                pfd_base = pfd_base.with_name(pfd_base.name[:-len(".bestprof")])
            for sib in (pfd_base.with_name(pfd_base.name + ".ps"),
                        pfd_base.with_suffix(".ps")):
                if sib.is_file():
                    ps_path = sib
                    break
            if ps_path is not None:
                break

    bp_text: str | None = None
    bp_model: PrestoBestProfile | None = None
    if bp_path is not None and bp_path.is_file():
        bp_text = bp_path.read_text(encoding="utf-8", errors="replace")
        d = pa.parse_bestprof(bp_text)
        bp_model = PrestoBestProfile(**{k: v for k, v in d.items()
                                        if k in PrestoBestProfile.model_fields})

    existing_plot_ref = None
    for parent in (pfd_art, bp_art):
        existing_plot_ref = _child_of(parent, fmt=inp.plot_format)
        if existing_plot_ref is not None:
            break
    if ps_path is None and existing_plot_ref is not None:
        progress("candidate_plot", 1.0)
        return PrestoCandidatePlotResult(
            plot_artifact=existing_plot_ref.artifact_id,
            plot_format=inp.plot_format,
            source="existing_png" if inp.plot_format == "png" else "existing_plot",
            best_profile=bp_model, ps_artifact=None,
            pfd_artifact=pfd_art, bestprof_artifact=bp_art,
        )

    base_label = inp.output_name or (
        (pfd_path or bp_path or Path("candidate")).name
        .replace(".bestprof", "").replace(".pfd", "")
    )
    label = _safe_stem(base_label, "candidate")
    job_tmp = ctx.ws.new_job_tmp(f"presto_plot_{time.time_ns()}")
    progress("candidate_plot", 0.3)
    plot_id: str | None = None
    source = "presto_ps"
    if ps_path is not None:
        out_path, conv_argv, conv_err = await _render_ps_plot(
            ctx, ps_path, job_tmp, f"{label}_candidate",
            fmt=inp.plot_format, resolution=inp.dpi,
        )
        if out_path is not None:
            backend = "ghostscript" if inp.plot_format == "pdf" else "ghostscript+pdftoppm"
            prov = make_provenance(
                tool="presto_candidate_plot", backend=backend,
                backend_version=None, params=inp.model_dump(mode="json"),
                started=started, duration_s=time.monotonic() - t0,
                command=conv_argv,
            )
            plot_id = ctx.store.commit(
                src_path=out_path, filename=f"{label}_candidate.{inp.plot_format}",
                kind=ArtifactKind.PLOT, format_name=inp.plot_format,
                provenance=prov,
                parents=_parents(pfd_art, bp_art, ps_art_id),
            ).artifact_id
        else:
            warnings.append(WarningInfo(
                code="W_PRESTO_PS_CHART_FAILED",
                message=f"could not convert the PRESTO candidate .ps plot to "
                        f"{inp.plot_format}: {conv_err}; falling back to a matplotlib "
                        "best-profile plot",
                severity="info",
            ))

    if plot_id is None:
        profile = pa.parse_bestprof_profile(bp_text) if bp_text else []
        if not profile:
            if ps_path is not None:
                raise env_missing(
                    "ghostscript",
                    "candidate .ps conversion is unavailable and no .bestprof profile "
                    "is available for the matplotlib fallback",
                )
            raise invalid_input(
                "no candidate profile is available to plot",
                hint="provide a .bestprof (or a .pfd folded by presto_prepfold) artifact/path",
            )
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np

        y = np.asarray(profile, dtype=float)
        baseline = float(np.median(y))
        scale = float(y.max() - baseline) or 1.0
        y_norm = (y - baseline) / scale
        ph = np.arange(len(y_norm), dtype=float) / max(len(y_norm), 1)
        x = np.concatenate([ph, ph + 1.0])
        yy = np.concatenate([y_norm, y_norm])
        fig, ax = plt.subplots(figsize=(8.8, 4.8))
        ax.plot(x, yy, color="#1f4e79", lw=1.3)
        ax.set_xlim(0.0, 2.0)
        ax.set_xlabel("Pulse phase (turns)")
        ax.set_ylabel("Normalized intensity")
        ax.grid(True, alpha=0.25)
        title = inp.title or (
            f"PRESTO candidate: {bp_model.candidate}"
            if bp_model is not None and bp_model.candidate else f"PRESTO candidate: {label}"
        )
        ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
        if bp_model is not None:
            stat_lines = []
            if bp_model.telescope:
                stat_lines.append(f"Telescope : {bp_model.telescope}")
            if bp_model.epoch_topo_mjd is not None:
                stat_lines.append(f"Epoch_topo: {bp_model.epoch_topo_mjd:.8f} MJD")
            if bp_model.best_dm is not None:
                stat_lines.append(f"Best DM   : {bp_model.best_dm:.3f}")
            if bp_model.period_topo_ms is not None:
                stat_lines.append(f"P_topo    : {bp_model.period_topo_ms:.6f} ms")
            if bp_model.period_dot_topo is not None:
                stat_lines.append(f"P'_topo   : {bp_model.period_dot_topo:.6g} s/s")
            if bp_model.reduced_chi2 is not None:
                stat_lines.append(f"red. chi2 : {bp_model.reduced_chi2:.3f}")
            if bp_model.noise_sigma is not None:
                stat_lines.append(f"Noise sig : {bp_model.noise_sigma:.1f} sigma")
            if bp_model.n_data_folded is not None:
                stat_lines.append(f"Data fold : {bp_model.n_data_folded}")
            if bp_model.profile_bins is not None:
                stat_lines.append(f"Profile bins: {bp_model.profile_bins}")
            if stat_lines:
                ax.text(
                    0.99, 0.97, "\n".join(stat_lines), transform=ax.transAxes,
                    ha="right", va="top", fontsize=7.5, family="monospace",
                    bbox=dict(boxstyle="round,pad=0.35", facecolor="white",
                              edgecolor="0.7", alpha=0.85),
                )
        fig.tight_layout()
        out_path = job_tmp / f"{label}_candidate.{inp.plot_format}"
        fig.savefig(out_path, dpi=inp.dpi, bbox_inches="tight")
        plt.close(fig)
        prov = make_provenance(
            tool="presto_candidate_plot", backend="matplotlib",
            backend_version=getattr(matplotlib, "__version__", None),
            params=inp.model_dump(mode="json"), started=started,
            duration_s=time.monotonic() - t0, command=[],
        )
        plot_id = ctx.store.commit(
            src_path=out_path, filename=f"{label}_candidate.{inp.plot_format}",
            kind=ArtifactKind.PLOT, format_name=inp.plot_format,
            provenance=prov, parents=_parents(pfd_art, bp_art),
        ).artifact_id
        source = "bestprof_matplotlib"

    progress("candidate_plot", 1.0)
    return PrestoCandidatePlotResult(
        plot_artifact=plot_id, plot_format=inp.plot_format,
        source=source, best_profile=bp_model,
        ps_artifact=ps_art_id, pfd_artifact=pfd_art,
        bestprof_artifact=bp_art, warnings=warnings,
    )


# ---------------------------------------------------------------------------
# search_mode_process (blind DM search)
# ---------------------------------------------------------------------------

_BLIND_DM_CHUNK = 20  # DM trials per prepsubband call (keeps disk usage bounded)


async def _search_mode_blind(
    ctx: AppContext, inp: SearchModeProcessInput, progress
) -> SearchModeProcessResult:
    t0 = time.monotonic()
    presto_info = await ctx.backends.require("presto")
    started = utcnow()
    steps: list[PipelineStepReport] = []
    warnings: list[WarningInfo] = []
    plan_order = ["rfifind", "prepsubband", "accelsearch",
                  "single_pulse_search", "prepfold"]
    skipped: dict[str, str] = {}
    failed_at: str | None = None
    cancel = CancelHook()

    def _skip_rest(reason: str) -> None:
        for name in plan_order:
            if name not in {st.step for st in steps} and name not in skipped:
                skipped[name] = reason

    # --- 1. rfifind (optional / non-fatal) ---
    mask_ref = None
    mask_model = None
    if inp.use_rfifind:
        st = time.monotonic()
        progress("rfifind", 0.05)
        try:
            rf = await _rfifind(ctx, PrestoRfifindInput(
                input=inp.input, root=inp.root, time_s=inp.time_s,
                threads=inp.threads, keep_ps=inp.keep_ps,
                plot_format=inp.plot_format,
            ), lambda *_a: None)
            mask_ref = rf.mask_artifact
            mask_model = rf.mask
            steps.append(PipelineStepReport(
                step="rfifind", status=PipelineStepStatus.OK,
                artifact_id=mask_ref.artifact_id,
                duration_s=time.monotonic() - st,
                detail=(f"zapped {mask_model.n_channels_zapped} chan / "
                        f"{mask_model.n_intervals_zapped} int" if mask_model else None)))
        except PsrmcpError as exc:
            if exc.code == ErrorCode.CANCELLED:
                raise
            warnings.append(WarningInfo(
                code="W_RFIFIND_FAILED",
                message="rfifind failed; continuing the blind search without an RFI mask",
                severity="warning",
            ))
            steps.append(PipelineStepReport(
                step="rfifind", status=PipelineStepStatus.SKIPPED,
                duration_s=time.monotonic() - st,
                detail=f"failed (ignored): {exc.message[:200]}"))
    else:
        steps.append(PipelineStepReport(
            step="rfifind", status=PipelineStepStatus.SKIPPED,
            detail="disabled: use_rfifind=false"))

    # --- 2. prepsubband: build the DM grid and run per-trial searches ---
    try:
        resolved = ctx.resolver.resolve(inp.input, root=inp.root, what="input")
    except PsrmcpError as exc:
        raise exc
    data_format = _raw_format(resolved.resolved)
    prepsub_bin = _tool(ctx, "prepsubband")
    accel_bin = _tool(ctx, "accelsearch")
    env = _presto_env(ctx)
    mask_path = None
    if mask_ref is not None:
        mp = ctx.store.lookup_id(mask_ref.artifact_id)
        mask_path = str(mp) if mp is not None else None

    dm_min = float(inp.dm_min)
    dm_max = float(inp.dm_max)
    dm_step = inp.dm_step
    warnings_extra: list[WarningInfo] = []
    if dm_step is None:
        meta = pa.observation_meta(resolved.resolved)
        auto = pa.auto_dm_step(meta, downsamp=float(inp.downsamp or 1))
        if auto is not None and auto > 0:
            dm_step = max(round(float(auto), 4), 0.001)
        else:
            dm_step = max(0.1, (dm_max - dm_min) / 500.0)
            warnings.append(WarningInfo(
                code="W_DM_STEP_FALLBACK",
                message=f"could not derive the DM step from the data header; using "
                        f"dm_step={dm_step:g}",
                severity="info",
            ))
        n_est = int(math.floor((dm_max - dm_min) / dm_step + 1e-9)) + 1
        if n_est > inp.max_dm_trials:
            if inp.max_dm_trials > 1:
                dm_step = (dm_max - dm_min) / (inp.max_dm_trials - 1)
            else:
                dm_step = dm_max - dm_min
            n_est = int(math.floor((dm_max - dm_min) / dm_step + 1e-9)) + 1
            warnings.append(WarningInfo(
                code="W_DM_STEP_COARSENED",
                message=f"automatic DM step yields too many trials; coarsened to "
                        f"dm_step={dm_step:.4g} for ~{n_est} trials "
                        f"(raise max_dm_trials or set dm_step explicitly for finer sampling)",
                severity="warning",
            ))
    else:
        dm_step = float(dm_step)
    dm_values = []
    i = 0
    while True:
        val = dm_min + i * dm_step
        if val > dm_max + 1e-6 * dm_step:
            break
        dm_values.append(round(val, 6))
        i += 1
        if len(dm_values) > 10000:
            break
    if not dm_values:
        raise invalid_input("empty DM grid: check dm_min / dm_max / dm_step")
    if len(dm_values) > 10000:
        raise invalid_input(
            f"too many DM trials ({len(dm_values)} > 10000, prepsubband limit)",
            hint="increase dm_step or narrow dm_min/dm_max",
        )
    if len(dm_values) > inp.max_dm_trials:
        raise invalid_input(
            f"DM grid has {len(dm_values)} trials > max_dm_trials={inp.max_dm_trials}",
            hint="increase dm_step or max_dm_trials, or narrow dm_min/dm_max",
        )
    n_trials = len(dm_values)
    if n_trials > 500:
        warnings.append(WarningInfo(
            code="W_BLIND_MANY_DM_TRIALS",
            message=f"blind search will run {n_trials} DM trials (prepsubband + "
                    "accelsearch + single-pulse per trial); this can be very slow on "
                    "long observations — increase dm_step or narrow dm_min/dm_max if needed",
            severity="warning",
        ))

    job_tmp = ctx.ws.new_job_tmp(f"presto_blind_{time.time_ns()}")
    keep_dir = job_tmp / "best"
    keep_dir.mkdir(parents=True, exist_ok=True)
    trial_started = time.monotonic()
    progress("prepsubband", 0.1)
    prepsub_argv: list[str] = []
    prepsub_log_failed = False

    python_exe: str | None = None
    sp_script: str | None = None
    if inp.search_single_pulse:
        try:
            python_exe = await ctx.backends.presto_python()
            sp_script = _tool(ctx, "single_pulse_search.py")
        except PsrmcpError as exc:
            warnings.append(WarningInfo(
                code="W_SINGLEPULSE_UNAVAILABLE",
                message=f"single_pulse_search unavailable: {exc.message}; "
                        "continuing with the periodic search only",
                severity="warning",
            ))

    max_threads = max(1, int(ctx.cfg.limits.max_threads))
    workers = inp.workers or max_threads
    workers = max(1, min(int(workers), 64, max(1, n_trials)))
    prep_threads = min(inp.threads or max_threads, max_threads)
    trial_threads = 1 if workers > 1 else (
        min(inp.threads, max_threads) if inp.threads else None)

    raw_records: list[dict] = []
    all_events: list[PrestoSinglePulseEvent] = []
    best_copy: dict | None = None
    accel_ok = 0
    accel_fail = 0
    accel_first_err = ""
    sp_fail = 0
    done_trials = 0
    sem = asyncio.Semaphore(workers)

    async def process_trial(
        task_idx: int, dm_val: float, dat_path: Path, inf_path: Path
    ) -> dict:
        """Search one DM trial (accelsearch + single_pulse_search) in its own
        temp dir; bounded by the worker semaphore."""
        nonlocal done_trials
        async with sem:
            tdir = job_tmp / f"trial_{task_idx:06d}"
            tdir.mkdir(parents=True, exist_ok=True)
            local_dat = tdir / dat_path.name
            local_inf = tdir / inf_path.name
            out = {"records": [], "events": [], "accel_ok": 0, "accel_fail": 0,
                   "accel_err": "", "sp_fail": 0}
            try:
                os.symlink(str(dat_path.resolve()), str(local_dat))
                os.symlink(str(inf_path.resolve()), str(local_inf))
                acc_argv = pa.accelsearch_cmd(
                    accel_bin, str(local_dat), numharm=inp.numharm,
                    zmax=inp.zmax, wmax=inp.wmax, sigma=inp.sigma,
                    threads=trial_threads,
                )
                acc_run = await ctx.runner.run(
                    acc_argv, cwd=tdir, env=env,
                    timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook(),
                )
                if acc_run.exit_code != 0:
                    out["accel_fail"] = 1
                    out["accel_err"] = (acc_run.stderr_tail(200)
                                        or acc_run.stdout_text[-200:]).strip()
                else:
                    out["accel_ok"] = 1
                    accel_texts = sorted(
                        p for p in tdir.glob(f"{local_dat.stem}_ACCEL*")
                        if p.is_file() and not p.name.endswith((".cand", ".ps"))
                        and re.match(rf"^{re.escape(local_dat.stem)}_ACCEL_\d+$", p.name)
                    )
                    trial_records: list[dict] = []
                    trial_best: dict | None = None
                    for txt in accel_texts:
                        parsed = pa.parse_accel_candidates(
                            txt.read_text(encoding="utf-8", errors="replace"),
                            source_file=txt.name,
                        )
                        cand_path = txt.with_name(txt.name + ".cand")
                        for item in parsed:
                            cand = PrestoCandidate(**item)
                            cand.source_file = txt.name
                            cand.dm = dm_val
                            rec = {
                                "candidate": cand, "text_name": txt.name,
                                "cand_path": str(cand_path) if cand_path.is_file() else None,
                                "inf_path": str(inf_path),
                            }
                            trial_records.append(rec)
                            if cand_path.is_file() and (
                                trial_best is None
                                or cand.sigma > trial_best["candidate"].sigma
                            ):
                                trial_best = rec
                    if trial_best is not None and trial_best.get("cand_path"):
                        cp = Path(trial_best["cand_path"])
                        dst_cand = keep_dir / f"t{task_idx:06d}_{cp.name}"
                        dst_inf = keep_dir / f"t{task_idx:06d}_{inf_path.name}"
                        shutil.copy2(cp, dst_cand)
                        shutil.copy2(inf_path, dst_inf)
                        trial_best["cand_path"] = str(dst_cand)
                        trial_best["inf_path"] = str(dst_inf)
                        trial_best["keep"] = {
                            "candidate": trial_best["candidate"],
                            "cand_path": dst_cand, "inf_path": dst_inf,
                            "text_name": trial_best["text_name"],
                        }
                    out["records"] = trial_records
                if python_exe and sp_script:
                    sp_argv = pa.single_pulse_search_cmd(
                        python_exe, sp_script, str(local_dat),
                        threshold=inp.singlepulse_threshold,
                    )
                    sp_run = await ctx.runner.run(
                        sp_argv, cwd=tdir, env=env,
                        timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook(),
                    )
                    if sp_run.exit_code != 0:
                        out["sp_fail"] = 1
                    else:
                        sp_path = tdir / f"{local_dat.stem}.singlepulse"
                        if sp_path.is_file():
                            rows = pa.parse_singlepulse(
                                sp_path.read_text(encoding="utf-8", errors="replace"))
                            out["events"] = [PrestoSinglePulseEvent(**row) for row in rows]
            finally:
                shutil.rmtree(tdir, ignore_errors=True)
            done_trials += 1
            progress("blind_search", 0.2 + 0.65 * done_trials / max(n_trials, 1))
            return out

    try:
        task_seq = 0
        for c_idx, chunk_start in enumerate(range(0, n_trials, _BLIND_DM_CHUNK)):
            chunk = dm_values[chunk_start:chunk_start + _BLIND_DM_CHUNK]
            prefix = f"dm{c_idx}"
            prepsub_argv = pa.prepsubband_cmd(
                prepsub_bin, str(resolved.resolved), prefix,
                dm_min=chunk[0], dm_step=dm_step, num_dms=len(chunk),
                data_format=data_format, mask=mask_path, nsub=inp.nsub,
                downsamp=inp.downsamp, barycenter=not inp.topocentric,
                threads=prep_threads,
            )
            progress("prepsubband", 0.1 + 0.1 * chunk_start / max(n_trials, 1))
            run = await ctx.runner.run(
                prepsub_argv, cwd=job_tmp, env=env,
                timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook(),
            )
            if run.exit_code != 0:
                log_id = _commit_log(ctx, job_key="presto_prepsubband", run=run,
                                     argv=prepsub_argv)
                raise PsrmcpError(
                    ErrorCode.PROCESS_FAILED,
                    f"prepsubband failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
                    log_artifact_id=log_id,
                )
            trial_files: list[tuple[float, Path, Path]] = []
            for dat_path in sorted(job_tmp.glob(f"{prefix}_DM*.dat")):
                m = re.search(r"_DM([0-9.]+)\.dat$", dat_path.name)
                if not m:
                    continue
                dm_val = float(m.group(1))
                inf_path = dat_path.with_suffix(".inf")
                if inf_path.is_file():
                    trial_files.append((dm_val, dat_path, inf_path))
            if not trial_files:
                raise PsrmcpError(
                    ErrorCode.PROCESS_FAILED,
                    f"prepsubband produced no .dat/.inf trials for chunk starting at DM {chunk[0]:g}",
                )
            tasks = []
            for dm_val, dat_path, inf_path in trial_files:
                task_seq += 1
                tasks.append(process_trial(task_seq, dm_val, dat_path, inf_path))
            results = await asyncio.gather(*tasks)
            for res in results:
                raw_records.extend(res["records"])
                all_events.extend(res["events"])
                accel_ok += res["accel_ok"]
                accel_fail += res["accel_fail"]
                sp_fail += res["sp_fail"]
                if res["accel_err"] and not accel_first_err:
                    accel_first_err = res["accel_err"]
            # remove the chunk's large time-series/auxiliary files
            for p in job_tmp.glob(f"{prefix}_DM*"):
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass
    except Exception:
        shutil.rmtree(job_tmp, ignore_errors=True)
        raise

    if accel_ok == 0:
        shutil.rmtree(job_tmp, ignore_errors=True)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"accelsearch failed on all {n_trials} DM trial(s)"
            + (f": {accel_first_err}" if accel_first_err else ""),
            hint="check the PRESTO installation and the prepsubband output (.dat/.inf)",
        )
    if accel_fail:
        warnings.append(WarningInfo(
            code="W_ACCEL_TRIAL_FAILED",
            message=f"accelsearch failed on {accel_fail}/{n_trials} DM trial(s); "
                    "candidates from the remaining trials were used",
            severity="warning",
        ))
    if sp_fail:
        warnings.append(WarningInfo(
            code="W_SINGLEPULSE_TRIAL_FAILED",
            message=f"single_pulse_search failed on {sp_fail}/{n_trials} DM trial(s)",
            severity="warning",
        ))

    # --- aggregate periodic candidates (sort by sigma, dedupe neighbours) ---
    raw_records.sort(key=lambda r: (
        -r["candidate"].sigma, r["candidate"].source_file or "",
        r["candidate"].candidate_number))
    deduped_records: list[dict] = []
    dm_tol = max(1.5 * dm_step, 0.01)
    for rec in raw_records:
        c = rec["candidate"]
        dup = False
        for kr in deduped_records[-500:]:
            kc = kr["candidate"]
            if c.dm is None or kc.dm is None or abs(c.dm - kc.dm) > dm_tol:
                continue
            if c.period_s and kc.period_s:
                rel = abs(c.period_s - kc.period_s) / max(min(c.period_s, kc.period_s), 1e-12)
                if rel < 1e-3:
                    dup = True
                    break
        if not dup:
            deduped_records.append(rec)
    n_candidates = len(deduped_records)
    best_candidate_model = deduped_records[0]["candidate"] if deduped_records else None
    best_rec = deduped_records[0] if deduped_records else None
    if best_rec is not None and best_rec.get("keep") is not None:
        best_copy = best_rec["keep"]
    if best_copy is None:
        best_copy = next((r["keep"] for r in deduped_records if r.get("keep")), None)

    prov = make_provenance(
        tool="search_mode_process", backend="presto",
        backend_version=presto_info.version,
        params=inp.model_dump(mode="json"), started=started,
        duration_s=time.monotonic() - t0,
        command=prepsub_argv,
    )
    base_parents = _parents(resolved.artifact_id,
                            mask_ref.artifact_id if mask_ref else None)

    # commit best candidate's .cand/.inf before cleaning the temp dir
    best_cand_ref = None
    best_inf_ref = None
    chosen_keep = None
    if best_rec is not None:
        chosen_keep = best_rec.get("keep")
        if chosen_keep is None and best_copy is not None:
            chosen_keep = best_copy
    if chosen_keep is not None:
        cand_keep_path = chosen_keep["cand_path"]
        inf_keep_path = chosen_keep["inf_path"]
        best_cand_ref = ctx.store.commit(
            src_path=cand_keep_path,
            filename=cand_keep_path.name.split("_", 1)[-1],
            kind=ArtifactKind.OTHER, format_name="presto_cand",
            provenance=prov, parents=base_parents,
        )
        best_inf_ref = ctx.store.commit(
            src_path=inf_keep_path,
            filename=inf_keep_path.name.split("_", 1)[-1],
            kind=ArtifactKind.OTHER, format_name="presto_inf",
            provenance=prov, parents=_parents(best_cand_ref.artifact_id, *(base_parents or [])),
        )

    payload = {
        "blind_search": True, "dm_min": dm_min, "dm_max": dm_max,
        "dm_step": dm_step, "n_dm_trials": n_trials,
        "n_raw_candidates": len(raw_records), "n_candidates": n_candidates,
        "candidates": [
            rec["candidate"].model_dump(mode="json") for rec in deduped_records[:500]
        ],
    }
    candidates_ref = ctx.store.commit_text(
        text=json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        filename="blind_candidates.json", kind=ArtifactKind.JSON,
        format_name="json", provenance=prov, parents=base_parents,
    )

    # --- aggregate single pulses (highest sigma first, dedupe same-time events) ---
    all_events.sort(key=lambda e: -e.sigma)
    deduped_events: list[PrestoSinglePulseEvent] = []
    for ev in all_events[:5000]:
        if any(abs(ev.time_s - kept.time_s) <= 0.01 for kept in deduped_events):
            continue
        deduped_events.append(ev)
        if len(deduped_events) >= 1000:
            break
    sp_ref = None
    if deduped_events:
        lines = ["# DM      Sigma      Time (s)     Sample    Downfact"]
        lines += [
            f"{e.dm:7.2f} {e.sigma:7.2f} {e.time_s:13.6f} {e.sample:10d} {e.downfactor:5d}"
            for e in deduped_events
        ]
        sp_ref = ctx.store.commit_text(
            text="\n".join(lines) + "\n", filename="blind_singlepulse.txt",
            kind=ArtifactKind.OTHER, format_name="presto_singlepulse",
            provenance=prov, parents=base_parents,
        )

    shutil.rmtree(job_tmp, ignore_errors=True)

    # --- step reports ---
    steps.append(PipelineStepReport(
        step="prepsubband", status=PipelineStepStatus.OK,
        duration_s=time.monotonic() - trial_started,
        detail=(f"{n_trials} DM trial(s) over {dm_min:g}..{dm_max:g} "
                f"(step {dm_step:.4g}, {workers} worker(s))")))
    steps.append(PipelineStepReport(
        step="accelsearch", status=PipelineStepStatus.OK,
        artifact_id=best_cand_ref.artifact_id if best_cand_ref else (
            candidates_ref.artifact_id),
        detail=f"{len(raw_records)} raw -> {n_candidates} candidate(s)"))
    if inp.search_single_pulse:
        if python_exe and sp_script:
            steps.append(PipelineStepReport(
                step="single_pulse_search", status=PipelineStepStatus.OK,
                artifact_id=sp_ref.artifact_id if sp_ref else None,
                detail=f"{len(deduped_events)} event(s)"))
        else:
            steps.append(PipelineStepReport(
                step="single_pulse_search", status=PipelineStepStatus.SKIPPED,
                detail="skipped: single_pulse_search unavailable"))
    else:
        steps.append(PipelineStepReport(
            step="single_pulse_search", status=PipelineStepStatus.SKIPPED,
            detail="disabled: search_single_pulse=false"))

    # --- fold the best candidate ---
    fold_result = None
    succeeded = True
    if inp.fold_best:
        if best_rec is None or best_cand_ref is None or best_inf_ref is None:
            steps.append(PipelineStepReport(
                step="prepfold", status=PipelineStepStatus.SKIPPED,
                detail="no foldable periodic candidate found"))
        else:
            st = time.monotonic()
            progress("prepfold", 0.9)
            try:
                fold_result = await _prepfold(ctx, PrestoPrefoldInput(
                    input=inp.input, root=inp.root,
                    dm=best_rec["candidate"].dm,
                    accel_file=best_cand_ref.artifact_id,
                    accel_cand=best_rec["candidate"].candidate_number,
                    inf=best_inf_ref.artifact_id,
                    mask=mask_ref.artifact_id if mask_ref else None,
                    nbin=inp.nbin, nsub=inp.nsub, npart=inp.npart,
                    topocentric=inp.topocentric, search=inp.fold_search,
                    threads=inp.threads,
                    output_name=inp.output_name or "blind_best",
                    keep_ps=inp.keep_ps, plot_format=inp.plot_format,
                ), lambda *_a: None)
                b = best_rec["candidate"]
                steps.append(PipelineStepReport(
                    step="prepfold", status=PipelineStepStatus.OK,
                    artifact_id=fold_result.folded_artifact.artifact_id,
                    duration_s=time.monotonic() - st,
                    detail=f"sigma={b.sigma:.2f}, DM={b.dm:.3f}"
                    + (f", P={b.period_s:.6g}s" if b.period_s is not None else "")))
            except PsrmcpError as exc:
                if exc.code == ErrorCode.CANCELLED:
                    raise
                succeeded = False
                failed_at = "prepfold"
                steps.append(PipelineStepReport(
                    step="prepfold", status=PipelineStepStatus.FAILED,
                    duration_s=time.monotonic() - st, detail=exc.message[:300]))
                warnings.append(WarningInfo(
                    code="W_SEARCH_STEP_FAILED",
                    message=f"step 'prepfold' failed: {exc.message[:300]}",
                    severity="warning",
                ))
    else:
        steps.append(PipelineStepReport(
            step="prepfold", status=PipelineStepStatus.SKIPPED,
            detail="disabled: fold_best=false"))

    if failed_at:
        _skip_rest(f"skipped: chain stopped at '{failed_at}'")
    seen = {s.step for s in steps}
    for name in plan_order:
        if name in seen:
            continue
        steps.append(PipelineStepReport(
            step=name, status=PipelineStepStatus.SKIPPED,
            detail=skipped.get(name, "skipped")))
    order = {n: i for i, n in enumerate(plan_order)}
    steps.sort(key=lambda s: order.get(s.step, len(order)))
    progress("search_mode", 1.0)
    return SearchModeProcessResult(
        succeeded=succeeded, input=inp.input,
        dm=float(best_candidate_model.dm) if (
            best_candidate_model is not None and best_candidate_model.dm is not None
        ) else dm_min,
        blind_search=True, dm_min=dm_min, dm_max=dm_max, dm_step=dm_step,
        n_dm_trials=n_trials, steps=steps,
        rfi_mask_artifact=mask_ref, mask=mask_model,
        dat_artifact=None, inf_artifact=None,
        candidates_artifact=candidates_ref,
        accel_file_artifact=best_cand_ref,
        candidates=[r["candidate"] for r in deduped_records[:100]],
        best_candidate=best_candidate_model,
        n_candidates=n_candidates,
        singlepulse_artifact=sp_ref,
        singlepulse_events=deduped_events[:200],
        n_single_pulse_events=len(deduped_events),
        folded_artifact=fold_result.folded_artifact if fold_result else None,
        bestprof_artifact=fold_result.bestprof_artifact if fold_result else None,
        plot_artifact=fold_result.plot_artifact if fold_result else None,
        ps_artifact=fold_result.ps_artifact if fold_result else None,
        best_profile=fold_result.best_profile if fold_result else None,
        duration_s=time.monotonic() - t0, warnings=warnings,
    )


# ---------------------------------------------------------------------------
# search_mode_process (composite)
# ---------------------------------------------------------------------------

async def _search_mode_process(
    ctx: AppContext, inp: SearchModeProcessInput, progress
) -> SearchModeProcessResult:
    await ctx.backends.require("presto")
    if inp.dm is None:
        return await _search_mode_blind(ctx, inp, progress)
    t0 = time.monotonic()
    steps: list[PipelineStepReport] = []
    warnings: list[WarningInfo] = []
    plan = [
        ("rfifind", "" if inp.use_rfifind else "disabled: use_rfifind=false"),
        ("prepdata", ""),
        ("accelsearch", ""),
        ("single_pulse_search", "" if inp.search_single_pulse else "disabled: search_single_pulse=false"),
        ("prepfold", "" if inp.fold_best else "disabled: fold_best=false"),
    ]
    plan_order = [name for name, _ in plan]
    skipped_reason: dict[str, str] = {}
    failed_at: str | None = None

    def remaining(reason: str) -> None:
        for name, _ in plan:
            if name not in {s.step for s in steps} and name not in skipped_reason:
                skipped_reason[name] = reason

    async def timed(name: str, call, progress_value: float):
        nonlocal failed_at
        progress(name, progress_value)
        st = time.monotonic()
        try:
            res = await call()
        except PsrmcpError as exc:
            if exc.code == ErrorCode.CANCELLED:
                raise
            steps.append(PipelineStepReport(
                step=name, status=PipelineStepStatus.FAILED,
                duration_s=time.monotonic() - st, detail=exc.message[:300]))
            warnings.append(WarningInfo(
                code="W_SEARCH_STEP_FAILED",
                message=f"step '{name}' failed: {exc.message[:300]}",
                severity="warning",
            ))
            failed_at = name
            return None
        except Exception as exc:  # noqa: BLE001
            detail = str(exc)[:300] or exc.__class__.__name__
            steps.append(PipelineStepReport(
                step=name, status=PipelineStepStatus.FAILED,
                duration_s=time.monotonic() - st, detail=detail))
            warnings.append(WarningInfo(
                code="W_SEARCH_STEP_FAILED",
                message=f"step '{name}' failed: {detail}", severity="warning"))
            failed_at = name
            return None
        return res, time.monotonic() - st

    mask_ref = None
    mask_model = None
    dat_ref = None
    inf_ref = None
    candidates = []
    best_candidate = None
    cand_result = None
    sp_events = []
    sp_result = None
    fold_result = None
    succeeded = True

    if inp.use_rfifind:
        rf = await timed("rfifind", lambda: _rfifind(ctx, PrestoRfifindInput(
            input=inp.input, root=inp.root, time_s=inp.time_s,
            threads=inp.threads,
        ), lambda *_a: None), 0.1)
        if rf is not None:
            res, dur = rf
            mask_ref = res.mask_artifact
            mask_model = res.mask
            steps.append(PipelineStepReport(
                step="rfifind", status=PipelineStepStatus.OK,
                artifact_id=mask_ref.artifact_id, duration_s=dur,
                detail=(f"zapped {mask_model.n_channels_zapped} chan / "
                        f"{mask_model.n_intervals_zapped} int" if mask_model else None)))
        else:
            # non-fatal: continue without a mask
            last = steps[-1]
            last.status = PipelineStepStatus.SKIPPED
            last.detail = f"failed (ignored): {last.detail}"
            warnings.append(WarningInfo(
                code="W_RFIFIND_FAILED",
                message="rfifind failed; continuing the search without an RFI mask",
                severity="warning",
            ))
            failed_at = None
    else:
        steps.append(PipelineStepReport(step="rfifind", status=PipelineStepStatus.SKIPPED,
                                        detail="disabled: use_rfifind=false"))

    pd = await timed("prepdata", lambda: _prepdata(ctx, PrestoPrepdataInput(
        input=inp.input, root=inp.root, dm=inp.dm,
        mask=mask_ref.artifact_id if mask_ref else None,
        threads=inp.threads, output_name=inp.output_name,
    ), lambda *_a: None), 0.25)
    if pd is None:
        succeeded = False
        remaining(f"skipped: chain stopped at '{failed_at}'")
        return _finish_search(inp, t0, succeeded, steps, plan_order, skipped_reason,
                              mask_ref, mask_model, None, None, None, None, [], None, 0,
                              None, [], 0, None, None, None, None, None, warnings)
    pd_res, dur = pd
    dat_ref, inf_ref = pd_res.dat_artifact, pd_res.inf_artifact
    steps.append(PipelineStepReport(
        step="prepdata", status=PipelineStepStatus.OK,
        artifact_id=dat_ref.artifact_id, duration_s=dur,
        detail=f"DM={inp.dm:g}"
        + (f", {pd_res.n_samples} samples" if pd_res.n_samples else "")))

    ac = await timed("accelsearch", lambda: _accelsearch(ctx, PrestoAccelsearchInput(
        dat=dat_ref.artifact_id, inf=inf_ref.artifact_id,
        numharm=inp.numharm, zmax=inp.zmax, wmax=inp.wmax, sigma=inp.sigma,
        threads=inp.threads, output_name=inp.output_name or "search",
    ), lambda *_a: None), 0.45)
    if ac is None:
        succeeded = False
        remaining(f"skipped: chain stopped at '{failed_at}'")
        return _finish_search(inp, t0, succeeded, steps, plan_order, skipped_reason,
                              mask_ref, mask_model, dat_ref, inf_ref, None, None, [], None, 0,
                              None, [], 0, None, None, None, None, None, warnings)
    cand_result, dur = ac
    candidates = cand_result.candidates
    best_candidate = cand_result.best_candidate
    steps.append(PipelineStepReport(
        step="accelsearch", status=PipelineStepStatus.OK,
        artifact_id=(cand_result.accel_file_artifact.artifact_id
                     if cand_result.accel_file_artifact else cand_result.candidates_artifact.artifact_id),
        duration_s=dur, detail=f"{cand_result.n_candidates} candidate(s)"))

    if inp.search_single_pulse:
        sp = await timed("single_pulse_search",
                         lambda: _single_pulse_search(ctx, PrestoSinglePulseSearchInput(
                             dat=dat_ref.artifact_id, inf=inf_ref.artifact_id,
                             threshold=inp.singlepulse_threshold,
                             output_name=inp.output_name or "search",
                         ), lambda *_a: None), 0.65)
        if sp is not None:
            sp_result, dur = sp
            sp_events = sp_result.events
            steps.append(PipelineStepReport(
                step="single_pulse_search", status=PipelineStepStatus.OK,
                artifact_id=sp_result.events_artifact.artifact_id, duration_s=dur,
                detail=f"{sp_result.n_events} event(s)"))
        else:
            last = steps[-1]
            last.status = PipelineStepStatus.SKIPPED
            last.detail = f"failed (ignored): {last.detail}"
            warnings.append(WarningInfo(
                code="W_SINGLEPULSE_FAILED",
                message="single_pulse_search failed; periodic-search results remain available",
                severity="warning",
            ))
            failed_at = None
    else:
        steps.append(PipelineStepReport(
            step="single_pulse_search", status=PipelineStepStatus.SKIPPED,
            detail="disabled: search_single_pulse=false"))

    if inp.fold_best:
        if cand_result.n_candidates == 0 or best_candidate is None:
            steps.append(PipelineStepReport(
                step="prepfold", status=PipelineStepStatus.SKIPPED,
                detail="no candidates to fold"))
        else:
            # map candidate rank (sorted by sigma) to its source .cand artifact
            flat: list[tuple[PrestoCandidate, object]] = []
            for cf in cand_result.candidate_files:
                if cf.cand_artifact is None:
                    continue
                for c in cf.candidates:
                    flat.append((c, cf.cand_artifact))
            flat.sort(key=lambda pair: (-pair[0].sigma, pair[0].candidate_number))
            chosen = None
            if 1 <= inp.top_candidate <= len(flat):
                chosen = flat[inp.top_candidate - 1]
            elif flat:
                chosen = flat[0]
                warnings.append(WarningInfo(
                    code="W_TOP_CANDIDATE_OUT_OF_RANGE",
                    message=f"top_candidate={inp.top_candidate} is out of range "
                            f"({len(flat)} foldable candidate(s)); folding the best candidate instead",
                    severity="warning",
                ))
            # if accel candidate artifacts are missing, fall back to first available
            if chosen is None and cand_result.accel_file_artifact is not None:
                chosen = (best_candidate, cand_result.accel_file_artifact)
            if chosen is None:
                steps.append(PipelineStepReport(
                    step="prepfold", status=PipelineStepStatus.SKIPPED,
                    detail="no binary .cand candidate file available for folding"))
            else:
                sel_cand, sel_art = chosen
                fd = await timed("prepfold", lambda: _prepfold(ctx, PrestoPrefoldInput(
                    input=inp.input, root=inp.root, dm=inp.dm,
                    accel_file=sel_art.artifact_id, accel_cand=sel_cand.candidate_number,
                    inf=inf_ref.artifact_id,
                    mask=mask_ref.artifact_id if mask_ref else None,
                    nbin=inp.nbin, nsub=inp.nsub, npart=inp.npart,
                    topocentric=inp.topocentric, search=inp.fold_search,
                    threads=inp.threads, output_name=inp.output_name,
                    keep_ps=inp.keep_ps, plot_format=inp.plot_format,
                ), lambda *_a: None), 0.85)
                if fd is None:
                    succeeded = False
                else:
                    fold_result, dur = fd
                    steps.append(PipelineStepReport(
                        step="prepfold", status=PipelineStepStatus.OK,
                        artifact_id=fold_result.folded_artifact.artifact_id,
                        duration_s=dur,
                        detail=(f"sigma={sel_cand.sigma:.2f}, "
                                f"P={sel_cand.period_s:.6g}s" if sel_cand.period_s is not None
                                else f"sigma={sel_cand.sigma:.2f}")))
    else:
        steps.append(PipelineStepReport(step="prepfold", status=PipelineStepStatus.SKIPPED,
                                        detail="disabled: fold_best=false"))

    if not succeeded:
        remaining(f"skipped: chain stopped at '{failed_at}'")
    progress("search_mode", 1.0)
    return _finish_search(
        inp, t0, succeeded, steps, plan_order, skipped_reason,
        mask_ref, mask_model, dat_ref, inf_ref,
        cand_result.candidates_artifact if cand_result else None,
        cand_result.accel_file_artifact if cand_result else None,
        candidates, best_candidate, cand_result.n_candidates if cand_result else 0,
        sp_result.singlepulse_artifact if sp_result else None,
        sp_events, sp_result.n_events if sp_result else 0,
        fold_result.folded_artifact if fold_result else None,
        fold_result.bestprof_artifact if fold_result else None,
        fold_result.plot_artifact if fold_result else None,
        fold_result.ps_artifact if fold_result else None,
        fold_result.best_profile if fold_result else None,
        warnings,
    )


def _finish_search(
    inp: SearchModeProcessInput, t0: float, succeeded: bool,
    steps: list[PipelineStepReport], plan_order: list[str],
    skipped_reason: dict[str, str],
    mask_ref, mask_model, dat_ref, inf_ref, candidates_artifact, accel_file_artifact,
    candidates: list, best_candidate, n_candidates: int,
    singlepulse_artifact, singlepulse_events: list, n_singlepulse: int,
    folded_artifact, bestprof_artifact, plot_artifact, ps_artifact, best_profile,
    warnings: list[WarningInfo],
) -> SearchModeProcessResult:
    seen = {s.step for s in steps}
    for name in plan_order:
        if name in seen:
            continue
        reason = skipped_reason.get(name)
        if not reason:
            reason = "skipped"
        steps.append(PipelineStepReport(step=name, status=PipelineStepStatus.SKIPPED,
                                        detail=reason))
    order = {name: i for i, name in enumerate(plan_order)}
    steps.sort(key=lambda s: order.get(s.step, len(order)))
    return SearchModeProcessResult(
        succeeded=succeeded, input=inp.input, dm=inp.dm, steps=steps,
        rfi_mask_artifact=mask_ref, mask=mask_model,
        dat_artifact=dat_ref, inf_artifact=inf_ref,
        candidates_artifact=candidates_artifact,
        accel_file_artifact=accel_file_artifact,
        candidates=candidates, best_candidate=best_candidate, n_candidates=n_candidates,
        singlepulse_artifact=singlepulse_artifact,
        singlepulse_events=singlepulse_events, n_single_pulse_events=n_singlepulse,
        folded_artifact=folded_artifact, bestprof_artifact=bestprof_artifact,
        plot_artifact=plot_artifact, ps_artifact=ps_artifact, best_profile=best_profile,
        duration_s=time.monotonic() - t0, warnings=warnings,
    )
