"""PRESTO search-mode adapter: command builders and pure output parsers.

Verified against PRESTO v5.2.0 (installed at ~/Pulsar/presto, 2026-12-27):

- ``rfifind -o <root>`` writes ``<root>_rfifind.{mask,inf,stats,bytemask,ps,rfi}``;
  the binary mask consumed by ``prepdata/prepfold -mask`` is ``.mask``.
- ``prepdata -o <root>`` writes ``<root>.dat`` (or ``.sdat`` with ``-shorts``)
  and ``<root>.inf``.
- ``accelsearch`` has no ``-o``: it writes ``<dat-stem>_ACCEL_N`` (
  text candidate table) and ``<dat-stem>_ACCEL_N.cand`` (binary candidate
  file used by ``prepfold -accelfile``).
- ``single_pulse_search.py -p`` writes ``<dat-stem>.singlepulse``.
- ``prepfold`` writes ``<outroot>_<cand>.pfd``, ``.pfd.bestprof`` and
  ``.pfd.ps``.
- Barycentering calls the classic ``tempo`` binary; when absent, callers use
  ``-nobary`` (prepdata) / ``-topo`` (prepfold) by default.

All parse-only functions are pure and unit-tested against recorded output.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

PRESTO_TOOLS: tuple[str, ...] = (
    "rfifind",
    "prepdata",
    "prepsubband",
    "accelsearch",
    "prepfold",
    "single_pulse_search.py",
)

# input suffix -> PRESTO raw-data convention ("filterbank" / "psrfits")
_RAW_FORMATS: dict[str, str] = {
    ".fil": "filterbank",
    ".fil.gz": "filterbank",
    ".fits": "psrfits",
    ".psrfits": "psrfits",
}


def raw_data_format(path: str | Path) -> str | None:
    """PRESTO raw-data format for a path suffix: filterbank | psrfits | None."""
    name = str(path).lower()
    if name.endswith(".fil.gz"):
        return "filterbank"
    suffix = Path(name).suffix
    return _RAW_FORMATS.get(suffix)


def format_flag(data_format: str | None) -> list[str]:
    if data_format == "filterbank":
        return ["-filterbank"]
    if data_format == "psrfits":
        return ["-psrfits"]
    return []


# ---------------------------------------------------------------------------
# command builders
# ---------------------------------------------------------------------------

def rfifind_cmd(
    binary: str,
    infile: str,
    out_prefix: str,
    *,
    data_format: str | None = None,
    time_s: float | None = None,
    blocks: int | None = None,
    clip_sigma: float | None = None,
    zerodm: bool = False,
    threads: int | None = None,
) -> list[str]:
    args = [binary, "-o", out_prefix, *format_flag(data_format)]
    if time_s is not None:
        args += ["-time", _num(time_s)]
    if blocks is not None:
        args += ["-blocks", str(blocks)]
    if clip_sigma is not None:
        args += ["-clip", _num(clip_sigma)]
    if zerodm:
        args.append("-zerodm")
    if threads:
        args += ["-ncpus", str(threads)]
    args.append(infile)
    return args


def prepdata_cmd(
    binary: str,
    infile: str,
    out_prefix: str,
    *,
    dm: float,
    data_format: str | None = None,
    mask: str | None = None,
    downsamp: int | None = None,
    numout: int | None = None,
    shorts: bool = False,
    barycenter: bool = False,
    zerodm: bool = False,
    threads: int | None = None,
) -> list[str]:
    args = [binary, "-o", out_prefix, *format_flag(data_format),
            "-dm", _num(dm)]
    if mask:
        args += ["-mask", mask]
    if downsamp is not None and downsamp > 1:
        args += ["-downsamp", str(downsamp)]
    if numout is not None:
        args += ["-numout", str(numout)]
    if shorts:
        args.append("-shorts")
    if not barycenter:
        args.append("-nobary")
    if zerodm:
        args.append("-zerodm")
    if threads:
        args += ["-ncpus", str(threads)]
    args.append(infile)
    return args


def prepsubband_cmd(
    binary: str,
    infile: str,
    out_prefix: str,
    *,
    dm_min: float,
    dm_step: float,
    num_dms: int,
    data_format: str | None = None,
    mask: str | None = None,
    nsub: int | None = None,
    downsamp: int | None = None,
    numout: int | None = None,
    barycenter: bool = False,
    zerodm: bool = False,
    threads: int | None = None,
) -> list[str]:
    """PRESTO prepsubband: dedisperse raw data into num_dms time series over a
    DM grid starting at dm_min with spacing dm_step."""
    args = [binary, "-o", out_prefix, *format_flag(data_format),
            "-lodm", _num(dm_min), "-dmstep", _num(dm_step),
            "-numdms", str(int(num_dms)), "-dmprec", "4"]
    if mask:
        args += ["-mask", mask]
    if nsub is not None:
        args += ["-nsub", str(int(nsub))]
    if downsamp is not None and downsamp > 1:
        args += ["-downsamp", str(int(downsamp))]
    if numout is not None:
        args += ["-numout", str(int(numout))]
    if not barycenter:
        args.append("-nobary")
    if zerodm:
        args.append("-zerodm")
    if threads:
        args += ["-ncpus", str(int(threads))]
    args.append(infile)
    return args


def accelsearch_cmd(
    binary: str,
    datfile: str,
    *,
    numharm: int = 8,
    zmax: int = 0,
    wmax: int = 0,
    sigma: float = 2.0,
    rlo: float | None = None,
    rhi: float | None = None,
    flo: float | None = None,
    fhi: float | None = None,
    threads: int | None = None,
    noharmpolish: bool = False,
    noharmremove: bool = False,
) -> list[str]:
    # accelsearch has no -o: output prefix is derived from the input stem.
    args = [binary, "-numharm", str(numharm), "-zmax", str(zmax)]
    if wmax:
        args += ["-wmax", str(wmax)]
    args += ["-sigma", _num(sigma)]
    if rlo is not None:
        args += ["-rlo", _num(rlo)]
    if rhi is not None:
        args += ["-rhi", _num(rhi)]
    if flo is not None:
        args += ["-flo", _num(flo)]
    if fhi is not None:
        args += ["-fhi", _num(fhi)]
    if threads:
        args += ["-ncpus", str(threads)]
    if noharmpolish:
        args.append("-noharmpolish")
    if noharmremove:
        args.append("-noharmremove")
    args.append(datfile)
    return args


def single_pulse_search_cmd(
    python_exe: str,
    script: str,
    datfile: str,
    *,
    threshold: float = 5.0,
    maxwidth_s: float | None = None,
    fast: bool = False,
    nobadblocks: bool = False,
) -> list[str]:
    args = [python_exe, script, "-p", "-t", _num(threshold)]
    if maxwidth_s is not None:
        args += ["-m", _num(maxwidth_s)]
    if fast:
        args.append("-f")
    if nobadblocks:
        args.append("-b")
    args.append(datfile)
    return args


def prepfold_cmd(
    binary: str,
    infile: str,
    out_prefix: str,
    *,
    data_format: str | None = None,
    dm: float | None = None,
    period_s: float | None = None,
    period_dot: float | None = None,
    period_dotdot: float | None = None,
    accel_file: str | None = None,
    accel_cand: int | None = None,
    mask: str | None = None,
    nbin: int | None = None,
    nsub: int | None = None,
    npart: int | None = None,
    topocentric: bool = True,
    zerodm: bool = False,
    search: bool = True,
    threads: int | None = None,
) -> list[str]:
    args = [binary, "-noxwin", "-o", out_prefix, *format_flag(data_format)]
    if topocentric:
        args.append("-topo")
    if dm is not None:
        args += ["-dm", _num(dm)]
    if period_s is not None:
        args += ["-p", repr(float(period_s))]
    if period_dot is not None:
        args += ["-pd", repr(float(period_dot))]
    if period_dotdot is not None:
        args += ["-pdd", repr(float(period_dotdot))]
    if accel_file and accel_cand is not None:
        args += ["-accelfile", accel_file, "-accelcand", str(accel_cand)]
    if mask:
        args += ["-mask", mask]
    if nbin is not None:
        args += ["-n", str(nbin)]
    if nsub is not None:
        args += ["-nsub", str(nsub)]
    if npart is not None:
        args += ["-npart", str(npart)]
    if zerodm:
        args.append("-zerodm")
    if not search:
        args.append("-nosearch")
    if threads:
        args += ["-ncpus", str(threads)]
    args.append(infile)
    return args


def _num(value: float) -> str:
    """Compact numeric formatting without scientific-notation surprises."""
    return f"{float(value):.10g}"


def ps_to_pdf_cmd(gs_binary: str, ps_path: str, pdf_path: str) -> list[str]:
    """Ghostscript command converting a PRESTO candidate .ps plot to PDF
    (keeping the page orientation metadata for the PNG rasteriser)."""
    return [
        gs_binary, "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dEPSCrop",
        "-sDEVICE=pdfwrite", f"-sOutputFile={pdf_path}", str(ps_path),
    ]


def pdf_to_png_cmd(
    pdftoppm_binary: str,
    pdf_path: str,
    out_prefix: str,
    *,
    resolution: int = 120,
) -> list[str]:
    """pdftoppm command writing <out_prefix>.png from the candidate PDF."""
    return [
        pdftoppm_binary, "-png", "-r", str(int(resolution)), "-singlefile",
        str(pdf_path), str(out_prefix),
    ]


# ---------------------------------------------------------------------------
# output parsers
# ---------------------------------------------------------------------------

_PAREN_RE = re.compile(r"\([^)]*\)")
_POW10_RE = re.compile(r"[xX]10\^([+-]?\d+)")


def parse_nice_value(token: str) -> float | None:
    """Parse PRESTO's ``nice_output_1`` numbers: ``0.250(63)``, ``9(2)x10^3``."""
    text = _PAREN_RE.sub("", token.strip()).replace(" ", "")
    text = _POW10_RE.sub(lambda m: "e" + m.group(1), text)
    try:
        return float(text)
    except ValueError:
        return None


