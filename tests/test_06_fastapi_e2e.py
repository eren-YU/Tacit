"""End-to-end tests for Tacit FastAPI backend with strict tmp_path/TACIT_HOME isolation."""

from __future__ import annotations

import json
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from tacit.api.app import create_app
from tacit.core.config import TacitConfig, get_config_path, load_config, save_config
from tacit.core.db import TacitDB
from tacit.core.schemas import (
    AtlasEdge,
    AtlasNode,
    CouncilRunSummary,
    DeadEndBranch,
    DebateTurn,
    IntentEpisode,
    ProjectThread,
    ProposalCard,
    ScoreBreakdown,
    TraceEvent,
)

SHARED_TOKEN = "walcheckpoint99"


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class IsolatedEnv:
    client: TestClient
    db: TacitDB
    tacit_home: Path
    skill_dir: Path
    export_dir: Path
    seeded: dict[str, object]


def _seed_workspace(db: TacitDB) -> dict[str, object]:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    t_old = now - timedelta(days=2, hours=1)
    t_mid = now - timedelta(days=1, hours=3)
    t_recent = now - timedelta(hours=2)

    day_old = t_old.strftime("%Y-%m-%d")
    day_mid = t_mid.strftime("%Y-%m-%d")
    day_recent = t_recent.strftime("%Y-%m-%d")

    ev_fail = TraceEvent(
        event_id="ev-fail-001",
        source="codex",
        kind="tool_failure",
        occurred_at=_iso_utc(t_mid),
        day=day_mid,
        thread_id="codex-thread-1",
        project="tacit-engine",
        cwd="/tmp/repo/tacit-engine",
        title=f"SQLite busy error during {SHARED_TOKEN}",
        role="observation",
        excerpt=f"OperationalError database is locked during {SHARED_TOKEN} under concurrent writers",
        source_ref="codex://session-1#L12",
        is_error=True,
    )
    ev_recover = TraceEvent(
        event_id="ev-rec-002",
        source="codex",
        kind="tool_recovery",
        occurred_at=_iso_utc(t_mid + timedelta(minutes=18)),
        day=day_mid,
        thread_id="codex-thread-1",
        project="tacit-engine",
        cwd="/tmp/repo/tacit-engine",
        title="Enabled WAL and busy_timeout",
        role="observation",
        excerpt=f"Switched SQLite connection to WAL + busy_timeout=10000; {SHARED_TOKEN} passed cleanly",
        source_ref="codex://session-1#L45",
    )
    ev_commit = TraceEvent(
        event_id="ev-git-003",
        source="git",
        kind="git_commit",
        occurred_at=_iso_utc(t_recent),
        day=day_recent,
        thread_id="git-main",
        project="tacit-engine",
        cwd="/tmp/repo/tacit-engine",
        title="fix: enforce WAL busy timeout on writer lock",
        role="observation",
        excerpt="Committed fix eliminating lock contention across collector and API writes",
        source_ref="git://abc1234",
    )
    ev_sensitive = TraceEvent(
        event_id="ev-priv-004",
        source="focus",
        kind="focus_snapshot",
        occurred_at=_iso_utc(t_old),
        day=day_old,
        thread_id="focus-1",
        project="private-scratch",
        cwd="/tmp/private",
        title="PrivateWindowToken999 draft",
        role="observation",
        excerpt="PrivateWindowToken999 should be incinerated permanently",
        source_ref="focus://snap-1",
    )
    db.upsert_events([ev_fail, ev_recover, ev_commit, ev_sensitive])

    ep_main = IntentEpisode(
        episode_id="ep-wal-001",
        day=day_mid,
        project="tacit-engine",
        title=f"Stabilize SQLite {SHARED_TOKEN} under load",
        started_at=_iso_utc(t_mid),
        ended_at=_iso_utc(t_recent),
        duration_minutes=45,
        sources=["codex", "git"],
        anomaly_trigger="Concurrent writes hit OperationalError: database is locked",
        dead_ends=[
            DeadEndBranch(
                hypothesis="Increase retry sleep loop without WAL",
                failure_signal="Tail latency spiked and writes still starved",
                anchor_event_ids=["ev-fail-001"],
                why_falsified="Rollback journal serializes readers against writers",
            )
        ],
        pivot_signal="Switched journal_mode to WAL with busy_timeout=10000",
        breakthrough_outcome="Zero lock errors across parallel writer smoke test",
        invariant_learned="Always pair SQLite WAL mode with explicit busy_timeout and RLock",
        counterfactual_cost_minutes=35,
        context_restore_prompt="Continue verifying WAL checkpoint behavior on shutdown.",
        anchor_event_ids=["ev-fail-001", "ev-rec-002", "ev-git-003"],
        event_count=3,
        failure_count=1,
        commit_count=1,
        metadata={"resolved_dead_end_count": 1, "unresolved_dead_end_count": 0},
    )
    ep_sensitive = IntentEpisode(
        episode_id="ep-priv-002",
        day=day_old,
        project="private-scratch",
        title="Private window episode",
        started_at=_iso_utc(t_old - timedelta(minutes=5)),
        ended_at=_iso_utc(t_old + timedelta(minutes=5)),
        duration_minutes=10,
        sources=["focus"],
        anomaly_trigger="Temporary private window",
        breakthrough_outcome="Should be removed by incinerate",
        anchor_event_ids=["ev-priv-004"],
        event_count=1,
    )
    db.replace_episodes([ep_main, ep_sensitive], clear_all=True)

    thread_main = ProjectThread(
        thread_id="th-tacit-engine",
        project="tacit-engine",
        title="tacit-engine · WAL reliability",
        summary="Hardened local SQLite persistence against concurrent writers.",
        status="active",
        first_seen_at=_iso_utc(t_mid),
        last_seen_at=_iso_utc(t_recent),
        active_days=2,
        episode_ids=["ep-wal-001"],
        proposal_ids=["prop-skill-001", "prop-article-002"],
        dead_ends_resolved=1,
        event_count=3,
        nodes=[
            AtlasNode(
                node_id="nd-1",
                day=day_mid,
                label="Lock failure",
                node_type="origin",
                summary="database is locked under concurrent writes",
                episode_id="ep-wal-001",
                anchor_event_ids=["ev-fail-001"],
            ),
            AtlasNode(
                node_id="nd-2",
                day=day_recent,
                label="WAL fix",
                node_type="milestone",
                summary="Committed WAL + busy_timeout fix",
                episode_id="ep-wal-001",
                anchor_event_ids=["ev-git-003"],
            ),
        ],
        edges=[AtlasEdge(source_id="nd-1", target_id="nd-2", relation="leads_to", label="resolved")],
    )
    db.replace_threads([thread_main], clear_all=True)

    run = CouncilRunSummary(
        run_id="run-e2e-001",
        pack_id="ai-native-builder",
        mode="openai_compatible",
        window_start=_iso_utc(t_old),
        window_end=_iso_utc(now),
        started_at=_iso_utc(now - timedelta(minutes=30)),
        finished_at=_iso_utc(now - timedelta(minutes=25)),
        status="completed",
        events_analyzed=4,
        episodes_analyzed=2,
        candidates_generated=4,
        proposals_passed=3,
        proposals_intercepted=1,
        threshold=8.8,
        input_tokens=4200,
        output_tokens=1100,
        total_tokens=5300,
        compression_ratio="4:3",
    )
    db.upsert_run(run)

    created_iso = _iso_utc(now - timedelta(minutes=20))
    breakdown = ScoreBreakdown(
        evidence_grounding=9.4,
        novelty_scarcity=9.1,
        leverage_reusability=9.2,
        anti_slop_clarity=9.0,
        taste_alignment=9.0,
        verified_anchor_ratio=1.0,
    )
    debate = [
        DebateTurn(
            round=1,
            speaker="Red Team",
            role="red_team",
            verdict="pass",
            score=9.2,
            content="Grounded in failure, recovery, and git commit anchors.",
            created_at=created_iso,
        )
    ]

    prop_skill = ProposalCard(
        proposal_id="prop-skill-001",
        run_id="run-e2e-001",
        pack_id="ai-native-builder",
        proposal_type="skill",
        status="inbox",
        title=f"SQLite WAL Guardrail for {SHARED_TOKEN}",
        sharp_claim="Pair WAL mode with busy_timeout and RLock before shipping concurrent writers.",
        why_survived="Direct failure->recovery->commit chain verified across 3 traces.",
        artifact_name="sqlite-wal-guardrail",
        artifact_markdown="# SQLite WAL Guardrail\n\nAlways enable `PRAGMA journal_mode=WAL` and `busy_timeout=10000`.\n",
        preview_excerpt="Enable WAL + busy_timeout on every connection.",
        scarcity_tag="Hard-Won Invariant",
        estimated_leverage="Prevents silent lock failures across local tools",
        red_team_score=9.3,
        score_breakdown=breakdown,
        anchor_event_ids=["ev-fail-001", "ev-rec-002", "ev-git-003"],
        episode_ids=["ep-wal-001"],
        project="tacit-engine",
        debate_log=debate,
        created_at=created_iso,
        updated_at=created_iso,
    )
    prop_article = ProposalCard(
        proposal_id="prop-article-002",
        run_id="run-e2e-001",
        pack_id="ai-native-builder",
        proposal_type="article",
        status="inbox",
        title="Why Sleep-Retry Loops Make SQLite Lock Contention Worse",
        sharp_claim="Retrying under rollback-journal mode amplifies writer starvation instead of curing it.",
        why_survived="Falsified retry-sleep hypothesis with concrete recovery evidence.",
        artifact_name="sqlite-retry-trap",
        artifact_markdown="## The Retry Trap\n\nIncreasing sleep delays starved concurrent reads until WAL was enabled.\n",
        preview_excerpt="Rollback-journal retries worsen contention.",
        scarcity_tag="Counter-Intuitive",
        estimated_leverage="Saves debugging cycles on embedded DB services",
        red_team_score=9.0,
        score_breakdown=breakdown,
        anchor_event_ids=["ev-fail-001", "ev-rec-002"],
        episode_ids=["ep-wal-001"],
        project="tacit-engine",
        debate_log=debate,
        created_at=created_iso,
        updated_at=created_iso,
    )
    prop_strategy = ProposalCard(
        proposal_id="prop-strategy-003",
        run_id="run-e2e-001",
        pack_id="ai-native-builder",
        proposal_type="strategy",
        status="inbox",
        title="Generic Weekly Summary Checklist",
        sharp_claim="Add a weekly checklist reviewing database metrics.",
        why_survived="Borderline procedural reminder for dismissal testing.",
        artifact_name="weekly-db-checklist",
        artifact_markdown="# Weekly Checklist\n\nCheck database latency every Friday.\n",
        scarcity_tag="Procedural",
        estimated_leverage="Low",
        red_team_score=8.8,
        score_breakdown=breakdown,
        anchor_event_ids=["ev-git-003"],
        episode_ids=["ep-wal-001"],
        project="tacit-engine",
        created_at=created_iso,
        updated_at=created_iso,
    )
    prop_intercepted = ProposalCard(
        proposal_id="prop-intercept-004",
        run_id="run-e2e-001",
        pack_id="ai-native-builder",
        proposal_type="article",
        status="intercepted",
        title="Generic Tips for Better Productivity",
        sharp_claim="Stay organized and write clean code.",
        why_survived="",
        artifact_name="generic-tips",
        artifact_markdown="# Generic Tips\n\nWrite better code and test more.\n",
        red_team_score=4.2,
        intercept_reason="No verified trace anchors and high slop density.",
        anchor_event_ids=[],
        episode_ids=[],
        project="tacit-engine",
        created_at=created_iso,
        updated_at=created_iso,
    )
    for prop in (prop_skill, prop_article, prop_strategy, prop_intercepted):
        db.upsert_proposal(prop)

    return {
        "now": now,
        "t_old": t_old,
        "day_mid": day_mid,
        "ev_ids": [ev_fail.event_id, ev_recover.event_id, ev_commit.event_id, ev_sensitive.event_id],
        "ep_main_id": ep_main.episode_id,
        "ep_priv_id": ep_sensitive.episode_id,
        "skill_id": prop_skill.proposal_id,
        "article_id": prop_article.proposal_id,
        "strategy_id": prop_strategy.proposal_id,
        "intercepted_id": prop_intercepted.proposal_id,
    }


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[IsolatedEnv]:
    tacit_home = tmp_path / "tacit_home"
    skill_dir = tmp_path / "skills"
    export_dir = tmp_path / "exports"
    tacit_home.mkdir(parents=True, exist_ok=True)
    skill_dir.mkdir(parents=True, exist_ok=True)
    export_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("TACIT_HOME", str(tacit_home))
    cfg = TacitConfig(
        skill_targets=[str(skill_dir)],
        export_dir=str(export_dir),
        project_roots=[],
        obsidian_vaults=[],
    )
    cfg.scheduler.enabled = False
    cfg.focus_probe.enabled = False
    save_config(cfg)

    db_path = tacit_home / "tacit.db"
    app = create_app(db_path=db_path, serve_static=False)
    seeded = _seed_workspace(app.state.db)

    with TestClient(app) as client:
        yield IsolatedEnv(
            client=client,
            db=app.state.db,
            tacit_home=tacit_home,
            skill_dir=skill_dir,
            export_dir=export_dir,
            seeded=seeded,
        )


