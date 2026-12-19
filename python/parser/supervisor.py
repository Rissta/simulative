"""Restart the collector as a fresh process, keeping one job in the admin panel."""

import json
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path


TEMPORARY_FAILURE = 75
BACKOFF_MINUTES = (1, 3, 5, 10, 20, 30) + (60,) * 6
WORKER = Path(__file__).with_name("cli.py")


def _power_guard(stop: threading.Event):
    import ctypes

    # Windows tracks the execution state per thread. Keep the screen timeout
    # and user-initiated sleep intact, and release the request on battery.
    class PowerStatus(ctypes.Structure):
        _fields_ = [("ac_online", ctypes.c_ubyte), ("battery_flag", ctypes.c_ubyte),
                    ("percentage", ctypes.c_ubyte), ("power_saver", ctypes.c_ubyte),
                    ("remaining", ctypes.c_uint32), ("full", ctypes.c_uint32)]

    kernel = ctypes.windll.kernel32
    continuous, system_required = 0x80000000, 0x00000001
    state = PowerStatus()
    active = None
    try:
        while not stop.is_set():
            if not kernel.GetSystemPowerStatus(ctypes.byref(state)):
                print("WARNING Не удалось проверить питание. Автосон возможен.", file=sys.stderr, flush=True)
                return
            online = state.ac_online == 1
            if active is None or active != online:
                flags = continuous | system_required if online else continuous
                if not kernel.SetThreadExecutionState(flags):
                    print("WARNING Windows не подтвердила запрос на работу без сна.", file=sys.stderr, flush=True)
                    return
                active = online
                if online:
                    print("INFO Автоматический сон Windows отложен на время задачи.", file=sys.stderr, flush=True)
                else:
                    print("WARNING Для работы без автосна подключите питание от сети.", file=sys.stderr, flush=True)
            stop.wait(30)
    finally:
        if active:
            kernel.SetThreadExecutionState(continuous)


@contextmanager
def prevent_idle_sleep():
    if sys.platform != "win32":
        yield
        return
    stop = threading.Event()
    thread = threading.Thread(target=_power_guard, args=(stop,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def attempt(argv: list[str]) -> tuple[int, int, int | None]:
    # The worker streams reports to stdout and logs to stderr. Forward reports
    # immediately, consuming only the private retry message.
    command = [sys.executable, "-u", "-X", "utf8", str(WORKER), *argv]
    delay, status = 0, None
    with subprocess.Popen(command, stdout=subprocess.PIPE, encoding="utf-8") as child:
        try:
            for line in child.stdout:
                if line.startswith('{"retryAfterSeconds":'):
                    message = json.loads(line)
                    delay, status = message["retryAfterSeconds"], message["status"]
                else:
                    print(line, end="", flush=True)
            return child.wait(), delay, status
        except BaseException:
            if child.poll() is None:
                child.terminate()
            raise


def supervise(argv: list[str]) -> int:
    print(f"INFO Автоперезапуск включён. До {len(BACKOFF_MINUTES)} повторов при временных сбоях.",
          file=sys.stderr, flush=True)
    try:
        for retries in range(len(BACKOFF_MINUTES) + 1):
            code, minimum, status = attempt(argv)
            # Native crashes can terminate Python before it sends a retry message.
            if code in (130, -2, -15, 0xC000013A):
                return 130
            crashed = code < 0 or code >= 0xC0000000
            if not crashed and code != TEMPORARY_FAILURE:
                return code
            if crashed:
                print(f"ERROR Процесс парсера аварийно завершился (код {code}).", file=sys.stderr, flush=True)
            if retries == len(BACKOFF_MINUTES) or minimum > 86400:
                reason = "Лимит перезапусков исчерпан." if retries == len(BACKOFF_MINUTES) else "Пауза сервера больше суток."
                print(f"ERROR {reason} Сохранённые данные останутся в базе.", file=sys.stderr, flush=True)
                if status and "--json" in argv:
                    print(json.dumps({"sourceHttpStatus": status}), flush=True)
                return 1
            delay = max(minimum, BACKOFF_MINUTES[retries] * 60)
            when = datetime.now() + timedelta(seconds=delay)
            print(f"WARNING Повтор {retries + 1}/{len(BACKOFF_MINUTES)} в {when:%d.%m %H:%M:%S}. "
                  "Продолжим с сохранённого места. Кнопка «Остановить» отменяет повтор.",
                  file=sys.stderr, flush=True)
            time.sleep(delay)
            print("INFO Перезапускаем парсер.", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        print(f"ERROR Не удалось запустить парсер. {exc}", file=sys.stderr, flush=True)
        return 1
