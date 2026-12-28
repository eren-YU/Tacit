"""Collector orchestrator coordinating all read-only ingestion sources and graph rebuilds."""

from __future__ import annotations

import importlib
import logging
import pkgutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import tacit.collectors as collectors_pkg
from tacit.collectors.base import BaseCollector, CollectorContext, CollectorResult
from tacit.collectors.focus_probe import FocusProbeCollector
from tacit.collectors.git_harbor import GitCollector, HarborCollector
from tacit.collectors.obsidian_feishu import FeishuCollector, ObsidianCollector
from tacit.core.config import TacitConfig, load_config
from tacit.core.db import TacitDB
from tacit.core.schemas import CollectorStatus, ScanResult, TraceEvent
from tacit.security.guardrails import TZ, iso, redact

logger = logging.getLogger(__name__)

EXTERNAL_COLLECTOR_NAMES = (
    "AGYCollector",
    "CodexCollector",
    "CodexMemoryCollector",
    "ClaudeCodeCollector",
    "DeepSeekHarnessCollector",
    "ZCodeCollector",
)

PREFERRED_COLLECTOR_MODULES = (
    "tacit.collectors.ai_sessions",
    "tacit.collectors.sessions",
    "tacit.collectors.agents",
    "tacit.collectors.agy",
    "tacit.collectors.codex",
    "tacit.collectors.claude_code",
    "tacit.collectors.deepseek_harness",
    "tacit.collectors.zcode",
)

OWN_MODULES = {"base", "git_harbor", "obsidian_feishu", "focus_probe", "orchestrator"}


def _resolve_tz(tz_name: str) -> Any:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return TZ


def _discover_external_collectors() -> tuple[list[BaseCollector], list[str]]:
    found_classes: dict[str, type[BaseCollector]] = {}
    candidate_modules = list(PREFERRED_COLLECTOR_MODULES)

    try:
        for mod_info in pkgutil.iter_modules(collectors_pkg.__path__):
            if mod_info.name in OWN_MODULES:
                continue
            full_name = f"tacit.collectors.{mod_info.name}"
            if full_name not in candidate_modules:
                candidate_modules.append(full_name)
    except Exception as exc:
        logger.debug("collector package scan skipped: %s", exc)

    for module_name in candidate_modules:
        if len(found_classes) == len(EXTERNAL_COLLECTOR_NAMES):
            break
        try:
            mod = importlib.import_module(module_name)
        except ModuleNotFoundError:
            continue
        except Exception as exc:
            logger.warning("Failed importing collector module %s: %s", module_name, exc)
            continue

        for cls_name in EXTERNAL_COLLECTOR_NAMES:
            if cls_name in found_classes:
                continue
            cls = getattr(mod, cls_name, None)
            if isinstance(cls, type) and issubclass(cls, BaseCollector):
                found_classes[cls_name] = cls

    instances: list[BaseCollector] = []
    missing: list[str] = []
    for cls_name in EXTERNAL_COLLECTOR_NAMES:
        cls = found_classes.get(cls_name)
        if cls is None:
            missing.append(cls_name)
            continue
        try:
            instances.append(cls())
        except Exception as exc:
            logger.warning("Failed instantiating %s: %s", cls_name, exc)
            missing.append(cls_name)

    return instances, missing


def _make_error_status(source: str, message: str, now_iso: str, elapsed: float, state: str = "error") -> CollectorStatus:
    return CollectorStatus(
        source=source,
        state=state,
        events_found=0,
        errors=[redact(message)[:240]],
        last_checked_at=now_iso,
        limits="",
        elapsed_seconds=round(elapsed, 3),
    )


