"""Plot builders for RFI masks, timing residuals and pulsar profiles.

All plotting goes through matplotlib's headless Agg backend (never PGPLOT).
The multi-subband profile / phase-frequency rendering follows the reference
scripts in ``pf3/scripts`` (``plot_ar_sub.py``, ``plot_sub_test.py`` and
``plot_all.ipynb``): every subband panel stacks the summed pulse profile on
top of an ``afmhot`` phase-frequency image, either as a grid in one figure
or as one figure per subband, and can be written as PNG or PDF.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .style import new_axes  # noqa: F401  (importing style selects the Agg backend)
import matplotlib  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

#: Rolling-median width (channels) used by :func:`freq_z` to estimate the
#: smooth passband (matches the pf3 RFI plotting script).
FREQ_WINDOW = 15

#: Columns in the combined multi-subband figure grid.
GRID_COLUMNS = 7


def plot_channel_mask(bad: list[int], nchan: int, png: Path, *, title: str = "RFI mask") -> None:
    """Render flagged channels as a one-row boolean strip."""
    mask = [1 if i in set(bad) else 0 for i in range(nchan)]
    fig, ax = new_axes(figsize=(8.0, 1.8))
    ax.imshow([mask], aspect="auto", cmap="Reds", interpolation="nearest",
              extent=(0, nchan, 0, 1))
    ax.set_yticks([])
    ax.set_xlabel("channel")
    ax.set_title(f"{title} — {len(bad)}/{nchan} channels flagged")
    fig.tight_layout()
    fig.savefig(png)
    fig.canvas.manager  # noqa: B018  (keep figure alive until saved)
    import matplotlib.pyplot as plt

    plt.close(fig)


def plot_residuals(series: dict, png: Path, *, title: str = "Timing residuals") -> None:
    """Postfit/prefit residual scatter: res_us vs MJD with error bars."""
    mjd = list(series["mjd"])
    res = list(series["res_us"])
    err = list(series.get("err_us") or [0.0] * len(mjd))
    freq = list(series.get("freq_mhz") or [])

    fig, ax = new_axes(figsize=(8.5, 4.5))
    if freq and len(set(round(f) for f in freq)) > 1:
        # Colour by frequency band when there is more than one band.
        sc = ax.scatter(mjd, res, c=freq, s=12, cmap="viridis")
        cbar = fig.colorbar(sc, ax=ax)
        cbar.set_label("MHz")
    else:
        ax.errorbar(mjd, res, yerr=err, fmt=".", ms=5, elinewidth=0.6, color="#1f77b4")
    ax.axhline(0.0, color="k", lw=0.6)
    ax.invert_yaxis()  # convention: earlier arrival (more negative) plotted up
    ax.set_xlabel("MJD")
    ax.set_ylabel("residual (us)")
    ax.set_title(title)
    fig.tight_layout()
    fig.savefig(png)
    import matplotlib.pyplot as plt

    plt.close(fig)


# ---------------------------------------------------------------------------
# Pulsar profile / multi-subband phase-frequency plots (pf3 plotting port)
# ---------------------------------------------------------------------------


@dataclass
class SubbandPanel:
    """One subband phase-frequency diagram + profile strip.

    ``data`` has shape ``(nbin, nchan)`` (calibrated, polarization-summed,
    time-summed, baseline-removed); ``freqs`` holds each channel's centre
    frequency in MHz.
    """

    data: np.ndarray
    freqs: np.ndarray
    src_name: str = ""
    label: str = ""
    weights: np.ndarray | None = None


def natural_key(text: str) -> list[tuple[int, object]]:
    """Natural sort key: numeric chunks compare as numbers (4532 < 10000)."""
    return [
        (0, int(tok)) if tok.isdigit() else (1, tok.lower())
        for tok in re.split(r"(\d+)", str(text))
        if tok
    ]


def remove_baseline(data_2d: np.ndarray, sigma: float = 2.5, niter: int = 3) -> np.ndarray:
    """Remove the off-pulse baseline from each frequency channel.

    Iteratively sigma-clips to find the off-pulse bins and subtracts their
    mean per channel (ported from ``pf3.ar.remove_baseline`` / psrchive's
    ``RemoveBaseline::Each``)."""
    result = np.array(data_2d, dtype=np.float64)
    _remove_baseline_inplace(result, sigma=sigma, niter=niter)
    return result


def _remove_baseline_inplace(data_2d: np.ndarray, sigma: float = 2.5, niter: int = 3) -> None:
    nbin, nchan = data_2d.shape
    mask = np.ones((nbin, nchan), dtype=bool)
    active = np.ones(nchan, dtype=bool)
    for _ in range(niter):
        count = mask.sum(axis=0)
        active &= count >= nbin * 0.1
        if not active.any():
            break
        safe = np.where(active, count, 1)
        mu = np.where(mask, data_2d, 0.0).sum(axis=0) / safe
        dev = data_2d - mu
        var = np.where(mask, dev * dev, 0.0).sum(axis=0) / safe
        with np.errstate(invalid="ignore"):
            new_mask = np.abs(dev) < sigma * np.sqrt(var)
        mask = np.where(active[np.newaxis, :], new_mask, mask)

    count = mask.sum(axis=0)
    ok = count > nbin * 0.1
    safe = np.where(ok, count, 1)
    offset = np.where(mask, data_2d, 0.0).sum(axis=0) / safe
    data_2d -= np.where(ok, offset, 0.0)


def load_profile_archive(
    path: str | Path,
    *,
    baseline: bool = True,
    subint_chunk: int = 2,
) -> SubbandPanel:
    """Load a PSRFITS archive as one phase-frequency diagram.

    Applies the same pipeline as ``pf3/scripts/plot_ar_sub.py``: calibrate
    (``DATA * DAT_SCL + DAT_OFFS``), weight by ``DAT_WTS``, sum
    polarizations and all sub-integrations, then (unless ``baseline`` is
    False) remove the per-channel off-pulse baseline once on the scrunched
    diagram.  The archive must be PSRFITS (also what Nanshan's folded ``.ar``
    files are); non-FITS Timer archives are converted to PSRFITS by the
    caller before loading.
    """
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
        if nsub < 1:
            raise ValueError(f"{path} has no sub-integrations")
        if raw.ndim == 4:
            shape_tail = tuple(int(x) for x in raw.shape[1:])
            npol = int(header.get("NPOL") or shape_tail[0])
            nchan = int(header.get("NCHAN") or shape_tail[1])
            nbin = int(header.get("NBIN") or shape_tail[2])
        else:
            npol = int(header.get("NPOL") or 1)
            nchan = int(header.get("NCHAN") or 0)
            nbin = int(header.get("NBIN") or 0)
            if not (nchan and nbin):
                raise ValueError(
                    f"{path}: cannot determine archive dimensions (NPOL/NCHAN/NBIN)")
        if nchan < 1 or nbin < 1 or npol < 1:
            raise ValueError(f"{path}: invalid archive dimensions npol={npol}, "
                             f"nchan={nchan}, nbin={nbin}")
        if np.prod(raw.shape[1:]) not in (0, npol * nchan * nbin):
            if raw.size != nsub * npol * nchan * nbin:
                raise ValueError(
                    f"{path}: DATA size {raw.shape} does not match "
                    f"NSUB={nsub}, NPOL={npol}, NCHAN={nchan}, NBIN={nbin}")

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
                raise ValueError(f"{path}: DAT_WTS size {wraw.shape} does not match dimensions")
        else:
            wts = np.ones((nsub, nchan), dtype=np.float32)

        total = np.zeros((nchan, nbin), dtype=np.float64)
        weight_acc = np.zeros(nchan, dtype=np.float64)
        for start in range(0, nsub, max(1, int(subint_chunk))):
            end = min(nsub, start + max(1, int(subint_chunk)))
            block = np.asarray(raw[start:end], dtype=np.float32)
            if block.ndim != 4:
                block = block.reshape(end - start, npol, nchan, nbin)
            block *= scl[start:end, :, :, None]
            block += offs[start:end, :, :, None]
            block = block.sum(axis=1) * wts[start:end, :, None]
            total += block.sum(axis=0, dtype=np.float64)
            weight_acc += wts[start:end].sum(axis=0, dtype=np.float64)

        if "DAT_FREQ" in names:
            freqs = np.asarray(table["DAT_FREQ"][0], dtype=np.float64).reshape(-1)
        else:
            freqs = np.arange(nchan, dtype=np.float64)
        primary = hdul[0].header
        src = primary.get("SRC_NAME") or primary.get("OBJECT") or "UNKNOWN"

    data_2d = total.T  # (nbin, nchan)
    if baseline:
        data_2d = remove_baseline(data_2d)
    return SubbandPanel(data=data_2d, freqs=freqs, src_name=str(src).strip(),
                        weights=weight_acc)


def robust_z(data: np.ndarray) -> np.ndarray:
    """Per-channel robust z-scores ``(d - median_ch) / MAD_ch`` along phase.

    Highlights vertical (phase-localised) RFI.  Channels with zero MAD
    become 0 instead of NaN so they still render."""
    med = np.nanmedian(data, axis=0)
    mad = np.nanmedian(np.abs(data - med), axis=0)
    safe = np.where(mad > 0, mad, np.nan)
    with np.errstate(invalid="ignore"):
        z = (data - med) / safe
    return np.nan_to_num(z, nan=0.0, posinf=0.0, neginf=0.0)


def _rolling_median_channels(data: np.ndarray, width: int) -> np.ndarray:
    """Rolling median along the channel axis (no scipy dependency)."""
    width = max(1, int(width))
    if width <= 1:
        return np.array(data, copy=True)
    pad_left = width // 2
    pad_right = width - 1 - pad_left
    padded = np.pad(data, ((0, 0), (pad_left, pad_right)), mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, width, axis=1)
    return np.nanmedian(windows, axis=-1)


def freq_z(data: np.ndarray, width: int = FREQ_WINDOW) -> np.ndarray:
    """Spectral-direction robust z-scores for horizontal (narrowband) RFI.

    Ported from ``pf3/scripts/plot_ar_sub.py``: estimate the smooth
    passband per phase bin with a rolling median across channels, take the
    residual about each channel's phase-direction median, and scale by a
    single common noise level (median of per-channel MADs)."""
    smooth = _rolling_median_channels(data, width)
    resid = data - smooth
    centre = np.nanmedian(resid, axis=0, keepdims=True)
    per_chan = np.nanmedian(np.abs(resid - centre), axis=0)
    valid = per_chan[np.isfinite(per_chan) & (per_chan > 0)]
    noise = float(np.median(valid)) if valid.size else 1.0
    with np.errstate(invalid="ignore"):
        z = resid / noise
    return np.nan_to_num(z, nan=0.0, posinf=0.0, neginf=0.0)


def normalize_band(data: np.ndarray, norm: str = "raw") -> np.ndarray:
    """Select displayed values for the phase-frequency image.

    ``raw`` / ``percentile`` keep the calibrated intensities (percentile only
    changes colour limits); ``robust-z`` and ``freq-z`` apply the SNR-style
    scalings above."""
    if norm == "robust-z":
        return robust_z(data)
    if norm == "freq-z":
        return freq_z(data)
    if norm in ("raw", "percentile"):
        return np.asarray(data, dtype=np.float64)
    raise ValueError(
        f"plot_norm must be one of raw, percentile, robust-z, freq-z; got {norm!r}")


def _color_limits(shown: np.ndarray, norm: str) -> tuple[float | None, float | None]:
    if norm == "raw":
        return None, None
    finite = shown[np.isfinite(shown)]
    if finite.size == 0:
        return None, None
    vmin, vmax = np.percentile(finite, (1.0, 99.9))
    if not (np.isfinite(vmin) and np.isfinite(vmax)) or vmax <= vmin:
        return None, None
    return float(vmin), float(vmax)


def panel_center_freq(panel: SubbandPanel) -> float | None:
    freqs = np.asarray(panel.freqs, dtype=np.float64)
    finite = freqs[np.isfinite(freqs)]
    if finite.size == 0:
        return None
    return float(np.mean(finite))


def _panel_label(panel: SubbandPanel) -> str:
    if panel.label:
        return panel.label
    centre = panel_center_freq(panel)
    return f"{centre:.0f} MHz" if centre is not None else "frequency unknown"


def split_panel_subbands(panel: SubbandPanel, n_subbands: int) -> list[SubbandPanel]:
    """Split one archive's frequency channels into equal subband groups."""
    n = int(n_subbands)
    if n <= 1:
        return [panel]
    nchan = panel.data.shape[1]
    if n > nchan:
        raise ValueError(f"plot_n_subbands={n} exceeds channel count nchan={nchan}")
    out: list[SubbandPanel] = []
    for idx in np.array_split(np.arange(nchan), n):
        if idx.size == 0:
            continue
        freqs = np.asarray(panel.freqs, dtype=np.float64)[idx]
        weights = (panel.weights[idx]
                   if panel.weights is not None and len(panel.weights) == nchan
                   else None)
        sub = SubbandPanel(data=panel.data[:, idx], freqs=freqs,
                           src_name=panel.src_name, weights=weights)
        sub.label = _panel_label(sub)
        out.append(sub)
    return out