def test_health_and_overview(env: IsolatedEnv) -> None:
    health_resp = env.client.get("/api/v1/health")
    assert health_resp.status_code == 200
    health = health_resp.json()
    assert health["status"] == "ok"
    assert health["service"] == "tacit-os"
    assert Path(health["db_path"]) == (env.tacit_home / "tacit.db").resolve()
    assert "scheduler" in health

    ov_resp = env.client.get("/api/v1/overview")
    assert ov_resp.status_code == 200
    ov = ov_resp.json()
    assert ov["total_events"] == 4
    assert ov["total_episodes"] == 2
    assert ov["total_threads"] == 2
    assert ov["inbox_count"] == 3
    assert ov["accepted_count"] == 0
    assert ov["dismissed_count"] == 0
    assert ov["intercepted_count"] == 1
    assert ov["total_dead_ends"] == 1
    assert ov["total_tokens_burned"] == 5300
    assert ov["compression_ratio"] == "4:3"
    assert ov["latest_run"]["run_id"] == "run-e2e-001"
    assert ov["morning_capsule"]["focus_project"] != ""
    assert ov["gateway_has_key"] is False


def test_proposals_filter_detail_accept_and_dismiss(env: IsolatedEnv) -> None:
    skill_id = str(env.seeded["skill_id"])
    article_id = str(env.seeded["article_id"])
    strategy_id = str(env.seeded["strategy_id"])
    intercepted_id = str(env.seeded["intercepted_id"])

    # Status filters & counts
    inbox_resp = env.client.get("/api/v1/proposals", params={"status": "inbox"})
    assert inbox_resp.status_code == 200
    inbox_body = inbox_resp.json()
    assert inbox_body["counts"] == {"inbox": 3, "accepted": 0, "dismissed": 0, "intercepted": 1}
    assert {p["proposal_id"] for p in inbox_body["proposals"]} == {skill_id, article_id, strategy_id}

    only_skills = env.client.get("/api/v1/proposals", params={"status": "inbox", "proposal_type": "skill"})
    assert only_skills.status_code == 200
    assert [p["proposal_id"] for p in only_skills.json()["proposals"]] == [skill_id]

    intercepted_resp = env.client.get("/api/v1/proposals", params={"status": "intercepted"})
    assert intercepted_resp.status_code == 200
    assert [p["proposal_id"] for p in intercepted_resp.json()["proposals"]] == [intercepted_id]

    # Detail hydration
    detail_resp = env.client.get(f"/api/v1/proposals/{skill_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert {e["event_id"] for e in detail["resolved_events"]} == {
        "ev-fail-001",
        "ev-rec-002",
        "ev-git-003",
    }
    assert [ep["episode_id"] for ep in detail["resolved_episodes"]] == ["ep-wal-001"]

    # Missing proposal -> 404
    assert env.client.get("/api/v1/proposals/does-not-exist").status_code == 404

    # Accept skill proposal into isolated tmp_path skill target
    accept_skill = env.client.post(
        f"/api/v1/proposals/{skill_id}/accept",
        json={"targets": [str(env.skill_dir)]},
    )
    assert accept_skill.status_code == 200
    skill_card = accept_skill.json()
    assert skill_card["status"] == "accepted"
    assert len(skill_card["shipped_targets"]) == 1
    shipped_skill_path = Path(skill_card["shipped_targets"][0]).resolve()
    assert shipped_skill_path.is_relative_to(env.skill_dir.resolve())
    assert shipped_skill_path.is_file()
    skill_text = shipped_skill_path.read_text(encoding="utf-8")
    assert skill_text.startswith("---\n")
    assert "name: sqlite-wal-guardrail" in skill_text

    # Accept article proposal exporting md + html into isolated tmp_path export_dir
    accept_article = env.client.post(
        f"/api/v1/proposals/{article_id}/accept",
        json={"custom_dir": str(env.export_dir), "export_format": "both"},
    )
    assert accept_article.status_code == 200
    article_card = accept_article.json()
    assert article_card["status"] == "accepted"
    assert len(article_card["shipped_targets"]) == 2
    for raw_target in article_card["shipped_targets"]:
        target_path = Path(raw_target).resolve()
        assert target_path.is_relative_to(env.export_dir.resolve())
        assert target_path.is_file()

    # Dismiss strategy proposal with create_taste_rule=True
    dismiss_resp = env.client.post(
        f"/api/v1/proposals/{strategy_id}/dismiss",
        json={
            "reason": "Too generic; lacks falsified hypothesis.",
            "create_taste_rule": True,
            "rule_kind": "hard_ban",
            "rule_text": "Never emit generic weekly checklists without failure evidence.",
        },
    )
    assert dismiss_resp.status_code == 200
    dismissed_card = dismiss_resp.json()
    assert dismissed_card["status"] == "dismissed"
    assert "generic" in dismissed_card["dismiss_reason"].lower()

    # Verify updated counts & newly created TasteRule
    after_all = env.client.get("/api/v1/proposals", params={"status": "all"})
    assert after_all.status_code == 200
    assert after_all.json()["counts"] == {
        "inbox": 0,
        "accepted": 2,
        "dismissed": 1,
        "intercepted": 1,
    }

    rules_resp = env.client.get("/api/v1/taste-rules")
    assert rules_resp.status_code == 200
    rules = rules_resp.json()
    assert len(rules) == 1
    rule = rules[0]
    assert rule["kind"] == "hard_ban"
    assert rule["source_proposal_id"] == strategy_id
    assert rule["active"] is True
    assert "generic weekly checklists" in rule["rule_text"].lower()


