"""FastAPI REST backend and SPA host for Tacit Cognitive Work OS."""

from __future__ import annotations

import asyncio
import copy
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

import yaml
from fastapi import APIRouter, Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from tacit import __version__ as TACIT_VERSION
from tacit import __version__ as _TACIT_VERSION
from tacit.core.config import (
    PrivacyExclusionWindow,
    TacitConfig,
    get_repo_root,
    is_masked_key,
    load_config,
    save_config,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import (
    AcceptProposalRequest,
    CouncilPack,
    CouncilRunSummary,
    DashboardOverview,
    DismissProposalRequest,
    IncinerateRequest,
    IntentEpisode,
    ProjectThread,
    ProposalCard,
    ProposalDetail,
    ProposalStatus,
    RefineRequest,
    ReforgeProposalRequest,
    ScanRequest,
    ScanResult,
    SearchHit,
    TasteRule,
    TasteRuleCreateRequest,
    TraceEvent,
    WrappedReport,
)
from tacit.scheduler.tiered_scheduler import TieredScheduler
from tacit.shippers.content_shipper import (
    export_wrapped_markdown,
    render_wrapped_html,
    ship_content,
)
from tacit.shippers.skill_shipper import ship_skill

_DEFAULT_APP: FastAPI | None = None
_PACKAGED_WEB_DIST = Path(__file__).resolve().parents[1] / "_web_dist"


class ProposalsResponse(BaseModel):
    proposals: list[ProposalCard]
    counts: dict[ProposalStatus, int]
    threshold: float


class PackYamlRequest(BaseModel):
    yaml_text: str


class TasteRuleToggleRequest(BaseModel):
    active: bool


class PrivacyPauseRequest(BaseModel):
    paused: bool


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in patch.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


def _hydrate_proposal_detail(db: TacitDB, prop: ProposalCard) -> ProposalDetail:
    resolved_events = db.get_events_by_ids(prop.anchor_event_ids)
    resolved_episodes = db.get_episodes_by_ids(prop.episode_ids)
    return ProposalDetail(
        **prop.model_dump(),
        resolved_events=resolved_events,
        resolved_episodes=resolved_episodes,
    )


def _get_threads_with_proposals(
    db: TacitDB,
    episodes: list[IntentEpisode] | None = None,
    proposals: list[ProposalCard] | None = None,
) -> list[ProjectThread]:
    from tacit.graph.causal_atlas import build_project_threads

    ep_list = episodes if episodes is not None else db.get_episodes(limit=5000)
    prop_list = proposals if proposals is not None else db.get_proposals(status="all", limit=1000)
    if ep_list:
        return build_project_threads(ep_list, prop_list)

    stored_threads = db.get_threads()
    if not stored_threads or not prop_list:
        return stored_threads

    props_by_project: dict[str, list[str]] = {}
    for prop in prop_list:
        if prop.project:
            props_by_project.setdefault(prop.project, []).append(prop.proposal_id)

    for thread in stored_threads:
        matched = props_by_project.get(thread.project, [])
        if matched:
            combined = list(dict.fromkeys([*thread.proposal_ids, *matched]))
            thread.proposal_ids = combined
    return stored_threads


def _build_wrapped_for_days(db: TacitDB, days: int) -> WrappedReport:
    from tacit.graph.wrapped import build_wrapped_report

    cutoff_day = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime("%Y-%m-%d")
    all_events = db.get_events(limit=25000)
    events = [ev for ev in all_events if ev.day >= cutoff_day]
    all_episodes = db.get_episodes(limit=5000)
    episodes = [ep for ep in all_episodes if ep.day >= cutoff_day]
    all_proposals = db.get_proposals(status="all", limit=1000)
    proposals = [p for p in all_proposals if (p.created_at or "")[:10] >= cutoff_day]
    threads = _get_threads_with_proposals(db, episodes=episodes, proposals=proposals)
    runs = [r for r in db.get_runs(limit=100) if (r.started_at or "")[:10] >= cutoff_day]

    if days == 7:
        label = "Weekly Wrapped"
    elif days == 30:
        label = "Monthly Wrapped"
    elif days == 90:
        label = "Quarterly Wrapped"
    else:
        label = f"Last {days} Days"

    return build_wrapped_report(
        events,
        episodes,
        threads,
        proposals,
        runs,
        period_label=label,
    )


def _compute_compression_ratio(
    latest_run: CouncilRunSummary | None,
    total_events: int,
    proposal_count: int,
) -> str:
    if latest_run and latest_run.compression_ratio:
        return latest_run.compression_ratio
    if total_events <= 0:
        return "—"
    if proposal_count <= 0:
        return f"{total_events:,}:0"
    ratio = total_events / proposal_count
    return f"{ratio:.0f}:1"


def _normalize_refine_result(
    db: TacitDB,
    raw_result: Any,
) -> tuple[CouncilRunSummary | None, list[ProposalCard]]:
    if isinstance(raw_result, tuple) and len(raw_result) == 2:
        summary, proposals = raw_result
        return summary, list(proposals)
    if isinstance(raw_result, dict):
        summary = raw_result.get("run")
        proposals = list(raw_result.get("proposals", []))
        return summary, proposals
    if isinstance(raw_result, CouncilRunSummary):
        proposals = [
            p for p in db.get_proposals(status="all", limit=200) if p.run_id == raw_result.run_id
        ]
        return raw_result, proposals
    runs = db.get_runs(limit=1)
    summary = runs[0] if runs else None
    proposals = (
        [p for p in db.get_proposals(status="all", limit=200) if summary and p.run_id == summary.run_id]
        if summary
        else []
    )
    return summary, proposals


def create_app(db_path: Path | None = None, serve_static: bool = True) -> FastAPI:
    """Create an isolated FastAPI application bound to the given SQLite path."""
    db = TacitDB(db_path=db_path)
    scheduler = TieredScheduler(db, load_config())

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        scheduler.update_config(load_config())
        scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()

    app = FastAPI(
        title="Tacit OS API",
        version=_TACIT_VERSION,
        description="Local-first Personal Daily Folio Time Machine & Standalone Raw Substrate",
        lifespan=lifespan,
    )
    app.state.db = db
    app.state.scheduler = scheduler

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:7420",
            "http://127.0.0.1:7420",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    api = APIRouter(prefix="/api/v1")

    @api.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "tacit-os",
            "version": TACIT_VERSION,
            "db_path": str(db.path),
            "scheduler": scheduler.status(),
        }

    @api.get("/overview", response_model=DashboardOverview)
    async def get_overview() -> DashboardOverview:
        from tacit.council.packs import get_pack
        from tacit.graph.context_restore import build_morning_capsule

        cfg = load_config()
        pack = get_pack(cfg.active_pack_id)
        pack_name = pack.name if pack else cfg.active_pack_id

        total_events = db.count_events()
        episodes = db.get_episodes(limit=5000)
        proposals = db.get_proposals(status="all", limit=1000)
        threads = _get_threads_with_proposals(db, episodes=episodes, proposals=proposals)
        counts = db.count_proposals_by_status()
        runs = db.get_runs(limit=100)
        latest_run = runs[0] if runs else None
        collectors = db.get_collector_statuses()
        capsule = build_morning_capsule(episodes, threads, proposals)

        last_scan_at = db.get_meta("last_scan_at", "") or ""
        if not last_scan_at and collectors:
            last_scan_at = max((c.last_checked_at for c in collectors if c.last_checked_at), default="")

        total_dead_ends = sum(len(ep.dead_ends) for ep in episodes)
        total_tokens_burned = sum(r.total_tokens for r in runs)
        compression_ratio = _compute_compression_ratio(
            latest_run, total_events, counts["inbox"] + counts["accepted"]
        )

        return DashboardOverview(
            collection_paused=cfg.collection_paused,
            onboarding_completed=cfg.onboarding_completed,
            active_pack_id=cfg.active_pack_id,
            active_pack_name=pack_name,
            red_team_threshold=cfg.red_team_threshold,
            total_events=total_events,
            total_episodes=len(episodes),
            total_threads=len(threads),
            inbox_count=counts["inbox"],
            accepted_count=counts["accepted"],
            dismissed_count=counts["dismissed"],
            intercepted_count=counts["intercepted"],
            total_dead_ends=total_dead_ends,
            total_tokens_burned=total_tokens_burned,
            compression_ratio=compression_ratio,
            latest_run=latest_run,
            morning_capsule=capsule,
            collectors=collectors,
            last_scan_at=last_scan_at,
            gateway_mode=cfg.gateway.provider,
            gateway_has_key=bool(cfg.gateway.api_key),
            focus_probe_enabled=cfg.focus_probe.enabled,
            scheduler_enabled=cfg.scheduler.enabled,
        )

    @api.get("/proposals", response_model=ProposalsResponse)
    async def list_proposals(
        status: str = Query(default="inbox"),
        proposal_type: str = Query(default="all"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> ProposalsResponse:
        cfg = load_config()
        proposals = db.get_proposals(status=status, proposal_type=proposal_type, limit=limit)
        raw_counts = db.count_proposals_by_status()
        counts: dict[ProposalStatus, int] = {
            "inbox": raw_counts.get("inbox", 0),
            "accepted": raw_counts.get("accepted", 0),
            "dismissed": raw_counts.get("dismissed", 0),
            "intercepted": raw_counts.get("intercepted", 0),
        }
        return ProposalsResponse(
            proposals=proposals,
            counts=counts,
            threshold=cfg.red_team_threshold,
        )

    @api.get("/proposals/{proposal_id}", response_model=ProposalDetail)
    async def get_proposal_detail(proposal_id: str) -> ProposalDetail:
        prop = db.get_proposal(proposal_id)
        if prop is None:
            raise HTTPException(status_code=404, detail=f"Proposal '{proposal_id}' not found")
        return _hydrate_proposal_detail(db, prop)

    @api.post("/proposals/{proposal_id}/accept", response_model=ProposalCard)
    async def accept_proposal(proposal_id: str, req: AcceptProposalRequest) -> ProposalCard:
        prop = db.get_proposal(proposal_id)
        if prop is None:
            raise HTTPException(status_code=404, detail=f"Proposal '{proposal_id}' not found")

        cfg = load_config()
        try:
            if prop.proposal_type == "skill":
                targets = req.targets if req.targets else list(cfg.skill_targets)
                written = ship_skill(prop, targets, custom_dir=req.custom_dir)
            else:
                export_dir = (
                    req.custom_dir.strip()
                    or (req.targets[0].strip() if req.targets else "")
                    or cfg.export_dir
                )
                written = ship_content(prop, export_dir, fmt=req.export_format)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Failed to ship artifact: {exc}") from exc

        prop.status = "accepted"
        prop.shipped_targets = list(dict.fromkeys([*prop.shipped_targets, *written]))
        prop.updated_at = _utc_now_iso()
        db.upsert_proposal(prop)
        return prop

    @api.post("/proposals/{proposal_id}/dismiss", response_model=ProposalCard)
    async def dismiss_proposal(proposal_id: str, req: DismissProposalRequest) -> ProposalCard:
        prop = db.get_proposal(proposal_id)
        if prop is None:
            raise HTTPException(status_code=404, detail=f"Proposal '{proposal_id}' not found")

        prop.status = "dismissed"
        prop.dismiss_reason = req.reason.strip()
        prop.updated_at = _utc_now_iso()
        db.upsert_proposal(prop)

        if req.create_taste_rule:
            from tacit.council.taste_memory import create_rule_from_dismiss

            rule = create_rule_from_dismiss(prop, req.reason, req.rule_kind, req.rule_text)
            db.upsert_taste_rule(rule)

        return prop

    @api.post("/proposals/{proposal_id}/reforge", response_model=ProposalDetail)
    async def reforge_proposal(proposal_id: str, req: ReforgeProposalRequest) -> ProposalDetail:
        prop = db.get_proposal(proposal_id)
        if prop is None:
            raise HTTPException(status_code=404, detail=f"Proposal '{proposal_id}' not found")
        instruction = req.instruction.strip()
        if not instruction:
            raise HTTPException(status_code=400, detail="Reforge instruction must not be empty.")

        from tacit.council.pipeline import CouncilPipeline

        cfg = load_config()
        pipeline = CouncilPipeline(db, cfg)
        updated = await pipeline.interactive_reforge(proposal_id, instruction)
        if isinstance(updated, ProposalDetail):
            return updated
        if isinstance(updated, ProposalCard):
            return _hydrate_proposal_detail(db, updated)
        reloaded = db.get_proposal(proposal_id)
        if reloaded is None:
            raise HTTPException(status_code=404, detail=f"Proposal '{proposal_id}' not found after reforge")
        return _hydrate_proposal_detail(db, reloaded)

    @api.get("/episodes", response_model=list[IntentEpisode])
    async def list_episodes(
        day: str = Query(default=""),
        project: str = Query(default=""),
        limit: int = Query(default=200, ge=1, le=2000),
    ) -> list[IntentEpisode]:
        return db.get_episodes(
            day=day.strip() or None,
            project=project.strip() or None,
            limit=limit,
        )

    @api.get("/episodes/{episode_id}/events", response_model=list[TraceEvent])
    async def get_episode_events(episode_id: str) -> list[TraceEvent]:
        matches = db.get_episodes_by_ids([episode_id])
        if not matches:
            raise HTTPException(status_code=404, detail=f"Episode '{episode_id}' not found")
        return db.get_events_by_ids(matches[0].anchor_event_ids)

    @api.get("/atlas", response_model=list[ProjectThread])
    async def get_atlas() -> list[ProjectThread]:
        return _get_threads_with_proposals(db)

    @api.get("/wrapped", response_model=WrappedReport)
    async def get_wrapped(days: int = Query(default=7, ge=1, le=365)) -> WrappedReport:
        return _build_wrapped_for_days(db, days)

    @api.get("/wrapped/export")
    async def export_wrapped(
        days: int = Query(default=7, ge=1, le=365),
        format: str = Query(default="html", pattern="^(html|md)$"),
    ) -> Response:
        report = _build_wrapped_for_days(db, days)
        if format == "md":
            content = export_wrapped_markdown(report)
            return Response(
                content=content,
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="tacit-wrapped-{days}d.md"'},
            )
        content = render_wrapped_html(report)
        return Response(
            content=content,
            media_type="text/html; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="tacit-wrapped-{days}d.html"'},
        )

    @api.get("/search", response_model=list[SearchHit])
    async def search(
        q: str = Query(default=""),
        limit: int = Query(default=30, ge=1, le=100),
    ) -> list[SearchHit]:
        if not q.strip():
            return []
        return db.search_fts(q, limit=limit)

    @api.get("/packs", response_model=list[CouncilPack])
    async def get_packs() -> list[CouncilPack]:
        from tacit.council.packs import list_packs

        return list_packs()

    @api.post("/packs", response_model=CouncilPack)
    async def create_pack(body: PackYamlRequest) -> CouncilPack:
        if not body.yaml_text.strip():
            raise HTTPException(status_code=400, detail="yaml_text must not be empty.")
        from tacit.council.packs import save_custom_pack

        try:
            return save_custom_pack(body.yaml_text)
        except (ValueError, yaml.YAMLError, ValidationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @api.post("/packs/{pack_id}/activate")
    async def activate_pack(pack_id: str) -> dict[str, Any]:
        from tacit.council.packs import get_pack

        try:
            pack = get_pack(pack_id, strict=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Council pack '{pack_id}' not found") from exc
        if pack is None:
            raise HTTPException(status_code=404, detail=f"Council pack '{pack_id}' not found")
        cfg = load_config()
        cfg.active_pack_id = pack.pack_id
        save_config(cfg)
        scheduler.update_config(cfg)
        return {
            "active_pack_id": pack.pack_id,
            "active_pack_name": pack.name,
            "config": cfg.masked_dict(),
        }

    @api.get("/taste-rules", response_model=list[TasteRule])
    async def list_taste_rules() -> list[TasteRule]:
        return db.get_taste_rules(active_only=False)

    @api.post("/taste-rules", response_model=TasteRule)
    async def create_taste_rule(req: TasteRuleCreateRequest) -> TasteRule:
        text = req.rule_text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="rule_text must not be empty.")
        rule = TasteRule(
            rule_id=f"rule-{uuid4().hex[:12]}",
            kind=req.kind,
            rule_text=text,
            source_proposal_id=req.source_proposal_id,
            weight=req.weight,
            active=True,
            created_at=_utc_now_iso(),
        )
        db.upsert_taste_rule(rule)
        return rule

    @api.patch("/taste-rules/{rule_id}", response_model=TasteRule)
    async def toggle_taste_rule(rule_id: str, body: TasteRuleToggleRequest) -> TasteRule:
        updated = db.toggle_taste_rule(rule_id, body.active)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Taste rule '{rule_id}' not found")
        return updated

    @api.delete("/taste-rules/{rule_id}")
    async def delete_taste_rule(rule_id: str) -> dict[str, Any]:
        deleted = db.delete_taste_rule(rule_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Taste rule '{rule_id}' not found")
        return {"deleted": True, "rule_id": rule_id}

    @api.get("/config")
    async def get_config() -> dict[str, Any]:
        return load_config().masked_dict()

    @api.put("/config")
    async def update_config(patch: dict[str, Any] = Body(...)) -> dict[str, Any]:
        existing_cfg = load_config()
        existing_raw = existing_cfg.model_dump()
        existing_key = existing_cfg.gateway.api_key

        clean_patch = copy.deepcopy(patch)
        gw_patch = clean_patch.get("gateway")
        if isinstance(gw_patch, dict):
            gw_patch.pop("has_api_key", None)
            keep_existing = bool(gw_patch.pop("keep_existing", True))
            if "api_key" in gw_patch:
                incoming = gw_patch["api_key"]
                incoming_str = "" if incoming is None else str(incoming)
                if is_masked_key(incoming_str) or (not incoming_str.strip() and keep_existing):
                    gw_patch["api_key"] = existing_key
                else:
                    gw_patch["api_key"] = incoming_str.strip()
            else:
                gw_patch["api_key"] = existing_key

        merged = _deep_merge(existing_raw, clean_patch)
        try:
            updated_cfg = TacitConfig.model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        save_config(updated_cfg)
        scheduler.update_config(updated_cfg)
        return updated_cfg.masked_dict()

    @api.post("/config/test-gateway")
    async def test_gateway() -> dict[str, Any]:
        from tacit.council.gateway import create_gateway

        cfg = load_config()
        gateway = create_gateway(cfg.gateway)
        result = await gateway.test_connection()
        if isinstance(result, dict):
            return result
        return {"ok": bool(result), "provider": cfg.gateway.provider}

    @api.post("/scan", response_model=ScanResult)
    async def run_scan(req: ScanRequest) -> ScanResult:
        from tacit.collectors.orchestrator import CollectorOrchestrator

        cfg = load_config()
        orchestrator = CollectorOrchestrator(db, cfg)
        result = await asyncio.to_thread(
            orchestrator.run_scan,
            days=req.days,
            rescan=req.rescan,
            rebuild_graph=req.rebuild_graph,
        )
        now_iso = _utc_now_iso()
        db.set_meta("last_scan_at", now_iso, now_iso)
        return result

    @api.post("/refine")
    async def run_refine(req: RefineRequest) -> dict[str, Any]:
        from tacit.council.pipeline import CouncilPipeline

        cfg = load_config()
        pack_id = req.pack_id or cfg.active_pack_id
        threshold = req.threshold if req.threshold is not None else cfg.red_team_threshold
        pipeline = CouncilPipeline(db, cfg)
        raw_result = await pipeline.run(
            days=req.days,
            pack_id=pack_id,
            threshold=threshold,
            progress_cb=None,
        )
        summary, proposals = _normalize_refine_result(db, raw_result)
        return {
            "run": summary.model_dump() if isinstance(summary, BaseModel) else summary,
            "proposals": [p.model_dump() if isinstance(p, BaseModel) else p for p in proposals],
        }

    @api.get("/runs", response_model=list[CouncilRunSummary])
    async def list_runs(limit: int = Query(default=20, ge=1, le=200)) -> list[CouncilRunSummary]:
        return db.get_runs(limit=limit)

    @api.post("/privacy/pause")
    async def set_privacy_pause(body: PrivacyPauseRequest) -> dict[str, bool]:
        cfg = load_config()
        cfg.collection_paused = body.paused
        save_config(cfg)
        scheduler.update_config(cfg)
        return {"collection_paused": cfg.collection_paused}

    @api.post("/privacy/incinerate")
    async def incinerate(req: IncinerateRequest) -> dict[str, Any]:
        if not req.start_at.strip() or not req.end_at.strip():
            raise HTTPException(status_code=400, detail="start_at and end_at are required.")
        if req.start_at > req.end_at:
            raise HTTPException(status_code=400, detail="start_at must be <= end_at.")

        deleted = db.incinerate_window(req.start_at, req.end_at)
        cfg = load_config()
        if req.add_exclusion:
            window = PrivacyExclusionWindow(
                id=f"excl-{uuid4().hex[:10]}",
                start_at=req.start_at,
                end_at=req.end_at,
                reason=req.reason.strip(),
                created_at=_utc_now_iso(),
            )
            cfg.privacy_exclusions.append(window)
            save_config(cfg)
            scheduler.update_config(cfg)

        return {
            **deleted,
            "exclusion_added": req.add_exclusion,
            "privacy_exclusions": [e.model_dump() for e in cfg.privacy_exclusions],
        }

    @api.post("/onboarding/complete")
    async def complete_onboarding() -> dict[str, bool]:
        cfg = load_config()
        cfg.onboarding_completed = True
        save_config(cfg)
        scheduler.update_config(cfg)
        return {"onboarding_completed": True}

    app.state.db = db
    app.include_router(api)
    from tacit.api.v2 import create_v2_router

    app.include_router(create_v2_router(db))
    try:
        from tacit.api.streaming import router as streaming_router

        app.include_router(streaming_router)
    except ImportError:
        pass

    dist_dir = _PACKAGED_WEB_DIST if _PACKAGED_WEB_DIST.is_dir() else get_repo_root() / "web" / "dist"
    if serve_static and dist_dir.is_dir():
        dist_root = dist_dir.resolve()
        assets_dir = dist_root / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        index_file = dist_root / "index.html"

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> Response:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            if full_path:
                candidate = (dist_root / full_path).resolve()
                if candidate.is_relative_to(dist_root) and candidate.is_file():
                    return FileResponse(str(candidate))
            if index_file.is_file():
                return FileResponse(str(index_file))
            raise HTTPException(status_code=404, detail="Frontend build not found")

    return app


def get_app() -> FastAPI:
    """Return a lazily instantiated default FastAPI app."""
    global _DEFAULT_APP
    if _DEFAULT_APP is None:
        _DEFAULT_APP = create_app()
    return _DEFAULT_APP
