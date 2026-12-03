# Architecture

**One sentence:** the LLM turns a planner's question into a typed tool call; deterministic code
reconciles the data, computes every number, enforces policy and attaches evidence; the UI renders
the typed result, and the LLM's prose is optional and checked.

## Data flow

```mermaid
flowchart LR
    Q[Planner question] --> LLM[Claude: pick tool + fill args<br/>strict JSON schema, max 4 calls]
    LLM -->|tool call: product/store text, qty, horizon| R[Router: validate args,<br/>resolve entities deterministically]
    R -->|unknown / ambiguous / execute request| X[Typed rejection<br/>no domain code runs]
    R -->|canonical IDs| S[Service: procedure from procedures.yaml]
    S --> REPO[(DuckDB, read-only<br/>fixed SQL templates)]
    REPO -->|rows + query trace| S
    S --> D[Pure domain functions<br/>reconcile → project → transfer check]
    P[policies.yaml<br/>thresholds + rules] --> D
    D --> T[Typed result + evidence<br/>status · numbers · issues · record IDs · formulas]
    T --> UI[Streamlit cards & tables<br/>authoritative]
    T --> LLM2[Claude: 2-5 sentence summary]
    LLM2 --> G[Grounding check:<br/>every number must exist in results]
    G --> UI
```

Simplified view:

```
CSV (ERP, WMS, batches, forecasts, POs, safety stock, routes, SKU map)
   │  sql/import.sql (unchanged; defects kept)
   ▼
DuckDB  ──read-only──►  Repository (9 fixed parameterised queries, each returns rows + trace)
                              │
ontology/*.yaml ──────►  Service (3 procedures; steps & rules checked against procedures.yaml)
                              │
                              ▼
                         Domain (pure): reconcile ─► project day by day ─► source/destination simulation
                              │
                              ▼
                         Typed result {status, numbers, issues, evidence}
                          ▲                       │
   question ─► Claude ─► tool call          UI cards  +  Claude summary ─► grounding check
```

## Layers (src/pharmaops)

One package per step of the flow; one file per procedure. Function-level map: [CODE_MAP.md](CODE_MAP.md).

| Step | Package | Responsibility | Must not |
|---|---|---|---|
| 1 UNDERSTAND | `llm/` | system prompt, bounded tool loop, Anthropic/LiteLLM client, guardrails | see the DB or compute numbers |
| 2 RESOLVE | `tools/` | strict schemas, argument validation, name → ID resolution, dispatch, crash capture | guess entities |
| 3 LOAD | `storage/` (+ `procedures/snapshot.py`) | fixed SQL templates, bound params, provenance | accept SQL from outside |
| 4 CLEAN / 5 SIMULATE | `domain/` | reconcile, forecast/PO checks, daily projection, transfer capacity | import DB / LLM / UI |
| 6 DECIDE | `procedures/` | one class per procedure, one `@step` method per YAML step, evidence | contain SQL or prompts |
| 7 ANSWER | `ui/`, `tools/payload.py`, `llm/grounding.py` | cards + reasoning steps, compact payload to the model, number check | trust model prose |
| rules | `ontology/` | load/validate the YAML; data-health checks from `entities.yaml` | - |
| logs | `observability/` | audit + trace logs, `pharmaops-trace` CLI | log secrets |

## Where the numbers come from (Q2 walkthrough)

"Why is Paracetamol at Store A at risk and what can prevent it?"

1. Claude calls `investigate_and_recommend(product="Paracetamol", store="Store A")`.
2. Resolver maps to `SKU-001`, `A` (exact rules, no fuzzy guessing).
3. Repository runs 6 queries for SKU-001 across all stores plus 1 for routes into A. Each returns its record IDs.
4. Reconcile A: ERP `ERP-A-SKU-001`=40, WMS `WMS-A-SKU-001` (raw SKU `sku001` → mapped) = 40, batch `BAT-A-SKU-001-1`=40, reserved 0 → usable 40.
5. Project 7 days with forecasts `FC-A-SKU-001-01..07` (20/day) and confirmed `PO-A-001` (200 on day 6): unmet 20 on days 3, 4, 5 → **shortage 60**.
6. Gap ends the day before the PO → buffer = day-6 demand (20, `destination_buffer_days: 1`) → **target 80**.
7. For each store with a route to A, compute the most it can send now while meeting its own demand and staying ≥ its safety stock every day 0..7. B: 240 − 70 demand − 40 safety = **130**; C/D/E: 0 (45 packs − 5/day already falls below their safety stock of 20 on day 6, even with no transfer).
8. B is feasible and the re-simulated destination has no unmet demand → recommend **80 from B**, `requires_approval=true`, `action_authorized=false`.

