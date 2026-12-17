"""Call-efficiency features: fewer round-trips and fewer wrong turns.

- plan_processing returns a plan_id; workflow_run(plan_id=...) runs it
  without the client re-typing the step list
- actionable errors: did-you-mean for tools/arguments, all validation errors
  at once with allowed values, file-name suggestions for missing paths
- intent matching honours negation and compound requests
- the per-response processing-flow echo is capped
"""

from __future__ import annotations

from pathlib import Path

import pytest

from psrmcp import flow
from psrmcp.errors import ErrorCode
from psrmcp.intent import match_request
from psrmcp.models.common import BackendInfo


def _fake_backends(ctx) -> None:
    async def fake(name: str, *, refresh: bool = False) -> BackendInfo:
        return BackendInfo(available=True, version="test", capabilities=[name])

    ctx.backends.get = fake
    ctx.backends.require = fake
    # tool path lookup: <binary> -> /fake/<binary> (no real PSRCHIVE needed)
    ctx.backends.resolve_psrchive_tool = lambda name: f"/fake/{name}"


class _Runner:
    """Minimal scripted runner: binary basename -> (exit, stdout, stderr)."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.history = []

    async def run(self, argv, **kwargs):
        from psrmcp.execution.runner import CommandRecord, RunResult

        self.calls.append(list(argv))
        code, out, err = self.responses.get(Path(argv[0]).name, (0, "", ""))
        self.history.append(CommandRecord(argv=list(argv), cwd=None, exit_code=code,
                                          duration_s=0.01))
        return RunResult(argv=list(argv), exit_code=code, stdout=out.encode(),
                         stderr=err.encode(), duration_s=0.01, timed_out=False)


# ------------------------------------------------------------ plan_id handoff

async def test_plan_id_runs_stored_plan(ctx, registry, tmp_path):
    data = tmp_path / "data"
    (data / "J0437-4715.dada").write_bytes(b"raw")
    out = await registry.dispatch("plan_processing", {
        "goal": "fold", "input": "J0437-4715.dada"})
    assert out.is_error is False, out.structured_content
    plan_id = out.structured_content["plan_id"]
    assert plan_id and plan_id.startswith("plan_")
    assert plan_id in out.content[0].text
    assert ctx.plans[plan_id]["steps"][0]["tool"] == "dedisperse"

    calls = []

    async def fake_dispatch(name, arguments, **kw):  # noqa: ANN001
        calls.append((name, arguments))
        return await orig(name, arguments, **kw)

    orig = registry.dispatch
    registry.dispatch = fake_dispatch  # type: ignore[assignment]
    try:
        run = await orig("workflow_run", {"plan_id": plan_id, "execution_mode": "sync"})
    finally:
        registry.dispatch = orig  # type: ignore[assignment]
    body = run.structured_content
    # the stored plan was expanded: the fold step ran (it fails offline, but
    # it is the plan's step, not a validation error about missing steps)
    assert body["steps"][0]["id"] == "fold"
    assert body["steps"][0]["tool"] == "dedisperse"
    assert any(name == "dedisperse" for name, _ in calls)


async def test_plan_id_unknown_and_exclusive(ctx, registry):
    out = await registry.dispatch("workflow_run", {"plan_id": "plan_doesnotexist",
                                                   "execution_mode": "sync"})
    assert out.is_error is True
    assert "plan_id" in out.structured_content["error"]["message"]

    out = await registry.dispatch("workflow_run", {
        "plan_id": "plan_x1",
        "steps": [{"tool": "pulsar_environment"}]})
    assert out.is_error is True
    assert "either steps or plan_id" in out.structured_content["error"]["message"]

    out = await registry.dispatch("workflow_run", {})
    assert out.is_error is True


async def test_empty_plan_has_no_plan_id(ctx, registry, tmp_path):
    data = tmp_path / "data"
    (data / "x.dada").write_bytes(b"raw")
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "x.dada", "request": "随便看看"})
    assert out.structured_content["steps"] == []
    assert out.structured_content.get("plan_id") is None


# --------------------------------------------------------- actionable errors

async def test_unknown_tool_suggests_close_names(registry):
    out = await registry.dispatch("rfi_cleen", {})
    assert out.is_error is True
    err = out.structured_content["error"]
    assert "rfi_clean" in (err.get("hint") or "")
    assert "rfi_clean" in err["details"]["suggestions"]


async def test_validation_reports_all_errors_with_suggestions(registry):
    out = await registry.dispatch("rfi_scan", {
        "archiv": "obs.ar", "method": "nope", "threshold_sigma": 99})
    assert out.is_error is True
    err = out.structured_content["error"]
    msg = err["message"]
    # every problem in one response, not just the first
    assert "archiv" in msg and "method" in msg and "threshold_sigma" in msg
    assert "did you mean archive" in msg
    assert "psrchive_median" in msg  # allowed enum values listed
    assert "valid arguments" in (err.get("hint") or "")
    fields = {e["field"] for e in err["details"]["errors"]}
    assert {"archiv", "method", "threshold_sigma"} <= fields


async def test_missing_file_suggests_existing_path(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    sub = tmp_path / "data" / "J0332+5434" / "4532"
    sub.mkdir(parents=True)
    (sub / "obs1.ar").write_bytes(b"fake")
    out = await registry.dispatch("archive_inspect", {"archive": "obs1.ar"})
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.NOT_FOUND.value
    assert "J0332+5434/4532/obs1.ar" in (err.get("hint") or "")


def test_unknown_artifact_lists_recent(tmp_path):
    from psrmcp.config import load_config
    from psrmcp.paths import PathResolver

    data = tmp_path / "data"
    data.mkdir()
    cfgp = tmp_path / "cfg.toml"
    cfgp.write_text(f'[server]\nworkspace = "{tmp_path / "ws"}"\n'
                    f'[data]\nread_roots = ["{data}"]\n')
    r = PathResolver(load_config(cfgp), artifact_lookup=lambda _aid: None,
                     artifact_suggest=lambda n: ["art_abc123 (a.tim)"])
    import pytest

    with pytest.raises(Exception) as ei:
        r.resolve("art_missing0001", what="archive")
    assert "art_abc123 (a.tim)" in (ei.value.hint or "")


# ----------------------------------------------------------- smarter intent

def test_negated_rfi_is_not_cleaning():
    for text in ("合并所有子带，不要消干扰", "只折叠，不需要去除干扰",
                 "merge the subbands, no RFI cleaning", "fold it, don't remove RFI"):
        m = match_request(text)
        assert m["features"]["rfi_clean"] is False, text
        assert m["matched_goal"] != "rfi_clean", text
        assert m["negated_rfi"] is True, text
        assert "rfi_clean" not in " ".join(m["recommended_tools"]), text
    # plain positive request unaffected
    assert match_request("消干扰")["negated_rfi"] is False


def test_compound_rfi_then_timing():
    m = match_request("先消干扰，然后做计时分析")
    assert m["matched_goal"] == "timing"
    assert m["features"]["rfi_clean"] is True
    assert "rfi_clean" in m["secondary_goals"]
    assert m["recommended_tools"][:2] == ["rfi_scan", "rfi_clean"]


async def test_compound_plan_prepends_rfi_before_timing(ctx, registry, tmp_path):
    data = tmp_path / "data"
    (data / "J0437-4715.dada").write_bytes(b"raw")
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0437-4715.dada",
        "request": "先消干扰，然后做计时分析"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["goal"] == "timing"
    ids = [s["id"] for s in body["steps"]]
    assert ids[:4] == ["par", "fold", "scan", "clean"]
    std = next(s for s in body["steps"] if s["id"] == "standard")
    assert std["args"]["archive"] == "${clean.artifact.artifact_id}"
    toa = next(s for s in body["steps"] if s["id"] == "toa")
    assert toa["args"]["archive"] == "${clean.artifact.artifact_id}"


async def test_plain_timing_plan_has_no_rfi_steps(ctx, registry, tmp_path):
    data = tmp_path / "data"
    (data / "J0437-4715.dada").write_bytes(b"raw")
    out = await registry.dispatch("plan_processing", {
        "goal": "timing", "input": "J0437-4715.dada"})
    ids = [s["id"] for s in out.structured_content["steps"]]
    assert "scan" not in ids and "clean" not in ids


# ------------------------------------------------------ bounded flow echo

def test_steps_diagram_caps_visible_steps():
    records = [{"tool": f"t{i}", "ok": True, "summary": f"s{i}", "params": ""}
               for i in range(20)]
    text = flow.steps_diagram(records, lang="en")
    assert "20 steps" in text
    assert "t19" in text and "t12" in text
    assert "t11" not in text and "t0 " not in text
    assert "12 earlier step(s) omitted" in text
    # short sessions are shown in full with no omission note
    short = flow.steps_diagram(records[:3], lang="en")
    assert "omitted" not in short and "t0" in short


def test_server_instructions_are_compact_and_routed(tmp_path):
    """The instructions stay a short routing table (details live in
    pulsar://docs/*) and point to the plan_id handoff."""
    from psrmcp.config import load_config
    from psrmcp.server import create_server

    cfg = load_config(None)
    cfg.server.workspace = tmp_path / "ws"
    instr = create_server(cfg).instructions or ""
    assert len(instr) < 9000
    assert "QUICK ROUTING" in instr
    assert "plan_id" in instr
    assert "pulsar://docs/handbook" in instr


async def test_plan_processing_returns_ready_to_present_plan_text(ctx, registry, tmp_path):
    data = tmp_path / "data"
    (data / "J0437-4715.dada").write_bytes(b"raw")
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0437-4715.dada", "request": "消干扰"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    text = body["plan_text"]
    assert text and body["plan_id"] in text
    assert "rfi_scan" in text and "rfi_clean" in text
    assert "1." in text and "确认" in text
    # the tool's text content is the same ready-to-present plan
    assert out.content[0].text.startswith(text.splitlines()[0])


async def test_plan_text_for_ambiguous_request_asks_clarification(ctx, registry, tmp_path):
    data = tmp_path / "data"
    (data / "x.dada").write_bytes(b"raw")
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "x.dada", "request": "随便看看"})
    body = out.structured_content
    assert body["steps"] == []
    assert body["plan_text"] and "补充说明" in body["plan_text"]


