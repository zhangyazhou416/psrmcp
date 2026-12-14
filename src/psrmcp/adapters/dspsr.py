"""dspsr adapter: dedisperse/fold command builder.

dspsr applies coherent dedispersion automatically to raw voltage backends when a
DM is available; filterbank inputs are incoherently dedispersed. The MCP `mode`
parameter is therefore advisory: it is validated, recorded in provenance, and a
warning is emitted when it cannot be honoured.

Every dspsr command-line option of the installed build (2026-03-31) is mapped
below; the option tables mirror the dspsr source option sections
(Signal/Pulsar/dspsr.C, LoadToFoldConfig.C, DedispersionPipeConfig.C,
SingleThread.C). Compile-time-gated options that this build does not expose
(-skz_config / HAVE_YAMLCPP, -engine_time) are intentionally omitted.
"""

from __future__ import annotations

from typing import Any, Mapping

# -- full option table ------------------------------------------------------
# field -> dspsr flag. Values are emitted as ["-flag", str(value)].
# Mappings follow the dspsr source option sections in order.
DSPSR_VALUE_OPTIONS: tuple[tuple[str, str], ...] = (
    # input handling
    ("twobit_code", "-2"),
    ("seek_mjd", "-seek"),
    ("seek_seconds", "-S"),
    ("total_seconds", "-T"),
    # memory and processing
    ("minram_mb", "-minram"),
    ("ram_limit", "-U"),
    ("cpu_cores", "-cpu"),
    ("fft_library", "-Z"),
    ("dump_before", "-dump"),
    ("mask_before", "-mask"),
    # dispersion removal
    ("inverse_filterbank", "-IF"),
    ("temporal_taper", "-t-taper"),
    ("spectral_taper", "-f-taper"),
    ("fft_length", "-x"),
    ("dynamic_response", "-dyn_resp"),
    ("calibrator_database", "-pac"),
    ("rotation_measure", "-rm"),
    # source options
    ("bandwidth_mhz", "-B"),
    ("frequency_mhz", "-f"),
    ("telescope", "-k"),
    ("source_name", "-N"),
    # clock / time
    ("clock_offset_s", "-C"),
    ("start_mjd", "-m"),
    # RFI removal (spectral kurtosis)
    ("sk_m", "-skzm"),
    ("sk_noverlap", "-skzover"),
    ("sk_std_devs", "-skzs"),
    ("sk_chan_start", "-skz_start"),
    ("sk_chan_end", "-skz_end"),
    ("sk_nthreads", "-skzn"),
    # cyclic spectroscopy
    ("plfb_nbin", "-G"),
    ("cyclic_nchan", "-cyclic"),
    ("cyclic_oversample", "-cyclicoversample"),
    # detection
    ("npol", "-d"),
    ("ndim", "-n"),
    # folding
    ("folding_period_s", "-c"),
    ("reference_epoch", "-cepoch"),
    ("reference_phase", "-p"),
    ("predictor", "-P"),
    ("predictors_file", "-w"),
    # time division
    ("nsubint", "-nsub"),
    ("integration_turns", "-turns"),
    ("integration_length_s", "-L"),
    ("integration_reference_epoch", "-Lepoch"),
    ("minimum_integration_length_s", "-Lmin"),
    # output archive
    ("archive_class", "-a"),
    ("filename_convention", "-fname"),
    ("psrsh_script", "-J"),
)

# boolean switches: present in argv only when the field is true
DSPSR_BOOL_OPTIONS: tuple[tuple[str, str], ...] = (
    ("fits_scale_offset", "-scloffs"),
    ("force_contiguity", "-cont"),
    ("repeat", "-repeat"),
    ("disable_weights", "-W"),
    ("report_time", "-r"),
    ("deripple", "-dr"),
    ("interchan_dedispersion", "-K"),
    ("zap_rfi", "-R"),
    ("coherent_derotation", "-derotate"),
    ("fft_bench", "-fft-bench"),
    ("sk_zap", "-skz"),
    ("sk_omit_outliers", "-skz_omit"),
    ("nosk_too", "-noskz_too"),
    ("sk_no_fscr", "-skz_no_fscr"),
    ("sk_no_tscr", "-skz_no_tscr"),
    ("sk_no_ft", "-skz_no_ft"),
    ("sk_fold", "-sk_fold"),
    ("fourth_moment", "-4"),
    ("asynchronous_fold", "-asynch-fold"),
    ("single_archive", "-A"),
    ("single_pulse", "-s"),
    ("fractional_pulses", "-y"),
    ("pdmp_output", "-Y"),
)

