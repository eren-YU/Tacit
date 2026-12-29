"""P3, P4, and API v2.5-v3.2 contract tests.

Covers:
1. LLM structured extraction with mocked ``httpx.MockTransport`` (grounding filter,
   active-only ``duplicate_of`` / ``supersedes`` / ``resolved_open_loops``, and cache hit).
2. Offline / missing API key regex extraction fallback (``mode="fallback_regex"``).
3. Belief supersede and ``revert_supersede`` lifecycle with audit logging.
4. Semantic retrieval graceful degradation, ``rrf_fuse``, ``cosine_similarity``,
   and ``find_duplicate_candidates``.
5. Zero-network compound metrics (``compute_recurrence_stats``,
   ``compute_skill_usage``, ``compute_weekly_metrics``).
6. ``taste_memory`` alpha/beta 90-day half-life decay formula and feedback persistence.
7. FastAPI ``/api/v2`` end-to-end contracts via ``TestClient`` and ``EventBus`` pub/sub.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import math
import socket
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

# Import compiler first so cold import of tacit.knowledge.extractor -> tacit.llm.call
# does not hit the tacit.llm.call <-> tacit.folio.compiler circular import.
import tacit.folio.compiler  # noqa: F401
from tacit.api.app import create_app
from tacit.api.events import EventBus, format_sse_event
from tacit.core.config import EmbeddingConfig, GatewayConfig, LedgerConfig, TacitConfig, save_config
from tacit.core.db import TacitDB
from tacit.core.schemas import DeadEndBranch, IntentEpisode, TasteRule, TraceEvent
from tacit.council.taste_memory import (
    compute_decayed_weight,
    default_weight,
    record_taste_feedback,
)
from tacit.knowledge import extractor, semantic
from tacit.knowledge.extractor import EXTRACTION_PROMPT_VERSION, extract_knowledge_for_day
from tacit.knowledge.semantic import (
    SemanticIndex,
    cosine_similarity,
    find_duplicate_candidates,
    is_semantic_available,
    rrf_fuse,
)
from tacit.knowledge.store import KnowledgeStore
from tacit.ledger.hashing import day_root
from tacit.ledger.seal import record_bundle_revision, seal_due_days
from tacit.metrics.compound import (
    compute_recurrence_stats,
    compute_skill_usage,
    compute_weekly_metrics,
)

_LLM_ENV_KEYS = (
    "TACIT_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
)


@pytest.fixture(autouse=True)
def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate TACIT_HOME, HOME, and clear ambient LLM API keys for every test."""
    tacit_home = tmp_path / ".tacit"
    fake_home = tmp_path / "home"
    tacit_home.mkdir(parents=True, exist_ok=True)
    fake_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TACIT_HOME", str(tacit_home))
    monkeypatch.setenv("HOME", str(fake_home))
    for key in _LLM_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return tacit_home


def _make_db(tacit_home: Path) -> TacitDB:
    return TacitDB(tacit_home / "tacit.db")


def _make_llm_cfg() -> TacitConfig:
    return TacitConfig(
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url="https://mock-llm.example.invalid/v1",
            api_key="sk-fictional-test-key-000000",
            model_folio="mock-extractor-v1",
            timeout_seconds=15,
        ),
        embedding=EmbeddingConfig(provider="off"),
        ledger=LedgerConfig(git="off", sign="off", timestamp="off"),
    )


def _seed_day_events(db: TacitDB, day: str) -> list[TraceEvent]:
    events = [
        TraceEvent(
            event_id="ev-day-001",
            source="codex",
            kind="user_intent",
            occurred_at=f"{day}T09:00:00Z",
            day=day,
            thread_id="sess-alpha",
            project="demo-api",
            title="Investigate pgbouncer timeout",
            role="user",
            excerpt="Connection pool stalls under burst traffic; need bounded wait timeout.",
            source_ref="mock://codex/sess-alpha#L1",
            metadata={"tier": "B", "session_id": "sess-alpha"},
        ),
        TraceEvent(
            event_id="ev-day-002",
            source="codex",
            kind="tool_recovery",
            occurred_at=f"{day}T09:15:00Z",
            day=day,
            thread_id="sess-alpha",
            project="demo-api",
            title="Switched pool query_wait_timeout to 5s",
            role="tool",
            excerpt="Setting query_wait_timeout=5 resolved cascading worker retries.",
            source_ref="mock://codex/sess-alpha#L8",
            metadata={"tier": "B", "session_id": "sess-alpha"},
        ),
    ]
    db.upsert_events(events)
    return events


def _seed_episode(
    db: TacitDB,
    *,
    episode_id: str,
    day: str,
    started_at: str,
    project: str = "demo-api",
    title: str = "Pool timeout episode",
    dead_ends: list[DeadEndBranch] | None = None,
    invariant_learned: str = "",
    anchor_event_ids: list[str] | None = None,
) -> IntentEpisode:
    ep = IntentEpisode(
        episode_id=episode_id,
        day=day,
        project=project,
        title=title,
        started_at=started_at,
        ended_at=started_at,
        duration_minutes=10,
        sources=["codex"],
        anomaly_trigger="Synthetic anomaly",
        dead_ends=dead_ends or [],
        pivot_signal="Synthetic pivot",
        breakthrough_outcome="Resolved synthetic issue",
        invariant_learned=invariant_learned,
        anchor_event_ids=anchor_event_ids or ["ev-day-001"],
        event_count=2,
        failure_count=len(dead_ends or []),
        commit_count=0,
    )
    db.replace_episodes([ep])
    return ep


def _mock_chat_transport(payload: dict[str, Any], calls: list[httpx.Request]) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(payload, ensure_ascii=False),
                        }
                    }
                ]
            },
        )

    return httpx.MockTransport(_handler)


def _fetch_knowledge_rows(db: TacitDB) -> dict[str, dict[str, Any]]:
    with db._conn() as conn:
        rows = conn.execute("SELECT * FROM knowledge_items").fetchall()
    return {str(r["item_id"]): dict(r) for r in rows}


def _fetch_logs(db: TacitDB, item_id: str) -> list[dict[str, Any]]:
    with db._conn() as conn:
        rows = conn.execute(
            "SELECT op, actor, detail_json, at FROM knowledge_log WHERE item_id = ? ORDER BY id ASC",
            (item_id,),
        ).fetchall()
    return [
        {
            "op": str(r["op"]),
            "actor": str(r["actor"]),
            "detail": json.loads(r["detail_json"]),
            "at": str(r["at"]),
        }
        for r in rows
    ]


# ── 1 & 2. LLM Structured Extraction & Fallback ──────────────────────────────


