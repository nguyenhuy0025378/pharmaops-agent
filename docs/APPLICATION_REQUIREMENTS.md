# Application requirements (implementation contract)

> **Agreed deviation (product owner, 2026-12-01):** the LLM integration uses the official Anthropic Python SDK instead of the OpenAI SDK, with two providers selectable at startup: the Anthropic API, or a LiteLLM gateway virtual key (Anthropic `/v1/messages` endpoint). The code layout also differs from the suggested one below (one package per step of the flow, one file per procedure) - see [CODE_MAP.md](CODE_MAP.md). The Stack line below was updated to match; everything else in this contract is unchanged.

## Stack
Python 3.11+, uv, DuckDB, Pydantic v2, PyYAML, Streamlit, the Anthropic Python SDK, pytest, and python-dotenv. The SDK connects directly to Anthropic or to a LiteLLM gateway serving the Anthropic Messages API. Use standard library logging and datetime. Plotly is optional. Pin resolved dependencies in `uv.lock`.

## Design patterns
Layered/hexagonal: presentation -> application orchestration -> domain services -> repository port; DuckDB repository implements port. Dependency injection at composition root. Pure domain functions accept typed records and policy, return typed decisions; no LLM, DB or UI imports in domain. Repository handles parameterized SQL and provenance; agent is an adapter. Policy-as-code, fail-closed validation, single source of truth, separation of command and query (query only), immutable decision result. Use explicit interfaces/protocols rather than unnecessary abstract classes.

## Functional requirements
FR1: Natural language intent/entity resolution with three typed tools (see DOMAIN_SPEC). Support product names and canonical SKU IDs, store names and IDs, 1–14 day horizons. Ambiguous/unknown entity: clarify or block. No unrestricted generated SQL.
FR2: Assess risks over one or all stores/products; rank valid rows by unmet packs * selling price (gross sales exposure, not recovered profit); tie break by first shortage day, SKU, store. Show provisional/blocked rows separately; never interpret missing data as safe.
FR3: Diagnose shortage timing, confirmed arrivals and usable stock; enumerate single-source inter-store transfers and rank feasible ones by route cost then store ID. No feasible source: report and suggest planner review, not an invented supplier order.
FR4: Validate requested transfer against reconciliation, source protection, route, batch expiry and arrival. Return provisional maximum even when conflict blocks, if inputs permit. Distinguish quantity feasibility from whether it prevents shortage. No execution.
FR5: Show evidence: query template/ID, actual bound parameters, table, original record IDs and relevant fields, formulas and policy version; structured trace from code, not LLM-generated citations.
FR6: UI: Streamlit chat, three suggested prompts, result table, expandable evidence/calculation/rule trace; clear status and warning; reset conversation. Critical values and authorization status rendered from typed results, not free-form text. Show fixed as-of timestamp and synthetic data banner.
FR7: LLM uses strict tool schemas and bounded loop (max 4 tool calls/turn, timeout and graceful error). Never permit arbitrary filesystem/network tools. Tool errors are visible; no fabricated answer. Conversation context may resolve follow-up only if explicit and unambiguous. Use structured output or deterministic template for final critical fields; LLM prose optional and not authoritative.
FR8: Evaluation CLI runs golden cases through direct tools and separately through real LLM orchestration; output per-case expected/actual, pass/fail, latency, model and policy/data version. No API key -> skip LLM mode explicitly. Report exact counts and observed failure reasons. Unit tests cover boundaries and invariants.

## Nonfunctional requirements
Reproducible fixed clock; SQL read-only during app runtime; no PII; secrets via env; log tool inputs/results locally without secrets. Validate input range and identifiers. Graceful missing records/API failure. README <=4 setup commands after prerequisites and model credential configuration. Target demo P95 <20s, not a guarantee. No production security or scalability claims.

## Suggested editable layout
src/pharmaops/{models.py,config.py,repository.py,domain/{inventory.py,projection.py,transfers.py},agent.py,service.py}; app.py; tests/; evaluation/run.py. Keep supplied ontology/data/sql/docs external and immutable. Use explicit composition root and avoid global mutable state. Runtime DB generated locally from supplied CSVs.
