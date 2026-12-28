"""Shared pytest fixtures for isolated Tacit test runs."""

from __future__ import annotations

from pathlib import Path

import pytest

from tacit.core.db import TacitDB
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import make_event_id


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate TACIT_HOME (config, DB, exports, packs) inside tmp_path."""
    home = tmp_path / ".tacit"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TACIT_HOME", str(home))
    return home


@pytest.fixture
def temp_db(isolated_home: Path) -> TacitDB:
    """Return a fresh, schema-initialized TacitDB under isolated_home."""
    return TacitDB(isolated_home / "tacit.db")


@pytest.fixture
def sample_events() -> list[TraceEvent]:
    """Return rich TraceEvent fixtures across agy, codex, claude_code, git, and harbor.

    Includes multi-project timelines and explicit tool_failure -> tool_recovery chains
    so downstream graph, council, search, and privacy tests share realistic data.
    """
    specs: list[dict[str, object]] = [
        # ── agy: Tacit architecture intent & final summary ──
        {
            "source": "agy",
            "identity": "agy-sess-001:turn-1",
            "kind": "user_intent",
            "occurred_at": "2026-12-26T09:10:00+08:00",
            "day": "2026-12-26",
            "thread_id": "agy-sess-001",
            "project": "Tacit",
            "cwd": "/Users/dev/Documents/Projects/self/Tacit",
            "title": "Design privacy-first FTS5 store",
            "role": "user",
            "excerpt": "Build a local-first SQLite WAL + FTS5 event store with time-range incineration.",
            "source_ref": "/Users/dev/.gemini/antigravity/brain/agy-sess-001/transcript.jsonl#L1",
            "is_error": False,
            "metadata": {"session_id": "agy-sess-001", "turn": 1},
        },
        {
            "source": "agy",
            "identity": "agy-sess-001:turn-2",
            "kind": "assistant_final",
            "occurred_at": "2026-12-26T09:28:00+08:00",
            "day": "2026-12-26",
            "thread_id": "agy-sess-001",
            "project": "Tacit",
            "cwd": "/Users/dev/Documents/Projects/self/Tacit",
            "title": "Delivered WAL + FTS5 schema plan",
            "role": "assistant",
            "excerpt": "Proposed unicode61 FTS5 indexing paired with chunked deletes in incinerate_window().",
            "source_ref": "/Users/dev/.gemini/antigravity/brain/agy-sess-001/transcript.jsonl#L18",
            "is_error": False,
            "metadata": {"session_id": "agy-sess-001", "turn": 2},
        },
        # ── codex: tool_call -> tool_failure -> tool_recovery chain ──
        {
            "source": "codex",
            "identity": "codex-th-101:step-1",
            "kind": "tool_call",
            "occurred_at": "2026-12-26T10:05:00+08:00",
            "day": "2026-12-26",
            "thread_id": "codex-th-101",
            "project": "Tacit",
            "cwd": "/Users/dev/Documents/Projects/self/Tacit",
            "title": "Run pytest for FTS5 query parser",
            "role": "tool",
            "excerpt": "pytest tests/test_fts.py -k quote_escape",
            "source_ref": "/Users/dev/.codex/sessions/2026/12/26/rollout-101.jsonl#L4",
            "is_error": False,
            "metadata": {"tool": "shell", "command": "pytest tests/test_fts.py -k quote_escape"},
        },
        {
            "source": "codex",
            "identity": "codex-th-101:step-2",
            "kind": "tool_failure",
            "occurred_at": "2026-12-26T10:06:30+08:00",
            "day": "2026-12-26",
            "thread_id": "codex-th-101",
            "project": "Tacit",
            "cwd": "/Users/dev/Documents/Projects/self/Tacit",
            "title": "FTS5 MATCH syntax error on unquoted colon",
            "role": "tool",
            "excerpt": "sqlite3.OperationalError: fts5: syntax error near ':' when querying error:timeout",
            "source_ref": "/Users/dev/.codex/sessions/2026/12/26/rollout-101.jsonl#L9",
            "is_error": True,
            "metadata": {"tool": "shell", "exit_code": 1, "failure_class": "fts5_syntax"},
        },
        {
            "source": "codex",
            "identity": "codex-th-101:step-3",
            "kind": "tool_recovery",
            "occurred_at": "2026-12-26T10:12:00+08:00",
            "day": "2026-12-26",
            "thread_id": "codex-th-101",
            "project": "Tacit",
            "cwd": "/Users/dev/Documents/Projects/self/Tacit",
            "title": "Quoted FTS5 tokens and added LIKE fallback",
            "role": "tool",
            "excerpt": "Wrapped each token in double quotes with OperationalError LIKE fallback; 12/12 tests passed.",
            "source_ref": "/Users/dev/.codex/sessions/2026/12/26/rollout-101.jsonl#L15",
            "is_error": False,
            "metadata": {"tool": "shell", "exit_code": 0, "recovered_from": "codex-th-101:step-2"},
        },
        # ── claude_code: user_intent -> tool_failure -> tool_recovery chain ──
        {
            "source": "claude_code",
            "identity": "cc-sess-202:step-1",
            "kind": "user_intent",
            "occurred_at": "2026-12-26T14:00:00+08:00",
            "day": "2026-12-26",
            "thread_id": "cc-sess-202",
            "project": "terminal-bench-task",
            "cwd": "/Users/dev/Documents/Projects/terminal-bench-task",
            "title": "Fix read-only SQLite lock timeout",
            "role": "user",
            "excerpt": "Collector hangs when Codex holds a WAL write lock during read-only inspection.",
            "source_ref": "/Users/dev/.claude/projects/-Users-dev-Documents-Projects-terminal-bench-task/cc-202.jsonl#L2",
            "is_error": False,
            "metadata": {"session_id": "cc-sess-202"},
        },
        {
            "source": "claude_code",
            "identity": "cc-sess-202:step-2",
            "kind": "tool_failure",
            "occurred_at": "2026-12-26T14:04:00+08:00",
            "day": "2026-12-26",
            "thread_id": "cc-sess-202",
            "project": "terminal-bench-task",
            "cwd": "/Users/dev/Documents/Projects/terminal-bench-task",
            "title": "SQLite database locked under default timeout",
            "role": "tool",
            "excerpt": "sqlite3.OperationalError: database is locked when opening WAL store without busy_timeout.",
            "source_ref": "/Users/dev/.claude/projects/-Users-dev-Documents-Projects-terminal-bench-task/cc-202.jsonl#L11",
            "is_error": True,
            "metadata": {"tool": "bash", "exit_code": 1, "failure_class": "sqlite_locked"},
        },
        {
            "source": "claude_code",
            "identity": "cc-sess-202:step-3",
            "kind": "tool_recovery",
            "occurred_at": "2026-12-26T14:09:30+08:00",
            "day": "2026-12-26",
            "thread_id": "cc-sess-202",
            "project": "terminal-bench-task",
            "cwd": "/Users/dev/Documents/Projects/terminal-bench-task",
            "title": "Enforced mode=ro, query_only=ON, busy_timeout=3000",
            "role": "tool",
            "excerpt": "Switched adapter to readonly_sqlite() URI with PRAGMA busy_timeout=3000 and rollback on exit.",
            "source_ref": "/Users/dev/.claude/projects/-Users-dev-Documents-Projects-terminal-bench-task/cc-202.jsonl#L19",
            "is_error": False,
            "metadata": {"tool": "bash", "exit_code": 0, "recovered_from": "cc-sess-202:step-2"},
        },
        # ── git: commits documenting shipped invariants ──
        {
            "source": "git",
            "identity": "git:tacit:a1b2c3d4",
            "kind": "git_commit",
            "occurred_at": "2026-12-26T15:30:00+08:00",
            "day": "2026-12-26",
            "thread_id": "git-Tacit",
            "project": "Tacit",
            "cwd": "/Users/dev/Documents/Projects/self/Tacit",
            "title": "feat(security): enforce read-only git and sqlite adapters",
            "role": "observation",
            "excerpt": "commit a1b2c3d4: added safe_git_cmd flags and PRAGMA query_only=ON guardrails (3 files changed).",
            "source_ref": "/Users/dev/Documents/Projects/self/Tacit/.git#a1b2c3d4",
            "is_error": False,
            "metadata": {"commit_sha": "a1b2c3d4", "files_changed": 3},
        },
        {
            "source": "git",
            "identity": "git:tbt:e5f6g7h8",
            "kind": "git_commit",
            "occurred_at": "2026-12-27T11:20:00+08:00",
            "day": "2026-12-27",
            "thread_id": "git-terminal-bench-task",
            "project": "terminal-bench-task",
            "cwd": "/Users/dev/Documents/Projects/terminal-bench-task",
            "title": "fix(task): stabilize Dockerfile pip cache layer",
            "role": "observation",
            "excerpt": "commit e5f6g7h8: pinned wheel versions to avoid flaky Harbor container rebuilds.",
            "source_ref": "/Users/dev/Documents/Projects/terminal-bench-task/.git#e5f6g7h8",
            "is_error": False,
            "metadata": {"commit_sha": "e5f6g7h8", "files_changed": 2},
        },
        # ── harbor: experiment failure -> recovery -> passing benchmark ──
        {
            "source": "harbor",
            "identity": "harbor-job-42:trial-1",
            "kind": "tool_failure",
            "occurred_at": "2026-12-27T16:00:00+08:00",
            "day": "2026-12-27",
            "thread_id": "harbor-job-42",
            "project": "harbor-workflow",
            "cwd": "/Users/dev/Documents/Projects/harbor-workflow",
            "title": "Harbor trial 1 failed verifier exit check",
            "role": "observation",
            "excerpt": "reward=0.0 on terminal-bench-task: missing UTF-8 locale caused pytest assertion mismatch.",
            "source_ref": "/Users/dev/Documents/Projects/harbor-workflow/jobs/job-42/trial-1/result.json",
            "is_error": True,
            "metadata": {"job_id": "job-42", "trial": 1, "reward": 0.0},
        },
        {
            "source": "harbor",
            "identity": "harbor-job-42:trial-2",
            "kind": "tool_recovery",
            "occurred_at": "2026-12-27T16:25:00+08:00",
            "day": "2026-12-27",
            "thread_id": "harbor-job-42",
            "project": "harbor-workflow",
            "cwd": "/Users/dev/Documents/Projects/harbor-workflow",
            "title": "Harbor trial 2 recovered after setting LC_ALL",
            "role": "observation",
            "excerpt": "Set LC_ALL=C.UTF-8 in verifier env; pytest suite exited 0 across 18 assertions.",
            "source_ref": "/Users/dev/Documents/Projects/harbor-workflow/jobs/job-42/trial-2/result.json",
            "is_error": False,
            "metadata": {"job_id": "job-42", "trial": 2, "reward": 1.0, "recovered_from": "harbor-job-42:trial-1"},
        },
        {
            "source": "harbor",
            "identity": "harbor-job-42:summary",
            "kind": "experiment_result",
            "occurred_at": "2026-12-27T16:30:00+08:00",
            "day": "2026-12-27",
            "thread_id": "harbor-job-42",
            "project": "harbor-workflow",
            "cwd": "/Users/dev/Documents/Projects/harbor-workflow",
            "title": "Harbor benchmark batch completed (pass@1 = 1.0)",
            "role": "observation",
            "excerpt": "job-42 mean_reward=1.00 across 2/2 verification checks after UTF-8 locale invariant fix.",
            "source_ref": "/Users/dev/Documents/Projects/harbor-workflow/jobs/job-42/summary.json",
            "is_error": False,
            "metadata": {"job_id": "job-42", "mean_reward": 1.0, "trials": 2},
        },
        # ── agy follow-up on day 2 ──
        {
            "source": "agy",
            "identity": "agy-sess-002:turn-1",
            "kind": "user_intent",
            "occurred_at": "2026-12-27T18:05:00+08:00",
            "day": "2026-12-27",
            "thread_id": "agy-sess-002",
            "project": "Tacit",
            "cwd": "/Users/dev/Documents/Projects/self/Tacit",
            "title": "Add red-team security regression suite",
            "role": "user",
            "excerpt": "Write red-team tests covering secret redaction, readonly SQLite, lark whitelist, and incineration.",
            "source_ref": "/Users/dev/.gemini/antigravity/brain/agy-sess-002/transcript.jsonl#L1",
            "is_error": False,
            "metadata": {"session_id": "agy-sess-002", "turn": 1},
        },
    ]

    events: list[TraceEvent] = []
    for spec in specs:
        source = str(spec["source"])
        identity = str(spec["identity"])
        kind = str(spec["kind"])
        excerpt = str(spec["excerpt"])
        events.append(
            TraceEvent(
                event_id=make_event_id(source, identity, kind, excerpt),
                source=source,
                kind=kind,
                occurred_at=str(spec["occurred_at"]),
                day=str(spec["day"]),
                thread_id=str(spec["thread_id"]),
                project=str(spec["project"]),
                cwd=str(spec["cwd"]),
                title=str(spec["title"]),
                role=str(spec["role"]),
                excerpt=excerpt,
                source_ref=str(spec["source_ref"]),
                is_error=bool(spec["is_error"]),
                metadata=dict(spec["metadata"]),  # type: ignore[arg-type]
            )
        )
    return events
