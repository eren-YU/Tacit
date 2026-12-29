"""Structured per-day knowledge extraction using the shared LLM layer with regex fallback."""

from __future__ import annotations

import inspect
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from tacit.core.config import TacitConfig, load_config, resolve_gateway_readiness, resolve_runtime_api_key
from tacit.core.db import TacitDB
from tacit.core.schemas import IntentEpisode, TraceEvent
from tacit.knowledge.project_key import normalize_project_key
from tacit.llm.call import complete_json, resolve_backend

EXTRACTION_PROMPT_VERSION = "k-extract-v1"

_MAX_ACTIVE_ITEMS = 30
_MAX_TIER_B_EVENTS = 40
_MAX_EPISODES = 50
_TIER_B_KINDS = frozenset({"user_intent", "assistant_final", "meeting_decision", "tool_recovery", "note_modified"})
_DECISION_RE = re.compile(
    r"(?:\b(?:decided|chose|switched\s+to|migrated\s+to|adopted|replaced|deprecated|rolled\s+back)\b"
    r"|决定|改用|切换|采用|弃用|回滚)",
    re.IGNORECASE,
)
_OPEN_LOOP_RE = re.compile(
    r"(?:\b(?:todo|fixme|follow[- ]?up|blocked\s+by|next\s+step)\b|待办|未完成|后续跟进|待排查)",
    re.IGNORECASE,
)

_SYSTEM_EXTRACT_PROMPT = (
    "You are Tacit's knowledge extraction engine (prompt version "
    f"{EXTRACTION_PROMPT_VERSION}).\n"
    "Extract durable, reusable engineering knowledge from the supplied day's episodes and Tier B decision events.\n"
    "Rules:\n"
    "1. Output strictly a single valid JSON object matching KnowledgeExtractionV1 with no surrounding prose.\n"
    "2. Allowed item kinds: 'dead_end', 'invariant', 'decision', 'open_loop'.\n"
    "3. Zero hallucination: every item MUST cite at least one exact event_id from the input in evidence_ids.\n"
    "4. Respect length bounds: items <= 20, title <= 80 chars, body <= 600 chars, trigger_terms <= 12 items, reason <= 200 chars, confidence in [0, 1].\n"
    "5. Only set duplicate_of or supersedes to an exact item_id present in active_knowledge_items; otherwise use null.\n"
    "6. Put item_id values of active open_loop entries clearly resolved by today's evidence into resolved_open_loops.\n"
    "7. Prefer concrete project identifiers (e.g., demo-api, pgbouncer) and concise trigger terms."
)


class ExtractedItem(BaseModel):
    """Single structured knowledge item candidate returned by LLM extraction."""

    kind: Literal["dead_end", "invariant", "decision", "open_loop"]
    title: str = Field(..., min_length=1, max_length=80)
    body: str = Field(default="", max_length=600)
    project: str = ""
    trigger_terms: list[str] = Field(default_factory=list, max_length=12)
    evidence_ids: list[str] = Field(..., min_length=1)
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    duplicate_of: str | None = None
    supersedes: str | None = None
    reason: str = Field(default="", max_length=200)


class KnowledgeExtractionV1(BaseModel):
    """Top-level schema for ``k-extract-v1`` structured knowledge extraction output."""

    items: list[ExtractedItem] = Field(default_factory=list, max_length=20)
    resolved_open_loops: list[str] = Field(default_factory=list)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clip(text: str, limit: int) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    if limit <= 1:
        return clean[:limit]
    return clean[: limit - 1].rstrip() + "…"


def _format_trigger_terms(terms: list[str]) -> str:
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in terms:
        term = " ".join(str(raw or "").split()).strip()
        low = term.lower()
        if not term or low in seen:
            continue
        seen.add(low)
        deduped.append(term)
        if len(deduped) >= 12:
            break
    return ", ".join(deduped)


def _merge_term_strings(existing: str, incoming: list[str]) -> str:
    parts = [p.strip() for p in re.split(r"[,;\n]+", existing or "") if p.strip()]
    return _format_trigger_terms([*parts, *incoming])


def _load_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x) for x in parsed if str(x).strip()]
    except Exception:
        pass
    return []


