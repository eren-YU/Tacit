"""Isolated unit and privacy tests for all five AI session collectors (plus Codex memory)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tacit.collectors.agy import AGYCollector
from tacit.collectors.base import CollectorContext, CollectorResult
from tacit.collectors.claude_code import ClaudeCodeCollector
from tacit.collectors.codex import CodexCollector, CodexMemoryCollector
from tacit.collectors.dsh_zcode import DeepSeekHarnessCollector, ZCodeCollector
from tacit.core.config import PrivacyExclusionWindow, TacitConfig
from tacit.security.guardrails import REDACTED, TZ

WINDOW_START = datetime(2026, 12, 27, 0, 0, 0, tzinfo=TZ)
WINDOW_END = datetime(2026, 12, 28, 0, 0, 0, tzinfo=TZ)

# Distinct secret values that must NEVER appear unredacted in any collector output.
SECRET_SK = "sk-TacitTestSecretKey9876543210XYZ"
SECRET_GHP = "ghp_TacitFakeGitHubToken1234567890abcd"
SECRET_BEARER = "Bearer TacitFakeBearerValue987654"
SECRET_API_KV = 'api_key="TacitFakeApiKeyValue9999"'
SECRET_PWD_KV = "password=TacitFakePassword42"
SECRET_URL_RAW = "https://hooks.example.com/notify?token=TacitUrlQuerySecret777"
SECRET_URL_CLEAN = "https://hooks.example.com/notify"
SECRET_PEM = (
    "-----BEGIN PRIVATE KEY-----\n"
    "MIIEvQIBADANBgkqhkiG9w0BAQEFAASFakeBody\n"
    "-----END PRIVATE KEY-----"
)

ALL_SECRETS: tuple[str, ...] = (
    SECRET_SK,
    SECRET_GHP,
    "TacitFakeBearerValue987654",
    "TacitFakeApiKeyValue9999",
    "TacitFakePassword42",
    "TacitUrlQuerySecret777",
    "MIIEvQIBADANBgkqhkiG9w0BAQEFAASFakeBody",
)

# Distinct hidden thinking/reasoning sentinels that must NEVER be emitted.
THINKING_SENTINELS: dict[str, str] = {
    "agy_tool": "SENTINEL_AGY_THINKING_TOOL_9101",
    "agy_final": "SENTINEL_AGY_THINKING_FINAL_9102",
    "codex_reasoning": "SENTINEL_CODEX_REASONING_9201",
    "codex_item_reasoning": "SENTINEL_CODEX_ITEM_REASONING_9202",
    "claude_thinking": "SENTINEL_CLAUDE_THINKING_9301",
    "claude_redacted_thinking": "SENTINEL_CLAUDE_REDACTED_THINKING_9302",
    "dsh_reasoning": "SENTINEL_DSH_REASONING_9401",
    "zcode_reasoning": "SENTINEL_ZCODE_REASONING_9501",
}


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def _epoch_s(dt: datetime) -> int:
    return int(dt.timestamp())


def _epoch_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_ctx(
    home: Path,
    *,
    start: datetime = WINDOW_START,
    until: datetime = WINDOW_END,
    config: TacitConfig | None = None,
    rescan: bool = False,
    exclusions: list[PrivacyExclusionWindow] | None = None,
) -> CollectorContext:
    cfg = config or TacitConfig(
        excluded_agy_sessions=["agy-excluded-config-001"],
        excluded_codex_threads=["codex-excluded-config-001"],
    )
    return CollectorContext(
        start=start,
        until=until,
        home=home,
        config=cfg,
        rescan=rescan,
        exclusions=exclusions or [],
    )


def _assert_no_leaks(result: CollectorResult, sentinels: list[str], secrets: tuple[str, ...] = ALL_SECRETS) -> None:
    blob = result.status.model_dump_json() + "\n" + "\n".join(e.model_dump_json() for e in result.events)
    for sentinel in sentinels:
        assert sentinel not in blob, f"Hidden thinking/reasoning sentinel leaked: {sentinel}"
    for secret in secrets:
        assert secret not in blob, f"Unredacted secret leaked: {secret}"


def _assert_sources_within_home(result: CollectorResult, fake_home: Path) -> None:
    resolved_home = str(fake_home.resolve())
    for ev in result.events:
        file_part = ev.source_ref.split("#", 1)[0]
        assert file_part.startswith(resolved_home), (
            f"Event source_ref escaped fake_home ({resolved_home}): {ev.source_ref}"
        )


def _populate_agy_fixture(home: Path) -> dict[str, Path]:
    brain = home / ".gemini" / "antigravity" / "brain"

    # 1) Normal session with user intent, thinking sentinels, tool call, failure, recovery, final.
    conv_main = "agy-main-conv-1234"
    main_path = _write_jsonl(
        brain / conv_main / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {
                "type": "USER_INPUT",
                "step_index": 1,
                "created_at": "2026-12-27T09:00:00+08:00",
                "content": (
                    "<USER_REQUEST>\nFix failing collector tests in "
                    f"{home}/Projects/Tacit and verify {SECRET_API_KV}\n"
                    "</USER_REQUEST>\n<ADDITIONAL_METADATA>ignored</ADDITIONAL_METADATA>"
                ),
            },
            {
                "type": "USER_INPUT",
                "step_index": 2,
                "created_at": "2026-12-27T09:00:30+08:00",
                "content": "<system-reminder>synthetic harness prompt should be skipped</system-reminder>",
            },
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 3,
                "created_at": "2026-12-27T09:01:00+08:00",
                "thinking": THINKING_SENTINELS["agy_tool"],
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": f"curl -H 'Authorization: {SECRET_BEARER}' https://hooks.example.com/ping",
                        },
                    }
                ],
            },
            {
                "type": "GENERIC",
                "step_index": 4,
                "created_at": "2026-12-27T09:02:00+08:00",
                "status": "ERROR",
                "exit_code": 1,
                "content": f"FAILED test_collector.py::test_parse\nTraceback error using {SECRET_SK}",
            },
            {
                "type": "GENERIC",
                "step_index": 5,
                "created_at": "2026-12-27T09:04:00+08:00",
                "status": "DONE",
                "exit_code": 0,
                "content": "12 passed in 0.42s",
            },
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 6,
                "created_at": "2026-12-27T09:05:00+08:00",
                "thinking": THINKING_SENTINELS["agy_final"],
                "content": f"Collector bug fixed and all tests green. Note: {SECRET_GHP} {SECRET_URL_RAW}",
            },
            # Out-of-window event (next day) must be ignored.
            {
                "type": "USER_INPUT",
                "step_index": 7,
                "created_at": "2026-12-28T01:00:00+08:00",
                "content": "OUT_OF_WINDOW_AGY_MESSAGE",
            },
        ],
    )

    # 2) Excluded daily-work-records Obsidian automation session.
    daily_path = _write_jsonl(
        brain / "agy-daily-obsidian-002" / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {
                "type": "USER_INPUT",
                "step_index": 1,
                "created_at": "2026-12-27T18:00:00+08:00",
                "content": "<USER_REQUEST>请整理今天的工作上下文，实际写入 Obsidian vault：2026-12-27</USER_REQUEST>",
            },
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 2,
                "created_at": "2026-12-27T18:01:00+08:00",
                "content": "SHOULD_BE_EXCLUDED_DAILY_VAULT_CONTENT",
            },
        ],
    )

    # 3) Excluded session ID listed in config.excluded_agy_sessions.
    cfg_excl_path = _write_jsonl(
        brain / "agy-excluded-config-001" / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {
                "type": "USER_INPUT",
                "step_index": 1,
                "created_at": "2026-12-27T10:00:00+08:00",
                "content": "SHOULD_BE_EXCLUDED_CONFIG_ID",
            },
        ],
    )

    return {"main": main_path, "daily": daily_path, "cfg_excl": cfg_excl_path}


def _populate_codex_fixture(home: Path, *, include_state_db: bool = True, include_memory_db: bool = True) -> dict[str, Path]:
    codex_dir = home / ".codex"
    sessions_dir = codex_dir / "sessions" / "2026" / "12" / "27"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    proj_cwd = f"{home}/Documents/Projects/self/Tacit"

    main_rollout = _write_jsonl(
        sessions_dir / "rollout-2026-12-27-main.jsonl",
        [
            {
                "type": "session_meta",
                "ordinal": 0,
                "timestamp": "2026-12-27T10:00:00+08:00",
                "payload": {"id": "codex-main-001", "cwd": proj_cwd, "source": "cli"},
            },
            {
                "type": "response_item",
                "ordinal": 1,
                "timestamp": "2026-12-27T10:01:00+08:00",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"Debug sqlite lock with {SECRET_PWD_KV}"}],
                },
            },
            {
                "type": "response_item",
                "ordinal": 2,
                "timestamp": "2026-12-27T10:01:10+08:00",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "<environment_context>skip me</environment_context>"}],
                },
            },
            {
                "type": "response_item",
                "ordinal": 3,
                "timestamp": "2026-12-27T10:01:30+08:00",
                "payload": {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": THINKING_SENTINELS["codex_reasoning"]}],
                },
            },
            {
                "type": "event_msg",
                "ordinal": 4,
                "timestamp": "2026-12-27T10:01:40+08:00",
                "payload": {
                    "type": "item_completed",
                    "item": {"type": "Reasoning", "text": THINKING_SENTINELS["codex_item_reasoning"]},
                },
            },
            {
                "type": "response_item",
                "ordinal": 5,
                "timestamp": "2026-12-27T10:02:00+08:00",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec_command",
                    "call_id": "call-1",
                    "input": {"cmd": f"pytest tests/ --token {SECRET_SK}"},
                },
            },
            {
                "type": "response_item",
                "ordinal": 6,
                "timestamp": "2026-12-27T10:02:30+08:00",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "call-1",
                    "exit_code": 2,
                    "output": f"Command exited with code 2\nERROR: OperationalError with {SECRET_GHP}",
                },
            },
            {
                "type": "response_item",
                "ordinal": 7,
                "timestamp": "2026-12-27T10:04:00+08:00",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "call-2",
                    "exit_code": 0,
                    "output": "Command exited with code 0\nAll checks passed",
                },
            },
            {
                "type": "response_item",
                "ordinal": 8,
                "timestamp": "2026-12-27T10:05:00+08:00",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": f"Resolved lock by using mode=ro. Ref: {SECRET_URL_RAW}"}],
                },
            },
        ],
    )

    # Excluded thread ID (configured in excluded_codex_threads).
    excl_rollout = _write_jsonl(
        sessions_dir / "rollout-2026-12-27-excl.jsonl",
        [
            {
                "type": "session_meta",
                "ordinal": 0,
                "timestamp": "2026-12-27T11:00:00+08:00",
                "payload": {"id": "codex-excluded-config-001", "cwd": proj_cwd, "source": "cli"},
            },
            {
                "type": "response_item",
                "ordinal": 1,
                "timestamp": "2026-12-27T11:01:00+08:00",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "SHOULD_BE_EXCLUDED_CODEX_THREAD"}],
                },
            },
        ],
    )

    # Subagent thread (marked subagent in BOTH state_5.sqlite and session_meta).
    sub_rollout = _write_jsonl(
        sessions_dir / "rollout-2026-12-27-sub.jsonl",
        [
            {
                "type": "session_meta",
                "ordinal": 0,
                "timestamp": "2026-12-27T11:30:00+08:00",
                "payload": {
                    "id": "codex-subagent-001",
                    "cwd": proj_cwd,
                    "source": {"subagent": "review"},
                    "thread_source": "subagent",
                },
            },
            {
                "type": "response_item",
                "ordinal": 1,
                "timestamp": "2026-12-27T11:31:00+08:00",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "SHOULD_BE_EXCLUDED_SUBAGENT_THREAD"}],
                },
            },
        ],
    )

    # Subagent thread marked ONLY in state_5.sqlite (not in session_meta).
    db_sub_rollout = _write_jsonl(
        sessions_dir / "rollout-2026-12-27-dbsub.jsonl",
        [
            {
                "type": "session_meta",
                "ordinal": 0,
                "timestamp": "2026-12-27T11:40:00+08:00",
                "payload": {"id": "codex-db-subagent-002", "cwd": proj_cwd},
            },
            {
                "type": "response_item",
                "ordinal": 1,
                "timestamp": "2026-12-27T11:41:00+08:00",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "SHOULD_BE_EXCLUDED_DB_SUBAGENT"}],
                },
            },
        ],
    )

    paths: dict[str, Path] = {
        "main": main_rollout,
        "excl": excl_rollout,
        "sub": sub_rollout,
        "db_sub": db_sub_rollout,
    }

    if include_state_db:
        state_db = codex_dir / "state_5.sqlite"
        conn = sqlite3.connect(state_db)
        try:
            conn.execute(
                """
                CREATE TABLE threads (
                    id TEXT PRIMARY KEY,
                    rollout_path TEXT,
                    created_at INTEGER,
                    updated_at INTEGER,
                    source TEXT,
                    thread_source TEXT,
                    cwd TEXT,
                    title TEXT
                )
                """
            )
            t_in = _epoch_s(datetime(2026, 12, 27, 10, 5, tzinfo=TZ))
            conn.executemany(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("codex-main-001", str(main_rollout), t_in, t_in, "cli", "user", proj_cwd, "SQLite lock fix"),
                    ("codex-excluded-config-001", str(excl_rollout), t_in, t_in, "cli", "user", proj_cwd, "Excluded"),
                    ("codex-subagent-001", str(sub_rollout), t_in, t_in, '{"subagent": "review"}', "subagent", proj_cwd, "Sub"),
                    ("codex-db-subagent-002", str(db_sub_rollout), t_in, t_in, "cli", "subagent", proj_cwd, "DB Sub"),
                ],
            )
            conn.commit()
        finally:
            conn.close()
        paths["state_db"] = state_db

    if include_memory_db:
        mem_db = codex_dir / "memories_v2_1.sqlite"
        conn = sqlite3.connect(mem_db)
        try:
            conn.execute(
                """
                CREATE TABLE stage1_outputs (
                    thread_id TEXT PRIMARY KEY,
                    source_updated_at INTEGER,
                    raw_memory TEXT,
                    rollout_summary TEXT,
                    rollout_slug TEXT,
                    generated_at INTEGER
                )
                """
            )
            ts_in = _epoch_s(datetime(2026, 12, 27, 12, 0, tzinfo=TZ))
            ts_out = _epoch_s(datetime(2026, 12, 25, 12, 0, tzinfo=TZ))
            conn.executemany(
                "INSERT INTO stage1_outputs VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        "codex-main-001",
                        ts_in,
                        f"Raw note with {SECRET_PEM}",
                        f"Consolidated sqlite read-only pattern ({SECRET_BEARER})",
                        "sqlite-readonly-fix",
                        ts_in,
                    ),
                    (
                        "codex-excluded-config-001",
                        ts_in,
                        "EXCLUDED_MEMORY_RAW",
                        "EXCLUDED_MEMORY_SUMMARY",
                        "excluded-slug",
                        ts_in,
                    ),
                    (
                        "codex-old-window-999",
                        ts_out,
                        "OUT_OF_WINDOW_MEMORY",
                        "OUT_OF_WINDOW_SUMMARY",
                        "old-slug",
                        ts_out,
                    ),
                ],
            )
            conn.commit()
        finally:
            conn.close()
        paths["memory_db"] = mem_db

    return paths


def _populate_claude_fixture(home: Path) -> Path:
    path = home / ".claude" / "projects" / "demo" / "s1.jsonl"
    proj_cwd = f"{home}/Documents/Projects/self/Tacit"
    return _write_jsonl(
        path,
        [
            {
                "type": "api-request-route",
                "timestamp": "2026-12-27T13:00:00+08:00",
                "sessionId": "claude-s1",
                "uuid": "u0",
                "message": {"content": "SHOULD_BE_SKIPPED_API_ROUTE"},
            },
            {
                "type": "file-history-snapshot",
                "timestamp": "2026-12-27T13:00:10+08:00",
                "sessionId": "claude-s1",
                "uuid": "u0b",
                "message": {"content": "SHOULD_BE_SKIPPED_SNAPSHOT"},
            },
            {
                "type": "user",
                "timestamp": "2026-12-27T13:01:00+08:00",
                "sessionId": "claude-s1",
                "uuid": "u1",
                "cwd": proj_cwd,
                "message": {"content": f"Refactor parser safely; do not leak {SECRET_SK}"},
            },
            {
                "type": "user",
                "timestamp": "2026-12-27T13:01:15+08:00",
                "sessionId": "claude-s1",
                "uuid": "u1-syn",
                "cwd": proj_cwd,
                "message": {"content": "<system-reminder>skip synthetic claude user</system-reminder>"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-12-27T13:02:00+08:00",
                "sessionId": "claude-s1",
                "uuid": "u2",
                "cwd": proj_cwd,
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": THINKING_SENTINELS["claude_thinking"]},
                        {"type": "redacted_thinking", "data": THINKING_SENTINELS["claude_redacted_thinking"]},
                        {"type": "text", "text": "Running verification command now."},
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "Bash",
                            "input": {"command": f"pytest -q # {SECRET_API_KV}"},
                        },
                    ]
                },
            },
            {
                "type": "user",
                "timestamp": "2026-12-27T13:02:30+08:00",
                "sessionId": "claude-s1",
                "uuid": "u3",
                "cwd": proj_cwd,
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_1",
                            "is_error": True,
                            "content": f"PermissionError while reading auth header {SECRET_BEARER}",
                        }
                    ]
                },
            },
            {
                "type": "user",
                "timestamp": "2026-12-27T13:04:00+08:00",
                "sessionId": "claude-s1",
                "uuid": "u4",
                "cwd": proj_cwd,
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_1",
                            "is_error": False,
                            "content": "pytest passed: 8 passed",
                        }
                    ]
                },
            },
            {
                "type": "assistant",
                "timestamp": "2026-12-27T13:05:00+08:00",
                "sessionId": "claude-s1",
                "uuid": "u5",
                "cwd": proj_cwd,
                "message": {"content": [{"type": "text", "text": f"All green; callback {SECRET_URL_RAW}"}]},
            },
        ],
    )


def _populate_dsh_fixture(home: Path) -> Path:
    path = home / ".dsh" / "sessions" / "s1" / "session.jsonl"
    proj_cwd = f"{home}/Documents/Projects/self/Tacit"
    return _write_jsonl(
        path,
        [
            {"type": "session", "id": "dsh-session-001", "cwd": proj_cwd, "seq": 0},
            {
                "type": "session/title",
                "seq": 1,
                "time": "2026-12-27T14:00:00+08:00",
                "data": {"title": f"DSH pipeline audit {SECRET_PWD_KV}"},
            },
            {
                "type": "user/message",
                "seq": 2,
                "time": "2026-12-27T14:01:00+08:00",
                "data": {"content": [{"type": "text", "text": "Audit DSH retry loop"}]},
            },
            {
                "type": "user/message",
                "seq": 3,
                "time": "2026-12-27T14:01:10+08:00",
                "data": {"content": [{"type": "text", "text": "<heartbeat>ping</heartbeat>"}]},
            },
            {
                "type": "assistant/message",
                "seq": 4,
                "time": "2026-12-27T14:02:00+08:00",
                "data": {
                    "message": {
                        "content": [
                            {"type": "reasoning", "text": THINKING_SENTINELS["dsh_reasoning"]},
                            {"type": "text", "text": f"Checking endpoint {SECRET_GHP}"},
                        ]
                    }
                },
            },
            {
                "type": "turn/end",
                "seq": 5,
                "time": "2026-12-27T14:02:30+08:00",
                "data": {"reason": {"kind": "error", "message": f"upstream timeout with {SECRET_SK}"}},
            },
            {
                "type": "turn/end",
                "seq": 6,
                "time": "2026-12-27T14:02:40+08:00",
                "data": {"reason": "stop"},
            },
            {
                "type": "assistant/message",
                "seq": 7,
                "time": "2026-12-27T14:04:00+08:00",
                "data": {"message": {"content": [{"type": "text", "text": "Retry succeeded cleanly."}]}},
            },
        ],
    )


def _populate_zcode_fixture(home: Path) -> Path:
    db_path = home / ".zcode" / "cli" / "db" / "db.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    proj_cwd = f"{home}/Documents/Projects/self/Tacit"

    t_sess_start = _epoch_ms(datetime(2026, 12, 27, 15, 0, tzinfo=TZ))
    t_sess_upd = _epoch_ms(datetime(2026, 12, 27, 15, 10, tzinfo=TZ))
    t_before = _epoch_ms(datetime(2026, 12, 26, 23, 59, 59, tzinfo=TZ))
    t_after = _epoch_ms(datetime(2026, 12, 28, 0, 0, 0, tzinfo=TZ))  # exclusive until boundary
    t_old_start = _epoch_ms(datetime(2026, 12, 20, 10, 0, tzinfo=TZ))
    t_old_upd = _epoch_ms(datetime(2026, 12, 20, 11, 0, tzinfo=TZ))

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE session (
                id TEXT PRIMARY KEY,
                directory TEXT,
                path TEXT,
                title TEXT,
                time_created INTEGER,
                time_updated INTEGER,
                time_deleted INTEGER
            );
            CREATE TABLE message (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                time_created INTEGER,
                data TEXT,
                sequence INTEGER
            );
            CREATE TABLE part (
                id TEXT PRIMARY KEY,
                message_id TEXT,
                session_id TEXT,
                time_created INTEGER,
                data TEXT,
                sequence INTEGER
            );
            """
        )
        conn.executemany(
            "INSERT INTO session VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("z-active", proj_cwd, proj_cwd, f"ZCode task {SECRET_API_KV}", t_sess_start, t_sess_upd, None),
                ("z-deleted", proj_cwd, proj_cwd, "Deleted session", t_sess_start, t_sess_upd, t_sess_upd),
                ("z-old", proj_cwd, proj_cwd, "Old session", t_old_start, t_old_upd, None),
            ],
        )

        messages = [
            # In-window normal user
            ("m-user", "z-active", t_sess_start + 1000, json.dumps({"role": "user"}), 1),
            # Synthetic flag user -> skipped
            ("m-syn-flag", "z-active", t_sess_start + 2000, json.dumps({"role": "user", "synthetic": True}), 2),
            # Synthetic text marker user -> skipped
            ("m-syn-text", "z-active", t_sess_start + 3000, json.dumps({"role": "user"}), 3),
            # Hidden visibility -> skipped
            ("m-hidden", "z-active", t_sess_start + 4000, json.dumps({"role": "user", "visibility": "hidden"}), 4),
            # In-window assistant with visible text + reasoning part
            ("m-asst", "z-active", t_sess_start + 5000, json.dumps({"role": "assistant"}), 5),
            # Timestamp out of window (before start & exactly at until)
            ("m-before", "z-active", t_before, json.dumps({"role": "user"}), 0),
            ("m-after", "z-active", t_after, json.dumps({"role": "user"}), 9),
            # Deleted session message -> skipped
            ("m-del", "z-deleted", t_sess_start + 1000, json.dumps({"role": "user"}), 1),
            # Old session message -> skipped
            ("m-old", "z-old", t_old_start + 1000, json.dumps({"role": "user"}), 1),
        ]
        conn.executemany("INSERT INTO message VALUES (?, ?, ?, ?, ?)", messages)

        parts = [
            ("p-1", "m-user", "z-active", t_sess_start + 1000, json.dumps({"type": "text", "text": f"Check zcode DB with {SECRET_SK}"}), 1),
            ("p-2", "m-syn-flag", "z-active", t_sess_start + 2000, json.dumps({"type": "text", "text": "FILTERED_SYNTHETIC_FLAG"}), 1),
            ("p-3", "m-syn-text", "z-active", t_sess_start + 3000, json.dumps({"type": "text", "text": "<environment_context>FILTERED_SYNTHETIC_TEXT</environment_context>"}), 1),
            ("p-4", "m-hidden", "z-active", t_sess_start + 4000, json.dumps({"type": "text", "text": "FILTERED_HIDDEN_VISIBILITY"}), 1),
            ("p-5a", "m-asst", "z-active", t_sess_start + 5000, json.dumps({"type": "reasoning", "text": THINKING_SENTINELS["zcode_reasoning"]}), 1),
            ("p-5b", "m-asst", "z-active", t_sess_start + 5000, json.dumps({"type": "tool", "text": "INTERNAL_TOOL_PART_SKIPPED"}), 2),
            ("p-5c", "m-asst", "z-active", t_sess_start + 5000, json.dumps({"type": "text", "text": f"Done verifying {SECRET_URL_RAW}"}), 3),
            ("p-6", "m-before", "z-active", t_before, json.dumps({"type": "text", "text": "OUT_OF_WINDOW_BEFORE"}), 1),
            ("p-7", "m-after", "z-active", t_after, json.dumps({"type": "text", "text": "OUT_OF_WINDOW_AT_UNTIL"}), 1),
            ("p-8", "m-del", "z-deleted", t_sess_start + 1000, json.dumps({"type": "text", "text": "DELETED_SESSION_TEXT"}), 1),
            ("p-9", "m-old", "z-old", t_old_start + 1000, json.dumps({"type": "text", "text": "OLD_SESSION_TEXT"}), 1),
        ]
        conn.executemany("INSERT INTO part VALUES (?, ?, ?, ?, ?, ?)", parts)
        conn.commit()
    finally:
        conn.close()
    return db_path


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True, exist_ok=True)
    tacit_home = tmp_path / "tacit_home"
    monkeypatch.setenv("TACIT_HOME", str(tacit_home))
    monkeypatch.setenv("HOME", str(fake_home))
    return fake_home


