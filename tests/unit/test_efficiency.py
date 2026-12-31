"""Call-efficiency features: fewer round-trips and fewer wrong turns.

- plan_processing returns a plan_id; workflow_run(plan_id=...) runs it
  without the client re-typing the step list
- actionable errors: did-you-mean for tools/arguments, all validation errors
  at once with allowed values, file-name suggestions for missing paths
- intent matching honours negation and compound requests
- the per-response processing-flow echo is capped
"""

from __future__ import annotations

import json
import re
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
    """Minimal scripted runner: binary basename -> (exit, stdout, stderr);
    optional produce(name, cwd) hook materialises expected output files."""

    def __init__(self, responses, produce=None):
        self.responses = responses
        self.calls = []
        self.history = []
        self._produce = produce

    async def run(self, argv, *, cwd=None, **kwargs):
        from psrmcp.execution.runner import CommandRecord, RunResult

        self.calls.append(list(argv))
        name = Path(argv[0]).name
        code, out, err = self.responses.get(name, (0, "", ""))
        self.history.append(CommandRecord(argv=list(argv), cwd=str(cwd) if cwd else None,
                                          exit_code=code, duration_s=0.01))
        if self._produce and code == 0:
            self._produce(name, cwd)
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


# ------------------------------------------ ready-to-present plan text and metadata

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


# ------------------------------------------------------ server-side policy checks
# "never tscrunch before cleaning" is enforced by the tool (policies.py), not
# by prose in the instructions/prompts/docs.

_ROW = "J0437-4715 12:34 43:56 2.64 5.75e-3 1400.5 256 8 2 1024 {nsub} 600 PKS"


def _archive_artifact(ctx, text, tool, parents=None):
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    return ctx.store.commit_text(
        text=text, filename=f"{tool}_{len(ctx.store._index)}.ar", kind=ArtifactKind.ARCHIVE,
        format_name="PSRFITS",
        provenance=Provenance(tool=tool, tool_version="0", backend="psrmcp", params={},
                              started_at=datetime.now(timezone.utc), duration_s=0.0),
        parents=parents or None,
    ).artifact_id


def _transform_env(ctx, tmp_path, nsub=16):
    _fake_backends(ctx)
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "obs.ar").write_bytes(b"fake")
    ctx.runner = _Runner(
        {"vap": (0, _ROW.format(nsub=nsub), ""), "pam": (0, "", "")},
        produce=lambda name, cwd: (Path(cwd) / "transform_src.tr").write_bytes(b"out")
        if name == "pam" and cwd else None)


def _codes(out):
    return [w["code"] for w in out.structured_content["warnings"]]


async def _tscrunch(registry, archive, to=1):
    out = await registry.dispatch("archive_transform", {"archive": archive, "tscrunch_to": to})
    assert out.is_error is False, out.structured_content
    return out


async def test_tscrunch_of_an_uncleaned_artifact_is_flagged(ctx, registry, tmp_path):
    _transform_env(ctx, tmp_path)
    folded = _archive_artifact(ctx, "f", "dedisperse")
    merged = _archive_artifact(ctx, "m", "archive_merge", parents=[folded])
    cleaned = _archive_artifact(ctx, "c", "rfi_clean", parents=[merged])

    out = await _tscrunch(registry, merged)
    assert "W_TSCRUNCH_BEFORE_CLEAN" in _codes(out)
    w = next(w for w in out.structured_content["warnings"] if w["code"] == "W_TSCRUNCH_BEFORE_CLEAN")
    assert w["severity"] == "warning"
    assert w["details"]["producers"] == ["archive_merge", "dedisperse"]
    assert "rfi_clean" in w["message"] and "rfi_clean" in w["details"]["hint"]
    # the model reads the text: both the warning and the actionable hint are there
    text = out.content[0].text
    assert "was not RFI-cleaned" in text and "rfi_scan -> rfi_clean" in text

    # provenance shows rfi_clean upstream (through a parent): no warning
    out = await _tscrunch(registry, cleaned)
    assert "W_TSCRUNCH_BEFORE_CLEAN" not in _codes(out)
    assert "W_TSCRUNCH_TIME_AXIS" not in _codes(out)

    # a partial reduction keeps several sub-integrations: nothing is lost yet
    out = await _tscrunch(registry, merged, to=4)
    assert _codes(out) == []