def _call_with_accepted_kwargs(fn: Any, kwargs: dict[str, Any]) -> Any:
    """Invoke ``fn`` with all kwargs it accepts (or all kwargs if it has ``**kwargs``)."""
    sig = inspect.signature(fn)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return fn(**kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in sig.parameters}
    return fn(**filtered)


def _unpack_store_result(result: Any, default_action: str = "created") -> tuple[str, str]:
    if isinstance(result, tuple) and len(result) >= 2:
        first, second = result[0], result[1]
        if isinstance(first, str) and first in {"created", "merged", "superseded", "resolved"}:
            return first, str(second)
        if isinstance(second, str) and second in {"created", "merged", "superseded", "resolved"}:
            return second, str(first)
        if isinstance(second, bool):
            return ("created" if second else "merged"), str(first)
        return default_action, str(first)
    if isinstance(result, dict):
        action = str(result.get("action") or result.get("outcome") or ("merged" if result.get("merged") else default_action))
        item_id = str(result.get("item_id") or result.get("id") or "")
        return action, item_id
    if hasattr(result, "item_id"):
        return default_action, str(getattr(result, "item_id"))
    return default_action, str(result or "")


class _SqliteKnowledgeAdapter:
    """Direct SQLite adapter matching the v3 ``knowledge_items`` / ``knowledge_fts`` schema."""

    def __init__(self, db: TacitDB) -> None:
        self.db = db

    def _upsert_fts(self, conn: Any, item_id: str, title: str, body: str, trigger_terms: str, project: str) -> None:
        conn.execute("DELETE FROM knowledge_fts WHERE item_id = ?", (item_id,))
        conn.execute(
            "INSERT INTO knowledge_fts (item_id, title, body, trigger_terms, project) VALUES (?, ?, ?, ?, ?)",
            (item_id, title, body, trigger_terms, project),
        )

    def _log(self, conn: Any, item_id: str, op: str, actor: str, detail: dict[str, Any], now_iso: str) -> None:
        conn.execute(
            "INSERT INTO knowledge_log (item_id, op, actor, detail_json, at) VALUES (?, ?, ?, ?, ?)",
            (item_id, op, actor, json.dumps(detail, ensure_ascii=False), now_iso),
        )

    def create_or_merge_item(
        self,
        *,
        kind: str,
        project: str,
        title: str,
        body: str,
        trigger_terms: list[str],
        status: str,
        confidence: float,
        evidence_ids: list[str],
        origin: str,
        origin_ref: str = "",
        day_root: str = "",
        valid_from: str = "",
        duplicate_of: str | None = None,
        actor: str = "extractor",
        reason: str = "",
    ) -> tuple[str, str]:
        now_iso = _utc_now_iso()
        norm_project = normalize_project_key(project)
        clean_title = _clip(title, 80)
        clean_body = _clip(body, 600)
        clean_evidence = list(dict.fromkeys(e for e in evidence_ids if e))
        terms_text = _format_trigger_terms(trigger_terms)

        with self.db._lock, self.db._conn() as conn:
            target = None
            if duplicate_of:
                target = conn.execute(
                    "SELECT * FROM knowledge_items WHERE item_id = ?",
                    (duplicate_of,),
                ).fetchone()
            if target is None:
                target = conn.execute(
                    """
                    SELECT * FROM knowledge_items
                    WHERE kind = ? AND project = ? AND lower(title) = lower(?)
                      AND status IN ('candidate', 'active')
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (kind, norm_project, clean_title),
                ).fetchone()

            if target is not None:
                item_id = str(target["item_id"])
                merged_evidence = list(dict.fromkeys([*_load_json_list(target["evidence_json"]), *clean_evidence]))
                merged_terms = _merge_term_strings(str(target["trigger_terms"] or ""), trigger_terms)
                new_body = str(target["body"] or "")
                if clean_body and len(clean_body) > len(new_body):
                    new_body = clean_body
                new_conf = max(float(target["confidence"] or 0.0), float(confidence))
                new_status = str(target["status"])
                if new_status == "candidate" and status == "active":
                    new_status = "active"
                conn.execute(
                    """
                    UPDATE knowledge_items
                    SET body = ?, trigger_terms = ?, status = ?, confidence = ?,
                        evidence_json = ?, day_root = COALESCE(NULLIF(?, ''), day_root),
                        updated_at = ?
                    WHERE item_id = ?
                    """,
                    (
                        new_body,
                        merged_terms,
                        new_status,
                        new_conf,
                        json.dumps(merged_evidence, ensure_ascii=False),
                        day_root,
                        now_iso,
                        item_id,
                    ),
                )
                self._upsert_fts(conn, item_id, str(target["title"]), new_body, merged_terms, str(target["project"]))
                self._log(
                    conn,
                    item_id,
                    "merge",
                    actor,
                    {"origin": origin, "origin_ref": origin_ref, "evidence_added": clean_evidence, "reason": reason},
                    now_iso,
                )
                return "merged", item_id

            item_id = f"k-{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO knowledge_items (
                    item_id, kind, project, title, body, trigger_terms, status,
                    confidence, valid_from, valid_to, recorded_at, superseded_by,
                    origin, origin_ref, evidence_json, day_root, stats_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, '', ?, ?, ?, ?, '{}', ?)
                """,
                (
                    item_id,
                    kind,
                    norm_project,
                    clean_title,
                    clean_body,
                    terms_text,
                    status,
                    float(confidence),
                    valid_from or now_iso,
                    now_iso,
                    origin,
                    origin_ref,
                    json.dumps(clean_evidence, ensure_ascii=False),
                    day_root,
                    now_iso,
                ),
            )
            self._upsert_fts(conn, item_id, clean_title, clean_body, terms_text, norm_project)
            self._log(
                conn,
                item_id,
                "create",
                actor,
                {"origin": origin, "origin_ref": origin_ref, "reason": reason},
                now_iso,
            )
            return "created", item_id

    def supersede_item(
        self,
        old_item_id: str,
        *,
        kind: str,
        project: str,
        title: str,
        body: str,
        trigger_terms: list[str],
        status: str,
        confidence: float,
        evidence_ids: list[str],
        origin: str,
        origin_ref: str = "",
        day_root: str = "",
        valid_from: str = "",
        actor: str = "extractor",
        reason: str = "",
    ) -> tuple[str, str]:
        now_iso = _utc_now_iso()
        norm_project = normalize_project_key(project)
        clean_title = _clip(title, 80)
        clean_body = _clip(body, 600)
        clean_evidence = list(dict.fromkeys(e for e in evidence_ids if e))
        terms_text = _format_trigger_terms(trigger_terms)
        new_id = f"k-{uuid.uuid4().hex[:12]}"

        with self.db._lock, self.db._conn() as conn:
            old_row = conn.execute(
                "SELECT item_id FROM knowledge_items WHERE item_id = ?",
                (old_item_id,),
            ).fetchone()
            if old_row is None:
                return self.create_or_merge_item(
                    kind=kind,
                    project=project,
                    title=title,
                    body=body,
                    trigger_terms=trigger_terms,
                    status=status,
                    confidence=confidence,
                    evidence_ids=evidence_ids,
                    origin=origin,
                    origin_ref=origin_ref,
                    day_root=day_root,
                    valid_from=valid_from,
                    actor=actor,
                    reason=reason,
                )
            conn.execute(
                """
                INSERT INTO knowledge_items (
                    item_id, kind, project, title, body, trigger_terms, status,
                    confidence, valid_from, valid_to, recorded_at, superseded_by,
                    origin, origin_ref, evidence_json, day_root, stats_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, '', ?, ?, ?, ?, '{}', ?)
                """,
                (
                    new_id,
                    kind,
                    norm_project,
                    clean_title,
                    clean_body,
                    terms_text,
                    status,
                    float(confidence),
                    valid_from or now_iso,
                    now_iso,
                    origin,
                    origin_ref,
                    json.dumps(clean_evidence, ensure_ascii=False),
                    day_root,
                    now_iso,
                ),
            )
            conn.execute(
                """
                UPDATE knowledge_items
                SET status = 'superseded', valid_to = ?, superseded_by = ?, updated_at = ?
                WHERE item_id = ?
                """,
                (now_iso, new_id, now_iso, old_item_id),
            )
            self._upsert_fts(conn, new_id, clean_title, clean_body, terms_text, norm_project)
            self._log(
                conn,
                old_item_id,
                "supersede",
                actor,
                {"superseded_by": new_id, "origin": origin, "origin_ref": origin_ref, "reason": reason},
                now_iso,
            )
            self._log(
                conn,
                new_id,
                "create",
                actor,
                {"supersedes": old_item_id, "origin": origin, "origin_ref": origin_ref, "reason": reason},
                now_iso,
            )
            return "superseded", new_id

    def resolve_open_loop(self, item_id: str, *, actor: str = "extractor", reason: str = "") -> bool:
        now_iso = _utc_now_iso()
        with self.db._lock, self.db._conn() as conn:
            row = conn.execute(
                "SELECT item_id, kind, status FROM knowledge_items WHERE item_id = ?",
                (item_id,),
            ).fetchone()
            if row is None or str(row["kind"]) != "open_loop":
                return False
            if str(row["status"]) not in {"active", "candidate"}:
                return False
            conn.execute(
                """
                UPDATE knowledge_items
                SET status = 'resolved', valid_to = ?, updated_at = ?
                WHERE item_id = ?
                """,
                (now_iso, now_iso, item_id),
            )
            self._log(conn, item_id, "resolve", actor, {"reason": reason}, now_iso)
            return True


