"""rfi_scan / rfi_zap (TOOLS.md 5.15-5.16)."""

from __future__ import annotations

import json
import math
import shutil
import time
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from ..adapters import psrchive as psa
from ..errors import ErrorCode, PsrmcpError, env_missing, format_unsupported
from ..execution.runner import CancelHook
from ..execution.workspace import utcnow
from .. import policies
from ..models.common import ArtifactKind, WarningInfo
from ..models.inputs import RfiCleanInput, RfiScanInput, RfiZapInput
from ..models.results import (
    RfiCleanResult,
    RfiCleanWeights,
    RfiScanResult,
    RfiZapResult,
    SuggestedMask,
)
from ._common import AppContext, log_artifact_from_stderr, make_provenance
from .registry import ToolRegistry, ToolSpec
from .archive import _tool as _psrchive_tool

_RFI_WORKER_MODULE = "psrmcp.workers.rfi_worker"


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="rfi_scan",
        description="First step of the recommended quality-first RFI workflow: read-only scan of "
                    "per-channel (snr, off:rms, off:rsd; default psrchive_median) and per-subint "
                    "(bad_subints) RFI statistics, returning suggested_mask.channels. Keep the time "
                    "axis intact; follow with rfi_clean on the same archive using "
                    "zero_channels=suggested_mask.channels.",
        input_model=RfiScanInput,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_scan,
    ))
    reg.add(ToolSpec(
        name="rfi_zap",
        description="Supplementary RFI zapping / weight masking, producing a new archive. For "
                    "multi-subint archives prefer rfi_scan -> rfi_clean (quality-first; never "
                    "tscrunch before cleaning). Use rfi_zap for: flagged bad subints (subints from "
                    "subint_scan.bad_subints, or mask.auto.method=tfzap), band edges / "
                    "frequency_ranges_mhz, or nsub=1 archives. Manual masks: channels, "
                    "frequency_ranges_mhz, subints, edge_percent. Auto methods: psrchive_median, "
                    "channel_median, lawn_mow, snr_cutoff, mean_offset, tfzap. Extras: "
                    "variable_baseline, negative_dropouts. Input is untouched.",
        input_model=RfiZapInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_zap,
    ))
    reg.add(ToolSpec(
        name="rfi_clean",
        description="Recommended primary RFI cleaning step (quality-first) for a folded archive. "
                    "Run rfi_scan first with the time axis intact (never tscrunch before cleaning), "
                    "then rfi_clean on the SAME archive with zero_channels=rfi_scan "
                    "suggested_mask.channels. Per (pol, channel, phase bin) it clips samples "
                    "beyond threshold_sigma * 1.4826 * MAD from the sub-integration median, takes "
                    "the TSUBINT-weighted mean of kept samples into ONE sub-integration "
                    "(time-accumulated product), and writes per-channel inverse-variance weights "
                    "(or uniform) into a new PSRFITS artifact. Input is never modified. With "
                    "generate_plot=true (default) also renders a before/after pulse-profile "
                    "comparison PNG artifact (plot_artifact). Long task; supports async and cancellation.",
        input_model=RfiCleanInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_clean,
        long_task=True,
    ))


def _channels_to_ranges(channels: list[int]) -> str:
    """[0,1,2,7,9,10] -> "0-2,7,9-10" (paz -z syntax)."""
    if not channels:
        return ""
    chans = sorted(set(channels))
    parts = []
    start = prev = chans[0]
    for c in chans[1:]:
        if c == prev + 1:
            prev = c
            continue
        parts.append(f"{start}-{prev}" if prev > start else f"{start}")
        start = prev = c
    parts.append(f"{start}-{prev}" if prev > start else f"{start}")
    return ",".join(parts)