class CollectorOrchestrator:
    """Runs all registered read-only collectors safely and rebuilds the cognitive graph."""

    def __init__(self, db: TacitDB | None = None, config: TacitConfig | None = None) -> None:
        self.db = db if db is not None else TacitDB()
        self.config = config if config is not None else load_config()
        self.collectors: list[BaseCollector] = self._build_collectors()

    def _build_collectors(self) -> list[BaseCollector]:
        external, missing = _discover_external_collectors()
        if missing:
            logger.debug("External collectors not yet available: %s", ", ".join(missing))
        return [
            *external,
            GitCollector(),
            HarborCollector(),
            ObsidianCollector(),
            FeishuCollector(),
            FocusProbeCollector(),
        ]

    def _run_single_collector(self, collector: BaseCollector, ctx: CollectorContext) -> tuple[list[TraceEvent], CollectorStatus]:
        source = getattr(collector, "source_name", getattr(collector, "source", collector.__class__.__name__.lower()))
        t0 = time.monotonic()
        tz = _resolve_tz(self.config.timezone)
        timeout = max(5, int(self.config.collector_max_seconds))

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(collector.collect, ctx)
        try:
            result: CollectorResult = future.result(timeout=timeout)
            elapsed = round(time.monotonic() - t0, 3)
            events = list(result.events)
            status = result.status
            if not status.last_checked_at:
                status.last_checked_at = iso(datetime.now(tz))
            if status.elapsed_seconds <= 0:
                status.elapsed_seconds = elapsed
            status.events_found = len(events)
            return events, status
        except FuturesTimeoutError:
            executor.shutdown(wait=False, cancel_futures=True)
            elapsed = round(time.monotonic() - t0, 3)
            return [], _make_error_status(
                source=source,
                message=f"collector timed out after {timeout}s",
                now_iso=iso(datetime.now(tz)),
                elapsed=elapsed,
                state="timeout",
            )
        except Exception as exc:
            executor.shutdown(wait=False, cancel_futures=True)
            elapsed = round(time.monotonic() - t0, 3)
            logger.warning("Collector %s failed: %s", source, exc)
            return [], _make_error_status(
                source=source,
                message=str(exc),
                now_iso=iso(datetime.now(tz)),
                elapsed=elapsed,
                state="error",
            )
        else:
            executor.shutdown(wait=False)

    def _rebuild_graph(self, start: datetime, until: datetime, rescan: bool) -> tuple[int, int]:
        try:
            from tacit.graph.causal_atlas import build_project_threads
            from tacit.graph.episodes import build_episodes_from_events

            if rescan:
                events = self.db.get_events(limit=10000)
            else:
                events = self.db.get_events(start_at=iso(start), end_at=iso(until), limit=10000)

            episodes = build_episodes_from_events(events)
            self.db.replace_episodes(episodes, clear_all=rescan)

            all_episodes = episodes if rescan else self.db.get_episodes(limit=2000)
            proposals = self.db.get_proposals(limit=500)
            threads = build_project_threads(all_episodes, proposals=proposals)
            self.db.replace_threads(threads, clear_all=rescan)
            return len(episodes), len(threads)
        except Exception as exc:
            logger.warning("Graph rebuild skipped due to error: %s", exc)
            return 0, 0

    def run_scan(
        self,
        days: int = 7,
        rescan: bool = False,
        rebuild_graph: bool = True,
        now: datetime | None = None,
    ) -> ScanResult:
        t0 = time.monotonic()
        tz = _resolve_tz(self.config.timezone)
        if now is not None:
            until = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
        else:
            until = datetime.now(tz)
        safe_days = max(1, int(days))
        start = until - timedelta(days=safe_days)
        scan_id = f"scan-{until.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
        now_iso = iso(until)

        if self.config.collection_paused:
            statuses: list[CollectorStatus] = []
            for collector in self.collectors:
                source = getattr(collector, "source", collector.__class__.__name__.lower())
                st = CollectorStatus(
                    source=source,
                    state="paused",
                    events_found=0,
                    errors=["Collection paused by user setting"],
                    last_checked_at=now_iso,
                    limits="paused",
                    elapsed_seconds=0.0,
                )
                self.db.upsert_collector_status(st)
                statuses.append(st)
            return ScanResult(
                scan_id=scan_id,
                window_start=iso(start),
                window_end=iso(until),
                days=safe_days,
                total_events_ingested=0,
                new_events=0,
                episodes_built=0,
                threads_built=0,
                elapsed_seconds=round(time.monotonic() - t0, 3),
                collectors=statuses,
            )

        from pathlib import Path
        ctx = CollectorContext(
            home=Path.home(),
            config=self.config,
            start=start,
            until=until,
            db=self.db,
            rescan=rescan,
            deadline_monotonic=time.monotonic() + max(10, int(self.config.collector_max_seconds)),
            exclusions=list(self.config.privacy_exclusions),
        )

        statuses = []
        total_ingested = 0
        new_events = 0

        for collector in self.collectors:
            events, status = self._run_single_collector(collector, ctx)
            if events:
                inserted = self.db.upsert_events(events)
                total_ingested += len(events)
                new_events += inserted
            self.db.upsert_collector_status(status)
            statuses.append(status)

        self.db.set_meta("last_scan_at", now_iso, now_iso)

        episodes_built = 0
        threads_built = 0
        if rebuild_graph:
            episodes_built, threads_built = self._rebuild_graph(start=start, until=until, rescan=rescan)

        return ScanResult(
            scan_id=scan_id,
            window_start=iso(start),
            window_end=iso(until),
            days=safe_days,
            total_events_ingested=total_ingested,
            new_events=new_events,
            episodes_built=episodes_built,
            threads_built=threads_built,
            elapsed_seconds=round(time.monotonic() - t0, 3),
            collectors=statuses,
        )
