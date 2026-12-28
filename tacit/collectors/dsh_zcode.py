"""DeepSeek Harness (.dsh) and ZCode (.zcode) local session collectors."""

from __future__ import annotations

import json
import sqlite3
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
    make_status,
    read_jsonl_lines,
)
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import infer_project_name, readonly_sqlite, sensitive_path, synthetic_user_text

_MAX_EVENTS_PER_SESSION = 80
_DSH_ERROR_REASONS: frozenset[str] = frozenset(
    {"error", "failed", "failure", "exception", "timeout", "aborted_error", "crash"}
)


class DeepSeekHarnessCollector(BaseCollector):
    """Collects sessions, titles, user/assistant text, and turn/end errors from ~/.dsh/sessions."""

    source_name = "deepseek_harness"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        sessions_dir = ctx.home / ".dsh" / "sessions"
        if not sessions_dir.exists() or sessions_dir.is_symlink():
            return CollectorResult(
                status=make_status(
                    self.source_name,
                    "unavailable",
                    0,
                    started,
                    limits="~/.dsh/sessions missing",
                )
            )

        raw_paths: list[Path] = []
        try:
            for pattern in ("session*.jsonl", "session*.jsonl.zst", "session*.jsonl.zstd"):
                raw_paths.extend(sessions_dir.rglob(pattern))
        except OSError as exc:
            return CollectorResult(
                status=make_status(self.source_name, "error", 0, started, errors=[str(exc)])
            )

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
        lines = read_jsonl_lines(path, timeout=15.0)
        if not lines:
            return []

        session_id = path.parent.name or path.stem
        cwd = ""
        title = ""
        session_events: list[TraceEvent] = []
        pending_error_id = ""

        for idx, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue

            rtype = str(rec.get("type") or "")
            seq = rec.get("seq", idx)
            ts = rec.get("time") or rec.get("createdAt")
            data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
            source_ref = f"{path}#seq={seq}"

            if rtype == "session":
                if rec.get("id"):
                    session_id = str(rec["id"])
                if isinstance(rec.get("cwd"), str) and rec["cwd"]:
                    cwd = rec["cwd"]
                continue

            if rtype == "session/title":
                cand = data.get("title") or rec.get("title")
                if isinstance(cand, str) and cand.strip():
                    title = cand.strip()
                continue

            if not ts:
                continue

            project = infer_project_name(cwd=cwd, source_ref=str(path))
            identity = f"{session_id}:seq:{seq}"

            if rtype == "user/message":
                content = data.get("content")
                if content is None and isinstance(data.get("message"), dict):
                    content = data["message"].get("content")
                text = extract_text_blocks(content)
                if not text or synthetic_user_text(text):
                    continue
                if not title:
                    title = " ".join(text.splitlines()[0].split())[:100]
                ev = ctx.build_event(
                    source=self.source_name,
                    kind="user_intent",
                    occurred_at=ts,
                    identity=identity,
                    text=text,
                    source_ref=source_ref,
                    thread_id=session_id,
                    project=project,
                    cwd=cwd,
                    title=title or f"DSH {session_id[:8]}",
                    role="user",
                    metadata={"seq": seq},
                )
                if ev:
                    session_events.append(ev)

            elif rtype == "assistant/message":
                # Privacy invariant: extract text blocks only, never reasoning.
                msg_obj = data.get("message") if isinstance(data.get("message"), dict) else data
                text = extract_text_blocks(msg_obj.get("content"))
                if not text:
                    continue
                ev = ctx.build_event(
                    source=self.source_name,
                    kind="assistant_final",
                    occurred_at=ts,
                    identity=identity,
                    text=text,
                    source_ref=source_ref,
                    thread_id=session_id,
                    project=project,
                    cwd=cwd,
                    title=title or f"DSH {session_id[:8]}",
                    role="assistant",
                    metadata={"seq": seq},
                )
                if ev:
                    session_events.append(ev)
                    if pending_error_id:
                        rec_ev = ctx.build_event(
                            source=self.source_name,
                            kind="tool_recovery",
                            occurred_at=ts,
                            identity=f"{identity}:recovery",
                            text=f"Recovered after turn/end error: {text[:300]}",
                            source_ref=source_ref,
                            thread_id=session_id,
                            project=project,
                            cwd=cwd,
                            title=title or f"DSH recovery {session_id[:8]}",
                            role="assistant",
                            metadata={"recovered_from_event_id": pending_error_id},
                            max_chars=800,
                        )
                        if rec_ev:
                            session_events.append(rec_ev)
                        pending_error_id = ""

            elif rtype == "turn/end":
                reason = data.get("reason")
                reason_kind = ""
                reason_detail = ""
                if isinstance(reason, dict):
                    reason_kind = str(reason.get("kind") or reason.get("type") or "").lower()
                    reason_detail = str(reason.get("message") or reason.get("error") or "")
                elif isinstance(reason, str):
                    reason_kind = reason.lower()
                err_obj = data.get("error")
                is_err = (
                    bool(err_obj)
                    or reason_kind in _DSH_ERROR_REASONS
                    or ("error" in reason_kind)
                    or ("fail" in reason_kind)
                )
                if is_err:
                    parts = [f"turn/end reason={reason_kind or 'error'}"]
                    if reason_detail:
                        parts.append(reason_detail)
                    if err_obj:
                        parts.append(str(err_obj))
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="tool_failure",
                        occurred_at=ts,
                        identity=identity,
                        text=" | ".join(parts),
                        source_ref=source_ref,
                        thread_id=session_id,
                        project=project,
                        cwd=cwd,
                        title=title or f"DSH error {session_id[:8]}",
                        role="system",
                        is_error=True,
                        metadata={"seq": seq, "reason_kind": reason_kind},
                        max_chars=min(ctx.config.excerpt_max_chars, 2000),
                    )
                    if ev:
                        session_events.append(ev)
                        pending_error_id = ev.event_id

        return cap_session_events(session_events, _MAX_EVENTS_PER_SESSION)


