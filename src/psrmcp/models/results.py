"""Output models for all 45 tools (TOOLS.md section 5 output schemas)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .common import (
    ArtifactRef,
    ErrorBody,
    CatalogMeta,
    CatalogRecord,
    JobRef,
    Provenance,
    WarningInfo,
)

FORBID = ConfigDict(extra="forbid")


class ToolResult(BaseModel):
    """Base for synchronous completed results."""

    model_config = FORBID
    result_type: Literal["completed"] = "completed"

    def summarize(self) -> str:
        return ""


class Dimensions(BaseModel):
    model_config = FORBID
    nsubint: int = Field(ge=0)
    nchan: int = Field(ge=0)
    npol: int = Field(ge=0)
    nbin: int = Field(ge=0)


class EnvironmentServerInfo(BaseModel):
    model_config = FORBID
    name: str
    version: str
    mcp_protocol_version: str


class WorkspaceInfo(BaseModel):
    model_config = FORBID
    root: str
    free_bytes: int = Field(ge=0)
    quota_bytes: int = Field(ge=0)


class LimitsInfo(BaseModel):
    model_config = FORBID
    max_threads: int = Field(ge=1)
    max_input_bytes: int = Field(ge=0)
    max_output_bytes: int = Field(ge=0)
    job_timeout_s: int = Field(ge=1)


class EnvironmentResult(ToolResult):
    server: EnvironmentServerInfo
    backends: dict[str, Any]
    data_roots: list[str]
    workspace: WorkspaceInfo
    catalog: CatalogMeta | None = None
    limits: LimitsInfo
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        ok = [n for n, b in self.backends.items() if isinstance(b, dict) and b.get("available")]
        missing = [n for n, b in self.backends.items() if isinstance(b, dict) and not b.get("available")]
        lines = [f"**Server** {self.server.name} v{self.server.version} (MCP {self.server.mcp_protocol_version})"]
        if ok:
            lines.append(f"**Available backends**: {', '.join(sorted(ok))}")
        if missing:
            lines.append(f"**Unavailable backends**: {', '.join(sorted(missing))} — run scripts/install_pulsar_stack.sh to install")
        lines.append(f"**Data roots**: {', '.join(self.data_roots) if self.data_roots else '(not configured)'}")
        return "\n".join(lines)


class FoundFile(BaseModel):
    model_config = FORBID
    root: str
    relative_path: str
    size_bytes: int = Field(ge=0)
    mtime: str
    detected_format: Literal["psrfits", "psrarchive", "sigproc", "par", "tim", "dada", "unknown"]


class DataFindResult(ToolResult):
    files: list[FoundFile]
    count: int = Field(ge=0)
    truncated: bool
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        head = [f"{self.count} files" + (" (truncated)" if self.truncated else "")]
        for f in self.files[:10]:
            head.append(f"- `{f.relative_path}` ({f.detected_format}, {f.size_bytes} bytes)")
        if self.count > 10:
            head.append(f"... and {self.count - 10} more")
        return "\n".join(head)


class CatalogSearchResult(ToolResult):
    records: list[CatalogRecord]
    count: int = Field(ge=0)
    next_cursor: str | None = None
    catalog: CatalogMeta
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"{self.count} matching records (catalog v{self.catalog.version}, {self.catalog.mode.value})"]
        for r in self.records[:10]:
            line = f"- **{r.name}** P0={r.p0_s:.6f}s DM={r.dm:.2f} ({r.ra_deg:.3f}, {r.dec_deg:.3f})"
            if r.extra_fields:
                line += " " + " ".join(f"{k}={v}" for k, v in r.extra_fields.items())
            lines.append(line)
        if self.count > 10:
            lines.append(f"... and {self.count - 10} more")
        return "\n".join(lines)


class CatalogGetResult(ToolResult):
    record: CatalogRecord
    ephemeris_available: bool
    catalog: CatalogMeta
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        r = self.record
        return (
            f"**{r.name}**\n"
            f"- P0 = {r.p0_s:.9f} s, DM = {r.dm:.3f} pc cm^-3\n"
            f"- Position = ({r.ra_deg:.5f} deg, {r.dec_deg:.5f} deg)\n"
            f"- Binary: {'yes (' + (r.binary_model or '?') + ')' if r.binary else 'no'}\n"
            f"- Ephemeris exportable: {'yes' if self.ephemeris_available else 'no'}"
        )


class EphemerisExportResult(ToolResult):
    artifact: ArtifactRef
    format: Literal["tempo1", "tempo2"]
    warnings: list[WarningInfo] = Field(default_factory=list)
    provenance: Provenance

    def summarize(self) -> str:
        return f"Generated {self.format} ephemeris: `{self.artifact.artifact_id}`"


class SourceInfo(BaseModel):
    model_config = FORBID
    name: str
    ra_deg: float | None = None
    dec_deg: float | None = None


class ObservationInfo(BaseModel):
    model_config = FORBID
    telescope: str | None = None
    receiver: str | None = None
    backend: str | None = None
    start_mjd: float | None = None
    end_mjd: float | None = None
    duration_s: float | None = None
    freq_mhz: float | None = None
    bandwidth_mhz: float | None = None


class TimingInfo(BaseModel):
    model_config = FORBID
    dm: float | None = None
    rm: float | None = None
    period_s: float | None = None
    ephemeris_present: bool = False


class EphemerisPointer(BaseModel):
    model_config = FORBID
    artifact_id: str
    source_name: str | None = None
    format: str | None = None


class IntegrationRow(BaseModel):
    """One sub-integration of an archive (psrstat subint loop). mjd/duration
    are not exposed per sub-integration by the installed psrstat and stay
    None until a source becomes available."""
    model_config = FORBID
    index: int = Field(ge=0)
    mjd: float | None = None
    duration_s: float | None = None
    snr: float | None = None
    nbin: int | None = None
    nchan: int | None = None
    freq_mhz: float | None = None


class ArchiveInspectResult(ToolResult):
    input: dict[str, Any] | None = None
    format: str
    format_version: str | None = None
    source: SourceInfo
    observation: ObservationInfo
    dimensions: Dimensions
    timing: TimingInfo | None = None
    ephemeris: EphemerisPointer | None = None
    integrations: list[IntegrationRow] | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)
    provenance: Provenance

    def summarize(self) -> str:
        s, o, d = self.source, self.observation, self.dimensions
        lines = [
            f"**{s.name}** — {self.format}",
            f"- Dimensions: nsub={d.nsubint} nchan={d.nchan} npol={d.npol} nbin={d.nbin}",
        ]
        if o.telescope:
            lines.append(f"- Telescope: {o.telescope}" + (f" / {o.backend}" if o.backend else ""))
        if o.start_mjd is not None:
            lines.append(f"- MJD {o.start_mjd:.4f} - {o.end_mjd:.4f}" if o.end_mjd else f"- MJD {o.start_mjd:.4f}")
        if o.freq_mhz is not None:
            lines.append(f"- Frequency: {o.freq_mhz:.1f} MHz (BW {o.bandwidth_mhz} MHz)" if o.bandwidth_mhz
                         else f"- Frequency: {o.freq_mhz:.1f} MHz")
        if self.timing:
            t = self.timing
            if t.dm is not None:
                lines.append(f"- DM: {t.dm:.4f}" + (f", P = {t.period_s*1000:.3f} ms" if t.period_s else ""))
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class ArchiveConvertResult(ToolResult):
    artifact: ArtifactRef
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        return f"Conversion complete: `{self.artifact.artifact_id}` ({self.artifact.format}, {self.artifact.size_bytes} bytes)"


class ArchiveMergeResult(ToolResult):
    artifact: ArtifactRef
    n_inputs: int = Field(ge=2)
    dimensions: Dimensions
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        d = self.dimensions
        return (f"Merged {self.n_inputs} archives -> `{self.artifact.artifact_id}` "
                f"(nsub={d.nsubint} nchan={d.nchan} nbin={d.nbin})")


class ArchiveTransformResult(ToolResult):
    artifact: ArtifactRef
    dimensions: Dimensions
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        d = self.dimensions
        lines = [f"Transform complete: `{self.artifact.artifact_id}` "
                 f"(nsub={d.nsubint} nchan={d.nchan} npol={d.npol} nbin={d.nbin})"]
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class ArchiveEditResult(ToolResult):
    artifact: ArtifactRef | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines: list[str] = []
        if self.values:
            lines.append("Queried values (input archive, pre-edit):")
            lines += [f"- {k} = {v}" for k, v in self.values.items()]
        if self.artifact is not None:
            lines.append(f"Edited archive written: `{self.artifact.artifact_id}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines) or "No query results."


class DedisperseResult(ToolResult):
    """dspsr folding result. `artifact` is the primary output archive;
    `artifacts` lists every archive the run produced (time-division options
    such as single_pulse, --turns, -L or --nsub write one file per group)."""
    artifact: ArtifactRef
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    dm_used: float = Field(ge=0)
    dimensions: Dimensions
    duration_s: float = Field(ge=0)
    log_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        d = self.dimensions
        lines = [f"Dedispersion complete: `{self.artifact.artifact_id}`, DM = {self.dm_used:.4f} pc cm^-3",
                 f"- Dimensions: nsub={d.nsubint} nchan={d.nchan} npol={d.npol} nbin={d.nbin}",
                 f"- Took {self.duration_s:.1f}s"]
        extra = [a for a in self.artifacts if a.artifact_id != self.artifact.artifact_id]
        if extra:
            lines.append(f"- Output files: {len(self.artifacts)} (also: "
                         + ", ".join(a.artifact_id for a in extra[:8])
                         + (" ..." if len(extra) > 8 else "") + ")")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class SuggestedMask(BaseModel):
    model_config = FORBID
    channels: list[int] = Field(default_factory=list)
    fraction: float = Field(ge=0, le=1)
    n_channels: int = Field(ge=0)


class RfiScanResult(ToolResult):
    suggested_mask: SuggestedMask
    statistics: dict[str, Any]
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        m = self.suggested_mask
        pct = f"{m.fraction * 100:.1f}%"
        lines = [f"Suggested mask: {m.n_channels} bad channels ({pct})"]
        if m.channels:
            show = m.channels[:20]
            lines.append("- Channels: " + ",".join(str(c) for c in show) + (" ..." if len(m.channels) > 20 else ""))
        sub = self.statistics.get("subint_scan") or {}
        if sub.get("bad_subints"):
            show_sub = sub["bad_subints"][:20]
            lines.append("- Bad subints: " + ",".join(str(c) for c in show_sub)
                         + (" ..." if len(sub["bad_subints"]) > 20 else ""))
        return "\n".join(lines)


class RfiZapResult(ToolResult):
    artifact: ArtifactRef
    n_channels_zapped: int = Field(ge=0)
    zapped_fraction: float = Field(ge=0, le=1)
    n_profiles_zapped: int = Field(default=0, ge=0)
    algorithm: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        if self.algorithm and self.n_channels_zapped == 0:
            if self.n_profiles_zapped:
                return (f"RFI zapping complete: `{self.artifact.artifact_id}`, "
                        f"{self.algorithm} zero-weighted {self.n_profiles_zapped} profiles")
            if self.algorithm not in ("channel_mask", "psrchive_median"):
                return (f"RFI zapping complete: `{self.artifact.artifact_id}`, "
                        f"applied {self.algorithm}")
        return (f"RFI zapping complete: `{self.artifact.artifact_id}`,"
                f"zapped {self.n_channels_zapped} channels ({self.zapped_fraction * 100:.1f}%)")


class RfiCleanWeights(BaseModel):
    model_config = FORBID
    min: float | None = None
    median: float | None = None
    max: float | None = None
    n_zero: int = Field(ge=0)
    n_channels: int = Field(ge=0)


class RfiCleanResult(ToolResult):
    artifact: ArtifactRef
    n_subints_in: int = Field(ge=0)
    threshold_sigma: float
    off_mode: str
    off_bins: int = Field(ge=0)
    weighting: str
    zero_channels: list[int] = Field(default_factory=list)
    weights: RfiCleanWeights
    median_keep_fraction: float | None = None
    min_keep_fraction: float | None = None
    noise_median: float | None = None
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        keep = (f", keep={self.median_keep_fraction:.1%}"
                if self.median_keep_fraction is not None else "")
        plot = f", before/after plot `{self.plot_artifact}`" if self.plot_artifact else ""
        return (f"RFI clean complete: `{self.artifact.artifact_id}` "
                f"(nsub {self.n_subints_in} -> 1, nchan={self.weights.n_channels}, "
                f"zero={self.weights.n_zero}{keep}){plot}")


class ProfileStandardizeResult(ToolResult):
    artifact: ArtifactRef
    nbin: int = Field(ge=1)
    snr: float | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        snr = f", S/N = {self.snr:.1f}" if self.snr is not None else ""
        return f"Standardized profile written: `{self.artifact.artifact_id}` (nbin={self.nbin}{snr})"


class WidthInfo(BaseModel):
    model_config = FORBID
    fwhm_bins: float | None = None
    fwhm_deg: float | None = None
    fwhm_ms: float | None = None


class MeasureMetrics(BaseModel):
    model_config = FORBID
    snr: float | None = None
    width: WidthInfo | None = None
    flux_mjy: float | None = None
    polarization: dict[str, Any] | None = None
    dm: float | None = None


class ProfileMeasureResult(ToolResult):
    metrics: MeasureMetrics
    plot_artifact: str | None = None
    plot_artifacts: list[str] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        m = self.metrics
        parts = []
        if m.snr is not None:
            parts.append(f"S/N = {m.snr:.1f}")
        if m.width:
            if m.width.fwhm_ms is not None:
                parts.append(f"FWHM = {m.width.fwhm_ms:.3f} ms")
            elif m.width.fwhm_bins is not None:
                parts.append(f"FWHM = {m.width.fwhm_bins:.1f} bins")
        if m.flux_mjy is not None:
            parts.append(f"flux = {m.flux_mjy:.2f} mJy")
        return "Profile measurement: " + (", ".join(parts) if parts else "no metrics available")


class ProfileOptimizeResult(ToolResult):
    """Best period/DM found by the S/N search (pdmp). Values are best-effort
    parses of pdmp's text output; a None field means the label was not found
    in this pdmp build's output (see warnings)."""

    best_period_ms: float | None = None
    period_error_ms: float | None = None
    best_dm: float | None = None
    dm_error: float | None = None
    best_snr: float | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        parts: list[str] = []
        if self.best_period_ms is not None:
            parts.append(f"P = {self.best_period_ms:.6f} ms"
                         + (f" +/- {self.period_error_ms:.2g} ms" if self.period_error_ms is not None else ""))
        if self.best_dm is not None:
            parts.append(f"DM = {self.best_dm:.4f} pc cm^-3"
                         + (f" +/- {self.dm_error:.2g}" if self.dm_error is not None else ""))
        if self.best_snr is not None:
            parts.append(f"S/N = {self.best_snr:.1f}")
        lines = ["Period/DM optimization: " + (", ".join(parts) if parts else "no best-fit values parsed")]
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class MaxAmplitudeRow(BaseModel):
    """One entry of psrspa's <prefix>_maxamp.dat (GSL-compatible layout):
    the highest-amplitude phase bin inside the requested bin range for one
    sub-integration. bin_min/bin_max/max_bin are phase bin indices."""
    model_config = FORBID
    archive_file: str
    subint: int = Field(ge=0)
    bscrunch_factor: int = Field(ge=1)
    bin_min: int = Field(ge=0)
    bin_max: int = Field(ge=0)
    max_bin: int = Field(ge=0)
    max_amplitude: float
    b_sigma: float | None = None


