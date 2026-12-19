package com.example.forecast.prediction;

import ai.catboost.CatBoostError;
import ai.catboost.CatBoostModel;
import com.example.forecast.prediction.dto.ForecastArtifact;
import com.example.forecast.prediction.dto.ForecastEstimate;
import com.example.forecast.prediction.dto.ForecastSegment;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.regex.Pattern;

final class ForecastModel implements AutoCloseable {
    private final CatBoostModel priceModel;
    private final CatBoostModel demandModel;
    private final LinkedHashMap<String, CategoryText> dictionaries = new LinkedHashMap<>(16, .75f, true);

    ForecastModel(CatBoostModel priceModel, CatBoostModel demandModel) {
        this.priceModel = priceModel;
        this.demandModel = demandModel;
    }

    private synchronized CategoryText dictionary(ForecastSegment segment) {
        var result = dictionaries.computeIfAbsent(segment.key(), key -> CategoryText.decode(segment.textModel()));
        if (dictionaries.size() > 8) dictionaries.pollFirstEntry();
        return result;
    }

    private static final Pattern WORD = Pattern.compile("[a-zа-я0-9]+");
    private static final Pattern DESCRIPTION_BREAK = Pattern.compile(
            "\\R+|(?<=[.!?…])\\s+", Pattern.UNICODE_CHARACTER_CLASS);
    private static final int DESCRIPTION_WORDS = 160;

    static ForecastModel load(byte[] price, byte[] demand) {
        try {
            CatBoostModel first = CatBoostModel.loadModel(price);
            try {
                return new ForecastModel(first, demand == null ? null : CatBoostModel.loadModel(demand));
            } catch (CatBoostError error) {
                first.close();
                throw error;
            }
        } catch (CatBoostError error) {
            throw new IllegalStateException("Не удалось загрузить модель CatBoost.", error);
        }
    }

    @Override
    public void close() {
        try (priceModel; demandModel) {
            // Release both native models, even if closing one of them fails.
        } catch (CatBoostError error) {
            throw new IllegalStateException("Ошибка при освобождении модели CatBoost.", error);
        }
    }

    static List<String> words(String text) {
        return words(text, 80);
    }

    private static List<String> words(String text, int limit) {
        var words = new ArrayList<String>();
        var matcher = WORD.matcher(text.toLowerCase(Locale.ROOT).replace('ё', 'е'));
        while (words.size() < limit && matcher.find()) {
            words.add(matcher.group());
        }
        return words;
    }

    static String descriptionText(String description) {
        var tokens = new ArrayList<String>();
        var seen = new HashSet<List<String>>();
        for (String block : DESCRIPTION_BREAK.split(description)) {
            var phrase = words(block, DESCRIPTION_WORDS);
            if (seen.add(phrase)) {
                tokens.addAll(phrase.subList(0, Math.min(phrase.size(), DESCRIPTION_WORDS - tokens.size())));
                if (tokens.size() == DESCRIPTION_WORDS) {
                    break;
                }
            }
        }
        return String.join(" ", tokens);
    }

    private static String[] texts(List<String> markets, String market, String title, String description) {
        if (markets.isEmpty()) {
            return new String[]{title};
        }
        return new String[]{title, markets.contains(market) ? description : ""};
    }

    ForecastEstimate predict(ForecastArtifact model, String selection, String title, String brand,
                             String description, BigDecimal offeredPrice) throws CatBoostError {
        ForecastSegment segment = model.segments().stream().filter(s -> s.key().equals(selection)).findFirst()
                .orElseThrow(() -> new IllegalArgumentException("Для выбранной категории пока нет обученной оценки."));
        String market = segment.marketplace();
        String[] categories = {segment.category(), brand.isBlank() ? "__missing__" : brand.strip().toLowerCase(Locale.ROOT)};
        String name = String.join(" ", words(title));
        String details = "wb".equals(market) ? descriptionText(description) : "";
        boolean localText = segment.textModel() != null;
        float[] numbers = localText ? dictionary(segment).features(title, brand.strip().toLowerCase(Locale.ROOT),
                model.descriptionMarkets().contains(market) ? details : "") : new float[0];
        String[] priceText = localText ? new String[0] : texts(model.descriptionMarkets(), market, name, details);
        double delta = priceModel.predict(numbers, categories, priceText, null).get(0, 0);
        double priceLog = segment.priceCenter() + delta;
        double price = Math.max(0.01, Math.expm1(Math.clamp(priceLog, 0, Math.log1p(1e10))));
        double demandPrice = offeredPrice == null ? price : offeredPrice.doubleValue();
        Double score = null;
        Double position = null;
        Long purchases = null;
        if (segment.demandReady() && demandModel != null) {
            float relativePrice = (float) Math.clamp(Math.log1p(demandPrice) - segment.priceCenter(), -2.5, 2.5);
            String[] demandText = localText ? new String[0] : texts(model.demandDescriptionMarkets(), market, name, details);
            var demandNumbers = Arrays.copyOf(numbers, numbers.length + 1);
            demandNumbers[numbers.length] = relativePrice;
            double signal = demandModel.predict(demandNumbers, categories, demandText, null).get(0, 0);
            score = Math.clamp((1 + signal) * 50, 0, 100);
            if (segment.demandQuantiles() != null && segment.demandQuantiles().length > 1) {
                position = percentile(signal, segment.demandQuantiles());
                if ("aliexpress".equals(market) && segment.purchaseCurve() != null) {
                    double logCount = interpolate(segment.purchaseCurve(), position);
                    purchases = Math.round(Math.expm1(logCount));
                }
            }
        }
        return new ForecastEstimate(segment, price, score, demandPrice, position, purchases);
    }

    static double percentile(double signal, double[] quantiles) {
        int left = 0;
        while (left < quantiles.length && quantiles[left] < signal) {
            left++;
        }
        double step = 100.0 / (quantiles.length - 1);
        if (left < quantiles.length && quantiles[left] == signal) {
            int right = left;
            while (right + 1 < quantiles.length && quantiles[right + 1] == signal) {
                right++;
            }
            return step * (left + right) / 2;
        }
        if (left == 0 || left == quantiles.length) {
            return left == 0 ? 0 : 100;
        }
        double fraction = (signal - quantiles[left - 1]) / (quantiles[left] - quantiles[left - 1]);
        return step * (left - 1 + fraction);
    }

    private static double interpolate(double[] curve, double percentile) {
        double index = Math.clamp(percentile * (curve.length - 1) / 100, 0, curve.length - 1);
        int left = (int) index;
        int right = (int) Math.ceil(index);
        return curve[left] + (index - left) * (curve[right] - curve[left]);
    }

}
