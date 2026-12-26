"""Starlette web API and UI for managing Horizon/XYB profiles and runtime config."""

from __future__ import annotations

import io
import json
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import feedparser
import httpx
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from ..models import Config, ProfileSettingsConfig
from ..processing.profiles import ProfileDefinition, ProfileRegistry

PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
STATIC_DIR = Path(__file__).resolve().parent / "static"

PROFILE_TEMPLATES: dict[str, dict[str, Any]] = {
    "pancreatic-template": {
        "label": "胰腺癌/肿瘤前沿模板",
        "definition": {
            "id": "pancreatic-custom",
            "name": "Custom Pancreatic Cancer Feed",
            "display_names": {"zh": "胰腺癌专题追踪"},
            "match": "match.md",
            "analysis": "analysis.md",
            "content": {
                "analysis_max_chars": 2500,
                "enrichment_max_chars": 12000,
                "sampling": "head-middle-tail",
            },
            "enrichment": {
                "prompt": "enrichment.md",
                "blocks": [
                    {"id": "summary", "type": "section", "tools": [], "primary": True},
                    {
                        "id": "clinical_context",
                        "type": "section",
                        "tools": ["history_search", "web_search"],
                    },
                    {
                        "id": "evidence_and_access",
                        "type": "section",
                        "tools": ["web_search"],
                        "optional": True,
                    },
                ],
            },
        },
        "match_prompt": (
            "# Match rules\n\n"
            "Use this profile for pancreatic cancer clinical trials, biomarkers, "
            "targeted therapies, and guideline updates.\n\n"
            "Do not use this profile for unrelated general news or unverified ads."
        ),
        "analysis_prompt": (
            "# Evaluation goal\n\n"
            "Evaluate clinical evidence level and practical impact for pancreatic cancer.\n\n"
            "# Scoring rubric\n\n"
            "- **9-10: Practice-changing.** Phase III readouts, FDA/EMA/CDE approvals, NCCN/ESMO/ASCO/CSCO guideline updates.\n"
            "- **7-8: High clinical value.** Strong Phase I/II data with concrete ORR/PFS/OS numbers.\n"
            "- **5-6: Informative.** Preclinical mechanism studies or trial initiation updates.\n"
            "- **0-4: Low priority / Noise.** Routine PR or off-topic content."
        ),
        "enrichment_prompt": (
            "# Role\n\n"
            "You are a medical science editor writing concise, evidence-grounded briefings.\n\n"
            "# Blocks\n\n"
            "- `summary`: 2-4 sentences covering what changed, evidence stage, drug/target, and key numbers.\n"
            "- `clinical_context`: 1-3 sentences explaining target/standard-of-care context; use `history_search` or `web_search` when helpful.\n"
            "- `evidence_and_access`: 1-2 sentences on limitations or China/global accessibility. Omit if unavailable.\n\n"
            "# Profile writing rules\n\n"
            "Preserve English drug names, targets, and NCT IDs in Chinese output."
        ),
    },
    "regulatory-template": {
        "label": "学术中心/监管指南模板 (NCCN/ESMO/ASCO/CSCO/CDE)",
        "definition": {
            "id": "regulatory-guidelines",
            "name": "Academic & Regulatory Guidelines",
            "display_names": {"zh": "学术中心与监管审评"},
            "match": "match.md",
            "analysis": "analysis.md",
            "content": {
                "analysis_max_chars": 3000,
                "enrichment_max_chars": 12000,
                "sampling": "head-middle-tail",
            },
            "enrichment": {
                "prompt": "enrichment.md",
                "blocks": [
                    {"id": "summary", "type": "section", "tools": [], "primary": True},
                    {
                        "id": "policy_or_guideline_diff",
                        "type": "section",
                        "tools": ["history_search", "web_search"],
                    },
                    {
                        "id": "china_access",
                        "type": "section",
                        "tools": ["web_search"],
                        "optional": True,
                    },
                ],
            },
        },
        "match_prompt": (
            "# Match rules\n\n"
            "Use this profile for official guideline updates (NCCN, ESMO, ASCO, CSCO) "
            "and drug regulatory reviews/approvals (FDA, EMA, China CDE).\n\n"
            "Do not use this profile for informal social chatter or routine corporate PR."
        ),
        "analysis_prompt": (
            "# Evaluation goal\n\n"
            "Evaluate official guideline revisions and regulatory milestones.\n\n"
            "# Scoring rubric\n\n"
            "- **9-10: Major update.** New guideline recommendation, CDE/FDA approval, breakthrough/priority review.\n"
            "- **7-8: Important.** Updated consensus statement, IND clearance for key target, or conference plenary.\n"
            "- **5-6: Informative.** Routine procedural notices or meeting agendas.\n"
            "- **0-4: Low priority.** Unrelated administrative announcements."
        ),
        "enrichment_prompt": (
            "# Role\n\n"
            "You are a regulatory and clinical guideline analyst.\n\n"
            "# Blocks\n\n"
            "- `summary`: State the issuing body (NCCN/ESMO/ASCO/CSCO/CDE/FDA), version/acceptance number, and core decision.\n"
            "- `policy_or_guideline_diff`: Explain what changed compared with prior standards using `history_search` or `web_search`.\n"
            "- `china_access`: Note domestic CDE status or patient accessibility if applicable."
        ),
    },
    "community-template": {
        "label": "患者社区/社媒 KOL 模板 (Reddit/X)",
        "definition": {
            "id": "community-custom",
            "name": "Community & KOL Signals",
            "display_names": {"zh": "社区与 KOL 动态"},
            "match": "match.md",
            "analysis": "analysis.md",
            "content": {
                "analysis_max_chars": 2000,
                "enrichment_max_chars": 8000,
                "sampling": "prefix",
            },
            "enrichment": {
                "prompt": "enrichment.md",
                "blocks": [
                    {"id": "summary", "type": "section", "tools": [], "primary": True},
                    {"id": "takeaways", "type": "section", "tools": ["web_search"]},
                    {
                        "id": "community_discussion",
                        "type": "section",
                        "tools": [],
                        "optional": True,
                    },
                ],
            },
        },
        "match_prompt": (
            "# Match rules\n\n"
            "Use this profile for Reddit threads, X/Twitter KOL discussions, and patient-caregiver questions.\n\n"
            "Do not use this profile for formal journal publications or official regulatory notices."
        ),
        "analysis_prompt": (
            "# Evaluation goal\n\n"
            "Evaluate real-world usefulness, recurring patient pain points, and expert thread signal.\n\n"
            "# Scoring rubric\n\n"
            "- **8-10: High signal.** Detailed clinician thread or high-consensus patient guidance.\n"
            "- **5-7: Useful.** Common questions or survivorship insights worth summarizing.\n"
            "- **0-4: Noise.** Off-topic chatter or unverified medical claims."
        ),
        "enrichment_prompt": (
            "# Role\n\n"
            "You are a medical communication editor.\n\n"
            "# Blocks\n\n"
            "- `summary`: Summarize the thread objectively, labeling it as community/KOL perspective.\n"
            "- `takeaways`: Extract practical questions or educational points; verify standard terms with `web_search`.\n"
            "- `community_discussion`: Highlight key replies from the comment section."
        ),
    },
    "tech-template": {
        "label": "AI / 技术新闻模板",
        "definition": {
            "id": "tech-custom",
            "name": "Custom Tech & AI Feed",
            "display_names": {"zh": "AI 与技术追踪"},
            "match": "match.md",
            "analysis": "analysis.md",
            "content": {
                "analysis_max_chars": 1500,
                "enrichment_max_chars": 8000,
                "sampling": "prefix",
            },
            "enrichment": {
                "prompt": "enrichment.md",
                "blocks": [
                    {"id": "summary", "type": "section", "tools": [], "primary": True},
                    {
                        "id": "background",
                        "type": "section",
                        "tools": ["history_search", "web_search"],
                    },
                    {
                        "id": "impact",
                        "type": "section",
                        "tools": ["web_search"],
                        "optional": true if False else True,
                    },
                ],
            },
        },
        "match_prompt": (
            "# Match rules\n\n"
            "Use this profile for AI, LLM, open-source software, and biomedical AI engineering updates.\n\n"
            "Do not use this profile for pure marketing fluff."
        ),
        "analysis_prompt": (
            "# Evaluation goal\n\n"
            "Evaluate technical depth, novelty, and practical engineering value on a 0-10 scale."
        ),
        "enrichment_prompt": (
            "# Role\n\n"
            "You are a technical editor.\n\n"
            "# Blocks\n\n"
            "- `summary`: Lead with what changed, concrete versions, and metrics.\n"
            "- `background`: Explain prerequisite context using `history_search` or `web_search`.\n"
            "- `impact`: State one concrete engineering consequence."
        ),
    },
}


