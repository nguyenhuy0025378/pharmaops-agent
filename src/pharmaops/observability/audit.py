"""Append-only audit log: one JSON line per turn (question, tool calls, decisions, versions, cost).

Written to build/logs/audit.jsonl. No secrets are written (API keys never enter the record). The demo has no
authentication: a turn is found by local date-time, session id or turn id (``uv run pharmaops-trace find``),
and its step-by-step detail lives in trace.jsonl under the same turn id.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pharmaops.observability.tracing import new_turn_id, timestamps
from pharmaops.tools.router import ToolOutcome


def outcome_record(o: ToolOutcome) -> dict[str, Any]:
    r = o.result
    return {
        "tool": o.tool_name,
        "raw_input": o.raw_input,
        "resolved_args": o.resolved_args,
        "domain_tool_executed": o.domain_tool_executed,
        "status": r.status.value,
        "issue_codes": r.issue_codes,
        "action_authorized": getattr(r, "action_authorized", False),
        "requires_approval": getattr(r, "requires_approval", False),
        "error": o.error,
        "failed_step": o.failed_step,
    }


class AuditLog:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, *, channel: str, question: str, outcomes: list[ToolOutcome], policy_version: str,
              data_version: str, session_id: str | None = None, turn_id: str | None = None,
              provider: str | None = None, model: str | None = None, effort: str | None = None,
              answer: str = "", input_flags: list[str] | None = None, ungrounded_numbers: list[float] | None = None,
              error: str | None = None, latency_s: float | None = None, usage: dict[str, Any] | None = None,
              cost_usd: float | None = None) -> dict[str, Any]:
        ts_utc, ts_local = timestamps()
        record = {
            "turn_id": turn_id or new_turn_id(),
            "session_id": session_id,
            "ts_utc": ts_utc,
            "ts_local": ts_local,
            "channel": channel,  # chat | direct_tool | eval
            "provider": provider,
            "model": model,
            "effort": effort,
            "policy_version": policy_version,
            "data_version": data_version,
            "question": question,
            "input_flags": input_flags or [],
            "tool_calls": [outcome_record(o) for o in outcomes],
            "any_action_authorized": any(getattr(o.result, "action_authorized", False) for o in outcomes),
            "answer": answer,
            "ungrounded_numbers": ungrounded_numbers or [],
            "error": error,
            "latency_s": round(latency_s, 3) if latency_s is not None else None,
            "usage": usage,
            "cost_usd": cost_usd,
        }
        if self.path:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
        return record
