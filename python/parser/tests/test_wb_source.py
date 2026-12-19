import asyncio
import time
import unittest
from unittest.mock import Mock, patch

import httpx

from catalog.errors import SourceError
from catalog.planning import CATEGORIES
from catalog.sources.wildberries import Wildberries
from cli import arguments


class WildberriesSourceTest(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_session_498_waits_then_retries_same_page(self):
        source = Wildberries(Mock(), "-1275551")
        source.session_started_at = 100
        data = {"products": []}
        with (patch("catalog.sources.wildberries.time") as clock,
              patch("catalog.sources.wildberries.asyncio.sleep") as sleep,
              patch.object(source, "open_session") as refresh,
              patch.object(source, "get", side_effect=[SourceError("HTTP 498", 498), data]) as get):
            clock.monotonic.return_value = 106
            result = await source.search("Краски", "catalog", page=4, priceU="353500;509899")
        self.assertEqual(result, data)
        sleep.assert_awaited_once_with(14)
        refresh.assert_awaited_once()
        self.assertEqual(get.await_args_list[0], get.await_args_list[1])

    async def test_old_session_refreshes_once_and_stops_on_second_498(self):
        source = Wildberries(Mock(), "-1275551")
        source.session_started_at = time.monotonic() - 60
        with (patch("catalog.sources.wildberries.asyncio.sleep") as sleep,
              patch.object(source, "open_session") as refresh,
              patch.object(source, "get", side_effect=SourceError("HTTP 498", 498)) as get):
            with self.assertRaisesRegex(SourceError, "повторный HTTP 498.*страница 4") as error:
                await source.search("Краски", "catalog", page=4)
        self.assertEqual(error.exception.http_status, 498)
        self.assertEqual(get.await_count, 2)
        refresh.assert_awaited_once()
        sleep.assert_not_awaited()

    async def test_no_session_refresh_for_http_429(self):
        source = Wildberries(Mock(), "-1275551")
        source.session_started_at = time.monotonic()
        with (patch.object(source, "open_session") as refresh,
              patch.object(source, "get", side_effect=SourceError("HTTP 429", 429))):
            with self.assertRaisesRegex(SourceError, "HTTP 429"):
                await source.search("Краски", "catalog", page=4)
        refresh.assert_not_awaited()

    async def test_close_browser_finishes_cdp_tasks_in_worker_thread(self):
        def finish():
            from catalog.sources.wb_session.browser import close_browser

            driver = Mock()
            loop = driver.cdp.loop = asyncio.new_event_loop()
            task = loop.create_task(asyncio.Event().wait())
            close_browser(driver)
            driver.quit.assert_called_once()
            self.assertTrue(task.cancelled())
            self.assertTrue(loop.is_closed())

        await asyncio.to_thread(finish)

    def test_wb_uses_storefront_by_default(self):
        self.assertEqual(arguments(["probe", "--marketplace", "wb"]).source, "wb-search")
        self.assertEqual(arguments(["collect", "--marketplace", "wb"]).source, "wb-search")

    async def test_wb_selects_cards_without_category_text(self):
        requested = []
        category = CATEGORIES[0]

        def storefront(request):
            params = request.url.params
            resultset = params["resultset"]
            requested.append(resultset)
            if resultset == "filters":
                return httpx.Response(200, json={"data": {"filters": [
                    {"key": "xsubject", "items": [
                        {"id": 515, "name": "Смартфон"}, {"id": 10, "name": "Чехол"},
                    ]},
                ]}})
            self.assertEqual(params["priceU"], "1000000;1999999")
            return httpx.Response(200, json={"products": [
                {"id": 7, "name": "Товар", "entity": "", "subjectId": 515,
                 "sizes": [{"price": {"product": 1000000, "basic": 1500000}}]},
                {"id": 8, "name": "Товар", "entity": "", "subjectId": 10,
                 "sizes": [{"price": {"product": 1000000}}]},
            ]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(storefront)) as client:
            source = Wildberries(client, "-1275551")
            source.pause = 0

            async def open_session():
                source.session_started_at = time.monotonic()

            with patch.object(source, "open_session", side_effect=open_session) as session:
                subjects = await source.category_subjects(category.name, category)
                self.assertEqual(subjects, {515})
                self.assertEqual(await source.category_subjects(category.name, category), subjects)
                rows = await source.products(category.name, 10000, 20000, 1)
                session.assert_awaited_once()

            card = source.product(rows[0], category, "", subjects)
            self.assertEqual(str(card.price), "10000.00")
            self.assertEqual(card.price_band, 1)
            self.assertIsNone(source.product(rows[1], category, "", subjects))
            self.assertEqual(requested, ["filters", "catalog"])


if __name__ == "__main__":
    unittest.main()
