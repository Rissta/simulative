const dashboard = document.querySelector("main");
const form = document.getElementById("parser-form");
const target = document.getElementById("target");
const descriptionLimit = document.getElementById("description-limit");
const withDescriptions = document.getElementById("with-descriptions");
const upload = document.getElementById("upload");
const uploadPanel = document.getElementById("upload-panel");
const error = document.getElementById("request-error");
const stop = document.getElementById("stop");
const jobStatus = document.getElementById("job-status");
const jobTime = document.getElementById("job-time");
const jobSpeed = document.getElementById("job-speed") ?? document.createElement("p");
if (!jobSpeed.isConnected) {
    jobSpeed.className = "job-status";
    jobTime.after(jobSpeed);
}
const jobStages = document.getElementById("job-stages");
const sourceIssue = document.getElementById("source-issue");
const sourceIssueTitle = document.getElementById("source-issue-title");
const sourceIssueDetail = document.getElementById("source-issue-detail");
const technicalLog = document.getElementById("technical-log");
const log = document.getElementById("job-log");
const quotaReport = document.getElementById("quota-report");
const bands = document.getElementById("quota-bands");
const modelStatus = document.getElementById("model-status");
const modelMetrics = document.getElementById("model-metrics");
const jobNames = {
    collect: "Сбор",
    "collect-all": "Сбор всех площадок",
    plan: "Подготовка плана",
    probe: "Проверка источника",
    status: "Чтение квот",
    train: "Обучение модели",
    descriptions: "Загрузка описаний",
    "probe-file": "Проверка файла",
    "import-page": "Импорт файла"
};
const marketNames = { wb: "Wildberries", aliexpress: "AliExpress" };
const SOURCE_PAUSED = 3;
const numbers = new Intl.NumberFormat("ru");
const dateTime = new Intl.DateTimeFormat("ru", { dateStyle: "short", timeStyle: "medium" });
const csrfHeader = document.querySelector('meta[name="csrf-header"]').content;
const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
let view = { job: null, quotas: {} };
let submitting = false;
let updatePending = false;
let renderedReport;
let renderedLogMode;
let renderedStages;
let renderedModel;

function marketplace() {
    return document.querySelector('input[name="marketplace"]:checked').value;
}

function showError(message) {
    error.textContent = message;
    error.hidden = !message;
}

async function request(url, body) {
    const options = body ? { method: "POST", body, headers: { [csrfHeader]: csrfToken } } : { cache: "no-store" };
    const response = await fetch(url, options);
    if (response.redirected) {
        window.location.reload();
        return null;
    }
    if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        if (response.status === 413) throw new Error("Выберите файл размером до 8 МБ.");
        throw new Error(detail.message || `Сервер вернул HTTP ${response.status}.`);
    }
    return response.json();
}

function renderQuotas() {
    const report = view.quotas[marketplace()];
    const shown = report?.limit === target.valueAsNumber ? report : null;
    quotaReport.hidden = !shown;
    const hint = document.getElementById("coverage-hint");
    hint.hidden = Boolean(shown);
    hint.textContent = report && !shown
        ? "Обновите статус после изменения цели."
        : "Обновите статус, чтобы загрузить данные из PostgreSQL.";
    if (!shown) return;
    const reportKey = JSON.stringify(shown);
    if (renderedReport === reportKey) return;
    renderedReport = reportKey;
    for (const [id, value] of Object.entries({ collected: shown.collected, goal: shown.target, missing: shown.missing })) {
        document.getElementById(id).textContent = numbers.format(value);
    }
    document.getElementById("quota-progress").value = shown.target ? 100 * shown.collected / shown.target : 0;
    const planned = shown.categories.length;
    const ready = shown.categories.filter(category => category.bands.length > 0);
    document.getElementById("quota-caption").textContent =
        `Категорий в плане · ${planned}. Диапазоны готовы для ${ready.length} из ${planned}.`;
    document.getElementById("quota-table").hidden = !shown.categories.length;
    document.getElementById("quota-empty").hidden = Boolean(shown.categories.length);
    const header = document.querySelector("#quota-table thead tr");
    const columns = ["Категория", ...(ready[0]?.bands.map((_, i) => "Диапазон " + (i + 1)) ?? ["Статус"])];
    header.replaceChildren(...columns.map(label => {
        const cell = document.createElement("th");
        cell.scope = "col";
        cell.textContent = label;
        return cell;
    }));
    const rows = shown.categories.map(category => {
        const row = document.createElement("tr");
        const name = document.createElement("th");
        name.scope = "row";
        name.textContent = category.name;
        row.append(name);
        if (!category.bands.length) {
            const pending = document.createElement("td");
            pending.colSpan = columns.length - 1;
            pending.textContent = "Ожидает расчёта диапазонов";
            row.append(pending);
        }
        for (const band of category.bands) {
            const cell = document.createElement("td");
            const price = document.createElement("span");
            price.textContent = `${band.label} ₽`;
            const count = document.createElement("strong");
            count.textContent = `${numbers.format(band.collected)} / ${numbers.format(band.target)}`;
            count.classList.toggle("filled", band.target > 0 && band.collected >= band.target);
            cell.append(price, count);
            row.append(cell);
        }
        return row;
    });
    bands.replaceChildren(...rows);
}

