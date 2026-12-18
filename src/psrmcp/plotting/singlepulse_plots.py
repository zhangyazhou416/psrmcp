"""Single-pulse stack and dynamic-spectrum plots."""

from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np

from . import style as _style  # noqa: F401
import matplotlib.pyplot as plt  # noqa: E402

from .archive_io import ArchiveProducts  # noqa: E402


def _phase_ticks(ax) -> None:
    ax.set_xlim(0.0, 1.0)
    ax.set_xticks([0.0, 0.25, 0.5, 0.75, 1.0])
    ax.set_xticklabels(["0", "0.25", "0.5", "0.75", "1"])


def _warnings_ctx():
    cm = warnings.catch_warnings()
    class _Ctx:
        def __enter__(self):
            cm.__enter__()
            warnings.simplefilter("ignore", UserWarning)
            return self
        def __exit__(self, *exc):
            return cm.__exit__(*exc)
    return _Ctx()


def _save(fig, out_path: str | Path) -> None:
    with _warnings_ctx():
        fig.tight_layout()
    fig.savefig(str(out_path), dpi=150)
    plt.close(fig)


def plot_pulse_stack(
    products: ArchiveProducts,
    out_path: str | Path,
    *,
    pulses=None,
    max_amplitudes=None,
    title: str | None = None,
) -> None:
    """Sub-integration vs phase pulse stack with detected pulses / max amp."""
    sub = np.asarray(products.subint_profiles, dtype=np.float64)
    if sub.ndim != 2 or sub.size == 0:
        raise ValueError("no sub-integration profiles available")
    nsub, nbin = sub.shape
    finite = sub[np.isfinite(sub)]
    vmin, vmax = (np.percentile(finite, (1.0, 99.5))
                  if finite.size else (None, None))
    fig, ax = plt.subplots(figsize=(9.0, 5.5))
    im = ax.imshow(sub, aspect="auto", origin="lower",
                   extent=(0.0, 1.0, -0.5, nsub - 0.5),
                   cmap="afmhot", vmin=vmin, vmax=vmax)
    fig.colorbar(im, ax=ax, pad=0.015, label="Intensity")
    ax.set_xlabel("Phase")
    ax.set_ylabel("Sub-integration")
    _phase_ticks(ax)
    ax.set_title(title or f"Single-pulse stack: {products.src_name}")

    if pulses:
        rows = []
        for p in pulses:
            def _get(obj, key, default=None):
                return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)
            sub_i, ph, flux = _get(p, "subint"), _get(p, "phase"), _get(p, "flux")
            if sub_i is None or ph is None:
                continue
            ph_val = float(ph)
            if nbin and ph_val > 1.0:
                ph_val = ph_val / float(nbin)
            rows.append((int(sub_i), ph_val, flux))
        if rows:
            sc = ax.scatter([r[1] for r in rows], [r[0] for r in rows],
                            c=[r[2] if r[2] is not None else 1.0 for r in rows],
                            cmap="cool", s=30, edgecolors="white",
                            linewidths=0.5, zorder=5, label="detected pulse")
            ax.legend(loc="upper right", fontsize=8)
            fig.colorbar(sc, ax=ax, pad=0.15, label="Pulse flux")

    if max_amplitudes:
        per_sub: dict[int, list[float]] = {}
        for m in max_amplitudes:
            def _get(obj, key, default=None):
                return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)
            s_i, amp = _get(m, "subint"), _get(m, "max_amplitude")
            if s_i is not None and amp is not None:
                per_sub.setdefault(int(s_i), []).append(float(amp))
        if per_sub:
            xs = sorted(per_sub)
            ys = np.array([float(np.mean(per_sub[x])) for x in xs], dtype=float)
            span = float(np.max(ys) - np.min(ys)) or 1.0
            nx = 0.96 + 0.03 * (ys - np.min(ys)) / span
            ax.scatter(nx, xs, marker="|", s=60, color="cyan", zorder=6)
    _save(fig, out_path)


