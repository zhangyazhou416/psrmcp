"""Polarization profile and rotation-measure plots."""

from __future__ import annotations

import math
import warnings
from pathlib import Path

import numpy as np

from . import style as _style  # noqa: F401  (Agg backend)
import matplotlib.pyplot as plt  # noqa: E402

from .archive_io import (  # noqa: E402
    ArchiveProducts,
    mad_sigma,
    products_total_profile,
)


def derotate_stokes(products: ArchiveProducts, rm: float) -> dict[str, np.ndarray]:
    """Derotate each channel's Q/U to infinite frequency for Faraday RM.

    ``psi(lambda) = psi_inf + RM * lambda^2`` so Q+iU is multiplied by
    ``exp(-2 i RM lambda^2)`` per channel before summing."""
    q_ch = np.asarray(products.stokes_channels.get("Q"), dtype=np.float64)
    u_ch = np.asarray(products.stokes_channels.get("U"), dtype=np.float64)
    if q_ch.ndim != 2 or products.freqs.size != q_ch.shape[0]:
        return {"Q": np.nansum(q_ch, axis=0), "U": np.nansum(u_ch, axis=0)}
    lam2 = (299792458.0 / (products.freqs * 1e6)) ** 2
    phi = 2.0 * rm * lam2
    c, s = np.cos(phi)[:, None], np.sin(phi)[:, None]
    q_rot = q_ch * c + u_ch * s
    u_rot = u_ch * c - q_ch * s
    return {"Q": np.nansum(q_rot, axis=0), "U": np.nansum(u_rot, axis=0)}


def polarization_curves(products: ArchiveProducts, *, rm: float | None = None):
    """Return (I, Q, U, V, L, PA_deg, PA_err_deg) integrated profiles."""
    if rm is not None:
        qu = derotate_stokes(products, rm)
        q_prof, u_prof = qu["Q"], qu["U"]
    else:
        q_prof = np.nansum(products.stokes_channels.get("Q"), axis=0)
        u_prof = np.nansum(products.stokes_channels.get("U"), axis=0)
    i_prof = np.asarray(products.stokes_profiles.get("I"), dtype=np.float64)
    v_prof = np.nansum(products.stokes_channels.get("V"), axis=0)
    l_prof = np.hypot(q_prof, u_prof)
    pa = np.degrees(0.5 * np.arctan2(u_prof, q_prof))
    sig_q = mad_sigma(q_prof)
    sig_u = mad_sigma(u_prof)
    with np.errstate(divide="ignore", invalid="ignore"):
        err = np.degrees(0.5 * math.sqrt(sig_q ** 2 + sig_u ** 2)) / l_prof
    err = np.where(np.isfinite(err), err, np.nan)
    return i_prof, q_prof, u_prof, v_prof, l_prof, pa, err


def rvm_curve(phase: np.ndarray, fit: dict) -> np.ndarray | None:
    """Evaluate the RVM PA curve (degrees) for phase values 0..1."""
    alpha = fit.get("alpha_deg")
    if alpha is None:
        return None
    psi0 = float(fit.get("psi0_deg") or 0.0)
    phi0 = float(fit.get("phi0_deg") or 0.0)
    zeta = fit.get("zeta_deg")
    if zeta is None:
        beta = fit.get("beta_deg")
        if beta is None:
            return None
        zeta = float(alpha) + float(beta)
    a = math.radians(float(alpha))
    z = math.radians(float(zeta))
    phi_deg = phase * 360.0
    dphi = np.radians(phi_deg - phi0)
    num = np.sin(a) * np.sin(dphi)
    den = np.cos(a) * np.cos(z) - np.sin(a) * np.sin(z) * np.cos(dphi)
    psi = psi0 + np.degrees(np.arctan2(num, den))
    return ((psi + 90.0) % 180.0) - 90.0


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


