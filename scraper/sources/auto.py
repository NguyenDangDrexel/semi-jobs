"""`platform: auto` -- find a startup's board on Greenhouse, Lever or Ashby.

For each slug in company["slugs"] (in order), try Greenhouse, then Lever, then
Ashby; the first board with postings wins. A 404 or other 4xx means "no board
here"; a 5xx / network error stops the probe so a flaky platform is never
skipped past. An empty board (200, no postings) is used only when no candidate
has postings. The result is cached in <state dir>/resolved_sources.json:

    {"Cerebras": {"platform": "ashby", "slug": "cerebras",
                  "board_name": null, "resolved_on": "2026-12-22"}}

so it isn't re-probed daily. The cache is ignored when its slug is no longer in
company["slugs"]. A cached board that answers 404 is dropped and re-probed; a
cached board that comes back empty is re-probed too, and replaced if another
candidate has postings. FetchResult.info carries resolved_platform /
resolved_slug / board_name for status.json, so the company can then be pinned
in companies.yaml. The pipeline calls configure(root / "state") to choose
where the cache lives.

Company keys: `slugs` (list), optional `region: eu` (passed to Lever).
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any

from ..http import HttpClient, HttpError
from ..models import FetchResult
from . import ashby, greenhouse, lever

log = logging.getLogger(__name__)

CACHE_FILE = "resolved_sources.json"
# Read at call time. Set with configure(); tests point it at a temp dir.
STATE_PATH = Path(__file__).resolve().parents[2] / "state" / CACHE_FILE

ORDER = ("greenhouse", "lever", "ashby")
ADAPTERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}

_lock = threading.RLock()


class NotResolved(LookupError):
    """No Greenhouse / Lever / Ashby board answered for any of the slugs."""


# ---------------------------------------------------------------- cache

def configure(state_dir: str | Path) -> Path:
    """Keep the resolution cache in `state_dir` (the pipeline passes root / "state").
    Returns the cache file path."""
    global STATE_PATH
    with _lock:
        STATE_PATH = Path(state_dir) / CACHE_FILE
    return STATE_PATH


def load_cache() -> dict[str, dict]:
    path = Path(STATE_PATH)
    with _lock:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable %s: %s", path, exc)
            return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    path = Path(STATE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=2, sort_keys=True, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _set(name: str, entry: dict | None) -> None:
    """Read-modify-write one company's entry, atomically and thread-safely."""
    with _lock:
        data = load_cache()
        if entry is None:
            if name not in data:
                return
            data.pop(name)
        else:
            data[name] = entry
        _write(data)


# ---------------------------------------------------------------- resolution

def _slugs(company: dict) -> list[str]:
    slugs = company.get("slugs")
    if isinstance(slugs, str):
        slugs = [slugs]
    if not slugs and company.get("slug"):
        slugs = [company["slug"]]
    slugs = [str(s).strip() for s in (slugs or []) if str(s).strip()]
    if not slugs:
        raise ValueError(f"{company.get('name')}: platform auto needs 'slugs'")
    return slugs


def _sub(company: dict, platform: str, slug: str) -> dict:
    return {**company, "platform": platform, "slug": slug}


def _not_a_board(exc: HttpError) -> bool:
    return exc.status is not None and 400 <= exc.status < 500 and exc.status != 429


def _info(entry: dict) -> dict[str, Any]:
    return {"resolved_platform": entry["platform"], "resolved_slug": entry["slug"],
            "board_name": entry.get("board_name")}


def _entry(company: dict, platform: str, slug: str, http: HttpClient, data: Any) -> dict:
    """Cache entry for a chosen board (Greenhouse: one extra request for its name)."""
    adapter = ADAPTERS[platform]
    return {"platform": platform, "slug": slug,
            "board_name": adapter.board_name(_sub(company, platform, slug), http, data),
            "resolved_on": date.today().isoformat()}


