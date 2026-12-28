"""Tier A proof artifact collector and standalone ~/.tacit/inbox/ drop-in collector."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tacit.collectors.base import BaseCollector, CollectorContext, CollectorResult, make_status
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import (
    TZ,
    in_exclusion_window,
    infer_project_name,
    iso,
    make_event_id,
    parse_ts,
    redact,
    sensitive_path,
)

MAX_PROOF_FILE_BYTES = 1_500_000
MAX_PROOFS_PER_ROOT = 120
MAX_PROOF_DEPTH = 5
MAX_INBOX_FILE_BYTES = 2_000_000

_PROOF_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "references",
    "chrome-profile",
    "artifacts",
    "vendor",
    "gopath",
    "toolchain",
    ".pytest_cache",
    ".mypy_cache",
    "archive",
}

_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REPORT_MD_KEYWORDS = ("验收", "总结", "复盘", "报告", "实测", "台账", "ACCEPTANCE", "RESULTS", "SHA256SUMS")
_JSON_PROOF_RE = re.compile(
    r"(?i)(?:^result\.json$|_done\.json$|canary_summary\.json$|cost_summary\.json$|^benchmark_.*\.json$|^anchor_matrix.*\.json$)"
)
_INTERESTING_METRIC_KEYS = (
    "status",
    "all_gates_ok",
    "net_delivered",
    "total_samples",
    "passed",
    "kept",
    "rejected",
    "infra_errors",
    "raw_yield",
    "yield_pct",
    "lsh_dup",
    "cost_usd",
    "estimated_cost_usd",
    "elapsed_s",
    "wall_seconds",
    "total_bytes",
    "oss_objects",
    "mean",
    "n_trials",
    "n_exceptions",
    "exceptions",
    "api_calls",
    "http_429",
)


def _tz(name: str) -> Any:
    try:
        return ZoneInfo(name)
    except Exception:
        return TZ


def _try_parse_dt(raw: Any, tz: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = parse_ts(raw, fallback_tz=tz)
        return dt.astimezone(tz)
    except (ValueError, TypeError):
        return None


def _is_proof_file(path: Path, rel_parts: tuple[str, ...]) -> str | None:
    name = path.name
    rel_lower = "/".join(rel_parts).lower()
    if name == "result.json":
        if any(k in rel_lower for k in ("harbor-jobs/", "harbor-qa/", "delivered-harbor-qa/", "harbor-review/", "var/")):
            return "harbor_result"
        return None
    if _JSON_PROOF_RE.search(name):
        return "metric_json"
    if name == "SHA256SUMS.txt" or (name == "manifest.md" and "deliveries" in rel_lower):
        return "delivery_manifest"
    if name.endswith(".md") and any(kw in name for kw in _REPORT_MD_KEYWORDS):
        if any(k in rel_lower for k in ("reports/", "acceptance/", "deliveries/", "harbor-review/", "docs/03-")):
            return "verified_report"
    return None


def _extract_json_summary(data: dict[str, Any], name: str) -> tuple[str, bool, str | None]:
    unfinished = False
    ts_candidate: str | None = None
    for key in ("finished_at", "completed_at", "updated_at", "ended_at", "timestamp", "started_at"):
        if key in data:
            if key == "finished_at" and data[key] is None:
                unfinished = True
            elif not ts_candidate and data[key]:
                ts_candidate = str(data[key])

    parts: list[str] = [f"artifact: {name}"]
    for key in _INTERESTING_METRIC_KEYS:
        if key in data and data[key] is not None and not isinstance(data[key], (dict, list)):
            parts.append(f"{key}={data[key]}")

    # Extract concise Harbor reward_stats if present.
    stats = data.get("stats")
    if isinstance(stats, dict):
        evals = stats.get("evals")
        if isinstance(evals, dict):
            for eval_name, eval_body in list(evals.items())[:2]:
                if not isinstance(eval_body, dict):
                    continue
                metrics = eval_body.get("metrics")
                if isinstance(metrics, list) and metrics and isinstance(metrics[0], dict):
                    mean = metrics[0].get("mean")
                    if mean is not None:
                        parts.append(f"eval[{eval_name}].mean={mean}")
                n_trials = eval_body.get("n_trials")
                if n_trials is not None:
                    parts.append(f"n_trials={n_trials}")
                exc = eval_body.get("exception_stats")
                if isinstance(exc, dict) and exc:
                    parts.append(f"exceptions={list(exc.keys())[:3]}")

    # Also catch flat nested summary blocks (`counts`, `gates`, `funnel`).
    for nested_key in ("counts", "gates", "summary"):
        nested = data.get(nested_key)
        if isinstance(nested, dict):
            flat_items = [
                f"{k}={v}"
                for k, v in list(nested.items())[:8]
                if not isinstance(v, (dict, list)) and v is not None
            ]
            if flat_items:
                parts.append(f"{nested_key}: " + ", ".join(flat_items))

    if unfinished:
        parts.append("state=running_unfinished")
    return " | ".join(parts), unfinished, ts_candidate


def _extract_text_summary(raw: str, name: str, max_chars: int = 900) -> str:
    lines: list[str] = []
    for ln in raw.splitlines():
        s = ln.strip()
        if not s:
            continue
        lines.append(s)
        if sum(len(x) for x in lines) >= max_chars:
            break
    body = "\n".join(lines)[:max_chars]
    return f"artifact: {name}\n{body}"


class ProofArtifactCollector(BaseCollector):
    """Scans discovered project roots for Tier A verified reports, DONE/canary/benchmark JSONs & manifests."""

    source_name = "proof"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        tz = _tz(ctx.config.timezone)
        start = ctx.start.astimezone(tz) if ctx.start.tzinfo else ctx.start.replace(tzinfo=tz)
        until = ctx.until.astimezone(tz) if ctx.until.tzinfo else ctx.until.replace(tzinfo=tz)

        events: list[TraceEvent] = []
        errors: list[str] = []
        limits = ""

        for raw_root in ctx.config.project_roots:
            if not ctx.has_time():
                limits = "deadline reached during proof scan"
                break
            root = Path(raw_root).expanduser()
            if not root.exists() or not root.is_dir() or root.is_symlink() or sensitive_path(root):
                continue
            try:
                root_res = root.resolve()
            except OSError:
                continue
            project = infer_project_name(str(root_res))
            root_depth = len(root_res.parts)
            found_in_root = 0

            for cur_str, dirnames, filenames in os.walk(root_res, followlinks=False):
                if not ctx.has_time() or found_in_root >= MAX_PROOFS_PER_ROOT:
                    break
                cur = Path(cur_str)
                depth = len(cur.parts) - root_depth
                rel_parts = cur.relative_to(root_res).parts if cur != root_res else ()
                if depth >= MAX_PROOF_DEPTH:
                    dirnames[:] = []
                else:
                    filtered_dirs: list[str] = []
                    for d in sorted(dirnames):
                        # Keep .work only when it contains delivered QA results.
                        if d == ".work" and depth == 0:
                            filtered_dirs.append(d)
                            continue
                        if d in _PROOF_SKIP_DIRS or d.startswith("."):
                            continue
                        child = cur / d
                        if child.is_symlink() or sensitive_path(child):
                            continue
                        filtered_dirs.append(d)
                    dirnames[:] = filtered_dirs

                for fname in sorted(filenames):
                    if found_in_root >= MAX_PROOFS_PER_ROOT:
                        break
                    fpath = cur / fname
                    if fpath.is_symlink() or sensitive_path(fpath):
                        continue
                    art_type = _is_proof_file(fpath, rel_parts + (fname,))
                    if not art_type:
                        continue
                    try:
                        st = fpath.stat()
                    except OSError:
                        continue
                    if st.st_size == 0 or st.st_size > MAX_PROOF_FILE_BYTES:
                        continue
                    mtime_dt = datetime.fromtimestamp(st.st_mtime, tz=tz)
                    if mtime_dt < start or mtime_dt > until:
                        continue
                    try:
                        raw_text = fpath.read_text(encoding="utf-8", errors="replace")
                    except OSError as exc:
                        errors.append(f"{fname}: {redact(str(exc))[:120]}")
                        continue

                    unfinished = False
                    ev_dt = mtime_dt
                    time_basis = "file_mtime"
                    if fpath.suffix.lower() == ".json":
                        try:
                            parsed = json.loads(raw_text)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(parsed, dict):
                            continue
                        summary, unfinished, ts_raw = _extract_json_summary(parsed, fname)
                        parsed_dt = _try_parse_dt(ts_raw, tz)
                        if parsed_dt is not None:
                            ev_dt = parsed_dt
                            time_basis = "artifact_timestamp"
                    else:
                        summary = _extract_text_summary(raw_text, fname)

                    if ev_dt < start or ev_dt > until or in_exclusion_window(ev_dt, ctx.config.privacy_exclusions):
                        continue
                    rel_display = str(fpath.relative_to(root_res))
                    tier = "C" if unfinished else "A"
                    ev = TraceEvent(
                        event_id=make_event_id(self.source_name, rel_display, str(st.st_size), ev_dt.isoformat()),
                        source=self.source_name,
                        kind="experiment_result",
                        occurred_at=iso(ev_dt),
                        day=ev_dt.strftime("%Y-%m-%d"),
                        thread_id=f"proof:{project}",
                        project=project,
                        cwd=str(root_res),
                        title=f"{project} · {fname}",
                        role="observation",
                        excerpt=redact(summary),
                        source_ref=f"{root_res}/{rel_display}",
                        time_basis=time_basis,
                        is_error=False,
                        metadata={
                            "tier": tier,
                            "artifact_type": art_type,
                            "unfinished": unfinished,
                            "relative_path": rel_display,
                            "bytes": st.st_size,
                        },
                    )
                    events.append(ev)
                    found_in_root += 1

        state = "ok" if not errors else ("partial" if events else "error")
        return CollectorResult(
            status=make_status(self.source_name, state, len(events), started, errors=errors, limits=limits),
            events=events,
        )


class StandaloneInboxCollector(BaseCollector):
    """Collects user-dropped materials from ~/.tacit/inbox/YYYY-MM-DD/* and ~/.tacit/inbox/*.jsonl."""

    source_name = "inbox"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        inbox_dir = ctx.home / ".tacit" / "inbox"
        if not inbox_dir.exists() or not inbox_dir.is_dir() or inbox_dir.is_symlink():
            return CollectorResult(
                status=make_status(self.source_name, "ok", 0, started, limits="inbox empty")
            )

        tz = _tz(ctx.config.timezone)
        start = ctx.start.astimezone(tz) if ctx.start.tzinfo else ctx.start.replace(tzinfo=tz)
        until = ctx.until.astimezone(tz) if ctx.until.tzinfo else ctx.until.replace(tzinfo=tz)
        events: list[TraceEvent] = []
        errors: list[str] = []

        for entry in sorted(inbox_dir.iterdir()):
            if entry.is_symlink() or sensitive_path(entry):
                continue
            if entry.is_dir() and _DATE_DIR_RE.match(entry.name):
                day_str = entry.name
                try:
                    folder_dt = datetime.strptime(day_str, "%Y-%m-%d").replace(hour=12, tzinfo=tz)
                except ValueError:
                    continue
                if folder_dt.date() < start.date() or folder_dt.date() > until.date():
                    continue
                for fpath in sorted(entry.iterdir()):
                    if not fpath.is_file() or fpath.is_symlink() or sensitive_path(fpath):
                        continue
                    if fpath.suffix.lower() not in {".md", ".txt", ".json", ".jsonl", ".csv"}:
                        continue
                    try:
                        st = fpath.stat()
                        if st.st_size == 0 or st.st_size > MAX_INBOX_FILE_BYTES:
                            continue
                        raw = fpath.read_text(encoding="utf-8", errors="replace")
                    except OSError as exc:
                        errors.append(f"{fpath.name}: {redact(str(exc))[:120]}")
                        continue
                    ev = TraceEvent(
                        event_id=make_event_id("inbox", day_str, fpath.name, raw[:200]),
                        source="inbox",
                        kind="experiment_result" if fpath.suffix.lower() in {".json", ".csv"} else "note_modified",
                        occurred_at=iso(folder_dt),
                        day=day_str,
                        thread_id=f"inbox:{day_str}",
                        project="inbox",
                        cwd=str(entry),
                        title=f"Inbox · {fpath.name}",
                        role="user",
                        excerpt=redact(raw[:1600]),
                        source_ref=str(fpath),
                        time_basis="inbox_day_dir",
                        metadata={"tier": "A" if fpath.suffix.lower() in {".json", ".csv"} else "B", "filename": fpath.name},
                    )
                    events.append(ev)
            elif entry.is_file() and entry.suffix.lower() == ".jsonl":
                try:
                    st = entry.stat()
                    if st.st_size == 0 or st.st_size > MAX_INBOX_FILE_BYTES:
                        continue
                    for idx, line in enumerate(entry.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if not line.strip():
                            continue
                        try:
                            item = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(item, dict):
                            continue
                        dt = _try_parse_dt(item.get("occurred_at") or item.get("timestamp"), tz)
                        if dt is None or dt < start or dt > until:
                            continue
                        text = str(item.get("text") or item.get("content") or "").strip()
                        if not text:
                            continue
                        events.append(
                            TraceEvent(
                                event_id=make_event_id("inbox", entry.name, str(idx), text[:160]),
                                source="inbox",
                                kind="meeting_decision" if item.get("role") == "decision" else "note_modified",
                                occurred_at=iso(dt),
                                day=dt.strftime("%Y-%m-%d"),
                                thread_id=str(item.get("thread_id") or f"inbox:{entry.stem}"),
                                project=str(item.get("project") or "inbox"),
                                cwd="",
                                title=redact(str(item.get("title") or entry.stem)),
                                role=str(item.get("role") or "user"),
                                excerpt=redact(text[:2000]),
                                source_ref=str(item.get("source_ref") or f"{entry}#L{idx}"),
                                time_basis="event_timestamp",
                                metadata={"tier": "B"},
                            )
                        )
                except OSError as exc:
                    errors.append(f"{entry.name}: {redact(str(exc))[:120]}")

        return CollectorResult(
            status=make_status(self.source_name, "ok" if not errors else "partial", len(events), started, errors=errors),
            events=events,
        )
