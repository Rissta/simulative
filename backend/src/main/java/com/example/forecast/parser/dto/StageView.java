package com.example.forecast.parser.dto;

public record StageView(String marketplace, boolean started, Integer exitCode,
                        Integer sourceHttpStatus, boolean stopped) {}