def _ordered_image(panel: SubbandPanel, norm: str):
    """Return display values ordered by increasing frequency.

    Returns (shown, ylo, yhi, weights_ordered, freqs_ordered)."""
    shown = normalize_band(panel.data, norm)
    freqs = np.asarray(panel.freqs, dtype=np.float64)
    nbin, nchan = shown.shape
    order = np.arange(nchan)
    if freqs.size == nchan and nchan > 1 and np.all(np.isfinite(freqs)):
        order = np.argsort(freqs, kind="stable")
        fd = freqs[order]
        diffs = np.diff(fd)
        step = float(np.median(np.abs(diffs))) if diffs.size else 1.0
        if not np.isfinite(step) or step <= 0:
            step = 1.0
        ylo, yhi = float(fd[0] - 0.5 * step), float(fd[-1] + 0.5 * step)
        f_ord = fd
    else:
        ylo, yhi = 0.0, float(nchan)
        f_ord = np.arange(nchan, dtype=np.float64) + 0.5
    w_ord = None
    if panel.weights is not None and len(panel.weights) == nchan:
        w_ord = np.asarray(panel.weights, dtype=np.float64)[order]
    return shown[:, order], ylo, yhi, w_ord, f_ord


def _profile_snr_fwhm(panel: SubbandPanel, off_phase_range=None):
    from .archive_io import profile_fwhm_phase, profile_snr

    prof = np.nansum(panel.data, axis=1)
    if off_phase_range is not None and prof.size:
        lo, hi = float(off_phase_range[0]), float(off_phase_range[1])
        start = max(0, int(math.floor(lo * prof.size)))
        stop = min(prof.size, int(math.ceil(hi * prof.size)))
        off = prof[start:stop]
        off = off[np.isfinite(off)]
        if off.size >= 2:
            med = float(np.median(off))
            sigma = float(1.4826 * np.median(np.abs(off - med)))
            if not np.isfinite(sigma) or sigma <= 0:
                sigma = float(np.std(off))
            peak = float(np.nanmax(prof) - med)
            hf = profile_fwhm_phase(prof)
            return (peak / sigma if sigma > 0 else None), hf
    return profile_snr(prof), profile_fwhm_phase(prof)


