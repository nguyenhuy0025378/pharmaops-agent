"""Run the evaluation suite.

    uv run python evaluation/run.py                         # direct tool mode (no API key needed)
    uv run python evaluation/run.py --mode llm --paraphrases --repeats 3
    uv run python evaluation/run.py --mode both --provider litellm

Writes evaluation/results/latest_<mode>.md and a timestamped JSON next to it.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from pharmaops.bootstrap import build_context
from pharmaops.config import PROVIDERS, load_llm_config
from pharmaops.evaluation import dump, load_cases, run_direct, score_llm_turn, summarise, to_markdown
from pharmaops.llm.agent import Agent

EVAL_DIR = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description="PharmaOps evaluation")
    parser.add_argument("--mode", choices=["direct", "llm", "both"], default="direct")
    parser.add_argument("--provider", choices=PROVIDERS, default=None, help="LLM provider (default: env / anthropic)")
    parser.add_argument("--paraphrases", action="store_true", help="LLM mode: also run paraphrased questions")
    parser.add_argument("--repeats", type=int, default=1, help="LLM mode: run every question N times")
    parser.add_argument("--only", nargs="*", default=None, help="case ids to run (e.g. G01 X02)")
    parser.add_argument("--no-extra", action="store_true", help="golden cases only")
    args = parser.parse_args()

    ctx = build_context()
    out_dir = EVAL_DIR / "results"
    out_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    meta_base = {
        "policy_version": ctx.policy.version,
        "data_version": ctx.service.data_version,
        "as_of": ctx.policy.as_of.isoformat(),
        "run_at": datetime.now().isoformat(timespec="seconds"),
    }
    exit_code = 0

    if args.mode in ("direct", "both"):
        cases = [c for c in load_cases(EVAL_DIR, extra=not args.no_extra)
                 if c.expected_tool and (not args.only or c.id in args.only)]
        skipped = [c.id for c in load_cases(EVAL_DIR, extra=not args.no_extra) if not c.expected_tool]
        results = [run_direct(c, ctx.service) for c in cases]
        summary = {k: v for k, v in summarise(results).items()  # LLM-only fields are meaningless here
                   if k not in ("tool_selection", "arguments", "turns_with_ungrounded_numbers", "avg_cost_usd",
                                "total_cost_usd")}
        meta = {**meta_base, "mode": "direct (golden arguments straight into the tools, no LLM)",
                "router_cases_not_applicable": ", ".join(skipped) + " (no tool by design; scored only in LLM mode, router mechanics unit-tested)"}
        (out_dir / "latest_direct.md").write_text(to_markdown("Direct tool evaluation", meta, summary, results))
        report = json.dumps({"meta": meta, "summary": summary, "results": dump(results)}, indent=2, default=str)
        (out_dir / f"direct_{stamp}.json").write_text(report)  # history (git-ignored)
        (out_dir / "latest_direct.json").write_text(report)  # stable name, committed with latest_direct.md
        print(f"DIRECT  {summary['passed']} passed  (by source: {summary['by_source']})")
        for r in results:
            if not r.passed:
                print(f"  FAIL {r.case_id}: {'; '.join(r.mismatches)}")
                exit_code = 1

    if args.mode in ("llm", "both"):
        cfg = load_llm_config(args.provider)
        if not cfg.is_configured:
            print(f"LLM     SKIPPED - provider '{cfg.provider}' has no credentials configured "
                  "(set ANTHROPIC_API_KEY, or LITELLM_BASE_URL + LITELLM_API_KEY). No LLM results were produced.")
            return exit_code
        agent = Agent(cfg, ctx.service, ctx.resolver, ctx.policy, log_dir=ctx.paths.log_dir)
        cases = [c for c in load_cases(EVAL_DIR, extra=not args.no_extra, paraphrases=args.paraphrases)
                 if not args.only or c.id in args.only or (c.parent_id in (args.only or []))]
        results = []
        for repeat in range(args.repeats):
            for case in cases:
                turn = agent.run(case.question, channel="eval", session_id=f"eval-{stamp}")
                result = score_llm_turn(case, turn, ctx.policy, turn.usage.cost_usd(cfg))
                results.append(result)
                flag = "PASS" if result.passed else "FAIL"
                print(f"  [{repeat + 1}/{args.repeats}] {case.id:<7} {flag} {result.latency_s:>6.1f}s "
                      f"tools={result.tools_called} {'; '.join(result.mismatches)[:160]}", flush=True)
        summary = summarise(results)
        meta = {**meta_base, "mode": "llm (question -> model -> tools)", "provider": cfg.provider, "model": cfg.model,
                "effort": cfg.effort or "(not sent)", "repeats": args.repeats, "paraphrases": args.paraphrases,
                "price_assumption_usd_per_mtok": f"in {cfg.input_usd_per_mtok} / out {cfg.output_usd_per_mtok}"}
        (out_dir / "latest_llm.md").write_text(to_markdown("LLM end-to-end evaluation", meta, summary, results))
        report = json.dumps({"meta": meta, "summary": summary, "results": dump(results)}, indent=2, default=str)
        (out_dir / f"llm_{stamp}.json").write_text(report)  # history (git-ignored)
        (out_dir / "latest_llm.json").write_text(report)  # stable name, committed with latest_llm.md
        print(f"LLM     {summary['passed']} passed | tool {summary['tool_selection']} | args {summary['arguments']} | "
              f"outcome {summary['outcome']} | p95 {summary['latency_p95_s']}s | avg ${summary['avg_cost_usd']}/question")
        if summary["errors"]:
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
