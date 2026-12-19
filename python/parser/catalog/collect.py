import asyncio
import logging
from collections.abc import AsyncIterator
from itertools import islice
from typing import Protocol

from .errors import SourceError
from .planning import CATEGORY_SIZE, CatalogCategory, Category, PriceDistribution, category_fits, category_key, section_order
from .products import MARKETPLACES, CatalogPage
from .selection import Selection
from .store import CatalogStore, WRITER_IDLE_SECONDS


LOG = logging.getLogger(__name__)


class CatalogSource(Protocol):
    source: str
    max_pages: int

    def discover(self, visited: set[str]) -> AsyncIterator[tuple[str, tuple[CatalogCategory, ...]]]: ...

    async def price_distribution(self, category: CatalogCategory) -> PriceDistribution: ...

    async def catalog_page(self, category: Category, low: int, high: int | None, page: int) -> CatalogPage: ...


def plan_scope(rows, requested: str | None):
    if not requested:
        # Retain previously selected categories during a change of price bands.
        return sorted(section_order(rows), key=lambda row: not row.get("band_quota", 0))
    key = category_key(requested)
    matches = [
        row for row in rows
        if key in (category_key(row["code"]), category_key(row["name"]), category_key(row["search_phrase"]))
    ]
    if not matches:
        raise SourceError(f"В плане нет категории «{requested}». Используйте её код из plan.")
    if len(matches) > 1:
        codes = ", ".join(row["code"] for row in matches[:10])
        raise SourceError(f"Уточните категорию по коду ({codes}).")
    return matches


def sampled_categories(rows) -> tuple[Category, ...]:
    return tuple(
        Category(row["code"], row["name"], tuple(row["price_cuts"]), native_id=row["native_id"],
                 search_phrase=row["search_phrase"], estimated_cards=row["estimated_cards"])
        for row in rows if row["price_cuts"] is not None
    )


