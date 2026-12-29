"""Official FastMCP stdio server for Tacit with 8 read-only tools and 3 guarded write tools."""

from __future__ import annotations

import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4
from zoneinfo import ZoneInfo

import mcp.types as mcp_types
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from tacit import __version__ as TACIT_VERSION
from tacit.core.config import load_config
from tacit.core.db import TacitDB
from tacit.core.schemas import TraceEvent
from tacit.graph.context_restore import build_morning_capsule
from tacit.graph.episodes import normalize_project_key
from tacit.knowledge.semantic import SemanticIndex
from tacit.knowledge.store import KnowledgeStore, VALID_KINDS, VALID_VERDICTS
from tacit.security.guardrails import TZ, iso, make_event_id, redact
from tacit.substrate.bundler import SubstrateBundler

MCP_PROTOCOL_VERSION: str = str(getattr(mcp_types, "LATEST_PROTOCOL_VERSION", "2025-03-26"))
SERVER_NAME = "tacit-mcp"
SERVER_VERSION = TACIT_VERSION

_MAX_LIMIT = 100
_MAX_WRITE_TITLE_CHARS = 80
_MAX_WRITE_BODY_CHARS = 600
_MAX_WRITE_HINT_CHARS = 240
_MAX_WRITE_PROJECT_CHARS = 80
_VALID_NOTE_TIERS = frozenset({"A", "B", "C"})

