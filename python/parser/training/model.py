import logging
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from catboost import CatBoostError, CatBoostRegressor
from sklearn.isotonic import IsotonicRegression

from catalog.products import MARKETPLACES
from .dataset import Samples, describe_groups, markets_with_descriptions
from .text_features import stacked_samples


LOG = logging.getLogger(__name__)
QUANTILE_LEVELS = np.linspace(0, 100, 21)


@dataclass
class TrainedModel:
    metadata: dict
    price: bytes
    demand: bytes | None


def serialize(model: CatBoostRegressor) -> bytes:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "model.cbm"
        model.save_model(str(path))
        return path.read_bytes()


def train_regressor(train: Samples, iterations: int) -> CatBoostRegressor:
    options = dict(
        iterations=iterations, learning_rate=0.08, depth=6, random_seed=42, cat_features=[0, 1],
        allow_writing_files=False, thread_count=4, verbose=100, allow_const_label=True,
    )
    features = np.asarray(train.features, dtype=object)
    return CatBoostRegressor(**options).fit(features, train.targets)


def predict_batches(model, features, batch_size=8192):
    # CatBoost calls np.shape on lists. With mixed text and numbers NumPy would
    # allocate a full-width Unicode string for every cell, even numeric prices.
    predictions = np.empty(len(features), dtype=float)
    for start in range(0, len(features), batch_size):
        batch = np.asarray(features[start:start + batch_size], dtype=object)
        predictions[start:start + len(batch)] = model.predict(batch, thread_count=4)
    return predictions


def by_segment(samples: Samples):
    indices = defaultdict(list)
    for i, index in enumerate(samples.segments):
        indices[index].append(i)
    return indices.items()


def calibrate_demand(model, train: Samples, segments):
    signals = predict_batches(model, train.features)
    actual = np.asarray(train.actual)
    for index, indices in by_segment(train):
        segment = segments[index]
        values = signals[indices]
        quantiles = np.percentile(values, QUANTILE_LEVELS)
        segment["demandQuantiles"] = quantiles.tolist()
        if segment["marketplace"] == "aliexpress":
            counts = actual[indices]
            curve = IsotonicRegression(out_of_bounds="clip").fit(values, np.log1p(counts))
            segment["purchaseCurve"] = curve.predict(quantiles).tolist()
            segment["purchaseMedian"] = float(np.median(counts))


def evaluate(check: Samples, predictions, segments, demand: bool) -> dict:
    errors = defaultdict(lambda: defaultdict(list))
    actual, targets = np.asarray(check.actual), np.asarray(check.targets)
    for index, indices in by_segment(check):
        segment = segments[index]
        market = segment["marketplace"]
        metric = errors[market]
        values = predictions[indices]
        observed = actual[indices]
        if not demand:
            center = segment["priceCenter"]
            prices = np.expm1(np.clip(values + center, 0, math.log1p(1e10)))
            metric["priceMae"].extend(abs(prices - observed))
            metric["baselinePriceMae"].extend(abs(math.expm1(center) - observed))
        else:
            metric["demandMae"].extend(abs(np.clip(values, -1, 1) - targets[indices]) * 50)
            metric["baselineDemandMae"].extend(abs(targets[indices]) * 50)
            if market == "aliexpress":
                counts = np.expm1(np.interp(values, segment["demandQuantiles"], segment["purchaseCurve"]))
                metric["purchasesMae"].extend(abs(counts - observed))
                metric["baselinePurchasesMae"].extend(abs(segment["purchaseMedian"] - observed))
    result = {}
    task = "demand" if demand else "price"
    for market, metrics in errors.items():
        result[market] = {key: round(float(np.mean(values)), 2) for key, values in metrics.items()}
        result[market][task + "Count"] = len(metrics[task + "Mae"])
    return result


def fit(rows, *, iterations=400) -> TrainedModel:
    groups = describe_groups(rows)
    if not groups:
        raise RuntimeError("Для обучения нужны хотя бы 40 обучающих и 5 проверочных карточек одной категории.")
    segments = [segment for segment, _, _ in groups]
    descriptions = markets_with_descriptions(groups)
    demand_descriptions = markets_with_descriptions([
        (segment, [c for c in cards if c.demand is not None], labels)
        for segment, cards, labels in groups if segment["demandReady"]
    ])
    metrics = {}
    binaries = []
    LOG.info("Расчёт признаков по текстам для %d категорий.", len(groups))
    price_sets, demand_sets = stacked_samples(groups, descriptions)
    for demand, (train, check) in ((False, price_sets), (True, demand_sets)):
        if not train.features:
            LOG.info("Для индекса спроса пока мало данных. Сохраняем только оценку цены.")
            break
        LOG.info("CatBoost | %s | обучение на %d, проверка на %d карточках",
                 "спрос" if demand else "цена", len(train.features), len(check.features))
        try:
            model = train_regressor(train, iterations)
            if demand:
                calibrate_demand(model, train, segments)
            scores = evaluate(check, predict_batches(model, check.features), segments, demand)
            binaries.append(serialize(model))
        except CatBoostError as exc:
            raise RuntimeError(f"Ошибка обучения CatBoost: {exc}") from exc
        for market, values in scores.items():
            metrics.setdefault(market, {"marketplace": market, "demandCount": 0, "demandMae": None,
                                        "baselineDemandMae": None, "purchasesMae": None,
                                        "baselinePurchasesMae": None}).update(values)
        del train, check, model
    for segment in segments:
        segment.pop("purchaseMedian", None)
    summary = [metrics[m] for m in MARKETPLACES if m in metrics]
    metadata = {
        "algorithm": "catboost", "descriptionMarkets": descriptions,
        "demandDescriptionMarkets": demand_descriptions, "segments": segments, "metrics": summary,
        "trainCards": sum(s["cards"] for s in segments) - sum(m["priceCount"] for m in summary),
        "checkCards": sum(m["priceCount"] for m in summary),
    }
    return TrainedModel(metadata, binaries[0], binaries[1] if len(binaries) > 1 else None)
