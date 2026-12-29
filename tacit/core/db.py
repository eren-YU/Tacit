"""Thread-safe SQLite WAL + FTS5 local sovereign cognitive store."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from tacit.core.config import get_bundles_dir, get_db_path, get_folios_dir, get_tacit_home
from tacit.core.schemas import (
    CollectorStatus,
    CouncilRunSummary,
    DeadEndBranch,
    DebateTurn,
    IntentEpisode,
    ProjectThread,
    ProposalCard,
    ScoreBreakdown,
    SearchHit,
    TasteRule,
    TraceEvent,
)

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS trace_events (
    event_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    day TEXT NOT NULL,
    thread_id TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    cwd TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'observation',
    excerpt TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    time_basis TEXT NOT NULL DEFAULT 'event_timestamp',
    is_error INTEGER NOT NULL DEFAULT 0,
    truncated INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_trace_events_day ON trace_events(day DESC, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_trace_events_source ON trace_events(source, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_trace_events_project ON trace_events(project, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_trace_events_thread ON trace_events(thread_id, occurred_at ASC);
CREATE INDEX IF NOT EXISTS idx_trace_events_occurred ON trace_events(occurred_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS trace_events_fts USING fts5(
    event_id UNINDEXED,
    title,
    project,
    excerpt,
    source_ref,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS intent_episodes (
    episode_id TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    project TEXT NOT NULL,
    title TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    sources_json TEXT NOT NULL DEFAULT '[]',
    anomaly_trigger TEXT NOT NULL DEFAULT '',
    dead_ends_json TEXT NOT NULL DEFAULT '[]',
    pivot_signal TEXT NOT NULL DEFAULT '',
    breakthrough_outcome TEXT NOT NULL DEFAULT '',
    invariant_learned TEXT NOT NULL DEFAULT '',
    counterfactual_cost_minutes INTEGER NOT NULL DEFAULT 0,
    context_restore_prompt TEXT NOT NULL DEFAULT '',
    anchor_event_ids_json TEXT NOT NULL DEFAULT '[]',
    event_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    commit_count INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_episodes_day ON intent_episodes(day DESC, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_episodes_project ON intent_episodes(project, started_at DESC);

CREATE TABLE IF NOT EXISTS project_threads (
    thread_id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    active_days INTEGER NOT NULL DEFAULT 1,
    episode_ids_json TEXT NOT NULL DEFAULT '[]',
    proposal_ids_json TEXT NOT NULL DEFAULT '[]',
    dead_ends_resolved INTEGER NOT NULL DEFAULT 0,
    event_count INTEGER NOT NULL DEFAULT 0,
    nodes_json TEXT NOT NULL DEFAULT '[]',
    edges_json TEXT NOT NULL DEFAULT '[]',
    current_blocker TEXT NOT NULL DEFAULT '',
    next_optimal_move TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS council_runs (
    run_id TEXT PRIMARY KEY,
    pack_id TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'openai_compatible',
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    events_analyzed INTEGER NOT NULL DEFAULT 0,
    episodes_analyzed INTEGER NOT NULL DEFAULT 0,
    candidates_generated INTEGER NOT NULL DEFAULT 0,
    proposals_passed INTEGER NOT NULL DEFAULT 0,
    proposals_intercepted INTEGER NOT NULL DEFAULT 0,
    threshold REAL NOT NULL DEFAULT 8.8,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    compression_ratio TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS proposals (
    proposal_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    proposal_type TEXT NOT NULL,
    status TEXT NOT NULL,
    title TEXT NOT NULL,
    sharp_claim TEXT NOT NULL,
    why_survived TEXT NOT NULL DEFAULT '',
    artifact_name TEXT NOT NULL DEFAULT '',
    artifact_markdown TEXT NOT NULL,
    preview_excerpt TEXT NOT NULL DEFAULT '',
    scarcity_tag TEXT NOT NULL DEFAULT '',
    estimated_leverage TEXT NOT NULL DEFAULT '',
    red_team_score REAL NOT NULL DEFAULT 0.0,
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    intercept_reason TEXT NOT NULL DEFAULT '',
    anchor_event_ids_json TEXT NOT NULL DEFAULT '[]',
    episode_ids_json TEXT NOT NULL DEFAULT '[]',
    project TEXT NOT NULL DEFAULT '',
    debate_log_json TEXT NOT NULL DEFAULT '[]',
    shipped_targets_json TEXT NOT NULL DEFAULT '[]',
    dismiss_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status, red_team_score DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_proposals_run ON proposals(run_id);

CREATE TABLE IF NOT EXISTS taste_rules (
    rule_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    rule_text TEXT NOT NULL,
    source_proposal_id TEXT NOT NULL DEFAULT '',
    weight REAL NOT NULL DEFAULT 1.0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collector_cursors (
    cursor_key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    cursor_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collector_status (
    source TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    events_found INTEGER NOT NULL DEFAULT 0,
    errors_json TEXT NOT NULL DEFAULT '[]',
    last_checked_at TEXT NOT NULL DEFAULT '',
    limits TEXT NOT NULL DEFAULT '',
    elapsed_seconds REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS kv_meta (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS substrate_bundles (
    day TEXT PRIMARY KEY,
    bundle_sha256 TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS folios_v2 (
    day TEXT PRIMARY KEY,
    bundle_sha256 TEXT NOT NULL,
    model TEXT NOT NULL,
    provider TEXT NOT NULL,
    folio_json TEXT NOT NULL,
    compiled_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS folios_v2_fts USING fts5(
    day UNINDEXED,
    headline,
    day_thesis,
    day_overview,
    tiles_text,
    tracks_text,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS crystallizations_v2 (
    cache_key TEXT PRIMARY KEY,
    window_label TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    compiled_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_curation (
    day TEXT NOT NULL,
    event_id TEXT NOT NULL,
    action TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, event_id)
);

CREATE TABLE IF NOT EXISTS daily_todos (
    todo_id TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    text TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'manual',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_daily_todos_day ON daily_todos(day, position ASC, created_at ASC);
"""


