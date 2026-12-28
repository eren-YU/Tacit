"""Isolated unit and contract tests for shippers and the Tacit MCP JSON-RPC 2.0 server."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from tacit.core.db import TacitDB
from tacit.core.schemas import (
    DeadEndBranch,
    IntentEpisode,
    ProjectThread,
    ProposalCard,
    ScoreBreakdown,
    TraceEvent,
    WrappedHighlight,
    WrappedReport,
)
from tacit.shippers.content_shipper import (
    export_wrapped_html,
    export_wrapped_markdown,
    ship_content,
)
from tacit.shippers.skill_shipper import derive_skill_slug, ship_skill

EXPECTED_MCP_TOOLS = {
    "tacit_search_dark_knowledge",
    "tacit_query_dead_ends",
    "tacit_get_morning_reentry",
    "tacit_list_project_invariants",
    "tacit_get_episode_context",
    "tacit_get_latest_folio",
    "tacit_list_tacit_laws",
    "tacit_get_tomorrows_baton",
}


def _make_proposal(
    *,
    proposal_id: str = "prop-001",
    proposal_type: str = "skill",
    status: str = "accepted",
    title: str = "Keep-Alive Retry Guard",
    sharp_claim: str = "Reuse pooled HTTP sessions to stop silent socket resets under burst load.",
    artifact_name: str = "keepalive-retry-guard",
    artifact_markdown: str = "# Keep-Alive Retry Guard\n\nReuse a single persistent client pool.\n",
    project: str = "tacit-demo",
    anchor_event_ids: list[str] | None = None,
    episode_ids: list[str] | None = None,
    red_team_score: float = 9.2,
) -> ProposalCard:
    return ProposalCard(
        proposal_id=proposal_id,
        run_id="run-001",
        pack_id="ai-native-builder",
        proposal_type=proposal_type,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        title=title,
        sharp_claim=sharp_claim,
        why_survived="Grounded in verified failure/recovery trace and reusable across projects.",
        artifact_name=artifact_name,
        artifact_markdown=artifact_markdown,
        preview_excerpt=sharp_claim,
        scarcity_tag="Rare Invariant",
        estimated_leverage="High",
        red_team_score=red_team_score,
        score_breakdown=ScoreBreakdown(
            evidence_grounding=9.4,
            novelty_scarcity=9.0,
            leverage_reusability=9.2,
            anti_slop_clarity=9.3,
            taste_alignment=9.1,
            verified_anchor_ratio=1.0,
        ),
        anchor_event_ids=anchor_event_ids or ["ev-err-001", "ev-rec-001"],
        episode_ids=episode_ids or ["ep-001"],
        project=project,
        created_at="2026-12-28T06:00:00Z",
        updated_at="2026-12-28T06:00:00Z",
    )


def _make_wrapped_report() -> WrappedReport:
    return WrappedReport(
        period_label="Weekly Wrapped",
        window_start="2026-12-21T00:00:00Z",
        window_end="2026-12-28T00:00:00Z",
        generated_at="2026-12-28T08:00:00Z",
        total_events=142,
        total_episodes=9,
        total_dead_ends_mapped=6,
        total_commits=14,
        total_failures_recovered=5,
        tokens_burned=48200,
        candidates_intercepted=11,
        skills_forged=2,
        articles_drafted=1,
        strategies_surfaced=1,
        compression_label="36:1",
        source_distribution=[
            {"source": "codex", "count": 80, "pct": 56.3},
            {"source": "git", "count": 40, "pct": 28.2},
            {"source": "obsidian", "count": 22, "pct": 15.5},
        ],
        project_distribution=[
            {"project": "tacit-demo", "count": 110, "dead_ends": 5, "pct": 77.5},
            {"project": "harbor-pipe", "count": 32, "dead_ends": 1, "pct": 22.5},
        ],
        daily_intensity=[
            {"day": "2026-12-26", "events": 44, "errors": 3, "commits": 4},
            {"day": "2026-12-27", "events": 58, "errors": 2, "commits": 6},
            {"day": "2026-12-28", "events": 40, "errors": 1, "commits": 4},
        ],
        headline_campaign="Eliminated socket resets <script>alert('xss')</script>",
        narrative_summary="Turned 6 falsified hypotheses into 4 durable assets & hard invariants.",
        highlights=[
            WrappedHighlight(
                label="Top Recovery",
                title="Pooled HTTP Keep-Alive Fix",
                metric="5x faster",
                detail="Recovered burst pipeline after removing short-interval polling.",
                project="tacit-demo",
            )
        ],
        top_invariants=[
            "Reuse pooled HTTP keep-alive sessions across concurrent workers.",
            "Escape untrusted markup before rendering <img src=x onerror=alert(1)>.",
        ],
        shipped_assets=[
            {
                "title": "Keep-Alive Retry Guard",
                "type": "skill",
                "score": 9.2,
                "status": "accepted",
                "project": "tacit-demo",
            }
        ],
    )


def _parse_frontmatter(text: str) -> dict[str, Any]:
    assert text.startswith("---\n")
    parts = text.split("---", 2)
    assert len(parts) == 3
    parsed = yaml.safe_load(parts[1])
    assert isinstance(parsed, dict)
    return parsed


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate TACIT_HOME inside tmp_path so tests never touch real ~/.tacit/."""
    home = tmp_path / "tacit_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TACIT_HOME", str(home))
    return home