class ZCodeCollector(BaseCollector):
    """Collects non-synthetic user/assistant text parts from ~/.zcode/cli/db/db.sqlite."""

    source_name = "zcode"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        db_path = ctx.home / ".zcode" / "cli" / "db" / "db.sqlite"
        if not db_path.exists() or db_path.is_symlink() or sensitive_path(db_path):
            return CollectorResult(
                status=make_status(
                    self.source_name,
                    "unavailable",
                    0,
                    started,
                    limits="~/.zcode/cli/db/db.sqlite missing",
                )
            )

        start_ms = int(ctx.start.timestamp() * 1000)
        until_ms = int(ctx.until.timestamp() * 1000)
        events: list[TraceEvent] = []
        errors: list[str] = []

        try:
            with readonly_sqlite(db_path) as conn:
                tables = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if not {"session", "message", "part"}.issubset(tables):
                    return CollectorResult(
                        status=make_status(
                            self.source_name,
                            "unavailable",
                            0,
                            started,
                            limits="required tables (session/message/part) absent",
                        )
                    )

                sess_cols = {r[1] for r in conn.execute("PRAGMA table_info(session)").fetchall()}
                sess_where = "WHERE time_updated >= ? AND time_created < ?"
                if "time_deleted" in sess_cols:
                    sess_where += " AND time_deleted IS NULL"
                sess_rows = conn.execute(
                    f"""
                    SELECT id, directory, path, title, time_created, time_updated
                    FROM session
                    {sess_where}
                    """,
                    (start_ms, until_ms),
                ).fetchall()
                sessions: dict[str, dict[str, str]] = {
                    str(r["id"]): {
                        "cwd": str(r["directory"] or r["path"] or ""),
                        "title": str(r["title"] or ""),
                    }
                    for r in sess_rows
                }

                msg_rows = conn.execute(
                    """
                    SELECT id, session_id, time_created, data, sequence
                    FROM message
                    WHERE time_created >= ? AND time_created < ?
                    ORDER BY session_id ASC, sequence ASC, time_created ASC
                    """,
                    (start_ms, until_ms),
                ).fetchall()

                part_rows = conn.execute(
                    """
                    SELECT id, message_id, session_id, time_created, data, sequence
                    FROM part
                    WHERE time_created >= ? AND time_created < ?
                    ORDER BY message_id ASC, sequence ASC, time_created ASC
                    """,
                    (start_ms, until_ms),
                ).fetchall()
        except (OSError, sqlite3.Error, PermissionError) as exc:
            return CollectorResult(
                status=make_status(self.source_name, "error", 0, started, errors=[str(exc)])
            )

        parts_by_msg: dict[str, list[str]] = {}
        for prow in part_rows:
            raw_data = prow["data"]
            if not raw_data:
                continue
            try:
                pdata = json.loads(raw_data)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(pdata, dict):
                continue
            # Privacy invariant: keep only visible text parts; skip reasoning and tool internals.
            if pdata.get("type") != "text":
                continue
            txt = pdata.get("text")
            if isinstance(txt, str) and txt.strip():
                parts_by_msg.setdefault(str(prow["message_id"]), []).append(txt.strip())

        per_session: dict[str, list[TraceEvent]] = {}
        for mrow in msg_rows:
            if not ctx.has_time():
                break
            mid = str(mrow["id"])
            sid = str(mrow["session_id"])
            if sid not in sessions:
                continue
            text_chunks = parts_by_msg.get(mid)
            if not text_chunks:
                continue

            try:
                mdata = json.loads(mrow["data"]) if mrow["data"] else {}
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(mdata, dict):
                continue

            role = str(mdata.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            if mdata.get("synthetic"):
                continue
            visibility = str(mdata.get("visibility") or "").lower()
            if visibility in ("hidden", "internal"):
                continue

            combined = "\n".join(text_chunks).strip()
            if not combined:
                continue
            if role == "user" and synthetic_user_text(combined):
                continue

            sinfo = sessions[sid]
            cwd = sinfo["cwd"]
            title = sinfo["title"] or f"ZCode {sid[:8]}"
            ev = ctx.build_event(
                source=self.source_name,
                kind="user_intent" if role == "user" else "assistant_final",
                occurred_at=mrow["time_created"],
                identity=f"{sid}:msg:{mid}",
                text=combined,
                source_ref=f"{db_path}#message:{mid}",
                thread_id=sid,
                project=infer_project_name(cwd=cwd, source_ref=str(db_path)),
                cwd=cwd,
                title=title,
                role=role,
                metadata={"sequence": mrow["sequence"]},
            )
            if ev:
                per_session.setdefault(sid, []).append(ev)

        for sess_events in per_session.values():
            events.extend(cap_session_events(sess_events, _MAX_EVENTS_PER_SESSION))

        state = "ok" if not errors else ("partial" if events else "error")
        return CollectorResult(
            status=make_status(self.source_name, state, len(events), started, errors=errors),
            events=events,
        )
