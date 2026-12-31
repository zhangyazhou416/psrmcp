"""pulsar_environment (TOOLS.md 5.1)."""

from __future__ import annotations

import time

from mcp.types import ToolAnnotations

from .. import SERVER_NAME, __version__
from ..models.common import BackendInfo, CatalogMeta, CatalogMode, WarningInfo
from ..models.inputs import ProcessDirNewInput, PulsarEnvironmentInput
from ..models.results import (
    EnvironmentResult,
    EnvironmentServerInfo,
    LimitsInfo,
    ProcessDirNewResult,
    WorkspaceInfo,
)
from ._common import AppContext, disk_free_bytes
from .registry import ToolRegistry, ToolSpec


def register(reg: ToolRegistry) -> None:
    reg.add(
        ToolSpec(
            name="pulsar_environment",
        description=(
            "Returns the server version, available backends (dspsr/psrchive/tempo2/psrcat/presto/pint), "
            "data roots, workspace, and resource limits. Recommended as the first call of each session. "
            "Unavailable backends do not raise; they report a reason in backends."
        ),
            input_model=PulsarEnvironmentInput,
            annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
            handler=run,
        )
    )
    reg.add(
        ToolSpec(
            name="process_dir_new",
            description=(
                "Start a fresh session sub-layer inside the current dataset's process directory "
                "(processed/<dataset-code>_<name>/<session>_<n>) for subsequent tool calls, leaving "
                "the previous one untouched. Dataset switches are automatic (responses flag "
                "W_PROCESS_DATA_CHANGE); call this only when the user explicitly asks to separate "
                "the process records of a rerun."
            ),
            input_model=ProcessDirNewInput,
            annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
            handler=run_process_dir_new,
        )
    )


async def run(ctx: AppContext, inp: PulsarEnvironmentInput, progress) -> EnvironmentResult:  # noqa: ANN001
    started = time.monotonic()
    infos: dict[str, BackendInfo] = await ctx.backends.probe_all(refresh=inp.refresh)

    warnings: list[WarningInfo] = []
    for name, info in sorted(infos.items()):
        if not info.available:
            warnings.append(
                WarningInfo(
                    code="W_BACKEND_MISSING",
                    message=f"backend {name} unavailable: {info.reason or 'not found'}",
                    severity="info",
                    details={"backend": name},
                )
            )

    workspace = ctx.ws.root
    quota = int(ctx.cfg.limits.max_output_gb * 1024**3)
    catalog_mode = CatalogMode(ctx.cfg.catalog.mode) if ctx.cfg.catalog.mode in ("local", "online") else CatalogMode.CACHE

    result = EnvironmentResult(
        server=EnvironmentServerInfo(
            name=SERVER_NAME,
            version=__version__,
            mcp_protocol_version=ctx.mcp_protocol_version,
        ),
        backends={name: info.model_dump() for name, info in sorted(infos.items())},
        data_roots=[str(p.expanduser()) for p in ctx.cfg.data.read_roots],
        workspace=WorkspaceInfo(
            root=str(workspace),
            free_bytes=disk_free_bytes(workspace),
            quota_bytes=quota,
        ),
        catalog=CatalogMeta(
            source="psrcat" if ctx.backends.cached("psrcat") and infos.get("psrcat", BackendInfo(available=False)).available
            else "atnf-online",
            version="unknown",
            retrieved_at=_utcnow(),
            mode=catalog_mode,
        ),
        limits=LimitsInfo(
            max_threads=ctx.cfg.limits.max_threads,
            max_input_bytes=ctx.cfg.limits.max_input_bytes,
            max_output_bytes=ctx.cfg.limits.max_output_bytes,
            job_timeout_s=int(ctx.cfg.server.job_timeout_s),
        ),
        warnings=warnings,
    )
    _ = started
    return result


def _utcnow():
    from ..execution.workspace import utcnow

    return utcnow()


async def run_process_dir_new(ctx: AppContext, inp: ProcessDirNewInput, progress) -> ProcessDirNewResult:  # noqa: ANN001
    _ = progress
    journal = getattr(ctx, "process_log", None)
    if journal is None:
        return ProcessDirNewResult(
            note="process journal disabled ([server] process_dir is empty)")
    info = journal.rotate(inp.reason)
    if info is None:
        root = str(getattr(journal, "root", "") or "")
        return ProcessDirNewResult(
            process_dir=root or None,
            reason=inp.reason,
            note="process_dir_unique=false keeps one exact directory; nothing rotated",
        )
    return ProcessDirNewResult(
        previous_dir=info.get("previous_dir"),
        process_dir=info.get("process_dir"),
        reason=inp.reason,
    )