def test_taste_rules_patch_and_delete(env: IsolatedEnv) -> None:
    strategy_id = str(env.seeded["strategy_id"])
    env.client.post(
        f"/api/v1/proposals/{strategy_id}/dismiss",
        json={"reason": "No novelty", "create_taste_rule": True},
    )
    rules = env.client.get("/api/v1/taste-rules").json()
    assert len(rules) == 1
    rule_id = rules[0]["rule_id"]

    patch_resp = env.client.patch(f"/api/v1/taste-rules/{rule_id}", json={"active": False})
    assert patch_resp.status_code == 200
    assert patch_resp.json()["active"] is False

    refetched = env.client.get("/api/v1/taste-rules").json()
    assert refetched[0]["active"] is False

    del_resp = env.client.delete(f"/api/v1/taste-rules/{rule_id}")
    assert del_resp.status_code == 200
    assert del_resp.json() == {"deleted": True, "rule_id": rule_id}
    assert env.client.get("/api/v1/taste-rules").json() == []
    assert env.client.patch(f"/api/v1/taste-rules/{rule_id}", json={"active": True}).status_code == 404
    assert env.client.delete(f"/api/v1/taste-rules/{rule_id}").status_code == 404


def test_episodes_atlas_wrapped_and_export(env: IsolatedEnv) -> None:
    ep_main_id = str(env.seeded["ep_main_id"])
    day_mid = str(env.seeded["day_mid"])

    eps_resp = env.client.get("/api/v1/episodes")
    assert eps_resp.status_code == 200
    eps = eps_resp.json()
    assert len(eps) == 2

    filtered = env.client.get("/api/v1/episodes", params={"day": day_mid, "project": "tacit-engine"})
    assert filtered.status_code == 200
    assert [e["episode_id"] for e in filtered.json()] == [ep_main_id]

    ep_events_resp = env.client.get(f"/api/v1/episodes/{ep_main_id}/events")
    assert ep_events_resp.status_code == 200
    assert [ev["event_id"] for ev in ep_events_resp.json()] == [
        "ev-fail-001",
        "ev-rec-002",
        "ev-git-003",
    ]
    assert env.client.get("/api/v1/episodes/missing-ep/events").status_code == 404

    atlas_resp = env.client.get("/api/v1/atlas")
    assert atlas_resp.status_code == 200
    threads = atlas_resp.json()
    by_project = {th["project"]: th for th in threads}
    assert "tacit-engine" in by_project
    main_thread = by_project["tacit-engine"]
    assert main_thread["episode_ids"] == [ep_main_id]
    assert "prop-skill-001" in main_thread["proposal_ids"]
    assert len(main_thread["nodes"]) >= 2
    assert len(main_thread["edges"]) >= 1

    wrapped_resp = env.client.get("/api/v1/wrapped", params={"days": 7})
    assert wrapped_resp.status_code == 200
    wrapped = wrapped_resp.json()
    assert wrapped["period_label"] == "Weekly Wrapped"
    assert wrapped["total_events"] == 4
    assert wrapped["total_episodes"] == 2
    assert wrapped["total_dead_ends_mapped"] == 1
    assert wrapped["total_commits"] == 1
    assert wrapped["tokens_burned"] == 5300
    assert wrapped["skills_forged"] == 1
    assert wrapped["articles_drafted"] == 1
    assert wrapped["strategies_surfaced"] == 1

    html_resp = env.client.get("/api/v1/wrapped/export", params={"days": 7, "format": "html"})
    assert html_resp.status_code == 200
    assert "text/html" in html_resp.headers["content-type"]
    assert "tacit-wrapped-7d.html" in html_resp.headers["content-disposition"]
    assert "<!DOCTYPE html>" in html_resp.text
    assert "Weekly Wrapped" in html_resp.text

    md_resp = env.client.get("/api/v1/wrapped/export", params={"days": 7, "format": "md"})
    assert md_resp.status_code == 200
    assert "text/markdown" in md_resp.headers["content-type"]
    assert "# Tacit Wrapped" in md_resp.text


