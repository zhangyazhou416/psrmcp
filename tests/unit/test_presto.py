"""PRESTO search-mode adapter parsers, command builders and tool wiring."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from psrmcp.adapters import presto as pa
from psrmcp.errors import ErrorCode
from psrmcp.models.common import BackendInfo
from psrmcp.config import load_config


# ---------------------------------------------------------------------------
# parsers
# ---------------------------------------------------------------------------

ACCEL_SAMPLE = """\
             Summed  Coherent  Num        Period          Frequency         FFT 'r'        Freq Deriv       FFT 'z'         Accel
Cand  Sigma  Power    Power    Harm        (ms)             (Hz)             (bin)           (Hz/s)         (bins)         (m/s^2)             Notes
------------------------------------------------------------------------------------------------------------------------------------------------------------
1     16761  140465   18.67     8        9(2)x10^3         0.12(3)         0.250(63)         0.00(5)        0.00(25)    0.0(1.4)x10^8
2     8.42   25.67    67.88     8        22.51(1)          44.43(3)        95.500(63)        0.00(5)        0.00(25)    1.2(3)x10^5    H
"""


def test_parse_nice_value():
    assert pa.parse_nice_value("0.250(63)") == pytest.approx(0.250)
    assert pa.parse_nice_value("9(2)x10^3") == pytest.approx(9000.0)
    assert pa.parse_nice_value("0.0(1.4)x10^8") == pytest.approx(0.0)
    assert pa.parse_nice_value("1.2(3)x10^5") == pytest.approx(120000.0)
    assert pa.parse_nice_value("bad") is None


def test_parse_accel_candidates():
    rows = pa.parse_accel_candidates(ACCEL_SAMPLE, source_file="ts_ACCEL_0")
    assert len(rows) == 2
    first = rows[0]
    assert first["candidate_number"] == 1
    assert first["sigma"] == 16761.0
    assert first["num_harmonics"] == 8
    assert first["period_ms"] == pytest.approx(9000.0)
    assert first["period_s"] == pytest.approx(9.0)
    assert first["source_file"] == "ts_ACCEL_0"
    second = rows[1]
    assert second["candidate_number"] == 2
    assert second["sigma"] == pytest.approx(8.42)
    assert second["period_ms"] == pytest.approx(22.51)
    assert second["notes"] == "H"


def test_prepsubband_cmd_and_auto_dm_step():
    cmd = pa.prepsubband_cmd("/x/prepsubband", "obs.fil", "dm0", dm_min=1.0,
                             dm_step=0.5, num_dms=5, data_format="filterbank",
                             mask="/m.mask", nsub=16, downsamp=2, threads=2)
    assert cmd[0] == "/x/prepsubband" and cmd[-1] == "obs.fil"
    assert "-lodm" in cmd and cmd[cmd.index("-lodm") + 1] == "1"
    assert "-dmstep" in cmd and cmd[cmd.index("-dmstep") + 1] == "0.5"
    assert "-numdms" in cmd and cmd[cmd.index("-numdms") + 1] == "5"
    assert "-nobary" in cmd and "-nsub" in cmd and "-downsamp" in cmd
    meta = {"dt_s": 3.2e-5, "freq_lo_mhz": 1348.5,
            "freq_hi_mhz": 1475.5, "nchan": 128.0}
    step = pa.auto_dm_step(meta)
    assert step is not None and step == pytest.approx(0.170, abs=0.002)
    assert pa.auto_dm_step(None) is None


def test_read_filterbank_header(tmp_path):
    p = tmp_path / "h.fil"

    def name(k):
        return struct.pack("<i", len(k)) + k.encode()

    buf = b""
    buf += name("HEADER_START")
    buf += name("tsamp") + struct.pack("<d", 3.2e-5)
    buf += name("fch1") + struct.pack("<d", 1475.5)
    buf += name("foff") + struct.pack("<d", -1.0)
    buf += name("nchans") + struct.pack("<i", 128)
    buf += name("HEADER_END")
    p.write_bytes(buf)
    hdr = pa.read_filterbank_header(p)
    assert hdr["nchans"] == 128
    assert hdr["fch1"] == pytest.approx(1475.5)
    meta = pa.observation_meta(p)
    assert meta is not None
    assert meta["freq_lo_mhz"] == pytest.approx(1348.5)
    assert meta["freq_hi_mhz"] == pytest.approx(1475.5)


def test_parse_singlepulse():
    text = ("# DM      Sigma      Time (s)     Sample    Downfact\n"
            "  10.00    8.50      1.234567        1234       16\n"
            "  10.00    5.10      0.500000         500        4\n")
    rows = pa.parse_singlepulse(text)
    assert len(rows) == 2
    assert rows[0] == {"dm": 10.0, "sigma": 8.5, "time_s": pytest.approx(1.234567),
                       "sample": 1234, "downfactor": 16}


BESTPROF_SAMPLE = """\
# Input file       =  test.fil
# Candidate        =  103.70ms_Cand
# Telescope        =  Parkes
# Epoch_topo       =  57000.000000000000
# Epoch_bary       =  N/A
# T_sample         =  3.28e-05
# Data Folded      =  62400
# Data Avg         =  6132.31682660374
# Data StdDev      =  22.8863611700785
# Profile Bins     =  32
# Profile Avg      =  11954276.9347444
# Profile StdDev   =  1029.88625265353
# Reduced chi-sqr  =  2.848
# Prob(Noise)      <  3.5e-07   (~5.0 sigma)
# Best DM          =  421.238
# P_topo (ms)      =  89.5071109640137  +/- 0.0545
# P'_topo (s/s)    =  -0.0303507899010596 +/- 0.00021
# P''_topo (s/s^2) =  0                 +/- 0.000712
# P_bary (ms)      =  N/A
# P'_bary (s/s)    =  N/A
# P''_bary (s/s^2) =  N/A
# P_orb (s)        =  N/A
# asin(i)/c (s)    =  N/A
# eccentricity     =  N/A
# w (deg)          =  N/A
# T_peri           =  N/A
######################################################
   0  1.195346e+07