@pytest.fixture
def seeded_db(isolated_home: Path) -> TacitDB:
    """Create and seed an isolated SQLite WAL + FTS5 TacitDB inside tmp_path."""
    db = TacitDB(db_path=isolated_home / "tacit.db")
    db.upsert_events(
        [
            TraceEvent(
                event_id="ev-err-001",
                source="codex",
                kind="tool_failure",
                occurred_at="2026-12-28T05:10:00Z",
                day="2026-12-28",
                thread_id="th-001",
                project="tacit-demo",
                cwd="/tmp/tacit-demo",
                title="Burst worker socket reset",
                role="observation",
                excerpt="keepalive_reset_invariant: ConnectionResetError after short-interval polling exhausted ephemeral ports.",
                source_ref="codex://session-001#line-12",
                is_error=True,
            ),
            TraceEvent(
                event_id="ev-rec-001",
                source="codex",
                kind="tool_recovery",
                occurred_at="2026-12-28T05:25:00Z",
                day="2026-12-28",
                thread_id="th-001",
                project="tacit-demo",
                cwd="/tmp/tacit-demo",
                title="Switched to pooled HTTP keep-alive client",
                role="observation",
                excerpt="keepalive_reset_invariant verified: zero resets across 500 concurrent requests with persistent pool.",
                source_ref="codex://session-001#line-48",
                is_error=False,
            ),
            TraceEvent(
                event_id="ev-git-001",
                source="git",
                kind="git_commit",
                occurred_at="2026-12-28T05:40:00Z",
                day="2026-12-28",
                thread_id="th-001",
                project="tacit-demo",
                cwd="/tmp/tacit-demo",
                title="fix: share keep-alive client pool",
                role="observation",
                excerpt="Commit abc1234 shares httpx.AsyncClient across workers to satisfy keepalive_reset_invariant.",
                source_ref="git://tacit-demo/abc1234",
                is_error=False,
            ),
        ]
    )
    db.replace_episodes(
        [
            IntentEpisode(
                episode_id="ep-001",
                day="2026-12-28",
                project="tacit-demo",
                title="Stabilize concurrent HTTP burst collector",
                started_at="2026-12-28T05:00:00Z",
                ended_at="2026-12-28T05:45:00Z",
                duration_minutes=45,
                sources=["codex", "git"],
                anomaly_trigger="Burst workers hit ConnectionResetError under load.",
                dead_ends=[
                    DeadEndBranch(
                        hypothesis="Increase short-interval polling timeout and retry blindly",
                        failure_signal="short-interval polling still exhausted ephemeral ports",
                        anchor_event_ids=["ev-err-001"],
                        why_falsified="Root cause was unpooled per-request sockets, not timeout length.",
                    )
                ],
                pivot_signal="netstat showed TIME_WAIT storm from unpooled clients",
                breakthrough_outcome="Persistent pooled keep-alive client achieved zero resets across 500 requests.",
                invariant_learned="Reuse pooled HTTP keep-alive sessions across concurrent workers.",
                counterfactual_cost_minutes=30,
                context_restore_prompt="Resume tacit-demo collector tuning with pooled httpx client and keepalive_reset_invariant test.",
                anchor_event_ids=["ev-err-001", "ev-rec-001", "ev-git-001"],
                event_count=3,
                failure_count=1,
                commit_count=1,
            )
        ],
        clear_all=True,
    )
    db.replace_threads(
        [
            ProjectThread(
                thread_id="thread-tacit-demo",
                project="tacit-demo",
                title="Collector Reliability Campaign",
                summary="Hardened concurrent collection against ephemeral port exhaustion.",
                status="active",
                first_seen_at="2026-12-28T05:00:00Z",
                last_seen_at="2026-12-28T05:45:00Z",
                active_days=1,
                episode_ids=["ep-001"],
                proposal_ids=["prop-001"],
                dead_ends_resolved=1,
                event_count=3,
                current_blocker="Confirm graceful shutdown under SIGTERM.",
                next_optimal_move="Add pool close assertion to shutdown integration check.",
            )
        ],
        clear_all=True,
    )
    db.upsert_proposal(
        _make_proposal(
            proposal_id="prop-001",
            proposal_type="skill",
            status="accepted",
            artifact_name="keepalive-retry-guard",
            artifact_markdown=(
                "---\nname: keepalive-retry-guard\n"
                "description: Reuse pooled HTTP keep-alive sessions.\n---\n\n"
                "# Keep-Alive Retry Guard\n\nReuse pooled HTTP keep-alive sessions.\n"
            ),
        )
    )
    return db


