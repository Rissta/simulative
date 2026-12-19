package com.example.forecast.prediction;

import ai.catboost.CatBoostError;
import com.example.forecast.prediction.dto.CategoryOption;
import com.example.forecast.prediction.dto.ForecastEstimate;
import com.example.forecast.prediction.dto.ForecastForm;
import com.example.forecast.prediction.dto.ForecastPage;
import com.example.forecast.prediction.dto.ForecastSegment;
import com.example.forecast.prediction.dto.ForecastSummary;
import com.example.forecast.prediction.dto.MarketOptions;
import jakarta.annotation.PreDestroy;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.stream.Collectors;

@Service
public class ForecastService {
    private static final Logger LOG = LoggerFactory.getLogger(ForecastService.class);
    static final int DESCRIPTION_LIMIT = 4_000;

    private final ForecastRepository repository;
    private CurrentForecast cachedModel;

    ForecastService(ForecastRepository repository) {
        this.repository = repository;
    }

    ForecastPage form() {
        return page(new ForecastForm("", "", "", "", ""), current().orElse(null), null, null);
    }

    synchronized ForecastPage predict(ForecastForm submitted) {
        var input = new ForecastForm(submitted.selection(), submitted.title().strip(), submitted.brand().strip(),
                submitted.description().strip(), submitted.price());
        var model = current().orElse(null);
        ForecastEstimate result;
        try {
            if (model == null) {
                throw new IllegalArgumentException("Модель пока не обучена.");
            }
            if (input.title().length() > 500 || ForecastModel.words(input.title()).isEmpty() || input.brand().length() > 255) {
                throw new IllegalArgumentException("Укажите название товара до 500 символов и бренд до 255 символов.");
            }
            String description = input.description();
            if (description.codePointCount(0, description.length()) > DESCRIPTION_LIMIT) {
                throw new IllegalArgumentException("Сократите описание товара до " + DESCRIPTION_LIMIT + " символов.");
            }
            var price = offerPrice(input.price());
            result = model.model().predict(model.artifact(), input.selection(), input.title(), input.brand(), description, price);
        } catch (CatBoostError error) {
            LOG.error("Ошибка прогноза CatBoost", error);
            return page(input, model, null, "Не удалось рассчитать прогноз. Проверьте модель в админке.");
        } catch (IllegalArgumentException invalid) {
            return page(input, model, null, invalid.getMessage());
        }
        return page(input, model, result, null);
    }

    public Optional<ForecastSummary> summary() {
        return current().map(CurrentForecast::summary);
    }

    private synchronized Optional<CurrentForecast> current() {
        var trainedAt = repository.findTrainedAt();
        if (trainedAt.isEmpty()) {
            closeModel();
        } else if (cachedModel == null || !trainedAt.get().equals(cachedModel.trainedAt())) {
            var replacement = repository.findCurrentModel().orElse(null);
            closeModel();
            cachedModel = replacement;
        }
        return Optional.ofNullable(cachedModel);
    }

    @PreDestroy
    synchronized void closeModel() {
        if (cachedModel != null) {
            cachedModel.model().close();
            cachedModel = null;
        }
    }

    private ForecastPage page(ForecastForm input, CurrentForecast model, ForecastEstimate result, String error) {
        Set<String> ready = model == null ? Set.of() : model.artifact().segments().stream()
                .map(ForecastSegment::key).collect(Collectors.toSet());
        var options = new LinkedHashMap<String, List<CategoryOption>>();
        for (var category : repository.findCatalogCategories()) {
            String market = marketName(category.marketplace());
            options.computeIfAbsent(market, key -> new ArrayList<>())
                    .add(new CategoryOption(category.key(), category.name(), ready.contains(category.key())));
        }
        var markets = options.entrySet().stream()
                .map(entry -> new MarketOptions(entry.getKey(), entry.getValue(),
                        entry.getValue().stream().filter(CategoryOption::ready).count()))
                .toList();
        var form = new ForecastForm(ready.contains(input.selection()) ? input.selection() : "",
                input.title(), input.brand(), input.description(), input.price());
        String market = result == null ? null : result.segment().marketplace();
        boolean descriptionPending = market != null && !form.description().isBlank()
                && (!"wb".equals(market) || !model.artifact().descriptionMarkets().contains(market));
        return new ForecastPage(form, markets, result, market == null ? null : marketName(market),
                descriptionPending, error);
    }

    private static BigDecimal offerPrice(String value) {
        if (value.isBlank()) {
            return null;
        }
        if (!value.strip().matches("[0-9]{1,10}([.,][0-9]{1,2})?")) {
            throw new IllegalArgumentException("Введите цену в рублях с точностью до двух знаков.");
        }
        var price = new BigDecimal(value.strip().replace(',', '.'));
        if (price.signum() <= 0) {
            throw new IllegalArgumentException("Цена должна быть больше нуля.");
        }
        return price;
    }

    private static String marketName(String market) {
        return switch (market) {
            case "wb" -> "Wildberries";
            case "aliexpress" -> "AliExpress";
            default -> market;
        };
    }
}
