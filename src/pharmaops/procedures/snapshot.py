"""Step 3 LOAD (into memory): fetch everything one procedure run needs in a few set-based queries.

Each query's trace (SQL template, bound parameters, record IDs) is added to the evidence of the step that is
running when the data is loaded.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

from pharmaops.models import (
    BatchRecord,
    ErpRecord,
    ForecastRecord,
    PurchaseOrderRecord,
    RouteRecord,
    SafetyStockRecord,
    WmsRecord,
)
from pharmaops.ontology.policy import Policy
from pharmaops.storage.repository import InventoryRepository

if TYPE_CHECKING:
    from pharmaops.procedures.base import EvidenceBuilder


@dataclass
class Snapshot:
    """Records loaded for one call, grouped by store/product pair."""

    erp: dict[str, list[ErpRecord]] = field(default_factory=lambda: defaultdict(list))  # by store, incl. unmapped
    wms: dict[str, list[WmsRecord]] = field(default_factory=lambda: defaultdict(list))
    batches: dict[tuple[str, str], list[BatchRecord]] = field(default_factory=lambda: defaultdict(list))
    forecasts: dict[tuple[str, str], list[ForecastRecord]] = field(default_factory=lambda: defaultdict(list))
    orders: dict[tuple[str, str], list[PurchaseOrderRecord]] = field(default_factory=lambda: defaultdict(list))
    safety: dict[tuple[str, str], list[SafetyStockRecord]] = field(default_factory=lambda: defaultdict(list))
    routes: list[RouteRecord] = field(default_factory=list)


def load_snapshot(repo: InventoryRepository, policy: Policy, ev: EvidenceBuilder, store_ids: list[str] | None,
                  sku_ids: list[str] | None, forecast_days: int, routes_to: str | None = None) -> Snapshot:
    """Six queries (ERP, WMS, batches, forecasts, POs, safety stock) plus routes into ``routes_to`` if given."""
    snap = Snapshot()
    start = policy.as_of_date + timedelta(days=1)
    end = policy.as_of_date + timedelta(days=forecast_days)
    erp = repo.erp_inventory(store_ids, sku_ids)
    wms = repo.wms_inventory(store_ids, sku_ids)
    batches = repo.batches(store_ids, sku_ids)
    forecasts = repo.forecasts(store_ids, sku_ids, start, end)
    orders = repo.purchase_orders(store_ids, sku_ids)
    safety = repo.safety_stock(store_ids, sku_ids)
    ev.query(erp.trace, wms.trace, batches.trace, forecasts.trace, orders.trace, safety.trace)
    for r in erp.rows:
        snap.erp[r.store_id].append(r)
    for r in wms.rows:
        snap.wms[r.store_id].append(r)
    for b in batches.rows:
        snap.batches[(b.store_id, b.sku_id)].append(b)
    for f in forecasts.rows:
        snap.forecasts[(f.store_id, f.sku_id)].append(f)
    for o in orders.rows:
        snap.orders[(o.store_id, o.sku_id)].append(o)
    for s in safety.rows:
        snap.safety[(s.store_id, s.sku_id)].append(s)
    if routes_to is not None:
        routes = repo.routes(destination_store_id=routes_to)
        ev.query(routes.trace)
        snap.routes = routes.rows
    return snap
