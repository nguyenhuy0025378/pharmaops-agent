"""Procedure 2 - investigate_and_recommend: "Why is X at store D at risk, and what can prevent it?"

procedures.yaml steps, in order (one method each):

    assess_destination         reconcile + forecast + projection at the store at risk
    identify_supply_gap        unmet packs from the first shortage until the next confirmed arrival   INV-007
    calculate_buffer           target = gap + demand of the next buffer day(s); conflicting forecast -> blocked
    enumerate_sources          every other store with a route; one route per store (select_route, as validation)
    validate_candidates        run all transfer checks for each candidate (transfer_checks.py)        INV-003..INV-009
    rank_feasible_candidates   feasible = valid and prevents the shortage; cheapest route first       INV-010
"""

from __future__ import annotations

from datetime import timedelta

from pharmaops.models import Calculation, Issue, Recommendation, RouteRecord, Severity, SourceCandidate, Status
from pharmaops.procedures.base import Procedure, issue, step
from pharmaops.procedures.pair_assessment import assess_pair, stock_line
from pharmaops.procedures.transfer_checks import (
    RouteChoice,
    TransferEvaluation,
    arrival_day,
    evaluate_transfer,
    select_route,
)


class InvestigateAndRecommend(Procedure):
    name = "investigate_and_recommend"

    def run(self, sku_id: str, store_id: str, horizon_days: int | None = None) -> Recommendation:
        self.sku_id, self.store_id = sku_id, store_id
        self.horizon = self.horizon_or_default(horizon_days)
        self.label = self.catalog.label(store_id, sku_id)

        if problems := self._check_inputs():
            return self._result(Status.BLOCKED, issues=tuple(problems),
                                summary=tuple(f"BLOCKED - {i.message}" for i in problems))
        self.assess_destination()
        if (early := self._stop_early()) is not None:
            return early
        self.identify_supply_gap()
        if not self.calculate_buffer():
            return self._result(Status.BLOCKED, issues=(*self.dest.issues, *self.buffer_issue),
                                first_shortage_day=self.first, shortage_packs=self.shortage,
                                protected_until_day=self.protected_until,
                                summary=(f"{self.label}: BLOCKED - " + "; ".join(i.message for i in self.buffer_issue),))
        self.enumerate_sources()
        self.validate_candidates()
        return self.rank_feasible_candidates()

    # ------------------------------------------------------------------ steps

    @step("assess_destination")
    def assess_destination(self) -> None:
        buffer_days = self.policy.planning.destination_buffer_days
        self.snap = self.load(None, [self.sku_id],
                              max(self.horizon + buffer_days, self.policy.planning.source_protection_days, 14),
                              routes_to=self.store_id)
        self.dest = assess_pair(self.snap, self.store_id, self.sku_id, self.horizon, self.policy)
        self.ev.absorb(self.dest.issues, self.dest.calculations, self.dest.excluded, self.dest.missing)
        self.log_pair_row(self.dest, label=f"destination {self.store_id}/{self.sku_id}")
        proj = self.dest.projection
        self.ev.note(f"Store {self.store_id}: {stock_line(self.dest.reconciliation)}"
                     + (f"; first shortage day {proj.first_shortage_day}, {proj.unmet_packs} packs unmet over "
                        f"{self.horizon} days" if proj and proj.first_shortage_day else "; no shortage" if proj else ""))

    @step("identify_supply_gap")
    def identify_supply_gap(self) -> None:
        proj = self.dest.projection
        self.first = proj.first_shortage_day
        self.next_arrival = min((a.day for a in self.dest.arrivals if a.day > self.first), default=None)
        self.protected_until = self.next_arrival - 1 if self.next_arrival else self.horizon
        self.shortage = proj.unmet_through(self.protected_until)
        self.ev.absorb(calculations=[Calculation(
            name="supply_gap", formula="sum(unmet) from first shortage day until the day before the next confirmed "
                                       "arrival (or the horizon end if none)",
            inputs={"first_shortage_day": self.first, "next_confirmed_arrival_day": self.next_arrival,
                    "unmet_by_day": {d.day: d.unmet for d in proj.days if d.unmet}},
            result=self.shortage, unit="packs", rule_ids=("INV-007",),
            record_ids=tuple(a.source_id for a in self.dest.arrivals))])
        self.ev.note(f"{self.shortage} packs short from day {self.first} until "
                     + (f"confirmed PO arrives day {self.next_arrival}" if self.next_arrival
                        else f"horizon end (day {self.horizon})"))

    @step("calculate_buffer")
    def calculate_buffer(self) -> bool:
        buffer_days = self.policy.planning.destination_buffer_days
        self.buffer, self.buffer_issue, records = self._buffer_demand(buffer_days)
        if any(i.severity == Severity.BLOCKING for i in self.buffer_issue):
            self.ev.absorb(issues=self.buffer_issue)
            self.ev.note("Buffer forecast is conflicting or invalid - no target computed: "
                         + ", ".join(i.code for i in self.buffer_issue))
            return False
        self.target = self.shortage + self.buffer
        self.ev.absorb(issues=self.buffer_issue, calculations=[Calculation(
            name="requested_quantity", formula="shortage + forecast demand of the next destination_buffer_days after "
                                               "the gap",
            inputs={"shortage_packs": self.shortage, "buffer_packs": self.buffer, "buffer_days": buffer_days,
                    "buffer_day_numbers": list(range(self.protected_until + 1, self.protected_until + 1 + buffer_days))},
            result=self.target, unit="packs", record_ids=records)])
        self.ev.note(f"Target = {self.shortage} shortage + {self.buffer} buffer = {self.target} packs")
        return True

    @step("enumerate_sources")
    def enumerate_sources(self) -> None:
        sources = sorted({r.source_store_id for r in self.snap.routes if r.source_store_id != self.store_id})
        # Same route choice as validate_transfer, so a recommendation always validates on the same route.
        self.choices: dict[str, RouteChoice] = {
            s: select_route(self.snap, self.policy, self.sku_id, s, self.dest, self.target) for s in sources}
        for choice in self.choices.values():
            self.ev.absorb(choice.findings.issues, choice.findings.calculations)
        self.ev.note(f"{len(sources)} store(s) with a route to {self.store_id}: " + ", ".join(
            f"{s} ({c.route.route_id}, ${float(c.route.cost_usd):g}, {c.route.transit_days}d)" if c.route
            else f"{s} (no usable route)" for s, c in self.choices.items()))

    @step("validate_candidates")
    def validate_candidates(self) -> None:
        self.candidates: list[tuple[SourceCandidate, TransferEvaluation, RouteRecord | None]] = []
        for source, choice in self.choices.items():
            result = evaluate_transfer(self.snap, self.policy, self.sku_id, source, self.dest, self.target, choice)
            # the route findings were already logged in enumerate_sources; log the rest here
            self.ev.absorb([i for i in result.issues if i not in choice.findings.issues],
                           [c for c in result.calculations if c not in choice.findings.calculations],
                           result.excluded, result.missing)
            candidate = self._candidate(source, choice.route, result)
            self.candidates.append((candidate, result, choice.route))
            self.ev.row(f"source {source}/{self.sku_id}", result.status.value, candidate.issue_codes,
                        requested=self.target, provisional_max=result.provisional_max, feasible=candidate.feasible,
                        prevents_shortage=result.prevents_shortage, route_id=candidate.route_id,
                        route_cost_usd=candidate.route_cost_usd)
        feasible = [c for c, _r, _rt in self.candidates if c.feasible]
        self.ev.decide(Status.VALID if feasible else Status.BLOCKED)  # one feasible source is enough
        self.ev.note(f"{len(feasible)} of {len(self.candidates)} feasible: " + ", ".join(
            f"{c.source_store_id} max {c.provisional_transferable_packs} {'✓' if c.feasible else '✗'}"
            for c, _r, _rt in self.candidates))

    @step("rank_feasible_candidates")
    def rank_feasible_candidates(self) -> Recommendation:
        feasible = sorted((c for c in self.candidates if c[0].feasible),
                          key=lambda c: (c[0].route_cost_usd, c[0].source_store_id))
        ordered = tuple(c[0] for c in feasible) + tuple(c[0] for c in self.candidates if not c[0].feasible)
        self.ev.rule("INV-010")  # read-only: the recommendation is a draft that needs planner approval
        self.ev.decide(Status.VALID if feasible else Status.BLOCKED)
        gap_line = (f"{self.label}: first shortage day {self.first}; {self.shortage} packs short until "
                    + (f"confirmed arrival on day {self.next_arrival}" if self.next_arrival
                       else f"the horizon end (day {self.horizon})")
                    + f". Target = {self.shortage} + {self.buffer} buffer = {self.target} packs.")
        gap = dict(first_shortage_day=self.first, shortage_packs=self.shortage, protected_until_day=self.protected_until,
                   buffer_packs=self.buffer, alternatives=ordered)
        if not feasible:
            msg = (f"No single store can send {self.target} packs without breaking its own safety stock or other "
                   "rules. Needs planner review (e.g. DC replenishment or an expedited order - not modelled here).")
            self.ev.note(f"No single store can send {self.target} packs - planner review")
            return self._result(Status.BLOCKED, **gap, summary=(gap_line, msg, *[f"  {c.source_store_id}: {c.reason}"
                                                                                for c in ordered]),
                                issues=(*self.dest.issues, *self.buffer_issue,
                                        issue("no_feasible_source", msg, rule_id="INV-003", location=self.store_id)))
        best, best_result, best_route = feasible[0]
        self.ev.note(f"Recommend {self.target} packs from {best.source_store_id} (cheapest feasible route, "
                     f"${best.route_cost_usd:g}) - needs planner approval")
        lines = [gap_line,
                 f"Recommend transferring {self.target} packs from Store {best.source_store_id} (route "
                 f"{best_route.route_id}, ${best.route_cost_usd:,.2f}, arrives day {arrival_day(best_route)}); it can "
                 f"spare up to {best.provisional_transferable_packs} packs and the shortage is fully prevented.",
                 "Draft only - requires planner approval; nothing has been executed."]
        lines += [f"  Alternative {c.source_store_id}: {c.reason}" for c in ordered if c is not best]
        after = best_result.destination_projection
        return self._result(Status.VALID, **gap, issues=(*self.dest.issues, *self.buffer_issue),
                            recommended_source=best.source_store_id, recommended_quantity=self.target,
                            requires_approval=True, projections_after_transfer=after.days if after else (),
                            summary=tuple(lines))

    # ------------------------------------------------------------------ helpers

    def _check_inputs(self) -> list[Issue]:
        """Not a YAML step: reject bad IDs or horizon before any data is read."""
        self.ev.query(*self.catalog.traces)
        problems = self.check_horizon(self.horizon) + self.check_entities([self.sku_id], [self.store_id])
        self.ev.absorb(problems)
        return problems

    def _stop_early(self) -> Recommendation | None:
        """After assess_destination: nothing to recommend if the data is blocked, provisional or there is no gap."""
        dest, proj = self.dest, self.dest.projection
        if dest.status == Status.BLOCKED:
            return self._result(Status.BLOCKED, issues=dest.issues, summary=(f"{self.label}: BLOCKED - " + "; ".join(
                i.message for i in dest.issues if i.severity == Severity.BLOCKING),))
        if dest.status == Status.PROVISIONAL:
            msg = (f"{self.label}: PROVISIONAL numbers only ({proj.unmet_packs} packs unmet over {self.horizon} days "
                   "using WMS). No recommendation while ERP and WMS disagree - reconcile the count first.")
            return self._result(Status.BLOCKED, issues=dest.issues, first_shortage_day=proj.first_shortage_day,
                                shortage_packs=proj.unmet_packs, summary=(msg,))
        if proj.first_shortage_day is None:
            return self._result(Status.VALID, issues=dest.issues, recommended_quantity=0, shortage_packs=0,
                                summary=(f"{self.label}: no shortage projected over {self.horizon} days (usable "
                                         f"{dest.reconciliation.usable_packs} packs). No transfer needed.",))
        return None

    def _candidate(self, source: str, route: RouteRecord | None, result: TransferEvaluation) -> SourceCandidate:
        feasible = result.status == Status.VALID and result.prevents_shortage is True
        found = {i.code for i in result.issues}
        reasons = [i.message for i in result.issues if i.severity in (Severity.BLOCKING, Severity.PROVISIONAL)
                   # the surplus message already explains the binding limit; skip the weaker eligible-stock one
                   and not (i.code == "insufficient_eligible_stock" and "insufficient_surplus" in found)]
        if not feasible and not reasons and result.prevents_shortage is False:
            reasons = [f"would leave {result.remaining_unmet} packs unmet"]
        return SourceCandidate(
            source_store_id=source, route_id=route.route_id if route else None,
            route_cost_usd=float(route.cost_usd) if route else None,
            transit_days=route.transit_days if route else None, status=result.status, provisional_transferable_packs=result.provisional_max,
            prevents_shortage=result.prevents_shortage, feasible=feasible,
            issue_codes=tuple(dict.fromkeys(i.code for i in result.issues)),
            reason="feasible" if feasible else "; ".join(reasons) or "not feasible")

    def _buffer_demand(self, buffer_days: int) -> tuple[int, tuple[Issue, ...], tuple[str, ...]]:
        """Demand of the ``buffer_days`` days after the gap, validated like any forecast (INV-006).

        Missing beyond the data -> estimate from the last protected day (warning, per spec).
        Duplicate or blank/negative rows -> blocking issue: conflicting data never silently changes the target.
        """
        by_date: dict = {}
        for f in self.snap.forecasts.get((self.store_id, self.sku_id), []):
            by_date.setdefault(f.forecast_date, []).append(f)
        total, records = 0, []
        for day in range(self.protected_until + 1, self.protected_until + 1 + buffer_days):
            rows = by_date.get(self.policy.as_of_date + timedelta(days=day), [])
            if len(rows) > 1:
                return 0, (issue("duplicate_forecast", f"{len(rows)} forecasts for buffer day {day}; refusing to "
                                                       "pick one.", location=self.store_id,
                                 record_ids=tuple(r.record_id for r in rows)),), ()
            if rows and (rows[0].demand_packs is None or rows[0].demand_packs < 0):
                return 0, (issue("invalid_forecast", f"Forecast {rows[0].record_id} for buffer day {day} has "
                                                     f"demand {rows[0].demand_packs}.", rule_id="INV-006",
                                 location=self.store_id, record_ids=(rows[0].record_id,)),), ()
            if not rows:
                last = self.dest.demand.get(self.protected_until, 0)
                return last * buffer_days, (issue(
                    "buffer_estimated", f"No forecast after day {self.protected_until}; buffer uses day "
                                        f"{self.protected_until} demand ({last} packs/day) instead.",
                    Severity.WARNING, location=self.store_id),), ()
            total += rows[0].demand_packs
            records.append(rows[0].record_id)
        return total, (), tuple(records)

    def _result(self, status: Status, **fields) -> Recommendation:
        proj = getattr(self, "dest", None) and self.dest.projection
        return Recommendation(status=status, store_id=self.store_id, sku_id=self.sku_id,
                              product_name=self.catalog.name(self.sku_id),
                              horizon_days=self.horizon if isinstance(self.horizon, int) else 0,
                              projections=proj.days if proj else (), evidence=self.ev.build(), **fields)
