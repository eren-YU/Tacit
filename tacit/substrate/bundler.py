"""Two-stage standalone substrate bundler creating frozen ~/.tacit/bundles/YYYY-MM-DD/ snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tacit.collectors.base import BaseCollector, CollectorContext
from tacit.collectors.git_harbor import GitCollector, HarborCollector
from tacit.collectors.obsidian_feishu import FeishuCollector, ObsidianCollector
from tacit.collectors.orchestrator import _discover_external_collectors, _make_error_status
from tacit.core.config import (
    TacitConfig,
    get_bundles_dir,
    get_inbox_dir,
    get_repo_root,
    load_config,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import CollectorStatus, TraceEvent
from tacit.security.guardrails import TZ, iso, parse_ts, redact
from tacit.substrate.discovery import discover_project_roots
from tacit.substrate.filters import filter_events_silently
from tacit.substrate.proofs import ProofArtifactCollector, StandaloneInboxCollector


def _tz(name: str) -> Any:
    try:
        return ZoneInfo(name)
    except Exception:
        return TZ


def _write_private_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(str(tmp), str(path))
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def infer_track(project: str, text: str = "", tracks: list[Any] | None = None) -> str:
    """Map project/event hints into configured custom tracks or canonical folio track keys."""
    hay = f"{project} {text}".lower()
    if tracks:
        for item in tracks:
            if isinstance(item, dict):
                key = str(item.get("key") or "").strip().upper()
                kws = item.get("keywords") or []
            else:
                key = str(getattr(item, "key", "") or "").strip().upper()
                kws = getattr(item, "keywords", None) or []
            if not key or not kws:
                continue
            if any(str(kw).strip().lower() in hay for kw in kws if str(kw).strip()):
                return key
    if any(k in hay for k in ("multimodal", "vlm", "vision", "synth", "parquet", "dataset", "caption", "ocr", "audio", "video")):
        return "MULTIMODAL"
    if any(k in hay for k in ("3d", "web3d", "webgpu", "webgl", "threejs", "blender", "freecad", "cad", "mesh", "metrology", "gltf", "sdf")):
        return "SPATIAL"
    if any(k in hay for k in ("报价", "商业", "quote", "pricing", "finops", "cny", "采购", "元/条", "cost model", "unit economics")):
        return "COMMERCIAL"
    if any(k in hay for k in ("harbor", "benchmark", "eval", "sandbox", "verifier", "tb_qc", "check_task")):
        return "HARBOR"
    return "ENGINEERING"


def _compute_spectrum(
    events: list[TraceEvent],
    tz: Any,
    tracks: list[Any] | None = None,
) -> tuple[list[list[Any]], int]:
    """Merge event timestamps into clean 24h flow spectrum segments [startH, endH, track]."""
    points: list[tuple[float, str]] = []
    for ev in events:
        if ev.metadata.get("unfinished"):
            continue
        try:
            dt = parse_ts(ev.occurred_at, fallback_tz=tz).astimezone(tz)
        except (ValueError, TypeError):
            continue
        hour_f = dt.hour + dt.minute / 60.0
        track = infer_track(ev.project, f"{ev.title} {ev.excerpt[:120]}", tracks=tracks)
        points.append((hour_f, track))
    if not points:
        return [], 0
    points.sort(key=lambda x: x[0])

    segments: list[list[Any]] = []
    cur_start = max(0.0, points[0][0] - 0.15)
    cur_end = min(24.0, points[0][0] + 0.25)
    track_votes: dict[str, int] = defaultdict(int)
    track_votes[points[0][1]] += 1

    for hour_f, track in points[1:]:
        if hour_f <= cur_end + 0.55:
            cur_end = min(24.0, max(cur_end, hour_f + 0.22))
            track_votes[track] += 1
        else:
            dom = max(track_votes.items(), key=lambda kv: kv[1])[0]
            segments.append([round(cur_start, 2), round(max(cur_start + 0.25, cur_end), 2), dom])
            cur_start = max(0.0, hour_f - 0.12)
            cur_end = min(24.0, hour_f + 0.25)
            track_votes = defaultdict(int)
            track_votes[track] += 1

    dom = max(track_votes.items(), key=lambda kv: kv[1])[0]
    segments.append([round(cur_start, 2), round(max(cur_start + 0.25, cur_end), 2), dom])

    # Cap visual blocks cleanly at 8 widest merged bands.
    segments = [s for s in segments if s[1] > s[0]]
    total_hours = sum(float(s[1]) - float(s[0]) for s in segments)
    return segments[:10], int(round(total_hours * 60))


def _serialize_event(ev: TraceEvent, tier: str) -> dict[str, Any]:
    return {
        "event_id": ev.event_id,
        "tier": tier,
        "source": ev.source,
        "kind": ev.kind,
        "occurred_at": ev.occurred_at,
        "project": ev.project,
        "title": redact(ev.title)[:160],
        "excerpt": redact(ev.excerpt)[:1400],
        "source_ref": redact(ev.source_ref)[:240],
        "time_basis": ev.time_basis,
        "metadata": ev.metadata,
    }


def _classify_tier(ev: TraceEvent) -> str:
    explicit = ev.metadata.get("tier")
    if explicit in {"A", "B", "C"}:
        return str(explicit)
    if ev.metadata.get("unfinished"):
        return "C"
    if ev.source in {"git", "harbor", "proof"} or ev.kind in {"git_commit", "experiment_result"}:
        return "A"
    if ev.kind in {"user_intent", "assistant_final", "meeting_decision", "tool_recovery", "note_modified"}:
        return "B"
    return "C"


class SubstrateBundler:
    """Runs standalone two-stage read-only ingestion and freezes per-day raw bundles."""

    def __init__(self, db: TacitDB | None = None, config: TacitConfig | None = None) -> None:
        self.db = db if db is not None else TacitDB()
        self.config = config if config is not None else load_config()

    def _run_collector(self, collector: BaseCollector, ctx: CollectorContext) -> tuple[list[TraceEvent], CollectorStatus]:
        source = getattr(collector, "source_name", getattr(collector, "source", collector.__class__.__name__.lower()))
        t0 = time.monotonic()
        tz = _tz(self.config.timezone)
        try:
            res = collector.collect(ctx)
            st = res.status
            if not st.last_checked_at:
                st.last_checked_at = iso(datetime.now(tz))
            st.events_found = len(res.events)
            return list(res.events), st
        except Exception as exc:
            return [], _make_error_status(source, str(exc), iso(datetime.now(tz)), time.monotonic() - t0)

    def build_bundles(
        self,
        *,
        days: int = 7,
        rescan: bool = False,
        home: Path | None = None,
        repo_root: Path | None = None,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        tz = _tz(self.config.timezone)
        now = datetime.now(tz)
        start = (now - timedelta(days=max(0, days - 1))).replace(hour=0, minute=0, second=0, microsecond=0)
        home_dir = (home if home is not None else Path.home()).expanduser()
        self_repo = repo_root if repo_root is not None else get_repo_root()
        bundles_root = get_bundles_dir()
        inbox_dir = get_inbox_dir()
        inbox_dir.mkdir(parents=True, exist_ok=True)
        bundles_root.mkdir(parents=True, exist_ok=True)

        base_ctx = CollectorContext(
            config=self.config,
            db=self.db,
            start=start,
            until=now,
            rescan=rescan,
            home=home_dir,
            deadline_monotonic=t0 + max(15, int(self.config.collector_max_seconds)),
            exclusions=self.config.privacy_exclusions,
        )

        # Stage 1: Session, Feishu & standalone inbox collectors.
        external, _missing = _discover_external_collectors()
        stage1_collectors: list[BaseCollector] = [
            *external,
            FeishuCollector(),
            StandaloneInboxCollector(),
        ]
        if self.config.obsidian_vaults:
            stage1_collectors.append(ObsidianCollector())

        raw_events: list[TraceEvent] = []
        statuses: list[CollectorStatus] = []
        for col in stage1_collectors:
            evs, st = self._run_collector(col, base_ctx)
            raw_events.extend(evs)
            statuses.append(st)

        # Stage 2: Auto-discover active repos from Stage 1 cwds + workspace_parents, then collect Tier A proofs.
        sources_info = discover_project_roots(
            self.config,
            raw_events,
            home=home_dir,
            repo_root=self_repo,
            persist=True,
        )
        discovered_cfg = self.config.model_copy(update={"project_roots": sources_info["active_roots"]})
        stage2_ctx = CollectorContext(
            config=discovered_cfg,
            db=self.db,
            start=start,
            until=now,
            rescan=rescan,
            home=home_dir,
            deadline_monotonic=t0 + max(20, int(self.config.collector_max_seconds)),
            exclusions=self.config.privacy_exclusions,
        )
        for col in (GitCollector(), HarborCollector(), ProofArtifactCollector()):
            evs, st = self._run_collector(col, stage2_ctx)
            raw_events.extend(evs)
            statuses.append(st)

        # Stage 3: Silent collection-layer filtering + redaction.
        clean_events, filter_stats = filter_events_silently(raw_events, self.config, repo_root=self_repo)

        # Persist statuses & clean events to SQLite (preserving existing DB hygiene).
        new_events = self.db.upsert_events(clean_events)
        for st in statuses:
            self.db.upsert_collector_status(st)

        # Group by day and freeze immutable bundles.
        by_day: dict[str, list[TraceEvent]] = defaultdict(list)
        for ev in clean_events:
            if ev.day and ev.day >= start.strftime("%Y-%m-%d"):
                by_day[ev.day].append(ev)

        coverage_summary = {
            st.source: {
                "state": st.state,
                "events_found": st.events_found,
                "errors": st.errors[:3],
                "limits": st.limits,
            }
            for st in statuses
        }
        updated_iso = iso(now)
        manifests: list[dict[str, Any]] = []

        for day in sorted(by_day.keys(), reverse=True):
            day_evs = sorted(by_day[day], key=lambda e: e.occurred_at)
            proofs: list[dict[str, Any]] = []
            decisions: list[dict[str, Any]] = []
            open_leads: list[dict[str, Any]] = []
            projects: set[str] = set()
            source_counts: dict[str, int] = defaultdict(int)

            for ev in day_evs:
                tier = _classify_tier(ev)
                row = _serialize_event(ev, tier)
                source_counts[ev.source] += 1
                proj_low = (ev.project or "").lower()
                is_uncoupled_vault = (
                    not self.config.obsidian_vaults
                    and (
                        "obsidian_vaults" in f"{ev.cwd} {ev.source_ref}".lower()
                        or proj_low == "obsidian_vaults"
                        or proj_low.endswith("_work_records")
                    )
                )
                if is_uncoupled_vault:
                    row["project"] = "general"
                elif ev.project and ev.project != "general":
                    projects.add(ev.project)
                if tier == "A":
                    proofs.append(row)
                elif tier == "B":
                    decisions.append(row)
                else:
                    open_leads.append(row)

            # Cap bundle payloads cleanly so LLM compilation stays razor-focused & cost-efficient.
            proofs_capped = proofs[:80]
            decisions_capped = decisions[:120]
            open_leads_capped = open_leads[:40]
            spectrum, flow_minutes = _compute_spectrum(day_evs, tz, tracks=self.config.tracks)

            digest_blob = json.dumps(
                {"day": day, "p": proofs_capped, "d": decisions_capped, "o": open_leads_capped},
                ensure_ascii=False,
                sort_keys=True,
            )
            bundle_sha256 = hashlib.sha256(digest_blob.encode("utf-8")).hexdigest()

            manifest = {
                "schema": "TacitBundleV2",
                "day": day,
                "bundle_sha256": bundle_sha256,
                "tier_a_count": len(proofs),
                "tier_b_count": len(decisions),
                "tier_c_count": len(open_leads),
                "total_clean_events": len(day_evs),
                "filtered_stats": filter_stats,
                "projects": sorted(projects)[:12],
                "sources": dict(source_counts),
                "spectrum": spectrum,
                "flow_minutes": flow_minutes,
                "updated_at": updated_iso,
                "bundle_dir": str(bundles_root / day),
            }

            day_dir = bundles_root / day
            _write_private_json(day_dir / "manifest.json", manifest)
            _write_private_json(day_dir / "proofs.json", proofs_capped)
            _write_private_json(day_dir / "decisions.json", decisions_capped)
            _write_private_json(day_dir / "open_leads.json", open_leads_capped)
            _write_private_json(day_dir / "coverage.json", coverage_summary)

            self.db.upsert_substrate_bundle(day, bundle_sha256, manifest, updated_iso)
            manifests.append(manifest)

        self.db.set_meta("last_substrate_scan_at", updated_iso, updated_iso)
        elapsed = round(time.monotonic() - t0, 3)
        return {
            "days": days,
            "elapsed_seconds": elapsed,
            "window_start": iso(start),
            "window_end": updated_iso,
            "raw_events": len(raw_events),
            "clean_events": len(clean_events),
            "new_events": new_events,
            "filtered_stats": filter_stats,
            "active_roots": sources_info["active_roots"],
            "auto_discovered_roots": sources_info["auto_discovered_roots"],
            "bundles_built": len(manifests),
            "manifests": manifests,
            "collectors": [st.model_dump() for st in statuses],
        }
