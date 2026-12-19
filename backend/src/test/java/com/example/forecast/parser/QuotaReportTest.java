package com.example.forecast.parser;

import com.example.forecast.parser.dto.Quotas;
import com.example.forecast.parser.dto.SourceFailure;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.ObjectMapper;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

class QuotaReportTest {
    private final ObjectMapper json = new ObjectMapper();

    /** Статус HTTP 429 можно сбросить, когда отложенный сбор начинается. */
    @Test
    void acceptsClearedSourceStatus() {
        assertEquals(429, json.readValue("{\"sourceHttpStatus\":429}", SourceFailure.class).sourceHttpStatus());
        assertNull(json.readValue("{\"sourceHttpStatus\":null}", SourceFailure.class).sourceHttpStatus());
    }

    @Test
    void acceptsLiveAndSavedReports() {
        String report = """
                {"marketplace":"wb","limit":3000,"target":3000,"collected":50,"added":25,"missing":2950,
                 "cardsPerSecond":2.5,"categories":[{"name":"Тест","bands":[{"label":"< 100","collected":50,"target":300}]}]}
                """;
        Quotas live = json.readValue(report, Quotas.class);
        assertEquals(2.5, live.cardsPerSecond());
        assertEquals(50, live.categories().getFirst().bands().getFirst().collected());
        assertEquals(live, json.readValue(json.writeValueAsString(live), Quotas.class));
        assertNull(json.readValue(report.replace("\"cardsPerSecond\":2.5,", ""), Quotas.class).cardsPerSecond());
    }
}
