"""Read-only collectors for Git commit history and Harbor evaluation results."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tacit.collectors.base import BaseCollector, CollectorContext, CollectorResult
from tacit.core.config import TacitConfig
from tacit.core.schemas import CollectorStatus, TraceEvent
from tacit.security.guardrails import (
    TZ,
    in_exclusion_window,
    infer_project_name,
    iso,
    make_event_id,
    parse_ts,
    redact,
    safe_git_cmd,
    sensitive_path,
)

COMMIT_MARKER = "__TACIT_COMMIT__"
GIT_TIMEOUT_SECONDS = 8
MAX_COMMITS_PER_REPO = 120
MAX_HARBOR_FILE_BYTES = 2 * 1024 * 1024
MAX_STAT_LINES = 14

GIT_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "artifacts",
    "chrome-profile",
}

HARBOR_SKIP_DIRS = {
    "node_modules",
    ".venv",
    "venv",
    "artifacts",
    "chrome-profile",
    "environment",
    "verifier",
    ".git",
    "__pycache__",
    "dist",
    "build",
    ".pytest_cache",
    ".mypy_cache",
}

HARBOR_PRIORITY_DIRS = {"harbor-jobs", "harbor-review", "var", "首样"}

STAT_SUMMARY_RE = re.compile(
    r"(?P<files>\d+)\s+files?\s+changed"
    r"(?:,\s+(?P<ins>\d+)\s+insertions?\(\+\))?"
    r"(?:,\s+(?P<dels>\d+)\s+deletions?\(-\))?"
)


def _resolve_tz(tz_name: str) -> Any:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return TZ


def _normalize_dt(raw: Any, tz: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = parse_ts(str(raw), fallback_tz=tz) if not isinstance(raw, datetime) else raw
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def _truncate(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[: max(0, max_chars - 16)].rstrip() + "\n...[truncated]", True


def _is_git_repo(directory: Path) -> bool:
    dot_git = directory / ".git"
    if dot_git.is_symlink():
        return False
    return dot_git.is_dir() or dot_git.is_file()


def _discover_git_repos(roots: list[str], max_depth: int = 2) -> list[Path]:
    repos: list[Path] = []
    seen: set[Path] = set()

    for raw_root in roots:
        root = Path(raw_root).expanduser()
        if not root.exists() or not root.is_dir() or root.is_symlink() or sensitive_path(root):
            continue
        root_resolved = root.resolve()
        if sensitive_path(root_resolved):
            continue
        root_depth = len(root_resolved.parts)

        for current_str, dirnames, _filenames in os.walk(root_resolved, followlinks=False):
            current = Path(current_str)
            depth = len(current.parts) - root_depth

            if _is_git_repo(current) and not sensitive_path(current):
                resolved = current.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    repos.append(resolved)

            if depth >= max_depth:
                dirnames[:] = []
                continue

            filtered: list[str] = []
            for name in sorted(dirnames):
                if name in GIT_SKIP_DIRS:
                    continue
                child = current / name
                if child.is_symlink() or sensitive_path(child):
                    continue
                filtered.append(name)
            dirnames[:] = filtered

    return repos


def _sanitize_stat_block(stat_lines: list[str]) -> tuple[str, dict[str, int]]:
    clean_lines: list[str] = []
    stats_meta: dict[str, int] = {}

    for raw_line in stat_lines:
        line = raw_line.strip()
        if not line:
            continue
        if "|" in line:
            rel_candidate = line.split("|", 1)[0].strip()
            if sensitive_path(rel_candidate):
                continue
        m = STAT_SUMMARY_RE.search(line)
        if m:
            stats_meta["files_changed"] = int(m.group("files"))
            if m.group("ins"):
                stats_meta["insertions"] = int(m.group("ins"))
            if m.group("dels"):
                stats_meta["deletions"] = int(m.group("dels"))
        clean_lines.append(redact(line))

    if len(clean_lines) > MAX_STAT_LINES:
        # Preserve trailing summary line if present.
        summary = clean_lines[-1] if STAT_SUMMARY_RE.search(clean_lines[-1]) else ""
        head = clean_lines[: MAX_STAT_LINES - (2 if summary else 1)]
        omitted = len(clean_lines) - len(head) - (1 if summary else 0)
        head.append(f"... ({omitted} more stat lines)")
        if summary:
            head.append(summary)
        clean_lines = head

    return "\n".join(clean_lines), stats_meta


_NOREPLY_PREFIX_RE = re.compile(r"^\d+\+")


def _read_git_config_value(repo: Path, key: str) -> str:
    try:
        proc = subprocess.run(
            safe_git_cmd(repo, "config", "--get", key),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0:
            return (proc.stdout or "").strip()
    except (subprocess.TimeoutExpired, OSError):
        pass
    return ""


def _resolve_own_git_authors(repo: Path, cfg: TacitConfig) -> tuple[set[str], set[str]]:
    raw_emails = [
        *cfg.git_author_emails,
        os.environ.get("GIT_AUTHOR_EMAIL", ""),
        os.environ.get("GIT_COMMITTER_EMAIL", ""),
        _read_git_config_value(repo, "user.email"),
    ]
    raw_names = [
        *cfg.git_author_names,
        os.environ.get("GIT_AUTHOR_NAME", ""),
        os.environ.get("GIT_COMMITTER_NAME", ""),
        _read_git_config_value(repo, "user.name"),
    ]
    own_emails: set[str] = set()
    for em in raw_emails:
        cleaned = em.strip().lower()
        if not cleaned:
            continue
        own_emails.add(cleaned)
        if "@" in cleaned:
            local = cleaned.split("@", 1)[0]
            local_base = _NOREPLY_PREFIX_RE.sub("", local)
            if local_base:
                own_emails.add(f"{local_base}@users.noreply.github.com")
                own_emails.add(f"{local}@users.noreply.github.com")
    own_names = {nm.strip().lower() for nm in raw_names if nm.strip()}
    return own_emails, own_names


def _matches_own_author(
    author: str,
    author_email: str,
    own_emails: set[str],
    own_names: set[str],
) -> bool:
    em = author_email.strip().lower()
    if em:
        if em in own_emails:
            return True
        if em.endswith("@users.noreply.github.com"):
            local = em.split("@", 1)[0]
            stripped_local = _NOREPLY_PREFIX_RE.sub("", local)
            if f"{stripped_local}@users.noreply.github.com" in own_emails:
                return True
    nm = author.strip().lower()
    return bool(nm and nm in own_names)


def _parse_git_log(
    repo: Path,
    raw_output: str,
    start: datetime,
    until: datetime,
    tz: Any,
    exclusions: list[Any],
    excerpt_max_chars: int,
    *,
    filter_authors: bool = False,
    own_emails: set[str] | None = None,
    own_names: set[str] | None = None,
) -> list[TraceEvent]:
    events: list[TraceEvent] = []
    project = infer_project_name(str(repo))
    repo_str = str(repo)
    emails_set = own_emails or set()
    names_set = own_names or set()
    enforce_author = filter_authors and bool(emails_set or names_set)

    for chunk in raw_output.split(COMMIT_MARKER):
        chunk = chunk.strip("\n")
        if not chunk.strip():
            continue
        lines = chunk.splitlines()
        header = lines[0]
        parts = header.split("\t", 4)
        if len(parts) >= 5:
            commit_hash, commit_iso, author, author_email, subject = (p.strip() for p in parts)
        elif len(parts) == 4:
            commit_hash, commit_iso, author, subject = (p.strip() for p in parts)
            author_email = ""
        else:
            continue
        if not commit_hash:
            continue
        if enforce_author and not _matches_own_author(author, author_email, emails_set, names_set):
            continue

        dt = _normalize_dt(commit_iso, tz)
        if dt is None:
            continue
        if dt < start or dt > until:
            continue
        if in_exclusion_window(dt, exclusions):
            continue

        stat_text, stats_meta = _sanitize_stat_block(lines[1:])
        safe_author = redact(author)
        safe_subject = redact(subject)

        body_parts = [
            f"commit {commit_hash[:12]}",
            f"author: {safe_author}",
            f"subject: {safe_subject}",
        ]
        if stat_text:
            body_parts.append(stat_text)

        excerpt_raw = "\n".join(body_parts)
        excerpt, truncated = _truncate(excerpt_raw, excerpt_max_chars)
        short_hash = commit_hash[:8]
        title = f"{short_hash} {safe_subject}"[:200]
        day = dt.strftime("%Y-%m-%d")

        events.append(
            TraceEvent(
                event_id=make_event_id("git", f"{repo_str}:{commit_hash}", "git_commit", excerpt),
                source="git",
                kind="git_commit",
                occurred_at=iso(dt),
                day=day,
                thread_id=f"git:{repo.name}",
                project=project,
                cwd=repo_str,
                title=title,
                role="observation",
                excerpt=excerpt,
                source_ref=f"{repo_str}@{commit_hash[:12]}",
                time_basis="commit_timestamp",
                is_error=False,
                truncated=truncated,
                metadata={
                    "commit_hash": commit_hash,
                    "author": safe_author,
                    "repo_name": repo.name,
                    **stats_meta,
                },
            )
        )

    return events


class GitCollector(BaseCollector):
    """Collects read-only Git commit logs across configured project roots."""

    source = "git"
    source_name = "git"
    limits = (
        f"Depth <= 2 under project_roots; max {MAX_COMMITS_PER_REPO} commits/repo; "
        f"{GIT_TIMEOUT_SECONDS}s timeout; read-only git log"
    )

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        t0 = time.monotonic()
        deadline = t0 + max(5, ctx.config.collector_max_seconds)
        tz = _resolve_tz(ctx.config.timezone)
        start = ctx.start.astimezone(tz) if ctx.start.tzinfo else ctx.start.replace(tzinfo=tz)
        until = ctx.until.astimezone(tz) if ctx.until.tzinfo else ctx.until.replace(tzinfo=tz)

        events: list[TraceEvent] = []
        errors: list[str] = []
        repos = _discover_git_repos(ctx.config.project_roots, max_depth=2)
        succeeded_repos = 0

        for repo in repos:
            if time.monotonic() >= deadline:
                errors.append(f"deadline reached after {succeeded_repos}/{len(repos)} repos")
                break
            try:
                cmd = safe_git_cmd(
                    repo,
                    "log",
                    f"--since={iso(start)}",
                    f"--until={iso(until)}",
                    "--stat=80",
                    f"--pretty=format:{COMMIT_MARKER}%H%x09%cI%x09%an%x09%ae%x09%s",
                    "-n",
                    str(MAX_COMMITS_PER_REPO),
                )
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=GIT_TIMEOUT_SECONDS,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                errors.append(f"{repo.name}: git log timed out after {GIT_TIMEOUT_SECONDS}s")
                continue
            except Exception as exc:
                errors.append(f"{repo.name}: {redact(str(exc))[:180]}")
                continue

            if proc.returncode != 0:
                stderr = (proc.stderr or "").strip()
                if "does not have any commits yet" in stderr or "your current branch" in stderr.lower():
                    succeeded_repos += 1
                    continue
                errors.append(f"{repo.name}: {redact(stderr or f'exit {proc.returncode}')[:180]}")
                continue

            succeeded_repos += 1
            own_emails: set[str] = set()
            own_names: set[str] = set()
            if ctx.config.git_author_filter_enabled:
                own_emails, own_names = _resolve_own_git_authors(repo, ctx.config)
            events.extend(
                _parse_git_log(
                    repo=repo,
                    raw_output=proc.stdout or "",
                    start=start,
                    until=until,
                    tz=tz,
                    exclusions=ctx.config.privacy_exclusions,
                    excerpt_max_chars=ctx.config.excerpt_max_chars,
                    filter_authors=ctx.config.git_author_filter_enabled,
                    own_emails=own_emails,
                    own_names=own_names,
                )
            )

        elapsed = round(time.monotonic() - t0, 3)
        if errors and not events and succeeded_repos == 0 and repos:
            state = "error"
        elif errors:
            state = "degraded"
        elif events:
            state = "ok"
        elif repos:
            state = "empty"
        else:
            state = "unavailable"

        status = CollectorStatus(
            source=self.source,
            state=state,
            events_found=len(events),
            errors=errors[:20],
            last_checked_at=iso(datetime.now(tz)),
            limits=f"{self.limits}; repos={len(repos)}",
            elapsed_seconds=elapsed,
        )
        return CollectorResult(events=events, status=status)


def _discover_harbor_results(roots: list[str], deadline: float) -> list[Path]:
    matches: list[Path] = []
    seen: set[Path] = set()

    for raw_root in roots:
        if time.monotonic() >= deadline:
            break
        root = Path(raw_root).expanduser()
        if not root.exists() or not root.is_dir() or root.is_symlink() or sensitive_path(root):
            continue
        root_resolved = root.resolve()
        if sensitive_path(root_resolved):
            continue
        root_depth = len(root_resolved.parts)

        for current_str, dirnames, filenames in os.walk(root_resolved, followlinks=False):
            if time.monotonic() >= deadline:
                break
            current = Path(current_str)
            rel_parts = current.relative_to(root_resolved).parts if current != root_resolved else ()
            depth = len(current.parts) - root_depth
            in_priority = any(p in HARBOR_PRIORITY_DIRS for p in rel_parts)
            max_depth = 8 if in_priority else 6

            if "result.json" in filenames:
                candidate = current / "result.json"
                if not candidate.is_symlink() and not sensitive_path(candidate):
                    resolved = candidate.resolve()
                    if resolved not in seen and not sensitive_path(resolved):
                        seen.add(resolved)
                        matches.append(resolved)

            if depth >= max_depth:
                dirnames[:] = []
                continue

            filtered: list[str] = []
            for name in sorted(dirnames):
                if name in HARBOR_SKIP_DIRS:
                    continue
                child = current / name
                if child.is_symlink() or sensitive_path(child):
                    continue
                filtered.append(name)
            dirnames[:] = filtered

    return matches


def _is_harbor_payload(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    stats = data.get("stats")
    if isinstance(stats, dict) and "evals" in stats:
        return True
    if "reward" in data or "n_trials" in data:
        return True
    return False


def _compact_eval_entry(eval_data: Any) -> dict[str, Any]:
    if not isinstance(eval_data, dict):
        return {}
    entry: dict[str, Any] = {}
    for key in ("n_trials", "n_errors", "passed", "pass", "pass_count", "failed", "fail", "fail_count"):
        if key in eval_data:
            entry[key] = eval_data[key]
    reward_stats = eval_data.get("reward_stats")
    if isinstance(reward_stats, dict):
        compact_rewards: dict[str, Any] = {}
        for rk, rv in list(reward_stats.items())[:6]:
            if isinstance(rv, dict):
                compact_rewards[str(rk)] = {
                    k: v for k, v in rv.items() if k in {"mean", "min", "max", "median", "sum", "count"}
                }
            elif isinstance(rv, (int, float, str, bool)) or rv is None:
                compact_rewards[str(rk)] = rv
        if compact_rewards:
            entry["reward_stats"] = compact_rewards
    metrics = eval_data.get("metrics")
    if isinstance(metrics, list) and metrics:
        compact_metrics = []
        for m in metrics[:6]:
            if isinstance(m, dict):
                compact_metrics.append(
                    {k: v for k, v in m.items() if isinstance(v, (int, float, str, bool)) or v is None}
                )
        if compact_metrics:
            entry["metrics"] = compact_metrics
    exc_stats = eval_data.get("exception_stats")
    if isinstance(exc_stats, dict) and exc_stats:
        entry["exceptions"] = {
            str(k): (len(v) if isinstance(v, list) else v)
            for k, v in list(exc_stats.items())[:8]
        }
    return entry


def _summarize_harbor_result(data: dict[str, Any], path: Path) -> tuple[dict[str, Any], bool]:
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    job_name = str(
        data.get("job_name")
        or data.get("name")
        or data.get("task_name")
        or path.parent.name
    )
    summary: dict[str, Any] = {"job_name": job_name}

    for field in ("n_trials", "n_errors", "reward", "cost_usd", "status", "started_at", "finished_at"):
        val = data.get(field)
        if val is None and field in stats:
            val = stats[field]
        if val is not None:
            summary[field] = val

    total_errors = int(summary["n_errors"]) if isinstance(summary.get("n_errors"), (int, float)) else 0
    total_passes = 0
    total_fails = 0
    evals_raw = stats.get("evals")
    if isinstance(evals_raw, dict) and evals_raw:
        compact_evals: dict[str, Any] = {}
        for eval_name, eval_val in list(evals_raw.items())[:12]:
            ce = _compact_eval_entry(eval_val)
            compact_evals[str(eval_name)] = ce
            if isinstance(ce.get("n_errors"), (int, float)):
                total_errors += int(ce["n_errors"])
            for pk in ("passed", "pass", "pass_count"):
                if isinstance(ce.get(pk), (int, float)):
                    total_passes += int(ce[pk])
            for fk in ("failed", "fail", "fail_count"):
                if isinstance(ce.get(fk), (int, float)):
                    total_fails += int(ce[fk])
        summary["evals"] = compact_evals
        if len(evals_raw) > 12:
            summary["evals_omitted"] = len(evals_raw) - 12

    if "passed" not in summary and total_passes:
        summary["passed"] = total_passes
    if "failed" not in summary and total_fails:
        summary["failed"] = total_fails
    if "n_errors" not in summary and total_errors:
        summary["n_errors"] = total_errors

    status_str = str(summary.get("status", "")).lower()
    is_error = (
        total_errors > 0
        or status_str in {"error", "failed", "failure", "crash"}
        or (total_fails > 0 and total_passes == 0)
    )
    return summary, is_error


class HarborCollector(BaseCollector):
    """Collects Harbor benchmark/experiment result.json summaries."""

    source = "harbor"
    source_name = "harbor"
    limits = (
        "Depth <= 6 (8 in harbor-jobs/harbor-review/var/首样); result.json <= 2MB; "
        "skips node_modules/.venv/artifacts/chrome-profile/environment/verifier"
    )

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        t0 = time.monotonic()
        deadline = t0 + max(5, ctx.config.collector_max_seconds)
        tz = _resolve_tz(ctx.config.timezone)
        start = ctx.start.astimezone(tz) if ctx.start.tzinfo else ctx.start.replace(tzinfo=tz)
        until = ctx.until.astimezone(tz) if ctx.until.tzinfo else ctx.until.replace(tzinfo=tz)

        events: list[TraceEvent] = []
        errors: list[str] = []
        candidates = _discover_harbor_results(ctx.config.project_roots, deadline=deadline)

        for path in candidates:
            if time.monotonic() >= deadline:
                errors.append(f"deadline reached while scanning {len(candidates)} result.json files")
                break
            try:
                if path.is_symlink() or sensitive_path(path):
                    continue
                st = path.stat()
                if st.st_size > MAX_HARBOR_FILE_BYTES or st.st_size == 0:
                    continue
                raw_text = path.read_text(encoding="utf-8", errors="replace")
                data = json.loads(raw_text)
            except (OSError, json.JSONDecodeError):
                continue
            except Exception as exc:
                errors.append(f"{path.name}: {redact(str(exc))[:160]}")
                continue

            if not _is_harbor_payload(data):
                continue

            raw_ts = data.get("finished_at") or data.get("completed_at") or data.get("ended_at")
            time_basis = "finished_at" if data.get("finished_at") else "completed_at"
            dt = _normalize_dt(raw_ts, tz)
            if dt is None:
                continue
            if dt < start or dt > until:
                continue
            if in_exclusion_window(dt, ctx.config.privacy_exclusions):
                continue

            summary, is_error = _summarize_harbor_result(data, path)
            job_name = redact(str(summary.get("job_name") or path.parent.name))
            project = infer_project_name(str(path))
            excerpt_raw = redact(json.dumps(summary, ensure_ascii=False, indent=2))
            excerpt, truncated = _truncate(excerpt_raw, ctx.config.excerpt_max_chars)
            day = dt.strftime("%Y-%m-%d")

            events.append(
                TraceEvent(
                    event_id=make_event_id("harbor", f"{path}:{iso(dt)}", "experiment_result", excerpt),
                    source="harbor",
                    kind="experiment_result",
                    occurred_at=iso(dt),
                    day=day,
                    thread_id=f"harbor:{job_name}",
                    project=project,
                    cwd=str(path.parent),
                    title=f"Harbor {job_name}"[:200],
                    role="observation",
                    excerpt=excerpt,
                    source_ref=str(path),
                    time_basis=time_basis,
                    is_error=is_error,
                    truncated=truncated,
                    metadata=summary,
                )
            )

        elapsed = round(time.monotonic() - t0, 3)
        if errors and not events:
            state = "degraded"
        elif events:
            state = "ok"
        else:
            state = "empty"

        status = CollectorStatus(
            source=self.source,
            state=state,
            events_found=len(events),
            errors=errors[:20],
            last_checked_at=iso(datetime.now(tz)),
            limits=f"{self.limits}; matched_files={len(candidates)}",
            elapsed_seconds=elapsed,
        )
        return CollectorResult(events=events, status=status)
