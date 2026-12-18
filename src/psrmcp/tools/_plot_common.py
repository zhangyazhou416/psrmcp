"""Shared helpers for tools that generate matplotlib plot artifacts."""

from __future__ import annotations

import shutil
from pathlib import Path

from ..errors import ErrorCode, PsrmcpError
from ..execution.workspace import utcnow
from ..models.common import ArtifactKind, WarningInfo
from ._common import AppContext, log_artifact_from_stderr, make_provenance


async def ensure_psrfits(
    ctx: AppContext, path: Path, job_tmp: Path, name: str, *, tool_fn=None,
) -> Path:
    """Return a PSRFITS path for plotting; convert non-FITS via psrconv."""
    path = Path(path)
    try:
        with path.open("rb") as fh:
            is_fits = fh.read(9) == b"SIMPLE  ="
    except OSError:
        is_fits = False
    if is_fits:
        return path
    if tool_fn is None:
        from .archive import _tool as tool_fn  # type: ignore[assignment]
    local_src = job_tmp / f"{name}.ar"
    shutil.copy2(path, local_src)
    from ..adapters import psrchive as psa
    from ..execution.runner import CancelHook

    argv = psa.psrconv_cmd(tool_fn(ctx, "psrconv"), str(local_src), "fits", "psrfits")
    run = await ctx.runner.run(
        argv, cwd=job_tmp, timeout_s=ctx.cfg.server.job_timeout_s, cancel=CancelHook())
    fits_path = job_tmp / f"{name}.fits"
    if run.exit_code != 0 or not fits_path.exists():
        log_id = log_artifact_from_stderr(ctx, job_key="psrconv",
                                          stderr=run.stderr_tail(), argv=argv)
        raise PsrmcpError(
            ErrorCode.PROCESS_FAILED,
            f"psrconv failed converting {path.name} for plotting "
            f"(exit code {run.exit_code}): {run.stderr_tail(200)}",
            log_artifact_id=log_id,
        )
    return fits_path


async def load_products_for_plot(ctx: AppContext, path: Path, job_tmp: Path, name: str,
                                 *, tool_fn=None):
    """Convert to PSRFITS if needed and load :class:`ArchiveProducts`."""
    from ..plotting.archive_io import load_archive_products

    fits_path = await ensure_psrfits(ctx, path, job_tmp, name, tool_fn=tool_fn)
    return load_archive_products(fits_path)


async def load_panel_for_plot(ctx: AppContext, path: Path, job_tmp: Path, name: str,
                              *, tool_fn=None):
    """Convert to PSRFITS if needed and load a :class:`SubbandPanel`."""
    from ..plotting.profile_plots import load_profile_archive

    fits_path = await ensure_psrfits(ctx, path, job_tmp, name, tool_fn=tool_fn)
    return load_profile_archive(fits_path)


def commit_plot(
    ctx: AppContext,
    path: Path,
    filename: str,
    *,
    tool: str,
    params: dict,
    parents: list[str] | None = None,
) -> str:
    """Commit a rendered figure as a plot artifact (format from suffix)."""
    import matplotlib

    fmt = path.suffix.lstrip(".").lower() or "png"
    ref = ctx.store.commit(
        src_path=path,
        filename=filename,
        kind=ArtifactKind.PLOT,
        format_name=fmt,
        provenance=make_provenance(
            tool=tool,
            backend="matplotlib",
            backend_version=getattr(matplotlib, "__version__", None),
            params=params,
            started=utcnow(),
            duration_s=0.0,
        ),
        parents=parents or None,
    )
    return ref.artifact_id


def plot_warning(warnings: list[WarningInfo], message: str,
                 code: str = "W_PLOT_UNAVAILABLE") -> None:
    warnings.append(WarningInfo(code=code, message=message, severity="info"))
