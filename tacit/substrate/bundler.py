"""Two-stage standalone substrate bundler creating frozen ~/.tacit/bundles/YYYY-MM-DD/ snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tacit.api.events import event_bus
from tacit.collectors.base import BaseCollector, CollectorContext
from tacit.collectors.git_harbor import GitCollector, HarborCollector
from tacit.collectors.obsidian_feishu import FeishuCollector, ObsidianCollector
from tacit.collectors.orchestrator import _discover_external_collectors, _make_error_status
from tacit.core.config import (
    TacitConfig,
    get_bundles_dir,
    get_inbox_dir,
    get_ledger_dir,
    get_objects_dir,
    get_repo_root,
    get_tacit_home,
    load_config,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import CollectorStatus, TraceEvent
from tacit.ledger.chain import LedgerChain
from tacit.ledger.hashing import day_root as compute_day_root
from tacit.ledger.objects import ObjectStore
from tacit.ledger.seal import compute_day_state, record_bundle_revision
from tacit.security.guardrails import TZ, iso, parse_ts, redact
from tacit.substrate.discovery import discover_project_roots
from tacit.substrate.filters import filter_events_with_audit
from tacit.substrate.proofs import ProofArtifactCollector, StandaloneInboxCollector

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DEFAULT_ENABLED_COLLECTORS = (
    "git",
    "claude_code",
    "codex",
    "agy",
    "inbox",
    "file_rules",
    "plugins",
)
_TIER_A_CAP = 80
_TIER_B_CAP = 120
_TIER_C_CAP = 40
_FILTERED_CAP = 120


def _tz(name: str) -> Any:
    try:
        return ZoneInfo(name)
    except Exception:
        return TZ


def _resolve_bundler_storage(db: TacitDB) -> tuple[Path, ObjectStore, LedgerChain]:
    """Resolve bundles, objects, and ledger directories consistently with ``db.path``."""
    db_parent = Path(db.path).expanduser().resolve().parent
    tacit_home = get_tacit_home()
    if db_parent == tacit_home:
        return (
            get_bundles_dir(),
            ObjectStore(get_objects_dir()),
            LedgerChain(get_ledger_dir()),
        )
    return (
        db_parent / "bundles",
        ObjectStore(db_parent / "objects"),
        LedgerChain(db_parent / "ledger"),
    )


def _plan_day_ledger_revision(
    db: TacitDB,
    *,
    day: str,
    today_str: str,
    seal_after_days: int,
    day_root_hex: str,
    default_op: str,
    current_event_ids: set[str],
) -> tuple[str, str, bool, bool, dict[str, Any]]:
    """Compute ``(state, op, should_record, commit_ledger_entry, diff_summary)`` for ``day``."""
    latest_rev = db.get_latest_bundle_revision(day)
    current_state = str(latest_rev["state"]) if latest_rev is not None else ""
    parent_rev_id = (
        str(latest_rev["rev_id"])
        if (latest_rev is not None and str(latest_rev.get("op") or "") != "purge")
        else ""
    )

    if current_state == "purged":
        return "purged", "purge", False, False, {}

    if latest_rev is not None and str(latest_rev["rev_id"]) == day_root_hex:
        state = current_state or compute_day_state(day, today_str, seal_after_days, "")
        return state, str(latest_rev.get("op") or default_op), False, False, {}

    if current_state in {"sealed", "amended"}:
        prev_ids = {row["event_id"] for row in db.get_event_digests(parent_rev_id)} if parent_rev_id else set()
        diff_summary = {
            "prior_root": parent_rev_id,
            "changed": bool(parent_rev_id and parent_rev_id != day_root_hex),
            "added": len(current_event_ids - prev_ids),
            "removed": len(prev_ids - current_event_ids),
        }
        return "amended", "amend", True, True, diff_summary

    computed_state = compute_day_state(day, today_str, seal_after_days, current_state)
    diff_summary = (
        {"prior_root": parent_rev_id, "changed": bool(parent_rev_id != day_root_hex)}
        if parent_rev_id
        else {}
    )
    if computed_state == "sealed":
        return "sealed", "seal", True, True, diff_summary
    if computed_state == "open":
        return "open", default_op, True, False, diff_summary
    return "settling", default_op, True, False, diff_summary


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


def _read_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _is_collector_enabled(source_name: str, enabled: set[str], cfg: TacitConfig) -> bool:
    if source_name == "codex_memory":
        return "codex" in enabled or "codex_memory" in enabled
    if source_name == "proof":
        return "file_rules" in enabled or "proof" in enabled
    if source_name == "obsidian":
        return "obsidian" in enabled and bool(cfg.obsidian_vaults)
    return source_name in enabled


def _canonical_digest_item(item: dict[str, Any]) -> dict[str, Any]:
    curation = item.get("curation", "normal")
    if curation == "star":
        return {**item, "curation": "star"}
    return {k: v for k, v in item.items() if k != "curation"}


def _compute_bundle_sha256(
    day: str,
    proofs: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    open_leads: list[dict[str, Any]],
) -> str:
    p_eff = [_canonical_digest_item(i) for i in proofs if i.get("curation") != "exclude"]
    d_eff = [_canonical_digest_item(i) for i in decisions if i.get("curation") != "exclude"]
    o_eff = [_canonical_digest_item(i) for i in open_leads if i.get("curation") != "exclude"]
    digest_blob = json.dumps(
        {"day": day, "p": p_eff, "d": d_eff, "o": o_eff},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(digest_blob.encode("utf-8")).hexdigest()


def _cap_keeping_curated(rows: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    if len(rows) <= cap:
        return rows
    curated = [r for r in rows if r.get("curation") in {"star", "rescue"}]
    rest = [r for r in rows if r.get("curation") not in {"star", "rescue"}]
    keep_ids = {str(r.get("event_id") or "") for r in curated}
    keep_ids.update(str(r.get("event_id") or "") for r in rest[: max(0, cap - len(curated))])
    return [r for r in rows if str(r.get("event_id") or "") in keep_ids]


def _classify_row_tier(row: dict[str, Any]) -> str:
    existing = row.get("tier")
    if existing in {"A", "B", "C"}:
        return str(existing)
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    explicit = meta.get("tier")
    if explicit in {"A", "B", "C"}:
        return str(explicit)
    if meta.get("unfinished"):
        return "C"
    source = str(row.get("source") or "")
    kind = str(row.get("kind") or "")
    if source in {"git", "harbor", "proof"} or kind in {"git_commit", "experiment_result"}:
        return "A"
    if kind in {"user_intent", "assistant_final", "meeting_decision", "tool_recovery", "note_modified"}:
        return "B"
    return "C"


def _filtered_row_to_event_row(frow: dict[str, Any]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if frow.get("drop_reason"):
        meta["_rescued_from_drop_reason"] = str(frow["drop_reason"])
    if frow.get("drop_label"):
        meta["_rescued_from_drop_label"] = str(frow["drop_label"])
    tier = _classify_row_tier(
        {"source": frow.get("source", ""), "kind": frow.get("kind", ""), "metadata": meta}
    )
    return {
        "event_id": str(frow.get("event_id") or ""),
        "tier": tier,
        "source": str(frow.get("source") or ""),
        "kind": str(frow.get("kind") or ""),
        "occurred_at": str(frow.get("occurred_at") or ""),
        "project": str(frow.get("project") or "general"),
        "title": redact(str(frow.get("title") or ""))[:160],
        "excerpt": redact(str(frow.get("excerpt") or ""))[:1400],
        "source_ref": redact(str(frow.get("source_ref") or ""))[:240],
        "time_basis": "event_timestamp",
        "metadata": meta,
        "curation": "rescue",
    }


def _event_row_to_dropped_row(row: dict[str, Any], day: str) -> dict[str, Any]:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    return {
        "event_id": str(row.get("event_id") or ""),
        "source": str(row.get("source") or ""),
        "kind": str(row.get("kind") or ""),
        "occurred_at": str(row.get("occurred_at") or ""),
        "day": day,
        "project": str(row.get("project") or ""),
        "title": redact(str(row.get("title") or ""))[:160],
        "excerpt": redact(str(row.get("excerpt") or ""))[:600],
        "source_ref": redact(str(row.get("source_ref") or ""))[:200],
        "drop_reason": str(meta.get("_rescued_from_drop_reason") or "ephemeral_noise"),
        "drop_label": str(meta.get("_rescued_from_drop_label") or "工具调用过程噪音"),
    }


def _row_to_spectrum_event(row: dict[str, Any], day: str) -> TraceEvent:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    return TraceEvent(
        event_id=str(row.get("event_id") or ""),
        source=str(row.get("source") or ""),
        kind=str(row.get("kind") or ""),
        occurred_at=str(row.get("occurred_at") or ""),
        day=day,
        project=str(row.get("project") or ""),
        title=str(row.get("title") or ""),
        excerpt=str(row.get("excerpt") or ""),
        source_ref=str(row.get("source_ref") or ""),
        time_basis=str(row.get("time_basis") or "event_timestamp"),
        metadata=meta,
    )


def _serialize_event(ev: TraceEvent, tier: str, curation: str = "normal") -> dict[str, Any]:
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
        "curation": curation,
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
        bundles_root, objects_store, ledger_chain = _resolve_bundler_storage(self.db)
        inbox_dir = get_inbox_dir()
        inbox_dir.mkdir(parents=True, exist_ok=True)
        bundles_root.mkdir(parents=True, exist_ok=True)
        today_str = now.strftime("%Y-%m-%d")

        event_bus.publish("scan.progress", {"stage": "collect_stage1", "pct": 10})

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

        # Stage 1: Session, Feishu, standalone inbox, Obsidian & local script plugin collectors.
        enabled = set(getattr(self.config, "enabled_collectors", _DEFAULT_ENABLED_COLLECTORS))
        external, _missing = _discover_external_collectors()
        stage1_collectors: list[BaseCollector] = [
            col
            for col in external
            if _is_collector_enabled(
                getattr(col, "source_name", getattr(col, "source", "")),
                enabled,
                self.config,
            )
        ]
        if _is_collector_enabled("feishu", enabled, self.config):
            stage1_collectors.append(FeishuCollector())
        if _is_collector_enabled("inbox", enabled, self.config):
            stage1_collectors.append(StandaloneInboxCollector())
        if _is_collector_enabled("obsidian", enabled, self.config):
            stage1_collectors.append(ObsidianCollector())
        if _is_collector_enabled("focus", enabled, self.config):
            from tacit.collectors.focus_probe import FocusProbeCollector

            stage1_collectors.append(FocusProbeCollector())
        if _is_collector_enabled("plugins", enabled, self.config):
            from tacit.substrate.plugins import ScriptPluginCollector

            stage1_collectors.append(ScriptPluginCollector())

        raw_events: list[TraceEvent] = []
        statuses: list[CollectorStatus] = []
        for col in stage1_collectors:
            evs, st = self._run_collector(col, base_ctx)
            raw_events.extend(evs)
            statuses.append(st)

        # Stage 2: Auto-discover active repos from Stage 1 cwds + workspace_parents, then collect Tier A proofs.
        event_bus.publish("scan.progress", {"stage": "collect_stage2", "pct": 40})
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
        stage2_collectors: list[BaseCollector] = []
        if _is_collector_enabled("git", enabled, self.config):
            stage2_collectors.append(GitCollector())
        if _is_collector_enabled("harbor", enabled, self.config):
            stage2_collectors.append(HarborCollector())
        if _is_collector_enabled("proof", enabled, self.config):
            stage2_collectors.append(ProofArtifactCollector())
        for col in stage2_collectors:
            evs, st = self._run_collector(col, stage2_ctx)
            raw_events.extend(evs)
            statuses.append(st)

        # Merge persisted manual ingest events in [start, now] so they survive rescans.
        start_day = start.strftime("%Y-%m-%d")
        end_day = now.strftime("%Y-%m-%d")
        persisted_ingest = self.db.get_events(source="ingest", limit=5000)
        seen_raw_ids = {ev.event_id for ev in raw_events}
        for ev in persisted_ingest:
            ev_day = ev.day or ev.occurred_at[:10]
            if start_day <= ev_day <= end_day and ev.event_id not in seen_raw_ids:
                raw_events.append(ev)
                seen_raw_ids.add(ev.event_id)

        # Gather day curation maps & rescued IDs across the scan window.
        day_curations: dict[str, dict[str, str]] = {}
        rescued_ids: set[str] = set()
        cursor_d = start.date()
        end_d = now.date()
        while cursor_d <= end_d:
            d_str = cursor_d.strftime("%Y-%m-%d")
            cmap = self.db.get_day_curation(d_str)
            day_curations[d_str] = cmap
            rescued_ids.update(eid for eid, act in cmap.items() if act in {"rescue", "star"})
            cursor_d += timedelta(days=1)

        # Stage 3: Silent collection-layer filtering with audit trail + redaction.
        event_bus.publish("scan.progress", {"stage": "filter", "pct": 65})
        clean_events, dropped_rows, filter_stats = filter_events_with_audit(
            raw_events,
            self.config,
            repo_root=self_repo,
            rescued_ids=rescued_ids,
        )

        # Persist statuses & clean events to SQLite (preserving existing DB hygiene).
        new_events = self.db.upsert_events(clean_events)
        for st in statuses:
            self.db.upsert_collector_status(st)

        # Group by day and freeze immutable bundles.
        by_day: dict[str, list[TraceEvent]] = defaultdict(list)
        for ev in clean_events:
            if ev.day and ev.day >= start_day:
                by_day[ev.day].append(ev)

        dropped_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in dropped_rows:
            r_day = str(row.get("day") or "")
            if start_day <= r_day <= end_day:
                dropped_by_day[r_day].append(row)

        # Persist filtered.json even for noise-only days in the window so users can audit & rescue them.
        for noise_day in sorted(set(dropped_by_day.keys()) - set(by_day.keys())):
            _write_private_json(bundles_root / noise_day / "filtered.json", dropped_by_day[noise_day][:_FILTERED_CAP])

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
        event_bus.publish("scan.progress", {"stage": "bundle", "pct": 80})

        for day in sorted(by_day.keys(), reverse=True):
            day_evs = sorted(by_day[day], key=lambda e: e.occurred_at)
            day_curation = day_curations.get(day) or self.db.get_day_curation(day)
            proofs: list[dict[str, Any]] = []
            decisions: list[dict[str, Any]] = []
            open_leads: list[dict[str, Any]] = []
            active_evs: list[TraceEvent] = []
            projects: set[str] = set()
            source_counts: dict[str, int] = defaultdict(int)

            for ev in day_evs:
                tier = _classify_tier(ev)
                curation = day_curation.get(ev.event_id, "normal")
                row = _serialize_event(ev, tier, curation=curation)
                source_counts[ev.source] += 1
                if curation != "exclude":
                    active_evs.append(ev)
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
                elif ev.project and ev.project != "general" and curation != "exclude":
                    projects.add(ev.project)
                if tier == "A":
                    proofs.append(row)
                elif tier == "B":
                    decisions.append(row)
                else:
                    open_leads.append(row)

            # Cap bundle payloads cleanly while preserving starred/rescued items.
            proofs_capped = _cap_keeping_curated(proofs, _TIER_A_CAP)
            decisions_capped = _cap_keeping_curated(decisions, _TIER_B_CAP)
            open_leads_capped = _cap_keeping_curated(open_leads, _TIER_C_CAP)
            filtered_capped = dropped_by_day.get(day, [])[:_FILTERED_CAP]
            all_capped = (*proofs_capped, *decisions_capped, *open_leads_capped)
            starred_count = sum(1 for r in all_capped if r.get("curation") == "star")
            excluded_count = sum(1 for r in all_capped if r.get("curation") == "exclude")
            spectrum, flow_minutes = _compute_spectrum(active_evs, tz, tracks=self.config.tracks)
            bundle_sha256 = _compute_bundle_sha256(day, proofs_capped, decisions_capped, open_leads_capped)
            tiers = {"A": proofs_capped, "B": decisions_capped, "C": open_leads_capped}
            day_root_hex = compute_day_root(day, tiers, day_curation, filtered_capped)
            current_event_ids = {
                str(r.get("event_id") or "")
                for r in (*proofs_capped, *decisions_capped, *open_leads_capped, *filtered_capped)
                if isinstance(r, dict) and r.get("event_id")
            }
            existing_rev = self.db.get_latest_bundle_revision(day)
            default_op = "build" if existing_rev is None else "rebuild"
            ledger_state, rev_op, should_record, commit_entry, diff_summary = _plan_day_ledger_revision(
                self.db,
                day=day,
                today_str=today_str,
                seal_after_days=self.config.ledger.seal_after_days,
                day_root_hex=day_root_hex,
                default_op=default_op,
                current_event_ids=current_event_ids,
            )

            manifest = {
                "schema": "TacitBundleV2",
                "schema_version": 3,
                "day": day,
                "bundle_sha256": bundle_sha256,
                "day_root": day_root_hex,
                "ledger_state": ledger_state,
                "tier_a_count": len(proofs),
                "tier_b_count": len(decisions),
                "tier_c_count": len(open_leads),
                "total_clean_events": len(day_evs),
                "filtered_count": len(filtered_capped),
                "starred_count": starred_count,
                "excluded_count": excluded_count,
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
            _write_private_json(day_dir / "filtered.json", filtered_capped)
            _write_private_json(day_dir / "coverage.json", coverage_summary)

            self.db.upsert_substrate_bundle(day, bundle_sha256, manifest, updated_iso)
            ledger_counts = {
                "A": len(proofs_capped),
                "B": len(decisions_capped),
                "C": len(open_leads_capped),
                "filtered": len(filtered_capped),
            }
            if should_record:
                record_bundle_revision(
                    self.db,
                    day=day,
                    day_root_hex=day_root_hex,
                    op=rev_op,
                    state=ledger_state,
                    counts=ledger_counts,
                    diff_summary=diff_summary,
                    tiers=tiers,
                    filtered_records=filtered_capped,
                    objects=objects_store,
                    chain=ledger_chain,
                    cfg=self.config.ledger,
                    commit_ledger_entry=commit_entry,
                )
            event_bus.publish("substrate.updated", {"day": day, "counts": ledger_counts})
            manifests.append(manifest)

        self.db.set_meta("last_substrate_scan_at", updated_iso, updated_iso)
        event_bus.publish("scan.progress", {"stage": "done", "pct": 100})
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

    def refresh_single_day_bundle(self, day: str) -> dict[str, Any]:
        """Re-apply curation and merge new ingest events for a single day without a full disk scan."""
        clean_day = (day or "").strip()[:10]
        if not _DAY_RE.match(clean_day):
            raise ValueError(f"Invalid YYYY-MM-DD day: {day!r}")

        tz = _tz(self.config.timezone)
        now = datetime.now(tz)
        updated_iso = iso(now)
        today_str = now.strftime("%Y-%m-%d")
        bundles_root, objects_store, ledger_chain = _resolve_bundler_storage(self.db)
        day_dir = bundles_root / clean_day

        existing_manifest = (
            _read_json_safe(day_dir / "manifest.json", None)
            or self.db.get_substrate_bundle(clean_day)
            or {}
        )
        if not isinstance(existing_manifest, dict):
            existing_manifest = {}

        existing_proofs = _read_json_safe(day_dir / "proofs.json", [])
        existing_decisions = _read_json_safe(day_dir / "decisions.json", [])
        existing_open_leads = _read_json_safe(day_dir / "open_leads.json", [])
        existing_filtered = _read_json_safe(day_dir / "filtered.json", [])
        existing_coverage = _read_json_safe(day_dir / "coverage.json", {})

        if not isinstance(existing_proofs, list):
            existing_proofs = []
        if not isinstance(existing_decisions, list):
            existing_decisions = []
        if not isinstance(existing_open_leads, list):
            existing_open_leads = []
        if not isinstance(existing_filtered, list):
            existing_filtered = []
        if not isinstance(existing_coverage, dict):
            existing_coverage = {}

        day_curation = self.db.get_day_curation(clean_day)
        db_events = self.db.get_events_for_day(clean_day)
        db_by_id = {ev.event_id: ev for ev in db_events}

        proofs: list[dict[str, Any]] = []
        decisions: list[dict[str, Any]] = []
        open_leads: list[dict[str, Any]] = []
        new_filtered: list[dict[str, Any]] = []
        seen_active_ids: set[str] = set()
        seen_filtered_ids: set[str] = set()

        def _append_to_tier(row: dict[str, Any]) -> None:
            tier = _classify_row_tier(row)
            row["tier"] = tier
            if tier == "A":
                proofs.append(row)
            elif tier == "B":
                decisions.append(row)
            else:
                open_leads.append(row)

        for raw_row in (*existing_proofs, *existing_decisions, *existing_open_leads):
            if not isinstance(raw_row, dict):
                continue
            eid = str(raw_row.get("event_id") or "")
            if not eid or eid in seen_active_ids:
                continue
            row = dict(raw_row)
            meta = dict(row["metadata"]) if isinstance(row.get("metadata"), dict) else {}
            action = day_curation.get(eid, "normal")
            if action == "normal" and "_rescued_from_drop_reason" in meta:
                dropped_row = _event_row_to_dropped_row(row, clean_day)
                if eid not in seen_filtered_ids:
                    new_filtered.append(dropped_row)
                    seen_filtered_ids.add(eid)
                continue
            row["metadata"] = meta
            row["curation"] = action
            seen_active_ids.add(eid)
            _append_to_tier(row)

        for raw_frow in existing_filtered:
            if not isinstance(raw_frow, dict):
                continue
            eid = str(raw_frow.get("event_id") or "")
            if not eid or eid in seen_active_ids or eid in seen_filtered_ids:
                continue
            if day_curation.get(eid) == "rescue":
                if eid in db_by_id:
                    ev = db_by_id[eid]
                    tier = _classify_tier(ev)
                    row = _serialize_event(ev, tier, curation="rescue")
                    meta = dict(row["metadata"]) if isinstance(row.get("metadata"), dict) else {}
                    if raw_frow.get("drop_reason"):
                        meta["_rescued_from_drop_reason"] = str(raw_frow["drop_reason"])
                    if raw_frow.get("drop_label"):
                        meta["_rescued_from_drop_label"] = str(raw_frow["drop_label"])
                    row["metadata"] = meta
                else:
                    row = _filtered_row_to_event_row(raw_frow)
                seen_active_ids.add(eid)
                _append_to_tier(row)
            else:
                new_filtered.append(dict(raw_frow))
                seen_filtered_ids.add(eid)

        for ev in db_events:
            if ev.event_id in seen_active_ids:
                continue
            action = day_curation.get(ev.event_id, "normal")
            if ev.source == "ingest" or action == "rescue":
                tier = _classify_tier(ev)
                row = _serialize_event(ev, tier, curation=action)
                seen_active_ids.add(ev.event_id)
                _append_to_tier(row)
                if ev.event_id in seen_filtered_ids:
                    new_filtered = [fr for fr in new_filtered if str(fr.get("event_id") or "") != ev.event_id]
                    seen_filtered_ids.discard(ev.event_id)

        proofs.sort(key=lambda r: str(r.get("occurred_at") or ""))
        decisions.sort(key=lambda r: str(r.get("occurred_at") or ""))
        open_leads.sort(key=lambda r: str(r.get("occurred_at") or ""))

        proofs_capped = _cap_keeping_curated(proofs, _TIER_A_CAP)
        decisions_capped = _cap_keeping_curated(decisions, _TIER_B_CAP)
        open_leads_capped = _cap_keeping_curated(open_leads, _TIER_C_CAP)
        filtered_capped = new_filtered[:_FILTERED_CAP]

        all_rows = (*proofs, *decisions, *open_leads)
        all_capped = (*proofs_capped, *decisions_capped, *open_leads_capped)
        starred_count = sum(1 for r in all_capped if r.get("curation") == "star")
        excluded_count = sum(1 for r in all_capped if r.get("curation") == "exclude")

        projects: set[str] = set()
        source_counts: dict[str, int] = defaultdict(int)
        active_evs: list[TraceEvent] = []
        for row in all_rows:
            src = str(row.get("source") or "")
            if src:
                source_counts[src] += 1
            proj = str(row.get("project") or "")
            proj_low = proj.lower()
            is_uncoupled_vault = (
                not self.config.obsidian_vaults
                and (
                    "obsidian_vaults" in str(row.get("source_ref") or "").lower()
                    or proj_low == "obsidian_vaults"
                    or proj_low.endswith("_work_records")
                )
            )
            if row.get("curation") != "exclude":
                active_evs.append(_row_to_spectrum_event(row, clean_day))
                if proj and proj != "general" and not is_uncoupled_vault:
                    projects.add(proj)

        spectrum, flow_minutes = _compute_spectrum(active_evs, tz, tracks=self.config.tracks)
        bundle_sha256 = _compute_bundle_sha256(clean_day, proofs_capped, decisions_capped, open_leads_capped)
        tiers = {"A": proofs_capped, "B": decisions_capped, "C": open_leads_capped}
        day_root_hex = compute_day_root(clean_day, tiers, day_curation, filtered_capped)
        current_event_ids = {
            str(r.get("event_id") or "")
            for r in (*proofs_capped, *decisions_capped, *open_leads_capped, *filtered_capped)
            if isinstance(r, dict) and r.get("event_id")
        }
        ledger_state, rev_op, should_record, commit_entry, diff_summary = _plan_day_ledger_revision(
            self.db,
            day=clean_day,
            today_str=today_str,
            seal_after_days=self.config.ledger.seal_after_days,
            day_root_hex=day_root_hex,
            default_op="curate",
            current_event_ids=current_event_ids,
        )

        manifest = {
            "schema": "TacitBundleV2",
            "schema_version": 3,
            "day": clean_day,
            "bundle_sha256": bundle_sha256,
            "day_root": day_root_hex,
            "ledger_state": ledger_state,
            "tier_a_count": len(proofs),
            "tier_b_count": len(decisions),
            "tier_c_count": len(open_leads),
            "total_clean_events": len(all_rows),
            "filtered_count": len(filtered_capped),
            "starred_count": starred_count,
            "excluded_count": excluded_count,
            "filtered_stats": existing_manifest.get("filtered_stats") or {},
            "projects": sorted(projects)[:12],
            "sources": dict(source_counts),
            "spectrum": spectrum,
            "flow_minutes": flow_minutes,
            "updated_at": updated_iso,
            "bundle_dir": str(day_dir),
        }

        _write_private_json(day_dir / "manifest.json", manifest)
        _write_private_json(day_dir / "proofs.json", proofs_capped)
        _write_private_json(day_dir / "decisions.json", decisions_capped)
        _write_private_json(day_dir / "open_leads.json", open_leads_capped)
        _write_private_json(day_dir / "filtered.json", filtered_capped)
        if not (day_dir / "coverage.json").exists():
            _write_private_json(day_dir / "coverage.json", existing_coverage)

        self.db.upsert_substrate_bundle(clean_day, bundle_sha256, manifest, updated_iso)
        ledger_counts = {
            "A": len(proofs_capped),
            "B": len(decisions_capped),
            "C": len(open_leads_capped),
            "filtered": len(filtered_capped),
        }
        if should_record:
            record_bundle_revision(
                self.db,
                day=clean_day,
                day_root_hex=day_root_hex,
                op=rev_op,
                state=ledger_state,
                counts=ledger_counts,
                diff_summary=diff_summary,
                tiers=tiers,
                filtered_records=filtered_capped,
                objects=objects_store,
                chain=ledger_chain,
                cfg=self.config.ledger,
                commit_ledger_entry=commit_entry,
            )
        event_bus.publish("substrate.updated", {"day": clean_day, "counts": ledger_counts})
        return manifest