def parse_accel_candidates(text: str, source_file: str | None = None) -> list[dict[str, Any]]:
    """Parse an ``*_ACCEL_N`` candidate table (text format)."""
    out: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("-") or line.startswith("*"):
            continue
        toks = line.split()
        if len(toks) < 11 or not toks[0].isdigit():
            continue
        try:
            cand_num = int(toks[0])
            sigma = float(toks[1])
            numharm = int(toks[4])
        except ValueError:
            continue
        period_ms = parse_nice_value(toks[5])
        freq_hz = parse_nice_value(toks[6])
        fdot = parse_nice_value(toks[8])
        accel = parse_nice_value(toks[10])
        notes = " ".join(toks[11:]).strip() or None
        out.append({
            "candidate_number": cand_num,
            "sigma": sigma,
            "summed_power": parse_nice_value(toks[2]),
            "coherent_power": parse_nice_value(toks[3]),
            "num_harmonics": numharm,
            "period_ms": period_ms,
            "period_s": (period_ms / 1000.0) if period_ms is not None else None,
            "frequency_hz": freq_hz,
            "fdot_hz_per_s": fdot,
            "acceleration_m_s2": accel,
            "notes": notes,
            "source_file": source_file,
        })
    return out


def parse_singlepulse(text: str) -> list[dict[str, Any]]:
    """Parse a ``.singlepulse`` table: DM Sigma Time(s) Sample Downfact."""
    out: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        toks = line.split()
        if len(toks) < 5:
            continue
        try:
            out.append({
                "dm": float(toks[0]),
                "sigma": float(toks[1]),
                "time_s": float(toks[2]),
                "sample": int(float(toks[3])),
                "downfactor": int(float(toks[4])),
            })
        except ValueError:
            continue
    return out


