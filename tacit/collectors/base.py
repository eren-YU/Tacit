"""Shared collector abstractions, event construction, and safe parsing utilities."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from tacit.core.config import PrivacyExclusionWindow, TacitConfig
from tacit.core.db import TacitDB
from tacit.core.schemas import CollectorStatus, TraceEvent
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

# Never extract hidden reasoning/thinking payloads from any harness.
_FORBIDDEN_BLOCK_TYPES: frozenset[str] = frozenset(
    {"thinking", "redacted_thinking", "reasoning", "encrypted_content"}
)
_TEXT_BLOCK_TYPES: frozenset[str] = frozenset({"text", "input_text", "output_text"})

EXIT_CODE_RE = re.compile(
    r"(?i)(?:command exited with code|exit(?:ed with)?\s+code[:=\s]+|returncode[:=\s]+)(\d+)"
)
FAILURE_SIGNAL_RE = re.compile(
    r"(?:Traceback \(most recent call last\)|\bException:|PermissionError|InvalidPart|\bFAILED\b|\bERROR\b)"
)
STRICT_ERROR_RE = re.compile(
    r"(?:Traceback \(most recent call last\)|\bException:|PermissionError|InvalidPart|\bFAILED\b|\bERROR\b|\bError:)"
)

KIND_PRIORITY: dict[str, int] = {
    "user_intent": 0,
    "tool_failure": 1,
    "tool_recovery": 2,
    "assistant_final": 3,
    "memory_summary": 3,
    "tool_call": 4,
}


@dataclass
class CollectorContext:
    """Shared runtime parameters and privacy guardrails passed to every collector."""

    start: datetime
    until: datetime
    home: Path
    config: TacitConfig
    db: TacitDB | None = None
    rescan: bool = False
    deadline_monotonic: float = 0.0
    exclusions: list[PrivacyExclusionWindow] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.home = Path(self.home).expanduser().resolve()
        self.start = parse_ts(self.start, fallback_tz=TZ)
        self.until = parse_ts(self.until, fallback_tz=TZ)

    def _effective_exclusions(self) -> list[PrivacyExclusionWindow]:
        if not self.config.privacy_exclusions:
            return self.exclusions
        if not self.exclusions:
            return list(self.config.privacy_exclusions)
        seen: set[str] = set()
        merged: list[PrivacyExclusionWindow] = []
        for item in (*self.exclusions, *self.config.privacy_exclusions):
            if item.id not in seen:
                seen.add(item.id)
                merged.append(item)
        return merged

    def in_window(self, ts: datetime | int | float | str) -> bool:
        """Return True iff `ts` parses cleanly and lies in [start, until)."""
        try:
            dt = parse_ts(ts, fallback_tz=TZ)
        except ValueError:
            return False
        return self.start <= dt < self.until

    def has_time(self) -> bool:
        """Return True if no deadline is set or the monotonic deadline has not expired."""
        if self.deadline_monotonic <= 0.0:
            return True
        return time.monotonic() < self.deadline_monotonic

    def build_event(
        self,
        *,
        source: str,
        kind: str,
        occurred_at: datetime | int | float | str,
        identity: str,
        text: str,
        source_ref: str,
        thread_id: str = "",
        project: str = "",
        cwd: str = "",
        title: str = "",
        role: str = "observation",
        time_basis: str = "event_timestamp",
        is_error: bool = False,
        metadata: dict[str, Any] | None = None,
        check_window: bool = True,
        max_chars: int | None = None,
    ) -> TraceEvent | None:
        """Validate window/exclusions, redact secrets, infer project, and construct TraceEvent."""
        try:
            dt = parse_ts(occurred_at, fallback_tz=TZ)
        except ValueError:
            return None

        if check_window and not (self.start <= dt < self.until):
            return None

        occurred_iso = iso(dt)
        if in_exclusion_window(occurred_iso, self._effective_exclusions()):
            return None

        clean_text = redact(text).strip()
        if not clean_text:
            return None

        limit = max_chars if max_chars is not None else self.config.excerpt_max_chars
        truncated = len(clean_text) > limit
        excerpt = (
            clean_text[: max(1, limit - 1)].rstrip() + "…"
            if truncated
            else clean_text
        )

        clean_title = redact(title).strip()
        if len(clean_title) > 180:
            clean_title = clean_title[:179].rstrip() + "…"

        clean_ref = redact(source_ref).strip()
        resolved_project = project.strip() or infer_project_name(
            cwd=cwd,
            source_ref=source_ref,
            text=clean_text[:600],
        )
        event_id = make_event_id(source, identity, kind, clean_text)

        return TraceEvent(
            event_id=event_id,
            source=source,
            kind=kind,
            occurred_at=occurred_iso,
            day=occurred_iso[:10],
            thread_id=thread_id,
            project=resolved_project,
            cwd=cwd,
            title=clean_title,
            role=role,
            excerpt=excerpt,
            source_ref=clean_ref,
            time_basis=time_basis,
            is_error=is_error,
            truncated=truncated,
            metadata=metadata or {},
        )


@dataclass
class CollectorResult:
    """Status summary and normalized events returned by a collector run."""

    status: CollectorStatus
    events: list[TraceEvent] = field(default_factory=list)


class BaseCollector(ABC):
    """Abstract base class implemented by every Tacit trace collector."""

    source_name: str = ""

    @abstractmethod
    def collect(self, ctx: CollectorContext) -> CollectorResult:
        """Collect normalized trace events within `ctx.start`..`ctx.until`."""


def make_status(
    source: str,
    state: str,
    events_found: int,
    started_monotonic: float,
    *,
    errors: list[str] | None = None,
    limits: str = "",
) -> CollectorStatus:
    """Build a CollectorStatus snapshot stamped in Asia/Shanghai TZ."""
    return CollectorStatus(
        source=source,
        state=state,
        events_found=events_found,
        errors=(errors or [])[:20],
        last_checked_at=iso(datetime.now(TZ)),
        limits=limits,
        elapsed_seconds=round(max(0.0, time.monotonic() - started_monotonic), 3),
    )


def extract_text_blocks(content: Any) -> str:
    """Extract only visible text blocks, strictly ignoring thinking/reasoning payloads."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                if block.strip():
                    parts.append(block.strip())
                continue
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "").lower()
            if btype in _FORBIDDEN_BLOCK_TYPES:
                continue
            if btype in _TEXT_BLOCK_TYPES or (not btype and isinstance(block.get("text"), str)):
                txt = block.get("text")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return "\n".join(parts).strip()
    if isinstance(content, dict):
        btype = str(content.get("type") or "").lower()
        if btype in _FORBIDDEN_BLOCK_TYPES:
            return ""
        txt = content.get("text")
        if isinstance(txt, str):
            return txt.strip()
    return ""