def test_instructions_fast_plan_path(tmp_path):
    from psrmcp.config import load_config
    from psrmcp.server import create_server

    cfg = load_config(None)
    cfg.server.workspace = tmp_path / "ws"
    instr = create_server(cfg).instructions or ""
    assert "plan_text" in instr
    assert "call plan_processing ONCE" in instr
    assert "do NOT call data_find/archive_inspect" in instr


async def test_inspect_unreadable_archive_reports_reason(ctx, registry, tmp_path, monkeypatch):
    """An archive vap cannot load must raise with the real reason instead of
    returning fake dimensions (plans would be built on them)."""
    _fake_backends(ctx)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "bad.ar").write_bytes(b"junk")
    ctx.runner = _Runner({"vap": (0, "filename   nsub   nchan   npol   nbin   name\n"
                                      "Program:  999\n Getheader: header record read error  1\n",
                                  "failed to load archive bad.ar\n\t'bad.ar' not a recognized file format")})
    out = await registry.dispatch("archive_inspect", {"archive": "bad.ar"})
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.FORMAT_UNSUPPORTED.value
    assert "header record read error" in err["message"]
    assert "not a recognized file format" in err["message"]


# ------------------------------------- single-tool requests and compound plans

_VAP_HEAD = "File name ra dec dm period freq bw nchan npol nbin nsub duration telescope"
_VAP_ROW = "x.ar J0437-4715 04:37:15.8 -47:15.09 2.645 0.0057575 1367.5 256 8 2 1024 16 600 Parkes"


