"""First-class SQLite knowledge store with trigram FTS5 search, audit log, and lifecycle management."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from tacit.core.db import TacitDB
from tacit.knowledge.project_key import normalize_project_key

VALID_KINDS = frozenset({"dead_end", "invariant", "decision", "open_loop"})
VALID_STATUSES = frozenset(
    {"candidate", "active", "superseded", "falsified", "resolved", "archived"}
)
INACTIVE_STATUSES: tuple[str, ...] = ("superseded", "falsified", "resolved", "archived")
VALID_VERDICTS = frozenset({"helpful", "not_applicable", "outdated", "wrong"})

_EDITABLE_FIELDS = frozenset(
    {
        "title",
        "body",
        "project",
        "trigger_terms",
        "status",
        "confidence",
        "valid_to",
        "superseded_by",
    }
)
_FTS_FIELDS = frozenset({"title", "body", "trigger_terms", "project"})
_TIMELINE_STATUSES: tuple[str, ...] = ("superseded", "falsified", "resolved")
_TIMELINE_OPS: tuple[str, ...] = ("supersede", "falsify", "resolve", "status_change")

_BATCH_ACTION_MAP: dict[str, tuple[str, str]] = {
    "confirm": ("active", "confirm"),
    "promote": ("active", "promote"),
    "reject": ("archived", "reject"),
    "archive": ("archived", "archive"),
    "falsify": ("falsified", "falsify"),
    "resolve": ("resolved", "resolve"),
}

_DATE_ISO_RE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
_NON_TITLE_CHAR_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff\s]+")
_STANDALONE_NUM_RE = re.compile(r"(?<![a-z0-9_])\d+(?![a-z0-9_])")
_WS_RE = re.compile(r"\s+")

_CLI_TOOLS = (
    "git",
    "pytest",
    "uv",
    "npm",
    "pnpm",
    "yarn",
    "pip",
    "pip3",
    "docker",
    "kubectl",
    "cargo",
    "go",
    "python",
    "python3",
    "node",
    "sqlite3",
    "psql",
    "pgbouncer",
    "curl",
    "ssh",
    "rsync",
    "rg",
    "grep",
    "awk",
    "sed",
    "jq",
    "make",
    "ruff",
    "mypy",
    "tsc",
    "tacit",
    "claude",
    "codex",
    "lark-cli",
)
_CLI_TOOL_RE = re.compile(
    r"(?:^|[\n`$]\s*|;\s*|\|\|\s*|&&\s*)("
    + "|".join(re.escape(tool) for tool in _CLI_TOOLS)
    + r")(?:\s+([a-z][a-z0-9_-]{1,20}))?(?=\s|$|[`'\";|&])",
    re.IGNORECASE,
)
_ERROR_CODE_RE = re.compile(
    r"\b(?:SQLITE_[A-Z0-9_]+|ERR_[A-Z0-9_]+|E[A-Z]{3,}[0-9]*|SIG[A-Z0-9]+|"
    r"HTTP\s?[45]\d{2}|OOM|EOF|[A-Z][a-zA-Z0-9]*(?:Error|Exception|Warning|Timeout|Failure)|"
    r"[A-Z][A-Z0-9_]*_ERROR)\b"
)
_FILENAME_RE = re.compile(
    r"(?<![a-zA-Z0-9_])[a-zA-Z_][a-zA-Z0-9_.-]*\."
    r"(?:py|ts|tsx|js|jsx|json|yaml|yml|toml|sql|sh|md|go|rs|java|cfg|ini|conf|db|wal|lock|env|log|csv)\b"
)
_EN_IDENT_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9_.-]{2,39}\b")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_CJK_PARTICLE_SPLIT_RE = re.compile(
    r"[的了在是和与或把被将从到为以及等中后前时不也会能可对给但而并且如若因由所这那个次条项请先再还也都只就很太已未无有]+"
)

_EN_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "not",
        "are",
        "was",
        "were",
        "been",
        "have",
        "has",
        "had",
        "but",
        "into",
        "onto",
        "when",
        "where",
        "what",
        "which",
        "while",
        "will",
        "would",
        "should",
        "could",
        "can",
        "may",
        "might",
        "use",
        "used",
        "using",
        "does",
        "did",
        "done",
        "also",
        "then",
        "than",
        "only",
        "just",
        "more",
        "less",
        "very",
        "some",
        "any",
        "all",
        "each",
        "every",
        "about",
        "after",
        "before",
        "between",
        "under",
        "over",
        "above",
        "below",
        "because",
        "without",
        "within",
        "through",
        "during",
        "still",
        "never",
        "always",
        "must",
        "need",
        "make",
        "made",
        "true",
        "false",
        "none",
        "null",
        "cmd",
    }
)
_CJK_STOPWORDS = frozenset(
    {
        "没有",
        "不要",
        "不能",
        "需要",
        "应该",
        "必须",
        "可以",
        "如果",
        "因为",
        "所以",
        "但是",
        "然后",
        "通过",
        "使用",
        "进行",
        "问题",
        "导致",
        "原因",
        "这个",
        "那个",
        "什么",
        "怎么",
        "如何",
        "是否",
        "已经",
        "出现",
        "发生",
        "情况",
    }
)
_DEFAULT_STATS_COUNTS: dict[str, int] = {
    "injected": 0,
    "referenced": 0,
    "helpful": 0,
    "not_applicable": 0,
    "outdated": 0,
    "wrong": 0,
}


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


def _dedup_list(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = str(raw or "").strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _load_stats(raw: str | None) -> dict[str, Any]:
    parsed = _loads(raw, {})
    stats: dict[str, Any] = dict(_DEFAULT_STATS_COUNTS)
    if isinstance(parsed, dict):
        stats.update(parsed)
    for key in _DEFAULT_STATS_COUNTS:
        try:
            stats[key] = int(stats.get(key, 0) or 0)
        except (TypeError, ValueError):
            stats[key] = 0
    return stats


def _parse_iso_dt(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        try:
            return datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def _merge_trigger_terms(existing: str, incoming: str) -> str:
    tokens: list[str] = []
    seen: set[str] = set()
    for blob in (existing, incoming):
        for tok in (blob or "").split():
            key = tok.lower()
            if tok and key not in seen:
                seen.add(key)
                tokens.append(tok)
    return " ".join(tokens[:60])


def normalize_title(title: str) -> str:
    """Normalize a knowledge title for deterministic deduplication."""
    low = (title or "").lower()
    no_dates = _DATE_ISO_RE.sub(" ", low)
    cleaned = _NON_TITLE_CHAR_RE.sub(" ", no_dates)
    no_nums = _STANDALONE_NUM_RE.sub(" ", cleaned)
    return _WS_RE.sub(" ", no_nums).strip()


def make_knowledge_id(kind: str, project: str, title: str) -> str:
    """Compute a deterministic knowledge item ID from kind, normalized project, and normalized title."""
    norm_kind = (kind or "").strip().lower()
    norm_project = normalize_project_key(project)
    norm_title = normalize_title(title)
    digest = hashlib.sha256(f"{norm_kind}|{norm_project}|{norm_title}".encode("utf-8")).hexdigest()
    return "K" + digest[:10]


def extract_trigger_terms(title: str, body: str = "", failure_signal: str = "") -> str:
    """Extract space-separated trigger terms (CLI commands, errors, files, identifiers, CJK terms)."""
    text = "\n".join(part for part in (title, failure_signal, body) if part)
    if not text.strip():
        return ""

    terms: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> None:
        cleaned = token.strip().strip(".,;:!?`'\"()[]{}")
        if not cleaned:
            return
        key = cleaned.lower()
        if key in seen or key in _EN_STOPWORDS or cleaned in _CJK_STOPWORDS:
            return
        seen.add(key)
        terms.append(cleaned)

    for match in _CLI_TOOL_RE.finditer(text):
        tool = match.group(1).lower()
        _add(f"cmd:{tool}")

    for match in _ERROR_CODE_RE.finditer(text):
        err_tok = _WS_RE.sub("", match.group(0))
        _add(err_tok)

    for match in _FILENAME_RE.finditer(text):
        _add(match.group(0))

    for match in _EN_IDENT_RE.finditer(text):
        ident = match.group(0).strip(".")
        if len(ident) < 3 or ident.isdigit():
            continue
        _add(ident)

    for run_match in _CJK_RUN_RE.finditer(text):
        for chunk in _CJK_PARTICLE_SPLIT_RE.split(run_match.group(0)):
            piece = chunk.strip()
            if 2 <= len(piece) <= 8:
                _add(piece)
            elif len(piece) > 8:
                _add(piece[:4])
                _add(piece[-4:])

    return " ".join(terms[:40])


def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    ev_raw = _loads(row["evidence_json"], [])
    evidence_ids = _dedup_list(ev_raw) if isinstance(ev_raw, list) else []
    stats = _load_stats(row["stats_json"])
    return {
        "item_id": str(row["item_id"]),
        "kind": str(row["kind"]),
        "project": str(row["project"]),
        "title": str(row["title"]),
        "body": str(row["body"]),
        "trigger_terms": str(row["trigger_terms"]),
        "status": str(row["status"]),
        "confidence": float(row["confidence"]),
        "valid_from": str(row["valid_from"]),
        "valid_to": str(row["valid_to"]),
        "recorded_at": str(row["recorded_at"]),
        "superseded_by": str(row["superseded_by"]),
        "origin": str(row["origin"]),
        "origin_ref": str(row["origin_ref"]),
        "evidence_ids": evidence_ids,
        "day_root": str(row["day_root"]),
        "stats": stats,
        "updated_at": str(row["updated_at"]),
    }


def _row_to_log(row: sqlite3.Row) -> dict[str, Any]:
    detail = _loads(row["detail_json"], {})
    return {
        "id": int(row["id"]),
        "item_id": str(row["item_id"]),
        "op": str(row["op"]),
        "actor": str(row["actor"]),
        "detail": detail if isinstance(detail, dict) else {},
        "at": str(row["at"]),
    }


class KnowledgeStore:
    """Thread-safe CRUD, FTS5 search, feedback, and belief-history manager for knowledge_items."""

    def __init__(self, db: TacitDB) -> None:
        self._db = db

    @staticmethod
    def _upsert_fts(
        conn: sqlite3.Connection,
        item_id: str,
        title: str,
        body: str,
        trigger_terms: str,
        project: str,
    ) -> None:
        conn.execute("DELETE FROM knowledge_fts WHERE item_id = ?", (item_id,))
        conn.execute(
            """
            INSERT INTO knowledge_fts (item_id, title, body, trigger_terms, project)
            VALUES (?, ?, ?, ?, ?)
            """,
            (item_id, title, body, trigger_terms, project),
        )

    @staticmethod
    def _write_log(
        conn: sqlite3.Connection,
        item_id: str,
        op: str,
        actor: str,
        detail: dict[str, Any] | None = None,
        at: str | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO knowledge_log (item_id, op, actor, detail_json, at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (item_id, op, actor or "system", _dumps(detail or {}), at or _now_iso()),
        )

    def create_or_merge_item(
        self,
        *,
        kind: str,
        title: str,
        body: str = "",
        project: str = "",
        trigger_terms: str = "",
        status: str | None = None,
        confidence: float = 0.5,
        valid_from: str = "",
        origin: str = "user",
        origin_ref: str = "",
        evidence_ids: list[str] | None = None,
        day_root: str = "",
        actor: str = "system",
        auto_promote: bool = True,
    ) -> tuple[dict[str, Any], str]:
        """Create a new knowledge item or deterministically merge into an existing item with the same ID."""
        clean_kind = (kind or "").strip().lower()
        if clean_kind not in VALID_KINDS:
            raise ValueError(f"Unsupported knowledge kind: {kind!r}")
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Knowledge title must not be empty")

        norm_project = normalize_project_key(project)
        item_id = make_knowledge_id(clean_kind, norm_project, clean_title)
        clean_body = (body or "").strip()
        clean_triggers = (trigger_terms or "").strip() or extract_trigger_terms(
            clean_title, clean_body
        )
        clean_origin = (origin or "user").strip()
        clean_origin_ref = (origin_ref or "").strip()
        clean_evidence = _dedup_list(list(evidence_ids or []))
        clean_day_root = (day_root or "").strip()
        now = _now_iso()
        clean_valid_from = (valid_from or "").strip()[:10] or now[:10]
        clamped_conf = max(0.0, min(1.0, float(confidence)))

        resolved_status = "candidate" if status is None else str(status).strip().lower()
        if resolved_status not in VALID_STATUSES:
            raise ValueError(f"Unsupported knowledge status: {resolved_status!r}")

        with self._db._lock, self._db._conn() as conn:
            existing = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?",
                (item_id,),
            ).fetchone()

            if existing is None:
                stats = dict(_DEFAULT_STATS_COUNTS)
                if clean_origin_ref:
                    stats["origin_refs"] = [clean_origin_ref]
                stats["evidence_dates"] = [clean_valid_from] if clean_valid_from else []
                conn.execute(
                    """
                    INSERT INTO knowledge_items (
                        item_id, kind, project, title, body, trigger_terms, status,
                        confidence, valid_from, valid_to, recorded_at, superseded_by,
                        origin, origin_ref, evidence_json, day_root, stats_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, '', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item_id,
                        clean_kind,
                        norm_project,
                        clean_title,
                        clean_body,
                        clean_triggers,
                        resolved_status,
                        clamped_conf,
                        clean_valid_from,
                        now,
                        clean_origin,
                        clean_origin_ref,
                        _dumps(clean_evidence),
                        clean_day_root,
                        _dumps(stats),
                        now,
                    ),
                )
                self._upsert_fts(conn, item_id, clean_title, clean_body, clean_triggers, norm_project)
                self._write_log(
                    conn,
                    item_id,
                    "create",
                    actor,
                    {
                        "status": resolved_status,
                        "origin": clean_origin,
                        "origin_ref": clean_origin_ref,
                        "confidence": clamped_conf,
                        "evidence_count": len(clean_evidence),
                    },
                    at=now,
                )
                row = conn.execute(
                    "SELECT * FROM knowledge_items WHERE item_id = ?", (item_id,)
                ).fetchone()
                return _row_to_item(row), "created"

            # Merge into existing item.
            old_ev_raw = _loads(existing["evidence_json"], [])
            old_ev = _dedup_list(old_ev_raw) if isinstance(old_ev_raw, list) else []
            merged_ev = _dedup_list([*old_ev, *clean_evidence])

            old_body = str(existing["body"] or "")
            if not old_body:
                merged_body = clean_body
            elif clean_body and clean_body not in old_body:
                merged_body = f"{old_body}\n\n{clean_body}"
            else:
                merged_body = old_body

            merged_triggers = _merge_trigger_terms(str(existing["trigger_terms"] or ""), clean_triggers)
            old_conf = float(existing["confidence"])
            merged_conf = min(0.95, round(old_conf + 0.1, 4))

            old_valid_from = str(existing["valid_from"] or "")
            merged_valid_from = (
                min(old_valid_from, clean_valid_from)
                if old_valid_from and clean_valid_from
                else (old_valid_from or clean_valid_from)
            )
            merged_day_root = str(existing["day_root"] or "") or clean_day_root

            old_stats = _load_stats(existing["stats_json"])
            prior_refs = old_stats.get("origin_refs")
            ref_list = prior_refs if isinstance(prior_refs, list) else []
            seen_refs = _dedup_list([str(existing["origin_ref"] or ""), *ref_list, clean_origin_ref])
            prior_dates = old_stats.get("evidence_dates")
            date_list = prior_dates if isinstance(prior_dates, list) else []
            seen_dates = _dedup_list(
                [old_valid_from[:10], *date_list, clean_valid_from[:10]]
            )
            old_stats["origin_refs"] = seen_refs
            old_stats["evidence_dates"] = seen_dates

            old_status = str(existing["status"])
            merged_status = old_status
            promoted = False
            if (
                old_status == "candidate"
                and clean_origin != "agent"
                and auto_promote
                and (len(seen_dates) >= 2 or len(seen_refs) >= 2)
            ):
                merged_status = "active"
                promoted = True

            conn.execute(
                """
                UPDATE knowledge_items
                SET body = ?,
                    trigger_terms = ?,
                    status = ?,
                    confidence = ?,
                    valid_from = ?,
                    evidence_json = ?,
                    day_root = ?,
                    stats_json = ?,
                    updated_at = ?
                WHERE item_id = ?
                """,
                (
                    merged_body,
                    merged_triggers,
                    merged_status,
                    merged_conf,
                    merged_valid_from,
                    _dumps(merged_ev),
                    merged_day_root,
                    _dumps(old_stats),
                    now,
                    item_id,
                ),
            )
            self._upsert_fts(
                conn,
                item_id,
                str(existing["title"]),
                merged_body,
                merged_triggers,
                str(existing["project"]),
            )
            self._write_log(
                conn,
                item_id,
                "merge",
                actor,
                {
                    "origin": clean_origin,
                    "origin_ref": clean_origin_ref,
                    "added_evidence": [eid for eid in clean_evidence if eid not in old_ev],
                    "confidence_from": old_conf,
                    "confidence_to": merged_conf,
                    "promoted": promoted,
                    "distinct_dates": len(seen_dates),
                    "distinct_refs": len(seen_refs),
                },
                at=now,
            )
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (item_id,)
            ).fetchone()
            return _row_to_item(row), "merged"

    def get_item(self, item_id: str, include_details: bool = False) -> dict[str, Any] | None:
        """Fetch a knowledge item by ID, optionally attaching logs, evidence events, and supersession links."""
        clean_id = (item_id or "").strip()
        if not clean_id:
            return None
        with self._db._lock, self._db._conn() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            if row is None:
                return None
            item = _row_to_item(row)
            if not include_details:
                return item

            log_rows = conn.execute(
                "SELECT * FROM knowledge_log WHERE item_id = ? ORDER BY at DESC, id DESC",
                (clean_id,),
            ).fetchall()
            item["logs"] = [_row_to_log(r) for r in log_rows]

            superseded_rows = conn.execute(
                "SELECT * FROM knowledge_items WHERE superseded_by = ? ORDER BY updated_at DESC",
                (clean_id,),
            ).fetchall()
            item["superseded_items"] = [_row_to_item(r) for r in superseded_rows]

            sup_by_id = item["superseded_by"]
            if sup_by_id:
                sup_by_row = conn.execute(
                    "SELECT * FROM knowledge_items WHERE item_id = ?", (sup_by_id,)
                ).fetchone()
                item["superseded_by_item"] = _row_to_item(sup_by_row) if sup_by_row else None
            else:
                item["superseded_by_item"] = None

        evidence_events = self._db.get_events_by_ids(item["evidence_ids"])
        item["evidence_events"] = [ev.model_dump() for ev in evidence_events]
        return item

    def list_items(
        self,
        *,
        status: str = "",
        kind: str = "",
        project: str = "",
        q: str = "",
        cursor: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        """List, filter, search (trigram FTS5 with short-token LIKE fallback), and paginate knowledge items."""
        clean_status = (status or "").strip().lower()
        clean_kind = (kind or "").strip().lower()
        raw_project = (project or "").strip()
        clean_q = (q or "").strip()
        cap = max(1, min(200, int(limit or 50)))
        try:
            offset = max(0, int(cursor)) if (cursor or "").strip() else 0
        except ValueError:
            offset = 0

        clauses: list[str] = []
        params: list[Any] = []

        if clean_status and clean_status != "all":
            if clean_status == "inactive":
                placeholders = ",".join("?" for _ in INACTIVE_STATUSES)
                clauses.append(f"k.status IN ({placeholders})")
                params.extend(INACTIVE_STATUSES)
            elif clean_status in VALID_STATUSES:
                clauses.append("k.status = ?")
                params.append(clean_status)
            else:
                clauses.append("1 = 0")

        if clean_kind and clean_kind != "all":
            clauses.append("k.kind = ?")
            params.append(clean_kind)

        if raw_project and raw_project.lower() != "all":
            if raw_project.lower() == "__global__":
                clauses.append("k.project = ''")
            else:
                norm_proj = normalize_project_key(raw_project)
                clauses.append("k.project = ?")
                params.append(norm_proj if norm_proj else raw_project.lower())

        bm25_scores: dict[str, float] = {}
        with self._db._lock, self._db._conn() as conn:
            count_rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM knowledge_items GROUP BY status"
            ).fetchall()
            counts = {"candidate": 0, "active": 0, "inactive": 0}
            for cr in count_rows:
                st = str(cr["status"])
                cnt = int(cr["c"])
                if st == "candidate":
                    counts["candidate"] += cnt
                elif st == "active":
                    counts["active"] += cnt
                elif st in INACTIVE_STATUSES:
                    counts["inactive"] += cnt

            rows: list[sqlite3.Row] = []
            if clean_q:
                tokens = [tok for tok in clean_q.replace('"', " ").split() if tok]
                used_fts = False
                if tokens and all(len(tok) >= 3 for tok in tokens):
                    fts_query = " ".join(f'"{tok}"' for tok in tokens)
                    where_sql = f"AND {' AND '.join(clauses)}" if clauses else ""
                    try:
                        fts_rows = conn.execute(
                            f"""
                            SELECT k.*, bm25(knowledge_fts) AS rank
                            FROM knowledge_fts f
                            JOIN knowledge_items k ON k.item_id = f.item_id
                            WHERE knowledge_fts MATCH ? {where_sql}
                            """,
                            [fts_query, *params],
                        ).fetchall()
                        rows = list(fts_rows)
                        for r in fts_rows:
                            bm25_scores[str(r["item_id"])] = float(r["rank"] or 0.0)
                        used_fts = True
                    except sqlite3.OperationalError:
                        used_fts = False
                        rows = []

                if not used_fts:
                    like_clauses = list(clauses)
                    like_params = list(params)
                    for tok in tokens:
                        pat = f"%{tok}%"
                        like_clauses.append(
                            "(k.title LIKE ? OR k.body LIKE ? OR k.trigger_terms LIKE ? OR k.project LIKE ?)"
                        )
                        like_params.extend([pat, pat, pat, pat])
                    where_sql = f"WHERE {' AND '.join(like_clauses)}" if like_clauses else ""
                    rows = list(
                        conn.execute(
                            f"SELECT k.* FROM knowledge_items k {where_sql}",
                            like_params,
                        ).fetchall()
                    )
            else:
                where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                rows = list(
                    conn.execute(
                        f"SELECT k.* FROM knowledge_items k {where_sql}",
                        params,
                    ).fetchall()
                )

        items = [_row_to_item(r) for r in rows]
        now_dt = datetime.now(timezone.utc)

        def _active_score(item: dict[str, Any]) -> tuple[float, str, str, str]:
            stats = item.get("stats") or {}
            referenced = int(stats.get("referenced", 0) or 0)
            helpful = int(stats.get("helpful", 0) or 0)
            wrong = int(stats.get("wrong", 0) or 0)
            dt = _parse_iso_dt(str(item.get("updated_at") or item.get("recorded_at") or ""))
            age_days = max(0.0, (now_dt - dt).total_seconds() / 86400.0) if dt else 365.0
            recency_bonus = 1.0 / (1.0 + age_days / 30.0)
            score = referenced * 2.0 + helpful * 1.5 - wrong * 2.0 + recency_bonus
            return (
                score,
                str(item.get("updated_at") or ""),
                str(item.get("recorded_at") or ""),
                str(item.get("item_id") or ""),
            )

        if clean_q and bm25_scores:
            items.sort(
                key=lambda it: (
                    bm25_scores.get(it["item_id"], 0.0),
                    -_active_score(it)[0],
                    it["item_id"],
                )
            )
        elif clean_status == "candidate":
            items.sort(
                key=lambda it: (it["recorded_at"], it["updated_at"], it["item_id"]),
                reverse=True,
            )
        elif clean_status == "active":
            items.sort(key=_active_score, reverse=True)
        else:
            items.sort(
                key=lambda it: (it["updated_at"], it["recorded_at"], it["item_id"]),
                reverse=True,
            )

        total = len(items)
        page = items[offset : offset + cap]
        next_cursor = str(offset + cap) if offset + cap < total else ""
        return {
            "items": page,
            "next_cursor": next_cursor,
            "total": total,
            "counts": counts,
        }

    def count_candidates(self) -> int:
        """Return total number of knowledge items currently awaiting review."""
        with self._db._lock, self._db._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM knowledge_items WHERE status = 'candidate'"
            ).fetchone()
            return int(row["c"]) if row else 0

    def update_item(
        self,
        item_id: str,
        patch: dict[str, Any],
        *,
        actor: str = "user",
    ) -> dict[str, Any] | None:
        """Update editable fields on a knowledge item, sync FTS5, and write an audit log entry."""
        clean_id = (item_id or "").strip()
        if not clean_id:
            return None
        now = _now_iso()

        with self._db._lock, self._db._conn() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            if row is None:
                return None

            updates: dict[str, Any] = {}
            changes: dict[str, dict[str, Any]] = {}
            for key, value in (patch or {}).items():
                if key not in _EDITABLE_FIELDS:
                    continue
                if key == "title":
                    new_val: Any = str(value or "").strip()
                    if not new_val:
                        raise ValueError("Knowledge title must not be empty")
                elif key == "project":
                    new_val = normalize_project_key(str(value or ""))
                elif key == "status":
                    new_val = str(value or "").strip().lower()
                    if new_val not in VALID_STATUSES:
                        raise ValueError(f"Unsupported knowledge status: {value!r}")
                elif key == "confidence":
                    new_val = max(0.0, min(1.0, float(value)))
                else:
                    new_val = str(value or "").strip()

                old_val = float(row[key]) if key == "confidence" else str(row[key] or "")
                if new_val != old_val:
                    updates[key] = new_val
                    changes[key] = {"from": old_val, "to": new_val}

            if not updates:
                return _row_to_item(row)

            updates["updated_at"] = now
            set_clause = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE knowledge_items SET {set_clause} WHERE item_id = ?",
                [*updates.values(), clean_id],
            )
            updated_row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            if any(field in updates for field in _FTS_FIELDS):
                self._upsert_fts(
                    conn,
                    clean_id,
                    str(updated_row["title"]),
                    str(updated_row["body"]),
                    str(updated_row["trigger_terms"]),
                    str(updated_row["project"]),
                )
            self._write_log(conn, clean_id, "edit", actor, changes, at=now)
            return _row_to_item(updated_row)

    def transition_status(
        self,
        item_id: str,
        new_status: str,
        *,
        actor: str = "user",
        op: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Transition a knowledge item to a new lifecycle status with audit logging."""
        clean_id = (item_id or "").strip()
        target = (new_status or "").strip().lower()
        if target not in VALID_STATUSES:
            raise ValueError(f"Unsupported knowledge status: {new_status!r}")
        if not clean_id:
            return None

        default_ops = {
            "active": "promote",
            "archived": "archive",
            "falsified": "falsify",
            "resolved": "resolve",
            "superseded": "supersede",
        }
        log_op = op or default_ops.get(target, "status_change")
        now = _now_iso()

        with self._db._lock, self._db._conn() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            if row is None:
                return None

            old_status = str(row["status"])
            valid_to = str(row["valid_to"] or "")
            if target in _TIMELINE_STATUSES and not valid_to:
                valid_to = now[:10]

            conn.execute(
                """
                UPDATE knowledge_items
                SET status = ?, valid_to = ?, updated_at = ?
                WHERE item_id = ?
                """,
                (target, valid_to, now, clean_id),
            )
            log_detail: dict[str, Any] = {"from": old_status, "to": target}
            if detail:
                log_detail.update(detail)
            self._write_log(conn, clean_id, log_op, actor, log_detail, at=now)
            updated_row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            return _row_to_item(updated_row)

    def batch_action(
        self,
        ids: list[str],
        action: str,
        *,
        actor: str = "user",
    ) -> dict[str, Any]:
        """Apply a lifecycle action (confirm/promote/reject/archive/falsify/resolve) across multiple items."""
        clean_action = (action or "").strip().lower()
        if clean_action not in _BATCH_ACTION_MAP:
            raise ValueError(f"Unsupported batch action: {action!r}")
        target_status, op_name = _BATCH_ACTION_MAP[clean_action]
        unique_ids = _dedup_list(list(ids or []))
        updated: list[str] = []
        missing: list[str] = []

        for item_id in unique_ids:
            res = self.transition_status(item_id, target_status, actor=actor, op=op_name)
            if res is None:
                missing.append(item_id)
            else:
                updated.append(item_id)

        return {
            "action": clean_action,
            "status": target_status,
            "updated": updated,
            "missing": missing,
            "count": len(updated),
        }

    def record_feedback(
        self,
        item_id: str,
        verdict: str,
        *,
        note: str = "",
        actor: str = "agent",
    ) -> dict[str, Any] | None:
        """Record agent/user verdict feedback without auto-falsifying; flags needs_review when wrong >= 2."""
        clean_id = (item_id or "").strip()
        clean_verdict = (verdict or "").strip().lower()
        if clean_verdict not in VALID_VERDICTS:
            raise ValueError(f"Unsupported feedback verdict: {verdict!r}")
        if not clean_id:
            return None

        now = _now_iso()
        with self._db._lock, self._db._conn() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            if row is None:
                return None

            stats = _load_stats(row["stats_json"])
            stats[clean_verdict] = int(stats.get(clean_verdict, 0) or 0) + 1
            if int(stats.get("wrong", 0) or 0) >= 2:
                stats["needs_review"] = True

            conn.execute(
                "UPDATE knowledge_items SET stats_json = ?, updated_at = ? WHERE item_id = ?",
                (_dumps(stats), now, clean_id),
            )
            self._write_log(
                conn,
                clean_id,
                "feedback",
                actor,
                {
                    "verdict": clean_verdict,
                    "note": (note or "").strip(),
                    "count": stats[clean_verdict],
                    "needs_review": bool(stats.get("needs_review", False)),
                },
                at=now,
            )
            updated_row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            return _row_to_item(updated_row)

    def _increment_stat(self, item_id: str, stat_key: str) -> None:
        clean_id = (item_id or "").strip()
        if not clean_id:
            return
        with self._db._lock, self._db._conn() as conn:
            row = conn.execute(
                "SELECT stats_json FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            if row is None:
                return
            stats = _load_stats(row["stats_json"])
            stats[stat_key] = int(stats.get(stat_key, 0) or 0) + 1
            conn.execute(
                "UPDATE knowledge_items SET stats_json = ? WHERE item_id = ?",
                (_dumps(stats), clean_id),
            )

    def record_injection(self, item_id: str) -> None:
        """Increment the injection counter for a knowledge item if it exists."""
        self._increment_stat(item_id, "injected")

    def record_reference(self, item_id: str) -> None:
        """Increment the reference counter for a knowledge item if it exists."""
        self._increment_stat(item_id, "referenced")

    def supersede_item(
        self,
        old_id: str,
        new_id: str,
        *,
        reason: str = "",
        actor: str = "llm",
    ) -> dict[str, Any] | None:
        """Mark old_id as superseded by new_id while preserving full belief history."""
        clean_old = (old_id or "").strip()
        clean_new = (new_id or "").strip()
        if not clean_old or not clean_new:
            return None
        if clean_old == clean_new:
            raise ValueError("An item cannot supersede itself")

        now = _now_iso()
        with self._db._lock, self._db._conn() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_old,)
            ).fetchone()
            if row is None:
                return None
            old_status = str(row["status"])
            valid_to = now[:10]
            conn.execute(
                """
                UPDATE knowledge_items
                SET status = 'superseded',
                    superseded_by = ?,
                    valid_to = ?,
                    updated_at = ?
                WHERE item_id = ?
                """,
                (clean_new, valid_to, now, clean_old),
            )
            self._write_log(
                conn,
                clean_old,
                "supersede",
                actor,
                {
                    "from": old_status,
                    "to": "superseded",
                    "superseded_by": clean_new,
                    "reason": (reason or "").strip(),
                },
                at=now,
            )
            updated_row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_old,)
            ).fetchone()
            return _row_to_item(updated_row)

    def revert_supersede(self, item_id: str, *, actor: str = "user") -> dict[str, Any] | None:
        """Restore a superseded item back to active status and clear its supersession fields."""
        clean_id = (item_id or "").strip()
        if not clean_id:
            return None
        now = _now_iso()

        with self._db._lock, self._db._conn() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            if row is None:
                return None
            old_status = str(row["status"])
            prev_sup_by = str(row["superseded_by"] or "")
            prev_valid_to = str(row["valid_to"] or "")

            conn.execute(
                """
                UPDATE knowledge_items
                SET status = 'active',
                    valid_to = '',
                    superseded_by = '',
                    updated_at = ?
                WHERE item_id = ?
                """,
                (now, clean_id),
            )
            self._write_log(
                conn,
                clean_id,
                "edit",
                actor,
                {
                    "reverted_supersede": True,
                    "from": old_status,
                    "to": "active",
                    "previous_superseded_by": prev_sup_by,
                    "previous_valid_to": prev_valid_to,
                },
                at=now,
            )
            updated_row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_id = ?", (clean_id,)
            ).fetchone()
            return _row_to_item(updated_row)

    def get_timeline(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return superseded, falsified, and resolved items with their latest transition reason and actor."""
        cap = max(1, min(500, int(limit or 100)))
        placeholders = ",".join("?" for _ in _TIMELINE_STATUSES)
        op_placeholders = ",".join("?" for _ in _TIMELINE_OPS)
        with self._db._lock, self._db._conn() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM knowledge_items
                WHERE status IN ({placeholders})
                ORDER BY updated_at DESC, recorded_at DESC
                LIMIT ?
                """,
                [*_TIMELINE_STATUSES, cap],
            ).fetchall()

            entries: list[dict[str, Any]] = []
            for row in rows:
                item = _row_to_item(row)
                log_row = conn.execute(
                    f"""
                    SELECT * FROM knowledge_log
                    WHERE item_id = ? AND op IN ({op_placeholders})
                    ORDER BY at DESC, id DESC LIMIT 1
                    """,
                    [item["item_id"], *_TIMELINE_OPS],
                ).fetchone()
                if log_row is None:
                    log_row = conn.execute(
                        "SELECT * FROM knowledge_log WHERE item_id = ? ORDER BY at DESC, id DESC LIMIT 1",
                        (item["item_id"],),
                    ).fetchone()
                log = _row_to_log(log_row) if log_row is not None else None
                detail = log["detail"] if log else {}
                reason = str(detail.get("reason") or detail.get("note") or "")
                entries.append(
                    {
                        **item,
                        "op": log["op"] if log else "",
                        "actor": log["actor"] if log else "",
                        "reason": reason,
                        "event_at": log["at"] if log else item["updated_at"],
                        "log_detail": detail,
                    }
                )
        return entries

    def rebuild_fts(self) -> int:
        """Rebuild the trigram FTS5 index from all rows in knowledge_items."""
        with self._db._lock, self._db._conn() as conn:
            conn.execute("DELETE FROM knowledge_fts")
            rows = conn.execute(
                "SELECT item_id, title, body, trigger_terms, project FROM knowledge_items"
            ).fetchall()
            if rows:
                conn.executemany(
                    """
                    INSERT INTO knowledge_fts (item_id, title, body, trigger_terms, project)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            str(r["item_id"]),
                            str(r["title"]),
                            str(r["body"]),
                            str(r["trigger_terms"]),
                            str(r["project"]),
                        )
                        for r in rows
                    ],
                )
            return len(rows)

    def delete_for_days(self, start_day: str, end_day: str) -> int:
        """Delete knowledge items, FTS rows, and audit logs falling in [start_day, end_day]."""
        s_day = (start_day or "").strip()[:10]
        e_day = (end_day or "").strip()[:10]
        if not s_day or not e_day:
            return 0
        with self._db._lock, self._db._conn() as conn:
            id_rows = conn.execute(
                """
                SELECT item_id FROM knowledge_items
                WHERE (valid_from >= ? AND valid_from <= ?)
                   OR (substr(recorded_at, 1, 10) >= ? AND substr(recorded_at, 1, 10) <= ?)
                """,
                (s_day, e_day, s_day, e_day),
            ).fetchall()
            ids = [str(r["item_id"]) for r in id_rows]
            if not ids:
                return 0
            for idx in range(0, len(ids), 400):
                chunk = ids[idx : idx + 400]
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
            return len(ids)