def parse_bestprof(text: str) -> dict[str, Any]:
    """Parse a ``*.pfd.bestprof`` header into typed fields."""
    raw: dict[str, str] = {}
    for line in text.splitlines():
        if not line.startswith("#"):
            continue
        body = line.lstrip("#").strip()
        if not body:
            continue
        if "=" not in body:
            # "# Prob(Noise) < 3.5e-07 (~5.0 sigma)" has no '='
            low = body.lower()
            if low.startswith("prob(noise)"):
                raw["prob(noise)"] = body[len("prob(noise)"):].strip()
            continue
        key, _sep, value = body.partition("=")
        raw[" ".join(key.split()).lower()] = value.strip()

    def _val(name: str) -> str | None:
        v = raw.get(name)
        if v is None:
            return None
        v = v.strip()
        if v.upper() in ("N/A", "NAN", "-"):
            return None
        return v

    def _float(name: str) -> float | None:
        v = _val(name)
        if v is None:
            return None
        v = v.split("+/-")[0].strip()
        try:
            return float(v)
        except ValueError:
            return None

    def _int(name: str) -> int | None:
        v = _float(name)
        return int(v) if v is not None else None

    prob_noise: float | None = None
    noise_sigma: float | None = None
    prob_raw = raw.get("prob(noise)", "")
    m_prob = re.search(r"([0-9.eE+-]+)", prob_raw)
    if m_prob:
        try:
            prob_noise = float(m_prob.group(1))
        except ValueError:
            prob_noise = None
    m_sig = re.search(r"\(\s*~?\s*([0-9.eE+-]+)\s*sigma\s*\)", prob_raw)
    if m_sig:
        try:
            noise_sigma = float(m_sig.group(1))
        except ValueError:
            noise_sigma = None

    return {
        "input_file": _val("input file"),
        "candidate": _val("candidate"),
        "telescope": _val("telescope"),
        "epoch_topo_mjd": _float("epoch_topo"),
        "epoch_bary_mjd": _float("epoch_bary (mjd)"),
        "t_sample_s": _float("t_sample"),
        "n_data_folded": _int("data folded"),
        "data_avg": _float("data avg"),
        "data_stddev": _float("data stddev"),
        "profile_bins": _int("profile bins"),
        "profile_avg": _float("profile avg"),
        "profile_stddev": _float("profile stddev"),
        "reduced_chi2": _float("reduced chi-sqr"),
        "prob_noise": prob_noise,
        "noise_sigma": noise_sigma,
        "best_dm": _float("best dm"),
        "period_topo_ms": _float("p_topo (ms)"),
        "period_dot_topo": _float("p'_topo (s/s)"),
        "period_dotdot_topo": _float("p''_topo (s/s^2)"),
        "period_bary_ms": _float("p_bary (ms)"),
        "period_dot_bary": _float("p'_bary (s/s)"),
        "period_dotdot_bary": _float("p''_bary (s/s^2)"),
        "orbital_period_s": _float("p_orb (s)"),
        "asin_i_over_c_s": _float("asin(i)/c (s)"),
        "eccentricity": _float("eccentricity"),
        "omega_deg": _float("w (deg)"),
        "t_peri_mjd": _float("t_peri"),
    }