def _draw_panel(ax_prof, ax_img, panel: SubbandPanel, norm: str, *, labeled: bool,
                label_fontsize: float, shared_limits=None, colorbar: bool = False,
                overlay_weights: bool = False, phase_range=None,
                standard_profile: np.ndarray | None = None,
                annotate: bool = True, off_phase_range=None) -> None:
    shown_full, ylo, yhi, weights, freqs = _ordered_image(panel, norm)
    full_nbin, nchan = shown_full.shape
    start, stop = 0, full_nbin
    if phase_range is not None:
        lo, hi = float(phase_range[0]), float(phase_range[1])
        start = max(0, int(math.floor(lo * full_nbin)))
        stop = min(full_nbin, int(math.ceil(hi * full_nbin)))
        if stop <= start:
            raise ValueError(f"plot_phase_range {phase_range} selects no phase bins")
    x_lo, x_hi = start / max(full_nbin, 1), stop / max(full_nbin, 1)
    shown = shown_full[start:stop, :]

    if shared_limits is not None:
        vmin, vmax = shared_limits
    else:
        vmin, vmax = _color_limits(shown_full, norm)

    profile_full = np.nansum(shown_full, axis=1)
    profile = profile_full[start:stop]
    x = (np.arange(start, stop, dtype=np.float64) + 0.5) / max(full_nbin, 1)

    if standard_profile is not None:
        std = np.asarray(standard_profile, dtype=np.float64)
        if std.size != full_nbin:
            raise ValueError(
                f"standard profile nbin {std.size} does not match archive nbin {full_nbin}")
        std = std - float(np.nanmedian(std))
        std = std / float(np.nanmax(std)) if np.nanmax(std) > 0 else std
        prof_peak = float(np.nanmax(profile_full)) if np.isfinite(profile_full).any() else 0.0
        if prof_peak > 0:
            profile = profile / prof_peak
        ax_prof.plot(x, std[start:stop], color="#d62728", lw=0.8, ls="--",
                     label="standard")

    ax_prof.plot(x, profile, linewidth=0.8, color="black",
                 label="profile" if labeled else None)
    ax_prof.set_xlim(x_lo, x_hi)
    im = ax_img.imshow(shown.T, aspect="auto", cmap=matplotlib.colormaps["afmhot"],
                       origin="lower", extent=(x_lo, x_hi, ylo, yhi),
                       vmin=vmin, vmax=vmax)
    ax_img.set_xlim(x_lo, x_hi)
    ax_prof.grid(False)
    ax_img.grid(False)

    if labeled:
        ax_img.set_xlabel("Phase")
        ax_img.set_ylabel("Frequency (MHz)")
        if phase_range is None:
            ax_img.set_xticks([0.0, 0.25, 0.5, 0.75, 1.0])
            ax_img.set_xticklabels(["0", "0.25", "0.5", "0.75", "1"])
        ax_prof.set_ylabel("Normalized intensity" if standard_profile is not None
                           else "Intensity")
        ax_prof.tick_params(axis="x", bottom=False, labelbottom=False)
        ax_prof.tick_params(labelsize=8)
        ax_img.tick_params(labelsize=8)
        try:
            ax_prof.ticklabel_format(axis="y", style="sci", scilimits=(0, 0))
        except Exception:  # noqa: BLE001 - scalar formatter may not support it
            pass
    else:
        for ax in (ax_prof, ax_img):
            ax.tick_params(bottom=False, top=False, left=False, right=False,
                           labelbottom=False, labelleft=False)
            ax.axes.xaxis.set_visible(False)
            ax.axes.yaxis.set_visible(False)

    if overlay_weights and weights is not None and weights.size == nchan and nchan > 0:
        w = np.asarray(weights, dtype=np.float64)
        w = np.where(np.isfinite(w), w, 0.0)
        wmax = float(np.max(w)) if w.size else 0.0
        if wmax > 0:
            w_norm = w / wmax
            try:
                ax_w = ax_img.inset_axes([0.92, 0.0, 0.06, 1.0])
                ax_w.set_facecolor("none")
                y_norm = (np.arange(nchan, dtype=np.float64) + 0.5) / nchan
                ax_w.plot(w_norm, y_norm, color="#00e5ff", lw=0.6)
                ax_w.set_xlim(0.0, 1.0)
                ax_w.set_ylim(0.0, 1.0)
                ax_w.set_xticks([])
                ax_w.set_yticks([])
                for spine in ax_w.spines.values():
                    spine.set_visible(False)
                ax_w.patch.set_alpha(0.0)
            except Exception:  # noqa: BLE001 - inset axes is decorative
                pass

    snr = fwhm = None
    if annotate or off_phase_range is not None:
        try:
            snr, fwhm = _profile_snr_fwhm(panel, off_phase_range)
        except Exception:  # noqa: BLE001 - annotation is optional
            snr = fwhm = None
    label = _panel_label(panel)
    if annotate and snr is not None:
        label += f"  S/N={snr:.1f}"

    # Place the frequency label in the top corner away from the pulse peak so
    # it never covers the profile maximum (e.g. a peak near phase 0.1).
    disp_prof = profile
    npts = max(1, disp_prof.size)
    edge = max(1, int(0.25 * npts))
    left_max = float(np.nanmax(disp_prof[:edge])) if np.isfinite(disp_prof[:edge]).any() else -np.inf
    right_max = float(np.nanmax(disp_prof[-edge:])) if np.isfinite(disp_prof[-edge:]).any() else -np.inf
    if left_max <= right_max:
        label_x, label_ha = 0.02, "left"
    else:
        label_x, label_ha = 0.98, "right"
    ax_prof.text(label_x, 0.90, label, transform=ax_prof.transAxes,
                 ha=label_ha, va="top", fontsize=label_fontsize, fontweight="bold")
    if labeled and panel.src_name and panel.src_name != "UNKNOWN":
        ax_prof.text(label_x, 0.68, panel.src_name, transform=ax_prof.transAxes,
                     ha=label_ha, va="top", fontsize=max(8.0, label_fontsize - 3))
    if labeled and annotate and fwhm is not None:
        ax_prof.text(0.98, 0.04, f"FWHM = {fwhm:.3f} turns",
                     transform=ax_prof.transAxes, ha="right", va="bottom", fontsize=8,
                     bbox=dict(facecolor="white", edgecolor="none", alpha=0.65, pad=1.0))
    if labeled and standard_profile is not None:
        ax_prof.legend(loc="upper center", ncol=2, fontsize=7, frameon=False,
                       bbox_to_anchor=(0.5, 0.98))
    return im


