-- Run from repository root. Import raw data, preserving identifiers and defects.
BEGIN TRANSACTION;
CREATE OR REPLACE TABLE batches AS SELECT * FROM read_csv('data/batches.csv', header=true, columns={'batch_id': 'VARCHAR', 'store_id': 'VARCHAR', 'sku_id': 'VARCHAR', 'quantity': 'INTEGER', 'expiry_date': 'DATE', 'status': 'VARCHAR'}, auto_detect=false);
CREATE OR REPLACE TABLE forecasts AS SELECT * FROM read_csv('data/forecasts.csv', header=true, columns={'record_id': 'VARCHAR', 'store_id': 'VARCHAR', 'sku_id': 'VARCHAR', 'forecast_date': 'DATE', 'demand_packs': 'INTEGER'}, auto_detect=false);
CREATE OR REPLACE TABLE inventory_erp AS SELECT * FROM read_csv('data/inventory_erp.csv', header=true, columns={'record_id': 'VARCHAR', 'store_id': 'VARCHAR', 'raw_sku': 'VARCHAR', 'quantity': 'INTEGER', 'observed_at': 'TIMESTAMPTZ'}, auto_detect=false);
CREATE OR REPLACE TABLE inventory_wms AS SELECT * FROM read_csv('data/inventory_wms.csv', header=true, columns={'record_id': 'VARCHAR', 'store_id': 'VARCHAR', 'raw_sku': 'VARCHAR', 'quantity': 'INTEGER', 'reserved_quantity': 'INTEGER', 'observed_at': 'TIMESTAMPTZ'}, auto_detect=false);
CREATE OR REPLACE TABLE products AS SELECT * FROM read_csv('data/products.csv', header=true, columns={'sku_id': 'VARCHAR', 'name': 'VARCHAR', 'selling_price_usd': 'DECIMAL(12,2)', 'unit_cost_usd': 'DECIMAL(12,2)'}, auto_detect=false);
CREATE OR REPLACE TABLE purchase_orders AS SELECT * FROM read_csv('data/purchase_orders.csv', header=true, columns={'order_id': 'VARCHAR', 'store_id': 'VARCHAR', 'sku_id': 'VARCHAR', 'quantity': 'INTEGER', 'arrival_date': 'DATE', 'status': 'VARCHAR'}, auto_detect=false);
CREATE OR REPLACE TABLE safety_stock AS SELECT * FROM read_csv('data/safety_stock.csv', header=true, columns={'policy_record_id': 'VARCHAR', 'store_id': 'VARCHAR', 'sku_id': 'VARCHAR', 'safety_stock_packs': 'INTEGER'}, auto_detect=false);
CREATE OR REPLACE TABLE sku_mapping AS SELECT * FROM read_csv('data/sku_mapping.csv', header=true, columns={'source': 'VARCHAR', 'raw_sku': 'VARCHAR', 'sku_id': 'VARCHAR'}, auto_detect=false);
CREATE OR REPLACE TABLE stores AS SELECT * FROM read_csv('data/stores.csv', header=true, columns={'store_id': 'VARCHAR', 'name': 'VARCHAR'}, auto_detect=false);
CREATE OR REPLACE TABLE transfer_routes AS SELECT * FROM read_csv('data/transfer_routes.csv', header=true, columns={'route_id': 'VARCHAR', 'source_store_id': 'VARCHAR', 'destination_store_id': 'VARCHAR', 'transit_days': 'INTEGER', 'cost_usd': 'DECIMAL(12,2)'}, auto_detect=false);
COMMIT;
