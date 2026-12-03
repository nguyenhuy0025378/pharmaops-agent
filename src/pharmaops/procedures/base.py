"""Shared machinery for the three procedures in ontology/procedures.yaml.

* ``@step("name")`` marks a method as the implementation of one YAML step. Entering it starts that step in the
  evidence, so everything the method records (queries, calculations, issues) is attributed to it.
* ``EvidenceBuilder`` collects the evidence for one run and checks step and rule names against the ontology.
* ``Procedure`` is the base class: catalog, policy, evidence, snapshot loading and common input checks.

Read a procedure top-down: its ``run()`` calls the step methods in the same order as procedures.yaml.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, ClassVar, TypeVar

from pharmaops.models import (
    Calculation,
    Evidence,
    ExcludedRecord,
    Issue,
    MissingData,
    Product,
    QueryTrace,
    RowRecord,
    Severity,
    Status,
    StepRecord,
    Store,
)
from pharmaops.ontology.policy import Policy
from pharmaops.procedures.pair_assessment import PairAssessment
from pharmaops.procedures.snapshot import Snapshot, load_snapshot
from pharmaops.storage.repository import InventoryRepository

# "procedure.step" currently running. The tool router reads it when an unexpected exception escapes, so the error
# log says *where* it failed. Context-local, so concurrent sessions don't mix.
CURRENT_STEP: ContextVar[str | None] = ContextVar("pharmaops_current_step", default=None)

MAX_TRANSFER_QUANTITY = 1_000_000

_SEVERITY_STATUS = {Severity.BLOCKING: "blocked", Severity.PROVISIONAL: "provisional", Severity.WARNING: "warning"}
_STATUS_RANK = {"ok": 0, "warning": 1, "provisional": 2, "blocked": 3}


def issue(code: str, message: str, severity: Severity = Severity.BLOCKING, **kw: Any) -> Issue:
    return Issue(code=code, severity=severity, message=message, **kw)


def codes(issues, *severities: Severity) -> list[str]:
    return list(dict.fromkeys(i.code for i in issues if i.severity in severities))


# --------------------------------------------------------------------------- evidence


class EvidenceBuilder:
    """Collects the evidence for one procedure run; step and rule names are checked against the ontology."""

    def __init__(self, procedure: str, policy: Policy, data_version: str) -> None:
        self.procedure = procedure
        self._proc = policy.procedures[procedure]
        self._policy = policy
        self._data_version = data_version
        self.steps: list[str] = []
        self.rules: list[str] = []
        self.queries: list[QueryTrace] = []
        self.calculations: list[Calculation] = []
        self.excluded: list[ExcludedRecord] = []
        self.missing: list[MissingData] = []
        self.rows: list[RowRecord] = []
        self._step_data: dict[str, dict[str, list]] = {}
        self._status_override: dict[str, str] = {}
        self._notes: dict[str, str] = {}
        self._current: str | None = None
        CURRENT_STEP.set(f"{procedure}.start")

    # -- step boundaries
    def step(self, name: str) -> None:
        if name not in self._proc.steps:
            raise ValueError(f"step {name!r} is not part of procedure {self.procedure!r} in procedures.yaml")
        if name not in self.steps:
            self.steps.append(name)
            self._step_data[name] = {"queries": [], "calcs": [], "issues": [], "excluded": []}
        self._current = name
        CURRENT_STEP.set(f"{self.procedure}.{name}")

    def note(self, text: str, step: str | None = None) -> None:
        """One-line summary of what a step found or decided (shown in the UI and the trace)."""
        if target := step or self._current:
            self._notes[target] = text

    def decide(self, status: Status | str, step: str | None = None) -> None:
        """Set a step's displayed status to the decision it took; "skipped" = did not run."""
        if target := step or self._current:
            value = status.value if isinstance(status, Status) else status
            self._status_override[target] = {"valid": "ok"}.get(value, value)

    # -- recording
    def rule(self, *rule_ids: str | None) -> None:
        for rule_id in rule_ids:
            if rule_id is None:
                continue
            if rule_id not in self._proc.rules:
                raise ValueError(f"rule {rule_id} is not listed for procedure {self.procedure!r} in procedures.yaml")
            if rule_id not in self.rules:
                self.rules.append(rule_id)

    def _bucket(self) -> dict[str, list] | None:
        return self._step_data.get(self._current) if self._current else None

    def query(self, *traces: QueryTrace) -> None:
        self.queries.extend(traces)
        if (b := self._bucket()) is not None:
            b["queries"].extend(traces)

    def absorb(self, issues=(), calculations=(), excluded=(), missing=()) -> None:
        b = self._bucket()
        for i in issues:
            self.rule(i.rule_id)
            if b is not None:
                b["issues"].append(i)
        for c in calculations:
            self.rule(*c.rule_ids)
            self.calculations.append(c)
            if b is not None:
                b["calcs"].append(c)
        for e in excluded:
            self.rule(e.rule_id)
            self.excluded.append(e)
            if b is not None:
                b["excluded"].append(e)
        self.missing.extend(missing)

    def row(self, row: str, status: str, issue_codes=(), **values: Any) -> None:
        self.rows.append(RowRecord(row=row, status=status, issue_codes=tuple(dict.fromkeys(issue_codes)), values=values))

    # -- output
    def _step_log(self) -> tuple[StepRecord, ...]:
        records = []
        for name in self.steps:
            b = self._step_data[name]
            status = "ok"
            for i in b["issues"]:
                candidate = _SEVERITY_STATUS.get(i.severity, "ok")
                if _STATUS_RANK[candidate] > _STATUS_RANK[status]:
                    status = candidate
            records.append(StepRecord(
                name=name, status=self._status_override.get(name, status), note=self._notes.get(name),
                tables=tuple(f"{q.table} ({q.row_count} row{'' if q.row_count == 1 else 's'})" for q in b["queries"]),
                queries=tuple(f"{q.query_id} ({q.row_count} rows)" for q in b["queries"]),
                calculations={c.name: c.result for c in b["calcs"]},
                issue_codes=tuple(dict.fromkeys(i.code for i in b["issues"])),
                excluded_records=tuple(e.record_id for e in b["excluded"]),
            ))
        return tuple(records)

    def build(self) -> Evidence:
        return Evidence(
            procedure=self.procedure, steps=tuple(self.steps), rules_applied=tuple(sorted(self.rules)),
            as_of=self._policy.as_of, policy_version=self._policy.version, data_version=self._data_version,
            queries=tuple(self.queries), calculations=tuple(self.calculations),
            excluded_records=tuple(self.excluded), missing_data=tuple(self.missing),
            step_log=self._step_log(), rows=tuple(self.rows),
        )


