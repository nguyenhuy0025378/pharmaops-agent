"""Typed records, evidence and decision results.

Everything here is immutable. Domain functions take these records in and hand typed
decisions back; nothing in this module talks to a database, an LLM or the UI.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


# --------------------------------------------------------------------------- records


# Numeric/date fields are Optional: a blank value in a source file must not crash a whole request. The domain
# functions flag None as a blocking data issue for that store/product only (fail closed, see domain/).


class Product(Frozen):
    sku_id: str
    name: str
    selling_price_usd: Decimal | None
    unit_cost_usd: Decimal | None


class Store(Frozen):
    store_id: str
    name: str


class ErpRecord(Frozen):
    record_id: str
    store_id: str
    raw_sku: str
    sku_id: str | None  # None = no (ERP, raw_sku) mapping
    quantity: int | None
    observed_at: datetime | None
    mapping_count: int = 1  # rows in sku_mapping for (source, raw_sku); >1 = ambiguous


class WmsRecord(Frozen):
    record_id: str
    store_id: str
    raw_sku: str
    sku_id: str | None
    quantity: int | None
    reserved_quantity: int | None
    observed_at: datetime | None
    mapping_count: int = 1


class BatchRecord(Frozen):
    batch_id: str
    store_id: str
    sku_id: str
    quantity: int | None
    expiry_date: date | None
    status: str | None


class ForecastRecord(Frozen):
    record_id: str
    store_id: str
    sku_id: str
    forecast_date: date
    demand_packs: int | None


class PurchaseOrderRecord(Frozen):
    order_id: str
    store_id: str
    sku_id: str
    quantity: int | None
    arrival_date: date | None
    status: str | None


class SafetyStockRecord(Frozen):
    policy_record_id: str
    store_id: str
    sku_id: str
    safety_stock_packs: int | None


class RouteRecord(Frozen):
    route_id: str
    source_store_id: str
    destination_store_id: str
    transit_days: int | None
    cost_usd: Decimal | None
    id_count: int = 1  # rows in the whole transfer_routes table with this route_id; >1 = conflicting records


# --------------------------------------------------------------------------- issues & evidence


class Status(StrEnum):
    VALID = "valid"  # passes every modelled constraint; never an approval
    PROVISIONAL = "provisional"  # numbers shown, but a material source conflict blocks action
    BLOCKED = "blocked"  # cannot answer / cannot act; issue codes say why


class Severity(StrEnum):
    BLOCKING = "blocking"
    PROVISIONAL = "provisional"
    WARNING = "warning"
    INFO = "info"


class Issue(Frozen):
    code: str
    severity: Severity
    message: str
    rule_id: str | None = None  # INV-xxx from policies.yaml when one applies
    policy_ref: str | None = None  # dotted policy key when no INV rule covers it
    location: str | None = None  # store id the issue belongs to
    record_ids: tuple[str, ...] = ()


def status_from_issues(issues: list[Issue] | tuple[Issue, ...]) -> Status:
    if any(i.severity == Severity.BLOCKING for i in issues):
        return Status.BLOCKED
    if any(i.severity == Severity.PROVISIONAL for i in issues):
        return Status.PROVISIONAL
    return Status.VALID


class QueryTrace(Frozen):
    query_id: str
    table: str
    sql: str
    params: dict[str, Any]
    row_count: int
    record_ids: tuple[str, ...]


class Calculation(Frozen):
    name: str
    formula: str
    inputs: dict[str, Any]
    result: Any
    unit: str
    rule_ids: tuple[str, ...] = ()
    record_ids: tuple[str, ...] = ()


class ExcludedRecord(Frozen):
    record_id: str
    reason: str
    rule_id: str | None = None
    quantity: int | None = None


class MissingData(Frozen):
    table: str
    store_id: str
    sku_id: str
    description: str
    missing_dates: tuple[date, ...] = ()


class StepRecord(Frozen):
    """What one procedure step did: the queries, calculations, issues and exclusions recorded while it was active."""

    name: str
    status: str  # ok | warning | provisional | blocked
    note: str | None = None  # one-line, code-generated summary of what the step found or decided
    tables: tuple[str, ...] = ()  # "table (n rows)" read in this step
    queries: tuple[str, ...] = ()  # "Q_ID (n rows)"
    calculations: dict[str, Any] = Field(default_factory=dict)  # name -> result
    issue_codes: tuple[str, ...] = ()
    excluded_records: tuple[str, ...] = ()


class RowRecord(Frozen):
    """One store/product pair (or candidate source) evaluated inside a procedure."""

    row: str  # e.g. "C/SKU-002" or "source B"
    status: str
    issue_codes: tuple[str, ...] = ()
    values: dict[str, Any] = Field(default_factory=dict)


class Evidence(Frozen):
    procedure: str
    steps: tuple[str, ...]
    rules_applied: tuple[str, ...]
    as_of: datetime
    policy_version: str
    data_version: str
    queries: tuple[QueryTrace, ...] = ()
    calculations: tuple[Calculation, ...] = ()
    excluded_records: tuple[ExcludedRecord, ...] = ()
    missing_data: tuple[MissingData, ...] = ()
    step_log: tuple[StepRecord, ...] = ()
    rows: tuple[RowRecord, ...] = ()


# --------------------------------------------------------------------------- projections


class DayProjection(Frozen):
    day: int
    date: date
    opening: int
    expired: int
    arrivals: int
    demand: int
    consumed: int
    unmet: int
    closing: int


# --------------------------------------------------------------------------- tool results


class _Result(Frozen):
    summary: tuple[str, ...] = ()  # deterministic, code-generated sentences
    issues: tuple[Issue, ...] = ()

    @property
    def issue_codes(self) -> list[str]:
        seen: dict[str, None] = {}
        for issue in self.issues:
            seen.setdefault(issue.code, None)
        return list(seen)


class PairRisk(_Result):
    kind: Literal["pair_risk"] = "pair_risk"
    status: Status
    store_id: str
    sku_id: str
    product_name: str | None = None
    horizon_days: int
    first_shortage_day: int | None = None
    first_shortage_date: date | None = None
    unmet_packs: int | None = None
    usable_packs: int | None = None
    gross_sales_exposure_usd: float | None = None
    projections: tuple[DayProjection, ...] = ()
    evidence: Evidence | None = None


class NetworkRisk(_Result):
    kind: Literal["network_risk"] = "network_risk"
    status: Status
    horizon_days: int
    store_filter: str | None = None
    sku_filter: str | None = None
    ranked_risks: tuple[PairRisk, ...] = ()
    quality_exceptions: tuple[PairRisk, ...] = ()
    pairs_checked: int = 0
    pairs_without_shortage: int = 0
    evidence: Evidence | None = None


class SourceCandidate(Frozen):
    source_store_id: str
    route_id: str | None
    route_cost_usd: float | None
    transit_days: int | None
    status: Status
    provisional_transferable_packs: int | None
    prevents_shortage: bool | None
    feasible: bool
    issue_codes: tuple[str, ...]
    reason: str


class Recommendation(_Result):
    kind: Literal["recommendation"] = "recommendation"
    status: Status
    store_id: str
    sku_id: str
    product_name: str | None = None
    horizon_days: int
    first_shortage_day: int | None = None
    shortage_packs: int | None = None
    protected_until_day: int | None = None
    buffer_packs: int | None = None
    recommended_source: str | None = None
    recommended_quantity: int | None = None
    requires_approval: bool = False
    action_authorized: Literal[False] = False
    alternatives: tuple[SourceCandidate, ...] = ()
    projections: tuple[DayProjection, ...] = ()
    projections_after_transfer: tuple[DayProjection, ...] = ()
    evidence: Evidence | None = None


class TransferValidation(_Result):
    kind: Literal["transfer_validation"] = "transfer_validation"
    status: Status
    sku_id: str
    source_store_id: str
    destination_store_id: str
    quantity: int
    product_name: str | None = None
    provisional_transferable_packs: int | None = None
    eligible_packs: int | None = None
    arrival_day: int | None = None
    destination_first_shortage_day: int | None = None
    prevents_shortage: bool | None = None  # None = destination had no projected shortage
    remaining_unmet_packs: int | None = None
    requires_approval: bool = False
    action_authorized: Literal[False] = False
    source_projections: tuple[DayProjection, ...] = ()
    destination_projections: tuple[DayProjection, ...] = ()
    evidence: Evidence | None = None


class RouterRejection(_Result):
    """Returned without running a domain procedure (unknown entity, execution request...)."""

    kind: Literal["router_rejection"] = "router_rejection"
    status: Status = Status.BLOCKED
    action_authorized: Literal[False] = False
    candidates: tuple[str, ...] = Field(default=())


ToolResult = PairRisk | NetworkRisk | Recommendation | TransferValidation | RouterRejection


# --------------------------------------------------------------------------- data quality


class DataQualityFinding(Frozen):
    check: str  # e.g. key_uniqueness, referential_integrity, inventory_conflict
    entity: str
    severity: Severity
    message: str
    record_ids: tuple[str, ...] = ()


class DataQualityReport(Frozen):
    as_of: datetime
    data_version: str
    row_counts: dict[str, int]
    findings: tuple[DataQualityFinding, ...]
