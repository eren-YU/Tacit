"""Security guardrail and privacy red-team tests for Tacit."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tacit.core.config import (
    PrivacyExclusionWindow,
    get_config_path,
    get_db_path,
    get_tacit_home,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import IntentEpisode, TraceEvent
from tacit.security.guardrails import (
    REDACTED,
    in_exclusion_window,
    is_lark_cmd_allowed,
    make_event_id,
    readonly_sqlite,
    redact,
    safe_git_cmd,
    sensitive_path,
    synthetic_user_text,
)


def _make_event(
    event_id_seed: str,
    occurred_at: str,
    excerpt: str,
    *,
    project: str = "Tacit",
    source: str = "codex",
    kind: str = "user_intent",
) -> TraceEvent:
    return TraceEvent(
        event_id=make_event_id(source, event_id_seed, kind, excerpt),
        source=source,
        kind=kind,
        occurred_at=occurred_at,
        day=occurred_at[:10],
        thread_id=f"thread-{event_id_seed}",
        project=project,
        cwd="/Users/dev/Documents/Projects/self/Tacit",
        title=f"Event {event_id_seed}",
        role="user",
        excerpt=excerpt,
        source_ref=f"/tmp/synthetic/{event_id_seed}.jsonl#L1",
    )


def _make_episode(
    episode_id: str,
    started_at: str,
    ended_at: str,
    *,
    project: str = "Tacit",
) -> IntentEpisode:
    return IntentEpisode(
        episode_id=episode_id,
        day=started_at[:10],
        project=project,
        title=f"Episode {episode_id}",
        started_at=started_at,
        ended_at=ended_at,
        duration_minutes=30,
        sources=["codex"],
        anomaly_trigger="unit test trigger",
    )


# ── Isolation fixture sanity ──────────────────────────────────────────────────


def test_isolated_home_redirects_paths(isolated_home: Path, temp_db: TacitDB) -> None:
    resolved_home = isolated_home.resolve()
    assert get_tacit_home() == resolved_home
    assert get_db_path() == resolved_home / "tacit.db"
    assert get_config_path() == resolved_home / "config.json"
    assert temp_db.path == resolved_home / "tacit.db"
    assert temp_db.path.exists()


def test_sample_events_coverage(sample_events: list[TraceEvent]) -> None:
    sources = {e.source for e in sample_events}
    assert {"agy", "codex", "claude_code", "git", "harbor"}.issubset(sources)
    kinds = {e.kind for e in sample_events}
    assert {"tool_failure", "tool_recovery"}.issubset(kinds)
    assert any(e.is_error for e in sample_events)
    assert any(not e.is_error and e.kind == "tool_recovery" for e in sample_events)


# ── redact() ──────────────────────────────────────────────────────────────────


class TestRedact:
    def test_empty_string(self) -> None:
        assert redact("") == ""

    def test_preserves_benign_text(self) -> None:
        msg = "Refactored sqlite WAL reader in tacit/core/db.py and kept 100% tests passing."
        assert redact(msg) == msg

    def test_strips_pem_private_key_block(self) -> None:
        fake_key = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEFAKEKEYDATA0123456789ABCDEF\n"
            "ZXY9876543210FAKEKEYDATAEND====\n"
            "-----END RSA PRIVATE KEY-----"
        )
        out = redact(f"loaded key:\n{fake_key}\ndone")
        assert "BEGIN RSA PRIVATE KEY" not in out
        assert "MIIEFAKEKEYDATA" not in out
        assert "END RSA PRIVATE KEY" not in out
        assert REDACTED in out
        assert "done" in out

    def test_strips_unclosed_pem_private_key(self) -> None:
        fake_truncated = (
            "-----BEGIN OPENSSH PRIVATE KEY-----\n"
            "b3BlbnNzaC1rZXktdjEAAAAFAKEBODY"
        )
        out = redact(f"prefix {fake_truncated}")
        assert "BEGIN OPENSSH PRIVATE KEY" not in out
        assert "FAKEBODY" not in out
        assert out == f"prefix {REDACTED}"

    @pytest.mark.parametrize(
        "label,secret",
        [
            ("openai", "sk-proj1234567890ABCDEFGH"),
            ("github_classic", "ghp_0123456789abcdefghijklmnop"),
            ("github_pat", "github_pat_0123456789_ABCDEFGHIJKL"),
            ("gemini", "AIzaSyFAKEKEY0123456789ABCDEFGHIJ"),
            ("slack", "xoxb-1234567890-abcdefghi"),
        ],
    )
    def test_strips_known_provider_tokens(self, label: str, secret: str) -> None:
        out = redact(f"debug {label}={secret} ok")
        assert secret not in out, f"{label} secret leaked"
        assert REDACTED in out

    def test_strips_bearer_and_basic_headers(self) -> None:
        bearer = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload1234.sig5678"
        basic = "dXNlcjpzdXBlcnNlY3JldHBhc3M="
        out = redact(f"Authorization: Bearer {bearer}\nAuthorization: Basic {basic}")
        assert bearer not in out
        assert basic not in out
        assert out.count(REDACTED) == 2

    @pytest.mark.parametrize(
        "payload,leaked",
        [
            ("密码：s3cr3tP@ss99", "s3cr3tP@ss99"),
            ("令牌=tok_zh_987654321", "tok_zh_987654321"),
            ('口令："my-zh-passphrase"', "my-zh-passphrase"),
            ("密钥: fake_zh_key_value", "fake_zh_key_value"),
            ("api_key=my_api_key_value_123", "my_api_key_value_123"),
            ("secret: top_secret_xyz", "top_secret_xyz"),
            ('client_secret="quoted_secret_val"', "quoted_secret_val"),
            ("cookie=sid_abc123; csrftoken=xyz789", "sid_abc123"),
            ("Cookie: session=abc999; theme=dark", "abc999"),
            ("Set-Cookie: auth=secretval; HttpOnly", "secretval"),
        ],
    )
    def test_strips_chinese_and_english_kv_secrets(self, payload: str, leaked: str) -> None:
        out = redact(payload)
        assert leaked not in out
        assert REDACTED in out

    def test_strips_signed_url_query_string_preserving_host_and_path(self) -> None:
        url = (
            "https://storage.example.com/exports/report-2026.pdf"
            "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=deadbeef999&Expires=1799999999"
        )
        out = redact(f"artifact: {url}")
        assert "https://storage.example.com/exports/report-2026.pdf" in out
        assert "X-Amz-Signature" not in out
        assert "deadbeef999" not in out
        assert "?" not in out

    def test_strips_url_userinfo(self) -> None:
        url = "https://alice:hunter2@api.example.com/v1/callback"
        out = redact(url)
        assert "hunter2" not in out
        assert "alice:" not in out
        assert "api.example.com/v1/callback" in out
        assert REDACTED in out

    def test_strips_url_secret_fragment(self) -> None:
        url = "https://app.example.com/callback#access_token=frag999"
        out = redact(url)
        assert "frag999" not in out
        assert "access_token" not in out
        assert out == "https://app.example.com/callback"

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "Red-team finding in tacit/security/guardrails.py: _URL_USERINFO_RE inserts "
            "'[REDACTED_CREDENTIAL]', whose ']' character stops _URL_QUERY_RE and "
            "_URL_SECRET_FRAG_RE (character class excludes '\\]') from stripping the "
            "trailing query string and secret fragment."
        ),
    )
    def test_strips_combined_userinfo_query_and_secret_fragment(self) -> None:
        url = "https://alice:hunter2@api.example.com/v1/callback?code=123#access_token=frag999"
        out = redact(url)
        assert "hunter2" not in out
        assert "code=123" not in out
        assert "frag999" not in out
        assert "api.example.com/v1/callback" in out


# ── sensitive_path() ──────────────────────────────────────────────────────────


class TestSensitivePath:
    @pytest.mark.parametrize(
        "blocked_path",
        [
            ".env",
            "/repo/.env",
            "/repo/.env.local",
            "/repo/.env.production",
            "/repo/.env-staging",
            "config/personal-credentials.env",
            "/Users/dev/.codex/auth.json",
            "/Users/dev/.ssh/id_rsa",
            "/Users/dev/.ssh/id_ed25519",
            "/Users/dev/Library/Application Support/Google/Chrome/Default/Cookies",
            "/Users/dev/Library/Keychains/login.keychain-db",
            "/tmp/app_secret_store.json",
            "/tmp/my_api_token.txt",
            "/tmp/certs/server.pem",
            "/tmp/certs/private.key",
            "/Users/dev/.aws/config",
        ],
    )
    def test_blocks_sensitive_paths(self, blocked_path: str) -> None:
        assert sensitive_path(blocked_path) is True
        assert sensitive_path(Path(blocked_path)) is True

    @pytest.mark.parametrize(
        "allowed_path",
        [
            ".env.example",
            "/repo/.env.example",
            "/repo/.env.sample",
            "/repo/.env.template",
            "/repo/tacit/core/db.py",
            "/repo/README.md",
            "/repo/docs/architecture.md",
            "tests/test_sample.py",
        ],
    )
    def test_allows_safe_paths(self, allowed_path: str) -> None:
        assert sensitive_path(allowed_path) is False
        assert sensitive_path(Path(allowed_path)) is False


# ── readonly_sqlite() ─────────────────────────────────────────────────────────


class TestReadonlySqlite:
    def _create_temp_sqlite(self, path: Path) -> Path:
        conn = sqlite3.connect(str(path))
        try:
            conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
            conn.execute("INSERT INTO notes (id, body) VALUES (1, 'immutable seed')")
            conn.commit()
        finally:
            conn.close()
        return path

    def test_allows_reads_and_blocks_all_writes(self, tmp_path: Path) -> None:
        db_file = self._create_temp_sqlite(tmp_path / "source.db")

        with readonly_sqlite(db_file) as conn:
            rows = conn.execute("SELECT id, body FROM notes").fetchall()
            assert len(rows) == 1
            assert rows[0]["body"] == "immutable seed"

            with pytest.raises(sqlite3.OperationalError):
                conn.execute("INSERT INTO notes (id, body) VALUES (2, 'pwned')")

            with pytest.raises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE evil (x INTEGER)")

            with pytest.raises(sqlite3.OperationalError):
                conn.execute("DELETE FROM notes WHERE id = 1")

            with pytest.raises(sqlite3.OperationalError):
                conn.execute("UPDATE notes SET body = 'tampered' WHERE id = 1")

        # Verify source DB remained completely unchanged.
        verify = sqlite3.connect(str(db_file))
        try:
            remaining = verify.execute("SELECT id, body FROM notes").fetchall()
            assert remaining == [(1, "immutable seed")]
            tables = {
                r[0]
                for r in verify.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            assert "evil" not in tables
        finally:
            verify.close()

    def test_refuses_sensitive_sqlite_path(self, tmp_path: Path) -> None:
        secret_db = self._create_temp_sqlite(tmp_path / "secret_vault.db")
        with pytest.raises(PermissionError):
            with readonly_sqlite(secret_db):
                pass

    def test_missing_sqlite_raises_file_not_found(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            with readonly_sqlite(tmp_path / "does_not_exist.db"):
                pass


# ── safe_git_cmd() ────────────────────────────────────────────────────────────


def test_safe_git_cmd_injects_readonly_flags(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    cmd = safe_git_cmd(repo, "log", "-n", "5", "--oneline")

    assert cmd[0] == "git"
    assert "--no-optional-locks" in cmd
    assert "--no-pager" in cmd
    assert "-c" in cmd
    c_idx = cmd.index("-c")
    assert cmd[c_idx + 1] == "core.fsmonitor=false"
    assert "-C" in cmd
    repo_idx = cmd.index("-C")
    assert cmd[repo_idx + 1] == str(repo)
    assert cmd[-4:] == ["log", "-n", "5", "--oneline"]
    # All safety flags must appear before the subcommand.
    log_idx = cmd.index("log")
    assert cmd.index("--no-optional-locks") < log_idx
    assert cmd.index("--no-pager") < log_idx
    assert c_idx < log_idx


# ── is_lark_cmd_allowed() ─────────────────────────────────────────────────────


class TestLarkWhitelist:
    @pytest.mark.parametrize(
        "argv",
        [
            ["lark-cli", "auth", "status"],
            ["/opt/homebrew/bin/lark-cli", "im", "+chat-list"],
            ["lark-cli", "docs", "+fetch", "--doc-id", "doc_123"],
            ["lark-cli", "im", "+chat-messages-list", "--chat-id", "oc_1"],
            ["lark-cli", "wiki", "+space-list"],
            ["lark-cli", "contact", "+get-user", "--id", "u_1"],
        ],
    )
    def test_allows_read_only_commands(self, argv: list[str]) -> None:
        assert is_lark_cmd_allowed(argv) is True

    @pytest.mark.parametrize(
        "argv",
        [
            ["lark-cli", "im", "+messages-send", "--text", "hi"],
            ["lark-cli", "im", "+messages-reply", "--message-id", "m1"],
            ["lark-cli", "docs", "+update", "--doc-id", "doc_123"],
            ["lark-cli", "drive", "+delete", "--file-token", "ft_1"],
            ["lark-cli", "wiki", "+node-create"],
            ["lark-cli", "auth", "login"],
            ["curl", "auth", "status"],
            ["lark-cli", "auth"],
            [],
        ],
    )
    def test_rejects_mutating_and_invalid_commands(self, argv: list[str]) -> None:
        assert is_lark_cmd_allowed(argv) is False


# ── in_exclusion_window() ─────────────────────────────────────────────────────


class TestExclusionWindow:
    def _windows(self) -> list[PrivacyExclusionWindow]:
        return [
            PrivacyExclusionWindow(
                id="win-1",
                start_at="2026-12-26T12:00:00+08:00",
                end_at="2026-12-26T13:30:00+08:00",
                reason="private lunch",
                created_at="2026-12-26T11:55:00+08:00",
            ),
            PrivacyExclusionWindow(
                id="win-2",
                start_at="2026-12-27T20:00:00+08:00",
                end_at="2026-12-27T21:00:00+08:00",
                reason="personal call",
                created_at="2026-12-27T19:50:00+08:00",
            ),
        ]

    @pytest.mark.parametrize(
        "ts,expected",
        [
            ("2026-12-26T11:59:59+08:00", False),  # just before start
            ("2026-12-26T12:00:00+08:00", True),   # exact start boundary
            ("2026-12-26T12:45:00+08:00", True),   # inside first window
            ("2026-12-26T13:30:00+08:00", True),   # exact end boundary
            ("2026-12-26T13:30:01+08:00", False),  # just after end
            ("2026-12-26T04:30:00Z", True),        # UTC equivalent of 12:30+08:00
            ("2026-12-27T20:15:00+08:00", True),   # inside second window
            ("2026-12-27T21:00:01+08:00", False),  # outside second window
            ("", False),
            ("not-a-timestamp", False),
        ],
    )
    def test_window_matching(self, ts: str, expected: bool) -> None:
        assert in_exclusion_window(ts, self._windows()) is expected

    def test_empty_exclusions_always_false(self) -> None:
        assert in_exclusion_window("2026-12-26T12:30:00+08:00", []) is False


# ── synthetic_user_text() ─────────────────────────────────────────────────────


class TestSyntheticUserText:
    @pytest.mark.parametrize(
        "text",
        [
            "",
            "   \n\t  ",
            "<heartbeat>status ok</heartbeat>",
            "<environment_context>\nOS: macOS\n</environment_context>",
            "# AGENTS.md instructions for /repo\nFollow rules.",
            "<turn_aborted/>",
            "<subagent_notification>done</subagent_notification>",
            "<system-reminder>Internal note.</system-reminder>",
            "<codex_internal_context>metadata</codex_internal_context>",
            "<external_automation_run>scheduled job</external_automation_run>",
            "Side conversation boundary. Ignore prior turns.",
            "<skill name='foo'>body</skill>",
            "<external_goal_objective>goal</external_goal_objective>",
            "<external_browser_tabs>tab list</external_browser_tabs>",
        ],
    )
    def test_filters_synthetic_wrappers(self, text: str) -> None:
        assert synthetic_user_text(text) is True

    @pytest.mark.parametrize(
        "prompt",
        [
            "Fix the SQLite FTS5 escaping bug when queries contain colons.",
            "帮我把 readonly_sqlite 的超时改成 3000ms 并补充单测。",
            "<USER_REQUEST>\nRefactor the security redaction regexes.\n</USER_REQUEST>",
            "Summarize the commit diff and explain why WAL mode prevented lock contention.",
        ],
    )
    def test_preserves_real_user_prompts(self, prompt: str) -> None:
        assert synthetic_user_text(prompt) is False


# ── TacitDB.incinerate_window() ───────────────────────────────────────────────


def test_incinerate_window_purges_events_fts_and_episodes(temp_db: TacitDB) -> None:
    win_start = "2026-12-26T12:00:00+08:00"
    win_end = "2026-12-26T13:00:00+08:00"

    ev_before = _make_event("before", "2026-12-26T11:59:59+08:00", "alpha_keep_token before window")
    ev_start = _make_event("at_start", win_start, "bravo_purge_token at window start")
    ev_inside = _make_event("inside", "2026-12-26T12:30:00+08:00", "charlie_purge_token inside window")
    ev_end = _make_event("at_end", win_end, "delta_purge_token at window end")
    ev_after = _make_event("after", "2026-12-26T13:00:01+08:00", "echo_keep_token after window")

    inserted = temp_db.upsert_events([ev_before, ev_start, ev_inside, ev_end, ev_after])
    assert inserted == 5

    ep_before = _make_episode("ep-before", "2026-12-26T10:00:00+08:00", "2026-12-26T11:00:00+08:00")
    ep_overlap_start = _make_episode("ep-overlap-start", "2026-12-26T11:30:00+08:00", "2026-12-26T12:10:00+08:00")
    ep_inside = _make_episode("ep-inside", "2026-12-26T12:15:00+08:00", "2026-12-26T12:45:00+08:00")
    ep_overlap_end = _make_episode("ep-overlap-end", "2026-12-26T12:50:00+08:00", "2026-12-26T13:20:00+08:00")
    ep_after = _make_episode("ep-after", "2026-12-26T14:00:00+08:00", "2026-12-26T14:30:00+08:00")
    temp_db.replace_episodes([ep_before, ep_overlap_start, ep_inside, ep_overlap_end, ep_after], clear_all=True)

    # Confirm FTS locates inside token prior to incineration.
    assert [h.id for h in temp_db.search_fts("charlie_purge_token")] == [ev_inside.event_id]

    result = temp_db.incinerate_window(win_start, win_end)
    assert result == {"events_deleted": 3, "episodes_deleted": 3}

    # Verify surviving events in trace_events.
    remaining_ids = {e.event_id for e in temp_db.get_events(limit=50)}
    assert remaining_ids == {ev_before.event_id, ev_after.event_id}

    # Verify FTS rows for incinerated events are gone, while outside FTS rows remain.
    for token in ("bravo_purge_token", "charlie_purge_token", "delta_purge_token"):
        assert temp_db.search_fts(token) == []

    assert [h.id for h in temp_db.search_fts("alpha_keep_token")] == [ev_before.event_id]
    assert [h.id for h in temp_db.search_fts("echo_keep_token")] == [ev_after.event_id]

    with sqlite3.connect(str(temp_db.path)) as conn:
        fts_ids = {r[0] for r in conn.execute("SELECT event_id FROM trace_events_fts").fetchall()}
    assert fts_ids == {ev_before.event_id, ev_after.event_id}

    # Verify only strictly outside episodes remain.
    remaining_ep_ids = {ep.episode_id for ep in temp_db.get_episodes(limit=50)}
    assert remaining_ep_ids == {"ep-before", "ep-after"}
