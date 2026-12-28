"""Lightweight asyncio scheduler for Tier-1 scan, Tier-2 council refine, and Tier-3 graph/wrapped refresh."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tacit.core.config import TacitConfig
from tacit.core.db import TacitDB

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _local_now(tz_name: str) -> datetime:
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        tz = timezone.utc
    return datetime.now(tz)


class TieredScheduler:
    """Background asyncio loop orchestrating Tier-1/Tier-2/Tier-3 cognitive maintenance."""

    def __init__(self, db: TacitDB, config: TacitConfig) -> None:
        self.db = db
        self.config = config
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._running = False
        self._tick_count = 0
        self._last_tier1_monotonic = 0.0
        self._last_focus_monotonic = 0.0
        self._last_v2_scan_monotonic = time.monotonic()
        self._last_tier1_at = ""
        self._last_focus_at = ""
        self._last_v2_scan_at = ""
        self._last_tier2_date = ""
        self._last_v2_compile_date = ""
        self._last_tier3_week = ""
        self._last_error = ""

    def update_config(self, config: TacitConfig) -> None:
        """Hot-update scheduler configuration (e.g., after /config or pause toggle)."""
        self.config = config

    def start(self) -> None:
        """Start the background loop idempotently inside an active event loop."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._last_v2_scan_monotonic = time.monotonic()
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="tacit-tiered-scheduler")

    async def stop(self) -> None:
        """Stop the background loop cleanly."""
        self._running = False
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def status(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of scheduler health and schedule markers."""
        return {
            "running": self._running and self._task is not None and not self._task.done(),
            "enabled": bool(self.config.scheduler.enabled),
            "paused": bool(self.config.collection_paused),
            "focus_probe_enabled": bool(self.config.focus_probe.enabled),
            "tier1_minutes": int(self.config.scheduler.tier1_minutes),
            "tier2_hour": int(self.config.scheduler.tier2_hour),
            "tier3_weekday": int(self.config.scheduler.tier3_weekday),
            "tick_count": self._tick_count,
            "last_tier1_at": self._last_tier1_at,
            "last_focus_at": self._last_focus_at,
            "last_tier2_date": self._last_tier2_date,
            "last_tier3_week": self._last_tier3_week,
            "auto_scan_enabled": bool(self.config.auto_scan_enabled),
            "auto_scan_interval_minutes": int(self.config.auto_scan_interval_minutes),
            "auto_compile_nightly": bool(self.config.auto_compile_nightly),
            "auto_compile_hour": int(self.config.auto_compile_hour),
            "last_v2_scan_at": self._last_v2_scan_at,
            "last_v2_compile_date": self._last_v2_compile_date,
            "last_error": self._last_error,
        }

    def _sleep_seconds(self) -> float:
        if self.config.focus_probe.enabled and not self.config.collection_paused:
            return max(15.0, min(60.0, float(self.config.focus_probe.interval_seconds)))
        return 30.0

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive loop guard
                self._last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("TieredScheduler tick failed")

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._sleep_seconds())
            except asyncio.TimeoutError:
                continue

    async def _tick(self) -> None:
        self._tick_count += 1
        cfg = self.config
        if cfg.collection_paused:
            return

        now_mono = time.monotonic()
        now_local = _local_now(cfg.timezone)
        today_key = now_local.strftime("%Y-%m-%d")

        # v2.2 free standalone substrate refresh cadence.
        if cfg.auto_scan_enabled:
            v2_interval = float(cfg.auto_scan_interval_minutes) * 60.0
            if now_mono - self._last_v2_scan_monotonic >= v2_interval:
                await self._run_v2_substrate_scan(cfg)
                self._last_v2_scan_monotonic = now_mono

        # v2.2 optional nightly Folio auto-compile (only when opted in & API key configured).
        if (
            cfg.auto_compile_nightly
            and now_local.hour >= cfg.auto_compile_hour
            and self._last_v2_compile_date != today_key
        ):
            if await self._run_v2_nightly_compile(cfg, today_key):
                self._last_v2_compile_date = today_key

        if not cfg.scheduler.enabled:
            return

        # Optional focus snapshot inside Tier-1 cadence.
        if cfg.focus_probe.enabled and (
            now_mono - self._last_focus_monotonic >= float(cfg.focus_probe.interval_seconds)
        ):
            await self._run_focus_snapshot(cfg)
            self._last_focus_monotonic = now_mono

        # Tier-1: incremental trace collection & graph refresh.
        tier1_interval = float(cfg.scheduler.tier1_minutes) * 60.0
        if now_mono - self._last_tier1_monotonic >= tier1_interval:
            await self._run_tier1(cfg)
            self._last_tier1_monotonic = now_mono

        # Tier-2: daily council refine once local hour reaches tier2_hour.
        if now_local.hour >= cfg.scheduler.tier2_hour and self._last_tier2_date != today_key:
            await self._run_tier2(cfg)
            self._last_tier2_date = today_key

        # Tier-3: weekly graph rebuild & Wrapped snapshot.
        iso_year, iso_week, _ = now_local.isocalendar()
        week_key = f"{iso_year}-W{iso_week:02d}"
        if now_local.weekday() == cfg.scheduler.tier3_weekday and self._last_tier3_week != week_key:
            await self._run_tier3(cfg)
            self._last_tier3_week = week_key

    async def _run_v2_substrate_scan(self, cfg: TacitConfig) -> None:
        try:
            from tacit.substrate.bundler import SubstrateBundler

            bundler = SubstrateBundler(db=self.db, config=cfg)
            await asyncio.to_thread(bundler.build_bundles, days=2, rescan=False)
            self._last_v2_scan_at = _utc_now_iso()
            self._last_error = ""
        except Exception as exc:
            self._last_error = f"v2_scan: {exc}"
            logger.warning("v2 substrate auto-scan failed: %s", exc)

    async def _run_v2_nightly_compile(self, cfg: TacitConfig, today_key: str) -> bool:
        from tacit.core.config import resolve_runtime_api_key

        api_key, _ = resolve_runtime_api_key(cfg)
        if not api_key:
            return False
        try:
            from tacit.folio.compiler import FolioLLMCompiler
            from tacit.substrate.bundler import SubstrateBundler

            bundler = SubstrateBundler(db=self.db, config=cfg)
            await asyncio.to_thread(bundler.build_bundles, days=2, rescan=False)
            self._last_v2_scan_at = _utc_now_iso()

            bundles = self.db.list_substrate_bundles(limit=2)
            target_day = ""
            for b in bundles:
                d = str(b.get("day") or "")
                if not d:
                    continue
                existing = self.db.get_folio_v2(d)
                if existing and existing.get("userEdited") is True:
                    continue
                if d == today_key or not existing or existing.get("bundleSha256") != b.get("bundle_sha256"):
                    target_day = d
                    break
            if target_day:
                compiler = FolioLLMCompiler(db=self.db, config=cfg)
                await compiler.compile_day(target_day, force=False)
            self._last_error = ""
            return True
        except Exception as exc:
            self._last_error = f"v2_compile: {exc}"
            logger.warning("v2 nightly compile failed: %s", exc)
            return False

    async def _run_focus_snapshot(self, cfg: TacitConfig) -> None:
        try:
            from tacit.collectors.focus_probe import capture_single_focus_snapshot

            event = await asyncio.to_thread(capture_single_focus_snapshot, cfg)
            if event is not None:
                await asyncio.to_thread(self.db.upsert_events, [event])
                self._last_focus_at = _utc_now_iso()
        except Exception as exc:
            self._last_error = f"focus_probe: {exc}"
            logger.warning("Focus probe snapshot skipped: %s", exc)

    async def _run_tier1(self, cfg: TacitConfig) -> None:
        try:
            from tacit.collectors.orchestrator import CollectorOrchestrator

            orchestrator = CollectorOrchestrator(self.db, cfg)
            await asyncio.to_thread(
                orchestrator.run_scan,
                days=2,
                rescan=False,
                rebuild_graph=True,
            )
            now_iso = _utc_now_iso()
            self._last_tier1_at = now_iso
            await asyncio.to_thread(self.db.set_meta, "last_scan_at", now_iso, now_iso)
            self._last_error = ""
        except Exception as exc:
            self._last_error = f"tier1: {exc}"
            logger.warning("Tier-1 incremental scan failed: %s", exc)

    async def _run_tier2(self, cfg: TacitConfig) -> None:
        try:
            from tacit.council.pipeline import CouncilPipeline

            pipeline = CouncilPipeline(self.db, cfg)
            await pipeline.run(
                days=2,
                pack_id=cfg.active_pack_id,
                threshold=cfg.red_team_threshold,
                progress_cb=None,
            )
            self._last_error = ""
        except Exception as exc:
            self._last_error = f"tier2: {exc}"
            logger.warning("Tier-2 daily council refine failed: %s", exc)

    async def _run_tier3(self, cfg: TacitConfig) -> None:
        try:
            from tacit.graph.causal_atlas import build_project_threads
            from tacit.graph.episodes import build_episodes_from_events
            from tacit.graph.wrapped import build_wrapped_report

            def _refresh() -> dict[str, Any]:
                events = self.db.get_events(limit=20000)
                episodes = build_episodes_from_events(events)
                self.db.replace_episodes(episodes, clear_all=True)

                proposals = self.db.get_proposals(status="all", limit=1000)
                threads = build_project_threads(episodes, proposals)
                self.db.replace_threads(threads, clear_all=True)

                cutoff_day = (datetime.now(timezone.utc) - timedelta(days=6)).strftime("%Y-%m-%d")
                week_events = [e for e in events if e.day >= cutoff_day]
                week_episodes = [ep for ep in episodes if ep.day >= cutoff_day]
                week_proposals = [p for p in proposals if (p.created_at or "")[:10] >= cutoff_day]
                runs = [r for r in self.db.get_runs(limit=100) if (r.started_at or "")[:10] >= cutoff_day]
                report = build_wrapped_report(
                    week_events,
                    week_episodes,
                    threads,
                    week_proposals,
                    runs,
                    period_label="Weekly Wrapped",
                )
                return report.model_dump()

            snapshot = await asyncio.to_thread(_refresh)
            now_iso = _utc_now_iso()
            await asyncio.to_thread(self.db.set_meta, "latest_weekly_wrapped", snapshot, now_iso)
            self._last_error = ""
        except Exception as exc:
            self._last_error = f"tier3: {exc}"
            logger.warning("Tier-3 weekly refresh failed: %s", exc)
