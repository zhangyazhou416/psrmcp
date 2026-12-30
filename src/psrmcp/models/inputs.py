"""Input models for all 45 tools (TOOLS.md section 5 schemas, 1:1).

All models forbid extra properties, mirroring `additionalProperties: false`.
"""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

FORBID = ConfigDict(extra="forbid")


class ExecutionMode(StrEnum):
    AUTO = "auto"
    SYNC = "sync"
    ASYNC = "async"


class PulsarEnvironmentInput(BaseModel):
    model_config = FORBID
    refresh: bool = False


class ProcessDirNewInput(BaseModel):
    """Start a fresh per-session process directory (user-confirmed dataset
    switch or explicit request)."""
    model_config = FORBID
    reason: str = Field(default="", max_length=200,
                        description="Why the directory is rotated (e.g. new dataset); recorded in the journal")


class DataFindInput(BaseModel):
    model_config = FORBID
    pattern: str = Field(min_length=1, max_length=256)
    root: str | None = None
    max_depth: int = Field(default=3, ge=1, le=10)
    max_results: int = Field(default=100, ge=1, le=1000)
    extensions: list[str] | None = None
    modified_after: str | None = None


class CatalogSearchInput(BaseModel):
    model_config = FORBID
    name: str | None = Field(default=None, min_length=1, max_length=64)
    ra_deg: float | None = Field(default=None, ge=0, le=360)
    dec_deg: float | None = Field(default=None, ge=-90, le=90)
    radius_deg: float | None = Field(default=None, gt=0, le=180)
    p0_min_s: float | None = Field(default=None, gt=0)
    p0_max_s: float | None = Field(default=None, gt=0)
    dm_min: float | None = Field(default=None, ge=0)
    dm_max: float | None = Field(default=None, ge=0)
    pb_min_s: float | None = Field(default=None, gt=0)
    pb_max_s: float | None = Field(default=None, gt=0)
    flux_min_mjy: float | None = Field(default=None, ge=0)
    gb_min: float | None = Field(default=None, ge=-90, le=90)
    gb_max: float | None = Field(default=None, ge=-90, le=90)
    binary_only: bool = False
    fields: list[str] | None = None
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "CatalogSearchInput":
        if self.radius_deg is not None and (self.ra_deg is None or self.dec_deg is None):
            raise ValueError("radius_deg must be given together with ra_deg and dec_deg")
        if self.p0_min_s is not None and self.p0_max_s is not None and self.p0_min_s > self.p0_max_s:
            raise ValueError("p0_min_s must not be greater than p0_max_s")
        if self.dm_min is not None and self.dm_max is not None and self.dm_min > self.dm_max:
            raise ValueError("dm_min must not be greater than dm_max")
        if self.pb_min_s is not None and self.pb_max_s is not None and self.pb_min_s > self.pb_max_s:
            raise ValueError("pb_min_s must not be greater than pb_max_s")
        if self.gb_min is not None and self.gb_max is not None and self.gb_min > self.gb_max:
            raise ValueError("gb_min must not be greater than gb_max")
        has_filter = any(v is not None for v in
                         (self.name, self.ra_deg, self.p0_min_s, self.p0_max_s, self.dm_min, self.dm_max,
                          self.pb_min_s, self.pb_max_s, self.flux_min_mjy, self.gb_min, self.gb_max))
        if not has_filter and not self.binary_only:
            raise ValueError("provide at least one filter (name/position/period/DM/binary_only)")
        return self


class CatalogQueryInput(BaseModel):
    """Power-user escape hatch: a raw psrcat `-l` expression (catalog_query).

    Runs against the local psrcat backend only. The expression is sanitized
    (printable ASCII, length-capped) in the adapter; columns come from a
    whitelist, so a malformed expression can at worst fail the query — it
    cannot touch files or spawn anything.
    """

    model_config = FORBID
    expression: str = Field(min_length=3, max_length=500)
    columns: list[str] | None = Field(default=None, max_length=10)
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = None


class CatalogGetInput(BaseModel):
    model_config = FORBID
    name: str = Field(min_length=1, max_length=64)


class EphemerisOverrides(BaseModel):
    model_config = FORBID
    ra_deg: float | None = Field(default=None, ge=0, le=360)
    dec_deg: float | None = Field(default=None, ge=-90, le=90)
    p0_s: float | None = Field(default=None, gt=0)
    f0_hz: float | None = Field(default=None, gt=0)
    dm: float | None = Field(default=None, ge=0)
    pepoch_mjd: float | None = None
    posepoch_mjd: float | None = None


class EphemerisExportInput(BaseModel):
    model_config = FORBID
    pulsar: str | None = Field(default=None, min_length=1, max_length=64)
    artifact: str | None = None
    format: Literal["tempo1", "tempo2"] = "tempo1"
    overrides: EphemerisOverrides | None = None
    output_name: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _check(self) -> "EphemerisExportInput":
        if not self.pulsar and not self.artifact:
            raise ValueError("one of pulsar or artifact must be provided")
        return self


class ArchiveInspectInput(BaseModel):
    model_config = FORBID
    archive: str
    root: str | None = None
    include_stats: bool = True
    include_ephemeris: bool = True
    include_integrations: bool = False
    max_integrations: int = Field(default=100, ge=1, le=1000)


class ArchiveConvertInput(BaseModel):
    model_config = FORBID
    archive: str
    root: str | None = None
    output_format: Literal["psrfits", "psrarchive", "sigproc", "ascii"]
    output_name: str | None = Field(default=None, max_length=128)


class ArchiveMergeInput(BaseModel):
    model_config = FORBID
    archives: list[str] = Field(
        min_length=1, max_length=10000,
        description="Archive references: artifact IDs, relative paths, or glob patterns "
                    "under the read roots (e.g. \"4532/*.ar\"); patterns are expanded to "
                    "sorted files and the final list must contain at least two archives")
    root: str | None = None
    output_name: str | None = Field(default=None, max_length=128)
    weighting: Literal["none", "time", "snr"] = "none"
    append_frequency: bool = Field(
        default=False,
        description="Append archives in the frequency direction (psradd -R), for merging "
                    "subbands; by default archives are combined in time")
    const_phase: bool = Field(
        default=False,
        description="Leave amplitudes alone while updating metadata (psradd -const_phase), "
                    "used with append_frequency to avoid phase rotation across subbands")
    require_same_source: bool = True
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class ArchiveTransformInput(BaseModel):
    """Scrunch / clean a folded archive (pam). At least one operation is
    required; the input file is never modified — the result is a new artifact.
    Scrunch targets are given as FINAL counts; an integral reduction factor is
    derived from the original dimensions (infeasible targets are skipped with
    a warning, following profile_standardize's convention)."""

    model_config = FORBID
    archive: str
    root: str | None = None
    fscrunch_to: int | None = Field(default=None, ge=1, le=8192)
    tscrunch_to: int | None = Field(default=None, ge=1, le=10000)
    sum_pols: bool = False
    binscrunch_to: int | None = Field(default=None, ge=1, le=1048576)
    remove_baseline: bool = False
    centre: bool = False
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check(self) -> "ArchiveTransformInput":
        ops = (self.fscrunch_to is not None, self.tscrunch_to is not None,
               self.sum_pols, self.binscrunch_to is not None,
               self.remove_baseline, self.centre)
        if not any(ops):
            raise ValueError("at least one transform operation is required")
        return self


class ArchiveEditInput(BaseModel):
    """Query and/or set archive metadata via psredit. `query` keys report
    values from the INPUT archive (pre-edit); `set` assignments are written to
    a new artifact. Key syntax: colon-separated attribute paths with optional
    [index] selectors (e.g. name, dm, int:mjd, int[0]:wt)."""

    model_config = FORBID
    archive: str
    root: str | None = None
    query: list[str] = Field(default_factory=list, max_length=64)
    set: dict[str, str] = Field(default_factory=dict, max_length=64)
    output_name: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _check(self) -> "ArchiveEditInput":
        from ..adapters.psrchive import psredit_key_ok

        for key in self.query:
            if not psredit_key_ok(key):
                raise ValueError(f"invalid psredit query key: {key!r}")
        for key in self.set:
            if not psredit_key_ok(key):
                raise ValueError(f"invalid psredit assignment key: {key!r}")
        if not self.query and not self.set:
            raise ValueError("at least one of query or set is required")
        return self


