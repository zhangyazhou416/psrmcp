"""Human-readable process directory journal (dataset-keyed).

Every top-level tool call is recorded and mirrored to a process directory
under `[server] process_dir` (relative resolves inside `[server] workspace`,
absolute is used as-is, empty disables it). With `process_dir_unique=true`
(the default) the layout is keyed by dataset, so two datasets processed in
one conversation can never mix:

    <process_dir>/                     e.g. <workspace>/processed/
      <code>_<dataset_name>/           one tree per dataset; the dataset is
        |                              the data file a call names (e.g.
        |                              J0437-4715.dada) or, for batch /
        |                              directory / glob references, the
        |                              directory (code = sha256 of the dataset
        |                              path relative to its read root, first 6
        |                              hex chars — derived, not stored, stable
        |                              across conversations)
        <session_marker>/              one sub-layer per server session
          summary.md      overall report: structure, step log, final summary,
                          reproduction commands
          structure.md    data/product structure: artifact parent-child tree
                          and output symlinks
          process.jsonl   one machine-readable JSON object per tool call
          reproduction.sh accumulated executable shell commands
          scripts/        per-stage reproducible Python scripts + run_flow.py
          steps/01_<tool>.md per-step explanation, parameters, commands, outputs
          artifacts/      symlinks to produced workspace artifacts + index.md

A session sub-layer written inside `[server] process_dir_reuse_s` is adopted
instead of creating a new one, so MCP server restarts / subagents within one
conversation keep the same sub-layer (records continue from process.jsonl).
Re-entering a dataset inside one session reuses that session's sub-layer.

When a call references a different dataset — different files in the same
directory, siblings AND nested sub-directories are all separate datasets —
the journal switches automatically to that dataset's directory and attaches
a one-shot notice to the response. Calls that only reference artifacts
(`art_*`) inherit the dataset of the conversation that produced them
(sidecar `<process_dir>/.dataset_map.json`), so re-processing a product
lands in the producing dataset's directory.

With `process_dir_unique=false` (or an absolute `process_dir`) keying is
disabled: one exact directory is used (legacy behaviour).

The journal is best-effort decoration for visibility/auditing; a write error
must never fail a tool call.
"""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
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
        "summary_hint": "详细步骤见 `steps/`，按流水线阶段拆分的可复现 Python 脚本见 `scripts/`（`run_flow.py` 可顺序运行），产物软链接见 `artifacts/`，全部原始命令见 `reproduction.sh`。",
        "scripts": "Python 脚本",
        "verify_note": "> `verify` 阶段为元数据校验（可选）：`run_flow.py --skip-verify` 可跳过。",
        "repro_scripts_note": "逐条原始命令见 `reproduction.sh`；分阶段脚本见 `scripts/`。",
        "size_note": "大小",
        "status_table": "已完成 {ok}，失败 {failed}，执行中 {running}，共 {n} 步",
        "current": "当前活动",
        "submitted_job": "已提交为后台任务 `{job}`（完成后由后续 job_get 汇报命令与结果）",
        "dataset_switch": "🔄 **数据集已切换**：本次调用的数据属于数据集 `{name}`，处理记录已自动写入新目录 `{dir}`（此前：`{previous}`）。\n"
                          "如需为同一数据集另起一份独立记录，可调用 `process_dir_new`。",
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
        "summary_hint": "Detailed steps are in `steps/`, per-stage reproducible Python scripts are in `scripts/` (run with `run_flow.py`), artifact symlinks in `artifacts/`, all raw commands in `reproduction.sh`.",
        "scripts": "Python scripts",
        "verify_note": "> `verify` stages are optional metadata checks: skip them with `run_flow.py --skip-verify`.",
        "repro_scripts_note": "Full raw command lines are in `reproduction.sh`; per-stage scripts are in `scripts/`.",
        "size_note": "size",
        "status_table": "{ok} done, {failed} failed, {running} running, {n} steps total",
        "current": "Current activity",
        "submitted_job": "Submitted as background job `{job}` (commands and result are reported by the following job_get)",
        "dataset_switch": "🔄 **Dataset switched**: this call's data belongs to dataset `{name}`; process records "
                          "now go to `{dir}` (previously: `{previous}`).\n"
                          "To start a separate record directory for the same dataset, call `process_dir_new`.",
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
    "presto_rfifind", "presto_prepdata", "presto_accelsearch",
    "presto_single_pulse_search", "presto_prepfold", "presto_candidate_plot",
    "search_mode_process",
}