def _resolve_profile_dir(profiles_dir: Path, profile_id: str) -> Path:
    if not PROFILE_ID_RE.fullmatch(profile_id):
        raise ValueError(
            "Profile ID must start with a lowercase letter and contain only a-z, 0-9, '_' or '-'."
        )
    root = profiles_dir.resolve()
    target = (root / profile_id).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError("Invalid profile directory path.")
    return target


def _serialize_profile(profile_dir: Path) -> dict[str, Any]:
    config_path = profile_dir / "profile.json"
    definition = ProfileDefinition.model_validate_json(config_path.read_text(encoding="utf-8"))
    return {
        "definition": definition.model_dump(mode="json"),
        "match_prompt": ProfileRegistry._read_prompt(profile_dir, definition.match),
        "analysis_prompt": ProfileRegistry._read_prompt(profile_dir, definition.analysis),
        "enrichment_prompt": ProfileRegistry._read_prompt(
            profile_dir, definition.enrichment.prompt
        ),
    }


def _validate_profile_payload(payload: Any) -> tuple[ProfileDefinition, str, str, str]:
    if not isinstance(payload, dict):
        raise ValueError("Request body must be a JSON object.")

    raw_def = payload.get("definition")
    if not isinstance(raw_def, dict):
        raise ValueError("'definition' must be a JSON object.")

    # Force canonical prompt filenames so generated profiles always match Horizon's 4-file layout
    normalized_def = dict(raw_def)
    normalized_def["match"] = "match.md"
    normalized_def["analysis"] = "analysis.md"
    enrichment = dict(normalized_def.get("enrichment") or {})
    enrichment["prompt"] = "enrichment.md"
    normalized_def["enrichment"] = enrichment

    definition = ProfileDefinition.model_validate(normalized_def)

    match_prompt = str(payload.get("match_prompt") or "").strip()
    analysis_prompt = str(payload.get("analysis_prompt") or "").strip()
    enrichment_prompt = str(payload.get("enrichment_prompt") or "").strip()

    if not match_prompt:
        raise ValueError("match_prompt cannot be empty.")
    if not analysis_prompt:
        raise ValueError("analysis_prompt cannot be empty.")
    if not enrichment_prompt:
        raise ValueError("enrichment_prompt cannot be empty.")

    return definition, match_prompt, analysis_prompt, enrichment_prompt