def test_search_returns_fts5_hits_across_entities(env: IsolatedEnv) -> None:
    empty_resp = env.client.get("/api/v1/search", params={"q": "   "})
    assert empty_resp.status_code == 200
    assert empty_resp.json() == []

    resp = env.client.get("/api/v1/search", params={"q": SHARED_TOKEN})
    assert resp.status_code == 200
    hits = resp.json()
    entity_types = {h["entity_type"] for h in hits}
    assert entity_types == {"proposal", "episode", "event"}
    hit_ids = {(h["entity_type"], h["id"]) for h in hits}
    assert ("proposal", "prop-skill-001") in hit_ids
    assert ("episode", "ep-wal-001") in hit_ids
    assert ("event", "ev-fail-001") in hit_ids


def test_packs_list_create_and_activate(env: IsolatedEnv) -> None:
    packs_resp = env.client.get("/api/v1/packs")
    assert packs_resp.status_code == 200
    initial_ids = {p["pack_id"] for p in packs_resp.json()}
    assert "ai-native-builder" in initial_ids

    custom_yaml = """
pack_id: e2e-custom-pack
name: E2E Custom Council
tagline: Sharp test council pack
description: Created during FastAPI E2E test inside isolated TACIT_HOME.
version: "1.0.0"
default_threshold: 8.5
max_inbox_cards_per_run: 3
seats:
  - id: lead_spec
    name: Lead Specialist
    role: specialist
    proposal_type: skill
    model_slot: specialist
    charter: Extract reusable skills with concrete trace anchors.
  - id: critic
    name: Red Critic
    role: red_team
    proposal_type: null
    model_slot: red_team
    charter: Reject unsupported claims.
""".strip()

    create_resp = env.client.post("/api/v1/packs", json={"yaml_text": custom_yaml})
    assert create_resp.status_code == 200
    created = create_resp.json()
    assert created["pack_id"] == "e2e-custom-pack"
    assert created["builtin"] is False
    assert (env.tacit_home / "packs" / "e2e-custom-pack.yaml").is_file()

    assert env.client.post("/api/v1/packs", json={"yaml_text": "not: [valid"}).status_code == 400

    activate_resp = env.client.post("/api/v1/packs/e2e-custom-pack/activate")
    assert activate_resp.status_code == 200
    act_body = activate_resp.json()
    assert act_body["active_pack_id"] == "e2e-custom-pack"
    assert act_body["active_pack_name"] == "E2E Custom Council"

    ov = env.client.get("/api/v1/overview").json()
    assert ov["active_pack_id"] == "e2e-custom-pack"
    assert ov["active_pack_name"] == "E2E Custom Council"