def plot_polarization_profile(
    products: ArchiveProducts,
    out_path: str | Path,
    *,
    rm: float | None = None,
    rvm: dict | None = None,
    phase_range: tuple[float, float] | None = None,
    title: str | None = None,
) -> None:
    """Stokes I/Q/U/V/L profiles plus PA swing (and optional RVM fit)."""
    i_p, q_p, u_p, v_p, l_p, pa, err = polarization_curves(products, rm=rm)
    nbin = i_p.size
    phase = _phase_x(nbin)
    base_title = title or f"Polarization profile: {products.src_name}"
    if rvm:
        bits = []
        for key, label in (("alpha_deg", "alpha"), ("beta_deg", "beta"),
                           ("zeta_deg", "zeta"), ("psi0_deg", "psi0"),
                           ("phi0_deg", "phi0")):
            if rvm.get(key) is not None:
                bits.append(f"{label}={rvm[key]:.1f}°")
        if bits:
            base_title += " (" + ", ".join(bits) + ")"

    if rvm:
        fig = plt.figure(figsize=(9.0, 8.0))
        gs = fig.add_gridspec(3, 1, height_ratios=[2.4, 2.0, 1.0], hspace=0.12)
        ax_s = fig.add_subplot(gs[0])
        ax_pa = fig.add_subplot(gs[1], sharex=ax_s)
        ax_r = fig.add_subplot(gs[2], sharex=ax_s)
    else:
        fig = plt.figure(figsize=(9.0, 6.8))
        gs = fig.add_gridspec(2, 1, height_ratios=[2.4, 2.0], hspace=0.12)
        ax_s = fig.add_subplot(gs[0])
        ax_pa = fig.add_subplot(gs[1], sharex=ax_s)
        ax_r = None

    ax_s.plot(phase, i_p, color="black", lw=1.2, label="I")
    ax_s.plot(phase, q_p, color="#d62728", lw=0.9, label="Q")
    ax_s.plot(phase, u_p, color="#2ca02c", lw=0.9, label="U")
    ax_s.plot(phase, v_p, color="#1f77b4", lw=0.9, label="V")
    ax_s.plot(phase, l_p, color="#ff7f0e", lw=1.0, ls="--", label="L")
    ax_s.axhline(0.0, color="k", lw=0.4, alpha=0.5)
    ax_s.set_ylabel("Intensity")
    ax_s.legend(loc="best", ncol=5, fontsize=8, frameon=False)
    ax_s.set_title(base_title)
    ax_s.tick_params(axis="x", labelbottom=False)

    lmax = float(np.nanmax(l_p)) if l_p.size else 0.0
    noise_scale = 0.5 * math.hypot(mad_sigma(q_p), mad_sigma(u_p))
    mask = np.isfinite(pa) & (l_p > max(0.02 * lmax, 3.0 * noise_scale))
    if mask.sum() < 3:
        mask = np.isfinite(pa) & (l_p > 0)
    ax_pa.errorbar(phase[mask], pa[mask], yerr=np.nan_to_num(err[mask], nan=0.0),
                   fmt=".", ms=3.5, elinewidth=0.5, color="#444444", label="PA")
    if rvm:
        model = rvm_curve(phase, rvm)
        if model is not None:
            ax_pa.plot(phase, model, color="#d62728", lw=1.2, label="RVM fit")
            ax_pa.legend(loc="best", fontsize=8, frameon=False)
            if ax_r is not None:
                resid = ((pa - model + 90.0) % 180.0) - 90.0
                ax_r.errorbar(phase[mask], resid[mask],
                              yerr=np.nan_to_num(err[mask], nan=0.0),
                              fmt=".", ms=3.0, elinewidth=0.4, color="#444444")
                ax_r.axhline(0.0, color="k", lw=0.5)
                ax_r.set_ylabel("PA resid (deg)")
    ax_pa.set_ylabel("PA (deg)")
    ax_pa.set_ylim(-100, 100)
    ax_pa.set_yticks([-90, -45, 0, 45, 90])
    _phase_ticks(ax_pa)
    ax_pa.set_xlabel("Phase")
    if phase_range is not None:
        lo, hi = float(phase_range[0]), float(phase_range[1])
        ax_s.set_xlim(lo, hi)
        ax_pa.set_xlim(lo, hi)
        if ax_r is not None:
            ax_r.set_xlim(lo, hi)
        ticks = np.linspace(lo, hi, 5)
        ax_pa.set_xticks(ticks)
        ax_pa.set_xticklabels([f"{x:.2f}" for x in ticks])
    if ax_r is not None:
        ax_r.set_xlabel("Phase")
    _save(fig, out_path)


