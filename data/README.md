# Synthetic fixture notes
All files contain synthetic data created for the PharmaOps demo. 5 stores, 10 products, 50 ERP and 50 WMS snapshots, 51 batches, 699 daily forecasts, 1 confirmed PO, 50 safety policies, 20 routes, 20 mapping rows. Fixed date 2026-12-01; day 1 Dec 2. Intentional issues: WMS SKU aliases (all records), ERP-C-SKU-002=150 vs WMS-C-SKU-002=120, expired BAT-C-SKU-002-2=30, reserved 10 on WMS row, missing FC-E-SKU-010-03. Explicit zero forecasts at C Vitamin C are valid. Never modify original CSVs to clean defects; normalize via mapping and report warnings. IDs are stable evidence references. No historical sales; forecasts are synthetic inputs. Product prices illustrative. All quantities packs. Ambient stock only.

## Tables

Each CSV is imported unchanged into a DuckDB table of the same name by `sql/import.sql`. Keys come from
`ontology/entities.yaml`. All quantities are whole packs; all money is USD; dates are calendar dates in the
snapshot's timezone (+07:00).

### products.csv — product master (10 rows)
The catalogue of products the agent knows. Used to resolve product names and to price unmet demand.

| Column | Type | Description |
|---|---|---|
| `sku_id` | text, key | Canonical product ID, e.g. `SKU-001`. Every other table refers to products by this ID (except ERP/WMS, which use raw codes). |
| `name` | text | Product name shown to users and matched by the resolver, e.g. `Paracetamol 500 mg`. |
| `selling_price_usd` | decimal | Price per pack. Used for gross sales exposure = unmet packs × price. |
| `unit_cost_usd` | decimal | Cost per pack. Loaded but not used by the current calculations. |

### stores.csv — store master (5 rows)
| Column | Type | Description |
|---|---|---|
| `store_id` | text, key | Store ID, `A`–`E`. |
| `name` | text | Display name, e.g. `Store A`. |

### inventory_erp.csv — ERP stock snapshot (50 rows)
Book stock according to the ERP (finance system). One row per store and product. Compared against WMS to detect
conflicts; never used directly for usable stock.

| Column | Type | Description |
|---|---|---|
| `record_id` | text, key | Evidence ID, e.g. `ERP-C-SKU-002`. |
| `store_id` | text | Store the stock is at. |
| `raw_sku` | text | Product code as the ERP writes it (`SKU-001`). Mapped to `sku_id` through `sku_mapping`. |
| `quantity` | integer | Packs on hand according to the ERP. |
| `observed_at` | timestamp+tz | When the snapshot was taken. Must be ≤ 24 h old at the as-of time. |

**Defect:** `ERP-C-SKU-002` says 150 while WMS says 120 (20 % gap, above the 10 % threshold).

### inventory_wms.csv — WMS stock snapshot (50 rows)
Physical stock according to the warehouse system. Authoritative for provisional numbers when ERP and WMS disagree.

| Column | Type | Description |
|---|---|---|
| `record_id` | text, key | Evidence ID, e.g. `WMS-C-SKU-002`. |
| `store_id` | text | Store the stock is at. |
| `raw_sku` | text | Product code as the WMS writes it (`sku001`, a different format from ERP). |
| `quantity` | integer | Physical packs on hand. Must equal the sum of the pair's batches. |
| `reserved_quantity` | integer | Packs already promised (e.g. to customer orders); not available for sale or transfer. |
| `observed_at` | timestamp+tz | When the snapshot was taken. |

**Defects:** every `raw_sku` uses the alias format; `WMS-C-SKU-002` has 10 reserved packs.

### sku_mapping.csv — SKU identity map (20 rows)
Translates each source system's product code into the canonical `sku_id`. Matching is exact on `(source, raw_sku)`;
there is no fuzzy matching.

| Column | Type | Description |
|---|---|---|
| `source` | text, key part | System the code comes from: `ERP` or `WMS`. |
| `raw_sku` | text, key part | Code as written in that system. |
| `sku_id` | text | Canonical product ID it maps to. |

### batches.csv — stock by batch (51 rows)
Breaks each store's WMS stock into batches with expiry dates. Drives expiry exclusion, FEFO consumption
(first-expired, first-out) and shelf-life checks for transfers.

| Column | Type | Description |
|---|---|---|
| `batch_id` | text, key | Evidence ID, e.g. `BAT-A-SKU-001-1`. |
| `store_id` | text | Store holding the batch. |
| `sku_id` | text | Canonical product ID. |
| `quantity` | integer | Packs in the batch. |
| `expiry_date` | date | Last usable day. A batch expiring before the as-of date is excluded. |
| `status` | text | `sellable`, or anything else (e.g. quarantine), which is excluded. |

**Defect:** `BAT-C-SKU-002-2` (30 packs) expired on 2026-11-30 but is still counted in WMS and ERP.

### forecasts.csv — daily demand forecast (699 rows)
Point forecast of packs sold per store, product and day, for 14 days (2 Dec to 15 Dec). Missing is not zero.

| Column | Type | Description |
|---|---|---|
| `record_id` | text, key | Evidence ID, e.g. `FC-A-SKU-001-03` (day 3). |
| `store_id` | text | Store. |
| `sku_id` | text | Canonical product ID. |
| `forecast_date` | date | Day the demand is expected. Day N = 2026-12-01 + N. |
| `demand_packs` | integer | Forecast packs sold that day. Zero is a valid value; negative is invalid. |

**Defect:** `FC-E-SKU-010-03` (Store E, Glucose tablets, 4 Dec) is absent, so 50 pairs × 14 days = 700 minus 1 = 699
rows. Store C Vitamin C forecasts are 30 on day 1, then explicit zeros (valid).

### purchase_orders.csv — incoming supplier orders (1 row)
| Column | Type | Description |
|---|---|---|
| `order_id` | text, key | Evidence ID, e.g. `PO-A-001`. |
| `store_id` | text | Receiving store. |
| `sku_id` | text | Canonical product ID. |
| `quantity` | integer | Packs ordered. |
| `arrival_date` | date | Day the order arrives (before that day's sales). |
| `status` | text | Only `confirmed` orders count as supply. |

`PO-A-001`: 200 packs of Paracetamol to Store A on 7 Dec (day 6).

### safety_stock.csv — safety-stock policy (50 rows)
Minimum buffer each store keeps per product. A store may not send stock if that would take it below this level on
any day of the protection horizon.

| Column | Type | Description |
|---|---|---|
| `policy_record_id` | text, key | Evidence ID, e.g. `POL-B-SKU-001`. |
| `store_id` | text | Store. |
| `sku_id` | text | Canonical product ID. |
| `safety_stock_packs` | integer | Minimum packs to keep (20 for most pairs; 40 for B Paracetamol, 10 for D Vitamin C). |

### transfer_routes.csv — inter-store routes (20 rows)
Every ordered pair of different stores has one route.

| Column | Type | Description |
|---|---|---|
| `route_id` | text, key | Evidence ID, e.g. `RT-B-A` (from B to A). |
| `source_store_id` | text | Store sending stock. |
| `destination_store_id` | text | Store receiving stock. |
| `transit_days` | integer | Days in transit; a transfer sent now arrives on day `transit_days` (all routes: 1). |
| `cost_usd` | decimal | Cost of the route. Used to rank feasible sources (all $10, except routes from B: $15). |

## How the tables connect

```
products ──< batches, forecasts, purchase_orders, safety_stock      (by sku_id)
stores   ──< every table with store_id;  transfer_routes (source and destination)
inventory_erp / inventory_wms ──> sku_mapping (by source + raw_sku) ──> products
```
