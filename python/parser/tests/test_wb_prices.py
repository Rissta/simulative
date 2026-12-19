import time
import unittest
from bisect import bisect_left
from decimal import Decimal
from random import Random
from unittest.mock import AsyncMock

import httpx

from catalog.errors import SourceError
from catalog.planning import CatalogCategory, Category, PriceDistribution
from catalog.selection import Selection
from catalog.price_bands import MAX_COUNT_REQUESTS, deciles
from catalog.sources.wb_prices import read_bounds
from catalog.sources.wildberries import Wildberries


class PriceDistributionTest(unittest.IsolatedAsyncioTestCase):
    async def test_skewed_prices_use_fewer_queries_and_confirm_boundaries(self):
        rng = Random(42)
        prices = sorted(round(rng.lognormvariate(7.5, 0.8)) for _ in range(10_000))
        measured = {}

        async def count(price):
            self.assertNotIn(price, measured)
            measured[price] = bisect_left(prices, price)
            return measured[price]

        cuts = await deciles(PriceDistribution(len(prices), prices[0] * 100, prices[-1] * 100), count)
        self.assertLessEqual(len(measured), 16)
        self.assertEqual(len(cuts), 9)
        for i, cut in enumerate(cuts, 1):
            self.assertLessEqual(abs(measured[cut] - i * 1000), 100)

    async def test_wb_filters_use_subject_and_exclusive_upper_bounds(self):
        requests = []
        prices = list(range(100, 10099)) + [1_000_000]

        def storefront(request):
            params = request.url.params
            self.assertEqual(params["xsubject"], "3758")
            self.assertEqual(params["resultset"], "filters")
            self.assertEqual(params["query"], "Фата")
            if "priceU" not in params:
                return httpx.Response(200, json={"data": {"total": len(prices), "filters": [
                    {"key": "priceU", "minPriceU": 10000, "maxPriceU": 100000000},
                ]}})
            low, high = map(int, params["priceU"].split(";"))
            self.assertEqual(low, 1)
            self.assertEqual(high % 100, 99)
            cut = (high + 1) // 100
            self.assertNotIn(cut, requests)
            requests.append(cut)
            return httpx.Response(200, json={"total": bisect_left(prices, cut)})

        async with httpx.AsyncClient(transport=httpx.MockTransport(storefront)) as client:
            api = Wildberries(client, "-1275551")
            api.session_started_at = time.monotonic()
            api.pause = 0
            sample = await api.price_distribution(CatalogCategory("wb-3758", "Фата", "Фата", 3758))
        self.assertLessEqual(len(requests), MAX_COUNT_REQUESTS)
        self.assertEqual(len(sample.cuts), 9)
        for i, cut in enumerate(sample.cuts, 1):
            self.assertLessEqual(abs(bisect_left(prices, cut) - i * 1000), 100)

    async def test_small_catalogue_or_identical_prices_are_not_split(self):
        count = AsyncMock()
        for sample in (read_bounds({"total": 2999}), PriceDistribution(5000, 9000, 9000)):
            self.assertIsNone(await deciles(sample, count))
        count.assert_not_awaited()
        self.assertIsNone(await deciles(PriceDistribution(4000, 100, 100000), AsyncMock(return_value=4000)))
        with self.assertRaises(SourceError):
            read_bounds({"total": 4000, "filters": []})
        with self.assertRaises(SourceError):
            read_bounds({"filters": []})

    async def test_exact_capacity_and_no_overlap_at_borders(self):
        async def count(cut):
            return (cut - 100) * 300

        cuts = await deciles(PriceDistribution(3000, 10000, 10999), count)
        self.assertEqual(cuts, tuple(range(101, 110)))
        category = Category("wb-1", "Тест", cuts)
        self.assertEqual(len(category.labels()), 10)
        selection = Selection(400000, (category,))
        self.assertEqual(selection.missing_for(category.code), 3000)
        self.assertEqual(list(selection.quotas.values()), [300] * 10)
        for i, cut in enumerate(cuts):
            self.assertEqual(category.band(Decimal(cut) - Decimal("0.01")), i)
            self.assertEqual(category.band(Decimal(cut)), i + 1)
        selection.load({"category": category.code, "external_id": "sku", "price": Decimal("109.00")})
        self.assertEqual(selection.missing_for(category.code, 9), 299)
        self.assertEqual(selection.missing_for(category.code), 2999)
