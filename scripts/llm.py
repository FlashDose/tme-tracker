"""Every model call goes through this file: off-peak control, retries, cost and caps.

Settings come from LLM_BASE_URL, LLM_API_KEY, LLM_MODEL_FAST and LLM_MODEL_STRONG
(environment first, then .env). The key is never put into a log or an exception:
errors carry only the status code or the exception type, never a response body.
"""
import http.client
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import store

PRICES = store.ROOT / "config" / "prices.json"
ENV_FILE = store.ROOT / ".env"
ENV_NAMES = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL_FAST", "LLM_MODEL_STRONG")
TIMEOUT = 300  # seconds for a whole request, checked after every read
READ_TIMEOUT = 120  # seconds for one wait; so no request outlasts the margin before a peak
RETRIES = 3
RETRIES_BILLED = 1  # after a failure that the service may still charge for
MAX_FAILED_IN_A_ROW = 5  # requests that used up every retry; then the service is taken to be down
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class StopRun(Exception):
    """Make no further calls. `reason`: peak, budget, unavailable, auth, balance or config."""

    def __init__(self, reason, message=""):
        super().__init__(f"{reason}: {message}" if message else reason)
        self.reason = reason


class SendError(Exception):
    """One attempt failed. `billable`: the service may have done the work and charge for it."""

    def __init__(self, message, billable):
        super().__init__(message)
        self.billable = billable


class LLMError(Exception):
    """This request failed. `transient` errors say nothing about the paper."""

    def __init__(self, message, transient=False):
        super().__init__(message)
        self.transient = transient


def utcnow():
    return datetime.now(timezone.utc)


def usage_path():
    return store.PAPERS.parent / "usage.json"


def load_settings():
    """The LLM_ settings from the environment, else from .env. Nothing else in .env is used."""
    file = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text("utf-8").splitlines():
            name, sep, value = line.strip().partition("=")
            name = name.replace("export ", "").strip()
            if sep and name in ENV_NAMES:
                file[name] = value.strip().strip("\"'")
    return {n: (os.environ.get(n) or file.get(n) or "").strip() for n in ENV_NAMES}


class Schedule:
    """Peak windows from prices.json. Everything is in UTC."""

    def __init__(self, prices):
        peak = prices["peak_utc"]
        self.weekdays = {DAYS.index(d) for d in peak["weekdays"]}
        self.windows = [tuple(tuple(int(x) for x in t.split(":")) for t in w) for w in peak["windows"]]
        self.margin = timedelta(minutes=prices["stop_minutes_before_peak"])

    def _around(self, now):
        """Peak windows from yesterday to eight days ahead, in order."""
        day = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        for offset in range(-1, 9):
            d = day + timedelta(days=offset)
            if d.weekday() in self.weekdays:
                for start, end in sorted(self.windows):
                    yield (d.replace(hour=start[0], minute=start[1]),
                           d + timedelta(hours=end[0], minutes=end[1]))

    def is_peak(self, now):
        return any(start <= now < end for start, end in self._around(now))

    def next_allowed(self, now):
        """`now` if a call may start now, else the first moment when it may."""
        for start, end in self._around(now):
            # Blocked from `margin` before the start (exclusive) to the end.
            if start - self.margin < now < end:
                now = end
        return now.astimezone(timezone.utc)

    def blocked(self, now):
        return self.next_allowed(now) != now


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # never resend the key to another address


def http_transport(url, headers, body, timeout):
    """POST and return (status, body), or TimeoutError when that takes longer than `timeout`.

    The socket timeout only limits one wait, so a slow trickle could go on for very long.
    The request therefore runs in a thread of its own, which is abandoned at the deadline.
    """
    result = []

    def work():
        try:
            result.append((True, post(url, headers, body, timeout)))
        except Exception as e:
            result.append((False, e))
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    if not result:
        raise TimeoutError("request took too long")
    ok, value = result[0]
    if ok:
        return value
    raise value


def post(url, headers, body, timeout):
    deadline = time.monotonic() + timeout  # ends an abandoned request, too
    request = urllib.request.Request(url, body, headers, method="POST")
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=min(timeout, READ_TIMEOUT)) as r:
            chunks = []
            while True:
                # The server may send blank keep-alive lines for a long time.
                if time.monotonic() > deadline:
                    raise TimeoutError("request took too long")
                chunk = r.read1(65536)
                if not chunk:
                    return r.status, b"".join(chunks)
                chunks.append(chunk)
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        except (OSError, http.client.HTTPException):
            return e.code, b""