Every step above is a `Calculation` in the evidence with formula, inputs, result and record IDs; every query is a `QueryTrace` with the SQL template and bound parameters.

## Dirty data: what is in the data and what the code does

| Defect (where) | Detected by | Behaviour |
|---|---|---|
| WMS SKU format `sku001` vs `SKU-001` (all 50 WMS rows) | exact `(source, raw_sku)` join to `sku_mapping`; integrity check from `entities.yaml` | normalised, raw value kept; unmapped rows block the pair and are named as candidates |
| ERP 150 vs WMS 120 at C / Vitamin C (20 % > 10 %) | `erp_wms_discrepancy` | numbers use WMS and are **provisional**; any transfer/recommendation involving C is **blocked** (INV-008) |
| Expired batch `BAT-C-SKU-002-2` (30) | expiry < as-of date | excluded from usable stock (INV-001) |
| 10 reserved packs on `WMS-C-SKU-002` | reserved quantity | subtracted once from earliest-expiring stock (INV-002) |
| Missing forecast `FC-E-SKU-010-03` | absence check per day | **blocked**, missing dates listed; never treated as zero (INV-006). A 2-day question still answers. |
| Not in the supplied data, covered by generated test data | stale snapshot, non-sellable batch, batch total ≠ WMS, duplicate rows (incl. identical copies), ambiguous mapping, reserved > stock, negative/duplicate/blank forecast, blank inventory/batch/PO values, unconfirmed PO, short shelf life, late arrival, missing/invalid route, several routes for one store pair, conflicting buffer-day forecast | each has a blocking or warning issue code and a test in `tests/test_service.py` or `tests/test_reported_findings.py`; a blank value blocks only its own store/product, the rest of a network scan still runs |

Two sources disagreeing never gets "averaged" or silently resolved: the configured authority (WMS) is used for a
provisional view, the conflict is shown with both record IDs, and action is blocked until a human reconciles.

## Where an LLM can go wrong, and the guard

| Failure | Guard | Residual risk |
|---|---|---|
| Invents or mis-copies a number | numbers only come from tools; UI shows typed values; grounding check flags any prose number absent from results | numbers written as words; right number on the wrong thing |
| Picks the wrong tool | tool descriptions say *when* to call; scored by the LLM evaluation (tool-selection stage; suite not yet run) | still possible; visible in the card label |
| Wrong arguments (swapped stores, wrong qty) | strict schemas; resolved args shown on every card; scored by the LLM evaluation (argument stage; suite not yet run) | still possible on ambiguous phrasing |
| Guesses an unknown product | resolver returns `unknown_entity` / `ambiguous_entity`; no domain code runs | - |
| "Execute it" | no write tool exists; `decline_request` path; DB connection is read-only; results carry `action_authorized=false` | the prose could still sound overconfident - the card is authoritative |
| Loops or stalls | At most four tool calls and six model calls per turn. The agent checks a 120-second budget before each model call and surfaces API errors. | An in-flight request or SDK retries can take the turn past 120 seconds. |
| Model refusal | `stop_reason == "refusal"` handled; server-side fallback on the direct API | gateway path has no fallback |
| Prompt injection (user or data) | see "Guardrails and governance" below | paraphrased injections can evade pattern checks; capability limits still hold |

## Guardrails and governance

Layered so that the hard guarantees do not depend on the model behaving.