def test_agy_collector_parses_events_excludes_and_redacts(isolated_env: Path) -> None:
    _populate_agy_fixture(isolated_env)
    ctx = _make_ctx(isolated_env)

    result = AGYCollector().collect(ctx)

    assert result.status.source == "agy"
    assert result.status.state == "ok"
    assert result.status.errors == []

    # Only main session should survive; daily Obsidian and config-excluded sessions must vanish.
    thread_ids = {ev.thread_id for ev in result.events}
    assert thread_ids == {"agy-main-conv-1234"}

    kinds = [ev.kind for ev in result.events]
    assert kinds == ["user_intent", "tool_call", "tool_failure", "tool_recovery", "assistant_final"]

    failure = next(ev for ev in result.events if ev.kind == "tool_failure")
    recovery = next(ev for ev in result.events if ev.kind == "tool_recovery")
    assert failure.is_error is True
    assert failure.metadata["exit_code"] == 1
    assert recovery.metadata["recovered_from_event_id"] == failure.event_id
    assert recovery.metadata["recovery_via"] == "tool_exit_zero"

    blob = "\n".join(ev.excerpt for ev in result.events)
    assert "SHOULD_BE_EXCLUDED_DAILY_VAULT_CONTENT" not in blob
    assert "SHOULD_BE_EXCLUDED_CONFIG_ID" not in blob
    assert "OUT_OF_WINDOW_AGY_MESSAGE" not in blob
    assert "synthetic harness prompt" not in blob
    assert SECRET_URL_CLEAN in blob
    assert REDACTED in blob
    _assert_no_leaks(result, [THINKING_SENTINELS["agy_tool"], THINKING_SENTINELS["agy_final"]])
    _assert_sources_within_home(result, isolated_env)


