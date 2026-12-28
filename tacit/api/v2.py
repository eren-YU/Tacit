"""FastAPI /api/v2 routes for Tacit standalone substrate, Folio editor/compiler, search, settings, and privacy."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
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
from tacit.folio.compiler import FolioLLMCompiler, test_gateway_connection
from tacit.folio.schema import ApiKeyRequiredError
from tacit.scheduler.launchd import diagnose_environment
from tacit.security.guardrails import TZ, iso
from tacit.substrate.bundler import SubstrateBundler

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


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
    api_key: str | None = None
    timeout_seconds: int | None = None
    keep_existing: bool = True


class V2IncinerateRequest(BaseModel):
    start_day: str
    end_day: str
    add_exclusion: bool = False
    reason: str = ""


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
            "silent_filter_enabled": cfg.silent_filter_enabled,
            "exclude_self_repo": cfg.exclude_self_repo,
            "last_substrate_scan_at": db.get_meta("last_substrate_scan_at", ""),
        }

    @router.get("/substrate/{day}")
    async def get_substrate_day(day: str) -> dict[str, Any]:
        clean_day = _validate_day_param(day)
        day_dir = get_bundles_dir() / clean_day
        manifest = _read_json(day_dir / "manifest.json", None) or db.get_substrate_bundle(clean_day)
        if not manifest:
            raise HTTPException(status_code=404, detail=f"No substrate bundle found for {clean_day}")
        return {
            "manifest": manifest,
            "proofs": _read_json(day_dir / "proofs.json", []),
            "decisions": _read_json(day_dir / "decisions.json", []),
            "open_leads": _read_json(day_dir / "open_leads.json", []),
            "coverage": _read_json(day_dir / "coverage.json", {}),
        }

    @router.post("/substrate/scan")
    async def scan_substrate(req: SubstrateScanRequest) -> dict[str, Any]:
        cfg = load_config()
        bundler = SubstrateBundler(db=db, config=cfg)
        result = await asyncio.to_thread(bundler.build_bundles, days=req.days, rescan=req.rescan)
        return result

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
            gw_patch = dict(gw_patch)
            gw_patch.pop("has_api_key", None)
            gw_patch.pop("key_source", None)
            keep_existing = bool(gw_patch.pop("keep_existing", True))

            if "provider" in gw_patch and gw_patch["provider"] is not None:
                if gw_patch["provider"] not in {"openai_compatible", "gemini_native", "local_cli", "offline"}:
                    raise HTTPException(
                        status_code=400,
                        detail={"code": "INVALID_GATEWAY", "message": f"Unsupported provider: {gw_patch['provider']}"},
                    )
                merged["gateway"]["provider"] = gw_patch["provider"]
            if "base_url" in gw_patch and gw_patch["base_url"] is not None:
                b_url = str(gw_patch["base_url"]).strip()
                if b_url:
                    merged["gateway"]["base_url"] = b_url
            if "model_folio" in gw_patch and gw_patch["model_folio"] is not None:
                m_fol = str(gw_patch["model_folio"]).strip()
                if m_fol:
                    merged["gateway"]["model_folio"] = m_fol
            if "timeout_seconds" in gw_patch and gw_patch["timeout_seconds"] is not None:
                merged["gateway"]["timeout_seconds"] = int(gw_patch["timeout_seconds"])
            if "api_key" in gw_patch:
                incoming = "" if gw_patch["api_key"] is None else str(gw_patch["api_key"]).strip()
                if is_masked_key(incoming) or (not incoming and keep_existing):
                    merged["gateway"]["api_key"] = existing_cfg.gateway.api_key
                else:
                    merged["gateway"]["api_key"] = incoming

        for key, val in clean_patch.items():
            if key in merged and val is not None:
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

    @router.put("/gateway")
    async def update_gateway(req: GatewayUpdateRequest, request: Request) -> dict[str, Any]:
        cfg = load_config()
        if req.provider in {"openai_compatible", "gemini_native", "local_cli", "offline"}:
            cfg.gateway.provider = req.provider  # type: ignore[assignment]
        if req.base_url is not None and req.base_url.strip():
            cfg.gateway.base_url = req.base_url.strip()
        if req.model_folio is not None and req.model_folio.strip():
            cfg.gateway.model_folio = req.model_folio.strip()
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