class DedisperseInput(BaseModel):
    """Dedisperse/fold with dspsr. The common path is just `input` + `ephemeris`
    (or `dm_override`) + `nchan`/`nbin`; every dspsr command-line option of the
    installed build is also exposed (grouped below by dspsr's own option
    sections, each field documented with its dspsr flag). Mappings verified
    against the dspsr source (Signal/Pulsar/dspsr.C, LoadToFoldConfig.C,
    DedispersionPipeConfig.C, SingleThread.C)."""

    model_config = FORBID

    # -- core ---------------------------------------------------------------
    input: str
    root: str | None = None
    ephemeris: str | None = Field(
        default=None,
        description="An artifact ID, a .par path under a read root, or a pulsar name "
                    "(auto-exported); required unless dm_override is given (-E)")
    mode: Literal["coherent", "incoherent"] = Field(
        default="coherent",
        description="Advisory: raw voltage data is coherently dedispersed by dspsr; "
                    "filterbank input is incoherently dedispersed")
    dm_override: float | None = Field(default=None, gt=0,
                                      description="Explicit dispersion measure for dspsr (-D)")
    output_format: Literal["psrfits", "psrarchive"] = "psrfits"
    nsubint: int | None = Field(
        default=None, ge=1, le=10000,
        description="Output archives with N integrations each (-nsub)")
    nchan: int | None = Field(
        default=None, ge=1, le=8192,
        description="Create an N-channel output filterbank (-F N[:D|:B|:M]; "
                    "nchan=1024 -> -F 1024:D)")
    nbin: int | None = Field(default=None, ge=1, le=1048576,
                             description="Number of phase bins in the folded profile (-b)")
    threads: int | None = Field(default=None, ge=1, le=64,
                                description="Number of CPU processor threads (-t)")
    cuda: str | None = Field(default=None, max_length=32, pattern=r"^\d+(,\d+)*$",
                             description="Comma-separated CUDA device list, e.g. \"0\" or \"0,1\" (-cuda)")
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO
    advanced: dict[str, Any] | None = Field(
        default=None,
        description="Any other dspsr option by its parameter name, e.g. "
                    '{"single_pulse": true, "sk_zap": true, "nsubint": 4}. Every name with '
                    "its type and default is listed in pulsar://docs/dspsr_options; a "
                    "rejected name is answered with the closest valid names")

    @model_validator(mode="before")
    @classmethod
    def _merge_advanced(cls, data: Any) -> Any:
        """Options given in `advanced` are validated exactly like top-level
        ones (same types, same did-you-mean on a misspelled name)."""
        if not isinstance(data, dict) or data.get("advanced") is None:
            return data
        advanced = data["advanced"]
        if not isinstance(advanced, dict):
            raise ValueError("advanced must be an object of {dspsr option name: value}")
        merged = {k: v for k, v in data.items() if k != "advanced"}
        for key, value in advanced.items():
            if key == "advanced":
                raise ValueError("advanced: the 'advanced' key cannot be nested")
            if key in DEDISPERSE_TOP_LEVEL and key != "advanced":
                raise ValueError(f"advanced.{key}: pass this option at the top level")
            if key in merged:
                raise ValueError(f"advanced.{key}: pass it either at the top level or in "
                                 "advanced, not both")
            merged[key] = value
        return merged

    # -- input handling -----------------------------------------------------
    verbosity: Literal["quiet", "normal", "verbose", "very_verbose"] = Field(
        default="normal", description="dspsr verbosity: quiet (-q), normal, verbose (-v), very_verbose (-V)")
    fits_scale_offset: bool = Field(
        default=False, description="Denormalize PSRFITS using DAT_SCL and DAT_OFFS (-scloffs)")
    twobit_code: str | None = Field(
        default=None, description="Unpacker options for 2-bit excision (-2 code)")
    input_buffering: bool = Field(
        default=True,
        description="Use input buffering to compensate operation edge effects; "
                    "false emits -overlap (disable input buffering)")
    force_contiguity: bool = Field(
        default=False, description="Assume that input files are contiguous (-cont)")
    repeat: bool = Field(
        default=False, description="Repeatedly read from input until an empty is encountered (-repeat)")
    seek_mjd: float | None = Field(
        default=None, description="Seek such that the first output time sample occurs at this MJD (-seek)")
    seek_seconds: float | None = Field(
        default=None, description="Start processing at t=seek seconds (-S)")
    total_seconds: float | None = Field(
        default=None, gt=0, description="Process only t=total seconds (-T)")
    set_attributes: list[str] = Field(
        default=[], max_length=16,
        description="Set observation attributes; each element is 'key=value' (-set, repeatable)")
    disable_weights: bool = Field(
        default=False, description="Disable weights (allow bad data) (-W)")

    # -- memory and processing ---------------------------------------------
    minram_mb: float | None = Field(
        default=None, gt=0, description="Minimum RAM usage in MB (-minram)")
    ram_limit: str | None = Field(
        default=None, pattern=r"^(\d+(\.\d+)?|minX\d+)$",
        description="Upper limit on RAM usage: megabytes or a multiple of the minimum block size, "
                    "e.g. '256' or 'minX2' (-U)")
    cpu_cores: str | None = Field(
        default=None, pattern=r"^\d+(,\d+)*$",
        description="Comma-separated list of CPU cores to which threads are pinned (-cpu)")
    fft_library: str | None = Field(
        default=None, description="Choose the FFT library; 'help' lists availability (-Z)")
    report_time: bool = Field(
        default=False, description="Report time spent performing each operation (-r)")
    dump_before: str | None = Field(
        default=None, description="Dump the time series before the named operation (-dump)")
    mask_before: str | None = Field(
        default=None, description="Mask the time series before the named operation (-mask)")

    # -- dispersion removal ------------------------------------------------
    filterbank_when: Literal["after", "during", "before"] = Field(
        default="during",
        description="When coherent dedispersion happens relative to the output filterbank: "
                    "after -> -F N, during -> -F N:D (default), before -> -F N:B")
    filterbank_freq_res: int | None = Field(
        default=None, ge=1,
        description="Filterbank frequency-resolution reduction factor M: emitted as -F N:M")
    inverse_filterbank: str | None = Field(
        default=None,
        description="Create an inverse filterbank with N output channels; spec as for -F, e.g. '256:D' (-IF)")
    deripple: bool = Field(
        default=False, description="Apply deripple correction to the inverse filterbank (-dr)")
    temporal_taper: Literal["hanning", "welch", "bartlett", "tukey", "top_hat"] | None = Field(
        default=None, description="Temporal apodization/tapering window (-t-taper)")
    spectral_taper: Literal["hanning", "welch", "bartlett", "tukey", "top_hat"] | None = Field(
        default=None, description="Spectral apodization/tapering window (-f-taper)")
    interchan_dedispersion: bool = Field(
        default=False, description="Remove inter-channel dispersion delays (-K)")
    fft_length: str | None = Field(
        default=None, pattern=r"^(\d+|min|minX\d+|\d+:\d+)$",
        description="Override optimal transform length: nfft, 'min', 'minX<k>', or nfft:nsmear (-x)")
    dynamic_response: str | None = Field(
        default=None, description="Load dynamic response from a PSRFITS file (-dyn_resp)")
    zap_rfi: bool = Field(
        default=False, description="Apply time-variable narrow-band RFI filter during convolution (-R)")
    calibrator_database: str | None = Field(
        default=None,
        description="Calibrator database created by pac for phase-coherent matrix convolution (-pac)")
    coherent_derotation: bool = Field(
        default=False, description="Enable phase-coherent Faraday rotation correction (-derotate)")
    rotation_measure: float | None = Field(
        default=None, description="Faraday rotation measure used for coherent correction (-rm)")
    fft_bench: bool = Field(
        default=False, description="Use benchmark data to choose the optimal FFT length (-fft-bench)")

    # -- source -------------------------------------------------------------
    bandwidth_mhz: float | None = Field(
        default=None, description="Override the bandwidth in MHz (-B)")
    frequency_mhz: float | None = Field(
        default=None, description="Override the centre frequency in MHz (-f)")
    telescope: str | None = Field(
        default=None, description="Override the telescope name (-k)")
    source_name: str | None = Field(
        default=None, description="Override the source name (-N)")

    # -- clock / time -------------------------------------------------------
    clock_offset_s: float | None = Field(
        default=None, description="Adjust clock by offset seconds (-C)")
    start_mjd: float | None = Field(
        default=None, description="Set the start MJD of the observation (-m)")

    # -- RFI removal (spectral kurtosis) -----------------------------------
    sk_zap: bool = Field(
        default=False, description="Apply spectral kurtosis (SK) based RFI mitigation (-skz)")
    sk_omit_outliers: bool = Field(
        default=False, description="Omit SK outlier samples from later SK calculations (-skz_omit)")
    nosk_too: bool = Field(
        default=False, description="Also produce the un-zapped version of the output (-noskz_too)")
    sk_m: str | None = Field(
        default=None, description="Samples to integrate for SK statistics, comma-separated list (-skzm)")
    sk_noverlap: str | None = Field(
        default=None, description="SK oversampling factor; must evenly divide skzm (-skzover)")
    sk_std_devs: str | None = Field(
        default=None, description="Number of std deviations for SK excisions, comma-separated (-skzs)")
    sk_chan_start: int | None = Field(
        default=None, ge=0, description="First channel where signal is expected for SK (-skz_start)")
    sk_chan_end: int | None = Field(
        default=None, ge=0, description="Last channel where signal is expected for SK (-skz_end)")
    sk_no_fscr: bool = Field(
        default=False, description="Do not use the SKDetector Fscrunch feature (-skz_no_fscr)")
    sk_no_tscr: bool = Field(
        default=False, description="Do not use the SKDetector Tscrunch feature (-skz_no_tscr)")
    sk_no_ft: bool = Field(
        default=False, description="Do not use the SKDetector despeckeler (-skz_no_ft)")
    sk_nthreads: int | None = Field(
        default=None, ge=1, description="CPU threads for the spectral kurtosis filterbank (-skzn)")
    sk_fold: bool = Field(
        default=False, description="Fold the SKFilterbank output (-sk_fold)")

    # -- cyclic spectroscopy ------------------------------------------------
    plfb_nbin: int | None = Field(
        default=None, ge=1, description="Create a phase-locked filterbank with nbin phase bins (-G)")
    cyclic_nchan: int | None = Field(
        default=None, ge=1, description="Form cyclic spectra with N channels per input channel (-cyclic)")
    cyclic_oversample: int | None = Field(
        default=None, ge=1,
        description="Use M times as many lags to improve cyclic channel isolation; 4 is recommended "
                    "(-cyclicoversample)")

    # -- detection ----------------------------------------------------------
    npol: int | None = Field(
        default=None, ge=0, le=4,
        description="Output polarisation type: 0=P,Q; 1=PP+QQ; 2=PP,QQ; 3=(PP+QQ)^2; 4=PP,QQ,PQ,QP (-d)")
    ndim: int | None = Field(
        default=None, ge=1, le=8, description="[experimental] ndim of output when npol=4 (-n)")
    fourth_moment: bool = Field(
        default=False, description="Compute fourth-order moments of the electric field (-4)")

    # -- folding ------------------------------------------------------------
    folding_period_s: float | None = Field(
        default=None, gt=0, description="Fold at a constant period in seconds (-c)")
    reference_epoch: str | None = Field(
        default=None, description="Reference epoch (MJD) for phase=0 when -c is used (-cepoch)")
    reference_phase: float | None = Field(
        default=None, description="Reference phase of the rising edge of bin zero (-p)")
    predictor: str | None = Field(
        default=None, description="Phase predictor file used for folding (-P)")
    predictors_file: str | None = Field(
        default=None, description="File of phase predictors used for folding (-w)")
    additional_pulsars: list[str] = Field(
        default=[], max_length=16,
        description="Additional pulsar names to fold simultaneously (-X, repeatable)")
    asynchronous_fold: bool = Field(
        default=False, description="Fold on CPU while processing on GPU (-asynch-fold)")

    # -- time division ------------------------------------------------------
    single_archive: bool = Field(
        default=False, description="Output a single archive with multiple integrations (-A)")
    single_pulse: bool = Field(
        default=False, description="Create single-pulse sub-integrations (-s)")
    integration_turns: int | None = Field(
        default=None, ge=1, description="Create integrations of N spin periods (-turns)")
    integration_length_s: float | None = Field(
        default=None, gt=0, description="Create integrations of the given duration in seconds (-L)")
    integration_reference_epoch: str | None = Field(
        default=None,
        description="Start time (MJD) of the first sub-integration when -L is used (-Lepoch)")
    minimum_integration_length_s: float | None = Field(
        default=None, gt=0, description="Minimum integration length written to disk, seconds (-Lmin)")
    fractional_pulses: bool = Field(
        default=False, description="Output partially completed integrations (-y)")

    # -- output archive -----------------------------------------------------
    archive_class: str | None = Field(
        default=None, description="Output archive class name (-a)")
    filename_convention: str | None = Field(
        default=None, description="Multiple-output filename convention (-fname)")
    pdmp_output: bool = Field(
        default=False, description="Output pdmp extras (mean/variance) (-Y)")
    dynamic_extensions: bool = Field(
        default=True, description="Output dynamic extensions; false emits -no_dyn")
    psrsh_jobs: list[str] = Field(
        default=[], max_length=16, description="psrsh commands run before output (-j, repeatable)")
    psrsh_script: str | None = Field(
        default=None, description="psrsh script run before output (-J a.psh)")

    @model_validator(mode="after")
    def _check_dm_source(self) -> "DedisperseInput":
        if self.ephemeris is None and self.dm_override is None:
            raise ValueError(
                "provide ephemeris (par file, par artifact ID, or pulsar name "
                "for auto-export) or dm_override"
            )
        for attr in self.set_attributes:
            if "=" not in attr:
                raise ValueError(f"set_attributes entries must be 'key=value' (got {attr!r})")
        return self