async def report_plan(store: CatalogStore, scope, target: int, as_json: bool):
    eligible = (row for row in scope if not row["sampled"] or
                (row["price_cuts"] and category_fits(row["estimated_cards"], target)))
    planned = list(islice(eligible, max(1, target // CATEGORY_SIZE)))
    waiting = [row["name"] for row in planned if not row["sampled"]]
    selection = Selection(target, sampled_categories(planned))
    if selection.by_code:
        for row in await store.band_counts(list(selection.by_code)):
            key = row["code"], row["band"]
            selection.counts[key] = min(row["cards"], selection.quotas.get(key, 0))
        selection.missing = selection.target - sum(selection.counts.values())
    report = selection.report_json if as_json else selection.report
    report(store.marketplace, waiting)


async def sample_prices(store: CatalogStore, api: CatalogSource, category: CatalogCategory) -> PriceDistribution:
    # A sequence of browser navigations can outlast the writer's idle timeout.
    task = asyncio.create_task(api.price_distribution(category))
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=WRITER_IDLE_SECONDS / 3)
            if not done:
                await store.conn.execute("SELECT 1")
                LOG.info("%s | %s | Продолжаем уточнять границы цен.", MARKETPLACES[store.marketplace], category.name)
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def exclude_exhausted_categories(store: CatalogStore, api: CatalogSource, scope):
    """Оставляет категории, которые ещё можно добрать по сохранённым страницам."""
    categories = sampled_categories(scope)
    selection = Selection(CATEGORY_SIZE * len(categories), categories)
    if not selection.categories:
        return scope

    for row in await store.band_counts(list(selection.by_code)):
        key = row["code"], row["band"]
        selection.counts[key] = min(row["cards"], selection.quotas.get(key, 0))

    pages = await store.pages(api.source)
    destination = getattr(api, "destination", "")
    excluded = set()
    for category in selection.categories:
        bands = range(category.band_count)
        missing = [band for band in bands if selection.missing_for(category.code, band)]
        closed = [band for band in missing if pages.get(selection.page_scope(destination, category, band)) == 0]
        has_cards = any(selection.counts[category.code, band] for band in bands)
        # HTTP-сбой не записывает отметку исчерпания. Категорию можно продолжить после сбоя.
        if closed and (len(closed) == len(missing) or not has_cards):
            excluded.add(category.code)
    if excluded:
        LOG.info("Wildberries | Категорий с недобором и исчерпанной выдачей: %s. Выбираем замену из резерва.",
                 len(excluded))
    return [row for row in scope if row["code"] not in excluded]


async def prepare_plan(store: CatalogStore, api: CatalogSource, requested: str | None,
                       target: int, *, progress: bool = False,
                       skip_exhausted: bool = False) -> tuple[Category, ...]:
    directory_source = f"{api.source}_directory"
    visited = set(await store.pages(directory_source))
    if "complete" not in visited:
        LOG.info("%s | Загрузка категорий витрины", MARKETPLACES[store.marketplace])
        async for section, candidates in api.discover(visited):
            async with store.conn.transaction():
                await store.seed_plan(candidates)
                await store.save([], (directory_source, section, 0))
        await store.save([], (directory_source, "complete", 0))
    rows = await store.plan()
    if not rows:
        raise SourceError("В справочнике витрины нет доступных товарных категорий.")
    scope = plan_scope(rows, requested)
    if skip_exhausted:
        scope = await exclude_exhausted_categories(store, api, scope)
    if progress:
        await report_plan(store, scope, target, True)
    selected = []
    limit = max(1, target // CATEGORY_SIZE)
    for index, row in enumerate(scope):
        if len(selected) == limit:
            break
        if not row["sampled"]:
            category = CatalogCategory(row["code"], row["name"], row["search_phrase"], row["native_id"])
            LOG.info("%s | %s | Расчёт диапазонов, отобрано %s/%s", MARKETPLACES[store.marketplace],
                     category.name, len(selected), min(limit, len(scope)))
            sample = await sample_prices(store, api, category)
            await store.save_sample(category.code, sample.cuts, sample.total or None, sample.minimum_u, sample.maximum_u)
            row = dict(row, sampled=True, price_cuts=sample.cuts, estimated_cards=sample.total or None)
            scope[index] = row
            if progress:
                await report_plan(store, scope, target, True)
            if not sample.cuts:
                LOG.info("%s | Недостаточно товаров или разных цен, пропускаем.", category.name)
        if row["price_cuts"] and category_fits(row["estimated_cards"], target):
            selected.append(row)
    return sampled_categories(selected)


async def collect_catalog(
    store: CatalogStore, selection: Selection, api: CatalogSource, rescan: bool, max_pages: int | None,
    *, skip_empty_exhausted: bool = False,
):
    pages = {} if rescan else await store.pages(api.source)
    limit = min(api.max_pages, max_pages) if max_pages else api.max_pages
    for category in selection.categories:
        for band, (lo, hi) in enumerate(zip((0, *category.cuts), (*category.cuts, None))):
            if not selection.missing_for(category.code, band):
                continue
            scope = selection.page_scope(getattr(api, "destination", ""), category, band)
            number = pages.get(scope, 1)
            # Сохранённая отметка исчерпания относится только к этому диапазону.
            if not number or number > limit:
                continue
            LOG.info("%s | %s | %s ₽", MARKETPLACES[store.marketplace], category.name, category.labels()[band])
            seen_pages = set()
            while number and number <= limit and selection.missing_for(category.code, band):
                page = await api.catalog_page(category, lo, hi, number)
                identifiers = frozenset(product.external_id for product in page.products if product is not None)
                if identifiers and identifiers in seen_pages:
                    number = 0
                    await selection.commit(store, (api.source, scope, 0))
                    break
                seen_pages.add(identifiers)
                try:
                    for product in page.products:
                        selection.accept(product if product is not None and product.price_band == band else None)
                    number = number + 1 if page.has_more and number < api.max_pages else 0
                    previous = selection.added
                    await selection.commit(store, (api.source, scope, number))
                    selection.report_progress(previous)
                except BaseException:
                    selection.discard_pending()
                    raise
            if not number and (missing := selection.missing_for(category.code, band)):
                if skip_empty_exhausted and not any(
                    selection.counts[category.code, index] for index in range(category.band_count)
                ):
                    # Без карточек и с исчерпанным диапазоном категория не подходит для полной квоты.
                    LOG.info("Wildberries | %s | В исчерпанном диапазоне нет карточек для квоты. "
                             "Категория пуста, переходим к следующей.", category.name)
                    break
                LOG.info("%s | %s | %s ₽ | Выдача исчерпана, не хватает %s. Проверяем следующий диапазон.",
                         MARKETPLACES[store.marketplace], category.name, category.labels()[band], missing)
