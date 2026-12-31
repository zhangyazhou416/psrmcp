"""Tool registry: contract-driven registration, dispatch, error envelope (TOOLS.md 1.3/1.5)."""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import traceback
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import BaseModel, ValidationError

from .. import flow
from ..errors import ErrorCode, PsrmcpError, invalid_input
from ..models.common import AsyncAccepted, JobStatus
from ._common import AppContext, DEFAULT_PROGRESS, ProgressFn

log = logging.getLogger(__name__)

Handler = Callable[[AppContext, Any, ProgressFn], Awaitable[Any]]


@dataclass
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    annotations: ToolAnnotations
    handler: Handler
    long_task: bool = False
    # optional compact schema shown to clients; `input_model` still validates
    # (used by tools with many options, e.g. dedisperse's `advanced`)
    schema_model: type[BaseModel] | None = None


class ToolRegistry:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._specs: dict[str, ToolSpec] = {}

    def add(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"duplicate tool: {spec.name}")
        self._specs[spec.name] = spec

    def spec(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def names(self) -> list[str]:
        return sorted(self._specs)

    # -- MCP list_tools -------------------------------------------------------

    def mcp_tools(self) -> list[Tool]:
        tools = []
        for spec in self._specs.values():
            tools.append(
                Tool(
                    name=spec.name,
                    description=spec.description,
                    inputSchema=_input_schema(spec.schema_model or spec.input_model),
                    annotations=spec.annotations,
                )
            )
        return tools

    # -- MCP call_tool --------------------------------------------------------

    async def dispatch(self, name: str, arguments: dict[str, Any] | None,
                       *, with_flow: bool = True,
                       progress: Callable[[str, float], None] | None = None) -> CallToolResult:
        spec = self._specs.get(name)
        n0 = self._history_len()

        journal = getattr(self.ctx, "process_log", None)
        journal_record = None
        change_notice: str | None = None

        def emit(out: CallToolResult) -> CallToolResult:
            if not with_flow:
                return out
            return self._with_flow(name, arguments, out,
                                   commands=self._commands_since(n0),
                                   journal_record=journal_record,
                                   change_notice=change_notice)

        if spec is None:
            return emit(_error_result(_unknown_tool_error(name, self.names())))
        if with_flow and journal is not None:
            journal_record = journal.start(name, arguments or {}, description=spec.description)
            if journal_record is not None:
                try:
                    change_notice = journal.take_data_change_notice()
                except Exception:  # noqa: BLE001
                    change_notice = None

        def report_progress(phase: str, value: float) -> None:
            if journal is not None and journal_record is not None:
                journal.update_progress(journal_record, phase, value)
            if progress is not None:
                try:
                    progress(phase, value)
                except Exception:  # noqa: BLE001
                    log.debug("progress callback failed", exc_info=True)

        try:
            try:
                tool_input = spec.input_model.model_validate(arguments or {})
            except ValidationError as exc:
                raise _validation_error(spec.name, exc, spec.input_model) from exc

            mode = getattr(tool_input, "execution_mode", None)
            # Long-capable tools: sync runs inline; async returns a job
            # immediately; auto (TOOLS.md 1.4) runs as a job but waits up to
            # long_job_threshold_s — fast runs come back as normal results,
            # slow ones fall back to a job_id.
            if spec.long_task and str(mode) != "sync":
                out = await self._submit_job(spec, tool_input, mode=str(mode),
                                             report_progress=report_progress)
                return emit(out)

            handler_progress = report_progress if (progress is not None or journal is not None) else DEFAULT_PROGRESS
            result = await spec.handler(self.ctx, tool_input, handler_progress)
            out = _result_envelope(result)
            return emit(out)
        except PsrmcpError as exc:
            # commands run before the failure are still reported — they are
            # what the user needs to reproduce the failing step
            return emit(_error_result(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("tool %s crashed", name)
            return emit(
                _error_result(
                    PsrmcpError(
                        ErrorCode.INTERNAL,
                        f"{type(exc).__name__}: {exc}",
                        details={"traceback": traceback.format_exc()[-2000:]},
                    )
                )
            )

    # -- command capture (reproducibility) --------------------------------

    def _history_len(self) -> int:
        """Monotonic command counter (not len(history), which is capped)."""
        seq = getattr(self.ctx.runner, "history_seq", None)
        if isinstance(seq, int):
            return seq
        history = getattr(self.ctx.runner, "history", None) or []
        return len(history)

    def _commands_since(self, n0: int) -> list[dict[str, Any]]:
        history = getattr(self.ctx.runner, "history", None) or []
        if hasattr(self.ctx.runner, "history_seq"):
            items = [h for h in history if getattr(h, "seq", 0) > n0]
        else:
            items = history[n0:]
        out: list[dict[str, Any]] = []
        for h in items:
            argv = list(getattr(h, "argv", []) or [])
            if _is_backend_probe(argv):
                continue  # backend version probes are not part of the workflow
            out.append(h.as_dict())
        return out

    def _with_flow(self, name: str, arguments: dict[str, Any] | None,
                   out: CallToolResult, *, commands: list[dict[str, Any]] | None = None,
                   journal_record: dict[str, Any] | None = None,
                   change_notice: str | None = None) -> CallToolResult:
        """Append the call-flow diagram and the reproduction commands to the
        response text and record the call in the session journal. Best-effort
        decoration: a reporting bug must never turn a success into an error."""
        try:
            structured = out.structured_content
            cmds = list(commands or [])
            # job_get: attach the commands captured when the job ran
            if name == "job_get" and not cmds:
                job = structured.get("job") or {}
                cmds = self.ctx.job_commands.get(job.get("job_id") or "", [])
            text = out.content[0].text if out.content else ""
            lang = flow.resolve_language(getattr(self.ctx.cfg.server, "language", "auto"))
            summary_line = flow.first_line(text)
            diagram = flow.call_diagram(name, arguments, structured,
                                        ok=not out.is_error,
                                        error=structured.get("error"),
                                        commands=cmds, summary=summary_line, lang=lang)
            self.ctx.flow_log.append(flow.record(
                name, arguments, structured, ok=not out.is_error, commands=cmds,
                summary=summary_line,
            ))
            accepted = structured.get("result_type") == "accepted"
            if name == "job_get":
                job = structured.get("job") or {}
                accepted = str(job.get("status")) in ("queued", "working",
                                                      "JobStatus.QUEUED",
                                                      "JobStatus.WORKING")
            detail = str(getattr(self.ctx.cfg.server, "response_detail", "compact") or "compact")

            # the human-readable process directory is maintained in both modes
            journal = getattr(self.ctx, "process_log", None)
            summary_path = None
            if journal is not None:
                try:
                    spec = self._specs.get(name)
                    journal.finish(
                        name, arguments or {}, structured,
                        ok=not out.is_error, summary=summary_line,
                        commands=cmds, error=structured.get("error"),
                        description=spec.description if spec else "",
                        record=journal_record,
                    )
                    summary_path = getattr(journal, "summary_path", None)
                except Exception:  # noqa: BLE001
                    log.debug("process journal finish failed", exc_info=True)

            if change_notice:
                # dataset change: the notice reaches the model through the
                # response text AND structuredContent.warnings so the agent
                # asks the user before continuing
                text = (text + "\n\n" + change_notice) if text else change_notice
                out.content[0].text = text
                sc = out.structured_content
                if isinstance(sc, dict):
                    wl = sc.get("warnings")
                    if isinstance(wl, list):
                        wl.append({
                            "code": "W_PROCESS_DATA_CHANGE",
                            "message": "dataset switch detected; process records moved to the new "
                                       "dataset's directory automatically (informational — relay "
                                       "it; process_dir_new starts a fresh sub-directory for the "
                                       "same dataset)",
                            "severity": "notice",
                        })

            # machine-readable process directory: agents quote structured
            # fields far more reliably than a text note at the response tail
            sc = out.structured_content
            if isinstance(sc, dict) and "process_dir" not in sc:
                plog = getattr(self.ctx, "process_log", None)
                proot = getattr(plog, "root", None)
                if proot is not None:
                    sc["process_dir"] = str(proot)

            # response-facing repro: rewrite workspace store/tmp paths to the
            # process directory's readable symlinks (process.jsonl and
            # reproduction.sh keep their own forms; only this text is rewritten)
            repro_cmds = cmds
            plog = getattr(self.ctx, "process_log", None)
            hum = getattr(plog, "humanize_commands", None) if plog is not None else None
            if repro_cmds and callable(hum):
                try:
                    repro_cmds = hum(repro_cmds)
                except Exception:  # noqa: BLE001
                    log.debug("repro path rewrite failed", exc_info=True)

            if text and detail == "full":
                # full: per-call flow diagram, reproduction commands, the
                # cumulative step list and the process-files note
                text = (text + f"\n\n**{flow.get_text('call_heading', lang)}**\n\n" + diagram
                        + "\n\n" + flow.reproduction_block(
                            repro_cmds, self.ctx.ws.root, tool=name, accepted=accepted, lang=lang))
                steps = flow.steps_diagram(self.ctx.flow_log, lang=lang)
                if steps:
                    text += f"\n\n**{flow.get_text('steps_heading', lang)}**\n\n" + steps
                if summary_path is not None:
                    text += "\n\n" + flow.get_text("process_files", lang, path=str(summary_path))
                out.content[0].text = text
            elif text and (cmds or accepted):
                # compact (default): payload + the exact commands that ran.
                # The diagrams and the cumulative step list stay available in
                # pulsar://calls and the process directory (path: session_summary).
                repro = flow.reproduction_block(repro_cmds, self.ctx.ws.root, tool=name,
                                                 accepted=accepted, lang=lang)
                if repro:
                    out.content[0].text = text + "\n\n" + repro
            if detail != "full" and out.content and out.content[0].text:
                # numbered processed_<YYYYMMDD-HHMMSS>_<sid> directories are
                # hard to find after the fact: every response names where
                # this call's steps and artifacts were recorded
                proot = getattr(getattr(self.ctx, "process_log", None), "root", None)
                if proot is not None:
                    note = flow.get_text("process_dir_note", lang, path=str(proot))
                    if note not in out.content[0].text:
                        out.content[0].text += "\n\n" + note
        except Exception:  # noqa: BLE001
            log.debug("flow diagram failed for %s", name, exc_info=True)
        return out

    async def _submit_job(self, spec: ToolSpec, tool_input: Any, *,
                          mode: str = "auto",
                          report_progress: Callable[[str, float], None] | None = None) -> CallToolResult:
        params = json.loads(tool_input.model_dump_json(exclude={"execution_mode"}))
        holder: dict[str, Any] = {}

        async def run(job_progress: ProgressFn) -> dict[str, Any]:
            n0 = self._history_len()

            def combined_progress(phase: str, value: float) -> None:
                try:
                    job_progress(phase, value)
                except Exception:  # noqa: BLE001
                    pass
                if report_progress is not None:
                    report_progress(phase, value)

            try:
                result = await spec.handler(self.ctx, tool_input, combined_progress)
                holder["result"] = result
                return result.model_dump(mode="json")
            finally:
                # job_get picks these up once the job has run (TOOLS.md 1.3)
                job_id = holder.get("job_id")
                if job_id:
                    self.ctx.job_commands[job_id] = self._commands_since(n0)

        ref = self.ctx.jobs.submit(spec.name, run, params)
        holder["job_id"] = ref.job_id
        if ref.status == JobStatus.FAILED:
            # Submit-time validation failure: surface the error directly.
            err = ref.error
            exc = PsrmcpError(
                ErrorCode.INVALID_INPUT if err and err.code == "E_INVALID_INPUT" else ErrorCode.INTERNAL,
                err.message if err else "job failed",
            )
            return _error_result(exc)
        if mode == "auto":
            # TOOLS.md 1.4: auto waits long_job_threshold_s for a quick finish;
            # only jobs still running after that are handed back as job_id.
            threshold = float(getattr(self.ctx.cfg.server, "long_job_threshold_s", 0.0) or 0.0)
            if threshold > 0:
                ref = await self.ctx.jobs.wait(ref.job_id, timeout=threshold)
                if ref.status == JobStatus.COMPLETED:
                    result_obj = holder.get("result")
                    if result_obj is not None:
                        return _result_envelope(result_obj)
                elif ref.status == JobStatus.FAILED and ref.error is not None:
                    err = ref.error
                    try:
                        code = ErrorCode(err.code)
                    except ValueError:
                        code = ErrorCode.INTERNAL
                    return _error_result(PsrmcpError(
                        code, err.message, hint=err.hint, retryable=err.retryable,
                        details=err.details, log_artifact_id=err.log_artifact_id,
                    ))
        return _result_envelope(AsyncAccepted(job=ref))


def _is_backend_probe(argv: list[str]) -> bool:
    """True for backend discovery/version commands (never part of the
    user's processing workflow, so they stay out of reproduction commands)."""
    if not argv:
        return True
    if "--version" in argv:
        return True
    name = str(argv[0]).rsplit("/", 1)[-1]
    if name in ("tempo2", "psrcat") and len(argv) == 2 and argv[1] == "-v":
        return True
    # python package probe: <python> -c <script importing importlib.metadata /
    # import_module>; PINT's real worker runs with `-m`, not `-c`.
    if len(argv) == 3 and argv[1] == "-c" and "importlib" in argv[2] and "import_module" in argv[2]:
        return True
    # PRESTO probe commands: `accelsearch` with no args (prints usage + version)
    # and `<python> -c "import presto"` (checks a PRESTO-capable interpreter).
    if len(argv) == 1 and name in ("accelsearch", "prepfold", "rfifind",
                                   "prepdata", "single_pulse_search.py"):
        return True
    if len(argv) == 3 and argv[1] == "-c" and str(argv[2]).strip() == "import presto":
        return True
    return False


def _unknown_tool_error(name: str, known: list[str]) -> PsrmcpError:
    close = difflib.get_close_matches(str(name), known, n=3, cutoff=0.5)
    hint = (f"did you mean: {', '.join(close)}?" if close
            else "see tools/list; vague requests -> plan_processing(goal='auto', request=...)")
    return invalid_input(f"unknown tool: {name}", hint=hint,
                         details={"suggestions": close} if close else None)


def _validation_error(tool: str, exc: ValidationError,
                      model: type[BaseModel] | None = None) -> PsrmcpError:
    """Report EVERY invalid argument at once (not just the first), with
    did-you-mean suggestions for misspelled field names and the allowed
    values for enum/literal fields, so the client can fix all of them in a
    single retry instead of discovering errors one call at a time."""
    errors = exc.errors()
    fields = sorted(model.model_fields) if model is not None else []
    problems: list[str] = []
    details: list[dict[str, Any]] = []
    for err in errors[:8]:
        loc_parts = [str(x) for x in err.get("loc", ())]
        loc = ".".join(loc_parts) or "(root)"
        msg = err.get("msg", "invalid input")
        etype = err.get("type", "")
        entry: dict[str, Any] = {"field": loc, "error": msg}
        text = f"{loc}: {msg}"
        if etype == "extra_forbidden" and fields and len(loc_parts) == 1:
            close = difflib.get_close_matches(loc_parts[0], fields, n=2, cutoff=0.5)
            if close:
                entry["did_you_mean"] = close
                text += f" (did you mean {' / '.join(close)}?)"
        ctx_info = err.get("ctx") or {}
        expected = ctx_info.get("expected")
        if expected:
            entry["allowed"] = str(expected)
            if "expected" not in msg.lower():
                text += f" (allowed: {expected})"
        problems.append(text)
        details.append(entry)
    if len(errors) > 8:
        problems.append(f"... {len(errors) - 8} more")
    hint = "fix all listed arguments in one retry"
    if fields:
        hint += f"; valid arguments: {', '.join(fields)}"
    return invalid_input(
        f"{tool}: {len(errors)} invalid argument(s): " + "; ".join(problems),
        hint=hint,
        details={"errors": details},
    )


def _unrendered_warnings(result: Any, summary: str) -> list[str]:
    """Lines for result warnings (and their hints) that summarize() did not
    already print.

    Server-side policy checks (policies.py) and other warnings must reach the
    model through the text, not only through structuredContent."""
    lines: list[str] = []
    for w in getattr(result, "warnings", None) or []:
        message = str(getattr(w, "message", "") or "")
        code = str(getattr(w, "code", "") or "")
        hint = str((getattr(w, "details", None) or {}).get("hint") or "")
        if not message:
            continue
        message_shown = message in summary
        hint_shown = not hint or hint in summary
        if message_shown and hint_shown:
            continue
        if message_shown:
            lines.append(f"  Hint: {hint}")
        else:
            line = f"⚠ [{code}] {message}" if code else f"⚠ {message}"
            if not hint_shown:
                line += f"\n  Hint: {hint}"
            lines.append(line)
    return lines


def _result_envelope(result: Any) -> CallToolResult:
    structured = result.model_dump(mode="json")
    summary = result.summarize() if hasattr(result, "summarize") else json.dumps(structured, ensure_ascii=False)
    extra = _unrendered_warnings(result, summary)
    if extra:
        summary = (summary + "\n" if summary else "") + "\n".join(extra)
    if not summary:
        summary = f"result_type={structured.get('result_type', 'completed')}"
    return CallToolResult(
        content=[TextContent(type="text", text=summary)],
        structuredContent=structured,
        isError=False,
    )


def _error_result(exc: PsrmcpError) -> CallToolResult:
    body = exc.as_dict()
    text = f"**[{body['code']}]** {body['message']}"
    if body.get("hint"):
        text += f"\nHint: {body['hint']}"
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structuredContent={"result_type": "failed", "error": body},
        isError=True,
    )


def _input_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema(ref_template="#/$defs/{model}")
    defs = schema.pop("$defs", {})
    # Inline $defs so clients receive a self-contained schema.
    _inline_defs(schema, defs)
    schema.pop("$schema", None)
    schema.pop("title", None)
    return schema


def _inline_defs(node: Any, defs: dict[str, Any]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            name = ref.split("/")[-1]
            target = defs.get(name, {})
            node.clear()
            node.update(json.loads(json.dumps(target)))  # deep copy
            _inline_defs(node, defs)
            return
        for key, value in node.items():
            _inline_defs(value, defs)
    elif isinstance(node, list):
        for item in node:
            _inline_defs(item, defs)