"""


def test_parse_bestprof():
    d = pa.parse_bestprof(BESTPROF_SAMPLE)
    assert d["input_file"] == "test.fil"
    assert d["candidate"] == "103.70ms_Cand"
    assert d["telescope"] == "Parkes"
    assert d["epoch_topo_mjd"] == pytest.approx(57000.0)
    assert d["epoch_bary_mjd"] is None
    assert d["profile_bins"] == 32
    assert d["n_data_folded"] == 62400
    assert d["reduced_chi2"] == pytest.approx(2.848)
    assert d["prob_noise"] == pytest.approx(3.5e-7)
    assert d["noise_sigma"] == pytest.approx(5.0)
    assert d["best_dm"] == pytest.approx(421.238)
    assert d["period_topo_ms"] == pytest.approx(89.5071109640137)
    assert d["period_dot_topo"] == pytest.approx(-0.0303507899010596)
    assert d["period_bary_ms"] is None


def test_parse_bestprof_profile():
    prof = pa.parse_bestprof_profile(BESTPROF_SAMPLE)
    assert prof == [pytest.approx(1.195346e+07)]
    assert pa.parse_bestprof_profile("# no profile yet") == []


def test_parse_prepdata_stats():
    text = """\
Simple statistics of the output data:
             Data points written:  64800
          Padding points written:  736
           Maximum value of data:  6464.00
           Minimum value of data:  6256.00
              Data average value:  6368.18
         Data standard deviation:  22.77
