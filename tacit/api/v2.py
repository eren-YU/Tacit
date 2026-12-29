"""FastAPI /api/v2 routes for Tacit standalone substrate, Folio editor/compiler, search, settings, and privacy."""

from __future__ import annotations

import asyncio
import calendar
import copy
import hashlib
import json
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from tacit import __version__ as _TACIT_VERSION
from tacit.api.events import HEARTBEAT_INTERVAL_SECONDS, event_bus, format_sse_event
from tacit.core.config import (
    DEFAULT_TRACKS,
    PrivacyExclusionWindow,
    TacitConfig,
    TrackConfigItem,
    build_v2_settings_dict,
    get_bundles_dir,
    get_inbox_dir,
    get_sources_path,
    is_masked_key,
    load_config,
    save_config,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import TraceEvent
from tacit.folio.compiler import FolioLLMCompiler, test_gateway_connection
from tacit.folio.schema import ApiKeyRequiredError
from tacit.hooks.ingest import ingest_injection_logs, record_injection_feedback
from tacit.hooks.installer import hooks_status, install_hooks, preview_injection, uninstall_hooks
from tacit.knowledge.semantic import SemanticIndex, is_semantic_available
from tacit.knowledge.store import KnowledgeStore
from tacit.ledger.seal import (
    compute_day_state,
    get_folio_revision_detail,
    get_folio_revisions,
    get_ledger_status,
    restore_folio_revision,
)
from tacit.ledger.verify import verify_ledger
from tacit.metrics.compound import compute_weekly_metrics
from tacit.scheduler.launchd import diagnose_environment
from tacit.security.guardrails import TZ, iso, make_event_id, parse_ts, redact
from tacit.substrate.bundler import SubstrateBundler
from tacit.substrate.discovery import detect_onboarding_environment
from tacit.substrate.plugins import dry_run_plugin, install_plugin_template, list_plugins

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_QUARTER_RE = re.compile(r"^(\d{4})-Q([1-4])$", re.IGNORECASE)
_ALLOWED_PROVIDERS = frozenset({"openai_compatible", "gemini_native", "anthropic_native", "local_cli", "offline"})
_CONFIG_DICT_SECTIONS = frozenset({"ledger", "hooks", "mcp", "embedding"})
_VALID_SEARCH_TYPES = frozenset({"memory", "folios", "events"})
_VALID_HOOK_EVENTS = frozenset({"session-start", "prompt", "pretool"})


class SubstrateScanRequest(BaseModel):
    days: int = Field(default=7, ge=1, le=365)
    rescan: bool = False


class CompileFoliosRequest(BaseModel):
    days: int = Field(default=8, ge=1, le=365)
    force: bool = False


class RewriteFolioRequest(BaseModel):
    instruction: str
    current_folio: dict[str, Any] | None = None


class CrystallizeRequest(BaseModel):
    days: int = Field(default=5, ge=1, le=365)
    start_day: str = ""
    end_day: str = ""
    force: bool = False


class GatewayUpdateRequest(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model_folio: str | None = None
    local_cli_command: str | None = None
    api_key: str | None = None
    timeout_seconds: int | None = None
    keep_existing: bool = True


class OnboardingCompleteRequest(BaseModel):
    workspace_parents: list[str] | None = None
    project_roots: list[str] | None = None
    git_author_name: str | None = None
    git_author_email: str | None = None
    enabled_collectors: list[str] | None = None
    install_plugin_templates: list[str] = Field(default_factory=list)
    gateway: dict[str, Any] | None = None
    skip_llm: bool = False
    scan_days: int = Field(default=7, ge=1, le=30)


class V2IncinerateRequest(BaseModel):
    start_day: str
    end_day: str
    add_exclusion: bool = False
    reason: str = ""


class CurateEventRequest(BaseModel):
    event_id: str
    action: Literal["star", "exclude", "rescue", "normal"]


class IngestRequest(BaseModel):
    text: str
    title: str = ""
    project: str = "general"
    tier: Literal["A", "B", "C"] = "B"
    kind: str = "user_note"
    day: str = ""
    occurred_at: str = ""
    source_ref: str = "manual:ingest"


class TodoCreateRequest(BaseModel):
    day: str = ""
    text: str
    project: str = ""


class TodoPatchRequest(BaseModel):
    done: bool | None = None


class InstallPluginTemplateRequest(BaseModel):
    template_id: str


class DryRunPluginRequest(BaseModel):
    days: int = Field(default=3, ge=1, le=30)


class RestoreFolioRequest(BaseModel):
    rev_id: str


class KnowledgeCreateRequest(BaseModel):
    kind: Literal["dead_end", "invariant", "decision", "open_loop"]
    title: str
    body: str = ""
    project: str = ""
    trigger_terms: str = ""
    status: Literal["candidate", "active", "superseded", "falsified", "resolved", "archived"] = "active"
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    valid_from: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    day_root: str = ""


class KnowledgePatchRequest(BaseModel):
    title: str | None = None
    body: str | None = None
    project: str | None = None
    trigger_terms: str | None = None
    status: Literal["candidate", "active", "superseded", "falsified", "resolved", "archived"] | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    valid_to: str | None = None
    superseded_by: str | None = None
    reason: str | None = None


class KnowledgeBatchRequest(BaseModel):
    ids: list[str]
    action: Literal["confirm", "reject", "archive", "falsify", "resolve"]


class HooksInstallRequest(BaseModel):
    agent: Literal["claude", "codex", "all"] = "claude"
    events: list[str] = Field(default_factory=lambda: ["session", "prompt"])
    dry_run: bool = False


class HooksUninstallRequest(BaseModel):
    agent: Literal["claude", "codex", "all"] = "all"


class InjectionFeedbackRequest(BaseModel):
    item_id: str
    verdict: Literal["helpful", "not_applicable", "outdated", "wrong"]
    note: str = ""


def _cfg_tz(cfg: TacitConfig) -> Any:
    try:
        return ZoneInfo(cfg.timezone)
    except Exception:
        return TZ


def _today_str(cfg: TacitConfig) -> str:
    return datetime.now(_cfg_tz(cfg)).strftime("%Y-%m-%d")


def _build_substrate_day_detail(
    db: TacitDB,
    clean_day: str,
    *,
    include_empty: bool = False,
) -> dict[str, Any]:
    day_dir = get_bundles_dir() / clean_day
    manifest = _read_json(day_dir / "manifest.json", None) or db.get_substrate_bundle(clean_day)
    filtered = _read_json(day_dir / "filtered.json", [])
    curation = db.get_day_curation(clean_day)
    todos = db.list_todos_for_day(clean_day, include_carryover=True)
    if not manifest:
        if not include_empty:
            raise HTTPException(status_code=404, detail=f"No substrate bundle found for {clean_day}")
        return {
            "manifest": None,
            "proofs": [],
            "decisions": [],
            "open_leads": [],
            "filtered": filtered if isinstance(filtered, list) else [],
            "curation": curation,
            "todos": todos,
            "coverage": _read_json(day_dir / "coverage.json", {}),
        }
    return {
        "manifest": manifest,
        "proofs": _read_json(day_dir / "proofs.json", []),
        "decisions": _read_json(day_dir / "decisions.json", []),
        "open_leads": _read_json(day_dir / "open_leads.json", []),
        "filtered": filtered if isinstance(filtered, list) else [],
        "curation": curation,
        "todos": todos,
        "coverage": _read_json(day_dir / "coverage.json", {}),
    }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _validate_day_param(day: str) -> str:
    clean = (day or "").strip()
    if not _DAY_RE.match(clean):
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_DAY", "message": f"Invalid YYYY-MM-DD date: {day!r}"},
        )
    return clean


def _get_transport(request: Request) -> Any:
    return getattr(request.app.state, "llm_transport", None)


def _dedupe_clean_list(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in items:
        cleaned = str(raw).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _apply_gateway_patch_dict(
    target_gw: dict[str, Any],
    gw_patch: dict[str, Any],
    existing_api_key: str,
) -> None:
    patch = dict(gw_patch)
    patch.pop("has_api_key", None)
    patch.pop("key_source", None)
    keep_existing = bool(patch.pop("keep_existing", True))

    if "provider" in patch and patch["provider"] is not None:
        if patch["provider"] not in _ALLOWED_PROVIDERS:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_GATEWAY", "message": f"Unsupported provider: {patch['provider']}"},
            )
        target_gw["provider"] = patch["provider"]
    if "base_url" in patch and patch["base_url"] is not None:
        b_url = str(patch["base_url"]).strip()
        if b_url:
            target_gw["base_url"] = b_url
    if "model_folio" in patch and patch["model_folio"] is not None:
        m_fol = str(patch["model_folio"]).strip()
        if m_fol:
            target_gw["model_folio"] = m_fol
    if "local_cli_command" in patch and patch["local_cli_command"] is not None:
        cli_cmd = str(patch["local_cli_command"]).strip()
        if cli_cmd:
            target_gw["local_cli_command"] = cli_cmd
    if "timeout_seconds" in patch and patch["timeout_seconds"] is not None:
        target_gw["timeout_seconds"] = int(patch["timeout_seconds"])
    if "api_key" in patch:
        incoming = "" if patch["api_key"] is None else str(patch["api_key"]).strip()
        if is_masked_key(incoming) or (not incoming and keep_existing):
            target_gw["api_key"] = existing_api_key
        else:
            target_gw["api_key"] = incoming


def _sync_scheduler(request: Request, cfg: TacitConfig) -> None:
    sched = getattr(request.app.state, "scheduler", None)
    if sched is not None and hasattr(sched, "update_config"):
        sched.update_config(cfg)


def _deep_merge_dict(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in patch.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dict(merged[key], val)
        else:
            merged[key] = val
    return merged


def _validate_optional_day(day: str) -> str:
    clean = (day or "").strip()
    if not clean:
        return ""
    return _validate_day_param(clean)


def _load_day_ledger_states(db: TacitDB, cfg: TacitConfig) -> dict[str, str]:
    today_str = datetime.now(timezone.utc).date().isoformat()
    day_states: dict[str, str] = {}
    with db._lock, db._conn() as conn:
        rev_rows = conn.execute(
            "SELECT day, state FROM bundle_revisions ORDER BY created_at ASC, rowid ASC"
        ).fetchall()
        for r in rev_rows:
            day_states[str(r["day"])] = str(r["state"])
        bundle_days = [
            str(r[0])
            for r in conn.execute("SELECT DISTINCT day FROM substrate_bundles").fetchall()
        ]
    for d in bundle_days:
        if d not in day_states:
            day_states[d] = compute_day_state(d, today_str, cfg.ledger.seal_after_days, "")
    return day_states


def _enrich_folio_records(
    db: TacitDB,
    folios: list[dict[str, Any]],
    *,
    ledger_states: dict[str, str] | None = None,
    resolve_evidence_events: bool = False,
    cfg: TacitConfig | None = None,
) -> list[dict[str, Any]]:
    if not folios:
        return []
    eff_cfg = cfg if cfg is not None else load_config()
    states = ledger_states if ledger_states is not None else _load_day_ledger_states(db, eff_cfg)
    today_str = datetime.now(timezone.utc).date().isoformat()
    days = [str(f.get("id") or "").strip()[:10] for f in folios if f.get("id")]

    head_by_day: dict[str, str] = {}
    evidence_by_rev: dict[str, dict[str, Any]] = {}
    if days:
        unique_days = list(dict.fromkeys(days))
        with db._lock, db._conn() as conn:
            for i in range(0, len(unique_days), 400):
                chunk = unique_days[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                f_rows = conn.execute(
                    f"SELECT day, head_rev FROM folios_v2 WHERE day IN ({ph})",
                    chunk,
                ).fetchall()
                for r in f_rows:
                    head_by_day[str(r["day"])] = str(r["head_rev"] or "")

                missing_days = [d for d in chunk if not head_by_day.get(d)]
                if missing_days:
                    mph = ",".join("?" for _ in missing_days)
                    r_rows = conn.execute(
                        f"""
                        SELECT day, rev_id, evidence_json
                        FROM folio_revisions
                        WHERE day IN ({mph})
                        ORDER BY created_at ASC, rowid ASC
                        """,
                        missing_days,
                    ).fetchall()
                    for rr in r_rows:
                        d_key = str(rr["day"])
                        rev_id = str(rr["rev_id"] or "")
                        head_by_day[d_key] = rev_id
                        try:
                            parsed = json.loads(rr["evidence_json"] or "{}")
                        except Exception:
                            parsed = {}
                        if isinstance(parsed, dict):
                            evidence_by_rev[rev_id] = parsed

            revs = list(dict.fromkeys(v for v in head_by_day.values() if v and v not in evidence_by_rev))
            for i in range(0, len(revs), 400):
                chunk = revs[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                rev_rows = conn.execute(
                    f"SELECT rev_id, evidence_json FROM folio_revisions WHERE rev_id IN ({ph})",
                    chunk,
                ).fetchall()
                for rr in rev_rows:
                    try:
                        parsed = json.loads(rr["evidence_json"] or "{}")
                    except Exception:
                        parsed = {}
                    if isinstance(parsed, dict):
                        evidence_by_rev[str(rr["rev_id"])] = parsed

    enriched: list[dict[str, Any]] = []
    for raw_folio in folios:
        item = dict(raw_folio)
        day = str(item.get("id") or "").strip()[:10]
        head_rev = str(item.get("headRev") or head_by_day.get(day) or "")
        ledger_state = str(
            item.get("ledgerState")
            or states.get(day)
            or (compute_day_state(day, today_str, eff_cfg.ledger.seal_after_days, "") if day else "open")
        )

        tiles = [t for t in (item.get("tiles") or []) if isinstance(t, dict)]
        ev_ids: list[str] = []
        seen_ev: set[str] = set()
        tiles_with_ev = 0
        for tile in tiles:
            raw_ids = tile.get("evidenceIds") or []
            if isinstance(raw_ids, list) and any(str(x).strip() for x in raw_ids):
                tiles_with_ev += 1
            for raw_id in raw_ids if isinstance(raw_ids, list) else []:
                eid = str(raw_id or "").strip()
                if eid and eid not in seen_ev:
                    seen_ev.add(eid)
                    ev_ids.append(eid)

        base_ev = dict(evidence_by_rev.get(head_rev) or {})
        if isinstance(item.get("evidence"), dict):
            base_ev = {**base_ev, **item["evidence"]}
        base_ev.setdefault("total_tiles", len(tiles))
        base_ev.setdefault("tiles_with_evidence", tiles_with_ev)
        base_ev.setdefault(
            "coverage",
            round(tiles_with_ev / len(tiles), 3) if tiles else 0.0,
        )
        base_ev.setdefault("evidence_ids", ev_ids)

        if resolve_evidence_events and ev_ids:
            found_events = db.get_events_by_ids(ev_ids)
            found_set = {ev.event_id for ev in found_events}
            base_ev["resolved_ids"] = [eid for eid in ev_ids if eid in found_set]
            base_ev["unresolved_ids"] = [eid for eid in ev_ids if eid not in found_set]
            base_ev["events"] = [ev.model_dump() for ev in found_events]

        item["headRev"] = head_rev
        item["ledgerState"] = ledger_state
        item["evidence"] = base_ev
        enriched.append(item)
    return enriched


def _enrich_single_folio(db: TacitDB, folio: dict[str, Any], *, cfg: TacitConfig | None = None) -> dict[str, Any]:
    return _enrich_folio_records(db, [folio], resolve_evidence_events=True, cfg=cfg)[0]


def _search_events(
    db: TacitDB,
    query: str,
    *,
    since_day: str = "",
    limit: int = 20,
) -> list[dict[str, Any]]:
    clean = (query or "").strip()
    if not clean:
        return []
    cap = max(1, min(200, int(limit or 20)))
    tokens = [tok for tok in clean.replace('"', " ").split() if tok]
    rows: list[sqlite3.Row] = []
    used_fts = False

    with db._lock, db._conn() as conn:
        if tokens and all(len(tok) >= 3 for tok in tokens):
            fts_query = " ".join(f'"{tok}"' for tok in tokens)
            since_clause = "AND e.day >= ?" if since_day else ""
            params: list[Any] = [fts_query]
            if since_day:
                params.append(since_day)
            params.append(cap)
            try:
                rows = list(
                    conn.execute(
                        f"""
                        SELECT e.event_id, e.source, e.kind, e.day, e.occurred_at, e.project,
                               e.title, e.excerpt, e.source_ref, e.is_error,
                               bm25(trace_events_fts) AS rank
                        FROM trace_events_fts f
                        JOIN trace_events e ON e.event_id = f.event_id
                        WHERE trace_events_fts MATCH ? {since_clause}
                        ORDER BY rank, e.occurred_at DESC
                        LIMIT ?
                        """,
                        params,
                    ).fetchall()
                )
                used_fts = bool(rows)
            except sqlite3.OperationalError:
                used_fts = False
                rows = []

        if not used_fts:
            clauses: list[str] = []
            like_params: list[Any] = []
            if since_day:
                clauses.append("day >= ?")
                like_params.append(since_day)
            for tok in tokens or [clean]:
                pat = f"%{tok}%"
                clauses.append(
                    "(title LIKE ? OR excerpt LIKE ? OR project LIKE ? OR source_ref LIKE ?)"
                )
                like_params.extend([pat, pat, pat, pat])
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            like_params.append(cap)
            rows = list(
                conn.execute(
                    f"""
                    SELECT event_id, source, kind, day, occurred_at, project,
                           title, excerpt, source_ref, is_error, 0.5 AS rank
                    FROM trace_events
                    {where_sql}
                    ORDER BY occurred_at DESC
                    LIMIT ?
                    """,
                    like_params,
                ).fetchall()
            )

    out: list[dict[str, Any]] = []
    for r in rows:
        rank_val = r["rank"]
        out.append(
            {
                "event_id": str(r["event_id"]),
                "source": str(r["source"]),
                "kind": str(r["kind"]),
                "day": str(r["day"]),
                "occurred_at": str(r["occurred_at"]),
                "project": str(r["project"] or ""),
                "title": str(r["title"] or f"{r['source']} · {r['project'] or 'trace'}"),
                "snippet": str(r["excerpt"] or "")[:240],
                "source_ref": str(r["source_ref"] or ""),
                "is_error": bool(r["is_error"]),
                "score": float(abs(rank_val)) if rank_val is not None else 0.5,
            }
        )
    return out


def _collect_used_tracks(db: TacitDB, cfg: TacitConfig, *, since_day: str = "") -> list[dict[str, Any]]:
    configured_tracks = (
        [t.model_dump() for t in cfg.tracks]
        if cfg.tracks
        else [TrackConfigItem.model_validate(t).model_dump() for t in DEFAULT_TRACKS]
    )
    cfg_map = {str(t["key"]).upper(): t for t in configured_tracks}
    stats: dict[str, dict[str, Any]] = {}

    def _bump(raw_key: Any, *, day: str, bucket: str) -> None:
        key = str(raw_key or "").strip().upper()
        if not key:
            return
        entry = stats.get(key)
        if entry is None:
            meta = cfg_map.get(key)
            entry = {
                "key": key,
                "label": str(meta["label"]) if meta else key,
                "zh": str(meta["zh"]) if meta else key,
                "color": str(meta["color"]) if meta else "var(--c-eng)",
                "soft": str(meta["soft"]) if meta else "var(--c-eng-soft)",
                "configured": meta is not None,
                "tile_count": 0,
                "folio_days": set(),
                "bundle_days": set(),
                "last_day": "",
            }
            stats[key] = entry
        if bucket == "tile":
            entry["tile_count"] += 1
            if day:
                entry["folio_days"].add(day)
        elif bucket == "bundle":
            if day:
                entry["bundle_days"].add(day)
        if day and day > entry["last_day"]:
            entry["last_day"] = day

    clauses = ["day >= ?"] if since_day else []
    params: list[Any] = [since_day] if since_day else []
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with db._lock, db._conn() as conn:
        f_rows = conn.execute(
            f"SELECT day, folio_json FROM folios_v2 {where_sql} ORDER BY day DESC",
            params,
        ).fetchall()
        b_rows = conn.execute(
            f"SELECT day, manifest_json FROM substrate_bundles {where_sql} ORDER BY day DESC",
            params,
        ).fetchall()

    for r in f_rows:
        day = str(r["day"] or "")
        try:
            folio = json.loads(r["folio_json"] or "{}")
        except Exception:
            continue
        if not isinstance(folio, dict):
            continue
        for tile in folio.get("tiles") or []:
            if isinstance(tile, dict):
                _bump(tile.get("track"), day=day, bucket="tile")
        for seg in folio.get("spectrum") or []:
            if isinstance(seg, (list, tuple)) and len(seg) >= 3:
                _bump(seg[2], day=day, bucket="bundle")

    for r in b_rows:
        day = str(r["day"] or "")
        try:
            manifest = json.loads(r["manifest_json"] or "{}")
        except Exception:
            continue
        if not isinstance(manifest, dict):
            continue
        for seg in manifest.get("spectrum") or []:
            if isinstance(seg, (list, tuple)) and len(seg) >= 3:
                _bump(seg[2], day=day, bucket="bundle")

    out: list[dict[str, Any]] = []
    for entry in stats.values():
        folio_count = len(entry["folio_days"])
        bundle_count = len(entry["bundle_days"])
        total_count = int(entry["tile_count"]) + bundle_count
        out.append(
            {
                "key": entry["key"],
                "label": entry["label"],
                "zh": entry["zh"],
                "color": entry["color"],
                "soft": entry["soft"],
                "configured": entry["configured"],
                "count": total_count,
                "tile_count": int(entry["tile_count"]),
                "folio_count": folio_count,
                "bundle_count": bundle_count,
                "last_day": entry["last_day"],
            }
        )
    out.sort(key=lambda item: (-item["count"], item["key"]))
    return out


def _resolve_knowledge_summaries(db: TacitDB, item_ids: list[str]) -> dict[str, dict[str, Any]]:
    unique_ids = list(dict.fromkeys(str(i).strip() for i in item_ids if str(i).strip()))
    if not unique_ids:
        return {}
    found: dict[str, dict[str, Any]] = {}
    with db._lock, db._conn() as conn:
        for i in range(0, len(unique_ids), 400):
            chunk = unique_ids[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"""
                SELECT item_id, title, kind, status, project
                FROM knowledge_items
                WHERE item_id IN ({ph})
                """,
                chunk,
            ).fetchall()
            for r in rows:
                iid = str(r["item_id"])
                found[iid] = {
                    "item_id": iid,
                    "title": str(r["title"]),
                    "kind": str(r["kind"]),
                    "status": str(r["status"]),
                    "project": str(r["project"] or ""),
                    "missing": False,
                }
    for iid in unique_ids:
        if iid not in found:
            found[iid] = {
                "item_id": iid,
                "title": iid,
                "kind": "",
                "status": "",
                "project": "",
                "missing": True,
            }
    return found


def _parse_period_window(period: str, anchor: str, tz: Any) -> tuple[str, str, str, str]:
    clean_period = (period or "").strip().lower()
    if clean_period not in {"month", "quarter"}:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_PERIOD", "message": "period must be 'month' or 'quarter'."},
        )
    raw_anchor = (anchor or "").strip()
    today = datetime.now(tz).date()

    if clean_period == "month":
        if not raw_anchor:
            year, month = today.year, today.month
        elif _MONTH_RE.match(raw_anchor):
            m = _MONTH_RE.match(raw_anchor)
            assert m is not None
            year, month = int(m.group(1)), int(m.group(2))
        elif _DAY_RE.match(raw_anchor):
            try:
                parsed = date.fromisoformat(raw_anchor)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_ANCHOR", "message": f"Invalid anchor date: {anchor!r}"},
                ) from exc
            year, month = parsed.year, parsed.month
        else:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_ANCHOR", "message": f"Invalid month anchor: {anchor!r}"},
            )
        if not (1 <= month <= 12):
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_ANCHOR", "message": f"Month out of range: {anchor!r}"},
            )
        last_dom = calendar.monthrange(year, month)[1]
        start_day = f"{year:04d}-{month:02d}-01"
        end_day = f"{year:04d}-{month:02d}-{last_dom:02d}"
        label = f"{year:04d}-{month:02d}"
        return label, start_day, end_day, label

    if not raw_anchor:
        year = today.year
        quarter = ((today.month - 1) // 3) + 1
    elif _QUARTER_RE.match(raw_anchor):
        qm = _QUARTER_RE.match(raw_anchor)
        assert qm is not None
        year, quarter = int(qm.group(1)), int(qm.group(2))
    elif _MONTH_RE.match(raw_anchor):
        mm = _MONTH_RE.match(raw_anchor)
        assert mm is not None
        year = int(mm.group(1))
        month = int(mm.group(2))
        if not (1 <= month <= 12):
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_ANCHOR", "message": f"Month out of range: {anchor!r}"},
            )
        quarter = ((month - 1) // 3) + 1
    elif _DAY_RE.match(raw_anchor):
        try:
            parsed = date.fromisoformat(raw_anchor)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_ANCHOR", "message": f"Invalid anchor date: {anchor!r}"},
            ) from exc
        year = parsed.year
        quarter = ((parsed.month - 1) // 3) + 1
    else:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_ANCHOR", "message": f"Invalid quarter anchor: {anchor!r}"},
        )
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 2
    last_dom = calendar.monthrange(year, end_month)[1]
    start_day = f"{year:04d}-{start_month:02d}-01"
    end_day = f"{year:04d}-{end_month:02d}-{last_dom:02d}"
    label = f"{year:04d}-Q{quarter}"
    return label, start_day, end_day, label