def _extract_tool_payload(response: dict[str, Any]) -> dict[str, Any]:
    assert "error" not in response, f"Unexpected JSON-RPC error: {response.get('error')}"
    result = response["result"]
    assert result.get("isError") is False
    content = result.get("content")
    assert isinstance(content, list) and len(content) == 1
    item = content[0]
    assert item["type"] == "text"
    payload = json.loads(item["text"])
    assert isinstance(payload, dict)
    return payload


# ── 1. skill_shipper Tests ────────────────────────────────────────────────────


def test_ship_skill_writes_inside_target_and_adds_frontmatter(
    tmp_path: Path,
    isolated_home: Path,
) -> None:
    target_dir = (tmp_path / "skills").resolve()
    proposal = _make_proposal(
        artifact_name="safe-retry-skill",
        artifact_markdown="# Safe Retry Skill\n\nAlways reuse pooled HTTP sessions.\n",
    )

    written = ship_skill(proposal, [str(target_dir)])
    assert len(written) == 1
    skill_path = Path(written[0]).resolve()
    assert skill_path.exists()
    assert skill_path.name == "SKILL.md"
    assert skill_path.is_relative_to(target_dir)
    assert not (isolated_home / "skills").exists()

    content = skill_path.read_text(encoding="utf-8")
    meta = _parse_frontmatter(content)
    assert meta["name"] == "safe-retry-skill"
    assert meta["description"] == proposal.sharp_claim
    assert "# Safe Retry Skill" in content


def test_ship_skill_fills_missing_frontmatter_fields(tmp_path: Path) -> None:
    target_dir = (tmp_path / "skills").resolve()
    proposal = _make_proposal(
        artifact_name="partial-meta",
        artifact_markdown="---\nversion: 1.2\n---\n\n# Body\n\nDetails.\n",
    )

    written = ship_skill(proposal, [str(target_dir)])
    meta = _parse_frontmatter(Path(written[0]).read_text(encoding="utf-8"))
    assert meta["version"] == 1.2
    assert meta["name"] == "partial-meta"
    assert meta["description"] == proposal.sharp_claim


