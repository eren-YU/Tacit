"""Comprehensive E2E and unit tests for Tacit v2.2 backend features."""

from __future__ import annotations

import json
import sqlite3
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tacit.api.app import create_app
from tacit.core.config import (
    DEFAULT_TRACKS,
    GatewayConfig,
    TacitConfig,
    TrackConfigItem,
    get_bundles_dir,
    get_config_path,
    get_folios_dir,
    load_config,
    save_config,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import IntentEpisode, TraceEvent
from tacit.folio.compiler import FolioLLMCompiler
from tacit.scheduler.launchd import generate_launchd_plist
from tacit.scheduler.tiered_scheduler import TieredScheduler
from tacit.substrate.bundler import infer_track


def _seed_day_bundle(db: TacitDB, day: str, sha: str = "sha-day-1") -> Path:
    day_dir = get_bundles_dir() / day
    day_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "TacitBundleV2",
        "day": day,
        "bundle_sha256": sha,
        "tier_a_count": 1,
        "tier_b_count": 1,
        "tier_c_count": 0,
        "total_clean_events": 2,
        "projects": ["vortex-core"],
        "sources": {"git": 1, "codex": 1},
        "spectrum": [[9.5, 12.5, "INFRA"]],
        "flow_minutes": 180,
        "updated_at": f"{day}T18:00:00+08:00",
        "bundle_dir": str(day_dir),
    }
    (day_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (day_dir / "proofs.json").write_text(
        json.dumps([{"event_id": f"ev-proof-{day}", "title": "commit a1b2c3", "excerpt": "WAL index shipped"}]),
        encoding="utf-8",
    )
    (day_dir / "decisions.json").write_text(
        json.dumps([{"event_id": f"ev-dec-{day}", "title": "fts5 schema", "excerpt": "unicode61 tokenizer"}]),
        encoding="utf-8",
    )
    (day_dir / "open_leads.json").write_text("[]", encoding="utf-8")
    (day_dir / "coverage.json").write_text("{}", encoding="utf-8")
    db.upsert_substrate_bundle(day, sha, manifest, f"{day}T18:00:00+08:00")
    return day_dir


def _sample_folio_payload(
    day: str,
    *,
    headline: str = "索引底座与检索闭环",
    track: str = "INFRA",
    title: str = "FTS5 检索加速",
    law: str = "先建倒排索引再做子串兜底，兼顾英文词元与中文短语检索。",
    evidence_ids: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": day,
        "shippedLabel": "1 项封盘",
        "flowLabel": "DEEP FLOW 3h 00m",
        "dayThesis": f"{day} 完成本地 SQLite FTS5 检索与自定义分类接入。",
        "headline": headline,
        "dayOverview": "围绕本地画册全文检索与人工编辑防覆盖机制推进，全部单测一次性通过。",
        "dayStats": [{"v": "100%", "k": "单测"}, {"v": "0", "k": "回退"}],
        "openLoops": ["补充跨自然周结晶回归用例"],
        "nextFirstCut": "执行 pytest 验证自然周结晶缓存。",
        "spectrum": [[9.5, 12.5, track]],
        "tiles": [
            {
                "id": f"tile-{day}-1",
                "track": track,
                "timeSpan": "09:30–12:30",
                "title": title,
                "metric": "1.8 ms",
                "summary": "引入 folios_v2_fts 虚拟表并在读写链路自动同步。",
                "gfx": "lock",
                "origin": "仅内存过滤30天",
                "pivot": "SQLite FTS5 倒排",
                "outcome": "全年毫秒检索",
                "proofFile": "tacit/core/db.py",
                "evidenceIds": evidence_ids if evidence_ids is not None else [f"ev-proof-{day}"],
                "narrative": [
                    "原先列表只取最近三十天，历史经验定律无法跨月回溯。",
                    "升级为 FTS5 虚拟表加子串兜底后支持全年画册检索。",
                ],
                "tacitLaw": law,
                "proofLines": [{"t": "add", "s": "+ CREATE VIRTUAL TABLE folios_v2_fts"}],
                "resumeCmd": "pytest -q",
                "starText": "构建本地 FTS5 画册检索引擎，实现 365 天毫秒级回溯。",
            }
        ],
    }


def test_default_tracks_and_custom_track_inference() -> None:
    cfg = TacitConfig()
    assert [t.key for t in cfg.tracks] == ["FEATURE", "INFRA", "QUALITY", "PRODUCT", "ENGINEERING"]
    assert len(DEFAULT_TRACKS) == 5
    assert cfg.auto_scan_enabled is True
    assert cfg.auto_scan_interval_minutes == 30
    assert cfg.auto_compile_nightly is False
    assert cfg.auto_compile_hour == 22

    custom_tracks = [
        TrackConfigItem(key="mlops", label="MLOPS", zh="模型推理", keywords=["vllm", "tensorrt"]),
        TrackConfigItem(key="ENGINEERING", label="ENGINEERING", zh="通用工程", keywords=[]),
    ]
    assert custom_tracks[0].key == "MLOPS"
    assert infer_track("serving-engine", "optimized vLLM paged attention", tracks=custom_tracks) == "MLOPS"
    # Falls back to legacy hints and ENGINEERING when custom keywords do not match
    assert infer_track("plain-repo", "updated utility helpers", tracks=custom_tracks) == "ENGINEERING"


def test_manual_edit_lock_and_guided_ai_rewrite(isolated_home: Path) -> None:
    day = "2026-12-24"
    cfg = TacitConfig(
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url="https://api.openai.com/v1",
            api_key="sk-mock-v22-secret-key-123456",
            model_folio="gpt-4o-mini",
        )
    )
    save_config(cfg)
    app = create_app(db_path=isolated_home / "tacit.db", serve_static=False)
    db: TacitDB = app.state.db
    _seed_day_bundle(db, day, sha="sha-initial")

    llm_calls: list[dict[str, Any]] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        llm_calls.append(body)
        user_msg = body["messages"][1]["content"]
        if "补充下午的基准压测卡片" in user_msg:
            rewritten = _sample_folio_payload(
                day,
                headline="人工定稿与压测增补",
                track="CUSTOM_PERF",
                title="这是人工精修加压测补录的长标题测试",
            )
            rewritten["tiles"].append(
                {
                    "id": f"tile-{day}-2",
                    "track": "QUALITY",
                    "timeSpan": "15:00–17:00",
                    "title": "并发基准压测闭环",
                    "metric": "0 errors",
                    "summary": "按指令补录下午的 WAL 并发读写压测结果。",
                    "gfx": "pulses",
                    "origin": "压测未入册",
                    "pivot": "指令定向补录",
                    "outcome": "双卡片完整封盘",
                    "proofFile": "tests/bench_wal.py",
                    "evidenceIds": [f"ev-dec-{day}"],
                    "narrative": ["下午完成了高并发读写压测，零锁冲突通过。"],
                    "tacitLaw": "压测脚本必须覆盖读写并发争用边界。",
                    "proofLines": [{"t": "add", "s": "+ 500 concurrent readers/writers ok"}],
                    "resumeCmd": "pytest tests/bench_wal.py",
                    "starText": "完成高并发 WAL 基准压测并零错误收口。",
                }
            )
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps(rewritten, ensure_ascii=False)}}]},
            )
        compiled = _sample_folio_payload(day, headline="自动编译初始标题")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(compiled, ensure_ascii=False)}}]},
        )

    app.state.llm_transport = httpx.MockTransport(mock_handler)
    client = TestClient(app)

    # 1. Initial compile creates non-userEdited folio.
    r_comp = client.post(f"/api/v2/folios/{day}/compile", json={"force": False})
    assert r_comp.status_code == 200
    assert r_comp.json()["folio"]["userEdited"] is False
    assert len(llm_calls) == 1

    # 2. Human manual edit with >18-char title, 4 narrative paragraphs, and custom track.
    manual = _sample_folio_payload(
        day,
        headline="人工定稿专属大标题",
        track="CUSTOM_PERF",
        title="这是一个超过十八字的人工精修卡片标题验证",
    )
    manual["tiles"][0]["narrative"] = ["第一段现场。", "第二段排查。", "第三段破局。", "第四段复盘。"]
    r_put = client.put(f"/api/v2/folios/{day}", json=manual)
    assert r_put.status_code == 200
    saved_folio = r_put.json()["folio"]
    assert saved_folio["userEdited"] is True
    assert saved_folio["headline"] == "人工定稿专属大标题"
    assert saved_folio["tiles"][0]["track"] == "CUSTOM_PERF"
    assert len(saved_folio["tiles"][0]["narrative"]) == 4

    folio_file = get_folios_dir() / f"{day}.json"
    assert folio_file.is_file()
    assert stat.S_IMODE(folio_file.stat().st_mode) == 0o600

    # 3. Even when bundle SHA changes, compile_day(force=False) respects userEdited=True lock!
    _seed_day_bundle(db, day, sha="sha-changed-after-edit")
    r_recomp = client.post(f"/api/v2/folios/{day}/compile", json={"force": False})
    assert r_recomp.status_code == 200
    assert len(llm_calls) == 1  # Zero new LLM calls!
    assert r_recomp.json()["folio"]["headline"] == "人工定稿专属大标题"
    assert r_recomp.json()["folio"]["userEdited"] is True

    # 4. Guided AI rewrite applies instruction, sets userEdited=True, and persists to disk + DB.
    r_rew = client.post(
        f"/api/v2/folios/{day}/rewrite",
        json={"instruction": "请补充下午的基准压测卡片，并保留原有第一张卡片", "current_folio": saved_folio},
    )
    assert r_rew.status_code == 200
    rew_folio = r_rew.json()["folio"]
    assert len(llm_calls) == 2
    assert rew_folio["userEdited"] is True
    assert rew_folio["headline"] == "人工定稿与压测增补"
    assert len(rew_folio["tiles"]) == 2
    assert rew_folio["tiles"][1]["evidenceIds"] == [f"ev-dec-{day}"]
    assert rew_folio["compiledModel"] == "gpt-4o-mini"


