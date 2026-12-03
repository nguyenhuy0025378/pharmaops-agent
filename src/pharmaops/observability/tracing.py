"""Step-level trace log: what every model call, tool call, procedure step and row did, per turn.

IDs link everything:  session_id (browser session / eval run)  ->  turn_id (one question)  ->  call_id (one tool
call, "<turn_id>.<n>")  ->  step / row lines. audit.jsonl holds one line per turn with the same turn_id.

Every line carries ``ts_utc`` and ``ts_local`` (the machine's timezone), so "the question asked on 3 Dec around
13:00" can be found with ``uv run pharmaops-trace find --at "2026-12-03 13:00"``.

Level (``PHARMAOPS_TRACE``): ``off`` | ``steps`` (model calls, tool calls, step summaries, rows) | ``full``
(default: also one ``result`` line per tool call with the complete typed result - the full evidence: SQL, bound
parameters, record IDs, every calculation's formula and inputs, excluded records, projections). The UI shows only
the step summaries; the complete evidence lives here.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pharmaops.models import ToolResult

TraceLevel = Literal["off", "steps", "full"]


def new_session_id() -> str:
    return "s-" + uuid.uuid4().hex[:8]


def new_turn_id() -> str:
    return "t-" + uuid.uuid4().hex[:10]


def timestamps() -> tuple[str, str]:
    now = datetime.now(UTC)
    return now.isoformat(timespec="milliseconds"), now.astimezone().isoformat(timespec="seconds")


def trace_level() -> TraceLevel:
    level = (os.getenv("PHARMAOPS_TRACE") or "full").strip().lower()
    return level if level in ("off", "steps", "full") else "full"  # type: ignore[return-value]


def key_values(result: ToolResult) -> dict[str, Any]:
    """Small, comparable snapshot of a result (scalars only) - what `replay` checks against."""
    data = result.model_dump(mode="json", exclude={"evidence", "summary", "issues", "projections",
                                                   "projections_after_transfer", "source_projections",
                                                   "destination_projections", "alternatives", "ranked_risks",
                                                   "quality_exceptions", "candidates"})
    out = {k: v for k, v in data.items() if v is None or isinstance(v, (str, int, float, bool))}
    out["issue_codes"] = result.issue_codes
    return out


class TraceLog:
    def __init__(self, path: Path | None, level: TraceLevel | None = None) -> None:
        self.level: TraceLevel = level or trace_level()
        self.path = path if self.level != "off" else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def _write(self, lines: list[dict[str, Any]]) -> None:
        if not self.path or not lines:
            return
        with self.path.open("a", encoding="utf-8") as fh:
            for line in lines:
                fh.write(json.dumps(line, default=str, ensure_ascii=False) + "\n")

    def _base(self, kind: str, session_id: str | None, turn_id: str, channel: str, **extra: Any) -> dict[str, Any]:
        ts_utc, ts_local = timestamps()
        return {"ts_utc": ts_utc, "ts_local": ts_local, "kind": kind, "session_id": session_id, "turn_id": turn_id,
                "channel": channel, **extra}

    def model_call(self, *, session_id: str | None, turn_id: str, channel: str, index: int, stop_reason: str | None,
                   tool_uses: list[str], input_tokens: int, output_tokens: int, ms: float,
                   error: str | None = None) -> None:
        """Step UNDERSTAND: what the model decided on this call."""
        self._write([self._base("model_call", session_id, turn_id, channel, index=index, stop_reason=stop_reason,
                                tool_uses=tool_uses, input_tokens=input_tokens, output_tokens=output_tokens,
                                ms=round(ms, 1), error=error)])

    def tool_call(self, *, session_id: str | None, turn_id: str, channel: str, index: int, outcome: Any,
                  ms: float) -> str:
        """Steps RESOLVE..DECIDE: one line for the call, one per procedure step, one per row."""
        call_id = f"{turn_id}.{index}"
        r = outcome.result
        common = {"call_id": call_id, "tool": outcome.tool_name}
        lines = [self._base(
            "tool_call", session_id, turn_id, channel, **common, raw_input=outcome.raw_input,
            resolved_args=outcome.resolved_args, domain_tool_executed=outcome.domain_tool_executed,
            status="error" if outcome.error else r.status.value, issue_codes=r.issue_codes, ms=round(ms, 1),
            key_values=key_values(r), error=outcome.error, failed_step=outcome.failed_step,
            traceback=outcome.traceback)]
        ev = getattr(r, "evidence", None)
        if ev is not None:
            for n, step in enumerate(ev.step_log, 1):
                lines.append(self._base("step", session_id, turn_id, channel, **common, procedure=ev.procedure,
                                        seq=n, step=step.name, status=step.status, note=step.note,
                                        tables=list(step.tables), queries=list(step.queries),
                                        results=step.calculations, issue_codes=list(step.issue_codes),
                                        excluded=list(step.excluded_records)))
            for row in ev.rows:
                lines.append(self._base("row", session_id, turn_id, channel, **common, procedure=ev.procedure,
                                        row=row.row, status=row.status, issue_codes=list(row.issue_codes),
                                        values=row.values))
        if self.level == "full":
            lines.append(self._base("result", session_id, turn_id, channel, **common,
                                    result=r.model_dump(mode="json")))
        self._write(lines)
        return call_id


def traced_execute(tool: str, args: dict[str, Any], service: Any, resolver: Any, trace: TraceLog | None, *,
                   session_id: str | None, turn_id: str, channel: str, index: int):
    """Run a tool through tools.execute_tool and write its trace lines."""
    from pharmaops.tools.router import execute_tool  # local import: tools -> service -> models; avoid import cycles

    started = time.perf_counter()
    outcome = execute_tool(tool, args, service, resolver)
    if trace is not None:
        trace.tool_call(session_id=session_id, turn_id=turn_id, channel=channel, index=index, outcome=outcome,
                        ms=(time.perf_counter() - started) * 1000)
    return outcome
