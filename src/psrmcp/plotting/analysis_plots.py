"""PCA, stability, timing-diagnostics and quality-summary plots."""

from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np

from . import style as _style  # noqa: F401
import matplotlib.pyplot as plt  # noqa: E402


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


def _parse_numeric_rows(text: str) -> list[list[float]]:
    rows: list[list[float]] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "!", "%", "//")):
            continue
        toks = s.replace(",", " ").split()
        try:
            vals = [float(t) for t in toks]
        except ValueError:
            continue
        if vals:
            rows.append(vals)
    return rows


def plot_pca(
    evals_text: str | None,
    decomposition_text: str | None,
    out_path: str | Path,
    *,
    title: str = "Profile PCA",
) -> None:
    """Eigenvalue spectrum plus decomposition coefficients (when parseable)."""
    evals = None
    if evals_text:
        rows = _parse_numeric_rows(evals_text)
        if rows:
            if all(len(r) >= 2 for r in rows) and len(rows) > 1:
                vals = [r[-1] for r in rows]
            else:
                vals = [v for r in rows for v in r]
            if vals:
                evals = np.asarray(vals, dtype=np.float64)
    decomp = None
    if decomposition_text:
        rows = _parse_numeric_rows(decomposition_text)
        if rows:
            ncol = min(len(r) for r in rows)
            if ncol >= 1:
                decomp = np.asarray([r[:ncol] for r in rows], dtype=np.float64)

    if evals is None and decomp is None:
        raise ValueError("no numeric PCA tables could be parsed")
    n_panels = int(evals is not None) + int(decomp is not None)
    fig, axes = plt.subplots(1, n_panels, figsize=(6.0 * n_panels, 4.5),
                             squeeze=False)
    idx = 0
    if evals is not None:
        ax = axes[0][idx]
        idx += 1
        x = np.arange(1, evals.size + 1)
        ax.plot(x, evals, "o-", color="#1f77b4", ms=4, lw=1.0)
        ax.set_yscale("log")
        ax.set_xlabel("Component")
        ax.set_ylabel("Eigenvalue")
        ax.set_title("Eigenvalues")
        total = float(np.sum(np.abs(evals)))
        if total > 0:
            ax2 = ax.twinx()
            cum = np.cumsum(np.abs(evals)) / total * 100.0
            ax2.plot(x, cum, "s--", color="#d62728", ms=3, lw=0.9)
            ax2.set_ylabel("Cumulative (%)")
            ax2.set_ylim(0, 105)
    if decomp is not None:
        ax = axes[0][idx]
        if decomp.shape[0] > 1 and decomp.shape[1] > 1:
            im = ax.imshow(decomp, aspect="auto", origin="lower", cmap="RdBu_r")
            fig.colorbar(im, ax=ax, pad=0.015, label="Coefficient")
            ax.set_xlabel("Component")
            ax.set_ylabel("Profile / sub-integration")
        else:
            vals = decomp.ravel()
            ax.plot(np.arange(vals.size), vals, color="#2ca02c", lw=1.0)
            ax.set_xlabel("Index")
            ax.set_ylabel("Coefficient")
        ax.set_title("Decomposition")
    fig.suptitle(title)
    _save(fig, out_path)


