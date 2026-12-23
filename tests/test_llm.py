import json
import os
import socket
import threading
import time
import traceback
import unittest
import urllib.error
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from base import OfflineTestCase, store
from llm_fakes import KEY, OFF_PEAK, USAGE, Clock, client, prices, reply, utc

import llm

SECOND = timedelta(seconds=1)


def ask(c, model=None, thinking=False, max_tokens=2000):
    return c.chat("relevance", model or c.fast, "system text", "user text", thinking, max_tokens)


def sequence(*answers):
    answers = list(answers)

    def answer(request):
        item = answers.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item
    return answer


class ScheduleTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.s = llm.Schedule(prices())

    def test_start_and_end_of_both_peaks(self):
        for start, end in (("01:00:00", "04:00:00"), ("06:00:00", "10:00:00")):
            a, b = utc("2026-12-23", start), utc("2026-12-23", end)
            self.assertEqual([self.s.is_peak(t) for t in (a - SECOND, a, b - SECOND, b)],
                             [False, True, True, False])
            self.assertEqual(self.s.next_allowed(a), b)
            self.assertEqual(self.s.next_allowed(b - SECOND), b)
            self.assertFalse(self.s.blocked(b))

    def test_ten_minutes_before(self):
        for start, end in (("00:50:00", "04:00:00"), ("05:50:00", "10:00:00")):
            edge = utc("2026-12-23", start)
            self.assertFalse(self.s.blocked(edge - SECOND))
            self.assertFalse(self.s.blocked(edge))  # exactly 10 minutes left
            self.assertTrue(self.s.blocked(edge + SECOND))
            self.assertEqual(self.s.next_allowed(edge + SECOND), utc("2026-12-23", end))

    def test_friday_to_saturday(self):
        self.assertTrue(self.s.is_peak(utc("2026-12-25", "09:59:59")))  # Friday
        self.assertFalse(self.s.blocked(utc("2026-12-25", "10:00:00")))
        for clock in ("00:55:00", "01:00:00", "07:00:00"):
            self.assertFalse(self.s.blocked(utc("2026-12-26", clock)))  # Saturday

    def test_sunday_to_monday(self):
        self.assertFalse(self.s.blocked(utc("2026-12-27", "02:00:00")))  # Sunday
        self.assertFalse(self.s.blocked(utc("2026-12-27", "23:59:59")))
        self.assertFalse(self.s.blocked(utc("2026-12-28", "00:49:59")))  # Monday
        self.assertTrue(self.s.blocked(utc("2026-12-28", "00:50:01")))
        self.assertTrue(self.s.is_peak(utc("2026-12-28", "01:00:00")))

    def test_toronto_0630_winter_and_summer(self):
        # 06:30 in Toronto is 11:30 UTC in winter (EST) and 10:30 UTC in summer (EDT).
        for moment in (utc("2027-01-13", "11:30:00"), utc("2027-07-14", "10:30:00")):
            self.assertFalse(self.s.is_peak(moment))
            self.assertEqual(self.s.next_allowed(moment), moment)

    def test_other_time_zone_input_is_read_as_utc(self):
        from datetime import datetime, timezone
        toronto = datetime(2026, 12, 22, 20, 30, tzinfo=timezone(timedelta(hours=-5)))  # Wed 01:30 UTC
        self.assertTrue(self.s.is_peak(toronto))


class PeakCallTest(OfflineTestCase):
    def test_blocked_makes_no_request(self):
        c = client(lambda r: reply("{}"), Clock(utc("2026-12-23", "02:00:00")))
        with self.assertRaises(llm.StopRun) as stop:
            ask(c)
        self.assertEqual(stop.exception.reason, "peak")
        self.assertEqual(c.transport.requests, [])

    def test_checked_again_before_each_retry(self):
        c = client(lambda r: (429, b""), Clock(utc("2026-12-23", "00:49:59")))
        with self.assertRaises(llm.StopRun) as stop:
            ask(c)
        self.assertEqual(stop.exception.reason, "peak")
        self.assertEqual(len(c.transport.requests), 1)

    def test_ignore_peak_only_when_asked_and_billed_as_peak(self):
        c = client(lambda r: reply("{}"), Clock(utc("2026-12-23", "02:00:00")), ignore_peak=True)
        ask(c)
        row = store.load_json(llm.usage_path(), None)["records"][0]
        self.assertEqual(row["period"], "peak")
        self.assertAlmostEqual(row["cost"], (100 * 0.006 + 1000 * 0.3 + 200 * 1.2) / 1e6)


