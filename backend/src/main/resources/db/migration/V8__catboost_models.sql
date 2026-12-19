ALTER TABLE forecast_model
    ADD COLUMN price_model BYTEA,
    ADD COLUMN demand_model BYTEA;
