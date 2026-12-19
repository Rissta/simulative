import asyncio
import json
import logging
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ..errors import SourceError, StorefrontPause
from ..planning import CATEGORIES, CATEGORY_SIZE, CatalogCategory, Category, PriceDistribution, category_key
from ..price_bands import deciles
from ..products import KOPECK, PRICE_LIMIT, CatalogPage, Product, ProductDetails, as_count, as_number, as_text, normalize
from .aliexpress_browser import ALIEXPRESS, AliExpressBrowser, DirectoryRedirect
from .aliexpress_details import ITEM_ID, item_details


LOG = logging.getLogger(__name__)
MARKETPLACE = "aliexpress"

# Search can return related goods. Require evidence in the title until there
# are verified storefront category IDs for the entire sampling plan.
TITLE_PATTERNS = {
    "smartphones": r"смартфон\w*|мобильн\w+ телефон\w*",
    "laptops": r"ноутбук\w*|лэптоп\w*",
    "headphones": r"наушник\w*|гарнитур\w*",
    "monitors": r"монитор\w*",
    "vacuums": r"пылесос\w*",
    "kettles": r"электрочайник\w*|электрическ\w+ чайник\w*|чайник\w* электрическ\w+",
    "blenders": r"блендер\w*",
    "frying_pans": r"сковород\w*|сотейник\w*|вок",
    "bed_linen": r"постельн\w+ бель\w+",
    "curtains": r"штор[аы]\b|фотоштор\w*|портьер\w*|тюль",
    "pillows": r"подушк[аи](?! (?:безопасности|для сиденья))",
    "towels": r"полотенц[аеы]",
    "tshirts": r"футболк[аи]|майк[аи]",
    "jeans": r"джинсы",
    "dresses": r"плать[ея]|сарафан\w*",
    "hoodies": r"худи|толстовк[аи]|свитшот\w*",
    "sneakers": r"кроссовк[аи]|кеды",
    "backpacks": r"рюкзак\w*",
    "shampoos": r"шампун[ьи]",
    "face_creams": r"крем\w* для (?:кожи )?лица",
    "perfumes": r"(?:туалетн|парфюмерн)\w+ вод[аы]|духи",
    "toothbrushes": r"зубн\w+ щетк[аи]|щетк[аи] зубн\w+",
    "construction_toys": r"конструктор\w*",
    "board_games": r"настольн\w+ игр[аы]|игр[аы] настольн\w+",
    "plush_toys": r"(?:мягк|плюшев)\w+ игрушк[аи]",
    "cat_food": r"корм\b.{0,65}\bдля (?:кошек|котят|котов)",
    "dog_food": r"корм\b.{0,65}\bдля (?:собак|щенков)",
    "drills": r"шуруповерт\w*",
    "car_mats": r"автомобильн\w+ коврик\w*|коврик\w* (?:автомобильн\w+|в салон|в багажник)",
    "exercise_mats": r"коврик\w* (?:для (?:фитнеса|йоги)|спортивн\w*)|спортивн\w+ коврик\w*",
}
TITLE_MATCHERS = {code: re.compile(rf"\b(?:{pattern})\b") for code, pattern in TITLE_PATTERNS.items()}
ACCESSORY = re.compile(
    r"\b(?:чех(?:ол|лы)|кронштейн\w*|держател\w*|креплени\w*|подставк\w*|"
    r"амбушюр\w*|кабел\w*|аккумулятор\w*|насадк\w*|фильтр\w*|запчаст\w*|"
    r"защитн\w+ (?:стекл\w*|пленк\w*))\b"
)


# Restrict exclusions to categories selling the device itself. A case or cable
# can be the intended product in another section of the same catalogue.
DEVICE_ACCESSORY = re.compile(
    r"\b(?:чех(?:ол|лы)|защитн\w+ (?:стекл\w*|пленк\w*)|накладк\w*|ножк\w*|"
    r"кабел\w*|клавиатур\w*|очистител\w*|подставк\w*|креплени\w*|запчаст\w*|"
    r"аккумулятор\w*|петл\w*|зарядн\w+ устройств\w*)\b.{0,55}\bдля\b"
)


def device_accessory(row: dict, native_id: int | None) -> bool:
    if native_id not in {31, 327, 16005, 16006}:
        return False
    title = category_key(as_text(row.get("title")) or "")
    return bool(DEVICE_ACCESSORY.search(title) or re.search(r"\bочиститель экрана\b", title))


def mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def array(value) -> list:
    return value if isinstance(value, list) else []