class RequestTest(OfflineTestCase):
    def test_request_shape(self):
        c = client(lambda r: reply('{"a":1}'))
        self.assertEqual(ask(c, thinking=True, max_tokens=16000), '{"a":1}')
        r = c.transport.requests[0]
        self.assertEqual(r["_url"], "https://model.invalid/v1/chat/completions")
        self.assertEqual(r["response_format"], {"type": "json_object"})
        self.assertEqual(r["thinking"], {"type": "enabled"})
        self.assertEqual((r["max_tokens"], r["_timeout"]), (16000, 300))

    def test_429_then_success(self):
        clock = Clock()
        c = client(sequence((429, b""), reply("{}")), clock)
        self.assertEqual(ask(c), "{}")
        self.assertEqual(clock.slept, [2])

    def test_errors_that_cost_nothing_retry_three_times(self):
        for failure in ((503, b"oops"), ConnectionRefusedError(), socket.gaierror(),
                        urllib.error.URLError(socket.gaierror())):
            clock = Clock()
            c = client(sequence(failure, failure, failure, failure), clock)
            with self.assertRaises(llm.LLMError) as error:
                ask(c)
            self.assertTrue(error.exception.transient)
            self.assertEqual((len(c.transport.requests), clock.slept), (4, [2, 4, 8]))
            self.assertEqual(c.total_cost(), 0)

    def test_errors_that_may_have_cost_money_retry_once(self):
        for failure in (TimeoutError(), ConnectionResetError(), urllib.error.URLError(TimeoutError())):
            clock = Clock()
            c = client(sequence(failure, failure), clock)
            with self.assertRaises(llm.LLMError) as error:
                ask(c)
            self.assertTrue(error.exception.transient)
            self.assertEqual((len(c.transport.requests), clock.slept), (2, [2]))

    def test_many_failures_in_a_row_stop_the_run(self):
        c = client(lambda r: (500, b""))
        for _ in range(llm.MAX_FAILED_IN_A_ROW - 1):
            self.assertRaises(llm.LLMError, ask, c)
        with self.assertRaises(llm.StopRun) as stop:
            ask(c)
        self.assertEqual(stop.exception.reason, "unavailable")

    def test_fatal_statuses(self):
        for status, reason in ((401, "auth"), (403, "auth"), (402, "balance"), (404, "config")):
            c = client(lambda r: (status, b""))
            with self.assertRaises(llm.StopRun) as stop:
                ask(c)
            self.assertEqual((stop.exception.reason, len(c.transport.requests)), (reason, 1))
            self.assertRaises(llm.StopRun, ask, c)  # and no further request
            self.assertEqual(len(c.transport.requests), 1)

    def test_rejected_request_is_the_papers_error(self):
        for status in (400, 422):
            c = client(lambda r: (status, b""))
            with self.assertRaises(llm.LLMError) as error:
                ask(c)
            self.assertFalse(error.exception.transient)
            self.assertEqual(len(c.transport.requests), 1)

    def test_blank_content_is_returned_for_validation(self):
        self.assertEqual(ask(client(lambda r: reply("    \n  "))), "    \n  ")

    def test_missing_settings(self):
        c = client(lambda r: reply("{}"), settings={"LLM_API_KEY": ""})
        with self.assertRaises(llm.StopRun) as stop:
            ask(c)
        self.assertEqual(stop.exception.reason, "auth")


