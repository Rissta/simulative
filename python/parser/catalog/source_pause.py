import math
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from .errors import SourceError


PAUSE_FILE = Path(__file__).resolve().parents[1] / ".aliexpress-pause"
MINIMUM_ACCESS_PAUSE = 30 * 60


def retry_after_seconds(header: str | None, now: float) -> int:
    if header:
        try:
            value = str(header).strip()
            if value.isascii() and value.isdecimal():
                return int(value)
            return max(0, math.ceil(parsedate_to_datetime(value).timestamp() - now))
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return 0


def pending_until(now: float) -> int | None:
    try:
        deadline = int(PAUSE_FILE.read_text(encoding="ascii"))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise SourceError("AliExpress: не удалось прочитать сохранённый срок ограничения запросов.") from exc
    return deadline if deadline > now else None


def record_pause(now: float, header: str | None) -> int:
    retry_at = math.ceil(now) + max(MINIMUM_ACCESS_PAUSE, retry_after_seconds(header, now))
    current = pending_until(now)
    if current is not None and current >= retry_at:
        return current

    # Рабочий процесс может завершиться в любой момент. Читатель должен увидеть только целое значение.
    output = NamedTemporaryFile(mode="w", encoding="ascii", dir=PAUSE_FILE.parent,
                                prefix=PAUSE_FILE.name + ".", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(str(retry_at))
        temporary.replace(PAUSE_FILE)
    finally:
        temporary.unlink(missing_ok=True)
    return retry_at


def pause_message(retry_at: int) -> str:
    try:
        until = datetime.fromtimestamp(retry_at).strftime("%d.%m.%Y %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "AliExpress ограничил запросы на длительный срок. Сбор приостановлен. Прогресс сохранён."
    return f"AliExpress ограничил запросы. Сбор приостановлен до {until}. Прогресс сохранён."
