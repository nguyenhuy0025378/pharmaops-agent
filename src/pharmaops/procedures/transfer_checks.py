"""The checks for one source -> destination transfer, one function per check.

``validate_transfer`` calls them one per step (so each is logged as its own step); ``investigate_and_recommend``
calls ``evaluate_transfer`` for every candidate source, which runs the same functions in the same order.

    select_route        every valid route through all checks; feasible first, then cheapest  INV-009 (shared)
    location_quality    reconcile both stores (ERP/WMS/batches)              INV-001, INV-002, INV-008
    forecast_quality    forecasts and confirmed POs at both stores           INV-006, INV-007
    eligible_stock      shelf life on arrival + the source's maximum         INV-003, INV-005
    simulate            requested qty vs maximum; destination before/after   INV-003, INV-004
    decide              blocked if any blocking issue or ERP/WMS conflict    INV-008
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from pharmaops.domain.projection import Arrival, Projection, project
from pharmaops.domain.reconcile import Lot
from pharmaops.domain.transfer import (
    arrival_date,
    check_source,
    max_transferable,
    remove_lots,
    split_by_shelf_life,
    take_fefo,
)
from pharmaops.models import (
    Calculation,
    ExcludedRecord,
    Issue,
    MissingData,
    RouteRecord,
    SafetyStockRecord,
    Severity,
    Status,
    status_from_issues,
)
from pharmaops.ontology.policy import Policy
from pharmaops.procedures.base import MAX_TRANSFER_QUANTITY, issue
from pharmaops.procedures.pair_assessment import PairAssessment, assess_pair
from pharmaops.procedures.snapshot import Snapshot


@dataclass(frozen=True)
class Findings:
    """What one check produced: issues, calculations and excluded records (logged to the step that ran it)."""

    issues: tuple[Issue, ...] = ()
    calculations: tuple[Calculation, ...] = ()
    excluded: tuple[ExcludedRecord, ...] = ()


@dataclass(frozen=True)
class Eligibility:
    findings: Findings
    protection_days: int
    safety_stock: int | None
    eligible_lots: tuple[Lot, ...] = ()
    eligible_packs: int | None = None
    provisional_max: int | None = None  # None = source inputs missing/invalid, no number invented


@dataclass(frozen=True)
class Simulation:
    findings: Findings
    quantity_ok: bool
    destination_first_shortage_day: int | None
    prevents_shortage: bool | None = None  # None = destination had no shortage (or not simulated)
    remaining_unmet: int | None = None
    destination_after: Projection | None = None
    source_after: Projection | None = None
    source_reason: str | None = None  # why the source fails with the requested quantity removed


@dataclass(frozen=True)
class TransferEvaluation:
    """All checks for one candidate (used by investigate_and_recommend)."""

    status: Status
    issues: tuple[Issue, ...]
    eligibility: Eligibility
    simulation: Simulation
    calculations: tuple[Calculation, ...]
    excluded: tuple[ExcludedRecord, ...]
    missing: tuple[MissingData, ...] = field(default=())

    @property
    def provisional_max(self) -> int | None:
        return self.eligibility.provisional_max

    @property
    def prevents_shortage(self) -> bool | None:
        return self.simulation.prevents_shortage

    @property
    def remaining_unmet(self) -> int | None:
        return self.simulation.remaining_unmet

    @property
    def destination_projection(self) -> Projection | None:
        return self.simulation.destination_after


@dataclass(frozen=True)
class RouteChoice:
    """The route used for one source -> destination pair, and why."""

    route: RouteRecord | None  # None = no usable route
    findings: Findings
    note: str


def quantity_is_valid(quantity: object) -> bool:
    return isinstance(quantity, int) and not isinstance(quantity, bool) and 0 < quantity <= MAX_TRANSFER_QUANTITY


def protection_days(route: RouteRecord | None, policy: Policy) -> int:
    """The source must stay safe for max(policy days, transit days)."""
    return max(policy.planning.source_protection_days, route.transit_days if route else 0)


def arrival_day(route: RouteRecord) -> int:
    """A transfer sent now arrives on day = transit days; a same-day route (0) is in stock before day 1 demand."""
    return max(1, route.transit_days)


def route_problem(route: RouteRecord) -> str | None:
    if route.transit_days is None or route.transit_days < 0:
        return f"transit_days={route.transit_days}"
    if route.cost_usd is None or route.cost_usd < 0:
        return f"cost_usd={route.cost_usd}"
    return None


def _tag(issues: tuple[Issue, ...], role: str) -> tuple[Issue, ...]:
    """Prefix messages with the store's role so a mixed list stays readable."""
    return tuple(i.model_copy(update={"message": f"[{role} {i.location}] {i.message}"}) for i in issues)


# ---------------------------------------------------------------------------- the checks