def test_config_api_key_masking_and_preservation(env: IsolatedEnv) -> None:
    secret = "sk-test-1234567890abcdef"
    put_resp = env.client.put(
        "/api/v1/config",
        json={"gateway": {"api_key": secret, "provider": "openai_compatible"}},
    )
    assert put_resp.status_code == 200
    put_body = put_resp.json()
    assert secret not in json.dumps(put_body)
    assert put_body["gateway"]["has_api_key"] is True
    masked = put_body["gateway"]["api_key"]
    assert "••••" in masked
    assert masked == "sk-t••••cdef"

    # Config file must stay 0600 inside isolated TACIT_HOME
    cfg_path = get_config_path()
    assert cfg_path.is_relative_to(env.tacit_home.resolve())
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
    assert load_config().gateway.api_key == secret

    # GET returns masked key, never plaintext
    get_resp = env.client.get("/api/v1/config")
    assert get_resp.status_code == 200
    get_body = get_resp.json()
    assert secret not in json.dumps(get_body)
    assert get_body["gateway"]["api_key"] == masked
    assert get_body["gateway"]["has_api_key"] is True

    # Re-saving the masked value must preserve the original secret
    resave_resp = env.client.put(
        "/api/v1/config",
        json={
            "red_team_threshold": 9.1,
            "gateway": {"api_key": masked, "model_specialist": "gpt-4.1"},
        },
    )
    assert resave_resp.status_code == 200
    resave_body = resave_resp.json()
    assert secret not in json.dumps(resave_body)
    assert resave_body["gateway"]["api_key"] == masked
    assert resave_body["red_team_threshold"] == 9.1
    assert resave_body["gateway"]["model_specialist"] == "gpt-4.1"
    assert load_config().gateway.api_key == secret


