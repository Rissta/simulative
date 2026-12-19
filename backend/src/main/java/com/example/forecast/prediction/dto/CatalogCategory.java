package com.example.forecast.prediction.dto;

public record CatalogCategory(String marketplace, String code, String name) {
    public String key() {
        return marketplace + ":" + code;
    }
}
