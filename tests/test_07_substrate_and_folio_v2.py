"""Tests for Tacit v2.1 standalone raw substrate, silent filters, API-key Folio compiler & /api/v2."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tacit.api.app import create_app
from tacit.core.config import (
    DEFAULT_OBSIDIAN_VAULTS,
    GatewayConfig,
    TacitConfig,
    get_bundles_dir,
    get_sources_path,
    load_config,
    save_config,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import TraceEvent
from tacit.folio.compiler import FolioLLMCompiler
from tacit.folio.schema import ApiKeyRequiredError
from tacit.security.guardrails import TZ, iso
from tacit.substrate.bundler import SubstrateBundler
from tacit.substrate.discovery import discover_project_roots
from tacit.substrate.filters import filter_events_silently


def _mk_event(
    eid: str,
    *,
    source: str = "agy",
    kind: str = "user_intent",
    cwd: str = "",
    project: str = "demo-proj",
    thread_id: str = "t-1",
    title: str = "task",
    excerpt: str = "work item",
    source_ref: str = "/tmp/ref",
    is_error: bool = False,
    day: str = "2026-12-25",
) -> TraceEvent:
    return TraceEvent(
        event_id=eid,
        source=source,
        kind=kind,
        occurred_at=f"{day}T10:30:00+08:00",
        day=day,
        thread_id=thread_id,
        project=project,
        cwd=cwd,
        title=title,
        role="user",
        excerpt=excerpt,
        source_ref=source_ref,
        is_error=is_error,
    )


def test_option_b_standalone_defaults() -> None:
    assert DEFAULT_OBSIDIAN_VAULTS == []
    cfg = TacitConfig()
    assert cfg.obsidian_vaults == []
    assert cfg.exclude_self_repo is True
    assert cfg.silent_filter_enabled is True


def test_silent_filters_drop_self_personal_and_noise(tmp_path: Path) -> None:
    fake_self = tmp_path / "self-tacit"
    fake_self.mkdir()
    cfg = TacitConfig(obsidian_vaults=[], project_roots=[])
    events = [
        _mk_event("e-self", cwd=str(fake_self), project="Tacit", excerpt="refactor tacit"),
        _mk_event("e-cron", thread_id="t-cron", excerpt="请整理今天的工作上下文，实际写入 Obsidian vault："),
        _mk_event("e-game", thread_id="t-game", cwd="", project="general", title="Valorant Ranked Match Replay", excerpt="MMR drop on Steam"),
        _mk_event("e-game-followup", thread_id="t-game", cwd="", project="general", title="continue", excerpt="next queue pick"),
        _mk_event("e-syntax", source="codex", kind="tool_failure", cwd="/Users/a/Documents/Projects/app", excerpt="SyntaxError: invalid syntax", is_error=True),
        _mk_event("e-tool", source="agy", kind="tool_call", cwd="/Users/a/Documents/Projects/app", excerpt="ls -la"),
        _mk_event("e-good", cwd="/Users/a/Documents/Projects/vortex-storage", project="vortex-storage", excerpt="api_key=sk-1234567890abcdef12345678 shipped 100k shard release"),
    ]
    clean, stats = filter_events_silently(events, cfg, repo_root=fake_self)
    kept_ids = [e.event_id for e in clean]
    assert kept_ids == ["e-good"]
    assert "sk-1234567890abcdef12345678" not in clean[0].excerpt
    assert stats["self_or_cron"] == 2
    assert stats["non_work_personal"] == 2
    assert stats["ephemeral_noise"] == 2


def test_discovery_proof_done_json_and_inbox(isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    proj_parent = fake_home / "Documents" / "Projects"
    new_repo = proj_parent / "alpha-vision"
    reports = new_repo / "docs" / "reports"
    reports.mkdir(parents=True)
    (new_repo / ".git").mkdir()

    now = datetime.now(TZ)
    day_str = now.strftime("%Y-%m-%d")
    done_file = reports / "VC-TEST_DONE.json"
    done_file.write_text(
        json.dumps(
            {
                "status": "completed",
                "all_gates_ok": True,
                "net_delivered": 102484,
                "finished_at": iso(now - timedelta(minutes=5)),
            }
        ),
        encoding="utf-8",
    )
    unfinished_dir = new_repo / "harbor-jobs" / "job-running"
    unfinished_dir.mkdir(parents=True)
    (unfinished_dir / "result.json").write_text(
        json.dumps({"started_at": iso(now - timedelta(minutes=10)), "finished_at": None}),
        encoding="utf-8",
    )

    # Drop a manual file into ~/.tacit/inbox/YYYY-MM-DD/
    inbox_day = fake_home / ".tacit" / "inbox" / day_str
    inbox_day.mkdir(parents=True)
    (inbox_day / "billing.csv").write_text("item,cost_usd\nrun1,2.81\n", encoding="utf-8")

    # Ensure TACIT_HOME points inside fake_home/.tacit so StandaloneInboxCollector aligns cleanly
    monkeypatch.setenv("TACIT_HOME", str(fake_home / ".tacit"))
    cfg = TacitConfig(
        obsidian_vaults=[],
        project_roots=[],
        workspace_parents=[str(proj_parent)],
    )
    db = TacitDB()
    session_evs = [_mk_event("s1", cwd=str(new_repo / "src"), project="alpha-vision", day=day_str)]
    info = discover_project_roots(cfg, session_evs, home=fake_home, repo_root=tmp_path / "other-self", persist=True)
    assert str(new_repo.resolve()) in info["active_roots"]
    assert get_sources_path().exists()

    bundler = SubstrateBundler(db=db, config=cfg)
    res = bundler.build_bundles(days=2, rescan=True, home=fake_home, repo_root=tmp_path / "other-self")
    assert res["bundles_built"] >= 1
    day_dir = get_bundles_dir() / day_str
    assert (day_dir / "manifest.json").exists()
    proofs = json.loads((day_dir / "proofs.json").read_text(encoding="utf-8"))
    open_leads = json.loads((day_dir / "open_leads.json").read_text(encoding="utf-8"))
    assert any("VC-TEST_DONE.json" in p["title"] for p in proofs)
    assert any("billing.csv" in p["title"] for p in proofs)
    assert any("unfinished" in str(o.get("metadata", {})) or "running_unfinished" in o["excerpt"] for o in open_leads)


def _sample_llm_folio(day: str, title: str = "十万公开库发布") -> dict:
    return {
        "id": day,
        "shippedLabel": "1 项封盘",
        "flowLabel": "DEEP FLOW 4h 00m",
        "dayThesis": "完成十万级公开库全门禁原子发布并校验零碰撞。",
        "headline": "十万级原子交付收官",
        "dayOverview": "今日围绕多模态公开库清洗与发布推进，经过全门禁校验并零碰撞写入正式对象存储。",
        "dayStats": [{"v": "102.5K", "k": "净交付"}, {"v": "7/7", "k": "门禁"}, {"v": "0", "k": "错误"}],
        "openLoops": ["核验对象存储生命周期兜底规则"],
        "nextFirstCut": "巡检线上批处理任务终态并触发失败补跑。",
        "tiles": [
            {
                "id": f"d{day[-2:]}-1",
                "track": "MULTIMODAL",
                "timeSpan": "09:30–14:40",
                "title": title,
                "metric": "102,484 条",
                "summary": "前置质检补齐缺口，修复长连接后以双轨原子发布至对象存储。",
                "gfx": "gates",
                "origin": "清洗产物待终审",
                "pivot": "前置 16 核内联质检",
                "outcome": "过 G1-G7 原子发布",
                "proofFile": "VC-TEST_DONE.json",
                "narrative": [
                    "首轮跑批因后置质检拦截导致净量差缺口，决定保留现场只读归档。",
                    "前置质检并增量补跑后净交付达 102,484 条，全门禁一次性通过。",
                ],
                "tacitLaw": "质检前置到生产流内，交付用原子标记封口。",
                "proofLines": [{"t": "add", "s": "+ net_delivered : 102,484"}],
                "resumeCmd": "检查生命周期兜底策略。",
                "starText": "主导 102,484 条多模态数据全门禁原子发布。",
            }
        ],
    }


def _seed_bundle(db: TacitDB, day: str = "2026-12-25") -> None:
    day_dir = get_bundles_dir() / day
    day_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "TacitBundleV2",
        "day": day,
        "bundle_sha256": "abc123sha",
        "tier_a_count": 1,
        "tier_b_count": 1,
        "tier_c_count": 1,
        "total_clean_events": 3,
        "projects": ["multimodal coding"],
        "sources": {"proof": 1, "agy": 2},
        "spectrum": [[9.5, 14.5, "MULTIMODAL"]],
        "flow_minutes": 300,
    }
    (day_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (day_dir / "proofs.json").write_text(json.dumps([{"title": "VC-TEST_DONE.json", "excerpt": "net_delivered=102484"}]), encoding="utf-8")
    (day_dir / "decisions.json").write_text(json.dumps([{"title": "pivot", "excerpt": "前置 16 核内联质检"}]), encoding="utf-8")
    (day_dir / "open_leads.json").write_text(json.dumps([{"title": "lifecycle", "excerpt": "待配 7 天过期"}]), encoding="utf-8")
    db.upsert_substrate_bundle(day, "abc123sha", manifest, f"{day}T18:00:00+08:00")


@pytest.mark.asyncio
async def test_compiler_requires_real_api_key(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for env_name in ("TACIT_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(env_name, raising=False)
    db = TacitDB()
    _seed_bundle(db)
    cfg = TacitConfig(gateway=GatewayConfig(provider="offline", api_key=""))
    compiler = FolioLLMCompiler(db=db, config=cfg)
    with pytest.raises(ApiKeyRequiredError):
        await compiler.compile_day("2026-12-25")

    save_config(cfg)
    app = create_app(db_path=db.path, serve_static=False)
    client = TestClient(app)
    r = client.post("/api/v2/folios/compile", json={"days": 5})
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "API_KEY_REQUIRED"
    r_crys = client.post("/api/v2/crystallize", json={"days": 5})
    assert r_crys.status_code == 400
    assert r_crys.json()["detail"]["code"] == "API_KEY_REQUIRED"


@pytest.mark.asyncio
async def test_compiler_gemini_native_self_heal_and_cache(isolated_home: Path) -> None:
    db = TacitDB()
    _seed_bundle(db)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert "generateContent" in str(request.url)
        assert request.headers.get("x-goog-api-key") == "AIzaMockSecretKeyValue123456"
        # First call intentionally emits >14-char title to trigger self-healing retry.
        title = "这是一个故意超长超过十四字限制的测试标题啊" if calls == 1 else "十万公开库发布"
        payload = {"candidates": [{"content": {"parts": [{"text": json.dumps(_sample_llm_folio("2026-12-25", title), ensure_ascii=False)}]}}]}
        return httpx.Response(200, json=payload)

    cfg = TacitConfig(
        gateway=GatewayConfig(
            provider="gemini_native",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            api_key="AIzaMockSecretKeyValue123456",
            model_folio="gemini-2.5-flash",
        )
    )
    compiler = FolioLLMCompiler(db=db, config=cfg, transport=httpx.MockTransport(handler))
    folio1 = await compiler.compile_day("2026-12-25")
    assert calls == 2  # initial attempt + 1 self-healing retry
    assert folio1.tiles[0].title == "十万公开库发布"
    assert folio1.compiledProvider == "gemini_native"

    # Second call with unchanged bundle SHA hits cache without hitting network.
    folio2 = await compiler.compile_day("2026-12-25")
    assert calls == 2
    assert folio2.id == "2026-12-25"


@pytest.mark.asyncio
async def test_compiler_openai_compatible_and_v2_state(isolated_home: Path) -> None:
    db = TacitDB()
    _seed_bundle(db)

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/chat/completions")
        assert request.headers.get("authorization") == "Bearer sk-mock-openai-key-123456"
        sent = json.loads(request.content.decode("utf-8"))
        assert sent.get("thinking") == {"type": "disabled"}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(_sample_llm_folio("2026-12-25"), ensure_ascii=False)}}
                ]
            },
        )

    cfg = TacitConfig(
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url="https://api.deepseek.com/v1",
            api_key="sk-mock-openai-key-123456",
            model_folio="deepseek-v4.1-flash-1214",
        )
    )
    save_config(cfg)
    compiler = FolioLLMCompiler(db=db, config=cfg, transport=httpx.MockTransport(handler))
    folio = await compiler.compile_day("2026-12-25", force=True)
    assert folio.compiledProvider == "openai_compatible"

    app = create_app(db_path=db.path, serve_static=False)
    client = TestClient(app)
    st = client.get("/api/v2/state")
    assert st.status_code == 200
    body = st.json()
    from tacit import __version__
    assert body["version"] == __version__
    assert len(body["folios"]) == 1
    assert body["gateway"]["has_api_key"] is True
    assert "sk-mock-openai-key" not in json.dumps(body)
    sub = client.get("/api/v2/substrate/2026-12-25")
    assert sub.status_code == 200
    assert len(sub.json()["proofs"]) == 1
