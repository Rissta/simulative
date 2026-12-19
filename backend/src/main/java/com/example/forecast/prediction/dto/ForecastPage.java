package com.example.forecast.prediction.dto;

import java.util.List;

public record ForecastPage(ForecastForm form, List<MarketOptions> markets, ForecastEstimate result,
                           String marketName, boolean descriptionPending, String error) {
    public boolean forecastReady() {
        return markets.stream().anyMatch(market -> market.ready() > 0);
    }
}
