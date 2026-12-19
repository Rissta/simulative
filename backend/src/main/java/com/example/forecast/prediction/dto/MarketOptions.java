package com.example.forecast.prediction.dto;

import java.util.List;

public record MarketOptions(String name, List<CategoryOption> categories, long ready) {}
