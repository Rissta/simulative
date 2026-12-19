import unittest
from unittest.mock import AsyncMock, MagicMock, Mock

from catalog.enrichment import enrich_all_aliexpress
from catalog.errors import CardDetailsError, SourceError, StorefrontPause
from catalog.products import ProductDetails
from catalog.sources.aliexpress import Storefront
from cli import arguments


class AliExpressEnrichmentTest(unittest.IsolatedAsyncioTestCase):
    def store(self, *pages):
        conn = MagicMock(fetchval=AsyncMock(side_effect=[True, 4]),
                         fetch=AsyncMock(side_effect=pages), execute=AsyncMock())
        return Mock(conn=conn, marketplace="aliexpress", market_id=2,
                    latest_product_id=AsyncMock(return_value=4))

    async def test_full_scope_skips_invalid_card_and_advances_by_id(self):
        store = self.store(
            [{"id": 1, "external_id": "101"}, {"id": 2, "external_id": "102"}],
            [{"id": 3, "external_id": "103"}, {"id": 4, "external_id": "104"}], [],
        )
        details = Mock(detail=AsyncMock(side_effect=[
            CardDetailsError("неверный формат"), ProductDetails("Описание"),
            ProductDetails(), ProductDetails("Описание"),
        ]))
        with self.assertLogs("catalog.enrichment", level="WARNING") as logged:
            await enrich_all_aliexpress(store, details)
        self.assertIn("101 пропущена", logged.output[0])
        self.assertEqual([call.args[0] for call in details.detail.await_args_list],
                         ["101", "102", "103", "104"])
        self.assertEqual([call.args[4] for call in store.conn.fetch.await_args_list], [0, 2, 4])
        self.assertTrue(all("catalog_sampling_plan" not in call.args[0] for call in store.conn.fetch.await_args_list))
        self.assertEqual([call.args[1] for call in store.conn.execute.await_args_list], [2, 3, 4])

    async def test_rate_limit_stops_full_scope_after_saving_previous_card(self):
        store = self.store([{"id": 1, "external_id": "101"}, {"id": 2, "external_id": "102"},
                            {"id": 3, "external_id": "103"}])
        limit = StorefrontPause("сервер ограничил запросы", 429)
        details = Mock(detail=AsyncMock(side_effect=[ProductDetails("Описание"), limit]))
        with self.assertRaises(StorefrontPause) as error:
            await enrich_all_aliexpress(store, details)
        self.assertIs(error.exception, limit)
        self.assertEqual([call.args[0] for call in details.detail.await_args_list], ["101", "102"])
        self.assertEqual([call.args[1] for call in store.conn.execute.await_args_list], [1])

    async def test_direct_item_rate_limit_is_also_a_storefront_pause(self):
        storefront = Storefront()
        storefront.pause = AsyncMock()
        storefront.browser = Mock(item=Mock(side_effect=SourceError("HTTP 429", 429, retry_after="1800")))
        with self.assertRaises(StorefrontPause) as error:
            await storefront.detail("101")
        self.assertEqual(error.exception.http_status, 429)
        self.assertEqual(error.exception.retry_after, "1800")

    def test_manual_ali_descriptions_are_disabled(self):
        with self.assertRaises(SystemExit):
            arguments(["descriptions", "--marketplace", "aliexpress", "--all"])
