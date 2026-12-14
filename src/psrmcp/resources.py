"""MCP resources (DESIGN.md 5.1): environment, catalog, ephemeris, artifact, job, docs.

Large archives are never returned through resources — only metadata and text
byproducts; tools reference artifacts by ID (DESIGN.md 5.1 note).
"""

from __future__ import annotations

import base64

from mcp.types import BlobResourceContents, Resource, TextResourceContents

from .errors import ErrorCode, PsrmcpError, not_found
from . import flow
from .models.inputs import CatalogGetInput, EphemerisExportInput, PulsarEnvironmentInput
from .tools._common import DEFAULT_PROGRESS, AppContext
from .tools.catalog import _export, _get
from .tools.system import run as run_environment

MIME_JSON = "application/json"
MIME_TEXT = "text/plain"
MIME_MD = "text/markdown"
MIME_PNG = "image/png"

_DOCS: dict[str, str] = {
    "reduction": (
        "# Single-observation pulsar reduction workflow\n\n"
        "1. `data_find` locates raw data; `archive_inspect` inspects metadata.\n"
        "2. `dedisperse` dedisperses (DM required: from the archive header, an ephemeris, or dm_override).\n"
        "3. `rfi_scan` assesses bad channels; `rfi_zap` flags them.\n"
        "4. `profile_standardize` produces the standardized profile; `profile_measure` measures S/N and width.\n"
        "5. Reference all products by artifact ID; for long tasks use execution_mode=auto and poll with job_get.\n\n"
        "Safety constraint: inputs may only be workspace whitelisted paths or artifact IDs; do not pass absolute paths to files outside read_roots."
    ),
    "timing": (
        "# Timing analysis workflow\n\n"
        "1. `ephemeris_export` exports a .par from the catalog (or use an existing par artifact).\n"
        "2. `toa_extract` extracts TOAs from each archive against the standard profile and merges them into a .tim.\n"
        "3. `timing_fit` (backend=pint recommended) fits; inspect parameters and reduced chi2.\n"
        "4. `timing_diagnose` checks outliers/JUMPs/DM/residual distribution; clean per recommendations and refit.\n\n"
        "uniform weighting changes the statistics (W_UNIFORM_WEIGHTING warning); the default is 1/sigma^2."
    ),
    "rfi": (
        "# RFI handling guide\n\n"
        "- `rfi_scan` (method=spectral_kurtosis requires the clfd backend) returns a suggested mask and plot.\n"
        "- `rfi_zap` accepts explicit channels (e.g. an index list expanded from [0,1,240-255]) or auto.\n"
        "- zap is an irreversible flag write (produces a .paz); validate on a small range before a full run; the product provenance records the mask."
    ),
    "workflows": (
        "# Composing tools with workflow_run\n\n"
        "For multi-step tasks use `workflow_run` with ordered `{id, tool, args}` steps. "
        "Later steps reference earlier structured results with `${id.path}` placeholders "
        "(whole-string placeholder keeps the JSON type; list indices are numeric). "
        "Steps run in order, long-running tools run inline, the first failure stops the "
        "chain (remaining steps reported as skipped) and completed steps keep their "
        "artifacts/results.\n\n"
        "## Fold raw data, clean RFI, standard profile, measure\n"
        "```json\n"
        "{\n"
        "  \"steps\": [\n"
        "    {\"id\": \"fold\", \"tool\": \"dedisperse\", \"args\": {\"input\": \"J0437-4715.dada\", \"ephemeris\": \"J0437-4715\", \"nchan\": 1024, \"cuda\": \"0\"}},\n"
        "    {\"id\": \"zap\", \"tool\": \"rfi_zap\", \"args\": {\"archive\": \"${fold.artifact.artifact_id}\", \"mask\": {\"auto\": {\"method\": \"psrchive_median\", \"threshold_sigma\": 3.0}}}},\n"
        "    {\"id\": \"std\", \"tool\": \"profile_standardize\", \"args\": {\"archive\": \"${zap.artifact.artifact_id}\"}},\n"
        "    {\"id\": \"measure\", \"tool\": \"profile_measure\", \"args\": {\"archive\": \"${zap.artifact.artifact_id}\", \"standard_profile\": \"${std.artifact.artifact_id}\"}}\n"
        "  ]\n"
        "}\n"
        "```\n\n"
        "## Ephemeris, standard profile, TOAs, timing fit, diagnostics\n"
        "```json\n"
        "{\n"
        "  \"steps\": [\n"
        "    {\"id\": \"par\", \"tool\": \"ephemeris_export\", \"args\": {\"pulsar\": \"J0437-4715\"}},\n"
        "    {\"id\": \"std\", \"tool\": \"profile_standardize\", \"args\": {\"archive\": \"obs.ar\"}},\n"
        "    {\"id\": \"toa\", \"tool\": \"toa_extract\", \"args\": {\"archive\": \"obs.ar\", \"standard_profile\": \"${std.artifact.artifact_id}\"}},\n"
        "    {\"id\": \"fit\", \"tool\": \"timing_fit\", \"args\": {\"par\": \"${par.artifact.artifact_id}\", \"tim\": \"${toa.tim_artifact.artifact_id}\"}},\n"
        "    {\"id\": \"diag\", \"tool\": \"timing_diagnose\", \"args\": {\"par\": \"${fit.par_artifact.artifact_id}\", \"tim\": \"${toa.tim_artifact.artifact_id}\"}}\n"
        "  ]\n"
        "}\n"
        "```\n\n"
        "## Split into sub-integrations and study profile stability\n"
        "```json\n"
        "{\n"
        "  \"steps\": [\n"
        "    {\"id\": \"split\", \"tool\": \"archive_split\", \"args\": {\"archive\": \"obs.ar\", \"per_subint\": 1}},\n"
        "    {\"id\": \"stab\", \"tool\": \"profile_stability\", \"args\": {\"archives\": [\"${split.archives.0.artifact_id}\", \"${split.archives.1.artifact_id}\"], \"turns\": 1}}\n"
        "  ]\n"
        "}\n"
        "```\n\n"
        "Tip: inspect a step's structured result names in TOOLS.md to build placeholder paths; "
        "any artifact id is at `<ref>.artifact_id` (e.g. `fold.artifact.artifact_id`, "
        "`smooth.smoothed_archive.artifact_id`, `toa.tim_artifact.artifact_id`)."
    ),
}


