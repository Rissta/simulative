ALTER TABLE catalog_sampling_plan
    ADD COLUMN band_quota INTEGER NOT NULL DEFAULT 0 CHECK (band_quota >= 0);

-- Keep partial pages for resuming collection. Only complete categories enter training.
CREATE VIEW catalog_training AS
WITH ranked AS (
    SELECT p.id, p.category_id, s.catalog_band, plan.band_quota,
           row_number() OVER (PARTITION BY p.category_id, s.catalog_band ORDER BY p.id) AS rn
    FROM catalog_sampling_plan plan
    JOIN categories c ON c.marketplace_id = plan.marketplace_id AND c.external_id = 'catalog:' || plan.code
    JOIN products p ON p.category_id = c.id
    JOIN product_snapshots s ON s.product_id = p.id
    WHERE plan.band_quota > 0 AND s.catalog_band BETWEEN 0 AND 3 AND s.price > 0
), capped AS (
    SELECT id, band_quota, count(*) OVER (PARTITION BY category_id) AS cards
    FROM ranked WHERE rn <= band_quota
)
SELECT m.code AS marketplace, p.external_id, substr(c.external_id, 9) AS category_code,
       c.name AS category, p.title, p.brand, p.description, s.price, s.reviews_count,
       s.attributes->>'sales_label' AS sales_label
FROM capped
JOIN products p ON p.id = capped.id
JOIN categories c ON c.id = p.category_id
JOIN marketplaces m ON m.id = p.marketplace_id
JOIN product_snapshots s ON s.product_id = p.id AND s.catalog_band IS NOT NULL
WHERE capped.cards = 4 * capped.band_quota;