def test_llm_extract_grounding_relations_and_cache(
    _isolate_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validates grounded extraction, active-only relations, and day_root caching."""
    # Route extractor through its built-in SQLite adapter to exercise duplicate_of /
    # supersedes / trigger_terms contracts independently of the KnowledgeStore mismatch.
    monkeypatch.setattr(
        extractor,
        "_load_knowledge_store",
        lambda db: (None, extractor._SqliteKnowledgeAdapter(db)),
    )

    db = _make_db(_isolate_env)
    store = KnowledgeStore(db)
    day = "2026-12-10"
    _seed_day_events(db, day)

    active_dup, _ = store.create_or_merge_item(
        kind="invariant",
        project="demo-api",
        title="Existing retry invariant",
        body="Original body.",
        trigger_terms="retry",
        status="active",
        confidence=0.7,
        origin="user",
        evidence_ids=["ev-seed-1"],
    )
    active_old, _ = store.create_or_merge_item(
        kind="decision",
        project="demo-api",
        title="Use 30s pool timeout",
        body="Old default timeout.",
        trigger_terms="timeout",
        status="active",
        confidence=0.8,
        origin="user",
        evidence_ids=["ev-seed-2"],
    )
    active_loop, _ = store.create_or_merge_item(
        kind="open_loop",
        project="demo-api",
        title="Confirm pgbouncer wait limit",
        body="Verify safe wait limit under burst load.",
        trigger_terms="pgbouncer",
        status="active",
        confidence=0.7,
        origin="user",
        evidence_ids=["ev-seed-3"],
    )
    inactive_item, _ = store.create_or_merge_item(
        kind="decision",
        project="demo-api",
        title="Archived pool setting",
        body="Inactive item should not be targeted.",
        trigger_terms="archived",
        status="archived",
        confidence=0.5,
        origin="user",
        evidence_ids=["ev-seed-4"],
    )

    extraction_payload = {
        "items": [
            {
                "kind": "invariant",
                "title": "Bound pgbouncer query_wait_timeout",
                "body": "Cap query_wait_timeout at 5 seconds to stop cascading retries.",
                "project": "demo-api",
                "trigger_terms": ["pgbouncer", "query_wait_timeout"],
                "evidence_ids": ["ev-day-002", "ev-nonexistent-999"],
                "confidence": 0.9,
                "duplicate_of": None,
                "supersedes": None,
                "reason": "Verified recovery event.",
            },
            {
                "kind": "dead_end",
                "title": "Hallucinated item with no valid evidence",
                "body": "Should be dropped because evidence does not intersect day events.",
                "project": "demo-api",
                "trigger_terms": ["ghost"],
                "evidence_ids": ["ev-missing-1", "ev-missing-2"],
                "confidence": 0.95,
                "duplicate_of": None,
                "supersedes": None,
                "reason": "Unverified.",
            },
            {
                "kind": "invariant",
                "title": "Variant wording of retry invariant",
                "body": "Extended body merged into active duplicate item.",
                "project": "demo-api",
                "trigger_terms": ["backoff"],
                "evidence_ids": ["ev-day-001"],
                "confidence": 0.85,
                "duplicate_of": active_dup["item_id"],
                "supersedes": None,
                "reason": "Matches active retry invariant.",
            },
            {
                "kind": "decision",
                "title": "Use 5s pool timeout",
                "body": "Replaced 30s pool timeout with 5s.",
                "project": "demo-api",
                "trigger_terms": ["pool", "5s"],
                "evidence_ids": ["ev-day-002"],
                "confidence": 0.92,
                "duplicate_of": None,
                "supersedes": active_old["item_id"],
                "reason": "Better tail latency.",
            },
            {
                "kind": "decision",
                "title": "Refers to inactive supersede and duplicate targets",
                "body": "Targets are not active, so this item must be created standalone.",
                "project": "demo-api",
                "trigger_terms": ["standalone"],
                "evidence_ids": ["ev-day-001"],
                "confidence": 0.5,
                "duplicate_of": inactive_item["item_id"],
                "supersedes": inactive_item["item_id"],
                "reason": "Must ignore inactive target IDs.",
            },
        ],
        "resolved_open_loops": [active_loop["item_id"], inactive_item["item_id"], "missing-loop-id"],
    }

    calls: list[httpx.Request] = []
    cfg = _make_llm_cfg()
    transport = _mock_chat_transport(extraction_payload, calls)

    first = asyncio.run(
        extract_knowledge_for_day(db, day, cfg=cfg, transport=transport, day_root="root-abc")
    )
    assert first["mode"] == "llm"
    assert first["cached"] is False
    assert first["created"] == 2
    assert first["merged"] == 1
    assert first["superseded"] == 1
    assert first["resolved"] == 1
    assert first["dropped_no_evidence"] == 1
    assert first["cache_key"] == f"kextract:{day}:root-abc:{EXTRACTION_PROMPT_VERSION}:mock-extractor-v1"
    assert len(calls) == 1

    rows = _fetch_knowledge_rows(db)
    titles = {r["title"] for r in rows.values()}
    assert "Hallucinated item with no valid evidence" not in titles
    assert "Bound pgbouncer query_wait_timeout" in titles
    assert "Refers to inactive supersede and duplicate targets" in titles

    # Low-confidence item stays candidate.
    standalone = next(r for r in rows.values() if r["title"].startswith("Refers to inactive"))
    assert standalone["status"] == "candidate"
    assert standalone["superseded_by"] == ""

    # Valid evidence filtered down to day-event intersection only.
    bound = next(r for r in rows.values() if r["title"] == "Bound pgbouncer query_wait_timeout")
    assert json.loads(bound["evidence_json"]) == ["ev-day-002"]

    # Active duplicate merged.
    dup_row = rows[active_dup["item_id"]]
    assert "ev-day-001" in json.loads(dup_row["evidence_json"])
    assert "backoff" in dup_row["trigger_terms"]

    # Active supersede transitioned old -> superseded pointing at new item.
    old_row = rows[active_old["item_id"]]
    new_row = next(r for r in rows.values() if r["title"] == "Use 5s pool timeout")
    assert old_row["status"] == "superseded"
    assert old_row["superseded_by"] == new_row["item_id"]

    # Active open loop resolved; inactive item untouched.
    assert rows[active_loop["item_id"]]["status"] == "resolved"
    assert rows[inactive_item["item_id"]]["status"] == "archived"

    # Second call with same day_root hits cache and makes zero HTTP calls.
    second = asyncio.run(
        extract_knowledge_for_day(db, day, cfg=cfg, transport=transport, day_root="root-abc")
    )
    assert second["mode"] == "llm"
    assert second["cached"] is True
    assert second["cache_key"] == first["cache_key"]
    assert len(calls) == 1


def test_llm_extract_direct_store_empty_triggers_and_resolve_loop(_isolate_env: Path) -> None:
    """Exercises real KnowledgeStore wiring for trigger_terms=[], open_loop resolution, and cache."""
    db = _make_db(_isolate_env)
    store = KnowledgeStore(db)
    day = "2026-12-11"
    _seed_day_events(db, day)

    loop_item, _ = store.create_or_merge_item(
        kind="open_loop",
        project="demo-api",
        title="Verify timeout setting",
        body="Pending verification.",
        trigger_terms="timeout",
        status="active",
        confidence=0.7,
        origin="user",
        evidence_ids=["ev-seed-loop"],
    )

    payload = {
        "items": [
            {
                "kind": "invariant",
                "title": "Keep bounded wait timeout",
                "body": "Always cap pool wait timeout.",
                "project": "demo-api",
                "trigger_terms": [],
                "evidence_ids": ["ev-day-002"],
                "confidence": 0.85,
                "duplicate_of": None,
                "supersedes": None,
                "reason": "Direct store integration check.",
            }
        ],
        "resolved_open_loops": [loop_item["item_id"]],
    }
    calls: list[httpx.Request] = []
    cfg = _make_llm_cfg()
    transport = _mock_chat_transport(payload, calls)

    res1 = asyncio.run(
        extract_knowledge_for_day(db, day, cfg=cfg, transport=transport, day_root="root-direct")
    )
    assert res1["mode"] == "llm"
    assert res1["cached"] is False
    assert res1["created"] == 1
    assert res1["resolved"] == 1
    assert len(calls) == 1

    reloaded_loop = store.get_item(loop_item["item_id"])
    assert reloaded_loop is not None
    assert reloaded_loop["status"] == "resolved"

    res2 = asyncio.run(
        extract_knowledge_for_day(db, day, cfg=cfg, transport=transport, day_root="root-direct")
    )
    assert res2["cached"] is True
    assert len(calls) == 1


def test_extraction_fallback_without_api_key(
    _isolate_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When no API key is configured, returns mode='fallback_regex' cleanly without raising."""
    db = _make_db(_isolate_env)
    day = "2026-12-12"
    no_key_cfg = TacitConfig(
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url="https://remote-llm.example.invalid/v1",
            api_key="",
        )
    )

    # Empty day passes cleanly even without patching _load_knowledge_store.
    empty_res = asyncio.run(extract_knowledge_for_day(db, day, cfg=no_key_cfg))
    assert empty_res["mode"] == "fallback_regex"
    assert empty_res["cached"] is False
    assert empty_res["created"] == 0

    # With episodes and open-loop events via built-in SQLite adapter.
    monkeypatch.setattr(
        extractor,
        "_load_knowledge_store",
        lambda d: (None, extractor._SqliteKnowledgeAdapter(d)),
    )
    db.upsert_events(
        [
            TraceEvent(
                event_id="ev-fb-1",
                source="codex",
                kind="user_intent",
                occurred_at=f"{day}T10:00:00Z",
                day=day,
                project="demo-api",
                title="TODO follow-up on retry backoff",
                excerpt="Follow-up needed for retry jitter tuning.",
                source_ref="mock://fb#1",
            )
        ]
    )
    _seed_episode(
        db,
        episode_id="ep-fb-1",
        day=day,
        started_at=f"{day}T10:05:00Z",
        title="Cache flush incident",
        dead_ends=[
            DeadEndBranch(
                hypothesis="Flush entire cache on deploy",
                failure_signal="latency spike",
                why_falsified="Cold misses overwhelmed database",
                anchor_event_ids=["ev-fb-1"],
            )
        ],
        invariant_learned="Warm cache keys gradually during rollout",
        anchor_event_ids=["ev-fb-1"],
    )

    fb_res = asyncio.run(extract_knowledge_for_day(db, day, cfg=no_key_cfg))
    assert fb_res["mode"] == "fallback_regex"
    assert fb_res["cached"] is False
    assert fb_res["created"] >= 2
    rows = _fetch_knowledge_rows(db)
    assert all(r["status"] == "candidate" for r in rows.values())
    assert all(math.isclose(float(r["confidence"]), 0.4, abs_tol=1e-6) for r in rows.values())


