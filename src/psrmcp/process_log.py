"""Human-readable process directory journal (default ./processed/ in launch dir).

Every top-level tool call is recorded and mirrored to a process directory in
the directory where Claude was launched (PWD/CLAUDE_PROJECT_DIR, else server
cwd; configurable via [server] process_dir: relative resolves there, absolute is
used as-is, empty disables it). Layout:

    processed/
      summary.md        overall report: structure, step log, final summary,
                        reproduction commands
      structure.md      data/product structure: artifact parent-child tree
                        and output symlinks
      process.jsonl     one machine-readable JSON object per tool call
      reproduction.sh   accumulated executable shell commands
      scripts/          key-step Python scripts merged by tool + run_flow.py
      steps/01_<tool>.md per-step explanation, parameters, commands, outputs
      artifacts/        symlinks to produced workspace artifacts + index.md

The journal is best-effort decoration for visibility/auditing; a write error
must never fail a tool call.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import flow

log = logging.getLogger(__name__)

_TEXTS: dict[str, dict[str, str]] = {
    "zh": {
        "doc_title": "psrmcp 处理记录",
        "summary": "处理总结",
        "structure": "数据与产物结构",
        "steps": "处理步骤",
        "step": "第 {n} 步",
        "status": "状态",
        "status_running": "⏳ 执行中",
        "status_ok": "✅ 完成",
        "status_error": "❌ 失败",
        "started": "开始时间",
        "finished": "结束时间",
        "description": "说明",
        "result": "结果",
        "error": "错误",
        "warnings": "警告",
        "params": "参数",
        "substeps": "子步骤 / 计划",
        "commands": "复现命令",
        "artifacts": "产物",
        "no_commands": "本次调用未执行外部命令行。",
        "session": "会话",
        "process_dir": "过程目录",
        "workspace": "工作区",
        "generated": "生成时间",
        "totals": "步骤统计",
        "final_summary": "最终总结",
        "last_step": "最后一步",
        "all_artifacts": "全部产物",
        "artifact_id": "产物 ID",
        "filename": "文件名",
        "kind": "类型",
        "format": "格式",
        "size": "大小",
        "path": "路径",
        "tool": "工具",
        "symlink": "软链接",
        "errors": "错误汇总",
        "repro_all": "全部复现命令",
        "layout": "过程目录结构",
        "process_files": "过程文件",
        "not_recorded": "（尚未记录步骤）",
        "plan_steps": "计划步骤",
        "no_substeps": "—",
        "artifact_tree_empty": "（本会话尚未产生产物）",
        "artifact_tree": "产物树",
        "files_list": "文件索引",
        "summary_hint": "详细步骤见 `steps/`，关键步骤合并后的 Python 脚本见 `scripts/`（按工具合并，`run_flow.py` 可顺序运行），产物软链接见 `artifacts/`，全部命令见 `reproduction.sh`。",
        "scripts": "Python 脚本",
        "size_note": "大小",
        "status_table": "已完成 {ok}，失败 {failed}，执行中 {running}，共 {n} 步",
        "current": "当前活动",
        "submitted_job": "已提交为后台任务 `{job}`（完成后由后续 job_get 汇报命令与结果）",
    },
    "en": {
        "doc_title": "psrmcp process record",
        "summary": "Process summary",
        "structure": "Data and artifact structure",
        "steps": "Processing steps",
        "step": "Step {n}",
        "status": "Status",
        "status_running": "⏳ running",
        "status_ok": "✅ done",
        "status_error": "❌ failed",
        "started": "Started",
        "finished": "Finished",
        "description": "Description",
        "result": "Result",
        "error": "Error",
        "warnings": "Warnings",
        "params": "Parameters",
        "substeps": "Sub-steps / plan",
        "commands": "Reproduction commands",
        "artifacts": "Artifacts",
        "no_commands": "No external command line ran in this call.",
        "session": "Session",
        "process_dir": "Process directory",
        "workspace": "Workspace",
        "generated": "Generated",
        "totals": "Step totals",
        "final_summary": "Final summary",
        "last_step": "Last step",
        "all_artifacts": "All artifacts",
        "artifact_id": "Artifact ID",
        "filename": "Filename",
        "kind": "Kind",
        "format": "Format",
        "size": "Size",
        "path": "Path",
        "tool": "Tool",
        "symlink": "Symlink",
        "errors": "Errors",
        "repro_all": "All reproduction commands",
        "layout": "Process directory layout",
        "process_files": "Process files",
        "not_recorded": "(no steps recorded yet)",
        "plan_steps": "Plan steps",
        "no_substeps": "—",
        "artifact_tree_empty": "(no artifacts produced in this session yet)",
        "artifact_tree": "Artifact tree",
        "files_list": "File index",
        "summary_hint": "Detailed steps are in `steps/`, key-step Python scripts grouped by tool in `scripts/` (run with `run_flow.py`), artifact symlinks in `artifacts/`, all commands in `reproduction.sh`.",
        "scripts": "Python scripts",
        "size_note": "size",
        "status_table": "{ok} done, {failed} failed, {running} running, {n} steps total",
        "current": "Current activity",
        "submitted_job": "Submitted as background job `{job}` (commands and result are reported by the following job_get)",
    },
}


# processing tools that achieve or verify a data-processing goal (pure
# inspection / planning / cleanup calls are omitted from the scripts folder)
_KEY_TOOLS = {
    "dedisperse", "archive_merge", "archive_convert", "archive_transform",
    "archive_edit", "archive_split", "rfi_zap", "rfi_clean",
    "profile_standardize", "profile_smooth", "profile_stability", "profile_pca",
    "profile_optimize", "profile_measure", "single_pulse_analyze",
    "dynamic_spectra", "rotation_measure_fit", "rvm_fit", "polarization_calibrate",
    "calibrator_database", "toa_extract", "toa_merge", "timing_fit",
    "timing_diagnose", "compare_timing_models", "pipeline_reduce",
    "pipeline_timing", "workflow_run", "workflow_resume",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _human_size(n: Any) -> str:
    try:
        size = float(n or 0)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def _json_text(value: Any, *, limit: int | None = None) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except Exception:  # noqa: BLE001
        text = str(value)
    if limit is not None and len(text) > limit:
        text = text[:limit] + "\n... (truncated)"
    return text


def _code_block(lang: str, text: str) -> str:
    fence = "```"
    return f"{fence}{lang}\n{text}\n{fence}"


def _command_line(cmd: dict[str, Any]) -> str:
    argv = cmd.get("argv") or []
    if not argv:
        return ""
    env = cmd.get("env") or {}
    prefix = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in env.items())
    line = shlex.join([str(a) for a in argv])
    if prefix:
        line = f"{prefix} {line}"
    cwd = cmd.get("cwd")
    if cwd:
        line = f"cd {shlex.quote(str(cwd))} && {line}"
    return line


def _first_sentence(text: str, limit: int = 220) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    if len(line) > limit:
        line = line[: limit - 1] + "…"
    return line


class ProcessJournal:
    """Maintains ./processed/ files for the current server session."""

    def __init__(self, configured_dir: str | Path, *, workspace_root: Path,
                 session_id: str, data_roots: list[Path] | None = None,
                 language_setting: str = "auto", store: Any = None,
                 resolver: Any = None) -> None:
        self.configured_dir = Path(configured_dir).expanduser()
        self.root: Path | None = None
        if self.configured_dir.is_absolute():
            self.root = self.configured_dir.resolve()
        self._relative_dir = (None if self.configured_dir.is_absolute()
                              else self.configured_dir)
        self.data_roots = [Path(r).expanduser().resolve() for r in (data_roots or [])]
        self.workspace_root = workspace_root
        self.session_id = session_id
        self.language_setting = language_setting
        self.store = store
        self.resolver = resolver
        self.records: list[dict[str, Any]] = []
        self._running: dict[str, Any] | None = None
        self._next_step = 1
        self._dirs_ready = False
        self._last_progress_flush = 0.0
        self._job_records: dict[str, dict[str, Any]] = {}

    # -- language -----------------------------------------------------------

    @property
    def lang(self) -> str:
        return flow.resolve_language(self.language_setting)

    def _t(self, key: str, **fmt: object) -> str:
        table = _TEXTS.get(self.lang, _TEXTS["en"])
        text = table.get(key, _TEXTS["en"].get(key, key))
        return text.format(**fmt) if fmt else text

    @property
    def summary_path(self) -> Path | None:
        return None if self.root is None else self.root / "summary.md"

    # -- data-directory inference -------------------------------------------

    @staticmethod
    def _flatten_strings(value: Any):
        if isinstance(value, str):
            yield value
        elif isinstance(value, list):
            for item in value:
                yield from ProcessJournal._flatten_strings(item)
        elif isinstance(value, dict):
            for item in value.values():
                yield from ProcessJournal._flatten_strings(item)

    def _data_dir_for_ref(self, ref: str, roots: list[Path], root_arg: str | None) -> Path | None:
        if not ref or ref.startswith(("art_", "job_", "http://", "https://")):
            return None
        if any(ord(c) < 32 for c in ref) or len(ref) > 4096:
            return None
        path = Path(ref).expanduser()
        if path.is_absolute():
            try:
                rp = path.resolve()
            except OSError:
                return None
            if rp.is_dir():
                return rp
            if rp.is_file():
                return rp.parent
            return None
        if any(ch in ref for ch in "*?["):
            if ".." in Path(ref).parts:
                return None
            dirs: list[Path] = []
            for base in roots:
                try:
                    matches = sorted(base.glob(ref))
                except (ValueError, OSError):
                    continue
                for m in matches:
                    try:
                        rp = m.resolve()
                        if not rp.is_relative_to(base) or not rp.exists():
                            continue
                        dirs.append(rp if rp.is_dir() else rp.parent)
                    except OSError:
                        continue
            if not dirs:
                return None
            try:
                return Path(os.path.commonpath([str(d) for d in dirs]))
            except ValueError:
                return dirs[0]
        for base in roots:
            cand = (base / ref).resolve()
            try:
                if not cand.is_relative_to(base):
                    continue
            except OSError:
                continue
            if cand.is_dir():
                return cand
            if cand.is_file():
                return cand.parent
        if self.resolver is not None:
            try:
                resolved = self.resolver.resolve(ref, root=root_arg, what="input")
                rp = Path(resolved.resolved)
                return rp if rp.is_dir() else rp.parent
            except Exception:  # noqa: BLE001
                return None
        return None

    _PATH_KEYS = ("archive", "archives", "input", "tims", "standard_profile", "par",
                  "tim", "calibrators", "model", "files", "paths")

    def _collect_path_values(self, node: Any, out: list[Any]) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k in self._PATH_KEYS:
                    out.append(v)
                else:
                    self._collect_path_values(v, out)
        elif isinstance(node, list):
            for item in node:
                self._collect_path_values(item, out)

    def infer_data_dir(self, arguments: dict[str, Any] | None) -> Path | None:
        if not isinstance(arguments, dict):
            return None
        root_arg = arguments.get("root") if isinstance(arguments.get("root"), str) else None
        roots = list(self.data_roots)
        if root_arg:
            roots = [r for r in roots if r.name == root_arg or str(r) == root_arg]
        values: list[Any] = []
        self._collect_path_values(arguments, values)
        dirs: list[Path] = []
        for value in values:
            for ref in self._flatten_strings(value):
                if "${" in ref:
                    continue
                d = self._data_dir_for_ref(ref, roots, root_arg)
                if d is not None and d not in dirs:
                    dirs.append(d)
        if not dirs:
            return None
        try:
            return Path(os.path.commonpath([str(d) for d in dirs]))
        except ValueError:
            return dirs[0]

    def _resolve_root(self, arguments: dict[str, Any] | None) -> None:
        if self.root is not None:
            return
        data_dir = self.infer_data_dir(arguments)
        if data_dir is None:
            return
        rel = self._relative_dir if self._relative_dir is not None else Path("processed")
        self.root = (data_dir / rel).resolve()
        self._dirs_ready = False

    # -- directory setup ----------------------------------------------------

    def ensure(self) -> bool:
        if self.root is None:
            return False
        if self._dirs_ready:
            return True
        (self.root / "steps").mkdir(parents=True, exist_ok=True)
        (self.root / "artifacts").mkdir(parents=True, exist_ok=True)
        (self.root / "scripts").mkdir(parents=True, exist_ok=True)
        self._dirs_ready = True
        return True

    # -- recording ----------------------------------------------------------

    def start(self, tool: str, arguments: dict[str, Any] | None, *,
              description: str = "") -> dict[str, Any] | None:
        try:
            self._resolve_root(arguments)
            self.ensure()
            rec = {
                "step": self._next_step,
                "tool": tool,
                "status": "running",
                "ok": None,
                "started_at": _now(),
                "finished_at": None,
                "description": _first_sentence(description),
                "arguments": arguments or {},
                "summary": "",
                "error": None,
                "warnings": [],
                "commands": [],
                "artifacts": [],
                "substeps": [],
            }
            self._next_step += 1
            self.records.append(rec)
            self._running = rec
            if self.root is not None:
                self.flush()
            return rec
        except Exception:  # noqa: BLE001 - journal must never break a tool
            log.debug("process journal start failed", exc_info=True)
            return None

    def finish(self, tool: str, arguments: dict[str, Any] | None,
               structured: Any, *, ok: bool, summary: str | None,
               commands: list[dict[str, Any]] | None,
               error: dict[str, Any] | None, description: str = "",
               record: dict[str, Any] | None = None) -> None:
        try:
            self._resolve_root(arguments)
            self.ensure()
            rec = record if (record is not None and record.get("tool") == tool) else None
            if rec is None:
                rec = self._running if (self._running and self._running.get("tool") == tool) else None
            if rec is None:
                rec = {
                    "step": self._next_step,
                    "tool": tool,
                    "status": "running",
                    "ok": None,
                    "started_at": _now(),
                    "finished_at": None,
                    "description": _first_sentence(description),
                    "arguments": arguments or {},
                    "summary": "",
                    "error": None,
                    "warnings": [],
                    "commands": [],
                    "artifacts": [],
                    "substeps": [],
                }
                self._next_step += 1
                self.records.append(rec)
            if self._running is rec:
                self._running = None
            rec["status"] = "ok" if ok else "error"
            rec["ok"] = bool(ok)
            rec["finished_at"] = _now()
            rec["summary"] = (summary or "").strip()
            rec["commands"] = list(commands or [])
            rec["error"] = error if not ok else None
            rec.pop("current", None)
            if description:
                rec["description"] = _first_sentence(description)
            job_id: str | None = None
            if isinstance(structured, dict):
                job = structured.get("job")
                if isinstance(job, dict) and isinstance(job.get("job_id"), str):
                    job_id = str(job["job_id"])
                if ok and job_id and structured.get("result_type") == "accepted":
                    # async submission: real commands arrive later via job_get
                    rec["summary"] = self._t("submitted_job", job=job_id)
                    rec["commands"] = []
                    self._job_records[job_id] = rec
            if tool == "job_get" and job_id and job_id in self._job_records:
                target = self._job_records[job_id]
                if rec["commands"]:
                    target["commands"] = list(rec["commands"])
                rec["commands"] = []
            if isinstance(structured, dict):
                warns = structured.get("warnings")
                if isinstance(warns, list):
                    rec["warnings"] = [
                        {"code": str(w.get("code", "")), "message": str(w.get("message", ""))}
                        for w in warns if isinstance(w, dict)
                    ]
                steps = structured.get("steps")
                if isinstance(steps, list):
                    simple = []
                    for s in steps:
                        if not isinstance(s, dict):
                            continue
                        simple.append({
                            "id": str(s.get("id") or s.get("step") or ""),
                            "tool": str(s.get("tool") or ""),
                            "status": str(s.get("status") or "planned"),
                            "detail": str(s.get("detail") or s.get("rationale")
                                          or s.get("args_summary") or ""),
                        })
                    rec["substeps"] = simple
            arts = flow.collect_artifacts(structured)
            rec["artifacts"] = [self._artifact_entry(a) for a in arts]
            if self.root is not None:
                self.flush()
        except Exception:  # noqa: BLE001
            log.debug("process journal finish failed", exc_info=True)

    def _artifact_entry(self, art: dict[str, Any]) -> dict[str, Any]:
        path = art.get("path")
        filename = ""
        if path:
            filename = str(path).rsplit("/", 1)[-1]
        else:
            aid = str(art.get("artifact_id") or "")
            filename = aid
        prov = art.get("provenance") or {}
        return {
            "artifact_id": art.get("artifact_id"),
            "kind": art.get("kind"),
            "format": art.get("format"),
            "filename": filename,
            "path": path,
            "size_bytes": art.get("size_bytes"),
            "sha256": art.get("sha256"),
            "parents": list(art.get("parents") or []),
            "tool": prov.get("tool") if isinstance(prov, dict) else None,
        }

    # -- artifact catalog / tree --------------------------------------------

    def _all_artifacts(self) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        if self.store is not None and hasattr(self.store, "iter_index"):
            try:
                for ref in self.store.iter_index():
                    path = getattr(ref, "path", None)
                    filename = str(path).rsplit("/", 1)[-1] if path else ref.artifact_id
                    prov = getattr(ref, "provenance", None)
                    seen[ref.artifact_id] = {
                        "artifact_id": ref.artifact_id,
                        "kind": str(getattr(getattr(ref, "kind", ""), "value", ref.kind)),
                        "format": ref.format,
                        "filename": filename,
                        "path": path,
                        "size_bytes": ref.size_bytes,
                        "sha256": ref.sha256,
                        "parents": list(ref.parents or []),
                        "tool": getattr(prov, "tool", None) if prov is not None else None,
                        "created_at": ref.created_at.isoformat()
                        if getattr(ref, "created_at", None) is not None else None,
                    }
            except Exception:  # noqa: BLE001
                pass
        for rec in self.records:
            for a in rec.get("artifacts") or []:
                aid = a.get("artifact_id")
                if aid and aid not in seen:
                    seen[aid] = dict(a)
        return list(seen.values())

    def _artifact_tree(self) -> list[str]:
        arts = self._all_artifacts()
        if not arts:
            return [self._t("artifact_tree_empty")]
        by_id = {a["artifact_id"]: a for a in arts}
        children: dict[str, list[str]] = {}
        roots: list[str] = []
        for aid, a in by_id.items():
            parents = [p for p in a.get("parents") or [] if p in by_id]
            for p in parents:
                children.setdefault(p, []).append(aid)
            if not parents:
                roots.append(aid)
        for lst in children.values():
            lst.sort(key=lambda x: (by_id[x].get("created_at") or "", x))
        roots.sort(key=lambda x: (by_id[x].get("created_at") or "", x))
        lines: list[str] = []
        visited: set[str] = set()

        def label(aid: str) -> str:
            a = by_id[aid]
            tool = a.get("tool")
            tool_part = f" · {tool}" if tool else ""
            return (f"`{aid}` {a.get('kind','?')} · {a.get('filename','?')} "
                    f"({_human_size(a.get('size_bytes'))}{tool_part})")

        def walk(aid: str, prefix: str, connector: str) -> None:
            if aid in visited:
                lines.append(f"{prefix}{connector}{label(aid)} (cycle)")
                return
            visited.add(aid)
            lines.append(f"{prefix}{connector}{label(aid)}")
            kids = children.get(aid, [])
            child_prefix = prefix + ("   " if connector in ("└─ ", "") else "│  ")
            for i, kid in enumerate(kids):
                c = "└─ " if i == len(kids) - 1 else "├─ "
                walk(kid, child_prefix, c)

        for i, r in enumerate(roots):
            walk(r, "", "" if i == 0 else "")
        for aid in sorted(by_id):
            if aid not in visited:
                walk(aid, "", "")
        if len(lines) > 300:
            lines = lines[:300] + [f"... ({len(lines) - 300} more)"]
        return lines

    # -- rendering: commands ------------------------------------------------

    @staticmethod
    def _commands_block(commands: list[dict[str, Any]]) -> list[str]:
        out: list[str] = []
        for cmd in commands or []:
            line = _command_line(cmd)
            if not line:
                continue
            bits = []
            if cmd.get("exit_code") is not None:
                bits.append(f"exit {cmd['exit_code']}")
            if cmd.get("duration_s") is not None:
                bits.append(f"{cmd['duration_s']:.2f} s")
            if cmd.get("cancelled"):
                bits.append("cancelled")
            out.append("# " + " · ".join(bits) if bits else "# command")
            out.append(line)
        return out

    def _all_commands(self) -> list[str]:
        lines: list[str] = []
        for rec in self.records:
            if not rec.get("commands"):
                continue
            lines.append(f"# Step {rec['step']}: {rec['tool']}"
                         + (f" — {rec['summary'].splitlines()[0][:80]}"
                            if rec.get("summary") else ""))
            lines.extend(self._commands_block(rec.get("commands") or []))
            lines.append("")
        return lines

    def _write_reproduction(self) -> None:
        body = self._all_commands()
        header = [
            "#!/usr/bin/env bash",
            "# Auto-generated by psrmcp process journal",
            f"# session: {self.session_id}",
            f"# generated: {_now()}",
        ]
        text = "\n".join(header + [""] + (body if body else ["# (no external commands recorded yet)"])) + "\n"
        path = self.root / "reproduction.sh"
        tmp = path.with_suffix(".sh.tmp")
        tmp.write_text(text, encoding="utf-8")
        try:
            os.chmod(tmp, 0o755)
        except OSError:
            pass
        os.replace(tmp, path)

    # -- rendering: steps ---------------------------------------------------

    def _status_text(self, rec: dict[str, Any]) -> str:
        st = rec.get("status")
        if st == "ok":
            return self._t("status_ok")
        if st == "error":
            return self._t("status_error")
        return self._t("status_running")

    def _render_step(self, rec: dict[str, Any], *, params_limit: int | None = None,
                     heading: bool = True) -> list[str]:
        lines: list[str] = []
        if heading:
            lines += [f"### {self._t('step', n=rec['step'])} · `{rec['tool']}` — {self._status_text(rec)}", ""]
        if rec.get("summary"):
            lines.append(f"- **{self._t('result')}**: {rec['summary'].splitlines()[0]}")
        if rec.get("description"):
            desc = _first_sentence(str(rec["description"]), 110)
            lines.append(f"- **{self._t('description')}**: {desc}")
        if rec.get("current"):
            lines.append(f"- **{self._t('current')}**: {rec['current']}")
        if rec.get("error"):
            err = rec["error"] or {}
            lines.append(f"- **{self._t('error')}**: `{err.get('code', 'ERROR')}` — {err.get('message', '')}")
            if err.get("hint"):
                lines.append(f"- hint: {err['hint']}")
        warns = rec.get("warnings") or []
        if warns:
            lines.append(f"- **{self._t('warnings')}**: "
                         + ", ".join(f"`{w.get('code')}`" for w in warns[:8]))
        lines += ["", f"#### {self._t('params')}", "", _code_block(
            "json", _json_text(rec.get("arguments"), limit=params_limit))]
        subs = rec.get("substeps") or []
        if subs:
            lines += ["", f"#### {self._t('substeps')}", "",
                      "| # | id | tool | status | detail |", "|---|---|---|---|---|"]
            for i, sub in enumerate(subs, 1):
                detail = (sub.get("detail") or "").replace("|", "/").replace("\n", " ")[:160]
                lines.append(f"| {i} | {sub.get('id','')} | {sub.get('tool','')} | "
                             f"{sub.get('status','')} | {detail} |")
        cmd_lines = self._commands_block(rec.get("commands") or [])
        if cmd_lines:
            lines += ["", f"#### {self._t('commands')}", "",
                      _code_block("bash", "\n".join(cmd_lines))]
        arts = rec.get("artifacts") or []
        if arts:
            lines += ["", f"#### {self._t('artifacts')}", "",
                      f"| {self._t('artifact_id')} | {self._t('filename')} | {self._t('kind')} | "
                      f"{self._t('format')} | {self._t('size')} |",
                      "|---|---|---|---|---|"]
            for a in arts:
                lines.append(f"| `{a.get('artifact_id')}` | {a.get('filename')} | "
                             f"{a.get('kind')} | {a.get('format')} | "
                             f"{_human_size(a.get('size_bytes'))} |")
        lines.append("")
        return lines

    def _write_steps(self) -> None:
        for rec in self.records:
            name = f"{rec['step']:03d}_{rec['tool']}.md"
            path = self.root / "steps" / name
            lines = [f"# {self._t('step', n=rec['step'])} · {rec['tool']} — {self._status_text(rec)}", ""]
            lines += self._render_step(rec, heading=False)
            tmp = path.with_suffix(".md.tmp")
            tmp.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
            os.replace(tmp, path)

    # -- rendering: structure + summary ------------------------------------

    # -- rendering: per-step Python scripts ---------------------------------

    def _script_name(self, rec: dict[str, Any]) -> str:
        tool = str(rec.get("tool") or "step").replace("/", "_")
        return f"{rec['step']:02d}_{tool}.py"

    @staticmethod
    def _compact_steps(steps: list[int]) -> str:
        if not steps:
            return ""
        out: list[str] = []
        start = prev = steps[0]
        for n in steps[1:]:
            if n == prev + 1:
                prev = n
                continue
            out.append(str(start) if start == prev else f"{start}-{prev}")
            start = prev = n
        out.append(str(start) if start == prev else f"{start}-{prev}")
        return ",".join(out)

    def _render_group_script(self, group: dict[str, Any], index: int) -> str:
        tool = group["tool"]
        steps = group["steps"]
        cmds: list[dict[str, Any]] = []
        for c in group["commands"]:
            item = {
                "argv": list(c.get("argv") or []),
                "cwd": c.get("cwd"),
                "env": c.get("env"),
                "stdin": c.get("stdin"),
                "exit_code": c.get("exit_code"),
            }
            if item["argv"]:
                cmds.append(item)
        lines = [
            "#!/usr/bin/env python3",
            f'"""Key processing script {index}: {tool}',
            "",
            f"Recorded steps: {self._compact_steps(steps)}",
            f"Commands: {len(cmds)}",
            '"""',
            "",
            "from __future__ import annotations",
            "",
            "import os",
            "import subprocess",
            "import sys",
            "",
            f"COMMANDS = {cmds!r}",
            "",
            "def main() -> int:",
            "    for i, c in enumerate(COMMANDS, 1):",
            "        argv = c['argv']",
            "        if not argv:",
            "            continue",
            "        env = os.environ.copy()",
            "        env.update(c.get('env') or {})",
            "        stdin = c.get('stdin')",
            "        print(f'[{i}/{len(COMMANDS)}] {argv}', flush=True)",
            "        proc = subprocess.run(",
            "            argv, cwd=c.get('cwd'), env=env,",
            "            input=stdin.encode('utf-8') if stdin is not None else None,",
            "        )",
            "        expected = c.get('exit_code')",
            "        if expected is not None and proc.returncode != expected:",
            "            print(f'command failed: exit {proc.returncode} (recorded exit {expected})',",
            "                  file=sys.stderr)",
            "            return proc.returncode or 1",
            "    return 0",
            "",
            'if __name__ == "__main__":',
            "    raise SystemExit(main())",
            "",
        ]
        return "\n".join(lines)

    def _render_step_script(self, rec: dict[str, Any]) -> str:
        tool = rec.get("tool")
        desc = rec.get("description") or ""
        summary = (rec.get("summary") or "").replace(chr(34) * 3, chr(39) * 3)[:400]
        cmd_dicts = []
        for c in rec.get("commands") or []:
            item = {
                "argv": list(c.get("argv") or []),
                "cwd": c.get("cwd"),
                "env": c.get("env"),
                "stdin": c.get("stdin"),
                "exit_code": c.get("exit_code"),
            }
            if item["argv"]:
                cmd_dicts.append(item)
        arts = rec.get("artifacts") or []
        lines = [
            "#!/usr/bin/env python3",
            f'"""Step {rec["step"]}: {tool}',
            "",
            f"Description: {desc}",
            f"Result: {summary}",
        ]
        if arts:
            lines.append("Artifacts:")
            for a in arts:
                lines.append(f"  - {a.get('artifact_id')}: {a.get('filename')} ({a.get('kind')})")
        lines += ['"""', "", "from __future__ import annotations", "", "import os",
                  "import subprocess", "import sys", "", f"COMMANDS = {cmd_dicts!r}", ""]
        if not cmd_dicts:
            lines += [
                "def main() -> int:",
                f"    print('Step {rec['step']} ({tool}) was an internal psrmcp operation; '",
                "          'no external command was executed. See ../summary.md and ../process.jsonl.')",
                "    return 0",
            ]
        else:
            lines += [
                "def main() -> int:",
                "    for i, c in enumerate(COMMANDS, 1):",
                "        argv = c['argv']",
                "        if not argv:",
                "            continue",
                "        env = os.environ.copy()",
                "        env.update(c.get('env') or {})",
                "        stdin = c.get('stdin')",
                f"        print(f'[step {rec['step']}.{{i}}] {{argv}}', flush=True)",
                "        proc = subprocess.run(",
                "            argv, cwd=c.get('cwd'), env=env,",
                "            input=stdin.encode('utf-8') if stdin is not None else None,",
                "        )",
                "        expected = c.get('exit_code')",
                "        if expected is not None and proc.returncode != expected:",
                "            print(f'command failed: exit {proc.returncode} (recorded exit {expected})',",
                "                  file=sys.stderr)",
                "            return proc.returncode or 1",
                "    return 0",
            ]
        lines += ["", 'if __name__ == "__main__":', "    raise SystemExit(main())", ""]
        return "\n".join(lines)

    def _write_scripts(self) -> None:
        if self.root is None:
            return
        scripts_dir = self.root / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        # remove stale generated scripts (previous session/older format)
        for old in scripts_dir.glob("[0-9][0-9]_*.py"):
            try:
                old.unlink()
            except OSError:
                pass
        groups: list[dict[str, Any]] = []
        for rec in self.records:
            tool = rec.get("tool")
            if tool not in _KEY_TOOLS:
                continue
            cmds = [c for c in (rec.get("commands") or []) if c.get("argv")]
            if not cmds:
                continue
            if groups and groups[-1]["tool"] == tool:
                groups[-1]["steps"].append(int(rec["step"]))
                groups[-1]["commands"].extend(cmds)
            else:
                groups.append({
                    "tool": tool,
                    "steps": [int(rec["step"])],
                    "commands": list(cmds),
                })
        names: list[str] = []
        index_lines = [f"# {self._t('scripts')}", "",
                       "| Script | Tool | Recorded steps | Commands |",
                       "|---|---|---|---|"]
        for i, group in enumerate(groups, 1):
            name = f"{i:02d}_{group['tool']}.py"
            names.append(name)
            path = scripts_dir / name
            tmp = path.with_suffix(".py.tmp")
            tmp.write_text(self._render_group_script(group, i), encoding="utf-8")
            try:
                os.chmod(tmp, 0o755)
            except OSError:
                pass
            os.replace(tmp, path)
            index_lines.append(
                f"| `{name}` | {group['tool']} | "
                f"{self._compact_steps(group['steps'])} | {len(group['commands'])} |")
        runner = [
            "#!/usr/bin/env python3",
            '"""Run the key processing scripts in order (generated by psrmcp)."""',
            "",
            "from __future__ import annotations",
            "import subprocess",
            "import sys",
            "from pathlib import Path",
            "",
            f"SCRIPTS = {names!r}",
            "HERE = Path(__file__).resolve().parent",
            "",
            "def main() -> int:",
            "    failed: list[tuple[str, int]] = []",
            "    for name in SCRIPTS:",
            "        print(f'=== {name} ===', flush=True)",
            "        rc = subprocess.run([sys.executable, str(HERE / name)]).returncode",
            "        if rc != 0:",
            "            failed.append((name, rc))",
            "            break",
            "    if failed:",
            "        for name, rc in failed:",
            "            print(f'FAILED: {name} (exit {rc})', file=sys.stderr)",
            "        return 1",
            "    print('all key scripts completed')",
            "    return 0",
            "",
            'if __name__ == "__main__":',
            "    raise SystemExit(main())",
            "",
        ]
        rpath = scripts_dir / "run_flow.py"
        tmp = rpath.with_suffix(".py.tmp")
        tmp.write_text("\n".join(runner), encoding="utf-8")
        try:
            os.chmod(tmp, 0o755)
        except OSError:
            pass
        os.replace(tmp, rpath)
        if not groups:
            index_lines.append("| — | — | — | — |")
            index_lines.append("")
            index_lines.append("(No key processing commands recorded yet.)")
        readme = scripts_dir / "README.md"
        readme.write_text("\n".join(index_lines) + "\n", encoding="utf-8")

    def _write_structure(self, tree: list[str]) -> None:
        lines = [f"# {self._t('structure')}", ""]
        lines += ["## " + self._t("layout"), "", _code_block("text", "\n".join([
            f"{self.root.name}/",
            "├── summary.md          # 全部步骤、最终总结与复现命令 / full report",
            "├── structure.md        # 本文件：数据结构与产物树 / this structure",
            "├── process.jsonl       # 每步机器可读记录 / machine-readable steps",
            "├── reproduction.sh     # 可执行复现脚本 / executable reproduction script",
            "├── scripts/            # 关键步骤合并后的 Python 脚本 + run_flow.py / merged key-step scripts",
            "├── steps/              # 每步说明 markdown / per-step markdown",
            "│   └── NN_<tool>.md",
            "└── artifacts/          # 产物软链接 + index.md / artifact symlinks + index",
        ]))]
        lines += ["", "## " + self._t("artifact_tree"), "", _code_block("text", "\n".join(tree))]
        arts = self._all_artifacts()
        if arts:
            lines += ["", "## " + self._t("files_list"), "",
                      f"| {self._t('artifact_id')} | {self._t('filename')} | {self._t('path')} | "
                      f"{self._t('symlink')} |", "|---|---|---|---|"]
            for a in arts:
                aid = a["artifact_id"]
                link = self._artifact_link_name(a)
                lines.append(f"| `{aid}` | {a.get('filename')} | "
                             f"`{self.workspace_root / str(a.get('path') or '')}` | "
                             f"`artifacts/{link}` |")
        path = self.root / "structure.md"
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def _artifact_origin(self, aid: str | None) -> tuple[int | None, str]:
        """(step, tool) of the first record that produced this artifact."""
        if not aid:
            return None, ""
        for rec in self.records:
            if any(a.get("artifact_id") == aid for a in (rec.get("artifacts") or [])):
                return int(rec["step"]), str(rec.get("tool") or "")
        return None, ""

    def _artifact_link_name(self, art: dict[str, Any]) -> str:
        aid = str(art.get("artifact_id") or "artifact")
        filename = str(art.get("filename") or aid).replace("/", "_")
        step, tool = self._artifact_origin(aid)
        prefix = f"s{step:03d}_{tool}" if step is not None else "s000"
        base = f"{prefix}_{filename}"
        # keep names unique: count earlier artifacts sharing the same base name
        same = 0
        for other in self._all_artifacts():
            if other.get("artifact_id") == aid:
                break
            o_step, o_tool = self._artifact_origin(other.get("artifact_id"))
            o_prefix = f"s{o_step:03d}_{o_tool}" if o_step is not None else "s000"
            o_file = str(other.get("filename") or other.get("artifact_id") or "").replace("/", "_")
            if f"{o_prefix}_{o_file}" == base:
                same += 1
        if same == 0:
            return base
        stem, dot, ext = base.rpartition(".")
        return f"{stem}_{same + 1}.{ext}" if dot else f"{base}_{same + 1}"

    def _write_artifact_links(self) -> None:
        arts = self._all_artifacts()
        index_lines = [f"# {self._t('artifacts')}", "",
                       f"| {self._t('artifact_id')} | {self._t('filename')} | "
                       f"{self._t('kind')} | {self._t('size')} | {self._t('symlink')} |",
                       "|---|---|---|---|---|"]
        for a in arts:
            link_name = self._artifact_link_name(a)
            link_path = self.root / "artifacts" / link_name
            rel = a.get("path")
            if rel:
                target = (self.workspace_root / str(rel))
                try:
                    if link_path.is_symlink() or link_path.exists():
                        link_path.unlink()
                    if target.exists():
                        link_path.symlink_to(target)
                except OSError:
                    pass
            index_lines.append(f"| `{a.get('artifact_id')}` | {a.get('filename')} | "
                               f"{a.get('kind')} | {_human_size(a.get('size_bytes'))} | "
                               f"`artifacts/{link_name}` |")
        path = self.root / "artifacts" / "index.md"
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text("\n".join(index_lines) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def _write_summary(self, tree: list[str]) -> None:
        ok_n = sum(1 for r in self.records if r.get("status") == "ok")
        err_n = sum(1 for r in self.records if r.get("status") == "error")
        run_n = sum(1 for r in self.records if r.get("status") == "running")
        lines = [f"# {self._t('doc_title')} — {self._t('summary')}", "",
                 f"- **{self._t('session')}**: `{self.session_id}`",
                 f"- **{self._t('process_dir')}**: `{self.root}`",
                 f"- **{self._t('workspace')}**: `{self.workspace_root}`",
                 f"- **{self._t('generated')}**: {_now()}",
                 f"- **{self._t('totals')}**: " + self._t(
                     "status_table", ok=ok_n, failed=err_n, running=run_n, n=len(self.records)),
                 "", f"> {self._t('summary_hint')}", "",
                 f"## {self._t('structure')}", "", _code_block("text", "\n".join(tree)), ""]
        if not self.records:
            lines += [f"## {self._t('steps')}", "", f"_{self._t('not_recorded')}_", ""]
        else:
            lines += [f"## {self._t('steps')}", ""]
            for rec in self.records:
                lines += self._render_step(rec, params_limit=1800)
            lines += [f"## {self._t('final_summary')}", ""]
            last = self.records[-1]
            lines.append(f"- **{self._t('last_step')}**: `{last['tool']}` — "
                         f"{self._status_text(last)} — "
                         f"{(last.get('summary') or '').splitlines()[0][:200] if last.get('summary') else '—'}")
            arts = self._all_artifacts()
            if arts:
                lines += ["", f"### {self._t('all_artifacts')}", "",
                          f"| {self._t('artifact_id')} | {self._t('filename')} | {self._t('kind')} | "
                          f"{self._t('format')} | {self._t('size')} | {self._t('symlink')} |",
                          "|---|---|---|---|---|---|"]
                for a in arts:
                    lines.append(f"| `{a.get('artifact_id')}` | {a.get('filename')} | "
                                 f"{a.get('kind')} | {a.get('format')} | "
                                 f"{_human_size(a.get('size_bytes'))} | "
                                 f"`artifacts/{self._artifact_link_name(a)}` |")
            errors = [r for r in self.records if r.get("status") == "error"]
            if errors:
                lines += ["", f"### {self._t('errors')}", ""]
                for r in errors:
                    err = r.get("error") or {}
                    lines.append(f"- {self._t('step', n=r['step'])} `{r['tool']}`: "
                                 f"`{err.get('code', 'ERROR')}` {err.get('message', '')}")
            lines.append("")
            lines += [f"## {self._t('repro_all')}", ""]
            cmds = self._all_commands()
            if cmds:
                lines += [_code_block("bash", "\n".join(cmds).rstrip())]
            else:
                lines.append(f"_{self._t('no_commands')}_")
            lines.append("")
        path = self.root / "summary.md"
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def update_progress(self, record: dict[str, Any] | None,
                        phase: str, value: float | None = None) -> None:
        """Update the live activity of a running step (throttled flush)."""
        try:
            if record is None:
                return
            record["current"] = str(phase)[:300]
            if value is not None:
                record["progress"] = float(value)
            now = time.monotonic()
            if self.root is not None and (now - self._last_progress_flush >= 0.5):
                self._last_progress_flush = now
                self.flush()
        except Exception:  # noqa: BLE001
            log.debug("process journal progress update failed", exc_info=True)

    def flush(self) -> None:
        try:
            if not self.ensure() or self.root is None:
                return
            tree = self._artifact_tree()
            self._write_reproduction()
            self._write_steps()
            self._write_scripts()
            self._write_structure(tree)
            self._write_artifact_links()
            self._write_summary(tree)
            data = []
            for rec in self.records:
                item = dict(rec)
                item["process_dir"] = str(self.root)
                data.append(json.dumps(item, ensure_ascii=False, default=str))
            path = self.root / "process.jsonl"
            tmp = path.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(data) + ("\n" if data else ""), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001
            log.debug("process journal flush failed", exc_info=True)
