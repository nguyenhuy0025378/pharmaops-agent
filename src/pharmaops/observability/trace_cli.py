"""Find, inspect and replay logged turns.

    uv run pharmaops-trace find --at "2026-12-03 13:00"            # +/- 30 min, local time
    uv run pharmaops-trace find --date 2026-12-03 --text risk
    uv run pharmaops-trace show t-a1f9c2e4d1                      # every step of that turn
    uv run pharmaops-trace show t-a1f9 --rows                     # also every row (store/product)
    uv run pharmaops-trace show t-a1f9 --result                   # also the full evidence + raw result
    uv run pharmaops-trace replay t-a1f9c2e4d1                    # re-run its tool calls, compare

Turn ids may be shortened to any unique prefix. Times without an offset are read in this machine's timezone.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from pharmaops.config import Paths
from pharmaops.observability.tracing import key_values

STATUS_MARK = {"ok": "✓", "valid": "✓", "warning": "!", "provisional": "~", "blocked": "✗", "error": "💥",
               "skipped": "-"}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for r in records:  # audit lines written before session/turn tracing existed only had "ts" (UTC)
        if "ts_utc" not in r and "ts" in r:
            r["ts_utc"] = r["ts"]
            r["ts_local"] = datetime.fromisoformat(r["ts"]).astimezone().isoformat(timespec="seconds")
    return [r for r in records if "ts_utc" in r or "kind" in r]


def parse_local(text: str) -> datetime:
    """'2026-12-03 13:00' (local time) or an ISO string with an offset -> aware datetime."""
    dt = datetime.fromisoformat(text.strip().replace(" ", "T", 1) if "T" not in text else text.strip())
    return dt if dt.tzinfo else dt.astimezone()  # naive -> this machine's timezone


def find_turns(records: Iterable[dict[str, Any]], at: datetime | None = None, window_min: int = 30,
               day: date | None = None, text: str | None = None, session: str | None = None) -> list[dict[str, Any]]:
    out = []
    for r in records:
        ts = datetime.fromisoformat(r["ts_utc"])
        local = datetime.fromisoformat(r["ts_local"])
        if at is not None and abs(ts - at) > timedelta(minutes=window_min):
            continue
        if day is not None and local.date() != day:
            continue
        if text and text.lower() not in (r.get("question") or "").lower():
            continue
        if session and not (r.get("session_id") or "").startswith(session):
            continue
        out.append(r)
    return sorted(out, key=lambda r: r["ts_utc"])


def resolve_turn(records: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    hits = [r for r in records if r["turn_id"].startswith(prefix)]
    if not hits:
        raise SystemExit(f"No turn starting with {prefix!r} in the audit log.")
    if len(hits) > 1:
        raise SystemExit(f"{prefix!r} matches {len(hits)} turns; use more characters.")
    return hits[0]


def _turn_status(r: dict[str, Any]) -> str:
    if r.get("error"):
        return "error"
    statuses = [c["status"] for c in r.get("tool_calls", [])]
    if any(c.get("error") for c in r.get("tool_calls", [])):
        return "error"
    return ",".join(dict.fromkeys(statuses)) or "no tool"


def print_find(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("No matching turns.")
        return
    print(f"{'local time':<20} {'session':<11} {'turn':<13} {'channel':<12} {'status':<20} question")
    for r in rows:
        local = datetime.fromisoformat(r["ts_local"]).strftime("%Y-%m-%d %H:%M:%S")
        q = (r.get("question") or "").replace("\n", " ")
        print(f"{local:<20} {(r.get('session_id') or '-'):<11} {r['turn_id']:<13} {r['channel']:<12} "
              f"{_turn_status(r):<20} {q[:70]}")


def print_show(turn: dict[str, Any], trace: list[dict[str, Any]], all_rows: bool, show_result: bool = False) -> None:
    lines = [t for t in trace if t.get("turn_id") == turn["turn_id"]]
    print(f"turn     {turn['turn_id']}   session {turn.get('session_id') or '-'}   channel {turn['channel']}")
    print(f"time     {turn['ts_local']}  (utc {turn['ts_utc']})")
    print(f"versions policy {turn['policy_version']} · data {turn['data_version']} · model {turn.get('model') or '-'}")
    print(f"question {turn['question']}")
    if turn.get("input_flags"):
        print(f"flags    {', '.join(turn['input_flags'])}")
    print()
    if not lines:
        print("(no trace lines for this turn - tracing off, or the turn ran before tracing was enabled)")
    for t in lines:
        if t["kind"] == "model_call":
            tools = ", ".join(t["tool_uses"]) or "-"
            err = f"  ERROR {t['error']}" if t.get("error") else ""
            print(f"model call {t['index']}  stop={t['stop_reason']}  tools={tools}  "
                  f"tokens {t['input_tokens']}/{t['output_tokens']}  {t['ms']} ms{err}")
        elif t["kind"] == "tool_call":
            mark = STATUS_MARK.get(t["status"], "?")
            print(f"{mark} {t['call_id']}  {t['tool']}  args={json.dumps(t['resolved_args'] or t['raw_input'])}  "
                  f"→ {t['status'].upper()}  {t['ms']} ms  issues={t['issue_codes']}")
            if t.get("error"):
                print(f"    💥 {t['error']}  in step {t.get('failed_step')}")
                print("    " + (t.get("traceback") or "").strip().replace("\n", "\n    "))
        elif t["kind"] == "step":
            mark = STATUS_MARK.get(t["status"], "?")
            summary = t.get("note") or ", ".join(f"{k}={v}" for k, v in t["results"].items())
            extra = f"  issues={t['issue_codes']}" if t["issue_codes"] else ""
            print(f"    {mark} {t['seq']}. {t['step']:<32} {t['status']:<11} {summary[:140]}{extra}")
            if t.get("tables"):
                print(f"         read: {', '.join(t['tables'])}")
        elif t["kind"] == "result" and show_result:
            print(f"    full result of {t['call_id']} (evidence + raw JSON):")
            print("    " + json.dumps(t["result"], indent=2, ensure_ascii=False).replace("\n", "\n    "))
        elif t["kind"] == "row" and (all_rows or t["status"] not in ("valid", "ok") or t["issue_codes"]):
            mark = STATUS_MARK.get(t["status"], "?")
            vals = ", ".join(f"{k}={v}" for k, v in t["values"].items() if v is not None)
            print(f"      row {mark} {t['row']:<22} {t['status']:<11} {vals[:120]}  {t['issue_codes'] or ''}")
    rows = [t for t in lines if t["kind"] == "row"]
    if rows and not all_rows:
        print(f"      ({len(rows)} rows logged; showing only non-valid ones - add --rows for all)")
    print()
    if turn.get("answer"):
        print(f"answer   {turn['answer']}")
    if turn.get("ungrounded_numbers"):
        print(f"WARNING  numbers in the answer not found in results: {turn['ungrounded_numbers']}")
    if turn.get("error"):
        print(f"ERROR    {turn['error']}")
    if turn.get("latency_s") is not None:
        print(f"latency  {turn['latency_s']} s · cost ~${turn.get('cost_usd') or 0}")


def replay(turn: dict[str, Any], trace: list[dict[str, Any]], service: Any) -> list[tuple[str, bool, list[str]]]:
    """Re-run each domain tool call with its logged canonical arguments (no LLM) and compare key values."""
    calls = [t for t in trace if t.get("turn_id") == turn["turn_id"] and t["kind"] == "tool_call"]
    results = []
    for call in calls:
        if not call.get("domain_tool_executed") or not call.get("resolved_args"):
            results.append((call["call_id"], True, ["not a domain call - nothing to replay"]))
            continue
        args = {k: v for k, v in call["resolved_args"].items() if v is not None or k in ("store_id", "sku_id")}
        fresh = key_values(getattr(service, call["tool"])(**args))
        logged = call.get("key_values") or {}
        diffs = [f"{k}: logged {logged.get(k)!r} -> now {fresh.get(k)!r}"
                 for k in sorted(set(logged) | set(fresh)) if logged.get(k) != fresh.get(k)]
        results.append((call["call_id"], not diffs, diffs))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find, inspect and replay logged PharmaOps turns")
    parser.add_argument("--log-dir", type=Path, default=Paths().log_dir)
    sub = parser.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find", help="list turns by time, date, text or session")
    f.add_argument("--at", help='local time, e.g. "2026-12-03 13:00" (or ISO with offset)')
    f.add_argument("--window", type=int, default=30, help="minutes either side of --at (default 30)")
    f.add_argument("--date", type=date.fromisoformat, help="local date, e.g. 2026-12-03")
    f.add_argument("--text", help="substring of the question")
    f.add_argument("--session", help="session id (or prefix)")
    s = sub.add_parser("show", help="print every step of one turn")
    s.add_argument("turn_id")
    s.add_argument("--rows", action="store_true", help="show every row, not only non-valid ones")
    s.add_argument("--result", action="store_true", help="also print the stored full result (evidence + raw JSON)")
    r = sub.add_parser("replay", help="re-run a turn's tool calls without the LLM and compare")
    r.add_argument("turn_id")
    args = parser.parse_args(argv)

    audit = read_jsonl(args.log_dir / "audit.jsonl")
    trace = read_jsonl(args.log_dir / "trace.jsonl")
    if args.cmd == "find":
        print_find(find_turns(audit, at=parse_local(args.at) if args.at else None, window_min=args.window,
                              day=args.date, text=args.text, session=args.session))
        return 0
    turn = resolve_turn(audit, args.turn_id)
    if args.cmd == "show":
        print_show(turn, trace, args.rows, args.result)
        return 0

    from pharmaops.bootstrap import build_context

    ctx = build_context()
    if ctx.service.data_version != turn["data_version"]:
        print(f"Note: data changed since the turn (logged {turn['data_version']}, now {ctx.service.data_version}); "
              "differences may come from the data, not the code.")
    outcome = replay(turn, trace, ctx.service)
    if not outcome:
        print("No tool calls logged for this turn.")
    for call_id, same, diffs in outcome:
        print(f"{'MATCH' if same else 'DIFF '}  {call_id}" + ("" if same else "\n  " + "\n  ".join(diffs)))
    return 0 if all(same for _, same, _ in outcome) else 1


if __name__ == "__main__":
    sys.exit(main())
