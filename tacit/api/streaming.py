"""Standalone FastAPI router for cognitive radar, MCP config, launchd preview, and SSE refine."""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import platform
import plistlib
import shutil
import sys
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from tacit.core.config import get_db_path, get_tacit_home, load_config
from tacit.core.db import TacitDB
from tacit.core.schemas import CouncilRunSummary, ProposalCard

router = APIRouter(prefix="/api/v1", tags=["radar-mcp-stream"])

_HEARTBEAT_INTERVAL_SECONDS = 15.0
_DEFAULT_LAUNCHD_LABEL = "io.tacit.nightly-refinery"
try:
    from tacit.mcp.server import MCP_PROTOCOL_VERSION as _DEFAULT_MCP_PROTOCOL_VERSION
except Exception:
    _DEFAULT_MCP_PROTOCOL_VERSION = "2024-11-05"
_TERMINAL_PROGRESS_STAGES = frozenset({"done", "failed", "error"})


def _resolve_db(request: Request) -> TacitDB:
    """Return app-scoped DB when available, otherwise open TacitDB respecting TACIT_HOME."""
    state_db = getattr(request.app.state, "db", None)
    if state_db is not None:
        return state_db
    return TacitDB()


def _redact_secret(text: str, secret: str) -> str:
    if secret and len(secret) >= 6:
        return text.replace(secret, "[REDACTED]")
    return text


