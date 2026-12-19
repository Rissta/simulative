CREATE TABLE catalog_sampling_plan (
    marketplace_id SMALLINT NOT NULL REFERENCES marketplaces(id),
    code TEXT NOT NULL,
    name VARCHAR(255) NOT NULL,
    search_phrase TEXT NOT NULL,
    native_id BIGINT NOT NULL,
    position INTEGER NOT NULL,
    sampled BOOLEAN NOT NULL DEFAULT false,
    price_cuts INTEGER[],
    estimated_cards INTEGER CHECK (estimated_cards > 0),
    PRIMARY KEY (marketplace_id, code),
    UNIQUE (marketplace_id, native_id),
    CHECK (price_cuts IS NULL OR (
        sampled AND cardinality(price_cuts) = 3 AND price_cuts[1] > 0
        AND price_cuts[1] < price_cuts[2] AND price_cuts[2] < price_cuts[3]
    ))
);