# Options advertised at the top level of the dedisperse tool. Everything else
# goes through `advanced`: the tool schema shrinks from ~90 documented fields
# to these 12 (about 1/6 of the context) while the full option set stays
# available and typed (the complete list is published as
# pulsar://docs/dspsr_options, generated from DedisperseInput).
DEDISPERSE_TOP_LEVEL: tuple[str, ...] = (
    "input", "ephemeris", "dm_override", "nchan", "nbin", "cuda", "threads",
    "output_format", "root", "output_name", "execution_mode",
)


def _dedisperse_tool_input() -> type[BaseModel]:
    """Compact schema shown to clients; validation still uses DedisperseInput."""
    fields: dict[str, Any] = {}
    for key in DEDISPERSE_TOP_LEVEL:
        info = DedisperseInput.model_fields[key]
        fields[key] = (info.annotation, info)
    fields["advanced"] = (
        dict[str, Any] | None,
        Field(default=None, description=DedisperseInput.model_fields["advanced"].description),
    )
    return create_model("DedisperseToolInput", __config__=FORBID, **fields)


DedisperseToolInput: type[BaseModel] = _dedisperse_tool_input()


RfiScanMethod = Literal["psrchive_median", "spectral_kurtosis", "bandpass"]
RfiZapMethod = Literal[
    "psrchive_median", "spectral_kurtosis", "bandpass",
    "channel_median", "lawn_mow", "snr_cutoff", "mean_offset", "tfzap",
]


class RfiScanInput(BaseModel):
    model_config = FORBID
    archive: str
    root: str | None = None
    method: RfiScanMethod = "psrchive_median"
    threshold_sigma: float = Field(default=3.0, ge=0.5, le=20)
    scan_subints: bool = Field(
        default=True,
        description="For multi-sub-integration archives also scan per-subint statistics "
                    "and report bad_subints in statistics.subint_scan")
    generate_plot: bool = True


class RfiAutoMask(BaseModel):
    model_config = FORBID
    method: RfiZapMethod
    threshold_sigma: float = Field(default=3.0, ge=0.5, le=20)
    window: int | None = Field(
        default=None, ge=3, le=501,
        description="Median smoothing window in channels for method=channel_median (paz -R)")


class RfiMask(BaseModel):
    model_config = FORBID
    channels: list[int] | None = Field(default=None, min_length=1, max_length=8192)
    auto: RfiAutoMask | None = None

    @model_validator(mode="after")
    def _check(self) -> "RfiMask":
        if (self.channels is None) == (self.auto is None):
            raise ValueError("provide exactly one of mask channels or auto")
        return self


class RfiZapInput(BaseModel):
    model_config = FORBID
    archive: str
    root: str | None = None
    mask: RfiMask
    output_name: str | None = Field(default=None, max_length=128)
    subints: list[int] | None = Field(
        default=None, min_length=1, max_length=10000,
        description="Zero-weight these sub-integrations (zero-based; paz -w)")
    frequency_ranges_mhz: list[list[float]] = Field(
        default_factory=list, max_length=16,
        description="Zero-weight channels in these [lo, hi] MHz ranges (paz -F); repeated per range")
    edge_percent: float | None = Field(
        default=None, ge=0.0, le=50.0,
        description="Zero-weight this percentage of each band edge (paz -E)")
    variable_baseline: bool = Field(
        default=False, description="Remove variable baseline before/with zapping (paz -b)")
    negative_dropouts: float | None = Field(
        default=None, gt=0.0,
        description="Zero-weight sub-integrations with negative dropouts above this cutoff (paz -o)")

    @model_validator(mode="after")
    def _check_rfi_zap(self) -> "RfiZapInput":
        for pair in self.frequency_ranges_mhz:
            if (len(pair) != 2 or not all(math.isfinite(v) for v in pair)
                    or pair[0] >= pair[1]):
                raise ValueError(
                    f"frequency_ranges_mhz entries must be [lo, hi] with lo < hi, got {pair!r}")
        if self.subints is not None and any(i < 0 for i in self.subints):
            raise ValueError("subints must be non-negative")
        return self


class RfiCleanInput(BaseModel):
    """Robust RFI cleaning: per-bin median/MAD clipping across sub-integrations,
    TSUBINT-weighted averaging to one sub-integration, per-channel
    inverse-variance weights. Input archive is never modified."""
    model_config = FORBID
    archive: str
    root: str | None = None
    threshold_sigma: float = Field(
        default=3.0, ge=0.5, le=20.0,
        description="Clip samples deviating from the per-bin median by more than "
                    "threshold_sigma * 1.4826 * MAD across sub-integrations")
    off_phase_ranges: list[list[float]] = Field(
        default_factory=list, max_length=8,
        description="Off-pulse phase ranges as [start, end] in turns (0-1), e.g. "
                    "[[0.0, 0.38], [0.47, 1.0]]; empty = auto-detect from the profile")
    weighting: Literal["inverse_variance", "uniform"] = Field(
        default="inverse_variance",
        description="Per-channel weight scheme from the cleaned off-pulse noise")
    zero_channels: list[int] = Field(
        default_factory=list, max_length=8192,
        description="Channels to force to zero weight (e.g. rfi_scan suggested_mask.channels)")
    output_name: str | None = Field(default=None, max_length=128)
    generate_plot: bool = Field(
        default=True,
        description="Also render a before/after pulse-profile comparison plot artifact")
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_rfi_clean(self) -> "RfiCleanInput":
        for pair in self.off_phase_ranges:
            if (len(pair) != 2 or not all(math.isfinite(v) for v in pair)
                    or not (0.0 <= pair[0] < pair[1] <= 1.0)):
                raise ValueError(
                    "off_phase_ranges entries must be [start, end] with "
                    f"0 <= start < end <= 1, got {pair!r}")
        if any(i < 0 for i in self.zero_channels):
            raise ValueError("zero_channels must be non-negative")
        return self


class ProfileStandardizeInput(BaseModel):
    model_config = FORBID
    archive: str
    root: str | None = None
    align: Literal["profile", "peak", "none"] = "profile"
    smooth: bool = False
    nbin: int | None = Field(default=None, ge=1, le=1048576)
    output_name: str | None = Field(default=None, max_length=128)


class ProfileMeasureInput(BaseModel):
    """Measure profile metrics; optionally render a plot.

    `plot_type="profile"` / `"phase_frequency"` use psrplot's headless PNG
    device. `plot_type="subbands"` renders matplotlib subband panels
    (summed profile strip over an afmhot phase-frequency image) either as
    one combined figure grid (`plot_layout="combined"`) or as one figure per
    subband (`plot_layout="separate"`), in PNG or PDF.
    """

    model_config = FORBID
    archive: str
    root: str | None = None
    standard_profile: str | None = None
    metrics: list[str] = Field(default=["snr", "width"], max_length=5)
    generate_plot: bool = True
    plot_type: Literal["profile", "phase_frequency", "subbands", "polarization"] = "profile"
    compare_archive: str | None = Field(
        default=None,
        description="Optional second archive to compare against `archive` "
                    "(normalized profile overlay + difference profile + phase-frequency "
                    "difference map plots).")
    plot_archives: list[str] | None = Field(
        default=None, min_length=1, max_length=256,
        description="Archives for multi-subband plots: artifact IDs, relative paths, "
                    "glob patterns under the read roots (e.g. 'subbands/*.ar'), or a "
                    "directory under a read root. Defaults to [archive].")
    plot_layout: Literal["combined", "separate"] = Field(
        default="combined",
        description="'combined' draws all subbands as panels in one figure grid; "
                    "'separate' writes one figure file per subband.")
    plot_format: Literal["png", "pdf", "svg"] = Field(
        default="png", description="Output format for subband/polarization/compare plots.")
    plot_norm: Literal["raw", "percentile", "robust-z", "freq-z"] = Field(
        default="raw",
        description="phase-frequency image scaling: raw autoscale, 1/99.9 percentile "
                    "limits, per-channel phase z-scores (robust-z), or narrowband "
                    "spectral z-scores (freq-z).")
    plot_n_subbands: int | None = Field(
        default=None, ge=1, le=64,
        description="Split each archive's frequency channels into this many equal "
                    "subband panels (default: one panel per archive).")
    plot_shared_scale: bool = Field(
        default=False,
        description="Use one common colour scale across all subband panels.")
    plot_overlay_weights: bool = Field(
        default=False,
        description="Plot each subband's normalized channel weights in a strip "
                    "beside its phase-frequency image.")
    plot_phase_range: list[float] | None = Field(
        default=None, min_length=2, max_length=2,
        description="Zoom phase range [start, end] in turns (0..1) for profile plots.")
    plot_off_phase_range: list[float] | None = Field(
        default=None, min_length=2, max_length=2,
        description="Off-pulse phase range [start, end] in turns (0..1): shaded "
                    "on profile panels and used for the S/N noise estimate.")
    plot_output_name: str | None = Field(
        default=None, max_length=128,
        description="Basename for subband/polarization/compare plot files.")
    plot_dpi: int = Field(default=150, ge=50, le=600,
                          description="Raster DPI for matplotlib plot output.")
    plot_annotate: bool = Field(
        default=True,
        description="Annotate subband profile panels with S/N and FWHM.")

    @model_validator(mode="after")
    def _check_subband_plot(self) -> "ProfileMeasureInput":
        sub_only = {"plot_archives", "plot_layout", "plot_norm", "plot_n_subbands",
                    "plot_shared_scale", "plot_overlay_weights"}
        shares_sub = {"plot_format", "plot_phase_range", "plot_off_phase_range",
                      "plot_output_name", "plot_dpi", "plot_annotate"}
        if self.plot_type != "subbands":
            used = sorted(sub_only & set(self.model_fields_set))
            if used:
                raise ValueError(
                    f"{', '.join(used)} only apply with plot_type='subbands'")
        if (self.plot_type not in ("subbands", "polarization")
                and self.compare_archive is None):
            used = sorted(shares_sub & set(self.model_fields_set))
            if used:
                raise ValueError(
                    f"{', '.join(used)} only apply with plot_type='subbands'/'polarization' "
                    "or compare_archive")
        for name, rng in (("plot_phase_range", self.plot_phase_range),
                          ("plot_off_phase_range", self.plot_off_phase_range)):
            if rng is not None:
                lo, hi = rng
                if not (0.0 <= lo < hi <= 1.0):
                    raise ValueError(
                        f"{name} must satisfy 0 <= start < end <= 1 (got {rng})")
        if self.plot_type == "subbands":
            n_inputs = len(self.plot_archives) if self.plot_archives else 1
            total = n_inputs * (self.plot_n_subbands or 1)
            if total > 256:
                raise ValueError(
                    f"subband plot would render {total} panels (limit 256); "
                    "reduce plot_archives or plot_n_subbands")
        return self


