"""P2 acceptance tests for Tacit agent loop: hooks, MCP server, skill shipper, and collectors."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from tacit.collectors.agy import AGYCollector
from tacit.collectors.base import CollectorContext
from tacit.collectors.claude_code import ClaudeCodeCollector
from tacit.collectors.codex import CodexCollector
from tacit.core.config import TacitConfig
from tacit.core.db import TacitDB
from tacit.core.schemas import ProposalCard, ScoreBreakdown
from tacit.hooks import installer
from tacit.hooks.entry import run_hook
from tacit.hooks.ingest import ingest_injection_logs
from tacit.hooks.installer import (
    install_hooks,
    is_ephemeral_uvx_path,
    uninstall_hooks,
)
from tacit.mcp.server import (
    READ_ONLY_TOOL_DEFINITIONS,
    WRITE_TOOL_DEFINITIONS,
    create_mcp_server,
)
from tacit.shippers.skill_shipper import ship_skill

FORBIDDEN_HOOK_IMPORTS = (
    "fastapi",
    "pydantic",
    "typer",
    "rich",
    "httpx",
    "yaml",
    "tacit.core.config",
    "tacit.core.db",
)

EXPECTED_READ_ONLY_TOOLS = {
    "tacit_search_dark_knowledge",
    "tacit_query_dead_ends",
    "tacit_get_morning_reentry",
    "tacit_list_project_invariants",
    "tacit_get_episode_context",
    "tacit_get_latest_folio",
    "tacit_list_tacit_laws",
    "tacit_get_tomorrows_baton",
}
EXPECTED_WRITE_TOOLS = {
    "tacit_record_knowledge",
    "tacit_feedback",
    "tacit_log_note",
}


def _utc_iso(days_ago: int = 0) -> str:
    dt = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _write_config(home: Path, data: dict[str, Any]) -> Path:
    cfg_path = home / "config.json"
    cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg_path


def _insert_knowledge_row(
    db: TacitDB,
    *,
    item_id: str,
    kind: str,
    project: str,
    title: str,
    body: str = "",
    trigger_terms: str = "",
    status: str = "active",
    confidence: float = 0.9,
    valid_from: str | None = None,
    recorded_at: str | None = None,
    updated_at: str | None = None,
    origin: str = "extracted",
    evidence_json: str = '["ev-1"]',
    stats_json: str = "{}",
) -> None:
    ts = _utc_iso(0)
    vf = valid_from or ts
    ra = recorded_at or ts
    ua = updated_at or ts
    with db._lock, db._conn() as conn:
        conn.execute(
            """
            INSERT INTO knowledge_items (
                item_id, kind, project, title, body, trigger_terms, status,
                confidence, valid_from, valid_to, recorded_at, superseded_by,
                origin, origin_ref, evidence_json, day_root, stats_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, '', ?, '', ?, '', ?, ?)
            """,
            (
                item_id,
                kind,
                project,
                title,
                body,
                trigger_terms,
                status,
                confidence,
                vf,
                ra,
                origin,
                evidence_json,
                stats_json,
                ua,
            ),
        )
        conn.execute(
            """
            INSERT INTO knowledge_fts (item_id, title, body, trigger_terms, project)
            VALUES (?, ?, ?, ?, ?)
            """,
            (item_id, title, body, trigger_terms, project),
        )


def _make_skill_proposal(
    *,
    proposal_id: str = "prop-demo-001",
    artifact_name: str = "cache-warm-guard",
    markdown: str = "# Cache Warm Guard\n\nPreload shard metadata before traffic shifts.\n",
) -> ProposalCard:
    return ProposalCard(
        proposal_id=proposal_id,
        run_id="run-demo-01",
        pack_id="demo-pack",
        proposal_type="skill",
        status="accepted",
        title="Cache Warm Guard",
        sharp_claim="Preload shard metadata before traffic shifts to prevent cold-start storms.",
        why_survived="Verified in fictional benchmark run.",
        artifact_name=artifact_name,
        artifact_markdown=markdown,
        preview_excerpt="Preload shard metadata before traffic shifts.",
        scarcity_tag="Invariant",
        estimated_leverage="High",
        red_team_score=9.1,
        score_breakdown=ScoreBreakdown(
            evidence_grounding=9.2,
            novelty_scarcity=9.0,
            leverage_reusability=9.1,
            anti_slop_clarity=9.0,
            taste_alignment=9.2,
            verified_anchor_ratio=1.0,
        ),
        anchor_event_ids=["ev-demo-1"],
        episode_ids=["ep-demo-1"],
        project="alpha-svc",
        created_at="2026-12-28T06:00:00Z",
        updated_at="2026-12-28T06:00:00Z",
    )


def _make_collector_ctx(fake_home: Path) -> CollectorContext:
    start = datetime(2026, 12, 28, 0, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    until = datetime(2026, 12, 29, 0, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    return CollectorContext(
        start=start,
        until=until,
        home=fake_home,
        config=TacitConfig(),
        rescan=True,
    )


# ── 1. Import isolation check ────────────────────────────────────────────────


def test_hook_entry_import_isolation(isolated_home: Path) -> None:
    env = dict(os.environ)
    env["TACIT_HOME"] = str(isolated_home)
    proc = subprocess.run(
        [sys.executable, "-X", "importtime", "-m", "tacit.hooks.entry"],
        input="{}",
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""

    imported: set[str] = set()
    for line in proc.stderr.splitlines():
        if not line.startswith("import time:") or "|" not in line:
            continue
        mod = line.rsplit("|", 1)[-1].strip()
        if mod and mod != "imported package":
            imported.add(mod)

    violations = sorted(
        mod
        for mod in imported
        for forbidden in FORBIDDEN_HOOK_IMPORTS
        if mod == forbidden or mod.startswith(forbidden + ".")
    )
    assert not violations, f"Forbidden modules loaded by tacit.hooks.entry: {violations}"


# ── 2. Scale & latency benchmark (10,000 knowledge_items) ────────────────────


def test_hook_prompt_scale_and_latency_p95(isolated_home: Path, temp_db: TacitDB) -> None:
    now_iso = _utc_iso(0)
    total = 10_000
    target_count = 20

    item_rows: list[tuple[Any, ...]] = []
    fts_rows: list[tuple[Any, ...]] = []
    for i in range(total):
        item_id = f"K{i:010x}"
        if i < target_count:
            title = f"Avoid pgbouncer transaction pooling reset on shard {i}"
            body = "Disable prepared statements when routing through pgbouncer transaction pool."
            triggers = "pgbouncer,transaction,pooling,prepared"
            kind = "dead_end"
            project = "alpha-svc"
        else:
            title = f"Background record {i} for fictional subsystem mod{i % 97}"
            body = f"Synthetic note number {i} covering routine batch job {i % 53}."
            triggers = f"mod{i % 97},batch{i % 53}"
            kind = "decision" if i % 2 == 0 else "invariant"
            project = f"proj-{i % 15}"

        item_rows.append(
            (
                item_id,
                kind,
                project,
                title,
                body,
                triggers,
                "active",
                0.92 if i < target_count else 0.65,
                now_iso,
                "",
                now_iso,
                "",
                "extracted",
                "",
                '["ev-bench-1"]',
                "",
                "{}",
                now_iso,
            )
        )
        fts_rows.append((item_id, title, body, triggers, project))

    with temp_db._lock, temp_db._conn() as conn:
        conn.executemany(
            """
            INSERT INTO knowledge_items (
                item_id, kind, project, title, body, trigger_terms, status,
                confidence, valid_from, valid_to, recorded_at, superseded_by,
                origin, origin_ref, evidence_json, day_root, stats_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            item_rows,
        )
        conn.executemany(
            """
            INSERT INTO knowledge_fts (item_id, title, body, trigger_terms, project)
            VALUES (?, ?, ?, ?, ?)
            """,
            fts_rows,
        )

    latencies_ms: list[float] = []
    for run_idx in range(20):
        t0 = time.perf_counter()
        output, log_entry = run_hook(
            "prompt",
            {
                "cwd": "/home/dev/workspace/alpha-svc",
                "session_id": f"bench-session-{run_idx}",
                "prompt": "Why does pgbouncer transaction pooling reset prepared queries?",
            },
            agent="claude",
            home=isolated_home,
        )
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        assert output is not None
        assert log_entry is not None
        # Confirm valid JSON round-trip and expected deep link + #K ID format.
        decoded = json.loads(json.dumps(output, ensure_ascii=False))
        ctx_text = decoded["hookSpecificOutput"]["additionalContext"]
        assert re.search(r"#K[0-9a-f]{10}\b", ctx_text)
        assert re.search(r"http://127\.0\.0\.1:\d+/memory/K[0-9a-f]{10}\b", ctx_text)

    ordered = sorted(latencies_ms)
    p95_ms = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
    assert p95_ms < 150.0, f"Expected p95 < 150ms across 10k items, got {p95_ms:.2f}ms"