def _median(values: list[float]) -> float:
    s = sorted(values)
    n = len(s)
    if n % 2:
        return s[n // 2]
    return (s[n // 2 - 1] + s[n // 2]) / 2.0


def _finite(values: list[float | None]) -> list[float]:
    return [v for v in values if v is not None and math.isfinite(v)]


def _robust_stats(values: list[float | None]) -> tuple[float | None, float | None]:
    valid = _finite(values)
    if not valid:
        return None, None
    med = _median(valid)
    sigma = 1.4826 * _median([abs(v - med) for v in valid])
    return med, sigma


def _is_high_outlier(value: float | None, med: float | None,
                     sigma: float | None, threshold: float) -> bool:
    if value is None or med is None or not math.isfinite(value):
        return False
    if sigma and sigma > 0:
        return (value - med) / sigma > threshold
    return value > med


def _is_outlier(value: float | None, med: float | None,
                sigma: float | None, threshold: float) -> bool:
    if value is None or med is None or not math.isfinite(value):
        return False
    if sigma and sigma > 0:
        return abs(value - med) / sigma > threshold
    return value != med


def _round(value: float | None, ndigits: int = 6) -> float | None:
    return None if value is None else round(float(value), ndigits)


async def _flag_stats(ctx: AppContext, path, threshold_sigma: float, nchan_hint: int) -> tuple[list[int], dict]:
    """Per-channel robust RFI statistics via ONE psrstat chan-loop call.

    Verified on the installed stack: snr, off:rms and off:rsd all resolve in
    the chan loop context (`wt` does not). Channels are flagged when:
      - snr is missing or <= 0 (dead / unresolvable), or
      - off_rms is a high-side MAD outlier above threshold_sigma (off-pulse
        RMS spikes reveal bandpass/RFI channels that S/N alone misses).
    Legacy/one-value psrstat output (no off:rms) falls back to the original
    two-sided S/N MAD rule.
    """
    binary = _psrchive_tool(ctx, "psrstat")
    argv = psa.psrstat_rfi_channels_cmd(binary, str(path), nchan_hint)
    run = await ctx.runner.run(argv, timeout_s=300.0)
    if run.exit_code != 0:
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"psrstat per-channel scan failed (exit code {run.exit_code}): "
            f"{run.stderr_tail(300)}",
        )
    rows = psa.parse_psrstat_rfi_channels(run.stdout_text)
    if len(rows) < max(nchan_hint // 2, 1):
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"psrstat returned only {len(rows)} of {nchan_hint} channels: "
            f"{run.stdout_text[-200:]!r}",
        )

    snrs: list[float | None] = [None] * nchan_hint
    off_rms: list[float | None] = [None] * nchan_hint
    off_rsd: list[float | None] = [None] * nchan_hint
    for row in rows:
        idx = int(row["index"])
        if 0 <= idx < nchan_hint:
            snrs[idx] = row.get("snr")
            off_rms[idx] = row.get("off_rms")
            off_rsd[idx] = row.get("off_rsd")

    med_snr, sig_snr = _robust_stats(snrs)
    med_rms, sig_rms = _robust_stats(off_rms)
    med_rsd, sig_rsd = _robust_stats(off_rsd)
    valid_rms = len(_finite(off_rms))

    dead = [i for i, v in enumerate(snrs) if v is None or v <= 0]
    rms_bad: list[int] = []
    snr_bad: list[int] = []
    if valid_rms >= 3:
        method = "robust_channel_stats"
        rms_bad = [
            i for i, v in enumerate(off_rms)
            if i not in dead and _is_high_outlier(v, med_rms, sig_rms, threshold_sigma)
        ]
        bad = sorted(set(dead) | set(rms_bad))
        criteria = ["dead_or_missing_snr", "off_rms_high_outlier"]
        metrics = ["snr", "off:rms", "off:rsd"]
    else:
        # compatibility / fallback when psrstat only returned S/N
        method = "snr_mad"
        snr_bad = [
            i for i, v in enumerate(snrs)
            if i not in dead and _is_outlier(v, med_snr, sig_snr, threshold_sigma)
        ]
        bad = sorted(set(dead) | set(snr_bad))
        criteria = ["dead_or_missing_snr", "snr_outlier"]
        metrics = ["snr"]

    stats: dict[str, Any] = {
        "method": method,
        "metrics": metrics,
        "flagged_criteria": criteria,
        "threshold_sigma": threshold_sigma,
        "median_snr": _round(med_snr),
        "sigma_snr": _round(sig_snr),
        "median_off_rms": _round(med_rms, 3),
        "sigma_off_rms": _round(sig_rms, 3),
        "median_off_rsd": _round(med_rsd),
        "sigma_off_rsd": _round(sig_rsd),
        "n_channels": nchan_hint,
        "n_dead_channels": len(dead),
        "n_off_rms_outliers": len(rms_bad),
        "n_snr_outliers": len(snr_bad),
        "note": "per-channel psrstat chan loop (first sub-integration): "
                "dead/missing S/N and high-side off:rms outliers",
    }
    return bad, stats


async def _scan_subints(ctx: AppContext, path, threshold_sigma: float,
                        nsub: int) -> dict[str, Any] | None:
    """Per-subint outlier scan (snr, off:rms) across the full band."""
    if nsub <= 1:
        return None
    binary = _psrchive_tool(ctx, "psrstat")
    argv = psa.psrstat_subint_rfi_cmd(binary, str(path), nsub)
    try:
        run = await ctx.runner.run(argv, timeout_s=300.0)
    except PsrmcpError:
        return None
    if run.exit_code != 0:
        return None
    rows = psa.parse_psrstat_subint_rfi(run.stdout_text)
    if len(rows) < max(nsub // 2, 1):
        return None  # e.g. runner stub returning channel-shaped output

    snrs: list[float | None] = [None] * nsub
    off_rms: list[float | None] = [None] * nsub
    for row in rows:
        idx = int(row["index"])
        if 0 <= idx < nsub:
            snrs[idx] = row.get("snr")
            off_rms[idx] = row.get("off_rms")
    med_snr, sig_snr = _robust_stats(snrs)
    med_rms, sig_rms = _robust_stats(off_rms)
    dead = [i for i, v in enumerate(snrs) if v is None or v <= 0]
    valid_rms = len(_finite(off_rms))
    bad: list[int] = list(dead)
    criteria: list[str] = ["dead_or_missing_snr"]
    if valid_rms >= 3:
        bad += [
            i for i, v in enumerate(off_rms)
            if i not in dead and _is_high_outlier(v, med_rms, sig_rms, threshold_sigma)
        ]
        criteria.append("off_rms_high_outlier")
    else:
        bad += [
            i for i, v in enumerate(snrs)
            if i not in dead and _is_outlier(v, med_snr, sig_snr, threshold_sigma)
        ]
        criteria.append("snr_outlier")
    bad = sorted(set(bad))
    return {
        "n_subints": nsub,
        "scanned": len(rows),
        "bad_subints": bad,
        "n_bad": len(bad),
        "threshold_sigma": threshold_sigma,
        "flagged_criteria": criteria,
        "median_snr": _round(med_snr),
        "sigma_snr": _round(sig_snr),
        "median_off_rms": _round(med_rms, 3),
        "sigma_off_rms": _round(sig_rms, 3),
        "note": "per-subint psrstat subint loop across the band; zero-weight "
                "bad subints with rfi_zap.subints",
    }


async def _scan(ctx: AppContext, inp: RfiScanInput, progress) -> RfiScanResult:  # noqa: ANN001
    started = utcnow()
    t0 = time.monotonic()
    psr_info = await ctx.backends.require("psrchive")
    resolved = ctx.resolver.resolve(inp.archive, root=inp.root, what="archive")

    if inp.method == "spectral_kurtosis":
        raise env_missing("clfd", "the spectral_kurtosis method depends on clfd, which is not installed")
    if inp.method == "bandpass":
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            "the bandpass method has no psrstat bandpass expression in this PSRCHIVE build",
            hint="use method=psrchive_median (robust per-channel snr/off:rms flagging)",
        )

    vap_binary = _psrchive_tool(ctx, "vap")
    vap = await ctx.runner.run(psa.vap_cmd(vap_binary, str(resolved.resolved)), timeout_s=120.0)
    meta = psa.parse_vap(vap.stdout_text)
    nchan = int(meta.get("nchan") or 0)
    if nchan <= 0:
        raise format_unsupported(f"cannot determine the channel count: {resolved.resolved.name}")
    nsub = int(meta.get("nsubint") or 0)

    progress("measuring", 0.3)
    bad, stats = await _flag_stats(ctx, resolved.resolved, inp.threshold_sigma, nchan)
    if inp.scan_subints and nsub > 1:
        sub_stats = await _scan_subints(ctx, resolved.resolved, inp.threshold_sigma, nsub)
        if sub_stats is not None:
            stats["subint_scan"] = sub_stats

    plot_artifact = None
    warnings: list[WarningInfo] = []
    if inp.generate_plot and bad:
        plot_artifact = _plot_mask(ctx, bad, nchan, resolved.resolved.name, warnings)

    prov = make_provenance(
        tool="rfi_scan",
        backend="psrchive",
        backend_version=psr_info.version,
        params=inp.model_dump(mode="json"),
        started=started,
        duration_s=time.monotonic() - t0,
    )
    _ = prov
    return RfiScanResult(
        suggested_mask=SuggestedMask(
            channels=bad,
            fraction=len(bad) / nchan,
            n_channels=len(bad),
        ),
        statistics=stats,
        plot_artifact=plot_artifact,
        warnings=warnings,
    )


async def _count_zapped_profiles(ctx: AppContext, path) -> int:
    try:
        binary = _psrchive_tool(ctx, "psrstat")
        run = await ctx.runner.run(
            psa.psrstat_cmd(binary, str(path), ["nzap"]), timeout_s=120.0)
        val = psa.parse_psrstat(run.stdout_text).get("nzap")
        return int(val) if isinstance(val, (int, float)) else 0
    except (PsrmcpError, ValueError, TypeError):
        return 0


async def _zap(ctx: AppContext, inp: RfiZapInput, progress) -> RfiZapResult:  # noqa: ANN001
    started = utcnow()
    t0 = time.monotonic()
    psr_info = await ctx.backends.require("psrchive")
    binary = _psrchive_tool(ctx, "paz")
    resolved = ctx.resolver.resolve(inp.archive, root=inp.root, what="archive")

    vap = await ctx.runner.run(
        psa.vap_cmd(_psrchive_tool(ctx, "vap"), str(resolved.resolved)), timeout_s=120.0)
    meta = psa.parse_vap(vap.stdout_text)
    nchan_total = int(meta.get("nchan") or 0)
    nsub_total = int(meta.get("nsubint") or 0)

    warnings: list[WarningInfo] = []
    channels: list[int] = []
    algorithm: str | None = None
    channel_median = False
    median_window: int | None = None
    lawn_mow = False
    snr_cutoff: float | None = None
    mean_offset = False
    psrsh_script: str | None = None

    auto = inp.mask.auto
    if auto is not None:
        if auto.method == "psrchive_median":
            bad, _stats = await _flag_stats(ctx, resolved.resolved, auto.threshold_sigma, nchan_total)
            channels = bad
            algorithm = "psrchive_median"
        elif auto.method == "channel_median":
            channel_median = True
            median_window = auto.window
            algorithm = "channel_median"
        elif auto.method == "lawn_mow":
            lawn_mow = True
            algorithm = "lawn_mow"
        elif auto.method == "snr_cutoff":
            snr_cutoff = auto.threshold_sigma
            algorithm = "snr_cutoff"
        elif auto.method == "mean_offset":
            mean_offset = True
            algorithm = "mean_offset"
        elif auto.method == "tfzap":
            psrsh_script = "zap tfzap"
            algorithm = "tfzap"
        elif auto.method == "spectral_kurtosis":
            raise env_missing("clfd", "the spectral_kurtosis method depends on clfd, which is not installed")
        elif auto.method == "bandpass":
            raise PsrmcpError(
                ErrorCode.PROCESS_FAILED,
                "the bandpass method is not available in this PSRCHIVE build",
                hint="use mask.auto.method=channel_median, tfzap or psrchive_median",
            )
    else:
        channels = list(inp.mask.channels or [])
        algorithm = "channel_mask"

    has_ops = bool(
        channels or channel_median or lawn_mow or mean_offset
        or snr_cutoff is not None or psrsh_script is not None
        or inp.subints or inp.frequency_ranges_mhz or inp.edge_percent is not None
        or inp.variable_baseline or inp.negative_dropouts is not None
    )
    if not has_ops:
        raise PsrmcpError(ErrorCode.INVALID_INPUT, "empty mask: no channels or RFI operations to apply")
    # deterministic rule, enforced here instead of in prose: a channel-only mask
    # cannot treat time-domain RFI (see policies.py)
    warnings.extend(policies.zap_warnings(
        nsubint=nsub_total,
        channel_only=psrsh_script is None and not inp.subints
        and inp.negative_dropouts is None))

    job_tmp = ctx.ws.new_job_tmp(f"paz_{time.time_ns()}")
    # paz writes <input name>.<ext> NEXT TO the input file (not the process
    # cwd) — copy the input into the job tmp first
    import shutil

    local_src = job_tmp / resolved.resolved.name
    shutil.copy2(resolved.resolved, local_src)
    argv = psa.paz_rfi_cmd(
        binary, str(local_src),
        channel_mask=_channels_to_ranges(channels),
        freq_ranges_mhz=[(float(p[0]), float(p[1])) for p in inp.frequency_ranges_mhz],
        subints=inp.subints,
        edge_percent=inp.edge_percent,
        channel_median=channel_median,
        median_window=median_window,
        lawn_mow=lawn_mow,
        snr_cutoff=snr_cutoff,
        mean_offset=mean_offset,
        variable_baseline=inp.variable_baseline,
        negative_dropouts=inp.negative_dropouts,
        psrsh_script=psrsh_script,
    )
    progress("zapping", 0.5)
    run = await ctx.runner.run(argv, cwd=job_tmp, timeout_s=1800.0)
    produced = sorted(job_tmp.glob("*.paz")) + sorted(job_tmp.glob("*.ar")) + sorted(job_tmp.glob("*.fits"))
    if run.exit_code != 0 or not produced:
        log_id = log_artifact_from_stderr(ctx, job_key="paz", stderr=run.stderr_tail(), argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"paz failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )

    n_profiles = 0
    if channels:
        n_channels = len(set(channels))
    else:
        n_profiles = await _count_zapped_profiles(ctx, produced[0])
        if nsub_total > 0 and n_profiles and n_profiles % nsub_total == 0:
            n_channels = n_profiles // nsub_total
        elif nsub_total == 1:
            n_channels = n_profiles
        else:
            n_channels = 0
        if n_profiles and n_channels == 0:
            warnings.append(WarningInfo(
                code="W_RFI_PROFILES_ZAPPED",
                message=f"{algorithm} zero-weighted {n_profiles} sub-integration/channel "
                        f"profiles (not whole channels)",
                severity="info",
            ))
        elif algorithm in ("lawn_mow", "mean_offset") and n_profiles == 0:
            warnings.append(WarningInfo(
                code="W_RFI_ALGORITHM",
                message=f"{algorithm} modifies profile data without setting channel weights; "
                        f"zapped channel count is 0",
                severity="info",
            ))

    prov = make_provenance(
        tool="rfi_zap",
        backend="paz" if psrsh_script is None else "paz+psrsh",
        backend_version=psr_info.version,
        params=inp.model_dump(mode="json"),
        started=started,
        duration_s=time.monotonic() - t0,
        command=argv,
    )
    ref = ctx.store.commit(
        src_path=produced[0],
        filename=produced[0].name,
        kind=ArtifactKind.ARCHIVE,
        format_name="PSRARCHIVE",
        provenance=prov,
        parents=[resolved.artifact_id] if resolved.artifact_id else None,
    )
    progress("complete", 1.0)
    return RfiZapResult(
        artifact=ref,
        n_channels_zapped=n_channels,
        zapped_fraction=n_channels / nchan_total if nchan_total else 0.0,
        n_profiles_zapped=n_profiles,
        algorithm=algorithm,
        warnings=warnings,
    )


def _parse_worker_output(text: str) -> dict[str, Any]:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        raise PsrmcpError(ErrorCode.PROCESS_FAILED, "RFI worker produced no output")
    try:
        resp = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"RFI worker output is not JSON: {exc}",
            details={"stdout_tail": text[-2000:]},
        ) from exc
    if not resp.get("ok", False):
        code_raw = str(resp.get("code", "E_PROCESS_FAILED"))
        try:
            code = ErrorCode(code_raw)
        except ValueError:
            code = ErrorCode.PROCESS_FAILED
        raise PsrmcpError(code, str(resp.get("message", "RFI worker failed")))
    return resp


async def _clean(ctx: AppContext, inp: RfiCleanInput, progress) -> RfiCleanResult:  # noqa: ANN001
    started = utcnow()
    t0 = time.monotonic()
    psr_info = await ctx.backends.require("psrchive")
    resolved = ctx.resolver.resolve(inp.archive, root=inp.root, what="archive")
    warnings: list[WarningInfo] = []

    job_tmp = ctx.ws.new_job_tmp(f"rfi_clean_{time.time_ns()}")
    out_fits = job_tmp / "cleaned.fits"

    # Input is usually already PSRFITS (psradd writes FITS even with .ar name):
    # let the worker read it directly (no copy / psrconv / pam template overhead).
    try:
        with resolved.resolved.open("rb") as fh:
            is_fits = fh.read(9) == b"SIMPLE  ="
    except OSError:
        is_fits = False
    if is_fits:
        progress("cleaning", 0.2)
        fits_path = resolved.resolved
    else:
        local_src = job_tmp / "rfi_input.ar"
        shutil.copy2(resolved.resolved, local_src)
        progress("converting", 0.1)
        conv_argv = psa.psrconv_cmd(_psrchive_tool(ctx, "psrconv"), str(local_src), "fits", "psrfits")
        conv = await ctx.runner.run(conv_argv, cwd=job_tmp, timeout_s=ctx.cfg.server.job_timeout_s,
                                    cancel=CancelHook())
        fits_path = job_tmp / "rfi_input.fits"
        if conv.exit_code != 0 or not fits_path.is_file():
            log_id = log_artifact_from_stderr(ctx, job_key="psrconv", stderr=conv.stderr_tail(), argv=conv_argv)
            raise PsrmcpError(
                ErrorCode.PROCESS_FAILED,
                f"psrconv failed (exit code {conv.exit_code}): {conv.stderr_tail(300)}",
                log_artifact_id=log_id,
            )
        progress("cleaning", 0.25)

    # robust per-bin clipping + inverse-variance weighting in the worker
    request = {
        "input_fits": str(fits_path),
        "output_fits": str(out_fits),
        "threshold_sigma": inp.threshold_sigma,
        "off_phase_ranges": inp.off_phase_ranges,
        "weighting": inp.weighting,
        "zero_channels": inp.zero_channels,
    }
    worker_argv = [ctx.python_exe, "-m", _RFI_WORKER_MODULE]
    run = await ctx.runner.run(
        worker_argv,
        cwd=job_tmp,
        stdin_bytes=json.dumps(request).encode("utf-8"),
        timeout_s=ctx.cfg.server.job_timeout_s,
        cancel=CancelHook(),
    )
    if run.exit_code != 0:
        log_id = log_artifact_from_stderr(ctx, job_key="rfi_clean", stderr=run.stderr_tail(), argv=worker_argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"RFI worker failed (exit code {run.exit_code}): {run.stderr_tail(300)}",
            log_artifact_id=log_id,
        )
    resp = _parse_worker_output(run.stdout_text)
    if not out_fits.is_file():
        raise PsrmcpError(ErrorCode.PROCESS_FAILED, "RFI worker produced no output archive")
    for w in resp.get("warnings") or []:
        warnings.append(WarningInfo(
            code=str(w.get("code", "W_RFI_CLEAN")),
            message=str(w.get("message", "")),
            severity="warning",
        ))

    progress("writing", 0.9)
    prov = make_provenance(
        tool="rfi_clean",
        backend="psrmcp-rfi",
        backend_version=psr_info.version,
        params=inp.model_dump(mode="json") | {
            "off_mode": resp.get("off_mode"),
            "off_bins": resp.get("off_bins"),
            "median_keep_fraction": resp.get("median_keep_fraction"),
            "n_channels_zeroed": resp.get("n_channels_zeroed"),
        },
        started=started,
        duration_s=time.monotonic() - t0,
        command=worker_argv,
    )
    base = inp.output_name or (resolved.resolved.stem + "_clean")
    ref = ctx.store.commit(
        src_path=out_fits,
        filename=base + ".fits",
        kind=ArtifactKind.ARCHIVE,
        format_name="PSRFITS",
        provenance=prov,
        parents=[resolved.artifact_id] if resolved.artifact_id else None,
    )
    plot_artifact = None
    if inp.generate_plot:
        cleaned_path = ctx.store.lookup_id(ref.artifact_id)
        if cleaned_path is not None:
            plot_artifact = _plot_rfi_clean_comparison(
                ctx, fits_path, cleaned_path,
                inp.output_name or resolved.resolved.stem,
                warnings,
                parents=[p for p in (resolved.artifact_id, ref.artifact_id) if p],
            )
    progress("complete", 1.0)
    return RfiCleanResult(
        artifact=ref,
        n_subints_in=int(resp.get("nsub_in") or 0),
        threshold_sigma=float(resp.get("threshold_sigma", inp.threshold_sigma)),
        off_mode=str(resp.get("off_mode", "auto")),
        off_bins=int(resp.get("off_bins") or 0),
        weighting=str(resp.get("weighting", inp.weighting)),
        zero_channels=list(resp.get("zero_channels") or []),
        weights=RfiCleanWeights(
            min=resp.get("weights_min"),
            median=resp.get("weights_median"),
            max=resp.get("weights_max"),
            n_zero=int(resp.get("n_channels_zeroed") or 0),
            n_channels=int(resp.get("nchan") or 0),
        ),
        median_keep_fraction=resp.get("median_keep_fraction"),
        min_keep_fraction=resp.get("min_keep_fraction"),
        noise_median=resp.get("noise_median"),
        plot_artifact=plot_artifact,
        warnings=warnings,
    )


def _plot_rfi_clean_comparison(
    ctx: AppContext, before_fits: Path, after_fits: Path, name: str,
    warnings: list[WarningInfo], *, parents: list[str] | None = None,
) -> str | None:
    """Render a before/after pulse-profile comparison PNG for rfi_clean."""
    started = utcnow()
    t0 = time.monotonic()
    try:
        import matplotlib

        from ..plotting.profile_plots import load_profile_archive, plot_rfi_comparison

        before_panel = load_profile_archive(before_fits)
        after_panel = load_profile_archive(after_fits)
        plot_name = f"{Path(str(name)).stem}_rfi_before_after.png"
        png = ctx.ws.new_job_tmp(f"rfiplot_{time.time_ns()}") / plot_name
        plot_rfi_comparison(
            before_panel, after_panel, png,
            title=f"RFI cleaning: {before_panel.src_name} (before vs after)"
                  if before_panel.src_name and before_panel.src_name != "UNKNOWN"
                  else None,
        )
        ref = ctx.store.commit(
            src_path=png,
            filename=plot_name,
            kind=ArtifactKind.PLOT,
            format_name="png",
            provenance=make_provenance(
                tool="rfi_clean",
                backend="matplotlib",
                backend_version=getattr(matplotlib, "__version__", None),
                params={"comparison": "before_after", "normalize": "peak"},
                started=started,
                duration_s=time.monotonic() - t0,
            ),
            parents=parents or None,
        )
        return ref.artifact_id
    except Exception as exc:  # noqa: BLE001 — plotting must not fail the tool
        warnings.append(WarningInfo(
            code="W_PLOT_UNAVAILABLE",
            message=f"RFI comparison plot unavailable: {exc}",
            severity="info",
        ))
        return None


def _plot_mask(ctx: AppContext, bad: list[int], nchan: int, name: str, warnings: list[WarningInfo]) -> str | None:
    try:
        from ..plotting.profile_plots import plot_channel_mask

        from pathlib import Path as _Path
        plot_name = f"{_Path(str(name)).stem}_rfi_mask.png"
        png = ctx.ws.new_job_tmp(f"rfiplot_{time.time_ns()}") / plot_name
        plot_channel_mask(bad, nchan, png, title=f"RFI mask: {name}")
        from ..execution.workspace import utcnow as _now

        ref = ctx.store.commit(
            src_path=png,
            filename=plot_name,
            kind=ArtifactKind.PLOT,
            format_name="png",
            provenance=make_provenance(
                tool="rfi_scan",
                backend="matplotlib",
                backend_version=None,
                params={"nchan": nchan},
                started=_now(),
                duration_s=0.0,
            ),
        )
        return ref.artifact_id
    except Exception as exc:
        warnings.append(WarningInfo(
            code="W_PLOT_FAILED",
            message=f"mask plot generation failed: {exc}",
            severity="info",
        ))
        return None
