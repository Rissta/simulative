package com.example.forecast.parser.dto;

/** Текущий HTTP-статус витрины. После окончания ожидания парсер передаёт null. */
public record SourceFailure(Integer sourceHttpStatus) {}