def _render_combined(panels: list[SubbandPanel], out_path: Path, *, norm: str,
                     shared_limits=None, colorbar: bool = False,
                     overlay_weights: bool = False, phase_range=None,
                     standard_profile=None, annotate: bool = True,
                     off_phase_range=None, dpi: int = 150) -> None:
    n = len(panels)
    ncols = min(GRID_COLUMNS, n)
    nrows = int(math.ceil(n / ncols))
    fig = plt.figure(figsize=(3.4 * ncols, 3.0 * nrows))
    try:
        total_w = 0.98
        total_h = 0.96
        left_margin = 0.012
        bottom_margin = 0.02
        cell_w = total_w / ncols
        cell_h = total_h / nrows
        pad_x = cell_w * 0.06
        pad_y = cell_h * 0.04
        profile_frac = 0.23
        inner_gap = cell_h * 0.03
        for i, panel in enumerate(panels):
            row = i // ncols
            col = i % ncols
            cell_left = left_margin + col * cell_w
            cell_bottom = bottom_margin + (nrows - 1 - row) * cell_h
            ax_left = cell_left + pad_x
            ax_w = cell_w - 2 * pad_x
            usable_h = cell_h - 2 * pad_y - inner_gap
            prof_h = usable_h * profile_frac
            img_h = usable_h - prof_h
            prof_bottom = cell_bottom + pad_y + img_h + inner_gap
            img_bottom = cell_bottom + pad_y
            if colorbar:
                cbar_w = ax_w * 0.05
                cbar_gap = ax_w * 0.025
                main_w = ax_w - cbar_w - cbar_gap
            else:
                cbar_w = cbar_gap = 0.0
                main_w = ax_w
            ax_prof = fig.add_axes([ax_left, prof_bottom, main_w, prof_h])
            ax_img = fig.add_axes([ax_left, img_bottom, main_w, img_h])
            im = _draw_panel(ax_prof, ax_img, panel, norm, labeled=False,
                             label_fontsize=11, shared_limits=shared_limits,
                             colorbar=False, overlay_weights=overlay_weights,
                             phase_range=phase_range, standard_profile=standard_profile,
                             annotate=annotate, off_phase_range=off_phase_range)
            if colorbar and im is not None:
                try:
                    cax = fig.add_axes([ax_left + main_w + cbar_gap, img_bottom,
                                        cbar_w, img_h])
                    cb = fig.colorbar(im, cax=cax)
                    cb.ax.tick_params(labelsize=6, length=2, pad=1)
                except Exception:  # noqa: BLE001
                    pass
        fig.savefig(str(out_path), dpi=dpi, bbox_inches="tight", pad_inches=0.05)
    finally:
        plt.close(fig)


