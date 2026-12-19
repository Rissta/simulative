import json
import logging
from dataclasses import dataclass

import asyncpg

from .errors import CardDetailsError, SourceError
from .products import MARKETPLACES, ProductDetails
from .selection import Selection
from .sources.aliexpress import Storefront
from .sources.aliexpress.details import ITEM_ID
from .sources.wildberries.details import DETAIL_CONNECTIONS, WildberriesDetails
from .store import CatalogStore


LOG = logging.getLogger(__name__)
MAX_BATCH = 5_000
ALIEXPRESS_PENDING = """
    FROM products
    WHERE marketplace_id = $1 AND external_id ~ $2
      AND id <= $3 AND description_checked_at IS NULL AND NULLIF(btrim(description), '') IS NULL
"""


@dataclass
class EnrichmentProgress:
    processed: int = 0
    described: int = 0
    branded: int = 0
    with_characteristics: int = 0
    skipped: int = 0


async def enrich_descriptions(conn: asyncpg.Connection, details: WildberriesDetails | Storefront,
                              marketplace: str, limit: int | None):
    if limit is None and marketplace != "aliexpress":
        raise SourceError("Загрузка всех описаний доступна для AliExpress.")
    store = await CatalogStore.open(conn, marketplace, write=True)
    if limit is None:
        await enrich_all_aliexpress(store, details)
    else:
        await enrich_pending(store, details, limit)


async def enrich_all_aliexpress(store: CatalogStore, details: Storefront):
    await require_description_column(store.conn)
    upper_id = await store.latest_product_id()
    keys = (store.market_id, ITEM_ID, upper_id)
    total = await store.conn.fetchval("SELECT count(*) " + ALIEXPRESS_PENDING, *keys)
    if not total:
        LOG.info("AliExpress: нет карточек, ожидающих проверки описания.")
        return

    LOG.info("AliExpress: проверяем описания для всех непроверенных карточек (%s).", total)
    progress = EnrichmentProgress()
    last_id = 0
    while True:
        rows = await store.conn.fetch("SELECT id, external_id " + ALIEXPRESS_PENDING
                                      + " AND id > $4 ORDER BY id LIMIT $5", *keys, last_id, MAX_BATCH)
        if not rows:
            return
        await enrich_rows(store, details, rows, progress, total)
        last_id = rows[-1]["id"]


async def load_details(details: WildberriesDetails | Storefront, rows):
    if isinstance(details, WildberriesDetails):
        for start in range(0, len(rows), DETAIL_CONNECTIONS):
            batch = rows[start:start + DETAIL_CONNECTIONS]
            results = await details.batch_details([row["external_id"] for row in batch])
            for row, info in zip(batch, results, strict=True):
                yield row, info
        return
    for row in rows:
        try:
            info = await details.detail(row["external_id"])
        except CardDetailsError as exc:
            # Пропуск относится к карточке. Ограничения витрины прерывают всю дозагрузку.
            LOG.warning("AliExpress | Карточка %s пропущена. %s", row["external_id"], exc)
            info = None
        yield row, info


async def require_description_column(conn: asyncpg.Connection):
    if not await conn.fetchval("""
        SELECT EXISTS (
            SELECT 1 FROM pg_attribute
            WHERE attrelid = 'products'::regclass
              AND attname = 'description_checked_at' AND NOT attisdropped
        )
    """):
        raise RuntimeError("Запустите Java-приложение с новой версией проекта, чтобы Flyway обновил базу.")


async def enrich_pending(store: CatalogStore, details: WildberriesDetails | Storefront, limit: int,
                         selection: Selection | None = None, *, after_product_id: int | None = None):
    """Догружает непроверенные карточки в квотах под блокировкой сборщика."""
    conn, marketplace = store.conn, store.marketplace
    name = MARKETPLACES[marketplace]
    pattern = ITEM_ID if marketplace == "aliexpress" else "^[1-9][0-9]{0,9}$"
    quotas = None if selection is None else json.dumps([
        {"code": code, "band": band, "quota": quota}
        for (code, band), quota in selection.quotas.items() if quota
    ])
    await require_description_column(conn)
    rows = await conn.fetch("""
        WITH requested AS (
            SELECT * FROM jsonb_to_recordset($4::jsonb) AS q(code text, band integer, quota integer)
        ), ranked AS (
            SELECT p.id, p.external_id, q.quota, p.description_checked_at IS NULL
                       AND NULLIF(btrim(p.description), '') IS NULL AS pending,
                   row_number() OVER (
                       PARTITION BY p.category_id, s.catalog_band
                       ORDER BY p.id
                   ) AS position
            FROM products p
            JOIN product_snapshots s ON s.product_id = p.id AND s.catalog_band IS NOT NULL
            JOIN categories c ON c.id = p.category_id
            JOIN catalog_sampling_plan plan ON plan.marketplace_id = p.marketplace_id
                AND c.external_id = 'catalog:' || plan.code
            LEFT JOIN requested q ON q.code = plan.code AND q.band = s.catalog_band
            WHERE p.marketplace_id = $1 AND p.external_id ~ $3
              AND (($4::jsonb IS NULL AND plan.band_quota > 0) OR q.quota IS NOT NULL)
        )
        SELECT id, external_id FROM ranked
        WHERE pending AND (quota IS NULL OR position <= quota)
          AND ($5::bigint IS NULL OR id > $5)
        ORDER BY position, id LIMIT $2
    """, store.market_id, limit, pattern, quotas, after_product_id)
    if not rows:
        LOG.info("%s: нет карточек, ожидающих проверки описания.", name)
        return

    LOG.info("%s: проверяем описания для %s карточек из сохранённого каталога.", name, len(rows))
    await enrich_rows(store, details, rows, EnrichmentProgress(), len(rows))


async def enrich_rows(store: CatalogStore, details: WildberriesDetails | Storefront, rows,
                      progress: EnrichmentProgress, total: int):
    async for row, info in load_details(details, rows):
        if info is None:
            progress.skipped += 1
        else:
            await save_details(store.conn, row["id"], info)
            progress.described += info.description is not None
            progress.branded += info.brand is not None
            progress.with_characteristics += "characteristics" in info.attributes
        progress.processed += 1
        if progress.processed % 25 == 0 or progress.processed == total:
            LOG.info("%s: обработано %s/%s, описаний %s, брендов %s, с характеристиками %s, пропущено %s.",
                     MARKETPLACES[store.marketplace], progress.processed, total, progress.described,
                     progress.branded, progress.with_characteristics, progress.skipped)


async def save_details(conn: asyncpg.Connection, product_id: int, info: ProductDetails):
    async with conn.transaction():
        await conn.execute("""
            UPDATE products SET description = coalesce(nullif(btrim(description), ''), $2),
                brand = coalesce(nullif(btrim(brand), ''), $3), description_checked_at = now()
            WHERE id = $1 AND description_checked_at IS NULL
        """, product_id, info.description, info.brand)
        if info.attributes:
            await conn.execute("""
                UPDATE product_snapshots SET attributes = coalesce(attributes, '{}'::jsonb) || $2::jsonb
                WHERE product_id = $1 AND catalog_band IS NOT NULL
            """, product_id, json.dumps(info.attributes, ensure_ascii=False))
