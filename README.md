# PharmaOps — inventory exception agent

A read-only agent for inventory planners at a fictional 200-store pharmacy chain. It reconciles synthetic ERP,
warehouse, and forecast data, ranks stockout risks, and checks proposed transfers. Claude interprets chat questions
and picks a tool. The tools compute the decision and its evidence. A planner must approve any draft transfer.

### Reading guide

| If you are… | Read, in order |
|---|---|
| Business reader | [Customer brief](docs/BRIEF.md) → [Limitations](docs/LIMITATIONS.md) |
| Technical reader | [Architecture](docs/ARCHITECTURE.md) → [Evaluation](docs/EVALUATION.md) → [Limitations](docs/LIMITATIONS.md) |
| Walking through the code | [Code map](docs/CODE_MAP.md): every flow step, procedure step and policy rule → file and function |
| Looking at the data | [data/README.md](data/README.md): tables, columns and the planted defects |

## Run it

### Local setup

Install `uv` and run the following commands from the repository root. `uv` installs Python 3.12 if needed. [Install uv](https://docs.astral.sh/uv/)

```bash
uv sync
uv run streamlit run app.py
```

### Docker setup

With Docker and Compose v2.24 or later, run this command from the repository root.

```bash
docker compose up --build
```

The local app builds DuckDB on first launch. Docker builds it into the image. Both setups use the same synthetic fixtures.

### Try a transfer without an API key

1. Open `http://localhost:8501`. In the sidebar, find **Direct tool mode (no LLM)** and select `validate_transfer`.
2. Select **SKU-002 · Vitamin C 500 mg**, source **C**, destination **D**, and quantity **100**. Click **Run tool**.
3. Expect **Blocked** with a **provisional max of 30 packs**. Open **Reasoning steps** and turn on **Show evidence** to see the records and formulas. ERP reports 150 packs and WMS reports 120, a 20% gap that exceeds the 10% threshold.

Direct tool mode runs the same inventory procedures as chat. To enable chat, copy `.env.example` to `.env`, configure one provider, and restart the app. [Provider setup](docs/ARCHITECTURE.md#llm-provider-configuration) · [Environment template](.env.example)

## Demo questions and expected answers

| Question | Expected result |
|---|---|
| Which products are most at risk of stocking out in the next 7 days? | Store D / Vitamin C ranks first (day 2, 60 packs short, $180 of gross sales exposure), then Store A / Paracetamol (day 3, 60 packs, $120) and Store E / Oral rehydration salts (day 5, 15 packs, $22.50). Store E / Glucose tablets and Store C / Vitamin C appear separately as data-quality exceptions. |
| Why is Paracetamol at Store A at risk, and what can prevent it? | Store A starts with 40 usable packs, needs 20 per day, and has 200 packs due on day 6. It falls 60 packs short on days 3–5. Recommend **80 packs from Store B**, including a one-day buffer. Store B can spare 130 packs. Planner approval is required. |
| Can we transfer 100 packs of Vitamin C from Store C to Store D? | **Blocked.** ERP reports 150 packs and WMS reports 120. After excluding 30 expired and 10 reserved packs, 80 are usable. The provisional maximum is 30 packs, and the count discrepancy blocks any transfer. |
| Why is Vitamin C at Store D at risk? *(Follow-up)* | No single store can cover the 70-pack target. A, B, and E would fall below safety stock. The discrepancy blocks C. The planner must review alternatives. |

## Sample data and deliberate defects

The importer preserves the supplied CSVs. The ontology defines the policies, procedures, and entities. [Fixture notes](data/README.md) · [Import SQL](sql/import.sql) · [Ontology](ontology/)

| Defect | Where to look |
|---|---|
| WMS SKU codes use a different format | `sku001` in `data/inventory_wms.csv` maps to `SKU-001` through `data/sku_mapping.csv`. |
| ERP and WMS disagree | `ERP-C-SKU-002` reports 150 and `WMS-C-SKU-002` reports 120. |
| An expired batch is still counted in physical stock | `BAT-C-SKU-002-2` contains 30 packs and expired on 30 November. |
| Reserved packs are unavailable | `WMS-C-SKU-002.reserved_quantity` is 10 packs. |
| A forecast is missing | `FC-E-SKU-010-03` is absent for Store E / Glucose tablets on 4 December. |

The sidebar’s **Data health** panel reports these issues from the fixtures.

## Tests and evaluation

```bash
uv run pytest
uv run python evaluation/run.py
uv run python evaluation/run.py --mode llm --paraphrases --repeats 3
```

The first two commands require no key. **419 tests and 29/29 direct cases passed.** Live LLM evaluation: **180/183** end to end (61 questions × 3 runs). [Scoring and Docker evaluation commands](docs/EVALUATION.md)

## Where to look in the code

Start with `app.py` for the UI and `src/pharmaops/` for the tools and inventory logic. The trace CLI shows full SQL and calculation inputs for an answer. [App](app.py) · [Source](src/pharmaops/) · [Function-level code map](docs/CODE_MAP.md) · [Trace commands](docs/ARCHITECTURE.md#observability-logs-and-debugging)
