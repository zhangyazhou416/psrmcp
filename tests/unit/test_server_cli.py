"""CLI: --init-config writes a loadable template; server module wiring builds."""

from __future__ import annotations

import subprocess
import sys


def test_init_config_writes_loadable_template(tmp_path):
    target = tmp_path / "sub" / "config.toml"
    rc = subprocess.run(
        [sys.executable, "-m", "psrmcp.server", "--init-config", str(target)],
        capture_output=True, text=True, timeout=60,
    )
    assert rc.returncode == 0, rc.stderr
    assert target.exists() and "[backends]" in target.read_text(encoding="utf-8")

    from psrmcp.config import load_config

    cfg = load_config(target)  # template must load without E_CONFIG
    assert cfg.server.workspace is not None
    assert cfg.server.language == "auto"

    # Refuse to overwrite an existing file.
    rc2 = subprocess.run(
        [sys.executable, "-m", "psrmcp.server", "--init-config", str(target)],
        capture_output=True, text=True, timeout=60,
    )
    assert rc2.returncode == 1


def test_build_registry_yields_all(tmp_path):
    from pathlib import Path

    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.server import build_registry, create_server

    cfg = load_config(None)
    cfg.server.workspace = tmp_path / "ws"
    ctx = build_context(cfg)
    reg = build_registry(ctx)
    assert len(reg.names()) == 45

    server = create_server(cfg)
    assert server.pulsar_registry is not None
    assert server.pulsar_ctx is ctx or server.pulsar_ctx.cfg.server.workspace == cfg.server.workspace


def test_instructions_put_simple_fast_path_first(tmp_path):
    """Server instructions must steer simple fold requests to a single
    dedisperse call and forbid source-code exploration."""
    from psrmcp.config import load_config
    from psrmcp.server import create_server

    cfg = load_config(None)
    cfg.server.workspace = tmp_path / "ws"
    instr = create_server(cfg).instructions or ""
    assert "SIMPLE REQUESTS" in instr
    assert "dedisperse ONCE" in instr
    assert "NEVER read or analyze source code" in instr
    assert "PLAN-FIRST" in instr
    assert "confirm or modify the plan" in instr
    assert "WAIT for confirmation" in instr
    assert "STEP-BY-STEP VISIBILITY" in instr
    assert "process_dir" in instr
    assert "PARALLEL EXECUTION" in instr
    assert "parallel=true" in instr
    assert "scripts/" in instr
    assert "VISIBLE EXECUTION" in instr
    # and the dedisperse tool description carries the same one-call hint
    from psrmcp._context import build_context
    from psrmcp.server import build_registry

    reg = build_registry(build_context(cfg))
    tool = {t.name: t for t in reg.mcp_tools()}["dedisperse"]
    assert "call this tool ONCE" in tool.description
    assert "nchan=1024" in tool.description


def test_quality_first_rfi_guidance_everywhere(tmp_path):
    """Natural-language RFI cleaning requests must steer the model to the
    quality-first workflow: keep the time axis, rfi_scan -> rfi_clean, use
    rfi_zap only as a supplement; never tscrunch before cleaning."""
    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.prompts import get_prompt
    from psrmcp.resources import _DOCS
    from psrmcp.server import build_registry, create_server

    cfg = load_config(None)
    cfg.server.workspace = tmp_path / "ws"
    instr = create_server(cfg).instructions or ""
    assert "RFI QUALITY-FIRST DEFAULT" in instr
    assert "never tscrunch" in instr.lower()
    assert "zero_channels=scan.suggested_mask.channels" in instr
    assert "rfi_clean" in instr and "rfi_zap" in instr
    assert "FUZZY / VAGUE USER WORDING" in instr
    assert "goal='auto'" in instr and "request=" in instr
    assert "multi_subband" in instr or "multi-subband" in instr

    for key in ("rfi", "handbook", "workflows", "reduction"):
        text = _DOCS[key]
        assert "rfi_clean" in text, key
        assert "tscrunch" in text.lower(), key
    assert "Recommended default (quality-first" in _DOCS["rfi"]
    assert "Quality-first RFI default" in _DOCS["handbook"]

    for name, args in (
        ("reduce_observation", {"archive": "obs.ar"}),
        ("diagnose_rfi", {"archive": "obs.ar"}),
        ("expert_workflow", {"goal": "rfi_clean", "input": "obs.ar"}),
    ):
        text = get_prompt(name, args)[0].content.text
        assert "rfi_clean" in text, name
        assert "tscrunch" in text.lower(), name

    reg = build_registry(build_context(cfg))
    tools = {t.name: t for t in reg.mcp_tools()}
    assert "Recommended primary RFI cleaning step" in tools["rfi_clean"].description
    assert "First step of the recommended quality-first RFI workflow" in tools["rfi_scan"].description
    assert "Do NOT tscrunch" in tools["archive_transform"].description
    assert "quality-first" in tools["plan_processing"].description