READ_ONLY_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "tacit_search_dark_knowledge",
        "description": (
            "Read-only FTS5 search across Tacit's local trace events, intent episodes, "
            "and distilled proposals before editing code."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query matching events, episodes, or proposals.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of hits to return (1-100).",
                    "default": 10,
                    "minimum": 1,
                    "maximum": _MAX_LIMIT,
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_query_dead_ends",
        "description": (
            "Read-only lookup of structured falsified dead-end branches so coding agents "
            "do not repeat previously failed experiments."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": "Optional project name filter (case-insensitive).",
                    "default": "",
                },
                "query": {
                    "type": "string",
                    "description": "Optional keyword filter across hypothesis, signal, and falsification.",
                    "default": "",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of dead-end branches to return (1-100).",
                    "default": 10,
                    "minimum": 1,
                    "maximum": _MAX_LIMIT,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_get_morning_reentry",
        "description": (
            "Read-only synthesis of the MorningReentryCapsule summarizing current focus, "
            "unfinished threads, active blockers, dead ends, and recommended first move."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_list_project_invariants",
        "description": (
            "Read-only list of learned project invariants from intent episodes and "
            "accepted skill proposals."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": "Optional project name filter (case-insensitive).",
                    "default": "",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of invariants to return (1-100).",
                    "default": 20,
                    "minimum": 1,
                    "maximum": _MAX_LIMIT,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_get_episode_context",
        "description": (
            "Read-only retrieval of a full IntentEpisode together with its resolved "
            "anchor trace events and context_restore_prompt."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "episode_id": {
                    "type": "string",
                    "description": "Exact ID of the IntentEpisode to inspect.",
                },
            },
            "required": ["episode_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_get_latest_folio",
        "description": (
            "Read-only retrieval of the latest (or specified YYYY-MM-DD) compiled "
            "FolioDayV2 daily chronicle."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "day": {
                    "type": "string",
                    "description": "Optional YYYY-MM-DD date string; omit for latest compiled folio.",
                    "default": "",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_list_tacit_laws",
        "description": (
            "Read-only list of distilled tacitLaw rules extracted across compiled "
            "FolioDayV2 tiles."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "track": {
                    "type": "string",
                    "description": "Optional track filter (e.g., MULTIMODAL, SPATIAL, HARBOR, COMMERCIAL, ENGINEERING).",
                    "default": "",
                },
                "query": {
                    "type": "string",
                    "description": "Optional keyword filter across tacit_law, title, and metric.",
                    "default": "",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of tacit laws to return (1-100).",
                    "default": 20,
                    "minimum": 1,
                    "maximum": _MAX_LIMIT,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_get_tomorrows_baton",
        "description": (
            "Read-only handoff baton containing next_first_cut, open_loops, and "
            "per-tile resume_commands from the latest or specified FolioDayV2."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "day": {
                    "type": "string",
                    "description": "Optional YYYY-MM-DD date string; omit for latest compiled folio.",
                    "default": "",
                },
            },
            "additionalProperties": False,
        },
    },
]

WRITE_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "tacit_record_knowledge",
        "description": (
            "Record a redacted candidate knowledge item (dead_end, invariant, decision, "
            "or open_loop) for human review. Never auto-promoted or hook-injected."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["dead_end", "invariant", "decision", "open_loop"],
                    "description": "Knowledge item kind.",
                },
                "title": {
                    "type": "string",
                    "description": "Concise title (redacted and capped at 80 chars).",
                },
                "body": {
                    "type": "string",
                    "description": "Supporting detail (redacted and capped at 600 chars).",
                    "default": "",
                },
                "project": {
                    "type": "string",
                    "description": "Optional project name or path.",
                    "default": "",
                },
                "evidence_hint": {
                    "type": "string",
                    "description": "Optional short pointer to logs, commits, or files.",
                    "default": "",
                },
            },
            "required": ["kind", "title"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_feedback",
        "description": (
            "Record agent feedback verdict (helpful, not_applicable, outdated, wrong) "
            "on an existing knowledge item without auto-falsifying it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "item_id": {
                    "type": "string",
                    "description": "Target knowledge item ID.",
                },
                "verdict": {
                    "type": "string",
                    "enum": ["helpful", "not_applicable", "outdated", "wrong"],
                    "description": "Feedback verdict.",
                },
                "note": {
                    "type": "string",
                    "description": "Optional short rationale (redacted and capped at 600 chars).",
                    "default": "",
                },
            },
            "required": ["item_id", "verdict"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tacit_log_note",
        "description": (
            "Append a redacted manual note TraceEvent into today's live substrate bundle."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Note body (redacted and capped at 600 chars).",
                },
                "project": {
                    "type": "string",
                    "description": "Optional project tag (defaults to 'general').",
                    "default": "general",
                },
                "tier": {
                    "type": "string",
                    "enum": ["A", "B", "C"],
                    "description": "Bundle evidence tier (defaults to 'B').",
                    "default": "B",
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
]

TOOL_DEFINITIONS: list[dict[str, Any]] = READ_ONLY_TOOL_DEFINITIONS + WRITE_TOOL_DEFINITIONS

_TOOL_DESC_BY_NAME: dict[str, str] = {
    entry["name"]: str(entry["description"]) for entry in TOOL_DEFINITIONS
}


class _WriteBudget:
    """Thread-safe counter enforcing cfg.mcp.max_writes_per_session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.count = 0

    def reset(self) -> None:
        with self._lock:
            self.count = 0

    @property
    def lock(self) -> threading.Lock:
        return self._lock


_PROCESS_WRITE_BUDGET = _WriteBudget()


def reset_write_counter() -> None:
    """Reset the process-wide MCP session write counter."""
    _PROCESS_WRITE_BUDGET.reset()


def _clean_client_name(client_name: str) -> str:
    cleaned = redact((client_name or "").strip())
    if cleaned.lower().startswith("agent:"):
        cleaned = cleaned[6:].strip()
    return cleaned[:64] or "mcp-client"


def _check_allowed_args(args: dict[str, Any], allowed: set[str]) -> None:
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        raise ValueError(f"Unexpected argument(s): {', '.join(extra)}")


def _read_str(
    args: dict[str, Any],
    key: str,
    *,
    required: bool = False,
    default: str = "",
) -> str:
    if key not in args or args[key] is None:
        if required:
            raise ValueError(f"Missing required argument '{key}'")
        return default
    val = args[key]
    if not isinstance(val, str):
        raise ValueError(f"Argument '{key}' must be a string")
    cleaned = val.strip()
    if required and not cleaned:
        raise ValueError(f"Argument '{key}' must be a non-empty string")
    return cleaned


def _read_limit(args: dict[str, Any], default: int) -> int:
    if "limit" not in args or args["limit"] is None:
        return default
    val = args["limit"]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError("Argument 'limit' must be an integer")
    if val < 1:
        raise ValueError("Argument 'limit' must be a positive integer")
    return min(val, _MAX_LIMIT)


def _matches_project(candidate: str, filter_project: str) -> bool:
    if not filter_project:
        return True
    if not candidate or not candidate.strip():
        return False
    cand_key = normalize_project_key(candidate)
    filt_key = normalize_project_key(filter_project)
    if cand_key == filt_key or filt_key in cand_key:
        return True
    return filter_project.lower() in candidate.lower()


def _resolve_tz(name: str) -> Any:
    try:
        return ZoneInfo(name)
    except Exception:
        return TZ


def _tool_search_dark_knowledge(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"query", "limit"})
    query = _read_str(args, "query", required=True)
    limit = _read_limit(args, default=10)

    store = KnowledgeStore(db)
    k_page = store.list_items(status="active", q=query, limit=limit)
    k_items: list[dict[str, Any]] = list(k_page["items"])
    k_fts_ids = [str(it["item_id"]) for it in k_items]
    k_by_id = {str(it["item_id"]): it for it in k_items}
    fused_scores: dict[str, float] = {}

    try:
        sem = SemanticIndex(db)
        if sem.is_available().get("enabled"):
            fused = sem.hybrid_search(query, k_fts_ids, limit=limit)
            if fused:
                ordered: list[dict[str, Any]] = []
                for kid, score in fused:
                    fused_scores[kid] = float(score)
                    item = k_by_id.get(kid)
                    if item is None:
                        fetched = store.get_item(kid)
                        if fetched and fetched.get("status") == "active":
                            item = fetched
                            k_by_id[kid] = fetched
                    if item is not None:
                        ordered.append(item)
                k_items = ordered
    except Exception:
        pass

    hits: list[dict[str, Any]] = []
    for it in k_items[:limit]:
        item_id = str(it["item_id"])
        hits.append(
            {
                "entity_type": "knowledge_item",
                "id": item_id,
                "title": str(it["title"]),
                "snippet": str(it.get("body") or it["title"])[:240],
                "source": str(it["kind"]),
                "day": str(it.get("valid_from") or it.get("recorded_at") or "")[:10],
                "project": str(it["project"]),
                "score": round(fused_scores.get(item_id, 1.0), 6),
                "occurred_at": str(it.get("updated_at") or it.get("recorded_at") or ""),
            }
        )

    if len(hits) < limit:
        remaining = limit - len(hits)
        fts_hits = db.search_fts(query, limit=remaining)
        hits.extend(hit.model_dump() for hit in fts_hits)

    return {
        "query": query,
        "count": len(hits[:limit]),
        "hits": hits[:limit],
    }


def _tool_query_dead_ends(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"project", "query", "limit"})
    project = _read_str(args, "project")
    query = _read_str(args, "query")
    limit = _read_limit(args, default=10)
    terms = query.lower().split()

    dead_ends: list[dict[str, Any]] = []
    seen_knowledge: set[tuple[str, str]] = set()
    store = KnowledgeStore(db)
    for it in store.list_items(status="active", kind="dead_end", limit=200)["items"]:
        it_proj = str(it.get("project") or "")
        if not _matches_project(it_proj, project):
            continue
        title = str(it.get("title") or "")
        body = str(it.get("body") or "")
        triggers = str(it.get("trigger_terms") or "")
        if terms:
            haystack = " ".join([title, body, triggers, it_proj]).lower()
            if not all(term in haystack for term in terms):
                continue
        dedup_k = (normalize_project_key(it_proj), title.strip().lower())
        if dedup_k in seen_knowledge:
            continue
        seen_knowledge.add(dedup_k)
        dead_ends.append(
            {
                "hypothesis": title,
                "failure_signal": body,
                "why_falsified": "",
                "anchor_event_ids": list(it.get("evidence_ids") or []),
                "episode_id": "",
                "item_id": str(it["item_id"]),
                "source_type": "knowledge_item",
                "project": it_proj,
                "day": str(it.get("valid_from") or it.get("recorded_at") or "")[:10],
            }
        )
        if len(dead_ends) >= limit:
            return {
                "project": project,
                "query": query,
                "count": len(dead_ends),
                "dead_ends": dead_ends,
            }

    seen_within_episode: set[tuple[str, str, str]] = set()
    for ep in db.get_episodes(limit=500):
        if not _matches_project(ep.project, project):
            continue
        for de in ep.dead_ends:
            ep_dedup = (
                ep.episode_id,
                de.hypothesis.strip().lower(),
                de.failure_signal.strip().lower(),
            )
            if ep_dedup in seen_within_episode:
                continue
            k_dedup = (normalize_project_key(ep.project), de.hypothesis.strip().lower())
            if k_dedup in seen_knowledge:
                continue
            if terms:
                haystack = " ".join(
                    [de.hypothesis, de.failure_signal, de.why_falsified, ep.title, ep.project]
                ).lower()
                if not all(term in haystack for term in terms):
                    continue
            seen_within_episode.add(ep_dedup)
            dead_ends.append(
                {
                    "hypothesis": de.hypothesis,
                    "failure_signal": de.failure_signal,
                    "why_falsified": de.why_falsified,
                    "anchor_event_ids": list(de.anchor_event_ids),
                    "episode_id": ep.episode_id,
                    "project": ep.project,
                    "day": ep.day,
                }
            )
            if len(dead_ends) >= limit:
                return {
                    "project": project,
                    "query": query,
                    "count": len(dead_ends),
                    "dead_ends": dead_ends,
                }

    return {
        "project": project,
        "query": query,
        "count": len(dead_ends),
        "dead_ends": dead_ends,
    }


def _tool_get_morning_reentry(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, set())
    episodes = db.get_episodes(limit=200)
    threads = db.get_threads()
    proposals = db.get_proposals(status="all", limit=200)
    capsule = build_morning_capsule(episodes, threads, proposals)
    return capsule.model_dump()


def _tool_list_project_invariants(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"project", "limit"})
    project = _read_str(args, "project")
    limit = _read_limit(args, default=20)

    items: list[dict[str, Any]] = []
    seen_texts: set[tuple[str, str]] = set()
    seen_typed: set[tuple[str, str, str]] = set()

    store = KnowledgeStore(db)
    for it in store.list_items(status="active", kind="invariant", limit=200)["items"]:
        it_proj = str(it.get("project") or "")
        if not _matches_project(it_proj, project):
            continue
        title = str(it.get("title") or "").strip()
        invariant = str(it.get("body") or title).strip()
        if not invariant:
            continue
        proj_key = normalize_project_key(it_proj)
        text_key = (proj_key, invariant.lower())
        title_key = (proj_key, title.lower())
        if text_key in seen_texts:
            continue
        seen_texts.add(text_key)
        if title:
            seen_texts.add(title_key)
        items.append(
            {
                "source_type": "knowledge_item",
                "id": str(it["item_id"]),
                "project": it_proj,
                "day": str(it.get("valid_from") or it.get("recorded_at") or "")[:10],
                "title": title,
                "invariant": invariant,
                "confidence": float(it.get("confidence", 0.5)),
                "anchor_event_ids": list(it.get("evidence_ids") or []),
            }
        )
        if len(items) >= limit:
            return {
                "project": project,
                "count": len(items),
                "invariants": items,
            }

    for prop in db.get_proposals(status="accepted", proposal_type="skill", limit=200):
        if not _matches_project(prop.project, project):
            continue
        invariant = (prop.sharp_claim or prop.title).strip()
        if not invariant:
            continue
        proj_key = normalize_project_key(prop.project)
        key = ("skill_proposal", prop.project.strip().lower(), invariant.lower())
        if key in seen_typed or (proj_key, invariant.lower()) in seen_texts:
            continue
        seen_typed.add(key)
        items.append(
            {
                "source_type": "skill_proposal",
                "id": prop.proposal_id,
                "project": prop.project,
                "day": prop.created_at[:10],
                "title": prop.title,
                "invariant": invariant,
                "artifact_name": prop.artifact_name,
                "red_team_score": prop.red_team_score,
                "anchor_event_ids": list(prop.anchor_event_ids),
            }
        )
        if len(items) >= limit:
            break

    if len(items) < limit:
        for ep in db.get_episodes(limit=500):
            if not _matches_project(ep.project, project):
                continue
            invariant = ep.invariant_learned.strip()
            if not invariant:
                continue
            proj_key = normalize_project_key(ep.project)
            key = ("episode", ep.project.strip().lower(), invariant.lower())
            if key in seen_typed or (proj_key, invariant.lower()) in seen_texts:
                continue
            seen_typed.add(key)
            items.append(
                {
                    "source_type": "episode",
                    "id": ep.episode_id,
                    "project": ep.project,
                    "day": ep.day,
                    "title": ep.title,
                    "invariant": invariant,
                    "anchor_event_ids": list(ep.anchor_event_ids),
                }
            )
            if len(items) >= limit:
                break

    return {
        "project": project,
        "count": len(items),
        "invariants": items,
    }


def _tool_get_episode_context(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"episode_id"})
    episode_id = _read_str(args, "episode_id", required=True)
    episodes = db.get_episodes_by_ids([episode_id])
    if not episodes:
        raise LookupError(f"Episode not found: {episode_id}")
    ep = episodes[0]

    ordered_ids: list[str] = list(ep.anchor_event_ids)
    for de in ep.dead_ends:
        ordered_ids.extend(de.anchor_event_ids)
    unique_ids = list(dict.fromkeys(ordered_ids))

    events = db.get_events_by_ids(unique_ids)
    found_ids = {ev.event_id for ev in events}

    return {
        "episode": ep.model_dump(),
        "trace_events": [ev.model_dump() for ev in events],
        "context_restore_prompt": ep.context_restore_prompt,
        "missing_event_ids": [eid for eid in unique_ids if eid not in found_ids],
    }


def _resolve_target_folio(db: TacitDB, day: str) -> dict[str, Any]:
    if day:
        folio = db.get_folio_v2(day)
        if not folio:
            raise LookupError(f"Compiled folio not found for day: {day}")
        return folio
    folios = db.list_folios_v2(limit=1)
    if not folios:
        raise LookupError("No compiled v2.1 folios found")
    return folios[0]


def _tool_get_latest_folio(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"day"})
    day = _read_str(args, "day")
    folio = _resolve_target_folio(db, day)
    return {"day": folio.get("id", day), "folio": folio}


def _tool_list_tacit_laws(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"track", "query", "limit"})
    track_filter = _read_str(args, "track").upper()
    query = _read_str(args, "query")
    limit = _read_limit(args, default=20)
    terms = query.lower().split()

    laws: list[dict[str, Any]] = []
    seen: set[str] = set()
    for folio in db.list_folios_v2(limit=60):
        day = str(folio.get("id") or "")
        for tile in folio.get("tiles") or []:
            if not isinstance(tile, dict):
                continue
            law_text = str(tile.get("tacitLaw") or "").strip()
            if not law_text:
                continue
            track = str(tile.get("track") or "").upper()
            if track_filter and track != track_filter:
                continue
            title = str(tile.get("title") or "")
            metric = str(tile.get("metric") or "")
            if terms:
                hay = f"{law_text} {title} {metric} {track}".lower()
                if not all(t in hay for t in terms):
                    continue
            norm = law_text.lower()
            if norm in seen:
                continue
            seen.add(norm)
            laws.append(
                {
                    "day": day,
                    "tile_id": str(tile.get("id") or ""),
                    "track": track,
                    "title": title,
                    "metric": metric,
                    "tacit_law": law_text,
                    "proof_file": str(tile.get("proofFile") or ""),
                }
            )
            if len(laws) >= limit:
                return {"track": track_filter, "query": query, "count": len(laws), "laws": laws}

    return {"track": track_filter, "query": query, "count": len(laws), "laws": laws}


def _tool_get_tomorrows_baton(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"day"})
    day = _read_str(args, "day")
    folio = _resolve_target_folio(db, day)
    resume_commands = [
        {
            "tile_id": str(t.get("id") or ""),
            "track": str(t.get("track") or ""),
            "title": str(t.get("title") or ""),
            "resume_cmd": str(t.get("resumeCmd") or ""),
        }
        for t in (folio.get("tiles") or [])
        if isinstance(t, dict) and str(t.get("resumeCmd") or "").strip()
    ]
    return {
        "day": str(folio.get("id") or day),
        "headline": str(folio.get("headline") or ""),
        "next_first_cut": str(folio.get("nextFirstCut") or ""),
        "open_loops": list(folio.get("openLoops") or []),
        "resume_commands": resume_commands,
    }


def _assert_write_enabled(cfg: Any, budget: _WriteBudget) -> None:
    if not cfg.mcp.write_enabled:
        raise PermissionError("MCP write tools are disabled by config (mcp.write_enabled=false).")
    if budget.count >= int(cfg.mcp.max_writes_per_session):
        raise PermissionError(
            f"MCP session write cap reached ({cfg.mcp.max_writes_per_session})."
        )


def _tool_record_knowledge(
    args: dict[str, Any],
    db: TacitDB,
    *,
    client_name: str,
    write_budget: _WriteBudget,
) -> dict[str, Any]:
    _check_allowed_args(args, {"kind", "title", "body", "project", "evidence_hint"})
    clean_kind = _read_str(args, "kind", required=True).lower()
    if clean_kind not in VALID_KINDS:
        raise ValueError(f"Unsupported knowledge kind: {clean_kind!r}")
    raw_title = _read_str(args, "title", required=True)
    clean_title = redact(raw_title).strip()[:_MAX_WRITE_TITLE_CHARS]
    if not clean_title:
        raise ValueError("Argument 'title' must be a non-empty string")
    clean_body = redact(_read_str(args, "body")).strip()[:_MAX_WRITE_BODY_CHARS]
    clean_project = redact(_read_str(args, "project")).strip()[:_MAX_WRITE_PROJECT_CHARS]
    clean_hint = redact(_read_str(args, "evidence_hint")).strip()[:_MAX_WRITE_HINT_CHARS]
    actor = f"agent:{_clean_client_name(client_name)}"

    with write_budget.lock:
        cfg = load_config()
        _assert_write_enabled(cfg, write_budget)
        store = KnowledgeStore(db)
        item, action = store.create_or_merge_item(
            kind=clean_kind,
            title=clean_title,
            body=clean_body,
            project=clean_project,
            status="candidate",
            origin="agent",
            origin_ref=clean_hint,
            actor=actor,
            auto_promote=False,
        )
        write_budget.count += 1

    return {
        "item_id": str(item["item_id"]),
        "status": str(item["status"]),
        "action": action,
    }


def _tool_feedback(
    args: dict[str, Any],
    db: TacitDB,
    *,
    client_name: str,
    write_budget: _WriteBudget,
) -> dict[str, Any]:
    _check_allowed_args(args, {"item_id", "verdict", "note"})
    item_id = _read_str(args, "item_id", required=True)
    verdict = _read_str(args, "verdict", required=True).lower()
    if verdict not in VALID_VERDICTS:
        raise ValueError(f"Unsupported feedback verdict: {verdict!r}")
    clean_note = redact(_read_str(args, "note")).strip()[:_MAX_WRITE_BODY_CHARS]
    actor = f"agent:{_clean_client_name(client_name)}"

    with write_budget.lock:
        cfg = load_config()
        _assert_write_enabled(cfg, write_budget)
        store = KnowledgeStore(db)
        updated = store.record_feedback(item_id, verdict, note=clean_note, actor=actor)
        if updated is None:
            raise LookupError(f"Knowledge item not found: {item_id}")
        write_budget.count += 1

    stats = updated.get("stats") or {}
    return {
        "item_id": str(updated["item_id"]),
        "verdict": verdict,
        "stats": stats,
        "needs_review": bool(stats.get("needs_review", False)),
    }


def _tool_log_note(
    args: dict[str, Any],
    db: TacitDB,
    *,
    client_name: str,
    write_budget: _WriteBudget,
) -> dict[str, Any]:
    _check_allowed_args(args, {"text", "project", "tier"})
    raw_text = _read_str(args, "text", required=True)
    redacted_text = redact(raw_text).strip()
    if not redacted_text:
        raise ValueError("Argument 'text' must be a non-empty string")
    clean_text = redacted_text[:_MAX_WRITE_BODY_CHARS]
    clean_project = (
        redact(_read_str(args, "project", default="general")).strip()[:_MAX_WRITE_PROJECT_CHARS]
        or "general"
    )
    clean_tier = _read_str(args, "tier", default="B").upper()
    if clean_tier not in _VALID_NOTE_TIERS:
        raise ValueError(f"Argument 'tier' must be one of A, B, C (got {clean_tier!r})")
    clean_client = _clean_client_name(client_name)

    with write_budget.lock:
        cfg = load_config()
        _assert_write_enabled(cfg, write_budget)
        tz = _resolve_tz(cfg.timezone)
        now_dt = datetime.now(tz)
        ev_day = now_dt.strftime("%Y-%m-%d")
        occ_iso = iso(now_dt)
        event_id = make_event_id("ingest", f"{occ_iso}:{uuid4().hex[:8]}", "user_note", clean_text)
        ev = TraceEvent(
            event_id=event_id,
            source="ingest",
            kind="user_note",
            occurred_at=occ_iso,
            day=ev_day,
            thread_id=f"ingest:{ev_day}",
            project=clean_project,
            cwd="",
            title=clean_text.splitlines()[0][:_MAX_WRITE_TITLE_CHARS],
            role="user",
            excerpt=clean_text,
            source_ref=f"mcp:{clean_client}",
            time_basis="event_timestamp",
            is_error=False,
            truncated=len(redacted_text) > _MAX_WRITE_BODY_CHARS,
            metadata={
                "tier": clean_tier,
                "manual_ingest": True,
                "origin": "mcp",
                "actor": f"agent:{clean_client}",
            },
        )
        db.upsert_events([ev])
        manifest = SubstrateBundler(db=db, config=cfg).refresh_single_day_bundle(ev_day)
        write_budget.count += 1

    return {
        "ok": True,
        "event_id": event_id,
        "day": ev_day,
        "project": clean_project,
        "tier": clean_tier,
        "bundle_sha256": str(manifest.get("bundle_sha256") or ""),
    }


_READ_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any], TacitDB], dict[str, Any]]] = {
    "tacit_search_dark_knowledge": _tool_search_dark_knowledge,
    "tacit_query_dead_ends": _tool_query_dead_ends,
    "tacit_get_morning_reentry": _tool_get_morning_reentry,
    "tacit_list_project_invariants": _tool_list_project_invariants,
    "tacit_get_episode_context": _tool_get_episode_context,
    "tacit_get_latest_folio": _tool_get_latest_folio,
    "tacit_list_tacit_laws": _tool_list_tacit_laws,
    "tacit_get_tomorrows_baton": _tool_get_tomorrows_baton,
}

_WRITE_TOOL_HANDLERS: dict[str, Callable[..., dict[str, Any]]] = {
    "tacit_record_knowledge": _tool_record_knowledge,
    "tacit_feedback": _tool_feedback,
    "tacit_log_note": _tool_log_note,
}


def dispatch_tool(
    name: str,
    args: dict[str, Any] | None,
    db: TacitDB,
    *,
    client_name: str = "mcp-client",
    write_budget: _WriteBudget | None = None,
) -> dict[str, Any]:
    """Invoke a Tacit MCP tool directly against a TacitDB instance."""
    clean_name = (name or "").strip()
    raw_args = {} if args is None else args
    if not isinstance(raw_args, dict):
        raise ValueError("Tool arguments must be a dictionary")

    read_handler = _READ_TOOL_HANDLERS.get(clean_name)
    if read_handler is not None:
        return read_handler(raw_args, db)

    write_handler = _WRITE_TOOL_HANDLERS.get(clean_name)
    if write_handler is not None:
        return write_handler(
            raw_args,
            db,
            client_name=client_name,
            write_budget=write_budget if write_budget is not None else _PROCESS_WRITE_BUDGET,
        )

    raise LookupError(f"Unknown tool: {clean_name}")


def create_mcp_server(
    db_path: str | Path | None = None,
    client_name: str = "mcp-client",
    *,
    db: TacitDB | None = None,
) -> FastMCP:
    """Create a FastMCP server exposing Tacit's 8 read-only and 3 guarded write tools."""
    target_db = db if db is not None else TacitDB(db_path)
    clean_client = _clean_client_name(client_name)
    session_budget = _WriteBudget()
    read_annotations = mcp_types.ToolAnnotations(readOnlyHint=True, destructiveHint=False)
    write_annotations = mcp_types.ToolAnnotations(readOnlyHint=False, destructiveHint=False)

    mcp = FastMCP(SERVER_NAME, log_level="WARNING")

    def _exec(tool_name: str, tool_args: dict[str, Any]) -> dict[str, Any]:
        try:
            return dispatch_tool(
                tool_name,
                tool_args,
                target_db,
                client_name=clean_client,
                write_budget=session_budget,
            )
        except (ValueError, LookupError, PermissionError) as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(
        name="tacit_search_dark_knowledge",
        description=_TOOL_DESC_BY_NAME["tacit_search_dark_knowledge"],
        annotations=read_annotations,
        structured_output=False,
    )
    def tacit_search_dark_knowledge(query: str, limit: int = 10) -> dict[str, Any]:
        return _exec("tacit_search_dark_knowledge", {"query": query, "limit": limit})

    @mcp.tool(
        name="tacit_query_dead_ends",
        description=_TOOL_DESC_BY_NAME["tacit_query_dead_ends"],
        annotations=read_annotations,
        structured_output=False,
    )
    def tacit_query_dead_ends(
        project: str = "", query: str = "", limit: int = 10
    ) -> dict[str, Any]:
        return _exec(
            "tacit_query_dead_ends",
            {"project": project, "query": query, "limit": limit},
        )

    @mcp.tool(
        name="tacit_get_morning_reentry",
        description=_TOOL_DESC_BY_NAME["tacit_get_morning_reentry"],
        annotations=read_annotations,
        structured_output=False,
    )
    def tacit_get_morning_reentry() -> dict[str, Any]:
        return _exec("tacit_get_morning_reentry", {})

    @mcp.tool(
        name="tacit_list_project_invariants",
        description=_TOOL_DESC_BY_NAME["tacit_list_project_invariants"],
        annotations=read_annotations,
        structured_output=False,
    )
    def tacit_list_project_invariants(project: str = "", limit: int = 20) -> dict[str, Any]:
        return _exec(
            "tacit_list_project_invariants",
            {"project": project, "limit": limit},
        )

    @mcp.tool(
        name="tacit_get_episode_context",
        description=_TOOL_DESC_BY_NAME["tacit_get_episode_context"],
        annotations=read_annotations,
        structured_output=False,
    )
    def tacit_get_episode_context(episode_id: str) -> dict[str, Any]:
        return _exec("tacit_get_episode_context", {"episode_id": episode_id})

    @mcp.tool(
        name="tacit_get_latest_folio",
        description=_TOOL_DESC_BY_NAME["tacit_get_latest_folio"],
        annotations=read_annotations,
        structured_output=False,
    )
    def tacit_get_latest_folio(day: str = "") -> dict[str, Any]:
        return _exec("tacit_get_latest_folio", {"day": day})

    @mcp.tool(
        name="tacit_list_tacit_laws",
        description=_TOOL_DESC_BY_NAME["tacit_list_tacit_laws"],
        annotations=read_annotations,
        structured_output=False,
    )
    def tacit_list_tacit_laws(
        track: str = "", query: str = "", limit: int = 20
    ) -> dict[str, Any]:
        return _exec(
            "tacit_list_tacit_laws",
            {"track": track, "query": query, "limit": limit},
        )

    @mcp.tool(
        name="tacit_get_tomorrows_baton",
        description=_TOOL_DESC_BY_NAME["tacit_get_tomorrows_baton"],
        annotations=read_annotations,
        structured_output=False,
    )
    def tacit_get_tomorrows_baton(day: str = "") -> dict[str, Any]:
        return _exec("tacit_get_tomorrows_baton", {"day": day})

    @mcp.tool(
        name="tacit_record_knowledge",
        description=_TOOL_DESC_BY_NAME["tacit_record_knowledge"],
        annotations=write_annotations,
        structured_output=False,
    )
    def tacit_record_knowledge(
        kind: str,
        title: str,
        body: str = "",
        project: str = "",
        evidence_hint: str = "",
    ) -> dict[str, Any]:
        return _exec(
            "tacit_record_knowledge",
            {
                "kind": kind,
                "title": title,
                "body": body,
                "project": project,
                "evidence_hint": evidence_hint,
            },
        )

    @mcp.tool(
        name="tacit_feedback",
        description=_TOOL_DESC_BY_NAME["tacit_feedback"],
        annotations=write_annotations,
        structured_output=False,
    )
    def tacit_feedback(item_id: str, verdict: str, note: str = "") -> dict[str, Any]:
        return _exec(
            "tacit_feedback",
            {"item_id": item_id, "verdict": verdict, "note": note},
        )

    @mcp.tool(
        name="tacit_log_note",
        description=_TOOL_DESC_BY_NAME["tacit_log_note"],
        annotations=write_annotations,
        structured_output=False,
    )
    def tacit_log_note(
        text: str, project: str = "general", tier: str = "B"
    ) -> dict[str, Any]:
        return _exec(
            "tacit_log_note",
            {"text": text, "project": project, "tier": tier},
        )

    return mcp


def build_mcp_config_snippets(python_exe: str | None = None) -> dict[str, Any]:
    """Return copy-pasteable JSON MCP config snippets for Antigravity, Claude Code, and Codex."""
    exe = str(python_exe or sys.executable)
    args = ["-m", "tacit.mcp.server"]
    return {
        "antigravity": {
            "mcpServers": {
                "tacit": {
                    "command": exe,
                    "args": list(args),
                }
            }
        },
        "claude_code": {
            "mcpServers": {
                "tacit": {
                    "command": exe,
                    "args": list(args),
                }
            }
        },
        "codex": {
            "mcp_servers": {
                "tacit": {
                    "command": exe,
                    "args": list(args),
                }
            }
        },
    }


def run_stdio_server(db_path: str | None = None) -> None:
    """Run the Tacit FastMCP server over stdio (logs go strictly to stderr)."""
    create_mcp_server(db_path).run(transport="stdio")


if __name__ == "__main__":
    run_stdio_server()
