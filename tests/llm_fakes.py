"""A fake model service and clock. No network."""
import json
import threading
from datetime import datetime, timedelta, timezone

from base import ROOT

import llm

KEY = "sk-SECRET-do-not-print-123"
SETTINGS = {"LLM_BASE_URL": "https://model.invalid/v1", "LLM_API_KEY": KEY,
            "LLM_MODEL_FAST": "deepseek-flash", "LLM_MODEL_STRONG": "strong-model"}
USAGE = {"prompt_cache_hit_tokens": 100, "prompt_cache_miss_tokens": 1000, "completion_tokens": 200}


def utc(day, clock="12:00:00"):
    return datetime.fromisoformat(f"{day}T{clock}+00:00").astimezone(timezone.utc)


OFF_PEAK = utc("2026-12-23")  # a Wednesday


def prices(**changes):
    """The real settings, plus a second model so that tests can tell the two roles apart."""
    data = json.loads((ROOT / "config" / "prices.json").read_text("utf-8"))
    data["models"]["strong-model"] = {"off_peak": {"input_cache_hit": 0.022, "input": 0.66, "output": 1.98},
                                      "peak": {"input_cache_hit": 0.044, "input": 1.32, "output": 3.96}}
    return dict(data, **{"phase": "build", **changes})


def reply(content, usage=USAGE, status=200):
    if not isinstance(content, str):
        content = json.dumps(content)
    body = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return status, json.dumps(body).encode()


class Fake:
    """Transport: `answer(request)` returns (status, body) or raises. Records every request."""

    def __init__(self, answer):
        self.answer, self.requests, self.lock = answer, [], threading.Lock()

    def __call__(self, url, headers, body, timeout):
        request = json.loads(body)
        request["_url"], request["_auth"], request["_timeout"] = url, headers["Authorization"], timeout
        with self.lock:
            self.requests.append(request)
        return self.answer(request)


class Clock:
    def __init__(self, now=OFF_PEAK):
        self.now, self.slept = now, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


def client(answer, clock=None, lines=None, settings=None, **kw):
    clock = clock or Clock()
    kw.setdefault("prices", prices())
    return llm.LLM(settings=dict(SETTINGS, **(settings or {})), transport=Fake(answer), clock=clock,
                   sleep=clock.sleep, log=(lines if lines is not None else []).append, **kw)
