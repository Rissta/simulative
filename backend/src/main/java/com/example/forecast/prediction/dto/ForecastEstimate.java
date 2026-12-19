package com.example.forecast.prediction.dto;

public record ForecastEstimate(ForecastSegment segment, double price, Double demandScore, double demandPrice,
                               Double demandPosition, Long purchases) {}
