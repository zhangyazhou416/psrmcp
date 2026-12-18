"""PSRFITS archive loading and profile metrics for advanced plots."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .profile_plots import remove_baseline


@dataclass
class ArchiveProducts:
    """Calibrated archive data kept for advanced plots.

    ``stokes_channels`` maps Stokes name -> array ``(nchan, nbin)`` (summed
    over sub-integrations, baseline removed).  ``stokes_profiles`` maps the
    same names -> ``(nbin,)`` channel-summed profiles.  ``subint_profiles``
    is total intensity per sub-integration, shape ``(nsub, nbin)``.
    """

    stokes_channels: dict[str, np.ndarray]
    stokes_profiles: dict[str, np.ndarray]
    subint_profiles: np.ndarray
    freqs: np.ndarray
    src_name: str = ""
    pol_type: str = ""
    channel_weights: np.ndarray | None = None
    nsub: int = 0
    nchan: int = 0
    nbin: int = 0


def load_archive_products(path: str | Path, *, subint_chunk: int = 2) -> ArchiveProducts:
    """Load a PSRFITS archive keeping Stokes products and subint profiles."""
    from astropy.io import fits

    with fits.open(str(path), memmap=False) as hdul:
        try:
            subint = hdul["SUBINT"]
        except KeyError as exc:
            raise ValueError(f"{path} is not a PSRFITS archive (no SUBINT HDU)") from exc
        table = subint.data
        header = subint.header
        raw = table["DATA"]
        nsub = int(len(raw))
        if raw.ndim == 4:
            tail = tuple(int(x) for x in raw.shape[1:])
            npol = int(header.get("NPOL") or tail[0])
            nchan = int(header.get("NCHAN") or tail[1])
            nbin = int(header.get("NBIN") or tail[2])
        else:
            npol = int(header.get("NPOL") or 1)
            nchan = int(header.get("NCHAN") or 0)
            nbin = int(header.get("NBIN") or 0)
        if nsub < 1 or npol < 1 or nchan < 1 or nbin < 1:
            raise ValueError(f"{path}: invalid archive dimensions")
        names = set(subint.columns.names)
        if "DAT_SCL" in names:
            scl = np.asarray(table["DAT_SCL"], dtype=np.float32).reshape(nsub, npol, nchan)
        else:
            scl = np.ones((nsub, npol, nchan), dtype=np.float32)
        if "DAT_OFFS" in names:
            offs = np.asarray(table["DAT_OFFS"], dtype=np.float32).reshape(nsub, npol, nchan)
        else:
            offs = np.zeros((nsub, npol, nchan), dtype=np.float32)
        if "DAT_WTS" in names:
            wraw = np.asarray(table["DAT_WTS"], dtype=np.float32)
            if wraw.size == nsub * nchan:
                wts = wraw.reshape(nsub, nchan)
            elif wraw.size == nsub * npol * nchan:
                wts = wraw.reshape(nsub, npol, nchan)[:, 0, :]
            else:
                wts = np.ones((nsub, nchan), dtype=np.float32)
        else:
            wts = np.ones((nsub, nchan), dtype=np.float32)

        pol_acc = np.zeros((npol, nchan, nbin), dtype=np.float64)
        sub_acc = np.zeros((nsub, nbin), dtype=np.float64)
        weight_acc = np.zeros(nchan, dtype=np.float64)
        chunk = max(1, int(subint_chunk))
        for start in range(0, nsub, chunk):
            end = min(nsub, start + chunk)
            block = np.asarray(raw[start:end], dtype=np.float32)
            if block.ndim != 4:
                block = block.reshape(end - start, npol, nchan, nbin)
            block *= scl[start:end, :, :, None]
            block += offs[start:end, :, :, None]
            block *= wts[start:end, None, :, None]
            pol_acc += block.sum(axis=0, dtype=np.float64)
            sub_acc[start:end] = block.sum(axis=(1, 2), dtype=np.float64)
            weight_acc += wts[start:end].sum(axis=0)
        if "DAT_FREQ" in names:
            freqs = np.asarray(table["DAT_FREQ"][0], dtype=np.float64).reshape(-1)
        else:
            freqs = np.arange(nchan, dtype=np.float64)
        primary = hdul[0].header
        src = str(primary.get("SRC_NAME") or primary.get("OBJECT") or "UNKNOWN").strip()
        pol_type = ""
        try:
            hist = hdul["HISTORY"]
            if "POL_TYPE" in hist.columns.names and len(hist.data):
                pol_type = str(hist.data["POL_TYPE"][0]).strip().upper()
        except Exception:  # noqa: BLE001 - optional metadata
            pass

    for p in range(npol):
        pol_acc[p] = remove_baseline(pol_acc[p].T).T
    if nsub:
        sub_acc = remove_baseline(sub_acc.T).T

    if npol >= 4 and "AABB" in pol_type:
        stokes_raw = {
            "I": pol_acc[0] + pol_acc[1],
            "Q": pol_acc[0] - pol_acc[1],
            "U": pol_acc[2],
            "V": pol_acc[3],
        }
    elif npol >= 4:
        stokes_raw = {"I": pol_acc[0], "Q": pol_acc[1],
                      "U": pol_acc[2], "V": pol_acc[3]}
    elif npol == 2:
        zero = np.zeros_like(pol_acc[0])
        stokes_raw = {"I": pol_acc[0] + pol_acc[1], "Q": pol_acc[0] - pol_acc[1],
                      "U": zero, "V": zero.copy()}
    else:
        zero = np.zeros_like(pol_acc[0])
        stokes_raw = {"I": pol_acc[0], "Q": zero, "U": zero.copy(), "V": zero.copy()}

    stokes_channels = {k: np.asarray(v) for k, v in stokes_raw.items()}
    stokes_profiles = {k: np.nansum(v, axis=0) for k, v in stokes_channels.items()}
    return ArchiveProducts(
        stokes_channels=stokes_channels,
        stokes_profiles=stokes_profiles,
        subint_profiles=sub_acc,
        freqs=freqs,
        src_name=src,
        pol_type=pol_type,
        channel_weights=weight_acc,
        nsub=nsub,
        nchan=nchan,
        nbin=nbin,
    )


def products_total_profile(products: ArchiveProducts) -> np.ndarray:
    return np.asarray(products.stokes_profiles.get("I", np.zeros(products.nbin)), dtype=np.float64)


def profile_snr(profile: np.ndarray) -> float | None:
    """Robust peak S/N: (max - median) / (1.4826 * MAD)."""
    p = np.asarray(profile, dtype=np.float64)
    p = p[np.isfinite(p)]
    if p.size < 4:
        return None
    med = float(np.median(p))
    mad = float(np.median(np.abs(p - med)))
    noise = 1.4826 * mad
    if not np.isfinite(noise) or noise <= 0:
        noise = float(np.std(p))
    if not np.isfinite(noise) or noise <= 0:
        return None
    return float((np.max(p) - med) / noise)


def profile_fwhm_phase(profile: np.ndarray) -> float | None:
    """Approximate FWHM in turns from bins above half the peak (contiguous)."""
    p = np.asarray(profile, dtype=np.float64)
    if p.size < 3 or not np.isfinite(p).any():
        return None
    med = float(np.median(p))
    base = p - med
    peak_idx = int(np.nanargmax(base))
    peak = float(base[peak_idx])
    if peak <= 0:
        return None
    half = 0.5 * peak
    lo = peak_idx
    while lo > 0 and base[lo - 1] > half:
        lo -= 1
    hi = peak_idx
    while hi < p.size - 1 and base[hi + 1] > half:
        hi += 1
    left = (float(lo) - (base[lo] - half) / max(base[lo] - base[lo - 1], 1e-30)
            if lo > 0 else 0.0)
    right = (float(hi) + (base[hi] - half) / max(base[hi] - base[hi + 1], 1e-30)
             if hi < p.size - 1 else float(p.size - 1))
    return max(0.0, (right - left) / p.size)


def mad_sigma(x: np.ndarray) -> float:
    x = np.asarray(x, dtype=np.float64)
    x = x[np.isfinite(x)]
    if x.size == 0:
        return 0.0
    med = float(np.median(x))
    return float(1.4826 * np.median(np.abs(x - med)))