async def test_tscrunch_of_a_plain_file_gets_an_info_note(ctx, registry, tmp_path):
    """A file has no provenance, so the tool can only say the time axis is gone."""
    _transform_env(ctx, tmp_path)
    out = await _tscrunch(registry, "obs.ar")
    assert "W_TSCRUNCH_BEFORE_CLEAN" not in _codes(out)
    w = next(w for w in out.structured_content["warnings"] if w["code"] == "W_TSCRUNCH_TIME_AXIS")
    assert w["severity"] == "info" and "16 sub-integrations" in w["message"]
    assert "rfi_clean" in w["details"]["hint"]

    # single sub-integration: nothing to lose
    _transform_env(ctx, tmp_path, nsub=1)
    out = await _tscrunch(registry, "obs.ar")
    assert _codes(out) == []


async def test_channel_only_zap_is_flagged_on_multi_subint_archives(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "obs.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _Runner({"vap": (0, _ROW.format(nsub=16), ""), "paz": (0, "", "")},
                         produce=lambda name, cwd: (Path(cwd) / "obs.paz").write_bytes(b"z")
                         if name == "paz" and cwd else None)

    out = await registry.dispatch("rfi_zap", {"archive": "obs.ar", "mask": {"channels": [1, 2]}})
    assert out.is_error is False, out.structured_content
    assert "W_ZAP_CHANNEL_ONLY" in _codes(out)
    assert "rfi_clean" in out.content[0].text

    # sub-integration weights are time-domain work: no note
    out = await registry.dispatch("rfi_zap", {
        "archive": "obs.ar", "mask": {"channels": [1, 2]}, "subints": [0]})
    assert "W_ZAP_CHANNEL_ONLY" not in _codes(out)


def test_zap_policy_is_a_pure_function():
    from psrmcp import policies

    assert policies.zap_warnings(nsubint=16, channel_only=True)[0].severity == "info"
    assert policies.zap_warnings(nsubint=1, channel_only=True) == []
    assert policies.zap_warnings(nsubint=16, channel_only=False) == []
    assert policies.tscrunch_warnings(None, None, tscrunch_to=4, nsubint=16, input_name="x") == []
    assert policies.tscrunch_warnings(None, None, tscrunch_to=1, nsubint=1, input_name="x") == []


def test_tool_description_points_to_the_enforced_rule():
    from psrmcp.config import load_config
    from psrmcp.server import build_registry
    from psrmcp._context import build_context

    tools = {t.name: t for t in build_registry(build_context(load_config(None))).mcp_tools()}
    assert "W_TSCRUNCH_BEFORE_CLEAN" in tools["archive_transform"].description


# ------------------------------------------ explicit plan features (primary input)

async def test_explicit_features_override_the_wording(ctx, registry, tmp_path):
    """`features` is the primary input: true/false overrides what the keyword
    fallback infers from `request`; this does not depend on phrasing."""
    _fake_backends(ctx)
    data = tmp_path / "data"
    (data / "obs.ar").write_bytes(b"fake")
    ctx.runner = _Runner({"vap": (0, _ROW.format(nsub=16), "")})

    def tools_of(body):
        return [s["tool"] if s.get("tool") else "foreach" for s in body["steps"]]

    # wording says nothing about RFI, the flag asks for cleaning
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "obs.ar", "request": "处理一下数据",
        "features": {"rfi_clean": True}})
    body = out.structured_content
    assert tools_of(body)[:2] == ["rfi_scan", "rfi_clean"]
    assert body["intent"]["explicit_features"] == ["rfi_clean"]

    # wording asks for cleaning, the flag refuses it (explicit goal=reduce)
    out = await registry.dispatch("plan_processing", {
        "goal": "reduce", "input": "obs.ar", "request": "消干扰",
        "features": {"rfi_clean": False}})
    assert "rfi_clean" not in tools_of(out.structured_content)

    # time accumulation without any matching wording
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "obs.ar", "request": "处理一下数据",
        "features": {"time_accumulate": True}})
    assert tools_of(out.structured_content) == ["archive_transform", "profile_standardize",
                                                "profile_measure"]

    # single-tool request without matching wording
    out = await registry.dispatch("plan_processing", {
        "goal": "reduce", "input": "obs.ar", "features": {"convert": True}})
    body = out.structured_content
    assert body["steps"] == [] and body["direct_tool"] == "archive_convert"
    assert body["direct_args"]["output_format"] == "psrfits"


