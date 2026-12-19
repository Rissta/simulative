import base64
import gzip
import json
import unittest

import numpy as np
from catboost import CatBoostRegressor

from training.model import fit, predict_batches
from training.text_features import category_features, measurements, stacked_samples

from training.dataset import (
    MIN_CHECK, MIN_TRAIN, Card,
    demand_label, description_words, market_groups, markets_with_descriptions, relative_score, words,
)


class ModelInputTest(unittest.TestCase):
    def test_batch_prediction_preserves_order_and_mixed_types(self):
        sizes = []

        class Predictor:
            def predict(self, batch, thread_count):
                sizes.append(len(batch))
                assert batch.dtype == object
                assert isinstance(batch[0, -1], float)
                return batch[:, -1]

        features = [["wb-1", "brand", "товар", "длинный текст " * 120, i / 10] for i in range(5)]
        result = predict_batches(Predictor(), features, batch_size=2)
        self.assertEqual(sizes, [2, 2, 1])
        np.testing.assert_array_equal(result, [0, .1, .2, .3, .4])

    def test_unreported_purchases_are_missing(self):
        row = {"marketplace": "aliexpress", "sales_label": None, "reviews_count": 0}
        self.assertIsNone(demand_label(row))
        row["sales_label"] = "1 051 купили"
        self.assertEqual(demand_label(row), 1051)
        row["marketplace"] = "wb"
        self.assertEqual(demand_label(row), 0)

    def test_identical_normalized_titles_stay_together(self):
        common = {
            "marketplace": "wb", "category_code": "headphones", "brand": None, "price": 990,
            "reviews_count": 10,
        }
        rows = [dict(common, title="Наушники · ЧЁРНЫЕ"), dict(common, title="наушники черные")]
        first, second = market_groups(rows)["wb", "headphones"]
        self.assertEqual(first.check, second.check)
        self.assertEqual(words(first.title), words(second.title))

    def test_tied_clips_get_same_midrank(self):
        labels = np.asarray([0, 0, 2, 9])
        self.assertEqual(relative_score(labels, 0), -0.5)
        self.assertEqual(relative_score(labels, 2), 0.25)

    def test_description_ignores_repeated_paragraphs_before_the_word_limit(self):
        last = "Лёгкая ткань для праздника!"
        description = "Короткая фата на заколке\n" + last
        repeated = description + ("\n\n" + last) * 4 + " " + last.upper()
        self.assertEqual(description_words(repeated), description_words(description))
        amended = repeated + "\nВ комплекте две заколки"
        self.assertEqual(description_words(amended)[-4:], ["в", "комплекте", "две", "заколки"])

    def test_equivalent_measurements_are_normalized(self):
        self.assertEqual(measurements("0,5 кг 1 л 1ТБ 20см 3шт 2.5кВт"),
                         measurements("500 г 1000 ml 1024 GB 200мм 3 pcs 2500 W"))
        self.assertEqual(measurements("8 ГБ + 256 Гб, модель 2026")[2], 256)
        self.assertEqual(measurements("100 граммофонов"), [0] * 6)

    def test_descriptions_need_examples_in_both_splits(self):
        segment = {"marketplace": "wb", "category": "wb-1", "priceCenter": 5.0, "demandReady": False}
        cards = [Card("Футболка", "", 100, None, False, "Тёплый хлопок хлопок")] * MIN_TRAIN
        groups = [(segment, cards, np.array([]))]
        self.assertEqual(markets_with_descriptions(groups), [])
        cards.extend([Card("Свитер", "", 200, None, True, "Тёплый кашемир")] * MIN_CHECK)
        markets = markets_with_descriptions(groups)
        self.assertEqual(markets, ["wb"])
        (train, _), (demand, _) = stacked_samples(groups, markets)
        self.assertEqual(train.features[0][11], 3)
        self.assertEqual(demand.features, [])
        model = json.loads(gzip.decompress(base64.b64decode(segment["textModel"])))
        self.assertIn("хлопок", model["descriptions"])
        self.assertNotIn("свитер", model["titles"])
        self.assertNotIn("кашемир", model["descriptions"])

    def test_only_demand_sees_the_price_and_skips_missing_labels(self):
        segment = {"marketplace": "aliexpress", "category": "ali-1", "priceCenter": 1, "demandReady": True}
        cards = [Card("Часы", "BRAND", 1500, count, False, "") for count in (None, 42)]
        groups = [(segment, cards, np.array([3, 42]))]
        (prices, _), (demand, _) = stacked_samples(groups, [])
        self.assertEqual(len(prices.features), 2)
        self.assertEqual(prices.features[0], prices.features[1])
        self.assertEqual(demand.features, [prices.features[1] + [2.5]])

    def test_title_duplicates_do_not_predict_their_own_price(self):
        segment = {"priceCenter": 5., "category": "wb-1", "demandReady": False}
        def features(price):
            cards = [Card("Чай", "", price, None, False, "") for _ in range(3)]
            cards += [Card(f"Кофе {i}", "", 100+i, None, False, "") for i in range(12)]
            return list(category_features(segment, cards, [], False))[0][1]
        self.assertEqual(features(100), features(10_000))

    def test_catboost_price_only_without_descriptions(self):
        rows = [dict(marketplace="wb", category_code="wb-1", category="Часы", title=f"Часы {i}",
                     brand=None, price=100 + i, reviews_count=0) for i in range(120)]
        result = fit(rows, iterations=3)
        self.assertIsNone(result.demand)
        self.assertIsNone(result.metadata["metrics"][0]["demandMae"])
        price = CatBoostRegressor().load_model(blob=result.price)
        self.assertTrue(np.isfinite(price.predict(["wb-1", "__missing__"] + [0.] * 17)))

    def test_catboost_round_trip_with_text_and_purchases(self):
        rows = [dict(marketplace="aliexpress", category_code="ali-1", category="Часы",
                     title=f"Часы {i} " + ("синие" if i % 2 else "белые"),
                     brand="Test", price=100 + i, description=f"Новые часы цвет {i % 3}",
                     sales_label=f"{i} купили") for i in range(120)]
        result = fit(rows, iterations=3)
        meta = result.metadata
        self.assertEqual(meta["trainCards"] + meta["checkCards"], len(rows))
        self.assertEqual(meta["descriptionMarkets"], ["aliexpress"])
        self.assertEqual(meta["demandDescriptionMarkets"], ["aliexpress"])
        self.assertIsNotNone(meta["metrics"][0]["purchasesMae"])
        self.assertEqual(len(meta["segments"][0]["purchaseCurve"]), 21)
        fields = ["ali-1", "test"] + [0.] * 17
        price = CatBoostRegressor().load_model(blob=result.price)
        demand = CatBoostRegressor().load_model(blob=result.demand)
        self.assertTrue(np.isfinite(price.predict(fields)))
        self.assertTrue(np.isfinite(demand.predict(fields + [0.0])))
        offers = [fields + [value] for value in (-.6, 0., .3, .7, 1.)]
        np.testing.assert_allclose(predict_batches(demand, offers, batch_size=2), demand.predict(offers))
