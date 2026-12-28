"""Zero-bloat, strictly read-only MCP JSON-RPC 2.0 stdio server for Tacit."""

from __future__ import annotations

import json
import sys
from typing import Any, Callable

from tacit import __version__ as TACIT_VERSION
from tacit.core.db import TacitDB
from tacit.graph.context_restore import build_morning_capsule
from tacit.graph.episodes import normalize_project_key

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "tacit-mcp"
SERVER_VERSION = TACIT_VERSION

_MAX_LIMIT = 100

TOOL_DEFINITIONS: list[dict[str, Any]] = [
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


def _tool_search_dark_knowledge(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"query", "limit"})
    query = _read_str(args, "query", required=True)
    limit = _read_limit(args, default=10)
    hits = db.search_fts(query, limit=limit)
    return {
        "query": query,
        "count": len(hits),
        "hits": [hit.model_dump() for hit in hits],
    }


def _tool_query_dead_ends(args: dict[str, Any], db: TacitDB) -> dict[str, Any]:
    _check_allowed_args(args, {"project", "query", "limit"})
    project = _read_str(args, "project")
    query = _read_str(args, "query")
    limit = _read_limit(args, default=10)
    terms = query.lower().split()

    dead_ends: list[dict[str, Any]] = []
    seen_within_episode: set[tuple[str, str, str]] = set()
    for ep in db.get_episodes(limit=500):
        if not _matches_project(ep.project, project):
            continue
        for de in ep.dead_ends:
            dedup_key = (
                ep.episode_id,
                de.hypothesis.strip().lower(),
                de.failure_signal.strip().lower(),
            )
            if dedup_key in seen_within_episode:
                continue
            if terms:
                haystack = " ".join(
                    [de.hypothesis, de.failure_signal, de.why_falsified, ep.title, ep.project]
                ).lower()
                if not all(term in haystack for term in terms):
                    continue
            seen_within_episode.add(dedup_key)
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
    seen: set[tuple[str, str, str]] = set()

    for prop in db.get_proposals(status="accepted", proposal_type="skill", limit=200):
        if not _matches_project(prop.project, project):
            continue
        invariant = (prop.sharp_claim or prop.title).strip()
        if not invariant:
            continue
        key = ("skill_proposal", prop.project.strip().lower(), invariant.lower())
        if key in seen:
            continue
        seen.add(key)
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
            key = ("episode", ep.project.strip().lower(), invariant.lower())
            if key in seen:
                continue
            seen.add(key)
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


_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any], TacitDB], dict[str, Any]]] = {
    "tacit_search_dark_knowledge": _tool_search_dark_knowledge,
    "tacit_query_dead_ends": _tool_query_dead_ends,
    "tacit_get_morning_reentry": _tool_get_morning_reentry,
    "tacit_list_project_invariants": _tool_list_project_invariants,
    "tacit_get_episode_context": _tool_get_episode_context,
    "tacit_get_latest_folio": _tool_get_latest_folio,
    "tacit_list_tacit_laws": _tool_list_tacit_laws,
    "tacit_get_tomorrows_baton": _tool_get_tomorrows_baton,
}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": code, "message": message},
    }


def _tool_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False),
            }
        ],
        "isError": is_error,
    }


def handle_rpc_message(msg: dict[str, Any], db: TacitDB) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 MCP message against a TacitDB instance."""
    if not isinstance(msg, dict):
        return _rpc_error(None, -32600, "Invalid Request: expected JSON object")

    msg_id = msg.get("id")
    if "jsonrpc" in msg and msg["jsonrpc"] != "2.0":
        return _rpc_error(msg_id, -32600, "Invalid Request: jsonrpc must be '2.0'")

    method = msg.get("method")
    if not isinstance(method, str) or not method:
        return _rpc_error(msg_id, -32600, "Invalid Request: method must be a non-empty string")

    if method == "notifications/initialized":
        return None
    if method.startswith("notifications/") and "id" not in msg:
        return None

    params = msg.get("params")
    if params is not None and not isinstance(params, dict):
        return _rpc_error(msg_id, -32602, "Invalid params: expected object")
    params_dict: dict[str, Any] = params if params is not None else {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": TOOL_DEFINITIONS},
        }

    if method == "tools/call":
        name = params_dict.get("name")
        if not isinstance(name, str) or not name.strip():
            return _rpc_error(msg_id, -32602, "Invalid params: 'name' must be a non-empty string")
        raw_args = params_dict.get("arguments", {})
        if raw_args is None:
            raw_args = {}
        if not isinstance(raw_args, dict):
            return _rpc_error(msg_id, -32602, "Invalid params: 'arguments' must be an object")

        handler = _TOOL_HANDLERS.get(name)
        if handler is None:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": _tool_result({"error": f"Unknown tool: {name}"}, is_error=True),
            }

        try:
            payload = handler(raw_args, db)
        except (ValueError, LookupError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": _tool_result({"error": str(exc)}, is_error=True),
            }
        except Exception as exc:
            print(f"[tacit-mcp] tool error in {name}: {exc}", file=sys.stderr, flush=True)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": _tool_result({"error": f"Tool execution failed: {exc}"}, is_error=True),
            }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": _tool_result(payload, is_error=False),
        }

    if "id" not in msg:
        return None
    return _rpc_error(msg_id, -32601, f"Method not found: {method}")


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
    """Run the MCP JSON-RPC 2.0 server over stdin/stdout (logs go strictly to stderr)."""
    db = TacitDB(db_path)
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err = _rpc_error(None, -32700, f"Parse error: {exc.msg}")
                sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            response = handle_rpc_message(msg, db)
            if response is not None:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    except KeyboardInterrupt:
        print("[tacit-mcp] shutting down", file=sys.stderr, flush=True)


if __name__ == "__main__":
    run_stdio_server()
