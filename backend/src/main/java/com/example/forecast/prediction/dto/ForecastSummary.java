package com.example.forecast.prediction.dto;

import java.util.List;

public record ForecastSummary(String trainedAt, int trainCards, int checkCards,
                              List<ForecastMetric> metrics, List<String> descriptionMarkets) {}
