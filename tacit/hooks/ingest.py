"""Async-safe ingestion of JSONL hook logs into SQLite and feedback propagation."""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tacit.core.config import get_tacit_home


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_json_obj(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return [str(x) for x in parsed if x] if isinstance(parsed, list) else []
    except Exception:
        return []


def ingest_injection_logs(db: Any, home: Path | None = None) -> int:
    """Atomically rotate ``<home>/hooks/injections.jsonl``, insert into ``injection_log``, and bump item counters.

    Returns the number of valid log records ingested.
    """
    tacit_home = Path(home).expanduser().resolve() if home else get_tacit_home()
    log_path = tacit_home / "hooks" / "injections.jsonl"
    if not log_path.exists():
        return 0
    try:
        if log_path.stat().st_size == 0:
            return 0
    except OSError:
        return 0

    rotated = log_path.with_name(f"injections.jsonl.processing-{os.getpid()}-{int(time.time() * 1000)}")
    try:
        os.replace(str(log_path), str(rotated))
    except FileNotFoundError:
        return 0

    records: list[tuple[str, str, str, str, str, list[str], int, int, str]] = []
    item_counts: Counter[str] = Counter()

    try:
        content = rotated.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0

    for line in content.splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        at = str(obj.get("at") or _utc_now_iso())
        agent = str(obj.get("agent") or "claude")
        session_id = str(obj.get("session_id") or "")
        event = str(obj.get("event") or "")
        project = str(obj.get("project") or "")
        raw_ids = obj.get("item_ids")
        item_ids = [str(x) for x in raw_ids if x] if isinstance(raw_ids, list) else []
        chars = max(0, int(obj.get("chars") or 0))
        latency_ms = max(0, int(obj.get("latency_ms") or 0))
        decision = str(obj.get("decision") or ("inject" if item_ids else "skip"))
        records.append((at, agent, session_id, event, project, item_ids, chars, latency_ms, decision))
        if item_ids and decision in {"inject", "ask"}:
            for item_id in item_ids:
                item_counts[item_id] += 1

    if not records:
        rotated.unlink(missing_ok=True)
        return 0

    with db._lock, db._conn() as conn:
        conn.executemany(
            """
            INSERT INTO injection_log (
                at, agent, session_id, event, project, item_ids,
                chars, latency_ms, decision, feedback_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{}')
            """,
            [
                (at, agent, session_id, event, project, json.dumps(item_ids, ensure_ascii=False), chars, latency_ms, decision)
                for (at, agent, session_id, event, project, item_ids, chars, latency_ms, decision) in records
            ],
        )

        if item_counts:
            now_iso = _utc_now_iso()
            for item_id, delta in item_counts.items():
                row = conn.execute(
                    "SELECT stats_json FROM knowledge_items WHERE item_id = ?",
                    (item_id,),
                ).fetchone()
                if row is None:
                    continue
                stats = _parse_json_obj(row["stats_json"] if hasattr(row, "keys") else row[0])
                stats["injected"] = int(stats.get("injected") or 0) + int(delta)
                conn.execute(
                    "UPDATE knowledge_items SET stats_json = ?, updated_at = ? WHERE item_id = ?",
                    (json.dumps(stats, ensure_ascii=False), now_iso, item_id),
                )

    rotated.unlink(missing_ok=True)
    return len(records)


def _apply_feedback_fallback(db: Any, item_id: str, verdict: str) -> dict[str, Any] | None:
    """Fallback counter update when ``tacit.knowledge.store`` is not yet present."""
    clean_verdict = (verdict or "").strip().lower()
    now_iso = _utc_now_iso()
    with db._lock, db._conn() as conn:
        row = conn.execute(
            "SELECT stats_json FROM knowledge_items WHERE item_id = ?",
            (item_id,),
        ).fetchone()
        if row is None:
            return None
        stats = _parse_json_obj(row["stats_json"] if hasattr(row, "keys") else row[0])
        if clean_verdict:
            stats[clean_verdict] = int(stats.get(clean_verdict) or 0) + 1
        conn.execute(
            "UPDATE knowledge_items SET stats_json = ?, updated_at = ? WHERE item_id = ?",
            (json.dumps(stats, ensure_ascii=False), now_iso, item_id),
        )
    return {"item_id": item_id, "verdict": clean_verdict, "stats": stats}


def record_injection_feedback(
    db: Any,
    injection_id: int,
    item_id: str,
    verdict: str,
) -> dict[str, Any] | None:
    """Update ``injection_log.feedback_json`` and delegate to ``KnowledgeStore.record_feedback``."""
    clean_item_id = (item_id or "").strip()
    clean_verdict = (verdict or "").strip().lower()
    now_iso = _utc_now_iso()

    with db._lock, db._conn() as conn:
        row = conn.execute(
            "SELECT * FROM injection_log WHERE id = ?",
            (int(injection_id),),
        ).fetchone()
        if row is None:
            return None
        existing_row = dict(row)

    # Propagate to KnowledgeStore first so invalid verdicts raise before mutating injection_log.
    knowledge_result: Any = None
    try:
        from tacit.knowledge.store import KnowledgeStore
    except ImportError:
        knowledge_result = _apply_feedback_fallback(db, clean_item_id, clean_verdict)
    else:
        store = KnowledgeStore(db)
        knowledge_result = store.record_feedback(clean_item_id, clean_verdict)

    feedback = _parse_json_obj(existing_row.get("feedback_json"))
    feedback[clean_item_id] = {"verdict": clean_verdict, "at": now_iso}
    with db._lock, db._conn() as conn:
        conn.execute(
            "UPDATE injection_log SET feedback_json = ? WHERE id = ?",
            (json.dumps(feedback, ensure_ascii=False), int(injection_id)),
        )

    return {
        "id": int(existing_row["id"]),
        "at": str(existing_row["at"]),
        "agent": str(existing_row["agent"]),
        "session_id": str(existing_row["session_id"]),
        "event": str(existing_row["event"]),
        "project": str(existing_row["project"]),
        "item_ids": _parse_json_list(existing_row.get("item_ids")),
        "chars": int(existing_row.get("chars") or 0),
        "latency_ms": int(existing_row.get("latency_ms") or 0),
        "decision": str(existing_row.get("decision") or ""),
        "feedback": feedback,
        "knowledge_result": knowledge_result,
    }