def _archive_env(ctx, tmp_path):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    for name in ("a.ar", "b.ar", "c.fits"):
        (data / name).write_bytes(b"fake")
    ctx.runner = _Runner({"vap": (0, _VAP_HEAD + "\n" + _VAP_ROW + "\n", "")})
    return data


async def _plan(registry, request, inp="a.ar"):
    out = await registry.dispatch("plan_processing", {"goal": "auto", "input": inp, "request": request})
    assert out.is_error is False, out.structured_content
    return out.structured_content, out.content[0].text


async def test_merge_request_gives_the_exact_archive_merge_call(ctx, registry, tmp_path):
    """'把a.ar和b.ar合并成一个' used to plan standard+measure (no merge at all)."""
    _archive_env(ctx, tmp_path)
    body, text = await _plan(registry, "把a.ar和b.ar合并成一个")
    assert body["steps"] == []
    assert body["direct_tool"] == "archive_merge"
    assert body["direct_args"]["archives"] == ["a.ar", "b.ar"]
    assert body["intent"]["workflow"] == "single_tool"
    assert body["intent"]["recommended_tools"] == ["archive_merge"]
    assert body["plan_id"] is None
    assert 'archive_merge(archives=["a.ar", "b.ar"]' in body["plan_text"]
    assert "不需要多步方案" in body["plan_text"]
    assert text.startswith(body["plan_text"].splitlines()[0])
    # globs keep their directory part
    body, _ = await _plan(registry, "用4532/*.ar和4660/*.ar合并")
    assert body["direct_args"]["archives"] == ["a.ar", "4532/*.ar", "4660/*.ar"]