def _serialize_model_or_value(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump()
    return value


def _format_sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


def _normalize_refine_result(
    db: TacitDB,
    raw_result: Any,
) -> tuple[CouncilRunSummary | dict[str, Any] | None, list[ProposalCard | dict[str, Any]]]:
    if isinstance(raw_result, tuple) and len(raw_result) == 2:
        summary, proposals = raw_result
        return summary, list(proposals)
    if isinstance(raw_result, dict):
        summary = raw_result.get("run")
        proposals = list(raw_result.get("proposals") or [])
        return summary, proposals
    if isinstance(raw_result, CouncilRunSummary):
        proposals = [
            p for p in db.get_proposals(status="all", limit=200) if p.run_id == raw_result.run_id
        ]
        return raw_result, proposals
    runs = db.get_runs(limit=1)
    summary = runs[0] if runs else None
    proposals = (
        [p for p in db.get_proposals(status="all", limit=200) if p.run_id == summary.run_id]
        if summary
        else []
    )
    return summary, proposals


def _proposal_status(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("status") or "")
    return str(getattr(item, "status", "") or "")


def _count_proposals(proposals: list[Any]) -> dict[str, int]:
    inbox = sum(1 for p in proposals if _proposal_status(p) == "inbox")
    intercepted = sum(1 for p in proposals if _proposal_status(p) == "intercepted")
    accepted = sum(1 for p in proposals if _proposal_status(p) == "accepted")
    dismissed = sum(1 for p in proposals if _proposal_status(p) == "dismissed")
    counts: dict[str, int] = {
        "total": len(proposals),
        "passed": inbox + accepted,
        "inbox": inbox,
        "intercepted": intercepted,
    }
    if accepted:
        counts["accepted"] = accepted
    if dismissed:
        counts["dismissed"] = dismissed
    return counts


def _fallback_generate_launchd_plist(hour: int, minute: int) -> str:
    tacit_home = get_tacit_home()
    log_dir = tacit_home / "logs"
    plist_dict: dict[str, Any] = {
        "Label": _DEFAULT_LAUNCHD_LABEL,
        "ProgramArguments": [sys.executable, "-m", "tacit.cli", "refine", "--days", "7"],
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "RunAtLoad": False,
        "StandardOutPath": str(log_dir / "launchd.out.log"),
        "StandardErrorPath": str(log_dir / "launchd.err.log"),
        "EnvironmentVariables": {"TACIT_HOME": str(tacit_home)},
    }
    return plistlib.dumps(plist_dict, fmt=plistlib.FMT_XML, sort_keys=False).decode("utf-8")


def _fallback_diagnose_environment() -> dict[str, Any]:
    tacit_home = get_tacit_home()
    db_path = get_db_path()
    launch_agents_dir = Path("~/Library/LaunchAgents").expanduser()
    return {
        "platform": sys.platform,
        "python_executable": sys.executable,
        "python_version": platform.python_version(),
        "tacit_home": str(tacit_home),
        "tacit_home_exists": tacit_home.exists(),
        "db_path": str(db_path),
        "db_exists": db_path.exists(),
        "launch_agents_dir": str(launch_agents_dir),
        "launch_agents_dir_exists": launch_agents_dir.is_dir(),
        "launchctl_available": shutil.which("launchctl") is not None,
        "plist_path": str(launch_agents_dir / f"{_DEFAULT_LAUNCHD_LABEL}.plist"),
        "read_only": True,
        "fallback": True,
        "note": "tacit.scheduler.launchd unavailable during concurrent build; showing read-only preview fallback.",
    }


@router.get("/radar")
async def get_cognitive_radar(
    request: Request,
    days: int = Query(default=7, ge=1, le=365),
) -> dict[str, Any]:
    """Build a cognitive radar report from recent traces, episodes, threads, and proposals."""
    try:
        from tacit.graph.cognitive_radar import build_cognitive_radar
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="tacit.graph.cognitive_radar module is not available yet.",
        ) from exc

    db = _resolve_db(request)
    cutoff_day = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime("%Y-%m-%d")

    all_events = db.get_events(limit=25000)
    events = [ev for ev in all_events if ev.day >= cutoff_day]
    all_episodes = db.get_episodes(limit=5000)
    episodes = [ep for ep in all_episodes if ep.day >= cutoff_day]
    all_proposals = db.get_proposals(status="all", limit=1000)
    proposals = [p for p in all_proposals if (p.created_at or "")[:10] >= cutoff_day]

    stored_threads = db.get_threads()
    threads = [
        th for th in stored_threads if not th.last_seen_at or th.last_seen_at[:10] >= cutoff_day
    ]
    if not threads and episodes:
        try:
            from tacit.graph.causal_atlas import build_project_threads

            threads = build_project_threads(episodes, proposals)
        except ImportError:
            threads = stored_threads

    sig = inspect.signature(build_cognitive_radar)
    params = sig.parameters
    extra_kwargs: dict[str, Any] = {}
    if "days" in params:
        extra_kwargs["days"] = days
    if "runs" in params:
        extra_kwargs["runs"] = [
            r for r in db.get_runs(limit=100) if (r.started_at or "")[:10] >= cutoff_day
        ]

    named_ok = all(
        name in params and params[name].kind != inspect.Parameter.POSITIONAL_ONLY
        for name in ("events", "episodes", "threads", "proposals")
    )
    if named_ok:
        radar = build_cognitive_radar(
            events=events,
            episodes=episodes,
            threads=threads,
            proposals=proposals,
            **extra_kwargs,
        )
    else:
        radar = build_cognitive_radar(events, episodes, threads, proposals, **extra_kwargs)

    serialized = _serialize_model_or_value(radar)
    if isinstance(serialized, dict):
        return serialized
    return {"data": serialized}