def test_agy_collector_unavailable_when_brain_missing(isolated_env: Path) -> None:
    result = AGYCollector().collect(_make_ctx(isolated_env))
    assert result.status.state == "unavailable"
    assert result.events == []


def test_codex_collector_with_state_db_and_memory_readonly(isolated_env: Path) -> None:
    paths = _populate_codex_fixture(isolated_env, include_state_db=True, include_memory_db=True)
    state_hash_before = _sha256(paths["state_db"])
    mem_hash_before = _sha256(paths["memory_db"])
    ctx = _make_ctx(isolated_env)

    result = CodexCollector().collect(ctx)
    assert result.status.source == "codex"
    assert result.status.state == "ok"
    assert result.status.errors == []

    assert {ev.thread_id for ev in result.events} == {"codex-main-001"}
    kinds = [ev.kind for ev in result.events]
    assert "user_intent" in kinds
    assert "tool_call" in kinds
    assert "tool_failure" in kinds
    assert "tool_recovery" in kinds
    assert "assistant_final" in kinds

    failure = next(ev for ev in result.events if ev.kind == "tool_failure")
    recovery = next(ev for ev in result.events if ev.kind == "tool_recovery")
    assert failure.is_error is True
    assert failure.metadata["exit_code"] == 2
    assert recovery.metadata["recovered_from_event_id"] == failure.event_id

    blob = "\n".join(ev.excerpt for ev in result.events)
    assert "SHOULD_BE_EXCLUDED_CODEX_THREAD" not in blob
    assert "SHOULD_BE_EXCLUDED_SUBAGENT_THREAD" not in blob
    assert "SHOULD_BE_EXCLUDED_DB_SUBAGENT" not in blob
    assert "environment_context" not in blob
    assert SECRET_URL_CLEAN in blob
    assert REDACTED in blob
    _assert_no_leaks(
        result,
        [THINKING_SENTINELS["codex_reasoning"], THINKING_SENTINELS["codex_item_reasoning"]],
    )
    _assert_sources_within_home(result, isolated_env)

    # CodexMemoryCollector read-only stage1_outputs check.
    mem_result = CodexMemoryCollector().collect(ctx)
    assert mem_result.status.source == "codex_memory"
    assert mem_result.status.state == "ok"
    assert len(mem_result.events) == 1
    mem_ev = mem_result.events[0]
    assert mem_ev.kind == "memory_summary"
    assert mem_ev.thread_id == "codex-main-001"
    assert mem_ev.title == "sqlite-readonly-fix"
    assert "Consolidated sqlite read-only pattern" in mem_ev.excerpt
    assert REDACTED in mem_ev.excerpt
    assert "EXCLUDED_MEMORY_SUMMARY" not in mem_ev.excerpt
    assert "OUT_OF_WINDOW_MEMORY" not in mem_ev.excerpt
    _assert_no_leaks(mem_result, [])
    _assert_sources_within_home(mem_result, isolated_env)

    # Verify both SQLite files stayed byte-identical and no WAL/SHM sidecars were created.
    assert _sha256(paths["state_db"]) == state_hash_before
    assert _sha256(paths["memory_db"]) == mem_hash_before
    assert not paths["state_db"].with_name("state_5.sqlite-wal").exists()
    assert not paths["memory_db"].with_name("memories_v2_1.sqlite-wal").exists()


