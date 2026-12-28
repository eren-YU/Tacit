"""Opt-in lightweight macOS foreground app and browser tab title focus probe."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from datetime import datetime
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
    redact,
)

FRONTMOST_APP_SCRIPT = (
    'tell application "System Events" to get name of first application process '
    "whose frontmost is true"
)

BROWSER_TAB_SCRIPTS: dict[str, str] = {
    "google chrome": (
        'tell application "Google Chrome" to if (count of windows) > 0 then '
        "return title of active tab of front window"
    ),
    "arc": (
        'tell application "Arc" to if (count of windows) > 0 then '
        "return title of active tab of front window"
    ),
    "brave browser": (
        'tell application "Brave Browser" to if (count of windows) > 0 then '
        "return title of active tab of front window"
    ),
    "microsoft edge": (
        'tell application "Microsoft Edge" to if (count of windows) > 0 then '
        "return title of active tab of front window"
    ),
    "chromium": (
        'tell application "Chromium" to if (count of windows) > 0 then '
        "return title of active tab of front window"
    ),
    "safari": (
        'tell application "Safari" to if (count of windows) > 0 then '
        "return name of current tab of front window"
    ),
}


def _resolve_tz(tz_name: str) -> Any:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return TZ


def _run_osascript(script: str, timeout_seconds: float) -> str | None:
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    output = (proc.stdout or "").strip()
    return output or None


def _truncate(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[: max(0, max_chars - 16)].rstrip() + "\n...[truncated]", True


def _capture_with_reason(config: TacitConfig, now: datetime | None = None) -> tuple[TraceEvent | None, str]:
    if config.collection_paused:
        return None, "paused"
    if not config.focus_probe.enabled:
        return None, "disabled"
    if sys.platform != "darwin":
        return None, "non_macos"
    if shutil.which("osascript") is None:
        return None, "osascript_missing"

    tz = _resolve_tz(config.timezone)
    captured_at = now.astimezone(tz) if (now and now.tzinfo) else (now.replace(tzinfo=tz) if now else datetime.now(tz))
    if in_exclusion_window(captured_at, config.privacy_exclusions):
        return None, "exclusion_window"

    app_name = _run_osascript(FRONTMOST_APP_SCRIPT, timeout_seconds=4.0)
    if not app_name:
        return None, "permission_or_unavailable"

    excluded = {a.strip().lower() for a in config.focus_probe.excluded_apps if a.strip()}
    if app_name.strip().lower() in excluded:
        return None, "excluded_app"

    tab_title = ""
    if config.focus_probe.capture_browser_tab_title:
        tab_script = BROWSER_TAB_SCRIPTS.get(app_name.strip().lower())
        if tab_script:
            raw_title = _run_osascript(tab_script, timeout_seconds=3.0)
            if raw_title:
                tab_title = redact(raw_title).strip()[:240]

    safe_app = redact(app_name).strip()
    headline = f"{safe_app} — {tab_title}" if tab_title else safe_app
    excerpt_lines = [f"Foreground app: {safe_app}"]
    if tab_title:
        excerpt_lines.append(f"Active tab: {tab_title}")
    excerpt, truncated = _truncate("\n".join(excerpt_lines), config.excerpt_max_chars)

    project = ""
    if tab_title:
        inferred = infer_project_name(tab_title)
        if inferred and inferred != tab_title:
            project = inferred
    minute_bucket = captured_at.strftime("%Y-%m-%dT%H:%M")
    event = TraceEvent(
        event_id=make_event_id("focus", minute_bucket, safe_app, tab_title[:80]),
        source="focus",
        kind="focus_snapshot",
        occurred_at=iso(captured_at),
        day=captured_at.strftime("%Y-%m-%d"),
        thread_id=f"focus:{safe_app.lower().replace(' ', '-')}",
        project=project,
        cwd="",
        title=headline[:200],
        role="observation",
        excerpt=excerpt,
        source_ref=f"osascript:{safe_app}",
        time_basis="snapshot_timestamp",
        is_error=False,
        truncated=truncated,
        metadata={
            "app": safe_app,
            "has_tab_title": bool(tab_title),
        },
    )
    return event, "ok"


def capture_single_focus_snapshot(config: TacitConfig) -> TraceEvent | None:
    """Capture a single opt-in macOS focus snapshot for Tier-1 scheduler usage.

    Returns None when disabled, paused, non-macOS, excluded, or missing permission.
    """
    event, _reason = _capture_with_reason(config)
    return event


class FocusProbeCollector(BaseCollector):
    """Collects an opt-in macOS foreground app and active browser tab title snapshot."""

    source = "focus"
    source_name = "focus"
    limits = (
        "Opt-in macOS osascript foreground app + active tab title only; "
        "zero screenshots, audio, or TCC DB access"
    )

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        t0 = time.monotonic()
        tz = _resolve_tz(ctx.config.timezone)
        now = datetime.now(tz)

        if ctx.config.collection_paused:
            return CollectorResult(
                events=[],
                status=CollectorStatus(
                    source=self.source,
                    state="paused",
                    events_found=0,
                    errors=[],
                    last_checked_at=iso(now),
                    limits=self.limits,
                    elapsed_seconds=round(time.monotonic() - t0, 3),
                ),
            )

        if not ctx.config.focus_probe.enabled:
            return CollectorResult(
                events=[],
                status=CollectorStatus(
                    source=self.source,
                    state="disabled",
                    events_found=0,
                    errors=[],
                    last_checked_at=iso(now),
                    limits=self.limits,
                    elapsed_seconds=round(time.monotonic() - t0, 3),
                ),
            )

        if sys.platform != "darwin":
            return CollectorResult(
                events=[],
                status=CollectorStatus(
                    source=self.source,
                    state="unavailable",
                    events_found=0,
                    errors=[],
                    last_checked_at=iso(now),
                    limits=f"{self.limits}; platform={sys.platform}",
                    elapsed_seconds=round(time.monotonic() - t0, 3),
                ),
            )

        start = ctx.start.astimezone(tz) if ctx.start.tzinfo else ctx.start.replace(tzinfo=tz)
        until = ctx.until.astimezone(tz) if ctx.until.tzinfo else ctx.until.replace(tzinfo=tz)
        # Skip live probes for historical replay windows far in the past.
        drift = (now - until).total_seconds()
        if now < start or drift > max(5, ctx.config.collector_max_seconds):
            event, reason = None, "outside_window"
        else:
            capture_ts = until if drift > 0 else now
            event, reason = _capture_with_reason(ctx.config, now=capture_ts)
        events: list[TraceEvent] = [event] if event is not None else []

        state = "ok" if events else "empty"
        status = CollectorStatus(
            source=self.source,
            state=state,
            events_found=len(events),
            errors=[],
            last_checked_at=iso(now),
            limits=f"{self.limits}; probe={reason}",
            elapsed_seconds=round(time.monotonic() - t0, 3),
        )
        return CollectorResult(events=events, status=status)
