"""Call-flow + reproducibility reporting (TOOLS.md 1.3).

Every tool response carries terminal-friendly plain-text flow diagrams:

  - `**调用流程**`: input -> tool -> output/result (or error) as an arrow chain
  - `**复现命令**`: the exact shell command lines the call executed (argv,
    working directory, env overrides, exit code, duration); always present —
    pure internal calls explain that no shell command ran
  - `**处理流程**`: the chronological step chain of the session (tool, outcome
    summary, key parameters)

`pulsar://calls` renders the accumulated session view in the same text form.
All of this is best-effort decoration: generation must never break a tool
result.
"""

from __future__ import annotations

import re
import shlex
from datetime import datetime, timezone
from typing import Any

_SANITIZE = str.maketrans({
    '"': "'", "[": "(", "]": ")", "{": "(", "}": ")",
    "|": "/", "\n": " ", "\r": "",
})
_MAX_NODE = 70
_SESSION_CAP = 50  # session diagram keeps the most recent N calls
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_STEPS_CAP = 30


def _clean(text: str, limit: int = _MAX_NODE) -> str:
    text = re.sub(r"\s+", " ", str(text)).translate(_SANITIZE).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def _label(text: Any, limit: int = _MAX_NODE) -> str:
    return _clean(str(text), limit)


def _step_no(i: int) -> str:
    return _CIRCLED[i] if i < len(_CIRCLED) else f"({i + 1})"


def first_line(text: str, limit: int = 90) -> str:
    """First non-empty line of a response summary — the step's outcome."""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return _clean(stripped, limit)
    return ""


def command_text(cmd: dict[str, Any]) -> str:
    argv = cmd.get("argv") or []
    return " ".join(str(a) for a in argv)


def collect_artifacts(structured: Any) -> list[dict[str, Any]]:
    """Every dict in the result tree that looks like an ArtifactRef."""
    found: list[dict[str, Any]] = []

    def walk(node: Any, seen: set[int]) -> None:
        if isinstance(node, dict):
            if "artifact_id" in node and isinstance(node.get("artifact_id"), str):
                found.append(node)
            if id(node) not in seen:
                seen = seen | {id(node)}
                for value in node.values():
                    walk(value, seen)
        elif isinstance(node, list):
            for item in node:
                walk(item, seen)

    walk(structured, set())
    out: dict[str, dict[str, Any]] = {}
    for a in found:
        out.setdefault(a["artifact_id"], a)
    return list(out.values())


def _artifact_inputs(arguments: dict[str, Any]) -> list[str]:
    """Argument values that reference artifacts (art_ ids) or files."""
    inputs: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            if node.startswith("art_") or ("." in node and "/" not in node and len(node) < 120):
                if node not in inputs:
                    inputs.append(node)

    walk(arguments)
    return inputs[:6]


def _backend_of(artifacts: list[dict[str, Any]]) -> str:
    for a in artifacts:
        prov = a.get("provenance") or {}
        if prov.get("backend"):
            return str(prov["backend"])
    return ""


def _chain(blocks: list[list[str]]) -> list[str]:
    """Join text blocks into a vertical flowchart with │/▼ connectors."""
    lines: list[str] = []
    for i, block in enumerate(blocks):
        if i:
            lines += ["      │", "      ▼"]
        lines.extend(block)
    return lines


def _fenced(lines: list[str]) -> str:
    return "```text\n" + "\n".join(lines) + "\n```"


def _output_names(artifacts: list[dict[str, Any]]) -> list[str]:
    return [
        _label((a.get("path") or a["artifact_id"]).rsplit("/", 1)[-1], 48)
        for a in artifacts[:4]
    ]