# ── 3. Fault silence ─────────────────────────────────────────────────────────


def test_hook_fault_silence(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "cwd": "/home/dev/workspace/alpha-svc",
        "session_id": "fault-sess-1",
        "prompt": "Explain sqlite wal locking timeout",
    }

    # (a) Missing DB
    assert run_hook("prompt", payload, home=isolated_home) == (None, None)

    # (b) Corrupt DB file
    db_path = isolated_home / "tacit.db"
    db_path.write_bytes(b"not a valid sqlite database payload" * 16)
    assert run_hook("prompt", payload, home=isolated_home) == (None, None)

    # Replace with a valid DB containing an active matching item so switches are truly exercised.
    db_path.unlink()
    db = TacitDB(db_path)
    _insert_knowledge_row(
        db,
        item_id="K000000a001",
        kind="invariant",
        project="alpha-svc",
        title="Sqlite wal locking timeout invariant",
        body="Always set busy_timeout when opening sqlite wal mode.",
        trigger_terms="sqlite,wal,locking,timeout",
    )

    # Sanity check: without fault switches, it DOES inject.
    ok_out, ok_log = run_hook("prompt", payload, home=isolated_home)
    assert ok_out is not None and ok_log is not None

    # (c) hooks/disabled kill switch
    disabled_flag = isolated_home / "hooks" / "disabled"
    disabled_flag.parent.mkdir(parents=True, exist_ok=True)
    disabled_flag.write_text("disabled", encoding="utf-8")
    assert run_hook("prompt", {**payload, "session_id": "fault-sess-2"}, home=isolated_home) == (
        None,
        None,
    )
    disabled_flag.unlink()

    # (d) collection_paused=True
    _write_config(isolated_home, {"collection_paused": True})
    assert run_hook("prompt", {**payload, "session_id": "fault-sess-3"}, home=isolated_home) == (
        None,
        None,
    )
    _write_config(isolated_home, {"collection_paused": False})

    # (e) Tiny budget_ms=0.001
    assert run_hook(
        "prompt",
        {**payload, "session_id": "fault-sess-4"},
        home=isolated_home,
        budget_ms=0.001,
    ) == (None, None)

    # Verify CLI exits 0 silently under fault conditions (invalid JSON and disabled flag).
    disabled_flag.write_text("1", encoding="utf-8")
    monkeypatch.setenv("TACIT_HOME", str(isolated_home))
    proc = subprocess.run(
        [sys.executable, "-m", "tacit.hooks.entry", "prompt", "--home", str(isolated_home)],
        input="{not-json",
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""
    assert proc.stderr == ""


# ── 4. Event formatting & per-session deduplication ──────────────────────────


def test_hook_event_formats_and_session_dedup(isolated_home: Path, temp_db: TacitDB) -> None:
    _insert_knowledge_row(
        temp_db,
        item_id="K000000b001",
        kind="invariant",
        project="demo-app",
        title="Pin retry backoff jitter on grpc client",
        body="Always apply jittered backoff to grpc client retries.",
        trigger_terms="grpc,retry,backoff,jitter",
    )
    _insert_knowledge_row(
        temp_db,
        item_id="K000000b002",
        kind="dead_end",
        project="demo-app",
        title="Avoid sync fsync per metric row",
        body="Calling fsync per row stalled collector throughput.",
        trigger_terms="fsync,metric,collector,cmd:rm -rf dist",
        confidence=0.95,
        valid_from=_utc_iso(2),
    )
    _insert_knowledge_row(
        temp_db,
        item_id="K000000b003",
        kind="dead_end",
        project="demo-app",
        title="Stale dead end older than thirty days",
        body="This old dead end must be excluded from SessionStart.",
        trigger_terms="stale,old",
        confidence=0.95,
        valid_from=_utc_iso(45),
        recorded_at=_utc_iso(45),
        updated_at=_utc_iso(45),
    )
    _insert_knowledge_row(
        temp_db,
        item_id="K000000b004",
        kind="open_loop",
        project="demo-app",
        title="Finish token bucket telemetry rollover",
        body="Verify hourly bucket rollover under clock skew.",
        trigger_terms="token,bucket,rollover",
    )
    _insert_knowledge_row(
        temp_db,
        item_id="K000000b005",
        kind="invariant",
        project="demo-app",
        title="Unreviewed candidate must not inject",
        body="grpc retry backoff candidate item",
        trigger_terms="grpc,retry,backoff",
        status="candidate",
    )

    # SessionStart formatting (Claude vs Codex)
    ss_out, ss_log = run_hook(
        "session-start",
        {"cwd": "/home/dev/workspace/demo-app", "session_id": "ss-claude"},
        agent="claude",
        home=isolated_home,
    )
    assert ss_out is not None and ss_log is not None
    assert ss_out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    ss_ctx = ss_out["hookSpecificOutput"]["additionalContext"]
    assert '<tacit-memory project="demo-app"' in ss_ctx
    assert "#K000000b001" in ss_ctx
    assert "#K000000b002" in ss_ctx
    assert "#K000000b004" in ss_ctx
    assert "#K000000b003" not in ss_ctx  # >30 days old dead_end excluded
    assert "#K000000b005" not in ss_ctx  # candidate excluded
    assert "http://127.0.0.1:7420/memory/K000000b001" in ss_ctx
    assert ss_log["decision"] == "inject"

    ss_codex, _ = run_hook(
        "session-start",
        {"cwd": "/home/dev/workspace/demo-app", "session_id": "ss-codex"},
        agent="codex",
        home=isolated_home,
    )
    assert ss_codex is not None
    assert "hookSpecificOutput" not in ss_codex
    assert "#K000000b001" in ss_codex["additionalContext"]

    # UserPromptSubmit formatting & per-session deduplication
    prompt_payload = {
        "cwd": "/home/dev/workspace/demo-app",
        "session_id": "prompt-dedup-1",
        "prompt": "How should we configure grpc retry backoff jitter?",
    }
    p_out1, p_log1 = run_hook("prompt", prompt_payload, agent="claude", home=isolated_home)
    assert p_out1 is not None and p_log1 is not None
    assert p_out1["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert p_log1["item_ids"] == ["K000000b001"]
    assert "#K000000b005" not in p_out1["hookSpecificOutput"]["additionalContext"]

    # Second identical prompt in the same session must NOT re-inject K000000b001
    p_out2, p_log2 = run_hook("prompt", prompt_payload, agent="claude", home=isolated_home)
    assert p_out2 is None and p_log2 is None

    # Different session still receives the matching item (Codex format check too)
    p_codex, p_codex_log = run_hook(
        "prompt",
        {**prompt_payload, "session_id": "prompt-dedup-2"},
        agent="codex",
        home=isolated_home,
    )
    assert p_codex is not None and p_codex_log is not None
    assert "hookSpecificOutput" not in p_codex
    assert "#K000000b001" in p_codex["additionalContext"]

    # PreToolUse is DISABLED by default
    pretool_payload = {
        "cwd": "/home/dev/workspace/demo-app",
        "session_id": "pretool-sess-1",
        "tool_name": "Bash",
        "tool_input": {"command": "DRY=1 rm -rf dist --verbose"},
    }
    assert run_hook("pretool", pretool_payload, agent="claude", home=isolated_home) == (None, None)

    # Enable pretool_guard -> returns permissionDecision="ask" ONLY, never "deny"
    _write_config(isolated_home, {"hooks": {"enabled": True, "pretool_guard": True}})
    pt_out, pt_log = run_hook("pretool", pretool_payload, agent="claude", home=isolated_home)
    assert pt_out is not None and pt_log is not None
    hso = pt_out["hookSpecificOutput"]
    assert hso["hookEventName"] == "PreToolUse"
    assert hso["permissionDecision"] == "ask"
    assert hso["permissionDecision"] != "deny"
    assert "#K000000b002" in hso["permissionDecisionReason"]
    assert "http://127.0.0.1:7420/memory/K000000b002" in hso["permissionDecisionReason"]
    assert pt_log["decision"] == "ask"

    # Non-Bash tools are never intercepted by pretool_guard
    non_bash = {**pretool_payload, "tool_name": "Read", "tool_input": {"file_path": "rm -rf dist"}}
    assert run_hook("pretool", non_bash, agent="claude", home=isolated_home) == (None, None)


# ── 5. install_hooks / uninstall_hooks & is_ephemeral_uvx_path ───────────────


def test_installer_idempotent_backups_and_uvx_guard(
    isolated_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claude_cfg = tmp_path / "claude" / "settings.json"
    codex_cfg = tmp_path / "codex" / "hooks.json"
    claude_cfg.parent.mkdir(parents=True)
    codex_cfg.parent.mkdir(parents=True)

    user_hook_cmd = "echo keep-user-hook"
    initial_data = {
        "theme": "compact-dark",
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": user_hook_cmd, "timeout": 5}]}
            ],
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": "echo keep-prompt", "timeout": 5}]}
            ],
        },
    }
    claude_cfg.write_text(json.dumps(initial_data), encoding="utf-8")
    codex_cfg.write_text(json.dumps(initial_data), encoding="utf-8")

    # Dry run does not write or create backups.
    dry = install_hooks(
        agent="all",
        events=("session", "prompt", "pretool"),
        dry_run=True,
        claude_settings_path=claude_cfg,
        codex_hooks_path=codex_cfg,
        hook_binary="/usr/local/bin/tacit-hook",
    )
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert list(claude_cfg.parent.glob("*.tacit-bak-*")) == []

    # First install writes hooks and creates timestamped backup.
    res1 = install_hooks(
        agent="all",
        events=("session", "prompt", "pretool"),
        claude_settings_path=claude_cfg,
        codex_hooks_path=codex_cfg,
        hook_binary="/usr/local/bin/tacit-hook",
    )
    assert res1["ok"] is True
    for agent_name in ("claude", "codex"):
        bak = Path(res1["targets"][agent_name]["backup_path"])
        assert bak.exists()
        assert re.search(r"\.tacit-bak-\d{8}T\d{6}Z", bak.name)

    # Second install is idempotent (no duplicate tacit-hook entries).
    res2 = install_hooks(
        agent="all",
        events=("session", "prompt", "pretool"),
        claude_settings_path=claude_cfg,
        codex_hooks_path=codex_cfg,
        hook_binary="/usr/local/bin/tacit-hook",
    )
    assert res2["ok"] is True
    for cfg_path in (claude_cfg, codex_cfg):
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert data["theme"] == "compact-dark"
        # Unrelated user hooks preserved
        ss_cmds = [h["command"] for g in data["hooks"]["SessionStart"] for h in g["hooks"]]
        assert user_hook_cmd in ss_cmds
        assert sum(1 for c in ss_cmds if "tacit-hook" in c) == 1
        ps_cmds = [h["command"] for g in data["hooks"]["UserPromptSubmit"] for h in g["hooks"]]
        assert "echo keep-prompt" in ps_cmds
        assert sum(1 for c in ps_cmds if "tacit-hook" in c) == 1
        pt_groups = data["hooks"]["PreToolUse"]
        assert len(pt_groups) == 1 and pt_groups[0]["matcher"] == "Bash"

    # Uninstall removes only tacit-hook entries and creates backup.
    un1 = uninstall_hooks(
        agent="all",
        claude_settings_path=claude_cfg,
        codex_hooks_path=codex_cfg,
    )
    assert un1["ok"] is True
    for agent_name, cfg_path in (("claude", claude_cfg), ("codex", codex_cfg)):
        target = un1["targets"][agent_name]
        assert target["removed_count"] == 3
        assert Path(target["backup_path"]).exists()
        after = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert after["theme"] == "compact-dark"
        assert "PreToolUse" not in after["hooks"]
        remaining_ss = [h["command"] for g in after["hooks"]["SessionStart"] for h in g["hooks"]]
        assert remaining_ss == [user_hook_cmd]

    # Second uninstall is idempotent.
    un2 = uninstall_hooks(
        agent="all",
        claude_settings_path=claude_cfg,
        codex_hooks_path=codex_cfg,
    )
    assert un2["targets"]["claude"]["removed_count"] == 0
    assert un2["targets"]["codex"]["removed_count"] == 0

    # Ephemeral uvx path detection.
    assert is_ephemeral_uvx_path("/Users/dev/.cache/uv/archive-v0/abc123/bin/tacit-hook")
    assert is_ephemeral_uvx_path("/tmp/uvx-xyz789/bin/tacit-hook")
    assert is_ephemeral_uvx_path("/var/folders/aa/bb/T/uv-cache/environments-v0/demo/bin/tacit-hook")
    assert is_ephemeral_uvx_path("/home/dev/.local/share/uvx/tacit/bin/tacit-hook")
    assert not is_ephemeral_uvx_path("/usr/local/bin/tacit-hook")
    assert not is_ephemeral_uvx_path("/opt/homebrew/bin/tacit-hook")
    assert not is_ephemeral_uvx_path("")

    # install_hooks refuses ephemeral uvx resolved binary.
    monkeypatch.setattr(installer.sys, "executable", "/usr/local/bin/python3")
    monkeypatch.setattr(
        installer,
        "resolve_hook_binary",
        lambda: "/Users/dev/.cache/uv/archive-v0/temp999/bin/tacit-hook",
    )
    with pytest.raises(RuntimeError, match="ephemeral uvx"):
        install_hooks(
            agent="claude",
            claude_settings_path=claude_cfg,
            codex_hooks_path=codex_cfg,
        )


