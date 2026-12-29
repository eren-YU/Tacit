"""Codex session rollout collector and Codex stage-1 memory collector."""

from __future__ import annotations

import json
import re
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
    looks_like_failure,
    make_status,
    parse_exit_code,
    read_jsonl_lines,
    summarize_tool_args,
)
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import (
    infer_project_name,
    readonly_sqlite,
    sensitive_path,
    synthetic_user_text,
)

_MAX_EVENTS_PER_THREAD = 100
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


def _is_subagent_source(source: Any, thread_source: Any = None) -> bool:
    if isinstance(thread_source, str) and thread_source.lower() == "subagent":
        return True
    if isinstance(source, dict) and "subagent" in source:
        return True
    if isinstance(source, str) and "subagent" in source.lower():
        return True
    return False


def _stringify_tool_output(output: Any) -> str:
    if output is None:
        return ""
    if isinstance(output, str):
        return output
    if isinstance(output, dict):
        extracted = extract_text_blocks(output)
        if extracted:
            return extracted
        try:
            return json.dumps(output, ensure_ascii=False)[:3000]
        except TypeError:
            return str(output)[:3000]
    if isinstance(output, list):
        extracted = extract_text_blocks(output)
        if extracted:
            return extracted
        parts: list[str] = []
        for item in output[:10]:
            if isinstance(item, dict):
                txt = item.get("text") or item.get("output") or item.get("content")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return "\n".join(parts)
    return str(output)[:3000]