@pytest.mark.parametrize(
    "malicious_name",
    [
        "../../evil/skill",
        "../../../etc/passwd",
        "..\\..\\windows\\system32\\skill",
        "../../..",
        "../../evil/skill/SKILL.md",
    ],
)
def test_ship_skill_sanitizes_path_traversal_names(
    tmp_path: Path,
    malicious_name: str,
) -> None:
    target_dir = (tmp_path / "sandbox" / "skills").resolve()
    proposal = _make_proposal(artifact_name=malicious_name)

    slug = derive_skill_slug(proposal)
    assert "/" not in slug
    assert "\\" not in slug
    assert ".." not in slug

    written = ship_skill(proposal, [str(target_dir)])
    assert len(written) == 1
    skill_path = Path(written[0]).resolve()
    assert skill_path.is_relative_to(target_dir)
    assert skill_path.parent.parent == target_dir
    assert skill_path.name == "SKILL.md"
    assert not (tmp_path / "evil").exists()
    assert not (tmp_path / "sandbox" / "evil").exists()


def test_ship_skill_creates_backup_on_overwrite_and_is_idempotent(tmp_path: Path) -> None:
    target_dir = (tmp_path / "skills").resolve()
    original = _make_proposal(
        artifact_name="idempotent-skill",
        artifact_markdown="# Version 1\n\nInitial invariant.\n",
    )

    first_paths = ship_skill(original, [str(target_dir)])
    skill_path = Path(first_paths[0]).resolve()
    skill_dir = skill_path.parent
    first_content = skill_path.read_text(encoding="utf-8")
    assert list(skill_dir.glob("SKILL.md.bak.*")) == []

    # Idempotent re-ship with identical content creates no backup.
    ship_skill(original, [str(target_dir)])
    assert list(skill_dir.glob("SKILL.md.bak.*")) == []
    assert skill_path.read_text(encoding="utf-8") == first_content

    # Overwriting with modified content creates a .bak.* preserving Version 1.
    updated = _make_proposal(
        artifact_name="idempotent-skill",
        artifact_markdown="# Version 2\n\nRefined invariant.\n",
    )
    ship_skill(updated, [str(target_dir)])
    backups = sorted(skill_dir.glob("SKILL.md.bak.*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == first_content
    assert "# Version 2" in skill_path.read_text(encoding="utf-8")

    # Re-shipping Version 2 is again idempotent.
    ship_skill(updated, [str(target_dir)])
    assert len(list(skill_dir.glob("SKILL.md.bak.*"))) == 1


def test_ship_skill_requires_target_dir_and_supports_custom_dir(tmp_path: Path) -> None:
    proposal = _make_proposal(artifact_name="custom-dir-skill")
    with pytest.raises(ValueError):
        ship_skill(proposal, [])

    custom_dir = (tmp_path / "custom_skills").resolve()
    written = ship_skill(proposal, [], custom_dir=str(custom_dir))
    assert len(written) == 1
    assert Path(written[0]).resolve().is_relative_to(custom_dir)


# ── 2. content_shipper Tests ──────────────────────────────────────────────────


def test_ship_content_exports_md_html_and_both_safely(tmp_path: Path) -> None:
    export_dir = (tmp_path / "exports").resolve()
    xss_markdown = (
        "## Root Cause\n\n"
        "Raw HTML <script>alert(1)</script> must be escaped.\n\n"
        "- Safe link: [Tacit Docs](https://example.com/docs)\n"
        "- Unsafe link: [Click](javascript:alert(2))\n\n"
        "> Evidence before opinion.\n\n"
        "```python\nprint('<tag>')\n```\n"
    )
    proposal = _make_proposal(
        proposal_type="article",
        title="Escaping Untrusted <script>alert(0)</script> Traces",
        sharp_claim="Sanitize <b>claims</b> before editorial export.",
        artifact_name="../../evil/editorial-essay",
        artifact_markdown=xss_markdown,
    )

    md_written = ship_content(proposal, str(export_dir), fmt="md")
    assert len(md_written) == 1
    md_path = Path(md_written[0]).resolve()
    assert md_path.is_relative_to(export_dir)
    assert md_path.suffix == ".md"
    assert md_path.exists()
    md_text = md_path.read_text(encoding="utf-8")
    assert md_text.startswith("---\n")
    assert "type: article" in md_text
    assert "## Root Cause" in md_text
    assert not (tmp_path / "evil").exists()

    html_written = ship_content(proposal, str(export_dir), fmt="html")
    assert len(html_written) == 1
    html_path = Path(html_written[0]).resolve()
    assert html_path.is_relative_to(export_dir)
    assert html_path.suffix == ".html"
    html_text = html_path.read_text(encoding="utf-8")
    assert html_text.startswith("<!DOCTYPE html>")
    assert "<html lang=\"en\">" in html_text
    assert "<style>" in html_text
    assert "--paper:" in html_text
    assert "class=\"sheet\"" in html_text
    assert "</html>" in html_text
    assert "<script>alert(0)</script>" not in html_text
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert "&lt;b&gt;claims&lt;/b&gt;" in html_text
    assert "javascript:alert(2)" not in html_text
    assert 'href="https://example.com/docs"' in html_text
    assert "&lt;tag&gt;" in html_text

    both_written = ship_content(proposal, str(export_dir), fmt="both")
    assert len(both_written) == 2
    suffixes = {Path(p).resolve().suffix for p in both_written}
    assert suffixes == {".md", ".html"}
    for p in both_written:
        resolved = Path(p).resolve()
        assert resolved.is_relative_to(export_dir)
        assert resolved.exists()


def test_ship_content_rejects_invalid_format_or_empty_dir(tmp_path: Path) -> None:
    proposal = _make_proposal(proposal_type="strategy")
    with pytest.raises(ValueError):
        ship_content(proposal, str(tmp_path), fmt="pdf")
    with pytest.raises(ValueError):
        ship_content(proposal, "", fmt="md")


def test_export_wrapped_markdown_and_html(tmp_path: Path) -> None:
    report = _make_wrapped_report()
    md = export_wrapped_markdown(report)
    assert "# Tacit Wrapped — Weekly Wrapped" in md
    assert "| Trace Events | 142 |" in md
    assert "36:1" in md
    assert "Pooled HTTP Keep-Alive Fix" in md
    assert "tacit-demo" in md
    assert "Keep-Alive Retry Guard" in md
    assert "Reuse pooled HTTP keep-alive sessions" in md

    export_dir = (tmp_path / "wrapped").resolve()
    out_path_str = export_wrapped_html(report, str(export_dir))
    out_path = Path(out_path_str).resolve()
    assert out_path.exists()
    assert out_path.is_relative_to(export_dir)
    assert out_path.suffix == ".html"

    html_doc = out_path.read_text(encoding="utf-8")
    assert html_doc.startswith("<!DOCTYPE html>")
    assert "<style>" in html_doc
    assert "class=\"kpi-grid\"" in html_doc
    assert "class=\"spark-grid\"" in html_doc
    assert "Pooled HTTP Keep-Alive Fix" in html_doc
    assert "Keep-Alive Retry Guard" in html_doc
    assert "36:1" in html_doc
    assert "<script>alert('xss')</script>" not in html_doc
    assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in html_doc
    assert "<img src=x onerror=alert(1)>" not in html_doc
    assert "&lt;img src=x onerror=alert(1)&gt;" in html_doc
    assert "</html>" in html_doc


# ── 3. tacit.mcp.server JSON-RPC 2.0 Tests ────────────────────────────────────


def test_mcp_lifecycle_ping_and_tools_list(seeded_db: TacitDB) -> None:
    from tacit.mcp import server as mcp_server

    assert isinstance(mcp_server.TOOL_DEFINITIONS, list)
    assert len(mcp_server.TOOL_DEFINITIONS) == 8

    init_resp = mcp_server.handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0.0"},
            },
        },
        seeded_db,
    )
    assert init_resp is not None
    assert init_resp["jsonrpc"] == "2.0"
    assert init_resp["id"] == 1
    assert "error" not in init_resp
    init_result = init_resp["result"]
    assert "protocolVersion" in init_result
    assert "capabilities" in init_result
    assert init_result["serverInfo"]["name"] == "tacit-mcp"
    assert init_result["serverInfo"]["version"]

    notif_resp = mcp_server.handle_rpc_message(
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        seeded_db,
    )
    assert notif_resp is None

    ping_resp = mcp_server.handle_rpc_message(
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        seeded_db,
    )
    assert ping_resp is not None
    assert ping_resp["jsonrpc"] == "2.0"
    assert ping_resp["id"] == 2
    assert "error" not in ping_resp
    assert isinstance(ping_resp["result"], dict)

    list_resp = mcp_server.handle_rpc_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        seeded_db,
    )
    assert list_resp is not None
    assert list_resp["jsonrpc"] == "2.0"
    assert list_resp["id"] == 3
    tools = list_resp["result"]["tools"]
    assert len(tools) == 8
    names = {tool["name"] for tool in tools}
    assert names == EXPECTED_MCP_TOOLS
    for tool in tools:
        assert isinstance(tool.get("description"), str) and tool["description"].strip()
        schema = tool.get("inputSchema")
        assert isinstance(schema, dict) and schema.get("type") == "object"