# ── 6. ingest_injection_logs ─────────────────────────────────────────────────


def test_ingest_injection_logs_rotates_and_bumps_stats(
    isolated_home: Path,
    temp_db: TacitDB,
) -> None:
    _insert_knowledge_row(
        temp_db,
        item_id="K1000000001",
        kind="invariant",
        project="alpha-svc",
        title="Item one",
        stats_json="{}",
    )
    _insert_knowledge_row(
        temp_db,
        item_id="K1000000002",
        kind="dead_end",
        project="alpha-svc",
        title="Item two",
        stats_json='{"injected": 2}',
    )

    log_path = isolated_home / "hooks" / "injections.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(
            {
                "at": "2026-12-28T10:00:00Z",
                "agent": "claude",
                "session_id": "s-1",
                "event": "prompt",
                "project": "alpha-svc",
                "item_ids": ["K1000000001", "K1000000002"],
                "chars": 180,
                "latency_ms": 14,
                "decision": "inject",
            }
        ),
        json.dumps(
            {
                "at": "2026-12-28T10:01:00Z",
                "agent": "claude",
                "session_id": "s-1",
                "event": "pretool",
                "project": "alpha-svc",
                "item_ids": ["K1000000001"],
                "chars": 120,
                "latency_ms": 9,
                "decision": "ask",
            }
        ),
        json.dumps(
            {
                "at": "2026-12-28T10:02:00Z",
                "agent": "codex",
                "session_id": "s-2",
                "event": "prompt",
                "project": "alpha-svc",
                "item_ids": ["K1000000002"],
                "chars": 0,
                "latency_ms": 5,
                "decision": "skip",
            }
        ),
        "{corrupt json line",
        "",
    ]
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    ingested = ingest_injection_logs(temp_db, home=isolated_home)
    assert ingested == 3
    assert not log_path.exists()
    assert list(log_path.parent.glob("injections.jsonl.processing-*")) == []

    with temp_db._conn() as conn:
        log_rows = conn.execute(
            "SELECT agent, session_id, event, decision, item_ids FROM injection_log ORDER BY id ASC"
        ).fetchall()
        assert len(log_rows) == 3
        assert log_rows[0]["decision"] == "inject"
        assert log_rows[1]["decision"] == "ask"
        assert log_rows[2]["decision"] == "skip"

        s1 = json.loads(
            conn.execute(
                "SELECT stats_json FROM knowledge_items WHERE item_id = 'K1000000001'"
            ).fetchone()["stats_json"]
        )
        s2 = json.loads(
            conn.execute(
                "SELECT stats_json FROM knowledge_items WHERE item_id = 'K1000000002'"
            ).fetchone()["stats_json"]
        )
    assert s1["injected"] == 2
    assert s2["injected"] == 3  # 2 initial + 1 inject (skip does not bump)

    assert ingest_injection_logs(temp_db, home=isolated_home) == 0