def location_quality(src: PairAssessment, dest: PairAssessment, include_destination: bool) -> Findings:
    """Reconciliation results of both stores (destination included only when it was not logged already)."""
    found = _tag(src.reconciliation.issues, "source")
    if dest.store_id != src.store_id:
        found += _tag(dest.reconciliation.issues, "destination")
    calcs, excluded = src.reconciliation.calculations, src.reconciliation.excluded
    if include_destination:
        calcs += dest.reconciliation.calculations
        excluded += dest.reconciliation.excluded
    return Findings(found, calcs, excluded)


def forecast_quality(src: PairAssessment, dest: PairAssessment, include_destination: bool) -> Findings:
    """Forecast and purchase-order results (and projections) of both stores."""
    found = (_tag((*src.forecast.issues, *src.arrival_check.issues), "source")
             + _tag((*dest.forecast.issues, *dest.arrival_check.issues), "destination"))
    calcs, excluded = src.projection_calcs, src.arrival_check.excluded
    if include_destination:
        calcs += dest.projection_calcs
        excluded += dest.arrival_check.excluded
    return Findings(found, calcs, excluded)


def eligible_stock(src: PairAssessment, route: RouteRecord | None, safety_rows: list[SafetyStockRecord],
                   prior_issues: tuple[Issue, ...], policy: Policy) -> Eligibility:
    """Which source lots may travel (shelf life on arrival) and the most the source can spare (safety stock)."""
    source_id = src.store_id
    protection = protection_days(route, policy)
    found: list[Issue] = []
    if len(safety_rows) != 1:
        found.append(issue("missing_safety_stock",
                           f"Expected one safety-stock policy row for {source_id}/{src.sku_id}, found {len(safety_rows)}.",
                           rule_id="INV-003", location=source_id,
                           record_ids=tuple(s.policy_record_id for s in safety_rows)))
    source_blocked = (route is None or len(safety_rows) != 1
                      or any(i.severity == Severity.BLOCKING and i.location == source_id for i in prior_issues))
    if source_blocked:
        return Eligibility(Findings(tuple(found)), protection, None)

    ss = safety_rows[0]
    arrive = arrival_date(policy.as_of_date, route.transit_days)
    min_life = policy.transfer.minimum_remaining_shelf_life_days
    eligible, too_short = split_by_shelf_life(src.reconciliation.lots, arrive, min_life)
    excluded = tuple(ExcludedRecord(
        record_id=lot.batch_id, rule_id="INV-005", quantity=lot.quantity,
        reason=f"expires {lot.expiry_date.isoformat()}, < {min_life} days left on arrival {arrive.isoformat()}")
        for lot in too_short)
    if too_short:
        found.append(issue("short_shelf_life_excluded",
                           f"{sum(lot.quantity for lot in too_short)} packs at {source_id} have under {min_life} days of "
                           "shelf life on arrival and cannot be transferred.", Severity.WARNING, rule_id="INV-005",
                           location=source_id, record_ids=tuple(lot.batch_id for lot in too_short)))
    eligible_packs = sum(lot.quantity for lot in eligible)
    maximum = max_transferable(src.reconciliation.lots, eligible, src.arrivals, src.demand, protection,
                               ss.safety_stock_packs, policy.as_of_date)
    calc = Calculation(
        name=f"max_transferable_from_{source_id}",
        formula="largest q <= eligible packs such that, after sending q now (FEFO), the source meets its own "
                "demand and ends every day 0..P at or above safety stock",
        inputs={"usable_packs": src.reconciliation.usable_packs, "eligible_packs": eligible_packs,
                "protection_days_P": protection, "safety_stock": ss.safety_stock_packs,
                "source_demand_by_day": src.demand, "source_arrivals": {a.source_id: a.day for a in src.arrivals}},
        result=maximum, unit="packs", rule_ids=("INV-003", "INV-005", "INV-009"),
        record_ids=(ss.policy_record_id, *[lot.batch_id for lot in eligible]))
    return Eligibility(Findings(tuple(found), (calc,), excluded), protection, ss.safety_stock_packs,
                       tuple(eligible), eligible_packs, maximum)