def list_resources(ctx: AppContext) -> list[Resource]:
    """Static entries plus artifacts from the current session."""
    items: list[Resource] = [
        Resource(
            uri="pulsar://environment",
            name="Environment and backend status",
            description="Backend availability, versions, workspace, and limits",
            mimeType=MIME_JSON,
        ),
        Resource(
            uri="pulsar://calls",
            name="Session call flow",
            description="Mermaid diagram of every tool call made in this session "
                        "(inputs -> tool -> outputs); read after chaining tools to "
                        "review the pipeline as executed",
            mimeType=MIME_MD,
        ),
    ]
    for topic, text in _DOCS.items():
        items.append(Resource(
            uri=f"pulsar://docs/{topic}",
            name=f"Guide: {topic}",
            description=text.splitlines()[0].lstrip("# "),
            mimeType=MIME_MD,
        ))
    for ref in ctx.store.iter_index():
        items.append(Resource(
            uri=f"pulsar://artifact/{ref.artifact_id}",
            name=ref.path.rsplit("/", 1)[-1],
            description=f"{ref.kind.value} / {ref.format}",
            mimeType=MIME_PNG if ref.format == "png" else MIME_JSON,
        ))
    return items


async def read_resource(ctx: AppContext, uri: str) -> list[TextResourceContents | BlobResourceContents]:
    scheme, sep, rest = uri.partition("://")
    if scheme != "pulsar" or not sep:
        raise PsrmcpError(
            ErrorCode.INVALID_INPUT, f"unsupported resource scheme: {scheme or uri}",
            hint="use pulsar://environment, pulsar://artifact/{id}, etc.",
        )
    parts = [p for p in rest.split("/") if p]

    if uri == "pulsar://environment":
        result = await run_environment(ctx, PulsarEnvironmentInput(), DEFAULT_PROGRESS)
        return [TextResourceContents(uri=uri, mimeType=MIME_JSON, text=result.model_dump_json(indent=2))]

    if uri == "pulsar://calls":
        md = flow.session_diagram(ctx.flow_log)
        steps = flow.steps_diagram(ctx.flow_log)
        if steps:
            md += "\n\n## 处理流程（逐步）\n\n" + steps
        return [TextResourceContents(uri=uri, mimeType=MIME_MD, text=md)]

    if parts and parts[0] == "docs":
        topic = parts[1] if len(parts) > 1 else ""
        if topic not in _DOCS:
            raise not_found(f"unknown docs topic: {topic} (available: {', '.join(_DOCS)})")
        return [TextResourceContents(uri=uri, mimeType=MIME_MD, text=_DOCS[topic])]

    if parts and parts[0] == "catalog":
        if len(parts) != 2:
            raise PsrmcpError(ErrorCode.INVALID_INPUT, "usage: pulsar://catalog/{name}")
        res = await _get(ctx, CatalogGetInput(name=parts[1]), DEFAULT_PROGRESS)
        return [TextResourceContents(uri=uri, mimeType=MIME_JSON, text=res.record.model_dump_json(indent=2))]

    if parts and parts[0] == "ephemeris":
        if len(parts) != 2:
            raise PsrmcpError(ErrorCode.INVALID_INPUT, "usage: pulsar://ephemeris/{name}")
        res = await _export(
            ctx, EphemerisExportInput(pulsar=parts[1]), DEFAULT_PROGRESS
        )
        path = ctx.ws.root / res.artifact.path
        return [TextResourceContents(uri=uri, mimeType=MIME_TEXT, text=path.read_text(encoding="utf-8"))]

    if parts and parts[0] == "artifact":
        if len(parts) not in (2, 3):
            raise PsrmcpError(ErrorCode.INVALID_INPUT, "usage: pulsar://artifact/{id}[/{log|preview}]")
        ref = ctx.store.get(parts[1])
        if len(parts) == 2:
            return [TextResourceContents(uri=uri, mimeType=MIME_JSON, text=ref.model_dump_json(indent=2))]
        sub = parts[2]
        path = ctx.ws.root / ref.path
        if sub == "log":
            if ref.kind != "log":
                raise PsrmcpError(
                    ErrorCode.NOT_FOUND, f"artifact {ref.artifact_id} is not a log ({ref.kind.value})"
                )
            return [TextResourceContents(uri=uri, mimeType=MIME_TEXT, text=path.read_text(errors="replace"))]
        if sub == "preview":
            if ref.format != "png":
                # DESIGN 5.1: never base64 large binaries; only previews blob out.
                raise PsrmcpError(
                    ErrorCode.FORMAT_UNSUPPORTED,
                    f"artifact {ref.artifact_id} has no preview ({ref.format}); reference the artifact ID and process it with tools",
                )
            return [BlobResourceContents(
                uri=uri, mimeType=MIME_PNG,
                blob=base64.b64encode(path.read_bytes()).decode("ascii"),
            )]
        raise PsrmcpError(ErrorCode.INVALID_INPUT, f"unknown artifact sub-resource: {sub}")

    if parts and parts[0] == "job":
        if len(parts) != 2:
            raise PsrmcpError(ErrorCode.INVALID_INPUT, "usage: pulsar://job/{id}")
        return [TextResourceContents(
            uri=uri, mimeType=MIME_JSON, text=ctx.jobs.get(parts[1]).model_dump_json(indent=2),
        )]

    raise not_found(f"unknown resource: {uri}")


def docs_topics() -> list[str]:
    return sorted(_DOCS)