def call_diagram(tool: str, arguments: dict[str, Any] | None,
                 structured: Any, *, ok: bool, error: dict[str, Any] | None = None,
                 commands: list[dict[str, Any]] | None = None,
                 summary: str | None = None) -> str:
    """Terminal-friendly flow of ONE tool invocation:
    📥 input -> ⚙️ tool · backend -> 📤 output / 📊 result / ❌ error."""
    args = arguments or {}
    artifacts = collect_artifacts(structured)
    inputs = _artifact_inputs(args)
    backend = _backend_of(artifacts)
    if not backend and commands:
        argv = (commands[0] or {}).get("argv") or []
        if argv:
            backend = str(argv[0]).rsplit("/", 1)[-1]

    tool_line = f"⚙️ {tool}"
    if backend:
        tool_line += f" · {backend}"
    if not inputs:
        params = param_summary(args)
        if params:
            tool_line += f"（{_label(params, 50)}）"

    blocks: list[list[str]] = []
    if inputs:
        if len(inputs) == 1:
            blocks.append([f"📥 输入: {_label(inputs[0], 60)}"])
        else:
            items = [f"   • {_label(name, 60)}" for name in inputs[:4]]
            if len(inputs) > 4:
                items.append(f"   • … 共 {len(inputs)} 个")
            blocks.append(["📥 输入:"] + items)
    blocks.append([tool_line])

    if ok:
        if artifacts:
            names = _output_names(artifacts)
            if len(artifacts) == 1:
                blocks.append([f"📤 产物: {names[0]}"])
            else:
                items = [f"   • {name}" for name in names]
                if len(artifacts) > 4:
                    items.append(f"   • … 共 {len(artifacts)} 个")
                blocks.append([f"📤 产物（{len(artifacts)}）:"] + items)
        else:
            blocks.append([f"📊 结果: {_label(summary or '完成', 80)}"])
    else:
        code = _label((error or {}).get("code", "ERROR"), 30)
        msg = _label((error or {}).get("message", ""), 90)
        blocks.append([f"❌ {code}: {msg}"])
    return _fenced(_chain(blocks))


def reproduction_block(commands: list[dict[str, Any]] | None,
                       ws_root: Any = None, *, tool: str | None = None,
                       accepted: bool = False) -> str:
    """Copy-pasteable shell block of every command the call executed.

    Always returns a section when the call went through the tool layer: when
    no shell command ran it says so explicitly instead of omitting the block."""
    cmds = commands or []
    if not cmds:
        if accepted:
            return ("**复现命令**\n\n任务已在后台运行；完成后调用 `job_get` 查看本次任务的复现命令。")
        if tool:
            return (f"**复现命令**\n\n本次调用未执行外部命令行（`{tool}` 为 psrmcp 内部操作）；"
                    "调用参数见 structuredContent。")
        return ""
    ws = str(ws_root) if ws_root is not None else ""
    out: list[str] = ["**复现命令**（可直接复制执行）", "", "```bash"]
    staged = False
    for cmd in cmds[:8]:
        argv = cmd.get("argv") or []
        if not argv:
            continue
        env = cmd.get("env") or {}
        prefix = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in env.items())
        line = shlex.join([str(a) for a in argv])
        if prefix:
            line = f"{prefix} {line}"
        bits = []
        if cmd.get("exit_code") is not None:
            bits.append(f"exit {cmd['exit_code']}")
        if cmd.get("duration_s") is not None:
            bits.append(f"{cmd['duration_s']:.2f} s")
        if cmd.get("cancelled"):
            bits.append("cancelled")
        hint = " · ".join(bits)
        out.append(f"# {hint}" if hint else "# command")
        cwd = cmd.get("cwd")
        if cwd:
            out.append(f"cd {shlex.quote(str(cwd))} && {line}")
        else:
            out.append(line)
        out.append("")
        cwd_s = str(cwd) if cwd else ""
        if ws and (any(ws in str(a) for a in argv) or cwd_s.startswith(ws)):
            staged = True
    out.append("```")
    if staged:
        out.append("")
        out.append(f"> 注：`{ws}` 下的文件是本次调用复制的输入副本；复现时把该路径换成你的原文件，"
                   f"或先把它复制到该路径。")
    return "\n".join(out)


