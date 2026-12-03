"""Step-level tracing: step attribution, rows, crash capture, id linking, lookup by time, replay."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from pharmaops.config import LLMConfig
from pharmaops.llm.agent import Agent
from pharmaops.observability import trace_cli
from pharmaops.observability.tracing import TraceLog, new_turn_id, traced_execute
from pharmaops.tools.router import execute_tool

# ----------------------------------------------------------------------------- what the evidence records


def test_each_step_records_what_it_did(service):
    ev = service.validate_transfer("SKU-002", "C", "D", 100).evidence
    steps = {s.name: s for s in ev.step_log}
    assert [s.name for s in ev.step_log] == list(ev.steps)
    assert steps["reconcile_both_locations"].status == "provisional"
    assert "inventory_conflict" in steps["reconcile_both_locations"].issue_codes
    assert steps["reconcile_both_locations"].calculations["usable_starting_stock_C_SKU-002"] == 80
    assert any(q.startswith("Q_WMS_INVENTORY") for q in steps["reconcile_both_locations"].queries)
    assert steps["calculate_eligible_stock"].calculations["max_transferable_from_C"] == 30
    assert steps["simulate_source_and_destination"].status == "blocked"
    assert "insufficient_surplus" in steps["simulate_source_and_destination"].issue_codes
    assert steps["enforce_policies"].status == "blocked"


def test_network_logs_one_row_per_pair(service):
    ev = service.assess_stockout_risks().evidence
    rows = {r.row: r for r in ev.rows}
    assert len(rows) == 50
    assert rows["E/SKU-010"].status == "blocked" and "missing_forecast" in rows["E/SKU-010"].issue_codes
    assert rows["C/SKU-002"].values["discrepancy_pct"] == 20.0
    assert {s.name: s.status for s in ev.step_log}["validate_forecast"] == "blocked"


def test_recommendation_logs_candidate_rows(service):
    ev = service.investigate_and_recommend("SKU-001", "A").evidence
    rows = {r.row: r for r in ev.rows}
    assert rows["source B/SKU-001"].values["provisional_max"] == 130 and rows["source B/SKU-001"].values["feasible"]
    assert rows["source C/SKU-001"].values["feasible"] is False


# ----------------------------------------------------------------------------- crash capture


def test_crash_is_caught_with_failing_step(ctx, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("simulated bug")

    monkeypatch.setattr("pharmaops.procedures.transfer_checks.max_transferable", boom)
    outcome = execute_tool("validate_transfer", {"product": "Paracetamol", "source_store": "B",
                                                 "destination_store": "A", "quantity": 80}, ctx.service, ctx.resolver)
    assert outcome.result.issue_codes == ["internal_error"] and outcome.result.action_authorized is False
    assert outcome.failed_step == "validate_transfer.calculate_eligible_stock"
    assert "RuntimeError: simulated bug" == outcome.error and "simulated bug" in outcome.traceback


# ----------------------------------------------------------------------------- linking and lookup


def _cfg() -> LLMConfig:
    return LLMConfig(provider="anthropic", model="claude-opus-5-5", api_key="test", base_url=None, effort="medium",
                     fallbacks=False, strict_tools=True)


def _response(*content, stop="end_turn"):
    return SimpleNamespace(content=list(content), stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0))


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.messages = self
        self.beta = SimpleNamespace(messages=self)

    def create(self, **kwargs):
        return self.script.pop(0)


def _run_turn(ctx, tmp_path, question="Which products are most at risk this week?", tool_input=None):
    client = FakeClient([
        _response(SimpleNamespace(type="tool_use", id="t1", name="assess_stockout_risks", input=tool_input or {}),
                  stop="tool_use"),
        _response(SimpleNamespace(type="text", text="Store D Vitamin C is the top risk.")),
    ])
    agent = Agent(_cfg(), ctx.service, ctx.resolver, ctx.policy, client=client, log_dir=tmp_path)
    return agent.run(question, session_id="s-test0001")


def test_trace_and_audit_share_ids(ctx, tmp_path):
    turn = _run_turn(ctx, tmp_path)
    audit = trace_cli.read_jsonl(tmp_path / "audit.jsonl")
    lines = trace_cli.read_jsonl(tmp_path / "trace.jsonl")
    assert audit[-1]["turn_id"] == turn.turn_id and audit[-1]["session_id"] == "s-test0001"
    assert {line["turn_id"] for line in lines} == {turn.turn_id}
    assert {line["session_id"] for line in lines} == {"s-test0001"}
    kinds = [line["kind"] for line in lines]
    assert kinds.count("model_call") == 2 and kinds.count("tool_call") == 1
    assert kinds.count("step") == 5 and kinds.count("row") == 50
    assert all(line["ts_local"] and line["ts_utc"] for line in lines)


def test_find_by_local_time_window_and_text(ctx, tmp_path):
    turn = _run_turn(ctx, tmp_path)
    audit = trace_cli.read_jsonl(tmp_path / "audit.jsonl")
    now_local = datetime.now().astimezone()
    assert [r["turn_id"] for r in trace_cli.find_turns(audit, at=now_local, window_min=5)] == [turn.turn_id]
    assert trace_cli.find_turns(audit, at=now_local - timedelta(hours=3), window_min=30) == []
    assert trace_cli.find_turns(audit, day=now_local.date(), text="AT RISK")
    assert trace_cli.find_turns(audit, text="paracetamol") == []
    naive = trace_cli.parse_local(now_local.strftime("%Y-%m-%d %H:%M"))
    assert naive.tzinfo is not None and abs(naive - now_local) < timedelta(minutes=1)


def test_show_prints_steps(ctx, tmp_path, capsys):
    turn = _run_turn(ctx, tmp_path)
    assert trace_cli.main(["--log-dir", str(tmp_path), "show", turn.turn_id[:6]]) == 0
    out = capsys.readouterr().out
    assert "reconcile_inventory" in out and "assess_stockout_risks" in out and "E/SKU-010" in out


def test_replay_matches_and_detects_drift(ctx, tmp_path):
    log = TraceLog(tmp_path / "trace.jsonl", level="steps")
    turn_id = new_turn_id()
    traced_execute("validate_transfer", {"product": "Paracetamol", "source_store": "B", "destination_store": "A",
                                         "quantity": 80}, ctx.service, ctx.resolver, log,
                   session_id="s-x", turn_id=turn_id, channel="direct_tool", index=1)
    lines = trace_cli.read_jsonl(tmp_path / "trace.jsonl")
    turn = {"turn_id": turn_id}
    assert trace_cli.replay(turn, lines, ctx.service) == [(f"{turn_id}.1", True, [])]
    lines[0]["key_values"]["provisional_transferable_packs"] = 999  # pretend the logged answer differed
    (call_id, same, diffs), = trace_cli.replay(turn, lines, ctx.service)
    assert not same and "provisional_transferable_packs" in diffs[0]


def test_crash_in_agent_turn_is_logged_and_flagged_to_model(ctx, tmp_path, monkeypatch):
    monkeypatch.setattr("pharmaops.procedures.pair_assessment.reconcile", lambda *a, **k: (_ for _ in ()).throw(KeyError("bad row")))
    client = FakeClient([
        _response(SimpleNamespace(type="tool_use", id="t1", name="assess_stockout_risks",
                                  input={"product": "Paracetamol", "store": "A"}), stop="tool_use"),
        _response(SimpleNamespace(type="text", text="An internal error occurred; no answer.")),
    ])
    agent = Agent(_cfg(), ctx.service, ctx.resolver, ctx.policy, client=client, log_dir=tmp_path)
    turn = agent.run("When will A run out of paracetamol?", session_id="s-crash")
    assert turn.messages[2]["content"][0]["is_error"] is True
    call = next(line for line in trace_cli.read_jsonl(tmp_path / "trace.jsonl") if line["kind"] == "tool_call")
    assert call["status"] == "error" and call["failed_step"] == "assess_stockout_risks.reconcile_inventory"
    assert "KeyError" in call["traceback"]
    audit = trace_cli.read_jsonl(tmp_path / "audit.jsonl")[-1]
    assert audit["tool_calls"][0]["failed_step"] == "assess_stockout_risks.reconcile_inventory"


@pytest.mark.parametrize("level", ["off", "steps", "full"])
def test_trace_levels(ctx, tmp_path, level):
    log = TraceLog(tmp_path / "trace.jsonl", level=level)
    traced_execute("assess_stockout_risks", {"product": "Paracetamol", "store": "A"}, ctx.service, ctx.resolver, log,
                   session_id="s", turn_id="t-1", channel="direct_tool", index=1)
    lines = trace_cli.read_jsonl(tmp_path / "trace.jsonl")
    if level == "off":
        assert lines == []
    else:
        kinds = {line["kind"] for line in lines}
        assert {"tool_call", "step", "row"} <= kinds
        assert ("result" in kinds) is (level == "full")
        assert all(line["note"] for line in lines if line["kind"] == "step")
        if level == "full":  # the complete evidence lives in the trace, not the UI
            result = next(line["result"] for line in lines if line["kind"] == "result")
            ev = result["evidence"]
            assert ev["queries"][0]["sql"] and ev["queries"][0]["record_ids"]
            assert ev["calculations"][0]["inputs"] and ev["calculations"][0]["formula"]
            assert result["projections"] and result["status"] == "valid"


def test_every_step_has_a_summary_and_tables_where_data_is_read(service):
    for result in (service.assess_stockout_risks(), service.investigate_and_recommend("SKU-001", "A"),
                   service.validate_transfer("SKU-002", "C", "D", 100), service.assess_stockout_risks(7, "E", "SKU-010")):
        log = result.evidence.step_log
        assert all(step.note for step in log), result.evidence.procedure
        assert any("inventory_wms + sku_mapping" in t for step in log for t in step.tables)
    blocked_pair = {s.name: s.status for s in service.assess_stockout_risks(7, "E", "SKU-010").evidence.step_log}
    assert blocked_pair["validate_forecast"] == "blocked" and blocked_pair["project_daily_inventory"] == "skipped"
    rec = {s.name: s.status for s in service.investigate_and_recommend("SKU-001", "A").evidence.step_log}
    assert rec["validate_candidates"] == "ok"  # one feasible source is enough


def test_show_result_flag_prints_full_evidence(ctx, tmp_path, capsys):
    turn = _run_turn(ctx, tmp_path, tool_input={"product": "Paracetamol", "store": "A"})
    trace_cli.main(["--log-dir", str(tmp_path), "show", turn.turn_id, "--result"])
    out = capsys.readouterr().out
    assert "full result of" in out and '"sql"' in out and "BAT-A-SKU-001-1" in out


def test_ui_step_evidence_is_compact_and_traceable(service):
    from pharmaops.ui.components import step_evidence

    ev = service.validate_transfer("SKU-002", "C", "D", 100).evidence
    steps = {s.name: s for s in ev.step_log}
    eligible = step_evidence(ev, steps["calculate_eligible_stock"])
    assert any("safety stock" in f for f in eligible["formulas"])
    assert {"POL-C-SKU-002", "BAT-C-SKU-002-1"} <= set(eligible["records"])
    recon = step_evidence(ev, steps["reconcile_both_locations"])
    assert any(q.startswith("Q_WMS_INVENTORY") and "SKU-002" in q for q in recon["queries"])
    assert "BAT-C-SKU-002-2" in recon["excluded"]
    network = service.assess_stockout_risks().evidence
    big = step_evidence(network, next(s for s in network.step_log if s.name == "reconcile_inventory"))
    assert len(big["records"]) <= 16 and big["records"][-1].startswith("… +")  # capped for the screen
    assert all("(×" in f for f in big["formulas"])  # 50 pairs -> each formula listed once with a count
