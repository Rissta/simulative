package com.example.forecast.parser.dto;

import java.util.List;

public record Quotas(String marketplace, int limit, int target, int collected, int added, int missing,
                     List<CategoryQuotas> categories, Double cardsPerSecond) {}
