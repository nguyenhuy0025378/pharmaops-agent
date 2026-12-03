# Code map: where each step is handled

Each entry maps a file to a symbol. `tests/test_code_map.py` checks that the referenced symbols exist and that
procedure step names match the YAML.

## The flow of one question

```
question → 1 UNDERSTAND → 2 RESOLVE → 3 LOAD → 4 CLEAN → 5 SIMULATE → 6 DECIDE → 7 ANSWER
           llm/           tools/      storage/   domain/    domain/      procedures/  ui/ + llm/
```

| # | Step | What happens | File | Symbol |
|---|---|---|---|---|
| 1 | UNDERSTAND | System prompt: rules, trust boundaries, catalog | `src/pharmaops/llm/prompt.py` | `build_system_prompt` |
| 1 | UNDERSTAND | Four tool calls and six model calls at most, with a 120-second budget checked before each model call | `src/pharmaops/llm/agent.py` | `Agent.run` |
| 1 | UNDERSTAND | Anthropic API or LiteLLM gateway client | `src/pharmaops/llm/client.py` | `build_client` |
| 2 | RESOLVE | The 4 tools Claude can call (strict schemas) | `src/pharmaops/tools/schemas.py` | `TOOL_SCHEMAS` |
| 2 | RESOLVE | Validate args → resolve names → call procedure → catch crashes | `src/pharmaops/tools/router.py` | `execute_tool` |
| 2 | RESOLVE | "Paracetamol" → `SKU-001`, "Store A" → `A` | `src/pharmaops/tools/resolver.py` | `EntityResolver.product` |
| 3 | LOAD | Fixed, parameterised SQL templates | `src/pharmaops/storage/repository.py` | `SQL` |
| 3 | LOAD | Run one query, return rows + provenance | `src/pharmaops/storage/repository.py` | `DuckDBRepository.erp_inventory` |
| 3 | LOAD | Load everything one procedure run needs | `src/pharmaops/procedures/snapshot.py` | `load_snapshot` |
| 4 | CLEAN | ERP vs WMS, batches, expiry, reservations → usable stock | `src/pharmaops/domain/reconcile.py` | `reconcile` |
| 4 | CLEAN | A forecast for every day (missing ≠ zero) | `src/pharmaops/domain/inputs.py` | `check_forecasts` |
| 4 | CLEAN | Only confirmed POs inside the horizon | `src/pharmaops/domain/inputs.py` | `check_arrivals` |
| 5 | SIMULATE | Day by day: expire → receive → sell (FEFO) | `src/pharmaops/domain/projection.py` | `project` |
| 5 | SIMULATE | Most a source can send and still stay safe | `src/pharmaops/domain/transfer.py` | `max_transferable` |
| 5 | SIMULATE | Shelf life on arrival | `src/pharmaops/domain/transfer.py` | `split_by_shelf_life` |
| 6 | DECIDE | The three procedures (entry points) | `src/pharmaops/procedures/service.py` | `PharmaOpsService` |
| 6 | DECIDE | Status from issues: blocked > provisional > valid | `src/pharmaops/models.py` | `status_from_issues` |
| 7 | ANSWER | Compact result sent back to Claude | `src/pharmaops/tools/payload.py` | `llm_payload` |
| 7 | ANSWER | Compare numbers in generated prose against tool results and the fixed snapshot date | `src/pharmaops/llm/grounding.py` | `ungrounded_numbers` |
| 7 | ANSWER | Result card + "Reasoning steps" dropdown | `src/pharmaops/ui/components.py` | `render_result` |

## Procedure steps (ontology/procedures.yaml)

Each procedure is one class in one file. Each YAML step is a method marked `@step("name")`, and `run()` calls them
in YAML order. `tests/test_code_map.py` checks that every YAML step has its method.

### `assess_stockout_risks`: "Which products are at risk / when will X run out?"