def _write_profile_files(
    profile_dir: Path,
    definition: ProfileDefinition,
    match_prompt: str,
    analysis_prompt: str,
    enrichment_prompt: str,
) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    (profile_dir / "profile.json").write_text(
        json.dumps(definition.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (profile_dir / "match.md").write_text(match_prompt.rstrip() + "\n", encoding="utf-8")
    (profile_dir / "analysis.md").write_text(analysis_prompt.rstrip() + "\n", encoding="utf-8")
    (profile_dir / "enrichment.md").write_text(enrichment_prompt.rstrip() + "\n", encoding="utf-8")


def _find_default_template(config_path: Path, template_config_path: Path | None) -> Path | None:
    if template_config_path and template_config_path.is_file():
        return template_config_path
    for candidate in (
        config_path.parent / "config.xyb.example.json",
        config_path.parent / "config.example.json",
        Path(__file__).resolve().parents[2] / "data" / "config.xyb.example.json",
        Path(__file__).resolve().parents[2] / "data" / "config.example.json",
    ):
        if candidate.is_file():
            return candidate
    return None


RSS_TEST_HEADERS = {
    "User-Agent": "Horizon/1.0 (+https://github.com/Thysrael/Horizon)",
}
REDDIT_TEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/135.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.reddit.com/",
}


def _feedparser_samples(entries: list[Any], limit: int = 5) -> list[dict[str, str]]:
    samples: list[dict[str, str]] = []
    for entry in entries[:limit]:
        samples.append(
            {
                "title": str(entry.get("title") or "").strip(),
                "url": str(entry.get("link") or "").strip(),
                "published": str(entry.get("published") or entry.get("updated") or "").strip(),
            }
        )
    return samples


async def _test_rss_source(source: dict[str, Any]) -> dict[str, Any]:
    url = str(source.get("url") or "").strip()
    if not url:
        return {
            "ok": False,
            "status_code": None,
            "elapsed_ms": 0,
            "count": 0,
            "samples": [],
            "error": "RSS URL 不能为空",
        }

    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.get(url, headers=RSS_TEST_HEADERS)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "status_code": resp.status_code,
                "elapsed_ms": elapsed_ms,
                "count": 0,
                "samples": [],
                "error": f"HTTP {resp.status_code}",
            }
        feed = feedparser.parse(io.BytesIO(resp.content), response_headers=dict(resp.headers))
        entries = list(getattr(feed, "entries", []) or [])
        feed_title = getattr(getattr(feed, "feed", None), "get", lambda *_: None)("title")
        if not entries and getattr(feed, "bozo", False) and not feed_title:
            return {
                "ok": False,
                "status_code": resp.status_code,
                "elapsed_ms": elapsed_ms,
                "count": 0,
                "samples": [],
                "error": str(getattr(feed, "bozo_exception", "Invalid RSS/Atom feed")),
            }
        return {
            "ok": True,
            "status_code": resp.status_code,
            "elapsed_ms": elapsed_ms,
            "count": len(entries),
            "samples": _feedparser_samples(entries, limit=5),
            "error": None,
        }
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": False,
            "status_code": None,
            "elapsed_ms": elapsed_ms,
            "count": 0,
            "samples": [],
            "error": str(exc),
        }


