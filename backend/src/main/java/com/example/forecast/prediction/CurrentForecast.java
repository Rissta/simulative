package com.example.forecast.prediction;

import com.example.forecast.prediction.dto.ForecastArtifact;
import com.example.forecast.prediction.dto.ForecastSummary;

import java.time.OffsetDateTime;

record CurrentForecast(OffsetDateTime trainedAt, ForecastArtifact artifact, ForecastModel model) {
    ForecastSummary summary() {
        return new ForecastSummary(trainedAt.toInstant().toString(), artifact.trainCards(), artifact.checkCards(),
                artifact.metrics(), artifact.descriptionMarkets());
    }
}
