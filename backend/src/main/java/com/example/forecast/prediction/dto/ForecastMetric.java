package com.example.forecast.prediction.dto;

public record ForecastMetric(String marketplace, int priceCount, int demandCount,
                             double priceMae, double baselinePriceMae, Double demandMae,
                             Double baselineDemandMae, Double purchasesMae, Double baselinePurchasesMae) {}
