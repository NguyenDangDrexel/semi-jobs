"""The only way the scraper talks to the network.

Politeness rules (SCRAPER_SPEC.md section 3):
- descriptive User-Agent with the repo URL;
- at most one request every 0.5 s per host;
- 30 s timeout;
- retry 429 and 5xx up to 3 times with exponential backoff.
At most 4 hosts in parallel is enforced by the caller (pipeline) through
MAX_PARALLEL_HOSTS.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import requests

log = logging.getLogger(__name__)

REPO_URL = os.environ.get("SEMI_JOBS_REPO_URL", "https://github.com/NguyenDangDrexel/semi-jobs")
USER_AGENT = f"semi-jobs-tracker/1.0 (+{REPO_URL})"
MIN_INTERVAL = 0.5        # seconds between requests to one host
TIMEOUT = 30              # seconds
MAX_RETRIES = 3           # extra attempts after the first, for 429 / 5xx / connection errors
BACKOFF_BASE = 2.0        # seconds; waits 2, 4, 8
MAX_PARALLEL_HOSTS = 4


class HttpError(Exception):
    """A request failed for good (after retries, or a 4xx other than 429)."""

    def __init__(self, message: str, status: int | None = None, url: str = ""):
        super().__init__(message)
        self.status = status
        self.url = url


class HttpClient:
    """requests.Session with per-host rate limiting and retries. Thread-safe."""

    def __init__(self, min_interval: float = MIN_INTERVAL, timeout: float = TIMEOUT,
                 max_retries: int = MAX_RETRIES, backoff_base: float = BACKOFF_BASE,
                 session: requests.Session | None = None, sleep=time.sleep, clock=time.monotonic):
        self.min_interval = min_interval
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self._sleep = sleep
        self._clock = clock
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_next: dict[str, float] = {}
        self._guard = threading.Lock()
        self.request_count = 0

    def _wait_turn(self, host: str) -> None:
        with self._guard:
            lock = self._host_locks.setdefault(host, threading.Lock())
        with lock:
            now = self._clock()
            ready = self._host_next.get(host, 0.0)
            if ready > now:
                self._sleep(ready - now)
            self._host_next[host] = max(now, ready) + self.min_interval

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        host = urlsplit(url).netloc.lower()
        kwargs.setdefault("timeout", self.timeout)
        last_error: str = ""
        status: int | None = None
        for attempt in range(self.max_retries + 1):
            if attempt:
                self._sleep(self.backoff_base * (2 ** (attempt - 1)))
            self._wait_turn(host)
            self.request_count += 1
            try:
                resp = self.session.request(method, url, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_error, status = f"{type(exc).__name__}: {exc}", None
                log.warning("%s %s failed (%s), attempt %d", method, url, last_error, attempt + 1)
                continue
            status = resp.status_code
            if status == 429 or status >= 500:
                last_error = f"HTTP {status}"
                log.warning("%s %s -> %s, attempt %d", method, url, status, attempt + 1)
                continue
            if status >= 400:
                raise HttpError(f"HTTP {status} for {url}", status, url)
            return resp
        raise HttpError(f"{last_error} for {url} after {self.max_retries + 1} attempts", status, url)

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> requests.Response:
        return self.request("POST", url, **kwargs)

    def get_json(self, url: str, **kwargs: Any) -> Any:
        return _json(self.get(url, **kwargs))

    def post_json(self, url: str, **kwargs: Any) -> Any:
        return _json(self.post(url, **kwargs))


def _json(resp: requests.Response) -> Any:
    try:
        return resp.json()
    except ValueError as exc:
        ctype = resp.headers.get("Content-Type", "")
        raise HttpError(f"expected JSON from {resp.url}, got {ctype!r}", resp.status_code, resp.url) from exc
