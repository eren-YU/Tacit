"""AGY (Antigravity) local transcript collector."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from tacit.collectors.base import (
    BaseCollector,
    CollectorContext,
    CollectorResult,
    cap_session_events,
    iter_safe_files,
    looks_like_failure,
    make_status,
    parse_exit_code,
    summarize_tool_args,
)
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import (
    infer_project_name,
    sensitive_path,
    strip_user_wrappers,
    synthetic_user_text,
)

_EXCLUDED_FIRST_PROMPT_PREFIX = "请整理今天的工作上下文，实际写入 Obsidian vault："
_EXCLUDED_FIRST_PROMPT_MARKERS = (
    "Tacit parallel engineering swarm",
    "34-expert Tacit Super Muscle Swarm",
    "ABSOLUTE TRUTH & ANTI-SLOP LAWS:",
)
_MAX_EVENTS_PER_SESSION = 80
_PATH_HINT_RE = re.compile(r"(/Users/[^\s\"'<>)\]\}]+)")
_KNOWLEDGE_REF_RE = re.compile(r"#(K[0-9a-f]{10})(?![0-9a-f])")
_SKILL_MD_PATH_RE = re.compile(r"skills/([a-z0-9][a-z0-9_-]{0,63})/SKILL\.md", re.IGNORECASE)


def _extract_knowledge_refs(text: str) -> list[str]:
    if not text or "#K" not in text:
        return []
    return sorted(set(_KNOWLEDGE_REF_RE.findall(text)))


def _extract_skill_md_slugs(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        haystack = raw
    else:
        try:
            haystack = json.dumps(raw, ensure_ascii=False, default=str)
        except Exception:
            haystack = str(raw)
    if "skill.md" not in haystack.lower():
        return []
    seen: set[str] = set()
    slugs: list[str] = []
    for match in _SKILL_MD_PATH_RE.finditer(haystack):
        slug = match.group(1).lower()
        if slug not in seen:
            seen.add(slug)
            slugs.append(slug)
    return slugs


def _hint_cwd_from_tool_calls(tool_calls: list[Any]) -> str:
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        args = tc.get("args")
        if not isinstance(args, dict):
            continue
        for key in ("Path", "TargetFile", "SearchPath", "DirectoryPath", "Cwd"):
            val = args.get(key)
            if isinstance(val, str) and val.startswith("/"):
                return val
    return ""


def _hint_cwd_from_text(text: str) -> str:
    for match in _PATH_HINT_RE.finditer(text[:2000]):
        candidate = match.group(1)
        if not any(seg in candidate for seg in ("/.gemini/", "/.codex/", "/.claude/")):
            return candidate
    return ""


def _summarize_agy_tool_calls(tool_calls: list[Any]) -> str:
    parts: list[str] = []
    for tc in tool_calls[:8]:
        if not isinstance(tc, dict):
            continue
        name = str(tc.get("name") or "tool")
        parts.append(summarize_tool_args(name, tc.get("args"), max_len=140))
    if len(tool_calls) > 8:
        parts.append(f"(+{len(tool_calls) - 8} more)")
    return " | ".join(parts)


class AGYCollector(BaseCollector):
    """Collects user intent, assistant finals, tool calls, failures, and recoveries from AGY."""

    source_name = "agy"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        brain_dir = ctx.home / ".gemini" / "antigravity" / "brain"
        if not brain_dir.exists() or brain_dir.is_symlink():
            return CollectorResult(
                status=make_status(self.source_name, "unavailable", 0, started, limits="brain dir missing")
            )

        raw_paths: list[Path] = []
        try:
            for session_dir in brain_dir.iterdir():
                if session_dir.is_symlink() or not session_dir.is_dir():
                    continue
                transcript = session_dir / ".system_generated" / "logs" / "transcript.jsonl"
                if transcript.is_symlink() or not transcript.is_file() or sensitive_path(transcript):
                    continue
                raw_paths.append(transcript)
        except OSError as exc:
            return CollectorResult(
                status=make_status(self.source_name, "error", 0, started, errors=[str(exc)])
            )

        files = iter_safe_files(raw_paths, start_ts=ctx.start.timestamp(), rescan=ctx.rescan)
        excluded_ids = set(ctx.config.excluded_agy_sessions)
        events: list[TraceEvent] = []
        errors: list[str] = []
        limits = ""

        for path in files:
            if not ctx.has_time():
                limits = "stopped early at collector deadline"
                break
            session_id = path.parents[2].name
            if session_id in excluded_ids:
                continue
            try:
                session_events = self._parse_transcript(path, session_id, ctx)
            except Exception as exc:
                errors.append(f"{session_id}: {exc}")
                continue
            events.extend(session_events)

        state = "ok" if not errors else ("partial" if events else "error")
        return CollectorResult(
            status=make_status(self.source_name, state, len(events), started, errors=errors, limits=limits),
            events=events,
        )

    def _parse_transcript(self, path: Path, session_id: str, ctx: CollectorContext) -> list[TraceEvent]:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        entries: list[dict[str, Any]] = []
        first_user_checked = False
        session_cwd = ""

        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue

            etype = str(entry.get("type") or "")
            if not first_user_checked and etype == "USER_INPUT":
                first_user_checked = True
                raw_content = str(entry.get("content") or "")
                unwrapped = strip_user_wrappers(raw_content)
                if raw_content.lstrip().startswith(_EXCLUDED_FIRST_PROMPT_PREFIX) or unwrapped.startswith(
                    _EXCLUDED_FIRST_PROMPT_PREFIX
                ):
                    return []
                if any(marker in raw_content for marker in _EXCLUDED_FIRST_PROMPT_MARKERS):
                    return []

            if not session_cwd:
                if etype == "PLANNER_RESPONSE" and isinstance(entry.get("tool_calls"), list):
                    session_cwd = _hint_cwd_from_tool_calls(entry["tool_calls"])
                elif etype == "USER_INPUT":
                    session_cwd = _hint_cwd_from_text(str(entry.get("content") or ""))

            entries.append(entry)

        session_project = infer_project_name(cwd=session_cwd, source_ref=str(path))
        session_events: list[TraceEvent] = []
        pending_failure: dict[str, Any] | None = None
        first_user_title = ""

        for idx, entry in enumerate(entries):
            etype = str(entry.get("type") or "")
            step_index = entry.get("step_index", idx)
            created_at = entry.get("created_at")
            if not created_at:
                continue
            source_ref = f"{path}#step={step_index}"
            identity = f"{session_id}:step:{step_index}"

            if etype == "USER_INPUT":
                raw_content = str(entry.get("content") or "")
                cleaned = strip_user_wrappers(raw_content)
                if synthetic_user_text(cleaned):
                    continue
                if not first_user_title:
                    first_user_title = " ".join(cleaned.splitlines()[0].split())[:100]
                if session_project == "general":
                    hint = _hint_cwd_from_text(cleaned)
                    if hint:
                        session_cwd = hint
                        session_project = infer_project_name(cwd=hint, source_ref=str(path), text=cleaned[:400])
                ev = ctx.build_event(
                    source=self.source_name,
                    kind="user_intent",
                    occurred_at=created_at,
                    identity=identity,
                    text=cleaned,
                    source_ref=source_ref,
                    thread_id=session_id,
                    project=session_project,
                    cwd=session_cwd,
                    title=first_user_title or f"AGY {session_id[:8]}",
                    role="user",
                    metadata={"step_index": step_index},
                )
                if ev:
                    session_events.append(ev)

            elif etype == "PLANNER_RESPONSE":
                # Privacy invariant: NEVER read `entry.get("thinking")`.
                err = entry.get("error")
                if err:
                    err_code = entry.get("error_code")
                    err_text = f"error_code={err_code}: {err}" if err_code is not None else str(err)
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="tool_failure",
                        occurred_at=created_at,
                        identity=identity,
                        text=err_text,
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=session_project,
                        cwd=session_cwd,
                        title=first_user_title or f"AGY error {session_id[:8]}",
                        role="assistant",
                        is_error=True,
                        metadata={"step_index": step_index, "error_code": err_code},
                    )
                    if ev:
                        session_events.append(ev)
                        pending_failure = {"event_id": ev.event_id, "step_index": step_index}
                    continue

                tool_calls = entry.get("tool_calls")
                if isinstance(tool_calls, list) and tool_calls:
                    summary = _summarize_agy_tool_calls(tool_calls)
                    if summary:
                        ev = ctx.build_event(
                            source=self.source_name,
                            kind="tool_call",
                            occurred_at=created_at,
                            identity=identity,
                            text=summary,
                            source_ref=source_ref,
                            thread_id=session_id,
                            project=session_project,
                            cwd=session_cwd,
                            title=first_user_title or f"AGY tools {session_id[:8]}",
                            role="assistant",
                            metadata={
                                "step_index": step_index,
                                "tool_names": [str(t.get("name") or "") for t in tool_calls[:10] if isinstance(t, dict)],
                            },
                            max_chars=500,
                        )
                        if ev:
                            session_events.append(ev)
                    emitted_skill_slugs: set[str] = set()
                    for tc in tool_calls:
                        if not isinstance(tc, dict):
                            continue
                        for slug in _extract_skill_md_slugs(tc.get("args")):
                            if slug in emitted_skill_slugs:
                                continue
                            emitted_skill_slugs.add(slug)
                            skill_ev = ctx.build_event(
                                source=self.source_name,
                                kind="skill_invoked",
                                occurred_at=created_at,
                                identity=f"{identity}:skill_md:{slug}",
                                text=f"Skill referenced: {slug}",
                                source_ref=source_ref,
                                thread_id=session_id,
                                project=session_project,
                                cwd=session_cwd,
                                title=first_user_title or f"AGY skill {session_id[:8]}",
                                role="assistant",
                                metadata={
                                    "step_index": step_index,
                                    "skill_slug": slug,
                                    "detection": "skill_md_path",
                                },
                                max_chars=240,
                            )
                            if skill_ev:
                                session_events.append(skill_ev)
                    continue

                content = entry.get("content")
                if isinstance(content, str) and content.strip():
                    refs = _extract_knowledge_refs(content)
                    final_meta: dict[str, Any] = {"step_index": step_index}
                    if refs:
                        final_meta["knowledge_refs"] = refs
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="assistant_final",
                        occurred_at=created_at,
                        identity=identity,
                        text=content,
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=session_project,
                        cwd=session_cwd,
                        title=first_user_title or f"AGY {session_id[:8]}",
                        role="assistant",
                        metadata=final_meta,
                    )
                    if ev:
                        session_events.append(ev)
                        if pending_failure is not None:
                            rec = ctx.build_event(
                                source=self.source_name,
                                kind="tool_recovery",
                                occurred_at=created_at,
                                identity=f"{identity}:recovery",
                                text=f"Recovered after failure at step {pending_failure['step_index']}: {content[:300]}",
                                source_ref=source_ref,
                                thread_id=session_id,
                                project=session_project,
                                cwd=session_cwd,
                                title=first_user_title or f"AGY recovery {session_id[:8]}",
                                role="assistant",
                                metadata={
                                    "step_index": step_index,
                                    "recovered_from_event_id": pending_failure["event_id"],
                                    "recovered_from_step": pending_failure["step_index"],
                                    "recovery_via": "assistant_final",
                                },
                                max_chars=800,
                            )
                            if rec:
                                session_events.append(rec)
                            pending_failure = None

            elif etype == "GENERIC":
                content = str(entry.get("content") or "")
                status = str(entry.get("status") or "").upper()
                exit_code = parse_exit_code(entry.get("exit_code"), content)
                is_fail = (
                    (exit_code is not None and exit_code != 0)
                    or status == "ERROR"
                    or looks_like_failure(content)
                )
                if is_fail:
                    excerpt_src = content if content.strip() else f"GENERIC tool failure (status={status}, exit_code={exit_code})"
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="tool_failure",
                        occurred_at=created_at,
                        identity=identity,
                        text=excerpt_src,
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=session_project,
                        cwd=session_cwd,
                        title=first_user_title or f"AGY failure {session_id[:8]}",
                        role="tool",
                        is_error=True,
                        metadata={
                            "step_index": step_index,
                            "exit_code": exit_code,
                            "status": status,
                        },
                        max_chars=min(ctx.config.excerpt_max_chars, 2000),
                    )
                    if ev:
                        session_events.append(ev)
                        pending_failure = {"event_id": ev.event_id, "step_index": step_index}
                elif pending_failure is not None and (exit_code == 0 or (status == "DONE" and content.strip())):
                    snippet = " ".join(content.strip().splitlines()[:4])[:320]
                    rec = ctx.build_event(
                        source=self.source_name,
                        kind="tool_recovery",
                        occurred_at=created_at,
                        identity=f"{identity}:recovery",
                        text=f"Recovered at step {step_index} (exit_code={exit_code}) from step {pending_failure['step_index']}: {snippet}",
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=session_project,
                        cwd=session_cwd,
                        title=first_user_title or f"AGY recovery {session_id[:8]}",
                        role="tool",
                        metadata={
                            "step_index": step_index,
                            "exit_code": exit_code,
                            "recovered_from_event_id": pending_failure["event_id"],
                            "recovered_from_step": pending_failure["step_index"],
                            "recovery_via": "tool_exit_zero",
                        },
                        max_chars=800,
                    )
                    if rec:
                        session_events.append(rec)
                    pending_failure = None

            elif etype == "ERROR_MESSAGE":
                err_parts: list[str] = []
                if entry.get("error_code") is not None:
                    err_parts.append(f"error_code={entry['error_code']}")
                if entry.get("error"):
                    err_parts.append(str(entry["error"]))
                if entry.get("content"):
                    err_parts.append(str(entry["content"]))
                err_text = " | ".join(err_parts) or "AGY ERROR_MESSAGE"
                ev = ctx.build_event(
                    source=self.source_name,
                    kind="tool_failure",
                    occurred_at=created_at,
                    identity=identity,
                    text=err_text,
                    source_ref=source_ref,
                    thread_id=session_id,
                    project=session_project,
                    cwd=session_cwd,
                    title=first_user_title or f"AGY error {session_id[:8]}",
                    role="system",
                    is_error=True,
                    metadata={
                        "step_index": step_index,
                        "error_code": entry.get("error_code"),
                    },
                    max_chars=min(ctx.config.excerpt_max_chars, 2000),
                )
                if ev:
                    session_events.append(ev)
                    pending_failure = {"event_id": ev.event_id, "step_index": step_index}

        return cap_session_events(session_events, _MAX_EVENTS_PER_SESSION)