class ProfileOptimizeInput(BaseModel):
    """Search period and DM for the maximum profile S/N (pdmp). Offsets/
    ranges/steps follow pdmp's semantics: trials run over
    reference + offset +/- half_range stepping by step; None ranges use
    pdmp's natural defaults. The input archive is read-only; results are
    reported as corrections to apply (no archive is written)."""

    model_config = FORBID
    archive: str
    root: str | None = None
    dm_offset: float = 0.0
    dm_half_range: float | None = Field(default=None, ge=0)
    dm_step: float | None = Field(default=None, gt=0)
    period_ms: float | None = Field(default=None, gt=0)
    period_offset_us: float = 0.0
    period_half_range_us: float | None = Field(default=None, ge=0)
    period_step_us: float | None = Field(default=None, gt=0)
    max_channels: int | None = Field(default=None, ge=1, le=8192)
    max_subints: int | None = Field(default=None, ge=1, le=10000)
    standard_profile: str | None = None
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class SinglePulseAnalyzeInput(BaseModel):
    """Single-pulse analysis (psrspa). At least one analysis mode is
    required: phase-resolved histograms, maximum amplitude in phase range,
    linear-polarization vs PA scatter data, or per-pulse detection. The
    input archive is read-only; all outputs are new text artifacts."""

    model_config = FORBID
    archive: str
    root: str | None = None
    histograms: list[Literal["flux", "poldeg", "polang", "linear", "circular"]] = Field(
        default_factory=list, max_length=5
    )
    find_max_amplitude: bool = False
    scatter_linear_pa: bool = False
    find_pulses: bool = False
    pulse_algorithm: str = "above"
    min_pulse_bins: int | None = Field(default=None, ge=16, le=65536)
    phase_ranges: list[float] | None = Field(default=None, min_length=2, max_length=16)
    hist_bins: int | None = Field(default=None, ge=2, le=10000)
    flux_hist_max: float | None = Field(default=None, gt=0)
    pol_threshold: float | None = Field(default=None, gt=0)
    log_scale: bool = False
    mean_offset: float | None = None
    std_profile: str | None = None
    generate_plot: bool = Field(
        default=False,
        description="Render a single-pulse stack plot (detected pulses overlaid) artifact.")
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_modes(self):
        from ..adapters.psrchive import psrspa_algorithm_ok

        if not (self.histograms or self.find_max_amplitude
                or self.scatter_linear_pa or self.find_pulses):
            raise ValueError(
                "at least one analysis mode is required: histograms, "
                "find_max_amplitude, scatter_linear_pa, or find_pulses"
            )
        if self.find_pulses and (self.histograms or self.find_max_amplitude
                                 or self.scatter_linear_pa):
            raise ValueError(
                "find_pulses is exclusive of the histogram modes: psrspa's -a "
                "pulse finder returns early and silently skips "
                "histograms/find_max_amplitude/scatter"
            )
        if self.phase_ranges:
            vals = self.phase_ranges
            if len(vals) % 2:
                raise ValueError("phase_ranges must be flattened min,max pairs (even count)")
            for i in range(0, len(vals), 2):
                lo, hi = vals[i], vals[i + 1]
                if not (0.0 <= lo < hi <= 1.0):
                    raise ValueError(f"invalid phase range [{lo}, {hi}]: need 0 <= min < max <= 1")
        if self.find_pulses and not psrspa_algorithm_ok(self.pulse_algorithm):
            raise ValueError(
                f"pulse_algorithm {self.pulse_algorithm!r} is not an allowed psrspa "
                "algorithm (above/consecutive/cumulative/set/exponential/normal/minimum, "
                "optionally ':option=value' pairs)"
            )
        return self


class RotationMeasureFitInput(BaseModel):
    """Fit the rotation measure (rmfit). Prerequisite: calibrated data
    (pac), tscrunched and dedispersed. At least one method is required;
    brute_force and rm_range are mutually exclusive (rm_range gives explicit
    search bounds min,max,steps, brute_force uses rmfit's auto bounds).
    quadratic_window / quadratic_per_bin are the Noutsos+2008 pulse phase
    windows in turns (0..1)."""

    model_config = FORBID
    archive: str
    root: str | None = None
    brute_force: bool = False
    rm_range: list[float] | None = Field(default=None, min_length=3, max_length=3)
    refine: bool = False
    quadratic_window: list[float] | None = Field(default=None, min_length=2, max_length=2)
    quadratic_per_bin: list[float] | None = Field(default=None, min_length=2, max_length=2)
    threshold_sigma: float | None = Field(default=None, gt=0)
    rm_max_upper: float | None = Field(default=None, ge=0)
    rm_per_dm: float | None = Field(default=None, gt=0)
    rm_initial: float | None = None
    save_rm_archive: bool = False
    output_name: str | None = Field(default=None, max_length=128)
    generate_plot: bool = Field(
        default=False,
        description="Render a PA vs lambda^2 RM fit plot artifact.")
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_methods(self):
        if not (self.brute_force or self.rm_range or self.refine
                or self.quadratic_window or self.quadratic_per_bin):
            raise ValueError(
                "at least one RM estimation method is required: brute_force, "
                "rm_range, refine, quadratic_window, or quadratic_per_bin"
            )
        if self.brute_force and self.rm_range:
            raise ValueError("brute_force and rm_range are mutually exclusive")
        if self.rm_range is not None:
            lo, hi, steps = self.rm_range
            if not lo < hi:
                raise ValueError(f"rm_range min must be < max (got {lo}, {hi})")
            if not (float(steps).is_integer() and 2 <= steps <= 100000):
                raise ValueError(f"rm_range steps must be an integer in [2, 100000] (got {steps})")
        for name in ("quadratic_window", "quadratic_per_bin"):
            window = getattr(self, name)
            if window is not None and not (0.0 <= window[0] < window[1] <= 1.0):
                raise ValueError(f"{name} must be 0 <= x1 < x2 <= 1 (phase turns), got {window}")
        return self


class PolarizationCalibrateInput(BaseModel):
    """Polarimetric/flux calibration with pac. Exactly one calibration
    source: `calibrators` (PolnCal / FluxCal-On / FluxCal-Off scans, matched
    against the observation per pac's criteria) or `model` (a pcm/pacv
    solution archive applied directly). The *_match flags only RELAX pac's
    default matching criteria (each disables that criterion). The input
    archive is read-only; the calibrated archive is a new artifact."""

    model_config = FORBID
    archive: str
    root: str | None = None
    calibrators: list[str] | None = Field(default=None, min_length=1, max_length=64)
    model: str | None = None
    model_type: Literal["singleaxis", "polar", "reception"] = "singleaxis"
    flux_calibration: bool = True
    match_time: bool = True
    match_coordinates: bool = True
    match_instrument: bool = True
    match_frequency: bool = True
    match_bandwidth: bool = True
    allow_opposite_sideband: bool = False
    match_sequence: Literal["any", "before", "after"] = "any"
    per_channel_matching: bool = False
    fscrunch_to_cal: bool = False
    gain_normalize: bool = False
    output_name: str | None = Field(default=None, max_length=128)
    generate_plot: bool = Field(
        default=False,
        description="Render a polarization profile plot of the calibrated archive.")
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_source(self):
        sources = [s for s in (self.calibrators, self.model) if s]
        if len(sources) != 1:
            raise ValueError(
                "provide exactly one calibration source: calibrators (list of "
                "calibrator scan archives) or model (pcm/pacv solution archive)"
            )
        return self


