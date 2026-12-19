import asyncio
import hashlib
import json
import logging
from collections import Counter, deque
from collections.abc import Sequence
from contextlib import contextmanager

from .planning import CATEGORY_SIZE, Category, category_key, make_quotas
from .products import MARKETPLACES, Product
from .store import CatalogStore


LOG = logging.getLogger(__name__)
REPORT_INTERVAL = 5
RATE_WINDOW = 120


class Selection:
    def __init__(self, target: int, categories: tuple[Category, ...], progress_marketplace: str | None = None):
        self.limit = target
        self.quotas = make_quotas(target, categories)
        self.target = sum(self.quotas.values())
        categories = tuple(c for c in categories if (c.code, 0) in self.quotas)
        self.categories = categories
        self.by_code = {category.code: category for category in categories}
        self.by_native_id = {category.native_id: category for category in categories}
        self.by_name = {category_key(category.name): category for category in categories}
        self.progress_marketplace = progress_marketplace
        self.counts = Counter()
        self.ids = set()
        self.pending = []
        self.skipped = Counter()
        self.missing = self.target
        self.added = 0

    def page_scope(self, destination: str, category: Category, band: int) -> str:
        # Changing the marketplace budget does not invalidate already sampled pages.
        config = (category.native_id, category.cuts, self.quotas[category.code, band])
        prefix = hashlib.sha256(repr(config).encode()).hexdigest()[:16]
        return f"{prefix}:{destination}:{category.code}:{band}"

    def load(self, row):
        category = self.by_code.get(row["category"])
        if category and row["price"] is not None:
            self.count_existing(row["external_id"], category.code, category.band(row["price"]))
        else:
            self.ids.add(row["external_id"])

    def count_existing(self, external_id: str, category: str, band: int):
        key = (category, band)
        self.ids.add(external_id)
        if self.counts[key] < self.quotas[key]:
            self.missing -= 1
            self.counts[key] += 1

    def accept(self, product: Product | None):
        if product is None:
            self.skipped["invalid"] += 1
            return
        key = (product.category, product.price_band)
        if product.external_id in self.ids:
            self.skipped["duplicate"] += 1
        elif self.counts[key] >= self.quotas.get(key, 0):
            self.skipped["quota"] += 1
        else:
            self.count_existing(product.external_id, *key)
            self.pending.append(product)

    def missing_for(self, category: str, band: int | None = None) -> int:
        bands = range(self.by_code[category].band_count) if band is None else (band,)
        return sum(max(0, self.quotas[category, i] - self.counts[category, i]) for i in bands)

    async def commit(self, store: CatalogStore, checkpoint: tuple[str, str, int] | None = None):
        if self.pending or checkpoint:
            await store.save(self.pending, checkpoint)
            self.added += len(self.pending)
            self.pending.clear()

    def discard_pending(self):
        for product in self.pending:
            self.ids.remove(product.external_id)
            self.counts[product.category, product.price_band] -= 1
            self.missing += 1
        self.pending.clear()

    def report(self, marketplace: str, waiting: Sequence[str] = ()):
        reserved = len(waiting) * min(self.limit, CATEGORY_SIZE)
        print(f"{MARKETPLACES[marketplace]} | Категорий: {len(self.categories) + len(waiting)} | "
              f"Диапазоны готовы: {len(self.categories)} | План: {self.target + reserved} из {self.limit}", flush=True)
        for category in self.categories:
            cells = [
                f"{label}: {self.counts[category.code, band]}/{self.quotas[category.code, band]}"
                for band, label in enumerate(category.labels())
            ]
            print(f"{category.name} ({category.code}) | " + " | ".join(cells))
        for name in waiting:
            print(f"{name} | Ожидает расчёта диапазонов")
        print(
            f"В квотах: {self.target - self.missing}. Добавлено: {self.added}. "
            f"До заполнения квот: {self.missing + reserved}.",
            flush=True,
        )
        if self.skipped:
            print(
                f"Пропуски: дубли {self.skipped['duplicate']}, заполненные диапазоны "
                f"{self.skipped['quota']}, неподходящие записи {self.skipped['invalid']}.",
                flush=True,
            )

    def report_progress(self, starting_added: int):
        if self.added // 5000 > starting_added // 5000:
            LOG.info("Добавлено %s, до квот %s", self.added, self.missing)

    @contextmanager
    def live_reports(self):
        if not self.progress_marketplace:
            yield
            return
        loop = asyncio.get_running_loop()
        samples = deque([(loop.time(), self.added)])

        def publish():
            nonlocal timer
            now = loop.time()
            samples.append((now, self.added))
            while len(samples) > 2 and samples[1][0] <= now - RATE_WINDOW:
                samples.popleft()
            start, added = samples[0]
            rate = (self.added - added) / (now - start)
            self.report_json(self.progress_marketplace, rate=round(rate, 3))
            timer = loop.call_later(REPORT_INTERVAL, publish)

        timer = loop.call_later(REPORT_INTERVAL, publish)
        try:
            yield
        finally:
            timer.cancel()

    def report_json(self, marketplace: str, waiting: Sequence[str] = (), *, rate: float | None = None):
        reserved = len(waiting) * min(self.limit, CATEGORY_SIZE)
        # A timer can fire while this page is still downloading descriptions or waiting for COMMIT.
        pending = Counter((p.category, p.price_band) for p in self.pending)
        remaining = self.missing + len(self.pending)
        print(json.dumps({
            "marketplace": marketplace,
            "limit": self.limit,
            "target": self.target + reserved,
            "collected": self.target - remaining,
            "added": self.added,
            "missing": remaining + reserved,
            "cardsPerSecond": rate,
            "categories": [
                {
                    "name": category.name,
                    "bands": [
                        {
                            "label": label,
                            "collected": self.counts[category.code, band] - pending[category.code, band],
                            "target": self.quotas[category.code, band],
                        }
                        for band, label in enumerate(category.labels())
                    ],
                }
                for category in self.categories
            ] + [{"name": name, "bands": []} for name in waiting],
        }, ensure_ascii=False), flush=True)
