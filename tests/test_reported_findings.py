"""Regression tests for data edge cases: blank values, duplicate rows and route IDs, route choice, buffer forecasts.

Each test runs on a modified copy of data/ - the original CSVs are never touched.
"""

from __future__ import annotations

import csv
import shutil

import pytest

from pharmaops.config import Paths
from pharmaops.procedures.service import PharmaOpsService
from pharmaops.storage.importer import build_database
from pharmaops.storage.repository import DuckDBRepository
from pharmaops.tools.resolver import EntityResolver
from pharmaops.tools.router import execute_tool

ROOT = Paths().root


def _edit(path, change):
    rows = list(csv.reader(path.open()))
    change(rows)
    with path.open("w", newline="") as fh:
        csv.writer(fh).writerows(rows)


@pytest.fixture
def dataset(tmp_path, policy):
    """dataset(edit) -> service built from a copy of data/ after edit(data_dir)."""

    def make(edit):
        shutil.copytree(ROOT / "data", tmp_path / "data")
        edit(tmp_path / "data")
        build_database(tmp_path, tmp_path / "db.duckdb", ROOT / "sql" / "import.sql", ROOT / "ontology")
        return PharmaOpsService(DuckDBRepository(tmp_path / "db.duckdb", policy.as_of.tzinfo), policy)

    return make


def test_blank_forecast_flags_one_pair_and_keeps_scanning(dataset):
    def blank(d):
        _edit(d / "forecasts.csv", lambda rows: next(r for r in rows if r[0] == "FC-A-SKU-002-03").__setitem__(4, ""))
    svc = dataset(blank)
    out = execute_tool("assess_stockout_risks", {"horizon_days": 7}, svc,
                       EntityResolver(list(svc.products.values()), list(svc.stores.values())))
    net = out.result
    assert net.status.value == "valid" and net.pairs_checked == 50  # not invalid_tool_input, not a crash
    bad = next(r for r in net.quality_exceptions if (r.store_id, r.sku_id) == ("A", "SKU-002"))
    assert bad.status.value == "blocked" and "invalid_forecast" in bad.issue_codes
    assert [f"{r.store_id}/{r.sku_id}" for r in net.ranked_risks] == ["D/SKU-002", "A/SKU-001", "E/SKU-003"]


def test_identical_duplicate_inventory_row_is_rejected(dataset):
    def dup(d):
        _edit(d / "inventory_wms.csv", lambda rows: rows.append(next(r for r in rows if r[0] == "WMS-A-SKU-001")))
    r = dataset(dup).assess_stockout_risks(7, "A", "SKU-001")
    assert r.status.value == "blocked" and "duplicate_inventory_record" in r.issue_codes and r.usable_packs is None


def test_recommendation_and_validation_use_the_same_route(dataset):
    def late_route_first(d):  # cheaper but late, and its id sorts before RT-B-A
        _edit(d / "transfer_routes.csv", lambda rows: rows.append(["RT-B-0-SLOW", "B", "A", "4", "5"]))
    svc = dataset(late_route_first)
    rec = svc.investigate_and_recommend("SKU-001", "A")
    assert rec.status.value == "valid" and rec.recommended_source == "B" and rec.recommended_quantity == 80
    assert next(a for a in rec.alternatives if a.source_store_id == "B").route_id == "RT-B-A"
    val = svc.validate_transfer("SKU-001", "B", "A", rec.recommended_quantity)
    assert val.status.value == "valid" and val.arrival_day == 1
    assert "chosen from 2 usable routes" in {s.name: s.note for s in val.evidence.step_log}["validate_route"]


@pytest.mark.parametrize(("transit", "cost"), [("-2", "15"), ("", "15"), ("1", "-5")])
def test_invalid_route_values_block(dataset, transit, cost):
    def bad(d):
        _edit(d / "transfer_routes.csv",
              lambda rows: next(r for r in rows if r[0] == "RT-B-A").__setitem__(slice(3, 5), [transit, cost]))
    val = dataset(bad).validate_transfer("SKU-001", "B", "A", 80)
    assert val.status.value == "blocked" and "invalid_route" in val.issue_codes and val.arrival_day is None


def test_same_day_route_counts_as_in_stock_before_day_1(dataset):
    def zero(d):
        _edit(d / "transfer_routes.csv", lambda rows: next(r for r in rows if r[0] == "RT-B-A").__setitem__(3, "0"))
    val = dataset(zero).validate_transfer("SKU-001", "B", "A", 80)
    assert val.status.value == "valid" and val.arrival_day == 1 and val.prevents_shortage is True


def test_conflicting_buffer_forecast_blocks_instead_of_changing_the_target(dataset):
    def dup_day6(d):
        _edit(d / "forecasts.csv", lambda rows: rows.append(["FC-A-SKU-001-06-DUP", "A", "SKU-001", "2026-12-07", "1"]))
    rec = dataset(dup_day6).investigate_and_recommend("SKU-001", "A", 5)
    assert rec.status.value == "blocked" and "duplicate_forecast" in rec.issue_codes
    assert rec.recommended_quantity is None  # never the silent 61
    steps = {s.name: s.status for s in rec.evidence.step_log}
    assert steps["calculate_buffer"] == "blocked" and "validate_candidates" not in steps