class CodexCollector(BaseCollector):
    """Collects user intent, assistant finals, tool calls, failures, and recoveries from Codex."""

    source_name = "codex"

    def __init__(self, max_files: int = 120) -> None:
        self.max_files = max(1, max_files)

    def _load_thread_index(
        self,
        ctx: CollectorContext,
        codex_dir: Path,
    ) -> tuple[dict[str, dict[str, Any]], set[str], list[Path], str]:
        db_path = codex_dir / "state_5.sqlite"
        if not db_path.exists() or db_path.is_symlink() or sensitive_path(db_path):
            return {}, set(), [], "state_5.sqlite missing; walked directories"

        meta_by_id: dict[str, dict[str, Any]] = {}
        skip_ids: set[str] = set()
        rollout_paths: list[Path] = []
        start_cutoff_s = int(ctx.start.timestamp()) - 86400
        until_s = int(ctx.until.timestamp()) + 86400

        try:
            with readonly_sqlite(db_path) as conn:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(threads)").fetchall()}
                if "id" not in cols:
                    return {}, set(), [], "state_5.sqlite threads schema unexpected"
                wanted = [
                    c
                    for c in (
                        "id",
                        "rollout_path",
                        "created_at",
                        "updated_at",
                        "source",
                        "thread_source",
                        "cwd",
                        "title",
                    )
                    if c in cols
                ]
                sql = f"SELECT {', '.join(wanted)} FROM threads"
                params: list[Any] = []
                if not ctx.rescan and "updated_at" in cols:
                    sql += " WHERE updated_at >= ? AND updated_at <= ?"
                    params = [start_cutoff_s, until_s]
                elif "updated_at" in cols:
                    sql += " ORDER BY updated_at DESC"
                rows = conn.execute(sql, params).fetchall()
        except (OSError, sqlite3.Error, PermissionError) as exc:
            return {}, set(), [], f"state_5.sqlite unavailable ({exc}); walked directories"

        for row in rows:
            tid = str(row["id"] or "")
            if not tid:
                continue
            src = row["source"] if "source" in row.keys() else None
            tsrc = row["thread_source"] if "thread_source" in row.keys() else None
            if tid in ctx.config.excluded_codex_threads or _is_subagent_source(src, tsrc):
                skip_ids.add(tid)
                continue
            meta_by_id[tid] = {
                "cwd": str(row["cwd"] or "") if "cwd" in row.keys() else "",
                "title": str(row["title"] or "") if "title" in row.keys() else "",
                "source": src,
                "thread_source": tsrc,
            }
            rp_raw = row["rollout_path"] if "rollout_path" in row.keys() else ""
            if rp_raw:
                rp = Path(str(rp_raw)).expanduser()
                if rp.exists() and not rp.is_symlink() and not sensitive_path(rp):
                    rollout_paths.append(rp)

        return meta_by_id, skip_ids, rollout_paths, ""

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        codex_dir = ctx.home / ".codex"
        if not codex_dir.exists() or codex_dir.is_symlink():
            return CollectorResult(
                status=make_status(self.source_name, "unavailable", 0, started, limits="~/.codex missing")
            )

        meta_by_id, skip_ids, db_paths, index_note = self._load_thread_index(ctx, codex_dir)
        skip_ids.update(ctx.config.excluded_codex_threads)

        discovered: dict[Path, Path] = {p.resolve(): p for p in db_paths if p.is_file()}
        for sub in ("sessions", "archived_sessions"):
            root = codex_dir / sub
            if not root.exists() or root.is_symlink():
                continue
            try:
                for pattern in ("*.jsonl", "*.jsonl.zst"):
                    for fp in root.rglob(pattern):
                        if fp.is_symlink() or sensitive_path(fp):
                            continue
                        discovered.setdefault(fp.resolve(), fp)
            except OSError:
                continue

        files = iter_safe_files(discovered.values(), start_ts=ctx.start.timestamp(), rescan=ctx.rescan)
        limit_notes: list[str] = [index_note] if index_note else []
        if len(files) > self.max_files:
            files = files[: self.max_files]
            limit_notes.append(f"capped to newest {self.max_files} files")

        events: list[TraceEvent] = []
        errors: list[str] = []

        for fp in files:
            if not ctx.has_time():
                limit_notes.append("stopped early at collector deadline")
                break
            try:
                events.extend(self._parse_rollout(fp, meta_by_id, skip_ids, ctx))
            except Exception as exc:
                errors.append(f"{fp.name}: {exc}")

        state = "ok" if not errors else ("partial" if events else "error")
        return CollectorResult(
            status=make_status(
                self.source_name,
                state,
                len(events),
                started,
                errors=errors,
                limits="; ".join(limit_notes),
            ),
            events=events,
        )

    def _parse_rollout(
        self,
        path: Path,
        meta_by_id: dict[str, dict[str, Any]],
        skip_ids: set[str],
        ctx: CollectorContext,
    ) -> list[TraceEvent]:
        lines = read_jsonl_lines(path, timeout=15.0)
        if not lines:
            return []

        thread_id = ""
        cwd = ""
        title = ""
        is_subagent = False
        parsed_events: list[TraceEvent] = []
        seen_msg_keys: set[tuple[str, str]] = set()
        call_names: dict[str, str] = {}
        pending_failure: dict[str, Any] | None = None

        for idx, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue

            top_type = str(rec.get("type") or "")
            payload = rec.get("payload")
            if not isinstance(payload, dict):
                continue
            ptype = str(payload.get("type") or "")
            ts = rec.get("timestamp")
            ordinal = rec.get("ordinal", idx)
            source_ref = f"{path}#ord={ordinal}"

            if top_type == "session_meta":
                sid = str(payload.get("id") or payload.get("session_id") or "")
                if sid:
                    thread_id = sid
                if thread_id in skip_ids or _is_subagent_source(
                    payload.get("source"), payload.get("thread_source")
                ):
                    is_subagent = True
                    break
                if isinstance(payload.get("cwd"), str) and payload["cwd"]:
                    cwd = payload["cwd"]
                idx_meta = meta_by_id.get(thread_id)
                if idx_meta:
                    cwd = cwd or idx_meta.get("cwd", "")
                    title = title or idx_meta.get("title", "")
                continue

            if top_type == "turn_context":
                if isinstance(payload.get("cwd"), str) and payload["cwd"]:
                    cwd = payload["cwd"]
                continue

            if not ts:
                continue

            effective_tid = thread_id or path.stem
            if effective_tid in skip_ids:
                return []
            project = infer_project_name(cwd=cwd, source_ref=str(path))
            identity = f"{effective_tid}:ord:{ordinal}"

            if top_type == "response_item":
                # Privacy invariant: NEVER read `reasoning` items.
                if ptype == "reasoning":
                    continue

                if ptype == "message":
                    role = str(payload.get("role") or "")
                    if role not in ("user", "assistant"):
                        continue
                    text = extract_text_blocks(payload.get("content"))
                    if not text:
                        continue
                    if role == "user" and synthetic_user_text(text):
                        continue
                    dedup_key = (role, text[:160])
                    if dedup_key in seen_msg_keys:
                        continue
                    seen_msg_keys.add(dedup_key)
                    if role == "user" and not title:
                        title = " ".join(text.splitlines()[0].split())[:100]
                    kind = "user_intent" if role == "user" else "assistant_final"
                    msg_meta: dict[str, Any] = {"ordinal": ordinal}
                    if role == "assistant":
                        refs = _extract_knowledge_refs(text)
                        if refs:
                            msg_meta["knowledge_refs"] = refs
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind=kind,
                        occurred_at=ts,
                        identity=identity,
                        text=text,
                        source_ref=source_ref,
                        thread_id=effective_tid,
                        project=project,
                        cwd=cwd,
                        title=title or f"Codex {effective_tid[:8]}",
                        role=role,
                        metadata=msg_meta,
                    )
                    if ev:
                        parsed_events.append(ev)
                        if role == "assistant" and pending_failure is not None:
                            rec_ev = ctx.build_event(
                                source=self.source_name,
                                kind="tool_recovery",
                                occurred_at=ts,
                                identity=f"{identity}:recovery",
                                text=f"Recovered after {pending_failure['label']}: {text[:300]}",
                                source_ref=source_ref,
                                thread_id=effective_tid,
                                project=project,
                                cwd=cwd,
                                title=title or f"Codex recovery {effective_tid[:8]}",
                                role="assistant",
                                metadata={
                                    "recovered_from_event_id": pending_failure["event_id"],
                                    "recovery_via": "assistant_final",
                                },
                                max_chars=800,
                            )
                            if rec_ev:
                                parsed_events.append(rec_ev)
                            pending_failure = None

                elif ptype in ("custom_tool_call", "function_call"):
                    tname = str(payload.get("name") or ptype)
                    cid = str(payload.get("call_id") or "")
                    if cid:
                        call_names[cid] = tname
                    raw_arg = payload.get("input") if ptype == "custom_tool_call" else payload.get("arguments")
                    summary = summarize_tool_args(tname, raw_arg)
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="tool_call",
                        occurred_at=ts,
                        identity=identity,
                        text=summary,
                        source_ref=source_ref,
                        thread_id=effective_tid,
                        project=project,
                        cwd=cwd,
                        title=title or f"Codex tools {effective_tid[:8]}",
                        role="assistant",
                        metadata={"tool_name": tname, "call_id": cid},
                        max_chars=500,
                    )
                    if ev:
                        parsed_events.append(ev)
                    for slug in _extract_skill_md_slugs(raw_arg):
                        skill_ev = ctx.build_event(
                            source=self.source_name,
                            kind="skill_invoked",
                            occurred_at=ts,
                            identity=f"{identity}:skill_md:{slug}",
                            text=f"Skill referenced: {slug}",
                            source_ref=source_ref,
                            thread_id=effective_tid,
                            project=project,
                            cwd=cwd,
                            title=title or f"Codex skill {effective_tid[:8]}",
                            role="assistant",
                            metadata={"skill_slug": slug, "detection": "skill_md_path"},
                            max_chars=240,
                        )
                        if skill_ev:
                            parsed_events.append(skill_ev)

                elif ptype in ("custom_tool_call_output", "function_call_output"):
                    cid = str(payload.get("call_id") or "")
                    tname = call_names.get(cid, ptype)
                    out_text = _stringify_tool_output(payload.get("output"))
                    status = str(payload.get("status") or "").lower()
                    exit_code = parse_exit_code(payload.get("exit_code"), out_text)
                    is_fail = (
                        status == "error"
                        or (exit_code is not None and exit_code != 0)
                        or looks_like_failure(out_text)
                    )
                    if is_fail:
                        ev = ctx.build_event(
                            source=self.source_name,
                            kind="tool_failure",
                            occurred_at=ts,
                            identity=identity,
                            text=f"[{tname}] {out_text}" if out_text else f"[{tname}] tool failure",
                            source_ref=source_ref,
                            thread_id=effective_tid,
                            project=project,
                            cwd=cwd,
                            title=title or f"Codex failure {effective_tid[:8]}",
                            role="tool",
                            is_error=True,
                            metadata={"tool_name": tname, "call_id": cid, "exit_code": exit_code},
                            max_chars=min(ctx.config.excerpt_max_chars, 2000),
                        )
                        if ev:
                            parsed_events.append(ev)
                            pending_failure = {"event_id": ev.event_id, "label": tname}
                    elif pending_failure is not None and (exit_code == 0 or (out_text.strip() and status != "error")):
                        rec_ev = ctx.build_event(
                            source=self.source_name,
                            kind="tool_recovery",
                            occurred_at=ts,
                            identity=f"{identity}:recovery",
                            text=f"[{tname}] Recovered from {pending_failure['label']}: {' '.join(out_text.splitlines()[:4])[:300]}",
                            source_ref=source_ref,
                            thread_id=effective_tid,
                            project=project,
                            cwd=cwd,
                            title=title or f"Codex recovery {effective_tid[:8]}",
                            role="tool",
                            metadata={
                                "tool_name": tname,
                                "exit_code": exit_code,
                                "recovered_from_event_id": pending_failure["event_id"],
                                "recovery_via": "tool_output",
                            },
                            max_chars=800,
                        )
                        if rec_ev:
                            parsed_events.append(rec_ev)
                        pending_failure = None

            elif top_type == "event_msg" and ptype == "item_completed":
                item = payload.get("item")
                if not isinstance(item, dict):
                    continue
                itype = str(item.get("type") or "")
                # Privacy invariant: NEVER read `Reasoning` items.
                if itype == "Reasoning":
                    continue
                if itype in ("UserMessage", "AgentMessage"):
                    role = "user" if itype == "UserMessage" else "assistant"
                    text = extract_text_blocks(item.get("content"))
                    if not text:
                        continue
                    if role == "user" and synthetic_user_text(text):
                        continue
                    dedup_key = (role, text[:160])
                    if dedup_key in seen_msg_keys:
                        continue
                    seen_msg_keys.add(dedup_key)
                    if role == "user" and not title:
                        title = " ".join(text.splitlines()[0].split())[:100]
                    refs = _extract_knowledge_refs(text) if role == "assistant" else []
                    ev = ctx.build_event(
                        source=self.source_name,
                        kind="user_intent" if role == "user" else "assistant_final",
                        occurred_at=payload.get("completed_at_ms") or ts,
                        identity=f"{identity}:item",
                        text=text,
                        source_ref=source_ref,
                        thread_id=effective_tid,
                        project=project,
                        cwd=cwd,
                        title=title or f"Codex {effective_tid[:8]}",
                        role=role,
                        metadata={"knowledge_refs": refs} if refs else None,
                    )
                    if ev:
                        parsed_events.append(ev)
                elif itype == "CommandExecution":
                    cmd_cwd = str(item.get("cwd") or cwd)
                    exit_code = parse_exit_code(item.get("exit_code"))
                    status = str(item.get("status") or "").lower()
                    output = str(item.get("aggregated_output") or "")
                    cmd_raw = item.get("command")
                    cmd_label = summarize_tool_args("shell", cmd_raw, max_len=160)
                    cmd_project = infer_project_name(cwd=cmd_cwd, source_ref=str(path))
                    cmd_ts = payload.get("completed_at_ms") or ts
                    for slug in _extract_skill_md_slugs(cmd_raw):
                        skill_ev = ctx.build_event(
                            source=self.source_name,
                            kind="skill_invoked",
                            occurred_at=cmd_ts,
                            identity=f"{identity}:cmd_skill_md:{slug}",
                            text=f"Skill referenced: {slug}",
                            source_ref=source_ref,
                            thread_id=effective_tid,
                            project=cmd_project,
                            cwd=cmd_cwd,
                            title=title or f"Codex skill {effective_tid[:8]}",
                            role="assistant",
                            metadata={"skill_slug": slug, "detection": "skill_md_path"},
                            max_chars=240,
                        )
                        if skill_ev:
                            parsed_events.append(skill_ev)
                    is_fail = (
                        (exit_code is not None and exit_code != 0)
                        or status in ("error", "failed")
                        or looks_like_failure(output)
                    )
                    if is_fail:
                        text = f"{cmd_label} (exit={exit_code})\n{output}".strip()
                        ev = ctx.build_event(
                            source=self.source_name,
                            kind="tool_failure",
                            occurred_at=payload.get("completed_at_ms") or ts,
                            identity=f"{identity}:cmd",
                            text=text,
                            source_ref=source_ref,
                            thread_id=effective_tid,
                            project=infer_project_name(cwd=cmd_cwd, source_ref=str(path)),
                            cwd=cmd_cwd,
                            title=title or f"Codex cmd failure {effective_tid[:8]}",
                            role="tool",
                            is_error=True,
                            metadata={"exit_code": exit_code, "status": status},
                            max_chars=min(ctx.config.excerpt_max_chars, 2000),
                        )
                        if ev:
                            parsed_events.append(ev)
                            pending_failure = {"event_id": ev.event_id, "label": cmd_label}
                    elif pending_failure is not None and exit_code == 0:
                        rec_ev = ctx.build_event(
                            source=self.source_name,
                            kind="tool_recovery",
                            occurred_at=payload.get("completed_at_ms") or ts,
                            identity=f"{identity}:cmd_recovery",
                            text=f"Recovered with {cmd_label} (exit=0) after {pending_failure['label']}",
                            source_ref=source_ref,
                            thread_id=effective_tid,
                            project=infer_project_name(cwd=cmd_cwd, source_ref=str(path)),
                            cwd=cmd_cwd,
                            title=title or f"Codex recovery {effective_tid[:8]}",
                            role="tool",
                            metadata={
                                "exit_code": 0,
                                "recovered_from_event_id": pending_failure["event_id"],
                                "recovery_via": "command_exit_zero",
                            },
                            max_chars=800,
                        )
                        if rec_ev:
                            parsed_events.append(rec_ev)
                        pending_failure = None

        if is_subagent:
            return []
        return cap_session_events(parsed_events, _MAX_EVENTS_PER_THREAD)


