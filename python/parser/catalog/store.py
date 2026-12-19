import logging

import asyncpg

from .planning import CATEGORY_SIZE, CatalogCategory, Category
from .price_bands import PRICE_BANDS, MIN_PER_BAND
from .products import Product


LOG = logging.getLogger(__name__)
WRITER_IDLE_SECONDS = 180


async def lock_marketplace(conn: asyncpg.Connection, market_id: int, marketplace: str, run_id: str | None):
    # Limit only this writer session. An abandoned client must not block later runs indefinitely.
    name = f"forecast-parser:{marketplace}:{run_id or 'manual'}"
    await conn.execute("""
        SELECT set_config('application_name', $1, false),
               set_config('idle_session_timeout', $2, false),
               set_config('idle_in_transaction_session_timeout', $2, false)
    """, name, f"{WRITER_IDLE_SECONDS}s")
    if await conn.fetchval("SELECT pg_try_advisory_lock(413871, $1::integer)", market_id):
        return
    owner = await conn.fetchrow("""
        SELECT a.pid, a.application_name FROM pg_locks l
        JOIN pg_stat_activity a ON a.pid = l.pid
        WHERE l.locktype = 'advisory' AND l.granted AND l.classid = 413871
          AND l.objid = $1::oid AND l.objsubid = 2 AND a.datname = current_database()
    """, market_id)
    if owner and (not run_id or owner["application_name"] != name):
        raise RuntimeError(f"Для {marketplace} занята запись в PostgreSQL (PID {owner['pid']}). "
                           "Проверьте другой запуск парсера. Если он прервался, повторите через 3 минуты.")
    # The same run may reconnect before PostgreSQL notices that its old socket is gone.
    LOG.info("%s | Ожидаем освобождения предыдущего соединения PostgreSQL.", marketplace)
    try:
        await conn.execute("SELECT pg_advisory_lock(413871, $1::integer)", market_id,
                           timeout=WRITER_IDLE_SECONDS + 5)
    except TimeoutError as exc:
        raise RuntimeError(f"Не удалось дождаться освобождения записи для {marketplace}.") from exc


CREATE_STAGE = """
CREATE TEMP TABLE catalog_batch (
    external_id TEXT, category TEXT, price_band SMALLINT, title TEXT,
    price NUMERIC(12,2), brand TEXT, url TEXT, description TEXT, old_price NUMERIC(12,2),
    rating NUMERIC(3,2), reviews_count INTEGER, stock_qty INTEGER,
    sales_units INTEGER, sales_period_days INTEGER, attributes JSONB,
    observed_at TIMESTAMPTZ, source TEXT, description_checked BOOLEAN
) ON COMMIT DELETE ROWS
"""

SAVE_BATCH = """
WITH saved_products AS (
    INSERT INTO products (marketplace_id, external_id, category_id, title, brand, url, description, description_checked_at)
    SELECT $1, b.external_id, c.id, b.title, b.brand, b.url, b.description,
           CASE WHEN b.description_checked THEN now() END
    FROM catalog_batch b
    JOIN categories c ON c.marketplace_id = $1 AND c.external_id = 'catalog:' || b.category
    ON CONFLICT (marketplace_id, external_id) DO UPDATE SET
        category_id = EXCLUDED.category_id,
        title = EXCLUDED.title,
        brand = COALESCE(EXCLUDED.brand, products.brand),
        url = COALESCE(EXCLUDED.url, products.url),
        description = COALESCE(EXCLUDED.description, products.description),
        description_checked_at = COALESCE(EXCLUDED.description_checked_at, products.description_checked_at),
        last_seen_at = now()
    RETURNING id, external_id
)
INSERT INTO product_snapshots
    (product_id, catalog_band, price, old_price, discount_percent, rating, reviews_count,
     stock_qty, sales_units, sales_period_days, attributes, catalog_observed_at, catalog_source)
SELECT p.id, b.price_band, b.price, b.old_price,
       round(100 * (b.old_price - b.price) / NULLIF(b.old_price, 0), 2),
       b.rating, b.reviews_count, b.stock_qty, b.sales_units, b.sales_period_days,
       b.attributes, b.observed_at, b.source
FROM catalog_batch b
JOIN saved_products p USING (external_id)
ON CONFLICT (product_id) WHERE catalog_band IS NOT NULL DO NOTHING
"""


