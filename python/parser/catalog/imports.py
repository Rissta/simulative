import csv
import gzip
import json
import logging
from pathlib import Path

from .errors import SourceError
from .planning import category_key
from .products import as_count, normalize
from .selection import Selection
from .sources.aliexpress import read_page
from .store import CatalogStore


LOG = logging.getLogger(__name__)
FILE_BATCH_SIZE = 2000
REQUIRED_FIELDS = {"external_id", "title", "category", "price"}


def file_rows(path: Path):
    compressed = path.suffix.casefold() == ".gz"
    extension = (Path(path.stem).suffix if compressed else path.suffix).casefold()
    if extension not in {".csv", ".jsonl"}:
        raise SourceError(f"{path.name}: поддерживаются CSV, JSONL и их gzip-архивы.")
    open_file = gzip.open if compressed else open
    with open_file(path, "rt", encoding="utf-8-sig", newline="") as stream:
        if extension == ".csv":
            first_line = stream.readline()
            stream.seek(0)
            delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
            csv.field_size_limit(2_000_000)
            rows = csv.DictReader(stream, delimiter=delimiter)
            if not REQUIRED_FIELDS.issubset(rows.fieldnames or ()):
                raise SourceError(f"{path.name}: нужны поля external_id, title, category, price.")
            yield from rows
        else:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError as exc:
                    raise SourceError(f"{path.name}:{line_number}: некорректный JSON.") from exc
                if not isinstance(row, dict):
                    raise SourceError(f"{path.name}:{line_number}: ожидается объект JSON.")
                yield row


async def import_files(store: CatalogStore, selection: Selection, paths: list[Path]):
    for path in paths:
        LOG.info("Чтение %s", path.name)
        for row in file_rows(path):
            market = row.get("marketplace")
            correct_market = (
                market in (None, "", store.marketplace)
                or (market == "wildberries" and store.marketplace == "wb")
            )
            label = str(row.get("category") or "")
            category = selection.by_code.get(label) or selection.by_name.get(category_key(label))
            selection.accept(normalize(row, "file", category) if correct_market and category else None)
            if len(selection.pending) >= FILE_BATCH_SIZE or not selection.missing:
                previous = selection.added
                await selection.commit(store)
                selection.report_progress(previous)
            if not selection.missing:
                return
        await selection.commit(store)


async def import_storefront_pages(
    store: CatalogStore, selection: Selection, paths: list[Path],
):
    for path in paths:
        page = read_page(path)
        for row in page.rows:
            category = selection.by_native_id.get(as_count(row["attributes"].get("storefront_category_id")))
            selection.accept(normalize(row, "aliexpress_storefront", category) if category else None)
        previous = selection.added
        await selection.commit(store)
        LOG.info("%s | карточек в ответе %s, записано %s", path.name, len(page.rows), selection.added - previous)
        if not selection.missing:
            break