def plot_dynamic_spectrum(
    table_text: str,
    out_path: str | Path,
    *,
    title: str | None = None,
) -> None:
    """2-D dynamic spectrum (sub-integration vs frequency) from a .ds table."""
    sub_vals: list[int] = []
    chan_vals: list[int] = []
    time_vals: list[float] = []
    freq_vals: list[float] = []
    flux_vals: list[float] = []
    for line in table_text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        tok = s.split()
        if len(tok) < 6:
            continue
        try:
            sub_vals.append(int(tok[0]))
            chan_vals.append(int(tok[1]))
            time_vals.append(float(tok[2]))
            freq_vals.append(float(tok[3]))
            flux_vals.append(float(tok[4]))
        except ValueError:
            continue
    if not flux_vals:
        raise ValueError("no numeric rows in dynamic spectrum table")
    subs = sorted(set(sub_vals))
    chans = sorted(set(chan_vals))
    s_idx = {v: i for i, v in enumerate(subs)}
    c_idx = {v: i for i, v in enumerate(chans)}
    grid = np.full((len(subs), len(chans)), np.nan, dtype=np.float64)
    freq_per_chan = np.full(len(chans), np.nan, dtype=np.float64)
    time_per_sub = np.full(len(subs), np.nan, dtype=np.float64)
    for si, ci, t, f, fl in zip(sub_vals, chan_vals, time_vals, freq_vals, flux_vals):
        row, col = s_idx[si], c_idx[ci]
        grid[row, col] = fl
        if not np.isfinite(freq_per_chan[col]):
            freq_per_chan[col] = f
        if not np.isfinite(time_per_sub[row]):
            time_per_sub[row] = t
    if np.isfinite(freq_per_chan).all():
        order = np.argsort(freq_per_chan)
        grid = grid[:, order]
        freq_per_chan = freq_per_chan[order]
    if np.isfinite(time_per_sub).all():
        order = np.argsort(time_per_sub)
        grid = grid[order, :]
        time_per_sub = time_per_sub[order]
    finite = grid[np.isfinite(grid)]
    vmin, vmax = (np.percentile(finite, (1.0, 99.0)) if finite.size else (None, None))

    fig = plt.figure(figsize=(9.0, 6.5))
    gs = fig.add_gridspec(2, 1, height_ratios=[3.0, 1.3], hspace=0.12)
    ax = fig.add_subplot(gs[0])
    ax_spec = fig.add_subplot(gs[1])
    f_lo = float(np.nanmin(freq_per_chan)) if np.isfinite(freq_per_chan).any() else 0.0
    f_hi = float(np.nanmax(freq_per_chan)) if np.isfinite(freq_per_chan).any() else len(chans)
    if np.isfinite(freq_per_chan).any() and len(chans) > 1:
        step = float(np.median(np.abs(np.diff(np.sort(freq_per_chan))))) or 1.0
        y_extent = (f_lo - 0.5 * step, f_hi + 0.5 * step)
    else:
        y_extent = (f_lo - 0.5, f_hi + 0.5)
    if not np.isfinite(time_per_sub).all():
        extent = (-0.5, len(subs) - 0.5, y_extent[0], y_extent[1])
        xlabel = "Sub-integration"
    else:
        extent = (float(time_per_sub[0]), float(time_per_sub[-1]),
                  y_extent[0], y_extent[1])
        xlabel = "Time"
    im = ax.imshow(grid.T, aspect="auto", origin="lower", extent=extent,
                   cmap="viridis", vmin=vmin, vmax=vmax)
    fig.colorbar(im, ax=ax, pad=0.015, label="Flux")
    ax.set_ylabel("Frequency (MHz)")
    ax.set_xlabel(xlabel)
    ax.set_title(title or "Dynamic spectrum")
    mean_spec = np.nanmean(grid, axis=0)
    if np.isfinite(freq_per_chan).all():
        ax_spec.plot(freq_per_chan, mean_spec, color="black", lw=1.0)
        ax_spec.set_xlabel("Frequency (MHz)")
    else:
        ax_spec.plot(np.arange(len(chans)), mean_spec, color="black", lw=1.0)
        ax_spec.set_xlabel("Channel")
    ax_spec.set_ylabel("Mean flux")
    _save(fig, out_path)


def plot_spa_histograms(
    files: list[tuple[str, str]],
    out_path: str | Path,
    *,
    title: str | None = None,
) -> bool:
    """Best-effort plot of psrspa histogram/scatter text outputs.

    ``files`` is a list of ``(filename, text)``.  Files whose name contains
    ``linvsang``/``scatter`` are drawn as scatter plots; others as histograms
    (first two numeric columns).  Returns False when nothing parseable was
    found."""
    parsed: list[tuple[str, np.ndarray]] = []
    for name, text in files:
        rows = []
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith(("#", "!", "%")):
                continue
            toks = s.split()
            if len(toks) < 2:
                continue
            try:
                rows.append((float(toks[0]), float(toks[1])))
            except ValueError:
                continue
        if rows:
            parsed.append((name, np.asarray(rows, dtype=np.float64)))
    if not parsed:
        return False
    parsed.sort(key=lambda item: item[0])
    if len(parsed) > 12:
        idx = np.linspace(0, len(parsed) - 1, 12).astype(int)
        parsed = [parsed[i] for i in idx]
    n = len(parsed)
    ncols = min(4, n)
    nrows = int(np.ceil(n / ncols))
    fig, axes = plt.subplots(nrows, ncols, figsize=(3.6 * ncols, 2.8 * nrows),
                             squeeze=False)
    for ax in axes.ravel():
        ax.set_visible(False)
    for i, (name, arr) in enumerate(parsed):
        ax = axes[i // ncols][i % ncols]
        ax.set_visible(True)
        low = name.lower()
        if "linvsang" in low or "scatter" in low or "polang" in low:
            ax.scatter(arr[:, 0], arr[:, 1], s=4, alpha=0.6)
            ax.set_xlabel("Linear polarization")
            ax.set_ylabel("PA (deg)")
        else:
            ax.step(arr[:, 0], arr[:, 1], where="mid", lw=0.9)
            ax.set_xlabel("Value")
            ax.set_ylabel("Count")
        ax.set_title(name, fontsize=8)
    fig.suptitle(title or "psrspa histograms / scatter outputs")
    with _warnings_ctx():
        fig.tight_layout()
    fig.savefig(str(out_path), dpi=150)
    plt.close(fig)
    return True