def test_blank_values_elsewhere_are_flagged_not_crashing(dataset):
    def blanks(d):
        _edit(d / "inventory_erp.csv", lambda rows: next(r for r in rows if r[0] == "ERP-B-SKU-003").__setitem__(3, ""))
        _edit(d / "batches.csv", lambda rows: next(r for r in rows if r[0] == "BAT-C-SKU-004-1").__setitem__(4, ""))
        _edit(d / "purchase_orders.csv", lambda rows: rows[1].__setitem__(3, ""))
    svc = dataset(blanks)
    assert "invalid_inventory_record" in svc.assess_stockout_risks(7, "B", "SKU-003").issue_codes
    assert "invalid_batch" in svc.assess_stockout_risks(7, "C", "SKU-004").issue_codes
    assert "invalid_purchase_order" in svc.assess_stockout_risks(7, "A", "SKU-001").issue_codes
    assert svc.assess_stockout_risks().pairs_checked == 50


def _short_life_at_b(d):
    """B's Paracetamol batch has 31 days left on a 1-day route, 29 (< 30) on a 3-day route."""
    _edit(d / "batches.csv", lambda rows: next(r for r in rows if r[0] == "BAT-B-SKU-001-1").__setitem__(4, "2027-01-02"))


def test_cheaper_route_failing_shelf_life_does_not_discard_feasible_route(dataset):
    def cheap_slow(d):
        _short_life_at_b(d)
        _edit(d / "transfer_routes.csv", lambda rows: rows.append(["RT-B-A-3D", "B", "A", "3", "5"]))
    svc = dataset(cheap_slow)
    rec = svc.investigate_and_recommend("SKU-001", "A")
    assert rec.status.value == "valid" and rec.recommended_source == "B" and rec.recommended_quantity == 80
    assert next(a for a in rec.alternatives if a.source_store_id == "B").route_id == "RT-B-A"
    val = svc.validate_transfer("SKU-001", "B", "A", 80)
    assert val.status.value == "valid" and val.arrival_day == 1
    note = {s.name: s.note for s in val.evidence.step_log}["validate_route"]
    assert "RT-B-A-3D blocked" in note and "short_shelf_life_excluded" not in val.issue_codes


def test_cost_still_decides_between_feasible_routes(dataset):
    def cheap_and_fine(d):  # a second 1-day route that is cheaper and equally feasible
        _edit(d / "transfer_routes.csv", lambda rows: rows.append(["RT-B-A-CHEAP", "B", "A", "1", "5"]))
    svc = dataset(cheap_and_fine)
    rec = svc.investigate_and_recommend("SKU-001", "A")
    assert next(a for a in rec.alternatives if a.source_store_id == "B").route_id == "RT-B-A-CHEAP"
    assert {s.name: s.note for s in svc.validate_transfer("SKU-001", "B", "A", 80).evidence.step_log}[
        "validate_route"].startswith("Route RT-B-A-CHEAP")


def test_long_route_extends_source_protection(dataset):
    def nine_days(d):
        _edit(d / "transfer_routes.csv", lambda rows: next(r for r in rows if r[0] == "RT-B-A").__setitem__(3, "9"))
    val = dataset(nine_days).validate_transfer("SKU-001", "B", "A", 80)
    note = {s.name: s.note for s in val.evidence.step_log}["validate_route"]
    assert "source protection extended to 9 days" in note
    assert val.status.value == "blocked" and "late_arrival" in val.issue_codes and val.arrival_day == 9


def test_duplicate_route_id_is_excluded_not_overwritten(dataset):
    def dup_id_plus_good(d):  # two rows share RT-B-A; a separate valid route keeps B usable
        _short_life_at_b(d)
        _edit(d / "transfer_routes.csv", lambda rows: rows.extend([["RT-B-A", "B", "A", "3", "5"],
                                                                   ["RT-B-A-2", "B", "A", "1", "20"]]))
    svc = dataset(dup_id_plus_good)
    val = svc.validate_transfer("SKU-001", "B", "A", 80)
    assert val.status.value == "valid" and val.arrival_day == 1
    assert "invalid_route_ignored" in val.issue_codes
    rec = svc.investigate_and_recommend("SKU-001", "A")
    assert rec.recommended_source == "B" and next(a for a in rec.alternatives if a.source_store_id == "B").route_id == "RT-B-A-2"


def test_only_duplicate_route_ids_block_explicitly(dataset):
    def dup_only(d):
        _short_life_at_b(d)
        _edit(d / "transfer_routes.csv", lambda rows: rows.append(["RT-B-A", "B", "A", "3", "5"]))
    svc = dataset(dup_only)
    val = svc.validate_transfer("SKU-001", "B", "A", 80)
    assert val.status.value == "blocked" and "duplicate_route_id" in val.issue_codes and val.arrival_day is None
    rec = svc.investigate_and_recommend("SKU-001", "A")
    b = next(a for a in rec.alternatives if a.source_store_id == "B")
    assert not b.feasible and "duplicate_route_id" in b.issue_codes


def test_route_id_reused_for_another_destination_is_caught(dataset):
    def reuse_for_d(d):  # B->D takes RT-B-A's id; the route into A must not be trusted
        _edit(d / "transfer_routes.csv", lambda rows: next(r for r in rows if r[0] == "RT-B-D").__setitem__(0, "RT-B-A"))
    svc = dataset(reuse_for_d)
    val = svc.validate_transfer("SKU-001", "B", "A", 80)
    assert val.status.value == "blocked" and "duplicate_route_id" in val.issue_codes
    assert "2 rows in transfer_routes" in next(i.message for i in val.issues if i.code == "duplicate_route_id")
    rec = svc.investigate_and_recommend("SKU-001", "A")
    assert rec.status.value == "blocked" and "duplicate_route_id" in next(
        a for a in rec.alternatives if a.source_store_id == "B").issue_codes