def simulate(src: PairAssessment, dest: PairAssessment, elig: Eligibility, quantity: int | None,
             route: RouteRecord | None, policy: Policy) -> Simulation:
    """Requested quantity vs the source maximum; destination projection with the transfer arriving."""
    source_id, found, calcs = src.store_id, [], []
    qty_ok = quantity_is_valid(quantity)
    source_after = source_reason = None
    if qty_ok and elig.provisional_max is not None:
        if quantity > elig.provisional_max:
            why = ""
            if elig.provisional_max == 0:
                baseline = check_source(src.reconciliation.lots, src.arrivals, src.demand, elig.protection_days,
                                        elig.safety_stock, policy.as_of_date)
                why = f" Even with no transfer, {baseline.reason}." if baseline.reason else ""
            found.append(issue("insufficient_surplus",
                               f"{source_id} can spare at most {elig.provisional_max} packs without breaking its own "
                               f"safety stock over {elig.protection_days} days; {quantity} requested.{why}",
                               rule_id="INV-003", location=source_id))
        if quantity > (elig.eligible_packs or 0):
            found.append(issue("insufficient_eligible_stock",
                               f"Only {elig.eligible_packs} packs at {source_id} are sellable, unreserved and fresh "
                               f"enough to transfer; {quantity} requested.", rule_id="INV-009", location=source_id))
        else:
            remaining_lots = remove_lots(src.reconciliation.lots, take_fefo(elig.eligible_lots, quantity))
            check = check_source(remaining_lots, src.arrivals, src.demand, elig.protection_days, elig.safety_stock,
                                 policy.as_of_date)
            source_after, source_reason = check.projection, check.reason

    a_day = arrival_day(route) if route else None
    dest_first = dest.projection.first_shortage_day if dest.projection else None
    dest_ok = dest.status != Status.BLOCKED
    prevents = remaining = dest_after = None
    if dest_ok and dest_first is None:
        found.append(issue("no_shortage_projected", f"Store {dest.store_id} has no projected shortage over "
                                                    f"{dest.horizon} days; a transfer is not needed.",
                           Severity.INFO, location=dest.store_id))
    if dest_ok and dest_first is not None and a_day is not None and a_day > dest_first:
        found.append(issue("late_arrival", f"Transfer arrives on day {a_day}, after the first shortage on day "
                                           f"{dest_first}.", rule_id="INV-004", location=dest.store_id))
    if dest_ok and qty_ok and elig.eligible_packs is not None and quantity <= elig.eligible_packs and a_day is not None:
        taken = take_fefo(elig.eligible_lots, quantity)
        incoming = [Arrival(day=a_day, quantity=t.quantity, expiry_date=t.expiry_date, source_id=t.batch_id)
                    for t in taken]
        dest_after = project(dest.reconciliation.lots, [*dest.arrivals, *incoming], dest.demand, dest.horizon,
                             policy.as_of_date)
        if dest_first is not None:
            remaining = dest_after.unmet_packs
            prevents = remaining == 0
            if not prevents:
                found.append(issue("partial_prevention",
                                   f"{quantity} packs reduce but do not prevent the shortage at {dest.store_id}: "
                                   f"{remaining} packs still unmet over {dest.horizon} days.",
                                   Severity.WARNING, rule_id="INV-004", location=dest.store_id))
        calcs.append(Calculation(
            name=f"destination_after_transfer_{source_id}_to_{dest.store_id}",
            formula="re-run the destination projection with the transferred lots arriving on arrival_day",
            inputs={"quantity": quantity, "arrival_day": a_day,
                    "transferred_lots": {t.batch_id: {"packs": t.quantity, "expiry": t.expiry_date.isoformat()}
                                         for t in taken}},
            result={"unmet_packs_after": dest_after.unmet_packs,
                    "baseline_unmet_packs": dest.projection.unmet_packs if dest.projection else None},
            unit="packs", rule_ids=("INV-004", "INV-005"), record_ids=tuple(t.batch_id for t in taken)))
    return Simulation(Findings(tuple(found), tuple(calcs)), qty_ok, dest_first, prevents, remaining, dest_after,
                      source_after, source_reason)


def decide(issues: tuple[Issue, ...]) -> Status:
    """Blocked on any blocking issue; a material ERP/WMS conflict (provisional) also blocks action (INV-008)."""
    status = status_from_issues(issues)
    return Status.BLOCKED if status == Status.PROVISIONAL else status


# ---------------------------------------------------------------------------- all checks for one candidate


def _route_calc(route: RouteRecord, considered: dict[str, dict]) -> Calculation:
    return Calculation(
        name=f"route_{route.route_id}",
        formula="valid routes only; run every transfer check per route; feasible first, then shortage-preventing, "
                "then cheapest, then fastest; arrival_day = max(1, transit_days)",
        inputs={"options": considered}, result=arrival_day(route), unit="day", rule_ids=("INV-009",),
        record_ids=tuple(considered))