def test_fts5_backfill_search_filtering_and_laws(isolated_home: Path) -> None:
    db_path = isolated_home / "tacit.db"
    db = TacitDB(db_path=db_path)

    f_nov = _sample_folio_payload(
        "2026-11-18",
        headline="十一月架构冷启动优化",
        track="INFRA",
        title="SQLite WAL 冷启动优化",
        law="连接池预热必须在定时任务启动前完成。",
    )
    f_dec1 = _sample_folio_payload(
        "2026-12-21",
        headline="前端交互画卷打磨",
        track="FEATURE",
        title="时光栈键盘导航",
        law="高频翻页快捷键必须与输入框焦点互斥。",
    )
    f_dec2 = _sample_folio_payload(
        "2026-12-23",
        headline="评测沙箱确定性门禁",
        track="QUALITY",
        title="Pytest ZeroFlake 门禁",
        law="沙箱环境变量必须在 fixture 入口原子隔离。",
    )
    db.upsert_folio_v2("2026-11-18", "sha-1", "m", "openai_compatible", f_nov, "2026-11-18T20:00:00Z")
    db.upsert_folio_v2("2026-12-21", "sha-2", "m", "openai_compatible", f_dec1, "2026-12-21T20:00:00Z")
    db.upsert_folio_v2("2026-12-23", "sha-3", "m", "openai_compatible", f_dec2, "2026-12-23T20:00:00Z")

    # Simulate legacy DB missing folios_v2_fts entries and verify init_schema backfills automatically.
    with sqlite3.connect(str(db_path)) as raw_conn:
        raw_conn.execute("DELETE FROM folios_v2_fts")
        raw_conn.commit()
    db_reopened = TacitDB(db_path=db_path)
    assert len(db_reopened.search_folios_v2(query="ZeroFlake")) == 1

    app = create_app(db_path=db_path, serve_static=False)
    client = TestClient(app)

    # Keyword search (English token via FTS5 + CJK phrase)
    res_kw = client.get("/api/v2/folios/search", params={"q": "ZeroFlake"})
    assert res_kw.status_code == 200
    assert res_kw.json()["count"] == 1
    assert res_kw.json()["hits"][0]["day"] == "2026-12-23"
    assert "ZeroFlake" in res_kw.json()["hits"][0]["matchedSnippet"]

    res_cjk = client.get("/api/v2/folios/search", params={"q": "冷启动"})
    assert res_cjk.status_code == 200
    assert [h["day"] for h in res_cjk.json()["hits"]] == ["2026-11-18"]

    # Filter by month only (empty query) and month + track
    res_month = client.get("/api/v2/folios/search", params={"month": "2026-12"})
    assert [h["day"] for h in res_month.json()["hits"]] == ["2026-12-23", "2026-12-21"]

    res_mt = client.get("/api/v2/folios/search", params={"month": "2026-12", "track": "FEATURE"})
    assert [h["day"] for h in res_mt.json()["hits"]] == ["2026-12-21"]

    # Laws listing + filtering
    all_laws = client.get("/api/v2/laws")
    assert all_laws.status_code == 200
    assert all_laws.json()["count"] == 3

    qual_laws = client.get("/api/v2/laws", params={"track": "QUALITY", "q": "原子隔离"})
    assert qual_laws.status_code == 200
    assert qual_laws.json()["count"] == 1
    assert qual_laws.json()["laws"][0]["day"] == "2026-12-23"
    assert qual_laws.json()["laws"][0]["tileId"] == "tile-2026-12-23-1"


