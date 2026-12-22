"""CLI: python -m scraper [--validate] [--only NAME] [--no-details]

--validate   first page of every non-manual source: OK/FAILED, total, US total
--only NAME  one company (case-insensitive; exact name, else unique substring)
--no-details skip per-job detail requests in a full run
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path
from typing import Callable, TextIO

import yaml

from scraper.http import HttpClient
from scraper.sources import get_adapter

ROOT = Path(__file__).resolve().parent.parent
COMPANIES_FILE = ROOT / "config" / "companies.yaml"
ERROR_WIDTH = 90


def load_companies(path: Path = COMPANIES_FILE) -> list[dict]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or []
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a list of companies")
    companies = []
    for i, entry in enumerate(data):
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("platform"):
            raise ValueError(f"{path}: entry {i + 1} needs at least 'name' and 'platform'")
        companies.append(entry)
    return companies


def select(companies: list[dict], only: str | None) -> list[dict]:
    """Filter by --only: exact name (case-insensitive), else every name that
    contains it (main() refuses more than one)."""
    if not only:
        return companies
    want = only.strip().lower()
    exact = [c for c in companies if str(c["name"]).lower() == want]
    if exact:
        return exact
    return [c for c in companies if want in str(c["name"]).lower()]


def _short(text: str, width: int = ERROR_WIDTH) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 3] + "..."


def run_validate(companies: list[dict], http: HttpClient,
                 adapter_for: Callable[[str, dict], object] | None = None,
                 out: TextIO | None = None) -> list[dict]:
    """Call adapter.validate for every non-manual company and print a table.

    One company's error never stops the loop. Returns the rows.
    """
    out = out or sys.stdout
    adapter_for = adapter_for or get_adapter
    rows: list[dict] = []
    for company in companies:
        platform = str(company.get("platform", ""))
        if platform == "manual":
            continue
        row = {"name": company["name"], "platform": platform, "ok": False,
               "error": "", "total": None, "us_total": None}
        try:
            adapter = adapter_for(platform, company)
            res = adapter.validate(company, http)
            row.update(ok=True, total=res.total, us_total=res.us_total)
        except Exception as exc:  # noqa: BLE001 - report and continue
            row["error"] = f"{type(exc).__name__}: {exc}"
            logging.getLogger("scraper").warning("validate %s failed: %s", company["name"], row["error"])
        rows.append(row)

    name_w = max([len("Company")] + [len(r["name"]) for r in rows])
    plat_w = max([len("Platform")] + [len(r["platform"]) for r in rows])
    print(f"{'Company':<{name_w}}  {'Platform':<{plat_w}}  {'Status':<6}  {'Total':>6}  {'US total':>8}", file=out)
    print("-" * (name_w + plat_w + 34), file=out)
    for r in rows:
        status = "OK" if r["ok"] else "FAILED"
        total = "-" if r["total"] is None else str(r["total"])
        us = "-" if r["us_total"] is None else str(r["us_total"])
        line = f"{r['name']:<{name_w}}  {r['platform']:<{plat_w}}  {status:<6}  {total:>6}  {us:>8}"
        if not r["ok"]:
            line += f"  ({_short(r['error'])})"
        print(line, file=out)
    ok = sum(r["ok"] for r in rows)
    manual = sum(1 for c in companies if c.get("platform") == "manual")
    share = (100.0 * ok / len(rows)) if rows else 0.0
    print(f"OK: {ok}/{len(rows)} non-manual sources ({share:.0f}%); "
          f"{manual} manual not checked", file=out)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scraper",
                                     description="Scrape US semiconductor job postings.")
    parser.add_argument("--validate", action="store_true",
                        help="check the first page of every source and print a table")
    parser.add_argument("--only", metavar="NAME", help="run one company (case-insensitive)")
    parser.add_argument("--no-details", action="store_true",
                        help="skip per-job detail requests")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    companies = load_companies()
    if args.only:
        companies = select(companies, args.only)
        if not companies:
            print(f"No company matches --only {args.only!r}", file=sys.stderr)
            return 2
        if len(companies) > 1:
            names = ", ".join(c["name"] for c in companies)
            print(f"--only {args.only!r} matches several companies: {names}. "
                  f"Use the full name.", file=sys.stderr)
            return 2

    http = HttpClient()
    if args.validate:
        run_validate(companies, http)
        return 0

    from scraper import pipeline  # written by another stream; imported lazily

    summary = pipeline.run(companies, http, date.today(), ROOT, details=not args.no_details)
    print(json.dumps(summary, indent=2, default=str, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
