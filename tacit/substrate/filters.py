"""Silent collection-layer noise, self-repo, cron, and personal-topic filtering."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tacit.core.config import TacitConfig, get_repo_root
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import redact

_PROTECTED_SOURCES = frozenset({"ingest", "inbox"})

_DROP_LABELS = {
    "self_or_cron": "自研或定时任务",
    "non_work_personal": "非工作闲聊/过滤词",
    "tool_call_noise": "工具调用过程噪音",
    "ephemeral_error": "临时语法或命令报错",
}

_CRON_OR_INTERNAL_MARKERS = (
    "请整理今天的工作上下文，实际写入 Obsidian vault：",
    "工作记录系统/运行记录",
    "工作记录系统/脚本",
    ".work-records/",
    "daily-work-records",
    "Tacit parallel engineering swarm",
    "34-expert Tacit Super Muscle Swarm",
    "ABSOLUTE TRUTH & ANTI-SLOP LAWS:",
)

_EPHEMERAL_NOISE_RE = re.compile(
    r"(?i)(?:"
    r"SyntaxError:|"
    r"IndentationError:|"
    r"fatal:\s+not\s+a\s+git\s+repository|"
    r"No\s+such\s+file\s+or\s+directory|"
    r"command\s+not\s+found|"
    r"<BROWSER_HOST_FACTS>|"
    r"<CONTEXT_SUMMARY>|"
    r"<system-reminder>|"
    r"\[plan review due\]"
    r")"
)

_ENGINEERING_ROOT_MARKERS = (
    "/Documents/Projects/",
    "/Documents/mvp/",
    "/Projects/",
    "/workspace/",
    "/workspaces/",
    "/repos/",
    "/code/",
    "/dev/",
)


def _is_under_repo(path_str: str, repo_root: Path) -> bool:
    if not path_str:
        return False
    try:
        resolved = str(repo_root.resolve())
        norm = path_str.replace("\\", "/")
        return resolved in norm or norm.rstrip("/") == resolved
    except OSError:
        return False


def _is_engineering_cwd(cwd: str, repo_root: Path | None = None) -> bool:
    if not cwd:
        return False
    norm = cwd.replace("\\", "/")
    if repo_root and _is_under_repo(norm, repo_root):
        return False
    if "obsidian_vaults" in norm:
        return False
    return any(marker in norm for marker in _ENGINEERING_ROOT_MARKERS)


def _matches_personal_keyword(text: str, keywords: list[str]) -> bool:
    if not text or not keywords:
        return False
    low = text.lower()
    return any(kw.lower() in low for kw in keywords if kw.strip())


def _is_self_or_cron(ev: TraceEvent, cfg: TacitConfig, repo_root: Path) -> bool:
    combined_path = f"{ev.cwd}\n{ev.source_ref}"
    if cfg.exclude_self_repo:
        if _is_under_repo(ev.cwd, repo_root) or _is_under_repo(ev.source_ref, repo_root):
            return True
        if ev.project.lower() == "tacit":
            return True
    if not cfg.obsidian_vaults and "obsidian_vaults" in combined_path.lower():
        return True
    if any(m in combined_path for m in ("工作记录系统", "每日记录", ".work-records")):
        return True
    haystack = f"{ev.title}\n{ev.excerpt[:1000]}"
    if any(marker in haystack for marker in _CRON_OR_INTERNAL_MARKERS):
        return True
    return False


def _ephemeral_noise_label(ev: TraceEvent) -> str | None:
    if ev.kind == "tool_call":
        # Raw shell/tool call traces dilute editorial compilation; keep proofs & recoveries instead.
        return _DROP_LABELS["tool_call_noise"]
    text = f"{ev.title}\n{ev.excerpt[:800]}"
    if "<BROWSER_HOST_FACTS>" in text or "<CONTEXT_SUMMARY>" in text or "<system-reminder>" in text:
        return _DROP_LABELS["tool_call_noise"]
    if ev.is_error or ev.kind == "tool_failure":
        if _EPHEMERAL_NOISE_RE.search(text):
            return _DROP_LABELS["ephemeral_error"]
    return None


def _is_ephemeral_noise(ev: TraceEvent) -> bool:
    return _ephemeral_noise_label(ev) is not None


def _build_dropped_row(ev: TraceEvent, drop_reason: str, drop_label: str) -> dict[str, Any]:
    return {
        "event_id": ev.event_id,
        "source": ev.source,
        "kind": ev.kind,
        "occurred_at": ev.occurred_at,
        "day": ev.day or ev.occurred_at[:10],
        "project": ev.project,
        "title": redact(ev.title)[:160],
        "excerpt": redact(ev.excerpt)[:600],
        "source_ref": redact(ev.source_ref)[:200],
        "drop_reason": drop_reason,
        "drop_label": drop_label,
    }


def _redact_event(ev: TraceEvent) -> TraceEvent:
    return ev.model_copy(
        update={
            "title": redact(ev.title),
            "excerpt": redact(ev.excerpt),
            "source_ref": redact(ev.source_ref),
        }
    )


def filter_events_with_audit(
    events: list[TraceEvent],
    cfg: TacitConfig,
    repo_root: Path | None = None,
    rescued_ids: set[str] | None = None,
) -> tuple[list[TraceEvent], list[dict[str, Any]], dict[str, int]]:
    """Apply silent collection-layer filtering with an audit trail of dropped events.

    Events with ``ev.source in {"ingest", "inbox"}`` or ``ev.event_id in rescued_ids``
    are never dropped (they are still credential-redacted).

    Returns ``(clean_events, dropped_rows, stats_dict)``.
    """
    resolved_repo = repo_root if repo_root is not None else get_repo_root()
    rescue_set = rescued_ids or set()
    stats = {
        "self_or_cron": 0,
        "non_work_personal": 0,
        "ephemeral_noise": 0,
        "total_dropped": 0,
        "total_kept": 0,
    }
    if not cfg.silent_filter_enabled:
        redacted = [_redact_event(ev) for ev in events]
        stats["total_kept"] = len(redacted)
        return redacted, [], stats

    keywords = [k.strip() for k in cfg.silent_filter_keywords if k.strip()]

    # First pass: detect non-engineering threads carrying personal/leisure keywords.
    personal_threads: set[str] = set()
    thread_has_eng_cwd: set[str] = set()
    for ev in events:
        if ev.thread_id and _is_engineering_cwd(ev.cwd, resolved_repo):
            thread_has_eng_cwd.add(ev.thread_id)

    for ev in events:
        if not ev.thread_id or ev.thread_id in thread_has_eng_cwd:
            continue
        if ev.source in {"git", "harbor", "proof", "ingest", "inbox"}:
            continue
        blob = f"{ev.title}\n{ev.excerpt[:1200]}"
        if _matches_personal_keyword(blob, keywords):
            personal_threads.add(ev.thread_id)

    kept: list[TraceEvent] = []
    dropped: list[dict[str, Any]] = []
    for ev in events:
        if ev.source in _PROTECTED_SOURCES or ev.event_id in rescue_set:
            kept.append(_redact_event(ev))
            continue

        if _is_self_or_cron(ev, cfg, resolved_repo):
            stats["self_or_cron"] += 1
            stats["total_dropped"] += 1
            dropped.append(_build_dropped_row(ev, "self_or_cron", _DROP_LABELS["self_or_cron"]))
            continue

        if ev.source not in {"git", "harbor", "proof"}:
            if ev.thread_id and ev.thread_id in personal_threads:
                stats["non_work_personal"] += 1
                stats["total_dropped"] += 1
                dropped.append(_build_dropped_row(ev, "non_work_personal", _DROP_LABELS["non_work_personal"]))
                continue
            if not _is_engineering_cwd(ev.cwd, resolved_repo) and _matches_personal_keyword(
                f"{ev.title}\n{ev.excerpt[:1200]}", keywords
            ):
                stats["non_work_personal"] += 1
                stats["total_dropped"] += 1
                dropped.append(_build_dropped_row(ev, "non_work_personal", _DROP_LABELS["non_work_personal"]))
                continue

        noise_label = _ephemeral_noise_label(ev)
        if noise_label is not None:
            stats["ephemeral_noise"] += 1
            stats["total_dropped"] += 1
            dropped.append(_build_dropped_row(ev, "ephemeral_noise", noise_label))
            continue

        kept.append(_redact_event(ev))

    stats["total_kept"] = len(kept)
    return kept, dropped, stats


def filter_events_silently(
    events: list[TraceEvent],
    cfg: TacitConfig,
    repo_root: Path | None = None,
) -> tuple[list[TraceEvent], dict[str, int]]:
    """Apply silent collection-layer filtering and credential redaction before bundling.

    Returns (clean_events, stats_dict).
    """
    kept, _dropped, stats = filter_events_with_audit(events, cfg, repo_root=repo_root)
    return kept, stats