# ── 7. Official FastMCP SDK server ───────────────────────────────────────────


def test_mcp_fastmcp_tools_guards_and_candidate_isolation(
    isolated_home: Path,
    temp_db: TacitDB,
) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    assert len(READ_ONLY_TOOL_DEFINITIONS) == 8
    assert len(WRITE_TOOL_DEFINITIONS) == 3

    server = create_mcp_server(db=temp_db, client_name="demo-agent")
    tools = asyncio.run(server.list_tools())
    by_name = {t.name: t for t in tools}
    assert set(by_name.keys()) == EXPECTED_READ_ONLY_TOOLS | EXPECTED_WRITE_TOOLS
    for name in EXPECTED_READ_ONLY_TOOLS:
        assert by_name[name].annotations is not None
        assert by_name[name].annotations.readOnlyHint is True
    for name in EXPECTED_WRITE_TOOLS:
        assert by_name[name].annotations is not None
        assert by_name[name].annotations.readOnlyHint is False

    # write_enabled=False blocks all 3 write tools.
    _write_config(
        isolated_home,
        {"mcp": {"write_enabled": False, "max_writes_per_session": 30}},
    )
    with pytest.raises(ToolError, match="write_enabled=false"):
        asyncio.run(
            server.call_tool(
                "tacit_record_knowledge",
                {"kind": "dead_end", "title": "Blocked write item", "project": "demo-app"},
            )
        )
    with pytest.raises(ToolError, match="write_enabled=false"):
        asyncio.run(
            server.call_tool(
                "tacit_feedback",
                {"item_id": "K0000000001", "verdict": "helpful"},
            )
        )
    with pytest.raises(ToolError, match="write_enabled=false"):
        asyncio.run(server.call_tool("tacit_log_note", {"text": "Should be blocked"}))

    with temp_db._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0] == 0

    # Enable writes with default 30-write session cap.
    _write_config(
        isolated_home,
        {"mcp": {"write_enabled": True, "max_writes_per_session": 30}},
    )
    first_server = create_mcp_server(db=temp_db, client_name="demo-agent")
    recorded_id = ""
    for i in range(30):
        result = asyncio.run(
            first_server.call_tool(
                "tacit_record_knowledge",
                {
                    "kind": "dead_end",
                    "title": f"Unique zephyrcache hazard {i}",
                    "body": f"Avoid zephyrcache eviction storm scenario {i}.",
                    "project": "demo-app",
                },
            )
        )
        # FastMCP returns a list of TextContent blocks when structured_output=False.
        payload = json.loads(result[0].text)
        if i == 0:
            recorded_id = payload["item_id"]
        assert payload["status"] == "candidate"

    # 31st write in the same session MUST fail with cap reached (30).
    with pytest.raises(ToolError, match="cap reached \\(30\\)"):
        asyncio.run(
            first_server.call_tool(
                "tacit_record_knowledge",
                {"kind": "decision", "title": "Overflow write 31", "project": "demo-app"},
            )
        )

    # Confirm DB row has origin="agent" and status="candidate".
    with temp_db._conn() as conn:
        row = conn.execute(
            "SELECT origin, status FROM knowledge_items WHERE item_id = ?",
            (recorded_id,),
        ).fetchone()
    assert row is not None
    assert row["origin"] == "agent"
    assert row["status"] == "candidate"

    # run_hook MUST NOT inject agent-recorded candidate items.
    assert run_hook(
        "prompt",
        {
            "cwd": "/home/dev/workspace/demo-app",
            "session_id": "mcp-cand-check-1",
            "prompt": "How do we fix zephyrcache eviction storm hazard?",
        },
        home=isolated_home,
    ) == (None, None)
    assert run_hook(
        "session-start",
        {"cwd": "/home/dev/workspace/demo-app", "session_id": "mcp-cand-check-2"},
        home=isolated_home,
    ) == (None, None)