def _load_knowledge_store(db: TacitDB) -> tuple[Any, _SqliteKnowledgeAdapter]:
    """Return ``(external_store_or_None, sqlite_adapter)``."""
    adapter = _SqliteKnowledgeAdapter(db)
    try:
        from tacit.knowledge.store import KnowledgeStore  # type: ignore[import-not-found]
    except ImportError:
        return None, adapter
    return KnowledgeStore(db), adapter


def _apply_create_or_merge(
    ext_store: Any,
    adapter: _SqliteKnowledgeAdapter,
    *,
    payload: dict[str, Any],
) -> tuple[str, str]:
    if ext_store is not None and callable(getattr(ext_store, "create_or_merge_item", None)):
        res = _call_with_accepted_kwargs(ext_store.create_or_merge_item, payload)
        return _unpack_store_result(res, default_action="created")
    return adapter.create_or_merge_item(**payload)


def _apply_supersede(
    ext_store: Any,
    adapter: _SqliteKnowledgeAdapter,
    old_item_id: str,
    *,
    payload: dict[str, Any],
) -> tuple[str, str]:
    if ext_store is not None and callable(getattr(ext_store, "supersede_item", None)):
        sup_kwargs = dict(payload)
        sup_kwargs["old_item_id"] = old_item_id
        sup_kwargs["item_id"] = old_item_id
        res = _call_with_accepted_kwargs(ext_store.supersede_item, sup_kwargs)
        return _unpack_store_result(res, default_action="superseded")
    return adapter.supersede_item(old_item_id, **payload)


