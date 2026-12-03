"""Step 4 CLEAN (inputs): validate demand forecasts and purchase orders before they feed the projection.

Fail closed: a missing forecast is not zero demand (INV-006); only confirmed orders count as supply (INV-007).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from pharmaops.domain.projection import NEVER_EXPIRES, Arrival
from pharmaops.models import ExcludedRecord, ForecastRecord, Issue, MissingData, PurchaseOrderRecord, Severity
from pharmaops.ontology.policy import Policy


@dataclass(frozen=True)
class ForecastCheck:
    demand: dict[int, int]  # day -> packs, only when complete
    issues: tuple[Issue, ...]
    missing: tuple[MissingData, ...]
    record_ids: tuple[str, ...]


@dataclass(frozen=True)
class ArrivalCheck:
    arrivals: tuple[Arrival, ...]
    issues: tuple[Issue, ...]
    excluded: tuple[ExcludedRecord, ...]


def check_forecasts(
    records: Sequence[ForecastRecord], store_id: str, sku_id: str, days: int, policy: Policy
) -> ForecastCheck:
    """Require exactly one non-negative forecast for each of days 1..``days`` (INV-006)."""
    as_of_date = policy.as_of_date
    by_date: dict[date, list[ForecastRecord]] = defaultdict(list)
    for r in records:
        by_date[r.forecast_date].append(r)

    issues: list[Issue] = []
    demand: dict[int, int] = {}
    missing_dates: list[date] = []
    used: list[str] = []
    for day in range(1, days + 1):
        d = as_of_date + timedelta(days=day)
        rows = by_date.get(d, [])
        if not rows:
            missing_dates.append(d)
            continue
        used.extend(r.record_id for r in rows)
        if len(rows) > 1:
            issues.append(Issue(
                code="duplicate_forecast", severity=Severity.BLOCKING,
                message=f"{len(rows)} forecasts for {d.isoformat()}; refusing to pick one.",
                policy_ref="entities.DemandForecast", location=store_id, record_ids=tuple(r.record_id for r in rows),
            ))
        elif (rows[0].demand_packs is None or rows[0].demand_packs < 0
              or (rows[0].demand_packs == 0 and not policy.forecast.allow_zero)):
            shown = "a blank demand" if rows[0].demand_packs is None else f"demand {rows[0].demand_packs}"
            issues.append(Issue(
                code="invalid_forecast", severity=Severity.BLOCKING,
                message=f"Forecast {rows[0].record_id} has {shown}; refusing to assume a value.",
                policy_ref="forecast.allow_zero", location=store_id, record_ids=(rows[0].record_id,),
            ))
        else:
            demand[day] = rows[0].demand_packs

    missing: list[MissingData] = []
    if missing_dates:
        shown = ", ".join(x.isoformat() for x in missing_dates)
        issues.append(Issue(
            code="missing_forecast", severity=Severity.BLOCKING,
            message=f"No forecast for store {store_id} / {sku_id} on {shown}. Missing is not zero - not answering.",
            rule_id="INV-006", location=store_id,
        ))
        missing.append(MissingData(table="forecasts", store_id=store_id, sku_id=sku_id,
                                   description=f"no row for days 1..{days}", missing_dates=tuple(missing_dates)))
    blocked = any(i.severity == Severity.BLOCKING for i in issues)
    return ForecastCheck({} if blocked else demand, tuple(issues), tuple(missing), tuple(used))


def check_arrivals(
    orders: Sequence[PurchaseOrderRecord], store_id: str, horizon: int, policy: Policy
) -> ArrivalCheck:
    """Only confirmed orders arriving inside the horizon count as supply (INV-007)."""
    issues: list[Issue] = []
    excluded: list[ExcludedRecord] = []
    arrivals: list[Arrival] = []
    ids = [o.order_id for o in orders]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        issues.append(Issue(
            code="duplicate_purchase_order", severity=Severity.BLOCKING,
            message=f"Purchase order id(s) appear more than once: {', '.join(dupes)}.",
            policy_ref="entities.PurchaseOrder", location=store_id, record_ids=tuple(dupes),
        ))
    for o in orders:
        if o.quantity is None or o.arrival_date is None:
            issues.append(Issue(
                code="invalid_purchase_order", severity=Severity.BLOCKING,
                message=f"{o.order_id} has a blank quantity or arrival date.", rule_id="INV-007",
                location=store_id, record_ids=(o.order_id,),
            ))
            continue
        day = (o.arrival_date - policy.as_of_date).days
        if o.status not in policy.purchase_orders.eligible_statuses:
            excluded.append(ExcludedRecord(record_id=o.order_id, reason=f"status '{o.status}' is not confirmed",
                                           rule_id="INV-007", quantity=o.quantity))
            issues.append(Issue(
                code="unconfirmed_po_excluded", severity=Severity.WARNING,
                message=f"{o.order_id} ({o.quantity} packs, status '{o.status}') is not counted as supply.",
                rule_id="INV-007", location=store_id, record_ids=(o.order_id,),
            ))
        elif o.quantity <= 0:
            issues.append(Issue(
                code="invalid_purchase_order", severity=Severity.BLOCKING,
                message=f"{o.order_id} has quantity {o.quantity}.", rule_id="INV-007",
                location=store_id, record_ids=(o.order_id,),
            ))
        elif 1 <= day <= horizon:
            arrivals.append(Arrival(day=day, quantity=o.quantity, expiry_date=NEVER_EXPIRES, source_id=o.order_id))
        else:
            excluded.append(ExcludedRecord(record_id=o.order_id, reason=f"arrives on day {day}, outside days 1..{horizon}",
                                           rule_id="INV-007", quantity=o.quantity))
    return ArrivalCheck(tuple(arrivals), tuple(issues), tuple(excluded))


