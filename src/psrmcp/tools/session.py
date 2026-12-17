"""session_summary (TOOLS.md 5.44): current-session overview.

Summarizes the session's artifacts (counts by kind, most recent list with
provenance tool/parents), the latest reusable products (archive, standard
profile, ephemeris/par, tim, mask, plot, workflow state), recent calls from
the call journal, and rule-based next-step suggestions. Read-only.
"""

from __future__ import annotations

import json

from mcp.types import ToolAnnotations

from ..models.common import ArtifactKind, WarningInfo
from ..models.inputs import SessionSummaryInput
from ..models.results import (
    ReusableProducts,
    SessionArtifactSummary,
    SessionRecentCall,
    SessionSummaryResult,
)
from ._common import AppContext
from .registry import ToolRegistry, ToolSpec


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="session_summary",
        description="Summarize the current session in one call: artifact counts by kind, the "
                    "most recent artifacts with their provenance tool/parents, the latest "
                    "reusable products (archive, standard profile, ephemeris/par, tim, mask, "
                    "plot, workflow state), recent tool calls, and rule-based next-step "
                    "suggestions (e.g. resume a stopped workflow, quality_check the latest "
                    "archive, extract TOAs, fit/compare timing). Read-only.",
        input_model=SessionSummaryInput,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_summary,
    ))


async def _summary(ctx: AppContext, inp: SessionSummaryInput, progress) -> SessionSummaryResult:
    refs = sorted(ctx.store.iter_index(), key=lambda r: r.created_at)
    counts: dict[str, int] = {}
    for ref in refs:
        key = str(ref.kind)
        counts[key] = counts.get(key, 0) + 1

    recent = list(reversed(refs))[: inp.limit]
    artifacts: list[SessionArtifactSummary] = []
    for ref in recent:
        artifacts.append(SessionArtifactSummary(
            artifact_id=ref.artifact_id,
            filename=(ref.path or ref.artifact_id).rsplit("/", 1)[-1],
            kind=str(ref.kind),
            format=ref.format,
            size_bytes=ref.size_bytes,
            tool=ref.provenance.tool if ref.provenance else None,
            parents=list(ref.parents or []),
            created_at=ref.created_at.isoformat() if ref.created_at else None,
        ))

    def latest(pred) -> object | None:
        for ref in reversed(refs):
            if pred(ref):
                return ref
        return None

    la = latest(lambda r: r.kind == ArtifactKind.ARCHIVE)
    ls = latest(lambda r: r.kind == ArtifactKind.PROFILE)
    le = latest(lambda r: r.kind in (ArtifactKind.EPHEMERIS, ArtifactKind.PAR))
    lt = latest(lambda r: r.kind == ArtifactKind.TIM)
    lm = latest(lambda r: r.kind == ArtifactKind.MASK)
    lp = latest(lambda r: r.kind == ArtifactKind.PLOT)
    lw = latest(lambda r: r.format == "workflow-state")
    reusable = ReusableProducts(
        latest_archive=la.artifact_id if la else None,
        latest_standard_profile=ls.artifact_id if ls else None,
        latest_ephemeris=le.artifact_id if le else None,
        latest_tim=lt.artifact_id if lt else None,
        latest_mask=lm.artifact_id if lm else None,
        latest_plot=lp.artifact_id if lp else None,
        latest_workflow_state=lw.artifact_id if lw else None,
    )

    calls: list[SessionRecentCall] = []
    if inp.include_calls:
        for rec in list(reversed(ctx.flow_log[-10:])):
            outs: list[str] = []
            for item in rec.get("outputs") or []:
                if isinstance(item, dict) and item.get("id"):
                    outs.append(str(item["id"]))
                elif isinstance(item, str):
                    outs.append(item)
            calls.append(SessionRecentCall(
                tool=str(rec.get("tool", "")),
                ok=bool(rec.get("ok", True)),
                summary=(rec.get("summary") or "")[:200] or None,
                outputs=outs,
                at=rec.get("at"),
            ))

    suggested: list[str] = []
    if lw is not None:
        try:
            p = ctx.ws.root / str(lw.path)
            state = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            if not state.get("succeeded", True):
                suggested.append(
                    f"resume the stopped workflow: workflow_resume(state_artifact='{lw.artifact_id}', "
                    f"step_args={{...}})")
        except Exception:  # noqa: BLE001 — suggestion only
            pass
    if la is not None:
        suggested.append(f"assess the latest archive: quality_check(archive='{la.artifact_id}')")
        suggested.append(
            f"plan the next reduction: plan_processing(goal='reduce', input='{la.artifact_id}')")
    if ls is not None and la is not None and lt is None:
        suggested.append(
            f"extract TOAs: toa_extract(archive='{la.artifact_id}', "
            f"standard_profile='{ls.artifact_id}')")
    if lt is not None and le is not None:
        suggested.append(
            f"fit the timing model: timing_fit(par='{le.artifact_id}', tim='{lt.artifact_id}')")
        suggested.append(
            f"or compare backends: compare_timing_models(par='{le.artifact_id}', "
            f"tim='{lt.artifact_id}')")
    if not refs:
        suggested.append(
            "no artifacts yet: start with plan_processing(goal=..., input=...) then workflow_run")

    warnings: list[WarningInfo] = []
    if len(refs) > inp.limit:
        warnings.append(WarningInfo(
            code="W_SESSION_TRUNCATED",
            message=f"listing the {inp.limit} most recent of {len(refs)} artifacts; "
                    "raise limit to see more",
            severity="info",
        ))
    progress("complete", 1.0)
    return SessionSummaryResult(
        total_artifacts=len(refs),
        counts_by_kind=counts,
        artifacts=artifacts,
        reusable=reusable,
        recent_calls=calls,
        suggested_next=suggested,
        warnings=warnings,
        process_summary=(str(path) if (path := getattr(
            getattr(ctx, "process_log", None), "summary_path", None)) else None),
    )