def _apply_resolve_open_loop(
    ext_store: Any,
    adapter: _SqliteKnowledgeAdapter,
    item_id: str,
    *,
    actor: str,
    reason: str,
) -> bool:
    if ext_store is not None:
        for method_name in ("resolve_open_loop", "resolve_item"):
            method = getattr(ext_store, method_name, None)
            if callable(method):
                res = _call_with_accepted_kwargs(method, {"item_id": item_id, "actor": actor, "reason": reason})
                return bool(res) if isinstance(res, bool) else res is not None
        set_status = getattr(ext_store, "set_status", None)
        if callable(set_status):
            res = _call_with_accepted_kwargs(
                set_status,
                {"item_id": item_id, "status": "resolved", "actor": actor, "reason": reason},
            )
            return bool(res) if isinstance(res, bool) else res is not None
    return adapter.resolve_open_loop(item_id, actor=actor, reason=reason)


def _collect_day_evidence(
    db: TacitDB,
    day: str,
    day_root: str,
) -> tuple[set[str], list[dict[str, Any]], set[str]]:
    """Gather known event IDs, compact Tier B decision events, and normalized project keys."""
    clean_day = day.strip()[:10]
    events = db.get_events_for_day(clean_day)
    events_by_id: dict[str, TraceEvent] = {ev.event_id: ev for ev in events}
    known_ids: set[str] = set(events_by_id.keys())
    digest_tier_b_ids: list[str] = []

    with db._lock, db._conn() as conn:
        rev_ids: list[str] = []
        if day_root:
            rev_ids.append(day_root)
        rev_row = conn.execute(
            "SELECT rev_id FROM bundle_revisions WHERE day = ? ORDER BY created_at DESC LIMIT 1",
            (clean_day,),
        ).fetchone()
        if rev_row is not None:
            latest_rev = str(rev_row["rev_id"])
            if latest_rev and latest_rev not in rev_ids:
                rev_ids.append(latest_rev)
        for rev_id in rev_ids:
            digest_rows = conn.execute(
                "SELECT event_id, tier FROM event_digests WHERE rev_id = ?",
                (rev_id,),
            ).fetchall()
            for r in digest_rows:
                eid = str(r["event_id"])
                if not eid:
                    continue
                known_ids.add(eid)
                if str(r["tier"]) == "B" and eid not in digest_tier_b_ids:
                    digest_tier_b_ids.append(eid)

    tier_b_events: list[dict[str, Any]] = []
    seen_tier_b: set[str] = set()
    projects: set[str] = set()

    for ev in events:
        pk = normalize_project_key(ev.project)
        if pk:
            projects.add(pk)

    def _append_tier_b(eid: str, ev: TraceEvent | None) -> None:
        if eid in seen_tier_b or len(tier_b_events) >= _MAX_TIER_B_EVENTS:
            return
        seen_tier_b.add(eid)
        if ev is None:
            tier_b_events.append({"event_id": eid, "kind": "decision", "project": "", "title": "", "excerpt": ""})
            return
        pk = normalize_project_key(ev.project)
        if pk:
            projects.add(pk)
        tier_b_events.append(
            {
                "event_id": ev.event_id,
                "kind": ev.kind,
                "source": ev.source,
                "project": pk or ev.project,
                "title": _clip(ev.title, 120),
                "excerpt": _clip(ev.excerpt, 400),
                "occurred_at": ev.occurred_at,
            }
        )

    for eid in digest_tier_b_ids:
        _append_tier_b(eid, events_by_id.get(eid))

    for ev in events:
        explicit_tier = ev.metadata.get("tier") if isinstance(ev.metadata, dict) else None
        if explicit_tier == "B" or (explicit_tier is None and ev.kind in _TIER_B_KINDS):
            _append_tier_b(ev.event_id, ev)

    return known_ids, tier_b_events, projects