def parse_exit_code(value: Any, text: str = "") -> int | None:
    """Extract an integer exit code from an explicit field or tool output text."""
    if value is not None and not isinstance(value, bool):
        try:
            return int(value)
        except (TypeError, ValueError):
            pass
    if text:
        match = EXIT_CODE_RE.search(text[:800])
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                return None
    return None


def looks_like_failure(text: str, *, include_error_colon: bool = False) -> bool:
    """Detect high-signal tool failure markers in command or tool output."""
    if not text:
        return False
    code = parse_exit_code(None, text)
    if code is not None and code != 0:
        return True
    pattern = STRICT_ERROR_RE if include_error_colon else FAILURE_SIGNAL_RE
    return bool(pattern.search(text[:4000]))


def summarize_tool_args(name: str, args: Any, max_len: int = 220) -> str:
    """Create a compact, redacted summary of a tool call name and its key arguments."""
    parsed = args
    if isinstance(args, str):
        stripped = args.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = stripped
        else:
            parsed = stripped

    detail = ""
    if isinstance(parsed, dict):
        for key in ("toolSummary", "summary", "description"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                detail = val.strip()
                break
        if not detail:
            for key in ("Path", "file_path", "path", "TargetFile"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    detail = Path(val.strip()).name
                    break
        if not detail:
            for key in ("CommandLine", "command", "cmd"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    detail = " ".join(val.strip().split())[:120]
                    break
        if not detail:
            for key in ("query", "Query", "pattern", "Pattern", "url", "Url"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    detail = " ".join(val.strip().split())[:90]
                    break
        if not detail:
            safe_keys = [k for k in parsed.keys() if not any(s in str(k).lower() for s in ("secret", "token", "key", "password"))]
            if safe_keys:
                detail = "keys=" + ",".join(str(k) for k in safe_keys[:6])
    elif isinstance(parsed, str) and parsed.strip():
        detail = " ".join(parsed.strip().split())[:140]

    raw = f"{name}: {detail}" if detail else name
    clean = redact(raw)
    return clean[: max_len - 1].rstrip() + "…" if len(clean) > max_len else clean


def cap_session_events(events: list[TraceEvent], limit: int) -> list[TraceEvent]:
    """Keep up to `limit` highest-signal events per session in chronological order."""
    if len(events) <= limit:
        return events

    indexed = list(enumerate(events))
    ranked = sorted(
        indexed,
        key=lambda item: (KIND_PRIORITY.get(item[1].kind, 5), item[0]),
    )
    chosen_indices = {idx for idx, _ in ranked[:limit]}
    return [ev for idx, ev in indexed if idx in chosen_indices]


def read_jsonl_lines(path: Path, *, timeout: float = 10.0) -> list[str]:
    """Read lines from a plain `.jsonl` or zstd-compressed `.jsonl.zst(d)` file safely."""
    if path.is_symlink() or sensitive_path(path) or not path.is_file():
        return []
    suffix = path.suffix.lower()
    if suffix in (".zst", ".zstd"):
        zstd_bin = shutil.which("zstd")
        if not zstd_bin:
            return []
        proc = subprocess.run(
            [zstd_bin, "-dc", "--", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"zstd exited {proc.returncode} for {path.name}")
        return proc.stdout.splitlines()

    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def iter_safe_files(paths: Iterable[Path], *, start_ts: float, rescan: bool) -> list[Path]:
    """Filter out symlinks, sensitive files, and stale files; sort newest mtime first."""
    candidates: list[tuple[float, Path]] = []
    cutoff = start_ts - 86400.0
    for p in paths:
        try:
            if p.is_symlink() or sensitive_path(p) or not p.is_file():
                continue
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if not rescan and mtime < cutoff:
            continue
        candidates.append((mtime, p))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return [p for _, p in candidates]
