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
    presto as tools_presto,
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
    tools_pipeline, tools_presto, tools_workflow, tools_advisor, tools_session, tools_artifacts,
)


def build_registry(ctx) -> ToolRegistry:
    reg = ToolRegistry(ctx)
    ctx.registry = reg  # composite tools (workflow_run) dispatch through it
    for mod in _TOOL_MODULES:
        mod.register(reg)
    if str(getattr(ctx.cfg.server, "model_profile", "standard")) == "small":
        tools_workflow.register_small_model(reg)
    return reg


# Server instructions are ROUTING ONLY and must stay under 2k characters:
# clients truncate long instructions (observed in Claude Code), so policies
# that must hold are enforced by the tools themselves and per-tool detail
# lives in tool/parameter descriptions and pulsar://docs/*.
INSTRUCTIONS_MAX_CHARS = 2000

_STANDARD_INSTRUCTIONS = (
    "Respond in the user's language and keep replies short. Use only the psrmcp tools (never "
    "shell/Python scripts for processing), and NEVER read or analyze source code to work out "
    "tool parameters: the tool schemas and pulsar://docs/handbook are authoritative.\n\n"
    "ROUTING:\n"
    "- SIMPLE REQUESTS (one fold, metadata, S/N, a read-only RFI scan, a catalog query) -> call "
    "that ONE tool directly, e.g. fold -> dedisperse ONCE (input, ephemeris/dm_override, "
    "nchan=1024).\n"
    "- Anything else (vague wording, multi-step, batch or multi-subband data) "
    "-> call plan_processing ONCE with goal and features (explicit when clear, goal='auto' when "
    "unsure), input, and request=<the user's wording verbatim>. It inspects the data: do NOT call "
    "data_find/archive_inspect first. Show plan_text. When it gives a direct tool call, make "
    "it; otherwise PLAN-FIRST: present the plan, confirm or modify the plan, and WAIT "
    "for confirmation before any state-changing tool.\n"
    "- After confirmation run workflow_run(plan_id=...): do not re-type steps or process "
    "file by file (plans run in parallel).\n"
    "- A returned job_id -> job_get(wait_s=30).\n"
    "- SEARCH MODE (.fil/.fits, candidates, single pulses) -> search_mode_process(input, dm) "
    "or plan_processing(goal='search_mode'); PRESTO: rfifind/prepdata/accelsearch/"
    "single_pulse_search/prepfold.\n\n"
    "DEFAULTS BUILT INTO THE TOOLS: RFI QUALITY-FIRST DEFAULT = rfi_scan then rfi_clean "
    "(zero_channels=scan.suggested_mask.channels); never tscrunch before cleaning.\n\n"
    "Tool responses end with the exact reproduction commands: do not repeat them per step; "
    "summarise the results and give the commands once at the end.\n"
    "Give reproduction as the executable shell lines from the response's 复现命令 block (real "
    "paths; never dedisperse(...) pseudo-calls or art_<id>), and ALWAYS relay the process "
    "directory (structuredContent.process_dir / 📁 note) verbatim — never a sessions/ store path.\n"
    "NEVER write or copy files into data dirs (read_roots): deliverables live in the "
    "process directory — point the user at its artifacts/."
)


_SMALL_INSTRUCTIONS = (
    "Respond in the user's language and keep replies short. Use only the psrmcp tools (never "
    "shell/Python scripts for processing) and never read source code to work out parameters.\n\n"
    "WORKFLOW:\n"
    "1. SIMPLE REQUESTS (one fold, metadata, S/N, a read-only RFI scan, a catalog query) -> call "
    "that ONE tool directly: fold -> dedisperse(input, ephemeris or dm_override, nchan=1024); "
    "metadata -> archive_inspect; S/N -> profile_measure; RFI check -> rfi_scan; catalog -> "
    "catalog_search or catalog_get. Every tool in the tool list is available.\n"
    "2. Anything else (vague wording, multi-step, batch or multi-subband data) -> call "
    "plan_processing ONCE with goal and features (explicit when clear, otherwise goal='auto'), "
    "request='<the user's wording verbatim>' and input='<file, directory or art_...>'. Do not "
    "call other tools first.\n"
    "3. Show plan_text. When it gives a direct tool call ('直接调用 <tool>(...)' / 'Call: "
    "<tool>(...)'), make that call with exactly those arguments. Otherwise ask the user to "
    "confirm or modify the plan and WAIT.\n"
    "4. After confirmation call run_plan(plan_id='plan_...'), then quality_check(archive=<final "
    "artifact id>) and report the key numbers (S/N, dimensions, issues).\n"
    "5. Search mode (.fil/.fits) -> search_mode_process(input, dm) or plan_processing(goal='search_mode').\n"
    "6. A returned job_id -> job_get(job_id, wait_s=30).\n"
    "7. When arguments are rejected, fix every listed error in one retry.\n\n"
    "Tool responses end with the exact reproduction commands: do not repeat them per step; "
    "summarise the results and give the commands once at the end.\n"
    "Give reproduction as the executable shell lines from the response's 复现命令 block (real "
    "paths; never dedisperse(...) pseudo-calls or art_<id>), and ALWAYS relay the process "
    "directory (structuredContent.process_dir / 📁 note) verbatim — never a sessions/ store path.\n"
    "NEVER write or copy files into data dirs (read_roots): deliverables live in the "
    "process directory — point the user at its artifacts/."
)


def _build_instructions(cfg) -> str:
    if str(getattr(cfg.server, "model_profile", "standard")) == "small":
        return _SMALL_INSTRUCTIONS
    return _STANDARD_INSTRUCTIONS


def create_server(cfg: Config):
    """Assemble the low-level MCP Server with all 51 tools / resources / prompts.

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
        instructions=_build_instructions(cfg),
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
        process_dir = "processed"   # process records root: processed/<dataset-code>_<dataset>/<session>/ (one tree per named data file, or per directory for batch/directory refs); "" disables
        process_dir_unique = true   # dataset-keyed dirs + auto-switch on dataset change; false = one exact shared dir
        process_dir_reuse_s = 21600 # adopt the newest session sub-layer of the same dataset within this window (MCP restarts/subagents keep one dir); 0 disables
        long_job_threshold_s = 30
        job_timeout_s = 7200
        max_concurrent_jobs = 2
        language = "auto"        # auto | zh | en (auto: PSRMCP_LANG, else process locale)
        model_profile = "standard"  # standard | small (small: run_plan + short instructions)
        response_detail = "compact"  # compact: payload + reproduction commands | full: flow diagrams

        [data]
        read_roots = ["~/data"]
        allow_absolute_paths = false

        [backends]
        # After running the install script, fill in absolute paths per ~/.pulsar/env.sh and selfcheck.json.
        dspsr = "dspsr"
        psrchive_bin = ""
        tempo2 = "tempo2"
        psrcat = "psrcat"
        presto_bin = ""          # PRESTO bin directory (prepfold/accelsearch/rfifind); empty probes PATH
        presto_python = ""       # Python interpreter that can import the presto package (single_pulse_search.py)
        presto_enabled = true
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
