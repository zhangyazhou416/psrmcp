#!/usr/bin/env python3
"""RFI cleaning worker: robust per-subint outlier clipping + duration-weighted
averaging + per-channel inverse-variance weights, writing a new PSRFITS
single-sub-integration archive.

Protocol: one JSON request on stdin -> one JSON response on stdout:

    {"input_fits": ..., "template_fits": ..., "output_fits": ...,
     "threshold_sigma": 3.0, "off_phase_ranges": [[0.0,0.38],[0.47,1.0]],
     "weighting": "inverse_variance", "zero_channels": [..]}

The worker runs in an isolated subprocess (keeps numpy/astropy heavy work off
the MCP event loop, isolates crashes). Algorithm (validated on the installed
PSRCHIVE/astropy stack):

1. Denormalize each (subint, pol, chan) profile with DAT_SCL/DAT_OFFS and
   subtract the off-pulse median baseline.
2. For every (pol, chan, phase bin), compute the median and MAD across
   sub-integrations; samples beyond threshold_sigma * 1.4826 * MAD are clipped
   (RFI spikes / dropouts).
3. Form the duration-weighted (TSUBINT) mean of the kept samples; existing
   zero DAT_WTS channels/subints are excluded.
4. Derive per-channel inverse-variance weights from the cleaned total-intensity
   off-pulse robust noise (normalized so the median good channel weight = 1);
   zero_channels (e.g. from rfi_scan) get weight 0.
5. Re-encode the cleaned profiles into the single-subint template with
   per-(pol, chan) DAT_SCL, zero DAT_OFFS and DAT_WTS.
"""

from __future__ import annotations

import json
import math
import sys
from typing import Any

import numpy as np

_CHANNEL_CHUNK = 16
_EPS = 1e-6


def _fail(code: str, message: str) -> int:
    json.dump({"ok": False, "code": code, "message": message}, sys.stdout)
    sys.stdout.write("\n")
    return 0


def _finite(value: float | None) -> float | None:
    if value is None:
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def main() -> int:
    try:
        req = json.loads(sys.stdin.read())
    except json.JSONDecodeError as exc:
        return _fail("E_INVALID_INPUT", f"bad request JSON: {exc}")
    try:
        resp = clean(req)
    except ValueError as exc:
        return _fail("E_INVALID_INPUT", str(exc))
    except Exception as exc:  # noqa: BLE001 - worker must always answer JSON
        return _fail("E_PROCESS_FAILED", f"{type(exc).__name__}: {exc}")
    json.dump(resp, sys.stdout, allow_nan=False)
    sys.stdout.write("\n")
    return 0


def _off_mask_from_ranges(nbin: int, ranges: list[list[float]]) -> np.ndarray:
    mask = np.zeros(nbin, dtype=bool)
    for pair in ranges:
        if len(pair) != 2:
            raise ValueError(f"off_phase_ranges entry must be [start, end]: {pair!r}")
        start, end = float(pair[0]), float(pair[1])
        if not (0.0 <= start < end <= 1.0):
            raise ValueError(f"off_phase_ranges entry must satisfy 0 <= start < end <= 1: {pair!r}")
        lo = int(math.floor(start * nbin))
        hi = int(math.ceil(end * nbin))
        mask[max(0, lo):min(nbin, hi)] = True
    if not mask.any():
        raise ValueError("off_phase_ranges selects no phase bins")
    if mask.all():
        raise ValueError("off_phase_ranges selects every phase bin (no on-pulse region)")
    return mask


def _auto_off_mask(template_hdu: Any, npol: int, nchan: int, nbin: int) -> np.ndarray:
    """Detect the off-pulse region from the template's total-intensity profile.

    Each channel's profile is baseline-scaled by its median/MAD, then combined
    with a per-channel median; bins above 2.5 sigma are on-pulse and dilated by
    ~2% of the phase (so pulse wings stay out of the off-pulse window)."""
    data = template_hdu.data["DATA"][0]
    scl = np.asarray(template_hdu.data["DAT_SCL"][0], dtype=np.float64).reshape(npol, nchan)
    offs = np.asarray(template_hdu.data["DAT_OFFS"][0], dtype=np.float64).reshape(npol, nchan)
    raw = np.asarray(data, dtype=np.float32)
    # total intensity: sum first two polarizations (I = A+B) when available
    if npol >= 2:
        iraw = raw[0].astype(np.float32) + raw[1].astype(np.float32)
        # keep polarization scaling simple: use per-channel mean of scl/offs
        iscl = 0.5 * (scl[0] + scl[1])
        ioffs = offs[0] + offs[1]
    else:
        iraw = raw[0].astype(np.float32)
        iscl = scl[0]
        ioffs = offs[0]
    prof = iraw * iscl[:, None] + ioffs[:, None]  # (nchan, nbin)
    med = np.median(prof, axis=1, keepdims=True)
    mad = np.median(np.abs(prof - med), axis=1, keepdims=True)
    scale = np.maximum(1.4826 * mad, _EPS)
    z = (prof - med) / scale
    combined = np.median(z, axis=0)
    cmed = float(np.median(combined))
    cmad = float(1.4826 * np.median(np.abs(combined - cmed)))
    cscale = max(cmad, _EPS)
    zz = (combined - cmed) / cscale
    on = zz > 2.5
    if not on.any():
        peak = int(np.argmax(combined))
        on[peak] = True
    margin = max(5, int(round(0.02 * nbin)))
    kernel = np.ones(2 * margin + 1, dtype=np.int32)
    on = np.convolve(on.astype(np.int32), kernel, mode="same") > 0
    off = ~on
    if off.sum() < max(16, int(0.2 * nbin)):
        # pathological profile: fall back to the lowest 70% of bins
        order = np.argsort(combined)
        off = np.zeros(nbin, dtype=bool)
        off[order[: max(16, int(0.7 * nbin))]] = True
    return off