def test_natural_week_range_crystallization_and_cache(isolated_home: Path) -> None:
    cfg = TacitConfig(
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url="https://api.openai.com/v1",
            api_key="sk-mock-crystal-key-123456",
            model_folio="gpt-4o-mini",
        )
    )
    save_config(cfg)
    app = create_app(db_path=isolated_home / "tacit.db", serve_static=False)
    db: TacitDB = app.state.db

    # Seed two folios inside natural week [2026-12-21, 2026-12-27] and one outside (2026-12-15).
    for d in ("2026-12-15", "2026-12-22", "2026-12-25"):
        db.upsert_folio_v2(
            d,
            f"sha-{d}",
            "gpt-4o-mini",
            "openai_compatible",
            _sample_folio_payload(d, headline=f"战役记录 {d}"),
            f"{d}T21:00:00Z",
        )

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        sent = json.loads(request.content.decode("utf-8"))
        user_text = sent["messages"][1]["content"]
        assert "2026-12-21 – 2026-12-27" in user_text
        assert "2026-12-15" not in user_text
        out = {"weekly": "本周完成检索底座与人工精修闭环。", "star": "构建 FTS5 全年画册检索引擎。"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}]})

    app.state.llm_transport = httpx.MockTransport(handler)
    client = TestClient(app)

    # Miss before generation
    miss = client.get("/api/v2/crystallize", params={"start_day": "2026-12-21", "end_day": "2026-12-27"})
    assert miss.status_code == 200
    assert miss.json()["cached"] is None

    # Live range crystallization
    gen = client.post(
        "/api/v2/crystallize",
        json={"start_day": "2026-12-21", "end_day": "2026-12-27", "force": False},
    )
    assert gen.status_code == 200
    report = gen.json()
    assert calls == 1
    assert report["windowLabel"] == "2026-12-21 – 2026-12-27"
    assert set(report["daysCovered"]) == {"2026-12-22", "2026-12-25"}

    # Cache hit on GET with start_day & end_day (0 extra LLM calls)
    hit = client.get("/api/v2/crystallize", params={"start_day": "2026-12-21", "end_day": "2026-12-27"})
    assert hit.status_code == 200
    assert hit.json()["cached"]["weekly"] == "本周完成检索底座与人工精修闭环。"
    assert calls == 1


