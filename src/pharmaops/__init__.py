"""PharmaOps - read-only inventory exception agent.

How a question flows through the code (one package per step):

    1 UNDERSTAND  llm/          Claude picks a tool and fills its arguments      llm/agent.py  Agent.run
    2 RESOLVE     tools/        validate arguments, names -> IDs, dispatch       tools/router.py  execute_tool
    3 LOAD        storage/      fixed SQL with provenance                        storage/repository.py
                  procedures/snapshot.py  load what one run needs             load_snapshot
    4 CLEAN       domain/       reconcile ERP/WMS/batches; check forecasts, POs  domain/reconcile.py, domain/inputs.py
    5 SIMULATE    domain/       day-by-day projection; transfer capacity         domain/projection.py, domain/transfer.py
    6 DECIDE      procedures/   one file per procedure, one @step per YAML step  procedures/<procedure>.py
    7 ANSWER      ui/ + llm/    cards + reasoning steps; checked prose           ui/components.py, llm/grounding.py

Cross-cutting: ontology/ (policy-as-code, data health), observability/ (audit + trace logs, trace CLI),
models.py (typed records and results), config.py, bootstrap.py (wiring), evaluation.py (scoring).
Full map with function names: docs/CODE_MAP.md.
"""
