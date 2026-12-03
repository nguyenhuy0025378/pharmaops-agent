"""Step 4 CLEAN: reconcile ERP, WMS and batch records into usable starting stock.

Pure functions only - no database, LLM or UI imports. Fail closed: when an input is
missing, duplicated, stale or inconsistent the result is BLOCKED and no number is invented.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

from pharmaops.models import (
    BatchRecord,
    Calculation,
    ErpRecord,
    ExcludedRecord,
    Issue,
    Severity,
    Status,
    WmsRecord,
    status_from_issues,
)
from pharmaops.ontology.policy import Policy


@dataclass(frozen=True)
class Lot:
    """Usable stock in one batch (after exclusions and reservations)."""

    batch_id: str
    quantity: int
    expiry_date: date


@dataclass(frozen=True)
class Reconciliation:
    store_id: str
    sku_id: str
    status: Status
    erp_quantity: int | None
    wms_quantity: int | None
    reserved_quantity: int | None
    discrepancy_pct: float | None
    material_conflict: bool
    usable_packs: int | None
    lots: tuple[Lot, ...]
    issues: tuple[Issue, ...]
    calculations: tuple[Calculation, ...]
    excluded: tuple[ExcludedRecord, ...]
    record_ids: tuple[str, ...]


def discrepancy_pct(erp_quantity: int, wms_quantity: int) -> float:
    """abs(ERP - WMS) / ERP * 100. ERP 0 with WMS > 0 is infinitely different; both 0 is 0."""
    if erp_quantity == 0:
        return 0.0 if wms_quantity == 0 else math.inf
    return abs(erp_quantity - wms_quantity) / erp_quantity * 100


def allocate_reservation_fefo(lots: list[Lot], reserved: int) -> list[Lot]:
    """Take reserved units out of the earliest-expiring lots first (conservative)."""
    remaining = reserved
    result: list[Lot] = []
    for lot in sorted(lots, key=lambda x: (x.expiry_date, x.batch_id)):
        take = min(lot.quantity, remaining)
        remaining -= take
        if lot.quantity - take > 0:
            result.append(Lot(lot.batch_id, lot.quantity - take, lot.expiry_date))
    return result


def _missing_record_issue(source: str, store_id: str, sku_id: str, unmapped: list) -> Issue:
    message = f"No {source} inventory record maps to {sku_id} at store {store_id}."
    if unmapped:
        raws = ", ".join(f"{r.record_id} (raw SKU '{r.raw_sku}')" for r in unmapped)
        message += f" Unmapped {source} records at this store that may belong to it: {raws}."
    return Issue(
        code=f"missing_{source.lower()}_record",
        severity=Severity.BLOCKING,
        message=message,
        policy_ref="entities.SKUIdentity",
        location=store_id,
        record_ids=tuple(r.record_id for r in unmapped),
    )


def reconcile(
    store_id: str,
    sku_id: str,
    erp_rows: list[ErpRecord],
    wms_rows: list[WmsRecord],
    batches: list[BatchRecord],
    policy: Policy,
) -> Reconciliation:
    """Reconcile one store/product pair.

    ``erp_rows`` / ``wms_rows`` are every row at the store that maps to ``sku_id`` plus every
    unmapped row at the store (sku_id None); ``batches`` are the pair's batches.
    """
    as_of: datetime = policy.as_of
    issues: list[Issue] = []
    calcs: list[Calculation] = []
    excluded: list[ExcludedRecord] = []

    erp_pair = [r for r in erp_rows if r.sku_id == sku_id]
    wms_pair = [r for r in wms_rows if r.sku_id == sku_id]
    record_ids = [r.record_id for r in erp_pair] + [r.record_id for r in wms_pair] + [b.batch_id for b in batches]

    # 1. identity: exactly one ERP and one WMS row, each with an unambiguous SKU mapping
    for rows, source in ((erp_pair, "ERP"), (wms_pair, "WMS")):
        if not rows:
            unmapped = [r for r in (erp_rows if source == "ERP" else wms_rows) if r.sku_id is None]
            issues.append(_missing_record_issue(source, store_id, sku_id, unmapped))
        elif len(rows) > 1:  # exactly one row per source - identical duplicate rows count too
            issues.append(Issue(
                code="duplicate_inventory_record", severity=Severity.BLOCKING,
                message=f"{len(rows)} {source} records for {sku_id} at store {store_id}; refusing to pick one.",
                policy_ref="entities." + ("ERPInventory" if source == "ERP" else "WMSInventory"),
                location=store_id, record_ids=tuple(r.record_id for r in rows),
            ))
        for r in rows:
            if r.mapping_count > 1:
                issues.append(Issue(
                    code="ambiguous_sku_mapping", severity=Severity.BLOCKING,
                    message=f"Raw {source} SKU '{r.raw_sku}' maps to {r.mapping_count} canonical SKUs.",
                    policy_ref="entities.SKUIdentity", location=store_id, record_ids=(r.record_id,),
                ))

    # 2. freshness
    max_age = policy.inventory.max_snapshot_age_hours
    for r in [*erp_pair, *wms_pair]:
        blanks = [f for f in ("quantity", "reserved_quantity", "observed_at") if hasattr(r, f) and getattr(r, f) is None]
        if blanks:
            issues.append(Issue(
                code="invalid_inventory_record", severity=Severity.BLOCKING,
                message=f"{r.record_id} has blank {', '.join(blanks)}; refusing to assume a value.",
                location=store_id, record_ids=(r.record_id,),
            ))
            continue
        age_h = (as_of - r.observed_at).total_seconds() / 3600
        if age_h < 0:
            issues.append(Issue(
                code="snapshot_after_as_of", severity=Severity.BLOCKING,
                message=f"{r.record_id} observed at {r.observed_at.isoformat()}, after the as-of time.",
                policy_ref="as_of", location=store_id, record_ids=(r.record_id,),
            ))
        elif age_h > max_age:
            issues.append(Issue(
                code="stale_snapshot", severity=Severity.BLOCKING,
                message=f"{r.record_id} is {age_h:.1f} h old (limit {max_age} h).",
                policy_ref="inventory.max_snapshot_age_hours", location=store_id, record_ids=(r.record_id,),
            ))

    bad_batches = [b.batch_id for b in batches if b.quantity is None or b.expiry_date is None]
    if bad_batches:
        issues.append(Issue(
            code="invalid_batch", severity=Severity.BLOCKING,
            message=f"Batch(es) with blank quantity or expiry date: {', '.join(bad_batches)}.",
            policy_ref="entities.Batch", location=store_id, record_ids=tuple(bad_batches),
        ))

    if any(i.severity == Severity.BLOCKING for i in issues):
        return Reconciliation(
            store_id, sku_id, Status.BLOCKED,
            erp_pair[0].quantity if len(erp_pair) == 1 else None,
            wms_pair[0].quantity if len(wms_pair) == 1 else None,
            None, None, False, None, (), tuple(issues), tuple(calcs), tuple(excluded), tuple(record_ids),
        )

    erp, wms = erp_pair[0], wms_pair[0]

    # 3. physical stock: batches must add up to the WMS on-hand quantity
    negative = [b.batch_id for b in batches if b.quantity < 0] + [r.record_id for r in (erp, wms) if r.quantity < 0]
    if negative:
        issues.append(Issue(
            code="negative_quantity", severity=Severity.BLOCKING,
            message="Negative stock quantities: " + ", ".join(negative), location=store_id, record_ids=tuple(negative),
        ))
    batch_total = sum(b.quantity for b in batches)
    calcs.append(Calculation(
        name=f"batch_total_vs_wms_{store_id}_{sku_id}", formula="sum(batch.quantity) == WMS.quantity",
        inputs={"batch_quantities": {b.batch_id: b.quantity for b in batches}, "wms_quantity": wms.quantity},
        result=batch_total, unit="packs", record_ids=(wms.record_id, *[b.batch_id for b in batches]),
    ))
    if batch_total != wms.quantity:
        issues.append(Issue(
            code="batch_mismatch", severity=Severity.BLOCKING,
            message=f"Batches add up to {batch_total} packs but WMS {wms.record_id} says {wms.quantity}.",
            policy_ref="entities.Batch", location=store_id, record_ids=(wms.record_id, *[b.batch_id for b in batches]),
        ))

    # 4. exclusions (INV-001)
    eligible: list[Lot] = []
    for b in sorted(batches, key=lambda x: (x.expiry_date, x.batch_id)):
        if b.status != "sellable":
            excluded.append(ExcludedRecord(record_id=b.batch_id, reason=f"status '{b.status}' is not sellable",
                                           rule_id="INV-001", quantity=b.quantity))
        elif b.expiry_date < policy.as_of_date:
            excluded.append(ExcludedRecord(record_id=b.batch_id, reason=f"expired on {b.expiry_date.isoformat()}",
                                           rule_id="INV-001", quantity=b.quantity))
        elif b.quantity > 0:
            eligible.append(Lot(b.batch_id, b.quantity, b.expiry_date))
    expired = [e for e in excluded if e.reason.startswith("expired")]
    non_sellable = [e for e in excluded if not e.reason.startswith("expired")]
    if expired:
        issues.append(Issue(
            code="expired_stock_excluded", severity=Severity.WARNING,
            message=f"Excluded {sum(e.quantity or 0 for e in expired)} expired packs ({', '.join(e.record_id for e in expired)}).",
            rule_id="INV-001", location=store_id, record_ids=tuple(e.record_id for e in expired),
        ))
    if non_sellable:
        issues.append(Issue(
            code="non_sellable_excluded", severity=Severity.WARNING,
            message=f"Excluded {sum(e.quantity or 0 for e in non_sellable)} non-sellable packs "
                    f"({', '.join(e.record_id for e in non_sellable)}).",
            rule_id="INV-001", location=store_id, record_ids=tuple(e.record_id for e in non_sellable),
        ))
    sellable_unexpired = sum(lot.quantity for lot in eligible)

    # 5. reservations (INV-002): subtract once, from the earliest-expiring stock
    reserved = wms.reserved_quantity
    if reserved < 0 or reserved > sellable_unexpired:
        issues.append(Issue(
            code="invalid_reserved", severity=Severity.BLOCKING,
            message=f"Reserved {reserved} packs on {wms.record_id} but only {sellable_unexpired} sellable unexpired packs exist.",
            rule_id="INV-002", location=store_id, record_ids=(wms.record_id,),
        ))
        lots: list[Lot] = []
        usable: int | None = None
    else:
        lots = allocate_reservation_fefo(eligible, reserved)
        usable = sellable_unexpired - reserved
        if reserved:
            issues.append(Issue(
                code="reserved_stock_excluded", severity=Severity.WARNING,
                message=f"{reserved} packs reserved on {wms.record_id} are not available.",
                rule_id="INV-002", location=store_id, record_ids=(wms.record_id,),
            ))
        calcs.append(Calculation(
            name=f"usable_starting_stock_{store_id}_{sku_id}",
            formula="sum(sellable, unexpired batches) - WMS.reserved_quantity",
            inputs={"sellable_unexpired_packs": sellable_unexpired, "reserved_packs": reserved,
                    "excluded_batches": [e.record_id for e in excluded]},
            result=usable, unit="packs", rule_ids=("INV-001", "INV-002"),
            record_ids=(wms.record_id, *[lot.batch_id for lot in eligible]),
        ))

    # 6. ERP vs WMS (INV-008). WMS is authoritative for the provisional numbers only.
    pct = discrepancy_pct(erp.quantity, wms.quantity)
    threshold = policy.inventory.discrepancy_threshold_pct
    material = pct > threshold
    calcs.append(Calculation(
        name=f"erp_wms_discrepancy_{store_id}_{sku_id}", formula="abs(ERP - WMS) / ERP * 100  (material if > threshold)",
        inputs={"erp_quantity": erp.quantity, "wms_quantity": wms.quantity, "threshold_pct": threshold},
        result=None if math.isinf(pct) else round(pct, 2), unit="%", rule_ids=("INV-008",),
        record_ids=(erp.record_id, wms.record_id),
    ))
    if material:
        shown = "ERP is 0" if math.isinf(pct) else f"{pct:.1f}%"
        issues.append(Issue(
            code="inventory_conflict", severity=Severity.PROVISIONAL,
            message=f"ERP {erp.record_id}={erp.quantity} vs WMS {wms.record_id}={wms.quantity} packs ({shown} > {threshold:g}%). "
                    "Numbers use WMS and are provisional; any transfer or recommendation is blocked until reconciled.",
            rule_id="INV-008", location=store_id, record_ids=(erp.record_id, wms.record_id),
        ))

    return Reconciliation(
        store_id=store_id, sku_id=sku_id, status=status_from_issues(issues),
        erp_quantity=erp.quantity, wms_quantity=wms.quantity, reserved_quantity=reserved,
        discrepancy_pct=None if math.isinf(pct) else round(pct, 2), material_conflict=material,
        usable_packs=usable if status_from_issues(issues) != Status.BLOCKED else None,
        lots=tuple(lots) if status_from_issues(issues) != Status.BLOCKED else (),
        issues=tuple(issues), calculations=tuple(calcs), excluded=tuple(excluded), record_ids=tuple(record_ids),
    )