class CalibratorDatabaseInput(BaseModel):
    """Build a pac calibrator database summary (database.txt) from calibrator
    archive scans. The files are indexed by their header metadata (time,
    position, frequency, receiver); pac later matches pulsar observations
    against these entries. pac identifies calibrator files by extension, so
    every listed file must have one."""

    model_config = FORBID
    calibrators: list[str] = Field(min_length=1, max_length=64)
    root: str | None = None
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class ProfileStabilityInput(BaseModel):
    """Profile stability study with psrstability: `archives` are per-sub-int
    chunk archives (e.g. produced by archive_split with per_subint=1); the
    first `turns` chunks are aggregated into a running mean, and every
    further chunk then emits one averaged-profile artifact — so
    n_profiles = n_archives - turns. `form_invariant` builds the invariant
    (Stokes-invariant) profile, `preserve_time_resolution` skips the final
    tscrunch."""

    model_config = FORBID
    archives: list[str] = Field(min_length=1, max_length=128)
    root: str | None = None
    turns: int = Field(default=10, ge=1)
    form_invariant: bool = False
    preserve_time_resolution: bool = False
    output_name: str | None = Field(default=None, max_length=128)
    generate_plot: bool = Field(
        default=True,
        description="Render a running-profile heatmap and noise-vs-index plot.")
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class ProfilePcaInput(BaseModel):
    """Principal-component analysis of sub-integration profile differences
    with psrpca: the archive is matched against `standard_profile`, the
    difference profiles are decomposed, and the products (difference
    archive, eigenvector archive, eigenvalues/decomposition/covariance
    tables) are committed as artifacts."""

    model_config = FORBID
    archive: str
    standard_profile: str
    root: str | None = None
    generate_plot: bool = Field(
        default=True,
        description="Render eigenvalue and decomposition plots when tables parse.")
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class DynamicSpectraInput(BaseModel):
    """Per-pulse flux dynamic spectrum with psrflux: each sub-integration is
    matched against `standard_profile` and its per-channel flux density is
    written as an ASCII table (isub, ichan, time, freq, flux, flux_err).
    `align` selects whether the standard is aligned to each profile
    separately (`per_profile`) or not fitted at all (`none`)."""

    model_config = FORBID
    archive: str
    standard_profile: str
    root: str | None = None
    align: Literal["default", "per_profile", "none"] = "default"
    output_name: str | None = Field(default=None, max_length=128)
    generate_plot: bool = Field(
        default=True,
        description="Render a dynamic-spectrum heatmap (time vs frequency) artifact.")
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class ArchiveSplitInput(BaseModel):
    """Split an archive into multiple archive artifacts with psrsplit:
    `per_subint` (-n) groups sub-integrations per output file, `per_channel`
    (-c) groups frequency channels (at least one must be given; remainders
    at the tail are allowed — the last file just holds fewer). The input
    archive is read-only; every chunk becomes a new artifact."""

    model_config = FORBID
    archive: str
    root: str | None = None
    per_subint: int | None = Field(default=None, ge=1)
    per_channel: int | None = Field(default=None, ge=1)
    strip_extensions: bool = False
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_chunking(self):
        if self.per_subint is None and self.per_channel is None:
            raise ValueError(
                "provide at least one of per_subint (sub-integrations per "
                "output file) or per_channel (channels per output file)"
            )
        return self


class ArchiveCompareInput(BaseModel):
    """Compare two archives with psrdiff: reduced chi^2 of `archive`
    measured against `reference` (bin-by-bin profile difference). Optional
    pre-scrunching brings mismatched dimensions down to a common shape
    (-p polarizations, -f channels, -t sub-integrations)."""

    model_config = FORBID
    archive: str
    reference: str
    root: str | None = None
    weighted: bool = True
    per_polarization: bool = False
    pscrunch: bool = False
    fscrunch: bool = False
    tscrunch: bool = False
    generate_plot: bool = Field(
        default=True,
        description="Render a normalized profile overlay + difference plot artifact.")
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class ProfileSmoothInput(BaseModel):
    """Denoise a profile archive with psrsmooth's adaptive filters: `sinc`
    (Fourier-domain, keeps the strongest harmonics; the same filter is
    applied to all polarizations) or `wavelet` (-W, family/order via
    wavelet_type, e.g. UD8/D4/B103; cutoff = keep components above
    wavelet_cutoff * sqrt(2*ln(nbin)) sigma). The smoothed archive is a
    new artifact."""

    model_config = FORBID
    archive: str
    root: str | None = None
    method: Literal["sinc", "wavelet"] = "sinc"
    wavelet_type: str = Field(default="UD8", pattern=r"^[HDBU][A-Z0-9]{1,5}$")
    wavelet_cutoff: float = Field(default=1.3, gt=0)
    normalize: bool = False
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class RvmFitInput(BaseModel):
    """Fit the rotating vector model (RVM) to the position-angle swing of a
    polarimetric archive with psrmodel (requires full-Stokes data: npol>=4,
    or a calibrated archive with recoverable Q/U). The archive is
    tscrunched/fscrunched internally and its PA curve is corrected to
    infinite frequency using the header RM. Phase ranges ("deg0:deg1") are
    in pulse-longitude degrees; include/exclude select the constrained
    bins, opm marks orthogonally-polarized-mode ranges. `use_beta` varies
    the impact angle beta instead of the line-of-sight colatitude zeta."""

    model_config = FORBID
    archive: str
    root: str | None = None
    threshold_sigma: float | None = Field(default=None, gt=0)
    guess_smooth_bins: int | None = Field(default=None, ge=1)
    include: list[str] = Field(default=[], max_length=8)
    exclude: list[str] = Field(default=[], max_length=8)
    opm: list[str] = Field(default=[], max_length=8)
    ortho: bool = False
    ml_gain: bool = False
    use_beta: bool = False
    residuals: Literal["none", "psi", "stokes"] = "none"
    generate_plot: bool = Field(
        default=True,
        description="Render a polarization profile with the fitted RVM PA curve "
                    "and PA residuals.")
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_ranges(self) -> "RvmFitInput":
        import re as _re
        ok = _re.compile(r"^-?\d+(\.\d+)?:-?\d+(\.\d+)?$")
        for name in ("include", "exclude", "opm"):
            for r in getattr(self, name):
                if not ok.fullmatch(r):
                    raise ValueError(
                        f"{name} ranges must be 'deg0:deg1' pulse-longitude "
                        f"degrees (got {r!r})"
                    )
        return self


class ToaExtractInput(BaseModel):
    model_config = FORBID
    archive: str
    root: str | None = None
    standard_profile: str
    algorithm: Literal["PGS", "GIS", "PIS", "ZPS", "SIS", "FDM"] = "PGS"
    mjd_range: list[float] | None = Field(default=None, min_length=2, max_length=2)
    freq_range_mhz: list[float] | None = Field(default=None, min_length=2, max_length=2)
    min_snr: float = Field(default=0, ge=0)
    include_snr: bool = False
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check(self) -> "ToaExtractInput":
        if self.mjd_range and self.mjd_range[0] > self.mjd_range[1]:
            raise ValueError("mjd_range must be ascending")
        if self.freq_range_mhz and self.freq_range_mhz[0] > self.freq_range_mhz[1]:
            raise ValueError("freq_range_mhz must be ascending")
        return self


class TimingFitInput(BaseModel):
    model_config = FORBID
    par: str
    tim: str
    root: str | None = None
    backend: Literal["pint", "tempo2"] = "pint"
    fit_params: list[str] | None = Field(default=None, max_length=50)
    weighting: Literal["uniform", "1/sigma^2"] = "1/sigma^2"
    generate_plot: bool = True
    max_iterations: int = Field(default=100, ge=1, le=1000)
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class DiagnoseCheck(StrEnum):
    OUTLIERS = "outliers"
    DM = "dm"
    JUMPS = "jumps"
    REDUCED_CHI2 = "reduced_chi2"
    RESIDUAL_DISTRIBUTION = "residual_distribution"


class TimingDiagnoseInput(BaseModel):
    model_config = FORBID
    par: str
    tim: str
    root: str | None = None
    backend: Literal["pint", "tempo2"] = "pint"
    checks: list[DiagnoseCheck] = Field(default_factory=lambda: list(DiagnoseCheck), max_length=5)
    outlier_sigma: float = Field(default=5, ge=1, le=20)
    generate_plot: bool = True


class ArtifactKindArg(StrEnum):
    ARCHIVE = "archive"
    EPHEMERIS = "ephemeris"
    TIM = "tim"
    PAR = "par"
    PROFILE = "profile"
    MASK = "mask"
    PLOT = "plot"
    RESIDUALS = "residuals"
    LOG = "log"
    CATALOG = "catalog"
    JSON = "json"
    OTHER = "other"


class ArtifactListInput(BaseModel):
    model_config = FORBID
    kind: ArtifactKindArg | None = None
    limit: int = Field(default=50, ge=1, le=500)
    cursor: str | None = None
    created_after: str | None = None


class ArtifactDeleteInput(BaseModel):
    """Delete a workspace artifact: the file is moved to the workspace trash
    area (kept for 7 days, then purged) and dropped from the session index.
    Requires `confirm=true` — this is the only destructive tool in the
    suite. Artifacts that other artifacts reference as a provenance parent
    cannot be deleted until the descendants are deleted."""

    model_config = FORBID
    artifact_id: str = Field(pattern=r"^art_[A-Za-z0-9_-]{8,64}$")
    confirm: bool = False


class PipelineReduceInput(BaseModel):
    """One-call reduction chain: inspect -> fold (dspsr) -> RFI stage selected
    by `rfi_strategy` (default 'scan': measure and report only, NO cleaning —
    pass 'clean' when the user asked for RFI removal, which runs quality-first
    rfi_scan -> rfi_clean with the time axis intact) -> standard profile ->
    measure. Every step returns its intermediate artifact and a per-step
    status; on a step failure the chain stops, completed steps stay available
    in `steps`, and `succeeded` is false — rerun with the same inputs to
    retry. The DM source for folding is one of `pulsar_name` (ephemeris
    auto-exported from the catalogue), `ephemeris` (par file or par artifact
    ID), or `dm` (direct override)."""

    model_config = FORBID
    archive: str
    root: str | None = None
    pulsar_name: str | None = None
    ephemeris: str | None = None
    dm: float | None = Field(default=None, gt=0)
    cuda: str | None = Field(default=None, max_length=32, pattern=r"^\d+(,\d+)*$")
    fold: bool = True
    rfi_strategy: Literal["none", "scan", "clean", "zap"] = Field(
        default="scan",
        description="Default 'scan': rfi_scan measures and reports only, no cleaning (use "
                    "when RFI removal was not requested). Pass 'clean' when the user asked "
                    "for RFI removal: quality-first rfi_scan -> rfi_clean (time-aware "
                    "median/MAD clipping + TSUBINT averaging + inverse-variance weights, "
                    "never tscrunch before cleaning); 'zap' = legacy scan + rfi_zap channel "
                    "zapping; 'none' disables RFI steps")
    rfi_method: RfiZapMethod = "psrchive_median"
    rfi_threshold_sigma: float = Field(default=3.0, ge=0.5, le=20)
    build_standard: bool = True
    measure: bool = True
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_dm_source(self) -> "PipelineReduceInput":
        if self.fold:
            sources = [s for s in (self.pulsar_name, self.ephemeris, self.dm) if s]
            if len(sources) == 0:
                raise ValueError(
                    "fold=true needs a DM source: pulsar_name (ephemeris "
                    "auto-exported), ephemeris (par file or artifact ID), or dm"
                )
        return self