def never_arrived(error):
    """True when the request cannot have reached the service."""
    cause = getattr(error, "reason", None) if isinstance(error, urllib.error.URLError) else error
    return isinstance(cause, (ConnectionRefusedError, socket.gaierror))


class LLM:
    def __init__(self, settings=None, prices=None, transport=http_transport, clock=utcnow,
                 sleep=time.sleep, ignore_peak=False, log=print):
        self.settings = load_settings() if settings is None else settings
        self.prices = store.load_json(PRICES, None) if prices is None else prices
        self.transport, self.clock, self.sleep, self.log = transport, clock, sleep, log
        self.ignore_peak = ignore_peak
        self.phase = self.prices.get("phase", "run")
        self.schedule = Schedule(self.prices)
        self.fast = self.settings.get("LLM_MODEL_FAST", "")
        self.strong = self.settings.get("LLM_MODEL_STRONG", "")
        self.stopped = None
        self.spent_now = 0.0  # cost of this run
        self._lock = threading.Lock()
        self._reserved = 0.0
        self._failed_in_a_row = 0
        self._reminded = False
        self._usage = store.load_json(usage_path(), None)
        # Without the ledger the caps would start again from zero.
        self._ledger_lost = self._usage is None and any(
            p.get("relevance") or p.get("scores") for p in store.load_papers().values())
        self._usage = self._usage or {"records": []}

    def next_allowed(self, now=None):
        now = now or self.clock()
        return now if self.ignore_peak else self.schedule.next_allowed(now)

    def total_cost(self):
        return sum(r["cost"] for r in self._usage["records"])

    def _stop(self, reason, message=""):
        stop = StopRun(reason, message)
        self.stopped = self.stopped or stop
        raise stop

    def check(self):
        """Raise StopRun if no call may start now (configuration, earlier stop, peak time)."""
        if self.stopped:
            raise StopRun(self.stopped.reason, str(self.stopped).partition(": ")[2])  # no old traceback
        missing = [n for n in ENV_NAMES if not self.settings.get(n)]
        if missing:
            self._stop("auth" if "LLM_API_KEY" in missing else "config", "missing " + ", ".join(missing))
        unpriced = [m for m in (self.fast, self.strong) if m not in self.prices["models"]]
        if unpriced:
            self._stop("config", "no price in config/prices.json for " + ", ".join(unpriced))
        if self._ledger_lost:
            self._stop("config", "data/usage.json is missing although papers were already processed; "
                                 "restore it from git first")
        now = self.clock()
        if not self.ignore_peak and self.schedule.blocked(now):
            self._stop("peak", f"next allowed {self.schedule.next_allowed(now):%Y-%m-%d %H:%M} UTC")

    def _cost(self, model, period, hit, miss, out):
        p = self.prices["models"][model][period]
        return (hit * p["input_cache_hit"] + miss * p["input"] + out * p["output"]) / 1e6

    def _reserve(self, model, period, input_bound, max_tokens, now):
        """Hold the largest possible cost of this request, or stop when it could break a cap."""
        worst = self._cost(model, period, 0, input_bound, max_tokens)
        with self._lock:
            month = now.strftime("%Y-%m")
            records = self._usage["records"]
            if not self._reminded:
                self._reminded = True
                if not any(r["date"].startswith(month) for r in records):
                    self.log("提醒：本月第一次调用模型，请核对官网价格和高峰时段："
                             f"{self.prices.get('source', '')}（上次核对 {self.prices.get('checked', '?')}）")
            monthly = sum(r["cost"] for r in records if r["date"].startswith(month))
            if monthly + self._reserved + worst > self.prices["monthly_cap"]:
                self._stop("budget", f"monthly cap {self.prices['monthly_cap']} USD")
            if self.phase == "build":
                build = sum(r["cost"] for r in records if r.get("phase") == "build")
                if build + self._reserved + worst > self.prices["build_cap"]:
                    self._stop("budget", f"build cap {self.prices['build_cap']} USD")
            self._reserved += worst
        return worst

    def _record(self, model, purpose, period, started, usage, unconfirmed=0.0):
        """Add one request to the ledger. `unconfirmed`: assumed cost when the outcome is unknown."""
        def count(name):
            value = usage.get(name)
            return value if isinstance(value, int) else 0

        hit, miss = count("prompt_cache_hit_tokens"), count("prompt_cache_miss_tokens")
        if "prompt_cache_hit_tokens" not in usage and "prompt_cache_miss_tokens" not in usage:
            miss = count("prompt_tokens")
        out = count("completion_tokens")
        cost = self._cost(model, period, hit, miss, out) + unconfirmed
        key = {"date": started.strftime("%Y-%m-%d"), "model": model, "purpose": purpose,
               "period": period, "phase": self.phase}
        stamp = started.strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            records = self._usage["records"]
            row = next((r for r in records if all(r.get(k) == v for k, v in key.items())), None)
            if row is None:
                row = dict(key, calls=0, cache_hit_tokens=0, cache_miss_tokens=0, completion_tokens=0,
                           cost=0.0, first_call=stamp, last_call=stamp)
                records.append(row)
            row["calls"] += 1
            row["cache_hit_tokens"] += hit
            row["cache_miss_tokens"] += miss
            row["completion_tokens"] += out
            row["cost"] = round(row["cost"] + cost, 8)
            if unconfirmed:
                row["unconfirmed_calls"] = row.get("unconfirmed_calls", 0) + 1
                row["unconfirmed_cost"] = round(row.get("unconfirmed_cost", 0) + unconfirmed, 8)
            row["first_call"], row["last_call"] = min(row["first_call"], stamp), max(row["last_call"], stamp)
            self.spent_now += cost
            store.save_json(usage_path(), self._usage)

    def chat(self, purpose, model, system, user, thinking, max_tokens):
        """One completion in JSON mode. Returns the content string (it may be unusable)."""
        payload = {"model": model, "max_tokens": max_tokens,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                   "response_format": {"type": "json_object"},
                   "thinking": {"type": "enabled" if thinking else "disabled"}}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8", "replace")
        attempt = 0
        while True:
            self.check()
            started = self.clock()
            period = "peak" if self.schedule.is_peak(started) else "off_peak"
            # A token is at least one byte, so the body length bounds the input tokens.
            worst = self._reserve(model, period, len(body), max_tokens, started)
            try:
                content = self._send(body, model, purpose, period, started, worst)
                self._failed_in_a_row = 0
                return content
            except SendError as e:
                problem, billable = str(e), e.billable
            finally:
                with self._lock:
                    self._reserved -= worst
            attempt += 1
            if attempt > (RETRIES_BILLED if billable else RETRIES):
                break
            self.sleep(2 ** attempt)
        with self._lock:
            self._failed_in_a_row += 1
            down = self._failed_in_a_row >= MAX_FAILED_IN_A_ROW
        if down:
            self._stop("unavailable", f"{MAX_FAILED_IN_A_ROW} requests in a row failed, last: {problem}")
        raise LLMError(problem, transient=True)

    def _send(self, body, model, purpose, period, started, worst):
        """The content string, or SendError when another attempt is worthwhile."""
        url = self.settings["LLM_BASE_URL"].rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer " + self.settings["LLM_API_KEY"]}
        unsendable = failure = None
        try:
            status, raw = self.transport(url, headers, body, TIMEOUT)
        except (TimeoutError, socket.timeout):
            failure = SendError("timeout", True)
        except (OSError, http.client.HTTPException) as e:
            failure = SendError("connection error: " + type(e).__name__, not never_arrived(e))
        except Exception as e:
            unsendable = type(e).__name__
        # Raised outside `except`: the original text could quote the request headers.
        if unsendable:
            self._stop("config", "request could not be sent: " + unsendable)
        if failure:
            if failure.billable:
                self._record(model, purpose, period, started, {}, unconfirmed=worst)
            raise failure
        try:
            data = json.loads(raw.decode("utf-8", "replace").strip())
        except ValueError:
            data = None
        data = data if isinstance(data, dict) else {}
        if isinstance(data.get("usage"), dict) and data["usage"]:
            self._record(model, purpose, period, started, data["usage"])
        elif status == 200:
            self._record(model, purpose, period, started, {}, unconfirmed=worst)
        if status == 200:
            try:
                return data["choices"][0]["message"]["content"] or ""
            except (KeyError, IndexError, TypeError):
                pass
            raise SendError("unreadable response", True)
        if status == 429 or status >= 500:
            raise SendError(f"HTTP {status}", False)
        if status in (401, 403):
            self._stop("auth", f"HTTP {status}")
        if status == 402:
            self._stop("balance", "HTTP 402")
        if status in (400, 422):
            raise LLMError(f"HTTP {status}: the request for this paper was rejected")
        self._stop("config", f"HTTP {status}")