class SinglePulseRow(BaseModel):
    """One detected single pulse (psrspa <prefix>_pulses.dat): flux is in
    the archive's amplitude units, phase/width in phase bins."""
    model_config = FORBID
    archive_file: str
    subint: int = Field(ge=0)
    flux: float
    phase: float
    width_bins: float = Field(ge=0)
    bscrunch_factor: int = Field(ge=1)


class SinglePulseAnalyzeResult(ToolResult):
    """Single-pulse analysis outputs (psrspa). psrspa writes one histogram
    file per phase bin in the requested range (hundreds to thousands of
    files), so they are bundled into a single text artifact with
    `# >>> <filename>` section headers. Pulse / max-amplitude rows are
    parsed and returned inline."""

    histograms_artifact: ArtifactRef | None = None
    n_histogram_files: int = 0
    pulses_artifact: ArtifactRef | None = None
    pulses: list[SinglePulseRow] = Field(default_factory=list)
    max_amplitudes: list[MaxAmplitudeRow] = Field(default_factory=list)
    plot_artifact: str | None = None
    plot_artifacts: list[str] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines: list[str] = []
        if self.pulses:
            fluxes = [p.flux for p in self.pulses]
            lines.append(
                f"Single-pulse analysis: {len(self.pulses)} pulses detected, "
                f"flux {min(fluxes):.4g} - {max(fluxes):.4g}"
            )
        elif self.max_amplitudes:
            amps = [m.max_amplitude for m in self.max_amplitudes]
            lines.append(
                f"Single-pulse analysis: {len(self.max_amplitudes)} max-amplitude "
                f"entries, amplitude {min(amps):.4g} - {max(amps):.4g}"
            )
        elif self.histograms_artifact is not None:
            lines.append(
                f"Single-pulse analysis: {self.n_histogram_files} phase-bin histogram file(s)"
            )
        else:
            lines.append("Single-pulse analysis: no outputs parsed")
        if self.histograms_artifact is not None:
            lines.append(f"- histograms: `{self.histograms_artifact.artifact_id}` (bundled text)")
        if self.pulses_artifact is not None:
            lines.append(f"- pulses: `{self.pulses_artifact.artifact_id}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class RotationMeasureFitResult(ToolResult):
    """RM fit results (rmfit). Values are best-effort parses of rmfit's text
    output; a None field means the corresponding method was not run or its
    label was not found (see warnings). rm_archive carries the input with
    per-sub-int auxiliary RM applied (only when save_rm_archive=true)."""

    best_rm: float | None = None
    best_rm_error: float | None = None
    search_rm: float | None = None
    search_rm_error: float | None = None
    refined_rm: float | None = None
    converged_iterations: int | None = None
    chi2_reduced: float | None = None
    rm_archive: ArtifactRef | None = None
    data_artifacts: list[ArtifactRef] = Field(default_factory=list)
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        parts: list[str] = []
        if self.refined_rm is not None:
            parts.append(f"refined RM = {self.refined_rm:.3f} rad/m^2")
        if self.best_rm is not None:
            parts.append(f"best RM = {self.best_rm:.3f} rad/m^2"
                         + (f" +/- {self.best_rm_error:.2g}" if self.best_rm_error is not None else ""))
        if self.search_rm is not None:
            parts.append(f"search RM = {self.search_rm:.3f} rad/m^2"
                         + (f" +/- {self.search_rm_error:.2g}" if self.search_rm_error is not None else ""))
        if self.converged_iterations is not None:
            parts.append(f"converged in {self.converged_iterations} iterations")
        if self.chi2_reduced is not None:
            parts.append(f"reduced chi^2 = {self.chi2_reduced:.3f}")
        lines = ["Rotation measure fit: " + ("; ".join(parts) if parts else "no RM values parsed")]
        if self.rm_archive is not None:
            lines.append(f"- RM-corrected archive: `{self.rm_archive.artifact_id}`")
        for a in self.data_artifacts:
            lines.append(f"- data table: `{a.artifact_id}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class CalibratorDatabaseEntry(BaseModel):
    """One line of a pac calibrator database.txt (header metadata of one
    calibrator archive; filename is relative to the database directory)."""
    model_config = FORBID
    filename: str
    obs_type: str
    ra_str: str
    dec_str: str
    mjd: str
    bandwidth_mhz: float
    freq_mhz: float
    nchan: int | None = None
    instrument: str
    receiver: str


class CalibratorDatabaseResult(ToolResult):
    """pac calibrator database summary (database.txt artifact + parsed
    entries). pac writes one entry per calibrator archive found; obs_type is
    pac's classification from the archive header (PolnCal, FluxCal-On,
    FluxCal-Off, ...)."""
    model_config = FORBID
    database_artifact: ArtifactRef
    n_calibrators: int = Field(ge=0)
    entry_types: dict[str, int] = Field(default_factory=dict)
    entries: list[CalibratorDatabaseEntry] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [
            f"Calibrator database: {self.n_calibrators} entr"
            + ("y" if self.n_calibrators == 1 else "ies")
            + f" -> `{self.database_artifact.artifact_id}`"
        ]
        if self.entry_types:
            types = ", ".join(f"{t}: {n}" for t, n in sorted(self.entry_types.items()))
            lines.append(f"- types: {types}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class PolarizationCalibrateResult(ToolResult):
    """pac calibration result. poln_calibrated/flux_calibrated report which
    stages completed (flux calibration is skipped with a warning when no
    flux calibrator matches or when the source is a model solution without a
    calibrator database)."""
    model_config = FORBID
    calibrated_archive: ArtifactRef
    poln_calibrated: bool
    flux_calibrated: bool
    poln_calibrator_source: str | None = None
    flux_calibrator_source: str | None = None
    mean_sefd_jy: float | None = None
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [
            f"Polarization calibration complete: `{self.calibrated_archive.artifact_id}`",
            f"- poln: {'calibrated' if self.poln_calibrated else 'not applied'}"
            + (f" (from {self.poln_calibrator_source})" if self.poln_calibrator_source else ""),
        ]
        if self.flux_calibrated:
            stage = "calibrated"
            if self.mean_sefd_jy is not None:
                stage += f", mean SEFD = {self.mean_sefd_jy:.4g} Jy"
            lines.append(f"- flux: {stage}"
                         + (f" (from {self.flux_calibrator_source})" if self.flux_calibrator_source else ""))
        else:
            lines.append("- flux: not applied")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class ArchiveSplitResult(ToolResult):
    """psrsplit output: one new archive artifact per chunk. File order
    follows psrsplit's naming (sub-int block index, then channel index
    within the block when per_channel is used)."""
    model_config = FORBID
    archives: list[ArtifactRef]
    n_files: int = Field(ge=1)
    per_subint: int | None = None
    per_channel: int | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"Archive split: {self.n_files} file(s)"]
        chunks = []
        if self.per_subint is not None:
            chunks.append(f"{self.per_subint} sub-int/file")
        if self.per_channel is not None:
            chunks.append(f"{self.per_channel} chan/file")
        if chunks:
            lines.append("- chunking: " + " x ".join(chunks))
        for a in self.archives:
            lines.append(f"- `{a.artifact_id}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class ArchiveCompareResult(ToolResult):
    """psrdiff comparison of two archives: reduced chi^2 of `archive`
    measured bin-by-bin against `reference`. per_polarization is populated
    when per_polarization=True was requested."""
    model_config = FORBID
    reduced_chisq: float | None = None
    weighted: bool = True
    per_polarization: dict[str, float] = Field(default_factory=dict)
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        if self.reduced_chisq is None:
            lines = ["Archive comparison: no chi^2 parsed"]
        else:
            kind = "weighted " if self.weighted else ""
            lines = [f"Archive comparison: {kind}reduced chi^2 = {self.reduced_chisq:.6g}"]
        if self.per_polarization:
            parts = ", ".join(f"pol {p}: {v:.6g}" for p, v in sorted(self.per_polarization.items()))
            lines.append(f"- per polarization: {parts}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class ProfileSmoothResult(ToolResult):
    """psrsmooth output: the denoised archive as a new artifact (pol 0
    adaptively smoothed; with sinc, other polarizations reuse the same
    harmonic filter)."""
    model_config = FORBID
    smoothed_archive: ArtifactRef
    method: str
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"Smoothed archive ({self.method}): `{self.smoothed_archive.artifact_id}`"]
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class RvmFitResult(ToolResult):
    """psrmodel RVM fit: geometry of the emission beam in degrees —
    alpha = magnetic-axis colatitude, beta = impact angle (when use_beta),
    zeta = line-of-sight colatitude (otherwise), psi0 = PA at the magnetic
    meridian, phi0 = longitude of the magnetic meridian."""
    model_config = FORBID
    psi0_deg: float | None = None
    phi0_deg: float | None = None
    alpha_deg: float | None = None
    beta_deg: float | None = None
    zeta_deg: float | None = None
    chisq: float | None = None
    nfree: int | None = None
    reduced_chisq: float | None = None
    residuals_artifact: ArtifactRef | None = None
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        parts = []
        if self.alpha_deg is not None:
            parts.append(f"alpha = {self.alpha_deg:.2f}°")
        if self.beta_deg is not None:
            parts.append(f"beta = {self.beta_deg:.2f}°")
        if self.zeta_deg is not None:
            parts.append(f"zeta = {self.zeta_deg:.2f}°")
        if self.psi0_deg is not None:
            parts.append(f"psi0 = {self.psi0_deg:.2f}°")
        if self.phi0_deg is not None:
            parts.append(f"phi0 = {self.phi0_deg:.2f}°")
        if self.reduced_chisq is not None:
            parts.append(f"reduced chi^2 = {self.reduced_chisq:.4g}")
        lines = ["RVM fit: " + ("; ".join(parts) if parts else "no fit values parsed")]
        if self.residuals_artifact is not None:
            lines.append(f"- residuals: `{self.residuals_artifact.artifact_id}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class ToaSnrStats(BaseModel):
    model_config = FORBID
    min: float | None = None
    median: float | None = None
    max: float | None = None


class ToaExtractResult(ToolResult):
    tim_artifact: ArtifactRef
    n_toas: int = Field(ge=0)
    mjd_range: list[float] | None = Field(default=None, min_length=2, max_length=2)
    snr: ToaSnrStats | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"TOA extraction complete: `{self.tim_artifact.artifact_id}`, {self.n_toas} TOAs"]
        if self.mjd_range:
            lines.append(f"- MJD range: {self.mjd_range[0]:.4f} - {self.mjd_range[1]:.4f}")
        return "\n".join(lines)


class FitStats(BaseModel):
    model_config = FORBID
    n_toas: int = Field(ge=0)
    chi2: float = Field(ge=0)
    dof: int = Field(ge=0)
    reduced_chi2: float = Field(ge=0)
    rms_us: float = Field(ge=0)
    wrms_us: float = Field(ge=0)


class ParameterRow(BaseModel):
    model_config = FORBID
    name: str
    value: float
    uncertainty: float | None = None
    units: str | None = None
    fitted: bool


class TimingFitResult(ToolResult):
    par_artifact: ArtifactRef
    fit: FitStats
    parameters: list[ParameterRow]
    residuals_artifact: str | None = None
    plot_artifacts: list[str] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        f = self.fit
        fitted = [p for p in self.parameters if p.fitted]
        lines = [
            f"Timing fit complete: new par `{self.par_artifact.artifact_id}`",
            f"- {f.n_toas} TOA, chi2 = {f.chi2:.2f} / {f.dof} dof (reduced {f.reduced_chi2:.3f})",
            f"- RMS = {f.rms_us:.2f} us, WRMS = {f.wrms_us:.2f} us",
            f"- Fitted parameters: {', '.join(p.name for p in fitted) if fitted else '(none)'}",
        ]
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class Finding(BaseModel):
    model_config = FORBID
    code: str
    severity: Literal["info", "warning", "error"]
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class DiagnoseSummary(BaseModel):
    model_config = FORBID
    n_toas: int = Field(ge=0)
    reduced_chi2: float | None = None
    rms_us: float | None = None
    n_outliers: int = Field(ge=0)


class TimingDiagnoseResult(ToolResult):
    summary: DiagnoseSummary
    findings: list[Finding]
    plots: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        s = self.summary
        lines = [
            f"Diagnosis complete: {s.n_toas} TOA, "
            + (f"reduced chi2 = {s.reduced_chi2:.3f}, " if s.reduced_chi2 is not None else "")
            + (f"RMS = {s.rms_us:.2f} us" if s.rms_us is not None else ""),
            f"- Outliers: {s.n_outliers}",
        ]
        for f in self.findings:
            icon = {"info": "-", "warning": "⚠", "error": "✗"}[f.severity]
            lines.append(f"- {icon} [{f.code}] {f.message}")
        for r in self.recommendations:
            lines.append(f"- Recommendation: {r}")
        return "\n".join(lines)


class ArtifactListResult(ToolResult):
    artifacts: list[ArtifactRef]
    count: int = Field(ge=0)
    next_cursor: str | None = None

    def summarize(self) -> str:
        lines = [f"{self.count} artifacts"]
        for a in self.artifacts[:15]:
            lines.append(f"- `{a.artifact_id}` {a.kind.value} {a.format} ({a.size_bytes} bytes)")
        return "\n".join(lines)


class ArtifactDeleteResult(ToolResult):
    """Deletion confirmation: the artifact was moved to the workspace trash
    area (kept for 7 days) and dropped from the session index."""
    model_config = FORBID
    artifact_id: str
    kind: str
    size_bytes: int = Field(ge=0)
    trashed: bool = True
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        kb = self.size_bytes / 1024
        size = f"{kb:.1f} KiB" if kb < 1024 else f"{kb / 1024:.1f} MiB"
        return f"Deleted `{self.artifact_id}` ({self.kind}, {size}) -> trash (kept 7 days)"


class PipelineStepStatus(str, Enum):
    OK = "ok"
    SKIPPED = "skipped"
    FAILED = "failed"


class PipelineStepReport(BaseModel):
    """One step of the pipeline_reduce chain, with the artifact it produced
    (when it completed) and the reason for a skip/failure."""
    model_config = FORBID
    step: str
    status: PipelineStepStatus
    artifact_id: str | None = None
    detail: str | None = None
    duration_s: float = Field(default=0.0, ge=0)


class PipelineReduceResult(ToolResult):
    """Composite reduction: the artifact chain plus per-step statuses.
    `succeeded=false` means a step failed and the chain stopped early — the
    completed steps remain usable and the same inputs can be retried."""
    model_config = FORBID
    succeeded: bool
    final_archive: ArtifactRef | None = None
    standard_profile: ArtifactRef | None = None
    rfi_report_artifact: str | None = None
    measure_metrics: MeasureMetrics | None = None
    measure_plot_artifact: str | None = None
    steps: list[PipelineStepReport] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [
            "Reduction pipeline: " + ("complete" if self.succeeded else "STOPPED at a failed step")
        ]
        for s in self.steps:
            mark = {"ok": "✓", "skipped": "-", "failed": "✗"}[s.status.value]
            line = f"- {mark} {s.step}"
            if s.artifact_id:
                line += f" -> `{s.artifact_id}`"
            if s.detail:
                line += f" ({s.detail})"
            lines.append(line)
        m = self.measure_metrics
        if m is not None and m.snr is not None:
            lines.append(f"- final S/N = {m.snr:.1f}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class JobGetResult(ToolResult):
    job: JobRef

    def summarize(self) -> str:
        j = self.job
        line = f"Job `{j.job_id}`: {j.status.value} ({j.phase}, progress {j.progress:.0%})"
        if j.error:
            line += f"\n- Error: [{j.error.code}] {j.error.message}"
        return line


class JobCancelResult(ToolResult):
    job: JobRef

    def summarize(self) -> str:
        return f"Job `{self.job.job_id}` status: {self.job.status.value}"


class ProfileStabilityResult(ToolResult):
    """psrstability output: one averaged-profile artifact per chunk beyond
    `turns` (n_profiles = n_archives - turns)."""
    model_config = FORBID
    profiles: list[ArtifactRef]
    n_profiles: int = Field(ge=0)
    turns: int = Field(ge=1)
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"Profile stability: {self.n_profiles} averaged profile(s) "
                 f"(turns={self.turns})"]
        for p in self.profiles:
            lines.append(f"- `{p.artifact_id}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class ProfilePcaResult(ToolResult):
    """psrpca products: difference-profile and eigenvector archives plus the
    eigenvalues / decomposition / covariance text tables. Fields are None
    for products this run did not produce."""
    model_config = FORBID
    diffs_archive: ArtifactRef | None = None
    evecs_archive: ArtifactRef | None = None
    rotated_scaled_archive: ArtifactRef | None = None
    eigenvalues_artifact: str | None = None
    decomposition_artifact: str | None = None
    covariance_artifact: str | None = None
    profiles_artifact: str | None = None
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = ["Profile PCA:"]
        if self.diffs_archive is not None:
            lines.append(f"- difference profiles: `{self.diffs_archive.artifact_id}`")
        if self.evecs_archive is not None:
            lines.append(f"- eigenvectors: `{self.evecs_archive.artifact_id}`")
        if self.eigenvalues_artifact is not None:
            lines.append(f"- eigenvalues: `{self.eigenvalues_artifact}`")
        if self.decomposition_artifact is not None:
            lines.append(f"- decomposition: `{self.decomposition_artifact}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class DynamicSpectraResult(ToolResult):
    """psrflux dynamic spectrum: per-(sub-int, channel) flux densities as a
    text artifact, plus the parsed table summary."""
    model_config = FORBID
    ds_artifact: ArtifactRef
    n_rows: int = Field(ge=0)
    n_subints: int = Field(ge=0)
    n_channels: int = Field(ge=0)
    mjd0: float | None = None
    flux_method: str | None = None
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"Dynamic spectrum: {self.n_rows} rows "
                 f"({self.n_subints} sub-int x {self.n_channels} chan) "
                 f"-> `{self.ds_artifact.artifact_id}`"]
        if self.mjd0 is not None:
            lines.append(f"- MJD0 = {self.mjd0:.6f}")
        if self.flux_method is not None:
            lines.append(f"- flux method: {self.flux_method}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class WorkflowStepStatus(str, Enum):
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"


class WorkflowItemReport(BaseModel):
    """One element of a foreach step (index + status + its own result)."""
    model_config = FORBID
    index: int = Field(ge=0)
    status: WorkflowStepStatus
    duration_s: float = Field(default=0.0, ge=0)
    summary: str | None = None
    artifacts: list[str] = Field(default_factory=list)
    error: ErrorBody | None = None
    result: Any | None = None
    attempts: int = Field(default=1, ge=1)


class WorkflowStepReport(BaseModel):
    """One workflow_run step: status, duration, produced artifact IDs and —
    for completed steps — the tool's full structured result (a list for
    foreach steps). `detail` explains skips/conditions; `attempts` counts
    retries; `tolerated` marks a failure continued by on_error=skip."""
    model_config = FORBID
    id: str
    tool: str
    status: WorkflowStepStatus
    duration_s: float = Field(default=0.0, ge=0)
    summary: str | None = None
    artifacts: list[str] = Field(default_factory=list)
    error: ErrorBody | None = None
    result: Any | None = None
    detail: str | None = None
    attempts: int = Field(default=1, ge=1)
    tolerated: bool = False
    items: list[WorkflowItemReport] | None = None


class WorkflowRunResult(ToolResult):
    """Ordered multi-tool chain. `succeeded=false` means a non-tolerated step
    failed and the chain stopped; completed steps keep their artifacts/
    results and the remaining steps are listed as skipped. `run_id`/
    `run_artifact` reference the persisted state used by workflow_resume."""
    model_config = FORBID
    succeeded: bool
    steps: list[WorkflowStepReport]
    final_result: Any | None = None
    run_id: str | None = None
    run_artifact: ArtifactRef | None = None
    resumed: bool = False
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        ok = sum(1 for s in self.steps if s.status == WorkflowStepStatus.OK)
        lines = [f"Workflow: {ok}/{len(self.steps)} step(s) completed"
                 + ("" if self.succeeded else " — STOPPED at a failed step")
                 + (f" (run {self.run_id})" if self.run_id else "")]
        for i, s in enumerate(self.steps, 1):
            mark = {"ok": "✓", "failed": "✗", "skipped": "-"}[s.status.value]
            line = f"- {mark} {i}. {s.id} ({s.tool})"
            if s.detail:
                line += f" [{s.detail}]"
            if s.summary:
                line += f": {s.summary[:200]}"
            if s.artifacts:
                line += f" -> {', '.join(s.artifacts[:6])}"
                if len(s.artifacts) > 6:
                    line += " ..."
            if s.error is not None:
                line += f" — [{s.error.code}] {s.error.message[:200]}"
            lines.append(line)
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class PlanStep(BaseModel):
    """One planned workflow_run step — pass `steps` straight to workflow_run.
    Simple steps use id/tool/args; batch steps may instead use foreach + steps
    (per-item sub-workflow) with optional parallel/max_concurrency controls."""
    model_config = FORBID
    id: str
    tool: str | None = Field(default=None, description="Registered tool; omit for foreach-with-steps")
    args: dict[str, Any] = Field(default_factory=dict)
    foreach: str | None = None
    item_var: str = "item"
    parallel: bool = False
    max_concurrency: int = 8
    steps: list[dict[str, Any]] | None = None


class PlanProcessingResult(ToolResult):
    """A ready-to-run workflow_run plan for the requested goal, with
    per-step rationale, validation checkpoints and suggestions. `intent`
    records the fuzzy natural-language match (matched goal, features,
    confidence, recommended workflow/sequence and notes)."""
    model_config = FORBID
    goal: str
    input_summary: dict[str, Any] = Field(default_factory=dict)
    steps: list[PlanStep] = Field(default_factory=list)
    rationale: list[str] = Field(default_factory=list)
    validation: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    intent: dict[str, Any] = Field(default_factory=dict)
    warnings: list[WarningInfo] = Field(default_factory=list)
    plan_id: str | None = Field(
        default=None,
        description="Short handle for this plan; pass it to workflow_run(plan_id=...) "
                    "to execute the returned steps without re-typing them")
    plan_text: str | None = Field(
        default=None,
        description="Ready-to-present plan (numbered steps, key arguments, inputs, "
                    "assumptions, checks and a confirmation prompt) in the server "
                    "language; show it to the user directly and ask for confirmation")
    direct_tool: str | None = Field(
        default=None,
        description="Set when the request is a single archive-level operation (merge files / "
                    "convert format / split): the tool to call directly instead of running a "
                    "multi-step plan (steps is then empty)")
    direct_args: dict[str, Any] | None = Field(
        default=None,
        description="Schema-valid arguments for direct_tool, derived from the request wording")

    def summarize(self) -> str:
        if self.plan_text:
            return self.plan_text
        lines = [f"Processing plan for goal '{self.goal}': {len(self.steps)} step(s)"]
        if self.plan_id:
            lines.append(f"- plan_id: {self.plan_id} (pass to workflow_run(plan_id=...) "
                         "to execute this plan without copying steps)")
        if self.input_summary:
            bits = [f"{k}={v}" for k, v in self.input_summary.items()
                    if k in ("input", "format", "source_name", "pulsar_name", "nsubint",
                             "nchan", "npol", "nbin", "freq_mhz")]
            if bits:
                lines.append("- Input: " + ", ".join(bits))
        for i, step in enumerate(self.steps, 1):
            why = f" — {self.rationale[i - 1]}" if i - 1 < len(self.rationale) else ""
            desc = step.tool if step.tool else f"foreach {step.foreach!r} ({len(step.steps or [])} substeps)"
            lines.append(f"- {i}. `{step.id}` = {desc}{why}")
        for v in self.validation:
            lines.append(f"- ✓ check: {v}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        for s in self.suggestions:
            lines.append(f"- 💡 {s}")
        return "\n".join(lines)


class QualityIssue(BaseModel):
    model_config = FORBID
    severity: Literal["info", "warning", "error"]
    code: str
    message: str
    suggestion: str | None = None


class QualityCheckResult(ToolResult):
    """Quality assessment of an archive: measured metrics, issues with
    severities and concrete next-step recommendations. `ok` is False when at
    least one error-severity issue was found."""
    model_config = FORBID
    ok: bool
    metrics: dict[str, Any] = Field(default_factory=dict)
    issues: list[QualityIssue] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    plot_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        status = "OK" if self.ok else "ISSUES FOUND"
        lines = [f"Quality check: {status}"]
        if self.metrics:
            bits = ", ".join(f"{k}={v}" for k, v in self.metrics.items() if v is not None)
            if bits:
                lines.append(f"- metrics: {bits}")
        for issue in self.issues:
            mark = {"info": "ℹ", "warning": "⚠", "error": "✗"}[issue.severity]
            line = f"- {mark} [{issue.code}] {issue.message}"
            if issue.suggestion:
                line += f" -> {issue.suggestion}"
            lines.append(line)
        for rec in self.recommendations:
            lines.append(f"- 💡 {rec}")
        return "\n".join(lines)


class ToaMergeResult(ToolResult):
    """Merged .tim artifact plus TOA statistics."""
    model_config = FORBID
    artifact: ArtifactRef
    n_inputs: int = Field(ge=1)
    n_toas: int = Field(ge=0)
    mjd_range: list[float] | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"Merged {self.n_inputs} tim file(s) -> `{self.artifact.artifact_id}` "
                 f"({self.n_toas} TOA)"]
        if self.mjd_range:
            lines.append(f"- MJD {self.mjd_range[0]:.4f} - {self.mjd_range[1]:.4f}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class TimingArchiveReport(BaseModel):
    """Per-archive outcome of pipeline_timing's TOA extraction."""
    model_config = FORBID
    archive: str
    status: Literal["ok", "failed"]
    tim_artifact: str | None = None
    n_toas: int | None = None
    error: ErrorBody | None = None


class PipelineTimingResult(ToolResult):
    """Multi-archive timing pipeline result: per-archive TOA reports, the
    merged tim, the PINT/tempo2 fit (par, statistics, residual artifacts) and
    the diagnostics."""
    model_config = FORBID
    succeeded: bool
    n_archives: int = Field(ge=0)
    archives: list[TimingArchiveReport] = Field(default_factory=list)
    standard_profile: ArtifactRef | None = None
    ephemeris_par: ArtifactRef | None = None
    merged_tim_artifact: ArtifactRef | None = None
    fit_par_artifact: ArtifactRef | None = None
    fit: FitStats | None = None
    parameters: list[ParameterRow] = Field(default_factory=list)
    residuals_artifact: str | None = None
    plot_artifacts: list[str] = Field(default_factory=list)
    diagnose_summary: DiagnoseSummary | None = None
    diagnose_findings: list[Finding] = Field(default_factory=list)
    diagnose_recommendations: list[str] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        ok = sum(1 for a in self.archives if a.status == "ok")
        total = sum(a.n_toas or 0 for a in self.archives if a.status == "ok")
        lines = [f"Timing pipeline: {'complete' if self.succeeded else 'STOPPED'} "
                 f"({ok}/{self.n_archives} archive(s) gave TOAs, {total} TOA total)"]
        if self.standard_profile is not None:
            lines.append(f"- standard profile: `{self.standard_profile.artifact_id}`")
        if self.ephemeris_par is not None:
            lines.append(f"- ephemeris: `{self.ephemeris_par.artifact_id}`")
        if self.merged_tim_artifact is not None:
            lines.append(f"- merged tim: `{self.merged_tim_artifact.artifact_id}`")
        if self.fit_par_artifact is not None:
            lines.append(f"- post-fit par: `{self.fit_par_artifact.artifact_id}`")
        if self.fit is not None:
            f = self.fit
            lines.append(f"- fit: {f.n_toas} TOA, chi2 = {f.chi2:.2f} / {f.dof} dof "
                         f"(reduced {f.reduced_chi2:.3f}), RMS = {f.rms_us:.2f} us, "
                         f"WRMS = {f.wrms_us:.2f} us")
        if self.diagnose_summary is not None:
            d = self.diagnose_summary
            lines.append(f"- diagnose: outliers={d.n_outliers}"
                         + (f", reduced chi2={d.reduced_chi2:.3f}" if d.reduced_chi2 is not None else ""))
        for rec in self.diagnose_recommendations[:5]:
            lines.append(f"- recommendation: {rec}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class TimingModelSummary(BaseModel):
    """One timing backend's fit result inside compare_timing_models."""
    model_config = FORBID
    backend: Literal["pint", "tempo2"]
    n_toas: int | None = None
    chi2: float | None = None
    dof: int | None = None
    reduced_chi2: float | None = None
    rms_us: float | None = None
    wrms_us: float | None = None
    par_artifact: ArtifactRef | None = None
    residuals_artifact: str | None = None
    plot_artifacts: list[str] = Field(default_factory=list)
    parameters: list[ParameterRow] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)


class ParameterDifference(BaseModel):
    """Difference of one parameter between PINT and tempo2 (pint - tempo2)."""
    model_config = FORBID
    name: str
    pint_value: float
    tempo2_value: float
    difference: float
    relative_difference: float | None = None
    pint_uncertainty: float | None = None
    tempo2_uncertainty: float | None = None
    units: str | None = None


class CompareTimingModelsResult(ToolResult):
    """PINT vs tempo2 fit comparison: per-backend summaries, parameter
    differences for parameters present in both outputs, and residual
    statistics differences. succeeded=false when either backend failed."""
    model_config = FORBID
    succeeded: bool
    pint: TimingModelSummary | None = None
    tempo2: TimingModelSummary | None = None
    parameter_differences: list[ParameterDifference] = Field(default_factory=list)
    rms_difference_us: float | None = None
    wrms_difference_us: float | None = None
    reduced_chi2_difference: float | None = None
    recommendations: list[str] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = ["Timing model comparison: " + ("PINT vs tempo2 complete" if self.succeeded
                                                else "one backend failed")]
        for label, m in (("PINT", self.pint), ("tempo2", self.tempo2)):
            if m is None:
                lines.append(f"- {label}: failed")
                continue
            bit = f"- {label}: {m.n_toas if m.n_toas is not None else '?'} TOA"
            if m.reduced_chi2 is not None:
                bit += f", reduced chi2 = {m.reduced_chi2:.3f}"
            if m.rms_us is not None:
                bit += f", RMS = {m.rms_us:.2f} us"
            if m.wrms_us is not None:
                bit += f", WRMS = {m.wrms_us:.2f} us"
            lines.append(bit)
        if self.parameter_differences:
            lines.append(f"- parameter differences: {len(self.parameter_differences)} common parameter(s)")
            for d in self.parameter_differences[:8]:
                rel = f" ({d.relative_difference * 100:.2g}%)" if d.relative_difference is not None else ""
                lines.append(f"  - {d.name}: PINT {d.pint_value:.8g} vs tempo2 {d.tempo2_value:.8g}"
                             f", diff {d.difference:.3g}{rel}")
        if self.rms_difference_us is not None:
            lines.append(f"- RMS difference (PINT - tempo2): {self.rms_difference_us:.3f} us")
        if self.wrms_difference_us is not None:
            lines.append(f"- WRMS difference (PINT - tempo2): {self.wrms_difference_us:.3f} us")
        for r in self.recommendations:
            lines.append(f"- 💡 {r}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class SessionArtifactSummary(BaseModel):
    model_config = FORBID
    artifact_id: str
    filename: str
    kind: str
    format: str
    size_bytes: int
    tool: str | None = None
    parents: list[str] = Field(default_factory=list)
    created_at: str | None = None


class ReusableProducts(BaseModel):
    """Latest artifact IDs per reusable role in this session."""
    model_config = FORBID
    latest_archive: str | None = None
    latest_standard_profile: str | None = None
    latest_ephemeris: str | None = None
    latest_tim: str | None = None
    latest_mask: str | None = None
    latest_plot: str | None = None
    latest_workflow_state: str | None = None


class SessionRecentCall(BaseModel):
    model_config = FORBID
    tool: str
    ok: bool
    summary: str | None = None
    outputs: list[str] = Field(default_factory=list)
    at: str | None = None


class SessionSummaryResult(ToolResult):
    """Current session overview: artifact counts and recency, reusable
    products, recent calls and suggested next steps."""
    model_config = FORBID
    total_artifacts: int = Field(ge=0)
    counts_by_kind: dict[str, int] = Field(default_factory=dict)
    artifacts: list[SessionArtifactSummary] = Field(default_factory=list)
    reusable: ReusableProducts
    recent_calls: list[SessionRecentCall] = Field(default_factory=list)
    suggested_next: list[str] = Field(default_factory=list)
    warnings: list[WarningInfo] = Field(default_factory=list)
    process_summary: str | None = Field(
        default=None,
        description="Path of the human-readable process summary (summary.md) when the "
                    "process directory is enabled; it holds the step list, artifact links "
                    "and reproduction.sh")

    def summarize(self) -> str:
        lines = [f"Session summary: {self.total_artifacts} artifact(s)"]
        if self.process_summary:
            lines.append(f"- process files: {self.process_summary}")
        if self.counts_by_kind:
            lines.append("- kinds: " + ", ".join(f"{k}={v}" for k, v in
                                                  sorted(self.counts_by_kind.items())))
        r = self.reusable
        roles = [("archive", r.latest_archive), ("standard profile", r.latest_standard_profile),
                 ("ephemeris/par", r.latest_ephemeris), ("tim", r.latest_tim),
                 ("mask", r.latest_mask), ("workflow state", r.latest_workflow_state)]
        active = [f"{name}: `{aid}`" for name, aid in roles if aid]
        if active:
            lines.append("- latest: " + "; ".join(active))
        if self.suggested_next:
            lines.append("- suggested next:")
            for s in self.suggested_next:
                lines.append(f"  - {s}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# PRESTO search-mode pipeline results
# ---------------------------------------------------------------------------

class PrestoMaskInfo(BaseModel):
    """Parsed rfifind binary .mask header and zap summary."""
    model_config = FORBID
    n_channels: int = Field(ge=0)
    n_intervals: int = Field(ge=0)
    mjd: float
    time_sigma: float
    freq_sigma: float
    zap_channels: list[int] = Field(default_factory=list)
    zap_intervals: list[int] = Field(default_factory=list)
    n_channels_zapped: int = Field(ge=0)
    n_intervals_zapped: int = Field(ge=0)


class PrestoRfifindResult(ToolResult):
    """PRESTO rfifind: binary RFI mask + parsed mask summary + PNG mask plot."""
    mask_artifact: ArtifactRef
    inf_artifact: ArtifactRef | None = None
    plot_artifact: str | None = None
    ps_artifact: str | None = None
    mask: PrestoMaskInfo | None = None
    log_artifact: str | None = None
    duration_s: float = Field(default=0.0, ge=0)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"PRESTO rfifind complete: mask `{self.mask_artifact.artifact_id}`"]
        if self.mask is not None:
            lines.append(
                f"- {self.mask.n_channels} channels x {self.mask.n_intervals} intervals; "
                f"zapped channels={self.mask.n_channels_zapped}, "
                f"zapped intervals={self.mask.n_intervals_zapped}")
        if self.plot_artifact:
            lines.append(f"- mask plot: `{self.plot_artifact}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class PrestoPrepdataResult(ToolResult):
    """PRESTO prepdata: time series (.dat/.sdat) + metadata (.inf)."""
    dat_artifact: ArtifactRef
    inf_artifact: ArtifactRef
    dm: float = Field(ge=0)
    n_samples: int | None = Field(default=None, ge=0)
    n_padding_samples: int | None = Field(default=None, ge=0)
    mean: float | None = None
    std: float | None = None
    min_value: float | None = None
    max_value: float | None = None
    log_artifact: str | None = None
    duration_s: float = Field(default=0.0, ge=0)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"PRESTO prepdata complete: `{self.dat_artifact.artifact_id}` (+ `{self.inf_artifact.artifact_id}`), "
                 f"DM = {self.dm:.4f}"]
        if self.n_samples is not None:
            lines.append(f"- Samples written: {self.n_samples}"
                         + (f" (+{self.n_padding_samples} padded)" if self.n_padding_samples else ""))
        if self.std is not None:
            lines.append(f"- Data mean={self.mean:.4g}, std={self.std:.4g}")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class PrestoCandidate(BaseModel):
    """One periodic/acceleration-search candidate from an ACCEL table."""
    model_config = FORBID
    candidate_number: int = Field(ge=1)
    sigma: float
    summed_power: float | None = None
    coherent_power: float | None = None
    num_harmonics: int = Field(ge=1)
    period_ms: float | None = None
    period_s: float | None = None
    frequency_hz: float | None = None
    fdot_hz_per_s: float | None = None
    acceleration_m_s2: float | None = None
    notes: str | None = None
    source_file: str | None = None
    dm: float | None = None


class PrestoAccelFile(BaseModel):
    """One ACCEL candidate group (text table + binary .cand for prepfold)."""
    model_config = FORBID
    text_artifact: ArtifactRef
    cand_artifact: ArtifactRef | None = None
    candidates: list[PrestoCandidate] = Field(default_factory=list)


class PrestoAccelsearchResult(ToolResult):
    """PRESTO accelsearch candidate search result."""
    candidate_files: list[PrestoAccelFile] = Field(default_factory=list)
    candidates_artifact: ArtifactRef
    accel_file_artifact: ArtifactRef | None = None
    accel_text_artifact: ArtifactRef | None = None
    candidates: list[PrestoCandidate] = Field(default_factory=list)
    best_candidate: PrestoCandidate | None = None
    n_candidates: int = Field(ge=0)
    log_artifact: str | None = None
    duration_s: float = Field(default=0.0, ge=0)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"PRESTO accelsearch complete: {self.n_candidates} candidate(s)"]
        if self.best_candidate is not None:
            b = self.best_candidate
            line = f"- Best: cand {b.candidate_number}, sigma={b.sigma:.2f}"
            if b.period_s is not None:
                line += f", P={b.period_s:.6g}s"
            if b.source_file:
                line += f" (from {b.source_file})"
            lines.append(line)
        if self.accel_file_artifact is not None:
            lines.append(f"- Foldable candidate file: `{self.accel_file_artifact.artifact_id}`")
        lines.append(f"- Candidates JSON: `{self.candidates_artifact.artifact_id}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class PrestoSinglePulseEvent(BaseModel):
    """One single-pulse event from a .singlepulse table."""
    model_config = FORBID
    dm: float
    sigma: float
    time_s: float
    sample: int = Field(ge=0)
    downfactor: int = Field(ge=1)


class PrestoSinglePulseSearchResult(ToolResult):
    """PRESTO single_pulse_search.py result."""
    singlepulse_artifact: ArtifactRef | None = None
    events_artifact: ArtifactRef
    events: list[PrestoSinglePulseEvent] = Field(default_factory=list)
    n_events: int = Field(ge=0)
    max_sigma: float | None = None
    log_artifact: str | None = None
    duration_s: float = Field(default=0.0, ge=0)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"PRESTO single-pulse search complete: {self.n_events} event(s)"
                 + (f", max sigma={self.max_sigma:.2f}" if self.max_sigma is not None else "")]
        if self.singlepulse_artifact is not None:
            lines.append(f"- Raw table: `{self.singlepulse_artifact.artifact_id}`")
        lines.append(f"- Events JSON: `{self.events_artifact.artifact_id}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class PrestoBestProfile(BaseModel):
    """Parsed *.pfd.bestprof header."""
    model_config = FORBID
    input_file: str | None = None
    candidate: str | None = None
    telescope: str | None = None
    epoch_topo_mjd: float | None = None
    epoch_bary_mjd: float | None = None
    t_sample_s: float | None = None
    n_data_folded: int | None = None
    data_avg: float | None = None
    data_stddev: float | None = None
    profile_bins: int | None = None
    profile_avg: float | None = None
    profile_stddev: float | None = None
    reduced_chi2: float | None = None
    prob_noise: float | None = None
    noise_sigma: float | None = None
    best_dm: float | None = None
    period_topo_ms: float | None = None
    period_dot_topo: float | None = None
    period_dotdot_topo: float | None = None
    period_bary_ms: float | None = None
    period_dot_bary: float | None = None
    period_dotdot_bary: float | None = None
    orbital_period_s: float | None = None
    asin_i_over_c_s: float | None = None
    eccentricity: float | None = None
    omega_deg: float | None = None
    t_peri_mjd: float | None = None


class PrestoPrefoldResult(ToolResult):
    """PRESTO prepfold: folded .pfd archive + bestprofile stats + plots.
    `plot_artifact` is the candidate diagnostic PNG rendered from PRESTO's
    .pfd.ps with Ghostscript + pdftoppm (falls back to the PostScript artifact when
    Ghostscript is unavailable); `ps_artifact` is the original PostScript."""
    folded_artifact: ArtifactRef
    bestprof_artifact: ArtifactRef
    plot_artifact: str | None = None
    ps_artifact: str | None = None
    best_profile: PrestoBestProfile
    log_artifact: str | None = None
    duration_s: float = Field(default=0.0, ge=0)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        b = self.best_profile
        lines = [f"PRESTO prepfold complete: folded archive `{self.folded_artifact.artifact_id}`"]
        if b.reduced_chi2 is not None:
            lines.append(f"- Reduced chi^2 = {b.reduced_chi2:.3f}"
                         + (f" (~{b.noise_sigma:.1f} sigma)" if b.noise_sigma is not None else ""))
        if b.period_topo_ms is not None:
            lines.append(f"- P_topo = {b.period_topo_ms:.6f} ms"
                         + (f", best DM = {b.best_dm:.3f}" if b.best_dm is not None else ""))
        if self.plot_artifact:
            lines.append(f"- Candidate plot: `{self.plot_artifact}`")
        if self.ps_artifact and self.ps_artifact != self.plot_artifact:
            lines.append(f"- PostScript: `{self.ps_artifact}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class PrestoCandidatePlotResult(ToolResult):
    """Candidate diagnostic image generated from a folded PRESTO candidate."""
    plot_artifact: str
    plot_format: str = "png"
    source: Literal["presto_ps", "bestprof_matplotlib", "existing_png", "existing_plot"] = "presto_ps"
    best_profile: PrestoBestProfile | None = None
    ps_artifact: str | None = None
    pfd_artifact: str | None = None
    bestprof_artifact: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = [f"PRESTO candidate plot generated: `{self.plot_artifact}` ({self.plot_format}, "
                 f"source={self.source})"]
        b = self.best_profile
        if b is not None:
            if b.candidate:
                lines.append(f"- Candidate: {b.candidate}")
            if b.reduced_chi2 is not None:
                lines.append(f"- Reduced chi^2 = {b.reduced_chi2:.3f}"
                             + (f" (~{b.noise_sigma:.1f} sigma)" if b.noise_sigma is not None else ""))
            if b.period_topo_ms is not None:
                lines.append(f"- P_topo = {b.period_topo_ms:.6f} ms"
                             + (f", best DM = {b.best_dm:.3f}" if b.best_dm is not None else ""))
        if self.ps_artifact and self.ps_artifact != self.plot_artifact:
            lines.append(f"- PostScript: `{self.ps_artifact}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class SearchModeProcessResult(ToolResult):
    """Composite PRESTO search-mode pipeline result with per-step status.
    For blind search (dm omitted) `blind_search` is true and dm_min/dm_max/
    dm_step/n_dm_trials describe the prepsubband grid; `dm` is the best
    candidate DM (or dm_min when no candidate was found)."""
    succeeded: bool
    input: str
    dm: float = Field(ge=0)
    blind_search: bool = False
    dm_min: float | None = None
    dm_max: float | None = None
    dm_step: float | None = None
    n_dm_trials: int = Field(default=0, ge=0)
    steps: list[PipelineStepReport] = Field(default_factory=list)
    rfi_mask_artifact: ArtifactRef | None = None
    mask: PrestoMaskInfo | None = None
    dat_artifact: ArtifactRef | None = None
    inf_artifact: ArtifactRef | None = None
    candidates_artifact: ArtifactRef | None = None
    accel_file_artifact: ArtifactRef | None = None
    candidates: list[PrestoCandidate] = Field(default_factory=list)
    best_candidate: PrestoCandidate | None = None
    n_candidates: int = Field(default=0, ge=0)
    singlepulse_artifact: ArtifactRef | None = None
    singlepulse_events: list[PrestoSinglePulseEvent] = Field(default_factory=list)
    n_single_pulse_events: int = Field(default=0, ge=0)
    folded_artifact: ArtifactRef | None = None
    bestprof_artifact: ArtifactRef | None = None
    plot_artifact: str | None = None
    ps_artifact: str | None = None
    best_profile: PrestoBestProfile | None = None
    duration_s: float = Field(default=0.0, ge=0)
    warnings: list[WarningInfo] = Field(default_factory=list)

    def summarize(self) -> str:
        lines = ["PRESTO search-mode pipeline: "
                 + ("complete" if self.succeeded else "STOPPED at a failed step")]
        for s in self.steps:
            mark = {"ok": "✓", "skipped": "-", "failed": "✗"}[s.status.value]
            line = f"- {mark} {s.step}"
            if s.detail:
                line += f" ({s.detail})"
            lines.append(line)
        if self.blind_search:
            lines.append(
                f"- Blind DM search: {self.n_dm_trials} trial(s) over "
                f"{self.dm_min:g}..{self.dm_max:g} pc cm^-3 (step {self.dm_step:g})"
                if self.dm_step is not None else
                f"- Blind DM search: {self.n_dm_trials} trial(s)"
            )
        if self.n_candidates:
            lines.append(f"- Periodic candidates: {self.n_candidates}")
        if self.best_candidate is not None:
            b = self.best_candidate
            lines.append(f"- Best candidate: sigma={b.sigma:.2f}"
                         + (f", DM={b.dm:.3f}" if b.dm is not None else "")
                         + (f", P={b.period_s:.6g}s" if b.period_s is not None else ""))
        if self.n_single_pulse_events:
            lines.append(f"- Single-pulse events: {self.n_single_pulse_events}")
        if self.folded_artifact is not None:
            lines.append(f"- Folded archive: `{self.folded_artifact.artifact_id}`")
        if self.plot_artifact:
            lines.append(f"- Candidate plot: `{self.plot_artifact}`")
        if self.ps_artifact and self.ps_artifact != self.plot_artifact:
            lines.append(f"- PostScript: `{self.ps_artifact}`")
        for w in self.warnings:
            lines.append(f"- ⚠ {w.message}")
        return "\n".join(lines)


class ProcessDirNewResult(ToolResult):
    """process_dir_new: journal rotated into a fresh session sub-layer inside
    the current dataset's process directory."""
    previous_dir: str | None = None
    process_dir: str | None = None
    reason: str = ""
    note: str = ""

    def summarize(self) -> str:
        if self.process_dir:
            lines = [f"**Process directory**: `{self.process_dir}` (new; previous: `{self.previous_dir}`)"]
        else:
            lines = [f"**Process directory**: unchanged — {self.note}"]
        if self.reason:
            lines.append(f"**Reason**: {self.reason}")
        return "\n".join(lines)
