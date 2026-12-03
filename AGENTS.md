# Coding agent contract

Read README.md, docs/ARCHITECTURE.md, docs/DOMAIN_SPEC.md and docs/APPLICATION_REQUIREMENTS.md before coding. Treat
the supplied data, ontology and golden cases as the acceptance contract, not suggestions.

## Ownership boundaries
- Read-only by default: `data/*.csv`, `ontology/*.yaml`, `evaluation/golden_cases.json`, `sql/*.sql`,
  `docs/DOMAIN_SPEC.md`. Do not change expected answers to make tests pass. Do not silently repair raw data. If a
  contradiction is found, report the file/record, propose a patch and ask the owner before editing. New fixture files,
  extra evaluation cases and tests are allowed; keep them separate.
- Editable: `src/pharmaops/**`, `app.py`, `pyproject.toml`, `.env.example`, `tests/**`, `evaluation/run.py`,
  `evaluation/extra_cases.json`, `evaluation/paraphrases.json`, `README.md`, `docs/*` except DOMAIN_SPEC.md.
- Use synthetic data for the demo. Never commit secrets, make external operational writes, add arbitrary SQL execution
  tools, let the LLM override validation, or claim measured results without running them.
- Keep scope small: no RAG, graph database, multi-agent workflow, forecast training, cloud infrastructure or automated
  purchase orders. Ask before adding dependencies or changing scope.
- Report test counts, failures and limitations after each change. Without an API key, run the deterministic tests and
  mark the LLM evaluation as not run - never substitute passing results.
- Preserve raw record IDs, the fixed as-of time and reproducibility. Do not branch on fixture IDs or question text.