# ── 8. ship_skill records into shipped_skills ────────────────────────────────


def test_ship_skill_records_shipped_skills(
    isolated_home: Path,
    temp_db: TacitDB,
    tmp_path: Path,
) -> None:
    target_root = tmp_path / "skills_out"
    prop1 = _make_skill_proposal(
        proposal_id="prop-demo-001",
        artifact_name="cache-warm-guard",
        markdown="# Cache Warm Guard\n\nWarm shard cache before failover.\n",
    )
    paths1 = ship_skill(prop1, [str(target_root)], db=temp_db)
    assert len(paths1) == 1
    skill_file = Path(paths1[0])
    assert skill_file == (target_root / "cache-warm-guard" / "SKILL.md").resolve()
    written1 = skill_file.read_text(encoding="utf-8")
    digest1 = hashlib.sha256(written1.encode("utf-8")).hexdigest()

    with temp_db._conn() as conn:
        row1 = conn.execute(
            "SELECT slug, proposal_id, paths_json, content_digest, shipped_at FROM shipped_skills WHERE slug = ?",
            ("cache-warm-guard",),
        ).fetchone()
    assert row1 is not None
    assert row1["proposal_id"] == "prop-demo-001"
    assert json.loads(row1["paths_json"]) == paths1
    assert row1["content_digest"] == digest1
    assert row1["shipped_at"]

    # Re-shipping updated markdown updates shipped_skills digest and backs up prior file.
    prop2 = _make_skill_proposal(
        proposal_id="prop-demo-002",
        artifact_name="cache-warm-guard",
        markdown="# Cache Warm Guard\n\nUpdated procedure with health probe.\n",
    )
    paths2 = ship_skill(prop2, [str(target_root)], db=temp_db)
    written2 = Path(paths2[0]).read_text(encoding="utf-8")
    digest2 = hashlib.sha256(written2.encode("utf-8")).hexdigest()
    assert digest2 != digest1
    assert list(skill_file.parent.glob("SKILL.md.bak.*"))

    with temp_db._conn() as conn:
        row2 = conn.execute(
            "SELECT proposal_id, content_digest FROM shipped_skills WHERE slug = ?",
            ("cache-warm-guard",),
        ).fetchone()
    assert row2["proposal_id"] == "prop-demo-002"
    assert row2["content_digest"] == digest2