def _load_active_knowledge(
    db: TacitDB,
    relevant_projects: set[str],
    *,
    limit: int = _MAX_ACTIVE_ITEMS,
) -> list[dict[str, Any]]:
    """Load up to ``limit`` active knowledge items scoped to ``relevant_projects`` (plus global)."""
    with db._lock, db._conn() as conn:
        rows = conn.execute(
            """
            SELECT item_id, kind, project, title, body, trigger_terms, confidence, updated_at
            FROM knowledge_items
            WHERE status = 'active'
            ORDER BY updated_at DESC
            LIMIT 200
            """
        ).fetchall()

    selected: list[dict[str, Any]] = []
    for r in rows:
        proj_key = normalize_project_key(str(r["project"] or ""))
        if relevant_projects and proj_key and proj_key not in relevant_projects:
            continue
        selected.append(
            {
                "item_id": str(r["item_id"]),
                "kind": str(r["kind"]),
                "project": proj_key,
                "title": _clip(str(r["title"] or ""), 80),
                "body": _clip(str(r["body"] or ""), 300),
                "trigger_terms": str(r["trigger_terms"] or ""),
            }
        )
        if len(selected) >= limit:
            break
    return selected


def _serialize_episodes(episodes: list[IntentEpisode]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for ep in episodes[:_MAX_EPISODES]:
        rows.append(
            {
                "episode_id": ep.episode_id,
                "project": normalize_project_key(ep.project) or ep.project,
                "title": _clip(ep.title, 120),
                "anomaly_trigger": _clip(ep.anomaly_trigger, 240),
                "dead_ends": [
                    {
                        "hypothesis": _clip(d.hypothesis, 160),
                        "failure_signal": _clip(d.failure_signal, 160),
                        "why_falsified": _clip(d.why_falsified, 160),
                        "anchor_event_ids": list(d.anchor_event_ids[:6]),
                    }
                    for d in ep.dead_ends[:4]
                ],
                "pivot_signal": _clip(ep.pivot_signal, 200),
                "breakthrough_outcome": _clip(ep.breakthrough_outcome, 240),
                "invariant_learned": _clip(ep.invariant_learned, 240),
                "anchor_event_ids": list(ep.anchor_event_ids[:8]),
            }
        )
    return rows


def _extract_regex_fallback_for_day(
    db: TacitDB,
    day: str,
    *,
    day_root: str = "",
) -> dict[str, Any]:
    """Fallback rule/regex extraction storing candidate items with confidence=0.4."""
    clean_day = day.strip()[:10]
    try:
        from tacit.knowledge.store import sync_knowledge_from_db  # type: ignore[import-not-found]
    except ImportError:
        sync_knowledge_from_db = None

    if callable(sync_knowledge_from_db):
        sync_result = sync_knowledge_from_db(db)
        if isinstance(sync_result, dict):
            return {
                "mode": "fallback_regex",
                "cached": False,
                "created": int(sync_result.get("created", 0)),
                "merged": int(sync_result.get("merged", 0)),
                "superseded": int(sync_result.get("superseded", 0)),
                "resolved": int(sync_result.get("resolved", 0)),
                "dropped_no_evidence": int(sync_result.get("dropped_no_evidence", 0)),
            }
        return {
            "mode": "fallback_regex",
            "cached": False,
            "created": int(sync_result) if isinstance(sync_result, int) else 0,
            "merged": 0,
            "superseded": 0,
            "resolved": 0,
            "dropped_no_evidence": 0,
        }

    ext_store, adapter = _load_knowledge_store(db)
    known_ids, _tier_b, _projects = _collect_day_evidence(db, clean_day, day_root)
    episodes = db.get_episodes(day=clean_day, limit=_MAX_EPISODES)
    events = db.get_events_for_day(clean_day)

    created = 0
    merged = 0
    dropped = 0
    emitted = 0

    def _emit(
        kind: str,
        project: str,
        title: str,
        body: str,
        candidate_ids: list[str],
        trigger_terms: list[str],
    ) -> None:
        nonlocal created, merged, dropped, emitted
        if emitted >= 20:
            return
        valid_ids = list(dict.fromkeys(eid for eid in candidate_ids if eid in known_ids))
        if not valid_ids:
            dropped += 1
            return
        emitted += 1
        payload = {
            "kind": kind,
            "project": normalize_project_key(project),
            "title": _clip(title, 80),
            "body": _clip(body, 600),
            "trigger_terms": trigger_terms[:12],
            "status": "candidate",
            "confidence": 0.4,
            "evidence_ids": valid_ids,
            "origin": "regex_fallback",
            "origin_ref": clean_day,
            "day_root": day_root,
            "valid_from": f"{clean_day}T00:00:00Z",
            "actor": "regex_fallback",
            "reason": "Rule/regex fallback without configured LLM gateway.",
        }
        action, _item_id = _apply_create_or_merge(ext_store, adapter, payload=payload)
        if action == "merged":
            merged += 1
        else:
            created += 1

    for ep in episodes:
        ep_proj = normalize_project_key(ep.project)
        base_terms = [t for t in (ep_proj, ep.title) if t]
        for de in ep.dead_ends:
            body_parts = [p for p in (de.failure_signal, de.why_falsified) if p]
            _emit(
                "dead_end",
                ep.project,
                de.hypothesis or ep.title,
                " | ".join(body_parts),
                [*de.anchor_event_ids, *ep.anchor_event_ids],
                base_terms,
            )
        if ep.invariant_learned:
            body_parts = [p for p in (ep.invariant_learned, ep.pivot_signal, ep.breakthrough_outcome) if p]
            _emit(
                "invariant",
                ep.project,
                ep.invariant_learned,
                " | ".join(body_parts),
                ep.anchor_event_ids,
                base_terms,
            )
        elif ep.breakthrough_outcome and _DECISION_RE.search(f"{ep.pivot_signal} {ep.breakthrough_outcome}"):
            _emit(
                "decision",
                ep.project,
                ep.title or ep.breakthrough_outcome,
                " | ".join(p for p in (ep.pivot_signal, ep.breakthrough_outcome) if p),
                ep.anchor_event_ids,
                base_terms,
            )

    for ev in events:
        if emitted >= 20:
            break
        text = f"{ev.title}\n{ev.excerpt}"
        if (isinstance(ev.metadata, dict) and ev.metadata.get("unfinished")) or _OPEN_LOOP_RE.search(text):
            proj = normalize_project_key(ev.project)
            _emit(
                "open_loop",
                ev.project,
                ev.title or ev.excerpt,
                ev.excerpt,
                [ev.event_id],
                [t for t in (proj, ev.kind) if t],
            )

    return {
        "mode": "fallback_regex",
        "cached": False,
        "created": created,
        "merged": merged,
        "superseded": 0,
        "resolved": 0,
        "dropped_no_evidence": dropped,
    }


async def extract_knowledge_for_day(
    db: TacitDB,
    day: str,
    *,
    cfg: TacitConfig | None = None,
    transport: Any = None,
    day_root: str = "",
) -> dict[str, Any]:
    """Extract grounded knowledge items for ``day`` and persist them via ``KnowledgeStore``.

    Falls back to deterministic regex/rule extraction when no LLM gateway is ready.
    Results for LLM runs are cached in ``kv_meta`` under
    ``kextract:{day}:{day_root}:{EXTRACTION_PROMPT_VERSION}:{model}``.
    """
    clean_day = day.strip()[:10]
    effective_cfg = cfg if cfg is not None else load_config()
    ready, _source = resolve_gateway_readiness(effective_cfg)
    if not ready or effective_cfg.gateway.provider == "offline":
        return _extract_regex_fallback_for_day(db, clean_day, day_root=day_root)

    api_key = "" if effective_cfg.gateway.provider == "local_cli" else resolve_runtime_api_key(effective_cfg)[0]
    _provider, _base_url, model = resolve_backend(effective_cfg, api_key)
    cache_key = f"kextract:{clean_day}:{day_root}:{EXTRACTION_PROMPT_VERSION}:{model}"

    cached = db.get_meta(cache_key)
    if cached:
        return {
            "mode": "llm",
            "cached": True,
            "created": 0,
            "merged": 0,
            "superseded": 0,
            "resolved": 0,
            "dropped_no_evidence": 0,
            "cache_key": cache_key,
            "model": model,
        }

    episodes = db.get_episodes(day=clean_day, limit=_MAX_EPISODES)
    known_event_ids, tier_b_events, relevant_projects = _collect_day_evidence(db, clean_day, day_root)
    for ep in episodes:
        pk = normalize_project_key(ep.project)
        if pk:
            relevant_projects.add(pk)

    if not episodes and not tier_b_events and not known_event_ids:
        now_iso = _utc_now_iso()
        db.set_meta(
            cache_key,
            {
                "day": clean_day,
                "day_root": day_root,
                "prompt_version": EXTRACTION_PROMPT_VERSION,
                "model": model,
                "created": 0,
                "merged": 0,
                "superseded": 0,
                "resolved": 0,
                "dropped_no_evidence": 0,
                "extracted_at": now_iso,
            },
            now_iso,
        )
        return {
            "mode": "llm",
            "cached": False,
            "created": 0,
            "merged": 0,
            "superseded": 0,
            "resolved": 0,
            "dropped_no_evidence": 0,
            "cache_key": cache_key,
            "model": model,
        }

    active_items = _load_active_knowledge(db, relevant_projects, limit=_MAX_ACTIVE_ITEMS)
    active_ids = {item["item_id"] for item in active_items}
    active_open_loop_ids = {item["item_id"] for item in active_items if item["kind"] == "open_loop"}

    user_payload = {
        "day": clean_day,
        "day_root": day_root,
        "prompt_version": EXTRACTION_PROMPT_VERSION,
        "episodes": _serialize_episodes(episodes),
        "tier_b_decisions": tier_b_events,
        "active_knowledge_items": active_items,
    }
    user_text = json.dumps(user_payload, ensure_ascii=False, indent=2)

    extraction, meta = await complete_json(
        _SYSTEM_EXTRACT_PROMPT,
        user_text,
        KnowledgeExtractionV1,
        cfg=effective_cfg,
        transport=transport,
    )

    ext_store, adapter = _load_knowledge_store(db)
    created = 0
    merged = 0
    superseded = 0
    resolved = 0
    dropped_no_evidence = 0
    superseded_targets: set[str] = set()

    for item in extraction.items:
        valid_evidence = list(
            dict.fromkeys(
                eid.strip()
                for eid in item.evidence_ids
                if isinstance(eid, str) and eid.strip() in known_event_ids
            )
        )
        if not valid_evidence:
            dropped_no_evidence += 1
            continue

        dup_id = (item.duplicate_of or "").strip() or None
        if dup_id is not None and dup_id not in active_ids:
            dup_id = None

        sup_id = (item.supersedes or "").strip() or None
        if sup_id is not None and (sup_id not in active_ids or sup_id in superseded_targets):
            sup_id = None

        status = "active" if item.confidence >= 0.6 else "candidate"
        payload = {
            "kind": item.kind,
            "project": normalize_project_key(item.project),
            "title": item.title,
            "body": item.body,
            "trigger_terms": list(item.trigger_terms),
            "status": status,
            "confidence": float(item.confidence),
            "evidence_ids": valid_evidence,
            "origin": "llm_extract",
            "origin_ref": f"{clean_day}:{EXTRACTION_PROMPT_VERSION}",
            "day_root": day_root,
            "valid_from": f"{clean_day}T00:00:00Z",
            "actor": f"llm:{meta['model']}",
            "reason": item.reason,
        }

        if sup_id is not None:
            action, _new_id = _apply_supersede(ext_store, adapter, sup_id, payload=payload)
            superseded_targets.add(sup_id)
            if action == "merged":
                merged += 1
            elif action == "created":
                created += 1
            else:
                superseded += 1
        else:
            if dup_id is not None:
                payload["duplicate_of"] = dup_id
            action, _item_id = _apply_create_or_merge(ext_store, adapter, payload=payload)
            if action == "merged":
                merged += 1
            else:
                created += 1

    seen_loops: set[str] = set()
    for raw_loop_id in extraction.resolved_open_loops:
        loop_id = str(raw_loop_id or "").strip()
        if not loop_id or loop_id in seen_loops or loop_id not in active_open_loop_ids:
            continue
        seen_loops.add(loop_id)
        if _apply_resolve_open_loop(
            ext_store,
            adapter,
            loop_id,
            actor=f"llm:{meta['model']}",
            reason=f"Resolved during {clean_day} extraction ({EXTRACTION_PROMPT_VERSION})",
        ):
            resolved += 1

    now_iso = _utc_now_iso()
    db.set_meta(
        cache_key,
        {
            "day": clean_day,
            "day_root": day_root,
            "prompt_version": EXTRACTION_PROMPT_VERSION,
            "provider": meta["provider"],
            "model": meta["model"],
            "prompt_digest": meta["prompt_digest"],
            "created": created,
            "merged": merged,
            "superseded": superseded,
            "resolved": resolved,
            "dropped_no_evidence": dropped_no_evidence,
            "extracted_at": now_iso,
        },
        now_iso,
    )
    return {
        "mode": "llm",
        "cached": False,
        "created": created,
        "merged": merged,
        "superseded": superseded,
        "resolved": resolved,
        "dropped_no_evidence": dropped_no_evidence,
        "cache_key": cache_key,
        "provider": meta["provider"],
        "model": meta["model"],
        "prompt_digest": meta["prompt_digest"],
    }
