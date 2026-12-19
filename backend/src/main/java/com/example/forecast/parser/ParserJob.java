package com.example.forecast.parser;

import com.example.forecast.parser.dto.JobView;
import com.example.forecast.parser.dto.StageView;

import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayDeque;
import java.util.List;
import java.util.UUID;

// Доступ к состоянию задачи выполняется под монитором ParserJobs.
final class ParserJob {
    static final String COLLECT_ALL = "collect-all";
    static final String DESCRIPTIONS = "descriptions";
    /** Код парсера при паузе, установленной в ответ на ограничение витрины. */
    static final int SOURCE_PAUSED = 3;
    private static final int LOG_LINES = 160;

    final UUID id = UUID.randomUUID();
    final Instant startedAt = Instant.now();
    final String operation;
    final int target;
    final boolean withDescriptions;
    final List<Stage> stages;
    final Path upload;
    private final ArrayDeque<String> log = new ArrayDeque<>();
    Stage current;
    Process process;
    Integer exitCode;
    boolean stopping;

    ParserJob(String operation, int target, List<String> markets, boolean withDescriptions, Path upload) {
        this.operation = operation;
        this.target = target;
        this.withDescriptions = withDescriptions;
        this.stages = markets.stream().map(Stage::new).toList();
        this.upload = upload;
    }

    /** Возвращает исход очереди, учитывая паузу площадки и недобор квот. */
    int result() {
        if (stopping) {
            return 130;
        }
        if (stages.size() == 1) {
            return current == null || current.exitCode == null ? 1 : current.exitCode;
        }
        int result = 0;
        for (Stage stage : stages) {
            if (stage.exitCode == null || (stage.exitCode != 0 && stage.exitCode != 2 && stage.exitCode != SOURCE_PAUSED)) {
                return 1;
            }
            result = Math.max(result, stage.exitCode);
        }
        return result;
    }

    JobView snapshot() {
        Stage stage = current == null ? stages.getFirst() : current;
        return new JobView(
                id, stage.marketplace, operation, target, startedAt.toString(), exitCode, stopping, stage.sourceHttpStatus,
                List.copyOf(log), stages.stream().map(Stage::snapshot).toList()
        );
    }

    void appendLog(String line) {
        if (log.size() == LOG_LINES) {
            log.removeFirst();
        }
        log.addLast(line.length() > 2_000 ? line.substring(0, 2_000) + "…" : line);
    }

    static final class Stage {
        final String marketplace;
        boolean started;
        Integer exitCode;
        Integer sourceHttpStatus;
        boolean stopped;

        Stage(String marketplace) {
            this.marketplace = marketplace;
        }

        StageView snapshot() {
            return new StageView(marketplace, started, exitCode, sourceHttpStatus, stopped);
        }
    }
}
