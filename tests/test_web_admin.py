import json
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from starlette.testclient import TestClient

from src.models import Config
from src.processing.profiles import ProfileRegistry
from src.web.app import create_app


def _setup_workspace(tmp_path: Path) -> tuple[Path, Path]:
    repo_root = Path(__file__).resolve().parents[1]
    profiles_dir = tmp_path / "profiles"
    shutil.copytree(repo_root / "profiles", profiles_dir)
    config_path = tmp_path / "data" / "config.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(repo_root / "data" / "config.xyb.example.json", config_path)
    return profiles_dir, config_path


def test_xyb_example_config_and_new_profiles_load_cleanly():
    repo_root = Path(__file__).resolve().parents[1]
    raw = json.loads((repo_root / "data" / "config.xyb.example.json").read_text(encoding="utf-8"))
    cfg = Config.model_validate(raw)
    registry = ProfileRegistry.from_config(cfg, base_dir=repo_root)

    for pid in (
        "pancreatic-cancer-news",
        "oncology-rare-news",
        "patient-community-voice",
        "tech-news",
        "tech-blog",
        "finance-news",
    ):
        assert registry.get(pid).analysis_prompt


def test_web_admin_profile_lifecycle_and_security(tmp_path: Path):
    profiles_dir, config_path = _setup_workspace(tmp_path)
    client = TestClient(create_app(profiles_dir, config_path))

    # List profiles & templates
    res = client.get("/api/profiles")
    assert res.status_code == 200
    body = res.json()
    ids = {p["definition"]["id"] for p in body["profiles"]}
    assert "pancreatic-cancer-news" in ids
    assert "pancreatic-template" in body["templates"]

    # Reject invalid / traversal ID
    bad = client.post(
        "/api/profiles",
        json={
            "definition": {
                "id": "../escape",
                "name": "Bad",
                "enrichment": {
                    "prompt": "enrichment.md",
                    "blocks": [{"id": "summary", "type": "section", "tools": [], "primary": True}],
                },
            },
            "match_prompt": "m",
            "analysis_prompt": "a",
            "enrichment_prompt": "e",
        },
    )
    assert bad.status_code == 400

    # Create new profile & register in config.json
    create_res = client.post(
        "/api/profiles",
        json={
            "definition": {
                "id": "cde-trials-watch",
                "name": "CDE Trials Watch",
                "display_names": {"zh": "中国 CDE 审评追踪"},
                "content": {
                    "analysis_max_chars": 2000,
                    "enrichment_max_chars": 8000,
                    "sampling": "prefix",
                },
                "enrichment": {
                    "prompt": "enrichment.md",
                    "blocks": [
                        {"id": "summary", "type": "section", "tools": [], "primary": True},
                        {"id": "details", "type": "section", "tools": ["web_search"], "optional": True},
                    ],
                },
            },
            "match_prompt": "# Match\nCDE updates.",
            "analysis_prompt": "# Analysis\nScore 0-10.",
            "enrichment_prompt": "# Enrichment\nSummarize CDE action.",
            "register_in_config": True,
            "threshold": 5.5,
        },
    )
    assert create_res.status_code == 201
    assert (profiles_dir / "cde-trials-watch" / "profile.json").is_file()
    updated_cfg = json.loads(config_path.read_text(encoding="utf-8"))
    assert updated_cfg["processing"]["profile_settings"]["cde-trials-watch"]["threshold"] == 5.5

    # Update profile
    upd = client.put(
        "/api/profiles/cde-trials-watch",
        json={
            "definition": {
                "id": "cde-trials-watch",
                "name": "CDE Trials Watch v2",
                "display_names": {"zh": "中国 CDE 审评追踪"},
                "enrichment": {
                    "prompt": "enrichment.md",
                    "blocks": [{"id": "summary", "type": "section", "tools": [], "primary": True}],
                },
            },
            "match_prompt": "# Match\nUpdated.",
            "analysis_prompt": "# Analysis\nUpdated.",
            "enrichment_prompt": "# Enrichment\nUpdated.",
        },
    )
    assert upd.status_code == 200
    assert upd.json()["profile"]["definition"]["name"] == "CDE Trials Watch v2"

    # Cannot delete default_profile
    del_default = client.delete("/api/profiles/pancreatic-cancer-news")
    assert del_default.status_code == 400

    # Delete custom profile
    del_ok = client.delete("/api/profiles/cde-trials-watch")
    assert del_ok.status_code == 200
    assert not (profiles_dir / "cde-trials-watch").exists()