def select_route(snap: Snapshot, policy: Policy, sku_id: str, source_id: str, dest: PairAssessment,
                 quantity: int | None) -> RouteChoice:
    """Pick the route for source -> destination. Used by BOTH validate_transfer and investigate_and_recommend,
    so a recommended transfer and its validation always use the same route.

    1. Exclude unusable routes: blank or negative transit/cost, and any route whose route_id is not unique
       (conflicting records - we never guess which row is right).
    2. Feasibility depends on the route (transit time changes the source's protection horizon and the shelf life
       left on arrival), so every usable route is run through all transfer checks before ranking:
       feasible first, then routes that prevent the shortage, then the cheapest, then the fastest, then route id.
    """
    options = [r for r in snap.routes if r.source_store_id == source_id and r.destination_store_id == dest.store_id]
    if not options:
        return RouteChoice(None, Findings((issue("no_route", f"No transfer route from {source_id} to "
                                                             f"{dest.store_id}.", rule_id="INV-009"),)),
                           f"No route from {source_id} to {dest.store_id}")

    # Table-wide count from the query (Q_ROUTES), so a route_id reused for another destination is caught too.
    loaded = Counter(r.route_id for r in snap.routes)
    rows_with_id = {r.route_id: max(r.id_count, loaded[r.route_id]) for r in options}
    duplicates = [(r, f"route_id used by {rows_with_id[r.route_id]} rows in transfer_routes") for r in options
                  if rows_with_id[r.route_id] > 1]
    bad_values = [(r, route_problem(r)) for r in options if rows_with_id[r.route_id] == 1 and route_problem(r)]
    excluded = duplicates + bad_values
    usable = [r for r in options if rows_with_id[r.route_id] == 1 and not route_problem(r)]
    why = ", ".join(f"{r.route_id} ({reason})" for r, reason in excluded)
    excluded_ids = tuple(dict.fromkeys(r.route_id for r, _ in excluded))
    if not usable:
        code = "duplicate_route_id" if duplicates else "invalid_route"
        return RouteChoice(None, Findings((issue(code, f"No usable route from {source_id} to {dest.store_id}: {why}.",
                                                 rule_id="INV-009", record_ids=excluded_ids),)),
                           f"No usable route: {why}")
    found = (issue("invalid_route_ignored", f"Ignored route(s) with conflicting or invalid data: {why}.",
                   Severity.WARNING, rule_id="INV-009", record_ids=excluded_ids),) if excluded else ()

    if len(usable) == 1:  # nothing to rank: the checks run once, in their own steps
        only = usable[0]
        considered = {only.route_id: {"transit_days": only.transit_days, "cost_usd": float(only.cost_usd)}}
        return RouteChoice(only, Findings(found, (_route_calc(only, considered),)),
                           f"Route {only.route_id}: {only.transit_days} day(s), ${float(only.cost_usd):,.2f}")

    # Evaluations are kept by position (route ids are unique here, but nothing depends on that).
    evaluated = [(r, evaluate_transfer(snap, policy, sku_id, source_id, dest, quantity, RouteChoice(r, Findings(), "")))
                 for r in usable]

    def blocking(e: TransferEvaluation) -> list[str]:
        return [i.code for i in e.issues if i.severity in (Severity.BLOCKING, Severity.PROVISIONAL)]

    chosen, _ = min(evaluated, key=lambda re: (re[1].status != Status.VALID, re[1].prevents_shortage is False,
                                                re[0].cost_usd, arrival_day(re[0]), re[0].route_id))
    considered = {r.route_id: {"transit_days": r.transit_days, "cost_usd": float(r.cost_usd), "status": e.status.value,
                               "blocking": blocking(e)} for r, e in evaluated}
    others = [f"{r.route_id} {'feasible' if not blocking(e) else 'blocked: ' + ', '.join(blocking(e))}"
              for r, e in evaluated if r is not chosen]
    note = (f"Route {chosen.route_id}: {chosen.transit_days} day(s), ${float(chosen.cost_usd):,.2f} (chosen from "
            f"{len(usable)} usable routes: feasible first, then cheapest; also checked {'; '.join(others)})")
    return RouteChoice(chosen, Findings(found, (_route_calc(chosen, considered),)), note)


def evaluate_transfer(snap: Snapshot, policy: Policy, sku_id: str, source_id: str, dest: PairAssessment,
                      quantity: int | None, choice: RouteChoice) -> TransferEvaluation:
    route = choice.route
    src = assess_pair(snap, source_id, sku_id, protection_days(route, policy), policy)
    loc = location_quality(src, dest, include_destination=False)
    fc = forecast_quality(src, dest, include_destination=False)
    rt = choice.findings
    elig = eligible_stock(src, route, snap.safety.get((source_id, sku_id), []), (*loc.issues, *fc.issues, *rt.issues),
                          policy)
    sim = simulate(src, dest, elig, quantity, route, policy)
    parts = (loc, fc, rt, elig.findings, sim.findings)
    issues = tuple(i for p in parts for i in p.issues)
    return TransferEvaluation(
        status=decide(issues), issues=issues, eligibility=elig, simulation=sim,
        calculations=tuple(c for p in parts for c in p.calculations),
        excluded=tuple(e for p in parts for e in p.excluded), missing=src.missing)
