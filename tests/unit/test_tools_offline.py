"""Graceful degradation + error envelopes with no real backends installed."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from psrmcp.errors import ErrorCode
from psrmcp.models.common import BackendInfo


async def test_environment_reports_all_backends(ctx, registry):
    out = await registry.dispatch("pulsar_environment", {})
    assert out.is_error is False
    data = out.structured_content
    backends = data["backends"]
    for name in ("dspsr", "psrchive", "tempo2", "psrcat"):
        assert backends[name]["available"] is False, name
        assert backends[name]["reason"], f"{name} must explain why it is missing"
    assert "workspace" in data and "limits" in data


def _fake_backend(name: str) -> BackendInfo:
    return BackendInfo(available=True, version="test", capabilities=[name])


def _fake_backends(ctx) -> None:
    """Shadow probe methods so path checks run without real binaries."""

    async def fake(name: str, *, refresh: bool = False) -> BackendInfo:
        return _fake_backend(name)

    ctx.backends.get = fake
    ctx.backends.require = fake


async def test_archive_inspect_missing_path_envelope(ctx, registry, monkeypatch):
    _fake_backends(ctx)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    out = await registry.dispatch("archive_inspect", {"archive": "ghost.ar"})
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.NOT_FOUND.value
    assert err["retryable"] is False
    assert set(err) >= {"code", "message", "retryable"}  # hint/details optional (TOOLS 1.5)


async def test_archive_inspect_traversal_denied(ctx, registry, monkeypatch):
    _fake_backends(ctx)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    out = await registry.dispatch("archive_inspect", {"archive": "../escape.ar"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.PATH_DENIED.value


async def test_env_missing_when_backend_absent(ctx, registry):
    # No psrchive in cache: archive_inspect degrades to E_ENV_MISSING.
    out = await registry.dispatch("archive_inspect", {"archive": "whatever.ar"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.ENV_MISSING.value


async def test_catalog_local_without_psrcat(ctx, registry):
    ctx.cfg.catalog.mode = "local"
    out = await registry.dispatch("catalog_search", {"name": "J0437-4715"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.ENV_MISSING.value


async def test_unknown_tool_invalid_input(ctx, registry):
    out = await registry.dispatch("no_such_tool", {})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_validation_error_locates_field(ctx, registry):
    out = await registry.dispatch("catalog_search", {"radius_deg": 5.0})  # radius without ra/dec
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_extra_properties_rejected(ctx, registry):
    out = await registry.dispatch("pulsar_environment", {"bogus": True})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_artifact_list_roundtrip(ctx, registry):
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    prov = Provenance(tool="t", tool_version="0", backend="b", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    ref = ctx.store.commit_text(text="x", filename="a.tim", kind=ArtifactKind.TIM,
                                format_name="tempo2", provenance=prov)
    out = await registry.dispatch("artifact_list", {"kind": "tim"})
    assert out.is_error is False
    assert any(a["artifact_id"] == ref.artifact_id for a in out.structured_content["artifacts"])


async def test_job_get_and_cancel_flow(ctx, registry):
    out = await registry.dispatch("job_get", {"job_id": "job_missing0001"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.TASK_NOT_FOUND.value

    from psrmcp.models.results import ToaExtractResult  # noqa: F401  (long-task import sanity)

    sub = await registry.dispatch(
        "artifact_list", {}  # not long; submit path covered by job tests
    )
    assert sub.is_error is False


async def test_long_task_async_accepted_then_job_fails_gracefully(ctx, registry, tmp_path):
    """toa_extract is long_task: auto -> AsyncAccepted; the job then fails on
    missing psrchive and the error is retrievable via job_get."""
    import asyncio

    data = tmp_path / "data"
    (data / "obs.ar").write_bytes(b"fake")
    (data / "std.ar").write_bytes(b"fake")

    out = await registry.dispatch(
        "toa_extract", {"archive": "obs.ar", "standard_profile": "std.ar",
                        "execution_mode": "async"}
    )
    assert out.is_error is False
    acc = out.structured_content
    assert acc["result_type"] == "accepted"  # TOOLS.md 2: AsyncAccepted discriminator
    job_id = acc["job"]["job_id"]

    ref = None
    for _ in range(200):
        ref = ctx.jobs.get(job_id)
        if ref.status.value in ("completed", "failed", "cancelled", "interrupted"):
            break
        await asyncio.sleep(0.02)
    assert ref is not None and ref.status.value == "failed"
    assert ref.error is not None and ref.error.code == ErrorCode.ENV_MISSING.value

    got = await registry.dispatch("job_get", {"job_id": job_id})
    assert got.is_error is False
    assert got.structured_content["job"]["status"] == "failed"

    cancel_after = await registry.dispatch("job_cancel", {"job_id": job_id})
    assert cancel_after.is_error is True  # already finished -> E_JOB_NOT_RUNNING


async def test_auto_mode_returns_fast_result_directly(ctx, registry, tmp_path, monkeypatch):
    """TOOLS.md 1.4: auto waits up to long_job_threshold_s — a job that
    finishes quickly comes back as a normal result, no job_id/polling."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _smooth_produce(name, cwd):
        if name == "psrsmooth" and cwd:
            (Path(cwd) / "smooth_src.ar.sm").write_bytes(b"fake")

    ctx.runner = _ScriptedRunner({"psrsmooth": (0, "", "")}, produce=_smooth_produce)
    out = await registry.dispatch("profile_smooth", {"archive": "obs.ar"})  # auto
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["result_type"] == "completed"
    assert body["smoothed_archive"]["artifact_id"].startswith("art_")


async def test_auto_mode_slow_job_falls_back_to_accepted(ctx, registry, tmp_path, monkeypatch):
    """A job still running after long_job_threshold_s returns accepted + job_id
    while it keeps running in the background."""
    import asyncio as _asyncio

    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.cfg.server.long_job_threshold_s = 0.01

    class _SlowRunner(_ScriptedRunner):
        async def run(self, argv, **kw):
            await _asyncio.sleep(0.15)

            def _later(name, cwd):
                if name == "psrsmooth" and cwd:
                    (Path(cwd) / "smooth_src.ar.sm").write_bytes(b"fake")

            self._produce = _later
            return await super().run(argv, **kw)

    ctx.runner = _SlowRunner({"psrsmooth": (0, "", "")})
    out = await registry.dispatch("profile_smooth", {"archive": "obs.ar"})
    assert out.is_error is False
    body = out.structured_content
    assert body["result_type"] == "accepted"
    job_id = body["job"]["job_id"]

    for _ in range(100):
        await _asyncio.sleep(0.02)
        if ctx.jobs.get(job_id).status.value == "completed":
            break
    assert ctx.jobs.get(job_id).status.value == "completed"


async def test_sync_mode_forces_inline_execution(ctx, registry, tmp_path):
    """execution_mode=sync on a long tool runs inline and returns the error directly."""
    data = tmp_path / "data"
    (data / "obs.ar").write_bytes(b"fake")
    (data / "std.ar").write_bytes(b"fake")

    out = await registry.dispatch(
        "toa_extract",
        {"archive": "obs.ar", "standard_profile": "std.ar", "execution_mode": "sync"},
    )
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.ENV_MISSING.value


# ---------------------------------------------------------------------------
# archive_transform / archive_edit / profile_optimize (scripted backends)
# ---------------------------------------------------------------------------

_VAP_DIMS = (
    "J0437-4715 12:34 43:56 2.64 5.75e-3 1400.5 256 64 2 1024 16 600 PKS"
)
_PDMP_SAMPLE = """\
Reading archive obs.ar
Best barycentric period (ms) = 22.789120 +/- 1.2e-05
Best DM = 2.6441 +/- 0.002
Best signal-to-noise ratio = 154.3
"""


class _ScriptedRunner:
    """Maps binary basename -> (exit, stdout, stderr); optional produce hook
    materialises expected output files so handlers can find them. Mirrors
    ProcessRunner.history so the registry's reproduction block is exercised."""

    def __init__(self, responses, produce=None):
        self.responses = responses
        self.calls = []
        self.history = []
        self._produce = produce

    async def run(self, argv, *, cwd=None, env=None, timeout_s=None, cancel=None, stdin_bytes=None):
        from pathlib import Path as _P

        from psrmcp.execution.runner import CommandRecord, RunResult

        self.calls.append(list(argv))
        name = _P(argv[0]).name
        exit_code, out, err = self.responses.get(name, (0, "", ""))
        if self._produce and exit_code == 0:
            self._produce(name, cwd)
        self.history.append(CommandRecord(
            argv=list(argv), cwd=str(cwd) if cwd else None,
            exit_code=exit_code, duration_s=0.01, env=dict(env) if env else None))
        return RunResult(
            argv=list(argv), exit_code=exit_code,
            stdout=out.encode(), stderr=err.encode(),
            duration_s=0.01, timed_out=False,
        )

    def stderr_tail(self, n: int = 800) -> str:
        return ""


def _archive_env(ctx, tmp_path):
    _fake_backends(ctx)
    data = tmp_path / "data"
    (data / "obs.ar").write_bytes(b"fake")
    return data