def parse_bestprof_profile(text: str) -> list[float]:
    """Extract the folded profile values from a ``.bestprof`` file.

    Profile rows appear after the ``####`` separator as ``<bin> <value>``.
    """
    out: list[float] = []
    in_profile = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not in_profile:
            if line.startswith("####"):
                in_profile = True
            continue
        if not line or line.startswith("#"):
            continue
        toks = line.split()
        if len(toks) < 2:
            continue
        try:
            out.append(float(toks[-1]))
        except ValueError:
            continue
    return out


def parse_prepdata_stats(text: str) -> dict[str, Any]:
    """Extract the summary statistics prepdata prints at the end of a run."""
    patterns = {
        "n_samples": r"Data points written:\s*(\d+)",
        "n_padding_samples": r"Padding points written:\s*(\d+)",
        "max_value": r"Maximum value of data:\s*([0-9.eE+-]+)",
        "min_value": r"Minimum value of data:\s*([0-9.eE+-]+)",
        "mean": r"Data average value:\s*([0-9.eE+-]+)",
        "std": r"Data standard deviation:\s*([0-9.eE+-]+)",
    }
    out: dict[str, Any] = {}
    for key, rx in patterns.items():
        m = re.search(rx, text)
        if not m:
            continue
        try:
            out[key] = int(m.group(1)) if key.startswith("n_") else float(m.group(1))
        except ValueError:
            continue
    return out


