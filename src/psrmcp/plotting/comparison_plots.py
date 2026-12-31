"""Profile and phase-frequency comparison plots."""

from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np

from . import style as _style  # noqa: F401
import matplotlib.pyplot as plt  # noqa: E402

from .profile_plots import SubbandPanel  # noqa: E402


def _phase_x(nbin: int) -> np.ndarray:
    return (np.arange(nbin, dtype=np.float64) + 0.5) / max(nbin, 1)


def _phase_ticks(ax) -> None:
    ax.set_xlim(0.0, 1.0)
    ax.set_xticks([0.0, 0.25, 0.5, 0.75, 1.0])
    ax.set_xticklabels(["0", "0.25", "0.5", "0.75", "1"])


def _warnings_ctx():
    import contextlib
    cm = contextlib.nullcontext()
    return _IgnoreUserWarning()


class _IgnoreUserWarning:
    def __enter__(self):
        self._c = warnings.catch_warnings()
        self._c.__enter__()
        warnings.simplefilter('ignore', UserWarning)
        return self

    def __exit__(self, *exc):
        return self._c.__exit__(*exc)


def _save(fig, out_path: str | Path) -> None:
    with _warnings_ctx():
        fig.tight_layout()
    fig.savefig(str(out_path), dpi=150)
    plt.close(fig)


def _panel_profile(panel: SubbandPanel, *, normalize: bool = True) -> np.ndarray:
    prof = np.nansum(panel.data, axis=1).astype(np.float64)
    if prof.size:
        med = float(np.nanmedian(prof))
        if np.isfinite(med):
            prof = prof - med
    if normalize and prof.size:
        peak = float(np.nanmax(prof)) if np.isfinite(prof).any() else 0.0
        if peak > 0:
            prof = prof / peak
    return prof


def plot_profile_compare(
    panel_a: SubbandPanel,
    panel_b: SubbandPanel,
    out_path: str | Path,
    *,
    label_a: str = "Archive A",
    label_b: str = "Archive B",
    title: str | None = None,
    normalize: bool = True,
    difference: bool = True,
    subtitle: str | None = None,
    top: str = "a",
) -> None:
    """Overlay two pulse profiles and optionally show their difference.

    `top` ("a" or "b") picks the visual focus: that profile is drawn last
    as the solid line so it stays readable when the other profile is
    noise dominated (e.g. an uncleaned comparison archive full of RFI
    drawn behind a cleaned archive). The other profile is drawn behind
    as a dashed line.
    """
    if top not in ("a", "b"):
        raise ValueError(f"top must be 'a' or 'b', got {top!r}")
    prof_a = _panel_profile(panel_a, normalize=normalize)
    prof_b = _panel_profile(panel_b, normalize=normalize)
    if prof_a.size != prof_b.size:
        raise ValueError(f"profile nbin mismatch ({prof_a.size} vs {prof_b.size})")
    phase = _phase_x(prof_a.size)
    if difference:
        fig = plt.figure(figsize=(9.0, 6.5))
        gs = fig.add_gridspec(2, 1, height_ratios=[2.5, 1.3], hspace=0.12)
        ax = fig.add_subplot(gs[0])
        ax_d = fig.add_subplot(gs[1], sharex=ax)
    else:
        fig, ax = plt.subplots(figsize=(8.5, 4.8))
        ax_d = None
    # Draw the focus profile last (higher zorder) so it cannot be hidden
    # by a noise-dominated reference profile; keep each panel's colour
    # fixed so the legend still maps unambiguously to A (blue) / B (red).
    if top == "a":
        ax.plot(phase, prof_b, color="#d62728", ls="--", lw=1.1,
                label=label_b, zorder=2)
        ax.plot(phase, prof_a, color="#1f77b4", ls="-", lw=1.4,
                label=label_a, zorder=3)
    else:
        ax.plot(phase, prof_a, color="#1f77b4", ls="--", lw=1.1,
                label=label_a, zorder=2)
        ax.plot(phase, prof_b, color="#d62728", ls="-", lw=1.4,
                label=label_b, zorder=3)
    ax.axhline(0.0, color="k", lw=0.4, alpha=0.5)
    ax.set_ylabel("Normalized intensity" if normalize else "Intensity")
    ax.legend(loc="best", fontsize=8)
    ax.tick_params(axis="x", labelbottom=not difference)
    ax.set_title((title or "Profile comparison")
                 + (f" — {subtitle}" if subtitle else ""))
    if ax_d is not None:
        ax_d.plot(phase, prof_b - prof_a, color="#444444", lw=0.9)
        ax_d.axhline(0.0, color="k", lw=0.5)
        ax_d.set_xlabel("Phase")
        ax_d.set_ylabel("B - A")
    else:
        ax.set_xlabel("Phase")
    _phase_ticks(ax)
    _save(fig, out_path)


def plot_phase_frequency_diff(
    panel_a: SubbandPanel,
    panel_b: SubbandPanel,
    out_path: str | Path,
    *,
    label_a: str = "Archive A",
    label_b: str = "Archive B",
    title: str | None = None,
) -> None:
    """Side-by-side phase-frequency images plus their difference."""
    a = np.asarray(panel_a.data, dtype=np.float64)
    b = np.asarray(panel_b.data, dtype=np.float64)
    if a.shape != b.shape:
        raise ValueError(f"phase-frequency shapes differ: {a.shape} vs {b.shape}")
    finite = np.concatenate([a[np.isfinite(a)].ravel(), b[np.isfinite(b)].ravel()])
    vmin, vmax = (np.percentile(finite, (1.0, 99.0)) if finite.size else (None, None))
    diff = b - a
    dfin = diff[np.isfinite(diff)]
    lim = float(np.percentile(np.abs(dfin), 99.0)) if dfin.size else 1.0
    lim = lim if lim > 0 else 1.0
    fig, axes = plt.subplots(1, 3, figsize=(14.0, 4.8), constrained_layout=True)
    ext = (0.0, 1.0, 0.0, float(a.shape[1]))
    for ax, data, label, cmap, lo, hi in (
        (axes[0], a, label_a, "afmhot", vmin, vmax),
        (axes[1], b, label_b, "afmhot", vmin, vmax),
        (axes[2], diff, "B - A", "RdBu_r", -lim, lim),
    ):
        im = ax.imshow(data.T, aspect="auto", origin="lower", extent=ext,
                       cmap=cmap, vmin=lo, vmax=hi)
        ax.set_title(label)
        _phase_ticks(ax)
        fig.colorbar(im, ax=ax, pad=0.01, shrink=0.9)
    axes[0].set_ylabel("Channel")
    axes[2].set_xlabel("Phase")
    fig.suptitle(title or "Phase-frequency difference")
    fig.savefig(str(out_path), dpi=150)
    plt.close(fig)