class CatalogStore:
    def __init__(self, conn: asyncpg.Connection, market_id: int, marketplace: str):
        self.conn = conn
        self.market_id = market_id
        self.marketplace = marketplace

    @classmethod
    async def open(cls, conn: asyncpg.Connection, marketplace: str, write: bool = False, *, run_id: str | None = None):
        market_id = await conn.fetchval("SELECT id FROM marketplaces WHERE code = $1", marketplace)
        if market_id is None:
            raise RuntimeError(f"В PostgreSQL отсутствует площадка {marketplace}. Примените миграции Flyway.")
        if await conn.fetchval("SELECT to_regclass('catalog_current')") is None:
            raise RuntimeError("В PostgreSQL отсутствует catalog_current. Примените миграции Flyway.")
        if write:
            await lock_marketplace(conn, market_id, marketplace, run_id)
            await conn.execute(CREATE_STAGE)
        return cls(conn, market_id, marketplace)

    async def seed_plan(self, categories: tuple[CatalogCategory, ...]):
        offset = await self.conn.fetchval("""
            SELECT COALESCE(max(position) + 1, 0)
            FROM catalog_sampling_plan WHERE marketplace_id = $1
        """, self.market_id)
        await self.conn.executemany(
            """
            INSERT INTO catalog_sampling_plan (marketplace_id, code, name, search_phrase, native_id, position)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (marketplace_id, native_id) DO NOTHING
            """,
            [(self.market_id, cat.code, cat.name, cat.phrase, cat.native_id, offset + i)
             for i, cat in enumerate(categories)],
        )

    async def plan(self):
        return await self.conn.fetch("""
            -- Keep the previous plan intact until the storefront confirms new bounds.
            SELECT code, name, search_phrase, native_id, band_quota,
                   sampled AND (price_cuts IS NULL OR cardinality(price_cuts) = $2) AS sampled,
                   CASE WHEN cardinality(price_cuts) = $2 THEN price_cuts END AS price_cuts,
                   CASE WHEN cardinality(price_cuts) = $2 THEN estimated_cards END AS estimated_cards
            FROM catalog_sampling_plan WHERE marketplace_id = $1 ORDER BY position, code
        """, self.market_id, PRICE_BANDS - 1)

    async def band_counts(self, codes: list[str]):
        return await self.conn.fetch("""
            SELECT substr(c.external_id, 9) AS code, s.catalog_band AS band, count(*) AS cards
            FROM categories c
            JOIN products p ON p.category_id = c.id
            JOIN product_snapshots s ON s.product_id = p.id AND s.catalog_band IS NOT NULL
            WHERE c.marketplace_id = $1 AND c.external_id = ANY($2::text[]) AND s.price > 0
            GROUP BY c.external_id, s.catalog_band
        """, self.market_id, ["catalog:" + code for code in codes])

    async def save_sample(self, code: str, cuts: tuple[int, ...] | None, estimate: int | None,
                          minimum_u: int | None = None, maximum_u: int | None = None):
        async with self.conn.transaction():
            await self.conn.execute("""
                UPDATE catalog_sampling_plan SET sampled = true, price_cuts = $3, estimated_cards = $4,
                    min_price_u = $5, max_price_u = $6,
                    band_quota = CASE WHEN band_quota > 0 AND $3::integer[] IS NOT NULL THEN $7::integer ELSE 0 END
                WHERE marketplace_id = $1 AND code = $2
            """, self.market_id, code, cuts, estimate, minimum_u, maximum_u, MIN_PER_BAND)
            if cuts:
                await self.conn.execute("""
                    UPDATE product_snapshots s
                    SET catalog_band = width_bucket(s.price, $3::integer[]::numeric[])
                    FROM products p JOIN categories c ON c.id = p.category_id
                    WHERE p.marketplace_id = $1 AND c.external_id = 'catalog:' || $2
                      AND s.product_id = p.id AND s.catalog_band IS NOT NULL AND s.price > 0
                      AND s.catalog_band <> width_bucket(s.price, $3::integer[]::numeric[])
                """, self.market_id, code, cuts)

    async def register_categories(self, categories: tuple[Category, ...]):
        await self.conn.executemany(
            """
            INSERT INTO categories (marketplace_id, external_id, name) VALUES ($1, $2, $3)
            ON CONFLICT (marketplace_id, external_id) DO NOTHING
            """,
            [(self.market_id, f"catalog:{category.code}", category.name) for category in categories],
        )

    async def activate_plan(self, categories: tuple[Category, ...]):
        codes = [category.code for category in categories]
        await self.conn.execute("""
            UPDATE catalog_sampling_plan
            SET band_quota = CASE WHEN code = ANY($2::text[]) THEN $3::integer / (cardinality(price_cuts) + 1) ELSE 0 END
            WHERE marketplace_id = $1 AND (band_quota > 0 OR code = ANY($2::text[]))
        """, self.market_id, codes, CATEGORY_SIZE)

    async def latest_product_id(self) -> int:
        return await self.conn.fetchval(
            "SELECT COALESCE(max(id), 0) FROM products WHERE marketplace_id = $1", self.market_id
        )

    async def existing(self):
        async with self.conn.transaction():
            async for row in self.conn.cursor(
                """
                SELECT p.external_id, substr(c.external_id, 9) AS category, s.price
                FROM products p
                JOIN categories c ON c.id = p.category_id
                JOIN product_snapshots s ON s.product_id = p.id AND s.catalog_band IS NOT NULL
                WHERE p.marketplace_id = $1 AND starts_with(c.external_id, 'catalog:')
                """,
                self.market_id,
                prefetch=5000,
            ):
                yield row

    async def pages(self, source: str) -> dict[str, int]:
        rows = await self.conn.fetch(
            """
            SELECT scope, next_page FROM catalog_import_progress
            WHERE marketplace_id = $1 AND source = $2
            """,
            self.market_id, source,
        )
        return {row["scope"]: row["next_page"] for row in rows}

    async def save(self, products: list[Product], progress: tuple[str, str, int] | None = None):
        async with self.conn.transaction():
            if products:
                await self.conn.copy_records_to_table(
                    "catalog_batch",
                    records=[
                        (
                            p.external_id, p.category, p.price_band, p.title, p.price, p.brand, p.url,
                            p.description, p.old_price, p.rating, p.reviews_count, p.stock_qty,
                            p.sales_units, p.sales_period_days, p.attributes, p.observed_at, p.source, p.description_checked,
                        )
                        for p in products
                    ],
                )
                await self.conn.execute(SAVE_BATCH, self.market_id)
            if progress:
                await self.conn.execute(
                    """
                    INSERT INTO catalog_import_progress (marketplace_id, source, scope, next_page)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (marketplace_id, source, scope) DO UPDATE
                    SET next_page = EXCLUDED.next_page
                    """,
                    self.market_id, *progress,
                )
