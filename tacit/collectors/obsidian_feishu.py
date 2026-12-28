"""Read-only collectors for Obsidian markdown vaults and optional Feishu/Lark sources."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from datetime import date, datetime, time as dt_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from tacit.collectors.base import BaseCollector, CollectorContext, CollectorResult
from tacit.core.schemas import CollectorStatus, TraceEvent
from tacit.security.guardrails import (
    TZ,
    in_exclusion_window,
    infer_project_name,
    is_lark_cmd_allowed,
    iso,
    make_event_id,
    parse_ts,
    redact,
    sensitive_path,
)

MAX_MARKDOWN_BYTES = 256 * 1024
MAX_FEISHU_JSONL_BYTES = 5 * 1024 * 1024
MAX_FEISHU_LINES_PER_FILE = 5000
MAX_DAILY_SECTIONS = 12
MAX_REGULAR_HEADINGS = 15

OBSIDIAN_SKIP_DIRS = {
    ".git",
    ".obsidian",
    ".work-records",
    "归档",
    "脚本",
    ".trash",
    "node_modules",
}

DAILY_SKIP_HEADINGS = ("原始证据", "附录", "元数据", "模板说明", "链接索引", "appendix", "metadata")
DECISION_HEADING_KEYWORDS = (
    "关键决策",
    "核心决策",
    "决策",
    "决定",
    "结论",
    "共识",
    "拍板",
    "会议",
    "decision",
    "conclusion",
    "meeting",
)
HIGH_SIGNAL_HEADING_KEYWORDS = (
    "今日概览",
    "概览",
    "核心进展",
    "进展",
    "完成",
    "下一步",
    "后续",
    "明日",
    "问题",
    "阻塞",
    "风险",
    "踩坑",
    "复盘",
    "洞察",
    "summary",
    "overview",
    "next",
    "blocker",
    "issue",
    "progress",
    "learning",
    "insight",
)
BLOCKER_KEYWORDS = ("阻塞", "blocker", "风险", "故障", "失败")

DAILY_NOTE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")
HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
H2_SPLIT_RE = re.compile(r"(?m)^##\s+(.+?)\s*$")
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)


def _resolve_tz(tz_name: str) -> Any:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return TZ


def _parse_any_ts(raw: Any, tz: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, date):
        dt = datetime.combine(raw, dt_time(12, 0), tzinfo=tz)
    elif isinstance(raw, (int, float)):
        # Heuristic: values > 1e12 are Unix milliseconds.
        epoch = float(raw) / 1000.0 if abs(float(raw)) > 1e12 else float(raw)
        try:
            dt = datetime.fromtimestamp(epoch, tz=tz)
        except (OSError, OverflowError, ValueError):
            return None
    else:
        text = str(raw).strip()
        if not text:
            return None
        if text.isdigit():
            return _parse_any_ts(int(text), tz)
        try:
            dt = parse_ts(text, fallback_tz=tz)
        except (ValueError, TypeError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def _truncate(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[: max(0, max_chars - 16)].rstrip() + "\n...[truncated]", True


def _has_evidence_subpath(parts: tuple[str, ...]) -> bool:
    for idx in range(len(parts) - 1):
        if parts[idx] == "运行记录" and parts[idx + 1] == "证据":
            return True
    return False


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    raw_yaml = match.group(1)
    body = text[match.end() :]
    try:
        parsed = yaml.safe_load(raw_yaml)
        if isinstance(parsed, dict):
            return parsed, body
    except Exception:
        pass
    return {}, body


def _parse_filename_date(name: str) -> date | None:
    match = DAILY_NOTE_RE.match(name)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _is_daily_note(rel_parts: tuple[str, ...], filename_date: date | None) -> bool:
    if filename_date is None:
        return False
    return "每日记录" in rel_parts or ("工作记录" in rel_parts)


def _pick_note_timestamp(
    frontmatter: dict[str, Any],
    filename_date: date | None,
    mtime_dt: datetime,
    until: datetime,
    tz: Any,
    *,
    is_daily: bool,
) -> tuple[datetime, str]:
    if is_daily:
        for key in ("coverage_until", "run_started_at"):
            dt = _parse_any_ts(frontmatter.get(key), tz)
            if dt is not None:
                return dt, key
        if filename_date is not None:
            candidate = datetime.combine(filename_date, dt_time(12, 0), tzinfo=tz)
            if filename_date == until.date() and candidate > until:
                candidate = until
            return candidate, "note_date"
    for key in ("updated_at", "coverage_until", "run_started_at"):
        dt = _parse_any_ts(frontmatter.get(key), tz)
        if dt is not None:
            return dt, key
    if filename_date is not None:
        candidate = datetime.combine(filename_date, dt_time(12, 0), tzinfo=tz)
        if filename_date == until.date() and candidate > until:
            candidate = until
        return candidate, "note_date"
    return mtime_dt, "file_mtime"


def _split_h2_sections(body: str) -> list[tuple[str, str]]:
    matches = list(H2_SPLIT_RE.finditer(body))
    if not matches:
        return []
    sections: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        heading = m.group(1).strip()
        start_pos = m.end()
        end_pos = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
        content = body[start_pos:end_pos].strip()
        if not heading or not content:
            continue
        sections.append((heading, content))
    return sections


def _clean_section_text(text: str) -> str:
    # Strip HTML comments and compress excessive blank lines.
    cleaned = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _section_priority(heading: str) -> int:
    low = heading.lower()
    if any(k in low for k in DECISION_HEADING_KEYWORDS):
        return 0
    if any(k in low for k in HIGH_SIGNAL_HEADING_KEYWORDS):
        return 1
    return 2


def _extract_headings(body: str) -> list[str]:
    headings: list[str] = []
    for line in body.splitlines():
        m = HEADING_RE.match(line)
        if m:
            headings.append(f"{m.group(1)} {m.group(2).strip()}")
            if len(headings) >= MAX_REGULAR_HEADINGS:
                break
    return headings


def _build_daily_note_events(
    *,
    path: Path,
    rel_path: Path,
    vault_name: str,
    frontmatter: dict[str, Any],
    body: str,
    occurred_dt: datetime,
    time_basis: str,
    excerpt_max_chars: int,
) -> list[TraceEvent]:
    sections = _split_h2_sections(body)
    if not sections:
        return []

    day = occurred_dt.strftime("%Y-%m-%d")
    project_default = str(frontmatter.get("project") or "").strip() or infer_project_name(str(path)) or vault_name
    note_title = str(frontmatter.get("title") or path.stem).strip()

    # Keep non-skipped, non-trivial sections ordered by signal priority.
    candidates: list[tuple[int, int, str, str]] = []
    for order_idx, (heading, raw_content) in enumerate(sections):
        low = heading.lower()
        if any(skip in low for skip in DAILY_SKIP_HEADINGS):
            continue
        cleaned = _clean_section_text(raw_content)
        meaningful = re.sub(r"[\s\-*#>`|]+", "", cleaned)
        if len(meaningful) < 12:
            continue
        candidates.append((_section_priority(heading), order_idx, heading, cleaned))

    candidates.sort(key=lambda item: (item[0], item[1]))
    selected = candidates[:MAX_DAILY_SECTIONS]
    selected.sort(key=lambda item: item[1])

    events: list[TraceEvent] = []
    for _prio, _order_idx, heading, cleaned in selected:
        low = heading.lower()
        kind = "meeting_decision" if any(k in low for k in DECISION_HEADING_KEYWORDS) else "note_modified"
        is_blocker = any(k in low for k in BLOCKER_KEYWORDS)
        safe_heading = redact(heading)
        safe_body = redact(cleaned)
        excerpt_raw = f"## {safe_heading}\n{safe_body}"
        excerpt, truncated = _truncate(excerpt_raw, excerpt_max_chars)
        project = (
            str(frontmatter.get("project") or "").strip()
            or project_default
        )

        events.append(
            TraceEvent(
                event_id=make_event_id("obsidian", f"{rel_path}#{heading}:{day}", kind, excerpt),
                source="obsidian",
                kind=kind,
                occurred_at=iso(occurred_dt),
                day=day,
                thread_id=f"obsidian:daily:{day}",
                project=project,
                cwd=str(path.parent),
                title=redact(f"{note_title} · {safe_heading}")[:200],
                role="observation",
                excerpt=excerpt,
                source_ref=f"{path}#{safe_heading}",
                time_basis=time_basis,
                is_error=False,
                truncated=truncated,
                metadata={
                    "vault": vault_name,
                    "rel_path": str(rel_path),
                    "section": safe_heading,
                    "is_daily_note": True,
                    "is_blocker": is_blocker,
                },
            )
        )

    return events


def _build_regular_note_event(
    *,
    path: Path,
    rel_path: Path,
    vault_name: str,
    frontmatter: dict[str, Any],
    body: str,
    occurred_dt: datetime,
    time_basis: str,
    excerpt_max_chars: int,
    is_daily: bool,
) -> TraceEvent:
    day = occurred_dt.strftime("%Y-%m-%d")
    title_raw = str(frontmatter.get("title") or path.stem).strip()
    safe_title = redact(title_raw)
    headings = [redact(h) for h in _extract_headings(body)]
    cleaned_body = _clean_section_text(body)
    safe_body = redact(cleaned_body)

    parts: list[str] = []
    if headings:
        parts.append("Headings: " + " | ".join(headings))
    if safe_body:
        parts.append(safe_body)
    excerpt_raw = "\n\n".join(parts) if parts else safe_title
    excerpt, truncated = _truncate(excerpt_raw, excerpt_max_chars)
    project = str(frontmatter.get("project") or "").strip() or infer_project_name(str(path)) or vault_name

    return TraceEvent(
        event_id=make_event_id("obsidian", f"{rel_path}:{day}", "note_modified", excerpt),
        source="obsidian",
        kind="note_modified",
        occurred_at=iso(occurred_dt),
        day=day,
        thread_id=f"obsidian:{rel_path.parent.name or vault_name}",
        project=project,
        cwd=str(path.parent),
        title=safe_title[:200],
        role="observation",
        excerpt=excerpt,
        source_ref=str(path),
        time_basis=time_basis,
        is_error=False,
        truncated=truncated,
        metadata={
            "vault": vault_name,
            "rel_path": str(rel_path),
            "headings": headings,
            "is_daily_note": is_daily,
        },
    )


class ObsidianCollector(BaseCollector):
    """Collects modified notes and structured daily-note sections from Obsidian vaults."""

    source = "obsidian"
    source_name = "obsidian"
    limits = (
        "Markdown <= 256KB; skips .git/.obsidian/.work-records/归档/脚本/运行记录/证据; "
        "daily notes split by ## headings"
    )

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        t0 = time.monotonic()
        deadline = t0 + max(5, ctx.config.collector_max_seconds)
        tz = _resolve_tz(ctx.config.timezone)
        start = ctx.start.astimezone(tz) if ctx.start.tzinfo else ctx.start.replace(tzinfo=tz)
        until = ctx.until.astimezone(tz) if ctx.until.tzinfo else ctx.until.replace(tzinfo=tz)
        start_date = start.date()
        until_date = until.date()

        events: list[TraceEvent] = []
        errors: list[str] = []
        vaults_scanned = 0
        files_seen = 0

        for raw_vault in ctx.config.obsidian_vaults:
            if time.monotonic() >= deadline:
                errors.append("deadline reached while scanning Obsidian vaults")
                break
            vault = Path(raw_vault).expanduser()
            if not vault.exists() or not vault.is_dir() or vault.is_symlink() or sensitive_path(vault):
                continue
            vault_resolved = vault.resolve()
            if sensitive_path(vault_resolved):
                continue
            vaults_scanned += 1
            vault_name = vault_resolved.name

            for current_str, dirnames, filenames in os.walk(vault_resolved, followlinks=False):
                if time.monotonic() >= deadline:
                    errors.append(f"{vault_name}: deadline reached after {files_seen} files")
                    break
                current = Path(current_str)
                rel_dir_parts = current.relative_to(vault_resolved).parts if current != vault_resolved else ()
                if _has_evidence_subpath(rel_dir_parts):
                    dirnames[:] = []
                    continue

                filtered: list[str] = []
                for name in sorted(dirnames):
                    if name in OBSIDIAN_SKIP_DIRS:
                        continue
                    child_parts = rel_dir_parts + (name,)
                    if _has_evidence_subpath(child_parts):
                        continue
                    child = current / name
                    if child.is_symlink() or sensitive_path(child):
                        continue
                    filtered.append(name)
                dirnames[:] = filtered

                for filename in sorted(filenames):
                    if not filename.endswith(".md"):
                        continue
                    path = current / filename
                    if path.is_symlink() or sensitive_path(path):
                        continue
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    if st.st_size == 0 or st.st_size > MAX_MARKDOWN_BYTES:
                        continue

                    mtime_dt = datetime.fromtimestamp(st.st_mtime, tz=tz)
                    filename_date = _parse_filename_date(filename)
                    mtime_in_window = start <= mtime_dt < until
                    date_in_window = filename_date is not None and (start_date <= filename_date <= until_date)
                    if not (mtime_in_window or date_in_window):
                        continue

                    files_seen += 1
                    try:
                        raw_text = path.read_text(encoding="utf-8", errors="replace")
                    except OSError as exc:
                        errors.append(f"{filename}: {redact(str(exc))[:140]}")
                        continue

                    rel_path = path.relative_to(vault_resolved)
                    frontmatter, body = _split_frontmatter(raw_text)
                    is_daily = _is_daily_note(rel_path.parts, filename_date)
                    occurred_dt, time_basis = _pick_note_timestamp(
                        frontmatter=frontmatter,
                        filename_date=filename_date,
                        mtime_dt=mtime_dt,
                        until=until,
                        tz=tz,
                        is_daily=is_daily,
                    )
                    if in_exclusion_window(occurred_dt, ctx.config.privacy_exclusions):
                        continue

                    if is_daily:
                        daily_events = _build_daily_note_events(
                            path=path,
                            rel_path=rel_path,
                            vault_name=vault_name,
                            frontmatter=frontmatter,
                            body=body,
                            occurred_dt=occurred_dt,
                            time_basis=time_basis,
                            excerpt_max_chars=ctx.config.excerpt_max_chars,
                        )
                        if daily_events:
                            events.extend(daily_events)
                            continue

                    events.append(
                        _build_regular_note_event(
                            path=path,
                            rel_path=rel_path,
                            vault_name=vault_name,
                            frontmatter=frontmatter,
                            body=body,
                            occurred_dt=occurred_dt,
                            time_basis=time_basis,
                            excerpt_max_chars=ctx.config.excerpt_max_chars,
                            is_daily=is_daily,
                        )
                    )

        elapsed = round(time.monotonic() - t0, 3)
        if errors and not events and vaults_scanned == 0:
            state = "error"
        elif errors:
            state = "degraded"
        elif events:
            state = "ok"
        elif vaults_scanned > 0:
            state = "empty"
        else:
            state = "unavailable"

        status = CollectorStatus(
            source=self.source,
            state=state,
            events_found=len(events),
            errors=errors[:20],
            last_checked_at=iso(datetime.now(tz)),
            limits=f"{self.limits}; vaults={vaults_scanned}; files_read={files_seen}",
            elapsed_seconds=elapsed,
        )
        return CollectorResult(events=events, status=status)


def _extract_feishu_text(item: dict[str, Any]) -> str:
    for key in ("content", "text", "body", "summary", "excerpt", "message"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            nested = val.get("text") or val.get("content") or val.get("title")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return ""


def _check_lark_cli_status(enable_lark_cli: bool) -> tuple[str, bool, str | None]:
    if not enable_lark_cli:
        return "lark-cli=disabled", False, None
    if shutil.which("lark-cli") is None:
        return "lark-cli=missing", False, None

    cmd = ["lark-cli", "auth", "status"]
    if not is_lark_cmd_allowed(cmd):
        return "lark-cli=blocked_by_guardrail", False, "lark-cli auth status rejected by allowlist"

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "lark-cli=timeout", False, None
    except OSError:
        return "lark-cli=unavailable", False, None

    combined = redact((proc.stdout or proc.stderr or "").strip().replace("\n", " "))[:140]
    if proc.returncode == 0:
        return f"lark-cli=ready({combined or 'ok'})", True, None
    return f"lark-cli=unauthenticated({combined or f'exit {proc.returncode}'})", False, None


class FeishuCollector(BaseCollector):
    """Collects optional imported Feishu JSONL records and checks read-only lark-cli readiness."""

    source = "feishu"
    source_name = "feishu"
    limits = "Reads vault/导入来源/feishu/*.jsonl (<= 5MB); optional read-only lark-cli auth status"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        t0 = time.monotonic()
        deadline = t0 + max(5, ctx.config.collector_max_seconds)
        tz = _resolve_tz(ctx.config.timezone)
        start = ctx.start.astimezone(tz) if ctx.start.tzinfo else ctx.start.replace(tzinfo=tz)
        until = ctx.until.astimezone(tz) if ctx.until.tzinfo else ctx.until.replace(tzinfo=tz)

        events: list[TraceEvent] = []
        errors: list[str] = []
        files_scanned = 0

        feishu_import_dirs: list[Path] = []
        seen_import_dirs: set[Path] = set()
        for candidate_dir in (
            ctx.home / ".tacit" / "inbox" / "feishu",
            *(Path(raw_vault).expanduser() / "导入来源" / "feishu" for raw_vault in ctx.config.obsidian_vaults),
        ):
            try:
                resolved = candidate_dir.resolve()
            except OSError:
                resolved = candidate_dir
            if resolved in seen_import_dirs:
                continue
            seen_import_dirs.add(resolved)
            feishu_import_dirs.append(candidate_dir)

        for import_dir in feishu_import_dirs:
            if time.monotonic() >= deadline:
                errors.append("deadline reached while reading Feishu imports")
                break
            if not import_dir.exists() or not import_dir.is_dir() or import_dir.is_symlink():
                continue
            if sensitive_path(import_dir):
                continue

            for path in sorted(import_dir.glob("*.jsonl")):
                if time.monotonic() >= deadline:
                    break
                if path.is_symlink() or sensitive_path(path):
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                if st.st_size == 0 or st.st_size > MAX_FEISHU_JSONL_BYTES:
                    continue
                files_scanned += 1
                try:
                    with path.open("r", encoding="utf-8", errors="replace") as fh:
                        for line_no, raw_line in enumerate(fh, start=1):
                            if line_no > MAX_FEISHU_LINES_PER_FILE:
                                break
                            line = raw_line.strip()
                            if not line:
                                continue
                            try:
                                item = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(item, dict):
                                continue

                            raw_ts = (
                                item.get("occurred_at")
                                or item.get("updated_at")
                                or item.get("created_at")
                                or item.get("create_time")
                                or item.get("timestamp")
                                or item.get("time")
                                or item.get("date")
                            )
                            dt = _parse_any_ts(raw_ts, tz)
                            if dt is None or dt < start or dt > until:
                                continue
                            if in_exclusion_window(dt, ctx.config.privacy_exclusions):
                                continue

                            text = _extract_feishu_text(item)
                            raw_title = str(
                                item.get("title")
                                or item.get("subject")
                                or item.get("chat_name")
                                or item.get("doc_title")
                                or ""
                            ).strip()
                            if not text and not raw_title:
                                continue

                            safe_title = redact(raw_title or text[:80])
                            safe_text = redact(text or raw_title)
                            excerpt, truncated = _truncate(safe_text, ctx.config.excerpt_max_chars)
                            rec_type = str(item.get("type") or item.get("kind") or "").lower()
                            is_decision = any(
                                kw in rec_type or kw in safe_title.lower()
                                for kw in ("meeting", "decision", "minutes", "纪要", "决策", "会议")
                            )
                            kind = "meeting_decision" if is_decision else "note_modified"
                            raw_project = str(item.get("project") or "").strip()
                            inferred_project = infer_project_name(safe_title) if not raw_project else ""
                            project = raw_project or (
                                inferred_project if inferred_project and inferred_project != safe_title else ""
                            )
                            rec_id = str(item.get("id") or item.get("message_id") or line_no)
                            day = dt.strftime("%Y-%m-%d")

                            events.append(
                                TraceEvent(
                                    event_id=make_event_id("feishu", f"{path}:{rec_id}:{iso(dt)}", kind, excerpt),
                                    source="feishu",
                                    kind=kind,
                                    occurred_at=iso(dt),
                                    day=day,
                                    thread_id=f"feishu:{path.stem}",
                                    project=project,
                                    cwd=str(path.parent),
                                    title=safe_title[:200],
                                    role="observation",
                                    excerpt=excerpt,
                                    source_ref=f"{path}:{line_no}",
                                    time_basis="event_timestamp",
                                    is_error=False,
                                    truncated=truncated,
                                    metadata={
                                        "record_type": rec_type or "import",
                                        "file": path.name,
                                    },
                                )
                            )
                except OSError as exc:
                    errors.append(f"{path.name}: {redact(str(exc))[:140]}")

        lark_note, lark_ready, lark_err = _check_lark_cli_status(ctx.config.enable_lark_cli)
        if lark_err:
            errors.append(lark_err)

        elapsed = round(time.monotonic() - t0, 3)
        if events:
            state = "degraded" if errors else "ok"
        elif lark_ready:
            state = "ok"
        elif files_scanned == 0 and not ctx.config.enable_lark_cli:
            state = "disabled"
        else:
            state = "empty"

        status = CollectorStatus(
            source=self.source,
            state=state,
            events_found=len(events),
            errors=errors[:20],
            last_checked_at=iso(datetime.now(tz)),
            limits=f"{self.limits}; files={files_scanned}; {lark_note}",
            elapsed_seconds=elapsed,
        )
        return CollectorResult(events=events, status=status)
