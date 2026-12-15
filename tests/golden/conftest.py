"""Golden workflow fixtures: fixed data + expected constraints.

The offline golden scenario runs in the normal test suite. Real-stack golden
scenarios run only when PSRMCP_GOLDEN_ARCHIVE points to a folded archive (and
PSRMCP_GOLDEN_PAR to a .par for the timing scenarios); the process must have
the pulsar stack on PATH (e.g. `source scripts/dev_env.sh`).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

_ORIG_PATH = os.environ.get("PATH", "")


@pytest.fixture
def real_stack(_no_real_backends, monkeypatch):
    """Restore the developer's PATH after the root conftest stripped it."""
    monkeypatch.setenv("PATH", _ORIG_PATH)
    missing = [tool for tool in ("vap", "psrstat", "pam", "pat") if shutil.which(tool) is None]
    if missing:
        pytest.skip(f"pulsar stack not on PATH (missing {missing}); run: source scripts/dev_env.sh")
    return _ORIG_PATH


@pytest.fixture
def golden_ctx(real_stack, tmp_path):
    archive_env = os.environ.get("PSRMCP_GOLDEN_ARCHIVE")
    if not archive_env:
        pytest.skip("set PSRMCP_GOLDEN_ARCHIVE=<folded archive path> to run the golden workflows")
    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.server import build_registry

    archive_path = Path(archive_env).expanduser()
    if not archive_path.is_file():
        pytest.skip(f"PSRMCP_GOLDEN_ARCHIVE does not exist: {archive_path}")
    par_path: Path | None = None
    par_env = os.environ.get("PSRMCP_GOLDEN_PAR")
    if par_env:
        par_path = Path(par_env).expanduser()
        if not par_path.is_file():
            pytest.skip(f"PSRMCP_GOLDEN_PAR does not exist: {par_path}")

    roots = {str(archive_path.parent)}
    if par_path is not None:
        roots.add(str(par_path.parent))

    config_file = os.environ.get("PSRMCP_CONFIG")
    cfg_path = Path(config_file).expanduser() if config_file else Path.home() / ".psrmcp.toml"
    if cfg_path.is_file():
        cfg = load_config(cfg_path)
        existing = {str(Path(str(r)).expanduser()) for r in cfg.data.read_roots}
        for root in sorted(roots):
            if root not in existing:
                cfg.data.read_roots.append(Path(root))
    else:
        toml = tmp_path / "golden.toml"
        roots_toml = ", ".join(f'"{root}"' for root in sorted(roots))
        toml.write_text(
            f'[data]\nread_roots = [{roots_toml}]\nallow_absolute_paths = false\n',
            encoding="utf-8",
        )
        cfg = load_config(toml)

    cfg.server.workspace = tmp_path / "ws"
    cfg.server.workspace.mkdir(parents=True, exist_ok=True)
    cfg.server.process_dir = str(tmp_path / "processed")
    ctx = build_context(cfg)
    ctx.backends._cache = {}
    registry = build_registry(ctx)
    return SimpleNamespace(
        ctx=ctx,
        registry=registry,
        archive=archive_path.name,
        archive_path=archive_path,
        par=par_path.name if par_path is not None else None,
        par_path=par_path,
    )