def test_privacy_pause_and_incinerate(env: IsolatedEnv) -> None:
    t_old = env.seeded["t_old"]
    assert isinstance(t_old, datetime)
    window_start = _iso_utc(t_old - timedelta(minutes=10))
    window_end = _iso_utc(t_old + timedelta(minutes=10))

    pause_on = env.client.post("/api/v1/privacy/pause", json={"paused": True})
    assert pause_on.status_code == 200
    assert pause_on.json() == {"collection_paused": True}
    assert env.client.get("/api/v1/overview").json()["collection_paused"] is True
    assert env.client.get("/api/v1/health").json()["scheduler"]["paused"] is True

    pause_off = env.client.post("/api/v1/privacy/pause", json={"paused": False})
    assert pause_off.status_code == 200
    assert pause_off.json() == {"collection_paused": False}

    bad_window = env.client.post(
        "/api/v1/privacy/incinerate",
        json={"start_at": window_end, "end_at": window_start},
    )
    assert bad_window.status_code == 400

    # Confirm private event exists in FTS search before incineration
    before_hits = env.client.get("/api/v1/search", params={"q": "PrivateWindowToken999"}).json()
    assert any(h["id"] == "ev-priv-004" for h in before_hits)

    inc_resp = env.client.post(
        "/api/v1/privacy/incinerate",
        json={
            "start_at": window_start,
            "end_at": window_end,
            "reason": "Remove accidental private scratch window",
            "add_exclusion": True,
        },
    )
    assert inc_resp.status_code == 200
    inc_body = inc_resp.json()
    assert inc_body["events_deleted"] == 1
    assert inc_body["episodes_deleted"] == 1
    assert inc_body["exclusion_added"] is True
    exclusions = inc_body["privacy_exclusions"]
    assert len(exclusions) == 1
    assert exclusions[0]["start_at"] == window_start
    assert exclusions[0]["end_at"] == window_end
    assert exclusions[0]["reason"] == "Remove accidental private scratch window"

    # Data inside window permanently gone (including FTS5), data outside untouched
    assert env.db.count_events() == 3
    after_hits = env.client.get("/api/v1/search", params={"q": "PrivateWindowToken999"}).json()
    assert after_hits == []
    remaining_eps = env.client.get("/api/v1/episodes").json()
    assert [ep["episode_id"] for ep in remaining_eps] == ["ep-wal-001"]

    # Exclusion window persisted in config
    cfg_exclusions = env.client.get("/api/v1/config").json()["privacy_exclusions"]
    assert len(cfg_exclusions) == 1
    assert cfg_exclusions[0]["id"] == exclusions[0]["id"]