def parse_mask_bytes(data: bytes) -> dict[str, Any] | None:
    """Parse an rfifind binary ``.mask`` file (struct layout from mask.c)."""
    if len(data) < 64:
        return None
    timesigma, freqsigma, mjd, dtint, lofreq, dfreq, numchan, numint, ptsperint, num_zap_chans = (
        struct.unpack_from("<6d4i", data, 0)
    )
    if numchan <= 0 or numint <= 0 or numchan > 1_000_000 or numint > 1_000_000:
        return None
    off = 64
    zap_chans: list[int] = []
    if num_zap_chans > 0:
        n = num_zap_chans
        if n > numchan or off + 4 * n > len(data):
            return None
        zap_chans = list(struct.unpack_from(f"<{n}i", data, off))
        off += 4 * n
    if off + 4 > len(data):
        return None
    (num_zap_ints,) = struct.unpack_from("<i", data, off)
    off += 4
    zap_ints: list[int] = []
    if num_zap_ints > 0:
        n = num_zap_ints
        if n > numint or off + 4 * n > len(data):
            return None
        zap_ints = list(struct.unpack_from(f"<{n}i", data, off))
        off += 4 * n
    if off + 4 * numint > len(data):
        return None
    per_int = list(struct.unpack_from(f"<{numint}i", data, off))
    return {
        "n_channels": int(numchan),
        "n_intervals": int(numint),
        "mjd": float(mjd),
        "time_sigma": float(timesigma),
        "freq_sigma": float(freqsigma),
        "zap_channels": zap_chans,
        "zap_intervals": zap_ints,
        "channels_masked_per_interval": per_int[:numint],
        "n_channels_zapped": len(zap_chans),
        "n_intervals_zapped": len(zap_ints),
    }


# ---------------------------------------------------------------------------
# observation metadata / blind DM grid helpers
# ---------------------------------------------------------------------------

# SIGPROC filterbank header key -> type ('i' int, 'd' double, 'str', 'flag')
_FB_HEADER_TYPES: dict[str, str] = {
    "HEADER_START": "flag", "telescope_id": "i", "machine_id": "i",
    "data_type": "i", "rawdatafile": "str", "source_name": "str",
    "barycentric": "i", "pulsarcentric": "i", "az_start": "d",
    "za_start": "d", "src_raj": "d", "src_dej": "d", "tstart": "d",
    "tsamp": "d", "nbits": "i", "signed": "b", "nsamples": "i",
    "nbeams": "i", "ibeam": "i", "fch1": "d", "foff": "d",
    "FREQUENCY_START": "flag", "fchannel": "d", "FREQUENCY_END": "flag",
    "nchans": "i", "nifs": "i", "refdm": "d", "period": "d",
    "npuls": "q", "nbins": "i", "ecc": "d", "asini": "d",
    "prang": "d", "t0": "d", "period_deriv": "d",
    "HEADER_END": "flag", "source_raj": "d", "source_dej": "d",
}