class WorkflowStepInput(BaseModel):
    """One step of a workflow_run chain: a registered tool plus its
    arguments. Any string argument (recursively inside lists/dicts) may
    reference an earlier step's structured result with the placeholder
    `${<step-id>.<dotted.path>}`, e.g. `"${fold.artifact.artifact_id}"` or
    `"${scan.suggested_mask.channels}"`. When the whole string is a
    placeholder the resolved value keeps its JSON type; otherwise it is
    interpolated as text. Wildcard list expansion `${id.path[*].field}`
    resolves to a list of the field over every element (e.g.
    `"${split.archives[*].artifact_id}"`). Optional `when`/`expect` conditions,
    `on_error` strategies and `foreach` batching extend the step."""

    model_config = FORBID
    id: str | None = Field(
        default=None, max_length=32, pattern=r"^[A-Za-z_][A-Za-z0-9_-]*$",
        description="Step name used by later ${id.path} placeholders "
                    "(default: step0, step1, ...)")
    tool: str | None = Field(
        default=None,
        description="Registered tool name to invoke (omit when `steps` is given)")
    args: dict[str, Any] = Field(
        default_factory=dict,
        description="Tool arguments; string values may reference earlier step "
                    "outputs as ${id.path.to.field} or ${id.path[*].field}")
    when: str | None = Field(
        default=None,
        description="Condition evaluated BEFORE the step; when false the step is reported as "
                    "skipped and the chain continues. Syntax: ${id.path} operands with "
                    "== != > >= < <= joined by and/or (left-to-right); a bare placeholder is "
                    'truthy-tested. Example: "${scan.suggested_mask.n_channels} > 0"')
    expect: str | None = Field(
        default=None,
        description="Post-step assertion (same syntax as when, evaluated after the step "
                    "succeeds, with the step's own result in scope); a failing assertion marks "
                    "the step as failed with E_PROCESS_FAILED")
    on_error: Literal["stop", "skip", "retry"] = Field(
        default="stop",
        description="Failure policy: stop (end the workflow, later steps skipped), skip "
                    "(record the failure but continue; the workflow is still considered "
                    "completed), retry (retry the step `retries` extra times, then stop)")
    retries: int = Field(default=1, ge=0, le=5,
                         description="Extra attempts used when on_error=retry (default 1)")
    foreach: str | None = Field(
        default=None,
        description='Placeholder expression resolving to a list (e.g. "${split.archives}" '
                    'or "${split.archives[*].artifact_id}"); the tool is invoked once per '
                    "element with ${<item_var>...} bound to the current element. The step "
                    "result is the list of per-element results (failed entries are null) and "
                    "`items` reports each element; a literal JSON list string like "
                    "'[\"4532\",\"4660\"]' is also accepted")
    item_var: str = Field(
        default="item", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="Name bound to the current foreach element in args placeholders "
                    "(default: item)")
    steps: list["WorkflowSubStepInput"] | None = Field(
        default=None, max_length=50,
        description="Per-item sub-workflow for a foreach step (without `tool`): a list of "
                    "{id?, tool, args?, when?, expect?, on_error?, retries?} steps executed "
                    "sequentially for each element, with ${<item_var>...} and earlier "
                    "substep results visible as placeholders. The outer step result is the "
                    "list of each item's final substep result; all substep artifacts are "
                    "reported. Requires foreach; nesting and foreach inside substeps are "
                    "not supported")
    parallel: bool = Field(
        default=False,
        description="For foreach: run elements concurrently (bounded by max_concurrency). "
                    "Order of `items` and `result` is preserved; with on_error=stop, "
                    "unstarted elements are reported as skipped")
    max_concurrency: int = Field(
        default=8, ge=1, le=64,
        description="Maximum concurrent foreach elements when parallel=true (default 8)")

    @model_validator(mode="after")
    def _check_step_shape(self) -> "WorkflowStepInput":
        if (self.tool is None) == (self.steps is None):
            raise ValueError("provide exactly one of tool or steps")
        if self.steps is not None:
            if self.foreach is None:
                raise ValueError("steps requires foreach (a per-item sub-workflow)")
            if not self.steps:
                raise ValueError("steps must not be empty")
            ids: list[str] = []
            for sub in self.steps:
                if sub.tool == "workflow_run":
                    raise ValueError("workflow_run cannot be called inside substeps")
                if sub.id is not None:
                    if sub.id in ids:
                        raise ValueError(f"duplicate substep id: {sub.id!r}")
                    ids.append(sub.id)
        if self.tool == "workflow_run":
            raise ValueError("workflow_run cannot call itself recursively")
        return self


class WorkflowSubStepInput(BaseModel):
    """One inner step of a foreach sub-workflow (no nested steps/foreach)."""
    model_config = FORBID
    id: str | None = Field(
        default=None, max_length=32, pattern=r"^[A-Za-z_][A-Za-z0-9_-]*$",
        description="Substep name for ${id.path} placeholders within the item")
    tool: str = Field(description="Registered tool name to invoke")
    args: dict[str, Any] = Field(
        default_factory=dict,
        description="Tool arguments; ${<item_var>...} and earlier substep results are available")
    when: str | None = Field(default=None, description="Skip this substep when the condition is false")
    expect: str | None = Field(default=None, description="Post-substep assertion")
    on_error: Literal["stop", "skip", "retry"] = Field(default="stop")
    retries: int = Field(default=1, ge=0, le=5)


WorkflowStepInput.model_rebuild()


class WorkflowRunInput(BaseModel):
    """Run an ordered sequence of tool calls in a single request. Each step's
    structured result is available to later steps through `${id.path}`
    placeholders; long-running step tools are forced to run inline so the
    chain completes deterministically. Composite-tool rule: by default the
    first failure stops the chain (later steps are reported as skipped),
    completed artifacts stay available in `steps`, and `succeeded=false`
    reports exactly which step failed and why. Steps can be conditional
    (`when`), asserted (`expect`), batched over lists (`foreach`, optionally
    `parallel=true` with `max_concurrency`, or a per-item `steps` sub-workflow),
    and can choose an `on_error` policy (stop/skip/retry). The run state is
    persisted as a JSON artifact (`run_artifact`); use workflow_resume to
    continue it. Provide either `steps` or, when executing a plan returned by
    plan_processing, just its `plan_id` (the server expands the stored plan,
    avoiding a copy of the full step list)."""

    model_config = FORBID
    steps: list[WorkflowStepInput] = Field(default_factory=list, max_length=20)
    plan_id: str | None = Field(
        default=None, max_length=64, pattern=r"^plan_[A-Za-z0-9_-]+$",
        description="Handle returned by plan_processing; expands the stored "
                    "plan into steps (mutually exclusive with steps)")
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_steps(self) -> "WorkflowRunInput":
        if self.plan_id and self.steps:
            raise ValueError("pass either steps or plan_id, not both")
        if not self.plan_id and not self.steps:
            raise ValueError("provide steps or plan_id")
        ids: list[str] = []
        for i, step in enumerate(self.steps):
            if step.id is None:
                step.id = f"step{i}"
            if step.id in ids:
                raise ValueError(f"duplicate workflow step id: {step.id!r}")
            ids.append(step.id)
        return self


class RunPlanInput(BaseModel):
    """Execute a plan returned by plan_processing via its plan_id (small-model
    friendly alias of workflow_run(plan_id=...))."""

    model_config = FORBID
    plan_id: str = Field(
        max_length=64, pattern=r"^plan_[A-Za-z0-9_-]+$",
        description="plan_id returned by plan_processing")
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class WorkflowResumeInput(BaseModel):
    """Resume a persisted workflow_run from where it stopped: re-runs the step
    that failed and every step skipped because the chain stopped, reusing the
    stored results of completed steps (so placeholders keep working). Optional
    `step_args` merges new arguments into specific steps before resuming (e.g.
    fix a parameter of the failed step). The resumed run commits a new state
    artifact with the same run_id."""

    model_config = FORBID
    state_artifact: str = Field(
        description="The workflow_run run_artifact ID (art_...) or a path to the saved state JSON")
    root: str | None = None
    step_args: dict[str, dict[str, Any]] | None = Field(
        default=None, max_length=20,
        description="Mapping step-id -> arguments merged into that step's args before resuming")
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class PlanFeatures(BaseModel):
    """Explicit request features for plan_processing. Every flag is tri-state:
    unset (null) means "infer from `request`"; true/false override the wording.
    Passing the flags explicitly is more reliable than keyword matching."""

    model_config = FORBID
    rfi_clean: bool | None = Field(
        default=None, description="Remove RFI: rfi_scan -> rfi_clean; false = no cleaning steps")
    rfi_scan: bool | None = Field(
        default=None, description="Include a read-only rfi_scan diagnosis step")
    multi_subband: bool | None = Field(
        default=None, description="Data is split over subbands (per-subband parallel plan)")
    time_accumulate: bool | None = Field(
        default=None, description="Time-accumulate to one sub-integration")
    per_channel: bool | None = Field(
        default=None, description="Also produce per-channel archives")
    comparison: bool | None = Field(
        default=None, description="Also produce before/after comparison products")
    merge_files: bool | None = Field(
        default=None, description="Merge several archives (single-tool request)")
    convert: bool | None = Field(
        default=None, description="Convert the archive format (single-tool request)")
    split: bool | None = Field(
        default=None, description="Split the archive (single-tool request)")
    search_mode: bool | None = Field(
        default=None, description="Search-mode PRESTO pipeline (rfifind -> prepdata -> "
                                  "accelsearch -> single_pulse_search -> prepfold)")