| YAML step | What it does | File | Symbol |
|---|---|---|---|
| (entry) | Calls the steps in order | `src/pharmaops/procedures/assess_stockout_risks.py` | `AssessStockoutRisks.run` |
| resolve_entities | Valid horizon and IDs; decide the scope | `src/pharmaops/procedures/assess_stockout_risks.py` | `AssessStockoutRisks.resolve_entities` |
| reconcile_inventory | Load data; reconcile every pair | `src/pharmaops/procedures/assess_stockout_risks.py` | `AssessStockoutRisks.reconcile_inventory` |
| validate_forecast | A forecast for every day of the horizon | `src/pharmaops/procedures/assess_stockout_risks.py` | `AssessStockoutRisks.validate_forecast` |
| project_daily_inventory | Confirmed POs + day-by-day projection | `src/pharmaops/procedures/assess_stockout_risks.py` | `AssessStockoutRisks.project_daily_inventory` |
| rank_by_unmet_demand_value | Rank by unmet × price; set aside incomplete pairs | `src/pharmaops/procedures/assess_stockout_risks.py` | `AssessStockoutRisks.rank_by_unmet_demand_value` |

### `investigate_and_recommend`: "Why is X at risk, and what can prevent it?"

| YAML step | What it does | File | Symbol |
|---|---|---|---|
| (entry) | Calls the steps in order | `src/pharmaops/procedures/investigate_and_recommend.py` | `InvestigateAndRecommend.run` |
| assess_destination | Reconcile + forecast + projection at the store at risk | `src/pharmaops/procedures/investigate_and_recommend.py` | `InvestigateAndRecommend.assess_destination` |
| identify_supply_gap | Unmet packs until the next confirmed arrival | `src/pharmaops/procedures/investigate_and_recommend.py` | `InvestigateAndRecommend.identify_supply_gap` |
| calculate_buffer | Target = gap + next day's demand | `src/pharmaops/procedures/investigate_and_recommend.py` | `InvestigateAndRecommend.calculate_buffer` |
| enumerate_sources | Every other store with a route | `src/pharmaops/procedures/investigate_and_recommend.py` | `InvestigateAndRecommend.enumerate_sources` |
| validate_candidates | All transfer checks per candidate | `src/pharmaops/procedures/investigate_and_recommend.py` | `InvestigateAndRecommend.validate_candidates` |
| rank_feasible_candidates | Feasible first, cheapest route; draft for approval | `src/pharmaops/procedures/investigate_and_recommend.py` | `InvestigateAndRecommend.rank_feasible_candidates` |

### `validate_transfer`: "Can we move N packs from S to D?"

| YAML step | What it does | File | Symbol |
|---|---|---|---|
| (entry) | Calls the steps in order | `src/pharmaops/procedures/validate_transfer.py` | `ValidateTransfer.run` |
| resolve_entities | Valid IDs, horizon, quantity; source ≠ destination | `src/pharmaops/procedures/validate_transfer.py` | `ValidateTransfer.resolve_entities` |
| reconcile_both_locations | Load; reconcile source and destination | `src/pharmaops/procedures/validate_transfer.py` | `ValidateTransfer.reconcile_both_locations` |
| validate_forecasts | Forecasts and POs at both stores | `src/pharmaops/procedures/validate_transfer.py` | `ValidateTransfer.validate_forecasts` |
| validate_route | Route: feasible first, then shortage-preventing, then cheapest, then fastest | `src/pharmaops/procedures/validate_transfer.py` | `ValidateTransfer.validate_route` |
| calculate_eligible_stock | Shelf life; the most the source can spare | `src/pharmaops/procedures/validate_transfer.py` | `ValidateTransfer.calculate_eligible_stock` |
| simulate_source_and_destination | Requested vs maximum; destination before/after | `src/pharmaops/procedures/validate_transfer.py` | `ValidateTransfer.simulate_source_and_destination` |
| enforce_policies | Final decision; never executes | `src/pharmaops/procedures/validate_transfer.py` | `ValidateTransfer.enforce_policies` |

The checks behind the last five steps are plain functions, also reused by `validate_candidates`:

| Check | File | Symbol |
|---|---|---|
| Reconcile both stores | `src/pharmaops/procedures/transfer_checks.py` | `location_quality` |
| Forecasts and POs at both stores | `src/pharmaops/procedures/transfer_checks.py` | `forecast_quality` |
| Shared route selection using the requested quantity and each procedure's forecast horizon | `src/pharmaops/procedures/transfer_checks.py` | `select_route` |
| Shelf life + source maximum | `src/pharmaops/procedures/transfer_checks.py` | `eligible_stock` |
| Requested vs maximum; destination after | `src/pharmaops/procedures/transfer_checks.py` | `simulate` |
| Blocked if any blocking issue or conflict | `src/pharmaops/procedures/transfer_checks.py` | `decide` |
| All of the above for one candidate | `src/pharmaops/procedures/transfer_checks.py` | `evaluate_transfer` |