class UsageTest(OfflineTestCase):
    def rows(self):
        return store.load_json(llm.usage_path(), None)["records"]

    def test_cost_is_aggregated(self):
        lines = []
        c = client(lambda r: reply("{}"), lines=lines)
        ask(c)
        ask(c)
        ask(c, model=c.strong)
        flash, strong = self.rows()
        self.assertEqual((flash["calls"], flash["cache_hit_tokens"], flash["cache_miss_tokens"],
                          flash["completion_tokens"]), (2, 200, 2000, 400))
        self.assertAlmostEqual(flash["cost"], 2 * (100 * 0.003 + 1000 * 0.15 + 200 * 0.6) / 1e6)
        self.assertAlmostEqual(strong["cost"], (100 * 0.022 + 1000 * 0.66 + 200 * 1.98) / 1e6)
        self.assertEqual((flash["date"], flash["period"], flash["phase"], flash["purpose"]),
                         ("2026-12-23", "off_peak", "build", "relevance"))
        self.assertEqual(flash["first_call"], "2026-12-23T12:00:00Z")
        self.assertEqual(len(lines), 1)  # monthly reminder, once
        lines2 = []
        ask(client(lambda r: reply("{}"), lines=lines2))
        self.assertEqual(lines2, [])  # this month already has records

    def test_no_cache_fields_means_all_miss(self):
        ask(client(lambda r: reply("{}", {"prompt_tokens": 1000, "completion_tokens": 10})))
        self.assertEqual(self.rows()[0]["cache_miss_tokens"], 1000)

    def test_failed_request_with_usage_is_billed(self):
        c = client(sequence((500, json.dumps({"usage": USAGE}).encode()), reply("{}")))
        ask(c)
        self.assertEqual(self.rows()[0]["calls"], 2)

    def test_request_with_unknown_outcome_is_booked_at_its_largest_cost(self):
        for failure in (TimeoutError(), ConnectionResetError(), reply("{}", usage=None), reply("{}", usage={})):
            llm.usage_path().unlink(missing_ok=True)
            c = client(sequence(failure, reply("{}")))
            ask(c, model=c.strong, max_tokens=16000)
            row, = self.rows()
            confirmed = (100 * 0.022 + 1000 * 0.66 + 200 * 1.98) / 1e6
            self.assertEqual(row["unconfirmed_calls"], 1)
            self.assertGreaterEqual(row["unconfirmed_cost"], 16000 * 1.98 / 1e6)
            paid = 0 if isinstance(failure, tuple) else confirmed
            self.assertAlmostEqual(row["cost"], paid + row["unconfirmed_cost"])

    def test_unconfirmed_cost_counts_toward_the_cap(self):
        c = client(lambda r: (_ for _ in ()).throw(TimeoutError()), prices=prices(build_cap=0.05))
        with self.assertRaises(llm.StopRun) as stop:
            ask(c, model=c.strong, max_tokens=16000)
        self.assertEqual((stop.exception.reason, len(c.transport.requests)), ("budget", 1))

    def test_lost_ledger_stops_calls_when_papers_were_already_processed(self):
        store.save_papers({"10.1/a": {"doi": "10.1/a", "relevance": {"relevant": True}}})
        c = client(lambda r: reply("{}"))
        with self.assertRaises(llm.StopRun) as stop:
            ask(c)
        self.assertEqual((stop.exception.reason, c.transport.requests), ("config", []))
        store.save_papers({"10.1/a": {"doi": "10.1/a"}})  # nothing processed yet: a first run
        ask(client(lambda r: reply("{}")))

    def seed(self, cost, phase, date="2026-12-01"):
        store.save_json(llm.usage_path(), {"records": [{"date": date, "phase": phase, "cost": cost}]})

    def test_monthly_cap(self):
        self.seed(29.9999, "run")
        c = client(lambda r: reply("{}"), prices=prices(phase="run"))
        with self.assertRaises(llm.StopRun) as stop:
            ask(c, model=c.strong, max_tokens=16000)
        self.assertEqual(stop.exception.reason, "budget")
        self.assertEqual(c.transport.requests, [])

    def test_last_month_does_not_count_toward_monthly_cap(self):
        self.seed(29.9999, "run", "2026-11-30")
        ask(client(lambda r: reply("{}"), prices=prices(phase="run")))

    def test_build_cap_covers_all_months_and_only_the_build_phase(self):
        self.seed(9.9999, "build", "2026-11-30")
        c = client(lambda r: reply("{}"))
        with self.assertRaises(llm.StopRun) as stop:
            ask(c, model=c.strong, max_tokens=16000)
        self.assertEqual((stop.exception.reason, c.transport.requests), ("budget", []))
        ask(client(lambda r: reply("{}"), prices=prices(phase="run")))

    def test_requests_in_flight_count_toward_the_cap(self):
        release, entered = threading.Event(), threading.Event()

        def answer(request):
            entered.set()
            release.wait(5)
            return reply("{}")
        # Room for one request of about 16000 output tokens on the strong model, not two.
        c = client(answer, prices=prices(build_cap=0.05))
        first = threading.Thread(target=ask, args=(c,), kwargs={"model": c.strong, "max_tokens": 16000})
        first.start()
        entered.wait(5)
        with self.assertRaises(llm.StopRun) as stop:
            ask(c, model=c.strong, max_tokens=16000)
        release.set()
        first.join(5)
        self.assertEqual((stop.exception.reason, len(c.transport.requests)), ("budget", 1))


