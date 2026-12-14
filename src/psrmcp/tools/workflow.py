"""workflow_run (TOOLS.md 5.37): generic ordered multi-tool composition.

Steps call other registered tools in sequence; later steps reference earlier
structured results with `${<step-id>.<dotted.path>}` placeholders, so artifact
IDs and scalar values chain deterministically in one request. Long-running
step tools are forced inline (execution_mode=sync) so the chain always
completes inside this call — the whole workflow is one job when it exceeds
long_job_threshold_s.

Composite-tool rule (TOOLS.md 6): steps run in order, the first failure stops
the chain (remaining steps are reported as skipped), completed steps keep
their artifacts/results, and `succeeded=false` identifies the failed step.
"""

from __future__ import annotations

import re
import time
from typing import Any

from mcp.types import ToolAnnotations

from .. import flow
from ..errors import ErrorCode, PsrmcpError
from ..execution.workspace import utcnow
from ..models.common import ErrorBody, WarningInfo
from ..models.inputs import WorkflowRunInput
from ..models.results import (
    WorkflowRunResult,
    WorkflowStepReport,
    WorkflowStepStatus,
)
from ._common import AppContext
from .registry import ToolRegistry, ToolSpec

_PLACEHOLDER = re.compile(r"\$\{([^}]+)\}")


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="workflow_run",
        description="Run an ordered workflow of several tools in one call: each step is "
                    "{id?, tool, args}; later steps reference earlier structured results "
                    "with ${<step-id>.<path>} placeholders (e.g. "
                    "\"${fold.artifact.artifact_id}\" or \"${scan.suggested_mask.channels}\"; "
                    "a whole-string placeholder keeps the JSON type). Long-running step "
                    "tools run inline so the chain completes in order. The first failure "
                    "stops the chain: completed steps keep their artifacts/results and "
                    "the remaining steps are reported as skipped. Use this instead of "
                    "manually chaining tools for complex tasks. Long task; supports "
                    "async and cancellation.",
        input_model=WorkflowRunInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_run,
        long_task=True,
    ))


async def _run(ctx: AppContext, inp: WorkflowRunInput, progress) -> WorkflowRunResult:
    reg = ctx.registry
    if reg is None:
        raise PsrmcpError(
            ErrorCode.INTERNAL,
            "workflow_run requires the tool registry (server not assembled via build_registry)",
        )

    started = utcnow()
    t0 = time.monotonic()
    results: dict[str, Any] = {}
    reports: list[WorkflowStepReport] = []
    last_result: dict[str, Any] | None = None
    succeeded = True
    failed = False

    for i, step in enumerate(inp.steps):
        step_id = step.id or f"step{i}"
        if failed:
            reports.append(WorkflowStepReport(
                id=step_id, tool=step.tool, status=WorkflowStepStatus.SKIPPED,
            ))
            continue
        progress(f"step {i + 1}/{len(inp.steps)}: {step.tool}",
                 min(0.05 + 0.9 * i / len(inp.steps), 0.95))
        t_step = time.monotonic()

        try:
            args = resolve_args(step.args, results)
            spec = reg.spec(step.tool)
            if spec is None:
                raise PsrmcpError(
                    ErrorCode.INVALID_INPUT,
                    f"workflow step {step_id!r}: unknown tool {step.tool!r}",
                    hint="use a tool name from tools/list",
                )
            if "execution_mode" in spec.input_model.model_fields:
                args = dict(args)
                args["execution_mode"] = "sync"
            res = await reg.dispatch(step.tool, args, with_flow=False)
        except PsrmcpError as exc:
            reports.append(WorkflowStepReport(
                id=step_id, tool=step.tool, status=WorkflowStepStatus.FAILED,
                duration_s=time.monotonic() - t_step,
                error=ErrorBody.model_validate(exc.as_dict()),
            ))
            succeeded = False
            failed = True
            continue

        structured = res.structured_content if isinstance(res.structured_content, dict) else None
        if res.is_error:
            err = (structured or {}).get("error") or {
                "code": ErrorCode.PROCESS_FAILED.value,
                "message": "step failed",
                "retryable": False,
                "details": {},
            }
            reports.append(WorkflowStepReport(
                id=step_id, tool=step.tool, status=WorkflowStepStatus.FAILED,
                duration_s=time.monotonic() - t_step,
                error=ErrorBody.model_validate(err),
            ))
            succeeded = False
            failed = True
            continue

        summary = res.content[0].text if res.content else ""
        artifacts = [a["artifact_id"] for a in flow.collect_artifacts(structured or {})]
        results[step_id] = structured or {}
        last_result = structured
        reports.append(WorkflowStepReport(
            id=step_id, tool=step.tool, status=WorkflowStepStatus.OK,
            duration_s=time.monotonic() - t_step,
            summary=summary[:600] or None,
            artifacts=artifacts,
            result=structured,
        ))

    _ = started, t0
    progress("complete", 1.0)
    warnings: list[WarningInfo] = []
    if not succeeded:
        warnings.append(WarningInfo(
            code="W_WORKFLOW_STEP_FAILED",
            message="a workflow step failed; completed steps remain available in `steps`",
            severity="warning",
        ))
    return WorkflowRunResult(
        succeeded=succeeded,
        steps=reports,
        final_result=last_result if succeeded else None,
        warnings=warnings,
    )


def resolve_args(value: Any, results: dict[str, Any]) -> Any:
    """Recursively substitute `${id.path}` placeholders in step arguments."""
    if isinstance(value, str):
        return _resolve_string(value, results)
    if isinstance(value, list):
        return [resolve_args(v, results) for v in value]
    if isinstance(value, dict):
        return {k: resolve_args(v, results) for k, v in value.items()}
    return value


def _resolve_string(text: str, results: dict[str, Any]) -> Any:
    if "${" not in text:
        return text
    whole = _PLACEHOLDER.fullmatch(text)
    if whole:
        return _lookup(whole.group(1), results)
    return _PLACEHOLDER.sub(lambda m: str(_lookup(m.group(1), results)), text)


def _lookup(expr: str, results: dict[str, Any]) -> Any:
    parts = expr.split(".")
    step_id = parts[0]
    if step_id not in results:
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT,
            f"workflow placeholder ${{{expr}}}: step {step_id!r} has no result yet "
            f"(available: {', '.join(results) or 'none'})",
            hint="reference an earlier step id, e.g. ${fold.artifact.artifact_id}",
        )
    node: Any = results[step_id]
    walked = step_id
    for seg in parts[1:]:
        if isinstance(node, dict) and seg in node:
            node = node[seg]
        elif isinstance(node, list):
            try:
                node = node[int(seg)]
            except (ValueError, IndexError):
                raise PsrmcpError(
                    ErrorCode.INVALID_INPUT,
                    f"workflow placeholder ${{{expr}}}: list index {seg!r} not valid at "
                    f"'{walked}' (length {len(node)})",
                    hint="use a numeric list index, e.g. ${split.archives.0.artifact_id}",
                ) from None
        else:
            available = list(node) if isinstance(node, dict) else type(node).__name__
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                f"workflow placeholder ${{{expr}}}: path segment {seg!r} not found at "
                f"'{walked}' (available: {available})",
                hint="check the step result schema in TOOLS.md",
            )
        walked += "." + seg
    return node
