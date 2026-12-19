package com.example.forecast.prediction;

import com.example.forecast.prediction.dto.CatalogCategory;
import com.example.forecast.prediction.dto.ForecastArtifact;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;
import tools.jackson.databind.ObjectMapper;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;

@Repository
class ForecastRepository {
    private final JdbcClient db;
    private final ObjectMapper json;

    ForecastRepository(JdbcClient db, ObjectMapper json) {
        this.db = db;
        this.json = json;
    }

    Optional<OffsetDateTime> findTrainedAt() {
        return db.sql("SELECT trained_at FROM forecast_model WHERE price_model IS NOT NULL")
                .query(OffsetDateTime.class)
                .optional();
    }

    Optional<CurrentForecast> findCurrentModel() {
        return db.sql("""
                SELECT trained_at, artifact::text, price_model, demand_model
                FROM forecast_model WHERE price_model IS NOT NULL AND artifact->>'algorithm' = 'catboost'
                """)
                .query((row, index) -> new CurrentForecast(
                        row.getObject(1, OffsetDateTime.class),
                        json.readValue(row.getString(2), ForecastArtifact.class),
                        ForecastModel.load(row.getBytes(3), row.getBytes(4))
                ))
                .optional();
    }

    List<CatalogCategory> findCatalogCategories() {
        return db.sql("""
                SELECT m.code, substr(c.external_id, 9) AS category, c.name
                FROM categories c
                JOIN marketplaces m ON m.id = c.marketplace_id
                JOIN catalog_sampling_plan plan ON plan.marketplace_id = c.marketplace_id
                    AND c.external_id = 'catalog:' || plan.code AND plan.band_quota > 0
                WHERE m.code IN ('wb', 'aliexpress') AND starts_with(c.external_id, 'catalog:')
                ORDER BY CASE m.code WHEN 'wb' THEN 0 ELSE 1 END, c.name
                """).query((row, index) -> new CatalogCategory(row.getString(1), row.getString(2), row.getString(3)))
                .list();
    }
}