class SecretTest(OfflineTestCase):
    def test_key_never_appears_in_errors_or_logs(self):
        body = json.dumps({"error": {"message": f"bad key {KEY}"}}).encode()
        cases = [lambda r, s=s: (s, body) for s in (400, 401, 402, 404, 500)]

        def boom(request):
            raise ValueError(f"Invalid header value {request['_auth']}")

        def reset(request):
            raise OSError(request["_auth"])
        for answer in cases + [boom, reset]:
            lines = []
            c = client(answer, lines=lines)
            try:
                ask(c)
            except (llm.StopRun, llm.LLMError):
                text = traceback.format_exc() + str(c.stopped) + "".join(lines)
                self.assertNotIn(KEY, text)
            else:
                self.fail("expected an error")

    def test_settings_come_from_environment_then_env_file_only_llm_names(self):
        env = self.tmp / ".env"
        env.write_text("# c\nLLM_API_KEY='from-file'\nLLM_MODEL_FAST=a\nTRIGGER_TOKEN=no\n", "utf-8")
        with mock.patch.object(llm, "ENV_FILE", env), \
                mock.patch.dict(os.environ, {"LLM_MODEL_FAST": "b"}, clear=True):
            settings = llm.load_settings()
        self.assertEqual((settings["LLM_API_KEY"], settings["LLM_MODEL_FAST"]), ("from-file", "b"))
        self.assertNotIn("TRIGGER_TOKEN", settings)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.end_headers()
            return
        if self.path == "/slow-headers":
            try:
                self.wfile.write(b"HTTP/1.0 200 OK\r\n")
                for i in range(20):
                    self.wfile.write(b"X-Wait: 1\r\n")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
            return
        self.send_response({"/429": 429, "/slow-error": 500}.get(self.path, 200))
        self.end_headers()
        try:
            if self.path in ("/slow", "/slow-error"):  # keep-alive blank lines, never finishing in time
                for _ in range(20):
                    self.wfile.write(b"\n")
                    self.wfile.flush()
                    time.sleep(0.1)
            if self.path == "/stall":  # part of an answer, then silence
                self.wfile.write(b'{"ok"')
                self.wfile.flush()
                time.sleep(2)
            self.wfile.write(b'{"ok": 1}')
        except OSError:
            pass

    def log_message(self, *args):
        pass


class TransportTest(unittest.TestCase):
    """The real transport against a server on this machine."""

    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        patcher = mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, path, timeout=5):
        return llm.http_transport(self.base + path, {"Content-Type": "application/json"}, b"{}", timeout)

    def test_success_and_error_status(self):
        self.assertEqual(self.post("/ok"), (200, b'{"ok": 1}'))
        self.assertEqual(self.post("/429"), (429, b'{"ok": 1}'))

    def test_redirect_is_not_followed(self):
        self.assertEqual(self.post("/redirect")[0], 302)

    def test_total_timeout_despite_keep_alive(self):
        start = time.monotonic()
        self.assertRaises(TimeoutError, self.post, "/slow", 0.4)
        self.assertLess(time.monotonic() - start, 1.5)

    def test_total_timeout_when_the_answer_stalls(self):
        start = time.monotonic()
        with mock.patch.object(llm, "READ_TIMEOUT", 0.3):
            self.assertRaises((TimeoutError, socket.timeout), self.post, "/stall", 0.6)
        self.assertLess(time.monotonic() - start, 1.5)

    def test_longest_request_ends_before_the_peak(self):
        margin = store.load_json(llm.PRICES, None)["stop_minutes_before_peak"] * 60
        self.assertLess(llm.TIMEOUT, margin)

    def test_total_timeout_when_headers_or_an_error_text_trickle_in(self):
        for path in ("/slow-headers", "/slow-error"):
            start = time.monotonic()
            self.assertRaises((TimeoutError, socket.timeout), self.post, path, 0.4)
            self.assertLess(time.monotonic() - start, 0.8)


if __name__ == "__main__":
    unittest.main()