def _probe(company: dict, http: HttpClient,
           known: dict[tuple[str, str], FetchResult] | None = None
           ) -> tuple[str, str, Any, FetchResult]:
    """Probe every candidate in order; returns (platform, slug, raw data, parsed board).

    The first board with postings wins. An empty board (200, no postings) is
    remembered and used only if no candidate has postings, so an abandoned
    empty board never beats a live one. `known` holds boards already fetched
    this run, keyed by (platform, slug), so they aren't requested twice (their
    raw data is None).
    """
    known = known or {}
    tried: list[str] = []
    empty: tuple[str, str, Any, FetchResult] | None = None
    for slug in _slugs(company):
        for platform in ORDER:
            adapter = ADAPTERS[platform]
            sub = _sub(company, platform, slug)
            data: Any = None
            result = known.get((platform, slug))
            if result is None:
                try:
                    data = adapter.get_board(sub, http)
                except HttpError as exc:
                    if _not_a_board(exc):
                        tried.append(f"{platform}/{slug}: HTTP {exc.status}")
                        continue
                    raise
                result = adapter.to_result(sub, data)
            if result.jobs:
                return platform, slug, data, result
            tried.append(f"{platform}/{slug}: empty board")
            if empty is None:
                empty = (platform, slug, data, result)
    if empty is not None:
        return empty
    raise NotResolved(f"no Greenhouse/Lever/Ashby board for {company.get('name')}: " + "; ".join(tried))


def _usable(cached: Any, company: dict) -> bool:
    return (isinstance(cached, dict) and cached.get("platform") in ADAPTERS
            and cached.get("slug") in _slugs(company))


def _with_info(result: FetchResult, entry: dict) -> FetchResult:
    result.info = {**result.info, **_info(entry)}
    return result


def _adopt(company: dict, http: HttpClient, choice: tuple[str, str, Any, FetchResult],
           old: dict | None) -> FetchResult:
    """Build, log and cache the entry for a newly chosen board."""
    platform, slug, data, result = choice
    entry = _entry(company, platform, slug, http, data)
    name = company["name"]
    if old and (old.get("platform"), old.get("slug")) != (platform, slug):
        # A short slug can belong to another company: make the switch visible
        # so it is checked before the company is pinned in companies.yaml.
        log.warning("%s: board changed from %s/%s to %s/%s (board name: %s); "
                    "check it is the right company before pinning", name,
                    old.get("platform"), old.get("slug"), platform, slug,
                    entry["board_name"] or "unknown")
    else:
        log.info("%s resolved to %s/%s (board name: %s)", name, platform, slug,
                 entry["board_name"] or "unknown")
    _set(name, entry)
    return _with_info(result, entry)


def _run(company: dict, http: HttpClient, mode: str) -> FetchResult:
    name = company["name"]
    cached = load_cache().get(name)
    old: dict | None = None
    if _usable(cached, company):
        platform, slug = cached["platform"], cached["slug"]
        try:
            result = getattr(ADAPTERS[platform], mode)(_sub(company, platform, slug), http)
        except HttpError as exc:
            if exc.status != 404:
                raise
            log.warning("%s: cached board %s/%s answered 404, re-probing", name, platform, slug)
            _set(name, None)
            old = cached
        else:
            if result.jobs:
                return _with_info(result, cached)
            # Empty: maybe abandoned after a move to another platform. Re-probe;
            # if that can't decide (server error, odd response), keep today's empty answer.
            log.info("%s: cached board %s/%s is empty, re-probing", name, platform, slug)
            try:
                choice = _probe(company, http, known={(platform, slug): result})
            except (HttpError, NotResolved, ValueError) as exc:
                log.warning("%s: re-probe failed (%s); keeping %s/%s", name, exc, platform, slug)
                return _with_info(result, cached)
            if not choice[3].jobs:
                return _with_info(result, cached)         # nothing better: keep the cached board
            return _adopt(company, http, choice, cached)
    try:
        choice = _probe(company, http)
    except NotResolved:
        _set(name, None)
        raise
    return _adopt(company, http, choice, old)


def fetch(company: dict, http: HttpClient) -> FetchResult:
    return _run(company, http, "fetch")


def validate(company: dict, http: HttpClient) -> FetchResult:
    return _run(company, http, "validate")