def test_mcp_tools_call_all_five_tools(seeded_db: TacitDB) -> None:
    from tacit.mcp import server as mcp_server

    def call_tool(req_id: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        resp = mcp_server.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            seeded_db,
        )
        assert resp is not None
        assert resp["jsonrpc"] == "2.0"
        assert resp["id"] == req_id
        return _extract_tool_payload(resp)

    search_payload = call_tool(
        10,
        "tacit_search_dark_knowledge",
        {"query": "keepalive_reset_invariant", "limit": 5},
    )
    assert search_payload["count"] >= 1
    assert any("keepalive_reset_invariant" in h["snippet"].lower() for h in search_payload["hits"])

    dead_ends_payload = call_tool(
        11,
        "tacit_query_dead_ends",
        {"project": "tacit-demo", "query": "polling", "limit": 5},
    )
    assert dead_ends_payload["count"] == 1
    assert "short-interval polling" in dead_ends_payload["dead_ends"][0]["failure_signal"]
    assert dead_ends_payload["dead_ends"][0]["episode_id"] == "ep-001"

    morning_payload = call_tool(12, "tacit_get_morning_reentry", {})
    assert morning_payload["focus_project"] == "tacit-demo"
    assert "ep-001" in morning_payload["source_episode_ids"]

    invariants_payload = call_tool(
        13,
        "tacit_list_project_invariants",
        {"project": "tacit-demo", "limit": 10},
    )
    assert invariants_payload["count"] >= 2
    source_types = {item["source_type"] for item in invariants_payload["invariants"]}
    assert source_types == {"skill_proposal", "episode"}

    ep_payload = call_tool(
        14,
        "tacit_get_episode_context",
        {"episode_id": "ep-001"},
    )
    assert ep_payload["episode"]["episode_id"] == "ep-001"
    assert "keepalive_reset_invariant" in ep_payload["context_restore_prompt"]
    assert {ev["event_id"] for ev in ep_payload["trace_events"]} == {
        "ev-err-001",
        "ev-rec-001",
        "ev-git-001",
    }
    assert ep_payload["missing_event_ids"] == []


