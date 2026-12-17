"""Small-model profile: same tools and arguments as the standard profile,
plus one-call plan execution (run_plan) and short instructions.

The standard profile (default) stays unchanged for top models; the small
profile keeps full capability while making the main line easier to follow.
"""

from __future__ import annotations

import pytest

from psrmcp._context import build_context
from psrmcp.config import load_config
from psrmcp.errors import ErrorCode
from psrmcp.server import build_registry, create_server


def _cfg(tmp_path, profile="small"):
    cfg = load_config(None)
    cfg.server.workspace = tmp_path / "ws"
    cfg.server.process_dir = ""
    cfg.server.model_profile = profile
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg.data.read_roots = [tmp_path / "data"]
    return cfg


def test_model_profile_parsed_and_validated(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[server]\nmodel_profile = "small"\n')
    assert load_config(p).server.model_profile == "small"
    p.write_text('[server]\nmodel_profile = "tiny"\n')
    with pytest.raises(Exception) as ei:
        load_config(p)
    assert "model_profile" in str(ei.value)


def test_small_profile_keeps_every_tool_and_argument(tmp_path):
    """Capability parity: the small profile must not hide tools or arguments.
    (An earlier design hid archive_merge/archive_transform/... which left
    merge / tscrunch / convert / split requests with a wrong or empty plan.)
    It only ADDS run_plan and uses shorter instructions."""
    std = {t.name: t for t in build_registry(build_context(_cfg(tmp_path, "standard"))).mcp_tools()}
    small = {t.name: t for t in build_registry(build_context(_cfg(tmp_path, "small"))).mcp_tools()}
    assert set(small) == set(std) | {"run_plan"}
    for name, tool in std.items():
        assert small[name].input_schema == tool.input_schema, name
        assert small[name].description == tool.description, name


def test_standard_profile_keeps_all_tools(tmp_path):
    ctx = build_context(_cfg(tmp_path, profile="standard"))
    reg = build_registry(ctx)
    names = {t.name for t in reg.mcp_tools()}
    assert len(names) == 45
    assert "workflow_run" in names and "rfi_clean" in names
    assert "run_plan" not in names


async def test_run_plan_executes_stored_plan(tmp_path):
    ctx = build_context(_cfg(tmp_path, "small"))
    registry = build_registry(ctx)
    ctx.plans["plan_test123"] = {
        "steps": [{"id": "env", "tool": "pulsar_environment", "args": {}}],
        "goal": "reduce", "input": "x",
    }
    out = await registry.dispatch("run_plan", {"plan_id": "plan_test123",
                                                "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert body["steps"][0]["tool"] == "pulsar_environment"

    bad = await registry.dispatch("run_plan", {"plan_id": "plan_nope123",
                                                "execution_mode": "sync"})
    assert bad.is_error is True
    assert bad.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


def test_small_profile_instructions_are_short_and_actionable(tmp_path):
    from psrmcp.server import INSTRUCTIONS_MAX_CHARS

    cfg = _cfg(tmp_path, "small")
    instr = create_server(cfg).instructions or ""
    assert len(instr) <= INSTRUCTIONS_MAX_CHARS
    for needle in ("plan_processing", "plan_text", "run_plan", "quality_check", "job_get"):
        assert needle in instr, needle
    assert "workflow_run" not in instr


async def test_small_profile_plan_text_points_to_run_plan(tmp_path):
    ctx = build_context(_cfg(tmp_path, "small"))
    reg = build_registry(ctx)
    (tmp_path / "data" / "J0437-4715.dada").write_bytes(b"raw")
    out = await reg.dispatch("plan_processing", {
        "goal": "auto", "input": "J0437-4715.dada", "request": "消干扰"})
    body = out.structured_content
    assert body["plan_id"]
    assert f"run_plan(plan_id={body['plan_id']})" in body["plan_text"]
    assert body["plan_id"] in out.content[0].text