@pytest.mark.parametrize("wording,tool,expected", [
    ("把a.ar转成fits格式", "archive_convert", {"output_format": "psrfits"}),
    ("把a.ar转成ascii", "archive_convert", {"output_format": "ascii"}),
    ("把a.ar按通道拆开", "archive_split", {"per_channel": 1}),
    ("把a.ar按子积分拆开", "archive_split", {"per_subint": 1}),
])
async def test_convert_and_split_route_to_one_tool(ctx, registry, tmp_path, wording, tool, expected):
    _archive_env(ctx, tmp_path)
    body, text = await _plan(registry, wording)
    assert body["steps"] == [] and body["direct_tool"] == tool
    assert body["direct_args"]["archive"] == "a.ar"
    for key, value in expected.items():
        assert body["direct_args"][key] == value
    # the suggested call always satisfies the tool's input schema
    registry.spec(tool).input_model.model_validate(body["direct_args"])
    assert tool in body["plan_text"] and tool in text


async def test_time_accumulation_adds_a_tscrunch_step(ctx, registry, tmp_path):
    """'对a.ar做时间压缩' used to plan standard+measure without any tscrunch."""
    _archive_env(ctx, tmp_path)
    body, _ = await _plan(registry, "对a.ar做时间压缩")
    ids = [s["id"] for s in body["steps"]]
    assert ids == ["tacc", "standard", "measure"]
    assert body["steps"][0]["tool"] == "archive_transform"
    assert body["steps"][0]["args"] == {"archive": "a.ar", "tscrunch_to": 1}
    assert body["steps"][1]["args"]["archive"] == "${tacc.artifact.artifact_id}"
    assert body["intent"]["workflow"] == "time_accumulate"
    assert "archive_transform" in body["intent"]["recommended_tools"]
    assert body["plan_id"] and "1. archive_transform" in body["plan_text"]


async def test_compound_rfi_then_convert_keeps_the_convert(ctx, registry, tmp_path):
    _archive_env(ctx, tmp_path)
    body, _ = await _plan(registry, "把a.ar消干扰后转成fits")
    assert body["goal"] == "rfi_clean"
    assert [s["id"] for s in body["steps"]] == ["scan", "clean", "after"]
    after = body["steps"][2]
    assert after["tool"] == "archive_convert"
    assert after["args"]["archive"] == "${clean.artifact.artifact_id}"
    assert after["args"]["output_format"] == "psrfits"


async def test_merge_with_rfi_warns_that_merge_is_not_in_the_plan(ctx, registry, tmp_path):
    _archive_env(ctx, tmp_path)
    body, text = await _plan(registry, "把a.ar和b.ar合并后消干扰")
    assert [s["id"] for s in body["steps"]] == ["scan", "clean"]
    assert any(w["code"] == "W_PLAN_OPERATION_NOT_IN_PLAN" for w in body["warnings"])
    assert "archive_merge" in text
