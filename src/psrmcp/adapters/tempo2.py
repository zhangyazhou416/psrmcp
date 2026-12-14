"""tempo2 adapter (secondary timing backend).

Contract verified on the installed tempo2 2026.09.1:
  - `tempo2 -f par tim -outpar <name>` writes the post-fit par file and prints
    the fit results table on stdout ("Results for PSR ...", "RMS pre-fit
    residual = ... (us), RMS post-fit residual = ... (us)", "Number of fit
    parameters: N", "Number of points in fit = M", then a
    `PARAMETER  Pre-fit  Post-fit  Uncertainty  Difference  Fit` table).
  - `-residuals` writes `residuals.dat` in the working directory; each line is
    `<key> <residual_seconds> <error_seconds>`.
"""

from __future__ import annotations

import re
from typing import Any


def tempo2_fit_cmd(binary: str, par: str, tim: str, *,
                   outpar: str = "tempo2.par") -> list[str]:
    # Verified flags: -outpar <name> (post-fit par) and -residuals
    # (residuals.dat in cwd). The old `-resid 2` spelling does not exist in
    # this build.
    return [binary, "-f", par, tim, "-outpar", outpar, "-residuals"]


def parse_tempo2_output(text: str) -> dict[str, Any]:
    """Extract fit statistics from tempo2 stdout.

    Handles the real output ("RMS pre-fit residual = X (us), RMS post-fit
    residual = Y (us)", "Number of fit parameters: N", "Number of points in
    fit = M", optional "Post-fit chi-squared: X") as well as older/synthetic
    key labels ("Number of TOAs: 120", "Weighted RMS residual: 1.234 us")."""
    stats: dict[str, Any] = {}
    for line in text.splitlines():
        low = line.lower()
        m = re.search(r"rms\s+post-fit\s+residual\s*=\s*([0-9]+\.?[0-9]*(?:[eE][+-]?\d+)?)", low)
        if m:
            stats["rms_us"] = float(m.group(1))
        if "rms_us" not in stats:
            m = re.search(r"rms[^\d\n]{0,40}([0-9]+\.?[0-9]*(?:[eE][+-]?\d+)?)", low)
            if m:
                stats["rms_us"] = float(m.group(1))
        if "chi2" not in stats:
            m = re.search(r"chi(?:2|-squared|squared)[^\d\n]{0,30}([0-9]+\.?[0-9]*(?:[eE][+-]?\d+)?)", low)
            if m:
                stats["chi2"] = float(m.group(1))
        if "n_toas" not in stats:
            m = re.search(r"n(?:umber)?\s*(?:of\s*)?toas?\s*[:=]\s*(\d+)", low)
            if m:
                stats["n_toas"] = int(m.group(1))
            m = re.search(r"number of points in fit\s*=\s*(\d+)", low)
            if m:
                stats["n_toas"] = int(m.group(1))
        if "n_fit_params" not in stats:
            m = re.search(r"number of fit parameters\s*:\s*(\d+)", low)
            if m:
                stats["n_fit_params"] = int(m.group(1))
    return stats


_T2_HEADER = re.compile(r"^\s*PARAMETER\s+Pre-fit\s+Post-fit\s+Uncertainty\s+Difference\s+Fit", re.M)
_T2_ROW = re.compile(
    r"^(\S+)(?:\s+\(([^)]*)\))?\s+"
    r"([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?\d+)?)\s+"
    r"([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?\d+)?)\s+"
    r"([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?\d+)?)\s+"
    r"([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?\d+)?)\s+"
    r"([YNyn])\s*$"
)


def parse_tempo2_parameters(text: str) -> list[dict[str, Any]]:
    """Parse the tempo2 stdout parameter table into dicts with name, value
    (post-fit), uncertainty, units and fitted (Fit column == Y). Returns []
    when the table is absent."""
    header = _T2_HEADER.search(text)
    if not header:
        return []
    params: list[dict[str, Any]] = []
    for line in text[header.end():].splitlines():
        if not line.strip():
            if params:
                break
            continue
        if set(line.strip()) <= {"-"}:
            continue
        m = _T2_ROW.match(line.rstrip())
        if not m:
            if params:
                # table ended (e.g. derived parameters section)
                continue
            continue
        name, units, _pre, post, unc, _diff, fit_flag = m.groups()
        params.append({
            "name": name,
            "value": float(post),
            "uncertainty": float(unc),
            "units": units,
            "fitted": fit_flag.upper() == "Y",
        })
    return params


def parse_tempo2_residuals(text: str) -> list[tuple[float, float]]:
    """Parse tempo2's residuals.dat: rows of (residual_s, error_s).
    The leading key column is ignored. Malformed lines are skipped."""
    rows: list[tuple[float, float]] = []
    for line in text.splitlines():
        tokens = line.split()
        if len(tokens) < 3:
            continue
        try:
            res = float(tokens[1])
            err = float(tokens[2])
        except ValueError:
            continue
        rows.append((res, err))
    return rows
