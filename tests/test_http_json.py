import asyncio
from datetime import datetime, timezone

import httpx

from src.models import CustomServiceConfig, SourcesConfig, SOURCE_REGISTRY
from src.scrapers import http_json
from src.scrapers.http_json import HttpJsonScraper

SINCE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def cfg(**kw):
    base = dict(
        id="svc", name="Svc", endpoint="https://example.com/api",
        field_mapping={"items_path": "data.rows", "id": "_id", "title": "t", "url": "u",
                       "published_at": "ts", "author": "a",
                       "content_template": "{t} / {tags} / {missing}"},
    )
    base.update(kw)
    return CustomServiceConfig(**base)


PAYLOAD = {"data": {"rows": [
    {"_id": 1, "t": "New", "u": "https://x.org/1", "ts": "2026-02-01T00:00:00Z", "a": "me", "tags": ["a", "b"]},
    {"_id": 2, "t": "Old", "u": "https://x.org/2", "ts": "2025-01-01T00:00:00Z"},
    {"_id": 3, "t": "", "u": "https://x.org/3", "ts": 1780000000},
]}}


def run(c, handler, since=SINCE):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await HttpJsonScraper([c], client).fetch(since)
    return asyncio.run(go())


def test_registry_and_counts():
    assert SOURCE_REGISTRY["custom_services"].config_is_list
    s = SourcesConfig(custom_services=[cfg(), cfg(id="b", status="reserved"), cfg(id="c", enabled=False)])
    assert s.enabled_target_counts()["custom_services"] == 1


def test_fetch_maps_and_filters():
    r = run(cfg(), lambda req: httpx.Response(200, json=PAYLOAD))
    assert [i.title for i in r.items] == ["New"]
    assert r.items[0].content == "New / a, b / "
    assert r.items[0].id == "custom_services:svc:1"
    assert r.status == "success"


def test_bearer_and_param_substitution():
    seen = {}

    def h(req):
        seen["auth"] = req.headers.get("Authorization")
        seen["q"] = dict(req.url.params)
        return httpx.Response(200, json=PAYLOAD)

    import os
    os.environ["T_SECRET"] = "s3cret"
    c = cfg(auth={"type": "bearer", "env_var": "T_SECRET"}, params={"since": "{iso}", "d": "{date}"})
    run(c, h)
    assert seen["auth"] == "Bearer s3cret"
    assert seen["q"] == {"since": "2026-01-01T00:00:00Z", "d": "2026-01-01"}


def test_api_key_query_secret_redacted_on_error():
    import os
    os.environ["T_SECRET"] = "s3cret"
    c = cfg(auth={"type": "api_key_query", "query_param": "k", "env_var": "T_SECRET"})
    r = run(c, lambda req: httpx.Response(500, json={}))
    assert r.status == "failure"
    assert "s3cret" not in str(r.failures)


def test_missing_env_fails_and_skips_inactive():
    r = run(cfg(auth={"type": "api_key_header", "env_var": "NOPE_X"}), lambda req: httpx.Response(200, json=PAYLOAD))
    assert r.status == "failure"
    r = run(cfg(status="reserved"), lambda req: httpx.Response(200, json=PAYLOAD))
    assert r.status == "empty" and r.successful == 0


def test_service_preview_ignores_since():
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda q: httpx.Response(200, json=PAYLOAD))) as c:
            return await http_json.test_http_json_service(cfg(), c, limit=1)
    out = asyncio.run(go())
    assert out["ok"] and out["count"] == 2 and len(out["items"]) == 1