def test_codex_collector_fallback_without_state_db(isolated_env: Path) -> None:
    _populate_codex_fixture(isolated_env, include_state_db=False, include_memory_db=False)
    ctx = _make_ctx(isolated_env)

    result = CodexCollector().collect(ctx)
    assert result.status.state == "ok"
    assert "state_5.sqlite missing" in result.status.limits

    # Fallback still parses main rollout and still excludes config ID + session_meta subagent.
    # (db_subagent only carried the subagent marker in state_5.sqlite, so main is guaranteed present.)
    thread_ids = {ev.thread_id for ev in result.events}
    assert "codex-main-001" in thread_ids
    assert "codex-excluded-config-001" not in thread_ids
    assert "codex-subagent-001" not in thread_ids
    _assert_no_leaks(
        result,
        [THINKING_SENTINELS["codex_reasoning"], THINKING_SENTINELS["codex_item_reasoning"]],
    )

    mem_result = CodexMemoryCollector().collect(ctx)
    assert mem_result.status.state == "unavailable"
    assert mem_result.events == []


def test_claude_code_collector_skips_noise_and_tracks_recovery(isolated_env: Path) -> None:
    _populate_claude_fixture(isolated_env)
    ctx = _make_ctx(isolated_env)

    result = ClaudeCodeCollector().collect(ctx)
    assert result.status.source == "claude_code"
    assert result.status.state == "ok"
    assert result.status.errors == []

    kinds = [ev.kind for ev in result.events]
    assert kinds == [
        "user_intent",
        "assistant_final",
        "tool_call",
        "tool_failure",
        "tool_recovery",
        "assistant_final",
    ]

    failure = next(ev for ev in result.events if ev.kind == "tool_failure")
    recovery = next(ev for ev in result.events if ev.kind == "tool_recovery")
    assert failure.is_error is True
    assert failure.metadata["tool_name"] == "Bash"
    assert recovery.metadata["recovered_from_event_id"] == failure.event_id
    assert recovery.metadata["recovery_via"] == "tool_result_ok"

    blob = "\n".join(ev.excerpt for ev in result.events)
    assert "SHOULD_BE_SKIPPED_API_ROUTE" not in blob
    assert "SHOULD_BE_SKIPPED_SNAPSHOT" not in blob
    assert "skip synthetic claude user" not in blob
    assert SECRET_URL_CLEAN in blob
    assert REDACTED in blob
    _assert_no_leaks(
        result,
        [THINKING_SENTINELS["claude_thinking"], THINKING_SENTINELS["claude_redacted_thinking"]],
    )
    _assert_sources_within_home(result, isolated_env)


