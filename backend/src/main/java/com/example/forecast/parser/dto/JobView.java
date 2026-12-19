package com.example.forecast.parser.dto;

import java.util.List;
import java.util.UUID;

public record JobView(UUID id, String marketplace, String operation, int target, String startedAt,
                      Integer exitCode, boolean stopping, Integer sourceHttpStatus,
                      List<String> log, List<StageView> stages) {}
