package com.example.forecast.prediction.dto;

public record ForecastSegment(String marketplace, String category, String categoryName, double priceCenter,
                              double minPrice, double maxPrice, boolean demandReady, int cards, int demandLabels,
                              double[] purchaseCurve, double[] demandQuantiles, String textModel) {
    public String key() {
        return marketplace + ":" + category;
    }
}