class CodexMemoryCollector(BaseCollector):
    """Collects stage-1 consolidated memory summaries from ~/.codex/memories_v2_1.sqlite."""

    source_name = "codex_memory"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        db_path = ctx.home / ".codex" / "memories_v2_1.sqlite"
        if not db_path.exists() or db_path.is_symlink() or sensitive_path(db_path):
            return CollectorResult(
                status=make_status(
                    self.source_name,
                    "unavailable",
                    0,
                    started,
                    limits="memories_v2_1.sqlite missing",
                )
            )

        excluded = set(ctx.config.excluded_codex_threads)
        events: list[TraceEvent] = []
        errors: list[str] = []

        try:
            with readonly_sqlite(db_path) as conn:
                tables = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "stage1_outputs" not in tables:
                    return CollectorResult(
                        status=make_status(
                            self.source_name,
                            "unavailable",
                            0,
                            started,
                            limits="stage1_outputs table absent",
                        )
                    )
                rows = conn.execute(
                    """
                    SELECT thread_id, source_updated_at, raw_memory, rollout_summary, rollout_slug, generated_at
                    FROM stage1_outputs
                    ORDER BY generated_at DESC
                    """
                ).fetchall()
        except (OSError, sqlite3.Error, PermissionError) as exc:
            return CollectorResult(
                status=make_status(self.source_name, "error", 0, started, errors=[str(exc)])
            )

        for row in rows:
            if not ctx.has_time():
                break
            tid = str(row["thread_id"] or "")
            if tid in excluded:
                continue
            ts = row["generated_at"] if row["generated_at"] is not None else row["source_updated_at"]
            if ts is None or not ctx.in_window(ts):
                continue

            slug = str(row["rollout_slug"] or "").strip()
            summary = str(row["rollout_summary"] or "").strip()
            raw_mem = str(row["raw_memory"] or "").strip()
            body_parts = [p for p in (summary, raw_mem) if p]
            if not body_parts:
                continue
            body = "\n\n".join(body_parts)
            title = slug or f"Codex memory {tid[:8]}"

            ev = ctx.build_event(
                source=self.source_name,
                kind="memory_summary",
                occurred_at=ts,
                identity=f"stage1:{tid}:{ts}",
                text=body,
                source_ref=f"{db_path}#stage1_outputs:{tid}",
                thread_id=tid,
                title=title,
                role="memory",
                time_basis="generated_at" if row["generated_at"] is not None else "source_updated_at",
                metadata={
                    "rollout_slug": slug,
                    "source_updated_at": row["source_updated_at"],
                    "generated_at": row["generated_at"],
                },
            )
            if ev:
                events.append(ev)

        state = "ok" if not errors else ("partial" if events else "error")
        return CollectorResult(
            status=make_status(self.source_name, state, len(events), started, errors=errors),
            events=events,
        )