@pytest.mark.xfail(
    strict=True,
    reason="Production bug: tacit/llm/call.py <-> tacit/folio/compiler.py circular import on cold import",
)
def test_cold_import_extractor_circular_import() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", "import tacit.knowledge.extractor"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Production bug: extractor.py passes trigger_terms as list[str] while "
        "KnowledgeStore.create_or_merge_item expects str"
    ),
)
def test_extractor_real_store_trigger_terms_mismatch(_isolate_env: Path) -> None:
    db = _make_db(_isolate_env)
    day = "2026-12-13"
    _seed_day_events(db, day)
    payload = {
        "items": [
            {
                "kind": "invariant",
                "title": "Trigger terms type check",
                "body": "Body text.",
                "project": "demo-api",
                "trigger_terms": ["pool"],
                "evidence_ids": ["ev-day-001"],
                "confidence": 0.9,
            }
        ],
        "resolved_open_loops": [],
    }
    calls: list[httpx.Request] = []
    asyncio.run(
        extract_knowledge_for_day(
            db,
            day,
            cfg=_make_llm_cfg(),
            transport=_mock_chat_transport(payload, calls),
            day_root="root-mismatch-1",
        )
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Production bug: extractor._apply_supersede passes old_item_id/payload kwargs "
        "to KnowledgeStore.supersede_item(old_id, new_id)"
    ),
)
def test_extractor_real_store_supersede_mismatch(_isolate_env: Path) -> None:
    db = _make_db(_isolate_env)
    store = KnowledgeStore(db)
    day = "2026-12-14"
    _seed_day_events(db, day)
    old_item, _ = store.create_or_merge_item(
        kind="decision",
        project="demo-api",
        title="Legacy timeout",
        body="Old timeout.",
        status="active",
        confidence=0.8,
        origin="user",
        evidence_ids=["ev-seed-old"],
    )
    payload = {
        "items": [
            {
                "kind": "decision",
                "title": "Updated timeout",
                "body": "New timeout.",
                "project": "demo-api",
                "trigger_terms": [],
                "evidence_ids": ["ev-day-002"],
                "confidence": 0.9,
                "supersedes": old_item["item_id"],
            }
        ],
        "resolved_open_loops": [],
    }
    calls: list[httpx.Request] = []
    asyncio.run(
        extract_knowledge_for_day(
            db,
            day,
            cfg=_make_llm_cfg(),
            transport=_mock_chat_transport(payload, calls),
            day_root="root-mismatch-2",
        )
    )


# ── 3. Belief Supersede & revert_supersede ────────────────────────────────────


def test_belief_supersede_and_revert_supersede(_isolate_env: Path) -> None:
    db = _make_db(_isolate_env)
    store = KnowledgeStore(db)

    old_item, act_old = store.create_or_merge_item(
        kind="decision",
        project="demo-api",
        title="Retry immediately on 503",
        body="Initial naive retry rule.",
        status="active",
        confidence=0.8,
        origin="user",
        evidence_ids=["ev-1"],
    )
    new_item, act_new = store.create_or_merge_item(
        kind="decision",
        project="demo-api",
        title="Retry with exponential jitter on 503",
        body="Backoff prevents thundering herd.",
        status="active",
        confidence=0.9,
        origin="user",
        evidence_ids=["ev-2"],
    )
    assert act_old == "created"
    assert act_new == "created"

    with pytest.raises(ValueError, match="cannot supersede itself"):
        store.supersede_item(old_item["item_id"], old_item["item_id"])

    sup = store.supersede_item(
        old_item["item_id"],
        new_item["item_id"],
        reason="Load test showed jitter reduces peak error rate.",
        actor="user",
    )
    assert sup is not None
    assert sup["status"] == "superseded"
    assert sup["superseded_by"] == new_item["item_id"]
    assert sup["valid_to"] != ""

    reverted = store.revert_supersede(old_item["item_id"], actor="reviewer")
    assert reverted is not None
    assert reverted["status"] == "active"
    assert reverted["superseded_by"] == ""
    assert reverted["valid_to"] == ""

    logs = _fetch_logs(db, old_item["item_id"])
    ops = [entry["op"] for entry in logs]
    assert "supersede" in ops
    assert ops[-1] == "edit"
    assert logs[-1]["actor"] == "reviewer"
    assert logs[-1]["detail"]["reverted_supersede"] is True
    assert logs[-1]["detail"]["from"] == "superseded"
    assert logs[-1]["detail"]["to"] == "active"
    assert logs[-1]["detail"]["previous_superseded_by"] == new_item["item_id"]


