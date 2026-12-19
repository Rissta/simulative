import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import AsyncMock, Mock

from catalog.collect import collect_catalog, plan_scope, prepare_plan, report_plan, sampled_categories
from catalog.planning import Category, PriceDistribution, make_quotas
from catalog.products import CatalogPage, normalize
from catalog.selection import Selection
from catalog.sources.aliexpress import ali_category_links
from catalog.sources.wildberries import wb_menu_categories
from training.dataset import describe_groups


class SamplingPlanTest(unittest.TestCase):
    def test_only_whole_categories_fit_in_the_budget(self):
        plan = tuple(Category(str(i), f"Товар {i}", tuple(range(100, 1000, 100))) for i in range(620))
        quotas = make_quotas(400_000, plan)
        self.assertEqual(len(quotas), 133 * 10)
        self.assertEqual(set(quotas.values()), {300})
        self.assertEqual(sum(quotas.values()), 399_000)
        self.assertNotIn(("133", 0), quotas)

    def test_small_categories_are_skipped_and_unused_places_stay_empty(self):
        plan = (Category("a", "Малая", (1, 2, 3), estimated_cards=2999),
                Category("b", "Большая", (1, 2, 3), estimated_cards=3000))
        selection = Selection(400_000, plan)
        self.assertEqual(selection.categories, (plan[1],))
        self.assertEqual(selection.missing, 3000)
        self.assertEqual(selection.target, 3000)
        self.assertEqual(Selection(400_000, ()).missing, 0)
        self.assertEqual(Selection(120, (plan[1],)).target, 120)

    def test_status_counts_only_selected_cards_and_caps_each_band(self):
        plan = (Category("a", "А", (100, 200, 300)), Category("b", "Б", (100, 200, 300)))
        selection = Selection(4500, plan)
        for i in range(760):
            selection.load({"external_id": str(i), "category": "a", "price": 99})
        selection.load({"external_id": "other", "category": "b", "price": 100})
        for sku, price in (("overflow", 99), ("other", 100), ("ok", 100)):
            selection.accept(normalize({"external_id": sku, "title": "Товар", "price": price}, "file", plan[0]))
        with redirect_stdout(io.StringIO()) as output:
            selection.report_json("wb")
        report = json.loads(output.getvalue())
        # The accepted card is still waiting for its transaction to commit.
        self.assertEqual(selection.missing, 2249)
        self.assertEqual((report["limit"], report["target"], report["collected"], report["missing"]),
                         (4500, 3000, 750, 2250))
        self.assertEqual(len(report["categories"]), 1)
        self.assertEqual([x.external_id for x in selection.pending], ["ok"])
        self.assertEqual(selection.page_scope("dest", plan[0], 0), Selection(6000, plan).page_scope("dest", plan[0], 0))

    def test_live_category_identifiers_are_deduplicated_and_links_scoped(self):
        menu = [{"name": "Дом", "childs": [
            {"name": "Пледы", "query": "subject=712"},
            {"name": "Пледы, подборка", "query": "subject=712"},
            {"name": "Баннеры", "query": "preset=19"},
        ]}]
        self.assertEqual([(x.code, x.phrase) for x in wb_menu_categories(menu)], [("wb-712", "Пледы")])
        self.assertEqual(ali_category_links([
            {"id": "24", "title": "Телефоны", "link": "/category/24/phones?source=nav_category"},
            {"id": "25", "title": "Внешняя ссылка", "link": "//example.com/category/25/test"},
        ]), [(24, "Телефоны", "/category/24/phones?source=nav_category")])

    def test_training_accepts_a_native_category_outside_the_old_plan(self):
        data = [{
            "marketplace": "wb", "category_code": "wb-712", "category": "Пледы · Дом",
            "title": f"Плед {i}", "price": 100 + i, "brand": None, "reviews_count": i,
        } for i in range(100)]
        groups = describe_groups(data)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0][0]["category"], "wb-712")
        self.assertEqual(groups[0][0]["categoryName"], "Пледы · Дом")


class PlanCollectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_status_reserves_full_plan_while_only_one_category_has_prices(self):
        rows = [dict(code=str(i), name=f"Товар {i}", native_id=i, search_phrase=str(i),
                     sampled=False, price_cuts=None, estimated_cards=None, band_quota=300 if i else 0)
                for i in range(134)]
        rows[-1].update(sampled=True, price_cuts=tuple(range(100, 1000, 100)), estimated_cards=40906)
        store = Mock(marketplace="wb", band_counts=AsyncMock(return_value=[
            dict(code="133", band=0, cards=350), dict(code="133", band=1, cards=10)
        ]))
        with redirect_stdout(io.StringIO()) as output:
            await report_plan(store, plan_scope(rows, None), 400_000, True)
        report = json.loads(output.getvalue())
        self.assertEqual((report["target"], report["collected"], report["missing"]), (399000, 310, 398690))
        categories = report["categories"]
        self.assertEqual(len(categories), 133)
        self.assertNotIn("Товар 0", [c["name"] for c in categories])
        self.assertEqual([len(c["bands"]) for c in categories if c["bands"]], [10])
        store.band_counts.assert_awaited_once_with(["133"])

    async def test_aliexpress_continues_open_bands_and_other_categories(self):
        categories = tuple(Category(code, code, (100, 200, 300)) for code in ("a", "b", "c"))
        selection = Selection(6000, categories)
        store = Mock(marketplace="aliexpress", pages=AsyncMock(return_value={}), save=AsyncMock())
        api = Mock(source="test", destination="test", max_pages=60,
                   catalog_page=AsyncMock(return_value=CatalogPage([], False)))
        await collect_catalog(store, selection, api, False, None)
        self.assertEqual([(call.args[0].code, call.args[1]) for call in api.catalog_page.await_args_list],
                         [(code, low) for code in ("a", "b") for low in (0, 100, 200, 300)])
        self.assertEqual(selection.missing, 6000)
        store.pages.return_value = {selection.page_scope("test", cat, 0): 0 for cat in selection.categories}
        api.catalog_page.reset_mock()
        await collect_catalog(store, selection, api, False, None)
        self.assertEqual([(call.args[0].code, call.args[1]) for call in api.catalog_page.await_args_list],
                         [(code, low) for code in ("a", "b") for low in (100, 200, 300)])

    async def test_wb_collects_other_bands_after_an_exhausted_band(self):
        category = Category("wb-1", "Тест", (100, 200))

        async def page(category, low, high, number):
            if low == 0:
                return CatalogPage([], False)
            product = normalize({"external_id": str(low), "title": "Товар", "price": low}, "file", category)
            return CatalogPage([product], False)

        for previously_exhausted in (False, True):
            with self.subTest(previously_exhausted=previously_exhausted):
                selection = Selection(3, (category,))
                exhausted = selection.page_scope("test", category, 0)
                pages = {exhausted: 0} if previously_exhausted else {}

                async def save(products, checkpoint):
                    pages[checkpoint[1]] = checkpoint[2]

                store = Mock(marketplace="wb", pages=AsyncMock(return_value=pages), save=AsyncMock(side_effect=save))
                api = Mock(source="wb_search", destination="test", max_pages=60,
                           catalog_page=AsyncMock(side_effect=page))

                await collect_catalog(store, selection, api, False, None)
                expected = [100, 200] if previously_exhausted else [0, 100, 200]
                self.assertEqual([call.args[1] for call in api.catalog_page.await_args_list], expected)
                self.assertEqual((selection.added, selection.missing), (2, 1))
                self.assertEqual(pages[exhausted], 0)
                await collect_catalog(store, selection, api, False, None)
                self.assertEqual(api.catalog_page.await_count, len(expected))

    async def test_wb_plan_replaces_exhausted_categories_and_keeps_open_ranges(self):
        empty = Category("wb-1", "Пустая", (100, 200, 300), native_id=1)
        partial = Category("wb-2", "Можно продолжить", (100, 200, 300), native_id=2)
        closed = Category("wb-3", "Нет открытых диапазонов", (100, 200, 300), native_id=3)
        reserve = Category("wb-4", "Резерв", (100, 200, 300), native_id=4)
        categories = (empty, partial, closed, reserve)
        selected = Selection(12000, categories)
        rows = [dict(code=cat.code, name=cat.name, search_phrase=cat.name, native_id=i,
                     price_cuts=cat.cuts if i < 4 else None, band_quota=750 if i < 4 else 0,
                     estimated_cards=4500 if i < 4 else None, sampled=i < 4)
                for i, cat in enumerate(categories, 1)]
        pages = {selected.page_scope("test", cat, 0): 0 for cat in (empty, partial, closed)}
        counts = [dict(code=partial.code, band=1, cards=12)]
        counts.extend(dict(code=closed.code, band=band, cards=750) for band in (1, 2, 3))
        store = Mock(marketplace="wb", plan=AsyncMock(return_value=rows), save_sample=AsyncMock(),
                     pages=AsyncMock(side_effect=[{"complete": 0}, pages]),
                     band_counts=AsyncMock(return_value=counts))
        api = Mock(source="wb_search", destination="test",
                   price_distribution=AsyncMock(return_value=PriceDistribution(4500, cuts=reserve.cuts)))
        chosen = await prepare_plan(store, api, None, 6000, skip_exhausted=True)
        self.assertEqual([category.code for category in chosen], [partial.code, reserve.code])
        self.assertEqual(api.price_distribution.await_args.args[0].code, reserve.code)
        self.assertEqual(store.save_sample.await_args.args[0], reserve.code)

    async def test_wb_automatic_collection_stops_empty_category_after_range_exhaustion(self):
        category = Category("wb-1", "Пустая", (100, 200, 300))
        selection = Selection(12, (category,))
        store = Mock(marketplace="wb", pages=AsyncMock(return_value={}), save=AsyncMock())
        api = Mock(source="wb_search", destination="test", max_pages=60,
                   catalog_page=AsyncMock(return_value=CatalogPage([], False)))

        await collect_catalog(store, selection, api, False, None, skip_empty_exhausted=True)
        api.catalog_page.assert_awaited_once_with(category, 0, 100, 1)
        store.save.assert_awaited_once_with([], ("wb_search", selection.page_scope("test", category, 0), 0))
        self.assertEqual(selection.missing, 12)

    async def test_stops_sampling_at_limit_and_keeps_sections_and_status_in_sync(self):
        rows = [dict(code=str(i), name=name, native_id=i, search_phrase=name, sampled=False,
                     price_cuts=None, estimated_cards=None)
                for i, name in enumerate(["А · Дом", "Б · Дом", "В · Сад", "Г · Сад", "Д · Спорт"])]
        store = Mock(marketplace="wb", pages=AsyncMock(return_value={"complete": 0}),
                     plan=AsyncMock(return_value=rows), band_counts=AsyncMock(return_value=[]))

        async def sample(code, cuts, estimate, minimum_u, maximum_u):
            rows[int(code)].update(sampled=True, price_cuts=cuts, estimated_cards=estimate)

        store.save_sample = sample
        api = Mock(source="test", price_distribution=AsyncMock(side_effect=[
            PriceDistribution(n, cuts=(100, 200, 300)) for n in (2000, 8000, 4000)
        ]))
        with redirect_stdout(io.StringIO()) as output:
            chosen = await prepare_plan(store, api, None, 7000, progress=True)
        reports = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([r["target"] for r in reports], [6000] * 4)
        self.assertEqual([sum(bool(c["bands"]) for c in r["categories"]) for r in reports], [0, 0, 1, 2])
        self.assertEqual([c.code for c in chosen], ["2", "4"])
        self.assertEqual(api.price_distribution.await_count, 3)
        self.assertEqual(Selection(7000, sampled_categories(plan_scope(rows, None))).categories, chosen)
        self.assertEqual(await prepare_plan(store, api, None, 7000), chosen)
        self.assertEqual(api.price_distribution.await_count, 3)

    async def test_collection_adds_only_missing_cards_and_resumes(self):
        a = Category("a", "А", (100, 200, 300))
        b = Category("b", "Б", (100, 200, 300))
        selection = Selection(5999, (a, b))
        store = Mock(marketplace="wb", pages=AsyncMock(return_value={}), save=AsyncMock())
        prices = (50, 100, 200, 300)
        for band, price in enumerate(prices):
            for i in range(749):
                selection.load({"external_id": f"{band}_{i}", "category": "a", "price": price})

        async def page(category, low, high, number):
            self.assertEqual(category, a)
            self.assertEqual(number, 1)
            products = [normalize({"external_id": f"sku{low}_{i}", "title": "Тест", "price": low or 50},
                                  "file", category) for i in range(5)]
            return CatalogPage(products, True)

        api = Mock(source="test", destination="test", max_pages=60, catalog_page=AsyncMock(side_effect=page))
        await collect_catalog(store, selection, api, False, None)
        await collect_catalog(store, selection, api, False, None)
        self.assertEqual((selection.added, selection.missing), (4, 0))
        self.assertEqual(api.catalog_page.await_count, 4)
        self.assertEqual(store.save.await_count, 4)
