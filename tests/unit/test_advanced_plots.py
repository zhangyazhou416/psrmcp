"""Tests for the advanced pulsar plotting modules and tool wiring."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from psrmcp.execution.runner import RunResult
from psrmcp.models.common import ArtifactKind, BackendInfo
from psrmcp.plotting.archive_io import ArchiveProducts, load_archive_products
from psrmcp.plotting.analysis_plots import (
    plot_pca,
    plot_quality_summary,
    plot_residual_diagnostics,
    plot_stability,
)
from psrmcp.plotting.comparison_plots import (
    plot_phase_frequency_diff,
    plot_profile_compare,
)
from psrmcp.plotting.polarization_plots import (
    plot_polarization_profile,
    plot_rm_swing,
)
from psrmcp.plotting.profile_plots import SubbandPanel
from psrmcp.plotting.singlepulse_plots import (
    plot_dynamic_spectrum,
    plot_pulse_stack,
)


def _write_psrfits(path: Path, *, nsub: int = 2, npol: int = 2, nchan: int = 4,
                   nbin: int = 32, freqs=None, src: str = "J1932+1059") -> None:
    if freqs is None:
        freqs = 4500.0 + np.arange(nchan)
    bins = np.arange(nbin)
    pulse = np.exp(-0.5 * ((bins - 8) / 1.5) ** 2)
    base = 10.0 + 2.0 * np.arange(nchan)
    flux = base[None, None, :, None] + 50.0 * pulse[None, None, None, :]
    flux = np.broadcast_to(flux, (nsub, npol, nchan, nbin)).astype(float)
    raw = np.rint(flux / 0.01).astype(np.int32)
    cols = [
        fits.Column(name="TSUBINT", format="D", array=np.ones(nsub)),
        fits.Column(name="DAT_FREQ", format=f"{nchan}D",
                    array=np.tile(np.asarray(freqs, float), (nsub, 1))),
        fits.Column(name="DAT_SCL", format=f"{npol * nchan}E",
                    array=np.full((nsub, npol * nchan), 0.01, np.float32)),
        fits.Column(name="DAT_OFFS", format=f"{npol * nchan}E",
                    array=np.zeros((nsub, npol * nchan), np.float32)),
        fits.Column(name="DAT_WTS", format=f"{nchan}E",
                    array=np.ones((nsub, nchan), np.float32)),
        fits.Column(name="DATA", format=f"{npol * nchan * nbin}I",
                    dim=f"({nbin},{nchan},{npol})",
                    array=raw.reshape(nsub, -1)),
    ]
    hdu = fits.BinTableHDU.from_columns(cols, name="SUBINT")
    hdu.header["NCHAN"] = nchan
    hdu.header["NPOL"] = npol
    hdu.header["NBIN"] = nbin
    primary = fits.PrimaryHDU()
    primary.header["SRC_NAME"] = src
    fits.HDUList([primary, hdu]).writeto(path, overwrite=True)


def _fake_backends(ctx) -> None:
    async def fake(name, *, refresh: bool = False):
        return BackendInfo(available=True, version="test", capabilities=[name])

    ctx.backends.get = fake
    ctx.backends.require = fake


def _products(npol: int = 4, nchan: int = 8, nbin: int = 128, nsub: int = 4):
    rng = np.random.default_rng(4)
    bins = np.arange(nbin)
    pulse = np.exp(-0.5 * ((bins - 25) / 2.0) ** 2)
    stokes_channels = {}
    profiles = {}
    for i, name in enumerate(("I", "Q", "U", "V")[:npol]):
        if name == "I":
            amp = 100.0 * pulse
        elif name == "Q":
            amp = 20.0 * pulse
        elif name == "U":
            amp = 15.0 * pulse
        else:
            amp = 5.0 * pulse
        chans = (amp[None, :] + rng.normal(0, 0.5, (nchan, nbin)))
        stokes_channels[name] = chans
        profiles[name] = chans.sum(axis=0)
    for name in ("I", "Q", "U", "V"):
        if name not in stokes_channels:
            stokes_channels[name] = np.zeros((nchan, nbin))
            profiles[name] = np.zeros(nbin)
    sub = np.repeat(pulse[None, :] * 100.0, nsub, axis=0)
    sub += rng.normal(0, 1.0, sub.shape)
    return ArchiveProducts(
        stokes_channels=stokes_channels,
        stokes_profiles=profiles,
        subint_profiles=sub,
        freqs=np.linspace(4500.0, 4590.0, nchan),
        src_name="J1932+1059",
        pol_type="IQUV",
        channel_weights=np.ones(nchan),
        nsub=nsub, nchan=nchan, nbin=nbin,
    )


def test_load_archive_products(tmp_path):
    path = tmp_path / "obs.fits"
    _write_psrfits(path, nsub=2, npol=2, nchan=4, nbin=32)
    products = load_archive_products(path)
    assert products.stokes_profiles["I"].shape == (32,)
    assert products.subint_profiles.shape == (2, 32)
    assert products.stokes_channels["I"].shape == (4, 32)
    assert products.src_name == "J1932+1059"


def test_polarization_and_rm_plots(tmp_path):
    products = _products()
    out = tmp_path / "pol.png"
    plot_polarization_profile(products, out, rvm={
        "alpha_deg": 40.0, "beta_deg": 5.0, "psi0_deg": 20.0, "phi0_deg": 70.0})
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    pdf = tmp_path / "pol.pdf"
    plot_polarization_profile(products, pdf, phase_range=(0.05, 0.35))
    assert pdf.read_bytes()[:4] == b"%PDF"
    rm_png = tmp_path / "rm.png"
    plot_rm_swing(products, rm_png, rm=10.0)
    assert rm_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_singlepulse_and_dynamic_spectrum_plots(tmp_path):
    products = _products()
    pulses = [
        {"subint": 1, "phase": 25, "flux": 80.0},
        {"subint": 3, "phase": 26, "flux": 120.0},
    ]
    out = tmp_path / "stack.png"
    plot_pulse_stack(products, out, pulses=pulses)
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    table = (
        "# MJD0: 60000.5\n"
        "0 0 0.0 4500.0 10.0 0.1\n"
        "0 1 0.0 4510.0 12.0 0.1\n"
        "1 0 1.0 4500.0 11.0 0.1\n"
        "1 1 1.0 4510.0 14.0 0.1\n"
    )
    ds = tmp_path / "ds.png"
    plot_dynamic_spectrum(table, ds)
    assert ds.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_comparison_analysis_and_quality_plots(tmp_path):
    rng = np.random.default_rng(2)
    a = SubbandPanel(data=rng.normal(1, 0.1, (64, 6)), freqs=np.arange(6) + 4500.0)
    b = SubbandPanel(data=rng.normal(1, 0.05, (64, 6)), freqs=np.arange(6) + 4500.0)
    cmp_png = tmp_path / "compare.png"
    plot_profile_compare(a, b, cmp_png, label_a="before", label_b="after")
    assert cmp_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    diff_png = tmp_path / "diff.png"
    plot_phase_frequency_diff(a, b, diff_png)
    assert diff_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_profile_compare_focus_drawn_on_top(tmp_path, monkeypatch):
    """The focus profile (top=...) is drawn last as the solid line so a
    noise-dominated reference profile cannot hide it."""
    captured = {}

    def fake_save(fig, out_path):
        captured["ax"] = fig.axes[0]

    monkeypatch.setattr("psrmcp.plotting.comparison_plots._save", fake_save)
    rng = np.random.default_rng(1)
    a = SubbandPanel(data=rng.normal(1, 0.1, (8, 64)), freqs=np.arange(8) + 4500.0)
    b = SubbandPanel(data=rng.normal(1, 0.1, (8, 64)), freqs=np.arange(8) + 4500.0)

    # default: archive (panel_a) is the focus and sits on top
    plot_profile_compare(a, b, tmp_path / "cmp_a.png",
                         label_a="archiveA", label_b="compareB")
    lines = {ln.get_label(): ln for ln in captured["ax"].lines}
    assert lines["archiveA"].get_zorder() > lines["compareB"].get_zorder()
    assert lines["archiveA"].get_linestyle() == "-"
    assert lines["compareB"].get_linestyle() == "--"

    # top="b": focus moves to panel_b (archive_compare keeps its archive on top)
    plot_profile_compare(a, b, tmp_path / "cmp_b.png",
                         label_a="refA", label_b="archiveB", top="b")
    lines = {ln.get_label(): ln for ln in captured["ax"].lines}
    assert lines["archiveB"].get_zorder() > lines["refA"].get_zorder()
    assert lines["archiveB"].get_linestyle() == "-"
    assert lines["refA"].get_linestyle() == "--"

    with pytest.raises(ValueError, match="top must be"):
        plot_profile_compare(a, b, tmp_path / "bad.png", top="c")

    pca = tmp_path / "pca.png"
    plot_pca("1.0\n0.5\n0.2\n", "0.1 0.2\n0.3 0.4\n", pca)
    assert pca.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    stab = tmp_path / "stab.png"
    plot_stability([np.random.default_rng(i).normal(0, 1, 64) for i in range(3)], stab)
    assert stab.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    diag = tmp_path / "diag.png"
    plot_residual_diagnostics({"mjd": [60000, 60001, 60002], "res_us": [1.0, -2.0, 0.5],
                               "err_us": [0.3, 0.3, 0.3], "freq_mhz": [1400, 1500, 1600]},
                              diag)
    assert diag.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    qc = tmp_path / "qc.png"
    plot_quality_summary({"source": "J1932+1059", "snr": 20.0, "nchan": 64}, [], qc)
    assert qc.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


class _Runner:
    def __init__(self, stdout: str = "", produce=None):
        self.stdout = stdout
        self.calls: list[list[str]] = []
        self.produce = produce
        self.history: list = []

    async def run(self, argv, *, cwd=None, stdin_bytes=None, **kw):
        self.calls.append(list(argv))
        if self.produce is not None:
            self.produce(Path(argv[0]).name, cwd)
        return RunResult(argv=list(argv), exit_code=0, stdout=self.stdout.encode(),
                         stderr=b"", duration_s=0.01, timed_out=False)

    def stderr_tail(self, n: int = 800) -> str:
        return ""


async def test_profile_measure_polarization_and_compare(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    _write_psrfits(data / "a.fits")
    _write_psrfits(data / "b.fits")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _Runner(stdout="a.fits snr=42.5")

    out = await registry.dispatch("profile_measure", {
        "archive": "a.fits", "metrics": ["snr"], "generate_plot": True,
        "plot_type": "polarization", "plot_format": "pdf",
        "compare_archive": "b.fits",
        "plot_shared_scale": False,
    })
    # plot_shared_scale is subband-only -> validation error
    assert out.is_error is True

    out = await registry.dispatch("profile_measure", {
        "archive": "a.fits", "metrics": ["snr"], "generate_plot": True,
        "plot_type": "polarization", "plot_format": "pdf",
        "compare_archive": "b.fits",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert len(body["plot_artifacts"]) >= 3  # polarization + profiles + phase-freq diff
    refs, _ = ctx.store.list(kind=ArtifactKind.PLOT)
    assert any(r.format == "pdf" for r in refs)


async def test_singlepulse_dynamic_and_archive_compare_plots(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    _write_psrfits(data / "a.fits", nsub=4)
    _write_psrfits(data / "b.fits", nsub=4)
    monkeypatch.setattr("psrmcp.tools.singlepulse._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")

    def spa_produce(name, cwd):
        if name == "psrspa" and cwd:
            (Path(cwd) / "spa_pulses.dat").write_text(
                "spa_src.ar 1 42.5 25.0 3.0 1\n")

    ctx.runner = _Runner(produce=spa_produce)
    out = await registry.dispatch("single_pulse_analyze", {
        "archive": "a.fits", "find_pulses": True, "generate_plot": True,
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")

    def ds_produce(name, cwd):
        if name == "psrflux" and cwd:
            (Path(cwd) / "ds_src.ar.ds").write_text(
                "0 0 0.0 4500.0 10.0 0.1\n1 0 1.0 4500.0 12.0 0.1\n")

    ctx.runner = _Runner(produce=ds_produce)
    out = await registry.dispatch("dynamic_spectra", {
        "archive": "a.fits", "standard_profile": "b.fits", "generate_plot": True,
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")

    ctx.runner = _Runner(stdout="Weighted reduced chisq: 1.25\n")
    out = await registry.dispatch("archive_compare", {
        "archive": "a.fits", "reference": "b.fits", "generate_plot": True,
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")


async def test_rm_rvm_calibration_stability_pca_quality_plots(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    _write_psrfits(data / "a.fits", nsub=4)
    _write_psrfits(data / "std.fits", nsub=1)
    (data / "sol.pcal").write_bytes(b"fake")
    monkeypatch.setattr("psrmcp.tools.rmfit._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.calibration._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.archive._tool", lambda c, n: f"/fake/{n}")
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")

    # RM fit
    ctx.runner = _Runner(stdout="Best RM is: 2.64 +/- 0.05\n")
    out = await registry.dispatch("rotation_measure_fit", {
        "archive": "a.fits", "brute_force": True, "generate_plot": True,
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")

    # RVM fit
    rvm_out = (
        "psi_0=-12.5 deg\nphi_0=140.2 deg\nbeta=6.75 deg\nalpha=50.25 deg\n"
        "chisq=312.345/nfree=4 = 78.0863\n"
    )
    ctx.runner = _Runner(stdout=rvm_out)
    out = await registry.dispatch("rvm_fit", {
        "archive": "a.fits", "generate_plot": True, "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")

    # calibration: pac output is a valid PSRFITS archive
    pac_out = (
        "pac: Poln calibration complete\npac: Flux calibration complete\n"
        "pac: Calibrated archive pac_src.calib unloaded\n"
    )
    def cal_produce(name, cwd):
        if name == "pac" and cwd:
            _write_psrfits(Path(cwd) / "pac_src.calib", nsub=1)

    ctx.runner = _Runner(stdout=pac_out, produce=cal_produce)
    out = await registry.dispatch("polarization_calibrate", {
        "archive": "a.fits", "model": "sol.pcal", "generate_plot": True,
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")

    # stability
    def stab_produce(name, cwd):
        if name == "psrstability" and cwd:
            outdir = Path(cwd) / "out"
            outdir.mkdir(exist_ok=True)
            _write_psrfits(outdir / "profile_0.ar", nsub=1)
            _write_psrfits(outdir / "profile_1.ar", nsub=1)

    ctx.runner = _Runner(produce=stab_produce)
    out = await registry.dispatch("profile_stability", {
        "archives": ["a.fits", "a.fits"], "turns": 1, "generate_plot": True,
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")

    # PCA
    def pca_produce(name, cwd):
        if name == "psrpca" and cwd:
            (Path(cwd) / "pca_diffs.ar").write_bytes(b"fake")
            (Path(cwd) / "pca_evals.dat").write_text("1.0\n0.5\n0.2\n")

    ctx.runner = _Runner(produce=pca_produce)
    out = await registry.dispatch("profile_pca", {
        "archive": "a.fits", "standard_profile": "std.fits", "generate_plot": True,
        "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")

    # quality_check summary (uses fake vap/psrstat outputs)
    vap = "J1932+1059 12:34 43:56 2.64 5.75e-3 1400.5 256 64 4 1024 8 600 PKS"
    lines = [f"a.fits chan={i} 50.0" for i in range(64)] + ["a.fits snr=42.5"]
    ctx.runner = _Runner(stdout=vap)
    # vap and psrstat share stdout in this simple runner: vap row + chan rows
    ctx.runner.stdout = vap + "\n" + "\n".join(lines) + "\n"
    out = await registry.dispatch("quality_check", {"archive": "a.fits",
                                                    "generate_plot": True})
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")