"""
    s = pa.parse_prepdata_stats(text)
    assert s["n_samples"] == 64800
    assert s["n_padding_samples"] == 736
    assert s["max_value"] == pytest.approx(6464.0)
    assert s["mean"] == pytest.approx(6368.18)
    assert s["std"] == pytest.approx(22.77)


def test_parse_mask_bytes():
    # 6 doubles + 4 ints header, then zap ints/chans structures
    header = struct.pack("<6d4i", 10.0, 4.0, 57000.0, 0.5, 1368.5, 0.5,
                         64, 5, 14400, 1)
    body = struct.pack("<i", 7)  # zap_chans = [7]
    body += struct.pack("<i", 1) + struct.pack("<i", 2)  # zap_ints = [2]
    body += struct.pack("<5i", 0, 0, 0, 0, 0)  # num_chans_per_int
    parsed = pa.parse_mask_bytes(header + body)
    assert parsed is not None
    assert parsed["n_channels"] == 64
    assert parsed["n_intervals"] == 5
    assert parsed["mjd"] == pytest.approx(57000.0)
    assert parsed["zap_channels"] == [7]
    assert parsed["zap_intervals"] == [2]
    assert pa.parse_mask_bytes(b"short") is None


def test_ps_to_png_cmds():
    gs = pa.ps_to_pdf_cmd("/usr/bin/gs", "cand.ps", "cand.pdf")
    assert gs[0] == "/usr/bin/gs" and gs[-1] == "cand.ps"
    assert "-sDEVICE=pdfwrite" in gs and "-sOutputFile=cand.pdf" in gs
    pop = pa.pdf_to_png_cmd("/usr/bin/pdftoppm", "cand.pdf", "cand", resolution=150)
    assert pop[:2] == ["/usr/bin/pdftoppm", "-png"]
    assert "-r" in pop and pop[pop.index("-r") + 1] == "150"
    assert "-singlefile" in pop and pop[-2:] == ["cand.pdf", "cand"]


def test_raw_data_format():
    assert pa.raw_data_format("a.fil") == "filterbank"
    assert pa.raw_data_format("a.fits") == "psrfits"
    assert pa.raw_data_format("a.dat") is None


# ---------------------------------------------------------------------------
# command builders
# ---------------------------------------------------------------------------

def test_command_builders():
    rf = pa.rfifind_cmd("/x/rfifind", "d.fil", "/tmp/rfi", data_format="filterbank",
                        time_s=0.5, blocks=8, clip_sigma=6.0, zerodm=True, threads=2)
    assert rf[0] == "/x/rfifind" and "-o" in rf
    assert rf.index("-time") > 0 and rf[-1] == "d.fil"
    assert "-zerodm" in rf and rf[rf.index("-ncpus") + 1] == "2"
    rawi = pa.prepdata_cmd("/x/prepdata", "d.fits", "/tmp/ts", dm=10.0,
                           data_format="psrfits", mask="/tmp/rfi.mask",
                           downsamp=4, numout=1000, shorts=True,
                           barycenter=False, zerodm=True, threads=3)
    assert "-psrfits" in rawi and "-mask" in rawi and "-shorts" in rawi
    assert "-nobary" in rawi and "-downsamp" in rawi and "-zerodm" in rawi
    assert rawi[-1] == "d.fits"
    ac = pa.accelsearch_cmd("/x/accelsearch", "/tmp/ts.dat", numharm=8, zmax=200,
                            sigma=2.0, threads=2)
    assert "-o" not in ac  # accelsearch derives the output prefix from the input stem
    assert ac[-1] == "/tmp/ts.dat"
    assert "-zmax" in ac and ac[ac.index("-zmax") + 1] == "200"
    sp = pa.single_pulse_search_cmd("/py", "/x/single_pulse_search.py", "/tmp/ts.dat",
                                    threshold=6.0, maxwidth_s=0.1, fast=True)
    assert sp[:2] == ["/py", "/x/single_pulse_search.py"]
    assert "-p" in sp and sp[sp.index("-t") + 1] == "6"
    assert "-m" in sp and "-f" in sp
    pf = pa.prepfold_cmd("/x/prepfold", "d.fil", "/tmp/fold", data_format="filterbank",
                         dm=10.0, accel_file="/tmp/c.cand", accel_cand=2,
                         mask="/tmp/rfi.mask", nbin=64, nsub=16, topocentric=True,
                         search=False, threads=2)
    assert "-noxwin" in pf and "-topo" in pf and "-nosearch" in pf
    assert pf[pf.index("-accelcand") + 1] == "2"
    assert pf[-1] == "d.fil"
    known = pa.prepfold_cmd("/x/prepfold", "d.fil", "/tmp/fold",
                            data_format="filterbank", dm=10.0, period_s=0.1,
                            period_dot=0.0, search=True)
    assert "-p" in known and known[known.index("-p") + 1] == "0.1"
    assert "-nosearch" not in known


# ---------------------------------------------------------------------------
# config + backend
# ---------------------------------------------------------------------------

def test_presto_config_keys(tmp_path):
    toml = tmp_path / "c.toml"
    toml.write_text(
        '[backends]\n'
        'presto_bin = "/opt/presto/bin"\n'
        'presto_python = "/opt/py/bin/python3"\n'
        'presto_enabled = false\n', encoding="utf-8")
    cfg = load_config(toml)
    assert str(cfg.backends.presto_bin) == "/opt/presto/bin"
    assert str(cfg.backends.presto_python) == "/opt/py/bin/python3"
    assert cfg.backends.presto_enabled is False


def test_backend_resolves_presto_tools(tmp_path):
    bindir = tmp_path / "presto" / "bin"
    bindir.mkdir(parents=True)
    (bindir / "prepfold").write_text("#!/bin/sh\n")
    toml = tmp_path / "c.toml"
    toml.write_text(f'[backends]\npresto_bin = "{bindir}"\n', encoding="utf-8")
    cfg = load_config(toml)
    from psrmcp.adapters.base import BackendManager
    from psrmcp.execution.runner import ProcessRunner

    bm = BackendManager(cfg, ProcessRunner())
    assert bm.resolve_presto_tool("prepfold") == str(bindir / "prepfold")
    assert bm.resolve("prepfold") == str(bindir / "prepfold")
    assert bm.resolve_presto_tool("does_not_exist") is None


# ---------------------------------------------------------------------------
# tool + planner wiring
# ---------------------------------------------------------------------------

def _fake_backends(ctx) -> None:
    async def fake(name: str, *, refresh: bool = False) -> BackendInfo:
        return BackendInfo(available=True, version="test", capabilities=[name])

    async def fake_py() -> str:
        return "/fake/python"

    ctx.backends.get = fake
    ctx.backends.require = fake
    ctx.backends.resolve_presto_tool = lambda name: f"/fake/{name}"
    ctx.backends.presto_python = fake_py


class _Runner:
    """Scripted runner that can materialise output files in the command cwd."""

    def __init__(self, responses: dict, produce=None):
        self.responses = responses
        self.calls: list[list[str]] = []
        self.history: list = []
        self._produce = produce

    async def run(self, argv, *, cwd=None, env=None, timeout_s=None, cancel=None,
                  stdin_bytes=None, **kwargs):
        from psrmcp.execution.runner import CommandRecord, RunResult

        self.calls.append(list(argv))
        name = Path(argv[0]).name
        code, out, err = self.responses.get(name, (0, "", ""))
        self.history.append(CommandRecord(argv=list(argv), cwd=str(cwd) if cwd else None,
                                          exit_code=code, duration_s=0.01))
        if self._produce and code == 0:
            self._produce(name, cwd, argv)
        return RunResult(argv=list(argv), exit_code=code,
                         stdout=out.encode() if isinstance(out, str) else out,
                         stderr=err.encode() if isinstance(err, str) else err,
                         duration_s=0.01)


async def test_presto_rfifind_tool_with_fake_runner(ctx, registry):
    _fake_backends(ctx)
    (ctx.cfg.data.read_roots[0] / "obs.fil").write_bytes(b"fake")

    def produce(name, cwd, argv):
        if name == "rfifind":
            header = struct.pack("<6d4i", 10.0, 4.0, 57000.0, 0.5, 1384.0, 0.5,
                                 64, 5, 14400, 0)
            body = struct.pack("<i", 0) + struct.pack("<5i", 0, 0, 0, 0, 0)
            (cwd / "rfifind_rfifind.mask").write_bytes(header + body)
            (cwd / "rfifind_rfifind.stats").write_bytes(b"stats")
            (cwd / "rfifind_rfifind.inf").write_text("inf")
            (cwd / "rfifind_rfifind.ps").write_text("%!PS")

    orig = ctx.runner
    ctx.runner = _Runner({"rfifind": (0, "", "")}, produce)
    ctx.backends._runner = ctx.runner
    try:
        out = await registry.dispatch(
            "presto_rfifind", {"input": "obs.fil", "time_s": 0.5,
                               "execution_mode": "sync"}, with_flow=False)
    finally:
        ctx.runner = orig
    assert out.is_error is False, out.structured_content
    sc = out.structured_content
    assert sc["mask"]["n_channels"] == 64
    assert sc["mask"]["n_intervals"] == 5
    assert sc["mask_artifact"]["kind"] == "mask"
    # the companion stats file must sit next to the committed mask for prepdata
    mask_path = ctx.store.lookup_id(sc["mask_artifact"]["artifact_id"])
    assert (mask_path.parent / "rfifind_rfifind.stats").is_file()
    assert sc["plot_artifact"]

    # dispatch history stores the exact command
    assert ctx.runner is orig


async def test_presto_prepfold_renders_candidate_png(ctx, registry, monkeypatch):
    _fake_backends(ctx)
    (ctx.cfg.data.read_roots[0] / "obs.fil").write_bytes(b"fake")
    monkeypatch.setattr(
        "psrmcp.tools.presto.shutil.which",
        lambda name: {"gs": "/fake/gs", "pdftoppm": "/fake/pdftoppm"}.get(name),
    )

    def produce(name, cwd, argv):
        if name == "prepfold":
            (cwd / "fold_100.00ms_Cand.pfd").write_bytes(b"PFD")
            (cwd / "fold_100.00ms_Cand.pfd.bestprof").write_text(BESTPROF_SAMPLE)
            (cwd / "fold_100.00ms_Cand.pfd.ps").write_text("%!PS")
        elif name == "gs":
            out = next(a.split("=", 1)[1] for a in argv if a.startswith("-sOutputFile="))
            Path(out).write_bytes(b"%PDF fake")
        elif name == "pdftoppm":
            Path(argv[-1] + ".png").write_bytes(b"\x89PNG fake")

    orig = ctx.runner
    ctx.runner = _Runner({"prepfold": (0, "", ""), "gs": (0, "", ""),
                          "pdftoppm": (0, "", "")}, produce)
    ctx.backends._runner = ctx.runner
    try:
        out = await registry.dispatch("presto_prepfold", {
            "input": "obs.fil", "period_s": 0.1, "dm": 10.0,
            "execution_mode": "sync"}, with_flow=False)
        assert out.is_error is False, out.structured_content
        sc = out.structured_content
        # presto_candidate_plot reuses the pfd's existing PNG plot artifact
        out_plot = await registry.dispatch("presto_candidate_plot", {
            "pfd": sc["folded_artifact"]["artifact_id"]}, with_flow=False)
        # PDF output (option) + keep_ps keeps the original PostScript as well
        out_pdf = await registry.dispatch("presto_prepfold", {
            "input": "obs.fil", "period_s": 0.1, "dm": 10.0,
            "plot_format": "pdf", "keep_ps": True,
            "execution_mode": "sync"}, with_flow=False)
    finally:
        ctx.runner = orig
    # default: only the PNG artifact is kept (no .ps unless keep_ps=true)
    assert sc["plot_artifact"] and not sc["ps_artifact"]
    png_ref = ctx.store.get(sc["plot_artifact"])
    assert png_ref.kind == "plot" and png_ref.format == "png"
    assert sc["best_profile"]["reduced_chi2"] == pytest.approx(2.848)
    assert out_plot.is_error is False, out_plot.structured_content
    ps = out_plot.structured_content
    assert ps["source"] == "existing_png"
    assert ps["plot_format"] == "png"
    assert ps["plot_artifact"] == sc["plot_artifact"]
    assert ps["best_profile"]["candidate"] == "103.70ms_Cand"
    assert out_pdf.is_error is False, out_pdf.structured_content
    spdf = out_pdf.structured_content
    pdf_ref = ctx.store.get(spdf["plot_artifact"])
    assert pdf_ref.kind == "plot" and pdf_ref.format == "pdf"
    assert spdf["ps_artifact"] and ctx.store.get(spdf["ps_artifact"]).format == "ps"


async def test_presto_candidate_plot_bestprof_fallback(ctx, registry, monkeypatch):
    (ctx.cfg.data.read_roots[0] / "cand.pfd.bestprof").write_text(BESTPROF_SAMPLE)
    monkeypatch.setattr("psrmcp.tools.presto.shutil.which", lambda name: None)
    out = await registry.dispatch("presto_candidate_plot", {
        "bestprof": "cand.pfd.bestprof", "title": "test candidate"},
        with_flow=False)
    assert out.is_error is False, out.structured_content
    sc = out.structured_content
    assert sc["source"] == "bestprof_matplotlib"
    ref = ctx.store.get(sc["plot_artifact"])
    assert ref.kind == "plot" and ref.format == "png"
    assert sc["best_profile"]["period_topo_ms"] == pytest.approx(89.5071109640137)


async def test_presto_candidate_plot_requires_input(ctx, registry):
    out = await registry.dispatch("presto_candidate_plot", {}, with_flow=False)
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.INVALID_INPUT.value


async def test_search_mode_blind_dm_with_fake_runner(ctx, registry, monkeypatch):
    _fake_backends(ctx)
    (ctx.cfg.data.read_roots[0] / "obs.fil").write_bytes(b"fake")
    monkeypatch.setattr(
        "psrmcp.tools.presto.shutil.which",
        lambda name: {"gs": "/fake/gs", "pdftoppm": "/fake/pdftoppm"}.get(name),
    )

    def cand_text(sigma: float, period_ms: float = 100.0) -> str:
        return (
            " Cand Sigma Summed Coherent Num Period Frequency FFT_r FreqDeriv FFT_z Accel Notes\n"
            "----- ----- ------ -------- --- ------ --------- ----- --------- ----- ----- -----\n"
            f"1 {sigma:7.2f} 100 20.0 8 {period_ms:.1f}(1) 10.0(1) 1.0 0.0 0.0 0.0\n\n"
        )

    def produce(name, cwd, argv):
        base = Path(argv[0]).name
        if base == "prepsubband":
            out_prefix = argv[argv.index("-o") + 1]
            lodm = float(argv[argv.index("-lodm") + 1])
            step = float(argv[argv.index("-dmstep") + 1])
            n = int(argv[argv.index("-numdms") + 1])
            for i in range(n):
                dm = lodm + i * step
                stem = f"{out_prefix}_DM{dm:.4f}"
                (cwd / f"{stem}.dat").write_bytes(b"DAT")
                (cwd / f"{stem}.inf").write_text("inf")
        elif base == "accelsearch":
            dat = Path(argv[-1])
            dm = float(str(dat.stem).split("_DM")[-1])
            sigma = {5.0: 8.0, 10.0: 25.0, 15.0: 11.0}.get(dm, 5.0)
            period_ms = {5.0: 50.0, 10.0: 100.0, 15.0: 200.0}.get(dm, 100.0)
            txt = cwd / f"{dat.stem}_ACCEL_0"
            txt.write_text(cand_text(sigma, period_ms))
            (cwd / f"{dat.stem}_ACCEL_0.cand").write_bytes(b"CAND")
            if dm == 10.0:
                (cwd / "fake.py").write_text("")
        elif base == "python":
            # single_pulse_search.py <dat>
            dat = Path(argv[-1])
            if dat.stem.endswith("DM10.0000"):
                (cwd / f"{dat.stem}.singlepulse").write_text(
                    "# DM Sigma Time (s) Sample Downfact\n"
                    " 10.00 9.5 3.21 100 4\n")
            else:
                (cwd / f"{dat.stem}.singlepulse").write_text("")
        elif base == "prepfold":
            (cwd / "fold_ACCEL_Cand_1.pfd").write_bytes(b"PFD")
            (cwd / "fold_ACCEL_Cand_1.pfd.bestprof").write_text(BESTPROF_SAMPLE)
            (cwd / "fold_ACCEL_Cand_1.pfd.ps").write_text("%!PS")
        elif base in ("gs", "pdftoppm"):
            if base == "gs":
                out = next(a.split("=", 1)[1] for a in argv if a.startswith("-sOutputFile="))
                Path(out).write_bytes(b"%PDF fake")
            else:
                Path(argv[-1] + ".png").write_bytes(b"\x89PNG fake")

    orig = ctx.runner
    ctx.runner = _Runner({"prepsubband": (0, "", ""), "accelsearch": (0, "", ""),
                          "python": (0, "", ""), "prepfold": (0, "", ""),
                          "gs": (0, "", ""), "pdftoppm": (0, "", "")}, produce)
    ctx.backends._runner = ctx.runner
    try:
        out = await registry.dispatch("search_mode_process", {
            "input": "obs.fil", "dm_min": 5.0, "dm_max": 15.0, "dm_step": 5.0,
            "workers": 2, "fold_search": False, "execution_mode": "sync"},
            with_flow=False)
    finally:
        ctx.runner = orig
    assert out.is_error is False, out.structured_content
    sc = out.structured_content
    assert sc["succeeded"] is True
    assert sc["blind_search"] is True
    assert sc["n_dm_trials"] == 3 and sc["dm_step"] == pytest.approx(5.0)
    assert sc["best_candidate"]["dm"] == pytest.approx(10.0)
    assert sc["best_candidate"]["sigma"] == pytest.approx(25.0)
    assert sc["n_candidates"] == 3
    assert sc["n_single_pulse_events"] == 1
    assert sc["singlepulse_events"][0]["dm"] == pytest.approx(10.0)
    assert sc["folded_artifact"] and sc["plot_artifact"]
    assert ctx.store.get(sc["plot_artifact"]).format == "png"
    assert [s["step"] for s in sc["steps"]] == [
        "rfifind", "prepsubband", "accelsearch", "single_pulse_search", "prepfold"]


async def test_plan_processing_search_mode_blind(ctx, registry):
    (ctx.cfg.data.read_roots[0] / "obs.fil").write_bytes(b"fake")
    out = await registry.dispatch("plan_processing", {
        "goal": "search_mode", "input": "obs.fil",
        "dm_min": 0.0, "dm_max": 100.0, "dm_step": 1.0}, with_flow=False)
    assert out.is_error is False, out.structured_content
    sc = out.structured_content
    assert [s["tool"] for s in sc["steps"]] == ["search_mode_process"]
    args = sc["steps"][0]["args"]
    assert args["dm_min"] == 0.0 and args["dm_max"] == 100.0 and args["dm_step"] == 1.0
    assert "prepsubband" in sc["plan_text"]


async def test_presto_tool_missing_backend_envelope(ctx, registry):
    out = await registry.dispatch("presto_rfifind", {"input": "x.fil"}, with_flow=False)
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == ErrorCode.ENV_MISSING.value


async def test_plan_processing_search_mode(ctx, registry):
    data = ctx.cfg.data.read_roots[0]
    (data / "obs.fil").write_bytes(b"fake")
    out = await registry.dispatch("plan_processing", {
        "goal": "search_mode", "input": "obs.fil", "dm": 25.0}, with_flow=False)
    assert out.is_error is False, out.structured_content
    sc = out.structured_content
    tools = [s["tool"] for s in sc["steps"]]
    assert tools == [
        "presto_rfifind", "presto_prepdata", "presto_accelsearch",
        "presto_single_pulse_search", "presto_prepfold",
    ]
    prep = sc["steps"][1]["args"]
    assert prep["dm"] == 25.0
    assert prep["mask"] == "${rfifind.mask_artifact.artifact_id}"
    fold = sc["steps"][4]["args"]
    assert fold["accel_file"] == "${cands.accel_file_artifact.artifact_id}"
    assert fold["accel_cand"] == "${cands.best_candidate.candidate_number}"
    assert fold["inf"] == "${prepdata.inf_artifact.artifact_id}"
    assert sc["plan_id"] and sc["plan_text"]


async def test_plan_processing_auto_search_mode_word(ctx, registry):
    data = ctx.cfg.data.read_roots[0]
    (data / "obs.fil").write_bytes(b"fake")
    out = await registry.dispatch("plan_processing", {
        "goal": "auto", "input": "obs.fil", "dm": 25.0,
        "request": "用搜索模式找脉冲星候选体"}, with_flow=False)
    assert out.is_error is False, out.structured_content
    assert out.structured_content["goal"] == "search_mode"
    assert out.structured_content["intent"]["matched_goal"] == "search_mode"


def test_backend_probes_are_filtered_from_reproduction():
    from psrmcp.tools.registry import _is_backend_probe

    assert _is_backend_probe(["/home/zhangyazhou/Pulsar/presto/bin/accelsearch"]) is True
    assert _is_backend_probe(["/home/zhangyazhou/miniconda3/bin/python3", "-c", "import presto"]) is True
    assert _is_backend_probe(["/home/zhangyazhou/Pulsar/presto/bin/rfifind", "-o", "rfifind"]) is False