def plot_rm_swing(
    products: ArchiveProducts,
    out_path: str | Path,
    *,
    rm: float | None = None,
    title: str | None = None,
) -> None:
    """PA vs lambda^2 with an optional RM model line, plus L vs frequency."""
    i_prof = products_total_profile(products)
    nbin = i_prof.size
    med = float(np.median(i_prof)) if nbin else 0.0
    peak = float(np.max(i_prof)) if nbin else 0.0
    on = (i_prof - med) > 0.15 * max(peak - med, 0.0)
    if on.sum() < max(3, nbin // 100):
        idx = int(np.argmax(i_prof)) if nbin else 0
        on = np.zeros(nbin, dtype=bool)
        on[max(0, idx - 2): min(nbin, idx + 3)] = True
    off = ~on
    if off.sum() < 3:
        off = np.ones(nbin, dtype=bool)

    freqs = np.asarray(products.freqs, dtype=np.float64)
    q_ch = np.asarray(products.stokes_channels.get("Q"), dtype=np.float64)
    u_ch = np.asarray(products.stokes_channels.get("U"), dtype=np.float64)
    nchan = min(q_ch.shape[0], u_ch.shape[0], freqs.size if freqs.size else q_ch.shape[0])
    q_ch, u_ch = q_ch[:nchan], u_ch[:nchan]
    if freqs.size != nchan:
        freqs = np.arange(nchan, dtype=np.float64)
    sig = np.array([
        math.hypot(mad_sigma(q_ch[c][off]), mad_sigma(u_ch[c][off])) / math.sqrt(2.0)
        for c in range(nchan)
    ])
    q_on = np.nansum(q_ch[:, on], axis=1)
    u_on = np.nansum(u_ch[:, on], axis=1)
    l_on = np.hypot(q_on, u_on)
    pa = np.degrees(0.5 * np.arctan2(u_on, q_on))
    with np.errstate(divide="ignore", invalid="ignore"):
        pa_err = np.degrees(0.5 * sig) * np.sqrt(on.sum()) / l_on
    pa_err = np.where(np.isfinite(pa_err), pa_err, np.nan)
    good = np.isfinite(freqs) & (freqs > 0) & np.isfinite(pa) & (l_on > 0)
    lam2 = (299792458.0 / (freqs * 1e6)) ** 2
    order = np.argsort(lam2[good])
    l2 = lam2[good][order]
    pa_g = pa[good][order]
    err_g = pa_err[good][order]
    l_g = l_on[good][order]
    freq_g = freqs[good][order]
    if pa_g.size:
        pa_g = np.rad2deg(np.unwrap(2.0 * np.deg2rad(pa_g)) / 2.0)

    fig = plt.figure(figsize=(8.5, 7.2))
    gs = fig.add_gridspec(2, 1, height_ratios=[2.5, 1.5], hspace=0.32)
    ax1 = fig.add_subplot(gs[0])
    ax2 = fig.add_subplot(gs[1])
    title = title or f"RM fit: {products.src_name}"
    if rm is not None:
        title += f"  (RM = {rm:.3f} rad m$^{{-2}}$)"
    if l2.size:
        ax1.errorbar(l2, pa_g, yerr=np.nan_to_num(err_g, nan=0.0), fmt=".",
                     ms=4, elinewidth=0.5, color="#1f77b4", label="PA")
        if rm is not None:
            slope = rm * 180.0 / math.pi
            intercept = float(np.median(pa_g - slope * l2))
            grid = np.linspace(float(l2.min()), float(l2.max()), 100)
            ax1.plot(grid, intercept + slope * grid, color="#d62728", lw=1.2,
                     label="RM model")
            ax1.legend(loc="best", fontsize=8, frameon=False)
        ax2.plot(freq_g, l_g, color="#ff7f0e", lw=1.0)
    else:
        ax1.text(0.5, 0.5, "no per-channel polarization data",
                 transform=ax1.transAxes, ha="center", va="center")
    ax1.set_xlabel(r"$\lambda^2$ (m$^2$)")
    ax1.set_ylabel("PA (deg)")
    ax1.set_title(title)
    ax2.set_xlabel("Frequency (MHz)")
    ax2.set_ylabel("Linear intensity")
    _save(fig, out_path)