def _robust_sigma(values: np.ndarray) -> float:
    if values.size == 0:
        return 0.0
    med = np.median(values)
    return float(1.4826 * np.median(np.abs(values - med)))


def clean(req: dict[str, Any]) -> dict[str, Any]:
    from astropy.io import fits

    input_path = req["input_fits"]
    template_path = req["template_fits"]
    output_path = req["output_fits"]
    threshold = float(req.get("threshold_sigma", 3.0))
    if not (0.5 <= threshold <= 20.0):
        raise ValueError("threshold_sigma must be between 0.5 and 20")
    weighting = req.get("weighting", "inverse_variance")
    if weighting not in ("inverse_variance", "uniform"):
        raise ValueError("weighting must be inverse_variance or uniform")
    zero_channels = sorted({int(c) for c in req.get("zero_channels") or []})
    off_ranges = req.get("off_phase_ranges") or []

    src_hdul = fits.open(input_path, memmap=True)
    tpl_hdul = fits.open(template_path, memmap=False)
    try:
        if len(src_hdul) < 5 or len(tpl_hdul) < 5:
            raise ValueError("inputs are not PSRFITS archives with a SUBINT HDU")
        src = src_hdul[4].data
        tpl = tpl_hdul[4].data
        if len(tpl) != 1:
            raise ValueError(f"template must have 1 sub-integration, got {len(tpl)}")
        data = src["DATA"]
        nsub, npol, nchan, nbin = data.shape
        if nsub < 1 or npol < 1 or nchan < 1 or nbin < 2:
            raise ValueError(f"unexpected archive dimensions: {data.shape}")
        if tuple(tpl["DATA"].shape[1:]) != (npol, nchan, nbin):
            raise ValueError(
                f"template dimensions {tpl['DATA'].shape} do not match input "
                f"{data.shape}")
        for bad in zero_channels:
            if bad < 0 or bad >= nchan:
                raise ValueError(f"zero_channels index out of range 0..{nchan - 1}: {bad}")

        scl = np.asarray(src["DAT_SCL"], dtype=np.float32)
        offs = np.asarray(src["DAT_OFFS"], dtype=np.float32)
        if scl.size != nsub * npol * nchan or offs.size != nsub * npol * nchan:
            raise ValueError("DAT_SCL/DAT_OFFS size does not match DATA dimensions")
        scl = scl.reshape(nsub, npol, nchan)
        offs = offs.reshape(nsub, npol, nchan)
        tsub = np.asarray(src["TSUBINT"], dtype=np.float64).reshape(nsub)
        in_wts = np.asarray(src["DAT_WTS"], dtype=np.float32).reshape(nsub, nchan)
        valid_in = in_wts > 0

        if off_ranges:
            offmask = _off_mask_from_ranges(nbin, [list(r) for r in off_ranges])
            off_mode = "explicit"
        else:
            offmask = _auto_off_mask(tpl_hdul[4], npol, nchan, nbin)
            off_mode = "auto"
        if offmask.sum() > nbin:
            raise ValueError("off-pulse mask exceeds nbin")

        weight_time = tsub / (float(tsub.sum()) if tsub.sum() > 0 else 1.0)
        if not np.isfinite(weight_time).all():
            weight_time = np.ones(nsub, dtype=np.float64) / max(nsub, 1)

        clean_prof = np.zeros((npol, nchan, nbin), dtype=np.float32)
        noise = np.zeros((npol, nchan), dtype=np.float32)
        keep_frac = np.zeros((npol, nchan), dtype=np.float32)
        min_frac = np.zeros((npol, nchan), dtype=np.float32)
        any_valid_chan = valid_in.any(axis=0)
        any_clean_chan = np.zeros(nchan, dtype=bool)

        for ipol in range(npol):
            for c0 in range(0, nchan, _CHANNEL_CHUNK):
                c1 = min(nchan, c0 + _CHANNEL_CHUNK)
                nc = c1 - c0
                raw = np.asarray(data[:, ipol, c0:c1, :], dtype=np.float32)
                prof = raw * scl[:, ipol, c0:c1][:, :, None] + offs[:, ipol, c0:c1][:, :, None]
                baseline = np.median(prof[:, :, offmask], axis=2)  # (nsub, nc)
                x = prof - baseline[:, :, None]
                center = np.median(x, axis=0)  # (nc, nbin)
                scale = 1.4826 * np.median(np.abs(x - center), axis=0)
                scale = np.maximum(scale, _EPS)
                keep = np.abs(x - center) < threshold * scale  # (nsub, nc, nbin)
                keep &= valid_in[:, c0:c1][:, :, None]
                w = weight_time[:, None, None].astype(np.float32)
                num = np.sum(x * keep * w, axis=0)
                den = np.sum(keep * w, axis=0)
                cleaned = num / np.maximum(den, 1e-12)
                cleaned[den <= 0] = 0.0
                any_clean_chan[c0:c1] |= (den > 0).any(axis=1)
                clean_prof[ipol, c0:c1, :] = cleaned
                off_clean = cleaned[:, offmask]
                med = np.median(off_clean, axis=1, keepdims=True)
                sig = 1.4826 * np.median(np.abs(off_clean - med), axis=1)
                noise[ipol, c0:c1] = np.maximum(sig, _EPS).astype(np.float32)
                keep_frac[ipol, c0:c1] = keep.mean(axis=0).mean(axis=1)
                min_frac[ipol, c0:c1] = keep.mean(axis=0).min(axis=1)

        # --- per-channel inverse-variance weights ---------------------------
        if npol >= 2:
            total = clean_prof[0] + clean_prof[1]
        else:
            total = clean_prof[0]
        off_i = total[:, offmask]
        med_i = np.median(off_i, axis=1, keepdims=True)
        sig_i = 1.4826 * np.median(np.abs(off_i - med_i), axis=1)
        sig_i = np.maximum(sig_i, _EPS)
        if weighting == "inverse_variance":
            weights = 1.0 / (sig_i.astype(np.float64) ** 2)
        else:
            weights = np.ones(nchan, dtype=np.float64)
        weights[~any_valid_chan] = 0.0
        weights[~any_clean_chan] = 0.0
        if zero_channels:
            weights[zero_channels] = 0.0
        good = weights > 0
        if good.any() and weighting == "inverse_variance":
            med_w = float(np.median(weights[good]))
            if med_w > 0:
                weights[good] = weights[good] / med_w
        else:
            weights[good] = 1.0
        weights = np.nan_to_num(weights, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

        # --- encode into the single-subint template ------------------------
        out_scl = np.empty((npol, nchan), dtype=np.float64)
        out_offs = np.zeros((npol, nchan), dtype=np.float64)
        raw_out = np.empty((npol, nchan, nbin), dtype=np.int16)
        for p in range(npol):
            for c in range(nchan):
                prof = clean_prof[p, c].astype(np.float64)
                peak = float(np.max(np.abs(prof))) if prof.size else 0.0
                s = peak / 32700.0 if peak > 0 else 1.0
                out_scl[p, c] = s
                q = np.rint(prof / s)
                np.clip(q, -32767.0, 32767.0, out=q)
                raw_out[p, c] = q.astype(np.int16)
        tpl_data = tpl_hdul[4].data
        tpl_data["DAT_SCL"][0] = out_scl.ravel().astype(np.float32)
        tpl_data["DAT_OFFS"][0] = out_offs.ravel().astype(np.float32)
        tpl_data["DAT_WTS"][0] = weights.astype(np.float32)
        tpl_data["DATA"][0] = raw_out.astype(tpl_data["DATA"].dtype)
        tpl_hdul.writeto(output_path, overwrite=True)

        good_weights = weights[weights > 0]
        warnings: list[dict[str, str]] = []
        if not good_weights.size:
            warnings.append({
                "code": "W_RFI_CLEAN_NO_GOOD_CHANNELS",
                "message": "all channels have zero weight after cleaning/zapping",
            })
        if offmask.sum() < max(16, int(0.2 * nbin)):
            warnings.append({
                "code": "W_RFI_CLEAN_SMALL_OFF",
                "message": f"off-pulse region contains only {int(offmask.sum())} bins",
            })
        return {
            "ok": True,
            "nsub_in": int(nsub),
            "npol": int(npol),
            "nchan": int(nchan),
            "nbin": int(nbin),
            "threshold_sigma": threshold,
            "off_mode": off_mode,
            "off_bins": int(offmask.sum()),
            "off_phase_ranges": [list(r) for r in off_ranges] if off_ranges else None,
            "weighting": weighting,
            "zero_channels": zero_channels,
            "n_channels_zeroed": int((weights <= 0).sum()),
            "weights_min": _finite(good_weights.min()) if good_weights.size else None,
            "weights_median": _finite(np.median(good_weights)) if good_weights.size else None,
            "weights_max": _finite(good_weights.max()) if good_weights.size else None,
            "median_keep_fraction": _finite(np.median(keep_frac)),
            "min_keep_fraction": _finite(min_frac.min()),
            "noise_median": _finite(np.median(noise)),
            "warnings": warnings,
        }
    finally:
        src_hdul.close()
        tpl_hdul.close()


if __name__ == "__main__":
    raise SystemExit(main())