def ali_item(card: dict) -> dict:
    item = mapping(mapping(card.get("snippetContainer")).get("itemData"))
    properties = mapping(item.get("properties"))
    page = mapping(item.get("pdpInfo"))
    display = mapping(page.get("preloadedData"))
    price = mapping(display.get("price"))
    identifier = properties.get("id")
    source_id = as_count(properties.get("sourceId"))
    slug = f"{source_id}_{identifier}" if source_id else str(identifier)
    attrs = {
        "listing_sku_id": properties.get("preselectSkuId"),
        "storefront_category_id": properties.get("categoryId"),
        "sales_label": display.get("salesCount") or None,
        "variant_count": len(array(properties.get("allSkuIds"))) or None,
    }
    return {
        "external_id": slug if re.fullmatch(ITEM_ID, slug) else None,
        "title": display.get("title"),
        "price": price.get("value") if price.get("currency") == "RUB" else None,
        "currency": price.get("currency"),
        "rating": display.get("rating"),
        "url": f"{ALIEXPRESS}/item/{slug}.html",
        "attributes": {k: v for k, v in attrs.items() if v is not None},
    }


@dataclass(frozen=True)
class Page:
    rows: list[dict]
    has_more: bool = False
    estimated_total: int | None = None


def decode_page(data: dict) -> Page:
    content = mapping(data.get("data")) if "data" in data else data
    feed = mapping(content.get("productsFeed"))
    cards = feed.get("productsV2")
    if not isinstance(cards, list):
        raise SourceError("AliExpress: в JSON нет productsFeed.productsV2.")
    pagination = mapping(content.get("pagination"))
    current = as_count(pagination.get("currentPage"))
    total = as_count(pagination.get("totalPages"))
    estimated = as_count(content.get("resultsCount")) or None
    if not estimated and total and current == 1:
        estimated = min(total * len(cards), 2_147_483_647)
    return Page(list(map(ali_item, map(mapping, cards))),
                current is not None and total is not None and current < total, estimated)


def page_products(
    page: Page, category: Category | None, observed: str | None = None,
) -> Iterator[Product | None]:
    categories = (category,) if category else CATEGORIES
    for row in page.rows:
        title = category_key(as_text(row.get("title")) or "")
        accessory = ACCESSORY.search(title)
        if accessory:
            title = title[:accessory.start()]
        matches = [item for item in categories if TITLE_MATCHERS[item.code].search(title)]
        yield normalize({
            **row, "category": matches[0].code, "observed_at": observed,
        }, "aliexpress_storefront") if len(matches) == 1 else None


def read_page(path: Path) -> Page:
    try:
        return decode_page(mapping(json.loads(path.read_text(encoding="utf-8-sig"))))
    except (ValueError, SourceError) as exc:
        raise SourceError(f"{path.name}: {exc}") from exc


