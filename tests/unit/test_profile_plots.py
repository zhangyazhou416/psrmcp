"""Unit + dispatch tests for multi-subband profile plotting."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from psrmcp.execution.runner import RunResult
from psrmcp.models.common import BackendInfo, ArtifactKind
from psrmcp.plotting.profile_plots import (
    SubbandPanel,
    freq_z,
    load_profile_archive,
    plot_subband_profiles,
    robust_z,
    split_panel_subbands,
)


def _write_psrfits(
    path: Path,
    *,
    nsub: int = 2,
    npol: int = 2,
    nchan: int = 4,
    nbin: int = 32,
    freqs: np.ndarray | None = None,
    src: str = "J1932+1059",
    scl_value: float = 0.01,
) -> None:
    if freqs is None:
        freqs = 4500.0 + np.arange(nchan)
    bins = np.arange(nbin)
    pulse = np.exp(-0.5 * ((bins - 8) / 1.5) ** 2)
    base = 10.0 + 2.0 * np.arange(nchan)
    flux = base[None, None, :, None] + 50.0 * pulse[None, None, None, :]
    flux = np.broadcast_to(flux, (nsub, npol, nchan, nbin)).astype(np.float64)
    raw = np.rint(flux / scl_value).astype(np.int32)

    cols = [
        fits.Column(name="TSUBINT", format="D", array=np.ones(nsub, dtype=np.float64)),
        fits.Column(name="DAT_FREQ", format=f"{nchan}D",
                    array=np.tile(np.asarray(freqs, dtype=np.float64), (nsub, 1))),
        fits.Column(name="DAT_SCL", format=f"{npol * nchan}E",
                    array=np.full((nsub, npol * nchan), scl_value, dtype=np.float32)),
        fits.Column(name="DAT_OFFS", format=f"{npol * nchan}E",
                    array=np.zeros((nsub, npol * nchan), dtype=np.float32)),
        fits.Column(name="DAT_WTS", format=f"{nchan}E",
                    array=np.ones((nsub, nchan), dtype=np.float32)),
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


# ---------------------------------------------------------------------------
# plotting module
# ---------------------------------------------------------------------------

def test_load_profile_archive_calibrates_sums_and_removes_baseline(tmp_path):
    path = tmp_path / "4532_total.fits"
    freqs = np.array([4468.5, 4469.5, 4470.5, 4471.5])
    _write_psrfits(path, nsub=2, npol=2, nchan=4, nbin=32, freqs=freqs, scl_value=0.01)
    panel = load_profile_archive(path)
    assert panel.data.shape == (32, 4)
    assert np.allclose(panel.freqs, freqs)
    assert panel.src_name == "J1932+1059"
    # pulse peaks at bin 8 with amplitude nsub*npol*50 ~= 200 after baseline removal
    assert int(np.argmax(panel.data.mean(axis=1))) == 8
    assert float(np.max(panel.data)) == pytest.approx(200.0, rel=0.05)
    # off-pulse baseline removed (~0)
    assert abs(float(np.median(panel.data))) < 1.0


def test_normalisation_and_subband_split():
    rng = np.random.default_rng(3)
    panel = SubbandPanel(
        data=rng.normal(10.0, 1.0, size=(64, 8)),
        freqs=np.arange(8, dtype=float) + 4500.0,
        src_name="J0000+0000",
    )
    rz = robust_z(panel.data)
    assert rz.shape == panel.data.shape and np.all(np.isfinite(rz))
    fz = freq_z(panel.data)
    assert fz.shape == panel.data.shape and np.all(np.isfinite(fz))

    subs = split_panel_subbands(panel, 2)
    assert len(subs) == 2
    assert [s.data.shape for s in subs] == [(64, 4), (64, 4)]
    assert subs[0].label == "4502 MHz" and subs[1].label == "4506 MHz"
    with pytest.raises(ValueError):
        split_panel_subbands(panel, 9)


def test_plot_subband_profiles_combined_and_separate(tmp_path):
    panels = [
        SubbandPanel(data=np.random.default_rng(i).normal(5, 1, (64, 6)),
                     freqs=np.arange(6) + 4500 + 128 * i, src_name="J1932+1059")
        for i in range(3)
    ]
    out = tmp_path / "plots"

    combined = plot_subband_profiles(panels, out, layout="combined", fmt="png",
                                     norm="raw", basename="J1932+1059")
    assert len(combined) == 1
    assert combined[0].suffix == ".png" and combined[0].name == "J1932+1059_subbands.png"
    assert combined[0].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    separate = plot_subband_profiles(panels, out, layout="separate", fmt="pdf",
                                     norm="percentile", basename="J1932+1059")
    assert len(separate) == 3
    for i, p in enumerate(separate):
        assert p.suffix == ".pdf"
        assert p.name.startswith(f"J1932+1059_{i:02d}_")
        assert p.read_bytes()[:4] == b"%PDF"

    combined_pdf = plot_subband_profiles(panels, out, layout="combined", fmt="pdf",
                                         norm="freq-z", basename="J1932+1059")
    assert len(combined_pdf) == 1 and combined_pdf[0].suffix == ".pdf"
    assert combined_pdf[0].read_bytes()[:4] == b"%PDF"


# ---------------------------------------------------------------------------
# profile_measure integration
# ---------------------------------------------------------------------------

class _Runner:
    def __init__(self, stdout="obs.fits snr=42.5", produce=None):
        self.stdout = stdout
        self.calls: list[list[str]] = []
        self.produce = produce

    async def run(self, argv, *, cwd=None, **kw):
        self.calls.append(list(argv))
        if self.produce is not None:
            self.produce(Path(argv[0]).name, cwd)
        return RunResult(argv=list(argv), exit_code=0, stdout=self.stdout.encode(),
                         stderr=b"", duration_s=0.01, timed_out=False)


def _fake_backends(ctx) -> None:
    async def fake(name, *, refresh: bool = False):
        return BackendInfo(available=True, version="test", capabilities=[name])

    ctx.backends.get = fake
    ctx.backends.require = fake


async def test_profile_measure_subband_plots_combined_and_separate(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    _write_psrfits(data / "4532_total.fits", freqs=np.arange(4) + 4468.5)
    _write_psrfits(data / "4660_total.fits", freqs=np.arange(4) + 4596.5)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    runner = _Runner()
    ctx.runner = runner

    # combined grid from a glob of subband archives (PNG)
    out = await registry.dispatch("profile_measure", {
        "archive": "4532_total.fits", "metrics": ["snr"], "generate_plot": True,
        "plot_type": "subbands", "plot_archives": ["*_total.fits"],
        "plot_layout": "combined", "plot_format": "png", "plot_norm": "percentile",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["plot_artifact"].startswith("art_")
    assert len(body["plot_artifacts"]) == 1
    assert not any(Path(c[0]).name == "psrplot" for c in runner.calls)
    refs, _ = ctx.store.list(kind=ArtifactKind.PLOT)
    assert len(refs) == 1 and refs[0].format == "png"
    assert (ctx.ws.root / refs[0].path).name == "4532_total_subbands.png"

    # separate figures from a directory under the read root (PDF)
    subdir = data / "subbands"
    subdir.mkdir()
    _write_psrfits(subdir / "4532_total.fits", freqs=np.arange(4) + 4468.5)
    _write_psrfits(subdir / "4660_total.fits", freqs=np.arange(4) + 4596.5)
    out = await registry.dispatch("profile_measure", {
        "archive": "4532_total.fits", "metrics": ["snr"], "generate_plot": True,
        "plot_type": "subbands", "plot_archives": ["subbands"],
        "plot_layout": "separate", "plot_format": "pdf", "plot_norm": "robust-z",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert len(body["plot_artifacts"]) == 2
    assert body["plot_artifact"] == body["plot_artifacts"][0]
    refs, _ = ctx.store.list(kind=ArtifactKind.PLOT)
    pdfs = [r for r in refs if r.format == "pdf"]
    assert len(pdfs) == 2
    for ref in pdfs:
        assert (ctx.ws.root / ref.path).read_bytes()[:4] == b"%PDF"

    # one archive split into two subband panels
    out = await registry.dispatch("profile_measure", {
        "archive": "4532_total.fits", "metrics": ["snr"], "generate_plot": True,
        "plot_type": "subbands", "plot_n_subbands": 2, "plot_format": "png",
    })
    assert out.is_error is False, out.structured_content
    assert len(out.structured_content["plot_artifacts"]) == 1


async def test_profile_measure_subband_plot_converts_timer_archive(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "timer.ar").write_bytes(b"NOT A FITS ARCHIVE")
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")

    def _produce(name, cwd):
        if name == "psrconv" and cwd is not None:
            _write_psrfits(cwd / "subband_src_0000.fits")

    runner = _Runner(produce=_produce)
    ctx.runner = runner
    out = await registry.dispatch("profile_measure", {
        "archive": "timer.ar", "metrics": ["snr"], "generate_plot": True,
        "plot_type": "subbands", "plot_format": "png",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"].startswith("art_")
    assert any(Path(c[0]).name == "psrconv" for c in runner.calls)


async def test_profile_measure_subband_options_require_subbands_type(ctx, registry):
    out = await registry.dispatch("profile_measure", {
        "archive": "obs.ar", "generate_plot": False,
        "plot_layout": "separate",
    })
    assert out.is_error is True
    assert out.structured_content["error"]["code"] == "E_INVALID_INPUT"


# ---------------------------------------------------------------------------
# RFI cleaning before/after comparison
# ---------------------------------------------------------------------------

def test_plot_rfi_comparison_png_and_pdf(tmp_path):
    from psrmcp.plotting.profile_plots import plot_rfi_comparison

    rng = np.random.default_rng(1)
    bins = np.arange(64)
    pulse = np.exp(-0.5 * ((bins - 10) / 1.5) ** 2)
    before = SubbandPanel(
        data=(pulse[None, :] + rng.normal(0, 0.15, (4, 64))).T,
        freqs=np.arange(4) + 4500.0, src_name="J1932+1059")
    after = SubbandPanel(
        data=(pulse[None, :] + rng.normal(0, 0.03, (4, 64))).T,
        freqs=np.arange(4) + 4500.0, src_name="J1932+1059")
    png = tmp_path / "cmp.png"
    plot_rfi_comparison(before, after, png)
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    pdf = tmp_path / "cmp.pdf"
    plot_rfi_comparison(before, after, pdf, normalize=False)
    assert pdf.read_bytes()[:4] == b"%PDF"

    bad = SubbandPanel(data=np.zeros((32, 4)), freqs=np.arange(4) + 4500.0)
    with pytest.raises(ValueError):
        plot_rfi_comparison(before, bad, tmp_path / "bad.png")


async def test_rfi_clean_generates_before_after_plot(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    before_path = data / "before.fits"
    _write_psrfits(before_path, nsub=2, npol=2, nchan=4, nbin=32)
    monkeypatch.setattr("psrmcp.tools.rfi._psrchive_tool", lambda c, n: f"/fake/{n}")

    worker_resp = {
        "ok": True, "nsub_in": 2, "npol": 2, "nchan": 4, "nbin": 32,
        "threshold_sigma": 3.0, "off_mode": "auto", "off_bins": 16,
        "off_phase_ranges": [], "weighting": "inverse_variance",
        "zero_channels": [], "n_channels_zeroed": 0,
        "weights_min": 0.5, "weights_median": 1.0, "weights_max": 2.0,
        "median_keep_fraction": 0.9, "min_keep_fraction": 0.8,
        "noise_median": 0.1, "warnings": [],
    }

    class _CleanRunner:
        def __init__(self):
            self.calls = []
            self.history = []

        async def run(self, argv, *, cwd=None, stdin_bytes=None, **kw):
            self.calls.append(list(argv))
            out = ""
            if "-m" in argv and "psrmcp.workers.rfi_worker" in argv:
                _write_psrfits(Path(cwd) / "cleaned.fits", nsub=1, npol=2,
                               nchan=4, nbin=32)
                import json as _json
                out = _json.dumps(worker_resp) + "\n"
            return RunResult(argv=list(argv), exit_code=0, stdout=out.encode(),
                             stderr=b"", duration_s=0.01, timed_out=False)

        def stderr_tail(self, n: int = 800) -> str:
            return ""

    ctx.runner = _CleanRunner()
    out = await registry.dispatch("rfi_clean", {
        "archive": "before.fits", "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    body = out.structured_content
    assert body["plot_artifact"] and body["plot_artifact"].startswith("art_")
    refs, _ = ctx.store.list(kind=ArtifactKind.PLOT)
    assert len(refs) == 1 and refs[0].format == "png"
    plot_path = ctx.ws.root / refs[0].path
    assert plot_path.name == "before_rfi_before_after.png"
    assert plot_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    # generate_plot=false skips the comparison figure
    out = await registry.dispatch("rfi_clean", {
        "archive": "before.fits", "generate_plot": False, "execution_mode": "sync",
    })
    assert out.is_error is False, out.structured_content
    assert out.structured_content["plot_artifact"] is None
    refs2, _ = ctx.store.list(kind=ArtifactKind.PLOT)
    assert len(refs2) == 1


async def test_profile_measure_subband_enhancements(ctx, registry, tmp_path, monkeypatch):
    _fake_backends(ctx)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    _write_psrfits(data / "4532_total.fits", nsub=2, npol=2, nchan=4, nbin=32)
    _write_psrfits(data / "4660_total.fits", nsub=2, npol=2, nchan=4, nbin=32)
    _write_psrfits(data / "std.fits", nsub=1, npol=2, nchan=4, nbin=32)
    monkeypatch.setattr("psrmcp.tools.profile._psrchive_tool", lambda c, n: f"/fake/{n}")
    ctx.runner = _Runner()
    out = await registry.dispatch("profile_measure", {
        "archive": "4532_total.fits", "metrics": ["snr"], "generate_plot": True,
        "plot_type": "subbands", "plot_archives": ["*_total.fits"],
        "plot_layout": "combined", "plot_format": "svg", "plot_norm": "percentile",
        "plot_shared_scale": True, "plot_colorbar": True,
        "plot_overlay_weights": True, "plot_phase_range": [0.05, 0.35],
        "plot_output_name": "custom_name", "plot_dpi": 110,
        "plot_annotate": True, "standard_profile": "std.fits",
    })
    assert out.is_error is False, out.structured_content
    refs, _ = ctx.store.list(kind=ArtifactKind.PLOT)
    assert len(refs) == 1
    assert refs[0].format == "svg"
    path = ctx.ws.root / refs[0].path
    assert path.name == "custom_name_subbands.svg"
    assert path.read_text(errors="replace").lstrip().startswith("<?xml")

    # invalid phase range is rejected
    out = await registry.dispatch("profile_measure", {
        "archive": "4532_total.fits", "metrics": ["snr"], "generate_plot": True,
        "plot_type": "subbands", "plot_phase_range": [0.8, 0.2],
    })
    assert out.is_error is True