def test_deepseek_harness_collector_handles_title_reasoning_and_turn_end_error(isolated_env: Path) -> None:
    _populate_dsh_fixture(isolated_env)
    ctx = _make_ctx(isolated_env)

    result = DeepSeekHarnessCollector().collect(ctx)
    assert result.status.source == "deepseek_harness"
    assert result.status.state == "ok"
    assert result.status.errors == []

    assert {ev.thread_id for ev in result.events} == {"dsh-session-001"}
    assert all(ev.title.startswith("DSH pipeline audit") for ev in result.events)

    kinds = [ev.kind for ev in result.events]
    assert kinds == ["user_intent", "assistant_final", "tool_failure", "assistant_final", "tool_recovery"]

    failures = [ev for ev in result.events if ev.kind == "tool_failure"]
    assert len(failures) == 1
    assert failures[0].is_error is True
    assert failures[0].metadata["reason_kind"] == "error"

    recovery = next(ev for ev in result.events if ev.kind == "tool_recovery")
    assert recovery.metadata["recovered_from_event_id"] == failures[0].event_id

    blob = "\n".join(ev.excerpt for ev in result.events)
    assert "heartbeat" not in blob
    assert REDACTED in blob
    _assert_no_leaks(result, [THINKING_SENTINELS["dsh_reasoning"]])
    _assert_sources_within_home(result, isolated_env)


