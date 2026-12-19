import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

import asyncpg
import httpx
from dotenv import load_dotenv

from catalog.enrichment import MAX_BATCH
from catalog.errors import SourceError, StorefrontPause, TemporarySourceError
from catalog.planning import BY_CODE, CATEGORY_SIZE, DEFAULT_TARGET
from catalog import source_pause
from catalog.sources.aliexpress import MARKETPLACE as ALIEXPRESS
from commands import DB_CONNECTION_ERRORS, log_command_error, report_source_status, run
from supervisor import TEMPORARY_FAILURE


LOG = logging.getLogger(__name__)
SOURCE_PAUSED = 3


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("ожидается целое число") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("число должно быть положительным")
    return number


def arguments(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="Каталог Wildberries и AliExpress и обучение модели.")
    commands = parser.add_subparsers(dest="command")
    plan = commands.add_parser("plan", help="получить категории и рассчитать ценовые диапазоны")
    plan.add_argument("--marketplace", choices=("wb", ALIEXPRESS), default="wb")
    feeds = commands.add_parser("import", help="загрузить CSV или JSONL")
    pages = commands.add_parser("import-page", help="загрузить сохранённые JSON-ответы AliExpress")
    status = commands.add_parser("status", help="показать заполнение квот в PostgreSQL")
    collect = commands.add_parser("collect", help="загрузить товары из источника")
    probe = commands.add_parser("probe", help="проверить источник без записи в базу")
    commands.add_parser("train", help="обучить модель на текущем каталоге")
    descriptions = commands.add_parser("descriptions", help="добавить описания к собранным карточкам")
    descriptions.add_argument("--marketplace", choices=("wb", ALIEXPRESS), default="wb")
    descriptions.add_argument("--limit", type=positive_int, default=500,
                                   help=f"максимум карточек за запуск, до {MAX_BATCH} (по умолчанию 500)")
    descriptions.add_argument("--json", action="store_true", help="вывести статус витрины в JSON для интерфейса")
    feeds.add_argument("files", nargs="+", type=Path)
    pages.add_argument("files", nargs="+", type=Path)
    pages.add_argument("--marketplace", choices=(ALIEXPRESS,), required=True)
    collect.add_argument("--rescan", action="store_true", help="повторить сбор с первых страниц сохранённого плана")
    collect.add_argument("--max-pages", type=positive_int, help="ограничить число страниц на ценовой диапазон")
    collect.add_argument("--without-descriptions", action="store_true", help="собрать товары только из поисковой выдачи")
    probe.add_argument("--file", type=Path, help="проверить сохранённый JSON AliExpress")
    for command in (feeds, status, collect, probe):
        command.add_argument("--marketplace", choices=("wb", ALIEXPRESS), required=True)
    for command in (plan, feeds, pages, status, collect, probe):
        command.add_argument("--target", type=positive_int, default=DEFAULT_TARGET)
    for command in (plan, pages, status, collect):
        command.add_argument("--json", action="store_true", help="вывести итог по квотам в JSON")
    probe.add_argument("--json", action="store_true", help="вывести код ошибки витрины в JSON для интерфейса")
    probe.add_argument("--category", choices=BY_CODE, help="контрольная категория поиска AliExpress")
    for command in (plan, collect, pages):
        command.add_argument("--category", help="ограничить операцию кодом или названием категории витрины")
    for command in (collect, probe):
        command.add_argument(
            "--source",
            choices=("wb-search",),
            help="источник Wildberries. Для остальных площадок используется своя витрина",
        )
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
    if (args.command in {"plan", "collect", "status", "import", "import-page"}
            and args.target < CATEGORY_SIZE and not getattr(args, "category", None)):
        parser.error(f"На категорию нужно {CATEGORY_SIZE} карточек. Для пробного запуска укажите --category.")
    if args.command == "descriptions":
        if args.marketplace != "wb":
            parser.error("Загрузка описаний доступна для Wildberries")
        if args.limit > MAX_BATCH:
            parser.error(f"--limit должен быть не больше {MAX_BATCH}")
    if args.command in {"collect", "probe"}:
        if args.marketplace == "wb":
            if args.command == "probe" and (args.category or args.file):
                parser.error("--category и --file при проверке доступны для AliExpress")
            args.source = args.source or "wb-search"
        elif args.source:
            parser.error("--source доступен для Wildberries")
    return args


