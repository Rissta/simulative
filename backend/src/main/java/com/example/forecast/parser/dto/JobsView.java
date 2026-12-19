package com.example.forecast.parser.dto;

import java.util.Map;

public record JobsView(JobView job, Map<String, Quotas> quotas) {}
