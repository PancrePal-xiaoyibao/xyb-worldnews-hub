import json
import shutil
from pathlib import Path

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