def retry_delay(exc: Exception) -> int | None:
    """Return a minimum wait in seconds, or None for a permanent error."""
    if isinstance(exc, StorefrontPause):
        # Проверка доступа требует остановки всей задачи, включая автоповторы.
        return None
    if isinstance(exc, DB_CONNECTION_ERRORS + (TemporarySourceError, TimeoutError)):
        return 0
    status = None
    header = None
    if isinstance(exc, SourceError):
        status, header = exc.http_status, exc.retry_after
    if isinstance(exc.__cause__, httpx.HTTPStatusError):
        response = exc.__cause__.response
        status, header = response.status_code, response.headers.get("Retry-After")
    if status is None and isinstance(exc.__cause__, httpx.TransportError):
        return 0
    if status not in {408, 429, 498, 500, 502, 503, 504}:
        return None
    minimum = 900 if status in {429, 498} else 0
    return max(minimum, source_pause.retry_after_seconds(header, time.time()))


def wait_for_ali_start(args, retry_at: int) -> None:
    """Откладывает запрошенный старт до сохранённого срока без обращения к витрине."""
    report_source_status(args, 429)
    LOG.info("%s Запуск начнётся автоматически. Кнопка «Остановить» отменяет ожидание.",
             source_pause.pause_message(retry_at))
    while True:
        now = time.time()
        saved_deadline = source_pause.pending_until(now)
        if saved_deadline is not None and saved_deadline > retry_at:
            retry_at = saved_deadline
            LOG.info("%s", source_pause.pause_message(retry_at))
        if now >= retry_at:
            break
        # Проверяем локальный срок, если другой запуск успел продлить паузу.
        time.sleep(min(60, retry_at - now))
    report_source_status(args, None)
    LOG.info("AliExpress | Ожидание закончилось. Запускаем задачу.")


def main(argv: list[str] | None = None, *, supervised: bool = False) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    args = arguments(argv)
    if args.command is None:
        return 0
    load_dotenv(Path(__file__).with_name(".env"), encoding="utf-8-sig")
    online_aliexpress = getattr(args, "marketplace", None) == ALIEXPRESS and (
        args.command in {"plan", "collect"} or (args.command == "probe" and args.file is None)
    )
    try:
        if online_aliexpress and (retry_at := source_pause.pending_until(time.time())):
            if supervised and args.command in {"plan", "collect"}:
                wait_for_ali_start(args, retry_at)
            else:
                LOG.warning("%s", source_pause.pause_message(retry_at))
                report_source_status(args, 429)
                return SOURCE_PAUSED
        return asyncio.run(run(args))
    except StorefrontPause as exc:
        if not online_aliexpress or exc.http_status != 429:
            log_command_error(args, exc)
            return 1
        LOG.warning("%s", exc)
        report_source_status(args, 429)
        try:
            retry_at = source_pause.record_pause(time.time(), exc.retry_after)
            LOG.info("%s", source_pause.pause_message(retry_at))
        except (OSError, SourceError):
            LOG.warning("AliExpress: не удалось сохранить срок паузы для следующих запусков.")
        return SOURCE_PAUSED
    except (RuntimeError, asyncpg.PostgresError, OSError, ImportError) as exc:
        if supervised and args.command in {"plan", "collect"} and (delay := retry_delay(exc)) is not None:
            LOG.error("%s", exc)
            print(json.dumps({"retryAfterSeconds": delay, "status": getattr(exc, "http_status", None)}), flush=True)
            return TEMPORARY_FAILURE
        log_command_error(args, exc)
        return 1
    except KeyboardInterrupt:
        LOG.info("Остановлено. Завершённые пакеты сохранены.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main(supervised=True))