# semantic pipeline stage for each CLI binary / worker module
_STAGE_BY_BINARY = {
    "psradd": "merge", "psrconv": "convert", "pam": "transform", "paz": "zap",
    "rfi_worker": "clean", "psrstat": "scan", "vap": "verify", "psrdiff": "compare",
    "psrplot": "plot", "pat": "toa", "psrcat": "catalog", "tempo2": "fit",
    "psrmodel": "fit", "psrsmooth": "smooth", "psrstability": "stability",
    "psrpca": "pca", "psrflux": "dynamic_spectra", "psrspa": "single_pulse",
    "psredit": "edit", "psrsplit": "split", "rmfit": "rm", "psrsh": "script",
    "rfifind": "rfifind", "prepdata": "prepdata", "prepsubband": "prepsubband",
    "accelsearch": "accelsearch",
    "single_pulse_search.py": "single_pulse", "prepfold": "prepfold",
    "psrfits2fil.py": "convert", "gs": "plot", "pdftoppm": "plot",
}
_STAGE_BY_TOOL = {
    "dedisperse": "fold", "archive_merge": "merge", "archive_convert": "convert",
    "archive_transform": "transform", "archive_edit": "edit", "archive_split": "split",
    "rfi_scan": "scan", "rfi_zap": "zap", "rfi_clean": "clean",
    "profile_measure": "measure", "profile_standardize": "standard",
    "profile_smooth": "smooth", "profile_stability": "stability",
    "profile_pca": "pca", "profile_optimize": "optimize",
    "single_pulse_analyze": "single_pulse", "dynamic_spectra": "dynamic_spectra",
    "rotation_measure_fit": "rm", "rvm_fit": "rvm",
    "polarization_calibrate": "calibrate", "calibrator_database": "calibrate",
    "toa_extract": "toa", "toa_merge": "toa", "timing_fit": "fit",
    "timing_diagnose": "diagnose", "compare_timing_models": "compare",
    "pipeline_reduce": "pipeline", "pipeline_timing": "pipeline",
    "workflow_run": "workflow", "workflow_resume": "workflow",
    "presto_rfifind": "rfifind", "presto_prepdata": "prepdata",
    "presto_accelsearch": "accelsearch",
    "presto_single_pulse_search": "single_pulse",
    "presto_prepfold": "prepfold", "presto_candidate_plot": "plot",
}
_STAGE_ORDER = {
    "rfifind": 5, "prepsubband": 6, "prepdata": 8, "convert": 10, "fold": 15, "accelsearch": 17,
    "single_pulse": 18, "prepfold": 19, "merge": 20, "transform": 30,
    "edit": 35, "split": 38, "zap": 40, "scan": 50, "clean": 60,
    "standard": 65, "measure": 70, "compare": 80, "plot": 85, "toa": 90,
    "fit": 100, "diagnose": 110, "verify": 999,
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


_PROBE_BINARIES = {"accelsearch", "prepfold", "rfifind", "prepdata",
                   "prepsubband", "single_pulse_search.py"}


def _is_probe_command(cmd: dict[str, Any]) -> bool:
    """Backend version/interpreter probes recorded before the probe filter
    existed (never part of the user's processing workflow)."""
    argv = cmd.get("argv") or []
    if not argv:
        return True
    if "--version" in argv:
        return True
    name = os.path.basename(str(argv[0]))
    if len(argv) == 1 and name in _PROBE_BINARIES:
        return True
    if (len(argv) == 3 and argv[1] == "-c"
            and str(argv[2]).strip() == "import presto"):
        return True
    return False


def _first_sentence(text: str, limit: int = 220) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    if len(line) > limit:
        line = line[: limit - 1] + "…"
    return line


class ProcessJournal:
    """Maintains the human-readable process directory tree for the current
    server session (dataset-keyed when unique=true, one exact dir otherwise)."""

    def __init__(self, configured_dir: str | Path, *, workspace_root: Path,
                 session_id: str, data_roots: list[Path] | None = None,
                 language_setting: str = "auto", store: Any = None,
                 resolver: Any = None, unique: bool = False,
                 reuse_window_s: float = 0.0) -> None:
        self.configured_dir = Path(configured_dir).expanduser()
        self.root: Path | None = None
        self.unique = bool(unique)
        self.reuse_window_s = float(reuse_window_s or 0.0)
        self.session_id = session_id
        self.data_roots = [Path(r).expanduser().resolve() for r in (data_roots or [])]
        self.workspace_root = workspace_root
        self.language_setting = language_setting
        self.store = store
        self.resolver = resolver
        self.records: list[dict[str, Any]] = []
        self._running: dict[str, Any] | None = None
        self._next_step = 1
        self._dirs_ready = False
        self._last_progress_flush = 0.0
        self._job_records: dict[str, dict[str, Any]] = {}
        # keyed mode state (unique=true): dataset routing
        self._dataset: tuple[str, str] | None = None        # (code, name) open now
        self._sublayers: dict[tuple[str, str], Path] = {}   # dataset key -> session sub-layer
        # artifact id -> process dir that produced it: a directory mirrors
        # only artifacts born in it (survives dataset switches in both
        # directions, unlike a per-rotation "foreign" blacklist)
        self._art_homes: dict[str, str] = {}
        # artifact id -> {"code","name"} sidecar across server sessions:
        # lets art_*-only calls inherit the producing dataset's directory
        self._dataset_map: dict[str, dict[str, str]] | None = None
        self._pending_change: dict[str, Any] | None = None
        self._adopted = False
        if self.configured_dir.is_absolute() and not self.unique:
            # legacy exact-directory mode: eager, shared by every session
            self.root = self.configured_dir.resolve()
            self._adopt_existing_dir()
        self._relative_dir = (None if self.configured_dir.is_absolute()
                              else self.configured_dir)

    # -- dataset keying (unique=true) -----------------------------------------

    _DATASET_NAME_MAX = 40

    def _keyed_base(self) -> Path:
        """Base directory holding the per-dataset trees: configured_dir,
        resolved against the workspace when given relative."""
        if self.configured_dir.is_absolute():
            return self.configured_dir
        return (self.workspace_root / self.configured_dir).resolve()

    def _session_marker(self) -> str:
        """Readable per-session sub-layer name: YYYYMMDD-HHMMSS_<sid4>."""
        sid = str(self.session_id or "")
        m = re.match(r"^ses_(\d{8})T(\d{6})_([0-9A-Za-z]+)$", sid)
        if m:
            return f"{m.group(1)}-{m.group(2)}_{m.group(3)[:4]}"
        cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", sid).strip("-")
        return cleaned or time.strftime("%Y%m%d-%H%M%S")

    def _dataset_key(self, data_dir: Path | None) -> tuple[str, str] | None:
        """(code, name) for a dataset unit — a data file or, for batch /
        directory references, a directory: code = first 6 hex of sha256 over
        the unit's position relative to its containing read root (absolute
        path when outside every root). Derived, never stored: deterministic
        across conversations, restarts and parallel servers. Every inferred
        file or directory (same-directory siblings and nested ones included)
        is its own dataset."""
        if data_dir is None:
            return None
        d = Path(data_dir)
        anchor = str(d)
        name = d.name or "dataset"
        for root in self.data_roots:
            try:
                if d == root:
                    rel = "."
                elif d.is_relative_to(root):
                    rel = d.relative_to(root).as_posix()
                else:
                    continue
            except (ValueError, OSError):
                continue
            anchor = f"{root.name}:{rel}"
            name = root.name if rel == "." else d.name
            break
        code = hashlib.sha256(anchor.encode("utf-8", "surrogatepass")).hexdigest()[:6]
        clean = re.sub(r"[^A-Za-z0-9._+-]+", "_", name).strip("._") or "dataset"
        return code, clean[: self._DATASET_NAME_MAX]

    # -- artifact dataset inheritance (art_* inputs) ---------------------------

    def _dataset_map_path(self) -> Path:
        return self._keyed_base() / ".dataset_map.json"

    def _load_dataset_map(self) -> dict[str, dict[str, str]]:
        if self._dataset_map is None:
            self._dataset_map = {}
            try:
                data = json.loads(
                    self._dataset_map_path().read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._dataset_map = {
                        k: v for k, v in data.items()
                        if isinstance(v, dict) and v.get("code") and v.get("name")}
            except (OSError, ValueError):
                pass
        return self._dataset_map

    def _remember_artifact_dataset(self, aids: list[str]) -> None:
        """Record which dataset the artifacts produced by this call belong to,
        so later art_*-only calls (this or any future conversation) route back
        to the same dataset directory."""
        if not self.unique or self._dataset is None or not aids:
            return
        entry = {"code": self._dataset[0], "name": self._dataset[1]}
        m = self._load_dataset_map()
        changed = any(m.get(a) != entry for a in aids)
        if not changed:
            return
        for a in aids:
            m[a] = entry
        if len(m) > 20000:  # cap: drop oldest entries first
            for k in list(m)[: len(m) - 20000]:
                m.pop(k, None)
        # merge with concurrent writers before replacing the file
        merged: dict[str, dict[str, str]] = {}
        try:
            data = json.loads(self._dataset_map_path().read_text(encoding="utf-8"))
            if isinstance(data, dict):
                merged = data
        except (OSError, ValueError):
            pass
        merged.update(m)
        try:
            self._dataset_map_path().parent.mkdir(parents=True, exist_ok=True)
            tmp = self._dataset_map_path().with_suffix(".json.tmp")
            tmp.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._dataset_map_path())
        except OSError:
            return

    def _key_from_artifacts(self, arguments: dict[str, Any] | None) -> tuple[str, str] | None:
        """Dataset key inherited from art_* references in this call's
        arguments (sidecar lookup). Used only when the call names no path;
        ambiguous (several datasets) or unknown artifacts return None and the
        call stays in the current directory."""
        if not self.unique:
            return None
        refs: list[Any] = []
        self._collect_path_values(arguments or {}, refs)
        keys: set[tuple[str, str]] = set()
        for value in refs:
            for ref in self._flatten_strings(value):
                if isinstance(ref, str) and ref.startswith("art_"):
                    entry = self._load_dataset_map().get(ref)
                    if entry:
                        keys.add((str(entry["code"]), str(entry["name"])))
        if len(keys) == 1:
            return next(iter(keys))
        return None

    # -- dataset directory opening / switching ---------------------------------

    def _recent_sublayer(self, dataset_dir: Path) -> Path | None:
        """Newest session sub-layer of this dataset directory with activity
        inside the reuse window (server restarts / subagents adopt it), or
        None (disabled / everything stale)."""
        if self.reuse_window_s <= 0:
            return None
        newest: Path | None = None
        newest_mtime = 0.0
        try:
            subs = [p for p in dataset_dir.iterdir() if p.is_dir()]
        except OSError:
            return None
        for d in subs:
            mtime = self._dir_activity(d)
            if mtime > newest_mtime:
                newest_mtime, newest = mtime, d
        if newest is not None and newest_mtime > 0.0 and (time.time() - newest_mtime) <= self.reuse_window_s:
            return newest
        return None

    def _sublayer_for(self, key: tuple[str, str]) -> Path:
        """Session sub-layer directory for a dataset: this session's marker
        dir when it exists (re-entry), else the newest active sub-layer
        (restart adoption), else a fresh one."""
        cached = self._sublayers.get(key)
        if cached is not None:
            return cached
        dataset_dir = self._keyed_base() / f"{key[0]}_{key[1]}"
        candidate = dataset_dir / self._session_marker()
        if not candidate.is_dir():
            adopted = self._recent_sublayer(dataset_dir)
            if adopted is not None:
                candidate = adopted
        self._sublayers[key] = candidate
        return candidate

    def _open_dataset(self, key: tuple[str, str], *, reason: str = "") -> None:
        """Enter (first reference) or switch to a dataset's directory:
        records restart there (continuing from its process.jsonl when the
        sub-layer already exists) and artifacts stay home in their own
        directory."""
        previous = str(self.root) if self.root is not None else ""
        if self.root is not None:
            for a in self._all_artifacts():
                if a.get("artifact_id"):
                    self._art_homes.setdefault(a["artifact_id"], previous)
            self.flush()
        self.records = []
        self._running = None
        self._next_step = 1
        self._dirs_ready = False
        self._dataset = key
        self._adopted = False
        self.root = self._sublayer_for(key)
        self._adopt_existing_dir()
        self.flush()
        if previous and reason:
            self._pending_change = {
                "previous": previous,
                "dir": str(self.root),
                "name": key[1],
            }

    def _sync_dataset(self, arguments: dict[str, Any] | None, *,
                      allow_switch: bool = True) -> Path | None:
        """Route this call to the right process directory and return the
        inferred dataset unit (the data file or directory, used to tag the
        record).

        Keyed mode (unique=true): paths decide — a named data file is its own
        dataset, a directory / batch / glob reference keys on that directory
        —, art_*-only calls inherit the producing dataset, calls without any
        reference stay in the open dataset's directory. Legacy mode
        (unique=false): one exact directory for everything."""
        data_dir = self.infer_dataset(arguments)
        if not self.unique:
            self._resolve_root(arguments)
            return data_dir
        key = self._dataset_key(data_dir)
        if key is None:
            key = self._key_from_artifacts(arguments)
        if key is None:
            return data_dir
        if self._dataset is None or self.root is None:
            self._open_dataset(key)
        elif allow_switch and key != self._dataset:
            self._open_dataset(key, reason="dataset change")
        return data_dir

    @staticmethod
    def _dir_activity(d: Path) -> float:
        """Latest mtime among the directory itself and its direct entries."""
        try:
            latest = d.stat().st_mtime
            for child in d.iterdir():
                try:
                    latest = max(latest, child.stat().st_mtime)
                except OSError:
                    continue
        except OSError:
            return 0.0
        return latest

    def _adopt_existing_dir(self) -> None:
        """Continuity for an adopted (reused / pre-existing) directory: reload
        the previous process.jsonl records so step numbering and summary.md
        continue instead of silently resetting."""
        if self._adopted or self.root is None:
            return
        self._adopted = True
        jsonl = self.root / "process.jsonl"
        if not jsonl.is_file():
            return
        try:
            lines = jsonl.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        loaded: list[dict[str, Any]] = []
        for line in lines:
            try:
                item = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if (isinstance(item, dict) and isinstance(item.get("step"), int)
                    and item.get("tool")):
                item.pop("current", None)
                item.pop("progress", None)
                loaded.append(item)
        if not loaded:
            return
        self.records = loaded + self.records
        try:
            self._next_step = max(int(r["step"]) for r in loaded) + 1
        except ValueError:
            self._next_step = len(loaded) + 1

    # -- dataset-switch notice -------------------------------------------------

    def take_data_change_notice(self) -> str | None:
        """Consume the pending dataset-switch notice (one notice per switch)."""
        info = self._pending_change
        if not info:
            return None
        self._pending_change = None
        return self._t("dataset_switch", name=info.get("name") or "dataset",
                       dir=info.get("dir") or "", previous=info.get("previous") or "")

    def rotate(self, reason: str = "") -> dict[str, Any] | None:
        """Manual process_dir_new: start a fresh session sub-layer inside the
        current dataset's directory (records restart; the previous sub-layer
        is left untouched). Returns {previous_dir, process_dir, reason} or
        None when the journal is disabled, not keyed, or no dataset is open."""
        try:
            if self.root is None or not self.unique or self._dataset is None:
                return None
            previous = str(self.root)
            for a in self._all_artifacts():
                if a.get("artifact_id"):
                    self._art_homes.setdefault(a["artifact_id"], previous)
            self.records = []
            self._running = None
            self._next_step = 1
            self._dirs_ready = False
            self._adopted = False
            dataset_dir = self._keyed_base() / f"{self._dataset[0]}_{self._dataset[1]}"
            marker = self._session_marker()
            candidate = dataset_dir / f"{marker}_2"
            n = 2
            while candidate.exists():
                n += 1
                candidate = dataset_dir / f"{marker}_{n}"
            self.root = candidate
            self._sublayers[self._dataset] = candidate
            self.flush()
            return {"previous_dir": previous, "process_dir": str(self.root),
                    "reason": str(reason or "")}
        except Exception:  # noqa: BLE001
            log.debug("process journal rotate failed", exc_info=True)
            return None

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

    def _data_unit_for_ref(self, ref: str, roots: list[Path], root_arg: str | None) -> Path | None:
        """Resolve one argument reference to the dataset unit it names: the
        file itself when the path is a file (keyed per file, so J0437-4715.dada
        and uwl_190415_081128_20.sf in one directory get separate trees), the
        directory when it is a directory; a glob pattern resolves to the
        common directory of its matches (one batch dataset)."""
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
            if rp.is_file():
                return rp
            if rp.is_dir():
                return rp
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
            if cand.is_file():
                return cand
            if cand.is_dir():
                return cand
        if self.resolver is not None:
            try:
                resolved = self.resolver.resolve(ref, root=root_arg, what="input")
                return Path(resolved.resolved)
            except Exception:  # noqa: BLE001
                return None
        return None

    # primary keys name the data being processed; support keys only accompany
    # it (ephemeris, standard profile, calibrators ...) and never override it
    _PRIMARY_PATH_KEYS = ("input", "archive", "archives", "files", "paths")
    _SUPPORT_PATH_KEYS = ("standard_profile", "par", "tim", "tims",
                          "calibrators", "model")
    _PATH_KEYS = _PRIMARY_PATH_KEYS + _SUPPORT_PATH_KEYS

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

    def _collect_keyed_paths(self, node: Any, out: list[tuple[str, Any]]) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k in self._PATH_KEYS:
                    out.append((k, v))
                else:
                    self._collect_keyed_paths(v, out)
        elif isinstance(node, list):
            for item in node:
                self._collect_keyed_paths(item, out)

    def infer_dataset(self, arguments: dict[str, Any] | None) -> Path | None:
        """Dataset unit referenced by this call. Primary path arguments
        (input / archive / archives / files / paths) decide when present; the
        single named data file is the dataset (per-file keying), a directory
        or glob is the directory, several files in one directory are that
        directory (batch), and files from different directories fall back to
        their common ancestor. Support paths (standard_profile / par / tim /
        calibrators / model) are only used when no primary path is given.
        Artifact-only calls return None (they inherit the producing dataset)."""
        if not isinstance(arguments, dict):
            return None
        root_arg = arguments.get("root") if isinstance(arguments.get("root"), str) else None
        roots = list(self.data_roots)
        if root_arg:
            roots = [r for r in roots if r.name == root_arg or str(r) == root_arg]
        keyed: list[tuple[str, Any]] = []
        self._collect_keyed_paths(arguments, keyed)
        primary: list[Path] = []
        support: list[Path] = []
        for key, value in keyed:
            target = support if key in self._SUPPORT_PATH_KEYS else primary
            for ref in self._flatten_strings(value):
                if "${" in ref:
                    continue
                unit = self._data_unit_for_ref(ref, roots, root_arg)
                if unit is not None and unit not in target:
                    target.append(unit)
        units = primary or support
        if not units:
            return None
        if len(units) == 1:
            return units[0]
        if all(u.is_file() for u in units):
            parents = {u.parent for u in units}
            if len(parents) == 1:
                return next(iter(parents))
        dirs = [u.parent if u.is_file() else u for u in units]
        try:
            return Path(os.path.commonpath([str(d) for d in dirs]))
        except ValueError:
            return dirs[0]

    def _resolve_root(self, arguments: dict[str, Any] | None) -> None:
        """Legacy mode (unique=false): one exact directory. Absolute
        configured dir is eager (records every call); relative resolves
        against the workspace root on the first call that names data."""
        if self.root is not None:
            return
        if self.configured_dir.is_absolute():
            self.root = self.configured_dir.resolve()
            self._dirs_ready = False
            self._adopt_existing_dir()
            return
        dataset = self.infer_dataset(arguments)
        if dataset is None:
            return
        rel = self._relative_dir if self._relative_dir is not None else Path("processed")
        self.root = (self.workspace_root / rel).resolve()
        self._dirs_ready = False
        self._adopt_existing_dir()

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
            data_dir = self._sync_dataset(arguments)
            self.ensure()
            rec = {
                "step": self._next_step,
                "tool": tool,
                "status": "running",
                "ok": None,
                "started_at": _now(),
                "finished_at": None,
                "description": _first_sentence(description),
                "data_dir": str(data_dir) if data_dir is not None else None,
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
            data_dir = self._sync_dataset(arguments, allow_switch=False)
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
                    "data_dir": str(data_dir) if data_dir is not None else None,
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
            aids = [str(a["artifact_id"]) for a in rec["artifacts"]
                    if a.get("artifact_id")]
            if aids and self.root is not None:
                for aid in aids:
                    self._art_homes.setdefault(aid, str(self.root))
            self._remember_artifact_dataset(aids)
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
        # mirror only artifacts born in the open directory (or with unknown
        # home, e.g. produced before the first dataset was opened)
        if self.root is None:
            return list(seen.values())
        cur = str(self.root)
        return [a for a in seen.values()
                if self._art_homes.get(str(a.get("artifact_id") or ""), cur) == cur]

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

        aliases, _paths = self._artifact_aliases()

        def label(aid: str) -> str:
            a = by_id[aid]
            tool = a.get("tool")
            tool_part = f", {tool}" if tool else ""
            name = aliases.get(aid) or a.get("filename", "?")
            return (f"{name} ({a.get('kind','?')}, {_human_size(a.get('size_bytes'))}{tool_part})")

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

    def humanize_commands(self, commands: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """Rewrite workspace artifact/work paths in recorded commands to this
        process directory's readable symlinks (absolute) — the response-side
        counterpart of reproduction.sh's $PROC_DIR rewrite, so the 复现命令
        block references processed_xxx instead of internal store/tmp paths.
        The journal keeps the raw paths; only the returned copy is rewritten."""
        if self.root is None or not commands:
            return commands
        aliases, paths = self._artifact_aliases()
        return self._humanize_obj(
            commands, aliases, paths,
            artifact_prefix=str(self.root / "artifacts") + "/",
            work_prefix=str(self.root / "work") + "/")

    def _write_reproduction(self) -> None:
        # Human-readable repro: artifact/work paths point at processed/ symlinks
        # via $PROC_DIR (raw workspace paths stay in process.jsonl).
        aliases, paths = self._artifact_aliases()
        sentinel = "@@PROCDIR@@"
        body: list[str] = []
        for rec in self.records:
            if not rec.get("commands"):
                continue
            summary = self._humanize_text(rec.get("summary") or "", aliases, paths).splitlines()
            body.append(f"# Step {rec['step']}: {rec['tool']}"
                        + (f" — {summary[0][:80]}" if summary else ""))
            hcmds = self._humanize_obj(
                rec.get("commands") or [], aliases, paths,
                artifact_prefix=sentinel + "/artifacts/",
                work_prefix=sentinel + "/work/")
            body.extend(self._commands_block(hcmds))
            body.append("")
        body = [line.replace(sentinel, '"$PROC_DIR"') for line in body]
        header = [
            "#!/usr/bin/env bash",
            "# Auto-generated by psrmcp process journal",
            "# Run from anywhere; artifact/work symlinks are relative to this file.",
            'PROC_DIR="$(cd "$(dirname "$0")" && pwd)"',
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

    def _artifact_aliases(self) -> tuple[dict[str, str], dict[str, str]]:
        """Map artifact ids and absolute workspace paths to concise human
        filenames (duplicates get _2/_3 suffixes)."""
        aliases: dict[str, str] = {}
        paths: dict[str, str] = {}
        used: set[str] = set()
        for a in self._all_artifacts():
            aid = str(a.get("artifact_id") or "")
            raw = str(a.get("filename") or aid or "artifact").replace("/", "_").strip()
            raw = "".join(ch if ch not in ' \t\n\r\"\'' else "_" for ch in raw) or "artifact"
            stem, dot, ext = raw.rpartition(".")
            name = raw
            i = 2
            while name in used:
                name = f"{stem}_{i}.{ext}" if dot else f"{raw}_{i}"
                i += 1
            used.add(name)
            if aid:
                aliases[aid] = name
            rel = a.get("path")
            if rel:
                full = str((self.workspace_root / str(rel)).resolve())
                paths[full] = name
                paths[str(self.workspace_root / str(rel))] = name
        return aliases, paths

    def _work_aliases(self) -> dict[str, str]:
        """Map opaque workspace tmp dir names (e.g. rfi_clean_1797...) to short
        stable labels (rfi_clean_01) across all recorded commands. Processed
        scripts/steps use `work/<label>` symlinks instead of timestamp paths."""
        cache = getattr(self, "_work_alias_cache", None)
        if cache is None:
            cache = {}
            self._work_alias_cache = cache
            self._work_alias_used = set()
        used: set[str] = self._work_alias_used
        tmp_root = str(self.workspace_root / "tmp")
        pat = re.compile(re.escape(tmp_root) + r"/([^/\s\"']+)")
        for rec in self.records:
            for c in rec.get("commands") or []:
                texts = [str(a) for a in (c.get("argv") or [])]
                if c.get("cwd"):
                    texts.append(str(c["cwd"]))
                if c.get("stdin"):
                    texts.append(str(c["stdin"]))
                for text in texts:
                    for m in pat.finditer(text):
                        d = m.group(1)
                        if d in cache:
                            continue
                        base = d
                        m2 = re.match(r"^(.*?)(?:_\d+)+$", d)
                        if m2 and m2.group(1):
                            base = m2.group(1)
                        base = base.strip("_-") or "work"
                        i = 1
                        name = f"{base}_{i:02d}"
                        while name in used:
                            i += 1
                            name = f"{base}_{i:02d}"
                        used.add(name)
                        cache[d] = name
        return cache

    def _humanize_text(self, text: str, aliases: dict[str, str],
                       paths: dict[str, str], *, artifact_prefix: str = "artifacts/",
                       work_prefix: str = "work/") -> str:
        out = str(text)
        tmp_root = str(self.workspace_root / "tmp") + "/"
        for d, name in sorted(self._work_aliases().items(),
                              key=lambda kv: len(kv[0]), reverse=True):
            if d and (tmp_root + d) in out:
                out = out.replace(tmp_root + d, work_prefix + name)
        for path in sorted(paths, key=len, reverse=True):
            if path and path in out:
                out = out.replace(path, artifact_prefix + paths[path])
        for aid in sorted(aliases, key=len, reverse=True):
            if aid in out:
                out = out.replace(aid, aliases[aid])
        return out

    def _humanize_obj(self, value: Any, aliases: dict[str, str],
                      paths: dict[str, str], *, artifact_prefix: str = "artifacts/",
                      work_prefix: str = "work/") -> Any:
        if isinstance(value, str):
            return self._humanize_text(value, aliases, paths,
                                       artifact_prefix=artifact_prefix, work_prefix=work_prefix)
        if isinstance(value, list):
            return [self._humanize_obj(v, aliases, paths,
                                       artifact_prefix=artifact_prefix, work_prefix=work_prefix)
                    for v in value]
        if isinstance(value, dict):
            return {k: self._humanize_obj(v, aliases, paths,
                                          artifact_prefix=artifact_prefix, work_prefix=work_prefix)
                    for k, v in value.items()}
        return value

    def _write_work_links(self) -> None:
        """Create readable `work/<label>` symlinks for recorded workspace tmp
        directories so generated scripts and steps stay runnable without opaque
        timestamped paths."""
        if self.root is None:
            return
        mapping = self._work_aliases()
        work_dir = self.root / "work"
        if not mapping:
            return
        work_dir.mkdir(parents=True, exist_ok=True)
        wanted = set(mapping.values())
        for old in list(work_dir.iterdir()):
            if old.is_symlink() and old.name not in wanted:
                try:
                    old.unlink()
                except OSError:
                    pass
        for d, name in mapping.items():
            target = self.workspace_root / "tmp" / d
            if not target.exists():
                continue
            link = work_dir / name
            try:
                if link.is_symlink() or link.exists():
                    link.unlink()
                link.symlink_to(target)
            except OSError:
                pass

    def _render_step(self, rec: dict[str, Any], *, params_limit: int | None = None,
                     heading: bool = True, include_commands: bool = True) -> list[str]:
        aliases, paths = self._artifact_aliases()
        lines: list[str] = []
        if heading:
            lines += [f"### {self._t('step', n=rec['step'])} · `{rec['tool']}` — {self._status_text(rec)}", ""]
        if rec.get("summary"):
            summary = self._humanize_text(rec["summary"], aliases, paths)
            lines.append(f"- **{self._t('result')}**: {summary.splitlines()[0]}")
        if rec.get("description"):
            desc = _first_sentence(str(rec["description"]), 110)
            lines.append(f"- **{self._t('description')}**: {desc}")
        if rec.get("current"):
            lines.append(f"- **{self._t('current')}**: {self._humanize_text(str(rec['current']), aliases, paths)}")
        if rec.get("error"):
            err = rec["error"] or {}
            msg = self._humanize_text(str(err.get("message", "")), aliases, paths)
            lines.append(f"- **{self._t('error')}**: `{err.get('code', 'ERROR')}` — {msg}")
            if err.get("hint"):
                lines.append(f"- hint: {err['hint']}")
        warns = rec.get("warnings") or []
        if warns:
            lines.append(f"- **{self._t('warnings')}**: "
                         + ", ".join(f"`{w.get('code')}`" for w in warns[:8]))
        args = self._humanize_obj(rec.get("arguments") or {}, aliases, paths)
        lines += ["", f"#### {self._t('params')}", "", _code_block(
            "json", _json_text(args, limit=params_limit))]
        subs = rec.get("substeps") or []
        if subs:
            lines += ["", f"#### {self._t('substeps')}", "",
                      "| # | tool | status | detail |", "|---|---|---|---|"]
            for i, sub in enumerate(subs, 1):
                detail = self._humanize_text(sub.get("detail") or "", aliases, paths)
                detail = detail.replace("|", "/").replace("\n", " ")[:160]
                lines.append(f"| {i} | {sub.get('tool','')} | "
                             f"{sub.get('status','')} | {detail} |")
        if include_commands:
            cmd_lines = self._commands_block(
                self._humanize_obj(rec.get("commands") or [], aliases, paths,
                                   artifact_prefix="artifacts/"))
            if cmd_lines:
                lines += ["", f"#### {self._t('commands')}", "",
                          _code_block("bash", "\n".join(cmd_lines))]
        arts = rec.get("artifacts") or []
        if arts:
            lines += ["", f"#### {self._t('artifacts')}", "",
                      f"| {self._t('filename')} | {self._t('kind')} | {self._t('size')} |",
                      "|---|---|---|"]
            for a in arts:
                aid = str(a.get("artifact_id") or "")
                label = aliases.get(aid) or self._artifact_link_name(a)
                lines.append(f"| `{label}` | {a.get('kind')} | "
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

    def _command_label(self, cmd: dict[str, Any]) -> str:
        """CLI binary basename, or worker module tail for `python -m ...`."""
        argv = cmd.get("argv") or []
        if not argv:
            return "other"
        base = os.path.basename(str(argv[0]))
        args = [str(a) for a in argv]
        if base.startswith("python") and "-m" in args:
            try:
                return args[args.index("-m") + 1].rsplit(".", 1)[-1]
            except (IndexError, ValueError):
                return base
        if base.startswith("python") and len(args) >= 2 and args[1].endswith(".py"):
            return os.path.basename(args[1])
        return base

    def _stage_of(self, tool: str | None, label: str) -> str:
        """Map (tool, command label) to a semantic pipeline stage."""
        if label == "vap":
            return "verify"
        if tool in ("workflow_run", "workflow_resume", "pipeline_reduce",
                    "pipeline_timing", "search_mode_process"):
            return _STAGE_BY_BINARY.get(label, label)
        if tool in _STAGE_BY_TOOL:
            if tool == "profile_measure" and label == "psrplot":
                return "plot"
            return _STAGE_BY_TOOL[tool]
        return _STAGE_BY_BINARY.get(label, label)

    def _stage_sections(self, commands: list[dict[str, Any]],
                        tool: str | None = None) -> list[tuple[str, str, list[dict[str, Any]], bool]]:
        """Group recorded commands into semantic pipeline stages.

        Returns [(stage, label, commands, optional)] ordered by pipeline rank
        (merge -> scan -> clean -> ... -> verify). Commands inside a stage are
        sorted by argv so parallel completion order cannot shuffle them. Bulk
        `vap` metadata checks become an optional trailing `verify` stage when
        they are numerous; a stray vap check is dropped from the scripts."""
        sections: dict[str, list[dict[str, Any]]] = {}
        labels: dict[str, set[str]] = {}
        verify: list[dict[str, Any]] = []
        total = 0
        for c in commands:
            if not (c.get("argv") or []) or _is_probe_command(c):
                continue
            total += 1
            label = self._command_label(c)
            if label == "vap":
                verify.append(c)
                continue
            stage = self._stage_of(tool, label)
            sections.setdefault(stage, []).append(c)
            labels.setdefault(stage, set()).add(label)

        found: list[tuple[str, str, list[dict[str, Any]], bool]] = []
        stage_names = sorted(
            sections,
            key=lambda st: (_STAGE_ORDER.get(st, 500), st))
        for stage in stage_names:
            cmds = sorted(sections[stage],
                          key=lambda c: shlex.join([str(a) for a in c.get("argv") or []]))
            label = "+".join(sorted(labels.get(stage, set())))
            found.append((stage, label, cmds, stage == "verify"))
        if verify:
            keep_verify = len(verify) >= 6 or (len(verify) > 1 and total > 0 and len(verify) / total > 0.3)
            if keep_verify:
                verify.sort(key=lambda c: shlex.join(
                    [str(a) for a in c.get("argv") or []]))
                found.append(("verify", "vap", verify, True))
        return found

    @staticmethod
    def _compress_argv(argv: list[str]) -> tuple[list[str], bool, dict[str, list[int]]]:
        """Collapse long runs of existing input files in one directory into a
        glob token (e.g. .../4532/2026-06-25-*.ar); when the run is only a slice
        of the glob matches (e.g. a 256-file batch), record the slice so the
        script expands exactly the original files at run time."""
        out: list[str] = []
        slices: dict[str, list[int]] = {}
        changed = False
        i = 0
        n = len(argv)
        while i < n:
            tok = argv[i]
            if tok.startswith("-") or not os.path.isabs(tok) or not os.path.isfile(tok):
                out.append(tok)
                i += 1
                continue
            parent = os.path.dirname(tok)
            ext = os.path.splitext(tok)[1]
            j = i
            while (j < n and not argv[j].startswith("-")
                   and os.path.isabs(argv[j]) and os.path.isfile(argv[j])
                   and os.path.dirname(argv[j]) == parent
                   and os.path.splitext(argv[j])[1] == ext):
                j += 1
            run = argv[i:j]
            if len(run) >= 5 and ext:
                prefix = os.path.commonprefix([os.path.basename(x) for x in run])
                pattern = os.path.join(parent, prefix + "*" + ext)
                try:
                    matches = sorted(glob.glob(pattern))
                except OSError:
                    matches = []
                run_sorted = sorted(run)
                if run_sorted == matches:
                    out.append(pattern)
                    changed = True
                    i = j
                    continue
                if matches and all(x in matches for x in run_sorted):
                    start_idx = matches.index(run_sorted[0])
                    end_idx = start_idx + len(run_sorted)
                    if matches[start_idx:end_idx] == run_sorted:
                        out.append(pattern)
                        slices[pattern] = [start_idx, len(run_sorted)]
                        changed = True
                        i = j
                        continue
            out.extend(run)
            i = j
        return out, changed, slices

    def _render_stage_script(self, tool: str, steps: list[int], stage: str, label: str,
                             optional: bool, commands: list[dict[str, Any]],
                             index: int) -> str:
        """One concise runnable script per pipeline stage. Commands are embedded
        as JSON with one command per line so the file stays readable/editable."""
        aliases, art_paths = self._artifact_aliases()

        def _human_paths(text: str, *, script: bool = True) -> str:
            return self._humanize_text(
                str(text), aliases, art_paths,
                artifact_prefix="@artifacts/" if script else "artifacts/",
                work_prefix="@work/" if script else "work/")

        clean: list[dict[str, Any]] = []
        for c in commands:
            argv = list(c.get("argv") or [])
            if not argv:
                continue
            argv = [_human_paths(a, script=True) for a in argv]
            cwd = _human_paths(c.get("cwd"), script=True) if c.get("cwd") else None
            stdin = _human_paths(c.get("stdin"), script=True) if c.get("stdin") else None
            compressed, expanded, slices = self._compress_argv([str(a) for a in argv])
            item = {
                "argv": compressed,
                "cwd": cwd,
                "env": c.get("env"),
                "stdin": stdin,
                "exit_code": c.get("exit_code"),
            }
            if expanded:
                item["expand_globs"] = True
            if slices:
                item["glob_slices"] = slices
            clean.append(item)
        title = f"{stage} ({tool})" if tool and stage != tool else stage
        head = [
            "#!/usr/bin/env python3",
            '"""' + f"Stage script {index}: {title}",
            "",
            f"Recorded steps: {self._compact_steps(steps)}",
            f"Commands: {len(clean)}",
        ]
        if optional:
            head.append("Optional verification stage (skip with run_flow.py --skip-verify)")
        head += ['"""', "", "from __future__ import annotations", "",
                 "import glob", "import json", "import os", "import subprocess", "import sys",
                 "", "import re",
                 "from pathlib import Path",
                 "HERE = Path(__file__).resolve().parent",
                 "ARTIFACTS = HERE.parent / 'artifacts'",
                 "WORK = HERE.parent / 'work'",
                 "_PH = re.compile(r'@(artifacts|work)/([^\"\\s]+)')",
                 "def _subst(text):",
                 "    if not isinstance(text, str):",
                 "        return text",
                 "    def repl(m):",
                 "        base = ARTIFACTS if m.group(1) == 'artifacts' else WORK",
                 "        return str(base / m.group(2))",
                 "    return _PH.sub(repl, text)",
                 "",
                 "def _expand_globs(argv, slices=None):",
                 "    slices = slices or {}",
                 "    out = []",
                 "    for a in argv:",
                 "        if a in slices:",
                 "            start, count = slices[a]",
                 "            hits = sorted(glob.glob(a))",
                 "            out.extend(hits[start:start + count] if hits else [a])",
                 "        elif any(ch in a for ch in '*?['):",
                 "            hits = sorted(glob.glob(a))",
                 "            out.extend(hits or [a])",
                 "        else:",
                 "            out.append(a)",
                 "    return out", ""]
        # compact JSON: outer stage/list indentation, one command dict per line
        json_lines = ["["]
        json_lines.append(f'  [{json.dumps(title, ensure_ascii=False)}, [')
        for i, c in enumerate(clean):
            comma = "," if i < len(clean) - 1 else ""
            json_lines.append("    " + json.dumps(c, ensure_ascii=False,
                                                    separators=(",", ":")) + comma)
        json_lines.append("  ]]")
        json_lines.append("]")
        payload = "\n".join(json_lines)
        q3 = chr(34) * 3
        if q3 not in payload:
            stages_block = "STAGES = json.loads(" + q3 + payload + q3 + ")"
        else:
            stages_block = "STAGES = json.loads(" + repr(payload) + ")"
        head += [stages_block, ""]
        body = [
            "def main() -> int:",
            "    for stage_title, commands in STAGES:",
            "        print(f'=== {stage_title} ({len(commands)} commands) ===', flush=True)",
            "        for i, c in enumerate(commands, 1):",
            "            argv = [_subst(a) for a in (c['argv'])]",
            "            argv = _expand_globs(argv, c.get('glob_slices')) if c.get('expand_globs') else argv",
            "            if not argv:",
            "                continue",
            "            env = os.environ.copy()",
            "            env.update(c.get('env') or {})",
            "            stdin = _subst(c.get('stdin'))",
            "            cwd = _subst(c.get('cwd'))",
            "            if cwd:",
            "                os.makedirs(cwd, exist_ok=True)",
            "            print(f'[{i}/{len(commands)}] {argv}', flush=True)",
            "            proc = subprocess.run(",
            "                argv, cwd=cwd, env=env,",
            "                input=stdin.encode('utf-8') if stdin is not None else None,",
            "            )",
            "            expected = c.get('exit_code')",
            "            if expected is not None and proc.returncode != expected:",
            "                print(f'command failed: exit {proc.returncode} (recorded exit {expected})',",
            "                      file=sys.stderr)",
            "                return proc.returncode or 1",
            "    return 0",
            "",
            'if __name__ == "__main__":',
            "    raise SystemExit(main())",
            "",
        ]
        return "\n".join(head + body)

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
        for pattern in ("[0-9][0-9][0-9]_*.py", "[0-9][0-9]_*.py"):
            for old in scripts_dir.glob(pattern):
                try:
                    old.unlink()
                except OSError:
                    pass
        stages: list[dict[str, Any]] = []
        for rec in self.records:
            tool = rec.get("tool")
            if tool not in _KEY_TOOLS:
                continue
            cmds = [c for c in (rec.get("commands") or [])
                    if c.get("argv") and not _is_probe_command(c)]
            if not cmds:
                continue
            for stage, label, section_cmds, optional in self._stage_sections(cmds, tool):
                stages.append({
                    "tool": tool,
                    "stage": stage,
                    "label": label,
                    "optional": optional,
                    "steps": [int(rec["step"])],
                    "commands": list(section_cmds),
                })
        names: list[str] = []
        verify_names: list[str] = []
        index_lines = [f"# {self._t('scripts')}", "",
                       "| Script | Stage | Tool | Recorded steps | Commands |",
                       "|---|---|---|---|---|"]
        for i, item in enumerate(stages, 1):
            stage = item["stage"]
            name = f"{i:03d}_{stage}.py"
            names.append(name)
            if item["optional"]:
                verify_names.append(name)
            path = scripts_dir / name
            tmp = path.with_suffix(".py.tmp")
            tmp.write_text(self._render_stage_script(
                item["tool"], item["steps"], stage, item["label"],
                item["optional"], item["commands"], i), encoding="utf-8")
            try:
                os.chmod(tmp, 0o755)
            except OSError:
                pass
            os.replace(tmp, path)
            index_lines.append(
                f"| `{name}` | {stage} | {item['tool']} | "
                f"{self._compact_steps(item['steps'])} | {len(item['commands'])} |")
        if not stages:
            index_lines.append("| — | — | — | — | — |")
            index_lines.append("")
            index_lines.append("(No key processing commands recorded yet.)")
        elif verify_names:
            index_lines.append("")
            index_lines.append(self._t("verify_note"))
        readme = scripts_dir / "README.md"
        readme.write_text("\n".join(index_lines) + "\n", encoding="utf-8")

        runner = [
            "#!/usr/bin/env python3",
            '"""Run the stage scripts in order (generated by psrmcp)."""',
            "",
            "from __future__ import annotations",
            "import argparse",
            "import subprocess",
            "import sys",
            "from pathlib import Path",
            "",
            f"SCRIPTS = {names!r}",
            f"VERIFY = {verify_names!r}",
            "HERE = Path(__file__).resolve().parent",
            "",
            "def main() -> int:",
            "    parser = argparse.ArgumentParser(description=__doc__)",
            "    parser.add_argument('--skip-verify', action='store_true',",
            "                        help='skip optional metadata-verification stages')",
            "    args = parser.parse_args()",
            "    skip = set(VERIFY) if args.skip_verify else set()",
            "    failed: list[tuple[str, int]] = []",
            "    for name in SCRIPTS:",
            "        if name in skip:",
            "            print(f'=== {name} (skipped by --skip-verify) ===', flush=True)",
            "            continue",
            "        print(f'=== {name} ===', flush=True)",
            "        rc = subprocess.run([sys.executable, str(HERE / name)]).returncode",
            "        if rc != 0:",
            "            failed.append((name, rc))",
            "            break",
            "    if failed:",
            "        for name, rc in failed:",
            "            print(f'FAILED: {name} (exit {rc})', file=sys.stderr)",
            "        return 1",
            "    print('all stage scripts completed')",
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

    def _write_structure(self, tree: list[str]) -> None:
        lines = [f"# {self._t('structure')}", ""]
        lines += ["## " + self._t("layout"), "", _code_block("text", "\n".join([
            f"{self.root.name}/",
            "├── summary.md          # 全部步骤、最终总结与复现命令 / full report",
            "├── structure.md        # 本文件：数据结构与产物树 / this structure",
            "├── process.jsonl       # 每步机器可读记录 / machine-readable steps",
            "├── reproduction.sh     # 可执行复现脚本 / executable reproduction script",
            "├── scripts/            # 语义阶段脚本 merge/scan/clean/transform/compare/verify + run_flow.py",
            "├── steps/              # 每步说明 markdown / per-step markdown",
            "│   └── NN_<tool>.md",
            "├── artifacts/          # 产物软链接 + index.md / artifact symlinks + index",
            "└── work/               # 运行临时目录软链接（脚本使用） / work temp symlinks",
        ]))]
        lines += ["", "## " + self._t("artifact_tree"), "", _code_block("text", "\n".join(tree))]
        arts = self._all_artifacts()
        if arts:
            lines += ["", "## " + self._t("files_list"), "",
                      f"| {self._t('filename')} | {self._t('kind')} | {self._t('format')} | "
                      f"{self._t('size')} |", "|---|---|---|---|"]
            for a in arts:
                link = self._artifact_link_name(a)
                lines.append(f"| `artifacts/{link}` | {a.get('kind')} | "
                             f"{a.get('format')} | {_human_size(a.get('size_bytes'))} |")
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
        aliases, _paths = self._artifact_aliases()
        if aid in aliases:
            return aliases[aid]
        filename = str(art.get("filename") or aid).replace("/", "_")
        return filename

    def _write_artifact_links(self) -> None:
        arts = self._all_artifacts()
        index_lines = [f"# {self._t('artifacts')}", "",
                       f"| {self._t('filename')} | {self._t('kind')} | {self._t('format')} | "
                       f"{self._t('size')} |", "|---|---|---|---|"]
        aliases, _paths = self._artifact_aliases()
        for a in arts:
            link_name = aliases.get(str(a.get("artifact_id") or "")) or self._artifact_link_name(a)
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
            index_lines.append(f"| `artifacts/{link_name}` | {a.get('kind')} | "
                               f"{a.get('format')} | {_human_size(a.get('size_bytes'))} |")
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
                lines += self._render_step(rec, params_limit=600, include_commands=False)
            lines += [f"## {self._t('final_summary')}", ""]
            aliases, paths = self._artifact_aliases()
            last = self.records[-1]
            last_summary = self._humanize_text(last.get("summary") or "", aliases, paths)
            lines.append(f"- **{self._t('last_step')}**: `{last['tool']}` — "
                         f"{self._status_text(last)} — "
                         f"{(last_summary.splitlines()[0][:200] if last_summary else '—')}")
            arts = self._all_artifacts()
            if arts:
                lines += ["", f"### {self._t('all_artifacts')}", "",
                          f"| {self._t('filename')} | {self._t('kind')} | {self._t('format')} | "
                          f"{self._t('size')} |", "|---|---|---|---|"]
                for a in arts:
                    link = aliases.get(str(a.get("artifact_id") or "")) or self._artifact_link_name(a)
                    lines.append(f"| `artifacts/{link}` | "
                                 f"{a.get('kind')} | {a.get('format')} | "
                                 f"{_human_size(a.get('size_bytes'))} |")
            errors = [r for r in self.records if r.get("status") == "error"]
            if errors:
                lines += ["", f"### {self._t('errors')}", ""]
                for r in errors:
                    err = r.get("error") or {}
                    msg = self._humanize_text(str(err.get("message", "")), aliases, paths)
                    lines.append(f"- {self._t('step', n=r['step'])} `{r['tool']}`: "
                                 f"`{err.get('code', 'ERROR')}` {msg}")
            lines.append("")
            lines += [f"## {self._t('repro_all')}", ""]
            # concise reproduction instructions: stage scripts (full raw commands
            # stay in reproduction.sh) instead of dumping hundreds of long lines
            if (self.root / "scripts" / "run_flow.py").is_file():
                lines += ["```bash",
                          f"cd {shlex.quote(str(self.root))}",
                          "python scripts/run_flow.py --skip-verify   # optional checks omitted",
                          "python scripts/run_flow.py                  # include verify stages",
                          "```", "",
                          f"_{self._t('repro_scripts_note')}_"]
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
            self._write_work_links()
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
