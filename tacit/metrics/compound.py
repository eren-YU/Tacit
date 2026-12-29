"""Zero-network, zero-LLM compound metrics computed strictly from local SQLite tables."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from tacit.knowledge.project_key import normalize_project_key

if TYPE_CHECKING:
    from tacit.core.db import TacitDB

AI_AGENT_SOURCES: frozenset[str] = frozenset(
    {"agy", "codex", "claude_code", "deepseek_harness", "zcode"}
)

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_WEEK_RE = re.compile(r"^(\d{4})-W(\d{2})$", re.IGNORECASE)
_DELIM_RE = re.compile(r"[,，;；\n|]+")

_NON_INJECTION_DECISIONS = frozenset(
    {
        "skip",
        "skipped",
        "none",
        "empty",
        "no_match",
        "suppressed",
        "disabled",
        "paused",
        "error",
    }
)
_INJECTION_DECISIONS = frozenset(
    {"inject", "injected", "additionalcontext", "context", "hit"}
)
_HEALTH_STATUSES: tuple[str, ...] = (
    "candidate",
    "active",
    "superseded",
    "falsified",
    "resolved",
    "archived",
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _safe_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _parse_iso_dt(raw: str | None) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    if _DAY_RE.match(text):
        try:
            d = date.fromisoformat(text)
        except ValueError:
            return None
        return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        if len(text) >= 10 and _DAY_RE.match(text[:10]):
            try:
                d = date.fromisoformat(text[:10])
            except ValueError:
                return None
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_day(raw: str, *, field_name: str = "day") -> str:
    clean = (raw or "").strip()[:10]
    if not _DAY_RE.match(clean):
        raise ValueError(f"{field_name} must be YYYY-MM-DD, got {raw!r}")
    date.fromisoformat(clean)
    return clean


def _parse_trigger_terms(raw: str | None) -> list[str]:
    """Parse trigger terms from JSON list, delimited text, or whitespace tokens."""
    text = (raw or "").strip()
    if not text:
        return []

    candidates: list[str]
    if text.startswith("["):
        parsed = _safe_loads(text, None)
        if isinstance(parsed, list):
            candidates = [str(item) for item in parsed]
        else:
            candidates = _DELIM_RE.split(text)
    elif _DELIM_RE.search(text):
        candidates = _DELIM_RE.split(text)
    else:
        split_ws = text.split()
        candidates = split_ws if len(split_ws) > 1 else [text]

    seen: set[str] = set()
    terms: list[str] = []
    single_candidate = len(candidates) == 1
    for item in candidates:
        term = item.strip().lower()
        if not term:
            continue
        if not single_candidate and len(term) < 2:
            continue
        if term not in seen:
            seen.add(term)
            terms.append(term)
    return terms


def _episode_dead_end_texts(dead_ends_raw: str | None) -> list[str]:
    items = _safe_loads(dead_ends_raw, [])
    if not isinstance(items, list):
        return []
    texts: list[str] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        failure_signal = str(entry.get("failure_signal") or "").strip()
        hypothesis = str(entry.get("hypothesis") or "").strip()
        if failure_signal:
            texts.append(failure_signal.lower())
        if hypothesis:
            texts.append(hypothesis.lower())
    return texts


def _is_after_cutover(
    *,
    ep_day: str,
    ep_started_at: str,
    cutover: str,
    cutover_dt: datetime | None,
    cutover_is_date_only: bool,
) -> bool:
    if not cutover:
        return False
    if cutover_is_date_only:
        return ep_day >= cutover[:10]
    ep_dt = _parse_iso_dt(ep_started_at) or _parse_iso_dt(ep_day)
    if cutover_dt is not None and ep_dt is not None:
        return ep_dt >= cutover_dt
    return ep_day >= cutover[:10]


def _parse_item_ids(raw: str | None) -> list[str]:
    parsed = _safe_loads(raw, [])
    if not isinstance(parsed, list):
        return []
    return [str(x).strip() for x in parsed if str(x).strip()]


def _is_injected_row(row: sqlite3.Row) -> bool:
    decision = str(row["decision"] or "").strip().lower()
    if decision in _NON_INJECTION_DECISIONS:
        return False
    item_ids = _parse_item_ids(row["item_ids"])
    chars = int(row["chars"] or 0)
    return bool(item_ids) or chars > 0 or decision in _INJECTION_DECISIONS


def _parse_feedback(raw: str | None) -> dict[str, bool]:
    fb = _safe_loads(raw, {})
    if not isinstance(fb, dict):
        return {
            "referenced": False,
            "helpful": False,
            "not_applicable": False,
            "wrong": False,
        }
    verdict = str(
        fb.get("verdict")
        or fb.get("rating")
        or fb.get("label")
        or fb.get("outcome")
        or ""
    ).strip().lower()
    ref_count = fb.get("referenced_count")
    try:
        has_ref_count = int(ref_count) > 0 if ref_count is not None else False
    except (TypeError, ValueError):
        has_ref_count = False
    referenced = (
        bool(fb.get("referenced"))
        or str(fb.get("status") or "").strip().lower() == "referenced"
        or has_ref_count
    )
    helpful = verdict == "helpful" or fb.get("helpful") is True
    not_applicable = (
        verdict in {"not_applicable", "na", "irrelevant"}
        or fb.get("not_applicable") is True
    )
    wrong = (
        verdict in {"wrong", "harmful", "incorrect", "bad"}
        or fb.get("wrong") is True
    )
    return {
        "referenced": referenced,
        "helpful": helpful,
        "not_applicable": not_applicable,
        "wrong": wrong,
    }


def _safe_rate(numerator: int, denominator: int, *, clamp_unit: bool = False) -> float:
    if denominator <= 0:
        return 0.0
    ratio = numerator / denominator
    if clamp_unit:
        ratio = min(1.0, max(0.0, ratio))
    return round(ratio, 4)


def _count_ai_sessions(
    conn: sqlite3.Connection,
    *,
    start_day: str,
    end_day: str,
) -> int:
    sources = sorted(AI_AGENT_SOURCES)
    placeholders = ",".join("?" for _ in sources)
    rows = conn.execute(
        f"""
        SELECT source, thread_id, day, metadata_json
        FROM trace_events
        WHERE day >= ? AND day <= ? AND source IN ({placeholders})
        """,
        (start_day, end_day, *sources),
    ).fetchall()
    session_keys: set[str] = set()
    for row in rows:
        source = str(row["source"] or "").strip()
        thread_id = str(row["thread_id"] or "").strip()
        if not thread_id:
            meta = _safe_loads(row["metadata_json"], {})
            if isinstance(meta, dict):
                thread_id = str(meta.get("session_id") or "").strip()
        key = f"{source}:{thread_id}" if thread_id else f"{source}:{row['day']}"
        session_keys.add(key)
    return len(session_keys)


def _summarize_injection_rows(rows: list[sqlite3.Row]) -> dict[str, Any]:
    injections = 0
    sessions_with_injection: set[str] = set()
    referenced = 0
    helpful = 0
    not_applicable = 0
    wrong = 0
    injected_chars = 0
    latency_values: list[int] = []
    item_injections: dict[str, dict[str, Any]] = {}

    for row in rows:
        latency_values.append(int(row["latency_ms"] or 0))
        if not _is_injected_row(row):
            continue
        injections += 1
        injected_chars += int(row["chars"] or 0)
        session_id = str(row["session_id"] or "").strip()
        if session_id:
            sessions_with_injection.add(session_id)

        fb = _parse_feedback(row["feedback_json"])
        if fb["referenced"]:
            referenced += 1
        if fb["helpful"]:
            helpful += 1
        if fb["not_applicable"]:
            not_applicable += 1
        if fb["wrong"]:
            wrong += 1

        at = str(row["at"] or "").strip()
        log_id = int(row["id"])
        for item_id in _parse_item_ids(row["item_ids"]):
            entry = item_injections.setdefault(
                item_id,
                {
                    "first_injected_at": at,
                    "last_injected_at": at,
                    "injection_count": 0,
                    "injection_log_ids": [],
                    "session_ids": set(),
                },
            )
            entry["injection_count"] += 1
            entry["injection_log_ids"].append(log_id)
            if session_id:
                entry["session_ids"].add(session_id)
            if at and (not entry["first_injected_at"] or at < entry["first_injected_at"]):
                entry["first_injected_at"] = at
            if at and at > entry["last_injected_at"]:
                entry["last_injected_at"] = at

    feedback_total = helpful + not_applicable + wrong
    avg_latency_ms = round(sum(latency_values) / len(latency_values), 2) if latency_values else 0.0
    return {
        "injections": injections,
        "sessions_covered": len(sessions_with_injection),
        "referenced": referenced,
        "reference_rate": _safe_rate(referenced, injections),
        "helpful": helpful,
        "not_applicable": not_applicable,
        "wrong": wrong,
        "helpful_rate": _safe_rate(helpful, feedback_total),
        "injected_chars": injected_chars,
        "avg_latency_ms": avg_latency_ms,
        "item_injections": item_injections,
    }


def _count_knowledge_health(conn: sqlite3.Connection) -> dict[str, int]:
    counts: dict[str, int] = {status: 0 for status in _HEALTH_STATUSES}
    rows = conn.execute(
        "SELECT status, COUNT(*) AS c FROM knowledge_items GROUP BY status"
    ).fetchall()
    for row in rows:
        status = str(row["status"] or "").strip()
        if status in counts:
            counts[status] = int(row["c"])
        elif status:
            counts[status] = int(row["c"])
    counts["total"] = sum(v for k, v in counts.items() if k != "total")
    return counts


def parse_iso_week(week: str = "") -> tuple[str, str, str]:
    """Parse an ISO week string like ``"2026-W52"`` into ``(iso_week, start_day, end_day)``.

    Defaults to the current UTC ISO week when ``week`` is empty.
    """
    clean = (week or "").strip()
    if not clean:
        iso = _utc_now().date().isocalendar()
        year, week_num = int(iso.year), int(iso.week)
    else:
        match = _ISO_WEEK_RE.match(clean)
        if not match:
            raise ValueError(f"week must match YYYY-Www (e.g. '2026-W52'), got {week!r}")
        year = int(match.group(1))
        week_num = int(match.group(2))
    monday = date.fromisocalendar(year, week_num, 1)
    sunday = date.fromisocalendar(year, week_num, 7)
    return f"{year:04d}-W{week_num:02d}", monday.isoformat(), sunday.isoformat()


def _compute_recurrence_with_conn(
    conn: sqlite3.Connection,
    *,
    window_start: str = "",
    window_end: str = "",
    hook_enabled_at: str = "",
) -> dict[str, Any]:
    norm_start = _normalize_day(window_start, field_name="window_start") if window_start.strip() else ""
    norm_end = _normalize_day(window_end, field_name="window_end") if window_end.strip() else ""
    hook_cut = (hook_enabled_at or "").strip()
    hook_is_date_only = bool(_DAY_RE.match(hook_cut))
    hook_dt = _parse_iso_dt(hook_cut) if hook_cut else None

    dead_ends = conn.execute(
        """
        SELECT item_id, title, project, status, trigger_terms
        FROM knowledge_items
        WHERE kind = 'dead_end'
        ORDER BY recorded_at ASC, item_id ASC
        """
    ).fetchall()

    ep_clauses: list[str] = []
    ep_params: list[Any] = []
    if norm_start:
        ep_clauses.append("day >= ?")
        ep_params.append(norm_start)
    if norm_end:
        ep_clauses.append("day <= ?")
        ep_params.append(norm_end)
    ep_where = f"WHERE {' AND '.join(ep_clauses)}" if ep_clauses else ""
    episode_rows = conn.execute(
        f"""
        SELECT episode_id, day, project, started_at, dead_ends_json
        FROM intent_episodes
        {ep_where}
        ORDER BY started_at ASC, episode_id ASC
        """,
        ep_params,
    ).fetchall()

    parsed_episodes: list[tuple[str, str, str, str, list[str]]] = [
        (
            str(r["episode_id"]),
            str(r["day"] or ""),
            normalize_project_key(str(r["project"] or "")),
            str(r["started_at"] or ""),
            _episode_dead_end_texts(r["dead_ends_json"]),
        )
        for r in episode_rows
    ]

    total_recurrences = 0
    total_before = 0
    total_after = 0
    per_item: list[dict[str, Any]] = []

    for item in dead_ends:
        item_id = str(item["item_id"])
        item_project_raw = str(item["project"] or "")
        item_project_key = normalize_project_key(item_project_raw)
        terms = _parse_trigger_terms(item["trigger_terms"])

        item_total = 0
        item_before = 0
        item_after = 0
        matched_episode_ids: list[str] = []
        before_episode_ids: list[str] = []
        after_episode_ids: list[str] = []
        matched_terms: set[str] = set()
        last_recurrence_day = ""

        if terms:
            for ep_id, ep_day, ep_project_key, ep_started_at, texts in parsed_episodes:
                if not texts:
                    continue
                if item_project_key and ep_project_key and item_project_key != ep_project_key:
                    continue
                ep_hits = {
                    term for term in terms if any(term in txt for txt in texts)
                }
                if not ep_hits:
                    continue

                item_total += 1
                matched_episode_ids.append(ep_id)
                matched_terms.update(ep_hits)
                if ep_day > last_recurrence_day:
                    last_recurrence_day = ep_day

                is_after = _is_after_cutover(
                    ep_day=ep_day,
                    ep_started_at=ep_started_at,
                    cutover=hook_cut,
                    cutover_dt=hook_dt,
                    cutover_is_date_only=hook_is_date_only,
                )
                if is_after:
                    item_after += 1
                    after_episode_ids.append(ep_id)
                else:
                    item_before += 1
                    before_episode_ids.append(ep_id)

        total_recurrences += item_total
        total_before += item_before
        total_after += item_after

        per_item.append(
            {
                "item_id": item_id,
                "title": str(item["title"] or ""),
                "project": item_project_raw,
                "status": str(item["status"] or ""),
                "trigger_terms": terms,
                "total": item_total,
                "before_hooks": item_before,
                "after_hooks": item_after,
                "matched_episode_ids": matched_episode_ids,
                "before_episode_ids": before_episode_ids,
                "after_episode_ids": after_episode_ids,
                "matched_terms": sorted(matched_terms),
                "last_recurrence_day": last_recurrence_day,
            }
        )

    return {
        "window_start": norm_start,
        "window_end": norm_end,
        "hook_enabled_at": hook_cut,
        "dead_ends_checked": len(dead_ends),
        "episodes_checked": len(parsed_episodes),
        "total_recurrences": total_recurrences,
        "before_hooks": total_before,
        "after_hooks": total_after,
        "per_item": per_item,
    }


def compute_recurrence_stats(
    db: TacitDB,
    *,
    window_start: str = "",
    window_end: str = "",
    hook_enabled_at: str = "",
) -> dict[str, Any]:
    """Count dead-end recurrences across episodes in the given day window.

    For each ``dead_end`` knowledge item, checks episodes whose ``day`` falls in
    ``[window_start, window_end]`` and whose dead-end ``failure_signal`` or
    ``hypothesis`` contains any of the item's ``trigger_terms`` (case-insensitive).
    When ``hook_enabled_at`` is empty, all observed recurrences are counted under
    ``before_hooks`` so ``before_hooks + after_hooks == total_recurrences``.
    """
    with db._lock, db._conn() as conn:
        return _compute_recurrence_with_conn(
            conn,
            window_start=window_start,
            window_end=window_end,
            hook_enabled_at=hook_enabled_at,
        )


def _compute_skill_usage_with_conn(
    conn: sqlite3.Connection,
    *,
    days: int = 30,
    now_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    clean_days = max(1, int(days))
    ref_now = now_utc or _utc_now()
    cutoff_dt = ref_now - timedelta(days=clean_days)

    skill_rows = conn.execute(
        """
        SELECT slug, proposal_id, paths_json, content_digest, shipped_at
        FROM shipped_skills
        ORDER BY shipped_at DESC, slug ASC
        """
    ).fetchall()

    inv_rows = conn.execute(
        """
        SELECT occurred_at, metadata_json
        FROM trace_events
        WHERE kind = 'skill_invoked'
        """
    ).fetchall()

    total_by_slug: dict[str, int] = {}
    recent_by_slug: dict[str, int] = {}
    last_invoked_by_slug: dict[str, str] = {}
    last_invoked_dt_by_slug: dict[str, datetime] = {}

    for row in inv_rows:
        meta = _safe_loads(row["metadata_json"], {})
        if not isinstance(meta, dict):
            continue
        slug = str(meta.get("skill_slug") or "").strip()
        if not slug:
            continue
        total_by_slug[slug] = total_by_slug.get(slug, 0) + 1
        occ_raw = str(row["occurred_at"] or "").strip()
        occ_dt = _parse_iso_dt(occ_raw)
        if occ_dt is not None:
            if occ_dt >= cutoff_dt:
                recent_by_slug[slug] = recent_by_slug.get(slug, 0) + 1
            prev_dt = last_invoked_dt_by_slug.get(slug)
            if prev_dt is None or occ_dt > prev_dt:
                last_invoked_dt_by_slug[slug] = occ_dt
                last_invoked_by_slug[slug] = occ_raw
        elif occ_raw and occ_raw > last_invoked_by_slug.get(slug, ""):
            last_invoked_by_slug[slug] = occ_raw

    results: list[dict[str, Any]] = []
    for row in skill_rows:
        slug = str(row["slug"] or "").strip()
        shipped_at = str(row["shipped_at"] or "").strip()
        paths = _safe_loads(row["paths_json"], [])
        if not isinstance(paths, list):
            paths = []
        recent_count = recent_by_slug.get(slug, 0)
        total_count = total_by_slug.get(slug, 0)
        last_invoked_at = last_invoked_by_slug.get(slug, "")
        activity_dt = last_invoked_dt_by_slug.get(slug) or _parse_iso_dt(shipped_at)

        if activity_dt is None:
            days_since_last_use: int | None = None
            suggest_archive = recent_count == 0
        else:
            idle_seconds = max(0.0, (ref_now - activity_dt).total_seconds())
            days_since_last_use = int(idle_seconds // 86400.0)
            suggest_archive = recent_count == 0 and idle_seconds >= clean_days * 86400.0

        results.append(
            {
                "slug": slug,
                "proposal_id": str(row["proposal_id"] or ""),
                "paths": [str(p) for p in paths],
                "content_digest": str(row["content_digest"] or ""),
                "shipped_at": shipped_at,
                "invocations": recent_count,
                "invocations_total": total_count,
                "window_days": clean_days,
                "last_invoked_at": last_invoked_at,
                "days_since_last_use": days_since_last_use,
                "suggest_archive": suggest_archive,
            }
        )
    return results


def compute_skill_usage(db: TacitDB, *, days: int = 30) -> list[dict[str, Any]]:
    """Aggregate shipped skill invocations from ``trace_events`` and flag stale skills.

    Reads ``shipped_skills`` and counts ``trace_events`` where ``kind='skill_invoked'``
    and ``metadata.skill_slug == slug``. Sets ``suggest_archive=True`` when a skill has
    zero invocations in at least ``days`` days (measured from its last invocation, or
    ``shipped_at`` if never invoked).
    """
    with db._lock, db._conn() as conn:
        return _compute_skill_usage_with_conn(conn, days=days)


def compute_daily_metrics(db: TacitDB, day: str) -> dict[str, Any]:
    """Compute daily compound metrics for ``day`` (``YYYY-MM-DD``) and persist to ``metrics_daily``."""
    clean_day = _normalize_day(day, field_name="day")
    computed_at = _utc_now_iso()
    hook_enabled_at = str(db.get_meta("hooks_enabled_at", "") or "")

    with db._lock, db._conn() as conn:
        log_rows = conn.execute(
            """
            SELECT id, at, agent, session_id, event, project, item_ids,
                   chars, latency_ms, decision, feedback_json
            FROM injection_log
            WHERE substr(at, 1, 10) = ?
            ORDER BY at ASC, id ASC
            """,
            (clean_day,),
        ).fetchall()
        inj = _summarize_injection_rows(log_rows)
        total_ai_sessions = _count_ai_sessions(
            conn, start_day=clean_day, end_day=clean_day
        )
        coverage_rate = _safe_rate(
            inj["sessions_covered"], total_ai_sessions, clamp_unit=True
        )
        health = _count_knowledge_health(conn)
        skills = _compute_skill_usage_with_conn(conn, days=30)
        recurrences = _compute_recurrence_with_conn(
            conn,
            window_start=clean_day,
            window_end=clean_day,
            hook_enabled_at=hook_enabled_at,
        )

        payload: dict[str, Any] = {
            "day": clean_day,
            "injections": inj["injections"],
            "sessions_with_injection": inj["sessions_covered"],
            "total_ai_sessions": total_ai_sessions,
            "coverage_rate": coverage_rate,
            "referenced": inj["referenced"],
            "reference_rate": inj["reference_rate"],
            "helpful": inj["helpful"],
            "not_applicable": inj["not_applicable"],
            "wrong": inj["wrong"],
            "helpful_rate": inj["helpful_rate"],
            "injected_chars": inj["injected_chars"],
            "avg_latency_ms": inj["avg_latency_ms"],
            "knowledge_health": health,
            "skill_usage": {
                "total_shipped": len(skills),
                "invocations_30d": sum(int(s["invocations"]) for s in skills),
                "invocations_total": sum(int(s["invocations_total"]) for s in skills),
                "suggest_archive_count": sum(1 for s in skills if s["suggest_archive"]),
                "skills": skills,
            },
            "recurrences": recurrences,
            "computed_at": computed_at,
        }

        conn.execute(
            """
            INSERT OR REPLACE INTO metrics_daily (day, metrics_json, computed_at)
            VALUES (?, ?, ?)
            """,
            (clean_day, json.dumps(payload, ensure_ascii=False), computed_at),
        )
    return payload


def _build_weekly_recurrence_items(
    conn: sqlite3.Connection,
    *,
    start_day: str,
    end_day: str,
    item_injections: dict[str, dict[str, Any]],
    recurrence_stats: dict[str, Any],
) -> tuple[int, list[str], list[dict[str, Any]]]:
    rec_by_id: dict[str, dict[str, Any]] = {
        str(entry["item_id"]): entry for entry in recurrence_stats["per_item"]
    }

    ep_meta_rows = conn.execute(
        """
        SELECT episode_id, day, started_at
        FROM intent_episodes
        WHERE day >= ? AND day <= ?
        """,
        (start_day, end_day),
    ).fetchall()
    ep_meta: dict[str, tuple[str, str]] = {
        str(r["episode_id"]): (str(r["day"] or ""), str(r["started_at"] or ""))
        for r in ep_meta_rows
    }

    historical_by_id: dict[str, int] = {}
    if item_injections:
        hist_stats = _compute_recurrence_with_conn(
            conn,
            window_start="",
            window_end=(date.fromisoformat(start_day) - timedelta(days=1)).isoformat(),
            hook_enabled_at="",
        )
        historical_by_id = {
            str(entry["item_id"]): int(entry["total"]) for entry in hist_stats["per_item"]
        }

    avoided_item_ids: list[str] = []
    recurrence_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for item_id, inj_info in sorted(item_injections.items()):
        rec = rec_by_id.get(item_id)
        if rec is None:
            continue
        seen_ids.add(item_id)
        first_inj_at = str(inj_info["first_injected_at"] or "")
        first_inj_is_date = bool(_DAY_RE.match(first_inj_at))
        first_inj_dt = _parse_iso_dt(first_inj_at) if first_inj_at else None

        after_eps: list[str] = []
        before_eps: list[str] = []
        for ep_id in rec["matched_episode_ids"]:
            ep_day, ep_started = ep_meta.get(ep_id, ("", ""))
            is_after = _is_after_cutover(
                ep_day=ep_day,
                ep_started_at=ep_started,
                cutover=first_inj_at,
                cutover_dt=first_inj_dt,
                cutover_is_date_only=first_inj_is_date,
            )
            if is_after:
                after_eps.append(ep_id)
            else:
                before_eps.append(ep_id)

        avoided = len(after_eps) == 0
        if avoided:
            avoided_item_ids.append(item_id)
        hist_count = historical_by_id.get(item_id, 0)
        reason = (
            f"Injected {inj_info['injection_count']}x with 0 post-injection recurrences in {start_day}..{end_day}"
            + (f" (historical baseline: {hist_count})" if hist_count > 0 else "")
            if avoided
            else f"Recurred {len(after_eps)}x after first injection at {first_inj_at}"
        )

        recurrence_items.append(
            {
                "item_id": item_id,
                "title": rec["title"],
                "project": rec["project"],
                "status": rec["status"],
                "injected_count": int(inj_info["injection_count"]),
                "injection_log_ids": list(inj_info["injection_log_ids"]),
                "session_ids": sorted(inj_info["session_ids"]),
                "first_injected_at": first_inj_at,
                "recurrences_in_window": int(rec["total"]),
                "recurrences_before_injection": len(before_eps),
                "recurrences_after_injection": len(after_eps),
                "historical_recurrences": hist_count,
                "matched_episode_ids": list(rec["matched_episode_ids"]),
                "avoided": avoided,
                "reason": reason,
            }
        )

    for rec in recurrence_stats["per_item"]:
        item_id = str(rec["item_id"])
        if item_id in seen_ids or int(rec["total"]) == 0:
            continue
        recurrence_items.append(
            {
                "item_id": item_id,
                "title": rec["title"],
                "project": rec["project"],
                "status": rec["status"],
                "injected_count": 0,
                "injection_log_ids": [],
                "session_ids": [],
                "first_injected_at": "",
                "recurrences_in_window": int(rec["total"]),
                "recurrences_before_injection": int(rec["before_hooks"]),
                "recurrences_after_injection": int(rec["after_hooks"]),
                "historical_recurrences": historical_by_id.get(item_id, 0),
                "matched_episode_ids": list(rec["matched_episode_ids"]),
                "avoided": False,
                "reason": f"Recurred {rec['total']}x without injection in {start_day}..{end_day}",
            }
        )

    return len(avoided_item_ids), avoided_item_ids, recurrence_items


def compute_weekly_metrics(db: TacitDB, week: str = "") -> dict[str, Any]:
    """Compute ISO-weekly compound metrics (e.g. ``week="2026-W52"``).

    ``avoided_recurrences`` counts ``dead_end`` knowledge items that were actually
    injected in ``injection_log`` during the week and had zero matching episode
    recurrences after their first injection in that week. Every entry in
    ``recurrence_items`` carries ``item_id``, ``injection_log_ids``, and
    ``matched_episode_ids`` so UI links trace straight back to the underlying records.
    """
    iso_week, start_day, end_day = parse_iso_week(week)
    hook_enabled_at = str(db.get_meta("hooks_enabled_at", "") or "")

    with db._lock, db._conn() as conn:
        log_rows = conn.execute(
            """
            SELECT id, at, agent, session_id, event, project, item_ids,
                   chars, latency_ms, decision, feedback_json
            FROM injection_log
            WHERE substr(at, 1, 10) >= ? AND substr(at, 1, 10) <= ?
            ORDER BY at ASC, id ASC
            """,
            (start_day, end_day),
        ).fetchall()
        inj = _summarize_injection_rows(log_rows)
        total_sessions = _count_ai_sessions(conn, start_day=start_day, end_day=end_day)
        coverage_rate = _safe_rate(inj["sessions_covered"], total_sessions, clamp_unit=True)

        recurrence_stats = _compute_recurrence_with_conn(
            conn,
            window_start=start_day,
            window_end=end_day,
            hook_enabled_at=hook_enabled_at,
        )
        avoided_recurrences, avoided_item_ids, recurrence_items = _build_weekly_recurrence_items(
            conn,
            start_day=start_day,
            end_day=end_day,
            item_injections=inj["item_injections"],
            recurrence_stats=recurrence_stats,
        )

        new_invariants_row = conn.execute(
            """
            SELECT COUNT(*) AS c FROM knowledge_items
            WHERE kind = 'invariant'
              AND substr(recorded_at, 1, 10) >= ?
              AND substr(recorded_at, 1, 10) <= ?
            """,
            (start_day, end_day),
        ).fetchone()
        superseded_row = conn.execute(
            """
            SELECT COUNT(*) AS c FROM knowledge_items
            WHERE status = 'superseded'
              AND (
                (valid_to != '' AND substr(valid_to, 1, 10) >= ? AND substr(valid_to, 1, 10) <= ?)
                OR
                (valid_to = '' AND substr(updated_at, 1, 10) >= ? AND substr(updated_at, 1, 10) <= ?)
              )
            """,
            (start_day, end_day, start_day, end_day),
        ).fetchone()
        health = _count_knowledge_health(conn)
        skills = _compute_skill_usage_with_conn(conn, days=30)

    return {
        "week": iso_week,
        "start_day": start_day,
        "end_day": end_day,
        "injections": inj["injections"],
        "sessions_covered": inj["sessions_covered"],
        "total_sessions": total_sessions,
        "coverage_rate": coverage_rate,
        "referenced": inj["referenced"],
        "reference_rate": inj["reference_rate"],
        "helpful": inj["helpful"],
        "not_applicable": inj["not_applicable"],
        "wrong": inj["wrong"],
        "helpful_rate": inj["helpful_rate"],
        "avoided_recurrences": avoided_recurrences,
        "avoided_item_ids": avoided_item_ids,
        "total_recurrences": recurrence_stats["total_recurrences"],
        "recurrence_items": recurrence_items,
        "new_invariants": int(new_invariants_row["c"]) if new_invariants_row else 0,
        "candidates": health["candidate"],
        "active_total": health["active"],
        "superseded_this_week": int(superseded_row["c"]) if superseded_row else 0,
        "skills": skills,
    }


__all__ = [
    "AI_AGENT_SOURCES",
    "compute_daily_metrics",
    "compute_recurrence_stats",
    "compute_skill_usage",
    "compute_weekly_metrics",
    "parse_iso_week",
]