def _render_single(panel: SubbandPanel, out_path: Path, *, norm: str,
                   shared_limits=None, colorbar: bool = False,
                   overlay_weights: bool = False, phase_range=None,
                   standard_profile=None, annotate: bool = True,
                   off_phase_range=None, dpi: int = 150) -> None:
    fig = plt.figure(figsize=(7.5, 7.0))
    try:
        left = 0.12
        right = 0.90 if colorbar else 0.97
        bottom, top = 0.10, 0.95
        gap = 0.03
        total_h = top - bottom - gap
        prof_h = total_h * 0.22
        img_h = total_h - prof_h
        ax_img = fig.add_axes([left, bottom, right - left, img_h])
        ax_prof = fig.add_axes([left, bottom + img_h + gap, right - left, prof_h])
        im = _draw_panel(ax_prof, ax_img, panel, norm, labeled=True, label_fontsize=14,
                         shared_limits=shared_limits, colorbar=False,
                         overlay_weights=overlay_weights, phase_range=phase_range,
                         standard_profile=standard_profile, annotate=annotate,
                         off_phase_range=off_phase_range)
        if colorbar and im is not None:
            try:
                cax = fig.add_axes([right + 0.015, bottom, 0.025, img_h])
                cb = fig.colorbar(im, cax=cax)
                cb.ax.tick_params(labelsize=8)
            except Exception:  # noqa: BLE001
                pass
        fig.savefig(str(out_path), dpi=dpi, bbox_inches="tight", pad_inches=0.05)
    finally:
        plt.close(fig)