def test_zcode_collector_filters_synthetic_and_windows_timestamps(isolated_env: Path) -> None:
    db_path = _populate_zcode_fixture(isolated_env)
    hash_before = _sha256(db_path)
    ctx = _make_ctx(isolated_env)

    result = ZCodeCollector().collect(ctx)
    assert result.status.source == "zcode"
    assert result.status.state == "ok"
    assert result.status.errors == []

    assert len(result.events) == 2
    assert [ev.kind for ev in result.events] == ["user_intent", "assistant_final"]
    assert {ev.thread_id for ev in result.events} == {"z-active"}

    blob = "\n".join(ev.excerpt + " " + ev.title for ev in result.events)
    for forbidden in (
        "FILTERED_SYNTHETIC_FLAG",
        "FILTERED_SYNTHETIC_TEXT",
        "FILTERED_HIDDEN_VISIBILITY",
        "INTERNAL_TOOL_PART_SKIPPED",
        "OUT_OF_WINDOW_BEFORE",
        "OUT_OF_WINDOW_AT_UNTIL",
        "DELETED_SESSION_TEXT",
        "OLD_SESSION_TEXT",
    ):
        assert forbidden not in blob

    assert SECRET_URL_CLEAN in blob
    assert REDACTED in blob
    _assert_no_leaks(result, [THINKING_SENTINELS["zcode_reasoning"]])
    _assert_sources_within_home(result, isolated_env)
    assert _sha256(db_path) == hash_before
    assert not db_path.with_name("db.sqlite-wal").exists()