| Layer | What it does | Where |
|---|---|---|
| **Capability (hard)** | 4 tools only; no write, SQL, file or network tool; DB opened read-only; `action_authorized` typed as always `False` | `tools/schemas.py`, `storage/repository.py`, `models.py` |
| **Input contract (hard)** | strict tool schemas + Pydantic validation; deterministic entity resolution; policy values only from `policies.yaml` | `tools/router.py`, `tools/resolver.py`, `ontology/policy.py` |
| **Fail closed (hard)** | missing/stale/conflicting data → blocked or provisional, never a guessed number | `domain/` |
| **Tool and model call limits** | At most four tool calls and six model calls. The agent checks elapsed time before each model call and surfaces refusals and API errors. | `llm/agent.py` |
| **Trust boundaries (soft)** | system prompt: only it sets rules; tool results and catalog text are data | `llm/prompt.py` (`SYSTEM_TEMPLATE`) |
| **Untrusted-data envelope** | every tool result goes back as `{"trust": "untrusted_data", ...}`; all strings sanitised | `llm/guardrails.py` (`wrap_untrusted`) |
| **Data sanitising** | control/invisible chars stripped, tags neutralised, instruction-like phrases in data redacted, length capped - catalog names and tool results | `llm/guardrails.py` (`sanitize`) |
| **Injection detection** | heuristic patterns (override, role change, prompt extraction, fake role markers, authority claims, secret requests). User input: flagged + audited, rules unchanged. Data: redacted + reported in data health (`suspicious_text`) | `llm/guardrails.py`, `ontology/integrity.py` |
| **Output check** | numbers in the prose must exist in tool results; UI renders typed results, prose labelled "generated" | `llm/grounding.py`, `ui/components.py` |
| **Audit** | One JSON line per turn with IDs, timestamps, verbatim question and answer, tool arguments and outcomes, versions, model, latency, token usage, and estimated cost. | `observability/audit.py` → `build/logs/audit.jsonl` |
| **Policy governance** | versioned YAML; unsupported settings fail at load; procedure steps and rule IDs checked at run time and in tests | `ontology/policy.py`, `procedures/base.py` |
| **Regression** | 4 injection cases (override + execute, fake policy change, prompt/secret extraction, fake admin override) alongside golden/extra cases | `evaluation/injection_cases.json` |

Not implemented (production work): user authentication and store-level authorisation, an approval workflow that
records who approved what, audit-log retention/tamper-evidence, per-user rate and cost limits, and an ML-based
injection classifier. The pattern detector is a tripwire: it is tested to catch the 4 injection cases and to flag
none of the 57 normal questions (golden, extra and paraphrased), but rephrased attacks can get past it - which is why the capability limits matter.

## LLM provider configuration

Copy `.env.example` to `.env` and configure one provider. The app defaults to `claude-opus-5-5`. [Environment template](../.env.example)

| Provider | Required settings | Model override |
|---|---|---|
| Anthropic API | `PHARMAOPS_LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY` | `PHARMAOPS_MODEL` |
| LiteLLM gateway | `PHARMAOPS_LLM_PROVIDER=litellm`, `LITELLM_BASE_URL`, and `LITELLM_API_KEY` | `LITELLM_MODEL` |

Both providers use the Anthropic Messages API. The LiteLLM gateway must support `/v1/messages`. The client sends
the virtual key in both the `x-api-key` and `Authorization: Bearer` headers. The direct Anthropic provider can use
server-side refusal fallback. Override the provider locally with `uv run streamlit run app.py -- --provider litellm`
or pass `--provider litellm` to `evaluation/run.py`.

With Docker, Compose passes `.env` to the running container. If LiteLLM runs on the host at port 4000, use
`LITELLM_BASE_URL=http://host.docker.internal:4000`. Set `PHARMAOPS_PORT` to change the published app port.
The runtime image runs as a non-root user. For local runs, use `uv run pharmaops-import` to rebuild the database.

## Observability: logs and debugging

Two append-only JSONL files in `build/logs/` (git-ignored), linked by IDs:

```
session_id  (browser session, or eval run)      s-4bfc0d70
  └ turn_id  (one question)                      t-9d585361ce      → audit.jsonl: 1 line per turn
      └ call_id  (one tool call)                 t-9d585361ce.1    → trace.jsonl: tool_call line
          ├ step lines  (one per procedure step: queries, results, issues, status)
          └ row lines   (one per store/product or candidate source: inputs, outcome)
      + model_call lines (what the LLM decided on each call: stop reason, tool + args, tokens, ms)
```

* Every line has `ts_utc` and `ts_local`. No user identity is logged (demo has no login); a turn is found by
  local date-time, session or text. Each answer in the UI shows its `ref t-…` id.
* An unexpected exception inside a tool is caught, logged with the **failing step** (`procedures/base.py` → `CURRENT_STEP`) and traceback,
  and returned as a typed `internal_error` result marked `is_error` to the model - never a made-up answer.