@router.get("/mcp/config-snippet")
async def get_mcp_config_snippet() -> dict[str, Any]:
    """Return MCP tool definitions (read & write) and client configuration snippets."""
    try:
        from tacit.mcp import server as mcp_server
        from tacit.mcp.server import TOOL_DEFINITIONS, build_mcp_config_snippets
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="tacit.mcp.server module is not available yet.",
        ) from exc

    cfg = load_config()
    write_enabled = bool(getattr(getattr(cfg, "mcp", None), "write_enabled", True))
    protocol_version = (
        getattr(mcp_server, "MCP_PROTOCOL_VERSION", None)
        or getattr(mcp_server, "PROTOCOL_VERSION", None)
        or _DEFAULT_MCP_PROTOCOL_VERSION
    )

    base_defs = list(TOOL_DEFINITIONS or [])
    read_attr = getattr(mcp_server, "READ_TOOL_DEFINITIONS", None)
    write_attr = getattr(mcp_server, "WRITE_TOOL_DEFINITIONS", None)

    def _is_write_tool(defn: dict[str, Any]) -> bool:
        ann = defn.get("annotations")
        if isinstance(ann, dict) and ann.get("readOnlyHint") is False:
            return True
        if str(defn.get("access") or "").lower() == "write":
            return True
        return False

    read_tools: list[dict[str, Any]] = []
    write_tools: list[dict[str, Any]] = []
    seen_read: set[str] = set()
    seen_write: set[str] = set()

    if isinstance(read_attr, list):
        for t in read_attr:
            if isinstance(t, dict) and str(t.get("name") or "") not in seen_read:
                seen_read.add(str(t.get("name") or ""))
                read_tools.append(t)
    if isinstance(write_attr, list):
        for t in write_attr:
            if isinstance(t, dict) and str(t.get("name") or "") not in seen_write:
                seen_write.add(str(t.get("name") or ""))
                write_tools.append(t)

    for t in base_defs:
        if not isinstance(t, dict):
            continue
        t_name = str(t.get("name") or "")
        if _is_write_tool(t) or t_name in seen_write:
            if t_name not in seen_write:
                seen_write.add(t_name)
                write_tools.append(t)
        else:
            if t_name not in seen_read:
                seen_read.add(t_name)
                read_tools.append(t)

    combined_tools: list[dict[str, Any]] = []
    seen_combined: set[str] = set()
    candidates = [*read_tools, *write_tools] if write_enabled else read_tools
    for t in candidates:
        if not isinstance(t, dict):
            continue
        t_name = str(t.get("name") or "")
        if t_name and t_name in seen_combined:
            continue
        if t_name:
            seen_combined.add(t_name)
        combined_tools.append(t)

    snippets = build_mcp_config_snippets(sys.executable)
    return {
        "protocol_version": str(protocol_version),
        "tools": combined_tools,
        "read_tools": read_tools,
        "write_tools": write_tools,
        "write_enabled": write_enabled,
        "snippets": snippets,
        "server_command": f"{sys.executable} -m tacit.mcp.server",
    }


@router.get("/launchd/preview")
async def preview_launchd(
    request: Request,
    hour: int = Query(default=22, ge=0, le=23),
    minute: int = Query(default=0, ge=0, le=59),
) -> dict[str, Any]:
    """Return a read-only launchd plist XML preview and environment diagnosis."""
    fallback_used = False
    label = _DEFAULT_LAUNCHD_LABEL
    try:
        from tacit.scheduler import launchd as launchd_mod
        from tacit.scheduler.launchd import diagnose_environment, generate_launchd_plist
    except ImportError:
        fallback_used = True
        plist_xml = _fallback_generate_launchd_plist(hour=hour, minute=minute)
        diagnosis = _fallback_diagnose_environment()
    else:
        label = str(getattr(launchd_mod, "DEFAULT_LAUNCHD_LABEL", _DEFAULT_LAUNCHD_LABEL))
        raw_plist = generate_launchd_plist(hour=hour, minute=minute)
        plist_xml = raw_plist.decode("utf-8") if isinstance(raw_plist, bytes) else str(raw_plist)
        diag_sig = inspect.signature(diagnose_environment)
        diag_kwargs: dict[str, Any] = {}
        if "db" in diag_sig.parameters:
            diag_kwargs["db"] = _resolve_db(request)
        if "config" in diag_sig.parameters:
            diag_kwargs["config"] = load_config()
        diagnosis = _serialize_model_or_value(diagnose_environment(**diag_kwargs))

    return {
        "label": label,
        "hour": hour,
        "minute": minute,
        "plist_xml": plist_xml,
        "diagnosis": diagnosis,
        "read_only": True,
        "fallback": fallback_used,
    }


