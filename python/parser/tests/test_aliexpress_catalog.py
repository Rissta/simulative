import json
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from commands import run_db_once
from catalog.errors import SourceError
from catalog.planning import CatalogCategory, Category
from catalog.products import CatalogPage, normalize
from catalog.selection import Selection
from catalog.sources.aliexpress import Storefront, decode_page, device_accessory
from catalog.sources.aliexpress_browser import search_url
from catalog.sources.aliexpress_details import item_details
from cli import arguments


def card(price, sku="123"):
    item = {
        "properties": {"id": sku, "categoryId": 327},
        "pdpInfo": {"preloadedData": {"title": "Смартфон", "price": {"currency": "RUB", "value": price}}},
    }
    return {"snippetContainer": {"itemData": item}}


def response(phrase, low, high, page, native_id, sort=None):
    prices = [109.99, 109] if sort == "price_desc" else [101, 100]
    return {
        "categoryPath": ["24", "327"],
        "productsFeed": {"productsV2": [card(p) for p in prices]},
        "priceFilter": {"maxPrice": f"{high - 1}.99" if high else ""},
        "selectedSort": sort.upper() if sort else "DEFAULT_TYPE",
        "resultsCount": 3000 if not high else (high - 100) * 300,
        "pagination": {"currentPage": 1, "totalPages": 100},
    }


class AliCatalogTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cat = CatalogCategory("ali-327", "Мобильные телефоны · Связь", "Мобильные телефоны", 327)
        self.api = Storefront()
        self.api.browser = Mock()
        self.api.pause = AsyncMock()

    async def test_deciles_use_sorted_extremes_and_confirm_each_cut(self):
        self.api.browser.search.side_effect = response
        sample = await self.api.price_distribution(self.cat)
        self.assertEqual((sample.total, sample.minimum_u, sample.maximum_u), (3000, 10000, 10999))
        self.assertEqual(sample.cuts, tuple(range(101, 110)))
        category = Category(self.cat.code, self.cat.name, sample.cuts, native_id=327, search_phrase=self.cat.phrase)
        self.assertEqual(list(Selection(400000, (category,)).quotas.values()), [300] * 10)
        calls = list(self.api.browser.search.call_args_list)
        self.assertEqual([c.args[-1] for c in calls[:2]], ["price_asc", "price_desc"])
        self.assertEqual({c.args[2] for c in calls[2:]}, set(sample.cuts))
        await self.api.catalog_page(category, 100, 101, 1)
        self.assertTrue(all(c.args[0] == "" and c.args[-1] == "price_asc" for c in calls[2:]))
        self.api.browser.search.assert_called_with("", 100, 101, 1, 327)
        url = search_url(self.cat.phrase, 0, 101, 1, 327, "price_asc")
        self.assertEqual(parse_qs(urlsplit(url).query), {"SearchText": [self.cat.phrase], "CatId": ["327"],
                                                       "SortType": ["price_asc"], "maxPrice": ["100.99"]})

    async def test_count_estimate_and_untrustworthy_responses(self):
        data = response("", 0, None, 1, 327, "price_asc")
        data["resultsCount"] = 0
        self.assertEqual(decode_page(data).estimated_total, 200)
        self.api.browser.search.return_value = data
        self.assertIsNone((await self.api.price_distribution(self.cat)).cuts)
        self.api.browser.search.assert_called_once()
        for override in ({"categoryPath": ["24"]}, {"selectedSort": "DEFAULT_TYPE"}, {"pagination": {}}):
            self.api.browser.search.return_value = data | override
            with self.assertRaises(SourceError):
                await self.api.price_distribution(self.cat)
        self.api.browser.search.side_effect = lambda *args: response(*args) | {"priceFilter": {}}
        with self.assertRaisesRegex(SourceError, "границу"):
            await self.api.price_distribution(self.cat)

    async def test_description_and_properties_are_checked_against_the_sku(self):
        props = [{"name": "Название бренда", "value": "Марка"}, {"name": "Цвет", "value": "Синий"}]
        block = {"id": "123", "sourceId": "1", "groups": [{"properties": props}]}
        html = "<div>Текст&nbsp; 1<br>Текст 2</div><script>noise</script><img src='photo'>"
        data = {"id": "123", "sourceId": 1, "html": html, "properties": [block, block], "galleryCount": 3}
        self.api.browser.item.return_value = data
        product = normalize({"external_id": "1_123", "title": "Смартфон", "price": 100,
                             "attributes": {"sales_label": "20 купили"}}, "ali", Category("a", "A", (100,)))
        result = (await self.api.detail(product.external_id)).apply(product)
        self.assertTrue(result.description_checked)
        self.assertEqual((result.description, result.brand), ("Текст 1 Текст 2", "Марка"))
        attrs = json.loads(result.attributes)
        self.assertEqual((attrs["sales_label"], attrs["characteristics"]["Цвет"], attrs["photo_count"]),
                         ("20 купили", "Синий", 3))
        for slug in ("123", "1_124", "../../123"):
            with self.assertRaises(SourceError):
                await self.api.detail(slug)
        with self.assertRaises(SourceError):
            item_details(data | {"html": None, "properties": []}, "1_123")
        props[0]["value"] = "Нет"
        info = item_details(data | {"html": "<p><img src='x'></p>"}, "1_123")
        self.assertIsNone(info.description)
        self.assertIsNone(info.brand)
        self.assertEqual(info.attributes["characteristics"], {"Цвет": "Синий"})
        for status in (404, 410):
            self.api.browser.item.side_effect = SourceError(f"HTTP {status}", status)
            self.assertIsNone((await self.api.detail("123")).description)

    async def test_collection_saves_catalog_without_loading_descriptions(self):
        category = Category("ali-327", "Телефоны", tuple(range(101, 110)))
        saved, pages = [], {}

        async def save(products, checkpoint):
            saved.extend(products)
            pages[checkpoint[1]] = checkpoint[2]

        async def existing():
            for product in saved:
                yield dict(external_id=product.external_id, category=product.category, price=product.price)

        async def listing(cat, low, high, number):
            product = normalize({"external_id": low + 1, "title": "Телефон", "price": low or 100}, "ali", cat)
            return CatalogPage([product], False)

        store = Mock(marketplace="aliexpress", pages=AsyncMock(return_value=pages), save=save,
                     existing=existing, register_categories=AsyncMock(), latest_product_id=AsyncMock(return_value=123))
        self.api.catalog_page = AsyncMock(side_effect=listing)
        args = arguments(["collect", "--marketplace", "aliexpress", "--category", "ali-327", "--target", "2"])
        with (patch("commands.connect_db", return_value=MagicMock(close=AsyncMock())),
              patch("commands.CatalogStore.open", return_value=store),
              patch("commands.prepare_plan", return_value=(category,)),
              patch("commands.enrich_pending") as enrich,
              patch.object(Selection, "report")):
            self.assertEqual(await run_db_once(args, self.api, "first"), 0)
            self.assertEqual(len(saved), 2)
            self.assertEqual(len(pages), 2)
            self.assertTrue(all(not p.description_checked for p in saved))
            self.assertEqual(await run_db_once(args, self.api, "resume"), 0)
            args.without_descriptions = True
            self.assertEqual(await run_db_once(args, self.api, "quick"), 0)
        enrich.assert_not_called()
        store.latest_product_id.assert_not_called()
        self.assertEqual(self.api.catalog_page.await_count, 2)

    def test_scoped_accessory_filter_and_cli(self):
        self.assertTrue(device_accessory({"title": "Чехол для ноутбука"}, 16005))
        self.assertFalse(device_accessory({"title": "Ноутбук с чехлом"}, 16005))
        self.assertFalse(device_accessory({"title": "Чехол для ноутбука"}, 619))
        self.assertEqual(arguments(["descriptions"]).marketplace, "wb")
        with self.assertRaises(SystemExit):
            arguments(["descriptions", "--marketplace", "aliexpress"])
        self.assertTrue(arguments(["collect", "--marketplace", "aliexpress", "--without-descriptions"])
                        .without_descriptions)
