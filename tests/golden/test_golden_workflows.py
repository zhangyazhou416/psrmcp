"""Golden workflow regression tests: fixed data + expected constraints.

Offline golden scenario (always runs): exact expected plan for a raw input
plus an end-to-end workflow_run -> session_summary loop with a scripted stack.

Real-stack golden scenarios (need PSRMCP_GOLDEN_ARCHIVE / PSRMCP_GOLDEN_PAR):
plan_processing -> workflow_run (standard profile, measurement, TOAs) ->
quality_check -> session_summary, and optionally pipeline_timing /
compare_timing_models. Constraints are structural + stability bounds rather
than brittle numbers so backend upgrades don't break them needlessly.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from psrmcp.errors import ErrorCode
from psrmcp.models.common import BackendInfo


def _fake_backends(ctx) -> None:
    async def fake(name: str, *, refresh: bool = False) -> BackendInfo:
        return BackendInfo(available=True, version="test", capabilities=[name])

    ctx.backends.get = fake
    ctx.backends.require = fake


class _GoldenRunner:
    """Deterministic scripted runner (records history like ProcessRunner)."""

    def __init__(self, responses, produce=None):
        self.responses = responses
        self.calls = []
        self.history = []
        self._produce = produce

    async def run(self, argv, *, cwd=None, env=None, timeout_s=None, cancel=None, stdin_bytes=None):
        from psrmcp.execution.runner import CommandRecord, RunResult

        self.calls.append(list(argv))
        name = Path(argv[0]).name
        exit_code, out, err = self.responses.get(name, (0, "", ""))
        if self._produce and exit_code == 0:
            self._produce(name, cwd)
        self.history.append(CommandRecord(
            argv=list(argv), cwd=str(cwd) if cwd else None,
            exit_code=exit_code, duration_s=0.01))
        return RunResult(
            argv=list(argv), exit_code=exit_code,
            stdout=out.encode(), stderr=err.encode(), duration_s=0.01,
        )

    def stderr_tail(self, n: int = 800) -> str:
        return ""


# ------------------------------------------------------------ offline golden

async def test_golden_offline_reduce_plan_and_loop(ctx, registry, tmp_path, monkeypatch):
    """Fixed offline scenario: the reduce plan has an exact expected step
    shape; a two-step workflow runs end-to-end and session_summary reflects
    the produced artifacts."""
    data = tmp_path / "data"
    (data / "J0437-4715.dada").write_bytes(b"raw")
    _fake_backends(ctx)

    # 1. planner golden output
    out = await registry.dispatch("plan_processing", {
        "goal": "reduce", "input": "J0437-4715.dada", "nchan": 1024, "cuda": "0"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert [s["id"] for s in body["steps"]] == ["fold", "scan", "clean", "standard", "measure"]
    assert [s["tool"] for s in body["steps"]] == [
        "dedisperse", "rfi_scan", "rfi_clean", "profile_standardize", "profile_measure"]
    assert body["steps"][0]["args"] == {
        "input": "J0437-4715.dada", "ephemeris": "J0437-4715",
        "nchan": 1024, "nbin": 1024, "cuda": "0"}
    assert body["steps"][1]["args"]["scan_subints"] is True
    assert body["steps"][2]["args"]["zero_channels"] == "${scan.suggested_mask.channels}"
    assert body["steps"][2]["args"]["weighting"] == "inverse_variance"
    assert body["steps"][3]["args"] == {"archive": "${clean.artifact.artifact_id}"}
    assert body["validation"] and body["suggestions"]

    # 2. end-to-end workflow_run with a scripted stack
    (data / "obs.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _pam_produce(name, cwd):
        if name == "pam" and cwd:
            (Path(cwd) / "standard_src.std").write_bytes(b"fake")

    vap = "J0437-4715 12:34 43:56 2.64 5.75e-3 1400.5 256 64 2 1024 16 600 PKS"
    runner = _GoldenRunner({
        "vap": (0, vap, ""),
        "pam": (0, "", ""),
        "psrstat": (0, "obs.ar snr=42.5 width=0.25", ""),
    }, produce=_pam_produce)
    ctx.runner = runner
    ctx.cfg.server.response_detail = "full"
    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "std", "tool": "profile_standardize", "args": {"archive": "obs.ar"}},
            {"id": "measure", "tool": "profile_measure",
             "args": {"archive": "obs.ar", "metrics": ["snr"], "generate_plot": False}},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert [s["status"] for s in body["steps"]] == ["ok", "ok"]
    assert body["steps"][0]["artifacts"]
    assert body["steps"][1]["result"]["metrics"]["snr"] == 42.5
    assert body["run_id"].startswith("wf_")
    # the flow blocks are a response_detail=full feature; the default compact
    # response keeps payload + reproduction commands only
    text = out.content[0].text
    for marker in ("调用流程", "复现命令", "处理流程"):
        assert marker in text
    ctx.cfg.server.response_detail = "compact"

    # 3. session summary reflects the new products
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    prov = Provenance(tool="golden", tool_version="0", backend="none", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    arch_ref = ctx.store.commit_text(
        text="fake", filename="obs_clean.ar", kind=ArtifactKind.ARCHIVE,
        format_name="PSRARCHIVE", provenance=prov)
    out = await registry.dispatch("session_summary", {})
    s = out.structured_content
    assert s["reusable"]["latest_archive"] == arch_ref.artifact_id
    assert s["reusable"]["latest_standard_profile"] == body["steps"][0]["artifacts"][0]
    assert s["reusable"]["latest_workflow_state"] == body["run_artifact"]["artifact_id"]
    assert any("quality_check" in item for item in s["suggested_next"])


# ----------------------------------------------------------- real-stack golden

async def test_golden_real_plan_timing(golden_ctx):
    """plan_processing(goal=timing) over the fixed archive yields the expected
    workflow wiring (placeholder chain + validation gates)."""
    out = await golden_ctx.registry.dispatch("plan_processing", {
        "goal": "timing", "input": golden_ctx.archive})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    summary = body["input_summary"]
    assert summary.get("folded") is True
    assert summary.get("nchan", 0) > 0 and summary.get("nbin", 0) > 0
    steps = {s["id"]: s for s in body["steps"]}
    assert {"standard", "toa", "fit", "diag"} <= set(steps)
    assert steps["toa"]["args"]["standard_profile"] == "${standard.artifact.artifact_id}"
    assert steps["fit"]["args"]["tim"] == "${toa.tim_artifact.artifact_id}"
    assert steps["diag"]["args"]["par"] == "${fit.par_artifact.artifact_id}"
    assert body["validation"]


async def test_golden_real_standard_measure_quality(golden_ctx):
    """workflow_run(standard profile + measurement) -> quality_check ->
    session_summary on the fixed archive."""
    out = await golden_ctx.registry.dispatch("workflow_run", {
        "steps": [
            {"id": "std", "tool": "profile_standardize",
             "args": {"archive": golden_ctx.archive}},
            {"id": "measure", "tool": "profile_measure",
             "args": {"archive": golden_ctx.archive, "metrics": ["snr"], "generate_plot": False}},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert [s["status"] for s in body["steps"]] == ["ok", "ok"]
    std_art = body["steps"][0]["artifacts"][0]
    assert std_art.startswith("art_")
    assert isinstance(body["steps"][1]["result"]["metrics"]["snr"], (int, float))

    qc = await golden_ctx.registry.dispatch("quality_check", {"archive": golden_ctx.archive})
    assert qc.is_error is False, qc.structured_content
    q = qc.structured_content
    assert q["metrics"].get("nchan", 0) > 0
    assert "snr" in q["metrics"] and q["metrics"]["snr"] is not None
    assert isinstance(q["ok"], bool)
    assert q["recommendations"]

    ss = await golden_ctx.registry.dispatch("session_summary", {})
    s = ss.structured_content
    assert s["reusable"]["latest_standard_profile"] == std_art
    assert any(call["tool"] == "workflow_run" for call in s["recent_calls"])


async def test_golden_real_toa_workflow(golden_ctx):
    """Standard profile -> pat TOAs on the fixed archive must produce a .tim
    with at least one TOA (pat's 0-TOA silent failure is a regression)."""
    out = await golden_ctx.registry.dispatch("workflow_run", {
        "steps": [
            {"id": "std", "tool": "profile_standardize",
             "args": {"archive": golden_ctx.archive}},
            {"id": "toa", "tool": "toa_extract",
             "args": {"archive": golden_ctx.archive,
                      "standard_profile": "${std.artifact.artifact_id}",
                      "include_snr": True}},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True, body["steps"]
    toa = body["steps"][1]["result"]
    assert toa["tim_artifact"]["artifact_id"].startswith("art_")
    assert toa["n_toas"] > 0, "golden archive must yield TOAs with pat against its own standard"


@pytest.mark.skipif(os.environ.get("PSRMCP_GOLDEN_COMPARE") != "1",
                    reason="set PSRMCP_GOLDEN_COMPARE=1 to run the PINT-vs-tempo2 golden comparison")
async def test_golden_real_pipeline_timing_and_compare(golden_ctx):
    """pipeline_timing (needs PSRMCP_GOLDEN_PAR) -> compare_timing_models."""
    if golden_ctx.par is None:
        pytest.skip("set PSRMCP_GOLDEN_PAR=<par file> to run the timing golden workflow")
    out = await golden_ctx.registry.dispatch("pipeline_timing", {
        "archives": [golden_ctx.archive], "ephemeris": golden_ctx.par,
        "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert body["merged_tim_artifact"]["artifact_id"].startswith("art_")
    assert body["fit_par_artifact"]["artifact_id"].startswith("art_")
    assert body["fit"]["n_toas"] > 0

    cmp_out = await golden_ctx.registry.dispatch("compare_timing_models", {
        "par": body["fit_par_artifact"]["artifact_id"],
        "tim": body["merged_tim_artifact"]["artifact_id"],
        "generate_plot": False, "execution_mode": "sync"})
    assert cmp_out.is_error is False, cmp_out.structured_content
    c = cmp_out.structured_content
    assert c["succeeded"] is True
    assert c["pint"] is not None and c["tempo2"] is not None
    assert c["parameter_differences"]
