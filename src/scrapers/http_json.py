"""Generic HTTP JSON scraper for user-defined custom services."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

import httpx

from .base import BaseScraper, FetchResult
from ..models import ContentItem, CustomServiceConfig, SourceType

logger = logging.getLogger(__name__)


def _is_active(svc: CustomServiceConfig) -> bool:
    return svc.enabled and svc.status == "active"


def _get_path(data: Any, path: str) -> Any:
    """Resolve a dot-path (``a.b.0.c``) through dicts and lists."""
    if not path:
        return data
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return ", ".join(_to_text(v) for v in value if v is not None and _to_text(v))
    if isinstance(value, dict):
        return ", ".join(f"{k}: {_to_text(v)}" for k, v in value.items())
    return str(value)


class _SafeDict(dict):
    def __missing__(self, key):  # unknown placeholders render empty
        return ""


def _render_template(template: str, raw: dict) -> str:
    import re

    def repl(m: "re.Match[str]") -> str:
        return _to_text(_get_path(raw, m.group(1).strip()))

    return re.sub(r"\{([\w\.\-]+)\}", repl, template)


def _parse_datetime(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            num = float(value)
            if num > 1e11:
                num /= 1000.0
            return datetime.fromtimestamp(num, tz=timezone.utc)
        if isinstance(value, dict):  # e.g. CloudBase {"$date": ...}
            return _parse_datetime(value.get("$date"))
        text = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _secret(svc: CustomServiceConfig) -> Optional[str]:
    if svc.auth.type == "none" or not svc.auth.env_var:
        return None
    return os.getenv(svc.auth.env_var) or None


def _build_request(svc: CustomServiceConfig, since: datetime) -> tuple[dict, dict, Optional[str]]:
    """Return (headers, params, secret). Raises ValueError if secret is missing."""
    since_utc = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)
    iso = since_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    date = since_utc.strftime("%Y-%m-%d")
    params = {k: v.replace("{iso}", iso).replace("{date}", date) for k, v in svc.params.items()}
    headers = dict(svc.headers)
    secret = _secret(svc)
    if svc.auth.type != "none":
        if not secret:
            raise ValueError(f"environment variable {svc.auth.env_var or '(unset)'} is not set")
        if svc.auth.type == "bearer":
            headers[svc.auth.header or "Authorization"] = f"Bearer {secret}"
        elif svc.auth.type == "api_key_header":
            headers[svc.auth.header or "X-API-Key"] = secret
        elif svc.auth.type == "api_key_query":
            params[svc.auth.query_param or "apikey"] = secret
    return headers, params, secret


def _redact(text: str, secret: Optional[str]) -> str:
    return text.replace(secret, "***") if secret else text


def _extract_items(svc: CustomServiceConfig, payload: Any, since: Optional[datetime]) -> List[ContentItem]:
    m = svc.field_mapping
    raw_items = _get_path(payload, m.items_path)
    if raw_items is None:
        return []
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    if not isinstance(raw_items, list):
        raise ValueError(f"items_path '{m.items_path}' did not resolve to a list")

    items: List[ContentItem] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        title = _to_text(_get_path(raw, m.title)).strip()
        url = _to_text(_get_path(raw, m.url)).strip()
        if not title or not url:
            continue
        published = _parse_datetime(_get_path(raw, m.published_at)) or datetime.now(timezone.utc)
        if since is not None:
            s = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
            if published < s:
                continue
        native_id = _to_text(_get_path(raw, m.id)).strip() or url
        if m.content_template:
            content = _render_template(m.content_template, raw)
        elif m.content:
            content = _to_text(_get_path(raw, m.content))
        else:
            content = None
        author = _to_text(_get_path(raw, m.author)).strip() if m.author else None
        try:
            items.append(
                ContentItem(
                    id=f"{SourceType.CUSTOM_SERVICE.value}:{svc.id}:{native_id}",
                    source_type=SourceType.CUSTOM_SERVICE,
                    title=title,
                    url=url,
                    content=content or None,
                    author=author or None,
                    published_at=published,
                    metadata={
                        "service_id": svc.id,
                        "source_name": svc.name,
                        "adapter": svc.adapter,
                        **({"category": svc.category} if svc.category else {}),
                    },
                    profile=svc.profile,
                )
            )
        except Exception as exc:  # malformed single item must not abort the batch
            logger.warning("Skipping malformed item from %s: %s", svc.id, exc)
    return items


async def _request_json(svc: CustomServiceConfig, client: httpx.AsyncClient, since: datetime) -> Any:
    headers, params, secret = _build_request(svc, since)
    try:
        if svc.method == "POST":
            resp = await client.post(svc.endpoint, headers=headers, params=params)
        else:
            resp = await client.get(svc.endpoint, headers=headers, params=params)
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        raise RuntimeError(_redact(f"{type(exc).__name__}: {exc}", secret)) from None


async def test_http_json_service(
    cfg: CustomServiceConfig, client: httpx.AsyncClient, limit: int = 5
) -> dict:
    """Run one service without time filtering and return a secret-free preview."""
    if cfg.adapter != "http_json":
        return {"ok": False, "count": 0, "items": [], "error": f"adapter '{cfg.adapter}' is not implemented"}
    since = datetime.now(timezone.utc) - timedelta(days=3650)
    try:
        payload = await _request_json(cfg, client, since)
        items = _extract_items(cfg, payload, None)
    except Exception as exc:
        return {"ok": False, "count": 0, "items": [], "error": str(exc)}
    return {
        "ok": True,
        "count": len(items),
        "items": [
            {
                "id": i.id,
                "title": i.title,
                "url": str(i.url),
                "published_at": i.published_at.isoformat(),
                "author": i.author,
            }
            for i in items[: max(limit, 0)]
        ],
        "error": None,
    }


test_http_json_service.__test__ = False  # not a pytest test


class HttpJsonScraper(BaseScraper):
    """Fetch items from configured JSON HTTP services."""

    SOURCE_TYPE = SourceType.CUSTOM_SERVICE

    def __init__(self, config: List[CustomServiceConfig], http_client: httpx.AsyncClient):
        super().__init__({"custom_services": config}, http_client)
        self.services = config

    async def fetch(self, since: datetime) -> FetchResult:
        result = FetchResult()
        for svc in self.services:
            if not _is_active(svc):
                continue
            if svc.adapter != "http_json":
                continue

            async def run(svc: CustomServiceConfig = svc) -> List[ContentItem]:
                payload = await _request_json(svc, self.client, since)
                return _extract_items(svc, payload, since)

            await result.collect(svc.id, run())
        return result
