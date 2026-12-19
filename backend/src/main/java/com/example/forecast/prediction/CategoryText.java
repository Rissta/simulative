package com.example.forecast.prediction;

import tools.jackson.databind.ObjectMapper;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.zip.GZIPInputStream;

/** Reproduces training/text_features.py for a single category. */
record CategoryText(double priceBias, double demandBias, Map<String, double[]> titles,
                    Map<String, double[]> brands, Map<String, double[]> descriptions) {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final Pattern MEASURE = Pattern.compile("(?<![0-9])([0-9]{1,6}(?:[.,][0-9]{1,3})?) *([а-яa-z]+)");

    static CategoryText decode(String encoded) {
        try (var stream = new GZIPInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(encoded)))) {
            return JSON.readValue(stream, CategoryText.class);
        } catch (IOException e) {
            throw new IllegalStateException("Не удалось распаковать словарь категории.", e);
        }
    }

    private static Set<String> terms(List<String> words) {
        var terms = new HashSet<>(words);
        for (int i = 0; i < words.size(); i++) {
            var word = words.get(i);
            if (i > 0) terms.add(words.get(i - 1) + " " + word);
            if (word.length() >= 4) {
                for (int j = 0; j + 3 <= word.length(); j++) terms.add("#" + word.substring(j, j + 3));
            }
        }
        return terms;
    }

    private static void accumulate(double[] result, int block, Map<String, double[]> weights,
                                   Set<String> terms, double scale) {
        double sum = 0, price = 0, demand = 0;
        for (String term : terms) {
            var w = weights.get(term);
            if (w == null) continue;
            sum += w[0] * w[0];
            price += w[0] * w[1];
            demand += w[0] * w[2];
        }
        if (sum == 0) return;
        double factor = scale / Math.sqrt(sum);
        result[block] = price * factor;
        result[4 + block] = demand * factor;
        result[0] += result[block];
        result[4] += result[4 + block];
    }

    float[] features(String title, String brand, String details) {
        var names = ForecastModel.words(title);
        var description = details.isEmpty() ? List.<String>of() : List.of(details.split(" "));
        double[] scores = {priceBias, 0, 0, 0, demandBias, 0, 0, 0};
        accumulate(scores, 1, titles, terms(names), 1);
        accumulate(scores, 2, brands, Set.of(brand), .65);
        accumulate(scores, 3, descriptions, new HashSet<>(description), .85);
        var features = new float[17];
        for (int i = 0; i < scores.length; i++) {
            features[i] = (float) (Math.rint(scores[i] * 1_000_000) / 1_000_000);
        }
        features[8] = names.size();
        features[9] = description.size();
        features[10] = brand.isEmpty() ? 0 : 1;
        var matcher = MEASURE.matcher(title.toLowerCase(Locale.ROOT));
        while (matcher.find()) {
            double n = Double.parseDouble(matcher.group(1).replace(',', '.'));
            switch (matcher.group(2)) {
                case "г", "гр", "g" -> features[11] = Math.max(features[11], (float) n);
                case "кг", "kg" -> features[11] = Math.max(features[11], (float) (1000*n));
                case "мл", "ml" -> features[12] = Math.max(features[12], (float) n);
                case "л", "l" -> features[12] = Math.max(features[12], (float) (1000*n));
                case "гб", "gb" -> features[13] = Math.max(features[13], (float) n);
                case "тб", "tb" -> features[13] = Math.max(features[13], (float) (1024*n));
                case "мм", "mm" -> features[14] = Math.max(features[14], (float) n);
                case "см", "cm" -> features[14] = Math.max(features[14], (float) (10*n));
                case "м" -> features[14] = Math.max(features[14], (float) (1000*n));
                case "шт", "штук", "pcs" -> features[15] = Math.max(features[15], (float) n);
                case "вт", "w" -> features[16] = Math.max(features[16], (float) n);
                case "квт", "kw" -> features[16] = Math.max(features[16], (float) (1000*n));
            }
        }
        return features;
    }
}