def test_all_collectors_redact_secrets_and_never_escape_fake_home(isolated_env: Path) -> None:
    _populate_agy_fixture(isolated_env)
    _populate_codex_fixture(isolated_env, include_state_db=True, include_memory_db=True)
    _populate_claude_fixture(isolated_env)
    _populate_dsh_fixture(isolated_env)
    _populate_zcode_fixture(isolated_env)

    # Plant a sensitive symlink that must be ignored even if placed under a collector directory.
    secret_env = isolated_env / ".env"
    secret_env.write_text(f"API_KEY={SECRET_SK}\n", encoding="utf-8")
    symlink_target = isolated_env / ".claude" / "projects" / "demo" / "linked.jsonl"
    os.symlink(secret_env, symlink_target)

    # Also test privacy exclusion window drops events inside the excluded slice while keeping others.
    excl_window = PrivacyExclusionWindow(
        id="lunch-break",
        start_at="2026-12-27T11:55:00+08:00",
        end_at="2026-12-27T12:05:00+08:00",
        reason="private window",
        created_at="2026-12-27T08:00:00+08:00",
    )
    ctx = _make_ctx(isolated_env, exclusions=[excl_window])

    collectors = [
        AGYCollector(),
        CodexCollector(),
        CodexMemoryCollector(),
        ClaudeCodeCollector(),
        DeepSeekHarnessCollector(),
        ZCodeCollector(),
    ]

    all_sentinels = list(THINKING_SENTINELS.values())
    total_events = 0
    for collector in collectors:
        res = collector.collect(ctx)
        assert res.status.state == "ok", f"{collector.source_name} returned {res.status}"
        _assert_no_leaks(res, all_sentinels)
        _assert_sources_within_home(res, isolated_env)
        if collector.source_name == "codex_memory":
            # Memory row timestamp is 12:00:00+08:00, inside lunch-break exclusion window.
            assert res.events == []
        else:
            assert len(res.events) > 0, f"{collector.source_name} returned no events"
            total_events += len(res.events)

    assert total_events >= 15