async def _test_reddit_source(source: dict[str, Any]) -> dict[str, Any]:
    raw_sub = str(source.get("subreddit") or "").strip()
    sub = re.sub(r"^/?r/", "", raw_sub).strip("/")
    if not sub:
        return {
            "ok": False,
            "status_code": None,
            "elapsed_ms": 0,
            "count": 0,
            "samples": [],
            "error": "Subreddit 不能为空",
        }

    json_url = f"https://old.reddit.com/r/{sub}/hot/.json?limit=10"
    rss_url = f"https://old.reddit.com/r/{sub}/hot/.rss"
    started = time.monotonic()
    last_status: int | None = None
    last_error: str | None = None

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            try:
                resp = await client.get(json_url, headers=REDDIT_TEST_HEADERS)
                last_status = resp.status_code
                if resp.status_code < 400:
                    data = resp.json()
                    children = (data.get("data") or {}).get("children") or []
                    samples: list[dict[str, str]] = []
                    for child in children[:5]:
                        post = child.get("data") or {}
                        permalink = post.get("permalink") or ""
                        post_url = (
                            f"https://www.reddit.com{permalink}"
                            if permalink
                            else str(post.get("url") or "")
                        )
                        created_utc = post.get("created_utc")
                        published = (
                            datetime.fromtimestamp(float(created_utc), tz=timezone.utc).isoformat()
                            if created_utc
                            else ""
                        )
                        samples.append(
                            {
                                "title": str(post.get("title") or "").strip(),
                                "url": post_url,
                                "published": published,
                            }
                        )
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    return {
                        "ok": True,
                        "status_code": resp.status_code,
                        "elapsed_ms": elapsed_ms,
                        "count": len(children),
                        "samples": samples,
                        "error": None,
                    }
                last_error = f"HTTP {resp.status_code}"
            except Exception as exc:
                last_error = str(exc)

            # Fallback to .rss
            rss_resp = await client.get(rss_url, headers=REDDIT_TEST_HEADERS)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            last_status = rss_resp.status_code
            if rss_resp.status_code >= 400:
                return {
                    "ok": False,
                    "status_code": rss_resp.status_code,
                    "elapsed_ms": elapsed_ms,
                    "count": 0,
                    "samples": [],
                    "error": f"HTTP {rss_resp.status_code} (RSS fallback)",
                }
            feed = feedparser.parse(io.BytesIO(rss_resp.content))
            entries = list(getattr(feed, "entries", []) or [])
            feed_title = getattr(getattr(feed, "feed", None), "get", lambda *_: None)("title")
            if not entries and getattr(feed, "bozo", False) and not feed_title:
                return {
                    "ok": False,
                    "status_code": rss_resp.status_code,
                    "elapsed_ms": elapsed_ms,
                    "count": 0,
                    "samples": [],
                    "error": last_error or str(getattr(feed, "bozo_exception", "Invalid Reddit RSS")),
                }
            return {
                "ok": True,
                "status_code": rss_resp.status_code,
                "elapsed_ms": elapsed_ms,
                "count": len(entries),
                "samples": _feedparser_samples(entries, limit=5),
                "error": None,
            }
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": False,
            "status_code": last_status,
            "elapsed_ms": elapsed_ms,
            "count": 0,
            "samples": [],
            "error": last_error or str(exc),
        }


