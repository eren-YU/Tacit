"""FastAPI /api/v2 routes for Tacit standalone substrate, Folio editor/compiler, search, settings, and privacy."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from tacit.core.config import (
    PrivacyExclusionWindow,
    TacitConfig,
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
from tacit.scheduler.launchd import diagnose_environment
from tacit.security.guardrails import TZ, iso, make_event_id, parse_ts, redact
from tacit.substrate.bundler import SubstrateBundler
from tacit.substrate.discovery import detect_onboarding_environment
from tacit.substrate.plugins import dry_run_plugin, install_plugin_template, list_plugins

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ALLOWED_PROVIDERS = frozenset({"openai_compatible", "gemini_native", "anthropic_native", "local_cli", "offline"})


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


def create_v2_router(db: TacitDB) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["folio-v2"])

    @router.get("/state")
    async def get_v2_state() -> dict[str, Any]:
        cfg = load_config()
        bundles = db.list_substrate_bundles(limit=365)
        folios = db.list_folios_v2(limit=365)
        sources = _read_json(get_sources_path(), {})
        inbox_dir = get_inbox_dir()
        settings_dict = build_v2_settings_dict(cfg)
        return {
            "version": "2.1.0",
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
        return _build_substrate_day_detail(db, clean_day, include_empty=True)

    @router.post("/substrate/scan")
    async def scan_substrate(req: SubstrateScanRequest) -> dict[str, Any]:
        cfg = load_config()
        bundler = SubstrateBundler(db=db, config=cfg)
        result = await asyncio.to_thread(bundler.build_bundles, days=req.days, rescan=req.rescan)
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
        return {"todo": item, **item}

    @router.patch("/todos/{todo_id}")
    async def update_todo(todo_id: str, req: TodoPatchRequest) -> dict[str, Any]:
        item = db.toggle_daily_todo(todo_id.strip(), done=req.done)
        if item is None:
            raise HTTPException(status_code=404, detail={"code": "TODO_NOT_FOUND", "message": f"Todo not found: {todo_id}"})
        return {"todo": item, **item}

    @router.delete("/todos/{todo_id}")
    async def delete_todo(todo_id: str) -> dict[str, Any]:
        deleted = db.delete_daily_todo(todo_id.strip())
        if not deleted:
            raise HTTPException(status_code=404, detail={"code": "TODO_NOT_FOUND", "message": f"Todo not found: {todo_id}"})
        return {"ok": True, "deleted": True, "todo_id": todo_id.strip()}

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
        return {"folios": [f.model_dump() for f in folios], "count": len(folios)}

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
        return {"folio": folio.model_dump()}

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
        return {"folio": saved.model_dump()}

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
        return {"folio": folio.model_dump()}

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
                if key in {"enabled_collectors", "disabled_plugins"} and isinstance(val, list):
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

        return {
            **deleted,
            "exclusion_added": bool(req.add_exclusion),
        }

    return router
