import asyncio
import logging
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs

import httpx

from ..errors import SourceError, TemporarySourceError
from ..planning import CATEGORIES, CatalogCategory, Category, PriceDistribution, category_key, resolve_category
from ..products import CatalogPage, Product, as_count, as_number, as_text, normalize
from ..price_bands import deciles
from .wb_prices import filter_data, read_bounds


WB_URL = "https://www.wildberries.ru/__internal/u-search/exactmatch/ru/common/v18/search"
WB_MENU = "https://static-basket-01.wbbasket.ru/vol0/data/main-menu-ru-ru-v3.json"
SESSION_REFRESH_INTERVAL = 20
LOG = logging.getLogger(__name__)


class JsonSource:
    def __init__(self, client: httpx.AsyncClient, pause: float, name: str):
        self.client = client
        self.pause = pause
        self.name = name
        self.next_request = 0.0

    async def get(self, url: str, params: dict) -> dict:
        for attempt in range(3):
            await asyncio.sleep(max(0, self.next_request - time.monotonic()))
            self.next_request = time.monotonic() + self.pause
            try:
                response = await self.client.get(url, params=params)
            except httpx.RequestError as exc:
                if attempt == 2:
                    raise SourceError(f"{self.name}: {type(exc).__name__}.") from exc
                await asyncio.sleep(2**attempt)
                continue
            try:
                body = response.json()
            except ValueError:
                body = None
            if response.status_code == 200 and isinstance(body, dict):
                return body
            error = body.get("error") if isinstance(body, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            if code == "quota_exceeded":
                raise SourceError(f"{self.name}: дневная квота исчерпана.")
            # Подтверждённое ограничение по частоте или временный серверный сбой.
            if attempt < 2 and (code == "rate_limited" or response.status_code in {500, 502, 503, 504}):
                delay = as_number(response.headers.get("Retry-After"))
                if delay is None:
                    delay = 30 if response.status_code in {429, 503} else 2**attempt
                if 0 <= delay <= 60:
                    await asyncio.sleep(float(delay))
                    continue
            suffix = f" ({code})" if isinstance(code, str) and code.isidentifier() else ""
            raise SourceError(
                f"{self.name}: HTTP {response.status_code}{suffix}. Ожидался JSON каталога.",
                response.status_code, retry_after=response.headers.get("Retry-After"),
            )
        raise AssertionError("request attempts exhausted")


def match_path(path: list):
    if isinstance(path, list) and all(isinstance(part, str) for part in path):
        return resolve_category(path)
    return None


def wb_menu_categories(menu: list) -> tuple[CatalogCategory, ...]:
    categories = {}

    def walk(nodes, parent=""):
        for node in nodes:
            if not isinstance(node, dict):
                continue
            name = node.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            children = node.get("childs")
            if isinstance(children, list) and children:
                walk(children, parent or name)
                continue
            query = node.get("query")
            filters = parse_qs(query) if isinstance(query, str) else {}
            subject = filters.get("subject", [])
            if list(filters) == ["subject"] and len(subject) == 1 and subject[0].isascii() and subject[0].isdigit():
                native_id = int(subject[0])
                label = f"{name} · {parent}" if parent else name
                categories.setdefault(native_id, CatalogCategory(f"wb-{native_id}", label[:255], name, native_id))

    walk(menu)
    return tuple(categories.values())


class Wildberries(JsonSource):
    source = "wb_search"
    max_pages = 60

    def __init__(self, client: httpx.AsyncClient, destination: str):
        super().__init__(client, 1.0, "Wildberries")
        self.destination = destination
        self.session_started_at = None
        self.subjects_by_phrase: dict[str, dict[int, str]] = {}

    async def open_session(self):
        from .wb_session.headers import HEADERS
        from .wb_session.browser import COOKIE_NEED, get_token

        try:
            token = await asyncio.to_thread(get_token)
        except Exception as exc:
            raise TemporarySourceError(
                f"Wildberries: не удалось открыть Chrome ({type(exc).__name__})."
            ) from exc
        if not token:
            raise TemporarySourceError("Wildberries: Chrome не получил сессию витрины.")
        self.client.headers.update(HEADERS)
        self.client.cookies.set(COOKIE_NEED, token, domain="www.wildberries.ru", path="/")
        self.session_started_at = time.monotonic()

    async def search(self, phrase: str, resultset: str, **filters) -> dict:
        params = {
            "ab_testid": "promo_mask_test_1", "appType": 1, "autoselectFilters": "false",
            "curr": "rub", "dest": self.destination, "hide_dtype": 9, "hide_vflags": 4294967296,
            "inheritFilters": "false", "lang": "ru", "query": phrase,
            "resultset": resultset, "spp": 30, "suppressSpellcheck": "false", **filters,
        }
        if self.session_started_at is None:
            await self.open_session()
        try:
            return await self.get(WB_URL, params)
        except SourceError as exc:
            if exc.http_status != 498:
                raise
        # A fresh session can also fail. Keep the cooldown, then retry this exact page once.
        delay = max(0, SESSION_REFRESH_INTERVAL - (time.monotonic() - self.session_started_at))
        page = filters.get("page", "фильтры")
        LOG.warning("Wildberries: HTTP 498, страница %s. Через %.1f с обновим сессию и повторим запрос.", page, delay)
        if delay:
            await asyncio.sleep(delay)
        await self.open_session()
        try:
            return await self.get(WB_URL, params)
        except SourceError as exc:
            if exc.http_status != 498:
                raise
            raise SourceError(
                f"Wildberries: повторный HTTP 498 после обновления сессии (страница {page}). "
                "Попробуйте продолжить сбор позже.", 498, retry_after=exc.retry_after
            ) from exc

    async def subjects(self, phrase: str) -> dict[int, str]:
        if phrase in self.subjects_by_phrase:
            return self.subjects_by_phrase[phrase]
        payload = await self.search(phrase, "filters")
        filters = payload.get("filters")
        if filters is None and isinstance(payload.get("data"), dict):
            filters = payload["data"].get("filters")
        if not isinstance(filters, list):
            raise SourceError("Wildberries: формат фильтров поиска изменился.")
        subjects = {}
        for filter_ in filters:
            if not isinstance(filter_, dict) or filter_.get("key") != "xsubject":
                continue
            for item in filter_.get("items") or ():
                if isinstance(item, dict) and type(item.get("id")) is int and isinstance(item.get("name"), str):
                    subjects[item["id"]] = item["name"]
        self.subjects_by_phrase[phrase] = subjects
        return subjects

    async def category_subjects(self, phrase: str, category: Category) -> set[int]:
        names = {category_key(name) for name in (category.name, *category.aliases, *category.wb_subject_names)}
        subjects = await self.subjects(phrase)
        matches = {subject_id for subject_id, name in subjects.items() if category_key(name) in names}
        return matches.union(category.wb_subject_ids)

    async def discover(self, visited: set[str]):
        if "menu" in visited:
            return
        try:
            response = await self.client.get(WB_MENU)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SourceError("Wildberries: не удалось получить дерево категорий.") from exc
        if not isinstance(payload, list) or not (categories := wb_menu_categories(payload)):
            raise SourceError("Wildberries: в меню не найдены категории с товарным идентификатором.")
        yield "menu", categories

    async def price_distribution(self, category: CatalogCategory) -> PriceDistribution:
        phrase = category.phrase
        filters = {"xsubject": str(category.native_id)}
        bounds = read_bounds(await self.search(phrase, "filters", **filters))

        async def count_below(price: int) -> int:
            data = await self.search(phrase, "filters", priceU=f"1;{price * 100 - 1}", **filters)
            return int(filter_data(data)["total"])

        cuts = await deciles(bounds, count_below)
        return PriceDistribution(bounds.total, bounds.minimum_u, bounds.maximum_u, cuts)

    async def product_payload(
        self, phrase: str, lo: int, hi: int | None, page: int, native_id: int | None = None,
    ) -> tuple[list, int | None]:
        # WB принимает цену в копейках, верхняя граница включительная.
        upper = hi * 100 - 1 if hi is not None else 999_999_999_999
        filters = {"xsubject": str(native_id)} if native_id is not None else {}
        payload = await self.search(phrase, "catalog", page=page, priceU=f"{max(lo * 100, 1)};{upper}", **filters)
        if payload.get("products") is None and isinstance(payload.get("data"), dict):
            payload = payload["data"]
        products = payload.get("products")
        if not isinstance(products, list):
            raise SourceError("Wildberries: формат страницы товаров изменился.")
        return products, as_count(payload.get("total"))

    async def products(self, phrase: str, lo: int, hi: int | None, page: int) -> list:
        rows, _ = await self.product_payload(phrase, lo, hi, page)
        return rows

    @staticmethod
    def product(
        row: dict, category: Category, observed_at: str, subject_ids: set[int],
    ) -> Product | None:
        if not isinstance(row, dict):
            return None
        if row.get("subjectId") not in subject_ids:
            if category.native_id is not None:
                return None
            matched = match_path([str(row.get("entity") or ""), str(row.get("subj_name") or "")])
            if not matched or matched[0] != category:
                return None
        if category.wb_title_terms:
            title = category_key(str(row.get("name") or ""))
            if not any(term in title for term in category.wb_title_terms):
                return None
        sizes = row.get("sizes")
        if not isinstance(sizes, list):
            sizes = []
        size_prices = [size.get("price") for size in sizes if isinstance(size, dict)]
        valid = []
        for price in size_prices:
            if isinstance(price, dict):
                final = as_number(price.get("product"))
                if final and final > 0:
                    valid.append((final, as_number(price.get("basic"))))
        if valid:
            final, old = min(valid, key=lambda pair: pair[0])
        else:
            final, old = as_number(row.get("salePriceU")), as_number(row.get("priceU"))
        return normalize({
            "external_id": row.get("id"), "title": row.get("name"), "category": category.code,
            "price": final / 100 if final is not None else None,
            "old_price": old / 100 if old is not None else None,
            "brand": row.get("brand"),
            "url": f"https://www.wildberries.ru/catalog/{row.get('id')}/detail.aspx",
            "rating": row.get("reviewRating") or row.get("rating"),
            "reviews_count": row.get("feedbacks"), "stock_qty": row.get("totalQuantity"),
            "observed_at": observed_at,
            "attributes": {
                **{k: row[k] for k in ("colors", "entity", "subjectId", "weight", "volume", "pics") if k in row},
                "sizes": list(dict.fromkeys(
                    label for size in sizes if isinstance(size, dict)
                    if (label := as_text(size.get("origName"))) and label != "0"
                )),
            },
        }, "wb_search", category)

    async def catalog_page(self, category: Category, low: int, high: int | None, page: int) -> CatalogPage:
        rows, estimate = await self.product_payload(category.search_phrase or category.name, low, high, page, category.native_id)
        observed = datetime.now(timezone.utc).isoformat()
        return CatalogPage(
            [self.product(row, category, observed, {category.native_id}) for row in rows],
            bool(rows),
            estimate,
        )


async def probe_source(api: Wildberries) -> int:
    category = CATEGORIES[0]
    subject_ids = await api.category_subjects(category.name, category)
    rows = await api.products(category.name, category.cuts[0], category.cuts[1], 1)
    products = (api.product(row, category, "", subject_ids) for row in rows)
    accepted = sum(product is not None and product.price_band == 1 for product in products)
    print(f"Wildberries | {category.name} | строк {len(rows)}, подходящих {accepted}.")
    return 0 if accepted else 2
