"""Versioned SQLite schema migrations with pre-migration backup and FTS5 trigram rebuild."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    import rfc8785
except ImportError:  # pragma: no cover - installed as core dependency
    rfc8785 = None  # type: ignore[assignment]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _jcs_digest(obj: Any) -> str:
    if rfc8785 is not None:
        raw = rfc8785.dumps(obj)
    else:
        raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(r[1]) == column for r in rows)


def _fts_uses_trigram(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if not row or not row[0]:
        return False
    return "trigram" in str(row[0]).lower()


def _build_folio_fts_row(day: str, folio: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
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


def backup_sqlite_before_migration(db_path: Path, old_version: int) -> Path | None:
    """Create a timestamped SQLite backup before running schema migrations, retaining the latest 3."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bak_path = db_path.with_name(f"{db_path.name}.bak-v{old_version}-{ts}")
    try:
        src = sqlite3.connect(str(db_path), timeout=30.0)
        dst = sqlite3.connect(str(bak_path), timeout=30.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
    except Exception:
        return None

    backups = sorted(
        db_path.parent.glob(f"{db_path.name}.bak-v*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in backups[3:]:
        stale.unlink(missing_ok=True)
    return bak_path


def _m001_baseline(_conn: sqlite3.Connection) -> None:
    """Baseline v2.4 schema (applied via SCHEMA_SQL prior to migrations)."""


def _m002_ledger(conn: sqlite3.Connection) -> None:
    """Create ledger revision tables, rebuild FTS5 virtual tables with trigram, and backfill revisions."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bundle_revisions (
            rev_id      TEXT PRIMARY KEY,
            day         TEXT NOT NULL,
            parent_rev  TEXT NOT NULL DEFAULT '',
            op          TEXT NOT NULL,
            state       TEXT NOT NULL,
            counts_json TEXT NOT NULL DEFAULT '{}',
            diff_json   TEXT NOT NULL DEFAULT '{}',
            created_at  TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_bundle_rev_day ON bundle_revisions(day, created_at DESC)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS event_digests (
            rev_id   TEXT NOT NULL,
            event_id TEXT NOT NULL,
            tier     TEXT NOT NULL,
            digest   TEXT NOT NULL,
            PRIMARY KEY (rev_id, event_id)
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS folio_revisions (
            rev_id        TEXT PRIMARY KEY,
            day           TEXT NOT NULL,
            parent_rev    TEXT NOT NULL DEFAULT '',
            op            TEXT NOT NULL,
            author_kind   TEXT NOT NULL,
            author_detail TEXT NOT NULL DEFAULT '',
            day_root      TEXT NOT NULL DEFAULT '',
            prompt_digest TEXT NOT NULL DEFAULT '',
            evidence_json TEXT NOT NULL DEFAULT '{}',
            created_at    TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_folio_rev_day ON folio_revisions(day, created_at DESC)"
    )

    if not _column_exists(conn, "folios_v2", "head_rev"):
        conn.execute("ALTER TABLE folios_v2 ADD COLUMN head_rev TEXT NOT NULL DEFAULT ''")

    # Rebuild trace_events_fts with trigram tokenizer for CJK substring search.
    if not _fts_uses_trigram(conn, "trace_events_fts"):
        conn.execute("DROP TABLE IF EXISTS trace_events_fts")
        conn.execute(
            """
            CREATE VIRTUAL TABLE trace_events_fts USING fts5(
                event_id UNINDEXED,
                title,
                project,
                excerpt,
                source_ref,
                tokenize='trigram'
            )
            """
        )
        ev_rows = conn.execute(
            "SELECT event_id, title, project, excerpt, source_ref FROM trace_events"
        ).fetchall()
        if ev_rows:
            conn.executemany(
                "INSERT INTO trace_events_fts (event_id, title, project, excerpt, source_ref) VALUES (?, ?, ?, ?, ?)",
                [(r[0], r[1], r[2], r[3], r[4]) for r in ev_rows],
            )

    # Rebuild folios_v2_fts with trigram tokenizer.
    if not _fts_uses_trigram(conn, "folios_v2_fts"):
        conn.execute("DROP TABLE IF EXISTS folios_v2_fts")
        conn.execute(
            """
            CREATE VIRTUAL TABLE folios_v2_fts USING fts5(
                day UNINDEXED,
                headline,
                day_thesis,
                day_overview,
                tiles_text,
                tracks_text,
                tokenize='trigram'
            )
            """
        )
        folio_rows = conn.execute("SELECT day, folio_json FROM folios_v2").fetchall()
        for r in folio_rows:
            try:
                folio_obj = json.loads(r[1]) if r[1] else {}
            except Exception:
                folio_obj = {}
            if isinstance(folio_obj, dict):
                conn.execute(
                    """
                    INSERT INTO folios_v2_fts (day, headline, day_thesis, day_overview, tiles_text, tracks_text)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    _build_folio_fts_row(str(r[0]), folio_obj),
                )

    # Idempotently backfill initial bundle_revisions for pre-existing substrate_bundles.
    now_iso = _utc_now_iso()
    today_date = datetime.now(timezone.utc).date()
    bundle_rows = conn.execute(
        "SELECT day, bundle_sha256, manifest_json, updated_at FROM substrate_bundles"
    ).fetchall()
    for r in bundle_rows:
        day = str(r[0])
        sha = str(r[1] or "")
        try:
            manifest = json.loads(r[2]) if r[2] else {}
        except Exception:
            manifest = {}
        rev_id = str(manifest.get("day_root") or "") or _jcs_digest(
            {"schema": "tacit.day/legacy", "day": day, "bundle_sha256": sha}
        )
        try:
            age_days = (today_date - datetime.strptime(day, "%Y-%m-%d").date()).days
        except ValueError:
            age_days = 0
        state = "sealed" if age_days >= 2 else "settling"
        counts = {
            "A": int(manifest.get("tier_a_count") or 0),
            "B": int(manifest.get("tier_b_count") or 0),
            "C": int(manifest.get("tier_c_count") or 0),
            "filtered": int(manifest.get("filtered_count") or 0),
        }
        conn.execute(
            """
            INSERT OR IGNORE INTO bundle_revisions (
                rev_id, day, parent_rev, op, state, counts_json, diff_json, created_at
            ) VALUES (?, ?, '', 'build', ?, ?, '{}', ?)
            """,
            (rev_id, day, state, json.dumps(counts, ensure_ascii=False), str(r[3] or now_iso)),
        )

    # Idempotently backfill initial folio_revisions and head_rev for pre-existing folios_v2.
    folio_rows = conn.execute(
        "SELECT day, bundle_sha256, model, provider, folio_json, compiled_at, head_rev FROM folios_v2"
    ).fetchall()
    for r in folio_rows:
        day = str(r[0])
        existing_head = str(r[6] or "")
        if existing_head:
            continue
        try:
            folio_obj = json.loads(r[4]) if r[4] else {}
        except Exception:
            folio_obj = {}
        if not isinstance(folio_obj, dict):
            continue
        rev_id = _jcs_digest({"schema": "tacit.folio/legacy", "day": day, "folio": folio_obj})
        user_edited = bool(folio_obj.get("userEdited"))
        op = "manual_edit" if user_edited else "compile"
        author_kind = "user" if user_edited else "model"
        author_detail = "legacy-ui" if user_edited else str(r[2] or "legacy")
        day_root = str(r[1] or "")
        conn.execute(
            """
            INSERT OR IGNORE INTO folio_revisions (
                rev_id, day, parent_rev, op, author_kind, author_detail,
                day_root, prompt_digest, evidence_json, created_at
            ) VALUES (?, ?, '', ?, ?, ?, ?, '', ?, ?)
            """,
            (
                rev_id,
                day,
                op,
                author_kind,
                author_detail,
                day_root,
                json.dumps({"legacy": True, "tiles": {}}, ensure_ascii=False),
                str(r[5] or now_iso),
            ),
        )
        conn.execute("UPDATE folios_v2 SET head_rev = ? WHERE day = ?", (rev_id, day))


def _m003_knowledge(conn: sqlite3.Connection) -> None:
    """Create first-class knowledge_items table, trigram FTS5 index, and audit log."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_items (
            item_id       TEXT PRIMARY KEY,
            kind          TEXT NOT NULL CHECK (kind IN ('dead_end','invariant','decision','open_loop')),
            project       TEXT NOT NULL DEFAULT '',
            title         TEXT NOT NULL,
            body          TEXT NOT NULL DEFAULT '',
            trigger_terms TEXT NOT NULL DEFAULT '',
            status        TEXT NOT NULL DEFAULT 'candidate'
                          CHECK (status IN ('candidate','active','superseded','falsified','resolved','archived')),
            confidence    REAL NOT NULL DEFAULT 0.5,
            valid_from    TEXT NOT NULL,
            valid_to      TEXT NOT NULL DEFAULT '',
            recorded_at   TEXT NOT NULL,
            superseded_by TEXT NOT NULL DEFAULT '',
            origin        TEXT NOT NULL,
            origin_ref    TEXT NOT NULL DEFAULT '',
            evidence_json TEXT NOT NULL DEFAULT '[]',
            day_root      TEXT NOT NULL DEFAULT '',
            stats_json    TEXT NOT NULL DEFAULT '{}',
            updated_at    TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_k_project_status ON knowledge_items(project, status, kind)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_k_status_updated ON knowledge_items(status, updated_at DESC)"
    )

    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
            item_id UNINDEXED,
            title,
            body,
            trigger_terms,
            project,
            tokenize='trigram'
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id     TEXT NOT NULL,
            op          TEXT NOT NULL,
            actor       TEXT NOT NULL,
            detail_json TEXT NOT NULL DEFAULT '{}',
            at          TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_klog_item_at ON knowledge_log(item_id, at DESC)"
    )


def _m004_hooks_metrics(conn: sqlite3.Connection) -> None:
    """Create hooks injection log, shipped_skills tracker, metrics_daily, and taste_rules counters."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS injection_log (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            at         TEXT NOT NULL,
            agent      TEXT NOT NULL,
            session_id TEXT NOT NULL,
            event      TEXT NOT NULL,
            project    TEXT NOT NULL DEFAULT '',
            item_ids   TEXT NOT NULL DEFAULT '[]',
            chars      INTEGER NOT NULL DEFAULT 0,
            latency_ms INTEGER NOT NULL DEFAULT 0,
            decision   TEXT NOT NULL DEFAULT '',
            feedback_json TEXT NOT NULL DEFAULT '{}'
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_injection_session ON injection_log(session_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_injection_at ON injection_log(at DESC)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS shipped_skills (
            slug           TEXT PRIMARY KEY,
            proposal_id    TEXT NOT NULL DEFAULT '',
            paths_json     TEXT NOT NULL DEFAULT '[]',
            content_digest TEXT NOT NULL DEFAULT '',
            shipped_at     TEXT NOT NULL
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS metrics_daily (
            day          TEXT PRIMARY KEY,
            metrics_json TEXT NOT NULL DEFAULT '{}',
            computed_at  TEXT NOT NULL
        )
        """
    )

    if not _column_exists(conn, "taste_rules", "accept_count"):
        conn.execute("ALTER TABLE taste_rules ADD COLUMN accept_count INTEGER NOT NULL DEFAULT 1")
    if not _column_exists(conn, "taste_rules", "dismiss_count"):
        conn.execute("ALTER TABLE taste_rules ADD COLUMN dismiss_count INTEGER NOT NULL DEFAULT 1")
    if not _column_exists(conn, "taste_rules", "updated_at"):
        conn.execute("ALTER TABLE taste_rules ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "baseline v2.4", _m001_baseline),
    (2, "ledger tables and trigram fts", _m002_ledger),
    (3, "knowledge tables", _m003_knowledge),
    (4, "hooks and metrics", _m004_hooks_metrics),
]

LATEST_SCHEMA_VERSION = MIGRATIONS[-1][0]


def get_schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def run_migrations(db_path: Path, conn: sqlite3.Connection) -> int:
    """Apply all pending migrations inside individual transactions, backing up existing DBs first."""
    current = get_schema_version(conn)
    pending = [m for m in MIGRATIONS if m[0] > current]
    if not pending:
        return current

    # Only back up if migrating an already-populated database file.
    if current > 0 or (
        conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('trace_events','folios_v2','substrate_bundles')"
        ).fetchone()[0]
        > 0
        and (
            conn.execute("SELECT COUNT(*) FROM trace_events").fetchone()[0] > 0
            or conn.execute("SELECT COUNT(*) FROM folios_v2").fetchone()[0] > 0
            or conn.execute("SELECT COUNT(*) FROM substrate_bundles").fetchone()[0] > 0
        )
    ):
        backup_sqlite_before_migration(db_path, current)

    for version, _name, fn in pending:
        conn.execute("BEGIN")
        try:
            fn(conn)
            conn.execute(f"PRAGMA user_version = {int(version)}")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        current = version
    return current
