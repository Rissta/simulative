"""Category-specific text regressions used as out-of-fold features by CatBoost."""
import base64
import gzip
import json
import math
import re
from zlib import crc32

import numpy as np
from scipy.sparse import hstack
from sklearn.feature_extraction.text import CountVectorizer
from sklearn.linear_model import Ridge
from sklearn.preprocessing import normalize
from threadpoolctl import threadpool_limits

from .dataset import Samples, description_words, relative_score, words


# Keep these fields in sync with CategoryText in the Java predictor.
UNITS = (
    {"г": 1, "гр": 1, "g": 1, "кг": 1000, "kg": 1000},
    {"мл": 1, "ml": 1, "л": 1000, "l": 1000},
    {"гб": 1, "gb": 1, "тб": 1024, "tb": 1024},
    {"мм": 1, "mm": 1, "см": 10, "cm": 10, "м": 1000},
    {"шт": 1, "штук": 1, "pcs": 1},
    {"вт": 1, "w": 1, "квт": 1000, "kw": 1000},
)
UNIT_MAP = {u: (i, factor) for i, units in enumerate(UNITS) for u, factor in units.items()}
MEASURE = re.compile(r"(?<![0-9])([0-9]{1,6}(?:[.,][0-9]{1,3})?) *([а-яa-z]+)")


def measurements(title):
    values = [0.] * len(UNITS)
    for number, unit in MEASURE.findall(title.lower()):
        if unit in UNIT_MAP:
            i, factor = UNIT_MAP[unit]
            values[i] = max(values[i], float(number.replace(",", ".")) * factor)
    return values


def title_terms(tokens):
    terms = set(tokens)
    terms.update(a + " " + b for a, b in zip(tokens, tokens[1:]))
    for token in tokens:
        if len(token) >= 4:
            terms.update("#" + token[i:i + 3] for i in range(len(token) - 2))
    return terms


def text_block(documents, train, scale):
    # Reserve one zero column so an empty vocabulary still yields a valid block.
    vectorizer = CountVectorizer(analyzer=list, binary=True, dtype=np.float64, min_df=2)
    docs = [doc | {""} for doc in documents]
    vectorizer.fit([docs[i] for i in train])
    matrix = vectorizer.transform(docs)
    keys = vectorizer.get_feature_names_out()
    matrix = matrix[:, 1:]
    idf = 1 + np.log((1 + len(train)) / (1 + matrix[train].getnnz(axis=0)))
    if len(idf):
        idf[[key.startswith("#") for key in keys[1:]]] *= .4
        matrix = normalize(matrix.multiply(idf)) * scale
    return matrix, keys[1:], idf


def text_signals(matrix, y, train, folds, alpha):
    # Identical normalized titles share the same fold. The outer check set
    # never contributes to the vocabulary, coefficients or target statistics.
    signals = np.zeros((len(y), len(matrix) + 1))
    full = hstack(matrix, format="csr")
    offsets = np.cumsum([0] + [m.shape[1] for m in matrix])
    for fold in (*np.unique(folds[train]), None):
        fit = train if fold is None else train[folds[train] != fold]
        selected = np.flatnonzero(folds == (-1 if fold is None else fold))
        if not len(fit) or not full.shape[1]:
            intercept = float(y[fit].mean()) if len(fit) else 0.
            coef = np.zeros(full.shape[1])
        else:
            model = Ridge(alpha=alpha, solver="lsqr", tol=.001).fit(full[fit], y[fit])
            intercept, coef = float(model.intercept_), model.coef_
        for i, block in enumerate(matrix):
            signals[selected, i + 1] = block[selected] @ coef[offsets[i]:offsets[i+1]]
        signals[selected, 0] = intercept + signals[selected, 1:].sum(axis=1)
    return signals.round(6), intercept, np.split(coef, offsets[1:-1])


def category_features(segment, cards, labels, descriptions):
    train = np.array([i for i, c in enumerate(cards) if not c.check])
    names = [words(c.title) for c in cards]
    brands = [c.brand.strip().lower() for c in cards]
    details = [description_words(c.description) if descriptions else [] for c in cards]
    folds = np.array([-1 if c.check else crc32(" ".join(n).encode()) % 5 for c, n in zip(cards, names)])
    blocks = [
        text_block([title_terms(n) for n in names], train, 1.),
        text_block([{b} if b else set() for b in brands], train, .65),
        text_block([set(d) for d in details], train, .85),
    ]
    matrix = [block[0] for block in blocks]
    price = np.array([math.log1p(c.price) - segment["priceCenter"] for c in cards])
    demand = np.array([relative_score(labels, c.demand) if c.demand is not None and segment["demandReady"]
                       else np.nan for c in cards])
    valid = train[np.isfinite(demand[train])]
    p, p0, pc = text_signals(matrix, price, train, folds, .28)
    d, d0, dc = text_signals(matrix, demand, valid, folds, 1.)
    weights = [
        {key: [float(w), float(a), float(b)] for key, w, a, b in zip(keys, idf, pc[i], dc[i])}
        for i, (_, keys, idf) in enumerate(blocks)
    ]
    params = dict(priceBias=p0, demandBias=d0, titles=weights[0], brands=weights[1], descriptions=weights[2])
    encoded = json.dumps(params, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    segment["textModel"] = base64.b64encode(gzip.compress(encoded.encode(), compresslevel=1, mtime=0)).decode()
    for i, card in enumerate(cards):
        features = [segment["category"], brands[i] or "__missing__", *p[i], *d[i],
                    len(names[i]), len(details[i]), int(bool(brands[i])), *measurements(card.title)]
        yield card, features, price[i], demand[i]


def stacked_samples(groups, description_markets):
    price_sets, demand_sets = (Samples(), Samples()), (Samples(), Samples())
    with threadpool_limits(limits=1, user_api="blas"):
        for index, (segment, cards, labels) in enumerate(groups):
            descriptions = segment["marketplace"] in description_markets
            for card, features, price, demand in category_features(segment, cards, labels, descriptions):
                price_set = price_sets[card.check]
                price_set.features.append(features)
                price_set.segments.append(index)
                price_set.targets.append(price)
                price_set.actual.append(card.price)
                if math.isfinite(demand):
                    demand_set = demand_sets[card.check]
                    demand_set.features.append(features + [max(-2.5, min(2.5, price))])
                    demand_set.segments.append(index)
                    demand_set.targets.append(demand)
                    demand_set.actual.append(card.demand)
    return price_sets, demand_sets
