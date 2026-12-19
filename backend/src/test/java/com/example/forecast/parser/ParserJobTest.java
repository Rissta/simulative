package com.example.forecast.parser;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

/** Проверяет итог очереди для недобора, паузы витрины и ошибки. */
class ParserJobTest {
    /** Пауза одной площадки при сохранённом недоборе другой видна как пауза всей очереди. */
    @Test
    void reportsPauseOfOneMarketplace() {
        var job = new ParserJob(ParserJob.COLLECT_ALL, 400_000, List.of("wb", "aliexpress"), true, null);
        job.stages.getFirst().exitCode = 2;
        job.stages.getLast().exitCode = ParserJob.SOURCE_PAUSED;

        assertEquals(ParserJob.SOURCE_PAUSED, job.result());
    }

    /** Реальная ошибка одной площадки учитывается даже при паузе другой. */
    @Test
    void reportsErrorAlongsidePause() {
        var job = new ParserJob(ParserJob.COLLECT_ALL, 400_000, List.of("wb", "aliexpress"), true, null);
        job.stages.getFirst().exitCode = 1;
        job.stages.getLast().exitCode = ParserJob.SOURCE_PAUSED;

        assertEquals(1, job.result());
    }
}
