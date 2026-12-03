# PharmaOps — Customer Brief

> A read-only agent that turns a stockout alert into a checked, traceable transfer decision.

## 1. Customer

**VitaCare Pharmacy Group** (fictional), a Vietnamese retail pharmacy chain.

| | |
|---|---|
| Size | 200 stores · 3 distribution centers · ~10,000 SKUs |
| Users | 20 inventory planners (investigate stockouts, propose transfers) |
| Approvers | Supply chain managers (approve transfers) |

## 2. Business problem

- **Today:** forecasting and BI flag a likely stockout. A planner then, by hand:
  1. reconciles ERP and warehouse (WMS) counts,
  2. removes expired and reserved stock,
  3. checks whether another store can spare inventory without running short itself.
- **Cost:** 2 h per planner per day × 20 planners × 250 days ≈ **10,000 planner-hours a year** (an assumption the
  pilot would verify).
- **Risk:** a wrong call causes lost sales, or moves the shortage to the store that gave the stock.

## 3. Why this problem

- A transfer decision depends on several systems that can disagree.
- The numbers matter and can be checked, so every decision can be traced to source records, calculations and
  policy rules.
- The scope is small and read-only, so a pilot can prove or disprove it quickly.

## 4. Why VitaCare hasn't signed

1. **Unproven value:** the director wants evidence the agent adds value beyond existing dashboards.
2. **Data trust:** the technical lead wants to see how it handles conflicting counts before trusting its
   recommendations.

## 5. The two people in the room

| | Supply Chain Director | Head of Data & Analytics |
|---|---|---|
| Role | Business owner, holds the budget | Technical expert |
| Cares about | Availability, planner time, implementation cost, timeline, risk of a bad transfer | Data quality, reproducibility, integration, security |
| Main objection | "Will this save enough investigation time to justify paying for another tool?" | "How can I verify the recommendation when our ERP and warehouse disagree?" |

## 6. What the demo shows

| Question | Answer |
|---|---|
| Which products are most at risk in the next 7 days? | Ranked by sales at risk (Store D / Vitamin C first, $180); incomplete data listed separately, never treated as safe |
| Why is Paracetamol at Store A at risk, and what prevents it? | 60 packs short on days 3–5 → transfer **80 packs from Store B** (B can spare 130); needs approval |
| Can we move 100 packs of Vitamin C from Store C to Store D? | **Blocked:** ERP and WMS disagree by 20% at Store C. A provisional maximum of 30 packs is shown, but no transfer is allowed until the counts are reconciled |

The LLM only routes the question. Code computes every number and shows, per step, the formula, source records,
query and rule behind it.

## 7. Proposed pilot

- **Scope:** 4 weeks, read-only, 10 stores, selected products.
- **Method:** replay past exceptions with planners, then run in shadow mode.
- **Measures:** investigation time, agreement with planner decisions, rule violations.

## 8. Assumptions and limitations

**Assumptions**
- Synthetic data, one fixed snapshot, point forecasts.
- Planner time (10,000 hours) is an estimate, not customer data.

**Limitations**
- Recommends single-source, store-to-store transfers of ambient stock only, for human approval; nothing is
  executed.
- No production access controls or load testing; ROI not measured.
- Direct tool evaluation: 29 of 29 cases pass. The full live LLM evaluation has no recorded result yet.

Details: [LIMITATIONS.md](LIMITATIONS.md) · [EVALUATION.md](EVALUATION.md)
