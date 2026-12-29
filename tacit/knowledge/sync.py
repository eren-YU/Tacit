"""Idempotent knowledge synchronization from episodes, compiled folios, todos, and trace references."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from tacit.core.db import TacitDB
from tacit.knowledge.project_key import normalize_project_key
from tacit.knowledge.store import (
    KnowledgeStore,
    extract_trigger_terms,
    make_knowledge_id,
    normalize_title,
)

_REF_META_KEY = "knowledge_ref_events"
_PLACEHOLDER_MARKERS = ("待解", "尚未观测")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _already_synced(
    store: KnowledgeStore,
    *,
    kind: str,
    project: str,
    title: str,
    origin_ref: str,
    evidence_ids: list[str],
) -> tuple[dict[str, Any] | None, bool]:
    """Return (existing_item, should_skip) so repeated syncs remain idempotent."""
    item_id = make_knowledge_id(kind, project, title)
    existing = store.get_item(item_id, include_details=False)
    if existing is None:
        return None, False

    stats = existing.get("stats") or {}
    refs = stats.get("origin_refs")
    seen_refs = set(refs) if isinstance(refs, list) else set()
    if existing.get("origin_ref"):
        seen_refs.add(str(existing["origin_ref"]))

    existing_ev = set(existing.get("evidence_ids") or [])
    has_new_ev = any(eid not in existing_ev for eid in evidence_ids)
    if origin_ref and origin_ref in seen_refs and not has_new_ev:
        return existing, True
    return existing, False


def _infer_tile_project(
    tile: dict[str, Any],
    evidence_ids: list[str],
    event_project_cache: dict[str, str],
    db: TacitDB,
) -> str:
    explicit = normalize_project_key(str(tile.get("project") or ""))
    if explicit:
        return explicit
    missing = [eid for eid in evidence_ids if eid not in event_project_cache]
    if missing:
        for ev in db.get_events_by_ids(missing):
            event_project_cache[ev.event_id] = normalize_project_key(ev.project)
        for eid in missing:
            event_project_cache.setdefault(eid, "")
    counts = Counter(
        proj for eid in evidence_ids if (proj := event_project_cache.get(eid, ""))
    )
    if counts:
        return counts.most_common(1)[0][0]
    return ""


def _extract_folio_loop_texts(folio: dict[str, Any]) -> list[str]:
    loops: list[str] = []
    seen: set[str] = set()
    raw_items = list(folio.get("openLoops") or [])
    next_cut = str(folio.get("nextFirstCut") or "").strip()
    if next_cut:
        raw_items.append(next_cut)
    for raw in raw_items:
        text = str(raw or "").strip()
        if not text:
            continue
        norm = normalize_title(text)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        loops.append(text)
    return loops


def sync_knowledge_from_db(db: TacitDB, *, actor: str = "system") -> dict[str, int]:
    """Idempotently distill knowledge items from episodes, folios, daily todos, and trace event refs.

    Existing knowledge items are never deleted when source episodes disappear.
    """
    store = KnowledgeStore(db)
    created = 0
    merged = 0
    resolved = 0
    refs_added = 0

    # 1. Episodes -> dead_end and invariant candidates.
    episodes = db.get_episodes(limit=1000)
    for ep in sorted(episodes, key=lambda e: (e.day, e.started_at, e.episode_id)):
        proj = normalize_project_key(ep.project)
        ep_ref = f"episode:{ep.episode_id}"
        ep_day = (ep.day or "").strip()[:10]
        ep_ev_ids = [str(x).strip() for x in (ep.anchor_event_ids or []) if str(x).strip()]

        for de in ep.dead_ends or []:
            why = (de.why_falsified or "").strip()
            if any(marker in why for marker in _PLACEHOLDER_MARKERS):
                continue
            title = (de.hypothesis or "").strip()[:120] or (ep.title or "").strip()[:120]
            if not title:
                continue
            body_parts = [p for p in (de.hypothesis, de.failure_signal, why) if (p or "").strip()]
            body = "\n".join(body_parts)
            ev_ids = [str(x).strip() for x in (de.anchor_event_ids or ep_ev_ids) if str(x).strip()]
            _, skip = _already_synced(
                store,
                kind="dead_end",
                project=proj,
                title=title,
                origin_ref=ep_ref,
                evidence_ids=ev_ids,
            )
            if skip:
                continue
            trigger_terms = extract_trigger_terms(title, body, de.failure_signal)
            _, action = store.create_or_merge_item(
                kind="dead_end",
                title=title,
                body=body,
                project=proj,
                trigger_terms=trigger_terms,
                status="candidate",
                confidence=0.55,
                valid_from=ep_day,
                origin="episode",
                origin_ref=ep_ref,
                evidence_ids=ev_ids,
                actor=actor,
                auto_promote=True,
            )
            if action == "created":
                created += 1
            else:
                merged += 1

        inv = (ep.invariant_learned or "").strip()
        if inv and not inv.startswith(_PLACEHOLDER_MARKERS):
            title = inv[:120]
            _, skip = _already_synced(
                store,
                kind="invariant",
                project=proj,
                title=title,
                origin_ref=ep_ref,
                evidence_ids=ep_ev_ids,
            )
            if not skip:
                trigger_terms = extract_trigger_terms(title, inv)
                _, action = store.create_or_merge_item(
                    kind="invariant",
                    title=title,
                    body=inv,
                    project=proj,
                    trigger_terms=trigger_terms,
                    status="candidate",
                    confidence=0.5,
                    valid_from=ep_day,
                    origin="episode",
                    origin_ref=ep_ref,
                    evidence_ids=ep_ev_ids,
                    actor=actor,
                    auto_promote=True,
                )
                if action == "created":
                    created += 1
                else:
                    merged += 1

    # 2. Folios -> tacitLaw invariants and open_loop entries.
    folios = sorted(db.list_folios_v2(limit=365), key=lambda f: str(f.get("id") or ""))
    event_project_cache: dict[str, str] = {}
    folio_days: list[str] = []
    folio_loop_norms: dict[str, set[str]] = {}

    for folio in folios:
        day = str(folio.get("id") or "").strip()[:10]
        if not day:
            continue
        folio_days.append(day)
        day_root = str(folio.get("bundleSha256") or "").strip()

        for tile in folio.get("tiles") or []:
            if not isinstance(tile, dict):
                continue
            law = str(tile.get("tacitLaw") or "").strip()
            if not law:
                continue
            ev_ids = [str(x).strip() for x in (tile.get("evidenceIds") or []) if str(x).strip()]
            tile_proj = _infer_tile_project(tile, ev_ids, event_project_cache, db)
            tile_id = str(tile.get("id") or "tile").strip()
            tile_ref = f"folio:{day}:{tile_id}"
            title = law[:120]

            existing, skip = _already_synced(
                store,
                kind="invariant",
                project=tile_proj,
                title=title,
                origin_ref=tile_ref,
                evidence_ids=ev_ids,
            )
            if skip:
                continue

            body_parts = [law]
            tile_title = str(tile.get("title") or "").strip()
            tile_outcome = str(tile.get("outcome") or "").strip()
            if tile_title:
                body_parts.append(f"Tile: {tile_title}")
            if tile_outcome:
                body_parts.append(f"Outcome: {tile_outcome}")
            body = "\n".join(body_parts)
            target_status = "active" if ev_ids else "candidate"
            target_conf = 0.7 if ev_ids else 0.5
            trigger_terms = extract_trigger_terms(title, body)

            item, action = store.create_or_merge_item(
                kind="invariant",
                title=title,
                body=body,
                project=tile_proj,
                trigger_terms=trigger_terms,
                status=target_status,
                confidence=target_conf,
                valid_from=day,
                origin="folio",
                origin_ref=tile_ref,
                evidence_ids=ev_ids,
                day_root=day_root,
                actor=actor,
                auto_promote=True,
            )
            if action == "created":
                created += 1
            else:
                merged += 1
                if ev_ids and existing is not None:
                    if item["status"] == "candidate":
                        store.transition_status(
                            item["item_id"],
                            "active",
                            actor=actor,
                            op="promote",
                            detail={"reason": "folio_evidence", "origin_ref": tile_ref},
                        )
                    if float(item["confidence"]) < 0.7:
                        store.update_item(
                            item["item_id"], {"confidence": 0.7}, actor=actor
                        )

        loop_texts = _extract_folio_loop_texts(folio)
        folio_loop_norms[day] = {normalize_title(t) for t in loop_texts if normalize_title(t)}
        loop_ref = f"folio:{day}:open_loop"
        for loop_text in loop_texts:
            title = loop_text[:120]
            _, skip = _already_synced(
                store,
                kind="open_loop",
                project="",
                title=title,
                origin_ref=loop_ref,
                evidence_ids=[],
            )
            if skip:
                continue
            _, action = store.create_or_merge_item(
                kind="open_loop",
                title=title,
                body=loop_text,
                project="",
                trigger_terms=extract_trigger_terms(title, loop_text),
                status="active",
                confidence=0.6,
                valid_from=day,
                origin="folio",
                origin_ref=loop_ref,
                day_root=day_root,
                actor=actor,
                auto_promote=True,
            )
            if action == "created":
                created += 1
            else:
                merged += 1

    # 3. Resolve completed or stale open loops.
    with db._lock, db._conn() as conn:
        done_rows = conn.execute(
            "SELECT day, text FROM daily_todos WHERE done = 1"
        ).fetchall()
    done_by_norm: dict[str, list[str]] = {}
    for dr in done_rows:
        norm = normalize_title(str(dr["text"] or ""))
        if not norm:
            continue
        done_by_norm.setdefault(norm, []).append(str(dr["day"] or "")[:10])

    active_loops: list[dict[str, Any]] = []
    cursor = ""
    while True:
        page = store.list_items(status="active", kind="open_loop", cursor=cursor, limit=200)
        active_loops.extend(page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break

    unique_days = sorted(set(folio_days))
    latest_3_days = unique_days[-3:] if len(unique_days) >= 3 else []
    latest_3_norms: set[str] = set()
    for d in latest_3_days:
        latest_3_norms.update(folio_loop_norms.get(d, set()))

    for loop_item in active_loops:
        norm_loop = normalize_title(loop_item["title"])
        if not norm_loop:
            continue
        valid_from = str(loop_item.get("valid_from") or "")[:10]
        done_days = done_by_norm.get(norm_loop, [])
        if any(not d or not valid_from or d >= valid_from for d in done_days):
            store.transition_status(
                loop_item["item_id"],
                "resolved",
                actor=actor,
                op="resolve",
                detail={"reason": "todo_completed"},
            )
            resolved += 1
            continue

        if loop_item.get("origin") == "folio" or str(loop_item.get("origin_ref") or "").startswith(
            "folio:"
        ):
            later_days = [d for d in unique_days if d > valid_from]
            if len(later_days) >= 3 and norm_loop not in latest_3_norms:
                store.transition_status(
                    loop_item["item_id"],
                    "resolved",
                    actor=actor,
                    op="resolve",
                    detail={
                        "reason": "absent_in_latest_3_folios",
                        "latest_folios": latest_3_days,
                    },
                )
                resolved += 1

    # 4. Scan trace_events metadata for knowledge_refs idempotently.
    raw_counted = db.get_meta(_REF_META_KEY, [])
    counted_events = set(raw_counted) if isinstance(raw_counted, list) else set()
    counted_dirty = False

    with db._lock, db._conn() as conn:
        ref_rows = conn.execute(
            "SELECT event_id, metadata_json FROM trace_events WHERE metadata_json LIKE '%knowledge_refs%'"
        ).fetchall()

    for rr in ref_rows:
        ev_id = str(rr["event_id"])
        if ev_id in counted_events:
            continue
        try:
            meta = json.loads(rr["metadata_json"]) if rr["metadata_json"] else {}
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            continue
        raw_refs = meta.get("knowledge_refs")
        if not isinstance(raw_refs, list):
            continue

        seen_in_event: set[str] = set()
        valid_ids: list[str] = []
        for entry in raw_refs:
            ref_id = ""
            if isinstance(entry, str):
                ref_id = entry.strip()
            elif isinstance(entry, dict):
                ref_id = str(entry.get("item_id") or entry.get("id") or "").strip()
            if ref_id and ref_id not in seen_in_event:
                seen_in_event.add(ref_id)
                valid_ids.append(ref_id)

        if not valid_ids:
            continue

        matched_any = False
        for ref_id in valid_ids:
            if store.get_item(ref_id, include_details=False) is not None:
                store.record_reference(ref_id)
                refs_added += 1
                matched_any = True
        if matched_any:
            counted_events.add(ev_id)
            counted_dirty = True

    if counted_dirty:
        db.set_meta(_REF_META_KEY, sorted(counted_events), _utc_now_iso())

    return {
        "created": created,
        "merged": merged,
        "resolved": resolved,
        "refs_added": refs_added,
    }