def plot_stability(
    profiles: list[np.ndarray],
    out_path: str | Path,
    *,
    title: str = "Profile stability",
) -> None:
    """Running-average profile heatmap plus a per-profile noise metric."""
    if not profiles:
        raise ValueError("no profiles to plot")
    arrays = []
    for p in profiles:
        arr = np.asarray(p, dtype=np.float64)
        if not np.isfinite(arr).any():
            continue
        arr = arr - float(np.nanmedian(arr))
        peak = float(np.nanmax(arr))
        if peak > 0:
            arr = arr / peak
        arrays.append(arr)
    if not arrays:
        raise ValueError("profiles contain no finite values")
    nbin = min(a.size for a in arrays)
    mat = np.vstack([a[:nbin] for a in arrays])
    finite = mat[np.isfinite(mat)]
    vmin, vmax = (np.percentile(finite, (1.0, 99.0)) if finite.size else (None, None))
    rms = [float(1.4826 * np.nanmedian(np.abs(a - np.nanmedian(a)))) for a in arrays]
    fig = plt.figure(figsize=(9.0, 6.8))
    gs = fig.add_gridspec(2, 1, height_ratios=[3.0, 1.3], hspace=0.28)
    ax = fig.add_subplot(gs[0])
    ax2 = fig.add_subplot(gs[1])
    im = ax.imshow(mat, aspect="auto", origin="lower", cmap="afmhot",
                   extent=(0.0, 1.0, -0.5, len(arrays) - 0.5),
                   vmin=vmin, vmax=vmax)
    fig.colorbar(im, ax=ax, pad=0.015, label="Normalized intensity")
    ax.set_xlabel("Phase")
    ax.set_xticks([0.0, 0.25, 0.5, 0.75, 1.0])
    ax.set_xticklabels(["0", "0.25", "0.5", "0.75", "1"])
    ax.set_xlim(0.0, 1.0)
    ax.set_ylabel("Profile index")
    ax.set_title(title)
    x = np.arange(len(arrays))
    ax2.plot(x, rms, "o-", color="#1f77b4", ms=3, lw=0.9)
    ax2.set_xlabel("Profile index")
    ax2.set_ylabel("Robust RMS")
    _save(fig, out_path)


def plot_residual_diagnostics(
    series: dict,
    out_path: str | Path,
    *,
    prefit_series: dict | None = None,
    title: str = "Timing residual diagnostics",
) -> None:
    """Residual vs MJD, residual vs frequency and residual histogram."""
    mjd = np.asarray(series.get("mjd") or [], dtype=np.float64)
    res = np.asarray(series.get("res_us") or [], dtype=np.float64)
    err = np.asarray(series.get("err_us") or [0.0] * mjd.size, dtype=np.float64)
    freq = np.asarray(series.get("freq_mhz") or [], dtype=np.float64)
    if mjd.size == 0:
        raise ValueError("residual series is empty")
    fig = plt.figure(figsize=(11.0, 6.8))
    gs = fig.add_gridspec(2, 2, hspace=0.3, wspace=0.25)
    ax_t = fig.add_subplot(gs[0, :])
    ax_f = fig.add_subplot(gs[1, 0])
    ax_h = fig.add_subplot(gs[1, 1])
    if prefit_series and len(prefit_series.get("mjd") or []) == mjd.size:
        ax_t.errorbar(prefit_series["mjd"], prefit_series["res_us"],
                      yerr=prefit_series.get("err_us") or None, fmt=".",
                      color="#bbbbbb", ms=4, elinewidth=0.5, label="pre-fit")
    ax_t.errorbar(mjd, res, yerr=err if err.size == mjd.size else None, fmt=".",
                  color="#1f77b4", ms=5, elinewidth=0.6, label="post-fit")
    ax_t.axhline(0.0, color="k", lw=0.6)
    ax_t.set_xlabel("MJD")
    ax_t.set_ylabel("Residual (us)")
    ax_t.set_title(title)
    ax_t.legend(loc="best", fontsize=8)
    if freq.size == mjd.size and np.isfinite(freq).any():
        ax_f.errorbar(freq, res, yerr=err if err.size == mjd.size else None,
                      fmt=".", ms=4, elinewidth=0.4, color="#d62728")
        ax_f.axhline(0.0, color="k", lw=0.5)
        ax_f.set_xlabel("Frequency (MHz)")
    else:
        ax_f.text(0.5, 0.5, "no frequency column", transform=ax_f.transAxes,
                  ha="center", va="center")
        ax_f.set_xlabel("Frequency (MHz)")
    ax_f.set_ylabel("Residual (us)")
    finite = res[np.isfinite(res)]
    if finite.size:
        mad_sigma = 1.4826 * np.nanmedian(np.abs(finite - np.nanmedian(finite)))
        if mad_sigma > 0:
            local = finite[np.abs(finite) <= 3.0 * mad_sigma]
        else:
            local = finite
        if local.size < 2:
            local = finite
        ax_h.hist(local, bins=30, color="#2ca02c", alpha=0.7)
    ax_h.axvline(0.0, color="k", lw=0.6)
    ax_h.set_xlabel("Residual (us)")
    ax_h.set_ylabel("Count")
    ax_h.set_title("Residual distribution")
    _save(fig, out_path)


