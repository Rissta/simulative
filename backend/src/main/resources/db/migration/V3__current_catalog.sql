ALTER TABLE product_snapshots
    ADD COLUMN catalog_band SMALLINT CHECK (catalog_band BETWEEN 0 AND 3),
    ADD COLUMN catalog_source TEXT,
    ADD COLUMN catalog_observed_at TIMESTAMPTZ,
    ADD COLUMN old_price NUMERIC(12,2),
    ADD COLUMN attributes JSONB,
    ADD COLUMN sales_units INTEGER CHECK (sales_units >= 0),
    ADD COLUMN sales_period_days INTEGER CHECK (sales_period_days > 0);

CREATE UNIQUE INDEX uq_current_catalog_product
    ON product_snapshots (product_id)
    WHERE catalog_band IS NOT NULL;

CREATE TABLE catalog_import_progress (
    marketplace_id SMALLINT NOT NULL REFERENCES marketplaces(id),
    source         TEXT NOT NULL,
    scope          TEXT NOT NULL,
    next_page      INTEGER NOT NULL CHECK (next_page >= 0),
    PRIMARY KEY (marketplace_id, source, scope)
);

CREATE VIEW catalog_current AS
SELECT m.code AS marketplace, p.external_id, substr(c.external_id, 9) AS category_code,
       c.name AS category, s.catalog_band AS price_band, p.title, p.brand, p.url,
       p.description, s.attributes, s.price, s.old_price, s.discount_percent,
       s.rating, s.reviews_count, s.stock_qty, s.sales_units, s.sales_period_days,
       s.catalog_source AS source, s.catalog_observed_at AS observed_at, s.parsed_at AS imported_at
FROM product_snapshots s
JOIN products p ON p.id = s.product_id
JOIN marketplaces m ON m.id = p.marketplace_id
JOIN categories c ON c.id = p.category_id
WHERE s.catalog_band IS NOT NULL;
