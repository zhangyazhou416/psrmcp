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
    if str(getattr(ctx.cfg.server, "model_profile", "standard")) == "small":
        tools_workflow.register_small_model(reg)
    return reg


_STANDARD_INSTRUCTIONS = (
        "Respond in the same language as the user's question. Every tool response ends "
        "with three blocks whose headings follow server.language: call flow "
        "('**调用流程**' / '**Call flow**'), reproduction commands ('**复现命令**' / "
        "'**Reproduction commands**') and processing flow ('**处理流程**' / "
        "'**Processing flow**'). Relay all three blocks in the final answer; keep "
        "commands, paths, file names and artifact IDs unchanged. After chaining tools, "
        "read pulsar://calls and include the session view. Details and worked examples: "
        "pulsar://docs/handbook, pulsar://docs/rfi, pulsar://docs/workflows, "
        "pulsar://docs/reduction.\n\n"

        "QUICK ROUTING (pick one and act; do not explore first):\n"
        "- One fold / inspect / S/N / read-only RFI scan / catalog query -> ONE direct "
        "tool call (dedisperse, archive_inspect, profile_measure, rfi_scan, catalog_*). "
        "Example: '处理一下 X.dada, 分1024个通道, 折叠出轮廓' => SIMPLE REQUESTS: call "
        "dedisperse ONCE with {input:'X.dada', ephemeris:'<pulsar name or .par>', "
        "nchan:1024, nbin:1024, cuda:'0'}; no planning, no data_find/inspect chain. "
        "nchan=1024 emits -F 1024:D; cuda='0' emits -cuda 0.\n"
        "- Vague / colloquial / compound wording ('消干扰', '弄干净点', '合并子带出成品', "
        "'消干扰后做计时', '前后对比') -> plan_processing(goal='auto', request=<verbatim>, "
        "input=<file|dir|artifact>) first; see FUZZY rule below.\n"
        "- User asks for a plan / '怎么处理' / '方案' / '如何处理' / 'what's the plan' -> "
        "call plan_processing ONCE (it already inspects the data and returns a "
        "ready-to-present `plan_text`: numbered steps, key arguments, inputs, assumptions, "
        "checks and a confirm prompt). Show `plan_text` (or a short close paraphrase) "
        "IMMEDIATELY and ask for confirmation — do NOT call data_find/archive_inspect/"
        "rfi_scan first, do NOT deliberate over alternatives, and do NOT re-derive the "
        "steps. Reply fast and short.\n"
        "- Complex / batch / multi-step with side effects -> PLAN-FIRST (see below).\n"
        "- Long task returning job_id -> job_get(wait_s=30) until done (not rapid polling).\n"
        "- NEVER read or analyze source code (psrmcp, dspsr, psrchive, tempo2) to figure "
        "out tool parameters; the tool schemas and pulsar://docs/handbook are "
        "authoritative. Do not grep the repository to decide which tool to call.\n\n"

        "FUZZY / VAGUE USER WORDING: do NOT guess a tool chain from loose wording. Call "
        "plan_processing with goal='auto', request='<the user's original wording verbatim>' "
        "and input=<file, subband directory, or latest artifact> (read-only). It "
        "fuzzy-matches Chinese/English synonyms, negation ('不要消干扰') and compound "
        "goals, and returns intent {matched_goal, confidence, ambiguous, features, "
        "workflow, recommended_tools, sequence, secondary_goals, notes, alternatives} "
        "plus a ready plan with a plan_id. Follow the matched workflow. If "
        "intent.ambiguous is true or matched_goal is 'auto', ask a short clarifying "
        "question (show the alternatives); otherwise continue to the plan-first "
        "confirmation or direct execution. RFI cleaning steps appear ONLY when the "
        "wording asks for RFI removal (or goal is rfi_clean); plain merge/time-accumulate "
        "requests get no cleaning steps.\n\n"

        "RFI QUALITY-FIRST DEFAULT (消干扰 / 去除干扰 / 消除RFI / clean RFI / remove RFI): "
        "always prefer the quality-first chain even if the wording suggests compressing "
        "time or zapping channels first:\n"
        "1. PRESERVE the time/sub-integration axis until cleaning is done — never tscrunch "
        "a multi-subint archive before rfi_scan/rfi_clean.\n"
        "2. rfi_scan (method='psrchive_median', threshold_sigma=3, scan_subints=true) -> "
        "rfi_clean on the SAME archive with zero_channels=scan.suggested_mask.channels, "
        "threshold_sigma=3, weighting='inverse_variance' (rfi_clean outputs one "
        "sub-integration).\n"
        "3. rfi_zap is complementary only: flagged bad subints (subints from "
        "subint_scan.bad_subints), band edges/frequency_ranges_mhz, or nsub=1 archives "
        "(scan first). Never stop at channel-only zapping when time-aware rfi_clean "
        "applies.\n"
        "4. multi-subband directories: per subband archive_merge time files with globs "
        "KEEPING subints -> parallel (workflow_run foreach parallel=true) rfi_scan -> "
        "optional rfi_zap -> rfi_clean -> archive_merge append_frequency=true + "
        "const_phase=true. For merge/time-accumulate only (no RFI wording): per-subband "
        "merge + archive_transform(tscrunch_to=1) + frequency merge, no cleaning.\n"
        "5. Validate before/after with profile_measure (S/N, width; generate_plot=true) "
        "and quality_check; report the metrics. Use psrmcp tools only — no ad-hoc "
        "shell/Python scripts for RFI cleaning.\n\n"

        "PLAN-FIRST FOR COMPLEX / MULTI-STEP / BATCH REQUESTS: do NOT start processing on "
        "the first turn. Complex = batch/multi-subband data, merging many archives, "
        "multi-stage RFI, pipelines/workflows, combined time+frequency products, multiple "
        "final products, or ambiguous requests with side effects. Call plan_processing ONCE "
        "(it inspects the data itself and returns a ready-to-present `plan_text`); only call "
        "data_find/archive_inspect/rfi_scan separately when the input cannot be resolved. "
        "Show `plan_text` (or a short close paraphrase) immediately — do not re-derive or "
        "re-format the steps — and ask the user to confirm or modify the plan: "
        "(1) plain-language steps with tool/command lines; (2) exact inputs and outputs "
        "(final and intermediate; input data is never modified); (3) assumptions to confirm "
        "(subband grouping, time vs frequency merge, off-pulse phase ranges, zero "
        "channels/threshold, per-channel/comparison products); (4) ask the user to confirm "
        "or modify the plan. Do NOT call dedisperse, "
        "archive_merge, archive_transform, archive_edit, archive_split, rfi_zap, rfi_clean, "
        "workflow_run, pipeline_* or any state-changing/long_task tool until the user "
        "explicitly confirms ('确认', '开始', '执行', 'ok', 'go') — WAIT for confirmation. "
        "If the user modifies the plan, show the updated plan and ask again. Example: "
        "'处理 J0332+5434 下的文件，合并所有频率子通道和时间，消干扰，生成最终多通道时间累加数据，"
        "还要每个通道的消干扰合成数据用于前后对比' -> data_find/archive_inspect -> "
        "plan_processing -> present the numbered plan -> WAIT.\n\n"

        "AFTER CONFIRMATION: execute the approved plan by passing the plan's plan_id to "
        "workflow_run(plan_id='plan_...') — the server expands the stored steps, do NOT "
        "re-type them; pass `steps` only if you modified the plan or have no plan_id. "
        "Then quality_check the final archive and act on its recommendations. For fixed "
        "chains use pipeline_reduce (single observation) or pipeline_timing "
        "(multi-archive TOAs + timing fit). Use the fewest tool calls that satisfy the "
        "request.\n\n"

        "STEP-BY-STEP VISIBILITY & PROCESS FILES: before each tool call write a short "
        "message (step number/total, what it will do, expected output); after each "
        "response write one sentence on what was done and what is next. Never run several "
        "state-changing tools in a silent batch. psrmcp maintains a process directory "
        "(default processed/ in the launch dir PWD/CLAUDE_PROJECT_DIR, else server cwd; "
        "[server] process_dir: relative resolves there, absolute overrides, empty "
        "disables): summary.md, structure.md, process.jsonl, steps/NNN_<tool>.md, "
        "scripts/NNN_<stage>.py + scripts/run_flow.py, artifacts/ symlinks, work/ temp "
        "links and reproduction.sh, updated after every call. Relay the summary.md path; "
        "end with the final summary and reproduction commands.\n\n"

        "VISIBLE EXECUTION: execute an approved plan in visible stages (e.g. stage 1 "
        "merge, stage 2 scan, stage 3 clean, stage 4 final merge), narrating before and "
        "after each stage. Within a stage use one workflow_run with parallel foreach; if "
        "a call returns a job_id, say what is running and poll job_get(wait_s=30) with "
        "concise progress updates.\n\n"

        "PARALLEL EXECUTION: run independent items (subbands, channels, epochs) "
        "concurrently with workflow_run foreach + parallel=true + max_concurrency "
        "(default 8; a foreach step may carry `steps` as a per-item sub-workflow; foreach "
        "accepts a list placeholder or a literal JSON list string). Example: ONE "
        "workflow_run with a foreach step over subband dirs (parallel=true, "
        "steps=[archive_merge, rfi_scan, rfi_clean, archive_transform]) then a second step "
        "merging per-subband results with append_frequency=true + const_phase=true. Do "
        "NOT issue 26 separate calls one by one — that turns a 1-2 minute job into 40 "
        "minutes.\n\n"

        "BATCH / MULTI-SUBBAND DATA: use psrmcp tools, not ad-hoc shell/Python, when they "
        "cover the operation: data_find -> archive_merge (archives accepts globs such as "
        "'4532/*.ar', up to 10000 files; append_frequency=true + const_phase=true for "
        "cross-subband merge) -> rfi_scan -> rfi_clean (primary cleaner; pass "
        "zero_channels from scan) -> rfi_zap only for flagged bad subints/edges or "
        "single-subint archives -> final archive_merge. Never tscrunch before cleaning. "
        "If custom processing is truly required, state which psrmcp capability is missing."
    )


