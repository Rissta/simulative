import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import asyncpg
import httpx

import cli
import supervisor
from catalog import source_pause
from catalog.errors import SourceError, StorefrontPause, TemporarySourceError


ARGS = ["collect", "--marketplace", "aliexpress", "--target", "400000", "--without-descriptions", "--json"]


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.out, self.err = io.StringIO(), io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.out))
        self.enterContext(contextlib.redirect_stderr(self.err))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(source_pause, "PAUSE_FILE", Path(folder) / "pause"))

    def test_new_process_after_failure_preserves_arguments_and_live_json(self):
        with tempfile.TemporaryDirectory() as folder:
            worker = Path(folder) / "worker.py"
            worker.write_text("""
import json, os, sys
from pathlib import Path
marker = Path(__file__).with_suffix('.txt')
print(json.dumps(dict(marketplace='aliexpress', argv=sys.argv[1:], pid=os.getpid())))
if not marker.exists():
    marker.touch()
    print(json.dumps(dict(retryAfterSeconds=0, status=503)))
    sys.exit(75)
""", encoding="utf-8")
            with patch.object(supervisor, "WORKER", worker), patch("supervisor.time.sleep") as sleep:
                self.assertEqual(supervisor.supervise(ARGS), 0)
        first, second = map(json.loads, self.out.getvalue().splitlines())
        self.assertNotEqual(first["pid"], second["pid"])
        self.assertEqual(first["argv"], ARGS)
        self.assertEqual(second["argv"], ARGS)
        sleep.assert_called_once_with(60)
        self.assertIn("Повтор 1/12", self.err.getvalue())

    def test_stops_after_limit_and_reports_last_status(self):
        with patch("supervisor.attempt", return_value=(75, 900, 429)) as run, patch("supervisor.time.sleep") as pause:
            self.assertEqual(supervisor.supervise(ARGS), 1)
        self.assertEqual(run.call_count, 13)
        self.assertEqual(pause.call_count, 12)
        self.assertEqual(pause.call_args_list[0], call(900))
        self.assertEqual(pause.call_args_list[-1], call(3600))
        self.assertEqual(json.loads(self.out.getvalue()), {"sourceHttpStatus": 429})

    def test_completed_partial_stopped_and_permanent_errors_do_not_restart(self):
        for code in (0, 1, 2, cli.SOURCE_PAUSED, 130):
            with patch("supervisor.attempt", return_value=(code, 0, None)) as run:
                self.assertEqual(supervisor.supervise(ARGS), code)
                run.assert_called_once()

    def test_interrupt_in_pause_never_launches_another_worker(self):
        with patch("supervisor.attempt", return_value=(75, 0, None)) as run, \
                patch("supervisor.time.sleep", side_effect=KeyboardInterrupt):
            self.assertEqual(supervisor.supervise(ARGS), 130)
            run.assert_called_once()

    def test_native_crash_and_retry_after(self):
        with patch("supervisor.attempt", side_effect=[(0xC0000005, 0, None), (75, 1300, 503), (0, 0, None)]), \
                patch("supervisor.time.sleep") as sleep:
            self.assertEqual(supervisor.supervise(ARGS), 0)
            self.assertEqual(sleep.call_args_list, [call(60), call(1300)])

    def test_failure_types_and_delays(self):
        for exc in (SourceError("schema"), SourceError("forbidden", 403), SourceError("auth", 401),
                    SourceError("missing", 404), RuntimeError("locked"), asyncpg.UniqueViolationError()):
            self.assertIsNone(cli.retry_delay(exc))
        for exc in (TemporarySourceError("Chrome"), asyncpg.ConnectionDoesNotExistError(),
                    ConnectionError(), SourceError("server", 503)):
            self.assertEqual(cli.retry_delay(exc), 0)
        exc = SourceError("network")
        exc.__cause__ = httpx.ReadTimeout("timeout")
        self.assertEqual(cli.retry_delay(exc), 0)
        self.assertEqual(cli.retry_delay(SourceError("slow down", 429, retry_after="1200")), 1200)
        self.assertEqual(cli.retry_delay(SourceError("session", 498)), 900)
        with patch("cli.time.time", return_value=0):
            self.assertEqual(cli.retry_delay(SourceError("server", 503,
                             retry_after="Thu, 01 Jan 1970 01:00:00 GMT")), 3600)

    def test_worker_does_not_schedule_retry_after_access_check(self):
        output = io.StringIO()
        access_check = StorefrontPause("AliExpress ограничил доступ к карточке.")
        with patch("cli.run", side_effect=access_check), \
                patch("cli.logging.basicConfig"), patch("cli.load_dotenv"), \
                patch.object(sys, "stderr", Mock()), patch.object(sys, "stdout", Mock(wraps=output, reconfigure=Mock())):
            code = cli.main(ARGS, supervised=True)
        self.assertEqual(code, 1)
        self.assertEqual(output.getvalue(), "")

    def test_rate_limit_pause_applies_to_new_launches_and_expires(self):
        output = io.StringIO()
        access_check = StorefrontPause("Витрина ограничила запросы.", 429, retry_after="7200")
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(source_pause, "PAUSE_FILE", Path(folder) / "pause"), \
                patch("cli.run", side_effect=[access_check, 0]) as run, \
                patch("cli.logging.basicConfig"), patch("cli.load_dotenv"), \
                patch.object(sys, "stderr", Mock()), patch.object(sys, "stdout", Mock(wraps=output, reconfigure=Mock())), \
                patch("cli.time.time", return_value=1000) as now, patch("cli.time.sleep") as sleep:
            self.assertEqual(cli.main(ARGS, supervised=True), cli.SOURCE_PAUSED)
            sleep.assert_not_called()
            self.assertEqual(source_pause.PAUSE_FILE.read_text(encoding="ascii"), "8200")
            now.return_value = 8000

            def advance(seconds):
                run.assert_awaited_once()
                now.return_value += seconds

            sleep.side_effect = advance
            self.assertEqual(cli.main(ARGS, supervised=True), 0)
            self.assertEqual(sleep.call_args_list, [call(60), call(60), call(60), call(20)])
            self.assertEqual(run.await_count, 2)
            self.assertEqual(source_pause.PAUSE_FILE.read_text(encoding="ascii"), "8200")
        self.assertEqual([json.loads(line) for line in output.getvalue().splitlines()],
                         [{"sourceHttpStatus": 429}, {"sourceHttpStatus": 429}, {"sourceHttpStatus": None}])

    def test_waiting_start_can_be_cancelled_without_opening_storefront(self):
        source_pause.record_pause(1000, None)
        with patch("cli.run") as run, patch("cli.logging.basicConfig"), patch("cli.load_dotenv"), \
                patch.object(sys, "stderr", Mock()), patch.object(sys, "stdout", Mock()), \
                patch("cli.time.time", return_value=1001), patch("cli.time.sleep", side_effect=KeyboardInterrupt):
            self.assertEqual(cli.main(ARGS, supervised=True), 130)
        run.assert_not_called()
        self.assertEqual(source_pause.pending_until(1001), 2800)

    def test_access_rate_limit_without_header_uses_local_pause(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(source_pause, "PAUSE_FILE", Path(folder) / "pause"):
            self.assertEqual(source_pause.record_pause(1000, None), 2800)
            self.assertEqual(source_pause.record_pause(1001, "invalid"), 2801)
            self.assertEqual(source_pause.pending_until(2799), 2801)
            self.assertIsNone(source_pause.pending_until(2801))

    def test_worker_emits_retry_only_for_collect_and_plan(self):
        for command in ("plan", "collect", "probe", "status", "descriptions", "train"):
            output = io.StringIO()
            argv = [command] if command == "train" else [
                command, "--marketplace", "wb" if command == "descriptions" else "aliexpress"
            ]
            with patch("cli.run", side_effect=TemporarySourceError("browser")), \
                    patch("cli.logging.basicConfig"), patch("cli.load_dotenv"), \
                    patch.object(sys, "stderr", Mock()), patch.object(sys, "stdout", Mock(wraps=output)) as stdout:
                stdout.reconfigure = Mock()
                code = cli.main(argv, supervised=True)
            if command in {"collect", "plan"}:
                self.assertEqual(code, 75)
                self.assertEqual(json.loads(output.getvalue())["retryAfterSeconds"], 0)
            else:
                self.assertEqual(code, 1)

    def test_power_guard_releases_on_battery_and_on_exit(self):
        kernel = Mock()
        online = iter((1, 0, 1))

        def power_status(ptr):
            ptr._obj.ac_online = next(online)
            return True

        kernel.GetSystemPowerStatus.side_effect = power_status
        stop = Mock()
        stop.is_set.side_effect = [False, False, False, True]
        with patch("ctypes.windll", create=True) as dll:
            dll.kernel32 = kernel
            supervisor._power_guard(stop)
        self.assertEqual(kernel.SetThreadExecutionState.call_args_list,
                         [call(0x80000001), call(0x80000000)] * 2)