# --------------------------------------------------------------------------- @step

F = TypeVar("F", bound=Callable[..., Any])


def step(name: str) -> Callable[[F], F]:
    """Mark a ``Procedure`` method as the implementation of the procedures.yaml step ``name``."""

    def decorate(method: F) -> F:
        @functools.wraps(method)
        def wrapper(self: Procedure, *args: Any, **kwargs: Any) -> Any:
            self.ev.step(name)
            return method(self, *args, **kwargs)

        wrapper.yaml_step = name  # type: ignore[attr-defined]
        return wrapper  # type: ignore[return-value]

    return decorate


# --------------------------------------------------------------------------- procedure base


@dataclass(frozen=True)
class Catalog:
    """Product and store master data, loaded once at start-up."""

    products: dict[str, Product]
    stores: dict[str, Store]
    traces: tuple[QueryTrace, ...]

    def name(self, sku_id: str) -> str | None:
        p = self.products.get(sku_id)
        return p.name if p else None

    def label(self, store_id: str, sku_id: str) -> str:
        return f"Store {store_id} · {self.name(sku_id) or sku_id}"

    def exposure(self, sku_id: str, unmet: int) -> float | None:
        """Gross sales exposure = unmet packs x selling price (None if the price is blank)."""
        price = self.products[sku_id].selling_price_usd
        return None if price is None else round(float(price) * unmet, 2)


@dataclass(frozen=True)
class ProcedureContext:
    repo: InventoryRepository
    policy: Policy
    catalog: Catalog


class Procedure:
    """One run of one procedure. A new instance per call, so no state leaks between calls."""

    name: ClassVar[str]

    def __init__(self, ctx: ProcedureContext) -> None:
        self.ctx = ctx
        self.policy = ctx.policy
        self.catalog = ctx.catalog
        self.ev = EvidenceBuilder(self.name, ctx.policy, ctx.repo.data_version)

    @classmethod
    def implemented_steps(cls) -> list[str]:
        """procedures.yaml step names that have a ``@step`` method on this class."""
        return [m.yaml_step for m in vars(cls).values() if hasattr(m, "yaml_step")]

    # -- helpers used by several procedures
    def load(self, store_ids: list[str] | None, sku_ids: list[str] | None, forecast_days: int,
             routes_to: str | None = None) -> Snapshot:
        return load_snapshot(self.ctx.repo, self.policy, self.ev, store_ids, sku_ids, forecast_days, routes_to)

    def horizon_or_default(self, horizon_days: int | None) -> int:
        return self.policy.planning.default_horizon_days if horizon_days is None else horizon_days

    def check_horizon(self, horizon: Any) -> list[Issue]:
        maximum = self.policy.planning.maximum_horizon_days
        if not isinstance(horizon, int) or isinstance(horizon, bool) or not 1 <= horizon <= maximum:
            return [issue("invalid_horizon", f"Horizon must be a whole number of days between 1 and {maximum}; "
                                             f"got {horizon!r}.", policy_ref="planning.maximum_horizon_days")]
        return []

    def check_entities(self, sku_ids: list[str | None], store_ids: list[str | None]) -> list[Issue]:
        found = []
        for sku in sku_ids:
            if sku is not None and sku not in self.catalog.products:
                found.append(issue("unknown_entity", f"Unknown product id {sku!r}.", policy_ref="entities.Product"))
        for store in store_ids:
            if store is not None and store not in self.catalog.stores:
                found.append(issue("unknown_entity", f"Unknown store id {store!r}.", policy_ref="entities.Store"))
        return found

    def log_pair_row(self, pa: PairAssessment, label: str | None = None, **extra: Any) -> None:
        rec, proj = pa.reconciliation, pa.projection
        self.ev.row(label or f"{pa.store_id}/{pa.sku_id}", pa.status.value, [i.code for i in pa.issues],
                    erp=rec.erp_quantity, wms=rec.wms_quantity, reserved=rec.reserved_quantity,
                    discrepancy_pct=rec.discrepancy_pct, usable=rec.usable_packs, horizon=pa.horizon,
                    first_shortage_day=proj.first_shortage_day if proj else None,
                    unmet=proj.unmet_packs if proj else None, **extra)