class PlanProcessingInput(BaseModel):
    """Produce an executable workflow_run plan (step list with ${id.path}
    placeholders) for a pulsar-processing goal, tailored to the actual input
    data. The planner inspects the input (metadata/dimensions when it is a
    folded archive), infers the pulsar name from the header or filename,
    and returns steps + rationale + validation checkpoints. With goal="auto"
    and request=<the user's original wording>, it fuzzy-matches vague Chinese/
    English phrasing (e.g. 消干扰 / 弄干净 / 合并子带出成品) to a canonical goal
    and recommended workflow (quality-first RFI by default). Read-only: it
    does not run any processing."""

    model_config = FORBID
    goal: Literal["auto", "fold", "reduce", "timing", "polarization", "single_pulse",
                  "stability", "rfi_scan", "rfi_clean", "search_mode"] = Field(
        default="auto",
        description="Processing goal; 'auto' infers it from request via fuzzy "
                    "natural-language matching (Chinese/English synonyms, vague wording)")
    input: str = Field(
        description="Data file (raw .dada/.fil or folded archive), subband directory "
                    "(for multi-subband plans), or artifact ID")
    request: str | None = Field(
        default=None, max_length=4000,
        description="Original user request in natural language (may be vague/colloquial, "
                    "Chinese or English). Used for fuzzy intent matching when goal='auto' "
                    "and to attach recommended-workflow guidance for explicit goals")
    features: PlanFeatures | None = Field(
        default=None,
        description="Explicit request features (recommended when the request is clear); "
                    "unset flags are inferred from `request`")
    root: str | None = None
    pulsar_name: str | None = Field(
        default=None, description="Pulsar name; inferred from the archive header or filename when omitted")
    ephemeris: str | None = Field(
        default=None, description=".par path/artifact or pulsar name to fold/timing with")
    dm: float | None = Field(default=None, gt=0, description="Explicit DM override for folding / "
                                                              "single-DM search; omit for blind DM search")
    dm_min: float = Field(default=0.0, ge=0, description="Blind DM search lower bound (search_mode)")
    dm_max: float = Field(default=500.0, gt=0, description="Blind DM search upper bound (search_mode)")
    dm_step: float | None = Field(default=None, gt=0, description="Blind DM step (search_mode; "
                                                                  "auto from the data header when omitted)")
    nchan: int | None = Field(default=None, ge=1, le=8192,
                              description="Output channels for folding (default 1024)")
    nbin: int | None = Field(default=None, ge=1, le=1048576,
                             description="Phase bins for folding (default 1024)")
    cuda: str | None = Field(default=None, max_length=32, pattern=r"^\d+(,\d+)*$",
                             description="CUDA device list for GPU folding (-cuda)")
    calibrators: list[str] | None = Field(
        default=None, max_length=64,
        description="Polarization goal: PolnCal/FluxCal calibrator files (alternative to model)")
    model: str | None = Field(
        default=None, description="Polarization goal: pcm/pacv solution archive (alternative to calibrators)")


class QualityCheckInput(BaseModel):
    """Assess the processing quality of an archive (and optional standard
    profile / par / tim): measures S/N, channel/sub-integration dimensions,
    RFI outlier fraction, checks DM consistency against a par and TOA counts.
    Returns metrics, issues (info/warning/error) and concrete next-step
    recommendations. Read-only: creates no artifacts."""

    model_config = FORBID
    archive: str = Field(description="Archive file or artifact ID to assess")
    root: str | None = None
    standard_profile: str | None = Field(
        default=None, description="Optional standard profile: adds a template chi^2 comparison")
    par: str | None = Field(
        default=None, description="Optional .par file/artifact: checks DM consistency with the header")
    tim: str | None = Field(
        default=None, description="Optional .tim file/artifact: checks TOA count and format")
    generate_plot: bool = Field(
        default=True,
        description="Render a compact quality-summary plot artifact.")


class ToaMergeInput(BaseModel):
    """Merge TEMPO-format .tim files (paths or TIM artifact IDs) into one
    .tim artifact, sorted by MJD (stable). Input files are read-only."""

    model_config = FORBID
    tims: list[str] = Field(min_length=1, max_length=200,
                            description=".tim files (paths under a read root) or TIM artifact IDs to merge")
    root: str | None = None
    sort_by_mjd: bool = Field(default=True, description="Sort the merged TOAs by MJD (stable)")
    output_name: str | None = Field(default=None, max_length=128)


class PipelineTimingInput(BaseModel):
    """Multi-archive timing pipeline: ephemeris export (or given par) ->
    standard profile (given, or built from the first archive) -> pat TOA
    extraction for every archive -> merged .tim -> timing_fit ->
    timing_diagnose. Per-archive TOA failures are reported and tolerated while
    at least one archive yields TOAs; the merged tim, post-fit par, fit
    statistics, residual artifacts and diagnostics are returned."""

    model_config = FORBID
    archives: list[str] = Field(min_length=1, max_length=200,
                                description="Folded archive files or artifact IDs (one per epoch)")
    root: str | None = None
    pulsar_name: str | None = Field(default=None, description="Pulsar name (for ephemeris export when ephemeris is omitted)")
    ephemeris: str | None = Field(default=None, description=".par path/artifact or pulsar name (exported)")
    standard_profile: str | None = Field(
        default=None, description="Standard profile shared by all archives; built from the first archive when omitted")
    toa_algorithm: Literal["PGS", "GIS", "PIS", "ZPS", "SIS", "FDM"] = "PGS"
    min_snr: float = Field(default=0, ge=0)
    include_snr: bool = False
    backend: Literal["pint", "tempo2"] = "pint"
    fit_params: list[str] | None = Field(default=None, max_length=50)
    weighting: Literal["uniform", "1/sigma^2"] = "1/sigma^2"
    max_iterations: int = Field(default=100, ge=1, le=1000)
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_ephemeris(self) -> "PipelineTimingInput":
        if not self.ephemeris and not self.pulsar_name:
            raise ValueError(
                "provide ephemeris (par path/artifact or pulsar name) or pulsar_name")
        return self


class CompareTimingModelsInput(BaseModel):
    """Fit the same par/tim with PINT and tempo2 separately and compare the
    fitted parameters and residuals."""

    model_config = FORBID
    par: str = Field(description="Initial timing model .par (path or par artifact ID)")
    tim: str = Field(description="TOA .tim file (path or tim artifact ID)")
    root: str | None = None
    fit_params: list[str] | None = Field(default=None, max_length=50,
                                         description="Parameters to fit (default: the par's FIT flags)")
    weighting: Literal["uniform", "1/sigma^2"] = "1/sigma^2"
    max_iterations: int = Field(default=100, ge=1, le=1000)
    generate_plot: bool = True
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class SessionSummaryInput(BaseModel):
    """Summarize the current session: artifacts grouped by kind with their
    provenance tool/parents, the latest reusable products (archive, standard
    profile, ephemeris/par, tim, mask, plot, workflow state), recent tool
    calls from the call journal, and rule-based next-step suggestions."""

    model_config = FORBID
    limit: int = Field(default=100, ge=1, le=500,
                       description="Maximum number of recent artifacts to list (counts cover all artifacts)")
    include_calls: bool = Field(default=True, description="Include the most recent tool calls")


class JobGetInput(BaseModel):
    model_config = FORBID
    job_id: str = Field(pattern=r"^job_[A-Za-z0-9_-]{8,64}$")
    wait_s: float = Field(
        default=0.0, ge=0.0, le=600.0,
        description="Block up to this many seconds for a queued/working job to finish "
                    "before returning; 0 returns the current state immediately")


class JobCancelInput(BaseModel):
    model_config = FORBID
    job_id: str = Field(pattern=r"^job_[A-Za-z0-9_-]{8,64}$")
    force: bool = False


# ---------------------------------------------------------------------------
# PRESTO search-mode pipeline inputs
# ---------------------------------------------------------------------------

class PrestoRfifindInput(BaseModel):
    """PRESTO rfifind: build a time/frequency RFI mask for search-mode raw
    data (.fil filterbank or .fits PSRFITS)."""

    model_config = FORBID
    input: str = Field(description="Search-mode raw data: .fil (SIGPROC filterbank) "
                                   "or .fits (PSRFITS) file or artifact ID")
    root: str | None = None
    time_s: float | None = Field(default=None, ge=0.05, le=60.0,
                                 description="Integration block length in seconds (-time); "
                                             "PRESTO default when omitted")
    blocks: int | None = Field(default=None, ge=2, le=10000,
                               description="Number of blocks for statistics (-blocks)")
    clip_sigma: float | None = Field(default=None, ge=0.0, le=100.0,
                                     description="Time-domain clipping sigma (-clip; 0 disables)")
    zerodm: bool = Field(default=False, description="Subtract the mean of all channels (zero-DM removal)")
    threads: int | None = Field(default=None, ge=1, le=64, description="OpenMP threads (-ncpus)")
    plot_format: Literal["png", "pdf"] = Field(
        default="png", description="Mask plot format: png (default) or pdf; .ps is kept only "
                                   "when keep_ps=true or conversion is unavailable")
    keep_ps: bool = Field(default=False, description="Also keep the original PRESTO .ps plot artifact "
                                                     "(default: PNG/PDF only; PS is kept automatically if "
                                                     "conversion is unavailable)")
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class PrestoPrepdataInput(BaseModel):
    """PRESTO prepdata: dedisperse and convert search-mode raw data into a
    floating-point time series (.dat) plus metadata (.inf) for accelsearch /
    single_pulse_search / prepfold."""

    model_config = FORBID
    input: str = Field(description="Search-mode raw data: .fil or .fits file/artifact")
    root: str | None = None
    dm: float = Field(gt=0, description="Dispersion measure for dedispersion (pc cm^-3)")
    mask: str | None = Field(default=None, description="rfifind .mask artifact/path to apply")
    downsamp: int | None = Field(default=None, ge=1, le=1024,
                                 description="Average this many samples (-downsamp)")
    numout: int | None = Field(default=None, ge=1,
                               description="Output length in samples (-numout; pads if the input is shorter)")
    shorts: bool = Field(default=False, description="Write 16-bit shorts (.sdat) instead of floats (-shorts)")
    barycenter: bool = Field(default=False, description="Barycenter with classic tempo (-nobary when false, default)")
    zerodm: bool = Field(default=False, description="Remove zero-DM signal (-zerodm)")
    threads: int | None = Field(default=None, ge=1, le=64, description="OpenMP threads (-ncpus)")
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class PrestoAccelsearchInput(BaseModel):
    """PRESTO accelsearch: Fourier-domain periodic/acceleration search on a
    dedispersed time series (.dat/.sdat + .inf), producing candidate tables."""

    model_config = FORBID
    dat: str = Field(description="Dedispersed time series (.dat/.sdat) artifact or path")
    inf: str | None = Field(default=None, description="Matching .inf artifact/path; required when "
                                                      "dat is an artifact ID (sibling .inf is auto-used for paths)")
    root: str | None = None
    numharm: int = Field(default=8, ge=1, le=32, description="Number of harmonics summed (-numharm)")
    zmax: int = Field(default=0, ge=0, le=1200,
                      description="Max |Fourier frequency derivative| search in bins (-zmax; 0 = no acceleration search)")
    wmax: int = Field(default=0, ge=0, le=4000, description="Max second frequency derivative bins (-wmax)")
    sigma: float = Field(default=2.0, ge=1.0, le=30.0, description="Candidate cutoff in sigma (-sigma)")
    rlo: float | None = Field(default=None, ge=0, description="Lowest Fourier frequency bin (-rlo)")
    rhi: float | None = Field(default=None, ge=0, description="Highest Fourier frequency bin (-rhi)")
    flo: float | None = Field(default=None, ge=0, description="Lowest frequency in Hz (-flo)")
    fhi: float | None = Field(default=None, ge=0, description="Highest frequency in Hz (-fhi)")
    threads: int | None = Field(default=None, ge=1, le=64, description="OpenMP threads (-ncpus)")
    noharmpolish: bool = Field(default=False, description="Disable harmonic polishing (-noharmpolish)")
    noharmremove: bool = Field(default=False, description="Keep harmonically related candidates (-noharmremove)")
    output_name: str | None = Field(default=None, max_length=128,
                                    description="Stem used for staged input and output names")
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class PrestoSinglePulseSearchInput(BaseModel):
    """PRESTO single_pulse_search.py: search a dedispersed time series for
    single pulses (output .singlepulse table + structured events)."""

    model_config = FORBID
    dat: str = Field(description="Dedispersed time series (.dat/.sdat) artifact or path")
    inf: str | None = Field(default=None, description="Matching .inf artifact/path; required when "
                                                      "dat is an artifact ID")
    root: str | None = None
    threshold: float = Field(default=5.0, ge=1.0, le=50.0, description="Detection threshold in sigma (-t)")
    maxwidth_s: float | None = Field(default=None, gt=0, description="Max boxcar width in seconds (-m)")
    fast: bool = Field(default=False, description="Use faster de-trending (-f)")
    nobadblocks: bool = Field(default=False, description="Do not discard bad blocks (-b)")
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO


