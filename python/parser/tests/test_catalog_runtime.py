import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import asyncpg
import httpx

from catalog.collect import collect_catalog
from catalog.errors import SourceError
from catalog.planning import Category
from catalog.products import CatalogPage, normalize
from catalog.selection import Selection
from catalog.store import lock_marketplace
from commands import run_db


class CatalogRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.category = Category("wb-1", "Тест", (100, 200, 300))
        self.selection = Selection(8, (self.category,), "wb")
        self.store = Mock(marketplace="wb", pages=AsyncMock(return_value={}), save=AsyncMock())
        self.api = Mock(source="test", destination="test", max_pages=5)

    def product(self, sku):
        return normalize({"external_id": sku, "title": "Товар", "price": 50}, "file", self.category)

    async def test_writer_cannot_take_another_runs_lock(self):
        connection = AsyncMock()
        connection.fetchval.return_value = False
        connection.fetchrow.return_value = {"application_name": "forecast-parser:wb:first", "pid": 42}
        with self.assertRaisesRegex(RuntimeError, "PID 42"):
            await lock_marketplace(connection, 1, "wb", "second")
        connection.execute.assert_awaited_once()
        self.assertIn("idle_session_timeout", connection.execute.await_args.args[0])

    async def test_reconnecting_writer_waits_for_its_prior_session(self):
        connection = AsyncMock()
        connection.fetchval.return_value = False
        connection.fetchrow.return_value = {"application_name": "forecast-parser:wb:first", "pid": 42}
        await lock_marketplace(connection, 1, "wb", "first")
        self.assertIn("pg_advisory_lock(", connection.execute.await_args.args[0])
        self.assertGreater(connection.execute.await_args.kwargs["timeout"], 0)

    async def test_catalog_page_is_saved_before_requesting_the_next(self):
        saved = []

        async def page(category, low, high, number):
            if low:
                return CatalogPage([], False)
            if number == 2:
                self.assertEqual(saved, [("1", 2)])
            return CatalogPage([self.product(str(number))], True)

        async def save(products, checkpoint):
            if products:
                saved.append((products[0].external_id, checkpoint[2]))

        self.store.save = save
        self.api.catalog_page = AsyncMock(side_effect=page)
        await collect_catalog(self.store, self.selection, self.api, False, None)
        self.assertEqual(saved, [("1", 2), ("2", 3)])
        self.assertEqual(self.api.catalog_page.await_count, 5)

    async def test_wb_details_failure_keeps_catalog_and_does_not_repeat_collection(self):
        args = SimpleNamespace(command="collect", marketplace="wb", target=8, rescan=False, max_pages=None,
                               without_descriptions=False, json=True)
        checkpoint = {}
        existing_product = self.product("1")
        saved = [existing_product]

        async def existing():
            for product in saved:
                yield dict(external_id=product.external_id, category=product.category, price=product.price)

        async def save(products, progress):
            saved.extend(products)
            checkpoint[progress[1]] = progress[2]

        async def enrich(store, details, limit, selection, *, after_product_id):
            self.assertEqual(after_product_id, 101)
            self.assertEqual([product.external_id for product in saved], ["1", "2"])
            self.assertIs(saved[0], existing_product)
            self.assertFalse(any(product.description_checked for product in saved))
            self.assertEqual(checkpoint[self.selection.page_scope("test", self.category, 0)], 2)
            raise SourceError("Карточка недоступна") from httpx.ReadTimeout("timeout")

        self.store.existing = existing
        self.store.register_categories = AsyncMock()
        self.store.activate_plan = AsyncMock()
        self.store.pages.return_value = checkpoint
        self.store.save = save
        self.store.latest_product_id = AsyncMock(side_effect=[101, 102])
        self.api.catalog_page = AsyncMock(side_effect=[
            CatalogPage([self.product("1"), self.product("2")], True),
            CatalogPage([], False), CatalogPage([], False), CatalogPage([], False),
        ])
        with (patch("commands.connect_db", return_value=MagicMock(close=AsyncMock())),
              patch("commands.CatalogStore.open", return_value=self.store),
              patch("commands.prepare_plan", return_value=(self.category,)) as plan,
              patch("commands.enrich_pending", side_effect=enrich) as details,
              self.assertLogs("commands", level="ERROR") as logged, redirect_stdout(io.StringIO()) as out):
            self.assertEqual(await run_db(args, self.api), 1)
            plan.assert_awaited_once()
            self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["collected"], 2)
            self.assertIn("Каталог сохранён. Дозагрузка описаний остановлена.", logged.output[0])
            self.assertEqual(await run_db(args, self.api), 2)
            details.assert_awaited_once()
        self.assertEqual(self.api.catalog_page.await_count, 4)

    async def test_report_counts_committed_products_only_and_stops_timer(self):
        self.selection.accept(self.product("1"))
        clock = Mock()
        clock.time.side_effect = [0, 5, 10, 135, 140]
        with patch("catalog.selection.asyncio.get_running_loop", return_value=clock), redirect_stdout(io.StringIO()) as out:
            with self.selection.live_reports():
                delay, tick = clock.call_later.call_args.args
                self.assertEqual(delay, 5)
                tick()
                await self.selection.commit(self.store)
                tick()
                tick()
                tick()
        clock.call_later.return_value.cancel.assert_called_once()
        reports = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["collected"] for r in reports], [0, 1, 1, 1])
        self.assertEqual(reports[0]["categories"][0]["bands"][0]["collected"], 0)
        self.assertEqual(reports[0]["missing"], 8)
        self.assertEqual(reports[1]["cardsPerSecond"], 0.1)
        self.assertEqual(reports[-1]["cardsPerSecond"], 0)

    async def test_lost_commit_reply_reloads_page_and_cards_on_new_connection(self):
        args = SimpleNamespace(command="collect", marketplace="wb", target=8, rescan=False, max_pages=None,
                               without_descriptions=True, json=True)
        connections = [MagicMock(close=AsyncMock()) for _ in range(2)]
        checkpoint = {}
        saved = []

        async def existing():
            for product in saved:
                yield dict(external_id=product.external_id, category=product.category, price=product.price)

        async def save(products, progress):
            saved.extend(products)
            checkpoint[progress[1]] = progress[2]
            if progress[2] == 2:
                raise asyncpg.ConnectionDoesNotExistError("lost commit response")

        self.store.existing = existing
        self.store.register_categories = AsyncMock()
        self.store.activate_plan = AsyncMock()
        self.store.pages = AsyncMock(return_value=checkpoint)
        self.store.save = save
        self.api.catalog_page = AsyncMock(side_effect=[
            CatalogPage([self.product("1")], True), CatalogPage([self.product("2")], False),
            CatalogPage([], False), CatalogPage([], False), CatalogPage([], False),
        ])
        with (patch("commands.connect_db", side_effect=connections),
              patch("commands.CatalogStore.open", return_value=self.store) as opened,
              patch("commands.prepare_plan", return_value=(self.category,)),
              patch("commands.asyncio.sleep") as sleep, redirect_stdout(io.StringIO()) as out):
            self.assertEqual(await run_db(args, self.api), 2)
        self.assertEqual(opened.await_count, 2)
        self.assertEqual(len({call.kwargs["run_id"] for call in opened.await_args_list}), 1)
        sleep.assert_awaited_once_with(2)
        self.assertEqual([(c.args[1], c.args[3]) for c in self.api.catalog_page.await_args_list],
                         [(0, 1), (0, 2), (100, 1), (200, 1), (300, 1)])
        self.assertEqual([p.external_id for p in saved], ["1", "2"])
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["collected"], 2)
        for connection in connections:
            connection.close.assert_awaited_once()

    async def test_retry_limit_and_non_connection_errors(self):
        args = SimpleNamespace(command="plan")
        with (patch("commands.run_db_once", side_effect=asyncpg.ConnectionDoesNotExistError()) as run,
              patch("commands.asyncio.sleep") as sleep):
            with self.assertRaises(asyncpg.ConnectionDoesNotExistError):
                await run_db(args, self.api)
            self.assertEqual(run.await_count, 4)
            self.assertEqual([call.args[0] for call in sleep.await_args_list], [2, 5, 15])
        with patch("commands.run_db_once", side_effect=asyncpg.UniqueViolationError()) as run:
            with self.assertRaises(asyncpg.UniqueViolationError):
                await run_db(args, self.api)
            self.assertEqual(run.await_count, 1)
