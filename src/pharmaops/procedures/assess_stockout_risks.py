"""Procedure 1 - assess_stockout_risks: "Which products are at risk / when will X run out?"

procedures.yaml steps, in order (one method each):

    resolve_entities             valid horizon and IDs; scope = one pair, one store, one product or everything
    reconcile_inventory          per pair: ERP vs WMS vs batches -> usable stock          INV-001, INV-002, INV-008
    validate_forecast            per pair: a forecast for every day, never assume zero     INV-006
    project_daily_inventory      per pair: confirmed POs + day-by-day projection           INV-007
    rank_by_unmet_demand_value   rank valid shortages by unmet x price; set aside the rest
"""

from __future__ import annotations

from datetime import timedelta

from pharmaops.domain.inputs import ForecastCheck
from pharmaops.domain.reconcile import Reconciliation
from pharmaops.models import NetworkRisk, PairRisk, Severity, Status
from pharmaops.procedures.base import Procedure, codes, step
from pharmaops.procedures.pair_assessment import (
    PairAssessment,
    check_pair_forecast,
    project_pair,
    reconcile_pair,
    stock_line,
)
from pharmaops.procedures.snapshot import Snapshot


class AssessStockoutRisks(Procedure):
    name = "assess_stockout_risks"

    def run(self, horizon_days: int | None = None, store_id: str | None = None,
            sku_id: str | None = None) -> PairRisk | NetworkRisk:
        self.horizon = self.horizon_or_default(horizon_days)
        self.store_id, self.sku_id = store_id, sku_id
        self.single = bool(store_id and sku_id)

        if not self.resolve_entities():
            return self._blocked()
        self.reconcile_inventory()
        self.validate_forecast()
        self.project_daily_inventory()
        return self.rank_by_unmet_demand_value()

    # ------------------------------------------------------------------ steps

    @step("resolve_entities")
    def resolve_entities(self) -> bool:
        self.ev.query(*self.catalog.traces)
        self.problems = self.check_horizon(self.horizon) + self.check_entities([self.sku_id], [self.store_id])
        self.ev.absorb(self.problems)
        scope = (f"{f'store {self.store_id}' if self.store_id else 'all stores'} × "
                 f"{self.catalog.name(self.sku_id) if self.sku_id else 'all products'}")
        self.ev.note(f"Horizon {self.horizon} days; scope {scope}" if not self.problems
                     else "Rejected: " + ", ".join(i.code for i in self.problems))
        return not self.problems

    @step("reconcile_inventory")
    def reconcile_inventory(self) -> None:
        self.pairs = [(s, k) for s in ([self.store_id] if self.store_id else sorted(self.catalog.stores))
                      for k in ([self.sku_id] if self.sku_id else sorted(self.catalog.products))]
        self.snap: Snapshot = self.load([self.store_id] if self.store_id else None,
                                        [self.sku_id] if self.sku_id else None, self.horizon)
        self.recs: dict[tuple[str, str], Reconciliation] = {}
        for s, k in self.pairs:
            rec = reconcile_pair(self.snap, s, k, self.policy)
            self.recs[(s, k)] = rec
            self.ev.absorb(rec.issues, rec.calculations, rec.excluded)
        if self.single:
            self.ev.note(f"Store {self.store_id}: {stock_line(self.recs[self.pairs[0]])}")
        else:
            st = [r.status for r in self.recs.values()]
            self.ev.note(f"{len(st)} pairs: {st.count(Status.VALID)} clean, {st.count(Status.PROVISIONAL)} ERP/WMS "
                         f"conflict (provisional), {st.count(Status.BLOCKED)} blocked")

    @step("validate_forecast")
    def validate_forecast(self) -> None:
        self.forecasts: dict[tuple[str, str], ForecastCheck] = {}
        for s, k in self.pairs:
            fc = check_pair_forecast(self.snap, s, k, self.horizon, self.policy)
            self.forecasts[(s, k)] = fc
            self.ev.absorb(fc.issues, missing=fc.missing)
        incomplete = [f"{s}/{k}" for (s, k), fc in self.forecasts.items() if codes(fc.issues, Severity.BLOCKING)]
        if self.single:
            fc = self.forecasts[self.pairs[0]]
            self.ev.note("Forecast complete" if not incomplete
                         else "Forecast incomplete - " + ", ".join(i.message for i in fc.issues))
        else:
            self.ev.note(f"Forecast complete for {len(self.pairs) - len(incomplete)}/{len(self.pairs)} pairs over "
                         f"{self.horizon} days" + (f"; incomplete: {', '.join(incomplete)}" if incomplete else ""))

    @step("project_daily_inventory")
    def project_daily_inventory(self) -> None:
        self.assessments: list[PairAssessment] = []
        for s, k in self.pairs:
            pa = project_pair(self.snap, s, k, self.horizon, self.policy, self.recs[(s, k)], self.forecasts[(s, k)])
            self.assessments.append(pa)
            self.ev.absorb(pa.arrival_check.issues, pa.projection_calcs, pa.arrival_check.excluded)
        self.rows = [self._pair_risk(pa) for pa in self.assessments]
        if self.single:
            proj = self.assessments[0].projection
            if proj is None:
                self.ev.note("Not projected - an earlier step blocked")
                self.ev.decide("skipped")
            else:
                self.ev.note(f"First shortage day {proj.first_shortage_day}, {proj.unmet_packs} packs unmet"
                             if proj.first_shortage_day else f"No shortage over {self.horizon} days")
        else:
            short = sum(1 for r in self.rows if (r.unmet_packs or 0) > 0)
            self.ev.note(f"{short} pair(s) run short within {self.horizon} days")

    @step("rank_by_unmet_demand_value")
    def rank_by_unmet_demand_value(self) -> PairRisk | NetworkRisk:
        for pa, r in zip(self.assessments, self.rows, strict=True):
            self.log_pair_row(pa, exposure_usd=r.gross_sales_exposure_usd)

        if self.single:
            r = self.rows[0]
            if r.gross_sales_exposure_usd is not None:
                self.ev.note(f"Gross sales exposure ${r.gross_sales_exposure_usd:,.2f}; status {r.status.value}")
            else:
                self.ev.note(f"Status {r.status.value}")
                self.ev.decide(r.status)
            return r.model_copy(update={"evidence": self.ev.build()})

        ranked = sorted((r for r in self.rows if r.status == Status.VALID and (r.unmet_packs or 0) > 0),
                        key=lambda r: (-(r.gross_sales_exposure_usd or 0), r.first_shortage_day or 99, r.sku_id,
                                       r.store_id))
        exceptions = sorted((r for r in self.rows if r.status != Status.VALID),
                            key=lambda r: (r.status != Status.BLOCKED, r.store_id, r.sku_id))
        clean = sum(1 for r in self.rows if r.status == Status.VALID and not r.unmet_packs)
        self.ev.note(f"{len(ranked)} shortage(s) ranked by gross sales exposure; {len(exceptions)} pair(s) set aside "
                     "as not fully assessable")
        summary = [f"Checked {len(self.rows)} store/product pairs over {self.horizon} days "
                   f"(as of {self.policy.as_of.isoformat()})."]
        if ranked:
            summary.append(f"{len(ranked)} pair(s) projected to run short, ranked by gross sales exposure:")
            summary += [f"  {i}. {r.summary[0]}" for i, r in enumerate(ranked, 1)]
        else:
            summary.append("No valid pair is projected to run short.")
        if exceptions:
            summary.append(f"{len(exceptions)} pair(s) could not be fully assessed (not treated as safe):")
            summary += [f"  - {r.summary[0]}" for r in exceptions]
        summary.append(f"{clean} pair(s) have no projected shortage.")
        return NetworkRisk(
            status=Status.VALID, horizon_days=self.horizon, store_filter=self.store_id, sku_filter=self.sku_id,
            ranked_risks=tuple(ranked), quality_exceptions=tuple(exceptions), pairs_checked=len(self.rows),
            pairs_without_shortage=clean, summary=tuple(summary), evidence=self.ev.build())

    # ------------------------------------------------------------------ result building

    def _blocked(self) -> PairRisk | NetworkRisk:
        horizon = self.horizon if isinstance(self.horizon, int) else 0
        summary = tuple(f"BLOCKED - {i.message}" for i in self.problems)
        if self.single:
            return PairRisk(status=Status.BLOCKED, store_id=self.store_id, sku_id=self.sku_id, horizon_days=horizon,
                            issues=tuple(self.problems), summary=summary, evidence=self.ev.build())
        return NetworkRisk(status=Status.BLOCKED, horizon_days=horizon, store_filter=self.store_id,
                           sku_filter=self.sku_id, issues=tuple(self.problems), summary=summary,
                           evidence=self.ev.build())

    def _pair_risk(self, pa: PairAssessment) -> PairRisk:
        rec, proj = pa.reconciliation, pa.projection
        label = self.catalog.label(pa.store_id, pa.sku_id)
        exposure = self.catalog.exposure(pa.sku_id, proj.unmet_packs) if proj else None
        first_date = (self.policy.as_of_date + timedelta(days=proj.first_shortage_day)
                      if proj and proj.first_shortage_day else None)
        if pa.status == Status.BLOCKED:
            line = f"{label}: BLOCKED - " + "; ".join(i.message for i in pa.issues if i.severity == Severity.BLOCKING)
        else:
            prefix = "PROVISIONAL - " if pa.status == Status.PROVISIONAL else ""
            if proj.first_shortage_day:
                line = (f"{label}: {prefix}usable stock {rec.usable_packs} packs; first shortage day "
                        f"{proj.first_shortage_day} ({first_date.isoformat()}); {proj.unmet_packs} packs unmet over "
                        f"{pa.horizon} days (gross sales exposure "
                        + (f"${exposure:,.2f})." if exposure is not None else "unknown - price missing)."))
            else:
                line = (f"{label}: {prefix}usable stock {rec.usable_packs} packs; no shortage projected over "
                        f"{pa.horizon} days.")
        extra = [f"Note: {i.message}" for i in pa.issues if i.severity in (Severity.PROVISIONAL, Severity.WARNING)]
        return PairRisk(
            status=pa.status, store_id=pa.store_id, sku_id=pa.sku_id, product_name=self.catalog.name(pa.sku_id),
            horizon_days=pa.horizon, first_shortage_day=proj.first_shortage_day if proj else None,
            first_shortage_date=first_date, unmet_packs=proj.unmet_packs if proj else None,
            usable_packs=rec.usable_packs, gross_sales_exposure_usd=exposure,
            projections=proj.days if proj else (), issues=pa.issues, summary=(line, *extra))