@router.get("/stream/refine")
async def stream_refine(
    request: Request,
    days: int = Query(default=7, ge=1, le=90),
    pack_id: str = Query(default=""),
    threshold: str = Query(default=""),
) -> StreamingResponse:
    """Stream CouncilPipeline refinement progress as structured JSON SSE events."""
    parsed_threshold: float | None = None
    raw_threshold = threshold.strip()
    if raw_threshold:
        try:
            parsed_threshold = float(raw_threshold)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="threshold must be a number between 5.0 and 10.0.",
            ) from exc
        if not math.isfinite(parsed_threshold) or not (5.0 <= parsed_threshold <= 10.0):
            raise HTTPException(
                status_code=400,
                detail="threshold must be between 5.0 and 10.0.",
            )

    db = _resolve_db(request)
    cfg = load_config()
    selected_pack_id = pack_id.strip() or cfg.active_pack_id

    async def event_stream() -> AsyncIterator[str]:
        from tacit.council.pipeline import CouncilPipeline

        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        last_progress = 0.0

        async def progress_cb(payload: dict[str, Any]) -> None:
            if not isinstance(payload, dict):
                return
            stage = str(payload.get("stage") or "progress")
            # Suppress pipeline's intermediate terminal callback so the SSE stream emits one
            # authoritative terminal `done` (with run & proposals counts) or `error` event.
            if stage in _TERMINAL_PROGRESS_STAGES:
                return
            raw_pct = payload.get("progress") if "progress" in payload else payload.get("percent", 0.0)
            try:
                pct = round(min(100.0, max(0.0, float(raw_pct))), 1)
            except (TypeError, ValueError):
                pct = 0.0
            event: dict[str, Any] = {
                "stage": stage,
                "message": str(payload.get("message") or ""),
                "progress": pct,
                "completed": False,
                "error": None,
            }
            for key, value in payload.items():
                if key not in ("stage", "message", "progress", "percent", "completed", "error"):
                    event[key] = value
            await queue.put(event)

        async def runner() -> None:
            try:
                pipeline = CouncilPipeline(db, cfg)
                raw_result = await pipeline.run(
                    days=days,
                    pack_id=selected_pack_id,
                    threshold=parsed_threshold,
                    progress_cb=progress_cb,
                )
                summary, proposals = _normalize_refine_result(db, raw_result)
                run_payload = _serialize_model_or_value(summary)
                proposal_counts = _count_proposals(proposals)
                message = (
                    str(run_payload.get("compression_ratio") or "")
                    if isinstance(run_payload, dict)
                    else ""
                ) or f"Refinement completed ({proposal_counts['total']} proposals)."
                done_event: dict[str, Any] = {
                    "stage": "done",
                    "message": message,
                    "progress": 100.0,
                    "completed": True,
                    "error": None,
                    "run": run_payload,
                    "proposals": proposal_counts,
                }
                if isinstance(run_payload, dict) and run_payload.get("run_id"):
                    done_event["run_id"] = run_payload["run_id"]
                await queue.put(done_event)
            except Exception as exc:
                safe_error = _redact_secret(str(exc), cfg.gateway.api_key)[:500]
                await queue.put(
                    {
                        "stage": "error",
                        "message": safe_error or "Refinement failed.",
                        "progress": 100.0,
                        "completed": True,
                        "error": safe_error or "Refinement failed.",
                    }
                )
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(runner())
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=_HEARTBEAT_INTERVAL_SECONDS)
                except asyncio.TimeoutError:
                    if task.done() and queue.empty():
                        break
                    yield _format_sse(
                        {
                            "stage": "heartbeat",
                            "message": "heartbeat",
                            "progress": last_progress,
                            "completed": False,
                            "error": None,
                        }
                    )
                    continue
                if item is None:
                    break
                try:
                    last_progress = float(item.get("progress", last_progress))
                except (TypeError, ValueError):
                    pass
                yield _format_sse(item)
                if item.get("completed"):
                    break
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
