import asyncio
import csv
import json
import logging
import os
from uuid import uuid4

import asyncpg
import httpx

from catalog.collect import collect_catalog, plan_scope, prepare_plan, report_plan, sampled_categories
from catalog.enrichment import enrich_descriptions, enrich_pending
from catalog.errors import SourceError
from catalog.imports import import_files, import_storefront_pages
from catalog.planning import BY_CODE
from catalog.products import MARKETPLACES
from catalog.selection import Selection
from catalog.sources.aliexpress import MARKETPLACE as ALIEXPRESS
from catalog.sources.aliexpress import Storefront, probe_storefront, probe_storefront_file
from catalog.sources.wildberries.details import WildberriesDetails
from catalog.sources.wildberries import Wildberries, probe_source
from catalog.store import CatalogStore
from db import connect_db


LOG = logging.getLogger(__name__)
DB_CONNECTION_ERRORS = (
    asyncpg.PostgresConnectionError, asyncpg.CannotConnectNowError, asyncpg.IdleSessionTimeoutError,
    asyncpg.IdleInTransactionSessionTimeoutError, asyncpg.AdminShutdownError, asyncpg.CrashShutdownError,
    ConnectionError,
)


def report_source_status(args, status: int | None):
    if getattr(args, "json", False) and getattr(args, "marketplace", None) == ALIEXPRESS:
        print(json.dumps({"sourceHttpStatus": status}), flush=True)


def log_command_error(args, exc: Exception):
    LOG.error("%s", exc)
    if isinstance(exc, SourceError) and exc.http_status is not None:
        report_source_status(args, exc.http_status)


async def run_db(args, api: Wildberries | Storefront | None) -> int:
    # A lost session also loses its advisory lock and temporary table. Reopen
    # the store and reload committed rows and page numbers, even after a lost COMMIT reply.
    delays = (2, 5, 15) if args.command in {"plan", "collect"} else ()
    run_id = uuid4().hex
    for attempt in range(len(delays) + 1):
        try:
            return await run_db_once(args, api, run_id)
        except DB_CONNECTION_ERRORS as exc:
            if attempt == len(delays):
                raise
            delay = delays[attempt]
            LOG.warning("PostgreSQL · %s. Повторное подключение %s/%s через %s с. Продолжим с сохранённого места.",
                        type(exc).__name__, attempt + 1, len(delays), delay)
            await asyncio.sleep(delay)


async def run_db_once(args, api: Wildberries | Storefront | None, run_id: str) -> int:
    try:
        conn = await connect_db()
    except OSError as exc:
        raise ConnectionError(f"PostgreSQL недоступен ({type(exc).__name__}).") from exc
    try:
        json_report = getattr(args, "json", False)
        progress_marketplace = args.marketplace if json_report and args.command == "collect" else None
        store = await CatalogStore.open(conn, args.marketplace, write=args.command != "status", run_id=run_id)
        requested = getattr(args, "category", None)
        if args.command == "status":
            await report_plan(store, plan_scope(await store.plan(), requested), args.target, json_report)
            return 0
        automatic_wb_collection = (
            args.command == "collect" and args.marketplace == "wb" and not requested and not args.rescan
        )
        if args.command in {"plan", "collect"}:
            categories = await prepare_plan(store, api, requested, args.target, progress=json_report,
                                            skip_exhausted=automatic_wb_collection)
        else:
            categories = sampled_categories(plan_scope(await store.plan(), requested))
        selection = Selection(args.target, categories, progress_marketplace)
        if not selection.categories:
            raise SourceError("Нет категорий с подходящими ценовыми диапазонами. Подготовьте план.")
        async with conn.transaction():
            await store.register_categories(selection.categories)
            if not requested:
                await store.activate_plan(selection.categories)
        LOG.info("Категорий в плане: %s. Цель: %s карточек при лимите %s.",
                 len(selection.categories), selection.target, selection.limit)
        report = selection.report_json if json_report else selection.report
        async for row in store.existing():
            selection.load(row)
        if args.command == "plan":
            report(args.marketplace)
            return 0
        if json_report:
            report(args.marketplace)
        outcome = 0
        deferred = args.command == "collect" and args.marketplace == "wb" and not args.without_descriptions
        market_name = MARKETPLACES[args.marketplace]
        last_saved_product_id = await store.latest_product_id() if deferred and selection.missing else None
        if selection.missing:
            try:
                if args.command == "import":
                    await import_files(store, selection, args.files)
                elif args.command == "import-page":
                    await import_storefront_pages(store, selection, args.files)
                else:
                    if deferred:
                        LOG.info("%s | Этап 1/2. Сохраняем товары из выдачи. Описания загрузим после каталога.",
                                 market_name)
                    with selection.live_reports():
                        await collect_catalog(store, selection, api, args.rescan, args.max_pages,
                                              skip_empty_exhausted=automatic_wb_collection)
            except (SourceError, OSError, csv.Error, UnicodeError) as exc:
                if conn.is_closed():
                    raise ConnectionError("Соединение с PostgreSQL закрыто.") from exc
                if args.command == "collect":
                    selection.discard_pending()
                    report(args.marketplace)
                    raise
                await selection.commit(store)
                log_command_error(args, exc)
                outcome = 1
        report(args.marketplace)
        if deferred and selection.added:
            LOG.info("%s | Этап 2/2. В квотах %s товаров. Догружаем описания для новых карточек (%s).",
                     market_name, selection.target - selection.missing, selection.added)
            try:
                await enrich_pending(store, WildberriesDetails(api.client), selection.target, selection,
                                     after_product_id=last_saved_product_id)
            except SourceError as exc:
                LOG.error("Wildberries | Каталог сохранён. Дозагрузка описаний остановлена. %s", exc)
                return 1
        elif deferred:
            LOG.info("%s | Новых карточек нет. Автоматическую загрузку описаний пропускаем.", market_name)
        return outcome or (2 if selection.missing else 0)
    except asyncpg.InterfaceError as exc:
        if conn.is_closed():
            raise ConnectionError("Соединение с PostgreSQL закрыто.") from exc
        raise
    finally:
        await conn.close()


async def run(args) -> int:
    if args.command == "train":
        from training.jobs import train_current_model

        conn = await connect_db()
        try:
            await train_current_model(conn)
            return 0
        finally:
            await conn.close()
    if args.command == "descriptions":
        conn = await connect_db()
        try:
            async with httpx.AsyncClient(headers={"Accept": "application/json"}, timeout=15) as client:
                await enrich_descriptions(conn, WildberriesDetails(client), args.marketplace, args.limit)
            return 0
        finally:
            await conn.close()
    if args.command in {"import", "import-page", "status"}:
        return await run_db(args, None)
    if args.marketplace == ALIEXPRESS:
        category = BY_CODE.get(args.category)
        storefront = Storefront()
        try:
            if args.command == "probe":
                if args.file:
                    return probe_storefront_file(args.file, category)
                return await probe_storefront(storefront, category or BY_CODE["headphones"])
            return await run_db(args, storefront)
        finally:
            await storefront.close()
    # A single results page can reference dozens of different WB basket hosts.
    async with httpx.AsyncClient(headers={"Accept": "application/json"}, timeout=25,
                                limits=httpx.Limits(max_keepalive_connections=64)) as client:
        api = Wildberries(client, os.getenv("WB_DEST", "-1275551"))
        if args.command == "probe":
            return await probe_source(api)
        return await run_db(args, api)
