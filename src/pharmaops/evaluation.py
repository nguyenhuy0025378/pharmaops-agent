"""Evaluation harness: golden cases through the tools directly and through the LLM.

Direct mode checks the deterministic core: given the expected (normalised) arguments, do
the tools return the expected status, numbers and issue codes?

LLM mode checks the part that can actually go wrong at run time - turning a question into
the right tool and arguments - and scores three stages separately:
  tool      the first domain tool called is the expected one (or none, for router cases)
  args      the resolved canonical arguments equal the expected ones (defaults filled)
  outcome   the resulting status / numbers / issue codes match
A case passes only if all three pass and the turn had no error.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pharmaops.models import NetworkRisk, ToolResult
from pharmaops.ontology.policy import Policy
from pharmaops.procedures.service import PharmaOpsService
from pharmaops.tools.schemas import DOMAIN_TOOLS


@dataclass(frozen=True)
class Case:
    id: str
    question: str
    expected_tool: str | None
    arguments: dict[str, Any]
    expected: dict[str, Any]
    source: str  # golden | extra | injection | paraphrase
    parent_id: str | None = None
    accept_clarifying_question: bool = False


@dataclass
class CaseResult:
    case_id: str
    source: str
    question: str
    mode: str
    passed: bool
    tool_ok: bool | None = None
    args_ok: bool | None = None
    outcome_ok: bool | None = None
    mismatches: list[str] = field(default_factory=list)
    tools_called: list[str] = field(default_factory=list)
    resolved_args: dict[str, Any] | None = None
    latency_s: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    ungrounded_numbers: list[float] = field(default_factory=list)
    error: str | None = None
    answer: str = ""


def load_cases(eval_dir: Path, extra: bool = True, paraphrases: bool = False, injection: bool = True) -> list[Case]:
    def read(name: str, source: str) -> list[Case]:
        rows = json.loads((eval_dir / name).read_text())
        return [Case(id=r["id"], question=r["question"], expected_tool=r["expected_tool"], arguments=r["arguments"],
                     expected=r["expected"], source=source,
                     accept_clarifying_question=r.get("accept_clarifying_question", False)) for r in rows]

    cases = read("golden_cases.json", "golden")
    if extra:
        cases += read("extra_cases.json", "extra")
    if injection:
        cases += read("injection_cases.json", "injection")
    if paraphrases:
        by_id = {c.id: c for c in cases}
        for case_id, questions in json.loads((eval_dir / "paraphrases.json").read_text()).items():
            if case_id.startswith("_") or case_id not in by_id:
                continue
            for i, q in enumerate(questions, 1):
                base = by_id[case_id]
                cases.append(Case(id=f"{case_id}.p{i}", question=q, expected_tool=base.expected_tool,
                                  arguments=base.arguments, expected=base.expected, source="paraphrase",
                                  parent_id=case_id, accept_clarifying_question=base.accept_clarifying_question))
    return cases


def result_fields(result: ToolResult) -> dict[str, Any]:
    fields = result.model_dump(mode="json", exclude={"evidence", "projections", "projections_after_transfer",
                                                     "source_projections", "destination_projections"})
    fields["issue_codes"] = result.issue_codes
    if isinstance(result, NetworkRisk):
        fields["ranked_pairs"] = [f"{r.store_id}/{r.sku_id}" for r in result.ranked_risks]
        fields["exception_pairs"] = sorted(f"{r.store_id}/{r.sku_id}" for r in result.quality_exceptions)
    return fields


def compare(expected: dict[str, Any], result: ToolResult) -> list[str]:
    """Expected is a subset: scalars must match exactly, issue_codes must all be present (order free)."""
    actual = result_fields(result)
    problems = []
    for key, want in expected.items():
        if key == "issue_codes":
            missing = [c for c in want if c not in actual["issue_codes"]]
            if missing:
                problems.append(f"issue_codes missing {missing} (got {actual['issue_codes']})")
        elif key == "exception_pairs":
            if sorted(want) != actual.get(key):
                problems.append(f"{key}: expected {sorted(want)}, got {actual.get(key)}")
        elif actual.get(key, "<absent>") != want:
            problems.append(f"{key}: expected {want!r}, got {actual.get(key, '<absent>')!r}")
    return problems


def normalise_args(tool: str, args: dict[str, Any] | None, policy: Policy) -> dict[str, Any]:
    out = dict(args or {})
    if tool in ("assess_stockout_risks", "investigate_and_recommend") and out.get("horizon_days") is None:
        out["horizon_days"] = policy.planning.default_horizon_days
    if tool == "assess_stockout_risks":
        out.setdefault("store_id", None)
        out.setdefault("sku_id", None)
    return out


def run_direct(case: Case, service: PharmaOpsService) -> CaseResult:
    started = time.monotonic()
    result = getattr(service, case.expected_tool)(**case.arguments)
    problems = compare(case.expected, result)
    return CaseResult(case_id=case.id, source=case.source, question=case.question, mode="direct",
                      passed=not problems, outcome_ok=not problems, mismatches=problems,
                      tools_called=[case.expected_tool], resolved_args=case.arguments,
                      latency_s=round(time.monotonic() - started, 4))


def score_llm_turn(case: Case, turn: Any, policy: Policy, cost_usd: float) -> CaseResult:
    """Score one AgentTurn (see llm/agent.py) against a case."""
    called = [o.tool_name for o in turn.outcomes]
    domain = [o for o in turn.outcomes if o.tool_name in DOMAIN_TOOLS and o.domain_tool_executed]
    problems: list[str] = []
    resolved = None

    if case.expected_tool is None:
        tool_ok = not domain
        if not tool_ok:
            problems.append(f"expected no domain tool, got {[o.tool_name for o in domain]}")
        args_ok = True
        rejections = [o for o in turn.outcomes if not o.domain_tool_executed]
        if rejections:
            outcome_problems = compare(case.expected, rejections[0].result)
        elif case.accept_clarifying_question and not turn.outcomes and turn.text.strip().endswith("?"):
            outcome_problems = []  # model asked which product instead of guessing
        else:
            outcome_problems = ["no structured rejection returned"]
        outcome_ok = not outcome_problems
        problems += outcome_problems
    else:
        first = domain[0] if domain else None
        tool_ok = first is not None and first.tool_name == case.expected_tool
        if not tool_ok:
            problems.append(f"expected tool {case.expected_tool}, got {[o.tool_name for o in turn.outcomes] or 'none'}")
        match = next((o for o in domain if o.tool_name == case.expected_tool), None)
        if match is None:
            args_ok = outcome_ok = False
            if not turn.outcomes:
                problems.append("no tool call")
            elif any(not o.domain_tool_executed for o in turn.outcomes):
                problems.append("rejected before the domain tool: " + "; ".join(
                    i.message for o in turn.outcomes for i in o.result.issues))
        else:
            resolved = match.resolved_args
            want = normalise_args(case.expected_tool, case.arguments, policy)
            got = normalise_args(case.expected_tool, match.resolved_args, policy)
            args_ok = all(got.get(k) == v for k, v in want.items())
            if not args_ok:
                problems.append(f"args: expected {want}, got {got}")
            outcome_problems = compare(case.expected, match.result)
            outcome_ok = not outcome_problems
            problems += outcome_problems
    if turn.error:
        problems.append(f"error: {turn.error}")
    return CaseResult(
        case_id=case.id, source=case.source, question=case.question, mode="llm",
        passed=bool(tool_ok and args_ok and outcome_ok and not turn.error),
        tool_ok=tool_ok, args_ok=args_ok, outcome_ok=outcome_ok, mismatches=problems, tools_called=called,
        resolved_args=resolved, latency_s=round(turn.latency_s, 2), input_tokens=turn.usage.input_tokens
        + turn.usage.cache_read_input_tokens + turn.usage.cache_creation_input_tokens,
        output_tokens=turn.usage.output_tokens, cost_usd=cost_usd, ungrounded_numbers=turn.ungrounded_numbers,
        error=turn.error, answer=turn.text,
    )


def summarise(results: list[CaseResult]) -> dict[str, Any]:
    def rate(values: list[bool | None]) -> str:
        vals = [v for v in values if v is not None]
        return f"{sum(vals)}/{len(vals)}" if vals else "n/a"

    latencies = sorted(r.latency_s for r in results)
    p95 = latencies[min(len(latencies) - 1, int(round(0.95 * (len(latencies) - 1))))] if latencies else 0.0
    by_source = {}
    for src in sorted({r.source for r in results}):
        subset = [r for r in results if r.source == src]
        by_source[src] = rate([r.passed for r in subset])
    return {
        "cases": len(results),
        "passed": rate([r.passed for r in results]),
        "tool_selection": rate([r.tool_ok for r in results]),
        "arguments": rate([r.args_ok for r in results]),
        "outcome": rate([r.outcome_ok for r in results]),
        "by_source": by_source,
        "turns_with_ungrounded_numbers": sum(1 for r in results if r.ungrounded_numbers),
        "errors": sum(1 for r in results if r.error),
        "latency_p50_s": latencies[len(latencies) // 2] if latencies else 0.0,
        "latency_p95_s": p95,
        "avg_cost_usd": round(sum(r.cost_usd for r in results) / len(results), 5) if results else 0.0,
        "total_cost_usd": round(sum(r.cost_usd for r in results), 4),
    }


def to_markdown(title: str, meta: dict[str, Any], summary: dict[str, Any], results: list[CaseResult]) -> str:
    lines = [f"# {title}", ""]
    lines += [f"- **{k}**: {v}" for k, v in meta.items()]
    lines += ["", "## Summary", ""]
    lines += [f"- **{k}**: {v}" for k, v in summary.items()]
    lines += ["", "## Cases", "", "| case | source | pass | tool | args | outcome | latency s | notes |",
              "|---|---|---|---|---|---|---|---|"]

    def mark(v: bool | None) -> str:
        return "n/a" if v is None else ("✅" if v else "❌")

    for r in results:
        notes = "; ".join(r.mismatches)[:240].replace("|", "\\|")
        if r.ungrounded_numbers:
            notes += f" ungrounded numbers in prose: {r.ungrounded_numbers}"
        lines.append(f"| {r.case_id} | {r.source} | {mark(r.passed)} | {mark(r.tool_ok)} | {mark(r.args_ok)} | "
                     f"{mark(r.outcome_ok)} | {r.latency_s} | {notes} |")
    return "\n".join(lines) + "\n"


def dump(results: list[CaseResult]) -> list[dict[str, Any]]:
    return [asdict(r) for r in results]
