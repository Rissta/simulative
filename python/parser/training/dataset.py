import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from zlib import crc32

import numpy as np

from catalog.products import MARKETPLACES


DESCRIPTION_LIMIT = 4_000
DESCRIPTION_WORDS = 160
MIN_TRAIN = 40
MIN_CHECK = 5
WORD = re.compile(r"[a-zа-я0-9]+")
DESCRIPTION_BREAK = re.compile(r"[\r\n\v\f\x85\u2028\u2029]+|(?<=[.!?…])\s+")
PURCHASES = re.compile(r"([0-9\s]+)\s+купили", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Card:
    title: str
    brand: str
    price: float
    demand: int | None
    check: bool
    description: str


def words(text: str, limit: int = 80) -> list[str]:
    return WORD.findall(text.lower().replace("ё", "е"))[:limit]


def description_words(description: str) -> list[str]:
    tokens = []
    seen = set()
    for block in DESCRIPTION_BREAK.split(description):
        phrase = tuple(words(block, DESCRIPTION_WORDS))
        if not phrase or phrase in seen:
            continue
        seen.add(phrase)
        tokens.extend(phrase)
        if len(tokens) >= DESCRIPTION_WORDS:
            return tokens[:DESCRIPTION_WORDS]
    return tokens


def demand_label(row) -> int | None:
    if row["marketplace"] == "wb":
        return row["reviews_count"]
    match = PURCHASES.fullmatch((row["sales_label"] or "").strip())
    digits = "".join(match[1].split()) if match else ""
    return int(digits) if 0 < len(digits) <= 10 else None


def market_groups(rows) -> dict[tuple[str, str], list[Card]]:
    groups = defaultdict(list)
    for row in rows:
        market, category, title = row["marketplace"], row["category_code"], row["title"]
        # Identical titles in a segment always stay on the same side of the split.
        key = "|".join((market, category, " ".join(words(title))))
        groups[market, category].append(Card(
            title, row["brand"] or "", float(row["price"]), demand_label(row),
            crc32(key.encode("utf-8")) % 5 == 0,
            (row.get("description") or "")[:DESCRIPTION_LIMIT].strip(),
        ))
    return groups


def relative_score(labels: np.ndarray, count: int) -> float:
    first = np.searchsorted(labels, count, side="left")
    last = np.searchsorted(labels, count, side="right")
    return float((first + last) / len(labels) - 1.0)


def describe_groups(rows) -> list[tuple[dict, list[Card], np.ndarray]]:
    groups = market_groups(rows)
    names = {(row["marketplace"], row["category_code"]): row["category"] for row in rows}
    result = []
    for (market, code), cards in sorted(groups.items()):
        train_prices = [c.price for c in cards if not c.check]
        if len(train_prices) < MIN_TRAIN or len(cards) - len(train_prices) < MIN_CHECK:
            continue
        labels = np.sort([c.demand for c in cards if not c.check and c.demand is not None])
        demand_check = sum(c.check and c.demand is not None for c in cards)
        has_demand = len(labels) >= MIN_TRAIN and demand_check >= MIN_CHECK and labels[0] != labels[-1]
        segment = {
            "marketplace": market, "category": code, "categoryName": names[market, code],
            "priceCenter": float(np.median(np.log1p(train_prices))),
            "minPrice": min(train_prices), "maxPrice": max(train_prices),
            "demandReady": bool(has_demand),
            "cards": len(cards), "demandLabels": len(labels) + demand_check,
        }
        result.append((segment, cards, labels))
    return result


def markets_with_descriptions(groups) -> list[str]:
    counts = Counter(
        (segment["marketplace"], card.check)
        for segment, cards, _ in groups for card in cards
        if card.description and WORD.search(card.description.lower().replace("ё", "е"))
    )
    return [
        market for market in MARKETPLACES
        if counts[market, False] >= MIN_TRAIN and counts[market, True] >= MIN_CHECK
    ]


@dataclass
class Samples:
    features: list[list] = field(default_factory=list)
    targets: list[float] = field(default_factory=list)
    actual: list[float] = field(default_factory=list)
    segments: list[int] = field(default_factory=list)