def read_filterbank_header(path: str | Path) -> dict[str, Any]:
    """Read a SIGPROC filterbank header until HEADER_END (best effort)."""
    import io
    header: dict[str, Any] = {}
    try:
        with open(path, "rb") as fh:
            for _ in range(512):
                raw = fh.read(4)
                if len(raw) < 4:
                    break
                (n,) = struct.unpack("<i", raw)
                if n <= 0 or n > 256:
                    break
                key = fh.read(n).decode("ascii", errors="replace")
                typ = _FB_HEADER_TYPES.get(key)
                if key == "HEADER_END":
                    break
                if typ == "flag":
                    header[key] = None
                elif typ == "str":
                    raw2 = fh.read(4)
                    if len(raw2) < 4:
                        break
                    (ln,) = struct.unpack("<i", raw2)
                    header[key] = fh.read(ln).decode("utf-8", errors="replace")
                elif typ == "i":
                    header[key] = struct.unpack("<i", fh.read(4))[0]
                elif typ == "d":
                    header[key] = struct.unpack("<d", fh.read(8))[0]
                elif typ == "b":
                    header[key] = struct.unpack("<b", fh.read(1))[0]
                elif typ == "q":
                    header[key] = struct.unpack("<q", fh.read(8))[0]
                else:
                    # unknown key: cannot know its payload size safely
                    break
    except (OSError, struct.error):
        return header
    return header


def observation_meta(path: str | Path) -> dict[str, float] | None:
    """Return {dt_s, freq_lo_mhz, freq_hi_mhz, nchan} for .fil or .fits data."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix == ".fil":
        hdr = read_filterbank_header(p)
        try:
            nchan = int(hdr["nchans"])
            fch1 = float(hdr["fch1"])
            foff = float(hdr["foff"])
            dt = float(hdr["tsamp"])
        except (KeyError, TypeError, ValueError):
            return None
        f_lo = min(fch1, fch1 + (nchan - 1) * foff)
        f_hi = max(fch1, fch1 + (nchan - 1) * foff)
        return {"dt_s": dt, "freq_lo_mhz": f_lo, "freq_hi_mhz": f_hi,
                "nchan": float(nchan)}
    if suffix in (".fits", ".psrfits"):
        try:
            from astropy.io import fits  # local import: optional dependency path

            with fits.open(p, memmap=True) as hdul:
                h = hdul[0].header
                dt = float(h.get("TBIN"))
                nchan = int(h.get("NCHAN"))
                cb = abs(float(h.get("CHAN_BW")))
                fctr = float(h.get("OBSFREQ", h.get("FREQ")))
            bw = cb * nchan
            return {"dt_s": dt, "freq_lo_mhz": fctr - 0.5 * bw,
                    "freq_hi_mhz": fctr + 0.5 * bw, "nchan": float(nchan)}
        except Exception:  # noqa: BLE001
            return None
    return None


def auto_dm_step(meta: dict[str, float] | None, *,
                 downsamp: float = 1.0) -> float | None:
    """DDplan-style initial DM step: half-step smearing across the band equals
    the effective sample time (2 * dt / (delay per DM across the band))."""
    if not meta:
        return None
    try:
        dt = float(meta["dt_s"]) * max(float(downsamp), 1.0)
        f_lo = float(meta["freq_lo_mhz"])
        f_hi = float(meta["freq_hi_mhz"])
        if dt <= 0 or f_lo <= 0 or f_hi <= 0 or f_lo == f_hi:
            return None
        delay_per_dm = 4.148808e3 * abs(f_lo ** -2 - f_hi ** -2)
        if delay_per_dm <= 0:
            return None
        step = (2.0 * dt) / delay_per_dm
        return step if step > 0 else None
    except (KeyError, TypeError, ValueError):
        return None