def test_mcp_v2_folio_tools(seeded_db: TacitDB) -> None:
    from tacit.mcp import server as mcp_server

    seeded_db.upsert_folio_v2(
        "2026-12-27",
        "sha-v2",
        "demo-model",
        "openai_compatible",
        {
            "id": "2026-12-27",
            "shortDate": "12.27",
            "displayDate": "DEC 27",
            "weekday": "SUNDAY",
            "shippedLabel": "1 项封盘",
            "flowLabel": "DEEP FLOW 3h 00m",
            "dayThesis": "Shipped clean-room single-package release.",
            "headline": "单包封版",
            "dayOverview": "All checks green.",
            "dayStats": [{"v": "0", "k": "leaks"}],
            "openLoops": ["Cut v2.1.0 tag"],
            "nextFirstCut": "Verify wheel contents.",
            "spectrum": [[10.0, 13.0, "ENGINEERING"]],
            "tiles": [
                {
                    "id": "t-1",
                    "track": "ENGINEERING",
                    "timeSpan": "10:00–13:00",
                    "title": "单包内嵌构建",
                    "metric": "0 Node",
                    "summary": "Embedded SPA in wheel.",
                    "gfx": "lock",
                    "origin": "two repos",
                    "pivot": "artifacts glob",
                    "outcome": "single wheel",
                    "proofFile": "pyproject.toml",
                    "narrative": ["Bundled dist cleanly."],
                    "tacitLaw": "Always verify wheel entries via zipfile.",
                    "proofLines": [{"t": "add", "s": "+ tacit/_web_dist/index.html"}],
                    "resumeCmd": "pytest -q",
                    "starText": "Packaged full SPA inside Python wheel.",
                }
            ],
        },
        "2026-12-27T18:00:00+08:00",
    )

    def call_tool(req_id: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        resp = mcp_server.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            seeded_db,
        )
        assert resp is not None
        return _extract_tool_payload(resp)

    latest = call_tool(20, "tacit_get_latest_folio", {})
    assert latest["day"] == "2026-12-27"
    assert latest["folio"]["headline"] == "单包封版"

    laws = call_tool(21, "tacit_list_tacit_laws", {"track": "ENGINEERING", "query": "zipfile"})
    assert laws["count"] == 1
    assert "zipfile" in laws["laws"][0]["tacit_law"]

    baton = call_tool(22, "tacit_get_tomorrows_baton", {"day": "2026-12-27"})
    assert baton["next_first_cut"] == "Verify wheel contents."
    assert baton["open_loops"] == ["Cut v2.1.0 tag"]
    assert baton["resume_commands"][0]["resume_cmd"] == "pytest -q"


