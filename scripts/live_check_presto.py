#!/usr/bin/env python
"""End-to-end PRESTO search-mode check against the real stack.

Runs pulsar_environment -> plan_processing(goal='search_mode') -> workflow_run
(rfifind -> prepdata -> accelsearch -> single_pulse_search -> prepfold) and
prints the per-step statuses and produced artifacts.

Prerequisites:
  1. PRESTO installed and configured in the toml ([backends] presto_bin,
     presto_python; see config.toml in the repo root for a ready template)
  2. the input filterbank/PSRFITS file inside [data].read_roots

Usage:
  PSRMCP_CONFIG=config.toml uv run python scripts/live_check_presto.py \
      --input presto_test.fil --dm 10

Exit code: 0 = all steps ok; 1 = failure.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from psrmcp._context import build_context
from psrmcp.config import load_config
from psrmcp.server import build_registry


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=os.environ.get("PSRMCP_CONFIG"))
    parser.add_argument("--input", default="presto_test.fil",
                        help="filterbank (.fil) or PSRFITS (.fits) relative to a data root")
    parser.add_argument("--dm", type=float, default=10.0)
    parser.add_argument("--zmax", type=int, default=0)
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()

    cfg_path = args.config
    if not cfg_path and Path("config.toml").is_file():
        cfg_path = "config.toml"
    cfg = load_config(cfg_path)
    ctx = build_context(cfg)
    reg = build_registry(ctx)

    env = await reg.dispatch("pulsar_environment", {}, with_flow=False)
    backends = env.structured_content["backends"]
    print("backends:", {k: v["available"] for k, v in backends.items()})
    presto = backends.get("presto", {})
    if not presto.get("available"):
        print("FAIL presto backend unavailable:", presto.get("reason"))
        return 1
    print("presto:", presto.get("path"), "version", presto.get("version"))

    plan = await reg.dispatch("plan_processing", {
        "goal": "search_mode", "input": args.input, "dm": args.dm,
        "request": "search mode pipeline",
    }, with_flow=False)
    if plan.is_error:
        print("FAIL plan_processing:", json.dumps(plan.structured_content, ensure_ascii=False))
        return 1
    sc = plan.structured_content
    print("plan:", [s["tool"] for s in sc["steps"]])
    print(sc.get("plan_text", ""))

    out = await reg.dispatch("workflow_run", {
        "plan_id": sc["plan_id"], "execution_mode": "sync",
    }, with_flow=False)
    if out.is_error:
        print("FAIL workflow_run:", json.dumps(out.structured_content, ensure_ascii=False)[:1000])
        return 1
    data = out.structured_content
    steps = data.get("steps") or []
    for s in steps:
        print(f"  {s.get('status'):7s} {s.get('id')}")
    failed = [s for s in steps if s.get("status") == "failed"]
    print("--- summary ---")
    print(out.content[0].text.splitlines()[0])
    if failed:
        print("FAILED steps:", [s.get("id") for s in failed])
        return 1
    # show key artifacts from the final fold step
    fold_result = next((s.get("result") for s in reversed(steps)
                        if s.get("id") == "fold"), None) or {}
    best = (fold_result.get("best_profile") or {})
    print("folded archive:", (fold_result.get("folded_artifact") or {}).get("artifact_id"))
    print("candidate plot (PNG):", fold_result.get("plot_artifact"))
    print("candidate plot (PS):", fold_result.get("ps_artifact"))
    pfd_id = (fold_result.get("folded_artifact") or {}).get("artifact_id")
    if pfd_id:
        cp = await reg.dispatch("presto_candidate_plot", {"pfd": pfd_id}, with_flow=False)
        if cp.is_error:
            print("FAIL candidate_plot:", cp.structured_content.get("error", {}).get("message"))
            return 1
        cps = cp.structured_content
        print("presto_candidate_plot:", cps.get("plot_artifact"), "source=", cps.get("source"))
    if best:
        print("best period (ms):", best.get("period_topo_ms"),
              "DM:", best.get("best_dm"),
              "red. chi2:", best.get("reduced_chi2"),
              "noise sigma:", best.get("noise_sigma"))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