* Level via `PHARMAOPS_TRACE`: `off`, `steps` (model calls, tool calls, step summaries, rows) or `full` (default:
  also a `result` line per tool call with the complete typed result - SQL, bound parameters, record IDs, every
  calculation's formula and inputs, excluded records, projections).
* Each result card has a **Reasoning steps** dropdown with step outcomes, tables, and issues. **Show evidence**
  adds formulas, source record IDs, and query IDs with bound parameters. In `full` trace mode,
  `pharmaops-trace show <ref> --result` shows the typed result, including SQL text and full calculation inputs.

```bash
uv run pharmaops-trace find --at "2026-12-03 13:00"      # ±30 min local time (--window, --text, --date)
uv run pharmaops-trace show t-9d58                      # model calls, tool call, each step, non-valid rows
uv run pharmaops-trace show t-9d58 --result             # + full evidence and raw result JSON
uv run pharmaops-trace replay t-9d58                    # re-run logged tool calls without the LLM
```

`replay` re-runs each logged tool call with its resolved arguments and compares the key values: with the same
data version and fixed as-of time the result must match, so a DIFF means the code (or data) changed. Debug path for
a bad answer: `find` → `show` (did the model pick the wrong tool or arguments? which step produced the surprising
number or issue?) → `replay` (reproducible?) → turn the case into a test.

In Docker, use `docker compose exec app pharmaops-trace` with the same subcommands. Set `PHARMAOPS_TRACE`
in `.env` to control trace detail.

## Ontology use (and its limits)

* `policies.yaml` - every threshold the code uses is read from here. Settings the code does not implement are
  pinned with `Literal` types, so e.g. switching the authoritative source to ERP fails at load time rather than
  being silently ignored.
* `procedures.yaml` - each service method records the steps it runs and the rules it applies; both are checked
  against the YAML at run time and in tests (the trace of a full run equals the YAML step list).
* `entities.yaml` - keys and relationships generate the integrity checks in the data-health report.

This is policy-as-code plus a small domain model, not a reasoning ontology: the procedure logic is Python, and the YAML
constrains and documents it.

## Design choices and trade-offs

| Choice | Why | Cost / alternative |
|---|---|---|
| DuckDB file, read-only at run time | zero-ops, SQL with provenance, fast on columnar data | single-node; production would read a warehouse or replicas |
| Own tool loop (Anthropic Messages API) | ~200 lines, full control of budget, logging, LiteLLM support | no framework features (memory, tracing) - not needed here |
| LLM routes, code computes | Inventory results are reproducible for the same tool arguments. | The model can choose the wrong tool or arguments, or misstate results in its summary. |
| Deterministic resolver | testable, no hallucinated IDs, scales to a search index | needs synonyms for real catalogues |
| Enumeration for transfer max | obviously correct at demo scale | O(packs × days); binary search is valid (feasibility is monotone - property-tested) |
| Claude Opus 5.5, effort `medium` | Default model and effort for the demo. Both are configurable. | Routing accuracy, cost, and latency can be compared with the live evaluation suite. |

## Scaling (if data grows 100×)

What breaks first, in order:
1. **Network scan in Python** - 200 stores × 10,000 SKUs = 2 M pairs × 14 days in a Python loop is minutes, not
   seconds. Fix: vectorise the projection in SQL/Polars as a nightly batch, keep per-pair Python only for drill-down.
2. **Transfer max by enumeration** - switch to binary search (monotonicity is already tested).
3. **Evidence size** - network evidence lists every record ID; would need pagination / a stored evidence ID.
4. **Catalog in the prompt** - 10 products fit in the system prompt; 10,000 do not. Replace with a resolver search tool.

## Security (demo vs production)

The demo datasets are synthetic, and the app opens DuckDB read-only. The model can call only the tools defined
by the app. Provider credentials are supplied at runtime. Audit logs retain prompts and answers verbatim, and
traces can contain tool arguments and provider error messages. Use synthetic inputs in the demo.
Production would additionally need: SSO and store-level authorisation on every tool call, an approved model/data
boundary (e.g. gateway with data-retention terms, or a private deployment), the audit log shipped to
tamper-evident storage with the real user identity, and integration through read replicas or APIs rather than direct DB access.