class Storefront:
    name = "AliExpress"
    source = "aliexpress_storefront"
    max_pages = 180

    def __init__(self):
        self.next_request = 0.0
        self.browser = None

    async def close(self):
        if self.browser is not None:
            await asyncio.to_thread(self.browser.close)

    def get_browser(self) -> AliExpressBrowser:
        if self.browser is None:
            self.browser = AliExpressBrowser()
        return self.browser

    async def pause(self, seconds: int = 1):
        await asyncio.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + seconds

    async def detail(self, slug: str) -> ProductDetails:
        if not re.fullmatch(ITEM_ID, slug):
            raise SourceError("AliExpress: некорректный артикул.")
        await self.pause()
        try:
            data = await asyncio.to_thread(lambda: self.get_browser().item(slug))
        except SourceError as exc:
            if exc.http_status in {404, 410}:
                return ProductDetails()
            if exc.http_status == 429 and not isinstance(exc, StorefrontPause):
                raise StorefrontPause(str(exc), 429, retry_after=exc.retry_after) from exc
            raise
        return item_details(data, slug)

    async def discover(self, visited: set[str]):
        await self.pause(8)
        roots = ali_category_links(await asyncio.to_thread(lambda: self.get_browser().categories()))
        if not roots:
            raise SourceError("AliExpress: в каталоге не найдены разделы.")
        for i, (root_id, title, path) in enumerate(roots, 1):
            section = str(root_id)
            if section in visited:
                continue
            await self.pause(8)
            try:
                children = ali_category_links(await asyncio.to_thread(self.get_browser().categories, path))
            except DirectoryRedirect as exc:
                LOG.warning("AliExpress | %s (%s). Сохраняем раздел из общего меню.", title, exc)
                children = []
            except SourceError as exc:
                if exc.http_status != 404:
                    raise
                LOG.warning("AliExpress | раздел %s больше не открывается", title)
                children = []
            categories = {}
            for native_id, name, _ in children or [(root_id, title, path)]:
                # The menu entry 16005 also contains accessories. Its child
                # "Ноутбуки" (31) is the category for the computers themselves.
                if native_id == 16005 and category_key(name) == "ноутбуки":
                    native_id = 31
                label = f"{name} · {title}" if native_id != root_id else name
                categories.setdefault(native_id, CatalogCategory(f"ali-{native_id}", label[:255], name, native_id))
            LOG.info("AliExpress | получены разделы каталога %s/%s", i, len(roots))
            yield section, tuple(categories.values())

    def read_search(self, phrase: str, lo: int, hi: int | None, number: int, native_id: int | None) -> Page:
        data = self.get_browser().search(phrase, lo, hi, number, native_id)
        page = decode_page(data)
        current = as_count(mapping(data.get("pagination")).get("currentPage"))
        if page.rows and current is not None and current != number:
            raise SourceError(f"AliExpress: запрошена страница {number}, витрина вернула страницу {current}.")
        if native_id is not None and str(native_id) not in set(map(str, array(data.get("categoryPath")))):
            rows = [
                row for row in page.rows
                if as_count(row["attributes"].get("storefront_category_id")) == native_id
            ]
            return Page(rows, page.has_more and bool(rows))
        return page

    async def page(
        self, phrase: str, lo: int, hi: int | None, number: int = 1, native_id: int | None = None,
    ) -> Page:
        await self.pause()
        return await asyncio.to_thread(self.read_search, phrase, lo, hi, number, native_id)

    async def price_distribution(self, category: CatalogCategory) -> PriceDistribution:
        # Combining SearchText with CatId can switch between category results and
        # keyword results at different price thresholds. Use CatId consistently.
        async def probe(high: int | None = None, sort: str = "price_asc") -> Page:
            await self.pause()
            data = await asyncio.to_thread(
                lambda: self.get_browser().search("", 0, high, 1, category.native_id, sort)
            )
            page = decode_page(data)
            if not page.rows:
                return Page([], estimated_total=0)
            if str(category.native_id) not in map(str, array(data.get("categoryPath"))):
                raise SourceError(f"AliExpress: витрина не подтвердила категорию {category.code}.")
            if data.get("selectedSort") != sort.upper():
                raise SourceError("AliExpress: витрина не применила сортировку по цене.")
            if high is not None:
                maximum = as_number(mapping(data.get("priceFilter")).get("maxPrice"))
                if maximum != high - KOPECK:
                    raise SourceError("AliExpress: витрина не применила верхнюю границу цены.")
            if not page.estimated_total or as_count(mapping(data.get("pagination")).get("currentPage")) != 1:
                raise SourceError("AliExpress: не удалось определить объём выдачи на первой странице.")
            return page

        def prices(page: Page) -> list[int]:
            values = [int(price * 100) for row in page.rows
                      if (price := as_number(row["price"])) is not None and KOPECK <= price <= PRICE_LIMIT]
            if not values:
                raise SourceError("AliExpress: нет цен в рублях в отсортированной выдаче.")
            return values

        async def count_below(high: int) -> int:
            return (await probe(high)).estimated_total

        # minPrice/maxPrice echo the request. Read observed extrema from both sorted pages.
        ascending = await probe(sort="price_asc")
        if not ascending.rows:
            return PriceDistribution(0)
        if ascending.estimated_total < CATEGORY_SIZE:
            return PriceDistribution(ascending.estimated_total)
        descending = await probe(sort="price_desc")
        low, high = min(prices(ascending)), max(prices(descending))
        if high < low:
            raise SourceError("AliExpress: отсортированные страницы вернули несовместимые цены.")
        bounds = PriceDistribution(ascending.estimated_total, low, high)
        cuts = await deciles(bounds, count_below)
        if cuts:
            LOG.info("AliExpress | %s | Оценка выдачи %s, крайние цены %.2f–%.2f ₽, границы %s ₽",
                     category.name, bounds.total, low / 100, high / 100, ", ".join(map(str, cuts)))
        return replace(bounds, cuts=cuts)

    async def catalog_page(self, category: Category, low: int, high: int | None, page: int) -> CatalogPage:
        result = await self.page("", low, high, page, category.native_id)
        observed = datetime.now(timezone.utc).isoformat()
        products = [
            normalize({**row, "observed_at": observed}, self.source, category)
            for row in result.rows if not device_accessory(row, category.native_id)
        ]
        return CatalogPage(products, result.has_more, result.estimated_total)


def ali_category_links(rows: list) -> list[tuple[int, str, str]]:
    entries = []
    for row in map(mapping, rows):
        native_id = as_count(row.get("id"))
        name = as_text(row.get("title"))
        link = as_text(row.get("link"))
        if not native_id or not name or not link:
            continue
        url = urlsplit(link)
        if not url.scheme and not url.netloc and url.path.startswith(f"/category/{native_id}/"):
            entries.append((native_id, name, url.path + "?source=nav_category"))
    return entries


async def probe_storefront(api: Storefront, category: Category) -> int:
    lower, upper = category.cuts[:2]
    page = await api.page(category.name, lower, upper)
    accepted = sum(
        product is not None and product.price_band == 1
        for product in page_products(page, category)
    )
    print(f"{api.name} | {category.name} | строк {len(page.rows)}, в категории и диапазоне {accepted}.")
    return 0 if accepted else 2


def probe_storefront_file(path: Path, category: Category | None) -> int:
    page = read_page(path)
    valid_prices = sum(
        as_text(row.get("title")) is not None and as_number(row.get("price")) is not None
        for row in page.rows
    )
    accepted = sum(product is not None for product in page_products(page, category))
    print(
        f"AliExpress | карточек в ответе {len(page.rows)}, "
        f"с названием и ценой {valid_prices}, по плану отбора {accepted}."
    )
    return 0 if accepted else 2