function stageStatus(stage, stopping) {
    if (stage.stopped) return stage.exitCode === null ? "Останавливается" : "Остановлено";
    if (!stage.started) return stopping ? "Пропущено" : "В очереди";
    if (stage.exitCode === null) return stage.sourceHttpStatus === 429 ? "Ожидает окончания паузы" : "Выполняется";
    if (stage.exitCode === 0) return "Завершено";
    if (stage.exitCode === 2) return "Есть незаполненные квоты";
    if (stage.exitCode === SOURCE_PAUSED) return "Сбор приостановлен · HTTP 429";
    if (stage.sourceHttpStatus === 429) return "Витрина ограничила запросы · HTTP 429";
    if (stage.sourceHttpStatus) return `Ошибка витрины · HTTP ${stage.sourceHttpStatus}`;
    return `Ошибка · код ${stage.exitCode}`;
}

function renderStages(job, allMarkets) {
    jobStages.hidden = !allMarkets;
    if (!allMarkets) return;
    const key = JSON.stringify([job.stages, job.stopping]);
    if (key === renderedStages) return;
    renderedStages = key;
    const rows = job.stages.map(stage => {
        const row = document.createElement("li");
        const name = document.createElement("strong");
        const result = document.createElement("span");
        name.textContent = marketNames[stage.marketplace];
        result.textContent = stageStatus(stage, job.stopping);
        row.classList.toggle("running", stage.started && stage.exitCode === null);
        row.append(name, result);
        return row;
    });
    jobStages.replaceChildren(...rows);
}

function renderModel() {
    if (view.model === undefined) return;
    const report = view.model;
    const key = report?.trainedAt ?? "";
    if (key === renderedModel) return;
    renderedModel = key;
    modelMetrics.hidden = !report;
    if (!report) {
        modelStatus.textContent = "Модель ещё не обучена.";
        modelMetrics.replaceChildren();
        return;
    }
    modelStatus.textContent = `Обучена ${dateTime.format(new Date(report.trainedAt))} · ${numbers.format(report.trainCards)} карточек, проверка на ${numbers.format(report.checkCards)} карточках.`;
    const descriptionMarkets = (report.descriptionMarkets ?? []).map(code => marketNames[code]);
    if (descriptionMarkets.length) {
        modelStatus.textContent += ` Учитывает описания · ${descriptionMarkets.join(", ")}.`;
    }
    const rows = report.metrics.map(metric => {
        const row = document.createElement("li");
        const prices = `MAE цены ${numbers.format(metric.priceMae)} ₽ (медиана категории: ${numbers.format(metric.baselinePriceMae)} ₽)`;
        const demand = metric.demandMae === null ? "" : ` · MAE индекса ${numbers.format(metric.demandMae)} из 100`;
        const purchases = metric.purchasesMae == null ? "" : ` · MAE счётчика «купили» ${numbers.format(metric.purchasesMae)} (медиана категории: ${numbers.format(metric.baselinePurchasesMae)})`;
        row.textContent = `${marketNames[metric.marketplace]} · ${prices}${demand}${purchases}`;
        return row;
    });
    modelMetrics.replaceChildren(...rows);
}

function collectionSpeed(job, quotas) {
    if (!job || job.exitCode !== null || job.stopping || !["collect", "collect-all"].includes(job.operation)) return "";
    const report = quotas[job.marketplace];
    if (!report || report.limit !== job.target || report.cardsPerSecond == null) return "";
    const rate = report.cardsPerSecond;
    const speed = rate > 0 && rate < 0.1 ? "< 0,1" : numbers.format(Math.round(rate * 10) / 10);
    const label = `${marketNames[job.marketplace]} · ${speed} карт./с`;
    if (!rate || !report.missing) return label;
    const minutes = Math.ceil(report.missing / rate / 60);
    const hours = Math.floor(minutes / 60);
    const duration = [hours && `${hours} ч`, minutes % 60 && `${minutes % 60} мин`].filter(Boolean).join(" ");
    return `${label} · до квоты примерно ${duration}`;
}

