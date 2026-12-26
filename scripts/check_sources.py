#!/usr/bin/env python3
"""Health-check probe for enabled sources in a Horizon / XYB WorldNews Hub config.

Probes all enabled:
- RSS feeds (`sources.rss`)
- Google News RSS (`sources.google_news`)
- Reddit subreddits (`sources.reddit`)
- Active HTTP JSON custom services (`sources.custom_services` with
  `enabled=true`, `status="active"`, `adapter="http_json"`)

Prints a status table (type, name, status, HTTP status, entries count, latest date,
latency) and exits with code 0 when all probed enabled sources pass, or 1 on failure.
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import io
import json
import os
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional

import feedparser
import httpx


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36 XYB-WorldNews-Hub/2.0"
)
GOOGLE_NEWS_BASE_URL = "https://news.google.com/rss/search"


@dataclass
class ProbeResult:
    source_type: str
    name: str
    ok: bool
    http_status: str
    entries: int
    latest_date: str
    latency_ms: int
    detail: str = ""


def _parse_feed_latest_date(entries: list[Any]) -> str:
    latest: Optional[datetime] = None
    for entry in entries:
        dt: Optional[datetime] = None
        for field in ("published", "updated", "created"):
            parsed = entry.get(f"{field}_parsed")
            if parsed:
                try:
                    dt = datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
                    break
                except Exception:
                    pass
            raw = entry.get(field)
            if raw:
                try:
                    dt = parsedate_to_datetime(str(raw))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    else:
                        dt = dt.astimezone(timezone.utc)
                    break
                except Exception:
                    pass
        if dt is not None and (latest is None or dt > latest):
            latest = dt
    return latest.strftime("%Y-%m-%d") if latest else "-"


def _extract_by_path(payload: Any, path: str) -> Any:
    if not path:
        return payload
    cur = payload
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
    return cur


def _parse_iso_latest_date(items: list[Any], field_name: str) -> str:
    if not field_name:
        return "-"
    latest: Optional[datetime] = None
    for item in items:
        if not isinstance(item, dict):
            continue
        raw = item.get(field_name)
        if not raw:
            continue
        try:
            text = str(raw).strip()
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            if latest is None or dt > latest:
                latest = dt
        except Exception:
            continue
    return latest.strftime("%Y-%m-%d") if latest else "-"


async def probe_rss(
    client: httpx.AsyncClient,
    name: str,
    url: str,
    source_type: str = "rss",
    params: Optional[dict[str, Any]] = None,
) -> ProbeResult:
    start = time.perf_counter()
    try:
        resp = await client.get(url, params=params, follow_redirects=True)
        latency_ms = int((time.perf_counter() - start) * 1000)
        if not (200 <= resp.status_code < 300):
            return ProbeResult(
                source_type=source_type,
                name=name,
                ok=False,
                http_status=str(resp.status_code),
                entries=0,
                latest_date="-",
                latency_ms=latency_ms,
                detail=f"HTTP {resp.status_code}",
            )
        feed = feedparser.parse(io.BytesIO(resp.content))
        entries = list(feed.entries or [])
        if feed.bozo and not entries:
            return ProbeResult(
                source_type=source_type,
                name=name,
                ok=False,
                http_status=str(resp.status_code),
                entries=0,
                latest_date="-",
                latency_ms=latency_ms,
                detail=f"Invalid feed: {feed.bozo_exception}",
            )
        latest = _parse_feed_latest_date(entries)
        return ProbeResult(
            source_type=source_type,
            name=name,
            ok=True,
            http_status=str(resp.status_code),
            entries=len(entries),
            latest_date=latest,
            latency_ms=latency_ms,
        )
    except Exception as exc:
        latency_ms = int((time.perf_counter() - start) * 1000)
        return ProbeResult(
            source_type=source_type,
            name=name,
            ok=False,
            http_status="ERR",
            entries=0,
            latest_date="-",
            latency_ms=latency_ms,
            detail=f"{type(exc).__name__}: {exc}",
        )


async def probe_reddit_subreddit(
    client: httpx.AsyncClient,
    subreddit: str,
    sort: str = "hot",
    time_filter: str = "day",
) -> ProbeResult:
    name = f"r/{subreddit}"
    url = f"https://www.reddit.com/r/{subreddit}/{sort}.json"
    params: dict[str, Any] = {"limit": 5}
    if sort in ("top", "controversial"):
        params["t"] = time_filter
    start = time.perf_counter()
    try:
        resp = await client.get(url, params=params, follow_redirects=True)
        latency_ms = int((time.perf_counter() - start) * 1000)
        if not (200 <= resp.status_code < 300):
            return ProbeResult(
                source_type="reddit",
                name=name,
                ok=False,
                http_status=str(resp.status_code),
                entries=0,
                latest_date="-",
                latency_ms=latency_ms,
                detail=f"HTTP {resp.status_code}",
            )
        data = resp.json()
        children = data.get("data", {}).get("children", [])
        latest_ts: Optional[float] = None
        for child in children:
            ts = child.get("data", {}).get("created_utc")
            if isinstance(ts, (int, float)) and (latest_ts is None or ts > latest_ts):
                latest_ts = float(ts)
        latest = (
            datetime.fromtimestamp(latest_ts, tz=timezone.utc).strftime("%Y-%m-%d")
            if latest_ts is not None
            else "-"
        )
        return ProbeResult(
            source_type="reddit",
            name=name,
            ok=True,
            http_status=str(resp.status_code),
            entries=len(children),
            latest_date=latest,
            latency_ms=latency_ms,
        )
    except Exception as exc:
        latency_ms = int((time.perf_counter() - start) * 1000)
        return ProbeResult(
            source_type="reddit",
            name=name,
            ok=False,
            http_status="ERR",
            entries=0,
            latest_date="-",
            latency_ms=latency_ms,
            detail=f"{type(exc).__name__}: {exc}",
        )


async def probe_custom_http_json(
    client: httpx.AsyncClient,
    svc: dict[str, Any],
) -> ProbeResult:
    name = svc.get("name") or svc.get("id") or "unnamed-service"
    endpoint = (svc.get("endpoint") or "").strip()
    method = (svc.get("method") or "GET").upper()
    headers = dict(svc.get("headers") or {})
    params = dict(svc.get("params") or {})
    auth = svc.get("auth") or {}
    auth_type = auth.get("type", "none")

    if not endpoint:
        return ProbeResult(
            source_type="custom_service",
            name=name,
            ok=False,
            http_status="CFG",
            entries=0,
            latest_date="-",
            latency_ms=0,
            detail="Missing endpoint",
        )

    token = ""
    if auth_type != "none":
        env_var = auth.get("env_var") or ""
        token = os.environ.get(env_var, "") if env_var else ""
        if not token:
            return ProbeResult(
                source_type="custom_service",
                name=name,
                ok=False,
                http_status="AUTH",
                entries=0,
                latest_date="-",
                latency_ms=0,
                detail=f"Missing env var: {env_var or '<unset>'}",
            )
        if auth_type == "bearer":
            header_name = auth.get("header") or "Authorization"
            headers[header_name] = f"Bearer {token}"
        elif auth_type == "api_key_header":
            header_name = auth.get("header") or "X-API-Key"
            headers[header_name] = token
        elif auth_type == "api_key_query":
            query_param = auth.get("query_param") or "apikey"
            params[query_param] = token

    start = time.perf_counter()
    try:
        resp = await client.request(
            method,
            endpoint,
            headers=headers,
            params=params,
            follow_redirects=True,
        )
        latency_ms = int((time.perf_counter() - start) * 1000)
        if not (200 <= resp.status_code < 300):
            return ProbeResult(
                source_type="custom_service",
                name=name,
                ok=False,
                http_status=str(resp.status_code),
                entries=0,
                latest_date="-",
                latency_ms=latency_ms,
                detail=f"HTTP {resp.status_code}",
            )
        payload = resp.json()
        mapping = svc.get("field_mapping") or {}
        items = _extract_by_path(payload, mapping.get("items_path") or "")
        if not isinstance(items, list):
            return ProbeResult(
                source_type="custom_service",
                name=name,
                ok=False,
                http_status=str(resp.status_code),
                entries=0,
                latest_date="-",
                latency_ms=latency_ms,
                detail="Response items_path did not resolve to a JSON list",
            )
        latest = _parse_iso_latest_date(items, mapping.get("published_at") or "")
        return ProbeResult(
            source_type="custom_service",
            name=name,
            ok=True,
            http_status=str(resp.status_code),
            entries=len(items),
            latest_date=latest,
            latency_ms=latency_ms,
        )
    except Exception as exc:
        latency_ms = int((time.perf_counter() - start) * 1000)
        message = str(exc)
        if token:
            message = message.replace(token, "***")
        return ProbeResult(
            source_type="custom_service",
            name=name,
            ok=False,
            http_status="ERR",
            entries=0,
            latest_date="-",
            latency_ms=latency_ms,
            detail=f"{type(exc).__name__}: {message}",
        )


async def run_probes(
    config: dict[str, Any],
    timeout: float,
    concurrency: int,
) -> tuple[list[ProbeResult], int]:
    sources = config.get("sources") or {}
    sem = asyncio.Semaphore(concurrency)
    tasks: list[asyncio.Task[ProbeResult]] = []
    skipped_count = 0

    async def bounded(coro: Any) -> ProbeResult:
        async with sem:
            return await coro

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        headers={"User-Agent": DEFAULT_USER_AGENT},
    ) as client:
        # 1. RSS feeds
        for rss in sources.get("rss") or []:
            if not rss.get("enabled", True):
                skipped_count += 1
                continue
            tasks.append(
                asyncio.create_task(
                    bounded(probe_rss(client, rss.get("name") or rss["url"], rss["url"], "rss"))
                )
            )

        # 2. Google News RSS
        gn = sources.get("google_news")
        if isinstance(gn, dict):
            if gn.get("enabled", False) and (gn.get("query") or "").strip():
                lang = gn.get("language") or "en"
                country = gn.get("country") or "US"
                ceid = gn.get("ceid") or f"{country}:{lang}"
                query = f"{gn['query'].strip()} when:48h"
                params = {"q": query, "hl": lang, "gl": country, "ceid": ceid}
                tasks.append(
                    asyncio.create_task(
                        bounded(
                            probe_rss(
                                client,
                                f"Google News ({gn['query'][:42]})",
                                GOOGLE_NEWS_BASE_URL,
                                "google_news",
                                params=params,
                            )
                        )
                    )
                )
            else:
                skipped_count += 1

        # 3. Reddit subreddits
        reddit = sources.get("reddit")
        if isinstance(reddit, dict):
            subs = reddit.get("subreddits") or []
            if reddit.get("enabled", False):
                for sub in subs:
                    if not sub.get("enabled", True):
                        skipped_count += 1
                        continue
                    tasks.append(
                        asyncio.create_task(
                            bounded(
                                probe_reddit_subreddit(
                                    client,
                                    sub["subreddit"],
                                    sort=sub.get("sort", "hot"),
                                    time_filter=sub.get("time_filter", "day"),
                                )
                            )
                        )
                    )
            else:
                skipped_count += len(subs)

        # 4. Active custom_services (http_json)
        for svc in sources.get("custom_services") or []:
            if (
                svc.get("enabled", False)
                and svc.get("status", "active") == "active"
                and svc.get("adapter") == "http_json"
            ):
                tasks.append(
                    asyncio.create_task(bounded(probe_custom_http_json(client, svc)))
                )
            else:
                skipped_count += 1

        results = list(await asyncio.gather(*tasks)) if tasks else []
    return results, skipped_count


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad(text: str, width: int, right: bool = False) -> str:
    pad = max(0, width - _display_width(text))
    return (" " * pad + text) if right else (text + " " * pad)


def print_table(results: list[ProbeResult], skipped_count: int) -> None:
    headers = ["Type", "Source", "Status", "HTTP", "Entries", "Latest Date", "Latency"]
    rows = [
        [
            r.source_type,
            r.name,
            "OK" if r.ok else "FAIL",
            r.http_status,
            str(r.entries),
            r.latest_date,
            f"{r.latency_ms}ms",
        ]
        for r in results
    ]

    widths = [_display_width(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], _display_width(cell))

    def fmt_row(cols: list[str]) -> str:
        return " | ".join(
            _pad(cols[i], widths[i], right=(i in (3, 4, 6)))
            for i in range(len(cols))
        )

    sep = "-+-".join("-" * w for w in widths)
    print(fmt_row(headers))
    print(sep)
    for row in rows:
        print(fmt_row(row))

    failures = [r for r in results if not r.ok]
    if failures:
        print("\nFailures:")
        for r in failures:
            print(f"  - [{r.source_type}] {r.name}: {r.detail}")

    passed = len(results) - len(failures)
    print(
        f"\nSummary: {passed}/{len(results)} enabled sources passed "
        f"({skipped_count} disabled/reserved skipped)."
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Probe enabled RSS, Google News, Reddit, and active custom_services."
    )
    parser.add_argument(
        "--config",
        default="data/config.xyb.example.json",
        help="Path to Horizon config JSON file (default: data/config.xyb.example.json)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="Per-request timeout in seconds (default: 20.0)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=8,
        help="Max concurrent probes (default: 8)",
    )
    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.is_file():
        print(f"Error: config file not found: {config_path}", file=sys.stderr)
        return 2

    with config_path.open("r", encoding="utf-8") as fh:
        config = json.load(fh)

    results, skipped_count = asyncio.run(
        run_probes(config, timeout=args.timeout, concurrency=args.concurrency)
    )
    print_table(results, skipped_count)
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