_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CURATION_ACTIONS = frozenset({"star", "exclude", "rescue"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)


class TacitDB:
    """Thread-safe local cognitive database backed by SQLite WAL + FTS5."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.path = Path(db_path).expanduser().resolve() if db_path else get_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _build_folio_fts_fields(day: str, folio: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
        headline = str(folio.get("headline") or "")
        day_thesis = str(folio.get("dayThesis") or "")
        overview_parts = [
            str(folio.get("dayOverview") or ""),
            *[str(item) for item in (folio.get("openLoops") or [])],
            str(folio.get("nextFirstCut") or ""),
        ]
        day_overview = " ".join(p for p in overview_parts if p)

        tiles_parts: list[str] = []
        tracks_list: list[str] = []
        for tile in folio.get("tiles") or []:
            if not isinstance(tile, dict):
                continue
            trk = str(tile.get("track") or "").strip().upper()
            if trk and trk not in tracks_list:
                tracks_list.append(trk)
            narrative = " ".join(str(p) for p in (tile.get("narrative") or []))
            proof_lines = " ".join(
                str(pl.get("s") or "") for pl in (tile.get("proofLines") or []) if isinstance(pl, dict)
            )
            tile_blob = " ".join(
                p
                for p in (
                    str(tile.get("title") or ""),
                    str(tile.get("metric") or ""),
                    str(tile.get("summary") or ""),
                    str(tile.get("origin") or ""),
                    str(tile.get("pivot") or ""),
                    str(tile.get("outcome") or ""),
                    str(tile.get("proofFile") or ""),
                    narrative,
                    str(tile.get("tacitLaw") or ""),
                    proof_lines,
                    str(tile.get("starText") or ""),
                )
                if p
            )
            if tile_blob:
                tiles_parts.append(tile_blob)
        return (
            day,
            headline,
            day_thesis,
            day_overview,
            "\n".join(tiles_parts),
            " ".join(tracks_list),
        )

    def init_schema(self) -> None:
        from tacit.core.migrations import run_migrations

        with self._lock, self._conn() as conn:
            conn.executescript(SCHEMA_SQL)
            run_migrations(self.path, conn)
            missing_rows = conn.execute(
                """
                SELECT day, folio_json FROM folios_v2
                WHERE day NOT IN (SELECT day FROM folios_v2_fts)
                """
            ).fetchall()
            for r in missing_rows:
                folio_obj = _loads(r["folio_json"], {})
                if isinstance(folio_obj, dict):
                    conn.execute(
                        """
                        INSERT INTO folios_v2_fts (day, headline, day_thesis, day_overview, tiles_text, tracks_text)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        self._build_folio_fts_fields(r["day"], folio_obj),
                    )

    # ── Trace Events ──────────────────────────────────────────────────────────

    def upsert_events(self, events: list[TraceEvent]) -> int:
        if not events:
            return 0
        inserted = 0
        with self._lock, self._conn() as conn:
            for ev in events:
                cur = conn.execute(
                    """
                    INSERT INTO trace_events (
                        event_id, source, kind, occurred_at, day, thread_id, project,
                        cwd, title, role, excerpt, source_ref, time_basis, is_error,
                        truncated, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(event_id) DO UPDATE SET
                        project = excluded.project,
                        title = CASE WHEN excluded.title != '' THEN excluded.title ELSE trace_events.title END,
                        metadata_json = excluded.metadata_json
                    """,
                    (
                        ev.event_id,
                        ev.source,
                        ev.kind,
                        ev.occurred_at,
                        ev.day,
                        ev.thread_id,
                        ev.project,
                        ev.cwd,
                        ev.title,
                        ev.role,
                        ev.excerpt,
                        ev.source_ref,
                        ev.time_basis,
                        1 if ev.is_error else 0,
                        1 if ev.truncated else 0,
                        _dumps(ev.metadata),
                    ),
                )
                if cur.rowcount == 1:
                    exists_fts = conn.execute(
                        "SELECT 1 FROM trace_events_fts WHERE event_id = ? LIMIT 1",
                        (ev.event_id,),
                    ).fetchone()
                    if not exists_fts:
                        conn.execute(
                            "INSERT INTO trace_events_fts (event_id, title, project, excerpt, source_ref) VALUES (?, ?, ?, ?, ?)",
                            (ev.event_id, ev.title, ev.project, ev.excerpt, ev.source_ref),
                        )
                        inserted += 1
        return inserted

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> TraceEvent:
        return TraceEvent(
            event_id=row["event_id"],
            source=row["source"],
            kind=row["kind"],
            occurred_at=row["occurred_at"],
            day=row["day"],
            thread_id=row["thread_id"],
            project=row["project"],
            cwd=row["cwd"],
            title=row["title"],
            role=row["role"],
            excerpt=row["excerpt"],
            source_ref=row["source_ref"],
            time_basis=row["time_basis"],
            is_error=bool(row["is_error"]),
            truncated=bool(row["truncated"]),
            metadata=_loads(row["metadata_json"], {}),
        )

    def get_events(
        self,
        *,
        start_at: str | None = None,
        end_at: str | None = None,
        day: str | None = None,
        source: str | None = None,
        project: str | None = None,
        is_error: bool | None = None,
        limit: int = 500,
    ) -> list[TraceEvent]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_at:
            clauses.append("occurred_at >= ?")
            params.append(start_at)
        if end_at:
            clauses.append("occurred_at <= ?")
            params.append(end_at)
        if day:
            clauses.append("day = ?")
            params.append(day)
        if source:
            clauses.append("source = ?")
            params.append(source)
        if project:
            clauses.append("project = ?")
            params.append(project)
        if is_error is not None:
            clauses.append("is_error = ?")
            params.append(1 if is_error else 0)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM trace_events {where} ORDER BY occurred_at DESC LIMIT ?"
        params.append(limit)
        with self._lock, self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_event(r) for r in rows]

    def get_events_for_day(self, day: str) -> list[TraceEvent]:
        clean_day = day.strip()[:10]
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM trace_events WHERE day = ? ORDER BY occurred_at ASC",
                (clean_day,),
            ).fetchall()
        return [self._row_to_event(r) for r in rows]

    def get_events_by_ids(self, event_ids: list[str]) -> list[TraceEvent]:
        if not event_ids:
            return []
        unique_ids = list(dict.fromkeys(event_ids))
        results: list[TraceEvent] = []
        with self._lock, self._conn() as conn:
            for i in range(0, len(unique_ids), 200):
                chunk = unique_ids[i : i + 200]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM trace_events WHERE event_id IN ({placeholders}) ORDER BY occurred_at ASC",
                    chunk,
                ).fetchall()
                results.extend(self._row_to_event(r) for r in rows)
        return results

    def existing_event_ids(self, event_ids: list[str]) -> set[str]:
        if not event_ids:
            return set()
        found: set[str] = set()
        unique_ids = list(dict.fromkeys(event_ids))
        with self._lock, self._conn() as conn:
            for i in range(0, len(unique_ids), 400):
                chunk = unique_ids[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT event_id FROM trace_events WHERE event_id IN ({placeholders})",
                    chunk,
                ).fetchall()
                found.update(r["event_id"] for r in rows)
        return found

    def count_events(self) -> int:
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM trace_events").fetchone()
            return int(row["c"]) if row else 0

    def search_fts(self, query: str, limit: int = 30) -> list[SearchHit]:
        clean = query.strip()
        if not clean:
            return []
        hits: list[SearchHit] = []
        like_pat = f"%{clean}%"
        with self._lock, self._conn() as conn:
            # Proposals
            prop_rows = conn.execute(
                """
                SELECT proposal_id, title, sharp_claim, proposal_type, project, created_at
                FROM proposals
                WHERE title LIKE ? OR sharp_claim LIKE ? OR artifact_markdown LIKE ? OR project LIKE ?
                ORDER BY red_team_score DESC, created_at DESC LIMIT ?
                """,
                (like_pat, like_pat, like_pat, like_pat, max(5, limit // 3)),
            ).fetchall()
            for r in prop_rows:
                hits.append(
                    SearchHit(
                        entity_type="proposal",
                        id=r["proposal_id"],
                        title=r["title"],
                        snippet=r["sharp_claim"][:220],
                        source=r["proposal_type"],
                        day=r["created_at"][:10],
                        project=r["project"],
                        score=1.0,
                        occurred_at=r["created_at"],
                    )
                )

            # Episodes
            ep_rows = conn.execute(
                """
                SELECT episode_id, title, breakthrough_outcome, anomaly_trigger, project, day, started_at
                FROM intent_episodes
                WHERE title LIKE ? OR breakthrough_outcome LIKE ? OR anomaly_trigger LIKE ?
                   OR invariant_learned LIKE ? OR project LIKE ?
                ORDER BY started_at DESC LIMIT ?
                """,
                (like_pat, like_pat, like_pat, like_pat, like_pat, max(5, limit // 3)),
            ).fetchall()
            for r in ep_rows:
                hits.append(
                    SearchHit(
                        entity_type="episode",
                        id=r["episode_id"],
                        title=r["title"],
                        snippet=(r["breakthrough_outcome"] or r["anomaly_trigger"])[:220],
                        source="episode",
                        day=r["day"],
                        project=r["project"],
                        score=0.9,
                        occurred_at=r["started_at"],
                    )
                )

            # Events via trigram FTS5 (tokens < 3 chars fall back to LIKE for CJK 2-char queries)
            ev_limit = max(10, limit - len(hits))
            tokens = [tok for tok in clean.replace('"', " ").split() if tok]
            ev_rows = []
            if tokens and all(len(tok) >= 3 for tok in tokens):
                try:
                    fts_query = " ".join(f'"{tok}"' for tok in tokens)
                    ev_rows = conn.execute(
                        """
                        SELECT e.event_id, e.title, e.source, e.day, e.project, e.occurred_at, e.excerpt,
                               bm25(trace_events_fts) AS rank
                        FROM trace_events_fts f
                        JOIN trace_events e ON e.event_id = f.event_id
                        WHERE trace_events_fts MATCH ?
                        ORDER BY rank LIMIT ?
                        """,
                        (fts_query, ev_limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    ev_rows = []
            if not ev_rows:
                ev_rows = conn.execute(
                    """
                    SELECT event_id, title, source, day, project, occurred_at, excerpt, 0.5 AS rank
                    FROM trace_events
                    WHERE excerpt LIKE ? OR title LIKE ? OR project LIKE ? OR source_ref LIKE ?
                    ORDER BY occurred_at DESC LIMIT ?
                    """,
                    (like_pat, like_pat, like_pat, like_pat, ev_limit),
                ).fetchall()
            for r in ev_rows:
                hits.append(
                    SearchHit(
                        entity_type="event",
                        id=r["event_id"],
                        title=r["title"] or f"{r['source']} · {r['project'] or 'trace'}",
                        snippet=r["excerpt"][:240],
                        source=r["source"],
                        day=r["day"],
                        project=r["project"],
                        score=float(abs(r["rank"])) if r["rank"] is not None else 0.5,
                        occurred_at=r["occurred_at"],
                    )
                )
        return hits[:limit]

    # ── Intent Episodes ───────────────────────────────────────────────────────

    def replace_episodes(self, episodes: list[IntentEpisode], *, clear_all: bool = False) -> None:
        with self._lock, self._conn() as conn:
            if clear_all:
                conn.execute("DELETE FROM intent_episodes")
            for ep in episodes:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO intent_episodes (
                        episode_id, day, project, title, started_at, ended_at,
                        duration_minutes, sources_json, anomaly_trigger, dead_ends_json,
                        pivot_signal, breakthrough_outcome, invariant_learned,
                        counterfactual_cost_minutes, context_restore_prompt,
                        anchor_event_ids_json, event_count, failure_count, commit_count,
                        metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ep.episode_id,
                        ep.day,
                        ep.project,
                        ep.title,
                        ep.started_at,
                        ep.ended_at,
                        ep.duration_minutes,
                        _dumps(ep.sources),
                        ep.anomaly_trigger,
                        _dumps([d.model_dump() for d in ep.dead_ends]),
                        ep.pivot_signal,
                        ep.breakthrough_outcome,
                        ep.invariant_learned,
                        ep.counterfactual_cost_minutes,
                        ep.context_restore_prompt,
                        _dumps(ep.anchor_event_ids),
                        ep.event_count,
                        ep.failure_count,
                        ep.commit_count,
                        _dumps(ep.metadata),
                    ),
                )

    @staticmethod
    def _row_to_episode(row: sqlite3.Row) -> IntentEpisode:
        dead_raw = _loads(row["dead_ends_json"], [])
        return IntentEpisode(
            episode_id=row["episode_id"],
            day=row["day"],
            project=row["project"],
            title=row["title"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            duration_minutes=row["duration_minutes"],
            sources=_loads(row["sources_json"], []),
            anomaly_trigger=row["anomaly_trigger"],
            dead_ends=[DeadEndBranch.model_validate(d) for d in dead_raw],
            pivot_signal=row["pivot_signal"],
            breakthrough_outcome=row["breakthrough_outcome"],
            invariant_learned=row["invariant_learned"],
            counterfactual_cost_minutes=row["counterfactual_cost_minutes"],
            context_restore_prompt=row["context_restore_prompt"],
            anchor_event_ids=_loads(row["anchor_event_ids_json"], []),
            event_count=row["event_count"],
            failure_count=row["failure_count"],
            commit_count=row["commit_count"],
            metadata=_loads(row["metadata_json"], {}),
        )

    def get_episodes(
        self,
        *,
        day: str | None = None,
        project: str | None = None,
        limit: int = 200,
    ) -> list[IntentEpisode]:
        clauses: list[str] = []
        params: list[Any] = []
        if day:
            clauses.append("day = ?")
            params.append(day)
        if project:
            clauses.append("project = ?")
            params.append(project)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM intent_episodes {where} ORDER BY started_at DESC LIMIT ?"
        params.append(limit)
        with self._lock, self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_episode(r) for r in rows]

    def get_episodes_by_ids(self, episode_ids: list[str]) -> list[IntentEpisode]:
        if not episode_ids:
            return []
        placeholders = ",".join("?" for _ in episode_ids)
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM intent_episodes WHERE episode_id IN ({placeholders}) ORDER BY started_at ASC",
                episode_ids,
            ).fetchall()
        return [self._row_to_episode(r) for r in rows]

    # ── Project Threads (Causal Atlas) ────────────────────────────────────────

    def replace_threads(self, threads: list[ProjectThread], *, clear_all: bool = False) -> None:
        with self._lock, self._conn() as conn:
            if clear_all:
                conn.execute("DELETE FROM project_threads")
            for th in threads:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO project_threads (
                        thread_id, project, title, summary, status, first_seen_at,
                        last_seen_at, active_days, episode_ids_json, proposal_ids_json,
                        dead_ends_resolved, event_count, nodes_json, edges_json,
                        current_blocker, next_optimal_move
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        th.thread_id,
                        th.project,
                        th.title,
                        th.summary,
                        th.status,
                        th.first_seen_at,
                        th.last_seen_at,
                        th.active_days,
                        _dumps(th.episode_ids),
                        _dumps(th.proposal_ids),
                        th.dead_ends_resolved,
                        th.event_count,
                        _dumps([n.model_dump() for n in th.nodes]),
                        _dumps([e.model_dump() for e in th.edges]),
                        th.current_blocker,
                        th.next_optimal_move,
                    ),
                )

    def get_threads(self) -> list[ProjectThread]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM project_threads ORDER BY event_count DESC, last_seen_at DESC"
            ).fetchall()
        return [
            ProjectThread(
                thread_id=r["thread_id"],
                project=r["project"],
                title=r["title"],
                summary=r["summary"],
                status=r["status"],
                first_seen_at=r["first_seen_at"],
                last_seen_at=r["last_seen_at"],
                active_days=r["active_days"],
                episode_ids=_loads(r["episode_ids_json"], []),
                proposal_ids=_loads(r["proposal_ids_json"], []),
                dead_ends_resolved=r["dead_ends_resolved"],
                event_count=r["event_count"],
                nodes=_loads(r["nodes_json"], []),
                edges=_loads(r["edges_json"], []),
                current_blocker=r["current_blocker"],
                next_optimal_move=r["next_optimal_move"],
            )
            for r in rows
        ]

    # ── Council Runs ──────────────────────────────────────────────────────────

    def upsert_run(self, run: CouncilRunSummary) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO council_runs (
                    run_id, pack_id, mode, window_start, window_end, started_at,
                    finished_at, status, events_analyzed, episodes_analyzed,
                    candidates_generated, proposals_passed, proposals_intercepted,
                    threshold, input_tokens, output_tokens, total_tokens,
                    compression_ratio, error_message, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    run.pack_id,
                    run.mode,
                    run.window_start,
                    run.window_end,
                    run.started_at,
                    run.finished_at,
                    run.status,
                    run.events_analyzed,
                    run.episodes_analyzed,
                    run.candidates_generated,
                    run.proposals_passed,
                    run.proposals_intercepted,
                    run.threshold,
                    run.input_tokens,
                    run.output_tokens,
                    run.total_tokens,
                    run.compression_ratio,
                    run.error_message,
                    run.notes,
                ),
            )

    def get_runs(self, limit: int = 20) -> list[CouncilRunSummary]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM council_runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [CouncilRunSummary(**dict(r)) for r in rows]

    # ── Proposals ─────────────────────────────────────────────────────────────

    def upsert_proposal(self, prop: ProposalCard) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO proposals (
                    proposal_id, run_id, pack_id, proposal_type, status, title,
                    sharp_claim, why_survived, artifact_name, artifact_markdown,
                    preview_excerpt, scarcity_tag, estimated_leverage, red_team_score,
                    score_breakdown_json, intercept_reason, anchor_event_ids_json,
                    episode_ids_json, project, debate_log_json, shipped_targets_json,
                    dismiss_reason, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prop.proposal_id,
                    prop.run_id,
                    prop.pack_id,
                    prop.proposal_type,
                    prop.status,
                    prop.title,
                    prop.sharp_claim,
                    prop.why_survived,
                    prop.artifact_name,
                    prop.artifact_markdown,
                    prop.preview_excerpt,
                    prop.scarcity_tag,
                    prop.estimated_leverage,
                    prop.red_team_score,
                    _dumps(prop.score_breakdown.model_dump()),
                    prop.intercept_reason,
                    _dumps(prop.anchor_event_ids),
                    _dumps(prop.episode_ids),
                    prop.project,
                    _dumps([t.model_dump() for t in prop.debate_log]),
                    _dumps(prop.shipped_targets),
                    prop.dismiss_reason,
                    prop.created_at,
                    prop.updated_at,
                ),
            )

    @staticmethod
    def _row_to_proposal(row: sqlite3.Row) -> ProposalCard:
        return ProposalCard(
            proposal_id=row["proposal_id"],
            run_id=row["run_id"],
            pack_id=row["pack_id"],
            proposal_type=row["proposal_type"],
            status=row["status"],
            title=row["title"],
            sharp_claim=row["sharp_claim"],
            why_survived=row["why_survived"],
            artifact_name=row["artifact_name"],
            artifact_markdown=row["artifact_markdown"],
            preview_excerpt=row["preview_excerpt"],
            scarcity_tag=row["scarcity_tag"],
            estimated_leverage=row["estimated_leverage"],
            red_team_score=float(row["red_team_score"]),
            score_breakdown=ScoreBreakdown.model_validate(_loads(row["score_breakdown_json"], {})),
            intercept_reason=row["intercept_reason"],
            anchor_event_ids=_loads(row["anchor_event_ids_json"], []),
            episode_ids=_loads(row["episode_ids_json"], []),
            project=row["project"],
            debate_log=[DebateTurn.model_validate(d) for d in _loads(row["debate_log_json"], [])],
            shipped_targets=_loads(row["shipped_targets_json"], []),
            dismiss_reason=row["dismiss_reason"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_proposals(
        self,
        *,
        status: str | None = None,
        proposal_type: str | None = None,
        limit: int = 100,
    ) -> list[ProposalCard]:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if proposal_type and proposal_type != "all":
            clauses.append("proposal_type = ?")
            params.append(proposal_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM proposals {where} ORDER BY red_team_score DESC, created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock, self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_proposal(r) for r in rows]

    def get_proposal(self, proposal_id: str) -> ProposalCard | None:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM proposals WHERE proposal_id = ?", (proposal_id,)
            ).fetchone()
        return self._row_to_proposal(row) if row else None

    def count_proposals_by_status(self) -> dict[str, int]:
        counts = {"inbox": 0, "accepted": 0, "dismissed": 0, "intercepted": 0}
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM proposals GROUP BY status"
            ).fetchall()
        for r in rows:
            counts[r["status"]] = int(r["c"])
        return counts

    # ── Taste Rules ───────────────────────────────────────────────────────────

    def upsert_taste_rule(self, rule: TasteRule) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO taste_rules (
                    rule_id, kind, rule_text, source_proposal_id, weight, active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule.rule_id,
                    rule.kind,
                    rule.rule_text,
                    rule.source_proposal_id,
                    rule.weight,
                    1 if rule.active else 0,
                    rule.created_at,
                ),
            )

    def get_taste_rules(self, *, active_only: bool = False) -> list[TasteRule]:
        sql = "SELECT * FROM taste_rules"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY created_at DESC"
        with self._lock, self._conn() as conn:
            rows = conn.execute(sql).fetchall()
        return [
            TasteRule(
                rule_id=r["rule_id"],
                kind=r["kind"],
                rule_text=r["rule_text"],
                source_proposal_id=r["source_proposal_id"],
                weight=float(r["weight"]),
                active=bool(r["active"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def delete_taste_rule(self, rule_id: str) -> bool:
        with self._lock, self._conn() as conn:
            cur = conn.execute("DELETE FROM taste_rules WHERE rule_id = ?", (rule_id,))
            return cur.rowcount > 0

    def toggle_taste_rule(self, rule_id: str, active: bool) -> TasteRule | None:
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE taste_rules SET active = ? WHERE rule_id = ?",
                (1 if active else 0, rule_id),
            )
            row = conn.execute("SELECT * FROM taste_rules WHERE rule_id = ?", (rule_id,)).fetchone()
        if not row:
            return None
        return TasteRule(
            rule_id=row["rule_id"],
            kind=row["kind"],
            rule_text=row["rule_text"],
            source_proposal_id=row["source_proposal_id"],
            weight=float(row["weight"]),
            active=bool(row["active"]),
            created_at=row["created_at"],
        )

    # ── Cursors, Collector Status & Meta ──────────────────────────────────────

    def get_cursor(self, cursor_key: str) -> dict[str, Any] | None:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT cursor_json FROM collector_cursors WHERE cursor_key = ?", (cursor_key,)
            ).fetchone()
        return _loads(row["cursor_json"], None) if row else None

    def set_cursor(self, cursor_key: str, source: str, data: dict[str, Any], updated_at: str) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO collector_cursors (cursor_key, source, cursor_json, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (cursor_key, source, _dumps(data), updated_at),
            )

    def upsert_collector_status(self, status: CollectorStatus) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO collector_status (
                    source, state, events_found, errors_json, last_checked_at, limits, elapsed_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    status.source,
                    status.state,
                    status.events_found,
                    _dumps(status.errors),
                    status.last_checked_at,
                    status.limits,
                    status.elapsed_seconds,
                ),
            )

    def get_collector_statuses(self) -> list[CollectorStatus]:
        with self._lock, self._conn() as conn:
            rows = conn.execute("SELECT * FROM collector_status ORDER BY source ASC").fetchall()
        return [
            CollectorStatus(
                source=r["source"],
                state=r["state"],
                events_found=int(r["events_found"]),
                errors=_loads(r["errors_json"], []),
                last_checked_at=r["last_checked_at"],
                limits=r["limits"],
                elapsed_seconds=float(r["elapsed_seconds"]),
            )
            for r in rows
        ]

    def set_meta(self, key: str, value: Any, updated_at: str) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO kv_meta (key, value_json, updated_at) VALUES (?, ?, ?)",
                (key, _dumps(value), updated_at),
            )

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT value_json FROM kv_meta WHERE key = ?", (key,)).fetchone()
        return _loads(row["value_json"], default) if row else default

    # ── v2.1 Standalone Substrate Bundles & Compiled Folios ───────────────────

    def upsert_substrate_bundle(
        self, day: str, bundle_sha256: str, manifest: dict[str, Any], updated_at: str
    ) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO substrate_bundles (day, bundle_sha256, manifest_json, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (day, bundle_sha256, _dumps(manifest), updated_at),
            )

    def list_substrate_bundles(self, limit: int = 365) -> list[dict[str, Any]]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT day, bundle_sha256, manifest_json, updated_at FROM substrate_bundles ORDER BY day DESC LIMIT ?",
                (limit,),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            manifest = _loads(r["manifest_json"], {})
            if isinstance(manifest, dict):
                manifest.setdefault("day", r["day"])
                manifest.setdefault("bundle_sha256", r["bundle_sha256"])
                manifest.setdefault("updated_at", r["updated_at"])
                results.append(manifest)
        return results

    def get_substrate_bundle(self, day: str) -> dict[str, Any] | None:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT day, bundle_sha256, manifest_json, updated_at FROM substrate_bundles WHERE day = ?",
                (day,),
            ).fetchone()
        if not row:
            return None
        manifest = _loads(row["manifest_json"], {})
        if isinstance(manifest, dict):
            manifest.setdefault("day", row["day"])
            manifest.setdefault("bundle_sha256", row["bundle_sha256"])
            manifest.setdefault("updated_at", row["updated_at"])
            return manifest
        return None

    def upsert_folio_v2(
        self,
        day: str,
        bundle_sha256: str,
        model: str,
        provider: str,
        folio: dict[str, Any],
        compiled_at: str,
    ) -> None:
        fts_fields = self._build_folio_fts_fields(day, folio)
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT INTO folios_v2 (day, bundle_sha256, model, provider, folio_json, compiled_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(day) DO UPDATE SET
                    bundle_sha256 = excluded.bundle_sha256,
                    model = excluded.model,
                    provider = excluded.provider,
                    folio_json = excluded.folio_json,
                    compiled_at = excluded.compiled_at
                """,
                (day, bundle_sha256, model, provider, _dumps(folio), compiled_at),
            )
            conn.execute("DELETE FROM folios_v2_fts WHERE day = ?", (day,))
            conn.execute(
                """
                INSERT INTO folios_v2_fts (day, headline, day_thesis, day_overview, tiles_text, tracks_text)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                fts_fields,
            )

    def list_folios_v2(
        self,
        limit: int = 365,
        start_day: str = "",
        end_day: str = "",
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_day:
            clauses.append("day >= ?")
            params.append(start_day)
        if end_day:
            clauses.append("day <= ?")
            params.append(end_day)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT day, bundle_sha256, model, provider, folio_json, compiled_at, head_rev "
            f"FROM folios_v2 {where} ORDER BY day DESC LIMIT ?"
        )
        params.append(limit)
        with self._lock, self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            data = _loads(r["folio_json"], None)
            if isinstance(data, dict):
                data.setdefault("id", r["day"])
                data.setdefault("bundleSha256", r["bundle_sha256"])
                data.setdefault("compiledModel", r["model"])
                data.setdefault("compiledProvider", r["provider"])
                data.setdefault("compiledAt", r["compiled_at"])
                head_rev = str(r["head_rev"] or "")
                if head_rev:
                    data["headRev"] = head_rev
                else:
                    data.setdefault("headRev", "")
                out.append(data)
        return out

    def get_folio_v2(self, day: str) -> dict[str, Any] | None:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT day, bundle_sha256, model, provider, folio_json, compiled_at, head_rev FROM folios_v2 WHERE day = ?",
                (day,),
            ).fetchone()
        if not row:
            return None
        data = _loads(row["folio_json"], None)
        if isinstance(data, dict):
            data.setdefault("id", row["day"])
            data.setdefault("bundleSha256", row["bundle_sha256"])
            data.setdefault("compiledModel", row["model"])
            data.setdefault("compiledProvider", row["provider"])
            data.setdefault("compiledAt", row["compiled_at"])
            head_rev = str(row["head_rev"] or "")
            if head_rev:
                data["headRev"] = head_rev
            else:
                data.setdefault("headRev", "")
            return data
        return None

    def search_folios_v2(
        self,
        query: str = "",
        month: str = "",
        track: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        from tacit.folio.schema import format_day_labels

        clean_q = (query or "").strip()
        q_lower = clean_q.lower()
        q_terms = [tok for tok in q_lower.split() if tok]
        clean_month = (month or "").strip()
        clean_track = (track or "").strip().upper()
        cap = max(1, min(500, int(limit or 100)))

        candidate_rows: list[sqlite3.Row] = []
        seen_days: set[str] = set()

        with self._lock, self._conn() as conn:
            if clean_q:
                tokens = [tok for tok in clean_q.replace('"', " ").split() if tok]
                if tokens and all(len(tok) >= 3 for tok in tokens):
                    fts_query = " ".join(f'"{tok}"' for tok in tokens)
                    try:
                        if clean_month:
                            fts_rows = conn.execute(
                                """
                                SELECT v.day, v.folio_json, bm25(folios_v2_fts) AS rank
                                FROM folios_v2_fts f
                                JOIN folios_v2 v ON v.day = f.day
                                WHERE folios_v2_fts MATCH ? AND v.day LIKE ?
                                ORDER BY rank, v.day DESC
                                LIMIT ?
                                """,
                                (fts_query, f"{clean_month}%", cap * 3),
                            ).fetchall()
                        else:
                            fts_rows = conn.execute(
                                """
                                SELECT v.day, v.folio_json, bm25(folios_v2_fts) AS rank
                                FROM folios_v2_fts f
                                JOIN folios_v2 v ON v.day = f.day
                                WHERE folios_v2_fts MATCH ?
                                ORDER BY rank, v.day DESC
                                LIMIT ?
                                """,
                                (fts_query, cap * 3),
                            ).fetchall()
                        for r in fts_rows:
                            if r["day"] not in seen_days:
                                seen_days.add(r["day"])
                                candidate_rows.append(r)
                    except sqlite3.OperationalError:
                        pass

                # Substring fallback so CJK mid-sentence substrings and date searches always match.
                if clean_month:
                    fallback_rows = conn.execute(
                        "SELECT day, folio_json FROM folios_v2 WHERE day LIKE ? ORDER BY day DESC",
                        (f"{clean_month}%",),
                    ).fetchall()
                else:
                    fallback_rows = conn.execute(
                        "SELECT day, folio_json FROM folios_v2 ORDER BY day DESC"
                    ).fetchall()
                for r in fallback_rows:
                    if r["day"] in seen_days:
                        continue
                    hay_raw = f"{r['day']} {r['folio_json']}".lower()
                    if all(term in hay_raw for term in q_terms):
                        seen_days.add(r["day"])
                        candidate_rows.append(r)
            else:
                if clean_month:
                    candidate_rows = conn.execute(
                        "SELECT day, folio_json FROM folios_v2 WHERE day LIKE ? ORDER BY day DESC",
                        (f"{clean_month}%",),
                    ).fetchall()
                else:
                    candidate_rows = conn.execute(
                        "SELECT day, folio_json FROM folios_v2 ORDER BY day DESC"
                    ).fetchall()

        hits: list[dict[str, Any]] = []
        for r in candidate_rows:
            day = str(r["day"])
            if clean_month and not day.startswith(clean_month):
                continue
            folio = _loads(r["folio_json"], None)
            if not isinstance(folio, dict):
                continue
            tiles = [t for t in (folio.get("tiles") or []) if isinstance(t, dict)]
            tracks: list[str] = []
            for t in tiles:
                trk = str(t.get("track") or "").strip().upper()
                if trk and trk not in tracks:
                    tracks.append(trk)
            if clean_track and clean_track not in tracks:
                continue

            matched_snippet = str(folio.get("dayThesis") or folio.get("dayOverview") or folio.get("headline") or "")
            if q_terms:
                for t in tiles:
                    t_title = str(t.get("title") or "")
                    t_summary = str(t.get("summary") or "")
                    t_law = str(t.get("tacitLaw") or "")
                    t_proof = str(t.get("proofFile") or "")
                    t_metric = str(t.get("metric") or "")
                    t_narr = " ".join(str(p) for p in (t.get("narrative") or []))
                    tile_hay = f"{t_title} {t_summary} {t_law} {t_proof} {t_metric} {t_narr}".lower()
                    if any(term in tile_hay for term in q_terms):
                        if any(term in t_law.lower() for term in q_terms) and t_law:
                            matched_snippet = f"{t_title} — {t_law}"
                        else:
                            matched_snippet = f"{t_title} — {t_summary}" if t_summary else t_title
                        break

            labels = format_day_labels(day)
            hits.append(
                {
                    "day": day,
                    "shortDate": str(folio.get("shortDate") or labels["shortDate"]),
                    "displayDate": str(folio.get("displayDate") or labels["displayDate"]),
                    "weekday": str(folio.get("weekday") or labels["weekday"]),
                    "headline": str(folio.get("headline") or ""),
                    "dayThesis": str(folio.get("dayThesis") or ""),
                    "tracks": tracks,
                    "matchedSnippet": matched_snippet[:220],
                    "tileCount": len(tiles),
                    "userEdited": bool(folio.get("userEdited", False)),
                }
            )
            if len(hits) >= cap:
                break
        return hits

    def list_tacit_laws_v2(
        self,
        query: str = "",
        track: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        from tacit.folio.schema import format_day_labels

        clean_q = (query or "").strip().lower()
        q_terms = [tok for tok in clean_q.split() if tok]
        clean_track = (track or "").strip().upper()
        cap = max(1, min(500, int(limit or 200)))

        out: list[dict[str, Any]] = []
        for folio in self.list_folios_v2(limit=365):
            day = str(folio.get("id") or "")
            labels = format_day_labels(day)
            display_date = str(folio.get("displayDate") or labels["displayDate"])
            for tile in folio.get("tiles") or []:
                if not isinstance(tile, dict):
                    continue
                law_text = str(tile.get("tacitLaw") or "").strip()
                if not law_text:
                    continue
                tile_track = str(tile.get("track") or "ENGINEERING").strip().upper() or "ENGINEERING"
                if clean_track and tile_track != clean_track:
                    continue
                title = str(tile.get("title") or "")
                metric = str(tile.get("metric") or "")
                proof_file = str(tile.get("proofFile") or "")
                if q_terms:
                    hay = f"{law_text} {title} {metric} {proof_file} {tile_track} {day}".lower()
                    if not all(term in hay for term in q_terms):
                        continue
                out.append(
                    {
                        "day": day,
                        "displayDate": display_date,
                        "tileId": str(tile.get("id") or ""),
                        "track": tile_track,
                        "title": title,
                        "metric": metric,
                        "tacitLaw": law_text,
                        "proofFile": proof_file,
                    }
                )
                if len(out) >= cap:
                    return out
        return out

    def clear_crystallizations_v2(self) -> int:
        with self._lock, self._conn() as conn:
            cur = conn.execute("DELETE FROM crystallizations_v2")
            return int(cur.rowcount)

    def delete_folios_in_window(self, start_day: str, end_day: str) -> int:
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM folios_v2 WHERE day >= ? AND day <= ?",
                (start_day, end_day),
            )
            conn.execute(
                "DELETE FROM folios_v2_fts WHERE day >= ? AND day <= ?",
                (start_day, end_day),
            )
            conn.execute(
                "DELETE FROM substrate_bundles WHERE day >= ? AND day <= ?",
                (start_day, end_day),
            )
            conn.execute("DELETE FROM crystallizations_v2")
            return int(cur.rowcount)

    def upsert_crystallization_v2(
        self, cache_key: str, window_label: str, payload: dict[str, Any], compiled_at: str
    ) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO crystallizations_v2 (cache_key, window_label, payload_json, compiled_at)
                VALUES (?, ?, ?, ?)
                """,
                (cache_key, window_label, _dumps(payload), compiled_at),
            )

    def get_crystallization_v2(self, cache_key: str) -> dict[str, Any] | None:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT window_label, payload_json, compiled_at FROM crystallizations_v2 WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if not row:
            return None
        payload = _loads(row["payload_json"], None)
        if isinstance(payload, dict):
            payload.setdefault("windowLabel", row["window_label"])
            payload.setdefault("compiledAt", row["compiled_at"])
            return payload
        return None

    # ── Privacy Time-Range Incinerator ────────────────────────────────────────

    def _resolve_v2_storage_dirs(self) -> tuple[Path, Path]:
        tacit_home = get_tacit_home()
        if self.path.expanduser().resolve().parent == tacit_home:
            return get_bundles_dir(), get_folios_dir()
        db_parent = self.path.expanduser().resolve().parent
        return db_parent / "bundles", db_parent / "folios"

    def _purge_v2_disk_artifacts(self, start_day: str, end_day: str) -> int:
        if not (_DAY_RE.match(start_day) and _DAY_RE.match(end_day)):
            return 0
        bundles_root, folios_root = self._resolve_v2_storage_dirs()
        files_deleted = 0
        if bundles_root.is_dir():
            for entry in list(bundles_root.iterdir()):
                if entry.is_dir() and not entry.is_symlink() and _DAY_RE.match(entry.name):
                    if start_day <= entry.name <= end_day:
                        inner_files = sum(1 for p in entry.rglob("*") if p.is_file())
                        shutil.rmtree(entry, ignore_errors=True)
                        files_deleted += max(1, inner_files)
        if folios_root.is_dir():
            for entry in list(folios_root.iterdir()):
                if entry.is_file() and entry.suffix == ".json" and _DAY_RE.match(entry.stem):
                    if start_day <= entry.stem <= end_day:
                        entry.unlink(missing_ok=True)
                        files_deleted += 1
        return files_deleted

    def incinerate_days_v2(self, start_day: str, end_day: str) -> dict[str, int]:
        """Permanently purge SQLite records, ledger objects/tombstones, and disk bundles/folios in [start_day, end_day]."""
        s_day = start_day.strip()[:10]
        e_day = end_day.strip()[:10]
        purged_days_count = 0
        objects_deleted = 0

        if _DAY_RE.match(s_day) and _DAY_RE.match(e_day):
            from tacit.ledger.chain import LedgerChain
            from tacit.ledger.objects import ObjectStore
            from tacit.ledger.seal import purge_day_objects_and_tombstone

            bundles_root, _folios_root = self._resolve_v2_storage_dirs()
            storage_parent = bundles_root.parent
            purge_res = purge_day_objects_and_tombstone(
                self,
                s_day,
                e_day,
                objects=ObjectStore(storage_parent / "objects"),
                chain=LedgerChain(storage_parent / "ledger"),
            )
            purged_days_count = len(purge_res.get("days") or [])
            objects_deleted = int(purge_res.get("objects_deleted") or 0)

        with self._lock, self._conn() as conn:
            ev_ids = [
                r["event_id"]
                for r in conn.execute(
                    """
                    SELECT event_id FROM trace_events
                    WHERE (day >= ? AND day <= ?)
                       OR (substr(occurred_at, 1, 10) >= ? AND substr(occurred_at, 1, 10) <= ?)
                    """,
                    (s_day, e_day, s_day, e_day),
                ).fetchall()
            ]
            for i in range(0, len(ev_ids), 400):
                chunk = ev_ids[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"DELETE FROM trace_events_fts WHERE event_id IN ({placeholders})", chunk
                )
            ev_del = conn.execute(
                """
                DELETE FROM trace_events
                WHERE (day >= ? AND day <= ?)
                   OR (substr(occurred_at, 1, 10) >= ? AND substr(occurred_at, 1, 10) <= ?)
                """,
                (s_day, e_day, s_day, e_day),
            ).rowcount
            ep_del = conn.execute(
                """
                DELETE FROM intent_episodes
                WHERE (day >= ? AND day <= ?)
                   OR (substr(ended_at, 1, 10) >= ? AND substr(started_at, 1, 10) <= ?)
                """,
                (s_day, e_day, s_day, e_day),
            ).rowcount
            folios_del = conn.execute(
                "DELETE FROM folios_v2 WHERE day >= ? AND day <= ?",
                (s_day, e_day),
            ).rowcount
            conn.execute(
                "DELETE FROM folios_v2_fts WHERE day >= ? AND day <= ?",
                (s_day, e_day),
            )
            bundles_del = conn.execute(
                "DELETE FROM substrate_bundles WHERE day >= ? AND day <= ?",
                (s_day, e_day),
            ).rowcount
            conn.execute("DELETE FROM crystallizations_v2")
            conn.execute(
                "DELETE FROM event_curation WHERE day >= ? AND day <= ?",
                (s_day, e_day),
            )
            conn.execute(
                "DELETE FROM daily_todos WHERE day >= ? AND day <= ?",
                (s_day, e_day),
            )

            # Safely remove knowledge items tied exclusively to purged days.
            k_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_items'"
            ).fetchone()
            if k_table is not None:
                lo_day, hi_day = (s_day, e_day) if s_day <= e_day else (e_day, s_day)
                k_rows = conn.execute(
                    """
                    SELECT item_id, valid_from, origin_ref, stats_json
                    FROM knowledge_items
                    WHERE (valid_from >= ? AND valid_from <= ?)
                       OR origin_ref LIKE 'folio:%'
                    """,
                    (lo_day, hi_day),
                ).fetchall()
                purge_k_ids: list[str] = []
                for kr in k_rows:
                    origin_ref = str(kr["origin_ref"] or "")
                    valid_from = str(kr["valid_from"] or "")[:10]
                    stats = _loads(kr["stats_json"], {})
                    raw_refs = stats.get("origin_refs") if isinstance(stats, dict) else None
                    all_refs = [origin_ref] if origin_ref else []
                    if isinstance(raw_refs, list):
                        all_refs.extend(str(ref) for ref in raw_refs if ref)

                    ref_days: list[str] = []
                    non_day_refs = False
                    for ref in all_refs:
                        if ref.startswith("folio:"):
                            parts = ref.split(":", 2)
                            if len(parts) >= 2 and _DAY_RE.match(parts[1]):
                                ref_days.append(parts[1])
                                continue
                        non_day_refs = True

                    if ref_days:
                        if not non_day_refs and all(lo_day <= d <= hi_day for d in ref_days):
                            purge_k_ids.append(str(kr["item_id"]))
                    elif not origin_ref.startswith("folio:") and (lo_day <= valid_from <= hi_day):
                        purge_k_ids.append(str(kr["item_id"]))

                for i in range(0, len(purge_k_ids), 400):
                    chunk = purge_k_ids[i : i + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"DELETE FROM knowledge_fts WHERE item_id IN ({placeholders})", chunk
                    )
                    conn.execute(
                        f"DELETE FROM knowledge_log WHERE item_id IN ({placeholders})", chunk
                    )
                    conn.execute(
                        f"DELETE FROM knowledge_items WHERE item_id IN ({placeholders})", chunk
                    )

            inj_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='injection_log'"
            ).fetchone()
            if inj_table is not None:
                lo_day, hi_day = (s_day, e_day) if s_day <= e_day else (e_day, s_day)
                conn.execute(
                    "DELETE FROM injection_log WHERE substr(at, 1, 10) >= ? AND substr(at, 1, 10) <= ?",
                    (lo_day, hi_day),
                )

            files_deleted = self._purge_v2_disk_artifacts(s_day, e_day)
            return {
                "events_deleted": int(ev_del),
                "episodes_deleted": int(ep_del),
                "folios_deleted": int(folios_del),
                "bundles_deleted": int(bundles_del),
                "files_deleted": int(files_deleted),
                "purged_days": int(purged_days_count),
                "objects_deleted": int(objects_deleted),
            }

    def incinerate_window(self, start_at: str, end_at: str) -> dict[str, int]:
        """Permanently purge events, FTS rows, episodes, and v2 disk/db artifacts inside [start_at, end_at]."""
        with self._lock, self._conn() as conn:
            ev_ids = [
                r["event_id"]
                for r in conn.execute(
                    "SELECT event_id FROM trace_events WHERE occurred_at >= ? AND occurred_at <= ?",
                    (start_at, end_at),
                ).fetchall()
            ]
            for i in range(0, len(ev_ids), 400):
                chunk = ev_ids[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"DELETE FROM trace_events_fts WHERE event_id IN ({placeholders})", chunk
                )
            ev_del = conn.execute(
                "DELETE FROM trace_events WHERE occurred_at >= ? AND occurred_at <= ?",
                (start_at, end_at),
            ).rowcount
            ep_del = conn.execute(
                "DELETE FROM intent_episodes WHERE ended_at >= ? AND started_at <= ?",
                (start_at, end_at),
            ).rowcount
            start_day = start_at[:10]
            end_day = end_at[:10]
            conn.execute(
                "DELETE FROM folios_v2 WHERE day >= ? AND day <= ?",
                (start_day, end_day),
            )
            conn.execute(
                "DELETE FROM folios_v2_fts WHERE day >= ? AND day <= ?",
                (start_day, end_day),
            )
            conn.execute(
                "DELETE FROM substrate_bundles WHERE day >= ? AND day <= ?",
                (start_day, end_day),
            )
            conn.execute("DELETE FROM crystallizations_v2")
            conn.execute(
                "DELETE FROM event_curation WHERE day >= ? AND day <= ?",
                (start_day, end_day),
            )
            conn.execute(
                "DELETE FROM daily_todos WHERE day >= ? AND day <= ?",
                (start_day, end_day),
            )
            self._purge_v2_disk_artifacts(start_day, end_day)
            return {
                "events_deleted": int(ev_del),
                "episodes_deleted": int(ep_del),
            }

    # ── v2.3 Event Curation & Daily Todos ─────────────────────────────────────

    def get_day_curation(self, day: str) -> dict[str, str]:
        clean_day = day.strip()[:10]
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT event_id, action FROM event_curation
                WHERE day = ? AND action IN ('star', 'exclude', 'rescue')
                """,
                (clean_day,),
            ).fetchall()
        return {str(r["event_id"]): str(r["action"]) for r in rows}

    def set_event_curation(
        self, day: str, event_id: str, action: str, updated_at: str
    ) -> dict[str, str]:
        clean_day = day.strip()[:10]
        clean_event_id = event_id.strip()
        clean_action = (action or "").strip().lower()
        if not clean_event_id:
            raise ValueError("event_id cannot be empty")
        if clean_action != "normal" and clean_action not in _CURATION_ACTIONS:
            raise ValueError(f"Unsupported curation action: {action!r}")

        with self._lock, self._conn() as conn:
            if clean_action == "normal":
                conn.execute(
                    "DELETE FROM event_curation WHERE day = ? AND event_id = ?",
                    (clean_day, clean_event_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO event_curation (day, event_id, action, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(day, event_id) DO UPDATE SET
                        action = excluded.action,
                        updated_at = excluded.updated_at
                    """,
                    (clean_day, clean_event_id, clean_action, updated_at or _now_iso()),
                )
            rows = conn.execute(
                """
                SELECT event_id, action FROM event_curation
                WHERE day = ? AND action IN ('star', 'exclude', 'rescue')
                """,
                (clean_day,),
            ).fetchall()
        return {str(r["event_id"]): str(r["action"]) for r in rows}

    @staticmethod
    def _row_to_todo(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "todo_id": str(row["todo_id"]),
            "day": str(row["day"]),
            "text": str(row["text"]),
            "project": str(row["project"]),
            "done": bool(row["done"]),
            "source": str(row["source"]),
            "position": int(row["position"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def list_todos_for_day(self, day: str, include_carryover: bool = True) -> dict[str, Any]:
        clean_day = day.strip()[:10]
        carryover_baton = ""
        from_day = ""
        now_str = _now_iso()

        try:
            min_day = (datetime.strptime(clean_day, "%Y-%m-%d").date() - timedelta(days=7)).strftime(
                "%Y-%m-%d"
            )
        except ValueError:
            min_day = ""

        with self._lock, self._conn() as conn:
            if include_carryover:
                folio_row = conn.execute(
                    "SELECT day, folio_json FROM folios_v2 WHERE day < ? ORDER BY day DESC LIMIT 1",
                    (clean_day,),
                ).fetchone()
                if folio_row is None:
                    folio_row = conn.execute(
                        "SELECT day, folio_json FROM folios_v2 ORDER BY day DESC LIMIT 1"
                    ).fetchone()
                if folio_row is not None:
                    from_day = str(folio_row["day"])
                    folio_obj = _loads(folio_row["folio_json"], {})
                    if isinstance(folio_obj, dict):
                        carryover_baton = str(folio_obj.get("nextFirstCut") or "").strip()
                        if from_day < clean_day:
                            loops = folio_obj.get("openLoops") or []
                            for idx, raw_loop in enumerate(loops):
                                loop_text = str(raw_loop or "").strip()
                                if not loop_text:
                                    continue
                                todo_id = f"carry-{from_day}-{idx}"
                                conn.execute(
                                    """
                                    INSERT OR IGNORE INTO daily_todos (
                                        todo_id, day, text, project, done, source,
                                        position, created_at, updated_at
                                    ) VALUES (?, ?, ?, '', 0, 'carryover', ?, ?, ?)
                                    """,
                                    (todo_id, clean_day, loop_text, idx, now_str, now_str),
                                )

                rows = conn.execute(
                    """
                    SELECT * FROM daily_todos
                    WHERE day = ?
                       OR (? != '' AND day >= ? AND day < ? AND done = 0)
                    ORDER BY
                        CASE WHEN day = ? THEN 0 ELSE 1 END ASC,
                        day DESC,
                        position ASC,
                        created_at ASC
                    """,
                    (clean_day, min_day, min_day, clean_day, clean_day),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM daily_todos WHERE day = ? ORDER BY position ASC, created_at ASC",
                    (clean_day,),
                ).fetchall()

        return {
            "day": clean_day,
            "baton": carryover_baton,
            "baton_from_day": from_day,
            "todos": [self._row_to_todo(r) for r in rows],
        }

    def add_daily_todo(
        self, day: str, text: str, project: str = "", source: str = "manual"
    ) -> dict[str, Any]:
        clean_day = day.strip()[:10]
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("todo text cannot be empty")
        clean_project = (project or "").strip()[:80]
        clean_source = (source or "manual").strip()[:32]
        todo_id = f"todo-{uuid.uuid4().hex[:12]}"
        now_str = _now_iso()

        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT MAX(position) AS mp FROM daily_todos WHERE day = ?",
                (clean_day,),
            ).fetchone()
            next_pos = int(row["mp"]) + 1 if row and row["mp"] is not None else 0
            conn.execute(
                """
                INSERT INTO daily_todos (
                    todo_id, day, text, project, done, source,
                    position, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (todo_id, clean_day, clean_text, clean_project, clean_source, next_pos, now_str, now_str),
            )
            inserted = conn.execute(
                "SELECT * FROM daily_todos WHERE todo_id = ?", (todo_id,)
            ).fetchone()
        return self._row_to_todo(inserted)

    def toggle_daily_todo(
        self, todo_id: str, done: bool | None = None
    ) -> dict[str, Any] | None:
        clean_id = todo_id.strip()
        now_str = _now_iso()
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM daily_todos WHERE todo_id = ?", (clean_id,)
            ).fetchone()
            if row is None:
                return None
            new_done = (0 if row["done"] else 1) if done is None else (1 if done else 0)
            conn.execute(
                "UPDATE daily_todos SET done = ?, updated_at = ? WHERE todo_id = ?",
                (new_done, now_str, clean_id),
            )
            updated = conn.execute(
                "SELECT * FROM daily_todos WHERE todo_id = ?", (clean_id,)
            ).fetchone()
        return self._row_to_todo(updated) if updated is not None else None

    def delete_daily_todo(self, todo_id: str) -> bool:
        clean_id = todo_id.strip()
        with self._lock, self._conn() as conn:
            cur = conn.execute("DELETE FROM daily_todos WHERE todo_id = ?", (clean_id,))
            return cur.rowcount > 0

    # ── v3.2 Ledger, Injection Log & Shipped Skills Helpers ───────────────────

    def get_bundle_revisions(self, day: str) -> list[dict[str, Any]]:
        """Return bundle revisions for ``day`` ordered newest-first."""
        clean_day = (day or "").strip()[:10]
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT rev_id, day, parent_rev, op, state, counts_json, diff_json, created_at
                FROM bundle_revisions
                WHERE day = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                (clean_day,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "rev_id": str(r["rev_id"]),
                    "day": str(r["day"]),
                    "parent_rev": str(r["parent_rev"]),
                    "op": str(r["op"]),
                    "state": str(r["state"]),
                    "counts": _loads(r["counts_json"], {}),
                    "diff": _loads(r["diff_json"], {}),
                    "created_at": str(r["created_at"]),
                }
            )
        return out

    def get_latest_bundle_revision(self, day: str) -> dict[str, Any] | None:
        """Return the newest bundle revision for ``day``, or ``None`` if absent."""
        revs = self.get_bundle_revisions(day)
        return revs[0] if revs else None

    def get_event_digests(self, rev_id: str) -> list[dict[str, str]]:
        """Return recorded ``event_digests`` entries for a bundle revision ID."""
        clean_rev = (rev_id or "").strip()
        if not clean_rev:
            return []
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT rev_id, event_id, tier, digest
                FROM event_digests
                WHERE rev_id = ?
                ORDER BY tier ASC, event_id ASC
                """,
                (clean_rev,),
            ).fetchall()
        return [
            {
                "rev_id": str(r["rev_id"]),
                "event_id": str(r["event_id"]),
                "tier": str(r["tier"]),
                "digest": str(r["digest"]),
            }
            for r in rows
        ]

    def get_folio_revisions_rows(self, day: str) -> list[dict[str, Any]]:
        """Return ``folio_revisions`` rows for ``day`` ordered newest-first."""
        clean_day = (day or "").strip()[:10]
        with self._lock, self._conn() as conn:
            head_row = conn.execute(
                "SELECT head_rev FROM folios_v2 WHERE day = ?",
                (clean_day,),
            ).fetchone()
            head_rev = str(head_row["head_rev"] or "") if head_row is not None else ""
            rows = conn.execute(
                """
                SELECT rev_id, day, parent_rev, op, author_kind, author_detail,
                       day_root, prompt_digest, evidence_json, created_at
                FROM folio_revisions
                WHERE day = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                (clean_day,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            rev_id = str(r["rev_id"])
            out.append(
                {
                    "rev_id": rev_id,
                    "day": str(r["day"]),
                    "parent_rev": str(r["parent_rev"]),
                    "op": str(r["op"]),
                    "author_kind": str(r["author_kind"]),
                    "author_detail": str(r["author_detail"]),
                    "day_root": str(r["day_root"]),
                    "prompt_digest": str(r["prompt_digest"]),
                    "evidence": _loads(r["evidence_json"], {}),
                    "created_at": str(r["created_at"]),
                    "is_head": rev_id == head_rev,
                }
            )
        return out

    def list_injection_logs(self, day: str = "", limit: int = 200) -> list[dict[str, Any]]:
        """List hook injection audit rows, optionally filtered to a single ``YYYY-MM-DD`` day."""
        clean_day = (day or "").strip()[:10]
        cap = max(1, min(1000, int(limit or 200)))
        with self._lock, self._conn() as conn:
            if clean_day:
                rows = conn.execute(
                    """
                    SELECT id, at, agent, session_id, event, project, item_ids,
                           chars, latency_ms, decision, feedback_json
                    FROM injection_log
                    WHERE substr(at, 1, 10) = ?
                    ORDER BY at DESC, id DESC
                    LIMIT ?
                    """,
                    (clean_day, cap),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, at, agent, session_id, event, project, item_ids,
                           chars, latency_ms, decision, feedback_json
                    FROM injection_log
                    ORDER BY at DESC, id DESC
                    LIMIT ?
                    """,
                    (cap,),
                ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "at": str(r["at"]),
                "agent": str(r["agent"]),
                "session_id": str(r["session_id"]),
                "event": str(r["event"]),
                "project": str(r["project"]),
                "item_ids": _loads(r["item_ids"], []),
                "chars": int(r["chars"]),
                "latency_ms": int(r["latency_ms"]),
                "decision": str(r["decision"]),
                "feedback": _loads(r["feedback_json"], {}),
            }
            for r in rows
        ]

    def list_shipped_skills(self) -> list[dict[str, Any]]:
        """List shipped skill artifacts ordered most-recent first."""
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT slug, proposal_id, paths_json, content_digest, shipped_at
                FROM shipped_skills
                ORDER BY shipped_at DESC, slug ASC
                """
            ).fetchall()
        return [
            {
                "slug": str(r["slug"]),
                "proposal_id": str(r["proposal_id"]),
                "paths": _loads(r["paths_json"], []),
                "content_digest": str(r["content_digest"]),
                "shipped_at": str(r["shipped_at"]),
            }
            for r in rows
        ]