function renderJob() {
    const job = view.job;
    jobSpeed.textContent = collectionSpeed(job, view.quotas);
    jobSpeed.hidden = !jobSpeed.textContent;
    const running = Boolean(job && job.exitCode === null);
    for (const button of form.querySelectorAll("button")) button.disabled = running || submitting;
    stop.disabled = !running || job.stopping || submitting;
    if (!job) return;
    const allMarkets = job.operation === "collect-all";
    stop.textContent = allMarkets ? "Остановить очередь" : "Остановить";
    const market = marketNames[job.marketplace];
    const siteRejectsRequest = job.sourceHttpStatus === 401 || job.sourceHttpStatus === 403;
    const sourcePaused = job.exitCode === SOURCE_PAUSED;
    const siteLimitsRequests = job.sourceHttpStatus === 429 || sourcePaused;
    const sourceWaiting = running && siteLimitsRequests;
    const sourceBlocked = !allMarkets && !job.stopping
        && (sourceWaiting || sourcePaused || (job.exitCode === 1 && (siteRejectsRequest || siteLimitsRequests)));
    const summary = running && job.stopping ? "Останавливается"
        : job.stopping ? "Остановлено"
        : sourceWaiting ? `Ожидает окончания паузы ${market}`
        : running ? "Выполняется"
        : job.exitCode === 0 ? "Завершено"
        : job.exitCode === 2 ? (job.operation.startsWith("probe") ? "Подходящих карточек нет" : "Квоты заполнены частично")
        : sourcePaused ? (allMarkets ? "Сбор частично приостановлен" : "Сбор приостановлен")
        : sourceBlocked ? (siteLimitsRequests ? "Ограничение запросов · HTTP 429" : "Витрина недоступна")
        : allMarkets ? "Завершено с ошибками"
        : `Ошибка · код ${job.exitCode}`;
    const statusText = [allMarkets || job.operation === "train" ? null : market, jobNames[job.operation], summary]
        .filter(Boolean).join(" · ");
    if (jobStatus.textContent !== statusText) jobStatus.textContent = statusText;
    jobStatus.classList.toggle("failed", job.exitCode !== null && ![0, 2, SOURCE_PAUSED].includes(job.exitCode)
        && !job.stopping);
    jobTime.hidden = false;
    jobTime.textContent = `Начало задачи · ${dateTime.format(new Date(job.startedAt))}`;
    renderStages(job, allMarkets);

    sourceIssue.hidden = !sourceBlocked;
    const logMode = `${job.id}:${sourceBlocked}:${sourceWaiting}`;
    if (renderedLogMode !== logMode) {
        renderedLogMode = logMode;
        if (sourceBlocked) {
            sourceIssueTitle.textContent = siteLimitsRequests
                ? `${market} ограничил запросы`
                : `${market} отклонил запрос`;
            sourceIssueDetail.textContent = sourceWaiting
                ? "Запуск начнётся автоматически после окончания паузы. Срок указан в журнале."
                : siteLimitsRequests
                ? "Сбор приостановлен. Уже сохранённые карточки остаются в базе. Срок паузы, если он известен, показан в журнале."
                : "Витрина прервала выдачу. Сохранённый JSON можно проверить и импортировать через форму загрузки.";
        }
        technicalLog.open = !sourceBlocked || siteLimitsRequests;
    }

    const text = job.log.join("\n") || (running ? "Ожидаем вывод Python…" : "Команда завершилась.");
    if (text !== log.textContent) {
        const follow = log.scrollTop + log.clientHeight >= log.scrollHeight - 8;
        log.textContent = text;
        if (follow) log.scrollTop = log.scrollHeight;
    }
}

function render() {
    uploadPanel.hidden = marketplace() === "wb";
    document.getElementById("descriptions-panel").hidden = marketplace() !== "wb";
    renderQuotas();
    renderModel();
    renderJob();
}

async function refresh() {
    if (submitting || updatePending) return;
    updatePending = true;
    try {
        const next = await request(dashboard.dataset.state);
        if (next && !submitting) {
            view = next;
            render();
        }
    } catch (failure) {
        showError(failure.message);
    } finally {
        updatePending = false;
    }
}

async function submit(url, data) {
    if (submitting) return;
    submitting = true;
    showError("");
    renderJob();
    try {
        const next = await request(url, data);
        if (next) view = next;
    } catch (failure) {
        showError(failure.message);
    } finally {
        submitting = false;
        render();
        refresh();
    }
}

function start(operation) {
    const data = new FormData();
    const loadDescriptions = operation === "descriptions";
    data.set("marketplace", marketplace());
    data.set("operation", operation);
    data.set("withDescriptions", withDescriptions.checked);
    if (loadDescriptions) {
        if (!descriptionLimit.value || !descriptionLimit.reportValidity()) {
            showError(`Укажите число карточек от 1 до ${descriptionLimit.max}.`);
            return;
        }
        data.set("target", descriptionLimit.value);
    } else {
        data.set("target", operation === "train" ? target.defaultValue : target.value);
    }
    if (operation === "probe-file" || operation === "import-page") {
        const file = upload.files[0];
        if (!file || file.size === 0 || file.size > 8 * 1024 * 1024) {
            showError("Выберите непустой файл размером до 8 МБ.");
            return;
        }
        data.set("file", file);
    }
    submit(dashboard.dataset.run, data);
}

form.addEventListener("submit", event => {
    event.preventDefault();
    start(event.submitter?.value || "status");
});
stop.addEventListener("click", () => submit(dashboard.dataset.stop, new URLSearchParams({ id: view.job.id })));
target.addEventListener("input", render);
for (const market of document.querySelectorAll('input[name="marketplace"]')) {
    market.addEventListener("change", () => {
        upload.value = "";
        render();
    });
}
refresh().then(() => {
    if (!view.job && !view.quotas[marketplace()] && !error.textContent) start("status");
});
setInterval(refresh, 1500);
