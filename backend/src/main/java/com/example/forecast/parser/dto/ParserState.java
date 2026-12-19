package com.example.forecast.parser.dto;

import com.example.forecast.prediction.dto.ForecastSummary;

import java.util.Map;

public record ParserState(JobView job, Map<String, Quotas> quotas, ForecastSummary model) {}
