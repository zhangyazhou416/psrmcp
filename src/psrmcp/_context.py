"""AppContext assembly: wire execution kernel pieces together (server.py helper)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .adapters.base import BackendManager
from .config import Config
from .execution.jobs import JobManager
from .execution.runner import ProcessRunner
from .execution.tasks import TasksCapability
from .execution.workspace import ArtifactStore, Workspace
from .paths import PathResolver
from .process_log import ProcessJournal
from .tools._common import AppContext


def _launch_cwd() -> Path:
    """Directory where the user launched Claude/the agent.

    MCP configs often run `uv --directory <repo> run psrmcp`, which changes the
    server process cwd to the repo while preserving the shell PWD environment
    variable. Prefer PWD / CLAUDE_PROJECT_DIR when they point to existing
    directories, otherwise fall back to the process cwd."""
    for key in ("PWD", "CLAUDE_PROJECT_DIR"):
        value = os.environ.get(key)
        if value:
            p = Path(value).expanduser()
            if p.is_absolute() and p.is_dir():
                return p
    return Path.cwd()


def build_context(cfg: Config) -> AppContext:
    ws = Workspace(cfg.server.workspace.expanduser())
    runner = ProcessRunner(
        default_timeout_s=60.0,
        max_threads=cfg.limits.max_threads,
        max_output_bytes=int(cfg.limits.max_input_gb * (1 << 30)),
        audit_log=ws.logs_dir / "audit.jsonl",
    )
    store = ArtifactStore(ws, max_output_bytes=int(cfg.limits.max_output_gb * (1 << 30)))
    jobs = JobManager(
        ws.sessions / "jobs.sqlite3",
        max_concurrent=cfg.server.max_concurrent_jobs,
        job_timeout_s=cfg.server.job_timeout_s,
    )
    def _recent_artifacts(n: int) -> list[str]:
        refs, _ = store.list(limit=n)
        return [f"{r.artifact_id} ({(str(r.path) if r.path else '').rsplit('/', 1)[-1]})"
                for r in refs]

    resolver = PathResolver(cfg, artifact_lookup=store.lookup_id,
                            artifact_suggest=_recent_artifacts)
    backends = BackendManager(cfg, runner, python_exe=sys.executable)
    raw_process_dir = cfg.server.process_dir
    process_log = None
    if raw_process_dir and str(raw_process_dir).strip():
        pdir = Path(str(raw_process_dir)).expanduser()
        relative = not pdir.is_absolute()
        if relative:
            # relative to the directory where Claude/the server was launched
            pdir = (_launch_cwd() / pdir).resolve()
        unique = relative and bool(getattr(cfg.server, "process_dir_unique", True))
        process_log = ProcessJournal(
            str(pdir),
            workspace_root=ws.root,
            session_id=ws.session_id,
            data_roots=list(cfg.data.read_roots),
            language_setting=cfg.server.language,
            store=store,
            resolver=resolver,
            unique=unique,
        )
    return AppContext(
        cfg=cfg,
        runner=runner,
        ws=ws,
        store=store,
        jobs=jobs,
        resolver=resolver,
        backends=backends,
        tasks=TasksCapability(),
        python_exe=sys.executable,
        audit_log=ws.logs_dir / "audit.jsonl",
        process_log=process_log,
    )
