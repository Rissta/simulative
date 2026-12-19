package com.example.forecast.parser.dto;

import java.util.List;

public record CategoryQuotas(String name, List<QuotaBand> bands) {}
