"""Silent collection-layer noise, self-repo, cron, and personal-topic filtering."""

from __future__ import annotations

import re
from pathlib import Path

from tacit.core.config import TacitConfig, get_repo_root
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import redact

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


def _is_ephemeral_noise(ev: TraceEvent) -> bool:
    if ev.kind == "tool_call":
        # Raw shell/tool call traces dilute editorial compilation; keep proofs & recoveries instead.
        return True
    text = f"{ev.title}\n{ev.excerpt[:800]}"
    if "<BROWSER_HOST_FACTS>" in text or "<CONTEXT_SUMMARY>" in text or "<system-reminder>" in text:
        return True
    if ev.is_error or ev.kind == "tool_failure":
        if _EPHEMERAL_NOISE_RE.search(text):
            return True
    return False


def filter_events_silently(
    events: list[TraceEvent],
    cfg: TacitConfig,
    repo_root: Path | None = None,
) -> tuple[list[TraceEvent], dict[str, int]]:
    """Apply silent collection-layer filtering and credential redaction before bundling.

    Returns (clean_events, stats_dict).
    """
    resolved_repo = repo_root if repo_root is not None else get_repo_root()
    stats = {
        "self_or_cron": 0,
        "non_work_personal": 0,
        "ephemeral_noise": 0,
        "total_dropped": 0,
        "total_kept": 0,
    }
    if not cfg.silent_filter_enabled:
        redacted = [
            ev.model_copy(
                update={
                    "title": redact(ev.title),
                    "excerpt": redact(ev.excerpt),
                    "source_ref": redact(ev.source_ref),
                }
            )
            for ev in events
        ]
        stats["total_kept"] = len(redacted)
        return redacted, stats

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
        if ev.source in {"git", "harbor", "proof"}:
            continue
        blob = f"{ev.title}\n{ev.excerpt[:1200]}"
        if _matches_personal_keyword(blob, keywords):
            personal_threads.add(ev.thread_id)

    kept: list[TraceEvent] = []
    for ev in events:
        if _is_self_or_cron(ev, cfg, resolved_repo):
            stats["self_or_cron"] += 1
            stats["total_dropped"] += 1
            continue

        if ev.source not in {"git", "harbor", "proof"}:
            if ev.thread_id and ev.thread_id in personal_threads:
                stats["non_work_personal"] += 1
                stats["total_dropped"] += 1
                continue
            if not _is_engineering_cwd(ev.cwd, resolved_repo) and _matches_personal_keyword(
                f"{ev.title}\n{ev.excerpt[:1200]}", keywords
            ):
                stats["non_work_personal"] += 1
                stats["total_dropped"] += 1
                continue

        if _is_ephemeral_noise(ev):
            stats["ephemeral_noise"] += 1
            stats["total_dropped"] += 1
            continue

        kept.append(
            ev.model_copy(
                update={
                    "title": redact(ev.title),
                    "excerpt": redact(ev.excerpt),
                    "source_ref": redact(ev.source_ref),
                }
            )
        )

    stats["total_kept"] = len(kept)
    return kept, stats