def record(tool: str, arguments: dict[str, Any] | None, structured: Any, *,
           ok: bool, commands: list[dict[str, Any]] | None = None,
           summary: str | None = None) -> dict[str, Any]:
    """One journal entry for the session diagrams (kept small on purpose)."""
    artifacts = collect_artifacts(structured)
    backend = _backend_of(artifacts)
    first_cmd = command_text(commands[0]) if commands else ""
    entry: dict[str, Any] = {
        "tool": tool,
        "ok": ok,
        "summary": summary or "",
        "params": param_summary(arguments),
        "inputs": _artifact_inputs(arguments or {}),
        "outputs": [
            {"id": a["artifact_id"],
             "name": _label((a.get("path") or a["artifact_id"]).rsplit("/", 1)[-1])}
            for a in artifacts[:6]
        ],
        "backend": backend,
        "command": _clean(first_cmd, 90) if first_cmd else "",
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if not ok and isinstance(structured, dict):
        err = structured.get("error") or {}
        entry["error"] = err.get("code")
    return entry


def session_diagram(records: list[dict[str, Any]]) -> str:
    """Chronological terminal-friendly flow of the session's tool calls."""
    recent = records[-_SESSION_CAP:]
    if not recent:
        return "```text\n本会话还没有工具调用\n```"
    id_name: dict[str, str] = {}
    for rec in recent:
        for out in rec.get("outputs") or []:
            if isinstance(out, dict) and out.get("id"):
                id_name[out["id"]] = out.get("name") or out["id"]
    blocks: list[list[str]] = []
    for i, rec in enumerate(recent):
        mark = "" if rec.get("ok", True) else "❌ "
        lines = [f"{_step_no(i)} {mark}{rec['tool']}"]
        inputs: list[str] = []
        for name in rec.get("inputs") or []:
            disp = _label(id_name.get(name, name), 40)
            if disp not in inputs:
                inputs.append(disp)
        outputs: list[str] = []
        for out in rec.get("outputs") or []:
            nm = out.get("name") if isinstance(out, dict) else out
            nm = _label(nm or out, 40)
            if nm and nm not in outputs:
                outputs.append(nm)
        flow_bits = []
        if inputs:
            flow_bits.append("📥 " + ", ".join(inputs[:3]) + ("…" if len(inputs) > 3 else ""))
        if outputs:
            flow_bits.append("📤 " + ", ".join(outputs[:3]) + ("…" if len(outputs) > 3 else ""))
        if flow_bits:
            lines.append("   " + " → ".join(flow_bits))
        summary = rec.get("summary") or (rec.get("error") or "")
        first = summary.splitlines()[0] if summary else ""
        if first:
            lines.append("   " + _label(first, 70))
        blocks.append(lines)
    header = f"本会话调用流程（{len(recent)} 次调用，按时间顺序）：\n\n"
    return header + _fenced(_chain(blocks))


def param_summary(arguments: dict[str, Any] | None, limit: int = 3) -> str:
    """Compact "k=v, k=v" of the scalar call parameters (what the step was
    told to do). Lists/objects and plumbing args are skipped."""
    parts: list[str] = []
    for key, value in (arguments or {}).items():
        if key in ("execution_mode", "root", "output_name"):
            continue
        if isinstance(value, bool):
            if value:
                parts.append(key)
        elif isinstance(value, (int, float)):
            parts.append(f"{key}={value}")
        elif isinstance(value, str) and len(value) <= 40 and not value.startswith("art_"):
            parts.append(f"{key}={value}")
        if len(parts) >= limit:
            break
    return _clean(", ".join(parts), 70)


def steps_diagram(records: list[dict[str, Any]]) -> str:
    """Step-by-step processing chain: ①, ②, ③ ... each line names the tool,
    what it did (outcome summary) and its key parameters; failed steps carry ❌."""
    recent = records[-_STEPS_CAP:]
    if not recent:
        return ""
    blocks: list[list[str]] = []
    for i, rec in enumerate(recent):
        mark = "" if rec.get("ok", True) else "❌ "
        summary = rec.get("summary") or (rec.get("error") or "")
        first = summary.splitlines()[0] if summary else ""
        parts = [f"{_step_no(i)} {mark}{rec['tool']}"]
        if first:
            parts.append(f"— {_label(first, 80)}")
        params = rec.get("params")
        if params and params not in first:
            parts.append(f"  （{_label(params, 60)}）")
        blocks.append([" ".join(parts)])
    header = f"处理流程（{len(recent)} 步，按执行顺序）：\n\n"
    return header + _fenced(_chain(blocks))
