import asyncio
import json
import logging

import asyncpg

from catalog.products import MARKETPLACES

from .dataset import DESCRIPTION_LIMIT
from .model import fit


LOG = logging.getLogger(__name__)


async def load_training_rows(conn: asyncpg.Connection):
    return await conn.fetch("""
        SELECT marketplace, category_code, category, title, brand, price, reviews_count,
               CASE WHEN marketplace = 'wb' THEN left(description, $1) END AS description, sales_label
        FROM catalog_training
        WHERE marketplace IN ('wb', 'aliexpress') AND price > 0
        ORDER BY marketplace, external_id
    """, DESCRIPTION_LIMIT, timeout=120)


async def train_current_model(conn: asyncpg.Connection):
    if not await conn.fetchval("SELECT pg_try_advisory_lock(413871, 0)"):
        raise RuntimeError("Обучение модели уже запущено.")
    rows = await load_training_rows(conn)
    if not rows:
        raise RuntimeError("Для обучения заполните все диапазоны хотя бы одной категории (3 000 товаров).")
    model = await asyncio.to_thread(fit, rows)
    await conn.execute("""
        INSERT INTO forecast_model (artifact, price_model, demand_model) VALUES ($1::jsonb, $2, $3)
        ON CONFLICT (singleton) DO UPDATE SET artifact = EXCLUDED.artifact,
            price_model = EXCLUDED.price_model, demand_model = EXCLUDED.demand_model, trained_at = now()
    """, json.dumps(model.metadata, ensure_ascii=False, allow_nan=False), model.price, model.demand)
    for metric in model.metadata["metrics"]:
        LOG.info(
            "%s | MAE цены %.2f ₽ | MAE индекса %s",
            MARKETPLACES[metric["marketplace"]], metric["priceMae"],
            metric["demandMae"] if metric["demandMae"] is not None else "—",
        )
    LOG.info("Текущая модель сохранена в PostgreSQL.")
