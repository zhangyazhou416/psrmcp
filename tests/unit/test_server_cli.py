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


def test_instructions_are_routing_only_and_short(tmp_path):
    """Server instructions carry ROUTING only and stay under 2k characters:
    clients truncate long instructions (Claude Code was observed to deliver
    only a prefix), so behaviour that must hold is enforced by the tools."""
    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.server import INSTRUCTIONS_MAX_CHARS, build_registry, create_server

    cfg = load_config(None)
    cfg.server.workspace = tmp_path / "ws"
    instr = create_server(cfg).instructions or ""
    assert len(instr) <= INSTRUCTIONS_MAX_CHARS
    for needle in (
        "SIMPLE REQUESTS", "dedisperse ONCE",
        "NEVER read or analyze source code",
        "PLAN-FIRST", "confirm or modify the plan", "WAIT for confirmation",
        "call plan_processing ONCE", "do NOT call data_find/archive_inspect",
        "plan_text", "plan_id", "pulsar://docs/handbook",
    ):
        assert needle in instr, needle
    # the dedisperse tool description carries the same one-call hint
    tool = {t.name: t for t in build_registry(build_context(cfg)).mcp_tools()}["dedisperse"]
    assert "call this tool ONCE" in tool.description
    assert "nchan=1024" in tool.description


def test_every_instruction_variant_fits_the_client_limit(tmp_path):
    from psrmcp.config import load_config
    from psrmcp.server import INSTRUCTIONS_MAX_CHARS, _build_instructions

    cfg = load_config(None)
    for profile in ("standard", "small"):
        cfg.server.model_profile = profile
        text = _build_instructions(cfg)
        assert text and len(text) <= INSTRUCTIONS_MAX_CHARS, profile


def test_quality_first_rfi_guidance_lives_in_tools_and_docs(tmp_path):
    """The quality-first RFI rule (keep the time axis, rfi_scan -> rfi_clean,
    never tscrunch before cleaning) is carried by the tools and the on-demand
    docs, with a one-line pointer in the short server instructions."""
    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.prompts import get_prompt
    from psrmcp.resources import _DOCS
    from psrmcp.server import INSTRUCTIONS_MAX_CHARS, build_registry, create_server

    cfg = load_config(None)
    cfg.server.workspace = tmp_path / "ws"
    instr = create_server(cfg).instructions or ""
    assert len(instr) <= INSTRUCTIONS_MAX_CHARS
    assert "RFI QUALITY-FIRST DEFAULT" in instr
    assert "never tscrunch" in instr.lower()
    assert "zero_channels=scan.suggested_mask.channels" in instr
    assert "rfi_clean" in instr

    for key in ("rfi", "handbook", "workflows", "reduction"):
        text = _DOCS[key]
        assert "rfi_clean" in text, key
        assert "tscrunch" in text.lower(), key
    assert "Recommended default (quality-first" in _DOCS["rfi"]
    assert "Quality-first RFI default" in _DOCS["handbook"]

    # prompts are short task starters that delegate to the tools/planner; the
    # rules themselves live in the tools and docs, not in a second copy here
    from psrmcp.prompts import _DEFS

    for name, args in (
        ("reduce_observation", {"archive": "obs.ar"}),
        ("diagnose_rfi", {"archive": "obs.ar"}),
        ("expert_workflow", {"goal": "rfi_clean", "input": "obs.ar"}),
    ):
        text = get_prompt(name, args)[0].content.text
        assert len(text) < 450, name
        assert "plan_processing" in text, name
        assert "tscrunch" not in text.lower(), name
    assert all(len(d.template) < 450 for d in _DEFS.values())
    assert all("tscrunch" not in d.template.lower() for d in _DEFS.values())

    reg = build_registry(build_context(cfg))
    tools = {t.name: t for t in reg.mcp_tools()}
    assert "Recommended primary RFI cleaning step" in tools["rfi_clean"].description
    assert "First step of the recommended quality-first RFI workflow" in tools["rfi_scan"].description
    assert "Do NOT tscrunch" in tools["archive_transform"].description
    assert "quality-first" in tools["plan_processing"].description