@pytest.mark.asyncio
async def test_settings_doctor_scheduler_and_full_disk_incineration(isolated_home: Path) -> None:
    app = create_app(db_path=isolated_home / "tacit.db", serve_static=False)
    db: TacitDB = app.state.db
    client = TestClient(app)

    # 1. Settings PUT/GET: custom tracks, git identity, automation, privacy keywords, masked key preservation.
    secret = "sk-settings-secret-9876543210"
    put1 = client.put(
        "/api/v2/settings",
        json={
            "timezone": "UTC",
            "git_author_filter_enabled": True,
            "git_author_emails": ["builder@oss.dev"],
            "git_author_names": ["Tacit Builder"],
            "auto_scan_enabled": True,
            "auto_scan_interval_minutes": 15,
            "auto_compile_nightly": True,
            "auto_compile_hour": 21,
            "silent_filter_keywords": ["steam", "arcade"],
            "tracks": [
                {
                    "key": "core_sys",
                    "label": "CORE_SYS",
                    "zh": "核心系统",
                    "color": "var(--c-harbor)",
                    "soft": "var(--c-harbor-soft)",
                    "keywords": ["sqlite", "wal"],
                },
                {
                    "key": "ENGINEERING",
                    "label": "ENGINEERING",
                    "zh": "通用工程",
                    "color": "var(--c-eng)",
                    "soft": "var(--c-eng-soft)",
                    "keywords": [],
                },
            ],
            "gateway": {
                "provider": "openai_compatible",
                "base_url": "https://api.openai.com/v1",
                "model_folio": "gpt-4o-mini",
                "api_key": secret,
                "timeout_seconds": 120,
            },
        },
    )
    assert put1.status_code == 200
    body1 = put1.json()
    assert secret not in json.dumps(body1)
    masked_key = body1["gateway"]["api_key"]
    assert "••••" in masked_key
    assert body1["gateway"]["has_api_key"] is True
    assert body1["gateway"]["timeout_seconds"] == 120
    assert body1["settings"]["tracks"][0]["key"] == "CORE_SYS"
    assert body1["settings"]["git_author_emails"] == ["builder@oss.dev"]
    assert body1["settings"]["auto_compile_nightly"] is True
    assert body1["settings"]["auto_compile_hour"] == 21
    assert stat.S_IMODE(get_config_path().stat().st_mode) == 0o600
    assert app.state.scheduler.config.auto_scan_interval_minutes == 15

    # Re-saving with masked api_key preserves underlying secret; empty track key is rejected.
    put_masked = client.put("/api/v2/settings", json={"gateway": {"api_key": masked_key}})
    assert put_masked.status_code == 200
    assert load_config().gateway.api_key == secret

    bad_tracks = client.put("/api/v2/settings", json={"tracks": [{"key": "   ", "label": "X", "zh": "空"}]})
    assert bad_tracks.status_code == 400

    get_s = client.get("/api/v2/settings")
    assert get_s.status_code == 200
    assert get_s.json()["settings"]["auto_scan_interval_minutes"] == 15

    # State endpoint includes tracks & settings matching tacit.__version__
    from tacit import __version__
    st = client.get("/api/v2/state").json()
    assert st["version"] == __version__
    assert st["tracks"][0]["key"] == "CORE_SYS"
    assert st["settings"]["gateway"]["has_api_key"] is True

    # 2. Doctor endpoint & launchd nightly plist check
    doc = client.get("/api/v2/doctor")
    assert doc.status_code == 200
    doc_json = doc.json()
    assert isinstance(doc_json["checks"], list) and len(doc_json["checks"]) >= 10
    assert "summary" in doc_json
    assert secret not in json.dumps(doc_json)

    plist_xml = generate_launchd_plist(python_exe="/usr/bin/python3", hour=22)
    assert "<string>nightly</string>" in plist_xml

    sched = TieredScheduler(db, load_config())
    assert sched.status()["auto_compile_nightly"] is True

    # 3. Full SQLite + Disk Incineration check for [2026-12-24, 2026-12-25], keeping 2026-12-26 intact!
    for day in ("2026-12-24", "2026-12-25", "2026-12-26"):
        _seed_day_bundle(db, day, sha=f"sha-{day}")
        compiler = FolioLLMCompiler(db=db, config=load_config())
        compiler.save_manual_folio(day, _sample_folio_payload(day, headline=f"隐私测试 {day}"))
        db.upsert_events(
            [
                TraceEvent(
                    event_id=f"ev-{day}",
                    source="codex",
                    kind="user_intent",
                    occurred_at=f"{day}T11:00:00+08:00",
                    day=day,
                    thread_id=f"th-{day}",
                    project="vortex-core",
                    cwd="/tmp/vortex-core",
                    title=f"SecretToken_{day.replace('-', '')}",
                    role="user",
                    excerpt=f"Sensitive trace payload for {day}",
                    source_ref=f"codex://{day}",
                )
            ]
        )
        db.replace_episodes(
            [
                IntentEpisode(
                    episode_id=f"ep-{day}",
                    day=day,
                    project="vortex-core",
                    title=f"Episode {day}",
                    started_at=f"{day}T10:00:00+08:00",
                    ended_at=f"{day}T12:00:00+08:00",
                    duration_minutes=120,
                )
            ],
            clear_all=False,
        )

    assert (get_bundles_dir() / "2026-12-24" / "manifest.json").exists()
    assert (get_folios_dir() / "2026-12-24.json").exists()
    assert (get_bundles_dir() / "2026-12-26" / "manifest.json").exists()
    assert (get_folios_dir() / "2026-12-26.json").exists()

    bad_inc = client.post(
        "/api/v2/privacy/incinerate",
        json={"start_day": "2026-12-26", "end_day": "2026-12-24"},
    )
    assert bad_inc.status_code == 400

    inc = client.post(
        "/api/v2/privacy/incinerate",
        json={
            "start_day": "2026-12-24",
            "end_day": "2026-12-25",
            "add_exclusion": True,
            "reason": "purge_sensitive_days",
        },
    )
    assert inc.status_code == 200
    res_inc = inc.json()
    assert res_inc["events_deleted"] == 2
    assert res_inc["episodes_deleted"] == 2
    assert res_inc["folios_deleted"] == 2
    assert res_inc["bundles_deleted"] == 2
    assert res_inc["files_deleted"] >= 4
    assert res_inc["exclusion_added"] is True

    # Both SQLite rows (including FTS5) AND disk directories/files for 24 & 25 are permanently gone!
    for purged_day in ("2026-12-24", "2026-12-25"):
        assert not (get_bundles_dir() / purged_day).exists()
        assert not (get_folios_dir() / f"{purged_day}.json").exists()
        assert db.get_folio_v2(purged_day) is None
        assert db.get_substrate_bundle(purged_day) is None
        assert db.search_fts(f"SecretToken_{purged_day.replace('-', '')}") == []
        assert db.search_folios_v2(query=purged_day) == []

    # Outside day 2026-12-26 remains completely intact on disk and in SQLite/FTS5!
    assert (get_bundles_dir() / "2026-12-26" / "manifest.json").exists()
    assert (get_folios_dir() / "2026-12-26.json").exists()
    assert db.get_folio_v2("2026-12-26") is not None
    assert len(db.search_folios_v2(query="2026-12-26")) == 1
    assert len(load_config().privacy_exclusions) == 1