def test_mcp_unknown_method_and_unknown_tool_errors(seeded_db: TacitDB) -> None:
    from tacit.mcp import server as mcp_server

    unknown_method = mcp_server.handle_rpc_message(
        {"jsonrpc": "2.0", "id": 99, "method": "does/not/exist"},
        seeded_db,
    )
    assert unknown_method is not None
    assert unknown_method["jsonrpc"] == "2.0"
    assert unknown_method["id"] == 99
    assert unknown_method["error"]["code"] == -32601
    assert isinstance(unknown_method["error"].get("message"), str)

    unknown_tool = mcp_server.handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 100,
            "method": "tools/call",
            "params": {"name": "tacit_nonexistent_tool", "arguments": {}},
        },
        seeded_db,
    )
    assert unknown_tool is not None
    assert unknown_tool["jsonrpc"] == "2.0"
    assert unknown_tool["id"] == 100
    assert unknown_tool["result"]["isError"] is True
    err_payload = json.loads(unknown_tool["result"]["content"][0]["text"])
    assert "unknown tool" in err_payload["error"].lower()

    missing_ep = mcp_server.handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {"name": "tacit_get_episode_context", "arguments": {"episode_id": "missing-id"}},
        },
        seeded_db,
    )
    assert missing_ep is not None
    assert missing_ep["result"]["isError"] is True


def test_mcp_build_config_snippets(isolated_home: Path) -> None:
    from tacit.mcp import server as mcp_server

    snippets = mcp_server.build_mcp_config_snippets()
    serialized = json.dumps(snippets)
    assert json.loads(serialized) == snippets
    assert set(snippets.keys()) == {"antigravity", "claude_code", "codex"}

    for key in ("antigravity", "claude_code"):
        entry = snippets[key]["mcpServers"]["tacit"]
        assert entry["command"]
        assert entry["args"] == ["-m", "tacit.mcp.server"]

    codex_entry = snippets["codex"]["mcp_servers"]["tacit"]
    assert codex_entry["command"]
    assert codex_entry["args"] == ["-m", "tacit.mcp.server"]
