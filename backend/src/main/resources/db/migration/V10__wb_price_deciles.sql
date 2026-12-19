ALTER TABLE product_snapshots DROP CONSTRAINT product_snapshots_catalog_band_check,
    ADD CONSTRAINT product_snapshots_catalog_band_check CHECK (catalog_band BETWEEN 0 AND 9);

CREATE FUNCTION valid_price_cuts(cuts integer[]) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT cardinality(cuts) IN (3, 9)
       AND NOT EXISTS (
           SELECT 1 FROM generate_subscripts(cuts, 1) i
           WHERE cuts[i] IS NULL OR cuts[i] <= 0 OR cuts[i] <= cuts[i-1]
       );
$$;

ALTER TABLE catalog_sampling_plan
    ADD COLUMN min_price_u bigint,
    ADD COLUMN max_price_u bigint,
    DROP CONSTRAINT catalog_sampling_plan_check,
    ADD CONSTRAINT catalog_price_cuts_check CHECK (price_cuts IS NULL OR (sampled AND valid_price_cuts(price_cuts)));

-- Only WB must be sampled again. The existing cards are reclassified when the new cuts arrive.
UPDATE catalog_sampling_plan
SET sampled = false, price_cuts = NULL, estimated_cards = NULL,
    band_quota = CASE WHEN band_quota > 0 THEN 300 ELSE 0 END
WHERE marketplace_id = (SELECT id FROM marketplaces WHERE code = 'wb');

CREATE OR REPLACE VIEW catalog_training AS
WITH ranked AS (
    SELECT p.id, p.category_id, plan.band_quota, cardinality(plan.price_cuts) + 1 AS band_count,
           row_number() OVER (PARTITION BY p.category_id, s.catalog_band ORDER BY p.id) AS rn
    FROM catalog_sampling_plan plan
    JOIN categories c ON c.marketplace_id = plan.marketplace_id AND c.external_id = 'catalog:' || plan.code
    JOIN products p ON p.category_id = c.id
    JOIN product_snapshots s ON s.product_id = p.id
    WHERE plan.band_quota > 0 AND s.catalog_band BETWEEN 0 AND cardinality(plan.price_cuts) AND s.price > 0
), capped AS (
    SELECT id, band_quota, band_count, count(*) OVER (PARTITION BY category_id) AS cards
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
WHERE capped.cards = capped.band_count * capped.band_quota;