def plot_subband_profiles(
    panels: list[SubbandPanel],
    out_dir: str | Path,
    *,
    layout: str = "combined",
    fmt: str = "png",
    norm: str = "raw",
    basename: str = "profile",
    shared_scale: bool = False,
    colorbar: bool = False,
    overlay_weights: bool = False,
    phase_range=None,
    off_phase_range=None,
    standard_profile: np.ndarray | None = None,
    annotate: bool = True,
    dpi: int = 150,
) -> list[Path]:
    """Render subband panels as one combined grid or separate figures.

    ``layout`` is ``combined`` (all panels in one figure grid, like
    ``plot_ar_sub.py``) or ``separate`` (one figure per subband, like the
    per-subband loop in ``plot_sub_test.py``).  ``fmt`` is ``png``, ``pdf``
    or ``svg``.  Returns the written file paths in panel order.
    """
    if not panels:
        raise ValueError("no subband panels to plot")
    if layout not in ("combined", "separate"):
        raise ValueError(f"plot_layout must be combined or separate, got {layout!r}")
    fmt = fmt.lower()
    if fmt not in ("png", "pdf", "svg"):
        raise ValueError(f"plot_format must be png, pdf or svg, got {fmt!r}")
    if norm not in ("raw", "percentile", "robust-z", "freq-z"):
        raise ValueError(f"unknown plot_norm: {norm!r}")

    shared_limits = None
    if shared_scale:
        vmins, vmaxs = [], []
        for panel in panels:
            shown = normalize_band(panel.data, norm)
            finite = shown[np.isfinite(shown)]
            if not finite.size:
                continue
            if norm == "raw":
                lo, hi = np.percentile(finite, (1.0, 99.9))
            else:
                lo, hi = _color_limits(shown, norm)
            if lo is not None and hi is not None:
                vmins.append(float(lo))
                vmaxs.append(float(hi))
        if vmins:
            shared_limits = (min(vmins), max(vmaxs))

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    base = re.sub(r"[^A-Za-z0-9+._-]+", "_", str(basename)).strip("._-") or "profile"
    paths: list[Path] = []
    common = dict(norm=norm, shared_limits=shared_limits, colorbar=colorbar,
                  overlay_weights=overlay_weights, phase_range=phase_range,
                  standard_profile=standard_profile, annotate=annotate,
                  off_phase_range=off_phase_range, dpi=dpi)
    with plt.rc_context({"axes.grid": False}):
        if layout == "combined":
            path = out / f"{base}_subbands.{fmt}"
            _render_combined(panels, path, **common)
            paths.append(path)
        else:
            for i, panel in enumerate(panels):
                centre = panel_center_freq(panel)
                suffix = f"{centre:.0f}MHz" if centre is not None else f"subband{i:02d}"
                path = out / f"{base}_{i:02d}_{suffix}.{fmt}"
                _render_single(panel, path, **common)
                paths.append(path)
    return paths


