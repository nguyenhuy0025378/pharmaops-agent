"""Read-only data access with provenance.

Every method runs one fixed, parameterised SQL template (no generated SQL) and returns the
typed rows together with a ``QueryTrace``: query id, table, SQL text, bound parameters and
the IDs of the records that came back. Evidence shown to the user is built from these
traces, not from anything an LLM writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar

import duckdb

from pharmaops.models import (
    BatchRecord,
    ErpRecord,
    ForecastRecord,
    Product,
    PurchaseOrderRecord,
    QueryTrace,
    RouteRecord,
    SafetyStockRecord,
    Store,
    WmsRecord,
)

T = TypeVar("T")


@dataclass(frozen=True)
class QueryResult(Generic[T]):
    rows: list[T]
    trace: QueryTrace


class InventoryRepository(Protocol):
    """Port used by the application service. DuckDBRepository is the only adapter today."""

    data_version: str

    def products(self) -> QueryResult[Product]: ...
    def stores(self) -> QueryResult[Store]: ...
    def erp_inventory(self, store_ids: list[str] | None, sku_ids: list[str] | None) -> QueryResult[ErpRecord]: ...
    def wms_inventory(self, store_ids: list[str] | None, sku_ids: list[str] | None) -> QueryResult[WmsRecord]: ...
    def batches(self, store_ids: list[str] | None, sku_ids: list[str] | None) -> QueryResult[BatchRecord]: ...
    def forecasts(
        self, store_ids: list[str] | None, sku_ids: list[str] | None, start: date, end: date
    ) -> QueryResult[ForecastRecord]: ...
    def purchase_orders(self, store_ids: list[str] | None, sku_ids: list[str] | None) -> QueryResult[PurchaseOrderRecord]: ...
    def safety_stock(self, store_ids: list[str] | None, sku_ids: list[str] | None) -> QueryResult[SafetyStockRecord]: ...
    def routes(self, destination_store_id: str | None = None, source_store_id: str | None = None) -> QueryResult[RouteRecord]: ...
    def scalar_rows(self, query_id: str, sql: str, params: dict[str, Any]) -> list[tuple]: ...


_STORE_FILTER = "($stores::VARCHAR[] IS NULL OR list_contains($stores::VARCHAR[], {col}))"
_SKU_FILTER = "($skus::VARCHAR[] IS NULL OR list_contains($skus::VARCHAR[], {col}))"

# Inventory rows are joined to sku_mapping on (source, raw_sku) exactly - no fuzzy matching.
# Rows with no mapping keep sku_id = NULL and are returned for the store so they can be
# reported, never silently dropped or guessed.
SQL = {
    "Q_PRODUCTS": "SELECT sku_id, name, selling_price_usd, unit_cost_usd FROM products ORDER BY sku_id",
    "Q_STORES": "SELECT store_id, name FROM stores ORDER BY store_id",
    "Q_ERP_INVENTORY": (
        "SELECT e.record_id, e.store_id, e.raw_sku, m.sku_id, e.quantity,\n"
        "       epoch_ms(e.observed_at) AS observed_ms, coalesce(m.n_map, 0) AS n_map\n"
        "FROM inventory_erp e\n"
        "LEFT JOIN (SELECT *, count(*) OVER (PARTITION BY source, raw_sku) AS n_map FROM sku_mapping) m\n"
        "       ON m.source = 'ERP' AND m.raw_sku = e.raw_sku\n"
        f"WHERE {_STORE_FILTER.format(col='e.store_id')}\n"
        "  AND (m.sku_id IS NULL OR " + _SKU_FILTER.format(col="m.sku_id") + ")\n"
        "ORDER BY e.record_id, m.sku_id"
    ),
    "Q_WMS_INVENTORY": (
        "SELECT w.record_id, w.store_id, w.raw_sku, m.sku_id, w.quantity, w.reserved_quantity,\n"
        "       epoch_ms(w.observed_at) AS observed_ms, coalesce(m.n_map, 0) AS n_map\n"
        "FROM inventory_wms w\n"
        "LEFT JOIN (SELECT *, count(*) OVER (PARTITION BY source, raw_sku) AS n_map FROM sku_mapping) m\n"
        "       ON m.source = 'WMS' AND m.raw_sku = w.raw_sku\n"
        f"WHERE {_STORE_FILTER.format(col='w.store_id')}\n"
        "  AND (m.sku_id IS NULL OR " + _SKU_FILTER.format(col="m.sku_id") + ")\n"
        "ORDER BY w.record_id, m.sku_id"
    ),
    "Q_BATCHES": (
        "SELECT batch_id, store_id, sku_id, quantity, expiry_date, status FROM batches\n"
        f"WHERE {_STORE_FILTER.format(col='store_id')} AND {_SKU_FILTER.format(col='sku_id')}\n"
        "ORDER BY store_id, sku_id, expiry_date, batch_id"
    ),
    "Q_FORECASTS": (
        "SELECT record_id, store_id, sku_id, forecast_date, demand_packs FROM forecasts\n"
        f"WHERE {_STORE_FILTER.format(col='store_id')} AND {_SKU_FILTER.format(col='sku_id')}\n"
        "  AND forecast_date BETWEEN $start AND $end\n"
        "ORDER BY store_id, sku_id, forecast_date, record_id"
    ),
    "Q_PURCHASE_ORDERS": (
        "SELECT order_id, store_id, sku_id, quantity, arrival_date, status FROM purchase_orders\n"
        f"WHERE {_STORE_FILTER.format(col='store_id')} AND {_SKU_FILTER.format(col='sku_id')}\n"
        "ORDER BY arrival_date, order_id"
    ),
    "Q_SAFETY_STOCK": (
        "SELECT policy_record_id, store_id, sku_id, safety_stock_packs FROM safety_stock\n"
        f"WHERE {_STORE_FILTER.format(col='store_id')} AND {_SKU_FILTER.format(col='sku_id')}\n"
        "ORDER BY policy_record_id"
    ),
    # route_id is the table-wide key (entities.yaml), so its duplicate count is taken over the whole table
    # BEFORE the source/destination filter - a collision with a route elsewhere is still a collision.
    "Q_ROUTES": (
        "SELECT route_id, source_store_id, destination_store_id, transit_days, cost_usd, id_rows\n"
        "FROM (SELECT *, count(*) OVER (PARTITION BY route_id) AS id_rows FROM transfer_routes)\n"
        "WHERE ($dest::VARCHAR IS NULL OR destination_store_id = $dest::VARCHAR)\n"
        "  AND ($src::VARCHAR IS NULL OR source_store_id = $src::VARCHAR)\n"
        "ORDER BY route_id"
    ),
}

TABLE = {
    "Q_PRODUCTS": "products",
    "Q_STORES": "stores",
    "Q_ERP_INVENTORY": "inventory_erp + sku_mapping",
    "Q_WMS_INVENTORY": "inventory_wms + sku_mapping",
    "Q_BATCHES": "batches",
    "Q_FORECASTS": "forecasts",
    "Q_PURCHASE_ORDERS": "purchase_orders",
    "Q_SAFETY_STOCK": "safety_stock",
    "Q_ROUTES": "transfer_routes",
}


def _ts(epoch_ms: int | None, tz) -> datetime | None:
    return None if epoch_ms is None else datetime.fromtimestamp(epoch_ms / 1000, tz=UTC).astimezone(tz)


class DuckDBRepository:
    def __init__(self, database: Path, display_tz) -> None:
        # Read-only connection: the running app cannot change data even by accident.
        self._con = duckdb.connect(str(database), read_only=True)
        self._tz = display_tz
        row = self._con.execute("SELECT data_version FROM _build_info").fetchone()
        self.data_version: str = row[0] if row else "unknown"

    def close(self) -> None:
        self._con.close()

    # ------------------------------------------------------------------ helpers
    def _run(self, query_id: str, params: dict[str, Any]) -> list[tuple]:
        # DuckDB connections are not thread-safe; Streamlit reruns can overlap, so use a cursor.
        return self._con.cursor().execute(SQL[query_id], params).fetchall()

    def _trace(self, query_id: str, params: dict[str, Any], record_ids: list[str]) -> QueryTrace:
        shown = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in params.items()}
        return QueryTrace(
            query_id=query_id,
            table=TABLE[query_id],
            sql=SQL[query_id],
            params=shown,
            row_count=len(record_ids),
            record_ids=tuple(record_ids),
        )

    @staticmethod
    def _filters(store_ids: list[str] | None, sku_ids: list[str] | None) -> dict[str, Any]:
        return {"stores": sorted(store_ids) if store_ids else None, "skus": sorted(sku_ids) if sku_ids else None}

    # ------------------------------------------------------------------ queries
    def products(self) -> QueryResult[Product]:
        rows = [Product(sku_id=r[0], name=r[1], selling_price_usd=r[2], unit_cost_usd=r[3]) for r in self._run("Q_PRODUCTS", {})]
        return QueryResult(rows, self._trace("Q_PRODUCTS", {}, [p.sku_id for p in rows]))

    def stores(self) -> QueryResult[Store]:
        rows = [Store(store_id=r[0], name=r[1]) for r in self._run("Q_STORES", {})]
        return QueryResult(rows, self._trace("Q_STORES", {}, [s.store_id for s in rows]))

    def erp_inventory(self, store_ids, sku_ids) -> QueryResult[ErpRecord]:
        params = self._filters(store_ids, sku_ids)
        rows = [
            ErpRecord(
                record_id=r[0], store_id=r[1], raw_sku=r[2], sku_id=r[3], quantity=r[4],
                observed_at=_ts(r[5], self._tz), mapping_count=r[6],
            )
            for r in self._run("Q_ERP_INVENTORY", params)
        ]
        return QueryResult(rows, self._trace("Q_ERP_INVENTORY", params, [r.record_id for r in rows]))

    def wms_inventory(self, store_ids, sku_ids) -> QueryResult[WmsRecord]:
        params = self._filters(store_ids, sku_ids)
        rows = [
            WmsRecord(
                record_id=r[0], store_id=r[1], raw_sku=r[2], sku_id=r[3], quantity=r[4],
                reserved_quantity=r[5], observed_at=_ts(r[6], self._tz), mapping_count=r[7],
            )
            for r in self._run("Q_WMS_INVENTORY", params)
        ]
        return QueryResult(rows, self._trace("Q_WMS_INVENTORY", params, [r.record_id for r in rows]))

    def batches(self, store_ids, sku_ids) -> QueryResult[BatchRecord]:
        params = self._filters(store_ids, sku_ids)
        rows = [
            BatchRecord(batch_id=r[0], store_id=r[1], sku_id=r[2], quantity=r[3], expiry_date=r[4], status=r[5])
            for r in self._run("Q_BATCHES", params)
        ]
        return QueryResult(rows, self._trace("Q_BATCHES", params, [b.batch_id for b in rows]))

    def forecasts(self, store_ids, sku_ids, start: date, end: date) -> QueryResult[ForecastRecord]:
        params = {**self._filters(store_ids, sku_ids), "start": start, "end": end}
        rows = [
            ForecastRecord(record_id=r[0], store_id=r[1], sku_id=r[2], forecast_date=r[3], demand_packs=r[4])
            for r in self._run("Q_FORECASTS", params)
        ]
        return QueryResult(rows, self._trace("Q_FORECASTS", params, [f.record_id for f in rows]))

    def purchase_orders(self, store_ids, sku_ids) -> QueryResult[PurchaseOrderRecord]:
        params = self._filters(store_ids, sku_ids)
        rows = [
            PurchaseOrderRecord(order_id=r[0], store_id=r[1], sku_id=r[2], quantity=r[3], arrival_date=r[4], status=r[5])
            for r in self._run("Q_PURCHASE_ORDERS", params)
        ]
        return QueryResult(rows, self._trace("Q_PURCHASE_ORDERS", params, [p.order_id for p in rows]))

    def safety_stock(self, store_ids, sku_ids) -> QueryResult[SafetyStockRecord]:
        params = self._filters(store_ids, sku_ids)
        rows = [
            SafetyStockRecord(policy_record_id=r[0], store_id=r[1], sku_id=r[2], safety_stock_packs=r[3])
            for r in self._run("Q_SAFETY_STOCK", params)
        ]
        return QueryResult(rows, self._trace("Q_SAFETY_STOCK", params, [s.policy_record_id for s in rows]))

    def routes(self, destination_store_id=None, source_store_id=None) -> QueryResult[RouteRecord]:
        params = {"dest": destination_store_id, "src": source_store_id}
        rows = [
            RouteRecord(route_id=r[0], source_store_id=r[1], destination_store_id=r[2], transit_days=r[3], cost_usd=r[4],
                        id_count=r[5])
            for r in self._run("Q_ROUTES", params)
        ]
        return QueryResult(rows, self._trace("Q_ROUTES", params, [r.route_id for r in rows]))

    def scalar_rows(self, query_id: str, sql: str, params: dict[str, Any]) -> list[tuple]:
        """Fixed integrity-check queries generated from entities.yaml (identifiers are not user input)."""
        return self._con.cursor().execute(sql, params).fetchall()