def test_web_admin_config_save_and_backup(tmp_path: Path):
    profiles_dir, config_path = _setup_workspace(tmp_path)
    client = TestClient(create_app(profiles_dir, config_path))

    res = client.get("/api/config")
    assert res.status_code == 200
    cfg = res.json()["config"]
    cfg["digest"]["max_items"] = 30

    save_res = client.put("/api/config", json={"config": cfg})
    assert save_res.status_code == 200
    assert (config_path.parent / "config.json.bak").is_file()
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["digest"]["max_items"] == 30


def test_web_admin_source_test_rss_mocked(tmp_path: Path):
    profiles_dir, config_path = _setup_workspace(tmp_path)
    client = TestClient(create_app(profiles_dir, config_path))

    rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Mock Pancreatic Feed</title>
        <item>
          <title>KRAS G12D Phase II Update</title>
          <link>https://example.org/kras</link>
          <pubDate>Mon, 20 Apr 2026 08:00:00 GMT</pubDate>
        </item>
      </channel>
    </rss>"""
    mock_resp = httpx.Response(
        200,
        content=rss_xml,
        headers={"content-type": "application/rss+xml"},
    )

    with patch("src.web.app.httpx.AsyncClient.get", new=AsyncMock(return_value=mock_resp)):
        res = client.post(
            "/api/sources/test",
            json={
                "kind": "rss",
                "source": {"name": "Mock RSS", "url": "https://example.org/feed.xml"},
            },
        )

    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["status_code"] == 200
    assert body["count"] == 1
    assert body["samples"][0]["title"] == "KRAS G12D Phase II Update"
    assert body["samples"][0]["url"] == "https://example.org/kras"


def test_web_admin_source_test_custom_service_reserved_and_http_json(tmp_path: Path):
    profiles_dir, config_path = _setup_workspace(tmp_path)
    client = TestClient(create_app(profiles_dir, config_path))

    # Reserved service validation
    reserved_res = client.post(
        "/api/sources/test",
        json={
            "kind": "custom_service",
            "source": {
                "id": "cde-watch-reserved",
                "name": "CDE 审评中心（预留）",
                "adapter": "cde_watch",
                "status": "reserved",
                "enabled": False,
                "endpoint": "https://www.cde.org.cn/",
                "method": "GET",
            },
        },
    )
    assert reserved_res.status_code == 200
    r_body = reserved_res.json()
    assert r_body["ok"] is True
    assert r_body["reserved"] is True
    assert "预留参数校验通过" in r_body["message"]

    # Invalid custom_service payload -> 400
    invalid_res = client.post(
        "/api/sources/test",
        json={
            "kind": "custom_service",
            "source": {
                "id": "bad-svc",
                "name": "Bad",
                "adapter": "unknown_adapter",
                "endpoint": "https://example.com",
            },
        },
    )
    assert invalid_res.status_code == 400

    # Active http_json service (mock httpx.AsyncClient.get so real test_http_json_service runs end-to-end)
    json_payload = {
        "data": [
            {
                "id": "t1",
                "title": "Trial Entry 1",
                "url": "https://example.org/t1",
                "updated_at": "2026-04-20T00:00:00Z",
                "author": "PI",
            },
            {
                "id": "t2",
                "title": "Trial Entry 2",
                "url": "https://example.org/t2",
                "updated_at": "2026-04-21T00:00:00Z",
                "author": "PI2",
            },
        ]
    }
    mock_http_resp = httpx.Response(
        200,
        json=json_payload,
        headers={"content-type": "application/json"},
        request=httpx.Request("GET", "https://api.example.org/trials"),
    )
    with (
        patch.dict("os.environ", {"OSINTEL_TOKEN": "test-secret"}),
        patch("httpx.AsyncClient.get", new=AsyncMock(return_value=mock_http_resp)),
    ):
        active_res = client.post(
            "/api/sources/test",
            json={
                "kind": "custom_service",
                "source": {
                    "id": "osintel-trials",
                    "name": "OSIntel Trials",
                    "adapter": "http_json",
                    "status": "active",
                    "enabled": True,
                    "endpoint": "https://api.example.org/trials",
                    "method": "GET",
                    "auth": {"type": "bearer", "env_var": "OSINTEL_TOKEN"},
                    "field_mapping": {
                        "items_path": "data",
                        "id": "id",
                        "title": "title",
                        "url": "url",
                        "published_at": "updated_at",
                        "author": "author",
                    },
                },
            },
        )
    assert active_res.status_code == 200
    a_body = active_res.json()
    assert a_body["ok"] is True
    assert a_body["count"] == 2
    assert len(a_body["samples"]) == 2
    assert a_body["samples"][0]["title"] == "Trial Entry 1"
    assert a_body["samples"][0]["url"] == "https://example.org/t1"
    assert a_body["samples"][0]["published"] == "2026-04-20T00:00:00+00:00"