def _total_profile(panel: SubbandPanel, *, normalize: bool) -> tuple[np.ndarray, int]:
    """Channel-summed pulse profile with baseline centered; optionally peak
    normalised to 1 so before/after scales are directly comparable."""
    profile = np.nansum(panel.data, axis=1).astype(np.float64)
    if profile.size:
        med = float(np.nanmedian(profile))
        if np.isfinite(med):
            profile = profile - med
    if normalize:
        finite = profile[np.isfinite(profile)]
        if finite.size:
            peak = float(np.max(finite))
            if peak > 0:
                profile = profile / peak
            else:
                amin = float(np.min(finite))
                if amin < 0:
                    profile = profile / abs(amin)
    return profile, int(profile.size)


def plot_rfi_comparison(
    before: SubbandPanel,
    after: SubbandPanel,
    out_path: str | Path,
    *,
    normalize: bool = True,
    title: str | None = None,
) -> None:
    """Plot a before/after RFI-cleaning profile comparison.

    Both profiles are sum over frequency channels and baseline-centred;
    with ``normalize=True`` (default) each is scaled to peak 1 so the
    cleaning effect on shape and noise is visible regardless of archive
    weighting. Format follows the output suffix (PNG or PDF)."""
    prof_before, nbin_before = _total_profile(before, normalize=normalize)
    prof_after, nbin_after = _total_profile(after, normalize=normalize)
    if nbin_after != nbin_before:
        raise ValueError(
            f"cannot compare profiles with different nbin ({nbin_before} vs {nbin_after})")
    nbin = nbin_before
    phase = (np.arange(nbin, dtype=np.float64) + 0.5) / max(nbin, 1)

    if title is None:
        src = after.src_name or before.src_name
        title = "RFI cleaning: before vs after"
        if src and src != "UNKNOWN":
            title += f" — {src}"
    fig, ax = new_axes(figsize=(8.5, 4.5))
    try:
        ax.plot(phase, prof_before, color="#1f77b4", linestyle="--", linewidth=1.0,
                label="Before RFI cleaning")
        ax.plot(phase, prof_after, color="#d62728", linewidth=1.2,
                label="After RFI cleaning")
        ax.axhline(0.0, color="k", linewidth=0.5, alpha=0.5)
        ax.set_xlim(0.0, 1.0)
        ax.set_xticks([0.0, 0.25, 0.5, 0.75, 1.0])
        ax.set_xticklabels(["0", "0.25", "0.5", "0.75", "1"])
        ax.set_xlabel("Phase")
        ax.set_ylabel("Normalized intensity" if normalize else "Intensity")
        ax.set_title(title)
        ax.legend(loc="best")
        fig.tight_layout()
        fig.savefig(str(out_path), dpi=150)
    finally:
        plt.close(fig)
