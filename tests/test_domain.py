"""Pure domain functions: boundaries and invariants (no database, no LLM)."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta

import pytest

from pharmaops.domain.inputs import check_arrivals, check_forecasts
from pharmaops.domain.projection import Arrival, project
from pharmaops.domain.reconcile import Lot, allocate_reservation_fefo, discrepancy_pct, reconcile
from pharmaops.domain.transfer import check_source, max_transferable, remove_lots, split_by_shelf_life, take_fefo
from pharmaops.models import BatchRecord, ErpRecord, ForecastRecord, PurchaseOrderRecord, Status, WmsRecord

AS_OF = date(2026, 12, 1)


def d(day: int) -> date:
    return AS_OF + timedelta(days=day)


# ----------------------------------------------------------------------------- projection


def test_arrival_lands_before_same_day_demand():
    p = project([Lot("L1", 10, date(2027, 3, 1))], [Arrival(2, 20, date.max, "PO")], {1: 10, 2: 20}, 2, AS_OF)
    assert [x.unmet for x in p.days] == [0, 0]
    assert p.first_shortage_day is None


def test_expiry_date_is_last_usable_day():
    # 20 packs usable through day 2 (expiry = Dec 3), 5/day demand, FEFO consumes them first
    p = project([Lot("SHORT", 20, d(2)), Lot("LONG", 100, date(2027, 3, 1))], [], {1: 5, 2: 5, 3: 5}, 3, AS_OF)
    assert [x.expired for x in p.days] == [0, 0, 10]
    assert p.days[-1].closing == 95


def test_lost_sales_not_backorders_and_first_shortage():
    p = project([Lot("L", 40, date(2027, 3, 1))], [Arrival(6, 200, date.max, "PO")], {i: 20 for i in range(1, 8)}, 7, AS_OF)
    assert p.first_shortage_day == 3
    assert p.unmet_packs == 60
    assert p.days[5].closing == 180  # day 6: arrival covers only that day's demand, nothing paid back


def test_zero_demand_is_valid():
    p = project([Lot("L", 5, date(2027, 3, 1))], [], {1: 0, 2: 0}, 2, AS_OF)
    assert p.unmet_packs == 0 and p.days[-1].closing == 5


def test_missing_forecast_blocks_and_lists_dates(policy):
    rows = [ForecastRecord(record_id=f"F{i}", store_id="E", sku_id="X", forecast_date=d(i), demand_packs=5)
            for i in (1, 2, 4)]
    fc = check_forecasts(rows, "E", "X", 4, policy)
    assert [i.code for i in fc.issues] == ["missing_forecast"]
    assert fc.demand == {}
    assert fc.missing[0].missing_dates == (d(3),)
    assert check_forecasts(rows, "E", "X", 2, policy).issues == ()  # missing day 3 irrelevant for 2 days


def test_negative_and_duplicate_forecasts_block(policy):
    neg = [ForecastRecord(record_id="N", store_id="S", sku_id="X", forecast_date=d(1), demand_packs=-1)]
    assert check_forecasts(neg, "S", "X", 1, policy).issues[0].code == "invalid_forecast"
    dup = [ForecastRecord(record_id=f"D{i}", store_id="S", sku_id="X", forecast_date=d(1), demand_packs=5) for i in range(2)]
    assert check_forecasts(dup, "S", "X", 1, policy).issues[0].code == "duplicate_forecast"


def test_only_confirmed_orders_in_window_count(policy):
    orders = [
        PurchaseOrderRecord(order_id="OK", store_id="S", sku_id="X", quantity=10, arrival_date=d(2), status="confirmed"),
        PurchaseOrderRecord(order_id="PEND", store_id="S", sku_id="X", quantity=10, arrival_date=d(2), status="pending"),
        PurchaseOrderRecord(order_id="LATE", store_id="S", sku_id="X", quantity=10, arrival_date=d(9), status="confirmed"),
    ]
    chk = check_arrivals(orders, "S", 7, policy)
    assert [a.source_id for a in chk.arrivals] == ["OK"]
    assert {e.record_id for e in chk.excluded} == {"PEND", "LATE"}
    assert [i.code for i in chk.issues] == ["unconfirmed_po_excluded"]
    dupes = check_arrivals([orders[0], orders[0]], "S", 7, policy)
    assert "duplicate_purchase_order" in [i.code for i in dupes.issues]


# ----------------------------------------------------------------------------- reconciliation


def _rec(policy, erp_qty, wms_qty, reserved=0, batches=None, observed=None, erp_rows=1):
    observed = observed or datetime.fromisoformat("2026-12-01T08:00:00+07:00")
    erp = [ErpRecord(record_id=f"E{i}", store_id="S", raw_sku="X", sku_id="X", quantity=erp_qty, observed_at=observed)
           for i in range(erp_rows)]
    wms = [WmsRecord(record_id="W", store_id="S", raw_sku="x", sku_id="X", quantity=wms_qty, reserved_quantity=reserved,
                     observed_at=observed)]
    batches = batches if batches is not None else [
        BatchRecord(batch_id="B1", store_id="S", sku_id="X", quantity=wms_qty, expiry_date=date(2027, 3, 1), status="sellable")]
    return reconcile("S", "X", erp, wms, batches, policy)


@pytest.mark.parametrize(("erp", "wms", "material"), [(100, 90, False), (100, 110, False), (1000, 899, True),
                                                      (0, 0, False), (0, 5, True), (150, 120, True)])
def test_conflict_threshold_is_strictly_greater_than(policy, erp, wms, material):
    assert _rec(policy, erp, wms).material_conflict is material


def test_discrepancy_uses_erp_denominator():
    assert discrepancy_pct(150, 120) == pytest.approx(20.0)
    assert discrepancy_pct(120, 150) == pytest.approx(25.0)


def test_expired_and_reserved_excluded_like_store_c(policy):
    batches = [BatchRecord(batch_id="OK", store_id="S", sku_id="X", quantity=90, expiry_date=date(2027, 3, 1), status="sellable"),
               BatchRecord(batch_id="OLD", store_id="S", sku_id="X", quantity=30, expiry_date=date(2026, 11, 30), status="sellable")]
    rec = _rec(policy, 150, 120, reserved=10, batches=batches)
    assert rec.usable_packs == 80
    assert rec.status == Status.PROVISIONAL
    assert {"inventory_conflict", "expired_stock_excluded", "reserved_stock_excluded"} <= {i.code for i in rec.issues}


def test_batch_expiring_on_as_of_date_is_still_usable(policy):
    batches = [BatchRecord(batch_id="TODAY", store_id="S", sku_id="X", quantity=10, expiry_date=AS_OF, status="sellable")]
    assert _rec(policy, 10, 10, batches=batches).usable_packs == 10


def test_reservation_taken_from_earliest_expiry():
    lots = allocate_reservation_fefo([Lot("LATE", 50, date(2027, 6, 1)), Lot("EARLY", 20, date(2027, 1, 1))], 25)
    assert lots == [Lot("LATE", 45, date(2027, 6, 1))]


@pytest.mark.parametrize(("kwargs", "code"), [
    ({"reserved": 200}, "invalid_reserved"),
    ({"batches": []}, "batch_mismatch"),
    ({"observed": datetime.fromisoformat("2026-11-29T08:00:00+07:00")}, "stale_snapshot"),
    ({"observed": datetime.fromisoformat("2026-12-01T10:00:00+07:00")}, "snapshot_after_as_of"),
    ({"erp_rows": 2}, "duplicate_inventory_record"),
])
def test_bad_inputs_block_without_numbers(policy, kwargs, code):
    rec = _rec(policy, 100, 100, **kwargs)
    assert rec.status == Status.BLOCKED
    assert code in [i.code for i in rec.issues]
    assert rec.usable_packs is None


def test_snapshot_exactly_24h_old_is_fresh(policy):
    assert _rec(policy, 10, 10, observed=datetime.fromisoformat("2026-11-30T09:00:00+07:00")).status == Status.VALID


# ----------------------------------------------------------------------------- transfers


def test_shelf_life_boundary_is_inclusive():
    arrive = d(1)
    eligible, short = split_by_shelf_life([Lot("OK", 1, arrive + timedelta(days=30)), Lot("NO", 1, arrive + timedelta(days=29))],
                                          arrive, 30)
    assert [lot.batch_id for lot in eligible] == ["OK"] and [lot.batch_id for lot in short] == ["NO"]


def test_source_must_respect_safety_stock_on_day_zero():
    check = check_source([Lot("L", 15, date(2027, 3, 1))], [], {1: 0}, 1, 20, AS_OF)
    assert not check.feasible and "day 0" in check.reason


def test_store_b_paracetamol_maximum_is_130():
    lots = [Lot("B1", 240, date(2027, 3, 1))]
    assert max_transferable(lots, lots, [], {i: 10 for i in range(1, 8)}, 7, 40, AS_OF) == 130


def test_take_fefo_and_remove():
    lots = [Lot("LATE", 50, date(2027, 6, 1)), Lot("EARLY", 20, date(2027, 1, 1))]
    taken = take_fefo(lots, 30)
    assert taken == [Lot("EARLY", 20, date(2027, 1, 1)), Lot("LATE", 10, date(2027, 6, 1))]
    assert remove_lots(lots, taken) == [Lot("LATE", 40, date(2027, 6, 1))]
    with pytest.raises(ValueError):
        take_fefo(lots, 71)


def _random_scenario(rng: random.Random):
    lots = [Lot(f"L{i}", rng.randint(1, 80), d(rng.randint(-2, 60))) for i in range(rng.randint(1, 4))]
    lots = [lot for lot in lots if lot.expiry_date >= AS_OF]
    demand = {i: rng.randint(0, 15) for i in range(1, 15)}
    arrivals = [Arrival(rng.randint(1, 7), rng.randint(1, 50), date.max, f"PO{i}") for i in range(rng.randint(0, 2))]
    return lots, demand, arrivals, rng.randint(0, 30)


@pytest.mark.parametrize("seed", range(200))
def test_invariants_on_random_scenarios(seed):
    rng = random.Random(seed)
    lots, demand, arrivals, safety = _random_scenario(rng)
    proj = project(lots, arrivals, demand, 7, AS_OF)
    for day in proj.days:
        assert day.unmet >= 0 and day.closing >= 0
        assert day.opening - day.expired + day.arrivals - day.consumed == day.closing  # conservation
        assert day.consumed + day.unmet == day.demand
    eligible, _ = split_by_shelf_life(lots, d(1), 30)
    best = max_transferable(lots, eligible, arrivals, demand, 7, safety, AS_OF)
    total = sum(lot.quantity for lot in eligible)
    assert 0 <= best <= total
    if best:
        assert check_source(remove_lots(lots, take_fefo(eligible, best)), arrivals, demand, 7, safety, AS_OF).feasible
    if best < total:  # one more pack must always fail
        assert not check_source(remove_lots(lots, take_fefo(eligible, best + 1)), arrivals, demand, 7, safety, AS_OF).feasible
    # monotone: if q is feasible then every smaller positive q is too
    feasible = [check_source(remove_lots(lots, take_fefo(eligible, q)), arrivals, demand, 7, safety, AS_OF).feasible
                for q in range(1, total + 1)]
    first_fail = feasible.index(False) if False in feasible else len(feasible)
    assert all(feasible[:first_fail]) and not any(feasible[first_fail:])
