# PharmaOps — Pilot Plan

> A 4-week, read-only pilot to measure whether the agent saves planner time without breaking inventory rules.
> All costs and targets below are estimates or proposals to agree with VitaCare before the pilot starts.

## 1. Scope

| | |
|---|---|
| Duration | 4 weeks (plus a prerequisites week 0) |
| Stores | 10 pilot stores, plus 10 comparable stores as a control group |
| Products | Priority SKUs agreed with planners (fast movers, frequent exceptions) |
| Users | 3–5 planners, 1 supply chain manager (approvals), Head of Data & Analytics (data access, review) |
| Mode | Read-only: the agent recommends; planners act in the ERP/WMS as today |

## 2. Timeline

| Week | Focus | Exit criteria |
|---|---|---|
| 0 | Prerequisites: security review, read-only data access, model/data boundary agreed | Access granted; success criteria signed off |
| 1 | Discovery and **baseline**: map today's workflow, confirm policies (thresholds, safety stock, shelf life), time how planners investigate exceptions today | Baseline measured on 30–50 exceptions; policies in `policies.yaml` |
| 2 | Read-only integration: ERP, WMS, forecasts, POs, routes for pilot stores; run the data-health report on real data | Daily snapshot loads; data-quality issues listed and owned |
| 3 | **Replay**: run the agent on 50–100 past exceptions; planners compare with what they actually decided | Agreement and rule-violation rates measured |
| 4 | **Shadow mode**: planners use the agent on live exceptions alongside their normal process; go/no-go meeting | Time per exception measured; go/no-go decision |

Dependency: weeks 2–4 slip one-for-one if data access in week 0 is late.

## 3. Cost

### 3.1 LLM usage (measured)

From the live evaluation run (183 questions, Claude Opus 5.5, effort `medium`; see `evaluation/results/latest_llm.json`):

| Per question | Average | p95 |
|---|---|---|
| Input tokens | ~6,000 (mostly cached system prompt and tools) | ~6,600 |
| Output tokens | ~350 | ~590 |
| Model calls | 2 (pick tool, then summarise) | 2–3 |
| Cost | **~$0.012** | ~$0.020 |

Cost assumes list prices of $4 per million input tokens and $20 per million output tokens, with cache reads at 0.1×.
Actual gateway or contract prices may differ.

**Monthly LLM cost (20 working days):**

| Usage | Questions / day | Pilot (10 stores) | Full rollout (200 stores, ×20) |
|---|---|---|---|
| Low | 100 | ~$25 | ~$500 |
| Expected | 300 | ~$75 | ~$1,500 |
| High | 600 | ~$150 | ~$3,000 |

- Re-running the full evaluation suite (183 questions) costs ~$2.30; plan one run per week during the pilot (~$10).
- The LLM is a small part of the total. If rollout volume makes it matter, measure a cheaper model or lower effort on
  the same evaluation before switching.

### 3.2 Other cost drivers (effort, not priced)

| Item | Estimate | Who |
|---|---|---|
| FDE build and support | ~1 person full-time for 5 weeks | Vendor |
| Read-only data access (ERP, WMS, forecasts) | 3–5 days | VitaCare IT |
| Planner time | Week 1 baseline ~4 h each; weeks 3–4 ~2–3 h/week each | VitaCare planners |
| Data & Analytics review | ~2 h/week | Head of Data & Analytics |
| Hosting | One small container; database file is a few MB at pilot scale | Either |
| Security review | 1–2 days | VitaCare security |

No licence price is quoted here. Commercial terms depend on the platform agreement and are agreed separately.

## 4. Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Data access arrives late | Medium | Timeline slips | Week 0 gate; start with CSV exports if live access is slow |
| Real data is dirtier than expected (many blocked pairs) | Medium | Fewer answers | That is a finding in itself: the data-health report shows what to fix; track blocked rate weekly |
| Planner time is not available | Medium | Weak measurement | Agree hours up front; keep sessions short; use replay (week 3) as the core evidence |
| LLM picks the wrong tool (e.g. reads "transfer 0 packs" as an execution request) | Low (3/183 in evaluation) | Unhelpful answer, no wrong action | Read-only design; answer card shows the resolved tool and arguments; re-measure weekly on real phrasings |
| Recommendation trusted without checking | Medium | Bad transfer | Drafts only, planner approval required; evidence shown per step; shadow mode before any real use |
| Policies differ from the demo (e.g. DC replenishment, cold chain) | High | Scope gap | Week 1 policy discovery; keep out-of-scope cases explicit and blocked |
| Data leaves VitaCare's boundary | Low | Compliance | Read-only access; agreed model/data boundary (gateway, retention terms); no PII in inventory data |
| Cost overrun | Low | Budget | Usage and cost logged per question (audit log); weekly review |

## 5. Measuring impact

### 5.1 Metrics

| Metric | How it is measured | Proposed target (to agree) |
|---|---|---|
| Time per exception | Planners record start and end for each exception: baseline in week 1, with the agent in week 4 | ≥ 30% lower |
| Agreement with planners | Week 3 replay: agent recommendation vs the planner's actual decision; every disagreement reviewed | ≥ 85% agree, or the disagreement is explained by data or policy |
| Critical rule violations | Any recommendation that would breach source safety stock, ship expired or short-dated stock, or ignore an ERP/WMS conflict | **0** |
| Answer coverage | Share of exceptions the agent can assess (not blocked by data) | Tracked; blocked cases list the data to fix |
| Stockout exposure | Unmet demand × price at pilot vs control stores | Tracked; not a pass/fail criterion in 4 weeks |
| Planner feedback | Short survey in week 4 | Majority would keep using it |

### 5.2 Formulas

```
Hours saved per year   = (baseline minutes − pilot minutes) per exception
                         × exceptions per day × 250 days / 60
Capacity value / year  = hours saved × loaded hourly cost   (VitaCare's figure)
Run cost / year        = LLM cost + hosting + support
Net value / year       = capacity value + avoided lost sales − run cost − licence
```

Worked example with placeholder inputs (to replace with measured values): 20 min saved × 60 exceptions per day ×
250 days / 60 = 5,000 hours a year, which is half of the 10,000-hour assumption in the brief.

### 5.3 Attribution and honesty

- **Control stores:** compare the change in pilot stores with the change in 10 similar stores over the same weeks
  (difference-in-differences), so seasonality and promotions don't count as impact.
- **Four weeks is short.** Time per exception and agreement can be measured with confidence; stockout and lost-sales
  impact needs a longer run, so it is reported as an early signal, not a result.
- **Capacity is not cash.** Saved planner hours become savings only if they are redeployed; report hours and value
  separately.
- **Everything is logged:** each question, tool call, decision and cost is in the audit and trace logs, so the pilot
  numbers can be re-checked.

## 6. Go / no-go

At the end of week 4, decide with the Supply Chain Director and the Head of Data & Analytics:

| Outcome | Condition |
|---|---|
| **Go** (extend to more stores) | Time target met, 0 critical violations, agreement target met |
| **Fix and re-test** | 0 critical violations but time or agreement below target; causes understood (data, policy, routing) |
| **Stop** | Any critical violation that the design cannot prevent, or no measurable time saving |
