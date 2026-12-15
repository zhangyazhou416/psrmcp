"""Direct unit tests for the isolated RFI cleaning worker (astropy PSRFITS)."""

from __future__ import annotations

import numpy as np
import pytest
from astropy.io import fits

from psrmcp.workers.rfi_worker import clean


def _write_subint_fits(path, data: np.ndarray, scl: np.ndarray, offs: np.ndarray,
                       wts: np.ndarray, tsub: np.ndarray) -> None:
    nsub, npol, nchan, nbin = data.shape
    cols = [
        fits.Column(name="TSUBINT", format="D", array=tsub.astype(np.float64)),
        fits.Column(name="DAT_SCL", format=f"{npol * nchan}E",
                    array=scl.reshape(nsub, -1).astype(np.float32)),
        fits.Column(name="DAT_OFFS", format=f"{npol * nchan}E",
                    array=offs.reshape(nsub, -1).astype(np.float32)),
        fits.Column(name="DAT_WTS", format=f"{nchan}E",
                    array=wts.reshape(nsub, -1).astype(np.float32)),
        fits.Column(name="DATA", format=f"{npol * nchan * nbin}I",
                    dim=f"({nbin},{nchan},{npol})",
                    array=data.reshape(nsub, -1)),
    ]
    hdu = fits.BinTableHDU.from_columns(cols, name="SUBINT")
    hdu.header["NCHAN"] = nchan
    hdu.header["NPOL"] = npol
    hdu.header["NBIN"] = nbin
    hdul = fits.HDUList([
        fits.PrimaryHDU(), fits.ImageHDU(), fits.ImageHDU(), fits.ImageHDU(), hdu,
    ])
    hdul.writeto(path, overwrite=True)


def _synthetic(tmp_path):
    nsub, npol, nchan, nbin = 6, 2, 4, 32
    bins = np.arange(nbin)
    pulse = np.exp(-0.5 * ((bins - 16) / 1.5) ** 2)
    base = pulse[None, None, None, :] * np.linspace(50, 80, nchan)[None, None, :, None]
    data = np.broadcast_to(base, (nsub, npol, nchan, nbin)).astype(np.float32).copy()
    # deterministic small noise
    rng = np.random.default_rng(7)
    data += rng.normal(0, 0.5, size=data.shape).astype(np.float32)
    # strong RFI spike in one subint/channel/bin
    spike_val = float(data[2, 0, 1, 16]) + 5000.0
    data[2, 0, 1, 16] = spike_val
    # a zero-weight subint channel entry must be ignored
    wts = np.ones((nsub, nchan), dtype=np.float32)
    wts[4, 2] = 0.0
    data[4, :, 2, :] = 9999.0
    scl = np.ones((nsub, npol, nchan), dtype=np.float32)
    offs = np.zeros_like(scl)
    tsub = np.array([1.0, 2.0, 1.0, 1.0, 1.0, 1.0], dtype=np.float64)
    inp = tmp_path / "input.fits"
    _write_subint_fits(inp, data.astype(np.int16), scl, offs, wts, tsub)
    tpl = tmp_path / "template.tpl"
    _write_subint_fits(
        tpl, np.zeros((1, npol, nchan, nbin), dtype=np.int16),
        np.ones((1, npol, nchan), dtype=np.float32),
        np.zeros((1, npol, nchan), dtype=np.float32),
        np.ones((1, nchan), dtype=np.float32),
        np.array([7.0], dtype=np.float64),
    )
    return inp, tpl, base, data, tsub


def test_rfi_worker_clips_spikes_and_writes_weights(tmp_path):
    inp, tpl, base, data, tsub = _synthetic(tmp_path)
    out = tmp_path / "cleaned.fits"
    resp = clean({
        "input_fits": str(inp), "template_fits": str(tpl), "output_fits": str(out),
        "threshold_sigma": 3.0,
        "off_phase_ranges": [[0.0, 0.25], [0.75, 1.0]],
        "weighting": "inverse_variance", "zero_channels": [0],
    })
    assert resp["ok"] is True
    assert resp["nsub_in"] == 6 and resp["nchan"] == 4 and resp["nbin"] == 32
    assert resp["off_mode"] == "explicit" and resp["off_bins"] == 16
    assert resp["n_channels_zeroed"] == 1
    assert resp["weights_median"] == pytest.approx(1.0)
    assert resp["median_keep_fraction"] < 1.0  # the injected spike was clipped

    hd = fits.open(out)
    try:
        d = hd[4].data
        assert d["DATA"].shape == (1, 2, 4, 32)
        wts = np.asarray(d["DAT_WTS"][0], dtype=np.float32)
        assert wts[0] == 0.0 and all(wts[1:] > 0)
        scl = np.asarray(d["DAT_SCL"][0], dtype=np.float32).reshape(2, 4)
        assert np.all(scl > 0)
        assert np.all(np.asarray(d["DAT_OFFS"][0]) == 0)
        # decode cleaned physical profile
        raw = np.asarray(d["DATA"][0], dtype=np.float32)
        phys = raw * scl[:, :, None]
        # spike bin was clipped back near the true profile (~50-80), not 5000
        assert phys[0, 1, 16] == pytest.approx(base[0, 0, 1, 16], abs=40.0)
        # zero-weight input subint/channel did not leak 9999 into cleaned chan 2
        assert np.max(np.abs(phys[:, 2, :])) < 500.0
    finally:
        hd.close()


def test_rfi_worker_auto_off_and_uniform_weights(tmp_path):
    inp, tpl, _base, _data, _tsub = _synthetic(tmp_path)
    out = tmp_path / "cleaned_auto.fits"
    resp = clean({
        "input_fits": str(inp), "template_fits": str(tpl), "output_fits": str(out),
        "threshold_sigma": 4.0, "off_phase_ranges": [],
        "weighting": "uniform", "zero_channels": [],
    })
    assert resp["ok"] is True
    assert resp["off_mode"] == "auto"
    assert resp["off_bins"] > 0
    assert resp["weights_min"] == pytest.approx(1.0)
    assert resp["weights_max"] == pytest.approx(1.0)
    assert resp["n_channels_zeroed"] == 0


def test_rfi_worker_rejects_bad_requests(tmp_path):
    inp, tpl, _base, _data, _tsub = _synthetic(tmp_path)
    out = tmp_path / "bad.fits"
    with pytest.raises(ValueError):
        clean({
            "input_fits": str(inp), "template_fits": str(tpl), "output_fits": str(out),
            "off_phase_ranges": [[0.5, 0.4]],
        })
    with pytest.raises(ValueError):
        clean({
            "input_fits": str(inp), "template_fits": str(tpl), "output_fits": str(out),
            "zero_channels": [99],
        })
