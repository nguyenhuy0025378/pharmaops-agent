"""Procedure 3 - validate_transfer: "Can we move N packs of X from store S to store D?"

procedures.yaml steps, in order (one method each; the checks themselves are in transfer_checks.py):

    resolve_entities                  valid IDs, horizon, quantity; source != destination
    reconcile_both_locations          load data; reconcile source and destination      INV-001, INV-002, INV-008
    validate_forecasts                forecasts and confirmed POs at both stores        INV-006, INV-007
    validate_route                    the route: feasible first, then cheapest (select_route)  INV-009
    calculate_eligible_stock          shelf life on arrival; the most the source can spare   INV-003, INV-005
    simulate_source_and_destination   requested qty vs maximum; destination before/after     INV-003, INV-004
    enforce_policies                  final decision; never executes, valid = needs approval INV-008, INV-010
"""

from __future__ import annotations

from typing import Any

from pharmaops.models import Calculation, Severity, Status, TransferValidation
from pharmaops.procedures import transfer_checks as checks
from pharmaops.procedures.base import Procedure, codes, issue, step
from pharmaops.procedures.pair_assessment import assess_pair, stock_line


class ValidateTransfer(Procedure):
    name = "validate_transfer"

    def run(self, sku_id: str, source_store_id: str, destination_store_id: str, quantity: Any,
            horizon_days: int | None = None) -> TransferValidation:
        self.sku_id, self.source_id, self.dest_id, self.quantity = sku_id, source_store_id, destination_store_id, quantity
        self.horizon = self.horizon_or_default(horizon_days)

        if not self.resolve_entities():
            return self._result(Status.BLOCKED)
        self.reconcile_both_locations()
        self.validate_forecasts()
        self.validate_route()
        self.calculate_eligible_stock()
        self.simulate_source_and_destination()
        return self._result(self.enforce_policies())

    # ------------------------------------------------------------------ steps

    @step("resolve_entities")
    def resolve_entities(self) -> bool:
        self.ev.query(*self.catalog.traces)
        self.early = (self.check_horizon(self.horizon)
                      + self.check_entities([self.sku_id], [self.source_id, self.dest_id]))
        if self.source_id == self.dest_id:
            self.early.append(issue("same_location", "Source and destination are the same store."))
        self.quantity_issue = [] if checks.quantity_is_valid(self.quantity) else [issue(
            "invalid_quantity", f"Quantity must be a whole number of packs between 1 and "
                                f"{checks.MAX_TRANSFER_QUANTITY:,}; got {self.quantity!r}.")]
        problems = self.early + self.quantity_issue
        self.ev.absorb(problems)
        self.ev.note(f"{self.catalog.name(self.sku_id) or self.sku_id}: {self.source_id} → {self.dest_id}, "
                     f"{self.quantity!r} packs" + (" - " + ", ".join(i.code for i in problems) if problems else ""))
        self.issues = list(problems)
        return not self.early  # an invalid quantity alone still lets us compute the source maximum

    @step("reconcile_both_locations")
    def reconcile_both_locations(self) -> None:
        # Forecasts for 14 days cover the longest source protection horizon a route could need.
        self.snap = self.load([self.source_id, self.dest_id], [self.sku_id],
                              max(self.horizon, self.policy.planning.source_protection_days, 14), routes_to=self.dest_id)
        self.dest = assess_pair(self.snap, self.dest_id, self.sku_id, self.horizon, self.policy)
        # Source checked over the standard protection horizon; validate_route extends it if the route is longer.
        self.src = assess_pair(self.snap, self.source_id, self.sku_id, checks.protection_days(None, self.policy),
                               self.policy)
        self._record(checks.location_quality(self.src, self.dest, include_destination=True))
        self.ev.note(f"Source {self.source_id}: {stock_line(self.src.reconciliation)}; destination {self.dest_id}: "
                     f"{stock_line(self.dest.reconciliation)}")

    @step("validate_forecasts")
    def validate_forecasts(self) -> None:
        self._record(checks.forecast_quality(self.src, self.dest, include_destination=True))
        self.ev.absorb(missing=(*self.src.missing, *self.dest.missing))
        state = {pa.store_id: "complete" if not codes(pa.forecast.issues, Severity.BLOCKING) else "INCOMPLETE"
                 for pa in (self.src, self.dest)}
        first = self.dest.projection.first_shortage_day if self.dest.projection else None
        self.ev.note(f"Source forecast ({self.src.horizon} days) {state[self.source_id]}; destination forecast "
                     f"({self.dest.horizon} days) {state[self.dest_id]}"
                     + (f"; destination first shortage day {first}" if first else ""))

    @step("validate_route")
    def validate_route(self) -> None:
        choice = checks.select_route(self.snap, self.policy, self.sku_id, self.source_id, self.dest,
                                     None if self.quantity_issue else self.quantity)
        self.route = choice.route
        self._record(choice.findings)
        protection = checks.protection_days(self.route, self.policy)
        if protection != self.src.horizon:  # route longer than the standard horizon: the source must stay safe longer
            self.src = assess_pair(self.snap, self.source_id, self.sku_id, protection, self.policy)
            known = set(self.issues)
            self._record(checks.Findings(tuple(i for i in checks.forecast_quality(self.src, self.dest, False).issues
                                               if i not in known)))
        self.ev.note(choice.note + (f"; source protection extended to {protection} days"
                                    if protection != self.policy.planning.source_protection_days else ""))

    @step("calculate_eligible_stock")
    def calculate_eligible_stock(self) -> None:
        safety_rows = self.snap.safety.get((self.source_id, self.sku_id), [])
        self.elig = checks.eligible_stock(self.src, self.route, safety_rows, tuple(self.issues), self.policy)
        self._record(self.elig.findings)
        e = self.elig
        self.ev.note(f"{self.source_id} can spare at most {e.provisional_max} of {e.eligible_packs} eligible packs "
                     f"(stays at or above safety stock {e.safety_stock} for {e.protection_days} days)"
                     if e.provisional_max is not None else "No maximum computed - source inputs missing or invalid")

    @step("simulate_source_and_destination")
    def simulate_source_and_destination(self) -> None:
        quantity = None if self.quantity_issue else self.quantity
        self.sim = checks.simulate(self.src, self.dest, self.elig, quantity, self.route, self.policy)
        self._record(self.sim.findings)
        s, maximum, parts = self.sim, self.elig.provisional_max, []
        if s.quantity_ok and maximum is not None:
            parts.append(f"requested {self.quantity} {'≤' if self.quantity <= maximum else '>'} max {maximum}")
        if self.route is not None:
            parts.append(f"arrives day {checks.arrival_day(self.route)}"
                         + (f" vs first shortage day {s.destination_first_shortage_day}"
                            if s.destination_first_shortage_day else ""))
        if s.prevents_shortage is True:
            parts.append("shortage fully prevented")
        elif s.prevents_shortage is False:
            parts.append(f"{s.remaining_unmet} packs still unmet")
        elif s.destination_first_shortage_day is None and self.dest.status != Status.BLOCKED:
            parts.append("destination has no shortage")
        self.ev.note("; ".join(parts) or "not simulated")

    @step("enforce_policies")
    def enforce_policies(self) -> Status:
        checked = tuple(i for i in self.issues if i not in self.quantity_issue)
        self.check_status = checks.decide(checked)
        status = Status.BLOCKED if self.quantity_issue else self.check_status
        blocking = codes(self.issues, Severity.BLOCKING, Severity.PROVISIONAL)
        self.ev.absorb(calculations=[Calculation(
            name="transfer_decision", formula="blocked if any blocking issue, or a material ERP/WMS conflict (INV-008)",
            inputs={"blocking": blocking}, result=status.value, unit="status", rule_ids=("INV-008",))])
        self.ev.rule("INV-010")  # read-only: a valid transfer is a draft for planner approval, never executed
        self.ev.decide(status)
        self.ev.note(f"{status.value.upper()}: " + (", ".join(blocking) if blocking
                                                     else "passes all modelled rules - needs planner approval"))
        self.ev.row(f"source {self.source_id}/{self.sku_id}", self.check_status.value,
                    [i.code for i in checked if i.location == self.source_id],
                    provisional_max=self.elig.provisional_max, eligible=self.elig.eligible_packs,
                    requested=self.quantity, source_check=self.sim.source_reason)
        self.log_pair_row(self.dest, label=f"destination {self.dest_id}/{self.sku_id}",
                          arrival_day=checks.arrival_day(self.route) if self.route else None,
                          prevents_shortage=self.sim.prevents_shortage, remaining_unmet=self.sim.remaining_unmet)
        return status

    # ------------------------------------------------------------------ helpers

    def _record(self, found: checks.Findings) -> None:
        """Log one check's findings to the current step and keep its issues for the final decision."""
        self.ev.absorb(found.issues, found.calculations, found.excluded)
        self.issues.extend(found.issues)

    def _result(self, status: Status) -> TransferValidation:
        base = dict(sku_id=self.sku_id, source_store_id=self.source_id, destination_store_id=self.dest_id,
                    quantity=self.quantity if isinstance(self.quantity, int) and not isinstance(self.quantity, bool) else 0,
                    product_name=self.catalog.name(self.sku_id))
        if self.early:
            return TransferValidation(status=status, issues=tuple(self.issues), **base, evidence=self.ev.build(),
                                      summary=tuple(f"BLOCKED - {i.message}" for i in self.issues))
        e, s = self.elig, self.sim
        return TransferValidation(
            status=status, **base, provisional_transferable_packs=e.provisional_max, eligible_packs=e.eligible_packs,
            arrival_day=checks.arrival_day(self.route) if self.route else None,
            destination_first_shortage_day=s.destination_first_shortage_day, prevents_shortage=s.prevents_shortage,
            remaining_unmet_packs=s.remaining_unmet, requires_approval=status == Status.VALID,
            source_projections=s.source_after.days if s.source_after else (),
            destination_projections=s.destination_after.days if s.destination_after else (),
            issues=tuple(self.issues), summary=self._summary(status), evidence=self.ev.build())

    def _summary(self, status: Status) -> tuple[str, ...]:
        e, s = self.elig, self.sim
        name = self.catalog.name(self.sku_id) or self.sku_id
        lines = [f"Transfer {self.quantity} packs of {name} from Store {self.source_id} to Store {self.dest_id}: "
                 f"{status.value.upper()}."]
        if e.provisional_max is not None:
            lines.append(f"Store {self.source_id} can spare at most {e.provisional_max} packs (provisional maximum); "
                         f"{e.eligible_packs} packs are eligible to ship.")
        else:
            lines.append("No transferable maximum computed - source inputs are missing or invalid.")
        if s.source_reason and status == Status.BLOCKED:
            lines.append(f"With {self.quantity} packs removed, the source fails: {s.source_reason}.")
        if self.route is not None:
            lines.append(f"It would arrive on day {checks.arrival_day(self.route)}; destination first shortage day: "
                         f"{s.destination_first_shortage_day or 'none projected'}.")
        if s.prevents_shortage is True:
            lines.append("The destination shortage would be fully prevented.")
        elif s.prevents_shortage is False:
            lines.append(f"The shortage would only be reduced: {s.remaining_unmet} packs still unmet.")
        lines += [f"Blocking: {i.message}" for i in self.issues if i.severity in (Severity.BLOCKING, Severity.PROVISIONAL)]
        if status == Status.VALID:
            lines.append("Valid against the modelled constraints. Not executed - a planner must approve it.")
        return tuple(lines)