# ── 9. Collector skill_invoked & knowledge_refs detection ────────────────────


def test_collectors_detect_skill_invoked_and_knowledge_refs(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "fake_home"
    ts = "2026-12-28T10:15:00+08:00"
    ctx = _make_collector_ctx(fake_home)

    # Claude Code: Skill tool_use, SKILL.md path, and assistant #K refs (string + list)
    cc_file = fake_home / ".claude" / "projects" / "demo-proj" / "sess-cc-1.jsonl"
    cc_file.parent.mkdir(parents=True)
    cc_lines = [
        {
            "type": "assistant",
            "timestamp": ts,
            "sessionId": "cc-1",
            "uuid": "u1",
            "cwd": "/home/dev/workspace/demo-app",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Skill", "input": {"skill": "demo-deploy"}},
                    {
                        "type": "tool_use",
                        "id": "t2",
                        "name": "Read",
                        "input": {"file_path": "/home/dev/.claude/skills/debug-loop/SKILL.md"},
                    },
                    {
                        "type": "text",
                        "text": "Applied #K0123456789 and #Kabcdef0123; ignored #K0123456789a.",
                    },
                ]
            },
        },
        {
            "type": "assistant",
            "timestamp": "2026-12-28T10:16:00+08:00",
            "sessionId": "cc-1",
            "uuid": "u2",
            "cwd": "/home/dev/workspace/demo-app",
            "message": {"content": "Follow-up referencing #K0123456789 again."},
        },
    ]
    cc_file.write_text("\n".join(json.dumps(x) for x in cc_lines) + "\n", encoding="utf-8")

    cc_res = ClaudeCodeCollector().collect(ctx)
    cc_skills = {
        (ev.metadata.get("skill_slug"), ev.metadata.get("detection"))
        for ev in cc_res.events
        if ev.kind == "skill_invoked"
    }
    assert ("demo-deploy", "skill_tool") in cc_skills
    assert ("debug-loop", "skill_md_path") in cc_skills
    cc_refs = [ev.metadata.get("knowledge_refs") for ev in cc_res.events if ev.kind == "assistant_final"]
    assert ["K0123456789", "Kabcdef0123"] in cc_refs
    assert ["K0123456789"] in cc_refs

    # Codex: function_call SKILL.md path, CommandExecution SKILL.md path, and assistant #K ref
    cx_file = fake_home / ".codex" / "sessions" / "2026" / "12" / "28" / "rollout-cx-1.jsonl"
    cx_file.parent.mkdir(parents=True)
    cx_lines = [
        {
            "type": "session_meta",
            "timestamp": ts,
            "payload": {"id": "cx-1", "cwd": "/home/dev/workspace/demo-app"},
        },
        {
            "type": "response_item",
            "ordinal": 1,
            "timestamp": ts,
            "payload": {
                "type": "function_call",
                "name": "shell",
                "call_id": "c1",
                "arguments": json.dumps({"cmd": "cat /home/dev/.codex/skills/sql-audit/SKILL.md"}),
            },
        },
        {
            "type": "event_msg",
            "ordinal": 2,
            "timestamp": "2026-12-28T10:16:00+08:00",
            "payload": {
                "type": "item_completed",
                "item": {
                    "type": "CommandExecution",
                    "cwd": "/home/dev/workspace/demo-app",
                    "command": "head -n 20 /home/dev/.agents/skills/bench-runner/SKILL.md",
                    "exit_code": 0,
                    "status": "completed",
                    "aggregated_output": "ok",
                },
            },
        },
        {
            "type": "response_item",
            "ordinal": 3,
            "timestamp": "2026-12-28T10:17:00+08:00",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Confirmed via #K0123456789."}],
            },
        },
    ]
    cx_file.write_text("\n".join(json.dumps(x) for x in cx_lines) + "\n", encoding="utf-8")

    cx_res = CodexCollector().collect(ctx)
    cx_slugs = {ev.metadata.get("skill_slug") for ev in cx_res.events if ev.kind == "skill_invoked"}
    assert {"sql-audit", "bench-runner"}.issubset(cx_slugs)
    cx_refs = [ev.metadata.get("knowledge_refs") for ev in cx_res.events if ev.kind == "assistant_final"]
    assert ["K0123456789"] in cx_refs

    # AGY: PLANNER_RESPONSE tool_calls SKILL.md path and content #K ref
    agy_file = (
        fake_home
        / ".gemini"
        / "antigravity"
        / "brain"
        / "sess-agy-1"
        / ".system_generated"
        / "logs"
        / "transcript.jsonl"
    )
    agy_file.parent.mkdir(parents=True)
    agy_lines = [
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "created_at": ts,
            "tool_calls": [
                {
                    "name": "read_file",
                    "args": {"Path": "/home/dev/.gemini/skills/trace-guard/SKILL.md"},
                }
            ],
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "created_at": "2026-12-28T10:16:00+08:00",
            "content": "Resolved using #K0123456789 and #Kfedcba9876.",
        },
    ]
    agy_file.write_text("\n".join(json.dumps(x) for x in agy_lines) + "\n", encoding="utf-8")

    agy_res = AGYCollector().collect(ctx)
    agy_slugs = {ev.metadata.get("skill_slug") for ev in agy_res.events if ev.kind == "skill_invoked"}
    assert "trace-guard" in agy_slugs
    agy_refs = [ev.metadata.get("knowledge_refs") for ev in agy_res.events if ev.kind == "assistant_final"]
    assert ["K0123456789", "Kfedcba9876"] in agy_refs
