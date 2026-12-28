"""Claude Code JSONL session collector."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from tacit.collectors.base import (
    BaseCollector,
    CollectorContext,
    CollectorResult,
    cap_session_events,
    extract_text_blocks,
    iter_safe_files,
    looks_like_failure,
    make_status,
    summarize_tool_args,
)
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import infer_project_name, synthetic_user_text

_ALLOWED_TYPES: frozenset[str] = frozenset({"user", "assistant"})
_SKIP_TYPES: frozenset[str] = frozenset(
    {
        "api-request-route",
        "api-request",
        "api-request-blob",
        "api-request-shape",
        "mode",
        "atis-latch",
        "file-history-snapshot",
    }
)
_SKIP_BLOCK_TYPES: frozenset[str] = frozenset({"thinking", "redacted_thinking", "reasoning"})
_MAX_EVENTS_PER_SESSION = 80


class ClaudeCodeCollector(BaseCollector):
    """Collects user intents, assistant finals, tool calls, failures, and recoveries from Claude Code."""

    source_name = "claude_code"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        projects_dir = ctx.home / ".claude" / "projects"
        if not projects_dir.exists() or projects_dir.is_symlink():
            return CollectorResult(
                status=make_status(
                    self.source_name,
                    "unavailable",
                    0,
                    started,
                    limits="~/.claude/projects missing",
                )
            )

        raw_paths = list(projects_dir.glob("*/*.jsonl"))
        files = iter_safe_files(raw_paths, start_ts=ctx.start.timestamp(), rescan=ctx.rescan)

        events: list[TraceEvent] = []
        errors: list[str] = []
        limits = ""

        for path in files:
            if not ctx.has_time():
                limits = "stopped early at collector deadline"
                break
            try:
                events.extend(self._parse_session(path, ctx))
            except Exception as exc:
                errors.append(f"{path.name}: {exc}")

        state = "ok" if not errors else ("partial" if events else "error")
        return CollectorResult(
            status=make_status(self.source_name, state, len(events), started, errors=errors, limits=limits),
            events=events,
        )

    def _parse_session(self, path: Path, ctx: CollectorContext) -> list[TraceEvent]:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        session_events: list[TraceEvent] = []
        tool_names: dict[str, str] = {}
        pending_failure: dict[str, Any] | None = None
        first_title = ""

        for idx, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue

            etype = str(entry.get("type") or "")
            if etype in _SKIP_TYPES or etype not in _ALLOWED_TYPES:
                continue

            ts = entry.get("timestamp")
            if not ts:
                continue
            msg = entry.get("message")
            if not isinstance(msg, dict):
                continue

            session_id = str(entry.get("sessionId") or entry.get("session_id") or path.stem)
            uuid = str(entry.get("uuid") or f"line-{idx}")
            cwd = str(entry.get("cwd") or "")
            project = infer_project_name(cwd=cwd, source_ref=str(path))
            source_ref = f"{path}#uuid={uuid}"
            content = msg.get("content")

            if isinstance(content, str):
                text = content.strip()
                if not text:
                    continue
                if etype == "user":
                    if synthetic_user_text(text):
                        continue
                    if not first_title:
                        first_title = " ".join(text.splitlines()[0].split())[:100]
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="user_intent",
                        occurred_at=ts,
                        identity=f"{session_id}:{uuid}:text",
                        text=text,
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=project,
                        cwd=cwd,
                        title=first_title or f"Claude {session_id[:8]}",
                        role="user",
                    )
                    if ev:
                        session_events.append(ev)
                else:
                    is_api_err = bool(entry.get("isApiErrorMessage"))
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="tool_failure" if is_api_err else "assistant_final",
                        occurred_at=ts,
                        identity=f"{session_id}:{uuid}:text",
                        text=text,
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=project,
                        cwd=cwd,
                        title=first_title or f"Claude {session_id[:8]}",
                        role="assistant",
                        is_error=is_api_err,
                    )
                    if ev:
                        session_events.append(ev)
                        if is_api_err:
                            pending_failure = {"event_id": ev.event_id, "label": "api_error"}
                        elif pending_failure is not None:
                            rec = ctx.build_event(
                                source=self.source_name,
                                kind="tool_recovery",
                                occurred_at=ts,
                                identity=f"{session_id}:{uuid}:recovery",
                                text=f"Recovered after {pending_failure['label']}: {text[:300]}",
                                source_ref=source_ref,
                                thread_id=session_id,
                                project=project,
                                cwd=cwd,
                                title=first_title or f"Claude recovery {session_id[:8]}",
                                role="assistant",
                                metadata={
                                    "recovered_from_event_id": pending_failure["event_id"],
                                    "recovery_via": "assistant_final",
                                },
                                max_chars=800,
                            )
                            if rec:
                                session_events.append(rec)
                            pending_failure = None
                continue

            if not isinstance(content, list):
                continue

            for bidx, block in enumerate(content):
                if not isinstance(block, dict):
                    continue
                btype = str(block.get("type") or "")
                # Privacy invariant: skip thinking/reasoning blocks completely.
                if btype in _SKIP_BLOCK_TYPES:
                    continue

                block_id = f"{session_id}:{uuid}:{bidx}"
                if btype == "text":
                    txt = str(block.get("text") or "").strip()
                    if not txt:
                        continue
                    if etype == "user" and synthetic_user_text(txt):
                        continue
                    if etype == "user" and not first_title:
                        first_title = " ".join(txt.splitlines()[0].split())[:100]
                    is_api_err = etype == "assistant" and bool(entry.get("isApiErrorMessage"))
                    kind = (
                        "user_intent"
                        if etype == "user"
                        else ("tool_failure" if is_api_err else "assistant_final")
                    )
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind=kind,
                        occurred_at=ts,
                        identity=block_id,
                        text=txt,
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=project,
                        cwd=cwd,
                        title=first_title or f"Claude {session_id[:8]}",
                        role=etype,
                        is_error=is_api_err,
                    )
                    if ev:
                        session_events.append(ev)
                        if is_api_err:
                            pending_failure = {"event_id": ev.event_id, "label": "api_error"}
                        elif etype == "assistant" and pending_failure is not None:
                            rec = ctx.build_event(
                                source=self.source_name,
                                kind="tool_recovery",
                                occurred_at=ts,
                                identity=f"{block_id}:recovery",
                                text=f"Recovered after {pending_failure['label']}: {txt[:300]}",
                                source_ref=source_ref,
                                thread_id=session_id,
                                project=project,
                                cwd=cwd,
                                title=first_title or f"Claude recovery {session_id[:8]}",
                                role="assistant",
                                metadata={
                                    "recovered_from_event_id": pending_failure["event_id"],
                                    "recovery_via": "assistant_final",
                                },
                                max_chars=800,
                            )
                            if rec:
                                session_events.append(rec)
                            pending_failure = None

                elif btype == "tool_use":
                    tname = str(block.get("name") or "tool")
                    tid = str(block.get("id") or "")
                    if tid:
                        tool_names[tid] = tname
                    summary = summarize_tool_args(tname, block.get("input"))
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="tool_call",
                        occurred_at=ts,
                        identity=block_id,
                        text=summary,
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=project,
                        cwd=cwd,
                        title=first_title or f"Claude tools {session_id[:8]}",
                        role="assistant",
                        metadata={"tool_name": tname, "tool_use_id": tid},
                        max_chars=500,
                    )
                    if ev:
                        session_events.append(ev)

                elif btype == "tool_result":
                    tid = str(block.get("tool_use_id") or "")
                    tname = tool_names.get(tid, "tool_result")
                    res_text = extract_text_blocks(block.get("content"))
                    is_fail = bool(block.get("is_error")) or looks_like_failure(
                        res_text, include_error_colon=True
                    )
                    if is_fail:
                        ev = ctx.build_event(
                            source=self.source_name,
                            kind="tool_failure",
                            occurred_at=ts,
                            identity=block_id,
                            text=f"[{tname}] {res_text}" if res_text else f"[{tname}] tool_result error",
                            source_ref=source_ref,
                            thread_id=session_id,
                            project=project,
                            cwd=cwd,
                            title=first_title or f"Claude failure {session_id[:8]}",
                            role="tool",
                            is_error=True,
                            metadata={"tool_name": tname, "tool_use_id": tid},
                            max_chars=min(ctx.config.excerpt_max_chars, 2000),
                        )
                        if ev:
                            session_events.append(ev)
                            pending_failure = {"event_id": ev.event_id, "label": tname}
                    elif pending_failure is not None:
                        snippet = " ".join(res_text.splitlines()[:3])[:280]
                        rec = ctx.build_event(
                            source=self.source_name,
                            kind="tool_recovery",
                            occurred_at=ts,
                            identity=f"{block_id}:recovery",
                            text=f"[{tname}] Recovered from {pending_failure['label']}: {snippet}".strip(),
                            source_ref=source_ref,
                            thread_id=session_id,
                            project=project,
                            cwd=cwd,
                            title=first_title or f"Claude recovery {session_id[:8]}",
                            role="tool",
                            metadata={
                                "tool_name": tname,
                                "tool_use_id": tid,
                                "recovered_from_event_id": pending_failure["event_id"],
                                "recovery_via": "tool_result_ok",
                            },
                            max_chars=800,
                        )
                        if rec:
                            session_events.append(rec)
                        pending_failure = None

        return cap_session_events(session_events, _MAX_EVENTS_PER_SESSION)
