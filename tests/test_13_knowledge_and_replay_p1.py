"""P1 tests for Tacit knowledge store/sync and deterministic replay harness."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

import tacit.cli as cli_mod
from tacit.core.db import TacitDB
from tacit.core.schemas import DeadEndBranch, IntentEpisode, TraceEvent
from tacit.knowledge.project_key import normalize_project_key
from tacit.knowledge.store import KnowledgeStore, make_knowledge_id
from tacit.knowledge.sync import sync_knowledge_from_db
from tacit.replay.capture import capture_day_case
from tacit.replay.models import ReplayExpectation
from tacit.replay.runner import build_case_prompt, load_cassette, run_replay_suite


def _make_folio(
    day: str,
    *,
    tiles: list[dict[str, Any]] | None = None,
    open_loops: list[str] | None = None,
    next_first_cut: str = "",
    bundle_sha: str = "",
) -> dict[str, Any]:
    sha = bundle_sha or (f"{day.replace('-', '')}" * 8)[:64]
    return {
        "id": day,
        "shortDate": day[5:].replace("-", "."),
        "displayDate": f"DAY {day[8:10]}",
        "weekday": "TUESDAY",
        "shippedLabel": "1 项封盘",
        "flowLabel": "DEEP FLOW 2h 00m",
        "dayThesis": "完成示例服务稳定性验证并沉淀可复用工程约束。",
        "headline": "完成示例服务回归验证",
        "dayOverview": "今日在示例仓库完成连接超时治理与回归验证，核心指标恢复稳定。",
        "dayStats": [{"v": "1", "k": "完成项"}],
        "openLoops": list(open_loops or []),
        "nextFirstCut": next_first_cut,
        "tiles": list(tiles or []),
        "schemaVersion": 2,
        "spectrum": [[10.0, 12.0, "INFRA"]],
        "userEdited": False,
        "bundleSha256": sha,
        "compiledModel": "test-fixture",
        "compiledProvider": "recorded",
        "compiledAt": f"{day}T18:00:00Z",
    }


def _make_event(
    event_id: str,
    *,
    project: str = "SandboxAPI",
    day: str = "2026-12-01",
    metadata: dict[str, Any] | None = None,
) -> TraceEvent:
    return TraceEvent(
        event_id=event_id,
        source="git",
        kind="git_commit",
        occurred_at=f"{day}T10:00:00+08:00",
        day=day,
        thread_id=f"thread-{event_id}",
        project=project,
        cwd=f"/workspace/{project}",
        title=f"commit for {project}",
        role="observation",
        excerpt=f"fictional commit touching {project} service configuration",
        source_ref=f"git:{project}#{event_id}",
        is_error=False,
        metadata=dict(metadata or {}),
    )


def test_project_key_normalization_and_deterministic_id() -> None:
    """Verify normalize_project_key and make_knowledge_id determinism."""
    assert normalize_project_key("/workspace/self/Demo_API") == "demo-api"
    assert normalize_project_key("Sandbox\\Svc") == "svc"
    assert normalize_project_key("general") == ""
    assert normalize_project_key("projects") == ""
    assert normalize_project_key("") == ""

    kid_a = make_knowledge_id("dead_end", "/workspace/Demo_API", "Retry storm 2026-12-01 (batch 12)!")
    kid_b = make_knowledge_id("dead_end", "demo-api", "retry storm 2026-12-09 batch 99")
    kid_c = make_knowledge_id("invariant", "demo-api", "retry storm batch")

    assert kid_a.startswith("K") and len(kid_a) == 11
    assert kid_a == kid_b
    assert kid_a != kid_c


def test_backfill_sync_and_promotion_rules(temp_db: TacitDB) -> None:
    """Criterion 1: backfill from episodes + folios creates K-IDs with exact promotion rules."""
    ev = _make_event("ev-sync-1", project="SandboxAPI", day="2026-12-01")
    temp_db.upsert_events([ev])

    ep_real = IntentEpisode(
        episode_id="ep-sync-1",
        day="2026-12-01",
        project="SandboxAPI",
        title="Investigate retry spike",
        started_at="2026-12-01T09:00:00Z",
        ended_at="2026-12-01T09:40:00Z",
        dead_ends=[
            DeadEndBranch(
                hypothesis="Raising client timeout fixes retry storm",
                failure_signal="HTTP 504 after 30s",
                anchor_event_ids=["ev-sync-1"],
                why_falsified="Timeout only held worker slots longer under backpressure",
            ),
            DeadEndBranch(
                hypothesis="Placeholder dead end to skip",
                failure_signal="none",
                anchor_event_ids=["ev-sync-1"],
                why_falsified="待解：尚未复现",
            ),
        ],
        invariant_learned="Bound retry budget before increasing HTTP timeouts",
        anchor_event_ids=["ev-sync-1"],
    )
    ep_placeholder = IntentEpisode(
        episode_id="ep-sync-2",
        day="2026-12-01",
        project="SandboxAPI",
        title="Unresolved scratch episode",
        started_at="2026-12-01T11:00:00Z",
        ended_at="2026-12-01T11:10:00Z",
        invariant_learned="尚未观测到稳定规律",
    )
    temp_db.replace_episodes([ep_real, ep_placeholder], clear_all=True)

    folio = _make_folio(
        "2026-12-01",
        tiles=[
            {
                "id": "t-ev",
                "title": "重试预算治理",
                "outcome": "尾延迟恢复稳定",
                "tacitLaw": "启用重试退避前必须先封顶单请求总预算",
                "evidenceIds": ["ev-sync-1"],
            },
            {
                "id": "t-no-ev",
                "project": "DemoWorker",
                "title": "缓存预热草稿",
                "tacitLaw": "无证据规则应保留为候选状态",
                "evidenceIds": [],
            },
        ],
        open_loops=["补充超时告警阈值"],
        next_first_cut="核对回滚演练清单",
    )
    temp_db.upsert_folio_v2(
        "2026-12-01",
        folio["bundleSha256"],
        "test-fixture",
        "recorded",
        folio,
        "2026-12-01T18:00:00Z",
    )

    stats = sync_knowledge_from_db(temp_db)
    assert stats["created"] == 6
    assert stats["merged"] == 0
    assert stats["resolved"] == 0

    store = KnowledgeStore(temp_db)
    all_items = store.list_items(limit=50)["items"]
    assert len(all_items) == 6
    assert all(it["item_id"].startswith("K") and len(it["item_id"]) == 11 for it in all_items)

    # dead_end -> candidate
    de_id = make_knowledge_id("dead_end", "sandboxapi", "Raising client timeout fixes retry storm")
    de_item = store.get_item(de_id)
    assert de_item is not None
    assert de_item["status"] == "candidate"
    assert de_item["origin"] == "episode"
    assert de_item["evidence_ids"] == ["ev-sync-1"]

    # Placeholder dead end and invariant were skipped
    assert store.get_item(make_knowledge_id("dead_end", "sandboxapi", "Placeholder dead end to skip")) is None
    assert store.get_item(make_knowledge_id("invariant", "sandboxapi", "尚未观测到稳定规律")) is None

    # Episode invariant -> candidate
    ep_inv = store.get_item(
        make_knowledge_id("invariant", "sandboxapi", "Bound retry budget before increasing HTTP timeouts")
    )
    assert ep_inv is not None and ep_inv["status"] == "candidate"

    # Folio tacitLaw WITH evidence -> active (project inferred from TraceEvent)
    law_ev = store.get_item(
        make_knowledge_id("invariant", "sandboxapi", "启用重试退避前必须先封顶单请求总预算")
    )
    assert law_ev is not None
    assert law_ev["status"] == "active"
    assert law_ev["confidence"] == pytest.approx(0.7)
    assert law_ev["origin"] == "folio"

    # Folio tacitLaw WITHOUT evidence -> candidate
    law_no_ev = store.get_item(
        make_knowledge_id("invariant", "demoworker", "无证据规则应保留为候选状态")
    )
    assert law_no_ev is not None and law_no_ev["status"] == "candidate"

    # Folio openLoops & nextFirstCut -> active
    loop_1 = store.get_item(make_knowledge_id("open_loop", "", "补充超时告警阈值"))
    loop_2 = store.get_item(make_knowledge_id("open_loop", "", "核对回滚演练清单"))
    assert loop_1 is not None and loop_1["status"] == "active"
    assert loop_2 is not None and loop_2["status"] == "active"

    # Agent-origin item stays candidate and is NEVER auto-promoted even across distinct refs & dates
    agent_item, act1 = store.create_or_merge_item(
        kind="invariant",
        project="sandboxapi",
        title="Agent heuristic note on queue batching",
        body="First observation",
        origin="agent",
        origin_ref="agent:run-1",
        evidence_ids=["ev-sync-1"],
        valid_from="2026-12-01",
        auto_promote=True,
    )
    assert act1 == "created"
    assert agent_item["status"] == "candidate"

    merged_agent, act2 = store.create_or_merge_item(
        kind="invariant",
        project="sandboxapi",
        title="Agent heuristic note on queue batching",
        body="Second observation",
        origin="agent",
        origin_ref="agent:run-2",
        evidence_ids=["ev-sync-2"],
        valid_from="2026-12-02",
        auto_promote=True,
    )
    assert act2 == "merged"
    assert merged_agent["status"] == "candidate"
    detailed_agent = store.get_item(agent_item["item_id"], include_details=True)
    assert detailed_agent is not None
    merge_logs = [lg for lg in detailed_agent["logs"] if lg["op"] == "merge"]
    assert merge_logs and merge_logs[0]["detail"]["promoted"] is False


def test_sync_idempotency_and_episode_rebuild_preservation(temp_db: TacitDB) -> None:
    """Criterion 2: repeat sync is idempotent and deleting/rebuilding episodes keeps knowledge."""
    ep = IntentEpisode(
        episode_id="ep-idem-1",
        day="2026-12-02",
        project="DemoSvc",
        title="Cache invalidation check",
        started_at="2026-12-02T10:00:00Z",
        ended_at="2026-12-02T10:20:00Z",
        dead_ends=[
            DeadEndBranch(
                hypothesis="Skipping TTL reset clears stale cache",
                failure_signal="Old payload persisted",
                anchor_event_ids=["ev-idem-1"],
                why_falsified="Proxy cache key ignored schema version",
            )
        ],
        anchor_event_ids=["ev-idem-1"],
    )
    temp_db.replace_episodes([ep], clear_all=True)

    first = sync_knowledge_from_db(temp_db)
    assert first["created"] == 1

    store = KnowledgeStore(temp_db)
    expected_id = make_knowledge_id("dead_end", "demosvc", "Skipping TTL reset clears stale cache")
    ref_ev = _make_event("ev-ref-1", project="DemoSvc", day="2026-12-02", metadata={"knowledge_refs": [expected_id]})
    temp_db.upsert_events([ref_ev])

    second = sync_knowledge_from_db(temp_db)
    assert second == {"created": 0, "merged": 0, "resolved": 0, "refs_added": 1}

    with temp_db._conn() as conn:
        logs_before = conn.execute("SELECT COUNT(*) AS c FROM knowledge_log").fetchone()["c"]

    third = sync_knowledge_from_db(temp_db)
    assert third == {"created": 0, "merged": 0, "resolved": 0, "refs_added": 0}

    with temp_db._conn() as conn:
        logs_after = conn.execute("SELECT COUNT(*) AS c FROM knowledge_log").fetchone()["c"]
    assert logs_after == logs_before
    assert store.list_items(limit=50)["total"] == 1

    # Delete all episodes and rebuild with a different episode -> old knowledge item MUST survive
    temp_db.replace_episodes([], clear_all=True)
    sync_knowledge_from_db(temp_db)
    survivor = store.get_item(expected_id)
    assert survivor is not None
    assert survivor["stats"]["referenced"] == 1

    ep_new = IntentEpisode(
        episode_id="ep-idem-2",
        day="2026-12-03",
        project="DemoSvc",
        title="New unrelated episode",
        started_at="2026-12-03T10:00:00Z",
        ended_at="2026-12-03T10:15:00Z",
        invariant_learned="Emit metrics on cache purge",
    )
    temp_db.replace_episodes([ep_new], clear_all=True)
    sync_knowledge_from_db(temp_db)

    assert store.get_item(expected_id) is not None
    assert store.get_item(make_knowledge_id("invariant", "demosvc", "Emit metrics on cache purge")) is not None
    assert store.list_items(limit=50)["total"] == 2


def test_merge_normalized_titles_evidence_union_confidence_and_promotion(temp_db: TacitDB) -> None:
    """Criterion 3: identical normalized titles union evidence, boost confidence, auto-promote."""
    store = KnowledgeStore(temp_db)

    first, act1 = store.create_or_merge_item(
        kind="dead_end",
        project="alpha-svc",
        title="Retry storm on 2026-12-01 (batch 12)",
        body="First observation under peak traffic.",
        status="candidate",
        confidence=0.5,
        valid_from="2026-12-01",
        origin="episode",
        origin_ref="episode:ep-merge-1",
        evidence_ids=["ev-1"],
        actor="system",
    )
    assert act1 == "created"
    assert first["status"] == "candidate"
    assert first["confidence"] == pytest.approx(0.5)
    assert first["evidence_ids"] == ["ev-1"]

    # Same normalized title & same valid_from date, distinct origin_ref -> auto-promotes via refs >= 2
    second, act2 = store.create_or_merge_item(
        kind="dead_end",
        project="alpha-svc",
        title="retry storm on 2026-12-09 batch 99!",
        body="Second observation after config rollback.",
        status="candidate",
        confidence=0.5,
        valid_from="2026-12-01",
        origin="episode",
        origin_ref="episode:ep-merge-2",
        evidence_ids=["ev-1", "ev-2"],
        actor="system",
    )
    assert act2 == "merged"
    assert second["item_id"] == first["item_id"]
    assert second["evidence_ids"] == ["ev-1", "ev-2"]
    assert second["confidence"] == pytest.approx(0.6)
    assert second["status"] == "active"
    assert len(second["stats"]["origin_refs"]) == 2
    assert "First observation" in second["body"]
    assert "Second observation" in second["body"]

    detail = store.get_item(first["item_id"], include_details=True)
    assert detail is not None
    merge_log = next(lg for lg in detail["logs"] if lg["op"] == "merge")
    assert merge_log["detail"]["promoted"] is True
    assert merge_log["detail"]["added_evidence"] == ["ev-2"]
    assert merge_log["detail"]["distinct_refs"] == 2

    # Same origin_ref and same date -> stays candidate (distinct refs == 1, distinct dates == 1)
    single_a, _ = store.create_or_merge_item(
        kind="dead_end",
        project="beta-svc",
        title="Duplicate single ref failure",
        status="candidate",
        confidence=0.9,
        valid_from="2026-12-04",
        origin="episode",
        origin_ref="episode:ep-same",
        evidence_ids=["ev-s1"],
    )
    single_b, act_single = store.create_or_merge_item(
        kind="dead_end",
        project="beta-svc",
        title="Duplicate single ref failure",
        status="candidate",
        confidence=0.9,
        valid_from="2026-12-04",
        origin="episode",
        origin_ref="episode:ep-same",
        evidence_ids=["ev-s2"],
    )
    assert act_single == "merged"
    assert single_b["item_id"] == single_a["item_id"]
    assert single_b["status"] == "candidate"
    assert single_b["confidence"] == pytest.approx(0.95)  # capped at 0.95


def test_trigram_cjk_search_and_short_like_fallback(temp_db: TacitDB) -> None:
    """Criterion 4: trigram FTS5 matches 4-char CJK query; LIKE fallback hits 2-char CJK query."""
    store = KnowledgeStore(temp_db)
    target, _ = store.create_or_merge_item(
        kind="dead_end",
        project="db-core",
        title="数据库迁移失败导致回滚",
        body="缺少索引锁超时参数引发回滚。",
        status="active",
        origin="user",
    )
    store.create_or_merge_item(
        kind="invariant",
        project="web-ui",
        title="前端静态资源缓存失效",
        body="构建哈希变更后刷新清单。",
        status="active",
        origin="user",
    )

    # Confirm trigram FTS5 table directly matches 4-char CJK substring
    with temp_db._conn() as conn:
        fts_rows = conn.execute(
            "SELECT item_id FROM knowledge_fts WHERE knowledge_fts MATCH ?",
            ('"迁移失败"',),
        ).fetchall()
    assert [str(r["item_id"]) for r in fts_rows] == [target["item_id"]]

    # Public API search with 4-char CJK query (FTS5 trigram path)
    res_4 = store.list_items(q="迁移失败")
    assert [it["item_id"] for it in res_4["items"]] == [target["item_id"]]

    # Public API search with 2-char CJK query (LIKE fallback path)
    res_2 = store.list_items(q="迁移")
    assert [it["item_id"] for it in res_2["items"]] == [target["item_id"]]

    # Rebuild FTS keeps trigram search healthy
    assert store.rebuild_fts() == 2
    res_after = store.list_items(q="迁移失败")
    assert [it["item_id"] for it in res_after["items"]] == [target["item_id"]]


def test_lifecycle_transitions_and_batch_action_audit_log(temp_db: TacitDB) -> None:
    """Criterion 5: confirm, reject, edit, falsify, resolve, batch_action log full history."""
    store = KnowledgeStore(temp_db)

    i_main, _ = store.create_or_merge_item(
        kind="invariant",
        project="demo-api",
        title="Initial rule title",
        body="Initial body",
        status="candidate",
        origin="user",
        actor="seed",
    )
    i_reject, _ = store.create_or_merge_item(
        kind="dead_end",
        project="demo-api",
        title="Noisy candidate to reject",
        status="candidate",
        origin="episode",
    )
    i_batch_1, _ = store.create_or_merge_item(
        kind="invariant",
        project="demo-api",
        title="Batch item one",
        status="candidate",
        origin="episode",
    )
    i_batch_2, _ = store.create_or_merge_item(
        kind="invariant",
        project="demo-api",
        title="Batch item two",
        status="candidate",
        origin="episode",
    )

    # Single lifecycle operations: edit -> confirm -> falsify -> resolve
    edited = store.update_item(
        i_main["item_id"],
        {"title": "Updated rule title", "body": "Revised body", "confidence": 0.8},
        actor="reviewer",
    )
    assert edited is not None and edited["title"] == "Updated rule title"

    confirmed = store.transition_status(i_main["item_id"], "active", actor="reviewer", op="confirm")
    assert confirmed is not None and confirmed["status"] == "active"

    falsified = store.transition_status(
        i_main["item_id"], "falsified", actor="reviewer", detail={"reason": "disproved in load test"}
    )
    assert falsified is not None and falsified["status"] == "falsified"
    assert falsified["valid_to"] != ""

    resolved = store.transition_status(
        i_main["item_id"], "resolved", actor="reviewer", detail={"reason": "superseded by fix"}
    )
    assert resolved is not None and resolved["status"] == "resolved"

    rejected = store.transition_status(i_reject["item_id"], "archived", actor="reviewer", op="reject")
    assert rejected is not None and rejected["status"] == "archived"

    # Batch operations (including missing ID reporting)
    b_confirm = store.batch_action([i_batch_1["item_id"], i_batch_2["item_id"], "Kmissing000"], "confirm", actor="batch-op")
    assert b_confirm["action"] == "confirm"
    assert b_confirm["status"] == "active"
    assert b_confirm["count"] == 2
    assert b_confirm["missing"] == ["Kmissing000"]

    b_reject = store.batch_action([i_batch_1["item_id"]], "reject", actor="batch-op")
    assert b_reject["status"] == "archived" and b_reject["count"] == 1

    b_falsify = store.batch_action([i_batch_2["item_id"]], "falsify", actor="batch-op")
    assert b_falsify["status"] == "falsified" and b_falsify["count"] == 1

    b_resolve = store.batch_action([i_batch_2["item_id"]], "resolve", actor="batch-op")
    assert b_resolve["status"] == "resolved" and b_resolve["count"] == 1

    # Verify complete audit log on main item
    main_detail = store.get_item(i_main["item_id"], include_details=True)
    assert main_detail is not None
    ops = [lg["op"] for lg in main_detail["logs"]]
    for expected_op in ("create", "edit", "confirm", "falsify", "resolve"):
        assert expected_op in ops
    edit_log = next(lg for lg in main_detail["logs"] if lg["op"] == "edit")
    assert edit_log["actor"] == "reviewer"
    assert edit_log["detail"]["title"] == {"from": "Initial rule title", "to": "Updated rule title"}
    assert edit_log["detail"]["confidence"] == {"from": 0.5, "to": 0.8}
    falsify_log = next(lg for lg in main_detail["logs"] if lg["op"] == "falsify")
    assert falsify_log["detail"]["from"] == "active"
    assert falsify_log["detail"]["to"] == "falsified"
    assert falsify_log["detail"]["reason"] == "disproved in load test"
    assert all(lg["at"] for lg in main_detail["logs"])

    # Verify reject log & batch logs persisted in knowledge_log
    reject_detail = store.get_item(i_reject["item_id"], include_details=True)
    assert reject_detail is not None
    assert any(lg["op"] == "reject" and lg["actor"] == "reviewer" for lg in reject_detail["logs"])

    batch2_detail = store.get_item(i_batch_2["item_id"], include_details=True)
    assert batch2_detail is not None
    batch_ops = [lg["op"] for lg in batch2_detail["logs"] if lg["actor"] == "batch-op"]
    assert set(batch_ops) == {"confirm", "falsify", "resolve"}

    timeline_ids = {entry["item_id"] for entry in store.get_timeline(limit=50)}
    assert i_main["item_id"] in timeline_ids
    assert i_batch_2["item_id"] in timeline_ids


def test_open_loop_auto_resolves_on_todo_done_and_3_subsequent_folios(temp_db: TacitDB) -> None:
    """Criterion 6: open_loop closes on completed daily_todo or absence across 3 newer folios."""
    store = KnowledgeStore(temp_db)

    loop_todo = "补充连接池超时告警"
    loop_stale = "清理旧版索引分片"
    loop_kept = "跟踪灰度发布指标"

    f1 = _make_folio("2026-12-01", open_loops=[loop_todo, loop_stale, loop_kept])
    temp_db.upsert_folio_v2("2026-12-01", f1["bundleSha256"], "test", "recorded", f1, "2026-12-01T18:00:00Z")
    sync_knowledge_from_db(temp_db)

    id_todo = make_knowledge_id("open_loop", "", loop_todo)
    id_stale = make_knowledge_id("open_loop", "", loop_stale)
    id_kept = make_knowledge_id("open_loop", "", loop_kept)
    assert store.get_item(id_todo)["status"] == "active"  # type: ignore[index]
    assert store.get_item(id_stale)["status"] == "active"  # type: ignore[index]
    assert store.get_item(id_kept)["status"] == "active"  # type: ignore[index]

    # Add unchecked todo matching loop_todo -> remains active
    todo = temp_db.add_daily_todo("2026-12-02", f"{loop_todo}！", project="demo-api")
    sync_knowledge_from_db(temp_db)
    assert store.get_item(id_todo)["status"] == "active"  # type: ignore[index]

    # Mark todo done -> auto-resolves loop_todo
    temp_db.toggle_daily_todo(todo["todo_id"], done=True)
    res_todo = sync_knowledge_from_db(temp_db)
    assert res_todo["resolved"] == 1
    todo_detail = store.get_item(id_todo, include_details=True)
    assert todo_detail is not None and todo_detail["status"] == "resolved"
    assert any(
        lg["op"] == "resolve" and lg["detail"].get("reason") == "todo_completed"
        for lg in todo_detail["logs"]
    )

    # Only 2 subsequent folios without loop_stale -> still active
    f2 = _make_folio("2026-12-02", open_loops=[])
    f3 = _make_folio("2026-12-03", open_loops=[loop_kept])
    temp_db.upsert_folio_v2("2026-12-02", f2["bundleSha256"], "test", "recorded", f2, "2026-12-02T18:00:00Z")
    temp_db.upsert_folio_v2("2026-12-03", f3["bundleSha256"], "test", "recorded", f3, "2026-12-03T18:00:00Z")
    sync_knowledge_from_db(temp_db)
    assert store.get_item(id_stale)["status"] == "active"  # type: ignore[index]

    # 3rd subsequent folio without loop_stale -> auto-resolves loop_stale, keeps loop_kept
    f4 = _make_folio("2026-12-04", open_loops=[])
    temp_db.upsert_folio_v2("2026-12-04", f4["bundleSha256"], "test", "recorded", f4, "2026-12-04T18:00:00Z")
    res_stale = sync_knowledge_from_db(temp_db)
    assert res_stale["resolved"] == 1

    stale_detail = store.get_item(id_stale, include_details=True)
    assert stale_detail is not None and stale_detail["status"] == "resolved"
    resolve_log = next(lg for lg in stale_detail["logs"] if lg["op"] == "resolve")
    assert resolve_log["detail"]["reason"] == "absent_in_latest_3_folios"
    assert resolve_log["detail"]["latest_folios"] == ["2026-12-02", "2026-12-03", "2026-12-04"]

    assert store.get_item(id_kept)["status"] == "active"  # type: ignore[index]


def test_run_replay_suite_recorded_pass_and_system_override_miss(isolated_home: Path) -> None:
    """Criterion 7: recorded replay passes public fixtures; system_override triggers miss."""
    assert isolated_home.exists()
    report = run_replay_suite(mode="recorded")
    assert report.ok is True
    assert report.mode == "recorded"
    assert report.total == 2
    assert report.passed == 2
    assert report.failed == 0
    assert report.missed == 0
    assert report.errors == 0
    assert report.regressions == []
    assert {r.case for r in report.results} == {"case-01-pool", "case-02-fts"}
    pass_digests = {r.case: r.prompt_digest for r in report.results}
    for res in report.results:
        assert res.status == "pass"
        assert res.schema_ok is True
        assert res.coverage == pytest.approx(1.0)
        assert res.invalid_evidence == 0

    miss_report = run_replay_suite(
        mode="recorded",
        system_override="Modified fictional system prompt for cassette miss check.",
    )
    assert miss_report.ok is False
    assert miss_report.total == 2
    assert miss_report.passed == 0
    assert miss_report.missed == 2
    for res in miss_report.results:
        assert res.status == "miss"
        assert res.checks == {"cassette": False}
        assert "需重新录制" in res.message
        assert any("需重新录制" in issue for issue in res.issues)
        assert res.prompt_digest != pass_digests[res.case]


def test_capture_day_case_isolated_bundle_expect_and_cassette(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    """Criterion 8: capture_day_case copies bundle + creates valid expect.yaml + cassette."""
    day = "2026-12-22"
    bundle_src = isolated_home / "bundles" / day
    bundle_src.mkdir(parents=True, exist_ok=True)
    bundle_sha = "ab" * 32

    manifest = {
        "schema": "TacitBundleV2",
        "day": day,
        "bundle_sha256": bundle_sha,
        "tier_a_count": 1,
        "tier_b_count": 0,
        "tier_c_count": 0,
        "total_clean_events": 1,
        "projects": ["demo-worker"],
        "sources": {"git": 1},
        "spectrum": [[10.0, 11.5, "INFRA"]],
        "flow_minutes": 90,
        "updated_at": f"{day}T18:00:00Z",
    }
    proofs = [
        {
            "event_id": "ev-cap-a1",
            "tier": "A",
            "source": "git",
            "kind": "git_commit",
            "occurred_at": f"{day}T11:00:00+08:00",
            "project": "demo-worker",
            "title": "fix(worker): cap queue retry interval",
            "excerpt": "commit 1234abc capped retry backoff at 30s and dropped timeouts to zero.",
            "source_ref": "git:demo-worker@1234abc",
            "time_basis": "author",
            "metadata": {"commit": "1234abc"},
            "curation": "normal",
        }
    ]
    (bundle_src / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (bundle_src / "proofs.json").write_text(json.dumps(proofs), encoding="utf-8")
    (bundle_src / "decisions.json").write_text("[]", encoding="utf-8")
    (bundle_src / "open_leads.json").write_text("[]", encoding="utf-8")

    folio = _make_folio(
        day,
        bundle_sha=bundle_sha,
        tiles=[
            {
                "id": "d22-1",
                "track": "INFRA",
                "timeSpan": "10:00–11:30",
                "title": "队列退避封顶修复",
                "metric": "timeouts 12 → 0",
                "summary": "在 commit 1234abc 将重试退避封顶在 30s，超时归零。",
                "gfx": "drop",
                "origin": "无上限退避耗尽工作线程",
                "pivot": "限制最大退避时长为 30s",
                "outcome": "回归压测超时降为 0",
                "proofFile": "1234abc",
                "evidenceIds": ["ev-cap-a1"],
                "narrative": [
                    "示例任务队列在下游短暂抖动时持续倍增退避，长时间占用 worker 槽位。",
                    "在 commit 1234abc 将最大退避限制为 30s 后，回归压测超时次数降为 0。",
                ],
                "tacitLaw": "队列重试退避必须设置明确上限，避免抖动期阻塞消费线程。",
                "proofLines": [{"t": "add", "s": "+ commit 1234abc: max_backoff_s=30"}],
                "resumeCmd": "git show 1234abc",
                "starText": "修复 demo-worker 重试退避无上限问题（1234abc），压测超时降为 0。",
            }
        ],
    )
    folios_dir = isolated_home / "folios"
    folios_dir.mkdir(parents=True, exist_ok=True)
    folio_text = json.dumps(folio, ensure_ascii=False)
    (folios_dir / f"{day}.json").write_text(folio_text, encoding="utf-8")

    case_dir = capture_day_case(day, case_name="case-demo-capture")
    assert case_dir == isolated_home / "replay" / "case-demo-capture"
    for fname in ("manifest.json", "proofs.json", "decisions.json", "open_leads.json"):
        assert (case_dir / "bundle" / fname).read_bytes() == (bundle_src / fname).read_bytes()

    expect_data = yaml.safe_load((case_dir / "expect.yaml").read_text(encoding="utf-8"))
    expect = ReplayExpectation.model_validate(expect_data)
    assert expect.case == "case-demo-capture"
    assert expect.editorial_style == "press"

    _, _, digest = build_case_prompt(case_dir)
    assert load_cassette(case_dir, digest) == folio_text

    captured_report = run_replay_suite(fixtures_dir=isolated_home / "replay", mode="recorded")
    assert captured_report.ok is True
    assert captured_report.passed == 1

    # Custom out_dir without folio JSON still copies bundle and writes valid expect.yaml
    (folios_dir / f"{day}.json").unlink()
    custom_root = tmp_path / "custom_replay"
    custom_dir = capture_day_case(day, out_dir=custom_root, case_name="case-custom")
    assert custom_dir == custom_root / "case-custom"
    assert (custom_dir / "bundle" / "manifest.json").exists()
    assert not (custom_dir / "cassettes").exists()
    custom_expect = ReplayExpectation.model_validate(
        yaml.safe_load((custom_dir / "expect.yaml").read_text(encoding="utf-8"))
    )
    assert custom_expect.case == "case-custom"

    with pytest.raises(ValueError):
        capture_day_case("bad-date")
    with pytest.raises(FileNotFoundError):
        capture_day_case("2026-12-30")


def test_cli_replay_run_smoke(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criterion 9: CLI smoke test for `tacit replay run`."""
    assert isolated_home.exists()
    monkeypatch.setenv("COLUMNS", "120")
    runner = CliRunner()

    result = runner.invoke(cli_mod.app, ["replay", "run"])
    assert result.exit_code == 0, result.output
    assert "case-01-pool" in result.output
    assert "case-02-fts" in result.output
    assert "PASS" in result.output
    assert "total=2" in result.output

    filtered = runner.invoke(cli_mod.app, ["replay", "run", "--case", "case-01-pool"])
    assert filtered.exit_code == 0, filtered.output
    assert "case-01-pool" in filtered.output
    assert "case-02-fts" not in filtered.output