async def test_explicit_features_shape_the_multi_subband_plan(ctx, registry, tmp_path):
    d = tmp_path / "data" / "J0332+5434"
    for sub in ("4532", "4660"):
        (d / sub).mkdir(parents=True)
        for name in ("a.ar", "b.ar"):
            (d / sub / name).write_bytes(b"fake")
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0332+5434", "request": "处理一下这个目录",
        "features": {"multi_subband": True, "rfi_clean": True}})
    body = out.structured_content
    ids = [s["id"] for s in body["steps"]]
    assert ids[:3] == ["merges", "cleaned", "final"]


def test_plan_features_are_tri_state():
    from psrmcp.models.inputs import PlanFeatures

    assert PlanFeatures().model_dump(exclude_none=True) == {}
    assert PlanFeatures(rfi_clean=False).model_dump(exclude_none=True) == {"rfi_clean": False}


# ------------------------------------------------ dedisperse `advanced` options
# The tool advertises 12 core arguments + `advanced`; the other dspsr options
# are validated exactly like before (full model), so nothing was lost.

_DED_COMMON = {"input": "x.dada", "dm_override": 2.645, "nchan": 1024, "execution_mode": "sync"}


def _dspsr_env(ctx, tmp_path):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "x.dada").write_bytes(b"raw")
    ctx.backends.resolve = lambda binary: "/fake/dspsr"
    ctx.runner = _Runner(
        {"dspsr": (0, "", "")},
        produce=lambda name, cwd: (Path(cwd) / "dedispersed.fits").write_bytes(b"fake")
        if name == "dspsr" and cwd else None)


def _dspsr_argv(runner):
    return [c for c in runner.calls if Path(c[0]).name == "dspsr"]


async def test_dedisperse_advertises_a_compact_schema_with_advanced(registry):
    from psrmcp.models.inputs import DEDISPERSE_TOP_LEVEL

    schema = {t.name: t for t in registry.mcp_tools()}["dedisperse"].input_schema
    assert set(schema["properties"]) == set(DEDISPERSE_TOP_LEVEL) | {"advanced"}
    assert schema["additionalProperties"] is False
    assert len(json.dumps(schema)) < 3500  # was ~16.9k with all 90 options
    assert "pulsar://docs/dspsr_options" in schema["properties"]["advanced"]["description"]


async def test_advanced_options_behave_like_top_level_flags(ctx, registry, tmp_path):
    _dspsr_env(ctx, tmp_path)
    opts = {"single_pulse": True, "nsubint": 4, "sk_zap": True, "verbosity": "quiet"}
    top = await registry.dispatch("dedisperse", {**_DED_COMMON, **opts})
    adv = await registry.dispatch("dedisperse", {**_DED_COMMON, "advanced": opts})
    assert top.is_error is False and adv.is_error is False, (top.structured_content,
                                                             adv.structured_content)
    argv_top, argv_adv = _dspsr_argv(ctx.runner)

    def norm(argv):  # each run gets its own timestamped output directory
        return [re.sub(r"dspsr_\d+", "dspsr_<tmp>", a) for a in argv]

    assert norm(argv_top) == norm(argv_adv)
    assert "-s" in argv_adv and "-skz" in argv_adv and "-q" in argv_adv


