"""workflow_run + workflow_resume (TOOLS.md 5.37/5.40): ordered multi-tool
composition with placeholder chaining and a small, deterministic workflow DSL.

  - `${<step-id>.<dotted.path>}` placeholders, `${id.path[*].field}` wildcard lists
  - `when`: condition evaluated before a step (skips it when false)
  - `expect`: assertion evaluated after a step succeeds (fails it when false)
  - `foreach` + `item_var`: run a tool once per list element
  - `on_error`: stop (default) | skip (tolerate and continue) | retry (with `retries`)
  - run state is persisted as a JSON artifact; `workflow_resume` continues a
    stopped run from its failed/skipped steps with the stored results.

Long-running step tools are forced inline (execution_mode=sync) so the chain
completes deterministically inside one call.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from .. import flow
from ..errors import ErrorCode, PsrmcpError
from ..execution.workspace import utcnow
from ..models.common import ArtifactKind, ErrorBody, WarningInfo
from ..models.inputs import (
    RunPlanInput,
    WorkflowResumeInput,
    WorkflowRunInput,
    WorkflowStepInput,
    WorkflowSubStepInput,
)
from ..models.results import (
    WorkflowItemReport,
    WorkflowRunResult,
    WorkflowStepReport,
    WorkflowStepStatus,
)
from ._common import AppContext, make_provenance
from .registry import ToolRegistry, ToolSpec

_PLACEHOLDER = re.compile(r"\$\{([^}]+)\}")


def register(reg: ToolRegistry) -> None:
    reg.add(ToolSpec(
        name="workflow_run",
        description="Run an ordered workflow of several tools in one call. Each step is "
                    "{id?, tool, args}; pass plan_id=<plan_processing result> instead of steps "
                    "to expand the stored plan on the server (mutually exclusive with steps). "
                    "Later steps reference earlier results with ${<step-id>.<path>} placeholders "
                    "and wildcard lists ${id.path[*].field}. Step controls: when, expect, "
                    "foreach + item_var (parallel=true + max_concurrency; or `steps` as a "
                    "per-item sub-workflow), on_error=stop|skip|retry with retries. Long-running "
                    "steps run inline; the first non-tolerated failure stops the chain (completed "
                    "steps keep their artifacts; remaining are skipped). State is saved as a JSON "
                    "artifact (run_artifact) for workflow_resume. Long task; supports async and "
                    "cancellation.",
        input_model=WorkflowRunInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_run,
        long_task=True,
    ))
    reg.add(ToolSpec(
        name="workflow_resume",
        description="Continue a persisted workflow_run from where it stopped: re-runs the "
                    "failed step and every step skipped because the chain stopped, reusing "
                    "the stored results of completed steps (placeholders keep working). "
                    "`step_args` merges new arguments into specific step ids before "
                    "resuming (e.g. fix a parameter of the failed step). The resumed run "
                    "commits a new state artifact with the same run_id. Long task; "
                    "supports async and cancellation.",
        input_model=WorkflowResumeInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_resume,
        long_task=True,
    ))


def register_small_model(reg: ToolRegistry) -> None:
    """Extra tool exposed only in the small-model profile: run a stored plan
    by its plan_id with a one-field schema."""
    reg.add(ToolSpec(
        name="run_plan",
        description="Execute a plan returned by plan_processing using its plan_id "
                    "(call after the user confirms the plan). Expands the stored plan and "
                    "runs its steps in order; returns per-step status, artifacts and the "
                    "final result. Long task; supports async and cancellation.",
        input_model=RunPlanInput,
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        handler=_run_plan,
        long_task=True,
    ))


async def _run_plan(ctx: AppContext, inp: RunPlanInput, progress) -> WorkflowRunResult:
    return await _run(ctx, WorkflowRunInput(plan_id=inp.plan_id, execution_mode="sync"),
                      progress)


# ---------------------------------------------------------------------------
# placeholder + condition evaluation
# ---------------------------------------------------------------------------

def resolve_args(value: Any, results: dict[str, Any]) -> Any:
    """Recursively substitute `${...}` placeholders in step arguments."""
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


def _path_error(expr: str, walked: str, msg: str, node: Any) -> PsrmcpError:
    available = list(node) if isinstance(node, dict) else type(node).__name__
    return PsrmcpError(
        ErrorCode.INVALID_INPUT,
        f"workflow placeholder ${{{expr}}}: {msg} at '{walked}' (available: {available})",
        hint="check the step result schema in TOOLS.md; list wildcard syntax is ${id.path[*].field}",
    )


def _lookup(expr: str, results: dict[str, Any]) -> Any:
    parts = expr.split(".")
    head = parts[0]
    if head.endswith("[*]"):
        # wildcard over a top-level foreach result list:
        # ${step[*].artifact.artifact_id} -> [id1, id2, ...]
        step_id = head[:-3]
        if step_id not in results:
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                f"workflow placeholder ${{{expr}}}: step {step_id!r} has no result yet "
                f"(available: {', '.join(results) or 'none'})",
                hint="reference an earlier step id, e.g. ${fold.artifact.artifact_id}",
            )
        node = results[step_id]
        if not isinstance(node, list):
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                f"workflow placeholder ${{{expr}}}: step {step_id!r} is not a list "
                f"(got {type(node).__name__}); ${step_id}[*] is only for foreach steps",
            )
        if not parts[1:]:
            return node
        return [_walk(item, parts[1:], expr, f"{step_id}[*]") for item in node]
    step_id = head
    if step_id not in results:
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT,
            f"workflow placeholder ${{{expr}}}: step {step_id!r} has no result yet "
            f"(available: {', '.join(results) or 'none'})",
            hint="reference an earlier step id, e.g. ${fold.artifact.artifact_id}",
        )
    return _walk(results[step_id], parts[1:], expr, step_id)


def _walk(node: Any, segments: list[str], expr: str, walked: str) -> Any:
    if not segments:
        return node
    seg = segments[0]
    if seg.endswith("[*]"):
        key = seg[:-3]
        if not isinstance(node, dict) or key not in node:
            raise _path_error(expr, walked, f"path segment {key!r} not found", node)
        seq = node[key]
        if not isinstance(seq, list):
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                f"workflow placeholder ${{{expr}}}: '{key}' at '{walked}' is not a list "
                f"(got {type(seq).__name__})",
            )
        sub_walked = f"{walked}.{key}[*]"
        return [_walk(item, segments[1:], expr, sub_walked) for item in seq]
    if isinstance(node, dict) and seg in node:
        return _walk(node[seg], segments[1:], expr, f"{walked}.{seg}")
    if isinstance(node, list):
        try:
            idx = int(seg)
        except ValueError:
            raise _path_error(expr, walked, f"path segment {seg!r} not valid for a list", node) from None
        try:
            item = node[idx]
        except IndexError:
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                f"workflow placeholder ${{{expr}}}: list index {idx} out of range at "
                f"'{walked}' (length {len(node)})",
            ) from None
        return _walk(item, segments[1:], expr, f"{walked}.{seg}")
    raise _path_error(expr, walked, f"path segment {seg!r} not found", node)


_COND_TOKEN = re.compile(
    r"\$\{[^}]+\}|'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|"
    r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|==|!=|>=|<=|>|<|true|false|and|or",
    re.IGNORECASE,
)


def eval_condition(expr: str, results: dict[str, Any]) -> bool:
    """Evaluate a `when`/`expect` condition: operands are `${id.path}`
    placeholders, numbers, quoted strings or true/false; comparisons
    == != > >= < <= can be combined with and/or (left-to-right, no
    parentheses). A bare operand is truthy-tested."""
    text = (expr or "").strip()
    tokens: list[str] = []
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        m = _COND_TOKEN.match(text, pos)
        if not m:
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                f"invalid workflow condition near {text[pos:pos + 24]!r}: {expr!r}",
                hint="use ${id.path} operands with == != > >= < <= joined by and/or",
            )
        tokens.append(m.group(0))
        pos = m.end()
    if not tokens:
        raise PsrmcpError(ErrorCode.INVALID_INPUT, "empty workflow condition")
    parser = _CondParser(tokens, results, expr)
    value = parser.parse()
    if parser.i != len(tokens):
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT,
            f"unexpected token {tokens[parser.i]!r} in workflow condition: {expr!r}",
        )
    return bool(value)


class _CondParser:
    _OPS = ("==", "!=", ">=", "<=", ">", "<")

    def __init__(self, tokens: list[str], results: dict[str, Any], expr: str) -> None:
        self.tokens = tokens
        self.results = results
        self.expr = expr
        self.i = 0

    def parse(self) -> Any:
        return self._or()

    def _or(self) -> Any:
        value = self._and()
        while self._peek_kw("or"):
            self.i += 1
            right = self._and()
            value = bool(value) or bool(right)
        return value

    def _and(self) -> Any:
        value = self._cmp()
        while self._peek_kw("and"):
            self.i += 1
            right = self._cmp()
            value = bool(value) and bool(right)
        return value

    def _peek_kw(self, kw: str) -> bool:
        return self.i < len(self.tokens) and self.tokens[self.i].lower() == kw

    def _cmp(self) -> Any:
        left = self._operand()
        if self.i < len(self.tokens) and self.tokens[self.i] in self._OPS:
            op = self.tokens[self.i]
            self.i += 1
            right = self._operand()
            return _compare(left, right, op, self.expr)
        return left

    def _operand(self) -> Any:
        if self.i >= len(self.tokens):
            raise PsrmcpError(ErrorCode.INVALID_INPUT,
                              f"incomplete workflow condition: {self.expr!r}")
        tok = self.tokens[self.i]
        self.i += 1
        low = tok.lower()
        if tok.startswith("${") and tok.endswith("}"):
            return _lookup(tok[2:-1], self.results)
        if low == "true":
            return True
        if low == "false":
            return False
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
            return tok[1:-1]
        try:
            if any(c in tok for c in ".eE"):
                return float(tok)
            return int(tok)
        except ValueError:
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                f"invalid operand {tok!r} in workflow condition: {self.expr!r}") from None


def _compare(left: Any, right: Any, op: str, expr: str) -> bool:
    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    try:
        if isinstance(left, bool) or isinstance(right, bool):
            raise TypeError("booleans are not ordered")
        lv, rv = float(left), float(right)
    except (TypeError, ValueError):
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT,
            f"cannot compare {left!r} {op} {right!r} in workflow condition: {expr!r}",
        ) from None
    if op == ">":
        return lv > rv
    if op == ">=":
        return lv >= rv
    if op == "<":
        return lv < rv
    return lv <= rv


# ---------------------------------------------------------------------------
# engine
# ---------------------------------------------------------------------------

def _error_from_result(res) -> ErrorBody:
    err = (res.structured_content or {}).get("error") or {}
    try:
        return ErrorBody.model_validate(err)
    except Exception:  # noqa: BLE001
        return ErrorBody(
            code=ErrorCode.PROCESS_FAILED.value,
            message=str(err.get("message", "step failed"))[:300],
            retryable=False, details={},
        )


async def _invoke(reg: ToolRegistry, tool: str, args: dict[str, Any], progress=None):
    """Run one tool call inline. Returns (ok, structured, summary, error, duration)."""
    t0 = time.monotonic()
    spec = reg.spec(tool)
    if spec is None:
        return False, None, None, ErrorBody(
            code=ErrorCode.INVALID_INPUT.value,
            message=f"unknown tool {tool!r}", retryable=False, details={}), 0.0
    call_args = dict(args)
    if "execution_mode" in spec.input_model.model_fields:
        call_args["execution_mode"] = "sync"
    try:
        res = await reg.dispatch(tool, call_args, with_flow=False, progress=progress)
    except PsrmcpError as exc:
        return False, None, None, ErrorBody.model_validate(exc.as_dict()), time.monotonic() - t0
    dur = time.monotonic() - t0
    structured = res.structured_content if isinstance(res.structured_content, dict) else None
    if res.is_error:
        return False, structured, None, _error_from_result(res), dur
    summary = res.content[0].text if res.content else ""
    return True, structured, summary, None, dur


def _artifacts_of(structured: Any) -> list[str]:
    return [a["artifact_id"] for a in flow.collect_artifacts(structured or {})]


async def _run_tool_step(reg: ToolRegistry, step: WorkflowStepInput,
                         args: dict[str, Any], progress=None) -> tuple[bool, Any, str | None, ErrorBody | None, float, int]:
    """Run one tool invocation with the step's retry policy.
    Returns (ok, structured, summary, error, total_duration, attempts)."""
    max_attempts = 1 + (step.retries if step.on_error == "retry" else 0)
    attempts = 0
    total = 0.0
    result: tuple[bool, Any, str | None, ErrorBody | None] = (False, None, None, None)
    while True:
        attempts += 1
        try:
            ok, structured, summary, err, dur = await _invoke(reg, step.tool, args, progress=progress)
        except PsrmcpError as exc:
            ok, structured, summary, err, dur = (
                False, None, None, ErrorBody.model_validate(exc.as_dict()), 0.0)
        total += dur
        result = (ok, structured, summary, err)
        if ok or attempts >= max_attempts:
            break
    ok, structured, summary, err = result
    return ok, structured, summary, err, total, attempts


async def _run_substeps(reg: ToolRegistry, substeps: list[WorkflowSubStepInput],
                        scope: dict[str, Any], outer_results: dict[str, Any],
                        progress=None) -> tuple[bool, Any, str | None, ErrorBody | None, float, int, list[str]]:
    """Run a per-item sub-workflow sequentially. Returns
    (ok, final_structured, final_summary, error, duration, attempts, artifacts)."""
    local_results = dict(outer_results)
    local_results.update(scope)
    total = 0.0
    attempts = 1
    artifacts: list[str] = []
    final_structured: Any = None
    final_summary: str | None = None
    for idx, sub in enumerate(substeps):
        sub_id = sub.id or f"sub{idx}"
        if sub.when is not None:
            try:
                proceed = eval_condition(sub.when, local_results)
            except PsrmcpError as exc:
                return False, None, None, ErrorBody.model_validate(exc.as_dict()), total, attempts, artifacts
            if not proceed:
                local_results.pop(sub_id, None)
                continue
        sub_progress = None
        if progress is not None:
            def sub_progress(phase, value, _tool=sub.tool):
                progress(f"{_tool} · {phase}", value)
        try:
            args = resolve_args(sub.args, local_results)
            ok, structured, summary, err, dur, att = await _run_tool_step(
                reg, sub, args, progress=sub_progress)
        except PsrmcpError as exc:
            ok, structured, summary, dur, att = False, None, None, 0.0, 1
            err = ErrorBody.model_validate(exc.as_dict())
        total += dur
        attempts = max(attempts, att)
        if not ok:
            if sub.on_error == "skip":
                local_results.pop(sub_id, None)
                continue
            return False, None, summary, err, total, attempts, artifacts
        local_results[sub_id] = structured
        artifacts.extend(_artifacts_of(structured))
        final_structured = structured
        final_summary = summary
        if sub.expect is not None:
            try:
                ok_expect = eval_condition(sub.expect, local_results)
                err = None
            except PsrmcpError as exc:
                ok_expect = False
                err = ErrorBody.model_validate(exc.as_dict())
            if not ok_expect:
                if err is None:
                    err = ErrorBody(
                        code=ErrorCode.PROCESS_FAILED.value,
                        message=f"expectation failed for substep '{sub_id}': {sub.expect}",
                        retryable=False, details={})
                if sub.on_error == "skip":
                    continue
                return False, None, summary, err, total, attempts, artifacts
    return True, final_structured, final_summary, None, total, attempts, artifacts

async def _execute(ctx: AppContext, reg: ToolRegistry, steps: list[WorkflowStepInput],
                   results: dict[str, Any], reports_by_id: dict[str, WorkflowStepReport],
                   progress) -> tuple[list[WorkflowStepReport], bool, list[WarningInfo]]:
    """Execute the given steps in order, filling reports_by_id (may already
    contain reports of completed steps from a previous run). Returns
    (ordered_reports, succeeded, warnings)."""
    warnings: list[WarningInfo] = []
    stopped = False
    failed_at: str | None = None
    fatal_failure = False

    for idx, step in enumerate(steps):
        step_id = step.id or f"step{idx}"
        display_tool = step.tool or "substeps"
        if stopped:
            reports_by_id[step_id] = WorkflowStepReport(
                id=step_id, tool=display_tool, status=WorkflowStepStatus.SKIPPED,
                detail=f"skipped: workflow stopped at '{failed_at}'",
            )
            continue
        progress(f"step {idx + 1}/{len(steps)}: {display_tool}",
                 min(0.05 + 0.9 * idx / max(len(steps), 1), 0.95))

        # --- condition ---
        if step.when is not None:
            try:
                proceed = eval_condition(step.when, results)
            except PsrmcpError as exc:
                reports_by_id[step_id] = WorkflowStepReport(
                    id=step_id, tool=display_tool, status=WorkflowStepStatus.FAILED,
                    error=ErrorBody.model_validate(exc.as_dict()), detail="invalid `when` condition",
                )
                stopped = True
                fatal_failure = True
                failed_at = step_id
                continue
            if not proceed:
                reports_by_id[step_id] = WorkflowStepReport(
                    id=step_id, tool=display_tool, status=WorkflowStepStatus.SKIPPED,
                    detail=f"condition false: {step.when}",
                )
                continue

        # --- foreach ---
        if step.foreach is not None:
            try:
                items = resolve_args(step.foreach, results)
            except PsrmcpError as exc:
                reports_by_id[step_id] = WorkflowStepReport(
                    id=step_id, tool=display_tool, status=WorkflowStepStatus.FAILED,
                    error=ErrorBody.model_validate(exc.as_dict()), detail="invalid `foreach` expression",
                )
                stopped = True
                fatal_failure = True
                failed_at = step_id
                continue
            if isinstance(items, str) and items.strip().startswith("["):
                try:
                    items = json.loads(items)
                except json.JSONDecodeError:
                    pass
            if not isinstance(items, list):
                err = ErrorBody(
                    code=ErrorCode.INVALID_INPUT.value,
                    message=f"foreach expression must resolve to a list (got {type(items).__name__}): "
                            f"{step.foreach}",
                    retryable=False, details={})
                reports_by_id[step_id] = WorkflowStepReport(
                    id=step_id, tool=display_tool, status=WorkflowStepStatus.FAILED,
                    error=err, detail="invalid `foreach` expression")
                stopped = True
                fatal_failure = True
                failed_at = step_id
                continue

            if step.parallel:
                progress(f"step {idx + 1}/{len(steps)}: {display_tool} "
                         f"(parallel x{min(step.max_concurrency, len(items))})",
                         min(0.05 + 0.9 * idx / max(len(steps), 1), 0.95))

            nsteps = max(len(steps), 1)
            nitems = max(len(items), 1)

            async def run_element(pos: int, element: Any):
                step_start = 0.05 + 0.9 * idx / nsteps
                step_end = 0.05 + 0.9 * (idx + 1) / nsteps
                item_start = step_start + (step_end - step_start) * pos / nitems
                item_end = step_start + (step_end - step_start) * (pos + 1) / nitems
                label = f"step {idx + 1}/{len(steps)}: {display_tool} · item {pos + 1}/{len(items)}"

                def item_progress(phase: str, value: float, _label=label,
                                  _s=item_start, _e=item_end) -> None:
                    v = max(0.0, min(1.0, float(value)))
                    progress(f"{_label} · {phase}", _s + (_e - _s) * v)

                progress(f"{label} — start", item_start)
                scope = dict(results)
                scope[step.item_var] = element
                if step.steps is not None:
                    ok, structured, summary, err, dur, attempts, arts = await _run_substeps(
                        reg, step.steps, scope, results, progress=item_progress)
                else:
                    try:
                        args = resolve_args(step.args, scope)
                        ok, structured, summary, err, dur, attempts = await _run_tool_step(
                            reg, step, args, progress=item_progress)
                    except PsrmcpError as exc:
                        ok, structured, summary, dur, attempts = False, None, None, 0.0, 1
                        err = ErrorBody.model_validate(exc.as_dict())
                    arts = _artifacts_of(structured) if ok else []
                progress(f"{label} — {'done' if ok else 'failed'}", item_end)
                return ok, structured, summary, err, dur, attempts, arts

            if step.parallel:
                sem = asyncio.Semaphore(step.max_concurrency)
                abort = asyncio.Event()

                async def worker(pos: int, element: Any):
                    if abort.is_set():
                        return pos, None
                    async with sem:
                        if abort.is_set():
                            return pos, None
                        r = await run_element(pos, element)
                        if not r[0] and step.on_error != "skip":
                            abort.set()
                        return pos, r

                raw = await asyncio.gather(
                    *(worker(i, el) for i, el in enumerate(items)))
            else:
                raw = []
                aborted = False
                for i, el in enumerate(items):
                    if aborted:
                        raw.append((i, None))
                        continue
                    r = await run_element(i, el)
                    raw.append((i, r))
                    if not r[0] and step.on_error != "skip":
                        aborted = True

            item_reports: list[WorkflowItemReport] = []
            item_results: list[Any] = []
            item_artifacts: dict[int, list[str]] = {}
            first_error: ErrorBody | None = None
            item_failed = False
            for pos, payload in sorted(raw, key=lambda pair: pair[0]):
                if payload is None:
                    item_reports.append(WorkflowItemReport(
                        index=pos, status=WorkflowStepStatus.SKIPPED))
                    continue
                ok, structured, summary, err, dur, attempts, arts = payload
                if ok:
                    item_reports.append(WorkflowItemReport(
                        index=pos, status=WorkflowStepStatus.OK, duration_s=dur,
                        summary=(summary or "")[:600] or None,
                        artifacts=arts,
                        result=structured, attempts=attempts,
                    ))
                    item_results.append(structured)
                    item_artifacts[pos] = arts
                    continue
                item_failed = True
                first_error = first_error or err
                item_reports.append(WorkflowItemReport(
                    index=pos, status=WorkflowStepStatus.FAILED, duration_s=dur,
                    error=err, result=None, attempts=attempts,
                ))
                item_results.append(None)

            results[step_id] = item_results
            artifacts = [a for regs in item_artifacts.values() for a in regs]
            parent = WorkflowStepReport(
                id=step_id, tool=display_tool,
                status=WorkflowStepStatus.OK if not item_failed else WorkflowStepStatus.FAILED,
                duration_s=sum(r.duration_s for r in item_reports),
                summary=f"{sum(1 for r in item_reports if r.status == WorkflowStepStatus.OK)}"
                        f"/{len(items)} element(s) ok",
                artifacts=artifacts,
                result=item_results,
                attempts=max((r.attempts for r in item_reports), default=1),
                items=item_reports,
            )
            if item_failed:
                parent.error = first_error
                if step.on_error == "skip":
                    parent.tolerated = True
                    parent.detail = "failed (on_error=skip): continued"
                    reports_by_id[step_id] = parent
                    warnings.append(WarningInfo(
                        code="W_WORKFLOW_STEP_TOLERATED",
                        message=f"step '{step_id}' failed but on_error=skip continued: "
                                f"{(first_error.message if first_error else '')[:200]}",
                        severity="warning",
                    ))
                    continue
                reports_by_id[step_id] = parent
                stopped = True
                fatal_failure = True
                failed_at = step_id
                continue
            # expect applies to the whole foreach result
            if step.expect is not None:
                try:
                    ok_expect = eval_condition(step.expect, results)
                except PsrmcpError as exc:
                    ok_expect = False
                    parent.error = ErrorBody.model_validate(exc.as_dict())
                if not ok_expect:
                    results.pop(step_id, None)
                    parent.status = WorkflowStepStatus.FAILED
                    parent.detail = "expectation failed"
                    if parent.error is None:
                        parent.error = ErrorBody(
                            code=ErrorCode.PROCESS_FAILED.value,
                            message=f"expectation failed for step '{step_id}': {step.expect}",
                            retryable=False, details={})
                    if step.on_error == "skip":
                        parent.tolerated = True
                        parent.detail = "failed (on_error=skip): expectation failed"
                        reports_by_id[step_id] = parent
                        warnings.append(WarningInfo(
                            code="W_WORKFLOW_STEP_TOLERATED",
                            message=f"step '{step_id}' expectation failed but on_error=skip continued",
                            severity="warning",
                        ))
                        continue
                    reports_by_id[step_id] = parent
                    stopped = True
                    fatal_failure = True
                    failed_at = step_id
                    continue
            reports_by_id[step_id] = parent
            continue

        # --- single tool invocation ---
        results.pop(step_id, None)
        step_start = 0.05 + 0.9 * idx / max(len(steps), 1)
        step_end = 0.05 + 0.9 * (idx + 1) / max(len(steps), 1)

        def step_progress(phase: str, value: float, _s=step_start, _e=step_end) -> None:
            v = max(0.0, min(1.0, float(value)))
            progress(f"step {idx + 1}/{len(steps)}: {display_tool} · {phase}",
                     _s + (_e - _s) * v)

        try:
            args = resolve_args(step.args, results)
            ok, structured, summary, err, dur, attempts = await _run_tool_step(
                reg, step, args, progress=step_progress)
        except PsrmcpError as exc:
            ok, structured, summary, dur, attempts = False, None, None, 0.0, 1
            err = ErrorBody.model_validate(exc.as_dict())

        if not ok:
            report = WorkflowStepReport(
                id=step_id, tool=display_tool, status=WorkflowStepStatus.FAILED,
                duration_s=dur, error=err, attempts=attempts,
            )
            if step.on_error == "skip":
                report.tolerated = True
                report.detail = "failed (on_error=skip): continued"
                reports_by_id[step_id] = report
                warnings.append(WarningInfo(
                    code="W_WORKFLOW_STEP_TOLERATED",
                    message=f"step '{step_id}' failed but on_error=skip continued: "
                            f"{(err.message if err else '')[:200]}",
                    severity="warning",
                ))
                continue
            reports_by_id[step_id] = report
            stopped = True
            fatal_failure = True
            failed_at = step_id
            continue

        results[step_id] = structured
        report = WorkflowStepReport(
            id=step_id, tool=display_tool, status=WorkflowStepStatus.OK,
            duration_s=dur, summary=(summary or "")[:600] or None,
            artifacts=_artifacts_of(structured), result=structured, attempts=attempts,
        )

        if step.expect is not None:
            try:
                ok_expect = eval_condition(step.expect, results)
            except PsrmcpError as exc:
                ok_expect = False
                report.error = ErrorBody.model_validate(exc.as_dict())
            if not ok_expect:
                results.pop(step_id, None)
                report.status = WorkflowStepStatus.FAILED
                report.result = None
                report.artifacts = []
                report.detail = "expectation failed"
                if report.error is None:
                    report.error = ErrorBody(
                        code=ErrorCode.PROCESS_FAILED.value,
                        message=f"expectation failed for step '{step_id}': {step.expect}",
                        retryable=False, details={})
                if step.on_error == "skip":
                    report.tolerated = True
                    report.detail = "failed (on_error=skip): expectation failed"
                    reports_by_id[step_id] = report
                    warnings.append(WarningInfo(
                        code="W_WORKFLOW_STEP_TOLERATED",
                        message=f"step '{step_id}' expectation failed but on_error=skip continued",
                        severity="warning",
                    ))
                    continue
                reports_by_id[step_id] = report
                stopped = True
                fatal_failure = True
                failed_at = step_id
                continue
        reports_by_id[step_id] = report

    ordered = [reports_by_id[s.id] for s in steps if s.id in reports_by_id]
    # include any reports from earlier steps not in this subset (resume case)
    for rep in reports_by_id.values():
        if rep not in ordered:
            ordered.append(rep)
    succeeded = not fatal_failure
    if stopped:
        warnings.append(WarningInfo(
            code="W_WORKFLOW_STEP_FAILED",
            message="a workflow step failed; completed steps remain available in `steps`",
            severity="warning",
        ))
    return ordered, succeeded, warnings


# ---------------------------------------------------------------------------
# state persistence
# ---------------------------------------------------------------------------

def _done_ids(reports: list[WorkflowStepReport]) -> list[str]:
    done = []
    for r in reports:
        if r.status == WorkflowStepStatus.OK:
            done.append(r.id)
        elif r.status == WorkflowStepStatus.SKIPPED and (r.detail or "").startswith("condition"):
            done.append(r.id)
        elif r.status == WorkflowStepStatus.FAILED and r.tolerated:
            done.append(r.id)
    return done


def _state_payload(run_id: str, steps: list[WorkflowStepInput],
                   reports: list[WorkflowStepReport], results: dict[str, Any],
                   succeeded: bool, resumed: bool) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "version": 1,
        "created_at": utcnow().isoformat(),
        "succeeded": succeeded,
        "resumed": resumed,
        "steps": [s.model_dump(mode="json") for s in steps],
        "reports": [r.model_dump(mode="json") for r in reports],
        "results": results,
        "done_ids": _done_ids(reports),
    }


async def _save_state(ctx: AppContext, tool: str, params: dict[str, Any], payload: dict[str, Any],
                      started, duration_s: float):
    prov = make_provenance(
        tool=tool, backend="psrmcp", backend_version=None, params=params,
        started=started, duration_s=duration_s,
    )
    text = json.dumps(payload, ensure_ascii=False, indent=1, default=str)
    try:
        ref = ctx.store.commit_text(
            text=text, filename=f"workflow_{payload['run_id']}.json",
            kind=ArtifactKind.OTHER, format_name="workflow-state", provenance=prov)
        return ref.artifact_id
    except PsrmcpError:
        return None


def _final_result(reports: list[WorkflowStepReport]) -> Any:
    for rep in reversed(reports):
        if rep.status == WorkflowStepStatus.OK:
            return rep.result
    return None


# ---------------------------------------------------------------------------
# handlers
# ---------------------------------------------------------------------------

async def _run(ctx: AppContext, inp: WorkflowRunInput, progress) -> WorkflowRunResult:
    reg = ctx.registry
    if reg is None:
        raise PsrmcpError(ErrorCode.INTERNAL,
                          "workflow_run requires the tool registry (server not assembled via build_registry)")
    started = utcnow()
    t0 = time.monotonic()
    steps = list(inp.steps)
    if inp.plan_id:
        stored = (getattr(ctx, "plans", {}) or {}).get(inp.plan_id)
        if stored is None:
            raise PsrmcpError(
                ErrorCode.INVALID_INPUT,
                f"unknown or expired plan_id: {inp.plan_id}",
                hint="plans live for the current server session; call plan_processing "
                     "again to get a fresh plan_id, or pass steps directly",
            )
        try:
            steps = [WorkflowStepInput.model_validate(s) for s in stored.get("steps", [])]
        except Exception as exc:  # noqa: BLE001
            raise PsrmcpError(ErrorCode.INVALID_INPUT,
                              f"stored plan {inp.plan_id} is invalid: {exc}") from exc
    results: dict[str, Any] = {}
    reports_by_id: dict[str, WorkflowStepReport] = {}

    reports, succeeded, warnings = await _execute(ctx, reg, steps, results, reports_by_id, progress)
    run_id = "wf_" + uuid.uuid4().hex[:12]
    payload = _state_payload(run_id, steps, reports, results, succeeded, resumed=False)
    params = inp.model_dump(mode="json")
    if inp.plan_id:
        params["steps"] = [s.model_dump(mode="json") for s in steps]
    artifact_id = await _save_state(ctx, "workflow_run", params,
                                    payload, started, time.monotonic() - t0)
    warnings = list(warnings)
    if artifact_id is None:
        warnings.append(WarningInfo(
            code="W_WORKFLOW_STATE_UNAVAILABLE",
            message="workflow state could not be persisted; workflow_resume will not be able to continue this run",
            severity="warning",
        ))
    run_artifact = None
    if artifact_id is not None:
        try:
            run_artifact = ctx.store.get(artifact_id)
        except PsrmcpError:
            run_artifact = None
    progress("complete", 1.0)
    return WorkflowRunResult(
        succeeded=succeeded,
        steps=reports,
        final_result=_final_result(reports) if succeeded else None,
        run_id=run_id,
        run_artifact=run_artifact,
        resumed=False,
        warnings=warnings,
    )


async def _resume(ctx: AppContext, inp: WorkflowResumeInput, progress) -> WorkflowRunResult:
    reg = ctx.registry
    if reg is None:
        raise PsrmcpError(ErrorCode.INTERNAL,
                          "workflow_resume requires the tool registry (server not assembled via build_registry)")
    started = utcnow()
    t0 = time.monotonic()

    ref = inp.state_artifact
    if ref.startswith("art_"):
        path = ctx.store.lookup_id(ref)
        if path is None:
            raise PsrmcpError(ErrorCode.NOT_FOUND, f"unknown workflow state artifact: {ref}")
    else:
        path = ctx.resolver.resolve(ref, root=inp.root, what="workflow state").resolved
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PsrmcpError(ErrorCode.INVALID_INPUT,
                          f"cannot read workflow state: {exc}") from exc
    if not isinstance(payload, dict) or "steps" not in payload:
        raise PsrmcpError(ErrorCode.INVALID_INPUT,
                          "not a workflow state artifact (missing 'steps')")

    try:
        run_input = WorkflowRunInput.model_validate({"steps": payload["steps"]})
    except Exception as exc:  # noqa: BLE001
        raise PsrmcpError(ErrorCode.INVALID_INPUT,
                          f"invalid workflow state steps: {exc}") from exc
    steps = list(run_input.steps)
    steps_by_id = {s.id: s for s in steps}

    # merge step_args overrides
    if inp.step_args:
        for sid, override in inp.step_args.items():
            if sid not in steps_by_id:
                raise PsrmcpError(
                    ErrorCode.INVALID_INPUT,
                    f"step_args refers to unknown step id {sid!r} (steps: {', '.join(steps_by_id)})")
            steps_by_id[sid].args = {**(steps_by_id[sid].args or {}), **(override or {})}

    reports_by_id: dict[str, WorkflowStepReport] = {}
    for raw in payload.get("reports") or []:
        try:
            rep = WorkflowStepReport.model_validate(raw)
        except Exception:  # noqa: BLE001
            continue
        reports_by_id[rep.id] = rep
    results: dict[str, Any] = dict(payload.get("results") or {})

    done = set(_done_ids(list(reports_by_id.values())))
    pending = [s.id for s in steps if s.id not in done]
    warnings: list[WarningInfo] = []

    if not pending:
        reports = [reports_by_id[s.id] for s in steps if s.id in reports_by_id]
        succeeded = not any(r.status == WorkflowStepStatus.FAILED and not r.tolerated
                            for r in reports)
        warnings.append(WarningInfo(
            code="W_WORKFLOW_NOTHING_TO_RESUME",
            message="workflow has no pending steps (all steps are completed, condition-skipped or tolerated)",
            severity="info",
        ))
        run_id = str(payload.get("run_id") or "wf_unknown")
        artifact_id = await _save_state(ctx, "workflow_resume", inp.model_dump(mode="json"),
                                        _state_payload(run_id, steps, reports, results,
                                                       succeeded, resumed=True),
                                        started, time.monotonic() - t0)
        run_artifact = ctx.store.get(artifact_id) if artifact_id else None
        return WorkflowRunResult(
            succeeded=succeeded, steps=reports,
            final_result=_final_result(reports) if succeeded else None,
            run_id=run_id, run_artifact=run_artifact, resumed=True, warnings=warnings,
        )

    # drop stale results of pending steps
    for sid in pending:
        results.pop(sid, None)

    pending_steps = [s for s in steps if s.id in pending]
    new_reports, succeeded, exec_warnings = await _execute(
        ctx, reg, pending_steps, results, reports_by_id, progress)
    warnings.extend(exec_warnings)
    reports = [reports_by_id[s.id] for s in steps if s.id in reports_by_id]
    # ensure reports exist for every step in plan order (skipped ones from stop)
    for s in steps:
        if s.id not in reports_by_id:
            reports.append(WorkflowStepReport(
                id=s.id, tool=s.tool, status=WorkflowStepStatus.SKIPPED,
                detail="not executed"))
    reports = sorted(reports, key=lambda r: [s.id for s in steps].index(r.id))

    run_id = str(payload.get("run_id") or ("wf_" + uuid.uuid4().hex[:12]))
    new_payload = _state_payload(run_id, steps, reports, results, succeeded, resumed=True)
    artifact_id = await _save_state(ctx, "workflow_resume", inp.model_dump(mode="json"),
                                    new_payload, started, time.monotonic() - t0)
    if artifact_id is None:
        warnings.append(WarningInfo(
            code="W_WORKFLOW_STATE_UNAVAILABLE",
            message="resumed workflow state could not be persisted",
            severity="warning",
        ))
    run_artifact = None
    if artifact_id is not None:
        try:
            run_artifact = ctx.store.get(artifact_id)
        except PsrmcpError:
            run_artifact = None
    progress("complete", 1.0)
    return WorkflowRunResult(
        succeeded=succeeded,
        steps=reports,
        final_result=_final_result(reports) if succeeded else None,
        run_id=run_id,
        run_artifact=run_artifact,
        resumed=True,
        warnings=warnings,
    )
