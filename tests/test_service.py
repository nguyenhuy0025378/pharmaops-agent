"""Service over the real fixture data (golden/extra cases) and the generated edge-case dataset."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pharmaops.config import Paths
from pharmaops.evaluation import load_cases, run_direct
from pharmaops.models import Severity, Status
from pharmaops.ontology.integrity import data_quality_report

EVAL_DIR = Paths().root / "evaluation"
TOOL_CASES = [c for c in load_cases(EVAL_DIR) if c.expected_tool]


@pytest.mark.parametrize("case", TOOL_CASES, ids=[c.id for c in TOOL_CASES])
def test_golden_and_extra_cases_direct(service, case):
    result = run_direct(case, service)
    assert result.passed, result.mismatches


def test_every_number_traces_to_records(service):
    rec = service.investigate_and_recommend("SKU-001", "A")
    ev = rec.evidence
    queried = {rid for q in ev.queries for rid in q.record_ids}
    cited = {rid for c in ev.calculations for rid in c.record_ids}
    assert cited and cited <= queried | {"RT-B-A", "RT-C-A", "RT-D-A", "RT-E-A"}
    assert {"BAT-A-SKU-001-1", "PO-A-001", "POL-B-SKU-001", "FC-A-SKU-001-06"} <= queried
    for q in ev.queries:
        assert "$" in q.sql or not q.params  # parameterised templates, values bound separately


def test_procedure_steps_and_rules_follow_ontology(service, policy):
    full_runs = {
        "assess_stockout_risks": service.assess_stockout_risks(7, "A", "SKU-001"),
        "investigate_and_recommend": service.investigate_and_recommend("SKU-001", "A"),
        "validate_transfer": service.validate_transfer("SKU-001", "B", "A", 80),
    }
    for name, result in full_runs.items():
        proc = policy.procedures[name]
        assert result.evidence.steps == proc.steps, name
        assert set(result.evidence.rules_applied) <= set(proc.rules), name
    assert "INV-010" in full_runs["validate_transfer"].evidence.rules_applied


def test_rule_ids_in_code_exist_in_policy(policy):
    src = Paths().root / "src" / "pharmaops"
    used = {m for path in src.rglob("*.py") for m in re.findall(r"INV-\d{3}", path.read_text())}
    assert used and used <= set(policy.rules)


def test_results_never_authorise_action(service):
    assert service.validate_transfer("SKU-001", "B", "A", 80).action_authorized is False
    assert service.investigate_and_recommend("SKU-001", "A").action_authorized is False


def test_network_never_treats_missing_data_as_safe(service):
    net = service.assess_stockout_risks()
    blocked = [r for r in net.quality_exceptions if r.status == Status.BLOCKED]
    assert [(r.store_id, r.sku_id) for r in blocked] == [("E", "SKU-010")]
    assert net.pairs_checked == 50 and net.pairs_without_shortage + len(net.ranked_risks) + len(net.quality_exceptions) == 50


def test_input_validation(service):
    assert service.validate_transfer("SKU-001", "B", "A", -5).issue_codes == ["invalid_quantity"]
    assert "invalid_quantity" in service.validate_transfer("SKU-001", "B", "A", 2_000_000).issue_codes
    assert service.assess_stockout_risks(0, "A", "SKU-001").issue_codes == ["invalid_horizon"]
    assert service.investigate_and_recommend("SKU-999", "A").issue_codes == ["unknown_entity"]


def test_data_health_report_finds_exactly_the_planted_defects(service):
    report = data_quality_report(service)
    found = {(f.check, f.entity) for f in report.findings if f.severity != Severity.INFO}
    assert found == {
        ("missing_forecast", "Store E / SKU-010"),
        ("inventory_conflict", "Store C / SKU-002"),
        ("expired_stock_excluded", "Store C / SKU-002"),
        ("reserved_stock_excluded", "Store C / SKU-002"),
    }
    assert report.row_counts["forecasts"] == 699 and report.row_counts["batches"] == 51
    assert any(f.check == "sku_format" for f in report.findings)


# ----------------------------------------------------------------------------- edge-case dataset


@pytest.mark.parametrize(("store", "sku", "status", "code"), [
    ("A", "SKU-001", Status.BLOCKED, "stale_snapshot"),
    ("A", "SKU-002", Status.VALID, "non_sellable_excluded"),
    ("A", "SKU-003", Status.BLOCKED, "batch_mismatch"),
    ("A", "SKU-004", Status.BLOCKED, "missing_wms_record"),
    ("A", "SKU-005", Status.BLOCKED, "duplicate_inventory_record"),
    ("A", "SKU-006", Status.BLOCKED, "invalid_reserved"),
    ("A", "SKU-007", Status.VALID, "unconfirmed_po_excluded"),
    ("A", "SKU-010", Status.PROVISIONAL, "inventory_conflict"),
    ("D", "SKU-001", Status.BLOCKED, "invalid_forecast"),
    ("D", "SKU-002", Status.BLOCKED, "duplicate_forecast"),
    ("D", "SKU-004", Status.PROVISIONAL, "inventory_conflict"),
])
def test_edge_rules(edge_service, store, sku, status, code):
    result = edge_service.assess_stockout_risks(7, store, sku)
    assert result.status == status, result.summary
    assert code in result.issue_codes


def test_edge_numbers(edge_service):
    assert edge_service.assess_stockout_risks(7, "A", "SKU-002").usable_packs == 50  # quarantine excluded
    unconfirmed = edge_service.assess_stockout_risks(7, "A", "SKU-007")
    assert unconfirmed.first_shortage_day == 2 and unconfirmed.unmet_packs == 60  # pending PO not counted
    assert edge_service.assess_stockout_risks(7, "D", "SKU-003").status == Status.VALID  # exactly 10 % is fine


def test_unmapped_sku_is_reported_with_candidate(edge_service):
    issue = next(i for i in edge_service.assess_stockout_risks(7, "A", "SKU-004").issues if i.code == "missing_wms_record")
    assert "SKU_004X" in issue.message


def test_short_shelf_life_stock_cannot_travel(edge_service):
    too_much = edge_service.validate_transfer("SKU-008", "B", "A", 60)
    assert too_much.status == Status.BLOCKED
    assert {"short_shelf_life_excluded", "insufficient_eligible_stock"} <= set(too_much.issue_codes)
    assert too_much.eligible_packs == 50
    ok = edge_service.validate_transfer("SKU-008", "B", "A", 40)
    assert ok.status == Status.VALID and ok.provisional_transferable_packs == 50


def test_late_arrival_blocks(edge_service):
    late = edge_service.validate_transfer("SKU-009", "C", "A", 30)
    assert late.status == Status.BLOCKED and "late_arrival" in late.issue_codes
    assert late.arrival_day == 3 and late.destination_first_shortage_day == 2


def test_missing_route_blocks(edge_service):
    assert "no_route" in edge_service.validate_transfer("SKU-009", "D", "A", 5).issue_codes


def test_edge_integrity_checks_generated_from_ontology(edge_service):
    report = data_quality_report(edge_service)
    refs = [f for f in report.findings if f.check == "referential_integrity"]
    assert any("WMS-A-SKU-004" in f.record_ids for f in refs)


def test_sql_files_untouched():
    """The supplied import SQL must stay byte-identical to the original bundle when present."""
    original = Path(__file__).resolve().parents[2] / "info" / "pharmaops" / "sql" / "import.sql"
    if not original.exists():
        pytest.skip("original bundle not available")
    assert original.read_bytes() == (Paths().root / "sql" / "import.sql").read_bytes()
