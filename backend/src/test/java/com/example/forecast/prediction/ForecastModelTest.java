package com.example.forecast.prediction;

import ai.catboost.CatBoostError;
import ai.catboost.CatBoostModel;
import ai.catboost.CatBoostPredictions;
import com.example.forecast.prediction.dto.ForecastArtifact;
import com.example.forecast.prediction.dto.ForecastSegment;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class ForecastModelTest {
    @Test
    void categoryTextCombinesOnlyKnownTermsAndConvertsUnits() {
        var dictionary = new CategoryText(.1, -.2, Map.of("чай", new double[]{2, .5, 0}),
                Map.of("марка", new double[]{1, 0, 1}), Map.of("лист", new double[]{3, 1, 0}));
        float[] features = dictionary.features("Чай 0,5 кг 1л 1ТБ 20см 3шт 2.5кВт", "марка", "лист лист");
        assertArrayEquals(new float[]{1.45f, .5f, 0, .85f, .45f, 0, .65f, 0,
                10, 2, 1, 500, 1000, 1024, 200, 3, 2500}, features, .00001f);
    }

    private static final double[] QUANTILES = {-1, -0.5, 0, 0.5, 1};

    @Test
    void normalizesTextAndDropsRepeatedSentencesBeforeTruncation() {
        String last = "Лёгкая ткань для праздника!";
        String repeated = "Короткая фата\n" + last + ("\n\n" + last).repeat(4) + " " + last.toUpperCase();
        assertEquals("короткая фата легкая ткань для праздника", ForecastModel.descriptionText(repeated));
        assertEquals(160, ForecastModel.descriptionText("слово ".repeat(200)).split(" ").length);
        assertEquals(List.of("елка", "2026"), ForecastModel.words("Ёлка-2026"));
    }

    private static CatBoostPredictions prediction(double value) {
        var result = mock(CatBoostPredictions.class);
        when(result.get(0, 0)).thenReturn(value);
        return result;
    }

    private ForecastArtifact artifact(String market, boolean demand, double[] curve) {
        var segment = new ForecastSegment(market, "demo", "Demo", Math.log1p(100), 1, 200, demand,
                45, demand ? 45 : 0, curve, QUANTILES, null);
        return new ForecastArtifact("catboost", List.of(segment), List.of(), 40, 5, List.of("wb"), List.of());
    }

    @Test
    void onlyDemandGetsOfferedPrice() throws CatBoostError {
        var price = mock(CatBoostModel.class);
        var demand = mock(CatBoostModel.class);
        var categories = new String[]{"demo", "марка"};
        when(price.predict(new float[0], categories, new String[]{"товар", "теплый хлопок"}, null))
                .thenAnswer(call -> prediction(0));
        when(demand.predict(new float[]{2.5f}, categories, new String[]{"товар"}, null))
                .thenAnswer(call -> prediction(0.5));
        var model = new ForecastModel(price, demand);
        var result = model.predict(artifact("wb", true, null), "wb:demo", "Товар", "Марка",
                "Тёплый хлопок", BigDecimal.valueOf(5000));
        assertEquals(100, result.price(), 1e-8);
        assertEquals(5000, result.demandPrice());
        assertEquals(75, result.demandScore());
        assertNull(result.purchases());
    }

    @Test
    void aliUsesEmptyDescriptionAndEstimatedPriceAndCalibratesPurchases() throws CatBoostError {
        var price = mock(CatBoostModel.class);
        var demand = mock(CatBoostModel.class);
        String[] categories = {"demo", "__missing__"};
        when(price.predict(new float[0], categories, new String[]{"товар", ""}, null))
                .thenAnswer(call -> prediction(0));
        when(demand.predict(new float[]{0}, categories, new String[]{"товар"}, null))
                .thenAnswer(call -> prediction(-0.75));
        var curve = new double[]{Math.log1p(7), Math.log1p(9), Math.log1p(20), Math.log1p(40), Math.log1p(100)};
        var result = new ForecastModel(price, demand).predict(artifact("aliexpress", true, curve),
                "aliexpress:demo", "Товар", "", "Новое описание", null);
        assertEquals(result.price(), result.demandPrice());
        assertEquals(12.5, result.demandPosition());
        assertEquals(8L, result.purchases());
        assertEquals(50, ForecastModel.percentile(0, new double[]{0, 0, 0}));
    }

    @Test
    void priceOnlyModelClosesWithoutDemandModel() throws CatBoostError {
        var price = mock(CatBoostModel.class);
        when(price.predict(new float[0], new String[]{"demo", "__missing__"}, new String[]{"товар", ""}, null))
                .thenAnswer(call -> prediction(0));
        try (var model = new ForecastModel(price, null)) {
            var result = model.predict(artifact("wb", false, null), "wb:demo", "Товар", "", "", null);
            assertNull(result.demandScore());
            assertThrows(IllegalArgumentException.class,
                    () -> model.predict(artifact("wb", false, null), "wb:other", "Товар", "", "", null));
        }
        verify(price).close();
    }
}
