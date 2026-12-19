package com.example.forecast.prediction.dto;

import java.util.List;

public record ForecastArtifact(String algorithm, List<ForecastSegment> segments, List<ForecastMetric> metrics,
                               int trainCards, int checkCards, List<String> descriptionMarkets,
                               List<String> demandDescriptionMarkets) {}