async def test_advanced_option_errors_are_actionable(ctx, registry):
    async def error(args):
        out = await registry.dispatch("dedisperse", {**_DED_COMMON, **args})
        assert out.is_error is True, args
        return out.structured_content["error"]["message"]

    msg = await error({"advanced": {"single_pulsee": True}})
    assert "did you mean single_pulse" in msg
    assert "pass this option at the top level" in await error({"advanced": {"nchan": 512}})
    assert "not both" in await error({"nsubint": 4, "advanced": {"nsubint": 8}})
    assert "advanced" in await error({"advanced": {"advanced": {}}})
    assert "nsubint" in await error({"advanced": {"nsubint": "abc"}})
    assert "must be an object" in await error({"advanced": [1, 2]})


async def test_dspsr_options_doc_lists_every_advanced_option(ctx, registry):
    from psrmcp.models.inputs import DEDISPERSE_TOP_LEVEL, DedisperseInput
    from psrmcp.resources import docs_topics, read_resource

    expected = set(DedisperseInput.model_fields) - set(DEDISPERSE_TOP_LEVEL) - {"advanced"}
    text = (await read_resource(ctx, "pulsar://docs/dspsr_options"))[0].text
    assert set(re.findall(r"^- `([a-z_0-9]+)`", text, flags=re.M)) == expected
    assert "dspsr_options" in docs_topics()
    assert "`temporal_taper` (one of hanning|welch|bartlett|tukey|top_hat" in text
    assert "`twobit_code` (str;" in text and "`set_attributes` (list[str];" in text


# -------------------------------------------------- compact responses (default)

async def test_compact_response_has_payload_and_commands_only(ctx, registry, tmp_path, monkeypatch):
    """Default response_detail=compact: the payload summary plus the exact
    reproduction commands; the flow diagrams and the cumulative step list are
    not appended (they stay in pulsar://calls and the process directory).
    The process directory itself IS named on every response so the numbered
    processed_<YYYYMMDD-HHMMSS>_<sid> dirs stay findable."""
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "obs.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _Runner({"psrstat": (0, "obs.ar snr=42.5 w50=5.5", "")})

    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": False})
    text = out.content[0].text
    assert "S/N = 42.5" in text
    assert "**复现命令**" in text and "/fake/psrstat" in text
    assert "**调用流程**" not in text and "**处理流程**" not in text
    root = ctx.process_log.root
    assert root is not None and str(root) in text and "📁" in text

    # an internal call with no commands still names the process directory
    out = await registry.dispatch("artifact_list", {})
    text = out.content[0].text
    assert "**调用流程**" not in text and "**处理流程**" not in text and "**复现命令**" not in text
    assert root is not None and str(root) in text

    # the diagrams are still available as a resource
    from psrmcp.resources import read_resource

    md = (await read_resource(ctx, "pulsar://calls"))[0].text
    assert "profile_measure" in md and "处理流程" in md


async def test_full_response_detail_restores_the_flow_blocks(ctx, registry):
    ctx.cfg.server.response_detail = "full"
    out = await registry.dispatch("pulsar_environment", {})
    text = out.content[0].text
    assert "**调用流程**" in text and "**处理流程**" in text and "**复现命令**" in text


def test_response_detail_config_is_validated(tmp_path):
    from psrmcp.config import load_config

    assert load_config(None).server.response_detail == "compact"
    p = tmp_path / "c.toml"
    p.write_text('[server]\nresponse_detail = "full"\n')
    assert load_config(p).server.response_detail == "full"
    p.write_text('[server]\nresponse_detail = "verbose"\n')
    with pytest.raises(Exception) as ei:
        load_config(p)
    assert "response_detail" in str(ei.value)


async def test_session_summary_reports_the_process_summary_path(ctx, registry, tmp_path):
    out = await registry.dispatch("session_summary", {})
    body = out.structured_content
    assert body["process_summary"].endswith("summary.md")
    assert Path(body["process_summary"]).is_file()
    assert "process files:" in out.content[0].text
