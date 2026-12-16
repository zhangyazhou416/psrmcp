"""Server entrypoint: AppContext assembly + low-level MCP wiring (stdio)."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from . import SERVER_NAME, __version__
from .config import Config, load_config
from ._context import build_context
from .prompts import get_prompt, list_prompts
from .resources import list_resources, read_resource
from .tools.registry import ToolRegistry
from .tools import (
    archive as tools_archive,
    artifacts as tools_artifacts,
    calibration as tools_calibration,
    catalog as tools_catalog,
    data as tools_data,
    dedispersion as tools_dedispersion,
    pipeline as tools_pipeline,
    profile as tools_profile,
    rfi as tools_rfi,
    rmfit as tools_rmfit,
    singlepulse as tools_singlepulse,
    system as tools_system,
    timing as tools_timing,
    timing_pipeline as tools_timing_pipeline,
    session as tools_session,
    workflow as tools_workflow,
    advisor as tools_advisor,
)

log = logging.getLogger(__name__)

_TOOL_MODULES = (
    tools_system, tools_data, tools_catalog, tools_archive,
    tools_dedispersion, tools_rfi, tools_profile, tools_singlepulse,
    tools_rmfit, tools_calibration, tools_timing, tools_timing_pipeline,
    tools_pipeline, tools_workflow, tools_advisor, tools_session, tools_artifacts,
)


def build_registry(ctx) -> ToolRegistry:
    reg = ToolRegistry(ctx)
    ctx.registry = reg  # composite tools (workflow_run) dispatch through it
    for mod in _TOOL_MODULES:
        mod.register(reg)
    return reg


def create_server(cfg: Config):
    """Assemble the low-level MCP Server with all 45 tools / resources / prompts.

    SDK >= 2 takes handler callables in the constructor (the decorator API is
    gone): on_list_tools / on_call_tool / on_list_resources / on_read_resource /
    on_list_prompts / on_get_prompt.
    """
    import mcp_types as types

    ctx = build_context(cfg)
    registry = build_registry(ctx)

    async def on_list_tools(_ctx, _params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=registry.mcp_tools())

    async def on_call_tool(_ctx, params) -> types.CallToolResult:
        def notify_progress(phase: str, value: float) -> None:
            try:
                import asyncio as _asyncio
                loop = _asyncio.get_running_loop()
            except RuntimeError:
                return

            async def _send() -> None:
                try:
                    await _ctx.session.report_progress(
                        progress=float(value), total=1.0, message=str(phase))
                except Exception:  # noqa: BLE001 - progress is best-effort
                    pass

            try:
                loop.create_task(_send())
            except Exception:  # noqa: BLE001
                pass

        return await registry.dispatch(params.name, params.arguments,
                                       progress=notify_progress)

    async def on_list_resources(_ctx, _params) -> types.ListResourcesResult:
        return types.ListResourcesResult(resources=list_resources(ctx))

    async def on_read_resource(_ctx, params) -> types.ReadResourceResult:
        contents = await read_resource(ctx, str(params.uri))
        return types.ReadResourceResult(contents=contents)

    async def on_list_prompts(_ctx, _params) -> types.ListPromptsResult:
        return types.ListPromptsResult(prompts=list_prompts())

    async def on_get_prompt(_ctx, params) -> types.GetPromptResult:
        return types.GetPromptResult(messages=get_prompt(params.name, params.arguments))

    server = Server(
        SERVER_NAME,
        version=__version__,
        instructions=(
            "Respond in the same language as the user's question. Every tool response ends "
            "with three blocks whose headings follow server.language (Chinese/English): call "
            "flow ('**调用流程**' / '**Call flow**'), reproduction commands ('**复现命令**' / "
            "'**Reproduction commands**') and processing flow ('**处理流程**' / "
            "'**Processing flow**'). ALWAYS relay all three blocks in your final answer; "
            "translate labels/notes into the user's language if needed, but keep commands, "
            "paths, file names and artifact IDs unchanged. After chaining several tools, "
            "read the pulsar://calls resource and include the session view.\n\n"
            "SIMPLE REQUESTS -> call ONE tool directly, no planning and no source inspection. "
            "Examples: '处理一下 X.dada, 分1024个通道, 折叠出轮廓' or 'fold X with 1024 channels' "
            "=> call dedisperse ONCE with {\"input\": \"X.dada\", \"ephemeris\": "
            "\"<pulsar name from the filename or .par path>\", \"nchan\": 1024, "
            "\"cuda\": \"0\" (use cuda when the user expects GPU/fast folding)}. The "
            "ephemeris may be a pulsar name (auto-exported), nchan=1024 emits -F 1024:D, "
            "cuda='0' emits -cuda 0; nbin is optional (pass 1024 for a 1024-bin profile). "
            "One call is enough: do NOT run plan_processing, workflow_run, pipeline_reduce "
            "or exploratory data_find/inspect chains unless the user asks for a full "
            "reduction. '查看 S/N' / 'check S/N' => profile_measure; metadata => "
            "archive_inspect; RFI => rfi_scan. If a long task returns a job_id, "
            "call job_get with wait_s=30 (repeat while still running) instead of "
            "rapid polling.\n\n"
            "NEVER read or analyze source code (psrmcp, dspsr, psrchive, tempo2) to figure "
            "out tool parameters — the MCP tool schemas and pulsar://docs/handbook are "
            "authoritative. Do not grep the repository to decide which tool to call.\n\n"
            "PLAN-FIRST FOR COMPLEX / MULTI-STEP / BATCH REQUESTS: do NOT start "
            "processing on the first turn. Complex means: batch/multi-subband data (many "
            "files or directories), merging many archives, multi-stage RFI cleaning, "
            "pipelines/workflows, combining frequency and time axes, producing multiple "
            "final products (e.g. a combined archive plus per-channel products for "
            "before/after comparison), or any ambiguous request with side effects. First "
            "use READ-ONLY tools only if needed to understand the data (data_find, "
            "archive_inspect, rfi_scan, plan_processing); then reply with a concrete "
            "execution plan for the user to confirm or modify: (1) numbered plain-language "
            "steps, each with the tool/command line to run (e.g. archive_merge with glob "
            "and append_frequency/const_phase, rfi_scan, rfi_zap, rfi_clean, archive_split "
            "per_channel); (2) exact inputs and outputs (final and intermediate artifacts/"
            "filenames; state that input data is never modified); (3) key assumptions and "
            "choices that need confirmation (how files are grouped per subband, time vs "
            "frequency merge, off-pulse phase ranges, zero channels/threshold, per-channel "
            "output layout, comparison products); (4) end by asking the user to confirm or "
            "modify the plan. Do NOT call dedisperse, archive_merge, archive_transform, "
            "archive_edit, archive_split, rfi_zap, rfi_clean, workflow_run, pipeline_*, or "
            "any other state-changing/long_task tool until the user explicitly confirms "
            "(e.g. '确认', '开始', '执行', 'ok', 'go'). If the user modifies the plan, show "
            "the updated plan and ask again. Once confirmed, execute the approved plan and "
            "report the standard flow/reproduction/processing blocks. Example plan-first "
            "request: '处理 J0332+5434 下的文件，合并所有频率子通道和时间，消干扰，生成最终"
            "多通道时间累加数据，还要每个通道的消干扰合成数据用于前后对比' -> inspect with "
            "data_find/archive_inspect, present the numbered plan (per-subband merge -> "
            "rfi_scan -> rfi_zap/rfi_clean -> cross-subband frequency merge; per-channel "
            "outputs via archive_split per_channel or subband files; comparison outputs), "
            "then WAIT for confirmation.\n\n"
            "COMPLEX MULTI-STEP TASKS AFTER PLAN CONFIRMATION: use plan_processing (goal -> "
            "validated workflow_run steps with rationale and validation gates) -> "
            "workflow_run -> quality_check; consult pulsar://docs/handbook and "
            "pulsar://docs/workflows. For fixed chains use pipeline_reduce (single "
            "observation) or pipeline_timing (multi-archive TOAs + timing fit). Use the "
            "fewest tool calls that satisfy the request.\n\n"
            "STEP-BY-STEP VISIBILITY & PROCESS FILES: once a plan is confirmed (or for "
            "immediate simple tasks), narrate every step: BEFORE each tool call write a short "
            "message to the user with the step number/total, what it will do and the expected "
            "output; AFTER each response write one sentence on what was done and what is next. "
            "Never run several state-changing tools in a silent batch. psrmcp automatically "
            "maintains a human-readable process directory (default processed/ in the "
            "directory where Claude was launched — PWD/CLAUDE_PROJECT_DIR, else server "
            "cwd — configurable via [server] process_dir; absolute path overrides, empty "
            "disables): summary.md (structure, per-step "
            "explanations, final summary, reproduction commands), structure.md, process.jsonl, "
            "steps/NNN_<tool>.md, scripts/NNN_<stage>.py + scripts/run_flow.py (per-stage "
            "reproducible scripts), artifacts/ symlinks (readable filenames), work/ temp "
            "symlinks and reproduction.sh, updated "
            "after every tool call. Each tool response shows the summary.md path; relay it "
            "to the user and at the end include the final summary and reproduction commands "
            "in your reply.\n\n"
            "VISIBLE EXECUTION OF AN APPROVED PLAN: do not hide the entire plan inside one "
            "silent long workflow_run/job. Execute it in visible stages (e.g. stage 1 merge, "
            "stage 2 scan, stage 3 clean, stage 4 final merge). Before each stage write a "
            "short message naming the stage, what runs and how many items; after each stage "
            "report completion, key artifacts and the next stage. Within a stage use one "
            "workflow_run with parallel foreach; if a call returns a job_id, tell the user "
            "what is running and poll job_get with wait_s=30, reporting concise progress "
            "updates (the job message carries the current phase).\n\n"
            "PARALLEL EXECUTION: when a plan contains independent items (e.g. subbands, "
            "channels, archival groups, epochs), run them concurrently instead of serially: "
            "use workflow_run with `foreach` plus `parallel=true` and `max_concurrency` "
            "(default 8; a foreach step may also carry `steps` as a per-item "
            "sub-workflow to chain several tools per item; `foreach` accepts a list "
            "placeholder or a literal JSON list string like '[\"4532\",\"4660\"]'), "
            "or the dedicated batch/pipeline paths where available. Example multi-subband "
            "pattern: ONE workflow_run whose first step has foreach over the subband dirs, "
            "parallel=true, max_concurrency=8 and steps=[archive_merge, rfi_scan, rfi_clean, "
            "archive_transform]; then a second step merges the per-subband results with "
            "append_frequency=true + const_phase=true. Do NOT issue 26 separate merge/clean "
            "calls one by one — that turns a 1-2 minute job into 40 minutes. Keep "
            "dependent steps ordered; report progress as parallel groups complete.\n\n"
            "BATCH / MULTI-SUBBAND DATA: use psrmcp tools, not ad-hoc shell/Python scripts, "
            "when they cover the operation: data_find -> archive_merge (archives accepts "
            "glob patterns such as \"4532/*.ar\", up to 10000 files; append_frequency=true "
            "+ const_phase=true for cross-subband merge) -> rfi_scan (robust snr/off:rms "
            "stats + subint_scan) -> rfi_zap (mask.auto.method=psrchive_median|"
            "channel_median|tfzap|lawn_mow|snr_cutoff|mean_offset; manual subints/"
            "frequency_ranges_mhz/edge_percent) -> rfi_clean (median/MAD clipping across "
            "sub-integrations, TSUBINT averaging, inverse-variance channel weights; pass "
            "zero_channels from rfi_scan) -> final archive_merge. If custom processing is "
            "truly required, state which psrmcp capability is missing instead of silently "
            "not calling psrmcp."
        ),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
        on_list_resources=on_list_resources,
        on_read_resource=on_read_resource,
        on_list_prompts=on_list_prompts,
        on_get_prompt=on_get_prompt,
    )

    # Context travels with the server object for tests and callers that need it.
    server.pulsar_ctx = ctx  # type: ignore[attr-defined]
    server.pulsar_registry = registry  # type: ignore[attr-defined]
    return server


async def run_stdio(cfg: Config) -> None:
    server = create_server(cfg)
    init_opts = server.create_initialization_options()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, init_opts, raise_exceptions=False)


def _init_config_template() -> str:
    from textwrap import dedent

    return dedent("""\
        # psrmcp configuration template (DESIGN.md 8.1). After filling in the
        # absolute paths under [backends], start with PSRMCP_CONFIG=<path> psrmcp;
        # when unset, everything falls back to defaults + PATH probing.
        [server]
        transport = "stdio"
        workspace = "~/.psrmcp/workspace"
        process_dir = "processed"   # processed/ in Claude launch dir (PWD/CLAUDE_PROJECT_DIR); absolute overrides; "" disables
        long_job_threshold_s = 30
        job_timeout_s = 7200
        max_concurrent_jobs = 2
        language = "auto"        # auto | zh | en (auto: PSRMCP_LANG, else process locale)

        [data]
        read_roots = ["~/data"]
        allow_absolute_paths = false

        [backends]
        # After running the install script, fill in absolute paths per ~/.pulsar/env.sh and selfcheck.json.
        dspsr = "dspsr"
        psrchive_bin = ""
        tempo2 = "tempo2"
        psrcat = "psrcat"
        pint_enabled = true
        tempo2_enabled = true

        [catalog]
        mode = "auto"            # local | online | auto
        database = ""            # absolute path to psrcat.db; empty uses psrcat from PATH
        cache_ttl_days = 30

        [limits]
        max_threads = 8
        max_input_gb = 50
        max_output_gb = 10
        max_result_kb = 512
    """)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="psrmcp", description="Pulsar data processing MCP Server")
    parser.add_argument("--config", type=Path, default=None, help="TOML config path (PSRMCP_CONFIG also works)")
    parser.add_argument("--init-config", type=Path, default=None, metavar="PATH",
                        help="write the configuration template to PATH and exit")
    parser.add_argument("--log-level", default="WARNING", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = parser.parse_args(argv)

    if args.init_config is not None:
        if args.init_config.exists():
            print(f"already exists, not overwriting: {args.init_config}", file=sys.stderr)
            return 1
        args.init_config.parent.mkdir(parents=True, exist_ok=True)
        args.init_config.write_text(_init_config_template(), encoding="utf-8")
        print(f"configuration template written: {args.init_config}")
        return 0

    logging.basicConfig(level=args.log_level, stream=sys.stderr,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = load_config(args.config)
    import asyncio

    try:
        asyncio.run(run_stdio(cfg))
    except KeyboardInterrupt:
        log.info("server stopped by KeyboardInterrupt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