def plot_quality_summary(
    metrics: dict,
    issues,
    out_path: str | Path,
    *,
    title: str | None = None,
) -> None:
    """Compact dashboard of quality_check metrics and issue list."""
    import textwrap

    src = metrics.get("source") or "archive"
    keys = ("snr", "fwhm_bins", "nsubint", "nchan", "npol", "nbin",
            "freq_mhz", "bandwidth_mhz", "dm", "rfi_fraction",
            "rfi_bad_channels", "standard_chi2", "n_toas")
    items: list[tuple[str, str]] = []
    for key in keys:
        if key in metrics and metrics[key] is not None:
            val = metrics[key]
            items.append((key, f"{val:.4g}" if isinstance(val, float) else str(val)))

    sev_colors = {"error": "#d62728", "warning": "#d97706", "info": "#1f77b4"}
    sev_marks = {"error": "✗", "warning": "⚠", "info": "ℹ"}
    counts = {"error": 0, "warning": 0, "info": 0}
    wrapped_issues: list[tuple[str, str, list[str]]] = []
    for issue in issues:
        sev = getattr(issue, "severity", "info")
        counts[sev] = counts.get(sev, 0) + 1
        code = getattr(issue, "code", "")
        msg = getattr(issue, "message", "")
        lines = textwrap.wrap(f"[{code}] {msg}", width=46) or [f"[{code}]"]
        wrapped_issues.append((sev, sev_marks.get(sev, "-"), lines))

    per_col = max(1, (len(items) + 1) // 2)
    metric_rows = per_col
    issue_rows = max(1, sum(len(lines) for _s, _m, lines in wrapped_issues))
    rows = max(metric_rows, issue_rows + 2, 4)
    fig_height = max(2.6, 0.24 * rows + 0.9)
    fig = plt.figure(figsize=(9.6, fig_height))
    gs = fig.add_gridspec(1, 2, width_ratios=[1.25, 1.0], wspace=0.06)
    ax_m = fig.add_subplot(gs[0])
    ax_i = fig.add_subplot(gs[1])
    for ax in (ax_m, ax_i):
        ax.set_xlim(0.0, 1.0)
        ax.set_ylim(0.0, 1.0)
        ax.axis("off")

    ax_m.text(0.0, 1.0, "Metrics", fontsize=10, fontweight="bold", va="top")
    if items:
        for idx, (key, val) in enumerate(items):
            col = idx // per_col
            row = idx % per_col
            x = col * 0.5
            y = 0.91 - row * (0.82 / max(per_col, 1))
            ax_m.text(x, y, key, color="#555555", fontsize=8.5, va="top")
            ax_m.text(x + 0.25, y, val, color="black", fontsize=8.5,
                      fontweight="bold", va="top")
    else:
        ax_m.text(0.5, 0.5, "no metrics", ha="center", va="center",
                  color="#777777", fontsize=9)

    ax_i.text(0.0, 1.0, "Issues", fontsize=10, fontweight="bold", va="top")
    summary = (f"error {counts['error']}   warning {counts['warning']}   "
               f"info {counts['info']}")
    ax_i.text(1.0, 1.0, summary, ha="right", va="top", fontsize=8.5,
              color="#444444")
    if not wrapped_issues:
        ax_i.text(0.5, 0.5, "✓ No issues found", ha="center", va="center",
                  color="#2ca02c", fontsize=11)
    else:
        y = 0.88
        line_step = min(0.11, 0.78 / max(issue_rows, 1))
        for sev, mark, lines in wrapped_issues:
            color = sev_colors.get(sev, "#333333")
            first = True
            for line in lines:
                prefix = f"{mark} " if first else "  "
                ax_i.text(0.0, y, prefix + line, color=color, fontsize=8.0,
                          va="top", ha="left")
                y -= line_step
                first = False
    fig.suptitle(title or f"Quality check: {src}", fontsize=11)
    fig.subplots_adjust(left=0.03, right=0.98, top=0.88, bottom=0.05)
    fig.savefig(str(out_path), dpi=150)
    plt.close(fig)
