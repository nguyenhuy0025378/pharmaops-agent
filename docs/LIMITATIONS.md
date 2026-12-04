# Assumptions, limitations and scope

## Assumptions

* The demo uses synthetic data (5 stores, 10 products, one snapshot).
* Fixed clock: as of 2026-12-01 09:00 (+07:00). Day 1 = 2 Dec. No live data.
* Forecasts are given point estimates per day; no uncertainty model, no forecast training.
* Unmet demand is a lost sale, not a backorder. Within a day: expire, receive, then sell (FEFO).
* Confirmed purchase orders arrive as fresh stock that does not expire within the horizon.
* WMS is the authoritative count for provisional numbers; a material ERP/WMS gap (> 10 % of ERP) blocks action.
* A transfer leaves now and arrives after the route's transit days; the source must cover its own demand and stay at
  or above safety stock for max(7 days, transit days), day 0 included.
* "Gross sales exposure" = unmet packs × selling price. It is not lost margin and not recoverable profit.
* The estimate of planner-hours in the brief is a hypothesis to verify in a pilot.

## Limitations

* **Route choice depends on the forecast horizon.** Recommendation and validation use the same ranking logic.
  Routes with invalid values or duplicate IDs anywhere in the route table are excluded. Among feasible routes,
  the logic prefers routes that prevent the shortage, then lower cost. Chat and Direct tool mode validate over
  the default seven days, so a recommendation made with a longer horizon may select a different route. Route
  reliability and capacity are outside the model.
* **Single-source, store-to-store transfers only.** The chain has distribution centres; DC replenishment, supplier
  orders, expediting and multi-source splits are not modelled. When no store can help, the agent says so and asks
  for planner review instead of inventing an order.
* **Ambient stock only.** No cold chain, controlled substances, or batch recall logic. No clinical or dosing advice.
* **Point-in-time snapshot.** No incremental ingestion, no freshness monitoring beyond the 24 h staleness rule.
* **Evaluation uses synthetic cases.** The direct-tool suite checks the expected outcomes for the supplied inputs.
  The live LLM run (180/183) uses questions written by the same author, on synthetic data, with one model. A pilot
  replay would measure agreement with planners on real exceptions.
* **No access control, no load testing, no production security review.** See [ARCHITECTURE.md → Security](ARCHITECTURE.md#security-demo-vs-production).
* **English/Vietnamese mentions are resolved by simple rules** (exact name, word subset, SKU patterns). No synonyms
  ("ORS" alone is not recognised), no typo tolerance.
* **Grounding check is a tripwire**: it catches numbers in the prose that appear nowhere in the results, not numbers
  written as words or a correct number attached to the wrong product.
* **Prompt-injection defence is layered, not complete.** Capability limits are hard guarantees; the pattern
  detector and the system-prompt rules are heuristics that a rephrased attack can evade ([ARCHITECTURE.md →
  Guardrails and governance](ARCHITECTURE.md#guardrails-and-governance)). No authentication, per-user authorisation or approval workflow.
* **Network scan is per-pair Python** - fine for 50 pairs, too slow for 2 million (see [ARCHITECTURE.md → Scaling](ARCHITECTURE.md#scaling-if-data-grows-100)).

## Deliberately out of scope

### Safety-stock breach warnings (no stockout)

The risk assessment flags only **stockouts** (unmet demand). It does not flag pairs that stay in stock but fall below
their safety-stock level inside the horizon. In this dataset six pairs do that within 7 days without running out:

| Store / product | Usable now | Demand / day | Safety stock | Closing day 7 |
|---|---|---|---|---|
| A / Vitamin C | 50 | 5 | 20 | 15 |
| B / Vitamin C | 50 | 5 | 20 | 15 |
| C / Paracetamol | 45 | 5 | 20 | 10 |
| D / Paracetamol | 45 | 5 | 20 | 10 |
| E / Paracetamol | 45 | 5 | 20 | 10 |
| E / Vitamin C | 50 | 5 | 20 | 15 |

Why it is out of scope: safety stock is a planning buffer, not a service failure; mixing "will run out" with "below
buffer" would bury the stockouts the demo is about, and the right severity/threshold for a buffer warning is a
customer policy decision (part of pilot discovery). The rule is still enforced where it matters: a store is never
proposed as a transfer source if that would take it below safety stock on any day - and these same pairs are why
C, D and E are rejected as sources for Store A, with the reason shown. Adding a separate "below safety stock" warning
tier is a small change to `AssessStockoutRisks.rank_by_unmet_demand_value`
(`src/pharmaops/procedures/assess_stockout_risks.py`) once the policy is agreed.

### Other exclusions

Forecast training, probabilistic forecasts, cost optimisation across sources, automated purchase orders or any write
to ERP/WMS, RAG over documents, multi-agent workflows, graph database, cloud deployment.