# ── 4. Semantic Retrieval Degradation, RRF, Cosine, Duplicates ───────────────


def test_semantic_graceful_degradation_and_math(
    _isolate_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _make_db(_isolate_env)

    # Off config never raises.
    off_status = is_semantic_available(EmbeddingConfig(provider="off"))
    assert off_status["enabled"] is False
    assert off_status["provider"] == "off"

    # Auto config without keys/sqlite-vec degrades cleanly.
    auto_status = is_semantic_available(TacitConfig(embedding=EmbeddingConfig(provider="auto")))
    assert isinstance(auto_status, dict)
    assert auto_status["enabled"] is False
    assert isinstance(auto_status["reason"], str)

    # Even if sqlite_vec import or load_config raises unexpectedly, never raises.
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("simulated import failure")

    monkeypatch.setattr(importlib, "import_module", _boom)
    monkeypatch.setattr(semantic, "load_config", _boom)
    safe_status = is_semantic_available()
    assert safe_status["enabled"] is False
    assert safe_status["sqlite_vec"] is False

    # SemanticIndex degrades to FTS-only in hybrid_search.
    idx = SemanticIndex(db, EmbeddingConfig(provider="off"))
    assert idx.search("pgbouncer") == []
    assert idx.find_duplicates() == []
    fused_fallback = idx.hybrid_search("pgbouncer", ["k-a", "k-b"], limit=5)
    assert [pair[0] for pair in fused_fallback] == ["k-a", "k-b"]

    # Deterministic rrf_fuse ranking and duplicate handling.
    fused = rrf_fuse(["id-a", "id-b", "id-a", "id-c"], ["id-b", "id-d", "id-a"], k=60)
    score_map = dict(fused)
    assert math.isclose(score_map["id-a"], 1.0 / 61 + 1.0 / 63, rel_tol=1e-12)
    assert math.isclose(score_map["id-b"], 1.0 / 62 + 1.0 / 61, rel_tol=1e-12)
    assert math.isclose(score_map["id-c"], 1.0 / 63, rel_tol=1e-12)
    assert math.isclose(score_map["id-d"], 1.0 / 62, rel_tol=1e-12)
    # id-b (1/62 + 1/61) outranks id-a (1/61 + 1/63); both outrank single-list entries.
    assert fused[0][0] == "id-b"
    assert fused[1][0] == "id-a"
    assert fused[2][0] == "id-d"
    assert fused[3][0] == "id-c"
    # Exact ties break deterministically by item_id ascending.
    tied = rrf_fuse(["id-z", "id-a"], ["id-a", "id-z"], k=60)
    assert [pair[0] for pair in tied] == ["id-a", "id-z"]

    # Cosine similarity properties and edge cases.
    assert math.isclose(cosine_similarity([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]), 1.0, abs_tol=1e-9)
    assert math.isclose(cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0, abs_tol=1e-9)
    assert math.isclose(cosine_similarity([1.0, 0.0], [-1.0, 0.0]), -1.0, abs_tol=1e-9)
    assert cosine_similarity([0.0, 0.0], [1.0, 2.0]) == 0.0
    assert cosine_similarity([1.0, 2.0], [1.0]) == 0.0
    assert cosine_similarity([], []) == 0.0

    # Near-duplicate detection with threshold=0.92.
    embeddings = {
        "k1": [1.0, 0.0, 0.0],
        "k2": [0.99, 0.141, 0.0],  # cos ~ 0.9900 >= 0.92
        "k3": [0.94, 0.341, 0.0],  # cos ~ 0.9400 >= 0.92
        "k4": [0.0, 1.0, 0.0],     # orthogonal
    }
    dups = find_duplicate_candidates(embeddings, threshold=0.92)
    pairs = [(a, b) for a, b, _ in dups]
    assert ("k1", "k2") in pairs
    assert ("k1", "k3") in pairs
    assert ("k2", "k3") in pairs
    assert all("k4" not in (a, b) for a, b, _ in dups)
    # Sorted descending by similarity.
    sims = [sim for _, _, sim in dups]
    assert sims == sorted(sims, reverse=True)
    assert all(sim >= 0.92 for sim in sims)


# ── 5. Zero-Network Compound Metrics ──────────────────────────────────────────


def test_compound_metrics_zero_network(
    _isolate_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _deny_network(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Network access forbidden in compound metrics tests")

    monkeypatch.setattr(socket, "create_connection", _deny_network)

    db = _make_db(_isolate_env)
    store = KnowledgeStore(db)

    dead_end, _ = store.create_or_merge_item(
        kind="dead_end",
        project="demo-api",
        title="Unbounded pool wait causes timeout",
        body="Never leave pool wait timeout unbounded.",
        trigger_terms="pool_timeout",
        status="active",
        confidence=0.9,
        origin="user",
        evidence_ids=["ev-de-1"],
    )

    # Synthetic 3 before hooks -> 0 after hooks.
    hook_cutover = "2026-12-07T00:00:00Z"
    for idx, day in enumerate(("2026-12-01", "2026-12-03", "2026-12-05"), start=1):
        _seed_episode(
            db,
            episode_id=f"ep-pre-{idx}",
            day=day,
            started_at=f"{day}T12:00:00Z",
            project="demo-api",
            title=f"Pre-hook failure {idx}",
            dead_ends=[
                DeadEndBranch(
                    hypothesis="Increase retry count",
                    failure_signal=f"pool_timeout occurred on attempt {idx}",
                    why_falsified="Worsened queue saturation",
                )
            ],
        )
    # Post-hook episode does NOT repeat the dead end.
    _seed_episode(
        db,
        episode_id="ep-post-1",
        day="2026-12-09",
        started_at="2026-12-09T12:00:00Z",
        project="demo-api",
        title="Post-hook clean run",
        dead_ends=[],
    )

    rec_stats = compute_recurrence_stats(
        db,
        window_start="2026-12-01",
        window_end="2026-12-13",
        hook_enabled_at=hook_cutover,
    )
    assert rec_stats["total_recurrences"] == 3
    assert rec_stats["before_hooks"] == 3
    assert rec_stats["after_hooks"] == 0
    item_rec = next(x for x in rec_stats["per_item"] if x["item_id"] == dead_end["item_id"])
    assert item_rec["before_hooks"] == 3
    assert item_rec["after_hooks"] == 0
    assert len(item_rec["before_episode_ids"]) == 3
    assert item_rec["after_episode_ids"] == []

    # Skill usage: stale skill unused for >= 30 days flagged suggest_archive=True.
    now_utc = datetime.now(timezone.utc).replace(microsecond=0)
    stale_shipped = (now_utc - timedelta(days=50)).isoformat().replace("+00:00", "Z")
    stale_last_inv = (now_utc - timedelta(days=40)).isoformat().replace("+00:00", "Z")
    active_inv_1 = (now_utc - timedelta(days=5)).isoformat().replace("+00:00", "Z")
    active_inv_2 = (now_utc - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO shipped_skills (slug, proposal_id, paths_json, content_digest, shipped_at) VALUES (?, ?, ?, ?, ?)",
            ("stale-skill", "prop-1", "[]", "dig-1", stale_shipped),
        )
        conn.execute(
            "INSERT INTO shipped_skills (slug, proposal_id, paths_json, content_digest, shipped_at) VALUES (?, ?, ?, ?, ?)",
            ("active-skill", "prop-2", "[]", "dig-2", stale_shipped),
        )

    db.upsert_events(
        [
            TraceEvent(
                event_id="ev-sk-old",
                source="claude_code",
                kind="skill_invoked",
                occurred_at=stale_last_inv,
                day=stale_last_inv[:10],
                project="demo-api",
                title="Used stale skill",
                excerpt="stale-skill invoked",
                source_ref="mock://sk/1",
                metadata={"skill_slug": "stale-skill"},
            ),
            TraceEvent(
                event_id="ev-sk-new-1",
                source="claude_code",
                kind="skill_invoked",
                occurred_at=active_inv_1,
                day=active_inv_1[:10],
                project="demo-api",
                title="Used active skill 1",
                excerpt="active-skill invoked",
                source_ref="mock://sk/2",
                metadata={"skill_slug": "active-skill"},
            ),
            TraceEvent(
                event_id="ev-sk-new-2",
                source="claude_code",
                kind="skill_invoked",
                occurred_at=active_inv_2,
                day=active_inv_2[:10],
                project="demo-api",
                title="Used active skill 2",
                excerpt="active-skill invoked",
                source_ref="mock://sk/3",
                metadata={"skill_slug": "active-skill"},
            ),
            # Two AI sessions in ISO week 2026-W50 (2026-12-07..2026-12-13).
            TraceEvent(
                event_id="ev-w50-s1",
                source="codex",
                kind="user_intent",
                occurred_at="2026-12-08T09:00:00Z",
                day="2026-12-08",
                thread_id="sess-w50-1",
                project="demo-api",
                title="Check pool config",
                excerpt="Inspect pool config.",
                source_ref="mock://w50/1",
            ),
            TraceEvent(
                event_id="ev-w50-s2",
                source="claude_code",
                kind="user_intent",
                occurred_at="2026-12-10T10:00:00Z",
                day="2026-12-10",
                thread_id="sess-w50-2",
                project="demo-api",
                title="Review retry logic",
                excerpt="Inspect retry logic.",
                source_ref="mock://w50/2",
            ),
        ]
    )

    skills = {s["slug"]: s for s in compute_skill_usage(db, days=30)}
    assert skills["stale-skill"]["suggest_archive"] is True
    assert skills["stale-skill"]["invocations"] == 0
    assert skills["stale-skill"]["invocations_total"] == 1
    assert skills["stale-skill"]["days_since_last_use"] >= 30
    assert skills["active-skill"]["suggest_archive"] is False
    assert skills["active-skill"]["invocations"] == 2
    assert skills["active-skill"]["invocations_total"] == 2

    # Weekly metrics matching injection_log and knowledge_items in 2026-W50.
    inv_w50, _ = store.create_or_merge_item(
        kind="invariant",
        project="demo-api",
        title="Cap retries at 3",
        body="Keep retry budget tight.",
        status="active",
        confidence=0.85,
        origin="user",
    )
    cand_w50, _ = store.create_or_merge_item(
        kind="decision",
        project="demo-api",
        title="Candidate caching rule",
        body="Needs review.",
        status="candidate",
        confidence=0.5,
        origin="user",
    )
    sup_w50, _ = store.create_or_merge_item(
        kind="decision",
        project="demo-api",
        title="Deprecated timeout rule",
        body="Replaced in W50.",
        status="superseded",
        confidence=0.6,
        origin="user",
    )
    with db._conn() as conn:
        conn.execute(
            "UPDATE knowledge_items SET recorded_at = '2026-12-08T11:00:00Z' WHERE item_id = ?",
            (inv_w50["item_id"],),
        )
        conn.execute(
            "UPDATE knowledge_items SET recorded_at = '2026-12-01T11:00:00Z' WHERE item_id = ?",
            (dead_end["item_id"],),
        )
        conn.execute(
            "UPDATE knowledge_items SET valid_to = '2026-12-09', updated_at = '2026-12-09T10:00:00Z' WHERE item_id = ?",
            (sup_w50["item_id"],),
        )
        conn.execute(
            "INSERT INTO injection_log (at, agent, session_id, event, project, item_ids, chars, latency_ms, decision, feedback_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "2026-12-08T09:00:05Z",
                "codex",
                "sess-w50-1",
                "session-start",
                "demo-api",
                json.dumps([dead_end["item_id"]]),
                180,
                12,
                "inject",
                json.dumps({"referenced": True, "verdict": "helpful"}),
            ),
        )
        conn.execute(
            "INSERT INTO injection_log (at, agent, session_id, event, project, item_ids, chars, latency_ms, decision, feedback_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "2026-12-10T10:00:02Z",
                "claude",
                "sess-w50-2",
                "session-start",
                "demo-api",
                "[]",
                0,
                4,
                "skip",
                "{}",
            ),
        )

    assert cand_w50["status"] == "candidate"
    weekly = compute_weekly_metrics(db, week="2026-W50")
    assert weekly["week"] == "2026-W50"
    assert weekly["start_day"] == "2026-12-07"
    assert weekly["end_day"] == "2026-12-13"
    assert weekly["injections"] == 1
    assert weekly["sessions_covered"] == 1
    assert weekly["total_sessions"] == 2
    assert weekly["coverage_rate"] == 0.5
    assert weekly["referenced"] == 1
    assert weekly["reference_rate"] == 1.0
    assert weekly["helpful"] == 1
    assert weekly["helpful_rate"] == 1.0
    assert weekly["avoided_recurrences"] == 1
    assert weekly["avoided_item_ids"] == [dead_end["item_id"]]
    assert weekly["total_recurrences"] == 0
    assert weekly["new_invariants"] == 1
    assert weekly["candidates"] == 1
    assert weekly["active_total"] == 2
    assert weekly["superseded_this_week"] == 1
    rec_entry = next(x for x in weekly["recurrence_items"] if x["item_id"] == dead_end["item_id"])
    assert rec_entry["avoided"] is True
    assert rec_entry["historical_recurrences"] == 3
    assert len(rec_entry["injection_log_ids"]) == 1


# ── 6. taste_memory alpha/beta 90-day half-life decay ────────────────────────


def test_taste_memory_alpha_beta_decay_formula(_isolate_env: Path) -> None:
    now = datetime(2026, 12, 29, 0, 0, 0, tzinfo=timezone.utc)
    day0 = now.isoformat().replace("+00:00", "Z")
    day90 = (now - timedelta(days=90)).isoformat().replace("+00:00", "Z")
    day180 = (now - timedelta(days=180)).isoformat().replace("+00:00", "Z")

    for kind, expected_base in (
        ("hard_ban", 2.5),
        ("dismiss_rule", 1.5),
        ("tone_preference", 1.2),
        ("accept_pattern", 1.0),
    ):
        assert default_weight(kind) == expected_base
        w0 = compute_decayed_weight(kind, accept_count=3, dismiss_count=1, created_at=day0, now=now)
        expected_w0 = round(expected_base * (3 / 4) * (0.5 ** (0 / 90)), 4)
        assert w0 == expected_w0

    # Strictly decreases with more dismisses (higher beta).
    w_d1 = compute_decayed_weight("dismiss_rule", 2, 1, day0, now=now)
    w_d3 = compute_decayed_weight("dismiss_rule", 2, 3, day0, now=now)
    w_d6 = compute_decayed_weight("dismiss_rule", 2, 6, day0, now=now)
    assert w_d1 > w_d3 > w_d6

    # Strictly halves every 90 days.
    w_age0 = compute_decayed_weight("hard_ban", 4, 1, day0, now=now)
    w_age90 = compute_decayed_weight("hard_ban", 4, 1, day90, now=now)
    w_age180 = compute_decayed_weight("hard_ban", 4, 1, day180, now=now)
    assert math.isclose(w_age90, round(2.5 * (4 / 5) * 0.5, 4), abs_tol=1e-4)
    assert math.isclose(w_age180, round(2.5 * (4 / 5) * 0.25, 4), abs_tol=1e-4)
    assert w_age0 > w_age90 > w_age180

    # Zero counts fall back to neutral 0.5 ratio.
    assert compute_decayed_weight("accept_pattern", 0, 0, day0, now=now) == 0.5

    # Persistence via record_taste_feedback updates counters and decayed weight.
    db = _make_db(_isolate_env)
    rule = TasteRule(
        rule_id="tr-decay-1",
        kind="dismiss_rule",
        rule_text="Avoid vague advice without metrics.",
        source_proposal_id="prop-1",
        weight=1.5,
        active=True,
        created_at=day90,
    )
    db.upsert_taste_rule(rule)

    res_dismiss = record_taste_feedback(db, "tr-decay-1", accepted=False, now=now)
    assert res_dismiss is not None
    # Initial defaults are accept_count=1, dismiss_count=1 -> after dismiss: 1, 2.
    assert res_dismiss["accept_count"] == 1
    assert res_dismiss["dismiss_count"] == 2
    expected_after_dismiss = round(1.5 * (1 / 3) * 0.5, 4)
    assert res_dismiss["decayed_weight"] == expected_after_dismiss
    assert res_dismiss["weight"] == expected_after_dismiss

    res_accept = record_taste_feedback(db, "tr-decay-1", accepted=True, now=now)
    assert res_accept is not None
    assert res_accept["accept_count"] == 2
    assert res_accept["dismiss_count"] == 2
    assert res_accept["decayed_weight"] == round(1.5 * (2 / 4) * 0.5, 4)
    assert res_accept["weight"] > res_dismiss["weight"]
    assert record_taste_feedback(db, "nonexistent-rule", accepted=True, now=now) is None


# ── 7. FastAPI /api/v2 E2E & EventBus Asyncio Pub/Sub ─────────────────────────


def _folio_payload(day: str, headline: str, title: str, evidence_id: str) -> dict[str, Any]:
    return {
        "id": day,
        "headline": headline,
        "dayThesis": f"Thesis for {headline}",
        "dayOverview": f"Overview covering pgbouncer verification for {headline}.",
        "spectrum": [[0, 100, "INFRA", 1.0]],
        "tiles": [
            {
                "id": "tile-1",
                "track": "INFRA",
                "title": title,
                "summary": "Configured pgbouncer query_wait_timeout safely.",
                "gfx": "gates",
                "evidenceIds": [evidence_id],
                "narrative": ["Diagnosed pgbouncer stalls and bounded wait timeout."],
            }
        ],
    }


def test_api_v2_end_to_end_contracts(
    _isolate_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _deny_network(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("External network calls forbidden in /api/v2 E2E test")

    monkeypatch.setattr(socket, "create_connection", _deny_network)

    save_config(
        TacitConfig(
            gateway=GatewayConfig(provider="offline"),
            embedding=EmbeddingConfig(provider="off"),
            ledger=LedgerConfig(git="off", sign="off", timestamp="off", seal_after_days=2),
        )
    )
    app = create_app(db_path=_isolate_env / "tacit.db", serve_static=False)
    db: TacitDB = app.state.db

    with TestClient(app) as client:
        # /api/v2/state
        state_resp = client.get("/api/v2/state")
        assert state_resp.status_code == 200
        state = state_resp.json()
        for key in ("version", "ledger", "knowledge_candidates", "semantic_enabled", "hooks_installed"):
            assert key in state
        assert isinstance(state["version"], str) and state["version"]
        assert state["semantic_enabled"] is False
        assert state["hooks_installed"] is False

        # /api/v2/knowledge CRUD + filters + Chinese trigram/LIKE search
        k_zh_resp = client.post(
            "/api/v2/knowledge",
            json={
                "kind": "invariant",
                "title": "限制数据库连接池等待超时",
                "body": "在 pgbouncer 配置中将 query_wait_timeout 设为 5 秒，避免缓存雪崩。",
                "project": "demo-api",
                "trigger_terms": "pgbouncer 数据库连接池 缓存",
                "status": "active",
                "confidence": 0.9,
                "valid_from": "2026-12-08",
                "evidence_ids": ["ev-api-1"],
            },
        )
        assert k_zh_resp.status_code == 200
        k_zh = k_zh_resp.json()["item"]
        k_zh_id = k_zh["item_id"]

        k_cand1 = client.post(
            "/api/v2/knowledge",
            json={
                "kind": "dead_end",
                "title": "Unlimited retry loop saturates queue",
                "body": "Retrying immediately caused cascade failures in demo-api.",
                "project": "demo-api",
                "trigger_terms": "retry_loop pgbouncer",
                "status": "candidate",
                "confidence": 0.5,
                "valid_from": "2026-12-08",
            },
        ).json()["item"]
        k_cand2 = client.post(
            "/api/v2/knowledge",
            json={
                "kind": "decision",
                "title": "Obsolete polling strategy",
                "body": "Rejected during batch review.",
                "project": "widget-service",
                "trigger_terms": "polling",
                "status": "candidate",
                "confidence": 0.4,
                "valid_from": "2026-12-08",
            },
        ).json()["item"]
        k_new = client.post(
            "/api/v2/knowledge",
            json={
                "kind": "invariant",
                "title": "Use bounded exponential retry backoff",
                "body": "Replacement rule with jitter.",
                "project": "demo-api",
                "trigger_terms": "backoff",
                "status": "active",
                "confidence": 0.95,
                "valid_from": "2026-12-09",
            },
        ).json()["item"]

        # Verify state reflects candidate count.
        assert client.get("/api/v2/state").json()["knowledge_candidates"] == 2

        # GET single + filter
        get_one = client.get(f"/api/v2/knowledge/{k_zh_id}")
        assert get_one.status_code == 200
        assert get_one.json()["item"]["item_id"] == k_zh_id
        assert "relations" in get_one.json()["item"]

        filtered = client.get("/api/v2/knowledge", params={"status": "active", "kind": "invariant", "project": "demo-api"})
        assert filtered.status_code == 200
        assert {it["item_id"] for it in filtered.json()["items"]} == {k_zh_id, k_new["item_id"]}

        # Chinese trigram FTS5 search (>= 3 CJK chars) and LIKE fallback (< 3 CJK chars).
        zh_trigram = client.get("/api/v2/knowledge", params={"q": "数据库连接池"})
        assert zh_trigram.status_code == 200
        assert any(it["item_id"] == k_zh_id for it in zh_trigram.json()["items"])

        zh_like = client.get("/api/v2/knowledge", params={"q": "缓存"})
        assert zh_like.status_code == 200
        assert any(it["item_id"] == k_zh_id for it in zh_like.json()["items"])

        # Batch confirm & reject.
        batch_confirm = client.post(
            "/api/v2/knowledge/batch",
            json={"ids": [k_cand1["item_id"]], "action": "confirm"},
        )
        assert batch_confirm.status_code == 200
        assert batch_confirm.json()["status"] == "active"
        assert batch_confirm.json()["count"] == 1

        batch_reject = client.post(
            "/api/v2/knowledge/batch",
            json={"ids": [k_cand2["item_id"]], "action": "reject"},
        )
        assert batch_reject.status_code == 200
        assert batch_reject.json()["status"] == "archived"
        assert batch_reject.json()["count"] == 1

        # Supersede via PATCH, verify timeline, then revert-supersede.
        sup_resp = client.patch(
            f"/api/v2/knowledge/{k_cand1['item_id']}",
            json={
                "status": "superseded",
                "superseded_by": k_new["item_id"],
                "reason": "Replaced by jittered backoff invariant.",
            },
        )
        assert sup_resp.status_code == 200
        assert sup_resp.json()["item"]["status"] == "superseded"
        assert sup_resp.json()["item"]["superseded_by"] == k_new["item_id"]

        tl_resp = client.get("/api/v2/knowledge/timeline")
        assert tl_resp.status_code == 200
        tl_ids = {it["item_id"] for it in tl_resp.json()["items"]}
        assert k_cand1["item_id"] in tl_ids

        rev_resp = client.post(f"/api/v2/knowledge/{k_cand1['item_id']}/revert-supersede")
        assert rev_resp.status_code == 200
        assert rev_resp.json()["item"]["status"] == "active"
        assert rev_resp.json()["item"]["superseded_by"] == ""
        assert rev_resp.json()["item"]["valid_to"] == ""

        # Seed event + bundle + ledger revision for /search, /tracks/used, /ledger/*, /folios/*/revisions & /restore
        day = "2026-12-08"
        ev = TraceEvent(
            event_id="ev-api-1",
            source="codex",
            kind="tool_recovery",
            occurred_at=f"{day}T11:00:00Z",
            day=day,
            thread_id="sess-api-1",
            project="demo-api",
            title="Stabilized pgbouncer pool",
            role="tool",
            excerpt="Fixed pgbouncer timeout regression under burst traffic.",
            source_ref="mock://api/1",
        )
        db.upsert_events([ev])
        bundle_tiers = {"A": [], "B": [ev.model_dump()], "C": []}
        root_hex = day_root(day, bundle_tiers, {}, [])
        manifest = {
            "schema": "TacitBundleV2",
            "day": day,
            "day_root": root_hex,
            "spectrum": [[0, 60, "INFRA", 1.0], [60, 100, "QUALITY", 0.5]],
            "total_clean_events": 1,
        }
        bundles_dir = _isolate_env / "bundles" / day
        bundles_dir.mkdir(parents=True, exist_ok=True)
        (bundles_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (bundles_dir / "proofs.json").write_text("[]", encoding="utf-8")
        (bundles_dir / "decisions.json").write_text(json.dumps([ev.model_dump()]), encoding="utf-8")
        (bundles_dir / "open_leads.json").write_text("[]", encoding="utf-8")
        (bundles_dir / "filtered.json").write_text("[]", encoding="utf-8")
        db.upsert_substrate_bundle(day, root_hex, manifest, f"{day}T12:00:00Z")
        record_bundle_revision(
            db,
            day=day,
            day_root_hex=root_hex,
            op="build",
            state="settling",
            counts={"A": 0, "B": 1, "C": 0, "filtered": 0},
            diff_summary={},
            tiers=bundle_tiers,
            filtered_records=[],
            cfg=LedgerConfig(git="off", sign="off", timestamp="off"),
            commit_ledger_entry=False,
        )

        # Save two folio revisions via PUT /api/v2/folios/{day}, then list & restore v1.
        put_v1 = client.put(
            f"/api/v2/folios/{day}",
            json=_folio_payload(day, "Revision One Headline", "Pool Timeout V1", "ev-api-1"),
        )
        assert put_v1.status_code == 200
        v1_rev = put_v1.json()["folio"]["headRev"]
        assert v1_rev

        put_v2 = client.put(
            f"/api/v2/folios/{day}",
            json=_folio_payload(day, "Revision Two Headline", "Pool Timeout V2", "ev-api-1"),
        )
        assert put_v2.status_code == 200
        v2_rev = put_v2.json()["folio"]["headRev"]
        assert v2_rev and v2_rev != v1_rev

        revs_resp = client.get(f"/api/v2/folios/{day}/revisions")
        assert revs_resp.status_code == 200
        rev_list = revs_resp.json()["revisions"]
        assert len(rev_list) == 2
        assert rev_list[0]["is_head"] is True

        restore_resp = client.post(f"/api/v2/folios/{day}/restore", json={"rev_id": v1_rev})
        assert restore_resp.status_code == 200
        assert restore_resp.json()["restored_from"] == v1_rev
        assert restore_resp.json()["folio"]["headline"] == "Revision One Headline"

        # /api/v2/search grouped results & /api/v2/tracks/used
        empty_search = client.get("/api/v2/search", params={"q": ""})
        assert empty_search.status_code == 200
        assert empty_search.json()["memory"] == []
        assert empty_search.json()["folios"] == []
        assert empty_search.json()["events"] == []

        search_resp = client.get("/api/v2/search", params={"q": "pgbouncer"})
        assert search_resp.status_code == 200
        s_data = search_resp.json()
        assert len(s_data["memory"]) >= 1
        assert len(s_data["folios"]) >= 1
        assert len(s_data["events"]) >= 1
        assert s_data["semantic_enabled"] is False

        tracks_resp = client.get("/api/v2/tracks/used")
        assert tracks_resp.status_code == 200
        track_keys = {t["key"] for t in tracks_resp.json()["tracks"]}
        assert "INFRA" in track_keys
        assert tracks_resp.json()["count"] >= 1

        # /api/v2/ledger/status & /api/v2/ledger/verify
        seal_due_days(db, cfg=LedgerConfig(git="off", sign="off", timestamp="off", seal_after_days=2), today="2026-12-20")
        ledger_status = client.get("/api/v2/ledger/status")
        assert ledger_status.status_code == 200
        ls = ledger_status.json()
        assert ls["states"][day] == "sealed"
        assert ls["chain_length"] >= 1

        ledger_verify = client.get("/api/v2/ledger/verify", params={"all": "true"})
        assert ledger_verify.status_code == 200
        lv = ledger_verify.json()
        assert lv["ok"] is True
        assert lv["checked_days"] >= 1
        assert lv["errors"] == []

        # /api/v2/hooks/status & /api/v2/hooks/preview
        hs_resp = client.get("/api/v2/hooks/status")
        assert hs_resp.status_code == 200
        assert "agents" in hs_resp.json()

        hp_resp = client.get(
            "/api/v2/hooks/preview",
            params={"project": "demo-api", "event": "session-start", "prompt": "pgbouncer timeout"},
        )
        assert hp_resp.status_code == 200
        hp = hp_resp.json()
        assert hp["event"] == "session-start"
        assert "context" in hp
        assert "item_ids" in hp

        bad_hp = client.get("/api/v2/hooks/preview", params={"event": "invalid-event"})
        assert bad_hp.status_code == 400

        # /api/v2/injections & /api/v2/injections/{id}/feedback
        hooks_dir = _isolate_env / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "injections.jsonl").write_text(
            json.dumps(
                {
                    "at": "2026-12-08T11:05:00Z",
                    "agent": "codex",
                    "session_id": "sess-api-1",
                    "event": "session-start",
                    "project": "demo-api",
                    "item_ids": [k_zh_id],
                    "chars": 140,
                    "latency_ms": 9,
                    "decision": "inject",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        inj_resp = client.get("/api/v2/injections", params={"day": day})
        assert inj_resp.status_code == 200
        inj_data = inj_resp.json()
        assert inj_data["ingested"] == 1
        assert inj_data["count"] == 1
        inj_id = inj_data["injections"][0]["id"]
        assert k_zh_id in inj_data["items_by_id"]

        fb_resp = client.post(
            f"/api/v2/injections/{inj_id}/feedback",
            json={"item_id": k_zh_id, "verdict": "helpful", "note": "prevented outage"},
        )
        assert fb_resp.status_code == 200
        fb_item = fb_resp.json()["injection"]
        assert fb_item["feedback"][k_zh_id]["verdict"] == "helpful"
        assert fb_item["feedback"][k_zh_id]["note"] == "prevented outage"

        updated_zh = client.get(f"/api/v2/knowledge/{k_zh_id}").json()["item"]
        assert updated_zh["stats"]["helpful"] == 1

        # /api/v2/metrics/weekly
        wm_resp = client.get("/api/v2/metrics/weekly", params={"week": "2026-W50"})
        assert wm_resp.status_code == 200
        wm = wm_resp.json()
        assert wm["week"] == "2026-W50"
        assert wm["injections"] == 1
        assert wm["sessions_covered"] == 1
        assert wm["total_sessions"] == 1
        assert wm["coverage_rate"] == 1.0
        assert wm["active_total"] >= 2

        bad_wm = client.get("/api/v2/metrics/weekly", params={"week": "not-a-week"})
        assert bad_wm.status_code == 400


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Production bug: record_injection_feedback writes feedback_json keyed by item_id "
        "({item_id: {verdict, at}}), while metrics/compound.py _parse_feedback reads top-level verdict"
    ),
)
def test_api_v2_injection_feedback_reflected_in_weekly_metrics(_isolate_env: Path) -> None:
    save_config(
        TacitConfig(
            gateway=GatewayConfig(provider="offline"),
            embedding=EmbeddingConfig(provider="off"),
            ledger=LedgerConfig(git="off", sign="off", timestamp="off"),
        )
    )
    app = create_app(db_path=_isolate_env / "tacit.db", serve_static=False)
    with TestClient(app) as client:
        item = client.post(
            "/api/v2/knowledge",
            json={
                "kind": "invariant",
                "title": "Feedback rollup check",
                "body": "Body.",
                "project": "demo-api",
                "status": "active",
            },
        ).json()["item"]
        hooks_dir = _isolate_env / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "injections.jsonl").write_text(
            json.dumps(
                {
                    "at": "2026-12-08T11:05:00Z",
                    "agent": "codex",
                    "session_id": "sess-fb-1",
                    "event": "session-start",
                    "project": "demo-api",
                    "item_ids": [item["item_id"]],
                    "chars": 100,
                    "latency_ms": 5,
                    "decision": "inject",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        inj_id = client.get("/api/v2/injections", params={"day": "2026-12-08"}).json()["injections"][0]["id"]
        assert (
            client.post(
                f"/api/v2/injections/{inj_id}/feedback",
                json={"item_id": item["item_id"], "verdict": "helpful"},
            ).status_code
            == 200
        )
        wm = client.get("/api/v2/metrics/weekly", params={"week": "2026-W50"}).json()
        assert wm["helpful"] == 1


def test_event_bus_pubsub_and_sse_format() -> None:
    async def _run() -> None:
        bus = EventBus(max_queue_size=2)
        assert bus.subscriber_count == 0

        with pytest.raises(ValueError, match="non-empty"):
            bus.publish("", {"x": 1})

        async with bus.subscribe() as q1, bus.subscribe(max_queue_size=1) as q2:
            assert bus.subscriber_count == 2
            delivered = bus.publish("knowledge.changed", {"item_id": "k-1", "action": "create"})
            assert delivered == 2

            msg1 = await asyncio.wait_for(q1.get(), timeout=1.0)
            assert msg1["event"] == "knowledge.changed"
            assert msg1["data"] == {"item_id": "k-1", "action": "create"}
            assert isinstance(msg1["at"], str) and msg1["at"].endswith("Z")

            # Cross-thread delivery via call_soon_threadsafe.
            thread_delivered: list[int] = []

            def _pub_from_thread() -> None:
                thread_delivered.append(bus.publish("folio.updated", {"day": "2026-12-08"}))

            t = threading.Thread(target=_pub_from_thread)
            t.start()
            t.join(timeout=2.0)
            assert thread_delivered == [2]

            msg_thread = await asyncio.wait_for(q1.get(), timeout=1.0)
            assert msg_thread["event"] == "folio.updated"
            assert msg_thread["data"] == {"day": "2026-12-08"}

            # Drop-oldest backpressure on q2 (max_queue_size=1) retains latest event.
            q2_latest = await asyncio.wait_for(q2.get(), timeout=1.0)
            assert q2_latest["event"] == "folio.updated"

        assert bus.subscriber_count == 0

        frame = format_sse_event("ledger.changed\n", {"day": "2026-12-08"})
        assert frame.startswith("event: ledger.changed\ndata: ")
        assert frame.endswith("\n\n")
        assert json.loads(frame.split("data: ", 1)[1].strip()) == {"day": "2026-12-08"}

    asyncio.run(_run())
