package com.example.forecast.parser;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static com.example.forecast.parser.ParserJob.COLLECT_ALL;
import static com.example.forecast.parser.ParserJob.DESCRIPTIONS;

@Component
class PythonProcess {
    private final String parserDirectory;
    private final String pythonExecutable;
    private final String databaseUrl;
    private final String databaseUser;
    private final String databasePassword;

    PythonProcess(
            @Value("${forecast.parser.directory:}") String parserDirectory,
            @Value("${forecast.parser.python:}") String pythonExecutable,
            @Value("${spring.datasource.url:}") String databaseUrl,
            @Value("${spring.datasource.username:}") String databaseUser,
            @Value("${spring.datasource.password:}") String databasePassword
    ) {
        this.parserDirectory = parserDirectory;
        this.pythonExecutable = pythonExecutable;
        this.databaseUrl = databaseUrl;
        this.databaseUser = databaseUser;
        this.databasePassword = databasePassword;
    }

    RuntimePaths resolve() throws IOException {
        Path directory = findDirectory();
        return new RuntimePaths(directory, findPython(directory));
    }

    private Path findDirectory() throws IOException {
        if (!parserDirectory.isBlank()) {
            Path directory = Path.of(parserDirectory).toAbsolutePath().normalize();
            if (Files.isRegularFile(directory.resolve("main.py"))) {
                return directory;
            }
        } else {
            for (Path parent = Path.of("").toAbsolutePath(); parent != null; parent = parent.getParent()) {
                Path directory = parent.resolve("python/parser");
                if (Files.isRegularFile(directory.resolve("main.py"))) {
                    return directory;
                }
            }
        }
        throw new IOException("Не найден parser/main.py. Укажите каталог в FORECAST_PARSER_DIR.");
    }

    private Path findPython(Path directory) throws IOException {
        if (!pythonExecutable.isBlank()) {
            Path path = Path.of(pythonExecutable).toAbsolutePath().normalize();
            if (Files.isRegularFile(path)) {
                return path;
            }
        } else {
            for (String relative : List.of(".venv/Scripts/python.exe", ".venv/bin/python")) {
                Path path = directory.resolve(relative);
                if (Files.isRegularFile(path)) {
                    return path;
                }
            }
        }
        throw new IOException("Не найден Python парсера. Создайте .venv или укажите FORECAST_PARSER_PYTHON.");
    }

    Process start(ParserJob active, ParserJob.Stage stage, RuntimePaths runtime) throws IOException {
        String command = switch (active.operation) {
            case COLLECT_ALL -> "collect";
            case "probe-file" -> "probe";
            default -> active.operation;
        };
        List<String> args = new ArrayList<>(List.of(runtime.python().toString(), "-u", "main.py", command));
        if (command.equals(DESCRIPTIONS)) {
            args.addAll(List.of("--marketplace", stage.marketplace, "--json",
                    "--limit", Integer.toString(active.target)));
        } else if (!command.equals("train")) {
            args.addAll(List.of("--marketplace", stage.marketplace, "--target", Integer.toString(active.target), "--json"));
        }
        if (command.equals("collect") && !active.withDescriptions) {
            args.add("--without-descriptions");
        }
        if (active.upload != null) {
            if (active.operation.equals("probe-file")) {
                args.add("--file");
            }
            args.add(active.upload.toString());
        }
        var builder = new ProcessBuilder(args).directory(runtime.directory().toFile()).redirectErrorStream(true);
        Map<String, String> env = builder.environment();
        env.put("PYTHONIOENCODING", "utf-8");
        if (databaseUrl.startsWith("jdbc:postgresql://")) {
            env.put("DATABASE_URL", databaseUrl.substring("jdbc:".length()));
            env.put("PGUSER", databaseUser);
            env.put("PGPASSWORD", databasePassword);
        }
        return builder.start();
    }

    static void terminate(Process process) {
        List<ProcessHandle> children = process.descendants().toList();
        process.destroyForcibly();
        children.forEach(ProcessHandle::destroyForcibly);
    }

    record RuntimePaths(Path directory, Path python) {}
}
