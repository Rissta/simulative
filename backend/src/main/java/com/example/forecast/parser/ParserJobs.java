package com.example.forecast.parser;

import com.example.forecast.parser.ParserJob.Stage;
import com.example.forecast.parser.dto.JobsView;
import com.example.forecast.parser.dto.Quotas;
import com.example.forecast.parser.dto.SourceFailure;
import jakarta.annotation.PreDestroy;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.ObjectMapper;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import static com.example.forecast.parser.ParserJob.COLLECT_ALL;
import static com.example.forecast.parser.ParserJob.DESCRIPTIONS;

@Service
class ParserJobs {
    static final int DEFAULT_TARGET = 400_000;
    private static final List<String> MARKET_ORDER = List.of("wb", "aliexpress");
    static final int MAX_DESCRIPTION_BATCH = 5_000;
    private static final Set<String> COMMANDS = Set.of(
            "probe", "collect", COLLECT_ALL, "plan", "status", "probe-file", "import-page", "train", DESCRIPTIONS
    );

    private final ObjectMapper json;
    private final PythonProcess pythonProcess;
    private final Map<String, Quotas> quotas = new HashMap<>();
    private ParserJob job;

    ParserJobs(ObjectMapper json, PythonProcess pythonProcess) {
        this.json = json;
        this.pythonProcess = pythonProcess;
    }

    synchronized JobsView start(String marketplace, String operation, int target, boolean withDescriptions,
                                MultipartFile upload) throws IOException {
        if (!MARKET_ORDER.contains(marketplace) || !COMMANDS.contains(operation) || target <= 0) {
            throw new IllegalArgumentException("Проверьте площадку, действие и количество товаров.");
        }
        if (DESCRIPTIONS.equals(operation) && target > MAX_DESCRIPTION_BATCH) {
            throw new IllegalArgumentException("Для загрузки описаний укажите от 1 до "
                    + MAX_DESCRIPTION_BATCH + " карточек.");
        }
        if (DESCRIPTIONS.equals(operation) && !"wb".equals(marketplace)) {
            throw new IllegalArgumentException("Загрузка описаний доступна для Wildberries.");
        }
        boolean usesFile = operation.equals("probe-file") || operation.equals("import-page");
        if (usesFile && ("wb".equals(marketplace) || upload == null || upload.isEmpty())) {
            throw new IllegalArgumentException("Выберите файл с ответом AliExpress.");
        }
        if (job != null && job.exitCode == null) {
            throw new IllegalStateException("Дождитесь завершения текущей задачи или остановите её.");
        }
        var runtime = pythonProcess.resolve();
        Path file = null;
        try {
            if (usesFile) {
                file = Files.createTempFile("forecast-catalog-", ".json");
                try (var input = upload.getInputStream()) {
                    Files.copy(input, file, StandardCopyOption.REPLACE_EXISTING);
                }
            }
            List<String> markets = operation.equals(COLLECT_ALL) ? MARKET_ORDER : List.of(marketplace);
            ParserJob started = new ParserJob(operation, target, markets, withDescriptions, file);
            job = started;
            Thread.startVirtualThread(() -> runStages(started, runtime));
            return view();
        } catch (IOException | RuntimeException failure) {
            deleteUpload(file);
            throw failure;
        }
    }

    synchronized JobsView view() {
        return new JobsView(job == null ? null : job.snapshot(), Map.copyOf(quotas));
    }

    synchronized JobsView stop(UUID id) {
        if (job != null && job.id.equals(id) && job.exitCode == null) {
            cancel(job);
        }
        return view();
    }

    @PreDestroy
    synchronized void shutdown() {
        if (job != null && job.exitCode == null) {
            cancel(job);
        }
    }

    private void cancel(ParserJob active) {
        active.stopping = true;
        if (active.process != null && active.process.isAlive()) {
            active.current.stopped = true;
            PythonProcess.terminate(active.process);
        }
    }

    private void runStages(ParserJob active, PythonProcess.RuntimePaths runtime) {
        try {
            for (Stage stage : active.stages) {
                Process process;
                synchronized (this) {
                    if (active.stopping) {
                        break;
                    }
                    active.current = stage;
                    stage.started = true;
                    if (active.operation.equals(COLLECT_ALL)) {
                        active.appendLog("Запуск сбора · " + stage.marketplace);
                    }
                    try {
                        process = pythonProcess.start(active, stage, runtime);
                        active.process = process;
                    } catch (IOException failure) {
                        active.appendLog("Не удалось запустить Python: " + failure.getMessage());
                        stage.exitCode = 1;
                        continue;
                    }
                }
                int exitCode = readProcess(active, stage, process);
                synchronized (this) {
                    stage.exitCode = exitCode;
                    active.process = null;
                }
            }
        } finally {
            deleteUpload(active.upload);
            synchronized (this) {
                active.exitCode = active.result();
            }
        }
    }

    private int readProcess(ParserJob active, Stage stage, Process process) {
        try {
            process.getOutputStream().close();
            try (var reader = new BufferedReader(new InputStreamReader(
                    process.getInputStream(), StandardCharsets.UTF_8))) {
                String line;
                while ((line = reader.readLine()) != null) {
                    receive(active, stage, line);
                }
            }
            return process.waitFor();
        } catch (IOException failure) {
            receive(active, stage, "Не удалось прочитать вывод Python.");
            PythonProcess.terminate(process);
            process.onExit().join();
            return 1;
        } catch (InterruptedException interrupted) {
            synchronized (this) {
                cancel(active);
            }
            Thread.currentThread().interrupt();
            return 130;
        }
    }

    private synchronized void receive(ParserJob active, Stage stage, String line) {
        if (line.startsWith("{\"sourceHttpStatus\":")) {
            try {
                stage.sourceHttpStatus = json.readValue(line, SourceFailure.class).sourceHttpStatus();
                return;
            } catch (JacksonException invalidStatus) {
                line = "Не удалось прочитать HTTP-статус витрины.";
            }
        } else if (line.startsWith("{\"marketplace\":")) {
            try {
                Quotas data = json.readValue(line, Quotas.class);
                if (stage.marketplace.equals(data.marketplace()) && active.target == data.limit()) {
                    quotas.put(data.marketplace(), data);
                    return;
                }
            } catch (JacksonException invalidReport) {
                line = "Не удалось разобрать отчёт по квотам.";
            }
        }
        active.appendLog(line);
    }

    private static void deleteUpload(Path file) {
        if (file != null) {
            try {
                Files.deleteIfExists(file);
            } catch (IOException ignored) {
                file.toFile().deleteOnExit();
            }
        }
    }

}