class PrestoPrefoldInput(BaseModel):
    """PRESTO prepfold: fold search-mode raw data (.fil/.fits) or a time
    series at a known period or an accelsearch candidate, producing a folded
    .pfd archive, .bestprof statistics and a PS plot."""

    model_config = FORBID
    input: str = Field(description="Search-mode raw data (.fil/.fits) or dedispersed time series (.dat/.sdat)")
    root: str | None = None
    dm: float | None = Field(default=None, ge=0, description="Dispersion measure (-dm)")
    period_s: float | None = Field(default=None, gt=0, description="Spin period in seconds (-p)")
    period_dot: float | None = Field(default=None, description="Period derivative s/s (-pd)")
    period_dotdot: float | None = Field(default=None, description="Second period derivative s/s^2 (-pdd)")
    accel_file: str | None = Field(default=None, description="Binary candidate file (.cand artifact "
                                                           "from presto_accelsearch accel_file_artifact)")
    accel_cand: int | None = Field(default=None, ge=1, description="1-based candidate number in accel_file (-accelcand)")
    inf: str | None = Field(default=None, description="Metadata .inf artifact/path matching the "
                                                     "accelsearch time series (required with accel_file artifacts; "
                                                     "prepfold reads <accel-base>.inf for candidate metadata)")
    mask: str | None = Field(default=None, description="rfifind .mask artifact/path (-mask)")
    nbin: int | None = Field(default=None, ge=8, le=2048, description="Profile phase bins (-n)")
    nsub: int | None = Field(default=None, ge=1, le=256, description="Frequency subbands (-nsub; must divide nchan)")
    npart: int | None = Field(default=None, ge=1, le=4096, description="Number of time integrations (-npart)")
    topocentric: bool = Field(default=True, description="Fold topocentrically (-topo); false uses classic tempo barycentering")
    zerodm: bool = Field(default=False, description="Remove zero-DM signal (-zerodm)")
    search: bool = Field(default=True, description="Optimize period/pdot/DM around the starting guess; false adds -nosearch")
    threads: int | None = Field(default=None, ge=1, le=64, description="OpenMP threads (-ncpus)")
    output_name: str | None = Field(default=None, max_length=128)
    plot_format: Literal["png", "pdf"] = Field(
        default="png", description="Candidate diagnostic plot format: png (default) or pdf; .ps is "
                                   "kept only when keep_ps=true or conversion is unavailable")
    keep_ps: bool = Field(default=False, description="Also keep the original PRESTO .ps candidate plot "
                                                     "artifact (default: PNG/PDF only; PS is kept automatically "
                                                     "if conversion is unavailable)")
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_source(self) -> "PrestoPrefoldInput":
        has_period = self.period_s is not None
        has_cand = self.accel_file is not None or self.accel_cand is not None
        if has_cand and (self.accel_file is None or self.accel_cand is None):
            raise ValueError("accel_file and accel_cand must be given together")
        if has_period and has_cand:
            raise ValueError("provide either period_s (+period_dot) or accel_file+accel_cand, not both")
        if not has_period and not has_cand:
            raise ValueError("provide period_s (+period_dot) or accel_file+accel_cand")
        return self


class PrestoCandidatePlotInput(BaseModel):
    """Generate a candidate diagnostic image from a PRESTO folded candidate
    (.pfd and/or .bestprof artifact/path). Reuses PRESTO's .pfd.ps candidate
    plot (converted to PNG/PDF with Ghostscript + pdftoppm) when present;
    otherwise renders the best profile and statistics with matplotlib."""

    model_config = FORBID
    pfd: str | None = Field(default=None, description="PRESTO folded candidate .pfd artifact or path")
    bestprof: str | None = Field(default=None, description="PRESTO .bestprof artifact or path")
    root: str | None = None
    title: str | None = Field(default=None, max_length=200, description="Optional plot title override")
    plot_format: Literal["png", "pdf"] = Field(default="png", description="Output image format")
    dpi: int = Field(default=150, ge=60, le=400, description="Raster resolution for PNG")
    output_name: str | None = Field(default=None, max_length=128)
    execution_mode: ExecutionMode = ExecutionMode.AUTO

    @model_validator(mode="after")
    def _check_input(self) -> "PrestoCandidatePlotInput":
        if not self.pfd and not self.bestprof:
            raise ValueError("provide pfd and/or bestprof")
        return self


class SearchModeProcessInput(BaseModel):
    """One-call PRESTO search-mode pipeline. With `dm`: single-DM targeted search
    (rfifind -> prepdata -> accelsearch -> single_pulse_search -> prepfold). Without
    `dm`: blind DM search (rfifind -> prepsubband over dm_min..dm_max/dm_step ->
    per-DM accelsearch + single_pulse_search -> aggregate candidates by sigma ->
    prepfold the best candidate at its DM). Input is .fil/.fits."""

    model_config = FORBID
    input: str = Field(description="Search-mode raw data: .fil or .fits file/artifact")
    root: str | None = None
    dm: float | None = Field(default=None, gt=0,
                             description="Known dispersion measure for a single-DM targeted search; "
                                         "omit for blind DM search over dm_min..dm_max")
    dm_min: float = Field(default=0.0, ge=0,
                          description="Blind DM search lower bound (pc cm^-3)")
    dm_max: float = Field(default=500.0, gt=0,
                          description="Blind DM search upper bound (pc cm^-3)")
    dm_step: float | None = Field(default=None, gt=0,
                                  description="Blind DM trial spacing; auto from the data header "
                                              "(DDplan-style) when omitted")
    nsub: int | None = Field(default=None, ge=1, le=4096,
                             description="prepsubband subbands (-nsub; PRESTO default when omitted)")
    downsamp: int | None = Field(default=None, ge=1, le=128,
                                 description="prepsubband time averaging factor (-downsamp)")
    max_dm_trials: int = Field(default=2000, ge=1, le=10000,
                               description="Safety cap on the number of DM trials (auto step is "
                                           "coarsened to stay under it; explicit dm_step over the "
                                           "cap is rejected)")
    workers: int | None = Field(default=None, ge=1, le=64,
                                description="Parallel DM-trial workers for blind search "
                                            "(default: limits.max_threads)")
    use_rfifind: bool = Field(default=True, description="Run rfifind first and pass its mask to prepdata/prepsubband/prepfold")
    time_s: float | None = Field(default=None, ge=0.05, le=60.0,
                                 description="rfifind block length in seconds (-time)")
    numharm: int = Field(default=8, ge=1, le=32, description="Harmonics summed in accelsearch (-numharm)")
    zmax: int = Field(default=0, ge=0, le=1200, description="Max Fourier fd search bins (-zmax); 0 = no accel")
    wmax: int = Field(default=0, ge=0, le=4000, description="Max Fourier fdd search bins (-wmax)")
    sigma: float = Field(default=2.0, ge=1.0, le=30.0, description="accelsearch candidate cutoff (-sigma)")
    search_single_pulse: bool = Field(default=True, description="Also run single_pulse_search.py")
    singlepulse_threshold: float = Field(default=5.0, ge=1.0, le=50.0,
                                         description="Single-pulse detection threshold in sigma (-t)")
    fold_best: bool = Field(default=True, description="Fold the best accelsearch candidate with prepfold")
    top_candidate: int = Field(default=1, ge=1, le=100,
                               description="1-based rank of the accelsearch candidate to fold (sorted by sigma)")
    nbin: int | None = Field(default=None, ge=8, le=2048, description="prepfold profile bins (-n)")
    nsub: int | None = Field(default=None, ge=1, le=256, description="prepfold frequency subbands (-nsub)")
    npart: int | None = Field(default=None, ge=1, le=4096, description="prepfold time integrations (-npart)")
    topocentric: bool = Field(default=True, description="Fold topocentrically (-topo)")
    fold_search: bool = Field(default=False,
                              description="Let prepfold optimize period/pdot/DM around the candidate; "
                                          "false adds -nosearch (fast, default)")
    threads: int | None = Field(default=None, ge=1, le=64, description="OpenMP threads")
    output_name: str | None = Field(default=None, max_length=128)
    plot_format: Literal["png", "pdf"] = Field(
        default="png", description="Mask/candidate plot format: png (default) or pdf; .ps is kept "
                                   "only when keep_ps=true or conversion is unavailable")
    keep_ps: bool = Field(default=False, description="Also keep PRESTO .ps plot artifacts; default "
                                                     "outputs PNG/PDF only (PS kept automatically when "
                                                     "conversion is unavailable)")
    execution_mode: ExecutionMode = ExecutionMode.AUTO