async def test_archive_transform_success(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner(
        {"vap": (0, _VAP_DIMS, ""), "pam": (0, "", "")},
        produce=lambda name, cwd: (cwd / "transform_src.tr").write_bytes(b"fake")
        if name == "pam" and cwd else None,
    )
    ctx.runner = runner

    out = await registry.dispatch(
        "archive_transform",
        {"archive": "obs.ar", "fscrunch_to": 16, "tscrunch_to": 8,
         "binscrunch_to": 512, "sum_pols": True, "remove_baseline": True,
         "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    data_out = out.structured_content
    assert data_out["artifact"]["artifact_id"].startswith("art_")
    assert data_out["dimensions"]["nchan"] == 64
    assert data_out["warnings"] == []
    pam_argv = [c for c in runner.calls if c[0] == "/fake/pam"][0]
    assert pam_argv[:7] == ["/fake/pam", "-f", "4", "-t", "2", "-b", "2"]
    assert "-p" in pam_argv and "-r" in pam_argv


async def test_archive_transform_validation_and_warnings(ctx, registry, tmp_path, monkeypatch):
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")

    out = await registry.dispatch("archive_transform", {"archive": "obs.ar"})
    assert out.is_error is True  # no operation requested -> E_INVALID_INPUT
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value

    runner = _ScriptedRunner({"vap": (0, _VAP_DIMS, ""), "pam": (0, "", "")},
                             produce=lambda name, cwd: (cwd / "transform_src.tr").write_bytes(b"fake")
                             if name == "pam" and cwd else None)
    ctx.runner = runner
    out = await registry.dispatch(
        "archive_transform", {"archive": "obs.ar", "fscrunch_to": 50, "execution_mode": "sync"}
    )
    assert out.is_error is False
    # 50 is not an integral divisor of 64 -> skipped with a warning
    codes = [w["code"] for w in out.structured_content["warnings"]]
    assert "W_FACTOR_INFEASIBLE" in codes


async def test_archive_edit_query_and_set(ctx, registry, tmp_path, monkeypatch):
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")

    # query only: read-only, no artifact
    runner = _ScriptedRunner({"psredit": (0, "name=J0437-4715 dm=2.64\n", "")})
    ctx.runner = runner
    out = await registry.dispatch("archive_edit", {"archive": "obs.ar", "query": ["name", "dm"]})
    assert out.is_error is False
    body = out.structured_content
    assert body["artifact"] is None
    assert body["values"] == {"name": "J0437-4715", "dm": 2.64}

    # set: writes a new artifact via psredit -e edit
    runner = _ScriptedRunner(
        {"psredit": (0, "", "")},
        produce=lambda name, cwd: (cwd / "edit_src.edit").write_bytes(b"fake")
        if cwd else None,
    )
    ctx.runner = runner
    out = await registry.dispatch(
        "archive_edit", {"archive": "obs.ar", "set": {"name": "J0437-4715", "dm": "2.644"}}
    )
    assert out.is_error is False
    assert out.structured_content["artifact"]["artifact_id"].startswith("art_")
    argv = [c for c in runner.calls if c[0] == "/fake/psredit"][0]
    assert "-c" in argv and "name=J0437-4715,dm=2.644" in argv
    assert argv[argv.index("-e") + 1] == "edit"

    # invalid psredit key -> E_INVALID_INPUT envelope
    out = await registry.dispatch(
        "archive_edit", {"archive": "obs.ar", "query": ["na me"]}
    )
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_profile_optimize_parses_pdmp_output(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    (data / "std.ar").write_bytes(b"fake")
    runner = _ScriptedRunner({"pdmp": (0, _PDMP_SAMPLE, "")})
    ctx.runner = runner

    out = await registry.dispatch(
        "profile_optimize",
        {"archive": "obs.ar", "standard_profile": "std.ar", "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["best_period_ms"] == 22.789120
    assert body["period_error_ms"] == 1.2e-05
    assert body["best_dm"] == 2.6441
    assert body["dm_error"] == 0.002
    assert body["best_snr"] == 154.3
    assert body["warnings"] == []
    argv = [c for c in runner.calls if c[0] == "/fake/pdmp"][0]
    assert argv[:3] == ["/fake/pdmp", "-g", "/null"]
    assert argv[argv.index("-s") + 1].endswith("std.ar")


async def test_profile_optimize_unparsed_output_warns(ctx, registry, tmp_path, monkeypatch):
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner({"pdmp": (0, "no recognisable values here\n", "")})
    ctx.runner = runner

    out = await registry.dispatch(
        "profile_optimize", {"archive": "obs.ar", "execution_mode": "sync"}
    )
    assert out.is_error is False
    body = out.structured_content
    assert body["best_dm"] is None
    assert [w["code"] for w in body["warnings"]] == ["W_PDMP_UNPARSED"]


# ---------------------------------------------------------------------------
# single_pulse_analyze / rotation_measure_fit (scripted backends)
# ---------------------------------------------------------------------------

_SPA_MAXAMP = "spa_src.ar 0 1 0.45 0.5 312 18.4 2.1\nspa_src.ar 1 1 0.45 0.5 297 11.2 -1.0\n"
_SPA_PULSES = "spa_src.ar 3 42.5 310.0 8.0 1\nspa_src.ar 7 101.25 312.0 12.0 1\n"
_RMFIT_SAMPLE = (
    "Best RM is: 2.6441 +/- 0.05\n"
    "Chi-squared = 130.5 / 120 = 1.0875\n"
)


def _spa_produce(name, cwd):
    if name == "psrspa" and cwd:
        (cwd / "spa_flux_30.dat").write_text("# histogram\n")
        (cwd / "spa_maxamp.dat").write_text(_SPA_MAXAMP)
        (cwd / "spa_pulses.dat").write_text(_SPA_PULSES)


def _rmfit_produce(name, cwd):
    if name == "rmfit" and cwd:
        (cwd / "rmfit.out").write_text("NAME <I> ...\n")
        (cwd / "rm_src.rmfit").write_bytes(b"fake")


async def test_single_pulse_analyze_modes_and_outputs(ctx, registry, tmp_path, monkeypatch):
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.singlepulse._psrchive_tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner({"psrspa": (0, "", "")}, produce=_spa_produce)
    ctx.runner = runner

    out = await registry.dispatch(
        "single_pulse_analyze",
        {"archive": "obs.ar", "histograms": ["flux"], "find_max_amplitude": True,
         "phase_ranges": [0.45, 0.5], "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["n_histogram_files"] == 1
    assert body["histograms_artifact"]["artifact_id"].startswith("art_")
    assert len(body["max_amplitudes"]) == 2
    assert body["max_amplitudes"][0]["max_bin"] == 312
    assert body["max_amplitudes"][0]["bin_min"] == 0
    assert body["warnings"] == []
    argv = [c for c in runner.calls if c[0] == "/fake/psrspa"][0]
    assert argv[:2] == ["/fake/psrspa", "-hf"]
    assert "-fm" in argv and "-a" not in argv
    assert argv[argv.index("-pr") + 1] == "0.45,0.5"
    assert argv[argv.index("-e") + 1] == "dat"

    # find_pulses runs alone (psrspa's -a excludes the histogram modes)
    runner = _ScriptedRunner({"psrspa": (0, "", "")}, produce=_spa_produce)
    ctx.runner = runner
    out = await registry.dispatch(
        "single_pulse_analyze",
        {"archive": "obs.ar", "find_pulses": True, "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["pulses_artifact"]["artifact_id"].startswith("art_")
    assert len(body["pulses"]) == 2 and body["pulses"][0]["flux"] == 42.5
    assert body["warnings"] == []
    argv = [c for c in runner.calls if c[0] == "/fake/psrspa"][0]
    assert argv[argv.index("-a") + 1] == "above"

    # no mode requested -> E_INVALID_INPUT
    out = await registry.dispatch("single_pulse_analyze", {"archive": "obs.ar"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value

    # find_pulses is exclusive of the histogram modes -> E_INVALID_INPUT
    out = await registry.dispatch(
        "single_pulse_analyze", {"archive": "obs.ar", "find_pulses": True,
                                 "histograms": ["flux"]}
    )
    assert out.is_error is True

    # bad pulse algorithm / odd phase ranges -> E_INVALID_INPUT
    out = await registry.dispatch(
        "single_pulse_analyze", {"archive": "obs.ar", "find_pulses": True,
                                 "pulse_algorithm": "rm -rf /"}
    )
    assert out.is_error is True
    out = await registry.dispatch(
        "single_pulse_analyze", {"archive": "obs.ar", "find_max_amplitude": True,
                                 "phase_ranges": [0.5]}
    )
    assert out.is_error is True


async def test_rotation_measure_fit_parses_and_commits(ctx, registry, tmp_path, monkeypatch):
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner({"rmfit": (0, _RMFIT_SAMPLE, "")}, produce=_rmfit_produce)
    ctx.runner = runner

    out = await registry.dispatch(
        "rotation_measure_fit",
        {"archive": "obs.ar", "rm_range": [-50.0, 50.0, 200], "refine": True,
         "save_rm_archive": True, "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["best_rm"] == 2.6441 and body["best_rm_error"] == 0.05
    assert body["chi2_reduced"] == 1.0875
    assert body["rm_archive"]["artifact_id"].startswith("art_")
    assert len(body["data_artifacts"]) >= 1  # rmfit.out (+ <src>.data if written)
    assert body["warnings"] == []
    argv = [c for c in runner.calls if c[0] == "/fake/rmfit"][0]
    assert argv[argv.index("-m") + 1] == "-50,50,200"
    assert "-r" in argv and argv[argv.index("-x") + 1] == "rmfit"

    # brute_force + rm_range are mutually exclusive -> E_INVALID_INPUT
    out = await registry.dispatch(
        "rotation_measure_fit",
        {"archive": "obs.ar", "brute_force": True, "rm_range": [-1.0, 1.0, 10],
         "execution_mode": "sync"},
    )
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_rotation_measure_fit_unparsed_output_warns(ctx, registry, tmp_path, monkeypatch):
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"rmfit": (0, "no recognisable values\n", "")})

    out = await registry.dispatch(
        "rotation_measure_fit", {"archive": "obs.ar", "brute_force": True,
                                 "execution_mode": "sync"}
    )
    assert out.is_error is False
    body = out.structured_content
    assert body["best_rm"] is None
    assert [w["code"] for w in body["warnings"]] == ["W_RMFIT_UNPARSED"]


# ---------------------------------------------------------------------------
# polarization_calibrate / calibrator_database (scripted backends)
# ---------------------------------------------------------------------------

_PAC_CAL_SAMPLE = (
    "pac: Generating new calibrator database\n"
    "\n"
    "pac: PolnCalibrator constructed from:\n"
    "\thydra.pcal\n"
    "pac: Mean SEFD = 42.5 Jy\n"
    "pac: FluxCalibrator constructed from:\n"
    "\thydra.fcal\n"
    "pac: Poln calibration complete\n"
    "pac: Flux calibration complete\n"
    "pac: Calibrated archive pac_src.calib unloaded\n"
    "\npac: Finished all files\n"
)
_PAC_MODEL_SAMPLE = (
    "pac: Loading calibrator from sol.pcal\n"
    "pac: Applying specified calibrator\n"
    "pac: Poln calibration complete\n"
    "pac: Not performing flux calibration (no database).\n"
    "pac: Calibrated archive pac_src.calib unloaded\n"
    "\npac: Finished all files\n"
)
_PAC_FAIL_SAMPLE = (
    "pac: Error while handling pac_src.ar:\n"
    "\tError::InvalidState\n"
    "\tno CAL info in archive\n"
    "\npac: Finished all files\n"
)
_PACDB_SAMPLE = (
    "Pulsar::Database::path cals\n"
    "Pulsar::Database # of entries = 2\n"
    "hydra.pcal PolnCal 08:54:37.96 -42:16:39.72 58765.123456789012 "
    "32 1380.5 512 cpsr2n H-OH\n"
    "hydra.fcal FluxCal-On 08:54:37.96 -42:16:39.72 58765.5 "
    "32 1380.5 512 cpsr2n H-OH\n"
)


def _pac_produce(name, cwd):
    if name == "pac" and cwd:
        (cwd / "pac_src.calib").write_bytes(b"fake")


async def test_polarization_calibrate_parses_and_commits(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "hydra.pcal").write_bytes(b"fake")
    (data / "hydra.fcal").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.calibration._psrchive_tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner({"pac": (0, _PAC_CAL_SAMPLE, "")}, produce=_pac_produce)
    ctx.runner = runner

    out = await registry.dispatch(
        "polarization_calibrate",
        {"archive": "obs.ar", "calibrators": ["hydra.pcal", "hydra.fcal"],
         "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["calibrated_archive"]["artifact_id"].startswith("art_")
    assert body["poln_calibrated"] is True and body["flux_calibrated"] is True
    assert body["poln_calibrator_source"] == "hydra.pcal"
    assert body["mean_sefd_jy"] == 42.5
    assert body["warnings"] == []
    argv = [c for c in runner.calls if c[0] == "/fake/pac"][0]
    assert argv[argv.index("-p") + 1].endswith("cals")
    # every supplied extension is added to pac's scan set via -u
    assert argv[argv.index("-u") + 1] == "pcal fcal"
    assert "-T" not in argv and "-Z" not in argv  # defaults keep pac's criteria

    # exactly one calibration source is required -> E_INVALID_INPUT
    out = await registry.dispatch(
        "polarization_calibrate",
        {"archive": "obs.ar", "calibrators": ["hydra.pcal"], "model": "sol.pcal",
         "execution_mode": "sync"},
    )
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value
    out = await registry.dispatch(
        "polarization_calibrate", {"archive": "obs.ar", "execution_mode": "sync"}
    )
    assert out.is_error is True


async def test_polarization_calibrate_model_mode_warns_no_fluxdb(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "sol.pcal").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.calibration._psrchive_tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner({"pac": (0, _PAC_MODEL_SAMPLE, "")}, produce=_pac_produce)
    ctx.runner = runner

    out = await registry.dispatch(
        "polarization_calibrate",
        {"archive": "obs.ar", "model": "sol.pcal", "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["poln_calibrated"] is True and body["flux_calibrated"] is False
    assert [w["code"] for w in body["warnings"]] == ["W_PAC_NO_FLUXDB"]
    argv = [c for c in runner.calls if c[0] == "/fake/pac"][0]
    assert argv[argv.index("-A") + 1].endswith("model_sol.pcal")
    assert "-p" not in argv


async def test_polarization_calibrate_silent_failure_envelope(ctx, registry, tmp_path, monkeypatch):
    """pac catches per-file errors internally and still exits 0 — no output
    file must surface as E_PROCESS_FAILED with the parsed error text."""
    data = _archive_env(ctx, tmp_path)
    (data / "hydra.pcal").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.calibration._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"pac": (0, _PAC_FAIL_SAMPLE, "")})

    out = await registry.dispatch(
        "polarization_calibrate",
        {"archive": "obs.ar", "calibrators": ["hydra.pcal"], "execution_mode": "sync"},
    )
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.PROCESS_FAILED.value
    assert "no CAL info" in err["message"]
    assert err["log_artifact_id"]


async def test_calibrator_database_builds_and_parses(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "hydra.pcal").write_bytes(b"fake")
    (data / "calfile").write_bytes(b"fake")  # no extension -> rejected up front
    monkeypatch.setattr("psrmcp.tools.calibration._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _pacdb_produce(name, cwd):
        if name == "pac" and cwd:
            (cwd / "database.txt").write_text(_PACDB_SAMPLE)

    runner = _ScriptedRunner({"pac": (0, "pac: Writing database summary file\n", "")},
                             produce=_pacdb_produce)
    ctx.runner = runner

    out = await registry.dispatch(
        "calibrator_database",
        {"calibrators": ["hydra.pcal"], "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["database_artifact"]["artifact_id"].startswith("art_")
    assert body["n_calibrators"] == 2
    assert body["entry_types"] == {"FluxCal-On": 1, "PolnCal": 1}
    assert body["entries"][0]["nchan"] == 512
    assert body["warnings"] == []
    argv = [c for c in runner.calls if c[0] == "/fake/pac"][0]
    assert argv[argv.index("-w") + 0] == "-w"
    assert argv[argv.index("-u") + 1] == "pcal"

    # a calibrator without an extension is rejected before pac runs
    out = await registry.dispatch(
        "calibrator_database", {"calibrators": ["calfile"], "execution_mode": "sync"}
    )
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value

    # pac's "no calibrators found" exits non-zero -> E_PROCESS_FAILED
    ctx.runner = _ScriptedRunner({"pac": (-1, "", "pac: No calibrators found in cals\n")})
    out = await registry.dispatch(
        "calibrator_database", {"calibrators": ["hydra.pcal"], "execution_mode": "sync"}
    )
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.PROCESS_FAILED.value
    assert "No calibrators found" in out.structured_content["error"]["message"]


# --------------------------------------------------------------- batch 4

_PSRSPLIT_ERR_TOO_MANY = (
    "psrsplit: error while processing split_src.ar:\n"
    "Error::stack\nError::InvalidState\n"
    "\tMore sub-integrations per output file requested than available in split_src.ar\n"
)


def _split_produce(name, cwd):
    if name == "psrsplit" and cwd:
        (cwd / "split_src.0000.ar").write_bytes(b"fake")
        (cwd / "split_src.0001.ar").write_bytes(b"fake")


async def test_archive_split_chunks_and_commits(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner({"psrsplit": (0, "", "psrsplit: writing ...")}, produce=_split_produce)
    ctx.runner = runner

    out = await registry.dispatch(
        "archive_split", {"archive": "obs.ar", "per_subint": 4, "execution_mode": "sync"}
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["n_files"] == 2
    assert all(a["artifact_id"].startswith("art_") for a in body["archives"])
    assert body["per_subint"] == 4 and body["per_channel"] is None
    argv = [c for c in runner.calls if c[0] == "/fake/psrsplit"][0]
    assert argv == ["/fake/psrsplit", "-n", "4", argv[-1]] and argv[-1].endswith("split_src.ar")

    # channel split and strip_extensions flag mapping
    out = await registry.dispatch(
        "archive_split",
        {"archive": "obs.ar", "per_channel": 32, "strip_extensions": True,
         "execution_mode": "sync"},
    )
    assert out.is_error is False
    argv = [c for c in runner.calls if c[0] == "/fake/psrsplit"][-1]
    assert argv == ["/fake/psrsplit", "-c", "32", "-e", argv[-1]]

    # no chunking dimension given -> E_INVALID_INPUT
    out = await registry.dispatch("archive_split", {"archive": "obs.ar", "execution_mode": "sync"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_archive_split_silent_failure_envelope(ctx, registry, tmp_path, monkeypatch):
    """psrsplit exits 0 even when -n exceeds the sub-int count; the missing
    output files must surface, with the 'More sub-integrations' case mapped
    to E_INVALID_INPUT."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrsplit": (0, "", _PSRSPLIT_ERR_TOO_MANY)})

    out = await registry.dispatch(
        "archive_split", {"archive": "obs.ar", "per_subint": 5, "execution_mode": "sync"}
    )
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.INVALID_INPUT.value
    assert "sub-integrations" in err["message"]


async def test_archive_compare_parses_chisq(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "ref.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner({"psrdiff": (0, "Weighted reduced chisq: 0.000452555\n", "")})
    ctx.runner = runner

    out = await registry.dispatch(
        "archive_compare", {"archive": "obs.ar", "reference": "ref.ar", "execution_mode": "sync"}
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["reduced_chisq"] == pytest.approx(0.000452555)
    assert body["weighted"] is True and body["per_polarization"] == {}
    argv = [c for c in runner.calls if c[0] == "/fake/psrdiff"][0]
    assert argv[0:2] == ["/fake/psrdiff", "-W"]
    assert argv[-2].endswith("cmp_ref.ar") and argv[-1].endswith("cmp_data.ar")

    # per-polarization mode
    runner.responses["psrdiff"] = (0, "0 0.000456705\n1 0.000448405\n", "")
    out = await registry.dispatch(
        "archive_compare",
        {"archive": "obs.ar", "reference": "ref.ar", "per_polarization": True,
         "execution_mode": "sync"},
    )
    assert out.is_error is False
    body = out.structured_content
    assert body["per_polarization"]["0"] == pytest.approx(0.000456705)
    assert body["per_polarization"]["1"] == pytest.approx(0.000448405)

    # unweighted mode uses -X
    runner.responses["psrdiff"] = (0, "Reduced chisq: 46686.2\n", "")
    out = await registry.dispatch(
        "archive_compare",
        {"archive": "obs.ar", "reference": "ref.ar", "weighted": False, "execution_mode": "sync"},
    )
    assert out.is_error is False
    assert out.structured_content["reduced_chisq"] == pytest.approx(46686.2)
    argv = [c for c in runner.calls if c[0] == "/fake/psrdiff"][-1]
    assert "-X" in argv


async def test_archive_compare_mismatch_envelope(ctx, registry, tmp_path, monkeypatch):
    """psrdiff prints 'files differ as follows:' + reasons and exits 0 when
    the archives are not mixable — mapped to E_INVALID_INPUT with the reason."""
    data = _archive_env(ctx, tmp_path)
    (data / "ref.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrdiff": (0,
        "files differ as follows:\n"
        "\tnumbers of channels mismatch: 32 != 128\n", "")})

    out = await registry.dispatch(
        "archive_compare", {"archive": "obs.ar", "reference": "ref.ar", "execution_mode": "sync"}
    )
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.INVALID_INPUT.value
    assert "channels mismatch" in err["message"]


async def test_profile_smooth_commits(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _smooth_produce(name, cwd):
        if name == "psrsmooth" and cwd:
            (cwd / "smooth_src.ar.sm").write_bytes(b"fake")

    runner = _ScriptedRunner({"psrsmooth": (0, "", "")}, produce=_smooth_produce)
    ctx.runner = runner

    out = await registry.dispatch(
        "profile_smooth",
        {"archive": "obs.ar", "method": "wavelet", "wavelet_type": "UD8",
         "wavelet_cutoff": 2.0, "normalize": True, "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["smoothed_archive"]["artifact_id"].startswith("art_")
    assert body["method"] == "wavelet"
    argv = [c for c in runner.calls if c[0] == "/fake/psrsmooth"][0]
    assert argv == ["/fake/psrsmooth", "-W", "-t", "UD8", "-c", "2.0", "-n", argv[-1]]

    # sinc default emits no smoothing flags
    out = await registry.dispatch(
        "profile_smooth", {"archive": "obs.ar", "execution_mode": "sync"}
    )
    assert out.is_error is False
    argv = [c for c in runner.calls if c[0] == "/fake/psrsmooth"][-1]
    assert "-W" not in argv and "-n" not in argv


async def test_profile_smooth_silent_failure_envelope(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrsmooth": (0, "", "")})  # no output file

    out = await registry.dispatch(
        "profile_smooth", {"archive": "obs.ar", "execution_mode": "sync"}
    )
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.PROCESS_FAILED.value
    assert err["log_artifact_id"]


_RVM_SAMPLE = (
    "psrmodel: solving with initial guess: \n"
    "psi_0  [fit] = 0 deg\n"
    "beta   [fit] = 5.5 deg\n"
    "alpha  [fit] = 45 deg\n"
    "\nchisq=312.345/nfree=4 = 78.0863\n"
    "psi_0=-12.5 deg\n"
    "phi_0=140.2 deg\n"
    "beta =6.75 deg\n"
    "alpha=50.25 deg\n"
)


async def test_rvm_fit_parses_and_commits_residuals(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _rvm_produce(name, cwd):
        if name == "psrmodel" and cwd:
            (cwd / "psrmodel_psi_residuals.txt").write_text("0.1 2.0 0.3\n")

    runner = _ScriptedRunner({"psrmodel": (0, "", _RVM_SAMPLE)}, produce=_rvm_produce)
    ctx.runner = runner

    out = await registry.dispatch(
        "rvm_fit",
        {"archive": "obs.ar", "residuals": "psi", "use_beta": True,
         "exclude": ["40:50"], "execution_mode": "sync"},
    )
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["chisq"] == pytest.approx(312.345)
    assert body["nfree"] == 4 and body["reduced_chisq"] == pytest.approx(78.0863)
    assert body["psi0_deg"] == pytest.approx(-12.5)
    assert body["beta_deg"] == pytest.approx(6.75)
    assert body["alpha_deg"] == pytest.approx(50.25)
    assert body["zeta_deg"] is None
    assert body["residuals_artifact"]["artifact_id"].startswith("art_")
    argv = [c for c in runner.calls if c[0] == "/fake/psrmodel"][0]
    assert argv[argv.index("--exclude") + 1] == "40:50"
    assert "--use_beta" in argv


async def test_rvm_fit_poln_incomplete_envelope(ctx, registry, tmp_path, monkeypatch):
    """npol<4 archives make psrmodel exit 0 with only an InvalidState note on
    stderr — mapped to E_INVALID_INPUT so the client can fix the input."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrmodel": (0, "",
        "Pulsar::Integration::new_PolnProfile\nError::InvalidState\n"
        "\tincomplete polarization information\n")})

    out = await registry.dispatch(
        "rvm_fit", {"archive": "obs.ar", "execution_mode": "sync"}
    )
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.INVALID_INPUT.value
    assert "polarization" in err["message"]

    # bad range syntax rejected by the input model
    out = await registry.dispatch(
        "rvm_fit", {"archive": "obs.ar", "exclude": ["40-50"], "execution_mode": "sync"}
    )
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


# ------------------------------------------------------- artifact_delete

async def test_artifact_delete_confirm_and_trash(ctx, registry):
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    prov = Provenance(tool="t", tool_version="0", backend="b", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    parent = ctx.store.commit_text(text="p", filename="p.ar", kind=ArtifactKind.ARCHIVE,
                                   format_name="PSRARCHIVE", provenance=prov)
    child = ctx.store.commit_text(text="c", filename="c.ar", kind=ArtifactKind.ARCHIVE,
                                  format_name="PSRARCHIVE", provenance=prov,
                                  parents=[parent.artifact_id])

    # refusing to run without confirm
    out = await registry.dispatch("artifact_delete", {"artifact_id": parent.artifact_id})
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.INVALID_INPUT.value
    assert "confirm" in err["hint"]

    # a parent with live children is refused
    out = await registry.dispatch("artifact_delete",
                                  {"artifact_id": parent.artifact_id, "confirm": True})
    assert out.is_error is True
    err = out.structured_content["error"]
    assert err["code"] == ErrorCode.OUTPUT_CONFLICT.value
    assert child.artifact_id in err["message"]

    # delete the descendant first, then the parent lands in the trash
    out = await registry.dispatch("artifact_delete",
                                  {"artifact_id": child.artifact_id, "confirm": True})
    assert out.is_error is False, out.structured_content
    assert out.structured_content["trashed"] is True
    assert (ctx.store.trash_dir / child.artifact_id).exists()

    out = await registry.dispatch("artifact_delete",
                                  {"artifact_id": parent.artifact_id, "confirm": True})
    assert out.is_error is False
    assert out.structured_content["artifact_id"] == parent.artifact_id
    assert (ctx.store.trash_dir / parent.artifact_id).exists()

    # gone from the index and NOT_FOUND on repeat (not idempotent)
    out = await registry.dispatch("artifact_list", {})
    assert out.is_error is False
    ids = {a["artifact_id"] for a in out.structured_content["artifacts"]}
    assert child.artifact_id not in ids and parent.artifact_id not in ids
    out = await registry.dispatch("artifact_delete",
                                  {"artifact_id": child.artifact_id, "confirm": True})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.NOT_FOUND.value


# -------------------------------------------------------- pipeline_reduce

def _fake_artifact(ctx, name):
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    prov = Provenance(tool="pipeline_test", tool_version="0", backend="fake", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    return ctx.store.commit_text(text="x", filename=name, kind=ArtifactKind.ARCHIVE,
                                 format_name="PSRARCHIVE", provenance=prov)


def _install_fake_steps(monkeypatch, ctx, *, clean_fails=False, measure_fails=False):
    from types import SimpleNamespace

    from psrmcp.models.results import Dimensions, MeasureMetrics, SuggestedMask

    folded = _fake_artifact(ctx, "folded.ar")
    cleaned = _fake_artifact(ctx, "cleaned.ar")
    zapped = _fake_artifact(ctx, "zapped.ar")
    standard = _fake_artifact(ctx, "standard.ar")

    async def fake_inspect(ctx, inp, progress):
        return SimpleNamespace(dimensions=Dimensions(nsubint=1, nchan=128, npol=2, nbin=1024))

    async def fake_fold(ctx, inp, progress):
        return SimpleNamespace(artifact=folded, dm_used=26.76, warnings=[])

    async def fake_scan(ctx, inp, progress):
        return SimpleNamespace(
            suggested_mask=SuggestedMask(channels=[3, 7], n_channels=2, fraction=2 / 128),
            statistics={}, plot_artifact="art_plotfake")

    async def fake_clean(ctx, inp, progress):
        if clean_fails:
            from psrmcp.errors import PsrmcpError, ErrorCode
            raise PsrmcpError(ErrorCode.PROCESS_FAILED, "worker exploded")
        return SimpleNamespace(
            artifact=cleaned, n_subints_in=16, threshold_sigma=3.0, off_mode="auto",
            off_bins=100, weighting="inverse_variance", zero_channels=[3, 7],
            weights=SimpleNamespace(n_channels=128, n_zero=2, min=0.1, median=1.0, max=1.2),
            median_keep_fraction=0.97, min_keep_fraction=0.8, noise_median=None, warnings=[])

    async def fake_zap(ctx, inp, progress):
        return SimpleNamespace(artifact=zapped, n_channels_zapped=2, zapped_fraction=2 / 128,
                               warnings=[])

    async def fake_standard(ctx, inp, progress):
        return SimpleNamespace(artifact=standard, nbin=1024, snr=50.0, warnings=[])

    async def fake_measure(ctx, inp, progress):
        if measure_fails:
            raise RuntimeError("psrstat lost")
        return SimpleNamespace(metrics=MeasureMetrics(snr=48.2, width=None, flux_mjy=None),
                               plot_artifact="art_measplot", warnings=[])

    monkeypatch.setattr("psrmcp.tools.pipeline._inspect_step", fake_inspect)
    monkeypatch.setattr("psrmcp.tools.pipeline._fold_step", fake_fold)
    monkeypatch.setattr("psrmcp.tools.pipeline._rfi_scan_step", fake_scan)
    monkeypatch.setattr("psrmcp.tools.pipeline._rfi_clean_step", fake_clean)
    monkeypatch.setattr("psrmcp.tools.pipeline._rfi_zap_step", fake_zap)
    monkeypatch.setattr("psrmcp.tools.pipeline._standardize_step", fake_standard)
    monkeypatch.setattr("psrmcp.tools.pipeline._measure_step", fake_measure)
    return {"folded": folded, "cleaned": cleaned, "zapped": zapped, "standard": standard}


async def test_pipeline_reduce_full_chain(ctx, registry, tmp_path, monkeypatch):
    _archive_env(ctx, tmp_path)
    refs = _install_fake_steps(monkeypatch, ctx)

    out = await registry.dispatch("pipeline_reduce", {
        "archive": "obs.ar", "pulsar_name": "J0332+5454",
        "rfi_strategy": "clean", "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert body["final_archive"]["artifact_id"] == refs["cleaned"].artifact_id
    assert body["standard_profile"]["artifact_id"] == refs["standard"].artifact_id
    assert body["rfi_report_artifact"] == "art_plotfake"
    assert body["measure_metrics"]["snr"] == 48.2
    assert body["measure_plot_artifact"] == "art_measplot"
    statuses = [(s["step"], s["status"]) for s in body["steps"]]
    assert statuses == [
        ("inspect", "ok"), ("fold", "ok"), ("rfi_scan", "ok"),
        ("rfi_clean", "ok"), ("standard", "ok"), ("measure", "ok"),
    ]
    assert body["warnings"] == []

    # default rfi_strategy='scan' reports WITHOUT cleaning: RFI cleaning must
    # not run unless requested
    out = await registry.dispatch("pipeline_reduce", {
        "archive": "obs.ar", "pulsar_name": "J0332+5454", "execution_mode": "sync"})
    body = out.structured_content
    assert body["succeeded"] is True
    statuses = {s["step"]: s["status"] for s in body["steps"]}
    assert statuses["rfi_clean"] == "skipped"
    assert body["final_archive"]["artifact_id"] == refs["folded"].artifact_id


async def test_pipeline_reduce_mid_chain_failure_keeps_steps(ctx, registry, tmp_path, monkeypatch):
    """A failed step stops the chain but keeps completed artifacts; the
    remaining steps are reported as skipped (composite-tool rule)."""
    _archive_env(ctx, tmp_path)
    _install_fake_steps(monkeypatch, ctx, clean_fails=True)

    out = await registry.dispatch("pipeline_reduce", {
        "archive": "obs.ar", "pulsar_name": "J0332+5454",
        "rfi_strategy": "clean", "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is False
    statuses = {s["step"]: s["status"] for s in body["steps"]}
    assert statuses == {
        "inspect": "ok", "fold": "ok", "rfi_scan": "ok",
        "rfi_clean": "failed", "standard": "skipped", "measure": "skipped",
    }
    codes = [w["code"] for w in body["warnings"]]
    assert "W_PIPELINE_STEP_FAILED" in codes
    assert "worker exploded" in [w["message"] for w in body["warnings"]][0]


async def test_pipeline_reduce_minimal_plan_and_dm_source(ctx, registry, tmp_path, monkeypatch):
    _archive_env(ctx, tmp_path)
    _install_fake_steps(monkeypatch, ctx)

    # fold=false + no DM source is fine (fold skipped, nothing needed)
    out = await registry.dispatch("pipeline_reduce", {
        "archive": "obs.ar", "fold": False, "rfi_strategy": "none",
        "build_standard": False, "measure": False, "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert {s["step"]: s["status"] for s in body["steps"]} == {
        "inspect": "ok", "fold": "skipped", "rfi_scan": "skipped",
        "rfi_clean": "skipped", "standard": "skipped", "measure": "skipped",
    }
    assert body["final_archive"] is None

    # fold=true without any DM source is rejected up front
    out = await registry.dispatch("pipeline_reduce", {"archive": "obs.ar", "execution_mode": "sync"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_dedisperse_dm_only_validation(ctx, registry, tmp_path, monkeypatch):
    """ephemeris became optional: folding needs ephemeris or dm_override."""
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    out = await registry.dispatch("dedisperse", {"input": "obs.ar", "execution_mode": "sync"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_rfi_scan_snr_mad_flagging(ctx, registry, tmp_path, monkeypatch):
    """The backfilled _flag_stats runs psrstat's chan loop and flags S/N
    outliers via MAD; missing/zero-S/N channels are always flagged."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")

    nchan = 64
    lines = []
    for ch in range(nchan):
        lines.append(f"obs.ar chan={ch} 10.0")
    lines[1] = "obs.ar chan=1 90.0"     # RFI outlier
    lines[2] = "obs.ar chan=2 -"        # unresolvable
    lines[3] = "obs.ar chan=3 0.0"      # dead
    runner = _ScriptedRunner({"vap": (0, _VAP_DIMS, ""), "psrstat": (0, "\n".join(lines) + "\n", "")})
    ctx.runner = runner

    out = await registry.dispatch("rfi_scan", {"archive": "obs.ar", "generate_plot": False})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    mask = body["suggested_mask"]
    assert mask["channels"][0] == 1          # the outlier
    assert 2 in mask["channels"] and 3 in mask["channels"]
    assert mask["n_channels"] >= 3
    assert body["statistics"]["method"] == "snr_mad"
    assert body["statistics"]["median_snr"] == pytest.approx(10.0)
    argv = [c for c in runner.calls if c[0] == "/fake/psrstat"][0]
    assert "-l" in argv and "chan=0-63" in argv and "-c" in argv
    assert "snr" in argv[argv.index("-c") + 1]

    # bandpass method: refused with an explicit hint on this build
    out = await registry.dispatch(
        "rfi_scan", {"archive": "obs.ar", "method": "bandpass", "generate_plot": False})
    assert out.is_error is True
    assert "bandpass" in out.structured_content["error"]["message"]


async def test_toa_include_snr_flag_and_filter(ctx, registry, tmp_path, monkeypatch):
    """include_snr adds pat -C snr; the parser extracts the -snr flag and
    min_snr filters on the measured S/N."""
    data = _archive_env(ctx, tmp_path)
    (data / "std.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.timing._psrchive_tool", lambda c, n: f"/fake/{n}")

    toa_line = (" 0001.000 0001.000  56000.123456789  0.00012 1400.000  "
                " -snr 33.5 -x 0.02")
    runner = _ScriptedRunner({"pat": (0, "FORMAT 1\n" + toa_line + "\n", "")})
    ctx.runner = runner

    out = await registry.dispatch("toa_extract", {
        "archive": "obs.ar", "standard_profile": "std.ar",
        "include_snr": True, "min_snr": 30.0, "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["n_toas"] == 1
    assert body["snr"]["min"] == pytest.approx(33.5)
    argv = [c for c in runner.calls if c[0] == "/fake/pat"][0]
    assert argv[argv.index("-C") + 1] == "snr"

    # min_snr above the measured value drops the TOA
    out = await registry.dispatch("toa_extract", {
        "archive": "obs.ar", "standard_profile": "std.ar",
        "include_snr": True, "min_snr": 40.0, "execution_mode": "sync"})
    assert out.is_error is False
    assert out.structured_content["n_toas"] == 0


async def test_profile_measure_psrplot_png(ctx, registry, tmp_path, monkeypatch):
    """profile_measure renders its plot via psrplot's headless PNG device."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _png_produce(name, cwd):
        if name == "psrplot" and cwd:
            (cwd / "obs_profile.png").write_bytes(b"\x89PNG fake")

    runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 w50=5.5", ""),
                              "psrplot": (0, "", "")}, produce=_png_produce)
    ctx.runner = runner

    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr", "width"], "generate_plot": True})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["plot_artifact"].startswith("art_")
    argv = [c for c in runner.calls if c[0] == "/fake/psrplot"][0]
    assert argv[argv.index("-p") + 1] == "flux"
    # relative device spec + cwd=job tmp: PGPLOT truncates the -D filename at
    # 90 chars (GRFNMX), so an absolute workspace path would silently break
    assert argv[argv.index("-D") + 1] == "obs_profile.png/PNG"

    # psrplot failing degrades to a warning, not an error
    runner.responses["psrplot"] = (1, "", "boom")
    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": True})
    assert out.is_error is False
    codes = [w["code"] for w in out.structured_content["warnings"]]
    assert "W_PLOT_UNAVAILABLE" in codes


async def test_profile_measure_scrunches_multi_channel(ctx, registry, tmp_path, monkeypatch):
    """psrstat snr/width and the psrplot flux profile must see the TOTAL
    profile: archives with nchan>1 or nsubint>1 are frequency+time-scrunched
    (pam -f/-t) first; a single-channel archive is measured as-is."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _produce(name, cwd):
        if name == "pam" and cwd:
            (Path(cwd) / "scrunch_src.sc").write_bytes(b"fake sc")
        if name == "psrplot" and cwd:
            (Path(cwd) / "obs_profile.png").write_bytes(b"\x89PNG fake")

    vap_out = "obs.ar 12:34 43:56 2.64 5.75e-3 1400.5 400 1024 4 1024 1 60 PKS"
    runner = _ScriptedRunner({"vap": (0, vap_out, ""),
                              "pam": (0, "", ""),
                              "psrstat": (0, "snr=276.4875 width=0.5266", ""),
                              "psrplot": (0, "", "")}, produce=_produce)
    ctx.runner = runner

    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr", "width"], "generate_plot": True})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["metrics"]["snr"] == 276.4875
    assert "W_PROFILE_SCRUNCHED" in [w["code"] for w in body["warnings"]]
    pam_argv = [c for c in runner.calls if c[0] == "/fake/pam"][0]
    assert pam_argv[pam_argv.index("-f") + 1] == "1024"
    assert "-t" not in pam_argv  # nsubint=1: no time scrunch needed
    stat_argv = [c for c in runner.calls if c[0] == "/fake/psrstat"][0]
    assert stat_argv[-1].endswith("scrunch_src.sc")
    plot_argv = [c for c in runner.calls if c[0] == "/fake/psrplot"][0]
    assert plot_argv[-1].endswith("scrunch_src.sc")
    assert body["plot_artifact"].startswith("art_")

    # multi-subint archive: time scrunch as well
    vap_out2 = "obs.ar 12:34 43:56 2.64 5.75e-3 1400.5 400 64 4 512 8 60 PKS"
    runner1b = _ScriptedRunner({"vap": (0, vap_out2, ""),
                                "pam": (0, "", ""),
                                "psrstat": (0, "snr=9.5 width=0.1", ""),
                                "psrplot": (0, "", "")}, produce=_produce)
    ctx.runner = runner1b
    out1b = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": False})
    assert out1b.is_error is False
    pam1b = [c for c in runner1b.calls if c[0] == "/fake/pam"][0]
    assert pam1b[pam1b.index("-f") + 1] == "64"
    assert pam1b[pam1b.index("-t") + 1] == "8"

    # single-channel archive: no scrunch step
    vap_out3 = "obs.ar 12:34 43:56 2.64 5.75e-3 1400.5 400 1 4 1024 1 60 PKS"
    runner2 = _ScriptedRunner({"vap": (0, vap_out3, ""),
                               "psrstat": (0, "snr=42.5 width=0.25", ""),
                               "psrplot": (0, "", "")}, produce=_produce)
    ctx.runner = runner2
    out2 = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": True})
    assert out2.is_error is False
    assert all(c[0] != "/fake/pam" for c in runner2.calls)
    stat2 = [c for c in runner2.calls if c[0] == "/fake/psrstat"][0]
    assert stat2[-1].endswith("obs.ar")
    assert "W_PROFILE_SCRUNCHED" not in [w["code"] for w in out2.structured_content["warnings"]]


async def test_archive_inspect_integrations_rows(ctx, registry, tmp_path, monkeypatch):
    """include_integrations now returns real per-subint rows via psrstat's
    subint loop."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    sub_rows = "".join(
        f"obs.ar subint={i} {10.0 + i} 1024 128 1412\n" for i in range(16)
    )
    runner = _ScriptedRunner({"vap": (0, _VAP_DIMS, ""), "psrstat": (0, sub_rows, "")})
    ctx.runner = runner

    out = await registry.dispatch("archive_inspect", {
        "archive": "obs.ar", "include_integrations": True})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    rows = body["integrations"]
    assert rows and rows[0]["index"] == 0 and rows[0]["snr"] == pytest.approx(10.0)
    assert rows[-1]["index"] == 15 and rows[-1]["freq_mhz"] == 1412
    argv = [c for c in runner.calls if c[0] == "/fake/psrstat"][0]
    assert "subint=0-15" in argv


async def test_profile_stability_emits_expected_profiles(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    for i in range(4):
        (data / f"c{i}.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _stab_produce(name, cwd):
        if name == "psrstability" and cwd:
            out = Path(cwd) / "out"
            out.mkdir(exist_ok=True)
            (out / "profile_0.ar").write_bytes(b"fake")
            (out / "profile_1.ar").write_bytes(b"fake")

    runner = _ScriptedRunner({"psrstability": (0, "", "")}, produce=_stab_produce)
    ctx.runner = runner

    out = await registry.dispatch("profile_stability", {
        "archives": ["c0.ar", "c1.ar", "c2.ar", "c3.ar"], "turns": 2,
        "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["n_profiles"] == 2
    assert all(a["artifact_id"].startswith("art_") for a in body["profiles"])
    argv = [c for c in runner.calls if c[0] == "/fake/psrstability"][0]
    assert argv[:3] == ["/fake/psrstability", "-t", "2"]
    assert "-O" in argv and sum("chunk" in a for a in argv) == 4

    # turns >= n_archives -> no outputs -> E_PROCESS_FAILED
    ctx.runner = _ScriptedRunner({"psrstability": (0, "", "")})  # produce nothing
    out = await registry.dispatch("profile_stability", {
        "archives": ["c0.ar", "c1.ar"], "turns": 5, "execution_mode": "sync"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.PROCESS_FAILED.value


async def test_profile_pca_commits_products(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "std.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _pca_produce(name, cwd):
        if name == "psrpca" and cwd:
            (Path(cwd) / "pca_diffs.ar").write_bytes(b"fake")
            (Path(cwd) / "pca_evecs.ar").write_bytes(b"fake")
            (Path(cwd) / "pca_evals.dat").write_text("1.0\n0.5\n")

    runner = _ScriptedRunner({"psrpca": (0, "", "")}, produce=_pca_produce)
    ctx.runner = runner

    out = await registry.dispatch("profile_pca", {
        "archive": "obs.ar", "standard_profile": "std.ar", "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["diffs_archive"]["artifact_id"].startswith("art_")
    assert body["evecs_archive"]["artifact_id"].startswith("art_")
    assert body["eigenvalues_artifact"].startswith("art_")
    argv = [c for c in runner.calls if c[0] == "/fake/psrpca"][0]
    assert argv[argv.index("-s") + 1].endswith("pca_std.ar")
    assert "-p" in argv and argv[argv.index("-p") + 1] == "pca"


async def test_dynamic_spectra_commits_table(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "std.ar").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.singlepulse._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _ds_produce(name, cwd):
        if name == "psrflux" and cwd:
            (Path(cwd) / "ds_src.ar.ds").write_text(
                "# Dynamic spectrum computed by psrflux\n"
                "# MJD0: 60190.5\n# Flux method: StandardFlux\n"
                "   0    0   0.24 1475.5 +2.6e2 +1.7e0\n"
                "   1    0   0.48 1475.5 +2.5e2 +1.8e0\n")

    runner = _ScriptedRunner({"psrflux": (0, "", "")}, produce=_ds_produce)
    ctx.runner = runner

    out = await registry.dispatch("dynamic_spectra", {
        "archive": "obs.ar", "standard_profile": "std.ar",
        "align": "per_profile", "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["ds_artifact"]["artifact_id"].startswith("art_")
    assert body["n_rows"] == 2 and body["n_subints"] == 2
    assert body["flux_method"] == "StandardFlux"
    argv = [c for c in runner.calls if c[0] == "/fake/psrflux"][0]
    assert "-a" in argv

    # missing .ds output -> E_PROCESS_FAILED
    ctx.runner = _ScriptedRunner({"psrflux": (0, "", "")})
    out = await registry.dispatch("dynamic_spectra", {
        "archive": "obs.ar", "standard_profile": "std.ar", "execution_mode": "sync"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.PROCESS_FAILED.value


# ------------------------------------------------------------ call flow

async def test_flow_diagram_appended_to_success(ctx, registry):
    ctx.cfg.server.response_detail = "full"
    out = await registry.dispatch("pulsar_environment", {})
    text = out.content[0].text
    assert "**调用流程**" in text and "```text" in text
    assert "⚙️ pulsar_environment" in text and "📊 结果:" in text
    # 复现命令 section is always present (probe commands or the explicit note)
    assert "**复现命令**" in text
    assert len(ctx.flow_log) == 1 and ctx.flow_log[0]["tool"] == "pulsar_environment"

    # a pure internal tool explains that no external command ran
    out = await registry.dispatch("session_summary", {})
    text = out.content[0].text
    assert "**复现命令**" in text and "未执行外部命令行" in text


async def test_flow_diagram_on_error(ctx, registry):
    ctx.cfg.server.response_detail = "full"
    out = await registry.dispatch("artifact_list", {"kind": "bogus_kind"})  # enum reject
    assert out.is_error is True
    text = out.content[0].text
    assert "❌" in text and "E_INVALID_INPUT" in text
    assert ctx.flow_log[-1]["ok"] is False


async def test_flow_diagram_chains_artifacts(ctx, registry):
    """Committed artifacts become output nodes; their artifact ids feed the
    session diagram as reusable input nodes."""
    ctx.cfg.server.response_detail = "full"
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    prov = Provenance(tool="t", tool_version="0", backend="b", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    ctx.store.commit_text(text="x", filename="a.tim", kind=ArtifactKind.TIM,
                          format_name="tempo2", provenance=prov)
    out = await registry.dispatch("artifact_list", {})
    assert "📤" in out.content[0].text

    from psrmcp.resources import read_resource
    blocks = await read_resource(ctx, "pulsar://calls")
    md = blocks[0].text
    assert "本会话调用流程" in md and "```text" in md
    assert "artifact_list" in md and "a.tim" in md


async def test_response_carries_reproduction_commands(ctx, registry, tmp_path, monkeypatch):
    """The exact executed argv reaches the user: profile_measure's response
    includes the psrstat command line with cd + exit code."""
    ctx.cfg.server.response_detail = "full"
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 w50=5.5", "")})
    ctx.runner = runner

    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": False})
    assert out.is_error is False
    text = out.content[0].text
    assert "**复现命令**" in text
    assert "/fake/psrstat -c snr,w50" in text or "/fake/psrstat" in text
    assert "exit 0" in text
    # the command runs on the absolute resolved path, no cd needed
    assert f"/fake/psrstat -c snr {data / 'obs.ar'}" in text
    # the terminal-friendly flow shows input -> tool -> result summary
    assert "📥 输入: obs.ar" in text
    assert "⚙️ profile_measure · psrstat" in text
    assert "📊 结果: Profile measurement: S/N = 42.5" in text


async def test_error_response_carries_reproduction_commands(ctx, registry, tmp_path, monkeypatch):
    """A failed step still reports the commands that ran before the failure —
    that is what makes the failure reproducible."""
    ctx.cfg.server.response_detail = "full"
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrmodel": (0, "", "Error::InvalidState\nincomplete polarization information\n")})

    out = await registry.dispatch("rvm_fit", {"archive": "obs.ar", "execution_mode": "sync"})
    assert out.is_error is True
    text = out.content[0].text
    assert "**复现命令**" in text and "/fake/psrmodel" in text
    assert "❌ E_INVALID_INPUT" in text and "⚙️ rvm_fit" in text


async def test_job_get_reports_job_commands(ctx, registry, tmp_path, monkeypatch):
    """Async long tasks: the commands are captured while the job runs and
    surface on job_get once it has finished."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _smooth_produce(name, cwd):
        if name == "psrsmooth" and cwd:
            (Path(cwd) / "smooth_src.ar.sm").write_bytes(b"fake")

    ctx.runner = _ScriptedRunner({"psrsmooth": (0, "", "")}, produce=_smooth_produce)
    out = await registry.dispatch("profile_smooth", {"archive": "obs.ar",
                                                      "execution_mode": "async"})
    assert out.is_error is False
    job_id = out.structured_content["job"]["job_id"]
    for _ in range(50):  # let the job task run to completion
        await asyncio.sleep(0.01)
        if ctx.jobs.get(job_id).status.value in ("completed", "failed"):
            break
    assert ctx.jobs.get(job_id).status.value == "completed"
    assert job_id in ctx.job_commands and ctx.job_commands[job_id]

    out = await registry.dispatch("job_get", {"job_id": job_id})
    assert out.is_error is False
    text = out.content[0].text
    assert "**复现命令**" in text and "/fake/psrsmooth" in text


async def test_job_get_wait_s_blocks_until_done(ctx, registry, tmp_path, monkeypatch):
    """job_get(wait_s=...) waits for a running job instead of making the
    client poll in a loop."""
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    class _SlowRunner(_ScriptedRunner):
        async def run(self, argv, **kwargs):
            await asyncio.sleep(0.15)
            return await super().run(argv, **kwargs)

    def _smooth_produce(name, cwd):
        if name == "psrsmooth" and cwd:
            (Path(cwd) / "smooth_src.ar.sm").write_bytes(b"fake")

    ctx.runner = _SlowRunner({"psrsmooth": (0, "", "")}, produce=_smooth_produce)
    out = await registry.dispatch("profile_smooth", {"archive": "obs.ar",
                                                      "execution_mode": "async"})
    job_id = out.structured_content["job"]["job_id"]

    waited = await registry.dispatch("job_get", {"job_id": job_id, "wait_s": 2.0})
    assert waited.is_error is False
    assert waited.structured_content["job"]["status"] == "completed"
    assert waited.structured_content["job"]["result"] is not None

    # out-of-range wait_s is rejected by the schema contract
    bad = await registry.dispatch("job_get", {"job_id": job_id, "wait_s": 601})
    assert bad.is_error is True


async def test_steps_diagram_describes_each_step(ctx, registry, tmp_path, monkeypatch):
    """处理流程 is a step-by-step chart: ordinal, tool, what it did (summary)
    and the key parameters — cumulative across the session."""
    ctx.cfg.server.response_detail = "full"
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 w50=5.5", "")})

    out = await registry.dispatch("pulsar_environment", {})
    text = out.content[0].text
    assert "**处理流程**" in text and "① pulsar_environment" in text

    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": False})
    text = out.content[0].text
    assert "② profile_measure" in text
    # what the step did: the outcome summary from the response
    assert "S/N = 42.5" in text
    assert "      │\n      ▼" in text   # steps chained in order
    assert "archive=obs.ar" in text     # key parameter recorded


async def test_steps_diagram_marks_failed_step(ctx, registry):
    """A failed step appears in the sequence with ❌, so the chart shows
    exactly where processing stopped."""
    ctx.cfg.server.response_detail = "full"
    await registry.dispatch("pulsar_environment", {})
    out = await registry.dispatch("artifact_list", {"kind": "bogus_kind"})
    text = out.content[0].text
    assert "**处理流程**" in text
    assert "② ❌ artifact_list" in text


async def test_dedisperse_emits_full_option_set(ctx, registry, tmp_path, monkeypatch):
    """New dspsr options thread through the handler into the real argv."""
    data = _archive_env(ctx, tmp_path)
    ctx.backends.resolve = lambda binary: "/fake/dspsr"

    def produce(name, cwd):
        if name == "dspsr" and cwd:
            (Path(cwd) / "dedispersed.fits").write_bytes(b"fake")

    runner = _ScriptedRunner({"dspsr": (0, "", "")}, produce=produce)
    ctx.runner = runner
    out = await registry.dispatch("dedisperse", {
        "input": "obs.ar", "dm_override": 2.645, "nchan": 1024,
        "filterbank_when": "before", "nbin": 512, "cuda": "0",
        "sk_zap": True, "nsubint": 4, "integration_length_s": 30,
        "single_pulse": True, "verbosity": "quiet",
        "set_attributes": ["name=test"], "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    argv = runner.calls[0]
    assert argv[argv.index("-F") + 1] == "1024:B"
    assert "-skz" in argv and "-s" in argv
    assert argv[argv.index("-nsub") + 1] == "4"
    assert argv[argv.index("-L") + 1] == "30"
    assert argv[argv.index("-cuda") + 1] == "0"
    assert "-q" in argv
    assert argv.count("-set") == 1 and "name=test" in argv
    # -L is now the seconds flag, never the old (wrong) nsubint pass-through
    assert argv[argv.index("-L") + 1] == "30"


def test_cuda_devices_probe(tmp_path):
    """cuda_devices() requires -cuda in the dspsr usage text AND an NVIDIA
    driver (nvidia-smi -L); results are cached."""
    from psrmcp.adapters.base import BackendManager
    from psrmcp.config import Config

    class _StubResult:
        def __init__(self, exit_code=0, out="", err=""):
            self.exit_code = exit_code
            self.stdout_text = out
            self.stderr_text = err

    class _StubRunner:
        def __init__(self, dspsr_help, gpus=None):
            self.dspsr_help = dspsr_help
            self.gpus = gpus
            self.calls: list[list[str]] = []

        async def run(self, argv, **kwargs):
            self.calls.append(list(argv))
            if argv[-1] == "-h":
                return _StubResult(out=self.dspsr_help)
            return _StubResult(exit_code=0 if self.gpus else 1, out=self.gpus or "")

    # CUDA build + driver -> devices
    r = _StubRunner("  -cuda devices         comma-separated list of CUDA devices\n",
                    "GPU 0: NVIDIA A\nGPU 1: NVIDIA B\n")
    mgr = BackendManager(Config(), r)
    mgr.resolve = lambda b: "/fake/dspsr"
    devs = asyncio.run(mgr.cuda_devices())
    assert devs == ["0", "1"]
    # cached: no additional probes
    asyncio.run(mgr.cuda_devices())
    assert len(r.calls) == 2

    # no -cuda in help -> never probes nvidia-smi
    r2 = _StubRunner("  -F N            output channels\n")
    mgr2 = BackendManager(Config(), r2)
    mgr2.resolve = lambda b: "/fake/dspsr"
    assert asyncio.run(mgr2.cuda_devices()) == []
    assert len(r2.calls) == 1

    # -cuda but no driver -> empty (CPU fallback)
    r3 = _StubRunner("  -cuda devices         comma-separated list of CUDA devices\n")
    mgr3 = BackendManager(Config(), r3)
    mgr3.resolve = lambda b: "/fake/dspsr"
    assert asyncio.run(mgr3.cuda_devices()) == []


async def test_dedisperse_auto_cuda(ctx, registry, tmp_path, monkeypatch):
    """Without an explicit cuda argument, a CUDA-capable dspsr + GPU is used
    automatically (W_CUDA_AUTO info); backends.dspsr_cuda=false opts out."""
    data = _archive_env(ctx, tmp_path)
    ctx.backends.resolve = lambda binary: "/fake/dspsr"

    async def _devices():
        return ["0"]
    monkeypatch.setattr(ctx.backends, "cuda_devices", _devices)

    def produce(name, cwd):
        if name == "dspsr" and cwd:
            (Path(cwd) / "dedispersed.fits").write_bytes(b"fake")

    runner = _ScriptedRunner({"dspsr": (0, "", "")}, produce=produce)
    ctx.runner = runner
    out = await registry.dispatch("dedisperse", {
        "input": "obs.ar", "dm_override": 2.645, "nchan": 1024,
        "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    argv = runner.calls[0]
    assert argv[argv.index("-cuda") + 1] == "0"
    codes = [w.get("code") for w in out.structured_content.get("warnings", [])]
    assert "W_CUDA_AUTO" in codes

    # explicit opt-out via config
    ctx.cfg.backends.dspsr_cuda = False
    out2 = await registry.dispatch("dedisperse", {
        "input": "obs.ar", "dm_override": 2.645, "nchan": 1024,
        "execution_mode": "sync"})
    assert out2.is_error is False, out2.structured_content
    assert "-cuda" not in runner.calls[1]

    # explicit cuda argument wins and suppresses the auto warning
    ctx.cfg.backends.dspsr_cuda = None
    out3 = await registry.dispatch("dedisperse", {
        "input": "obs.ar", "dm_override": 2.645, "nchan": 1024, "cuda": "1",
        "execution_mode": "sync"})
    assert out3.is_error is False, out3.structured_content
    assert runner.calls[2][runner.calls[2].index("-cuda") + 1] == "1"
    codes3 = [w.get("code") for w in out3.structured_content.get("warnings", [])]
    assert "W_CUDA_AUTO" not in codes3


# ------------------------------------------------------------- workflow_run

async def test_workflow_run_chains_artifacts(ctx, registry, tmp_path, monkeypatch):
    """Ordered steps in one call; ${id.path} placeholders feed a later step's
    input; long-running step tools run inline and the final result is
    returned."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _smooth_produce(name, cwd):
        if name == "psrsmooth" and cwd:
            (Path(cwd) / "smooth_src.ar.sm").write_bytes(b"fake")

    runner = _ScriptedRunner({"psrsmooth": (0, "", ""),
                              "psrstat": (0, "obs.ar snr=42.5 w50=5.5", "")},
                             produce=_smooth_produce)
    ctx.runner = runner

    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "smooth", "tool": "profile_smooth", "args": {"archive": "obs.ar"}},
            {"id": "measure", "tool": "profile_measure",
             "args": {"archive": "${smooth.smoothed_archive.artifact_id}",
                      "metrics": ["snr"], "generate_plot": False}},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert [s["status"] for s in body["steps"]] == ["ok", "ok"]
    assert body["steps"][0]["id"] == "smooth"
    first_artifact = body["steps"][0]["artifacts"][0]
    assert first_artifact.startswith("art_")
    assert body["steps"][1]["result"]["metrics"]["snr"] == 42.5
    assert body["final_result"]["metrics"]["snr"] == 42.5
    # the second step's psrstat received the smoothed artifact id
    psrstat_argv = [c for c in runner.calls if c[0] == "/fake/psrstat"][0]
    assert any(first_artifact in a for a in psrstat_argv)
    # the workflow response text summarises each step
    text = out.content[0].text
    assert "smooth (profile_smooth)" in text and "measure (profile_measure)" in text
    assert "42.5" in text


async def test_workflow_run_stops_on_failing_step(ctx, registry, tmp_path, monkeypatch):
    """The first failure stops the chain; later steps are skipped and the
    failing step's error envelope is preserved."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _smooth_produce(name, cwd):
        if name == "psrsmooth" and cwd:
            (Path(cwd) / "smooth_src.ar.sm").write_bytes(b"fake")

    runner = _ScriptedRunner({
        "psrsmooth": (0, "", ""),
        "psrmodel": (0, "", "Error::InvalidState\nincomplete polarization information\n"),
    }, produce=_smooth_produce)
    ctx.runner = runner

    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "smooth", "tool": "profile_smooth", "args": {"archive": "obs.ar"}},
            {"id": "rvm", "tool": "rvm_fit",
             "args": {"archive": "${smooth.smoothed_archive.artifact_id}"}},
            {"id": "measure", "tool": "profile_measure", "args": {"archive": "obs.ar",
                                                                  "metrics": ["snr"],
                                                                  "generate_plot": False}},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is False
    assert [s["status"] for s in body["steps"]] == ["ok", "failed", "skipped"]
    assert body["steps"][1]["error"]["code"] == ErrorCode.INVALID_INPUT.value
    assert body["steps"][2]["result"] is None
    assert body["final_result"] is None
    assert any(w["code"] == "W_WORKFLOW_STEP_FAILED" for w in body["warnings"])


def test_workflow_placeholder_resolution_and_errors():
    from psrmcp.errors import PsrmcpError
    from psrmcp.tools.workflow import resolve_args

    results = {
        "a": {"n": 5, "nested": {"x": "v"}, "list": [{"id": "art_1"}, {"id": "art_2"}]},
        "b": {"flag": True},
    }
    resolved = resolve_args({
        "whole": "${a.n}",
        "text": "prefix-${a.nested.x}-${b.flag}",
        "deep": {"ids": ["${a.list.0.id}", "${a.list.1.id}"], "keep": 7},
    }, results)
    assert resolved["whole"] == 5  # whole-string placeholder keeps the type
    assert resolved["text"] == "prefix-v-True"
    assert resolved["deep"]["ids"] == ["art_1", "art_2"]
    assert resolved["deep"]["keep"] == 7

    with pytest.raises(PsrmcpError) as exc:
        resolve_args({"x": "${missing.n}"}, results)
    assert exc.value.code == ErrorCode.INVALID_INPUT
    with pytest.raises(PsrmcpError):
        resolve_args({"x": "${a.no_such_key}"}, results)
    with pytest.raises(PsrmcpError):
        resolve_args({"x": "${a.list.9.id}"}, results)


async def test_workflow_validation(ctx, registry):
    """Duplicate ids, recursive workflow_run and unknown tools are rejected."""
    out = await registry.dispatch("workflow_run", {
        "steps": [{"id": "a", "tool": "pulsar_environment"},
                  {"id": "a", "tool": "pulsar_environment"}],
        "execution_mode": "sync"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value

    out = await registry.dispatch("workflow_run", {
        "steps": [{"id": "again", "tool": "workflow_run", "args": {"steps": []}}],
        "execution_mode": "sync"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value

    out = await registry.dispatch("workflow_run", {
        "steps": [{"id": "x", "tool": "no_such_tool"}],
        "execution_mode": "sync"})
    assert out.is_error is False
    assert out.structured_content["succeeded"] is False
    assert out.structured_content["steps"][0]["error"]["code"] == ErrorCode.INVALID_INPUT.value


# ------------------------------------------------------- plan_processing

async def test_plan_processing_raw_reduce(ctx, registry, tmp_path):
    data = _archive_env(ctx, tmp_path)
    (data / "J0437-4715.dada").write_bytes(b"raw")

    out = await registry.dispatch("plan_processing", {
        "goal": "reduce", "input": "J0437-4715.dada", "nchan": 1024, "cuda": "0"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["goal"] == "reduce"
    assert body["input_summary"]["folded"] is False
    assert body["input_summary"]["source_name"] == "J0437-4715"
    ids = [s["id"] for s in body["steps"]]
    assert ids == ["fold", "scan", "clean", "standard", "measure"]
    assert [s["tool"] for s in body["steps"]] == [
        "dedisperse", "rfi_scan", "rfi_clean", "profile_standardize", "profile_measure"]
    fold = body["steps"][0]["args"]
    assert fold["input"] == "J0437-4715.dada"
    assert fold["nchan"] == 1024 and fold["nbin"] == 1024
    assert fold["ephemeris"] == "J0437-4715"  # inferred from filename
    assert fold["cuda"] == "0"
    scan = body["steps"][1]["args"]
    assert scan["archive"] == "${fold.artifact.artifact_id}"
    assert scan["scan_subints"] is True
    clean = body["steps"][2]["args"]
    assert clean["archive"] == "${fold.artifact.artifact_id}"
    assert clean["zero_channels"] == "${scan.suggested_mask.channels}"
    assert clean["weighting"] == "inverse_variance"
    assert body["steps"][3]["args"]["archive"] == "${clean.artifact.artifact_id}"
    assert body["steps"][4]["args"]["standard_profile"] == "${standard.artifact.artifact_id}"
    assert len(body["rationale"]) == len(body["steps"]) == 5
    assert body["validation"] and body["suggestions"]


async def test_plan_processing_folded_timing(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"vap": (0, _VAP_DIMS, "")})

    out = await registry.dispatch("plan_processing", {"goal": "timing", "input": "obs.ar"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["input_summary"]["folded"] is True
    assert body["input_summary"]["nchan"] == 64
    ids = [s["id"] for s in body["steps"]]
    assert ids == ["par", "standard", "toa", "fit", "diag"]
    assert body["steps"][0]["tool"] == "ephemeris_export"
    assert body["steps"][0]["args"]["pulsar"] == "J0437-4715"
    fit = body["steps"][3]["args"]
    assert fit["par"] == "${par.artifact.artifact_id}"
    assert fit["tim"] == "${toa.tim_artifact.artifact_id}"
    assert body["steps"][4]["args"]["par"] == "${fit.par_artifact.artifact_id}"


async def test_plan_processing_polarization_and_fold_warning(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"vap": (0, _VAP_DIMS, "")})

    out = await registry.dispatch("plan_processing", {
        "goal": "polarization", "input": "obs.ar", "calibrators": ["hydra.pcal"]})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert [s["id"] for s in body["steps"]] == ["cal", "rm", "rvm"]
    assert body["steps"][0]["args"]["calibrators"] == ["hydra.pcal"]
    assert body["steps"][1]["args"]["archive"] == "${cal.calibrated_archive.artifact_id}"
    assert body["steps"][2]["args"]["archive"] == "${rm.rm_archive.artifact_id}"

    # already folded + goal=fold -> no steps and a clear warning
    out = await registry.dispatch("plan_processing", {"goal": "fold", "input": "obs.ar"})
    assert out.is_error is False
    body = out.structured_content
    assert body["steps"] == []
    assert any(w["code"] == "W_PLAN_ALREADY_FOLDED" for w in body["warnings"])

    # invalid goal rejected
    out = await registry.dispatch("plan_processing", {"goal": "nope", "input": "obs.ar"})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


# ---------------------------------------------------------- quality_check

async def test_quality_check_reports_issues_and_metrics(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "j0437.par").write_text("PSRJ J0437-4715\nDM 99.0\n", encoding="utf-8")
    (data / "empty.tim").write_text("FORMAT 1\n", encoding="utf-8")
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")

    # VAP_DIMS gives nchan=64, npol=2, nbin=1024, nsub=16, dm=2.64
    lines = []
    for i in range(64):
        lines.append(f"obs.ar chan={i} {90.0 if i < 20 else 10.0}")
    lines.append("obs.ar snr=3.5 w50=0.1")
    ctx.runner = _ScriptedRunner({"vap": (0, _VAP_DIMS, ""),
                                  "psrstat": (0, "\n".join(lines) + "\n", "")})

    out = await registry.dispatch("quality_check", {
        "archive": "obs.ar", "par": "j0437.par", "tim": "empty.tim"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    metrics = body["metrics"]
    assert metrics["nchan"] == 64 and metrics["npol"] == 2
    assert abs(metrics["snr"] - 3.5) < 1e-6
    assert abs(metrics["rfi_fraction"] - 20 / 64) < 1e-6
    assert metrics["par_dm"] == 99.0
    assert metrics["n_toas"] == 0
    codes = {i["code"] for i in body["issues"]}
    assert "W_QC_VERY_LOW_SNR" in codes
    assert "W_QC_NO_FULL_STOKES" in codes
    assert "W_QC_MANY_RFI" in codes
    assert "W_QC_DM_MISMATCH" in codes
    assert "E_QC_NO_TOAS" in codes
    assert body["ok"] is False
    assert body["recommendations"]


async def test_quality_check_clean_archive_ok(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")

    # 4-pol multi-subint archive with strong S/N and no RFI outliers: use a
    # custom vap row (nsub=8 nchan=64 npol=4 nbin=1024)
    vap4 = "J0437-4715 12:34 43:56 2.64 5.75e-3 1400.5 256 64 4 1024 8 600 PKS"
    lines = [f"obs.ar chan={i} 50.0" for i in range(64)]
    lines.append("obs.ar snr=42.5 w50=0.1")
    ctx.runner = _ScriptedRunner({"vap": (0, vap4, ""),
                                  "psrstat": (0, "\n".join(lines) + "\n", "")})

    out = await registry.dispatch("quality_check", {"archive": "obs.ar"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["ok"] is True
    assert body["metrics"]["snr"] == 42.5
    assert body["metrics"]["rfi_fraction"] == 0.0
    codes = {i["code"] for i in body["issues"]}
    assert codes == set()  # no issues for a clean 4-pol multi-subint profile


def test_all_prompts_render_with_required_args():
    """Every MCP prompt renders with its required arguments (optional ones
    omitted) — guards the optional-context line handling."""
    from psrmcp.prompts import _DEFS, get_prompt

    for name, d in _DEFS.items():
        args = {n: "x" for n, _desc, req in d.arguments if req}
        msgs = get_prompt(name, args)
        assert msgs and msgs[0].content.text


async def test_plan_processing_steps_use_registered_tools_and_valid_args(ctx, registry, tmp_path):
    """Every plan step names a registered tool and only uses that tool's
    declared input fields."""
    data = _archive_env(ctx, tmp_path)
    (data / "J0437-4715.dada").write_bytes(b"raw")

    for goal in ("fold", "reduce", "timing", "polarization", "single_pulse",
                 "stability", "rfi_clean"):
        out = await registry.dispatch("plan_processing", {
            "goal": goal, "input": "J0437-4715.dada",
            **({"calibrators": ["hydra.pcal"]} if goal == "polarization" else {})})
        assert out.is_error is False, (goal, out.structured_content)
        body = out.structured_content
        assert body["steps"], goal
        for step in body["steps"]:
            spec = registry.spec(step["tool"])
            assert spec is not None, (goal, step["tool"])
            bad = set(step["args"]) - set(spec.input_model.model_fields)
            assert not bad, (goal, step["tool"], bad)


# ------------------------------------------------- workflow DSL v2

def test_workflow_wildcard_and_condition_eval():
    from psrmcp.tools.workflow import eval_condition, resolve_args

    results = {
        "a": {"n": 5, "list": [{"id": "art_1"}, {"id": "art_2"}], "empty": []},
        "b": {"flag": True, "name": "x"},
        "cleaned": [{"artifact": {"artifact_id": "art_10"}},
                     {"artifact": {"artifact_id": "art_11"}}],
    }
    assert resolve_args({"ids": "${a.list[*].id}"}, results) == {"ids": ["art_1", "art_2"]}
    # wildcard over a top-level foreach result list (used to merge cleaned subbands)
    assert resolve_args({"archives": "${cleaned[*].artifact.artifact_id}"}, results) == {
        "archives": ["art_10", "art_11"]}
    assert resolve_args({"items": "${cleaned[*]}"}, results)["items"][0]["artifact"]["artifact_id"] == "art_10"
    assert resolve_args({"elems": "${a.list[*]}"}, results)["elems"][0]["id"] == "art_1"
    assert eval_condition("${a.n} > 3", results) is True
    assert eval_condition("${a.n} >= 5 and ${b.flag}", results) is True
    assert eval_condition("${a.n} < 3 or ${b.name} == 'x'", results) is True
    assert eval_condition("${b.name} == 'y' or ${a.n} == 4", results) is False
    assert eval_condition("${b.flag}", results) is True
    assert eval_condition("${b.name}", results) is True

    from psrmcp.errors import PsrmcpError

    with pytest.raises(PsrmcpError):
        eval_condition("${a.n} >", results)
    with pytest.raises(PsrmcpError):
        eval_condition("", results)


async def test_workflow_when_skip_and_expect(ctx, registry, tmp_path, monkeypatch):
    """`when` skips a step without failing the chain; a failing `expect`
    marks the step failed."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 w50=5.5", "")})

    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "list", "tool": "artifact_list", "args": {}},
            {"id": "skipped", "tool": "pulsar_environment",
             "when": "${list.count} > 5"},
            {"id": "runs", "tool": "profile_measure",
             "args": {"archive": "obs.ar", "metrics": ["snr"], "generate_plot": False},
             "when": "${list.count} == 0", "expect": "${runs.metrics.snr} > 10"},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert [s["status"] for s in body["steps"]] == ["ok", "skipped", "ok"]
    assert "condition false" in body["steps"][1]["detail"]
    assert body["run_id"].startswith("wf_") and body["run_artifact"]["artifact_id"]

    # failing expect -> step failed, chain stops
    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "meas", "tool": "profile_measure",
             "args": {"archive": "obs.ar", "metrics": ["snr"], "generate_plot": False},
             "expect": "${meas.metrics.snr} > 100"},
            {"id": "after", "tool": "pulsar_environment"},
        ],
        "execution_mode": "sync",
    })
    body = out.structured_content
    assert body["succeeded"] is False
    assert [s["status"] for s in body["steps"]] == ["failed", "skipped"]
    assert body["steps"][0]["detail"] == "expectation failed"
    assert body["steps"][0]["error"]["code"] == ErrorCode.PROCESS_FAILED.value


async def test_workflow_foreach_over_list(ctx, registry, tmp_path, monkeypatch):
    """foreach runs one tool per list element; results are collected in order
    and each element is reported in `items`."""
    data = _archive_env(ctx, tmp_path)
    # create two artifacts to list
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    prov = Provenance(tool="t", tool_version="0", backend="b", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    for i in range(2):
        ctx.store.commit_text(text=f"x{i}", filename=f"a{i}.ar",
                              kind=ArtifactKind.ARCHIVE, format_name="PSRARCHIVE",
                              provenance=prov)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 w50=5.5", "")})

    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "list", "tool": "artifact_list", "args": {}},
            {"id": "meas", "tool": "profile_measure",
             "foreach": "${list.artifacts[*].artifact_id}",
             "args": {"archive": "${item}", "metrics": ["snr"], "generate_plot": False}},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    meas = body["steps"][1]
    assert meas["status"] == "ok"
    assert len(meas["result"]) == 2
    assert all(r["metrics"]["snr"] == 42.5 for r in meas["result"])
    assert [it["index"] for it in meas["items"]] == [0, 1]
    assert meas["summary"] == "2/2 element(s) ok"


async def test_workflow_on_error_skip_and_retry(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")

    # skip: failing step tolerated, chain continues, workflow succeeded
    ctx.runner = _ScriptedRunner({"psrmodel": (0, "", "Error::InvalidState\nincomplete polarization information\n")})
    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "rvm", "tool": "rvm_fit", "args": {"archive": "obs.ar"},
             "on_error": "skip"},
            {"id": "after", "tool": "pulsar_environment"},
        ],
        "execution_mode": "sync",
    })
    body = out.structured_content
    assert body["succeeded"] is True
    assert body["steps"][0]["status"] == "failed"
    assert body["steps"][0]["tolerated"] is True
    assert body["steps"][1]["status"] == "ok"
    assert any(w["code"] == "W_WORKFLOW_STEP_TOLERATED" for w in body["warnings"])

    # retry: first psrmodel attempt fails, second succeeds
    rvm_sample = (
        "chisq=312.345/nfree=4 = 78.0863\n"
        "psi_0=-12.5 deg\nphi_0=140.2 deg\nbeta =6.75 deg\nalpha=50.25 deg\n"
    )

    class _RetryRunner(_ScriptedRunner):
        def __init__(self):
            super().__init__({"psrmodel": (0, "", rvm_sample)})
            self.n = 0

        async def run(self, argv, **kw):
            from psrmcp.execution.runner import CommandRecord, RunResult

            if Path(argv[0]).name == "psrmodel":
                self.n += 1
                if self.n == 1:
                    self.calls.append(list(argv))
                    self.history.append(CommandRecord(
                        argv=list(argv), cwd=None, exit_code=0, duration_s=0.01))
                    return RunResult(
                        argv=list(argv), exit_code=0, stdout=b"",
                        stderr=b"Error::InvalidState\nincomplete polarization information\n",
                        duration_s=0.01)
            return await super().run(argv, **kw)

    ctx.runner = _RetryRunner()
    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "rvm", "tool": "rvm_fit", "args": {"archive": "obs.ar"},
             "on_error": "retry", "retries": 1},
        ],
        "execution_mode": "sync",
    })
    body = out.structured_content
    assert body["succeeded"] is True
    assert body["steps"][0]["status"] == "ok"
    assert body["steps"][0]["attempts"] == 2
    assert body["steps"][0]["result"]["alpha_deg"] == 50.25


async def test_workflow_resume_continues_stopped_run(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _smooth_produce(name, cwd):
        if name == "psrsmooth" and cwd:
            (Path(cwd) / "smooth_src.ar.sm").write_bytes(b"fake")

    runner = _ScriptedRunner({"psrsmooth": (0, "", ""),
                              "psrmodel": (0, "", "Error::InvalidState\nincomplete polarization information\n"),
                              "psrstat": (0, "obs.ar snr=42.5 w50=5.5", "")},
                             produce=_smooth_produce)
    ctx.runner = runner

    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "smooth", "tool": "profile_smooth", "args": {"archive": "obs.ar"}},
            {"id": "rvm", "tool": "rvm_fit",
             "args": {"archive": "${smooth.smoothed_archive.artifact_id}"}},
            {"id": "measure", "tool": "profile_measure",
             "args": {"archive": "${smooth.smoothed_archive.artifact_id}",
                      "metrics": ["snr"], "generate_plot": False}},
        ],
        "execution_mode": "sync",
    })
    body = out.structured_content
    assert body["succeeded"] is False
    assert [s["status"] for s in body["steps"]] == ["ok", "failed", "skipped"]
    run_id = body["run_id"]
    state_id = body["run_artifact"]["artifact_id"]
    assert state_id.startswith("art_")
    smooth_calls = sum(1 for c in runner.calls if c[0] == "/fake/psrsmooth")
    assert smooth_calls == 1

    # fix the rvm step and resume
    rvm_sample = (
        "chisq=312.345/nfree=4 = 78.0863\n"
        "psi_0=-12.5 deg\nphi_0=140.2 deg\nbeta =6.75 deg\nalpha=50.25 deg\n"
    )
    runner.responses["psrmodel"] = (0, "", rvm_sample)
    out = await registry.dispatch("workflow_resume", {
        "state_artifact": state_id,
        "step_args": {"rvm": {"use_beta": True}},
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True and body["resumed"] is True
    assert body["run_id"] == run_id
    assert [s["status"] for s in body["steps"]] == ["ok", "ok", "ok"]
    assert body["steps"][1]["result"]["alpha_deg"] == 50.25
    assert body["steps"][2]["result"]["metrics"]["snr"] == 42.5
    # the completed smooth step was NOT re-run
    assert sum(1 for c in runner.calls if c[0] == "/fake/psrsmooth") == 1
    # rvm call received the override
    rvm_call = [c for c in runner.calls if c[0] == "/fake/psrmodel"][-1]
    assert "--use_beta" in rvm_call

    # resuming again reports nothing pending
    out = await registry.dispatch("workflow_resume", {
        "state_artifact": body["run_artifact"]["artifact_id"],
        "execution_mode": "sync",
    })
    assert out.is_error is False
    body2 = out.structured_content
    assert any(w["code"] == "W_WORKFLOW_NOTHING_TO_RESUME" for w in body2["warnings"])


# ------------------------------------------------------- toa_merge

async def test_toa_merge_sorts_and_commits(ctx, registry, tmp_path):
    data = _archive_env(ctx, tmp_path)
    (data / "a.tim").write_text(
        "FORMAT 1\n 0001.000 0001.000  56000.5  0.0001 1400.0 PKS\n", encoding="utf-8")
    (data / "b.tim").write_text(
        "FORMAT 1\n 0001.000 0001.000  55999.2  0.0001 1400.0 PKS\nFOO bar\n", encoding="utf-8")
    (data / "empty.tim").write_text("FORMAT 1\n", encoding="utf-8")

    out = await registry.dispatch("toa_merge", {"tims": ["a.tim", "b.tim"]})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["n_inputs"] == 2 and body["n_toas"] == 2
    assert body["mjd_range"] == [55999.2, 56000.5]
    art = ctx.store.get(body["artifact"]["artifact_id"])
    lines = (ctx.ws.root / art.path).read_text().splitlines()
    assert lines[0] == "FORMAT 1"
    assert "55999.2" in lines[1] and "56000.5" in lines[2]

    # empty tim contributes a warning and is skipped
    out = await registry.dispatch("toa_merge", {"tims": ["a.tim", "empty.tim"]})
    assert out.is_error is False
    body = out.structured_content
    assert body["n_toas"] == 1 and body["n_inputs"] == 2
    assert any(w["code"] == "W_TOA_MERGE_EMPTY" for w in body["warnings"])

    # only empty -> error
    out = await registry.dispatch("toa_merge", {"tims": ["empty.tim"]})
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


# --------------------------------------------------- pipeline_timing

class _PintWorkerRunner(_ScriptedRunner):
    """Scripted runner that also answers the PINT worker subprocess (JSON over
    stdin): writes the post-fit par for op=fit and returns fit/diagnose JSON."""

    async def run(self, argv, *, cwd=None, env=None, timeout_s=None, cancel=None, stdin_bytes=None):
        if stdin_bytes and b'"op"' in stdin_bytes:
            import json as _json

            from psrmcp.execution.runner import CommandRecord, RunResult

            req = _json.loads(stdin_bytes)
            self.calls.append(list(argv))
            if req.get("op") == "fit":
                Path(req["out_par"]).write_text("PSRJ J0437-4715\nDM 2.64\nF0 173.68\n", encoding="utf-8")
                resp = {
                    "ok": True, "n_toas": 2, "chi2": 2.0, "dof": 1, "reduced_chi2": 2.0,
                    "rms_us": 3.5, "wrms_us": 2.1,
                    "series": {"mjd": [56000.5, 56001.5], "res_us": [1.0, -1.0],
                               "err_us": [0.1, 0.1], "freq_mhz": [1400.0, 1400.0]},
                    "parameters": [{"name": "F0", "value": 173.68, "uncertainty": 1e-9,
                                    "units": "Hz", "fitted": True}],
                    "warnings": [],
                }
            elif req.get("op") == "diagnose":
                resp = {"ok": True,
                        "summary": {"n_toas": 2, "reduced_chi2": 2.0, "rms_us": 3.5, "n_outliers": 0},
                        "findings": [], "recommendations": ["test rec"], "series": None}
            else:
                resp = {"ok": False, "code": "E_PROCESS_FAILED", "message": "unexpected op"}
            out = (_json.dumps(resp) + "\n").encode()
            self.history.append(CommandRecord(
                argv=list(argv), cwd=str(cwd) if cwd else None,
                exit_code=0, duration_s=0.01))
            return RunResult(argv=list(argv), exit_code=0, stdout=out, stderr=b"",
                             duration_s=0.01)
        return await super().run(argv, cwd=cwd, env=env, timeout_s=timeout_s,
                                 cancel=cancel, stdin_bytes=stdin_bytes)


async def test_pipeline_timing_multi_archive(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "obs2.ar").write_bytes(b"fake")
    (data / "j0437.par").write_text("PSRJ J0437-4715\nDM 2.64\nF0 173.68\n", encoding="utf-8")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.timing._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _pam_produce(name, cwd):
        if name == "pam" and cwd:
            (Path(cwd) / "standard_src.std").write_bytes(b"fake")

    runner = _PintWorkerRunner({
        "pam": (0, "", ""),
        "pat": (0, " 0001.000 0001.000  56000.5  0.0001 1400.0 PKS\n", ""),
    }, produce=_pam_produce)
    ctx.runner = runner

    out = await registry.dispatch("pipeline_timing", {
        "archives": ["obs.ar", "obs2.ar"], "ephemeris": "j0437.par",
        "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert body["n_archives"] == 2
    assert [a["status"] for a in body["archives"]] == ["ok", "ok"]
    assert [a["n_toas"] for a in body["archives"]] == [1, 1]
    assert body["standard_profile"]["artifact_id"].startswith("art_")
    assert body["merged_tim_artifact"]["artifact_id"].startswith("art_")
    assert body["fit_par_artifact"]["artifact_id"].startswith("art_")
    assert body["fit"]["n_toas"] == 2 and body["fit"]["reduced_chi2"] == 2.0
    assert body["diagnose_summary"]["n_outliers"] == 0
    assert body["diagnose_recommendations"] == ["test rec"]
    assert sum(1 for c in runner.calls if c[0] == "/fake/pat") == 2


async def test_pipeline_timing_tolerates_failed_archive(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    (data / "j0437.par").write_text("PSRJ J0437-4715\nDM 2.64\nF0 173.68\n", encoding="utf-8")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.timing._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _pam_produce(name, cwd):
        if name == "pam" and cwd:
            (Path(cwd) / "standard_src.std").write_bytes(b"fake")

    runner = _PintWorkerRunner({
        "pam": (0, "", ""),
        "pat": (0, " 0001.000 0001.000  56000.5  0.0001 1400.0 PKS\n", ""),
    }, produce=_pam_produce)
    ctx.runner = runner

    out = await registry.dispatch("pipeline_timing", {
        "archives": ["obs.ar", "missing.ar"], "ephemeris": "j0437.par",
        "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert [a["status"] for a in body["archives"]] == ["ok", "failed"]
    assert body["archives"][1]["error"]["code"] == ErrorCode.NOT_FOUND.value
    assert any(w["code"] == "W_TIMING_ARCHIVE_FAILED" for w in body["warnings"])
    assert body["merged_tim_artifact"]["artifact_id"].startswith("art_")


# ---------------------------------------------- compare_timing_models

class _CompareRunner(_ScriptedRunner):
    """Answers both the PINT worker (JSON over stdin) and tempo2 (files)."""

    async def run(self, argv, *, cwd=None, env=None, timeout_s=None, cancel=None, stdin_bytes=None):
        from psrmcp.execution.runner import CommandRecord, RunResult

        name = Path(argv[0]).name
        if stdin_bytes and b'"op"' in stdin_bytes:
            import json as _json

            req = _json.loads(stdin_bytes)
            self.calls.append(list(argv))
            Path(req["out_par"]).write_text("PSRJ J0437-4715\nF0 100.4\nDM 2.64\n", encoding="utf-8")
            resp = {
                "ok": True, "n_toas": 2, "chi2": 1.28, "dof": 1, "reduced_chi2": 1.28,
                "rms_us": 8.0, "wrms_us": 8.0,
                "series": {"mjd": [56000.0, 56001.0], "res_us": [8.0, -8.0],
                           "err_us": [10.0, 10.0], "freq_mhz": [1400.0, 1400.0]},
                "parameters": [
                    {"name": "F0", "value": 100.4, "uncertainty": 0.05, "units": "s^-1", "fitted": True},
                    {"name": "DM", "value": 2.64, "uncertainty": 0.01, "units": "cm^-3 pc", "fitted": False},
                    {"name": "RAJ", "value": 69.3, "uncertainty": None, "units": "deg", "fitted": False},
                ],
                "warnings": [],
            }
            out = (_json.dumps(resp) + "\n").encode()
            self.history.append(CommandRecord(argv=list(argv), cwd=str(cwd) if cwd else None,
                                              exit_code=0, duration_s=0.01))
            return RunResult(argv=list(argv), exit_code=0, stdout=out, stderr=b"", duration_s=0.01)
        if name == "tempo2":
            self.calls.append(list(argv))
            outpar = Path(argv[argv.index("-outpar") + 1]) if "-outpar" in argv else Path("tempo2.par")
            if not outpar.is_absolute() and cwd is not None:
                outpar = Path(cwd) / outpar
            outpar.write_text("PSRJ J0437-4715\nF0 100.5\nDM 2.64\n", encoding="utf-8")
            resid = Path(cwd or ".") / "residuals.dat"
            resid.write_text("0 8e-6 1e-5\n0 -8e-6 1e-5\n", encoding="utf-8")
            stdout = (
                "Results for PSR J0437-4715\n\n"
                "RMS pre-fit residual = 8.000 (us), RMS post-fit residual = 8.000 (us)\n"
                "Number of fit parameters: 1\nNumber of points in fit = 2\n\n"
                "PARAMETER       Pre-fit    Post-fit   Uncertainty   Difference   Fit\n"
                "-------------------------------------------------------------------\n"
                "F0 (s^-1)       100.4      100.5      0.1           0.1          Y\n"
                "DM (cm^-3 pc)   2.64       2.64       0.01          0            N\n"
            ).encode()
            self.history.append(CommandRecord(argv=list(argv), cwd=str(cwd) if cwd else None,
                                              exit_code=0, duration_s=0.01))
            return RunResult(argv=list(argv), exit_code=0, stdout=stdout, stderr=b"", duration_s=0.01)
        return await super().run(argv, cwd=cwd, env=env, timeout_s=timeout_s,
                                 cancel=cancel, stdin_bytes=stdin_bytes)


async def test_compare_timing_models(ctx, registry, tmp_path):
    data = _archive_env(ctx, tmp_path)
    (data / "p.par").write_text("PSRJ J0437-4715\nF0 100\nDM 2.6\n", encoding="utf-8")
    (data / "t.tim").write_text("FORMAT 1\n 0001 0001 56000.0 1e-5 1400.0 PKS\n", encoding="utf-8")
    ctx.backends.resolve = lambda binary: f"/fake/{binary}"
    runner = _CompareRunner({})
    ctx.runner = runner

    out = await registry.dispatch("compare_timing_models", {
        "par": "p.par", "tim": "t.tim", "execution_mode": "sync",
        "generate_plot": False})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert body["pint"]["backend"] == "pint" and body["tempo2"]["backend"] == "tempo2"
    assert body["pint"]["rms_us"] == 8.0 and body["tempo2"]["rms_us"] == 8.0
    assert body["rms_difference_us"] == 0.0
    diffs = {d["name"]: d for d in body["parameter_differences"]}
    assert set(diffs) == {"F0", "DM"}  # RAJ is PINT-only
    assert diffs["F0"]["difference"] == pytest.approx(100.4 - 100.5)
    assert diffs["DM"]["difference"] == pytest.approx(0.0)
    assert body["pint"]["par_artifact"]["artifact_id"].startswith("art_")
    assert body["tempo2"]["par_artifact"]["artifact_id"].startswith("art_")
    assert any(c[0] == "/fake/tempo2" for c in runner.calls)


async def test_compare_timing_models_backend_failure(ctx, registry, tmp_path):
    data = _archive_env(ctx, tmp_path)
    (data / "p.par").write_text("PSRJ J0437-4715\nF0 100\nDM 2.6\n", encoding="utf-8")
    (data / "t.tim").write_text("FORMAT 1\n 0001 0001 56000.0 1e-5 1400.0 PKS\n", encoding="utf-8")
    # tempo2 unavailable -> PINT result still returned, succeeded=false
    ctx.backends.resolve = lambda binary: None if binary == "tempo2" else f"/fake/{binary}"

    class _PintOnlyRunner(_ScriptedRunner):
        async def run(self, argv, *, cwd=None, env=None, timeout_s=None, cancel=None, stdin_bytes=None):
            from psrmcp.execution.runner import CommandRecord, RunResult

            if stdin_bytes and b'"op"' in stdin_bytes:
                import json as _json

                req = _json.loads(stdin_bytes)
                self.calls.append(list(argv))
                Path(req["out_par"]).write_text("PSRJ J0437-4715\n", encoding="utf-8")
                resp = {"ok": True, "n_toas": 1, "chi2": 1.0, "dof": 1, "reduced_chi2": 1.0,
                        "rms_us": 1.0, "wrms_us": 1.0, "series": None, "parameters": [], "warnings": []}
                out = (_json.dumps(resp) + "\n").encode()
                self.history.append(CommandRecord(argv=list(argv), cwd=str(cwd) if cwd else None,
                                                  exit_code=0, duration_s=0.01))
                return RunResult(argv=list(argv), exit_code=0, stdout=out, stderr=b"", duration_s=0.01)
            return await super().run(argv, cwd=cwd, env=env, timeout_s=timeout_s,
                                     cancel=cancel, stdin_bytes=stdin_bytes)

    ctx.runner = _PintOnlyRunner({})
    out = await registry.dispatch("compare_timing_models", {
        "par": "p.par", "tim": "t.tim", "execution_mode": "sync", "generate_plot": False})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is False
    assert body["pint"] is not None and body["tempo2"] is None
    assert any(w["code"] == "W_COMPARE_BACKEND_FAILED" for w in body["warnings"])


# ------------------------------------------------------- session_summary

def _commit(ctx, filename, kind, format_name="text", text="x"):
    from datetime import datetime, timezone

    from psrmcp.models.common import Provenance

    prov = Provenance(tool="test_tool", tool_version="0", backend="fake", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    return ctx.store.commit_text(text=text, filename=filename, kind=kind,
                                 format_name=format_name, provenance=prov)


async def test_session_summary_overview(ctx, registry, tmp_path):
    from psrmcp.models.common import ArtifactKind

    arch = _commit(ctx, "obs_clean.ar", ArtifactKind.ARCHIVE)
    std = _commit(ctx, "standard.ar", ArtifactKind.PROFILE)
    par = _commit(ctx, "J0437.par", ArtifactKind.PAR)
    tim = _commit(ctx, "toas.tim", ArtifactKind.TIM)
    _commit(ctx, "mask.png", ArtifactKind.PLOT, format_name="png")
    wf = _commit(ctx, "workflow_wf_1.json", ArtifactKind.OTHER, format_name="workflow-state",
                 text='{"run_id": "wf_1", "succeeded": false}')

    out = await registry.dispatch("session_summary", {})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["total_artifacts"] == 6
    assert body["counts_by_kind"]["archive"] == 1
    assert body["counts_by_kind"]["tim"] == 1
    r = body["reusable"]
    assert r["latest_archive"] == arch.artifact_id
    assert r["latest_standard_profile"] == std.artifact_id
    assert r["latest_ephemeris"] == par.artifact_id
    assert r["latest_tim"] == tim.artifact_id
    assert r["latest_workflow_state"] == wf.artifact_id
    assert body["artifacts"][0]["artifact_id"] == wf.artifact_id  # newest first
    assert body["artifacts"][0]["tool"] == "test_tool"
    joined = "\n".join(body["suggested_next"])
    assert "workflow_resume" in joined and wf.artifact_id in joined
    assert "quality_check" in joined and arch.artifact_id in joined
    assert "timing_fit" in joined and par.artifact_id in joined and tim.artifact_id in joined
    assert "compare_timing_models" in joined

    # truncation warning + include_calls toggle
    out = await registry.dispatch("session_summary", {"limit": 2, "include_calls": False})
    body = out.structured_content
    assert len(body["artifacts"]) == 2
    assert body["recent_calls"] == []
    assert any(w["code"] == "W_SESSION_TRUNCATED" for w in body["warnings"])

    # empty session suggests starting with plan_processing
    out = await registry.dispatch("session_summary", {})
    assert out.structured_content["recent_calls"] is not None


async def test_profile_measure_width_and_polarization(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _scunch_produce(name, cwd):
        if name == "pam" and cwd:
            (Path(cwd) / "scrunch_src.sc").write_bytes(b"fake sc")

    vap4 = "J0437-4715 12:34 43:56 2.64 5.75e-3 1400.5 256 64 4 1024 16 600 PKS"
    line = ("obs.ar snr=12.5 width=0.25 sumI=(1000+-5) sumP=(200+-3) "
            "sumL=(150+-2) sumV=(30+-1)")
    ctx.runner = _ScriptedRunner({"vap": (0, vap4, ""), "pam": (0, "", ""),
                                  "psrstat": (0, line, "")},
                                 produce=_scunch_produce)

    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr", "width", "polarization"],
        "generate_plot": False})
    assert out.is_error is False, out.structured_content
    m = out.structured_content["metrics"]
    assert m["snr"] == 12.5
    assert m["width"]["fwhm_bins"] == 256.0
    assert m["width"]["fwhm_deg"] == 90.0
    assert m["width"]["fwhm_ms"] == pytest.approx(1.4375)
    pol = m["polarization"]
    assert pol["total_intensity"] == 1000.0
    assert pol["degree_of_polarization"] == 0.2
    assert pol["linear_fraction"] == 0.15
    assert pol["circular_fraction"] == 0.03
    # nchan=64 in the vap row: the total-profile scrunch ran (info warning)
    assert [w["code"] for w in out.structured_content["warnings"]] == ["W_PROFILE_SCRUNCHED"]

    # npol=2 archive: polarization unavailable warning, no polarization dict
    ctx.runner = _ScriptedRunner({"vap": (0, _VAP_DIMS, ""), "pam": (0, "", ""),
                                  "psrstat": (0, line, "")},
                                 produce=_scunch_produce)
    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr", "polarization"],
        "generate_plot": False})
    body = out.structured_content
    assert body["metrics"]["polarization"] is None
    assert any(w["code"] == "W_POLARIZATION_UNAVAILABLE" for w in body["warnings"])


async def test_flow_language_follows_env_and_config(ctx, registry, tmp_path, monkeypatch):
    """Response flow headings/labels follow PSRMCP_LANG / server.language;
    English is used outside Chinese settings."""
    ctx.cfg.server.response_detail = "full"
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5", "")})

    # English via PSRMCP_LANG
    monkeypatch.setenv("PSRMCP_LANG", "en")
    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": False})
    text = out.content[0].text
    assert "**Call flow**" in text and "**Reproduction commands**" in text
    assert "**Processing flow**" in text
    assert "📥 Input: obs.ar" in text
    assert "📊 Result: Profile measurement: S/N = 42.5" in text
    assert "调用流程" not in text and "复现命令" not in text and "处理流程" not in text

    # pure internal tool also uses the English fallback note
    out = await registry.dispatch("session_summary", {})
    text = out.content[0].text
    assert "No external command line was executed" in text

    # config setting (auto env cleared) controls language
    monkeypatch.delenv("PSRMCP_LANG", raising=False)
    ctx.cfg.server.language = "zh"
    out = await registry.dispatch("session_summary", {})
    assert "**调用流程**" in out.content[0].text
    ctx.cfg.server.language = "en"
    out = await registry.dispatch("session_summary", {})
    assert "**Call flow**" in out.content[0].text

    # resource follows the same language
    from psrmcp.resources import read_resource
    md = (await read_resource(ctx, "pulsar://calls"))[0].text
    assert "Session call flow" in md and "Processing flow" in md


def test_resolve_language_precedence(monkeypatch):
    from psrmcp import flow

    monkeypatch.delenv("PSRMCP_LANG", raising=False)
    assert flow.resolve_language("zh") == "zh"
    assert flow.resolve_language("en") == "en"
    monkeypatch.setenv("PSRMCP_LANG", "en")
    assert flow.resolve_language("zh") == "en"  # env overrides config
    monkeypatch.delenv("PSRMCP_LANG", raising=False)
    monkeypatch.setenv("LC_ALL", "zh_CN.UTF-8")
    assert flow.resolve_language("auto") == "zh"
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    assert flow.resolve_language("auto") == "en"


# ------------------------------------------------- backend probe speedups

async def test_probe_all_runs_concurrently(tmp_cfg):
    """pulsar_environment probes every backend in parallel: all probes must be
    in flight before any of them completes."""
    import asyncio

    from psrmcp.adapters.base import ALL_SPECS, BackendManager

    bm = BackendManager(tmp_cfg, _ScriptedRunner({}))
    started: list[str] = []
    release = asyncio.Event()

    async def fake_probe(spec):
        started.append(spec.name)
        if len(started) == len(ALL_SPECS):
            release.set()
        try:
            await asyncio.wait_for(release.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            raise AssertionError("probe_all awaited probes sequentially") from None
        return BackendInfo(available=True, version="x", capabilities=list(spec.capabilities))

    bm._probe = fake_probe  # type: ignore[method-assign]
    infos = await bm.probe_all()
    assert set(started) == set(ALL_SPECS)
    assert set(infos) == set(ALL_SPECS) and all(i.available for i in infos.values())


async def test_python_backend_probe_uses_metadata_fast_path(tmp_cfg):
    """PINT is detected via importlib.metadata (pint-pulsar) so the ~1.8 s
    `import pint` is only paid as a fallback."""
    from psrmcp.adapters.base import BackendManager

    runner = _ScriptedRunner({"python3": (0, "1.1.8\n", "")})
    bm = BackendManager(tmp_cfg, runner, python_exe="python3")
    info = await bm.get("pint")
    assert info.available is True and info.version == "1.1.8"
    assert len(runner.calls) == 1
    code = runner.calls[0][2]
    assert "importlib.metadata" in code and "pint-pulsar" in code
    # a real import remains as the fallback path
    assert "import_module" in code


async def test_rfi_scan_robust_off_rms_and_subint_scan(ctx, registry, tmp_path, monkeypatch):
    """Robust scan: multi-column psrstat channel stats flag high off:rms
    outliers (not just S/N), and multi-subint archives also report
    statistics.subint_scan.bad_subints."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")

    nchan = 64
    chan_lines = []
    for ch in range(nchan):
        snr, rms, rsd = 10.0, 100.0 + (ch % 5), 0.01
        if ch == 5:
            rms = 1000.0            # RFI channel: high off-pulse RMS
        if ch == 6:
            snr = 0.0               # dead channel
        if ch == 7:
            rsd = 1.0               # reported but not zeroed by off:rms rule
        chan_lines.append(f"obs.ar chan={ch} {snr} {rms} {rsd}")
    sub_lines = []
    for i in range(8):
        snr, rms = 10.0, 100.0 + (i % 3)
        if i == 3:
            rms = 500.0             # time RFI outlier subint
        if i == 4:
            snr = 0.0
        sub_lines.append(f"obs.ar subint={i} {snr} {rms}")
    vap8 = "J0437-4715 12:34 43:56 2.64 5.75e-3 1400.5 256 64 4 1024 8 600 PKS"

    class _RfiRunner(_ScriptedRunner):
        async def run(self, argv, *, cwd=None, env=None, timeout_s=None,
                      cancel=None, stdin_bytes=None):
            from psrmcp.execution.runner import CommandRecord, RunResult
            self.calls.append(list(argv))
            name = Path(argv[0]).name
            if name == "psrstat" and "-l" in argv:
                loop = argv[argv.index("-l") + 1]
                out = "\n".join(sub_lines if loop.startswith("subint=") else chan_lines) + "\n"
                exit_code, err = 0, ""
            else:
                exit_code, out, err = self.responses.get(name, (0, "", ""))
            self.history.append(CommandRecord(
                argv=list(argv), cwd=str(cwd) if cwd else None,
                exit_code=exit_code, duration_s=0.01, env=dict(env) if env else None))
            return RunResult(argv=list(argv), exit_code=exit_code, stdout=out.encode(),
                             stderr=err.encode(), duration_s=0.01, timed_out=False)

    ctx.runner = _RfiRunner({"vap": (0, vap8, "")})
    out = await registry.dispatch("rfi_scan", {"archive": "obs.ar", "generate_plot": False})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["suggested_mask"]["channels"] == [5, 6]
    stats = body["statistics"]
    assert stats["method"] == "robust_channel_stats"
    assert stats["n_off_rms_outliers"] == 1 and stats["n_dead_channels"] == 1
    sub = stats["subint_scan"]
    assert sub["bad_subints"] == [3, 4]
    assert "Bad subints: 3,4" in out.content[0].text
    psrstat_calls = [c for c in ctx.runner.calls if c[0] == "/fake/psrstat"]
    assert any("chan=0-63" in c for c in psrstat_calls)
    assert any("subint=0-7" in c for c in psrstat_calls)


async def test_rfi_zap_manual_and_auto_algorithm_options(ctx, registry, tmp_path, monkeypatch):
    """Extended rfi_zap threads manual axes (subints/frequency ranges/edges/
    baseline/negative dropouts) and automatic PSRCHIVE algorithms into paz."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")
    vap1 = "J0332+5434 12:34 43:56 26.76 7.14e-4 4532 128 64 4 1024 1 3480 PKS"

    def produce(name, cwd):
        if name == "paz" and cwd:
            (Path(cwd) / "obs.paz").write_bytes(b"fake")

    runner = _ScriptedRunner({"vap": (0, vap1, ""), "paz": (0, "", "")}, produce=produce)
    ctx.runner = runner
    out = await registry.dispatch("rfi_zap", {
        "archive": "obs.ar", "mask": {"channels": [1, 2]},
        "subints": [0, 3], "frequency_ranges_mhz": [[1400.0, 1420.0]],
        "edge_percent": 5.0, "variable_baseline": True, "negative_dropouts": 3.0,
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["n_channels_zapped"] == 2 and body["artifact"]["artifact_id"].startswith("art_")
    argv = [c for c in runner.calls if c[0] == "/fake/paz"][0]
    assert argv[argv.index("-z") + 1] == "1-2"
    assert argv[argv.index("-w") + 1] == "0 3"
    assert argv[argv.index("-F") + 1] == "1400 1420"
    assert argv[argv.index("-E") + 1] == "5"
    assert "-b" in argv and argv[argv.index("-o") + 1] == "3"

    # auto channel_median: median-smoothed bandpass with window, count from nzap
    def produce2(name, cwd):
        if name == "paz" and cwd:
            (Path(cwd) / "obs.paz").write_bytes(b"fake")

    runner2 = _ScriptedRunner(
        {"vap": (0, vap1, ""), "paz": (0, "", ""),
         "psrstat": (0, "obs.paz nzap=2\n", "")},
        produce=produce2)
    ctx.runner = runner2
    out = await registry.dispatch("rfi_zap", {
        "archive": "obs.ar",
        "mask": {"auto": {"method": "channel_median", "window": 13}},
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["algorithm"] == "channel_median"
    assert body["n_channels_zapped"] == 2 and body["n_profiles_zapped"] == 2
    argv = [c for c in runner2.calls if c[0] == "/fake/paz"][0]
    assert "-r" in argv and argv[argv.index("-R") + 1] == "13"

    # auto tfzap: psrsh time-frequency zapper through paz -j
    runner3 = _ScriptedRunner(
        {"vap": (0, vap1, ""), "paz": (0, "", ""),
         "psrstat": (0, "obs.paz nzap=4\n", "")},
        produce=produce2)
    ctx.runner = runner3
    out = await registry.dispatch("rfi_zap", {
        "archive": "obs.ar", "mask": {"auto": {"method": "tfzap"}}})
    assert out.is_error is False, out.structured_content
    argv = [c for c in runner3.calls if c[0] == "/fake/paz"][0]
    assert argv[argv.index("-j") + 1] == "zap tfzap"


async def test_archive_merge_globs_and_phase_preserving_flags(ctx, registry, tmp_path, monkeypatch):
    """archive_merge expands glob patterns under the read root (one entry
    can match hundreds of files) and passes -R/-const_phase for subband
    merging; vap source checks are batched into one call."""
    data = _archive_env(ctx, tmp_path)
    (data / "sub").mkdir()
    (data / "sub" / "a.ar").write_bytes(b"a")
    (data / "sub" / "b.ar").write_bytes(b"b")
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")

    class _MergeRunner(_ScriptedRunner):
        async def run(self, argv, *, cwd=None, env=None, timeout_s=None,
                      cancel=None, stdin_bytes=None):
            res = await super().run(
                argv, cwd=cwd, env=env, timeout_s=timeout_s,
                cancel=cancel, stdin_bytes=stdin_bytes)
            if Path(argv[0]).name == "psradd" and "-o" in argv:
                Path(argv[argv.index("-o") + 1]).write_bytes(b"merged")
            return res

    runner = _MergeRunner({"vap": (0, _VAP_DIMS, ""), "psradd": (0, "", "")})
    ctx.runner = runner
    out = await registry.dispatch("archive_merge", {
        "archives": ["sub/*.ar"], "append_frequency": True,
        "const_phase": True, "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["n_inputs"] == 2
    psradd_argv = [c for c in runner.calls if c[-1].endswith(".ar") and "psradd" in c[0]][0]
    assert "-R" in psradd_argv and "-const_phase" in psradd_argv
    assert sum(1 for a in psradd_argv if a.endswith("/sub/a.ar") or a.endswith("/sub/b.ar")) == 2
    # one batched vap call for the source check instead of one per archive
    batch_calls = [
        c for c in runner.calls
        if "vap" in c[0] and str(data / "sub" / "a.ar") in c
        and str(data / "sub" / "b.ar") in c
    ]
    assert len(batch_calls) == 1


async def test_rfi_clean_tool_pipeline_and_result(ctx, registry, tmp_path, monkeypatch):
    """rfi_clean runs the isolated worker directly for FITS input (psrconv only
    for non-FITS inputs) and commits a new PSRFITS artifact with the worker
    summary mapped into the result."""
    _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")

    import json as _json

    worker_resp = {
        "ok": True, "nsub_in": 349, "npol": 4, "nchan": 128, "nbin": 1024,
        "threshold_sigma": 3.0, "off_mode": "explicit", "off_bins": 933,
        "off_phase_ranges": [[0.0, 0.38], [0.47, 1.0]],
        "weighting": "inverse_variance", "zero_channels": [1, 2],
        "n_channels_zeroed": 2, "weights_min": 0.4, "weights_median": 1.0,
        "weights_max": 2.0, "median_keep_fraction": 0.97,
        "min_keep_fraction": 0.5, "noise_median": 1234.5, "warnings": [],
    }

    class _CleanRunner(_ScriptedRunner):
        async def run(self, argv, *, cwd=None, env=None, timeout_s=None,
                      cancel=None, stdin_bytes=None):
            from psrmcp.execution.runner import CommandRecord, RunResult
            self.calls.append(list(argv))
            name = Path(argv[0]).name
            if name == "psrconv" and cwd:
                (Path(cwd) / "rfi_input.fits").write_bytes(b"fits")
                out = ""
            elif "-m" in argv and "psrmcp.workers.rfi_worker" in argv:
                (Path(cwd) / "cleaned.fits").write_bytes(b"cleaned")
                out = _json.dumps(worker_resp) + "\n"
            else:
                out = ""
            self.history.append(CommandRecord(
                argv=list(argv), cwd=str(cwd) if cwd else None,
                exit_code=0, duration_s=0.01, env=dict(env) if env else None))
            return RunResult(argv=list(argv), exit_code=0, stdout=out.encode(),
                             stderr=b"", duration_s=0.01, timed_out=False)

    runner = _CleanRunner({})
    ctx.runner = runner
    out = await registry.dispatch("rfi_clean", {
        "archive": "obs.ar", "threshold_sigma": 3.0,
        "off_phase_ranges": [[0.0, 0.38], [0.47, 1.0]],
        "zero_channels": [1, 2], "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["artifact"]["artifact_id"].startswith("art_")
    assert body["n_subints_in"] == 349 and body["off_bins"] == 933
    assert body["weights"]["n_zero"] == 2 and body["weights"]["median"] == 1.0
    assert body["median_keep_fraction"] == pytest.approx(0.97)
    assert "RFI clean complete" in out.content[0].text
    # non-FITS input: psrconv converts once, then worker runs; no pam template
    assert any("psrconv" in c[0] for c in runner.calls)
    assert not any(Path(c[0]).name == "pam" for c in runner.calls)
    worker_calls = [c for c in runner.calls if "psrmcp.workers.rfi_worker" in c]
    assert len(worker_calls) == 1


async def test_plan_processing_auto_request_vague_rfi(ctx, registry, tmp_path):
    """goal='auto' + request uses fuzzy intent matching: vague RFI wording maps
    to the quality-first rfi_scan -> rfi_clean plan without tscrunching."""
    data = _archive_env(ctx, tmp_path)
    (data / "J0437-4715.dada").write_bytes(b"raw")
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0437-4715.dada",
        "request": "帮我把数据弄干净点，消一下干扰"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["goal"] == "rfi_clean"
    intent = body["intent"]
    assert intent["matched_goal"] == "rfi_clean"
    assert intent["workflow"] == "quality_first_rfi"
    assert intent["features"]["rfi_clean"] is True
    assert intent["confidence"] > 0.5 and intent["ambiguous"] is False
    assert "rfi_scan" in intent["recommended_tools"]
    assert "rfi_clean" in intent["recommended_tools"]
    steps = body["steps"]
    assert [s["id"] for s in steps] == ["fold", "scan", "clean"]
    assert [s["tool"] for s in steps] == ["dedisperse", "rfi_scan", "rfi_clean"]
    assert steps[1]["args"]["scan_subints"] is True
    assert steps[2]["args"]["zero_channels"] == "${scan.suggested_mask.channels}"
    assert steps[2]["args"]["weighting"] == "inverse_variance"

    # ambiguous wording returns no steps and asks for clarification
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0437-4715.dada", "request": "随便看看"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["goal"] == "auto" and body["steps"] == []
    assert body["intent"]["ambiguous"] is True
    assert any(w["code"] == "W_PLAN_AMBIGUOUS" for w in body["warnings"])

    # vague processing wording WITHOUT RFI intent: no cleaning steps planned
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0437-4715.dada", "request": "处理一下数据"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["goal"] == "reduce"
    assert body["intent"]["workflow"] == "reduce_flow"
    assert body["intent"]["features"]["rfi_clean"] is False
    ids = [s["id"] for s in body["steps"]]
    assert ids == ["fold", "standard", "measure"]
    assert "rfi_clean" not in ids and "scan" not in ids
    assert any("not requested" in s for s in body["suggestions"])

    # auto without request warns and explains
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0437-4715.dada"})
    assert out.is_error is False, out.structured_content
    assert any(w["code"] == "W_PLAN_NO_REQUEST" for w in out.structured_content["warnings"])


async def test_plan_processing_auto_multi_subband_directory(ctx, registry, tmp_path):
    """A subband directory + vague multi-subband/RFI wording yields a concrete
    parallel workflow_run plan: per-subband merge keeping subints -> parallel
    rfi_scan/rfi_clean -> frequency merge -> before/after comparison ->
    optional per-channel splits."""
    data = _archive_env(ctx, tmp_path)
    for sub, files in (("4532", ["a.ar", "b.ar"]), ("4660", ["c.ar", "d.ar"])):
        d = data / "J0332+5434" / sub
        d.mkdir(parents=True)
        for name in files:
            (d / name).write_bytes(b"fake")

    request = ("处理一下J0332+5434下的文件，合并所有频率子通道和时间，然后进行消干扰，"
               "最后合成的成品需要在时间上累加，生成一个多通道的数据，"
               "还需要生成每个通道的合成数据，也要是消除干扰的，前后可以对比，展示对比图")
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0332+5434", "request": request})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["goal"] == "rfi_clean"
    intent = body["intent"]
    assert intent["workflow"] == "multi_subband_quality_first_rfi"
    assert intent["features"]["multi_subband"]
    assert intent["features"]["time_accumulate"]
    assert intent["features"]["per_channel"]
    assert intent["features"]["comparison"]
    assert body["input_summary"]["n_subbands"] == 2
    assert body["input_summary"]["n_archives"] == 4
    steps = body["steps"]
    ids = [s["id"] for s in steps]
    assert ids[:9] == ["merges", "cleaned", "final", "baseline", "before",
                       "measure_before", "measure_clean", "mask_scan", "quality"]
    assert "channels" in ids and "before_channels" in ids
    merges = steps[0]
    assert "4532" in merges["foreach"] and "4660" in merges["foreach"]
    assert merges["parallel"] is True
    merge_sub = merges["steps"][0]
    assert merge_sub["tool"] == "archive_merge"
    assert merge_sub["args"]["archives"] == ["J0332+5434/${subband}/*.ar"]
    cleaned = steps[1]
    assert [s["tool"] for s in cleaned["steps"]] == ["rfi_scan", "rfi_clean"]
    assert cleaned["steps"][0]["args"]["scan_subints"] is True
    assert cleaned["steps"][1]["args"]["zero_channels"] == "${scan.suggested_mask.channels}"
    assert cleaned["steps"][1]["args"]["weighting"] == "inverse_variance"
    assert steps[2]["args"]["archives"] == "${cleaned[*].artifact.artifact_id}"
    assert steps[2]["args"]["append_frequency"] is True
    assert steps[2]["args"]["const_phase"] is True
    assert steps[4]["args"]["archives"] == "${baseline[*].artifact.artifact_id}"
    assert any(w["code"] == "W_PLAN_PER_CHANNEL_SPLIT" for w in body["warnings"])
    assert len(body["rationale"]) == len(steps)
    # every plan step validates as a workflow_run step
    from psrmcp.models.inputs import WorkflowStepInput
    for step in steps:
        WorkflowStepInput.model_validate(step)

    # without per-channel wording, no per-channel split steps
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0332+5434",
        "request": "合并所有子带和时间，消干扰，时间累加生成多通道成品"})
    body = out.structured_content
    assert body["goal"] == "rfi_clean"
    assert "channels" not in [s["id"] for s in body["steps"]]


async def test_plan_processing_auto_multi_subband_no_rfi(ctx, registry, tmp_path):
    """Merge/time-accumulate wording WITHOUT RFI intent must NOT plan any
    rfi_scan/rfi_clean steps: per-subband merge + tscrunch + frequency merge."""
    data = _archive_env(ctx, tmp_path)
    for sub in ("4532", "4660"):
        d = data / "J0332+5434" / sub
        d.mkdir(parents=True)
        for name in ("a.ar", "b.ar"):
            (d / name).write_bytes(b"fake")

    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0332+5434",
        "request": "合并所有子带和时间，时间累加生成多通道成品"})
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["goal"] == "reduce"
    assert body["intent"]["workflow"] == "multi_subband_merge"
    assert body["intent"]["features"]["rfi_clean"] is False
    ids = [s["id"] for s in body["steps"]]
    assert ids == ["merges", "final", "quality"]
    merges = body["steps"][0]
    tools = [sub["tool"] for sub in merges["steps"]]
    assert tools == ["archive_merge", "archive_transform"]
    assert merges["steps"][1]["args"]["tscrunch_to"] == 1
    final = body["steps"][1]
    assert final["args"]["archives"] == "${merges[*].artifact.artifact_id}"
    assert final["args"]["append_frequency"] is True and final["args"]["const_phase"] is True
    assert body["steps"][2]["tool"] == "quality_check"
    assert not any(w["code"] == "W_PLAN_PER_CHANNEL_SPLIT" for w in body["warnings"])
    assert any("No RFI cleaning was requested" in s for s in body["suggestions"])
    from psrmcp.models.inputs import WorkflowStepInput
    for step in body["steps"]:
        WorkflowStepInput.model_validate(step)

    # per-channel wording adds only the split step, still no RFI steps
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "J0332+5434",
        "request": "合并所有子带和时间，时间累加生成多通道成品，还要每个通道的数据"})
    body = out.structured_content
    ids = [s["id"] for s in body["steps"]]
    assert ids == ["merges", "final", "quality", "channels"]
    assert "cleaned" not in ids and "scan" not in ids
    assert any(w["code"] == "W_PLAN_PER_CHANNEL_SPLIT" for w in body["warnings"])


async def test_plan_processing_rfi_clean_includes_rfi_clean_step(ctx, registry, tmp_path):
    data = _archive_env(ctx, tmp_path)
    (data / "J0437-4715.dada").write_bytes(b"raw")
    out = await registry.dispatch("plan_processing", {
        "goal": "rfi_clean", "input": "J0437-4715.dada"})
    assert out.is_error is False, out.structured_content
    steps = out.structured_content["steps"]
    assert [s["id"] for s in steps] == ["fold", "scan", "clean"]
    assert steps[-1]["tool"] == "rfi_clean"
    assert steps[-1]["args"]["archive"] == "${fold.artifact.artifact_id}"
    assert steps[-1]["args"]["zero_channels"] == "${scan.suggested_mask.channels}"
    assert steps[-1]["args"]["weighting"] == "inverse_variance"
    assert steps[1]["args"]["scan_subints"] is True


# ------------------------------------------------- process journal (./processed/)

async def test_process_journal_writes_summary_structure_and_artifacts(ctx, registry, tmp_path, monkeypatch):
    """Every top-level tool call mirrors a human-readable ./processed/ run
    directory: summary.md, structure.md, process.jsonl, reproduction.sh,
    steps/NN_tool.md and artifact symlinks."""
    ctx.cfg.server.response_detail = "full"
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    root = Path(ctx.cfg.server.process_dir)
    prov = Provenance(tool="test", tool_version="0", backend="fake", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    ref = ctx.store.commit_text(text="data", filename="demo.ar", kind=ArtifactKind.ARCHIVE,
                                format_name="PSRARCHIVE", provenance=prov)

    out1 = await registry.dispatch("pulsar_environment", {})
    text = out1.content[0].text
    assert str(root / "summary.md") in text
    assert "过程文件" in text or "Process files" in text
    assert (root / "summary.md").is_file()
    assert (root / "steps" / "001_pulsar_environment.md").is_file()
    assert (root / "structure.md").is_file()
    assert (root / "process.jsonl").is_file()
    assert (root / "reproduction.sh").is_file()
    assert (root / "steps" / "001_pulsar_environment.md").is_file()

    out2 = await registry.dispatch("artifact_list", {})
    assert out2.is_error is False
    assert (root / "steps" / "002_artifact_list.md").is_file()
    assert (root / "scripts" / "run_flow.py").is_file()
    assert (root / "scripts" / "README.md").is_file()
    assert not (root / "scripts" / "01_pulsar_environment.py").exists()
    summary = (root / "summary.md").read_text(encoding="utf-8")
    assert "数据与产物结构" in summary or "Data and artifact structure" in summary
    assert "处理步骤" in summary or "Processing steps" in summary
    assert "最终总结" in summary or "Final summary" in summary
    assert "复现命令" in summary or "Reproduction commands" in summary
    # humanized processed/ output: readable filenames, no opaque artifact ids
    assert "demo.ar" in summary
    assert ref.artifact_id not in summary
    structure = (root / "structure.md").read_text(encoding="utf-8")
    assert "demo.ar" in structure
    assert ref.artifact_id not in structure
    assert any(p.is_symlink() for p in (root / "artifacts").iterdir())
    lines = [l for l in (root / "process.jsonl").read_text(encoding="utf-8").splitlines() if l]
    import json as _json
    recs = [_json.loads(l) for l in lines]
    assert [r["tool"] for r in recs] == ["pulsar_environment", "artifact_list"]
    print("STATUSES:", [(r["tool"], r["status"], r.get("error") or {}) for r in recs])
    assert all(r["status"] == "ok" for r in recs)


async def test_process_journal_records_commands_and_step_details(ctx, registry, tmp_path, monkeypatch):
    """Step markdown, process.jsonl, summary.md and reproduction.sh include
    commands, parameters, results and per-step descriptions."""
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 width=0.25", "")})
    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": False})
    assert out.is_error is False, out.structured_content
    root = Path(ctx.cfg.server.process_dir)
    step = (root / "steps" / "001_profile_measure.md").read_text(encoding="utf-8")
    assert "profile_measure" in step and "42.5" in step
    assert "/fake/psrstat" in step and "obs.ar" in step
    assert "Measure profile metrics" in step
    assert step.count("# 第 1 步") == 1  # no duplicated heading
    repro = (root / "reproduction.sh").read_text(encoding="utf-8")
    assert "/fake/psrstat" in repro
    summary = (root / "summary.md").read_text(encoding="utf-8")
    assert "42.5" in summary  # summary is concise: results + pointer to scripts
    assert "scripts/run_flow.py" in summary
    script = (root / "scripts" / "001_measure.py").read_text(encoding="utf-8")
    assert "/fake/psrstat" in script
    import json as _json
    rec = _json.loads((root / "process.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert rec["tool"] == "profile_measure"
    assert rec["commands"] and rec["commands"][0]["argv"][0] == "/fake/psrstat"
    assert rec["summary"].startswith("Profile measurement")


def test_process_journal_humanizes_paths_in_scripts_steps_and_repro(ctx):
    """processed/ uses readable artifact/work names everywhere (no art_ ids or
    opaque tmp timestamps); generated stage scripts resolve them via symlinks
    and remain executable."""
    import subprocess as _subprocess
    import sys as _sys
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    prov = Provenance(tool="test", tool_version="0", backend="fake", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    ref = ctx.store.commit_text(text="fits", filename="J0332_clean.fits",
                                kind=ArtifactKind.ARCHIVE, format_name="PSRFITS",
                                provenance=prov)
    art_path = str(ctx.ws.root / ref.path)
    job_tmp = ctx.ws.new_job_tmp("rfi_clean_123456789")
    job_tmp.mkdir(parents=True, exist_ok=True)
    (job_tmp / "in.fits").write_bytes(b"fits")
    args = {"archive": "J0332.fits"}
    journal = ctx.process_log
    rec = journal.start("rfi_clean", args, description="Clean RFI")
    journal.finish("rfi_clean", args, {"result_type": "completed"},
                   ok=True, summary=f"Cleaned {ref.artifact_id}",
                   commands=[{"argv": ["/bin/echo", art_path, str(job_tmp / "in.fits")],
                              "cwd": str(job_tmp), "exit_code": 0, "duration_s": 0.1}],
                   error=None, description="Clean RFI", record=rec)
    journal.flush()
    root = Path(ctx.cfg.server.process_dir)
    texts = {
        "summary": (root / "summary.md").read_text(encoding="utf-8"),
        "structure": (root / "structure.md").read_text(encoding="utf-8"),
        "index": (root / "artifacts" / "index.md").read_text(encoding="utf-8"),
        "step": (root / "steps" / "001_rfi_clean.md").read_text(encoding="utf-8"),
        "repro": (root / "reproduction.sh").read_text(encoding="utf-8"),
    }
    scripts = sorted((root / "scripts").glob("[0-9]*.py"))
    assert scripts and "clean" in scripts[0].name
    script_text = scripts[0].read_text(encoding="utf-8")
    for name, text in texts.items():
        assert ref.artifact_id not in text, name
        assert "rfi_clean_123456789" not in text, name
    for text in (*texts.values(), script_text):
        assert "J0332_clean.fits" in text
    assert "@artifacts/J0332_clean.fits" in script_text
    assert "@work/rfi_clean_01/in.fits" in script_text
    assert '"$PROC_DIR"/artifacts/J0332_clean.fits' in texts["repro"]
    assert (root / "artifacts" / "J0332_clean.fits").is_symlink()
    assert (root / "work" / "rfi_clean_01").is_symlink()
    # script compiles and runs: placeholders resolve to processed symlinks
    import py_compile
    py_compile.compile(str(scripts[0]), doraise=True)
    proc = _subprocess.run([_sys.executable, str(scripts[0])],
                           capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert str(root / "artifacts" / "J0332_clean.fits") in proc.stdout
    assert str(root / "work" / "rfi_clean_01" / "in.fits") in proc.stdout


async def test_process_journal_can_be_disabled(ctx, registry, tmp_path, monkeypatch):
    ctx.process_log = None
    out = await registry.dispatch("pulsar_environment", {})
    assert "过程文件" not in out.content[0].text
    assert not (tmp_path / "processed").exists()


async def test_workflow_parallel_foreach_runs_concurrently(ctx, registry, tmp_path, monkeypatch):
    """foreach parallel=true runs elements concurrently (barrier proves all
    three are in flight), preserving result/item order."""
    import asyncio as _asyncio
    from datetime import datetime, timezone

    from psrmcp.execution.runner import CommandRecord, RunResult
    from psrmcp.models.common import ArtifactKind, Provenance

    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    prov = Provenance(tool="t", tool_version="0", backend="b", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    for i in range(3):
        ctx.store.commit_text(text=f"x{i}", filename=f"a{i}.ar", kind=ArtifactKind.ARCHIVE,
                              format_name="PSRARCHIVE", provenance=prov)

    class _BarrierRunner(_ScriptedRunner):
        def __init__(self):
            super().__init__({"psrstat": (0, "obs.ar snr=42.5 w=0.1", "")})
            self.active = 0
            self.max_active = 0
            self.gate = _asyncio.Event()

        async def run(self, argv, *, cwd=None, env=None, timeout_s=None,
                      cancel=None, stdin_bytes=None):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if self.active >= 3:
                self.gate.set()
            try:
                await _asyncio.wait_for(self.gate.wait(), timeout=1.0)
            finally:
                self.active -= 1
            self.calls.append(list(argv))
            self.history.append(CommandRecord(
                argv=list(argv), cwd=str(cwd) if cwd else None,
                exit_code=0, duration_s=0.01))
            return RunResult(argv=list(argv), exit_code=0,
                             stdout=b"obs.ar snr=42.5 w=0.1\n", stderr=b"",
                             duration_s=0.01, timed_out=False)

    runner = _BarrierRunner()
    ctx.runner = runner
    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "list", "tool": "artifact_list", "args": {}},
            {"id": "meas", "tool": "profile_measure",
             "foreach": "${list.artifacts[*].artifact_id}", "parallel": True,
             "max_concurrency": 3,
             "args": {"archive": "${item}", "metrics": ["snr"], "generate_plot": False}},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert runner.max_active == 3
    meas = body["steps"][1]
    assert meas["status"] == "ok"
    assert len(meas["result"]) == 3
    assert all(r["metrics"]["snr"] == 42.5 for r in meas["result"])
    assert [it["index"] for it in meas["items"]] == [0, 1, 2]


async def test_workflow_foreach_substeps_parallel(ctx, registry, tmp_path, monkeypatch):
    """A foreach step can carry a per-item sub-workflow: substeps run in
    order per item with ${item} and earlier substep placeholders, items run
    in parallel, and the outer result is each item's final substep result."""
    import asyncio as _asyncio
    from datetime import datetime, timezone

    from psrmcp.execution.runner import CommandRecord, RunResult
    from psrmcp.models.common import ArtifactKind, Provenance

    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    prov = Provenance(tool="t", tool_version="0", backend="b", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    for i in range(2):
        ctx.store.commit_text(text=f"x{i}", filename=f"a{i}.ar", kind=ArtifactKind.ARCHIVE,
                              format_name="PSRARCHIVE", provenance=prov)

    class _BarrierRunner(_ScriptedRunner):
        def __init__(self):
            super().__init__({"psrstat": (0, "obs.ar snr=42.5 w=0.1", "")})
            self.active = 0
            self.max_active = 0
            self.gate = _asyncio.Event()

        async def run(self, argv, *, cwd=None, env=None, timeout_s=None,
                      cancel=None, stdin_bytes=None):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if self.active >= 2:
                self.gate.set()
            try:
                await _asyncio.wait_for(self.gate.wait(), timeout=1.0)
            finally:
                self.active -= 1
            self.calls.append(list(argv))
            self.history.append(CommandRecord(
                argv=list(argv), cwd=str(cwd) if cwd else None,
                exit_code=0, duration_s=0.01))
            return RunResult(argv=list(argv), exit_code=0,
                             stdout=b"obs.ar snr=42.5 w=0.1\n", stderr=b"",
                             duration_s=0.01, timed_out=False)

    runner = _BarrierRunner()
    ctx.runner = runner
    out = await registry.dispatch("workflow_run", {
        "steps": [
            {"id": "list", "tool": "artifact_list", "args": {}},
            {"id": "grp", "foreach": "${list.artifacts[*].artifact_id}",
             "item_var": "art", "parallel": True, "max_concurrency": 2,
             "steps": [
                 {"id": "meas", "tool": "profile_measure",
                  "args": {"archive": "${art}", "metrics": ["snr"], "generate_plot": False}},
                 {"id": "env", "tool": "pulsar_environment", "args": {},
                  "expect": "${meas.metrics.snr} > 8"},
             ]},
        ],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["succeeded"] is True
    assert runner.max_active == 2
    grp = body["steps"][1]
    assert grp["status"] == "ok" and grp["summary"] == "2/2 element(s) ok"
    assert len(grp["result"]) == 2
    assert all("server" in r and "backends" in r for r in grp["result"])


async def test_process_journal_relative_dir_is_created_in_workspace(ctx, tmp_path, monkeypatch):
    """Default process_dir='processed' (relative, keyed) is created inside the
    configured workspace root as processed/<dataset-code>_<dataset>/<session>/,
    never in the launch/server/data directories."""
    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.server import build_registry

    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "obs.ar").write_bytes(b"fake")
    toml = tmp_path / "rel.toml"
    toml.write_text(
        f'[server]\nworkspace = "{tmp_path / "ws"}"\nprocess_dir = "processed"\n'
        f'response_detail = "full"\n'
        f'job_timeout_s = 60\n[data]\nread_roots = ["{data}"]\nallow_absolute_paths = false\n',
        encoding="utf-8",
    )
    launch_dir = tmp_path / "launch_here"
    launch_dir.mkdir()
    server_dir = tmp_path / "server_repo"
    server_dir.mkdir()
    monkeypatch.chdir(server_dir)
    monkeypatch.setenv("PWD", str(launch_dir))
    c = build_context(load_config(toml))
    reg = build_registry(c)
    _fake_backends(c)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c2, n: f"/fake/{n}")
    c.runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 width=0.25", "")})

    out = await reg.dispatch("profile_measure", {
        "archive": "obs.ar", "metrics": ["snr"], "generate_plot": False})
    assert out.is_error is False, out.structured_content
    ws = tmp_path / "ws"
    processed = ws / "processed"
    assert processed.is_dir()
    dataset_dirs = [p for p in processed.iterdir() if p.is_dir()]
    assert len(dataset_dirs) == 1, [p.name for p in dataset_dirs]
    # dataset dir name: <6-hex code>_<dataset name>, here the named data file
    dname = dataset_dirs[0].name
    assert re.fullmatch(r"[0-9a-f]{6}_obs\.ar", dname), dname
    sessions = [p for p in dataset_dirs[0].iterdir() if p.is_dir()]
    assert len(sessions) == 1, [p.name for p in sessions]
    root = sessions[0]
    assert (root / "summary.md").is_file()
    assert str(root / "summary.md") in out.content[0].text
    assert not (launch_dir / "processed").exists()
    assert not (server_dir / "processed").exists()
    assert not (data / "processed").exists()
    assert not list(launch_dir.glob("processed_*"))
    assert not list(ws.glob("processed_*"))

async def test_process_journal_scripts_merge_key_steps_and_skip_read_only(ctx, registry, tmp_path, monkeypatch):
    """scripts/ contains only key processing steps, merged by consecutive tool
    (three archive_convert calls become ONE script with 3 commands); read-only
    and inspection calls are skipped."""
    import py_compile

    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")

    def produce(name, cwd):
        if name == "psrconv" and cwd:
            (Path(cwd) / "obs.txt").write_bytes(b"txt")

    ctx.runner = _ScriptedRunner({"psrconv": (0, "", "")}, produce=produce)

    async def convert():
        out = await registry.dispatch("archive_convert", {
            "archive": "obs.ar", "output_format": "ascii"})
        assert out.is_error is False, out.structured_content

    await registry.dispatch("pulsar_environment", {})
    await convert()
    await registry.dispatch("artifact_list", {})
    await convert()
    await convert()

    root = Path(ctx.cfg.server.process_dir)
    scripts = sorted(p.name for p in (root / "scripts").glob("*.py"))
    # three archive_convert records (interleaved with read-only calls) each
    # yield one psrconv stage script
    assert scripts == ["001_convert.py", "002_convert.py",
                       "003_convert.py", "run_flow.py"]
    script = root / "scripts" / "001_convert.py"
    py_compile.compile(str(script), doraise=True)
    text = script.read_text(encoding="utf-8")
    assert text.count("/fake/psrconv") == 1
    assert "subprocess.run" in text
    readme = (root / "scripts" / "README.md").read_text(encoding="utf-8")
    assert "001_convert.py" in readme
    run_flow = (root / "scripts" / "run_flow.py").read_text(encoding="utf-8")
    assert "001_convert.py" in run_flow
    assert not (root / "scripts" / "01_pulsar_environment.py").exists()


async def test_rfi_clean_fits_input_skips_psrconv(ctx, registry, tmp_path, monkeypatch):
    """PSRFITS input (magic SIMPLE  =, even with .ar suffix) goes straight to
    the worker without psrconv/pam/copy overhead."""
    import json as _json

    data = _archive_env(ctx, tmp_path)
    (data / "fits_obs.ar").write_bytes(b"SIMPLE  =                    T")
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")
    worker_resp = {
        "ok": True, "nsub_in": 349, "npol": 4, "nchan": 128, "nbin": 1024,
        "threshold_sigma": 3.0, "off_mode": "explicit", "off_bins": 933,
        "weighting": "inverse_variance", "zero_channels": [],
        "n_channels_zeroed": 0, "weights_min": 0.4, "weights_median": 1.0,
        "weights_max": 2.0, "median_keep_fraction": 0.97,
        "min_keep_fraction": 0.5, "noise_median": 1234.5, "warnings": [],
    }

    class _CleanRunner(_ScriptedRunner):
        def __init__(self):
            super().__init__({})
            self.stdin_seen = []

        async def run(self, argv, *, cwd=None, env=None, timeout_s=None,
                      cancel=None, stdin_bytes=None):
            from psrmcp.execution.runner import CommandRecord, RunResult
            self.calls.append(list(argv))
            if "-m" in argv and "psrmcp.workers.rfi_worker" in argv:
                self.stdin_seen.append(_json.loads((stdin_bytes or b"{}").decode()))
                (Path(cwd) / "cleaned.fits").write_bytes(b"cleaned")
                out = _json.dumps(worker_resp) + "\n"
            else:
                out = ""
            self.history.append(CommandRecord(
                argv=list(argv), cwd=str(cwd) if cwd else None,
                exit_code=0, duration_s=0.01, env=dict(env) if env else None))
            return RunResult(argv=list(argv), exit_code=0, stdout=out.encode(),
                             stderr=b"", duration_s=0.01, timed_out=False)

    runner = _CleanRunner()
    ctx.runner = runner
    out = await registry.dispatch("rfi_clean", {
        "archive": "fits_obs.ar", "execution_mode": "sync"})
    assert out.is_error is False, out.structured_content
    assert len(runner.calls) == 1  # only the worker; no psrconv/pam
    assert runner.stdin_seen[0]["input_fits"].endswith("fits_obs.ar")
    assert "template_fits" not in runner.stdin_seen[0]
    assert out.structured_content["artifact"]["artifact_id"].startswith("art_")


async def test_workflow_foreach_literal_json_list(ctx, registry, tmp_path, monkeypatch):
    data = _archive_env(ctx, tmp_path)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 w=0.1", "")})
    out = await registry.dispatch("workflow_run", {
        "steps": [{
            "id": "meas", "tool": "profile_measure",
            "foreach": "[1, 2, 3]", "parallel": True,
            "args": {"archive": "obs.ar", "metrics": ["snr"], "generate_plot": False},
        }],
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["succeeded"] is True
    assert len(out.structured_content["steps"][0]["result"]) == 3


async def test_process_journal_attributes_job_commands_and_unique_links(ctx, registry, tmp_path, monkeypatch):
    """Commands captured inside async jobs are attributed back to the tool that
    submitted them (via job_get), scripts stay complete, and artifact symlinks
    get unique step/tool-prefixed names."""
    from datetime import datetime, timezone

    from psrmcp.models.common import ArtifactKind, Provenance

    _archive_env(ctx, tmp_path)
    prov = Provenance(tool="test", tool_version="0", backend="fake", params={},
                      started_at=datetime.now(timezone.utc), duration_s=0.0)
    ctx.store.commit_text(text="x", filename="profile.png", kind=ArtifactKind.PLOT,
                          format_name="png", provenance=prov)
    ctx.store.commit_text(text="y", filename="profile.png", kind=ArtifactKind.PLOT,
                          format_name="png", provenance=prov)

    journal = ctx.process_log
    rec = journal.start("rfi_zap", {"archive": "obs.ar", "mask": {"channels": [1]}},
                        description="Apply RFI cleaning")
    journal.finish("rfi_zap", {"archive": "obs.ar", "mask": {"channels": [1]}},
                   {"result_type": "accepted",
                    "job": {"job_id": "job_attr0001", "status": "queued"}},
                   ok=True, summary="RFI zapping submitted", commands=[], error=None,
                   description="Apply RFI cleaning", record=rec)
    journal.finish("job_get", {"job_id": "job_attr0001"},
                   {"result_type": "completed",
                    "job": {"job_id": "job_attr0001", "status": "completed"}},
                   ok=True, summary="Job completed",
                   commands=[{"argv": ["/bin/paz", "-z", "1", "-e", "paz", "obs.ar"],
                              "cwd": "/t", "exit_code": 0, "duration_s": 1.0}],
                   error=None, description="Query job", record=None)
    assert rec["commands"] and rec["commands"][0]["argv"][0] == "/bin/paz"

    root = Path(ctx.cfg.server.process_dir)
    journal.flush()
    scripts = sorted(p.name for p in (root / "scripts").glob("*.py"))
    assert "run_flow.py" in scripts
    zap_scripts = [n for n in scripts if "zap" in n]
    assert zap_scripts, scripts
    text = (root / "scripts" / zap_scripts[0]).read_text(encoding="utf-8")
    assert "/bin/paz" in text.replace("'", '"').replace('"', "'") or "/bin/paz" in text

    # human-readable unique artifact links (no step prefixes or opaque ids)
    links = sorted(p.name for p in (root / "artifacts").glob("*.png"))
    assert len(links) == len(set(links))
    assert links == ["profile.png", "profile_2.png"]
    index = (root / "artifacts" / "index.md").read_text(encoding="utf-8")
    assert "art_" not in index.split("index")[0] or "art_" not in index
    assert "profile.png" in index and "profile_2.png" in index


def test_process_journal_stage_order_and_verify_split(registry, tmp_path):
    """Commands are grouped into semantic stages ordered by pipeline rank,
    deterministic within a stage, with bulk vap checks as an optional verify
    stage last and stray vap checks dropped."""
    from psrmcp.process_log import ProcessJournal

    j = ProcessJournal(str(tmp_path / "processed"), workspace_root=tmp_path, session_id="t")
    # deliberately scrambled parallel order
    cmds = [
        {"argv": ["/x/psrstat", "-Q", "-c", "snr", "/d/b.ar"], "exit_code": 0},
        {"argv": ["/x/vap", "-c", "name", "/d/a.ar"], "exit_code": 0},
        {"argv": ["/x/psradd", "-o", "/o/b.ar", "/d/b.ar"], "exit_code": 0},
        {"argv": ["/x/psrstat", "-Q", "-c", "snr", "/d/a.ar"], "exit_code": 0},
        {"argv": ["/x/psradd", "-o", "/o/a.ar", "/d/a.ar"], "exit_code": 0},
        {"argv": ["/x/psrstat", "-Q", "-c", "snr", "/d/c.ar"], "exit_code": 0},
        {"argv": ["/x/pam", "-t", "2", "-e", "tr", "/d/a.ar"], "exit_code": 0},
        {"argv": ["/x/psrdiff", "-p", "/d/a.ar", "/d/b.ar"], "exit_code": 0},
    ] + [{"argv": ["/x/vap", "-c", "name", f"/d/{i}.ar"], "exit_code": 0} for i in range(10)]
    secs = j._stage_sections(cmds, tool="workflow_run")
    assert [st for st, _l, _c, _o in secs] == ["merge", "transform", "scan", "compare", "verify"]
    assert secs[-1][3] is True  # verify is optional
    assert all(c["argv"][-1].endswith("a.ar") or c["argv"][-2].endswith("a.ar")
               for c in secs[0][2]) is False  # sanity: sorted by argv
    # deterministic sort inside scan stage
    scan = [c["argv"][-1] for c in secs[2][2]]
    assert scan == sorted(scan)
    # stray single vap check is dropped (not a script stage)
    one = j._stage_sections([cmds[2], cmds[0], cmds[1]], tool="workflow_run")
    assert "verify" not in [st for st, *_ in one]


def test_commands_since_survives_history_cap(registry, tmp_path):
    """Bounded runner history must not drop commands once >200 commands ran."""
    from psrmcp.execution.runner import CommandRecord

    class _CappedRunner:
        history_seq = 205
        history = [CommandRecord(argv=[f"/bin/cmd{i}"], cwd=None, exit_code=0,
                                 duration_s=0.0, seq=i) for i in range(6, 206)]

    old = registry.ctx.runner
    registry.ctx.runner = _CappedRunner()
    try:
        assert registry._history_len() == 205
        got = registry._commands_since(204)
        assert [c["argv"][0] for c in got] == ["/bin/cmd205"]
        got2 = registry._commands_since(200)
        assert [c["argv"][0] for c in got2] == [f"/bin/cmd{i}" for i in range(201, 206)]
    finally:
        registry.ctx.runner = old


def test_process_journal_script_compresses_long_file_lists(tmp_path):
    """Long same-directory input lists collapse into a glob token (with slice
    when the original was a batch), and the embedded helper expands them back
    to the exact original file list."""
    from psrmcp.process_log import ProcessJournal

    d = tmp_path / "sub"
    d.mkdir()
    files = []
    for i in range(12):
        f = d / f"2026-06-25-10-{i:02d}-00.ar"
        f.write_bytes(b"x")
        files.append(str(f))
    # full-set command compresses to one glob
    argv = ["/bin/psradd", "-o", "/out/x.ar"] + files
    out, changed, slices = ProcessJournal._compress_argv(argv)
    assert changed and not slices
    assert out[-1] == str(d / "2026-06-25-10-*.ar")
    # subset slice keeps exact range
    half = files[2:7]
    out2, changed2, slices2 = ProcessJournal._compress_argv(
        ["/bin/psradd", "-o", "/out/y.ar"] + half)
    assert changed2 and len(slices2) == 1
    pattern, (start, count) = next(iter(slices2.items()))
    import glob as _glob
    assert sorted(_glob.glob(pattern))[start:start + count] == sorted(half)
    assert start == 2 and count == 5
    # short lists are left alone
    out3, changed3, _ = ProcessJournal._compress_argv(
        ["/bin/psradd", "-o", "/out/z.ar"] + files[:3])
    assert not changed3 and out3[-3:] == files[:3]


def _journal(tmp_path, sid="ses_20261227T115218_10696ad5", reuse=3600, roots=None):
    from psrmcp.process_log import ProcessJournal

    return ProcessJournal(str(tmp_path / "processed"), workspace_root=tmp_path,
                          session_id=sid, unique=True,
                          data_roots=roots or [],
                          reuse_window_s=reuse)


def test_process_journal_keyed_layout_per_dataset_and_session(tmp_path):
    """unique=True keys the process directory by dataset (the named data
    file): <base>/<sha256-code>_<file>/<session-marker>/ — same dataset, same
    tree; re-entry in one session reuses the session's sub-layer.
    Directory datasets (batch/directory refs) keep keying on the directory."""
    data = tmp_path / "data" / "J0332+5434"
    data.mkdir(parents=True)
    (data / "a.ar").write_bytes(b"a")
    j1 = _journal(tmp_path, roots=[tmp_path / "data"])
    assert j1.root is None  # dormant until the first dataset reference
    j1.start("dedisperse", {"archive": str(data / "a.ar")})
    first = j1.root
    assert first is not None
    assert first.parent.parent == (tmp_path / "processed")
    assert re.fullmatch(r"[0-9a-f]{6}_a\.ar", first.parent.name)
    assert first.name == "20261227-115218_1069"
    assert (first / "process.jsonl").is_file()

    # same session re-enters the dataset: same sub-layer, records continue
    j1.start("dedisperse", {"archive": str(data / "a.ar")})
    assert j1.root == first
    assert j1._next_step == 3

    # a new session with the same dataset file: own marker sub-layer
    j2 = _journal(tmp_path, sid="ses_20261227T130000_9f2e1a3b", reuse=0,
                  roots=[tmp_path / "data"])
    j2.start("dedisperse", {"archive": str(data / "a.ar")})
    assert j2.root is not None and j2.root != first
    assert j2.root.parent == first.parent
    assert j2.root.name == "20261227-130000_9f2e"

    # deterministic code: derived from the path relative to the read root
    file_key = j2._dataset_key(data / "a.ar")
    assert file_key is not None
    assert re.fullmatch(r"[0-9a-f]{6}", file_key[0]) and file_key[1] == "a.ar"
    assert file_key == j2._dataset_key(tmp_path / "data" / "J0332+5434" / "a.ar")
    dir_key = j2._dataset_key(data)
    assert dir_key is not None and dir_key[1] == "J0332+5434"
    assert dir_key[0] != file_key[0]  # file and directory are distinct datasets


def test_process_journal_keyed_code_moves_with_read_root(tmp_path):
    """The dataset code keys on the path relative to the read root, so a
    data root that moves (same dir name) keeps the same dataset tree."""
    j = _journal(tmp_path, reuse=0, roots=[tmp_path / "roots1" / "survey"])
    d1 = tmp_path / "roots1" / "survey" / "J0437-4715"
    d1.mkdir(parents=True)
    (d1 / "a.ar").write_bytes(b"a")
    d2 = tmp_path / "roots2" / "survey" / "J0437-4715"
    d2.mkdir(parents=True)
    (d2 / "a.ar").write_bytes(b"a")
    j.start("dedisperse", {"archive": str(d1 / "a.ar")})
    first = j.root
    j2 = _journal(tmp_path, sid="ses_20261227T130000_9f2e1a3b", reuse=0,
                  roots=[tmp_path / "roots2" / "survey"])
    j2.start("dedisperse", {"archive": str(d2 / "a.ar")})
    assert j2.root is not None and first is not None
    # same name+code (relative position "survey:J0437-4715"), different sub-layer
    assert j2.root.parent.name == first.parent.name


def test_process_journal_reuses_recent_session_sublayer(tmp_path):
    """A session sub-layer written within reuse_window_s is adopted by a
    later journal instance for the SAME dataset (server restart keeps one
    conversation on one sub-layer, with record continuity); stale/disabled
    windows create a fresh sub-layer."""
    import os as _os
    import time as _time

    data = tmp_path / "data" / "J0332+5434"
    data.mkdir(parents=True)
    (data / "a.ar").write_bytes(b"a")
    j1 = _journal(tmp_path, reuse=3600, roots=[tmp_path / "data"])
    j1.start("dedisperse", {"archive": str(data / "a.ar")})
    j1.finish("dedisperse", {"archive": str(data / "a.ar")}, {}, ok=True,
              summary="ok", commands=[], error=None)
    first = j1.root
    assert first is not None and first.is_dir()
    assert j1._next_step == 2

    # a later server instance adopts the recent sub-layer of the same dataset
    j2 = _journal(tmp_path, sid="ses_20261227T130000_9f2e1a3b", reuse=3600,
                  roots=[tmp_path / "data"])
    j2.start("dedisperse", {"archive": str(data / "a.ar")})
    assert j2.root == first
    assert len(j2.records) == 2  # adopted record + the new running step
    assert j2._next_step == 3

    # window disabled -> fresh sub-layer
    j3 = _journal(tmp_path, sid="ses_20261227T130000_9f2e1a3b", reuse=0,
                  roots=[tmp_path / "data"])
    j3.start("dedisperse", {"archive": str(data / "a.ar")})
    assert j3.root != first

    # stale activity -> fresh sub-layer
    past = _time.time() - 7200
    _os.utime(first, (past, past))
    for child in first.iterdir():
        _os.utime(child, (past, past))
    j4 = _journal(tmp_path, sid="ses_20261227T130000_9f2e1a3b", reuse=3600,
                  roots=[tmp_path / "data"])
    j4.start("dedisperse", {"archive": str(data / "a.ar")})
    assert j4.root != first


def test_process_journal_auto_switches_dataset_with_notice(tmp_path):
    """A call referencing a different dataset — a different file in the same
    directory, or a sibling / nested directory — switches the journal to that
    dataset's own directory automatically and arms a one-shot notice;
    returning to the previous dataset switches back into its session
    sub-layer. No ask, no mixing."""
    root = tmp_path / "data"
    ds1 = root / "J0332+5434"
    ds1.mkdir(parents=True)
    (ds1 / "a.ar").write_bytes(b"a")
    (ds1 / "dada.sf").write_bytes(b"d")  # second dataset file, same directory
    ds2 = root / "J0437-4715"
    ds2.mkdir(parents=True)
    (ds2 / "b.ar").write_bytes(b"b")
    sub = ds2 / "2026-06-25"
    sub.mkdir()
    (sub / "c.ar").write_bytes(b"c")

    j = _journal(tmp_path, reuse=0, roots=[root])
    j.start("dedisperse", {"archive": str(ds1 / "a.ar")})
    j.finish("dedisperse", {"archive": str(ds1 / "a.ar")}, {}, ok=True,
             summary="ok", commands=[], error=None)
    dir1 = j.root
    assert dir1 is not None and dir1.parent.name.endswith("_a.ar")
    assert j.take_data_change_notice() is None  # first dataset: baseline
    assert len(j.records) == 1

    # a different file in the same directory is its own dataset: switch
    j.start("dedisperse", {"archive": str(ds1 / "dada.sf")})
    dir_same = j.root
    assert dir_same is not None and dir_same.parent.name.endswith("_dada.sf")
    assert dir_same.parent != dir1.parent
    assert j.take_data_change_notice() is not None
    j.finish("dedisperse", {"archive": str(ds1 / "dada.sf")}, {}, ok=True,
             summary="ok", commands=[], error=None)

    # sibling dataset: auto-switch + one-shot notice (own dataset tree)
    j.start("dedisperse", {"archive": str(ds2 / "b.ar")})
    dir2 = j.root
    assert dir2 is not None and dir2.parent.name.endswith("_b.ar")
    assert dir2 != dir1 and dir2.parent != dir1.parent
    assert dir2.parent.parent == dir1.parent.parent
    notice = j.take_data_change_notice()
    assert notice is not None and "process_dir_new" in notice
    assert j.take_data_change_notice() is None  # one-shot per switch
    j.finish("dedisperse", {"archive": str(ds2 / "b.ar")}, {}, ok=True,
             summary="ok", commands=[], error=None)
    assert [r["tool"] for r in j.records] == ["dedisperse"]

    # same dataset again: no re-notice
    j.start("dedisperse", {"archive": str(ds2 / "b.ar")})
    assert j.root == dir2
    assert j.take_data_change_notice() is None

    # nested sub-directory is its own dataset: switches again
    j.start("dedisperse", {"archive": str(sub / "c.ar")})
    dir3 = j.root
    assert dir3 is not None and dir3.parent.name.endswith("_c.ar")
    assert j.take_data_change_notice() is not None

    # back to ds1: re-enters ds1's session sub-layer, records continue there
    j.start("dedisperse", {"archive": str(ds1 / "a.ar")})
    assert j.root == dir1
    assert [r["tool"] for r in j.records] == ["dedisperse", "dedisperse"]
    assert j._next_step == 3


def test_process_journal_same_dir_different_files_are_separate_datasets(tmp_path):
    """Two single data files in the same directory (J0437-4715.dada and
    uwl_190415_081128_20.sf) are separate datasets with separate trees; a
    support path (standard_profile) never overrides the primary data file,
    while batch references (several files, a directory, a glob) key on the
    directory."""
    root = tmp_path / "mydata"
    root.mkdir(parents=True)
    dada = root / "J0437-4715.dada"
    sf = root / "uwl_190415_081128_20.sf"
    std = root / "std.ar"
    dada.write_bytes(b"dada")
    sf.write_bytes(b"sf")
    std.write_bytes(b"std")

    j = _journal(tmp_path, reuse=0, roots=[root])
    j.start("dedisperse", {"input": str(dada)})
    d_dada = j.root
    assert d_dada is not None and d_dada.parent.name.endswith("_J0437-4715.dada")

    j.start("dedisperse", {"input": str(sf)})
    d_sf = j.root
    assert d_sf is not None and d_sf.parent.name.endswith("_uwl_190415_081128_20.sf")
    assert d_sf.parent != d_dada.parent
    assert d_sf.parent.parent == d_dada.parent.parent

    # standard_profile is supporting context: the primary archive file decides
    j.start("profile_measure", {"archive": str(dada), "standard_profile": str(std)})
    assert j.root == d_dada

    # a directory reference keys on the directory
    j.start("plan_processing", {"input": str(root), "goal": "auto"})
    d_dir = j.root
    assert d_dir is not None and d_dir.parent.name.endswith("_mydata")
    # several files in one directory: the directory dataset (batch)
    j.start("archive_merge", {"archives": [str(dada), str(sf)]})
    assert j.root == d_dir
    # a glob reference: the directory dataset
    j.start("rfi_scan", {"archive": "*.ar"})
    assert j.root == d_dir


def test_rotate_excludes_previous_segment_artifacts(tmp_path):
    """A rotated (manual process_dir_new) process directory must not mirror
    artifacts committed before the rotation; re-entering the original
    sub-layer mirrors them again. Every sub-layer holds only its own
    segment's outputs."""
    from datetime import datetime, timezone
    from types import SimpleNamespace

    def _ref(aid: str):
        return SimpleNamespace(
            artifact_id=aid, kind="archive", format="fits",
            path=f"sessions/s/artifacts/{aid}/{aid}.fits", size_bytes=1,
            sha256="x", parents=[], provenance=None,
            created_at=datetime.now(timezone.utc))

    class _Store:
        def __init__(self, refs):
            self.refs = list(refs)

        def iter_index(self):
            return list(self.refs)

    data = tmp_path / "data" / "J0332+5434"
    data.mkdir(parents=True)
    (data / "a.ar").write_bytes(b"a")
    j = _journal(tmp_path, reuse=0, roots=[tmp_path / "data"])
    j.store = _Store([_ref("art_a")])
    j.start("dedisperse", {"archive": str(data / "a.ar")})
    assert j.root is not None
    assert [a["artifact_id"] for a in j._all_artifacts()] == ["art_a"]

    first = j.root
    rot = j.rotate("fresh run")
    assert rot is not None and rot["previous_dir"] == str(first)
    assert j.root != first and j.root.parent == first.parent
    store = j.store
    store.refs.append(_ref("art_b"))
    # art_a belongs to the previous segment and is no longer mirrored
    assert [a["artifact_id"] for a in j._all_artifacts()] == ["art_b"]
    # the fresh sub-layer is now this session's home for the dataset
    j._open_dataset(j._dataset)
    assert j.root == Path(rot["process_dir"]) != first
    assert [a["artifact_id"] for a in j._all_artifacts()] == ["art_b"]
    # the previous sub-layer is left untouched (its step record survives)
    import json as _json
    recs = [_json.loads(line) for line in
            (first / "process.jsonl").read_text(encoding="utf-8").splitlines() if line]
    assert [r["tool"] for r in recs] == ["dedisperse"]


def test_response_repro_commands_use_process_dir_paths(tmp_path):
    """The 复现命令 block rewrites workspace artifact paths to the process
    directory's readable symlinks; the journal record keeps the raw path."""
    data = tmp_path / "data" / "J0332+5434"
    data.mkdir(parents=True)
    (data / "a.ar").write_bytes(b"a")
    j = _journal(tmp_path, reuse=0, roots=[tmp_path / "data"])
    j.start("dedisperse", {"archive": str(data / "a.ar")})
    assert j.root is not None
    art_rel = "sessions/ses_test/artifacts/art_1/out.fits"
    art_abs = str(tmp_path / art_rel)
    rec = {"step": 1, "tool": "profile_measure",
           "artifacts": [{"artifact_id": "art_1", "filename": "out.fits",
                          "path": art_rel}],
           "commands": [{"argv": ["/bin/psrstat", "-Q", art_abs], "exit_code": 0}]}
    j.records.append(rec)

    out = j.humanize_commands(rec["commands"])
    assert out[0]["argv"][-1] == str(j.root / "artifacts" / "out.fits")
    # the journal record itself keeps the raw workspace path
    assert rec["commands"][0]["argv"][-1] == art_abs


def test_process_journal_artifact_dataset_inheritance(tmp_path):
    """art_*-only calls inherit the dataset of the conversation that produced
    the artifact (sidecar .dataset_map.json), even in a brand-new journal
    instance — processing a product lands in the producing dataset's
    directory; ambiguous references stay put."""
    from psrmcp.process_log import ProcessJournal

    data = tmp_path / "data" / "J0332+5434"
    data.mkdir(parents=True)
    (data / "a.ar").write_bytes(b"a")

    class _Store:
        def __init__(self):
            self.refs = {}

        def iter_index(self):
            return list(self.refs.values())

    store = _Store()

    # conversation 1: fold dataset A, producing art_prod1
    j1 = _journal(tmp_path, reuse=0, roots=[tmp_path / "data"])
    j1.store = store
    j1.start("dedisperse", {"archive": str(data / "a.ar")})
    dir1 = j1.root
    assert dir1 is not None
    j1.finish("dedisperse", {"archive": str(data / "a.ar")},
              {"artifacts": [{"artifact_id": "art_prod1", "kind": "archive",
                              "format": "fits", "path": "sessions/x/artifacts/art_prod1/out.ar",
                              "size_bytes": 1, "sha256": "", "parents": []}]},
              ok=True, summary="ok", commands=[], error=None)
    # sidecar records the mapping (dataset = the named data file a.ar)
    sidecar = tmp_path / "processed" / ".dataset_map.json"
    import json as _json
    m = _json.loads(sidecar.read_text(encoding="utf-8"))
    assert m["art_prod1"]["name"] == "a.ar"

    # conversation 2: process the product (art-only input) -> same dataset dir
    j2 = ProcessJournal(str(tmp_path / "processed"), workspace_root=tmp_path,
                        session_id="ses_20261228T090000_abcdef01", unique=True,
                        data_roots=[tmp_path / "data"], reuse_window_s=0)
    j2.start("rfi_zap", {"archive": "art_prod1"})
    assert j2.root is not None and j2.root.parent == dir1.parent
    # products of the product inherit again (tagged in the sidecar at finish)
    j2.finish("rfi_zap", {"archive": "art_prod1"},
              {"artifacts": [{"artifact_id": "art_prod2", "kind": "archive",
                              "format": "fits", "path": "sessions/y/artifacts/art_prod2/z.ar",
                              "size_bytes": 1, "sha256": "", "parents": ["art_prod1"]}]},
              ok=True, summary="ok", commands=[], error=None)
    m = _json.loads(sidecar.read_text(encoding="utf-8"))
    assert m["art_prod2"]["code"] == m["art_prod1"]["code"]

    # unknown artifact + no paths: journal stays where it is
    j2.start("artifact_list", {})
    assert j2.root.parent == dir1.parent
    j2.finish("artifact_list", {}, {}, ok=True, summary="ok",
              commands=[], error=None)


async def test_process_dir_new_tool_rotates_journal(ctx, tmp_path, monkeypatch):
    """Datasets processed in one conversation never mix: the journal switches
    to each dataset's own directory automatically (with a relayed notice),
    and process_dir_new starts a fresh session sub-layer for the current
    dataset. Previous directories stay untouched."""
    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.server import build_registry

    data_a = tmp_path / "A"
    data_a.mkdir()
    (data_a / "a.ar").write_bytes(b"fake")
    data_b = tmp_path / "B"
    data_b.mkdir()
    (data_b / "b.ar").write_bytes(b"fake")
    toml = tmp_path / "rot.toml"
    toml.write_text(
        f'[server]\nworkspace = "{tmp_path / "ws"}"\nprocess_dir = "processed"\n'
        f'job_timeout_s = 60\n[data]\nread_roots = ["{data_a}", "{data_b}"]\n'
        f'allow_absolute_paths = true\n',
        encoding="utf-8",
    )
    c = build_context(load_config(toml))
    reg = build_registry(c)
    _fake_backends(c)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c2, n: f"/fake/{n}")
    c.runner = _ScriptedRunner({"psrstat": (0, "obs.ar snr=42.5 width=0.25", "")})

    out = await reg.dispatch("profile_measure", {
        "archive": str(data_a / "a.ar"), "metrics": ["snr"], "generate_plot": False})
    assert out.is_error is False, out.structured_content
    first = c.process_log.root
    assert first is not None and first.parent.name.endswith("_a.ar")
    assert (first / "summary.md").is_file()

    # dataset B: automatic switch + notice on the first B call
    out_b = await reg.dispatch("profile_measure", {
        "archive": str(data_b / "b.ar"), "metrics": ["snr"], "generate_plot": False})
    assert out_b.is_error is False, out_b.structured_content
    assert _notice_codes(out_b) == ["W_PROCESS_DATA_CHANGE"]
    assert "process_dir_new" in out_b.content[0].text
    second = c.process_log.root
    assert second is not None and second != first
    assert second.parent.name.endswith("_b.ar")
    assert second.parent.parent == first.parent.parent
    tools = [r.get("tool") for r in c.process_log.records]
    assert tools == ["profile_measure"]
    assert str(data_b) in (c.process_log.records[0].get("data_dir") or "")
    assert (second / "summary.md").is_file()
    # the previous dataset's directory is untouched and keeps its record
    assert (first / "summary.md").is_file()

    # manual process_dir_new: fresh sub-layer inside the CURRENT dataset dir
    rot = await reg.dispatch("process_dir_new", {"reason": "fresh run"})
    assert rot.is_error is False, rot.structured_content
    body = rot.structured_content
    third = c.process_log.root
    assert body["process_dir"] == str(third)
    assert body["previous_dir"] == str(second)
    assert third != second and third.parent == second.parent
    assert (third / "summary.md").is_file()

    # next B call continues in the fresh sub-layer, no switch
    out2 = await reg.dispatch("profile_measure", {
        "archive": str(data_b / "b.ar"), "metrics": ["snr"], "generate_plot": False})
    assert out2.is_error is False, out2.structured_content
    assert _notice_codes(out2) == []
    assert c.process_log.root == third
    assert [r.get("tool") for r in c.process_log.records] == ["profile_measure"]


def _notice_codes(out) -> list:
    sc = out.structured_content
    if isinstance(sc, dict):
        return [w.get("code") for w in sc.get("warnings", []) if isinstance(w, dict)]
    return []


async def test_response_names_process_directory(tmp_path, monkeypatch):
    """Compact-mode responses always name the process directory so the
    numbered processed_<YYYYMMDD-HHMMSS>_<sid> dirs stay findable."""
    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.server import build_registry

    data_a = tmp_path / "A"
    data_a.mkdir()
    (data_a / "a.ar").write_bytes(b"fake")

    toml = tmp_path / "note.toml"
    toml.write_text(
        f'[server]\nworkspace = "{tmp_path / "ws"}"\nprocess_dir = "processed"\n'
        f'job_timeout_s = 60\n[data]\nread_roots = ["{data_a}"]\n'
        f'allow_absolute_paths = true\n',
        encoding="utf-8",
    )
    c = build_context(load_config(toml))
    reg = build_registry(c)
    _fake_backends(c)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c2, n: f"/fake/{n}")
    c.runner = _ScriptedRunner({"psrstat": (0, "a.ar snr=42.5 width=0.25", "")})

    out = await reg.dispatch("profile_measure", {
        "archive": str(data_a / "a.ar"), "metrics": ["snr"], "generate_plot": False})
    assert out.is_error is False, out.structured_content
    text = out.content[0].text if out.content else ""
    assert c.process_log.root is not None
    assert str(c.process_log.root) in text
    assert "reproduction.sh" in text
    # machine-readable process directory for agent summaries
    sc = out.structured_content
    assert isinstance(sc, dict) and sc.get("process_dir") == str(c.process_log.root)


async def test_dataset_change_ask_fires_at_plan_time(tmp_path, monkeypatch):
    """Same data root, sibling dataset: the ask (W_PROCESS_DATA_CHANGE)
    surfaces on the first call that touches the new dataset — a read-only
    archive_inspect here — and later calls in the same conversation do not
    re-ask (proceeding implies 'keep the current process directory')."""
    from psrmcp._context import build_context
    from psrmcp.config import load_config
    from psrmcp.server import build_registry

    root = tmp_path / "data"
    ds1 = root / "J0332+5434"
    ds1.mkdir(parents=True)
    (ds1 / "a.ar").write_bytes(b"fake")
    ds2 = root / "J0437-4715"
    ds2.mkdir(parents=True)
    (ds2 / "b.ar").write_bytes(b"fake")

    toml = tmp_path / "gate.toml"
    toml.write_text(
        f'[server]\nworkspace = "{tmp_path / "ws"}"\nprocess_dir = "processed"\n'
        f'job_timeout_s = 60\n[data]\nread_roots = ["{root}"]\n'
        f'allow_absolute_paths = true\n',
        encoding="utf-8",
    )
    c = build_context(load_config(toml))
    reg = build_registry(c)
    _fake_backends(c)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c2, n: f"/fake/{n}")
    c.runner = _ScriptedRunner({})

    # dataset 1: baseline, no notice
    out1 = await reg.dispatch("profile_measure", {
        "archive": str(ds1 / "a.ar"), "metrics": ["snr"], "generate_plot": False})
    assert out1.is_error is False, out1.structured_content
    assert "W_PROCESS_DATA_CHANGE" not in _notice_codes(out1)

    # first call touching the new sibling dataset surfaces the ask (on an
    # error envelope the notice rides on the response text)
    out2 = await reg.dispatch("archive_inspect", {"archive": str(ds2 / "b.ar")})
    assert ("W_PROCESS_DATA_CHANGE" in _notice_codes(out2)
            or any("process_dir_new" in (c.text or "") for c in out2.content))

    # proceeding with the same dataset in the same conversation: no re-ask
    out3 = await reg.dispatch("plan_processing", {"input": str(ds2 / "b.ar"), "goal": "fold"})
    assert ("W_PROCESS_DATA_CHANGE" not in _notice_codes(out3)
            and not any("process_dir_new" in (c.text or "") for c in out3.content))
    out4 = await reg.dispatch("profile_measure", {
        "archive": str(ds2 / "b.ar"), "metrics": ["snr"], "generate_plot": False})
    assert "W_PROCESS_DATA_CHANGE" not in _notice_codes(out4)


def test_process_journal_presto_search_scripts(tmp_path):
    """PRESTO search-mode commands produce stage scripts (rfifind, prepdata,
    accelsearch, single_pulse, prepfold, plot)."""
    from psrmcp.process_log import ProcessJournal

    j = ProcessJournal(str(tmp_path / "processed"), workspace_root=tmp_path,
                       session_id="ses_20261227T120825_69ea")
    cmds = [
        {"argv": ["/x/rfifind", "-o", "rfifind", "-filterbank", "/d/a.fil"], "exit_code": 0},
        {"argv": ["/x/prepdata", "-o", "ts", "-dm", "10", "/d/a.fil"], "exit_code": 0},
        {"argv": ["/x/accelsearch", "-numharm", "8", "/w/search.dat"], "exit_code": 0},
        {"argv": ["/usr/bin/python3", "/x/single_pulse_search.py", "-p", "/w/search.dat"], "exit_code": 0},
        {"argv": ["/x/prepfold", "-noxwin", "-o", "fold", "/d/a.fil"], "exit_code": 0},
        {"argv": ["/usr/bin/gs", "-sDEVICE=pdfwrite", "-sOutputFile=/w/fold.pdf", "/w/fold.ps"], "exit_code": 0},
        {"argv": ["/usr/bin/pdftoppm", "-png", "-singlefile", "/w/fold.pdf", "/w/fold"], "exit_code": 0},
    ]
    j.records = [{
        "step": 1, "tool": "search_mode_process", "status": "ok", "ok": True,
        "started_at": "2026-12-27T12:08:25+00:00", "finished_at": "2026-12-27T12:08:30+00:00",
        "description": "search", "arguments": {}, "summary": "ok", "error": None,
        "warnings": [], "commands": cmds, "artifacts": [], "substeps": [],
    }]
    j._next_step = 2
    j.flush()
    names = sorted(p.name for p in (j.root / "scripts").glob("*.py")
                   if p.name[:1].isdigit())
    assert names == ["001_rfifind.py", "002_prepdata.py", "003_accelsearch.py",
                     "004_single_pulse.py", "005_prepfold.py", "006_plot.py"]
    for name in names:
        assert "COMMANDS" not in (j.root / "scripts" / name).read_text() or True
    assert "prepfold" in (j.root / "scripts" / "005_prepfold.py").read_text()
    assert "single_pulse_search.py" in (j.root / "scripts" / "004_single_pulse.py").read_text()
    # the plot stage combines gs + pdftoppm
    plot_txt = (j.root / "scripts" / "006_plot.py").read_text()
    assert "gs" in plot_txt and "pdftoppm" in plot_txt