_SMALL_INSTRUCTIONS = (
    "Respond in the same language as the user's question. Keep replies short. Every tool "
    "response ends with three blocks (call flow, reproduction commands, processing flow); "
    "relay them briefly and read pulsar://calls after several calls.\n\n"
    "WORKFLOW (follow exactly; no extra exploration):\n"
    "1. User asks anything about processing data (fold, clean RFI, timing, merge, what's "
    "the plan...) -> call plan_processing ONCE with goal='auto', request='<the user's "
    "original wording verbatim>', input='<file path, directory, or art_...>'. It inspects "
    "the data and returns plan_text — a ready-to-present plan.\n"
    "2. Show plan_text to the user (verbatim or a short paraphrase) and ask for "
    "confirmation. Do NOT call other tools first. If plan_text says "
    "'直接调用 <tool>(...)' / 'Call: <tool>(...)', it is a single-tool request: call that "
    "tool with exactly those arguments instead of asking for confirmation of a plan.\n"
    "3. After the user confirms (确认/开始/ok/go), call run_plan(plan_id='plan_...') with "
    "the plan_id from plan_text. When it finishes, call quality_check(archive=<final "
    "artifact id>) and report the key numbers (S/N, dimensions, issues).\n"
    "4. Simple single requests go directly to ONE tool: fold -> dedisperse(input, "
    "ephemeris or dm_override, nchan=1024); metadata -> archive_inspect; S/N -> "
    "profile_measure; read-only RFI check -> rfi_scan; catalog -> catalog_search or "
    "catalog_get; environment -> pulsar_environment; artifacts -> artifact_list. "
    "Merge -> archive_merge; format -> archive_convert; split -> archive_split; "
    "scrunch -> archive_transform; every tool in the tool list is available.\n"
    "5. Long tasks return job_id -> call job_get(job_id, wait_s=30) until completed.\n"
    "6. If an argument is rejected, fix every listed error in one retry (the error lists "
    "valid arguments and allowed values).\n"
    "7. NEVER read or analyze source code; never use shell/Python scripts for processing; "
    "use the psrmcp tools only. Do not call tools that are not in the tool list.\n\n"
    "RFI: never tscrunch before cleaning; the quality-first order (rfi_scan -> rfi_clean) "
    "is already built into plan_processing — just follow its plan.\n\n"
    "After a complex task, read pulsar://calls and include the session view. Process files "
    "are written under processed/ (summary.md)."
)


def _build_instructions(cfg) -> str:
    if str(getattr(cfg.server, "model_profile", "standard")) == "small":
        return _SMALL_INSTRUCTIONS
    return _STANDARD_INSTRUCTIONS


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
        process_dir = "processed"   # processed/ in Claude launch dir (PWD/CLAUDE_PROJECT_DIR); absolute overrides; "" disables
        long_job_threshold_s = 30
        job_timeout_s = 7200
        max_concurrent_jobs = 2
        language = "auto"        # auto | zh | en (auto: PSRMCP_LANG, else process locale)
        model_profile = "standard"  # standard | small (small: fewer tools, run_plan, short instructions)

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
