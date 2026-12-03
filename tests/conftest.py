from __future__ import annotations

import csv
from pathlib import Path

import pytest

from pharmaops.bootstrap import AppContext, build_context
from pharmaops.config import Paths
from pharmaops.ontology.policy import Policy, load_policy
from pharmaops.procedures.service import PharmaOpsService
from pharmaops.storage.importer import build_database
from pharmaops.storage.repository import DuckDBRepository

ROOT = Paths().root


@pytest.fixture(scope="session")
def policy() -> Policy:
    return load_policy(ROOT / "ontology")


@pytest.fixture(scope="session")
def ctx(tmp_path_factory) -> AppContext:
    """The real fixture data, imported into a fresh database for this test session."""
    db = tmp_path_factory.mktemp("db") / "pharmaops.duckdb"
    build_database(ROOT, db, ROOT / "sql" / "import.sql", ROOT / "ontology")

    class _Paths(Paths):
        @property
        def database(self) -> Path:  # type: ignore[override]
            return db

    return build_context(_Paths())


@pytest.fixture(scope="session")
def service(ctx) -> PharmaOpsService:
    return ctx.service


# ----------------------------------------------------------------------------- edge-case dataset
# Separate, generated dataset for rules the supplied fixtures never trigger. One store/product
# pair per scenario; everything not overridden is clean (ERP = WMS = batches, 14 forecasts).

FRESH = "2026-12-01T08:00:00+07:00"
EDGE_PAIRS: dict[tuple[str, str], dict] = {
    ("A", "SKU-001"): {"stock": 100, "demand": 5, "wms_observed": "2026-11-29T08:00:00+07:00"},  # stale (49 h)
    ("A", "SKU-002"): {"batches": [(50, "2027-03-01", "sellable"), (20, "2027-03-01", "quarantine")], "demand": 5},
    ("A", "SKU-003"): {"stock": 100, "wms": 100, "batches": [(90, "2027-03-01", "sellable")], "demand": 5},  # batch mismatch
    ("A", "SKU-004"): {"stock": 100, "demand": 5, "wms_raw": "SKU_004X"},  # unmapped WMS SKU
    ("A", "SKU-005"): {"stock": 100, "demand": 5, "erp_rows": 2},  # duplicate ERP rows
    ("A", "SKU-006"): {"stock": 50, "reserved": 60, "demand": 5},  # reserved > available
    ("A", "SKU-007"): {"stock": 10, "demand": 10, "po": ("PO-A-007", 100, "2026-12-03", "pending")},
    ("A", "SKU-008"): {"stock": 0, "batches": [], "demand": 5},  # destination for shelf-life test
    ("B", "SKU-008"): {"batches": [(100, "2026-12-20", "sellable"), (50, "2027-06-01", "sellable")], "demand": 1},
    ("A", "SKU-009"): {"stock": 5, "demand": 5},  # destination for late-arrival test
    ("C", "SKU-009"): {"stock": 200, "demand": 5},
    ("A", "SKU-010"): {"stock": 30, "erp": 0, "demand": 5},  # ERP zero, WMS non-zero
    ("D", "SKU-001"): {"stock": 100, "demand": 5, "forecast_override": {2: -5}},  # negative forecast
    ("D", "SKU-002"): {"stock": 100, "demand": 5, "forecast_extra_day": 1},  # duplicate forecast row
    ("D", "SKU-003"): {"stock": 90, "erp": 100, "demand": 5},  # exactly 10 % -> not material
    ("D", "SKU-004"): {"stock": 899, "erp": 1000, "demand": 5},  # 10.1 % -> material
}
EDGE_ROUTES = [("RT-B-A", "B", "A", 1, 15), ("RT-C-A", "C", "A", 3, 10), ("RT-A-B", "A", "B", 1, 10)]


def _write(path: Path, header: list[str], rows: list[list]) -> None:
    with path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def make_edge_dataset(root: Path) -> None:
    data = root / "data"
    data.mkdir(parents=True)
    skus = sorted({k for _, k in EDGE_PAIRS})
    _write(data / "products.csv", ["sku_id", "name", "selling_price_usd", "unit_cost_usd"],
           [[k, f"Edge item {k[-3:]}", 2, 1] for k in skus])
    _write(data / "stores.csv", ["store_id", "name"], [[s, f"Store {s}"] for s in "ABCD"])
    mapping = [["ERP", k, k] for k in skus] + [["WMS", k.lower().replace("-", ""), k] for k in skus]
    _write(data / "sku_mapping.csv", ["source", "raw_sku", "sku_id"], mapping)
    erp, wms, batches, forecasts, pos, safety = [], [], [], [], [], []
    for (store, sku), spec in EDGE_PAIRS.items():
        lots = spec.get("batches", [(spec.get("stock", 100), "2027-03-01", "sellable")])
        physical = sum(q for q, _, _ in lots)
        for i in range(spec.get("erp_rows", 1)):
            erp.append([f"ERP-{store}-{sku}" + (f"-{i}" if i else ""), store, sku, spec.get("erp", physical), FRESH])
        wms.append([f"WMS-{store}-{sku}", store, spec.get("wms_raw", sku.lower().replace("-", "")),
                    spec.get("wms", physical), spec.get("reserved", 0), spec.get("wms_observed", FRESH)])
        for i, (q, exp, status) in enumerate(lots, 1):
            batches.append([f"BAT-{store}-{sku}-{i}", store, sku, q, exp, status])
        for day in range(1, 15):
            demand = spec.get("forecast_override", {}).get(day, spec.get("demand", 5))
            forecasts.append([f"FC-{store}-{sku}-{day:02d}", store, sku, f"2026-12-{1 + day:02d}", demand])
        if "forecast_extra_day" in spec:
            day = spec["forecast_extra_day"]
            forecasts.append([f"FC-{store}-{sku}-{day:02d}-DUP", store, sku, f"2026-12-{1 + day:02d}", 7])
        if "po" in spec:
            oid, qty, arrival, status = spec["po"]
            pos.append([oid, store, sku, qty, arrival, status])
        safety.append([f"POL-{store}-{sku}", store, sku, 10])
    _write(data / "inventory_erp.csv", ["record_id", "store_id", "raw_sku", "quantity", "observed_at"], erp)
    _write(data / "inventory_wms.csv", ["record_id", "store_id", "raw_sku", "quantity", "reserved_quantity", "observed_at"], wms)
    _write(data / "batches.csv", ["batch_id", "store_id", "sku_id", "quantity", "expiry_date", "status"], batches)
    _write(data / "forecasts.csv", ["record_id", "store_id", "sku_id", "forecast_date", "demand_packs"], forecasts)
    _write(data / "purchase_orders.csv", ["order_id", "store_id", "sku_id", "quantity", "arrival_date", "status"], pos)
    _write(data / "safety_stock.csv", ["policy_record_id", "store_id", "sku_id", "safety_stock_packs"], safety)
    _write(data / "transfer_routes.csv", ["route_id", "source_store_id", "destination_store_id", "transit_days", "cost_usd"],
           [list(r) for r in EDGE_ROUTES])


@pytest.fixture(scope="session")
def edge_service(tmp_path_factory, policy) -> PharmaOpsService:
    root = tmp_path_factory.mktemp("edge")
    make_edge_dataset(root)
    db = root / "edge.duckdb"
    build_database(root, db, ROOT / "sql" / "import.sql", ROOT / "ontology")
    return PharmaOpsService(DuckDBRepository(db, display_tz=policy.as_of.tzinfo), policy)
