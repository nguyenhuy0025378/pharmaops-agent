"""Steps 4-5 for one store/product pair: reconcile -> validate forecast and orders -> project day by day.

The three stages are separate functions so the assess procedure can run each one as its own logged step, while
the recommendation and transfer procedures can call ``assess_pair`` to do all three at once.
"""

from __future__ import annotations

from dataclasses import dataclass

from pharmaops.domain.inputs import ArrivalCheck, ForecastCheck, check_arrivals, check_forecasts
from pharmaops.domain.projection import Arrival, Projection, project
from pharmaops.domain.reconcile import Reconciliation, reconcile
from pharmaops.models import Calculation, ExcludedRecord, Issue, MissingData, Severity, Status, status_from_issues
from pharmaops.ontology.policy import Policy
from pharmaops.procedures.snapshot import Snapshot


@dataclass(frozen=True)
class PairAssessment:
    """Everything known about one store/product pair after reconcile + inputs + projection."""

    store_id: str
    sku_id: str
    horizon: int
    reconciliation: Reconciliation
    forecast: ForecastCheck
    arrival_check: ArrivalCheck
    projection: Projection | None  # None when an earlier stage blocked
    projection_calcs: tuple[Calculation, ...]

    @property
    def demand(self) -> dict[int, int]:
        return self.forecast.demand

    @property
    def arrivals(self) -> tuple[Arrival, ...]:
        return self.arrival_check.arrivals

    @property
    def issues(self) -> tuple[Issue, ...]:
        return (*self.reconciliation.issues, *self.forecast.issues, *self.arrival_check.issues)

    @property
    def status(self) -> Status:
        return status_from_issues(self.issues)

    @property
    def calculations(self) -> tuple[Calculation, ...]:
        return (*self.reconciliation.calculations, *self.projection_calcs)

    @property
    def excluded(self) -> tuple[ExcludedRecord, ...]:
        return (*self.reconciliation.excluded, *self.arrival_check.excluded)

    @property
    def missing(self) -> tuple[MissingData, ...]:
        return self.forecast.missing


# ---------------------------------------------------------------------------- the three stages


def reconcile_pair(snap: Snapshot, store_id: str, sku_id: str, policy: Policy) -> Reconciliation:
    """Stage 1 (CLEAN): ERP vs WMS vs batches -> usable starting stock."""
    erp_rows = [r for r in snap.erp.get(store_id, []) if r.sku_id in (sku_id, None)]
    wms_rows = [r for r in snap.wms.get(store_id, []) if r.sku_id in (sku_id, None)]
    return reconcile(store_id, sku_id, erp_rows, wms_rows, snap.batches.get((store_id, sku_id), []), policy)


def check_pair_forecast(snap: Snapshot, store_id: str, sku_id: str, horizon: int, policy: Policy) -> ForecastCheck:
    """Stage 2 (CLEAN inputs): one non-negative forecast per day of the horizon, or blocked."""
    return check_forecasts(snap.forecasts.get((store_id, sku_id), []), store_id, sku_id, horizon, policy)


def project_pair(snap: Snapshot, store_id: str, sku_id: str, horizon: int, policy: Policy, rec: Reconciliation,
                 fc: ForecastCheck) -> PairAssessment:
    """Stage 3 (SIMULATE): confirmed arrivals + daily projection, unless an earlier stage blocked."""
    arr = check_arrivals(snap.orders.get((store_id, sku_id), []), store_id, horizon, policy)
    blocked = status_from_issues((*rec.issues, *fc.issues, *arr.issues)) == Status.BLOCKED
    projection = None if blocked else project(rec.lots, arr.arrivals, fc.demand, horizon, policy.as_of_date)
    calcs: tuple[Calculation, ...] = ()
    if projection is not None:
        calcs = (Calculation(
            name=f"projection_{store_id}_{sku_id}",
            formula="each day: drop expired lots, add confirmed arrivals, sell min(stock, demand) FEFO; "
                    "unmet = demand - sold (lost sale)",
            inputs={"usable_start_packs": rec.usable_packs, "demand_by_day": fc.demand,
                    "arrivals": {a.source_id: {"day": a.day, "packs": a.quantity} for a in arr.arrivals}},
            result={"first_shortage_day": projection.first_shortage_day, "unmet_packs": projection.unmet_packs},
            unit="packs", rule_ids=("INV-006", "INV-007"),
            record_ids=(*fc.record_ids, *[a.source_id for a in arr.arrivals]),
        ),)
    return PairAssessment(store_id=store_id, sku_id=sku_id, horizon=horizon, reconciliation=rec, forecast=fc,
                          arrival_check=arr, projection=projection, projection_calcs=calcs)


def assess_pair(snap: Snapshot, store_id: str, sku_id: str, horizon: int, policy: Policy) -> PairAssessment:
    """All three stages for one pair."""
    rec = reconcile_pair(snap, store_id, sku_id, policy)
    fc = check_pair_forecast(snap, store_id, sku_id, horizon, policy)
    return project_pair(snap, store_id, sku_id, horizon, policy, rec, fc)


# ---------------------------------------------------------------------------- one-line descriptions


def stock_line(rec: Reconciliation) -> str:
    """'usable 80 packs (ERP 150 vs WMS 120, gap 20%)' or 'blocked (missing_wms_record)'."""
    if rec.usable_packs is None:
        found = [i.code for i in rec.issues if i.severity == Severity.BLOCKING]
        return f"blocked ({', '.join(found) or 'no data'})"
    gap = f", gap {rec.discrepancy_pct:g}%" if rec.discrepancy_pct is not None else ""
    return f"usable {rec.usable_packs} packs (ERP {rec.erp_quantity} vs WMS {rec.wms_quantity}{gap})"