def create_v2_router(db: TacitDB) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["folio-v2"])

    @router.get("/events")
    async def stream_v2_events(request: Request) -> StreamingResponse:
        async def event_stream() -> AsyncIterator[str]:
            async with event_bus.subscribe() as queue:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(
                            queue.get(),
                            timeout=HEARTBEAT_INTERVAL_SECONDS,
                        )
                    except asyncio.TimeoutError:
                        yield format_sse_event("heartbeat", {})
                        continue
                    event_name = str(msg.get("event") or "message")
                    raw_data = msg.get("data")
                    payload = dict(raw_data) if isinstance(raw_data, dict) else {"value": raw_data}
                    if msg.get("at") and "at" not in payload:
                        payload["at"] = msg["at"]
                    yield format_sse_event(event_name, payload)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.get("/state")
    async def get_v2_state() -> dict[str, Any]:
        cfg = load_config()
        bundles = db.list_substrate_bundles(limit=365)
        raw_folios = db.list_folios_v2(limit=365)
        ledger_info = get_ledger_status(db, cfg.ledger)
        ledger_states = dict(ledger_info.get("states") or {})
        folios = _enrich_folio_records(
            db,
            raw_folios,
            ledger_states=ledger_states,
            resolve_evidence_events=False,
            cfg=cfg,
        )
        sources = _read_json(get_sources_path(), {})
        inbox_dir = get_inbox_dir()
        settings_dict = build_v2_settings_dict(cfg)
        k_candidates = KnowledgeStore(db).count_candidates()
        sem_info = is_semantic_available(cfg)
        hook_info = hooks_status(db=db)
        agents = hook_info.get("agents") or {}
        hooks_installed = any(
            isinstance(info, dict) and bool(info.get("installed"))
            for info in agents.values()
        )
        return {
            "version": _TACIT_VERSION,
            "mode": "standalone_substrate",
            "folios": folios,
            "bundles": bundles,
            "tracks": settings_dict["tracks"],
            "settings": settings_dict,
            "sources": {
                "active_roots": sources.get("active_roots", []),
                "auto_discovered_roots": sources.get("auto_discovered_roots", []),
                "configured_roots": sources.get("configured_roots", list(cfg.project_roots)),
                "updated_at": sources.get("updated_at", ""),
                "inbox_dir": str(inbox_dir),
                "sources_file": str(get_sources_path()),
            },
            "gateway": settings_dict["gateway"],
            "onboarding_completed": cfg.onboarding_completed,
            "silent_filter_enabled": cfg.silent_filter_enabled,
            "exclude_self_repo": cfg.exclude_self_repo,
            "last_substrate_scan_at": db.get_meta("last_substrate_scan_at", ""),
            "ledger": ledger_states,
            "knowledge_candidates": int(k_candidates),
            "semantic_enabled": bool(sem_info.get("enabled")),
            "hooks_installed": hooks_installed,
        }

    @router.get("/substrate/{day}")
    async def get_substrate_day(
        day: str,
        include_empty: bool = Query(default=False),
    ) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        return _build_substrate_day_detail(db, clean_day, include_empty=include_empty)

    @router.post("/substrate/{day}/curate")
    async def curate_substrate_event(
        day: str,
        req: CurateEventRequest,
    ) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        event_id = req.event_id.strip()
        if not event_id:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_CURATION", "message": "event_id must not be empty."},
            )
        try:
            db.set_event_curation(clean_day, event_id, req.action, _utc_now_iso())
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_CURATION", "message": str(exc)},
            ) from exc
        cfg = load_config()
        bundler = SubstrateBundler(db=db, config=cfg)
        await asyncio.to_thread(bundler.refresh_single_day_bundle, clean_day)
        event_bus.publish(
            "substrate.updated",
            {"day": clean_day, "action": req.action, "event_id": event_id},
        )
        return _build_substrate_day_detail(db, clean_day, include_empty=True)

    @router.post("/substrate/scan")
    async def scan_substrate(req: SubstrateScanRequest) -> dict[str, Any]:
        cfg = load_config()
        bundler = SubstrateBundler(db=db, config=cfg)
        result = await asyncio.to_thread(bundler.build_bundles, days=req.days, rescan=req.rescan)
        event_bus.publish(
            "substrate.updated",
            {
                "days": req.days,
                "rescan": req.rescan,
                "bundles_built": result.get("bundles_built", 0),
                "clean_events": result.get("clean_events", 0),
            },
        )
        return result

    @router.get("/folios/{day}/preview")
    async def preview_folio_day(day: str) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        cfg = load_config()
        compiler = FolioLLMCompiler(db=db, config=cfg)
        return compiler.preview_day_payload(clean_day)

    @router.post("/ingest")
    async def ingest_note(req: IngestRequest) -> dict[str, Any]:
        raw_text = (req.text or "").strip()
        if not raw_text:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_INGEST", "message": "text must not be empty."},
            )
        cfg = load_config()
        tz = _cfg_tz(cfg)
        now_dt = datetime.now(tz)

        if req.occurred_at.strip():
            try:
                ev_dt = parse_ts(req.occurred_at.strip(), fallback_tz=tz).astimezone(tz)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_TIMESTAMP", "message": str(exc)},
                ) from exc
        else:
            ev_dt = now_dt

        if req.day.strip():
            ev_day = _validate_day_param(req.day)
            if not req.occurred_at.strip() and ev_day != now_dt.strftime("%Y-%m-%d"):
                parsed_day = datetime.strptime(ev_day, "%Y-%m-%d")
                ev_dt = now_dt.replace(year=parsed_day.year, month=parsed_day.month, day=parsed_day.day)
        else:
            ev_day = ev_dt.strftime("%Y-%m-%d")

        occ_iso = iso(ev_dt)
        clean_text = redact(raw_text)[:4000]
        first_line = clean_text.splitlines()[0] if clean_text else ""
        clean_title = redact(req.title.strip() or first_line[:80])[:160]
        clean_project = (req.project or "").strip() or "general"
        clean_kind = (req.kind or "").strip() or "user_note"
        clean_ref = redact((req.source_ref or "").strip() or "manual:ingest")[:240]
        event_id = make_event_id("ingest", f"{occ_iso}:{uuid4().hex[:8]}", clean_kind, clean_text)

        ev = TraceEvent(
            event_id=event_id,
            source="ingest",
            kind=clean_kind,
            occurred_at=occ_iso,
            day=ev_day,
            thread_id=f"ingest:{ev_day}",
            project=clean_project,
            cwd="",
            title=clean_title,
            role="user",
            excerpt=clean_text,
            source_ref=clean_ref,
            time_basis="event_timestamp",
            is_error=False,
            truncated=len(raw_text) > 4000,
            metadata={"tier": req.tier, "manual_ingest": True},
        )
        db.upsert_events([ev])
        bundler = SubstrateBundler(db=db, config=cfg)
        manifest = await asyncio.to_thread(bundler.refresh_single_day_bundle, ev.day)
        event_bus.publish(
            "substrate.updated",
            {"day": ev.day, "event_id": ev.event_id, "source": "ingest"},
        )
        return {"ok": True, "event": ev.model_dump(), "manifest": manifest}

    @router.get("/todos")
    async def get_todos(day: str = Query(default="")) -> dict[str, Any]:
        cfg = load_config()
        target_day = _validate_day_param(day) if day.strip() else _today_str(cfg)
        return db.list_todos_for_day(target_day, include_carryover=True)

    @router.post("/todos")
    async def create_todo(req: TodoCreateRequest) -> dict[str, Any]:
        clean_text = redact((req.text or "").strip())
        if not clean_text:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_TODO", "message": "Todo text must not be empty."},
            )
        cfg = load_config()
        target_day = _validate_day_param(req.day) if req.day.strip() else _today_str(cfg)
        item = db.add_daily_todo(target_day, clean_text, project=req.project.strip(), source="manual")
        event_bus.publish(
            "todo.changed",
            {"action": "created", "day": target_day, "todo_id": item["todo_id"]},
        )
        return {"todo": item, **item}

    @router.patch("/todos/{todo_id}")
    async def update_todo(todo_id: str, req: TodoPatchRequest) -> dict[str, Any]:
        item = db.toggle_daily_todo(todo_id.strip(), done=req.done)
        if item is None:
            raise HTTPException(status_code=404, detail={"code": "TODO_NOT_FOUND", "message": f"Todo not found: {todo_id}"})
        event_bus.publish(
            "todo.changed",
            {"action": "updated", "day": item["day"], "todo_id": item["todo_id"], "done": item["done"]},
        )
        return {"todo": item, **item}

    @router.delete("/todos/{todo_id}")
    async def delete_todo(todo_id: str) -> dict[str, Any]:
        clean_id = todo_id.strip()
        deleted = db.delete_daily_todo(clean_id)
        if not deleted:
            raise HTTPException(status_code=404, detail={"code": "TODO_NOT_FOUND", "message": f"Todo not found: {todo_id}"})
        event_bus.publish(
            "todo.changed",
            {"action": "deleted", "todo_id": clean_id},
        )
        return {"ok": True, "deleted": True, "todo_id": clean_id}

    @router.get("/plugins")
    async def get_plugins() -> dict[str, Any]:
        cfg = load_config()
        return list_plugins(cfg)

    @router.post("/plugins/install-template")
    async def install_template(req: InstallPluginTemplateRequest) -> dict[str, Any]:
        try:
            installed = install_plugin_template(req.template_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_TEMPLATE", "message": str(exc)},
            ) from exc
        listing = list_plugins(load_config())
        return {**installed, "id": installed["plugin_id"], "plugins": listing["plugins"]}

    @router.post("/plugins/{plugin_id}/dry-run")
    async def dry_run_plugin_route(
        plugin_id: str,
        req: DryRunPluginRequest | None = None,
    ) -> dict[str, Any]:
        cfg = load_config()
        days = int(req.days) if req is not None else 3
        return await asyncio.to_thread(dry_run_plugin, plugin_id.strip(), cfg, days=days)

    @router.get("/folios/search")
    async def search_folios(
        q: str = Query(default=""),
        month: str = Query(default=""),
        track: str = Query(default=""),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        hits = db.search_folios_v2(query=q, month=month, track=track, limit=limit)
        return {"hits": hits, "count": len(hits)}

    @router.post("/folios/compile")
    async def compile_folios(req: CompileFoliosRequest, request: Request) -> dict[str, Any]:
        cfg = load_config()
        compiler = FolioLLMCompiler(db=db, config=cfg, transport=_get_transport(request))
        try:
            folios = await compiler.compile_days(days=req.days, force=req.force)
        except ApiKeyRequiredError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail={"code": "COMPILE_FAILED", "message": str(exc)}) from exc
        enriched = _enrich_folio_records(
            db,
            [f.model_dump() for f in folios],
            resolve_evidence_events=False,
            cfg=cfg,
        )
        if enriched:
            event_bus.publish(
                "folio.updated",
                {"days": [f.get("id", "") for f in enriched], "count": len(enriched)},
            )
        return {"folios": enriched, "count": len(enriched)}

    @router.post("/folios/{day}/compile")
    async def compile_single_day(
        day: str,
        request: Request,
        req: CompileFoliosRequest | None = None,
    ) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        cfg = load_config()
        compiler = FolioLLMCompiler(db=db, config=cfg, transport=_get_transport(request))
        force = bool(req.force) if req is not None else False
        try:
            folio = await compiler.compile_day(clean_day, force=force)
        except ApiKeyRequiredError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail={"code": "BUNDLE_MISSING", "message": str(exc)}) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail={"code": "COMPILE_FAILED", "message": str(exc)}) from exc
        enriched = _enrich_single_folio(db, folio.model_dump(), cfg=cfg)
        event_bus.publish(
            "folio.updated",
            {"day": clean_day, "headRev": enriched.get("headRev", "")},
        )
        return {"folio": enriched}

    @router.get("/folios/{day}/revisions")
    async def list_folio_revisions_route(day: str) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        revisions = await asyncio.to_thread(get_folio_revisions, db, clean_day)
        return {"day": clean_day, "revisions": revisions}

    @router.get("/folios/{day}/revisions/{rev}")
    async def get_folio_revision_route(day: str, rev: str) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        clean_rev = (rev or "").strip()
        if not clean_rev:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_REVISION", "message": "rev must not be empty."},
            )
        detail = await asyncio.to_thread(get_folio_revision_detail, db, clean_day, clean_rev)
        if detail is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "REVISION_NOT_FOUND", "message": f"Revision not found: {clean_day}@{clean_rev}"},
            )
        return {"day": clean_day, "revision": detail}

    @router.post("/folios/{day}/restore")
    async def restore_folio_route(day: str, req: RestoreFolioRequest) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        clean_rev = (req.rev_id or "").strip()
        if not clean_rev:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_REVISION", "message": "rev_id must not be empty."},
            )
        cfg = load_config()
        try:
            restored = await asyncio.to_thread(
                restore_folio_revision, db, clean_day, clean_rev, cfg=cfg.ledger
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=404,
                detail={"code": "REVISION_NOT_FOUND", "message": str(exc)},
            ) from exc
        enriched = _enrich_single_folio(db, restored["folio"], cfg=cfg)
        event_bus.publish(
            "folio.updated",
            {
                "day": clean_day,
                "headRev": enriched.get("headRev", ""),
                "restoredFrom": restored["restored_from"],
            },
        )
        return {
            "day": clean_day,
            "rev_id": restored["rev_id"],
            "restored_from": restored["restored_from"],
            "folio": enriched,
        }

    @router.get("/folios/{day}")
    async def get_folio_day(day: str) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        raw = db.get_folio_v2(clean_day)
        if raw is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "FOLIO_NOT_FOUND", "message": f"No folio found for {clean_day}"},
            )
        cfg = load_config()
        enriched = _enrich_single_folio(db, raw, cfg=cfg)
        return {"folio": enriched}

    @router.put("/folios/{day}")
    async def update_folio_day(
        day: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        cfg = load_config()
        compiler = FolioLLMCompiler(db=db, config=cfg)
        try:
            saved = compiler.save_manual_folio(clean_day, payload)
        except (ValidationError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_FOLIO", "message": str(exc)},
            ) from exc
        enriched = _enrich_single_folio(db, saved.model_dump(), cfg=cfg)
        event_bus.publish(
            "folio.updated",
            {"day": clean_day, "headRev": enriched.get("headRev", ""), "userEdited": True},
        )
        return {"folio": enriched}

    @router.post("/folios/{day}/rewrite")
    async def rewrite_folio_day(
        day: str,
        req: RewriteFolioRequest,
        request: Request,
    ) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        cfg = load_config()
        compiler = FolioLLMCompiler(db=db, config=cfg, transport=_get_transport(request))
        try:
            folio = await compiler.rewrite_day(
                clean_day,
                req.instruction,
                current_folio=req.current_folio,
            )
        except ApiKeyRequiredError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "INVALID_REWRITE", "message": str(exc)}) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail={"code": "FOLIO_NOT_FOUND", "message": str(exc)}) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail={"code": "REWRITE_FAILED", "message": str(exc)}) from exc
        enriched = _enrich_single_folio(db, folio.model_dump(), cfg=cfg)
        event_bus.publish(
            "folio.updated",
            {"day": clean_day, "headRev": enriched.get("headRev", ""), "rewrite": True},
        )
        return {"folio": enriched}

    @router.get("/ledger/status")
    async def ledger_status_route() -> dict[str, Any]:
        cfg = load_config()
        return await asyncio.to_thread(get_ledger_status, db, cfg.ledger)

    @router.get("/ledger/verify")
    async def ledger_verify_route(
        day: str = Query(default=""),
        all: bool = Query(default=False),
        deep: bool = Query(default=False),
    ) -> dict[str, Any]:
        clean_day = _validate_optional_day(day)
        cfg = load_config()
        return await asyncio.to_thread(
            verify_ledger,
            db,
            day=clean_day or None,
            verify_all=bool(all),
            deep=bool(deep),
            cfg=cfg.ledger,
        )

    @router.get("/knowledge")
    async def list_knowledge_route(
        status: str = Query(default=""),
        kind: str = Query(default=""),
        project: str = Query(default=""),
        q: str = Query(default=""),
        cursor: str = Query(default=""),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        store = KnowledgeStore(db)
        return await asyncio.to_thread(
            store.list_items,
            status=status,
            kind=kind,
            project=project,
            q=q,
            cursor=cursor,
            limit=limit,
        )

    @router.get("/knowledge/timeline")
    async def knowledge_timeline_route(
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        store = KnowledgeStore(db)
        entries = await asyncio.to_thread(store.get_timeline, limit=limit)
        return {"items": entries, "count": len(entries)}

    @router.post("/knowledge")
    async def create_knowledge_route(req: KnowledgeCreateRequest) -> dict[str, Any]:
        clean_title = (req.title or "").strip()
        if not clean_title:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_KNOWLEDGE", "message": "title must not be empty."},
            )
        clean_valid_from = _validate_optional_day(req.valid_from)
        store = KnowledgeStore(db)
        try:
            item, action = await asyncio.to_thread(
                store.create_or_merge_item,
                kind=req.kind,
                title=clean_title,
                body=req.body,
                project=req.project,
                trigger_terms=req.trigger_terms,
                status=req.status,
                confidence=req.confidence,
                valid_from=clean_valid_from,
                origin="user",
                evidence_ids=req.evidence_ids,
                day_root=req.day_root,
                actor="user",
                auto_promote=False,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_KNOWLEDGE", "message": str(exc)},
            ) from exc
        event_bus.publish(
            "knowledge.changed",
            {
                "action": action,
                "item_id": item["item_id"],
                "status": item["status"],
                "kind": item["kind"],
            },
        )
        return {"item": item, "action": action}

    @router.post("/knowledge/batch")
    async def batch_knowledge_route(req: KnowledgeBatchRequest) -> dict[str, Any]:
        store = KnowledgeStore(db)
        try:
            result = await asyncio.to_thread(
                store.batch_action, req.ids, req.action, actor="user"
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_BATCH_ACTION", "message": str(exc)},
            ) from exc
        if result["count"] > 0:
            event_bus.publish(
                "knowledge.changed",
                {
                    "action": req.action,
                    "ids": result["updated"],
                    "status": result["status"],
                    "count": result["count"],
                },
            )
        return result

    @router.get("/knowledge/{item_id}")
    async def get_knowledge_item_route(item_id: str) -> dict[str, Any]:
        clean_id = (item_id or "").strip()
        store = KnowledgeStore(db)
        item = await asyncio.to_thread(store.get_item, clean_id, include_details=True)
        if item is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "KNOWLEDGE_NOT_FOUND", "message": f"Knowledge item not found: {clean_id}"},
            )
        item["relations"] = {
            "superseded_by": item.get("superseded_by_item"),
            "supersedes": item.get("superseded_items") or [],
        }
        return {"item": item}

    @router.patch("/knowledge/{item_id}")
    async def patch_knowledge_item_route(
        item_id: str,
        req: KnowledgePatchRequest,
    ) -> dict[str, Any]:
        clean_id = (item_id or "").strip()
        store = KnowledgeStore(db)
        existing = await asyncio.to_thread(store.get_item, clean_id, include_details=False)
        if existing is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "KNOWLEDGE_NOT_FOUND", "message": f"Knowledge item not found: {clean_id}"},
            )

        raw_patch = req.model_dump(exclude_unset=True)
        new_status = raw_patch.pop("status", None)
        reason = str(raw_patch.pop("reason", "") or "").strip()
        sup_by = raw_patch.pop("superseded_by", None)

        if raw_patch.get("valid_to"):
            _validate_day_param(str(raw_patch["valid_to"]))

        try:
            field_patch = {k: v for k, v in raw_patch.items() if v is not None}
            if sup_by is not None and new_status != "superseded":
                field_patch["superseded_by"] = sup_by
            updated = existing
            if field_patch:
                res = await asyncio.to_thread(store.update_item, clean_id, field_patch, actor="user")
                if res is not None:
                    updated = res
            if new_status == "superseded" and sup_by:
                res = await asyncio.to_thread(
                    store.supersede_item,
                    clean_id,
                    str(sup_by),
                    reason=reason,
                    actor="user",
                )
                if res is not None:
                    updated = res
            elif new_status is not None and new_status != updated["status"]:
                detail_obj = {"reason": reason} if reason else None
                res = await asyncio.to_thread(
                    store.transition_status,
                    clean_id,
                    str(new_status),
                    actor="user",
                    detail=detail_obj,
                )
                if res is not None:
                    updated = res
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_KNOWLEDGE_PATCH", "message": str(exc)},
            ) from exc

        event_bus.publish(
            "knowledge.changed",
            {
                "action": "updated",
                "item_id": updated["item_id"],
                "status": updated["status"],
                "kind": updated["kind"],
            },
        )
        return {"item": updated}

    @router.post("/knowledge/{item_id}/revert-supersede")
    async def revert_supersede_route(item_id: str) -> dict[str, Any]:
        clean_id = (item_id or "").strip()
        store = KnowledgeStore(db)
        updated = await asyncio.to_thread(store.revert_supersede, clean_id, actor="user")
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "KNOWLEDGE_NOT_FOUND", "message": f"Knowledge item not found: {clean_id}"},
            )
        event_bus.publish(
            "knowledge.changed",
            {
                "action": "revert_supersede",
                "item_id": updated["item_id"],
                "status": updated["status"],
                "kind": updated["kind"],
            },
        )
        return {"item": updated}

    @router.get("/search")
    async def unified_search_route(
        q: str = Query(default=""),
        types: str = Query(default=""),
        since: str = Query(default=""),
        track: str = Query(default=""),
        limit: int = Query(default=20, ge=1, le=200),
    ) -> dict[str, Any]:
        clean_q = (q or "").strip()
        since_day = _validate_optional_day(since)
        clean_track = (track or "").strip().upper()
        requested_types = (
            {t.strip().lower() for t in types.split(",") if t.strip()} & _VALID_SEARCH_TYPES
            if types.strip()
            else set(_VALID_SEARCH_TYPES)
        )
        cfg = load_config()
        sem_info = is_semantic_available(cfg)
        semantic_enabled = bool(sem_info.get("enabled"))
        semantic_reason = str(sem_info.get("reason") or "")

        if not clean_q:
            return {
                "query": "",
                "memory": [],
                "folios": [],
                "events": [],
                "semantic_enabled": semantic_enabled,
                "semantic_reason": semantic_reason,
            }

        memory_hits: list[dict[str, Any]] = []
        folio_hits: list[dict[str, Any]] = []
        event_hits: list[dict[str, Any]] = []

        if "memory" in requested_types:
            store = KnowledgeStore(db)
            mem_page = await asyncio.to_thread(
                store.list_items,
                q=clean_q,
                limit=min(200, limit * 2 if (since_day or semantic_enabled) else limit),
            )
            by_id: dict[str, dict[str, Any]] = {}
            fts_ids: list[str] = []
            for item in mem_page["items"]:
                if since_day:
                    item_day = str(item.get("valid_from") or item.get("recorded_at") or "")[:10]
                    upd_day = str(item.get("updated_at") or "")[:10]
                    if item_day < since_day and upd_day < since_day:
                        continue
                iid = str(item["item_id"])
                by_id[iid] = item
                fts_ids.append(iid)

            if semantic_enabled:
                sem_idx = SemanticIndex(db, cfg)
                fused = await asyncio.to_thread(
                    sem_idx.hybrid_search, clean_q, fts_ids, limit=limit * 2
                )
                fts_set = set(fts_ids)
                for iid, score in fused:
                    if len(memory_hits) >= limit:
                        break
                    item_obj = by_id.get(iid)
                    if item_obj is None:
                        loaded = await asyncio.to_thread(
                            store.get_item, iid, include_details=False
                        )
                        if loaded is None:
                            continue
                        if since_day:
                            item_day = str(loaded.get("valid_from") or loaded.get("recorded_at") or "")[:10]
                            upd_day = str(loaded.get("updated_at") or "")[:10]
                            if item_day < since_day and upd_day < since_day:
                                continue
                        item_obj = loaded
                    memory_hits.append(
                        {
                            **item_obj,
                            "score": round(float(score), 6),
                            "match_mode": "hybrid" if iid not in fts_set else "fts+rrf",
                        }
                    )
            else:
                for iid in fts_ids[:limit]:
                    memory_hits.append({**by_id[iid], "match_mode": "fts"})

        if "folios" in requested_types:
            raw_folios = db.search_folios_v2(
                query=clean_q,
                track=clean_track,
                limit=min(500, limit * 3 if since_day else limit),
            )
            for hit in raw_folios:
                if since_day and str(hit.get("day") or "") < since_day:
                    continue
                folio_hits.append(hit)
                if len(folio_hits) >= limit:
                    break

        if "events" in requested_types:
            event_hits = await asyncio.to_thread(
                _search_events, db, clean_q, since_day=since_day, limit=limit
            )

        return {
            "query": clean_q,
            "memory": memory_hits,
            "folios": folio_hits,
            "events": event_hits,
            "semantic_enabled": semantic_enabled,
            "semantic_reason": semantic_reason,
        }

    @router.get("/tracks/used")
    async def used_tracks_route(
        since: str = Query(default=""),
    ) -> dict[str, Any]:
        since_day = _validate_optional_day(since)
        cfg = load_config()
        tracks = await asyncio.to_thread(_collect_used_tracks, db, cfg, since_day=since_day)
        return {"tracks": tracks, "count": len(tracks), "since": since_day}

    @router.get("/hooks/status")
    async def hooks_status_route() -> dict[str, Any]:
        return await asyncio.to_thread(hooks_status, db=db)

    @router.post("/hooks/install")
    async def hooks_install_route(req: HooksInstallRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                install_hooks,
                agent=req.agent,
                events=req.events,
                dry_run=req.dry_run,
            )
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "HOOK_INSTALL_FAILED", "message": str(exc)},
            ) from exc

    @router.post("/hooks/uninstall")
    async def hooks_uninstall_route(req: HooksUninstallRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(uninstall_hooks, agent=req.agent)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "HOOK_UNINSTALL_FAILED", "message": str(exc)},
            ) from exc

    @router.get("/hooks/preview")
    async def hooks_preview_route(
        project: str = Query(default=""),
        event: str = Query(default="session-start"),
        prompt: str = Query(default=""),
    ) -> dict[str, Any]:
        clean_event = (event or "session-start").strip().lower()
        if clean_event not in _VALID_HOOK_EVENTS:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "INVALID_HOOK_EVENT",
                    "message": f"Unsupported hook event: {event!r}",
                },
            )
        return await asyncio.to_thread(
            preview_injection,
            project=project,
            event=clean_event,
            prompt=prompt,
        )

    @router.get("/injections")
    async def list_injections_route(
        day: str = Query(default=""),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        clean_day = _validate_optional_day(day)
        ingested = await asyncio.to_thread(ingest_injection_logs, db)
        if ingested > 0:
            event_bus.publish("injection.logged", {"count": ingested})

        clauses = ["substr(at, 1, 10) = ?"] if clean_day else []
        params: list[Any] = [clean_day] if clean_day else []
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        with db._lock, db._conn() as conn:
            rows = conn.execute(
                f"""
                SELECT id, at, agent, session_id, event, project, item_ids,
                       chars, latency_ms, decision, feedback_json
                FROM injection_log
                {where_sql}
                ORDER BY at DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

        all_item_ids: list[str] = []
        parsed_rows: list[tuple[sqlite3.Row, list[str], dict[str, Any]]] = []
        for r in rows:
            try:
                raw_ids = json.loads(r["item_ids"] or "[]")
                item_ids = [str(x) for x in raw_ids if x] if isinstance(raw_ids, list) else []
            except Exception:
                item_ids = []
            try:
                fb = json.loads(r["feedback_json"] or "{}")
                feedback = fb if isinstance(fb, dict) else {}
            except Exception:
                feedback = {}
            all_item_ids.extend(item_ids)
            parsed_rows.append((r, item_ids, feedback))

        items_by_id = _resolve_knowledge_summaries(db, all_item_ids)
        records: list[dict[str, Any]] = []
        sessions_map: dict[str, dict[str, Any]] = {}

        for r, item_ids, feedback in parsed_rows:
            resolved_items = [items_by_id[iid] for iid in item_ids if iid in items_by_id]
            rec = {
                "id": int(r["id"]),
                "at": str(r["at"]),
                "agent": str(r["agent"]),
                "session_id": str(r["session_id"]),
                "event": str(r["event"]),
                "project": str(r["project"] or ""),
                "item_ids": item_ids,
                "items": resolved_items,
                "chars": int(r["chars"] or 0),
                "latency_ms": int(r["latency_ms"] or 0),
                "decision": str(r["decision"] or ""),
                "feedback": feedback,
            }
            records.append(rec)
            sess_key = rec["session_id"] or f"anon-{rec['id']}"
            grp = sessions_map.get(sess_key)
            if grp is None:
                grp = {
                    "session_id": rec["session_id"],
                    "agent": rec["agent"],
                    "project": rec["project"],
                    "first_at": rec["at"],
                    "last_at": rec["at"],
                    "count": 0,
                    "injections": [],
                }
                sessions_map[sess_key] = grp
            grp["count"] += 1
            if rec["at"] < grp["first_at"]:
                grp["first_at"] = rec["at"]
            if rec["at"] > grp["last_at"]:
                grp["last_at"] = rec["at"]
            grp["injections"].append(rec)

        return {
            "day": clean_day,
            "ingested": ingested,
            "count": len(records),
            "injections": records,
            "sessions": list(sessions_map.values()),
            "items_by_id": items_by_id,
        }

    @router.post("/injections/{injection_id}/feedback")
    async def injection_feedback_route(
        injection_id: int,
        req: InjectionFeedbackRequest,
    ) -> dict[str, Any]:
        clean_item_id = (req.item_id or "").strip()
        if not clean_item_id:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_FEEDBACK", "message": "item_id must not be empty."},
            )
        try:
            updated = await asyncio.to_thread(
                record_injection_feedback,
                db,
                injection_id,
                clean_item_id,
                req.verdict,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_FEEDBACK", "message": str(exc)},
            ) from exc
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "INJECTION_NOT_FOUND",
                    "message": f"Injection record not found: {injection_id}",
                },
            )
        clean_note = (req.note or "").strip()
        if clean_note:
            fb = dict(updated.get("feedback") or {})
            entry = dict(fb.get(clean_item_id) or {})
            entry["note"] = clean_note
            fb[clean_item_id] = entry
            with db._lock, db._conn() as conn:
                conn.execute(
                    "UPDATE injection_log SET feedback_json = ? WHERE id = ?",
                    (json.dumps(fb, ensure_ascii=False), int(injection_id)),
                )
            updated["feedback"] = fb
        event_bus.publish(
            "knowledge.changed",
            {
                "action": "feedback",
                "item_id": clean_item_id,
                "verdict": req.verdict,
                "injection_id": injection_id,
            },
        )
        return {"injection": updated}

    @router.get("/metrics/weekly")
    async def weekly_metrics_route(
        week: str = Query(default=""),
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(compute_weekly_metrics, db, week=week)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_WEEK", "message": str(exc)},
            ) from exc

    @router.get("/laws")
    async def list_laws(
        q: str = Query(default=""),
        track: str = Query(default=""),
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, Any]:
        laws = db.list_tacit_laws_v2(query=q, track=track, limit=limit)
        return {"laws": laws, "count": len(laws)}

    @router.get("/crystallize")
    async def get_cached_crystallize_v2(
        days: int = 8,
        start_day: str = "",
        end_day: str = "",
    ) -> dict[str, Any]:
        cfg = load_config()
        compiler = FolioLLMCompiler(db=db, config=cfg)
        report = compiler.get_cached_crystallization(
            days=max(1, min(365, days)),
            start_day=start_day,
            end_day=end_day,
        )
        return {"cached": report.model_dump() if report else None}

    @router.get("/crystallize/period")
    async def get_crystallize_period_v2(
        period: str = Query(default="month"),
        anchor: str = Query(default=""),
    ) -> dict[str, Any]:
        cfg = load_config()
        clean_period = (period or "").strip().lower()
        normalized_anchor, start_day, end_day, label = _parse_period_window(
            clean_period, anchor, _cfg_tz(cfg)
        )
        compiler = FolioLLMCompiler(db=db, config=cfg)
        folios = db.list_folios_v2(limit=365, start_day=start_day, end_day=end_day)
        cached: dict[str, Any] | None = None
        if folios:
            head_pairs = sorted(
                (str(f.get("id") or ""), str(f.get("headRev") or f.get("bundleSha256") or ""))
                for f in folios
            )
            head_digest = hashlib.sha256(
                json.dumps(head_pairs, ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
            cache_key = f"crystal_period:{clean_period}:{start_day}:{end_day}:{head_digest}"
            cached = db.get_crystallization_v2(cache_key)
        if cached is None:
            report = compiler.get_cached_crystallization(start_day=start_day, end_day=end_day)
            cached = report.model_dump() if report else None
        summaries = [
            {
                "day": str(f.get("id") or ""),
                "headline": str(f.get("headline") or ""),
                "dayThesis": str(f.get("dayThesis") or ""),
                "tileCount": len(f.get("tiles") or []),
                "tracks": list(
                    dict.fromkeys(
                        str(t.get("track") or "").strip().upper()
                        for t in (f.get("tiles") or [])
                        if isinstance(t, dict) and str(t.get("track") or "").strip()
                    )
                ),
            }
            for f in folios
        ]
        return {
            "period": clean_period,
            "anchor": normalized_anchor,
            "start_day": start_day,
            "end_day": end_day,
            "label": label,
            "folio_count": len(summaries),
            "available_days": [s["day"] for s in summaries if s["day"]],
            "folios": summaries,
            "cached": cached,
        }

    @router.post("/crystallize")
    async def crystallize_v2(req: CrystallizeRequest, request: Request) -> dict[str, Any]:
        s_day = (req.start_day or "").strip()
        e_day = (req.end_day or "").strip()
        if (s_day or e_day) and not (s_day and e_day):
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_RANGE", "message": "Both start_day and end_day must be provided together."},
            )
        if s_day and e_day:
            _validate_day_param(s_day)
            _validate_day_param(e_day)
            if s_day > e_day:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_RANGE", "message": "start_day must be <= end_day."},
                )

        cfg = load_config()
        compiler = FolioLLMCompiler(db=db, config=cfg, transport=_get_transport(request))
        try:
            report = await compiler.crystallize(
                days=req.days,
                start_day=s_day,
                end_day=e_day,
                force=req.force,
            )
        except ApiKeyRequiredError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail={"code": "CRYSTALLIZE_FAILED", "message": str(exc)}) from exc
        return report.model_dump()

    @router.get("/settings")
    async def get_v2_settings() -> dict[str, Any]:
        cfg = load_config()
        settings_dict = build_v2_settings_dict(cfg)
        return {"settings": settings_dict, "gateway": settings_dict["gateway"]}

    @router.put("/settings")
    async def update_v2_settings(
        request: Request,
        patch: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_SETTINGS", "message": "Settings payload must be a JSON object."},
            )

        existing_cfg = load_config()
        merged = existing_cfg.model_dump()
        clean_patch = copy.deepcopy(patch)

        if "tracks" in clean_patch and clean_patch["tracks"] is not None:
            raw_tracks = clean_patch["tracks"]
            if not isinstance(raw_tracks, list) or len(raw_tracks) == 0:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_TRACKS", "message": "tracks must be a non-empty list."},
                )
            normalized_tracks: list[dict[str, Any]] = []
            for item in raw_tracks:
                if not isinstance(item, dict):
                    raise HTTPException(
                        status_code=400,
                        detail={"code": "INVALID_TRACKS", "message": "Each track entry must be an object."},
                    )
                key = str(item.get("key") or "").strip().upper()
                if not key:
                    raise HTTPException(
                        status_code=400,
                        detail={"code": "INVALID_TRACKS", "message": "Each track must have a non-empty key."},
                    )
                label = str(item.get("label") or key).strip() or key
                zh = str(item.get("zh") or label).strip() or label
                normalized_tracks.append(
                    {
                        "key": key,
                        "label": label,
                        "zh": zh,
                        "color": str(item.get("color") or "var(--c-eng)"),
                        "soft": str(item.get("soft") or "var(--c-eng-soft)"),
                        "keywords": [str(k).strip() for k in (item.get("keywords") or []) if str(k).strip()],
                    }
                )
            clean_patch["tracks"] = normalized_tracks

        gw_patch = clean_patch.pop("gateway", None)
        if isinstance(gw_patch, dict):
            _apply_gateway_patch_dict(merged["gateway"], gw_patch, existing_cfg.gateway.api_key)

        for key, val in clean_patch.items():
            if key in merged and val is not None:
                if key in _CONFIG_DICT_SECTIONS:
                    if not isinstance(val, dict):
                        raise HTTPException(
                            status_code=400,
                            detail={
                                "code": "INVALID_SETTINGS",
                                "message": f"{key} must be a JSON object.",
                            },
                        )
                    base_section = merged.get(key) if isinstance(merged.get(key), dict) else {}
                    merged[key] = _deep_merge_dict(base_section, val)
                elif key in {"enabled_collectors", "disabled_plugins"} and isinstance(val, list):
                    merged[key] = [str(item).strip() for item in val if str(item).strip()]
                elif key == "custom_compile_prompt":
                    merged[key] = str(val)
                else:
                    merged[key] = val

        try:
            updated_cfg = TacitConfig.model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_SETTINGS", "message": str(exc)},
            ) from exc

        save_config(updated_cfg)
        _sync_scheduler(request, updated_cfg)
        settings_dict = build_v2_settings_dict(updated_cfg)
        return {"settings": settings_dict, "gateway": settings_dict["gateway"]}

    @router.get("/onboarding/detect")
    async def detect_onboarding() -> dict[str, Any]:
        cfg = load_config()
        return await asyncio.to_thread(detect_onboarding_environment, cfg)

    @router.post("/onboarding/complete")
    async def complete_onboarding(req: OnboardingCompleteRequest, request: Request) -> dict[str, Any]:
        cfg = load_config()
        merged = cfg.model_dump()

        if req.workspace_parents is not None:
            merged["workspace_parents"] = _dedupe_clean_list(req.workspace_parents)
        if req.project_roots is not None:
            merged["project_roots"] = _dedupe_clean_list(req.project_roots)

        author_name = (req.git_author_name or "").strip()
        if author_name and author_name not in merged["git_author_names"]:
            merged["git_author_names"] = [*merged["git_author_names"], author_name]

        author_email = (req.git_author_email or "").strip()
        existing_emails_low = {str(e).strip().lower() for e in merged["git_author_emails"]}
        if author_email and author_email.lower() not in existing_emails_low:
            merged["git_author_emails"] = [*merged["git_author_emails"], author_email]

        if req.enabled_collectors is not None:
            merged["enabled_collectors"] = _dedupe_clean_list(req.enabled_collectors)

        templates_to_install = _dedupe_clean_list(req.install_plugin_templates)
        if templates_to_install:
            if "plugins" not in merged["enabled_collectors"]:
                merged["enabled_collectors"] = [*merged["enabled_collectors"], "plugins"]
            disabled_set = [str(p).strip() for p in merged.get("disabled_plugins", []) if str(p).strip()]
            for tpl_id in templates_to_install:
                try:
                    installed = install_plugin_template(tpl_id)
                except ValueError as exc:
                    raise HTTPException(
                        status_code=400,
                        detail={"code": "INVALID_TEMPLATE", "message": str(exc)},
                    ) from exc
                plugin_id = str(installed["plugin_id"]).strip()
                disabled_set = [p for p in disabled_set if p != plugin_id]
            merged["disabled_plugins"] = disabled_set

        if not req.skip_llm and isinstance(req.gateway, dict):
            _apply_gateway_patch_dict(merged["gateway"], req.gateway, cfg.gateway.api_key)

        merged["onboarding_completed"] = True
        try:
            updated_cfg = TacitConfig.model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_SETTINGS", "message": str(exc)},
            ) from exc

        save_config(updated_cfg)
        _sync_scheduler(request, updated_cfg)

        bundler = SubstrateBundler(db=db, config=updated_cfg)
        res = await asyncio.to_thread(bundler.build_bundles, days=req.scan_days, rescan=True)
        settings_dict = build_v2_settings_dict(updated_cfg)
        return {
            "ok": True,
            "onboarding_completed": True,
            "scan_summary": {
                "clean_events": res["clean_events"],
                "bundles_built": res["bundles_built"],
                "days_with_data": [
                    m["day"]
                    for m in res["manifests"]
                    if int(m.get("total_clean_events") or 0) > 0
                ],
            },
            "settings": settings_dict,
            "gateway": settings_dict["gateway"],
        }

    @router.put("/gateway")
    async def update_gateway(req: GatewayUpdateRequest, request: Request) -> dict[str, Any]:
        cfg = load_config()
        if req.provider in _ALLOWED_PROVIDERS:
            cfg.gateway.provider = req.provider  # type: ignore[assignment]
        if req.base_url is not None and req.base_url.strip():
            cfg.gateway.base_url = req.base_url.strip()
        if req.model_folio is not None and req.model_folio.strip():
            cfg.gateway.model_folio = req.model_folio.strip()
        if req.local_cli_command is not None and req.local_cli_command.strip():
            cfg.gateway.local_cli_command = req.local_cli_command.strip()
        if req.timeout_seconds is not None:
            cfg.gateway.timeout_seconds = max(10, min(300, int(req.timeout_seconds)))
        if req.api_key is not None:
            incoming = req.api_key.strip()
            if is_masked_key(incoming) or (not incoming and req.keep_existing):
                pass
            else:
                cfg.gateway.api_key = incoming
        save_config(cfg)
        _sync_scheduler(request, cfg)
        return {"gateway": build_v2_settings_dict(cfg)["gateway"]}

    @router.post("/gateway/test")
    async def test_gateway_v2(request: Request) -> dict[str, Any]:
        cfg = load_config()
        try:
            return await test_gateway_connection(cfg, transport=_get_transport(request))
        except ApiKeyRequiredError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail={"code": "GATEWAY_ERROR", "message": str(exc)}) from exc

    @router.get("/doctor")
    async def get_v2_doctor() -> dict[str, Any]:
        cfg = load_config()
        return await asyncio.to_thread(diagnose_environment, db=db, config=cfg)

    @router.post("/privacy/incinerate")
    async def incinerate_v2(req: V2IncinerateRequest, request: Request) -> dict[str, Any]:
        start_day = _validate_day_param(req.start_day)
        end_day = _validate_day_param(req.end_day)
        if start_day > end_day:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_WINDOW", "message": "start_day must be <= end_day."},
            )

        deleted = db.incinerate_days_v2(start_day, end_day)
        cfg = load_config()
        if req.add_exclusion:
            try:
                tz = ZoneInfo(cfg.timezone)
            except Exception:
                tz = TZ
            start_dt = datetime.strptime(start_day, "%Y-%m-%d").replace(
                hour=0, minute=0, second=0, tzinfo=tz
            )
            end_dt = datetime.strptime(end_day, "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, tzinfo=tz
            )
            window = PrivacyExclusionWindow(
                id=f"excl-{uuid4().hex[:10]}",
                start_at=iso(start_dt),
                end_at=iso(end_dt),
                reason=req.reason.strip(),
                created_at=_utc_now_iso(),
            )
            cfg.privacy_exclusions.append(window)
            save_config(cfg)
            _sync_scheduler(request, cfg)

        event_bus.publish(
            "ledger.changed",
            {"action": "incinerate", "start_day": start_day, "end_day": end_day},
        )
        event_bus.publish(
            "substrate.updated",
            {"action": "incinerate", "start_day": start_day, "end_day": end_day},
        )
        return {
            **deleted,
            "exclusion_added": bool(req.add_exclusion),
        }

    return router