## Policy rules (ontology/policies.yaml): where each is enforced

| Rule | Meaning | File | Symbol |
|---|---|---|---|
| INV-001 | Exclude expired and non-sellable stock | `src/pharmaops/domain/reconcile.py` | `reconcile` |
| INV-002 | Subtract reserved stock once (earliest expiry first) | `src/pharmaops/domain/reconcile.py` | `allocate_reservation_fefo` |
| INV-003 | Source keeps its safety stock every day | `src/pharmaops/domain/transfer.py` | `check_source` |
| INV-004 | Transfer must arrive before the shortage | `src/pharmaops/procedures/transfer_checks.py` | `simulate` |
| INV-005 | ≥ 30 days of shelf life on arrival | `src/pharmaops/domain/transfer.py` | `split_by_shelf_life` |
| INV-006 | Missing forecast is not zero | `src/pharmaops/domain/inputs.py` | `check_forecasts` |
| INV-007 | Only confirmed POs count | `src/pharmaops/domain/inputs.py` | `check_arrivals` |
| INV-008 | ERP/WMS conflict blocks action | `src/pharmaops/procedures/transfer_checks.py` | `decide` |
| INV-009 | Valid route and eligible batches | `src/pharmaops/procedures/transfer_checks.py` | `select_route` |
| INV-010 | Read-only; a human approves | `src/pharmaops/models.py` | `TransferValidation` |

Thresholds come from `src/pharmaops/ontology/policy.py` → `load_policy`.

## Evidence, guardrails, logs

| Concern | File | Symbol |
|---|---|---|
| `@step` decorator: starts a step in the evidence | `src/pharmaops/procedures/base.py` | `step` |
| Collects queries, calculations, issues per step | `src/pharmaops/procedures/base.py` | `EvidenceBuilder` |
| Step and rule names must exist in the YAML | `src/pharmaops/procedures/base.py` | `EvidenceBuilder.step` |
| Prompt-injection flags and sanitising | `src/pharmaops/llm/guardrails.py` | `flag_instructions` |
| Untrusted-data envelope for tool results | `src/pharmaops/llm/guardrails.py` | `wrap_untrusted` |
| Data-health checks generated from entities.yaml | `src/pharmaops/ontology/integrity.py` | `data_quality_report` |
| One audit line per question | `src/pharmaops/observability/audit.py` | `AuditLog.write` |
| Step/row/result lines per tool call | `src/pharmaops/observability/tracing.py` | `TraceLog.tool_call` |
| `pharmaops-trace find / show / replay` | `src/pharmaops/observability/trace_cli.py` | `main` |
| Evaluation scoring (tool / args / outcome) | `src/pharmaops/evaluation.py` | `score_llm_turn` |
| Wiring everything together | `src/pharmaops/bootstrap.py` | `build_context` |

## Folder layout

```
app.py                         Streamlit page: sidebar, chat loop (rendering in ui/components.py)
src/pharmaops/
  llm/           1 UNDERSTAND  prompt.py · agent.py · client.py · guardrails.py · grounding.py
  tools/         2 RESOLVE     schemas.py · router.py · resolver.py · payload.py
  storage/       3 LOAD        repository.py · importer.py
  domain/        4 CLEAN       reconcile.py · inputs.py
                 5 SIMULATE    projection.py · transfer.py
  procedures/    6 DECIDE      assess_stockout_risks.py · investigate_and_recommend.py · validate_transfer.py
                               transfer_checks.py · pair_assessment.py · snapshot.py · base.py · service.py
  ui/            7 ANSWER      components.py
  ontology/      rules         policy.py · integrity.py
  observability/ logs          audit.py · tracing.py · trace_cli.py
  models.py · config.py · bootstrap.py · evaluation.py
ontology/*.yaml                procedures, policies, entities (the source of truth the code follows)
tests/                         test_domain · test_service · test_agent_layer · test_guardrails · test_tracing · test_code_map ·
                               test_reported_findings · test_ui
```