async def _test_custom_service_source(source: dict[str, Any]) -> tuple[dict[str, Any], int]:
    try:
        from ..models import CustomServiceConfig
    except ImportError as exc:
        return (
            {
                "ok": False,
                "status_code": None,
                "elapsed_ms": 0,
                "count": 0,
                "samples": [],
                "error": f"CustomServiceConfig unavailable: {exc}",
            },
            500,
        )

    try:
        cfg = CustomServiceConfig.model_validate(source)
    except ValidationError as exc:
        return ({"ok": False, "error": str(exc)}, 400)

    if cfg.status == "reserved":
        return (
            {
                "ok": True,
                "reserved": True,
                "message": "预留参数校验通过，待对应 Adapter 上线后激活",
            },
            200,
        )

    if cfg.adapter == "http_json" and cfg.status == "active":
        try:
            from ..scrapers.http_json import test_http_json_service
        except ImportError as exc:
            return (
                {
                    "ok": False,
                    "status_code": None,
                    "elapsed_ms": 0,
                    "count": 0,
                    "samples": [],
                    "error": f"http_json adapter unavailable: {exc}",
                },
                500,
            )

        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                result = await test_http_json_service(cfg, client, limit=5)
            elapsed_ms = result.get("elapsed_ms")
            if elapsed_ms is None:
                elapsed_ms = int((time.monotonic() - started) * 1000)
            raw_samples = result.get("samples") or result.get("items") or []
            samples = [
                {
                    "title": str(entry.get("title") or "").strip(),
                    "url": str(entry.get("url") or "").strip(),
                    "published": str(
                        entry.get("published") or entry.get("published_at") or ""
                    ).strip(),
                }
                for entry in raw_samples[:5]
                if isinstance(entry, dict)
            ]
            return (
                {
                    "ok": bool(result.get("ok", False)),
                    "status_code": result.get("status_code"),
                    "elapsed_ms": elapsed_ms,
                    "count": int(result.get("count", 0) or 0),
                    "samples": samples,
                    "error": result.get("error"),
                },
                200,
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return (
                {
                    "ok": False,
                    "status_code": None,
                    "elapsed_ms": elapsed_ms,
                    "count": 0,
                    "samples": [],
                    "error": str(exc),
                },
                200,
            )

    return (
        {
            "ok": False,
            "reserved": False,
            "status_code": None,
            "elapsed_ms": 0,
            "count": 0,
            "samples": [],
            "error": f"Adapter '{cfg.adapter}' 暂未实现在线连通测试",
        },
        200,
    )


def create_app(
    profiles_dir: Path,
    config_path: Path,
    template_config_path: Path | None = None,
) -> Starlette:
    """Create the Starlette web app for profile and config management."""
    profiles_root = profiles_dir.resolve()
    cfg_path = config_path.resolve()

    async def index(_request: Request) -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    async def list_profiles(_request: Request) -> JSONResponse:
        items: list[dict[str, Any]] = []
        if profiles_root.is_dir():
            for p_json in sorted(profiles_root.glob("*/profile.json")):
                try:
                    items.append(_serialize_profile(p_json.parent.resolve()))
                except Exception as exc:
                    items.append(
                        {
                            "definition": {"id": p_json.parent.name, "name": p_json.parent.name},
                            "error": str(exc),
                        }
                    )
        return JSONResponse({"profiles": items, "templates": PROFILE_TEMPLATES})

    async def get_profile(request: Request) -> JSONResponse:
        profile_id = request.path_params["profile_id"]
        try:
            profile_dir = _resolve_profile_dir(profiles_root, profile_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not (profile_dir / "profile.json").is_file():
            return JSONResponse({"error": f"Profile not found: {profile_id}"}, status_code=404)
        return JSONResponse(_serialize_profile(profile_dir))

    async def validate_profile(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
            definition, *_ = _validate_profile_payload(payload)
            return JSONResponse({"valid": True, "id": definition.id})
        except (ValueError, ValidationError, json.JSONDecodeError) as exc:
            return JSONResponse({"valid": False, "error": str(exc)}, status_code=400)

    async def create_profile(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
            definition, match_p, analysis_p, enrich_p = _validate_profile_payload(payload)
            profile_dir = _resolve_profile_dir(profiles_root, definition.id)
        except (ValueError, ValidationError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        if profile_dir.exists():
            return JSONResponse(
                {"error": f"Profile already exists: {definition.id}"},
                status_code=409,
            )

        _write_profile_files(profile_dir, definition, match_p, analysis_p, enrich_p)

        # Optionally register threshold & topic_dedup into config.json if it exists
        if payload.get("register_in_config") and cfg_path.is_file():
            try:
                raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                processing = raw_cfg.setdefault("processing", {})
                settings = processing.setdefault("profile_settings", {})
                threshold = payload.get("threshold", 6.5)
                topic_dedup = payload.get("topic_dedup", True)
                validated_setting = ProfileSettingsConfig(
                    threshold=threshold,
                    topic_dedup=bool(topic_dedup),
                )
                settings[definition.id] = validated_setting.model_dump(mode="json")
                cfg_path.write_text(
                    json.dumps(raw_cfg, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            except Exception as exc:
                return JSONResponse(
                    {
                        "profile": _serialize_profile(profile_dir),
                        "warning": f"Profile created, but failed to update config: {exc}",
                    },
                    status_code=201,
                )

        return JSONResponse({"profile": _serialize_profile(profile_dir)}, status_code=201)

    async def update_profile(request: Request) -> JSONResponse:
        profile_id = request.path_params["profile_id"]
        try:
            profile_dir = _resolve_profile_dir(profiles_root, profile_id)
            if not (profile_dir / "profile.json").is_file():
                return JSONResponse({"error": f"Profile not found: {profile_id}"}, status_code=404)
            payload = await request.json()
            definition, match_p, analysis_p, enrich_p = _validate_profile_payload(payload)
            if definition.id != profile_id:
                return JSONResponse(
                    {"error": f"Profile ID in body ({definition.id}) must match URL ({profile_id})."},
                    status_code=400,
                )
        except (ValueError, ValidationError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        _write_profile_files(profile_dir, definition, match_p, analysis_p, enrich_p)
        return JSONResponse({"profile": _serialize_profile(profile_dir)})

    async def delete_profile(request: Request) -> JSONResponse:
        profile_id = request.path_params["profile_id"]
        try:
            profile_dir = _resolve_profile_dir(profiles_root, profile_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        if not profile_dir.is_dir():
            return JSONResponse({"error": f"Profile not found: {profile_id}"}, status_code=404)

        if cfg_path.is_file():
            try:
                raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                default_profile = raw_cfg.get("processing", {}).get("default_profile")
                if default_profile == profile_id:
                    return JSONResponse(
                        {"error": f"Cannot delete default_profile '{profile_id}'."},
                        status_code=400,
                    )
            except Exception:
                pass

        shutil.rmtree(profile_dir)
        return JSONResponse({"deleted": profile_id})

    async def get_config(_request: Request) -> JSONResponse:
        if cfg_path.is_file():
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            return JSONResponse(
                {
                    "exists": True,
                    "path": str(cfg_path),
                    "config": raw,
                }
            )
        template_path = _find_default_template(cfg_path, template_config_path)
        if template_path:
            raw = json.loads(template_path.read_text(encoding="utf-8"))
            return JSONResponse(
                {
                    "exists": False,
                    "path": str(cfg_path),
                    "template_source": str(template_path),
                    "config": raw,
                }
            )
        return JSONResponse({"error": "No config or template found."}, status_code=404)

    async def update_config(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
            raw_cfg = payload.get("config") if isinstance(payload, dict) and "config" in payload else payload
            cfg = Config.model_validate(raw_cfg)
            registry = ProfileRegistry.load(
                profiles_root,
                cfg.processing.default_profile,
                base_dir=cfg_path.parent.parent,
            )
            registry.validate_config(cfg)
        except (ValueError, ValidationError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        if cfg_path.is_file():
            backup_path = cfg_path.with_name(cfg_path.name + ".bak")
            shutil.copy2(cfg_path, backup_path)

        cfg_path.write_text(
            json.dumps(raw_cfg, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return JSONResponse({"saved": True, "path": str(cfg_path)})

    async def test_source(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except json.JSONDecodeError as exc:
            return JSONResponse({"ok": False, "error": f"Invalid JSON: {exc}"}, status_code=400)

        if not isinstance(payload, dict):
            return JSONResponse({"ok": False, "error": "Request body must be a JSON object."}, status_code=400)

        kind = str(payload.get("kind") or "").strip()
        source = payload.get("source")
        if not isinstance(source, dict):
            return JSONResponse({"ok": False, "error": "'source' must be a JSON object."}, status_code=400)

        if kind == "rss":
            return JSONResponse(await _test_rss_source(source))
        if kind == "reddit":
            return JSONResponse(await _test_reddit_source(source))
        if kind == "custom_service":
            body, status_code = await _test_custom_service_source(source)
            return JSONResponse(body, status_code=status_code)

        return JSONResponse(
            {"ok": False, "error": f"Unsupported source kind: '{kind}'. Expected rss, reddit, or custom_service."},
            status_code=400,
        )

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/profiles", list_profiles, methods=["GET"]),
        Route("/api/profiles", create_profile, methods=["POST"]),
        Route("/api/profiles/validate", validate_profile, methods=["POST"]),
        Route("/api/profiles/{profile_id:str}", get_profile, methods=["GET"]),
        Route("/api/profiles/{profile_id:str}", update_profile, methods=["PUT"]),
        Route("/api/profiles/{profile_id:str}", delete_profile, methods=["DELETE"]),
        Route("/api/config", get_config, methods=["GET"]),
        Route("/api/config", update_config, methods=["PUT"]),
        Route("/api/sources/test", test_source, methods=["POST"]),
    ]

    return Starlette(routes=routes)
