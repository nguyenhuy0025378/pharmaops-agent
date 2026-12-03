# PharmaOps — customer brief

**Customer.** VitaCare Pharmacy Group is a fictional Vietnamese retail pharmacy chain with 200 stores, three
distribution centers, about 10,000 SKUs, and 20 inventory planners. Planners investigate stockouts and propose
transfers. Supply chain managers approve them.

**Business problem.** Forecasting and BI flag potential stockouts. Planners then reconcile ERP and warehouse
counts, remove expired or reserved stock, and check whether another store can spare inventory. At two hours per
planner per day and 250 working days, this would take about 10,000 planner-hours a year. The pilot would verify
that assumption. A wrong decision can cause lost sales or shift the shortage to another store.

**Why this problem.** A transfer decision depends on several systems that can disagree. The demo makes each
decision traceable to source records, calculations, and policy so planners can check the result.

**Why VitaCare hasn’t signed.** The director wants evidence that the agent adds value beyond existing dashboards.
The technical lead wants to see how it handles conflicting counts before trusting its recommendations.

**Supply Chain Director.** Owns the budget and cares about availability, planner time, implementation cost,
timeline, and the risk of a bad transfer. Main objection: “Will this save enough investigation time to justify
paying for another tool?”

**Head of Data & Analytics.** Cares about data quality, reproducibility, integration, and security. Main objection:
“How can I verify the recommendation when our ERP and warehouse disagree?”

**Proposed pilot.** Run a four-week, read-only pilot across 10 stores and selected products. Replay past
exceptions with planners, then measure investigation time, agreement with planner decisions, and rule violations
in shadow mode.

**Assumptions and limits.** The demo uses synthetic data, a fixed snapshot, and point forecasts. It recommends
single-source transfers of ambient stock for human approval. Production access controls, load testing, and ROI
remain unverified. The direct tool evaluation passed 29 of 29 cases. The full live LLM suite has no recorded result.