# repeatable list options: one flag/value pair per element
DSPSR_LIST_OPTIONS: tuple[tuple[str, str], ...] = (
    ("set_attributes", "-set"),
    ("additional_pulsars", "-X"),
    ("psrsh_jobs", "-j"),
)


def option_args(options: Mapping[str, Any]) -> list[str]:
    """Build the dspsr argv fragment for every option beyond the core flags
    (core: -D/-E/-F/-b/-t/-cuda/-O/-e). Accepts DedisperseInput.model_dump()
    or any mapping with the same field names."""
    args: list[str] = []
    verbosity = options.get("verbosity", "normal")
    if verbosity == "quiet":
        args.append("-q")
    elif verbosity == "verbose":
        args.append("-v")
    elif verbosity == "very_verbose":
        args.append("-V")
    # inverted booleans: the dspsr flag disables a default-on feature
    if options.get("input_buffering") is False:
        args.append("-overlap")
    if options.get("dynamic_extensions") is False:
        args.append("-no_dyn")
    for field, flag in DSPSR_BOOL_OPTIONS:
        if options.get(field):
            args.append(flag)
    for field, flag in DSPSR_LIST_OPTIONS:
        for item in options.get(field) or []:
            args += [flag, str(item)]
    for field, flag in DSPSR_VALUE_OPTIONS:
        value = options.get(field)
        if value is not None and value != "":
            args += [flag, _fmt(value)]
    return args


def _fmt(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def dedisperse_cmd(
    binary: str,
    source: str,
    *,
    dm: float | None = None,
    nbin: int | None = None,
    nchan: int | None = None,
    out_prefix: str = "out",
    out_ext: str = "ar",
    threads: int | None = None,
    ephemeris: str | None = None,
    cuda: str | None = None,
    chan_dedisperse: bool = True,
    filterbank_when: str = "during",
    filterbank_freq_res: int | None = None,
    extra_args: list[str] | None = None,
) -> list[str]:
    args = [binary]
    if extra_args:
        # option order is irrelevant to dspsr's CommandLine parser
        args += extra_args
    if dm is not None:
        args += ["-D", f"{dm:.12g}"]
    if ephemeris is not None:
        # -E: build the phase predictor from a par file (required when the
        # input header lacks one, e.g. filterbank or PSRFITS without POLYCO).
        args += ["-E", str(ephemeris)]
    if nbin is not None:
        args += ["-b", str(nbin)]
    if nchan is not None:
        # -F <N>[:D|:B|:M] (verified against DSPSR 2026-03-31 via
        # DedispersionPipeConfig.C and FilterbankConfig.C): ":D" performs
        # coherent dedispersion DURING the output filterbank, ":B" before it,
        # and ":<M>" sets the filterbank frequency resolution. Plain `-F N`
        # dedisperses after the filterbank.
        spec = str(nchan)
        if chan_dedisperse:
            if filterbank_when == "during":
                spec += ":D"
            elif filterbank_when == "before":
                spec += ":B"
            elif filterbank_freq_res:
                spec = f"{nchan}:{filterbank_freq_res}"
        elif filterbank_freq_res:
            spec = f"{nchan}:{filterbank_freq_res}"
        args += ["-F", spec]
    if threads is not None:
        args += ["-t", str(threads)]  # verified: -t,-threads nthread
    if cuda is not None:
        # -cuda devices: comma-separated CUDA device list, e.g. "0" or "0,1"
        args += ["-cuda", str(cuda)]
    # -O is the output filename prefix (not a directory): product = <prefix>.<out_ext>
    args += ["-O", out_prefix]
    args += ["-e", out_ext]
    args.append(source)
    return args
