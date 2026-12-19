CREATE TABLE forecast_model (
    singleton BOOLEAN PRIMARY KEY DEFAULT true CHECK (singleton),
    artifact JSONB NOT NULL,
    trained_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TABLE predictions, product_features, parser_runs;
ALTER TABLE products DROP COLUMN request_id;
DROP TABLE requests, ml_models, users;

DELETE FROM catalog_import_progress
WHERE marketplace_id IN (SELECT id FROM marketplaces WHERE code IN ('ozon', 'yamarket'));

DELETE FROM categories c
USING marketplaces m
WHERE c.marketplace_id = m.id AND m.code IN ('ozon', 'yamarket')
  AND NOT EXISTS (SELECT 1 FROM products p WHERE p.marketplace_id = m.id);

DELETE FROM marketplaces m
WHERE code IN ('ozon', 'yamarket')
  AND NOT EXISTS (SELECT 1 FROM products p WHERE p.marketplace_id = m.id);
