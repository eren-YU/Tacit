"""Ultra-fast stdlib-only hook entry point (``tacit-hook``) for Claude Code and Codex.

CRITICAL: Do NOT import third-party or heavy internal modules here (no fastapi,
pydantic, typer, rich, httpx, yaml, tacit.core.config, or tacit.core.db).
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from tacit.knowledge.project_key import normalize_project_key

DEFAULT_BUDGET_MS = 300.0
SESSION_BUDGET_CHARS = 2000
PROMPT_BUDGET_CHARS = 800
PROMPT_MAX_ITEMS = 3
PROMPT_SNIPPET_CHARS = 500
DEAD_END_MAX_AGE_DAYS = 30.0
SESSION_TTL_SECONDS = 7 * 86400
MAX_LOG_BYTES = 4000
DEFAULT_MIN_SCORE = 0.35
DEFAULT_SERVER_PORT = 7420
VALID_EVENTS = frozenset({"session-start", "prompt", "pretool"})
VALID_AGENTS = frozenset({"claude", "codex"})

_HOOK_EVENT_NAMES = {
    "session-start": "SessionStart",
    "prompt": "UserPromptSubmit",
    "pretool": "PreToolUse",
}

_KIND_WEIGHTS: dict[str, float] = {
    "dead_end": 1.0,
    "invariant": 0.9,
    "decision": 0.6,
    "open_loop": 0.5,
}

_KIND_LABELS: dict[str, tuple[str, str]] = {
    "dead_end": ("避坑", "证伪"),
    "invariant": ("铁律", "确认"),
    "decision": ("决策", "定案"),
    "open_loop": ("待办", "更新"),
}

_NOTE_TEXT = "来自你本机的历史工作记录，仅供参考，可能过时；与当前代码事实冲突时以当前为准"

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "this", "that", "from", "are", "was", "were",
        "have", "has", "had", "can", "will", "not", "but", "you", "your", "how",
        "what", "why", "when", "where", "into", "onto", "about", "help", "please",
        "use", "make", "run", "get", "set", "all", "any", "one", "two", "new",
        "old", "let", "try", "see", "did", "does", "would", "could", "should",
        "just", "also", "then", "than", "here", "there", "been", "being", "some",
        "more", "most", "very", "its", "our", "out", "off", "over", "under",
    }
)

_SAFE_SESSION_RE = re.compile(r"[^A-Za-z0-9_-]+")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9_./:-]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_TERM_SPLIT_RE = re.compile(r"[,;\n|]+")


def _timed_out(t0: float, budget_s: float) -> bool:
    return (time.monotonic() - t0) > budget_s


def _resolve_home(home: Path | str | None = None) -> Path:
    if home is not None:
        return Path(home).expanduser().resolve()
    raw = os.environ.get("TACIT_HOME", "~/.tacit")
    return Path(raw).expanduser().resolve()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_dt(raw: str | None) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        if len(text) >= 10:
            try:
                dt = datetime.strptime(text[:10], "%Y-%m-%d")
            except ValueError:
                return None
        else:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _age_days(row: sqlite3.Row, now_dt: datetime) -> float:
    for col in ("valid_from", "recorded_at", "updated_at"):
        dt = _parse_dt(row[col])
        if dt is not None:
            return max(0.0, (now_dt - dt).total_seconds() / 86400.0)
    return 0.0


def _mm_dd(row: sqlite3.Row) -> str:
    order = ("updated_at", "valid_from", "recorded_at") if row["kind"] == "open_loop" else ("valid_from", "recorded_at", "updated_at")
    for col in order:
        raw = str(row[col] or "").strip()
        if len(raw) >= 10 and raw[4:5] == "-" and raw[7:8] == "-":
            return raw[5:10]
    return "-- --"


def _evidence_count(raw: str | None) -> int:
    if not raw:
        return 0
    try:
        parsed = json.loads(raw)
        return len(parsed) if isinstance(parsed, list) else 0
    except Exception:
        return 0


def _load_stats(raw: str | None) -> tuple[int, int]:
    if not raw:
        return 0, 0
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return 0, 0
        helpful = max(0, int(parsed.get("helpful") or 0))
        not_applicable = max(0, int(parsed.get("not_applicable") or 0))
        return helpful, not_applicable
    except Exception:
        return 0, 0


def _read_hook_config(home: Path) -> tuple[bool, dict[str, Any]]:
    """Return (allowed, hooks_settings) checking config.json kill switches."""
    cfg_path = home / "config.json"
    if not cfg_path.exists():
        return True, {}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return True, {}
    if not isinstance(raw, dict):
        return True, {}
    if raw.get("collection_paused") is True:
        return False, {}
    hooks_cfg = raw.get("hooks")
    if isinstance(hooks_cfg, dict):
        if hooks_cfg.get("enabled") is False:
            return False, hooks_cfg
        return True, hooks_cfg
    return True, {}


def _safe_session_id(raw: str | None) -> str:
    cleaned = _SAFE_SESSION_RE.sub("_", str(raw or "")).strip("_")
    return cleaned[:128] or "default"


def _session_file_path(home: Path, session_id: str) -> Path:
    return home / "hooks" / "sessions" / f"{_safe_session_id(session_id)}.json"


def _load_session_injected(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(x) for x in data if x}
        if isinstance(data, dict):
            items = data.get("injected") or []
            if isinstance(items, list):
                return {str(x) for x in items if x}
    except Exception:
        pass
    return set()


def _save_session_injected(path: Path, item_ids: set[str], t0: float, budget_s: float) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"injected": sorted(item_ids), "updated_at": time.time()},
            ensure_ascii=False,
        )
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(str(tmp), str(path))
        _cleanup_stale_sessions(path.parent, t0, budget_s)
    except Exception:
        pass


def _cleanup_stale_sessions(sessions_dir: Path, t0: float, budget_s: float) -> None:
    cutoff = time.time() - SESSION_TTL_SECONDS
    try:
        for idx, entry in enumerate(os.scandir(sessions_dir)):
            if idx >= 50 or _timed_out(t0, budget_s):
                break
            if not entry.name.endswith(".json") or not entry.is_file(follow_symlinks=False):
                continue
            try:
                if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                    os.unlink(entry.path)
            except OSError:
                continue
    except OSError:
        pass


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(db_path.as_posix(), safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=0.15)
    conn.row_factory = sqlite3.Row
    return conn


def _format_item_line(row: sqlite3.Row, port: int, *, max_title_chars: int = 120) -> str:
    kind = str(row["kind"] or "decision")
    label, verb = _KIND_LABELS.get(kind, ("记录", "更新"))
    item_id = str(row["item_id"])
    raw_title = " ".join(str(row["title"] or "").split())
    if len(raw_title) > max_title_chars:
        raw_title = raw_title[: max(1, max_title_chars - 1)].rstrip() + "…"
    mm_dd = _mm_dd(row)
    ev_n = _evidence_count(row["evidence_json"])
    return f"[{label} #{item_id}] {raw_title}（{mm_dd} {verb}，证据 {ev_n} 条）→ http://127.0.0.1:{port}/memory/{item_id}"


def _render_memory_block(
    rows: list[sqlite3.Row],
    project_key: str,
    port: int,
    budget_chars: int,
) -> tuple[str, list[str]]:
    if not rows:
        return "", []
    proj_attr = (project_key or "global").replace('"', "'")
    header = f'<tacit-memory project="{proj_attr}" note="{_NOTE_TEXT}">'
    footer = "</tacit-memory>"
    lines: list[str] = []
    chosen_ids: list[str] = []
    used = len(header) + len(footer) + 1  # newline after header
    for row in rows:
        line = _format_item_line(row, port)
        add_len = len(line) + 1
        if used + add_len <= budget_chars:
            lines.append(line)
            chosen_ids.append(str(row["item_id"]))
            used += add_len
        elif not lines:
            # Ensure first item fits if title truncation alone makes it fit.
            overhead = len(_format_item_line(row, port, max_title_chars=1)) - 1
            avail = budget_chars - used - 1 - overhead
            if avail >= 6:
                truncated = _format_item_line(row, port, max_title_chars=avail)
                if used + len(truncated) + 1 <= budget_chars:
                    lines.append(truncated)
                    chosen_ids.append(str(row["item_id"]))
            break
        else:
            break
    if not lines:
        return "", []
    text = "\n".join([header, *lines, footer])
    return text, chosen_ids


def _format_context_output(agent: str, event: str, context_text: str) -> dict[str, Any]:
    if agent == "codex":
        return {"additionalContext": context_text}
    return {
        "hookSpecificOutput": {
            "hookEventName": _HOOK_EVENT_NAMES[event],
            "additionalContext": context_text,
        }
    }


def _format_pretool_ask(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }
    }


def _build_log_entry(
    *,
    agent: str,
    session_id: str,
    event: str,
    project: str,
    item_ids: list[str],
    chars: int,
    latency_ms: int,
    decision: str,
) -> dict[str, Any]:
    return {
        "at": _utc_now_iso(),
        "agent": agent,
        "session_id": str(session_id)[:128],
        "event": event,
        "project": str(project)[:128],
        "item_ids": list(item_ids),
        "chars": int(chars),
        "latency_ms": max(0, int(latency_ms)),
        "decision": decision,
    }


def _append_injection_log(home: Path, entry: dict[str, Any]) -> None:
    try:
        hooks_dir = home / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        log_path = hooks_dir / "injections.jsonl"
        line = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(line) >= MAX_LOG_BYTES:
            slim = dict(entry)
            slim["item_ids"] = list(entry.get("item_ids") or [])[:10]
            slim["session_id"] = str(entry.get("session_id") or "")[:64]
            slim["project"] = str(entry.get("project") or "")[:64]
            line = (json.dumps(slim, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(line) >= MAX_LOG_BYTES:
            return
        fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except Exception:
        pass


def _extract_search_terms(prompt_text: str) -> tuple[list[str], list[str]]:
    """Extract deduplicated (fts_terms>=3, short_terms==2) from the first 500 chars of prompt."""
    snippet = prompt_text[:PROMPT_SNIPPET_CHARS]
    fts_terms: list[str] = []
    short_terms: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        key = term.strip().lower()
        if len(key) < 2 or key in seen or key in _STOPWORDS:
            return
        seen.add(key)
        if len(key) >= 3:
            if len(fts_terms) < 12:
                fts_terms.append(key)
        elif len(short_terms) < 8:
            short_terms.append(key)

    for tok in _ASCII_TOKEN_RE.findall(snippet):
        _add(tok)
        if any(sep in tok for sep in ("/", ":", "_", "-")):
            for sub in re.split(r"[/:_-]+", tok):
                if len(sub) >= 2:
                    _add(sub)

    for run in _CJK_RUN_RE.findall(snippet):
        if len(run) <= 3:
            _add(run)
        else:
            # Sliding 3-char trigrams let Chinese sentences hit trigram FTS5 reliably.
            for idx in range(0, min(len(run) - 2, 10)):
                _add(run[idx : idx + 3])

    return fts_terms, short_terms


def _handle_session_start(
    conn: sqlite3.Connection,
    project_key: str,
    already_injected: set[str],
    port: int,
    t0: float,
    budget_s: float,
) -> tuple[str, list[str]]:
    now_dt = _utc_now()
    invariants = conn.execute(
        """
        SELECT * FROM knowledge_items
        WHERE status = 'active' AND kind = 'invariant' AND (project = ? OR project = '')
        ORDER BY confidence DESC, updated_at DESC
        LIMIT 15
        """,
        (project_key,),
    ).fetchall()
    if _timed_out(t0, budget_s):
        return "", []

    dead_ends_raw = conn.execute(
        """
        SELECT * FROM knowledge_items
        WHERE status = 'active' AND kind = 'dead_end' AND (project = ? OR project = '')
        ORDER BY updated_at DESC
        LIMIT 30
        """,
        (project_key,),
    ).fetchall()
    if _timed_out(t0, budget_s):
        return "", []

    open_loops = conn.execute(
        """
        SELECT * FROM knowledge_items
        WHERE status = 'active' AND kind = 'open_loop' AND (project = ? OR project = '')
        ORDER BY updated_at DESC
        LIMIT 12
        """,
        (project_key,),
    ).fetchall()

    selected_inv = [r for r in invariants if str(r["item_id"]) not in already_injected][:5]

    scored_dead: list[tuple[float, sqlite3.Row]] = []
    for row in dead_ends_raw:
        if str(row["item_id"]) in already_injected:
            continue
        age = _age_days(row, now_dt)
        if age > DEAD_END_MAX_AGE_DAYS:
            continue
        recency = math.exp(-age / 60.0)
        conf = float(row["confidence"] or 0.0)
        scored_dead.append((recency * conf, row))
    scored_dead.sort(key=lambda pair: pair[0], reverse=True)
    selected_dead = [row for _score, row in scored_dead[:5]]

    selected_loops = [r for r in open_loops if str(r["item_id"]) not in already_injected][:3]

    combined = [*selected_inv, *selected_dead, *selected_loops]
    return _render_memory_block(combined, project_key, port, SESSION_BUDGET_CHARS)


def _handle_prompt(
    conn: sqlite3.Connection,
    project_key: str,
    prompt_text: str,
    already_injected: set[str],
    min_score: float,
    port: int,
    t0: float,
    budget_s: float,
) -> tuple[str, list[str]]:
    fts_terms, short_terms = _extract_search_terms(prompt_text)
    if not fts_terms and not short_terms:
        return "", []

    candidates: list[sqlite3.Row] = []
    seen_ids: set[str] = set()

    if fts_terms and not _timed_out(t0, budget_s):
        fts_query = " OR ".join('"' + t.replace('"', '""') + '"' for t in fts_terms)
        try:
            rows = conn.execute(
                """
                SELECT k.*, bm25(knowledge_fts) AS fts_rank
                FROM knowledge_fts f
                JOIN knowledge_items k ON k.item_id = f.item_id
                WHERE knowledge_fts MATCH ?
                  AND k.status = 'active'
                  AND (k.project = ? OR k.project = '')
                ORDER BY fts_rank
                LIMIT 25
                """,
                (fts_query, project_key),
            ).fetchall()
            for r in rows:
                iid = str(r["item_id"])
                if iid not in seen_ids:
                    seen_ids.add(iid)
                    candidates.append(r)
        except sqlite3.OperationalError:
            pass

    fallback_terms = short_terms if short_terms else (fts_terms if not candidates else [])
    if fallback_terms and not _timed_out(t0, budget_s):
        like_clauses: list[str] = []
        params: list[Any] = [project_key]
        for term in fallback_terms[:8]:
            pat = f"%{term}%"
            like_clauses.append("(title LIKE ? OR body LIKE ? OR trigger_terms LIKE ?)")
            params.extend([pat, pat, pat])
        sql = f"""
            SELECT * FROM knowledge_items
            WHERE status = 'active'
              AND (project = ? OR project = '')
              AND ({' OR '.join(like_clauses)})
            ORDER BY confidence DESC, updated_at DESC
            LIMIT 25
        """
        rows = conn.execute(sql, params).fetchall()
        for r in rows:
            iid = str(r["item_id"])
            if iid not in seen_ids:
                seen_ids.add(iid)
                candidates.append(r)

    fresh = [r for r in candidates if str(r["item_id"]) not in already_injected]
    if not fresh:
        return "", []

    now_dt = _utc_now()
    scored: list[tuple[float, sqlite3.Row]] = []
    for rank_idx, row in enumerate(fresh):
        rel = 1.0 / (1.0 + rank_idx)
        kind = str(row["kind"] or "decision")
        w_kind = _KIND_WEIGHTS.get(kind, 0.5)
        recency = math.exp(-_age_days(row, now_dt) / 60.0) if kind == "dead_end" else 1.0
        helpful, not_applicable = _load_stats(row["stats_json"])
        score = rel * w_kind * recency * (1.0 + 0.2 * math.log1p(helpful)) / (1.0 + 0.5 * not_applicable)
        if score >= min_score:
            scored.append((score, row))

    if not scored:
        return "", []
    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_rows = [row for _score, row in scored[:PROMPT_MAX_ITEMS]]
    return _render_memory_block(top_rows, project_key, port, PROMPT_BUDGET_CHARS)


def _parse_cmd_fingerprint(command: str) -> tuple[list[str], set[str], str]:
    raw = " ".join((command or "").strip().split())
    if not raw:
        return [], set(), ""
    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()

    idx = 0
    while idx < len(tokens) and _ENV_ASSIGN_RE.match(tokens[idx]):
        idx += 1
    trimmed = tokens[idx:]
    if not trimmed:
        return [], set(), raw.lower()

    positional: list[str] = []
    flags: set[str] = set()
    for tok in trimmed:
        if tok.startswith("-") and len(tok) > 1:
            flag = tok.split("=", 1)[0].lower()
            flags.add(flag)
        elif len(positional) < 2:
            head = os.path.basename(tok).lower() if ("/" in tok and not positional) else tok.lower()
            positional.append(head)
    norm_cmd = " ".join(trimmed).lower()
    return positional, flags, norm_cmd


def _extract_cmd_terms(trigger_terms_raw: str | None) -> list[str]:
    text = (trigger_terms_raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                out: list[str] = []
                for item in parsed:
                    low = str(item).strip().lower()
                    if low.startswith("cmd:"):
                        pat = " ".join(low[4:].strip().split())
                        if pat:
                            out.append(pat)
                return out
        except Exception:
            pass
    if _TERM_SPLIT_RE.search(text):
        out = []
        for part in _TERM_SPLIT_RE.split(text):
            low = part.strip().lower()
            if low.startswith("cmd:"):
                pat = " ".join(low[4:].strip().split())
                if pat:
                    out.append(pat)
        return out
    ws_tokens = [tok.strip().lower() for tok in text.split() if tok.strip()]
    cmd_indices = [idx for idx, tok in enumerate(ws_tokens) if tok.startswith("cmd:") and len(tok) > 4]
    if not cmd_indices:
        return []
    if cmd_indices == [0] and len(ws_tokens) <= 4 and any(tok.startswith("-") for tok in ws_tokens[1:]):
        pat = " ".join([ws_tokens[0][4:], *ws_tokens[1:]]).strip()
        return [pat] if pat else []
    return [ws_tokens[idx][4:] for idx in cmd_indices if ws_tokens[idx][4:]]


def _cmd_pattern_matches(pattern: str, pos_tokens: list[str], flags: set[str], norm_cmd: str) -> bool:
    if not pattern:
        return False
    if norm_cmd == pattern or norm_cmd.startswith(pattern + " "):
        return True
    try:
        pat_tokens = shlex.split(pattern)
    except ValueError:
        pat_tokens = pattern.split()
    pat_pos = [t.lower() for t in pat_tokens if not t.startswith("-")]
    pat_flags = {t.split("=", 1)[0].lower() for t in pat_tokens if t.startswith("-") and len(t) > 1}
    if not pat_pos:
        return False
    if len(pat_pos) > len(pos_tokens) or pos_tokens[: len(pat_pos)] != pat_pos:
        return False
    return all(f in flags for f in pat_flags)


def _handle_pretool(
    conn: sqlite3.Connection,
    project_key: str,
    payload: dict[str, Any],
    port: int,
) -> tuple[str, list[str]]:
    if payload.get("tool_name") != "Bash":
        return "", []
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return "", []
    command = str(tool_input.get("command") or "")
    pos_tokens, flags, norm_cmd = _parse_cmd_fingerprint(command)
    if not pos_tokens:
        return "", []

    rows = conn.execute(
        """
        SELECT * FROM knowledge_items
        WHERE status = 'active'
          AND kind = 'dead_end'
          AND confidence >= 0.8
          AND (project = ? OR project = '')
          AND trigger_terms LIKE '%cmd:%'
        ORDER BY confidence DESC, updated_at DESC
        LIMIT 50
        """,
        (project_key,),
    ).fetchall()

    for row in rows:
        for pat in _extract_cmd_terms(row["trigger_terms"]):
            if _cmd_pattern_matches(pat, pos_tokens, flags, norm_cmd):
                item_id = str(row["item_id"])
                title = " ".join(str(row["title"] or "").split())[:140]
                mm_dd = _mm_dd(row)
                reason = (
                    f"[Tacit 避坑 #{item_id}] 命中高置信度已证伪命令 ({pat})：{title}"
                    f"（{mm_dd} 证伪）→ http://127.0.0.1:{port}/memory/{item_id}。请确认是否仍要执行。"
                )
                return reason, [item_id]
    return "", []


def _run_hook_impl(
    event: str,
    payload: dict[str, Any],
    *,
    agent: str = "claude",
    home: Path | None = None,
    budget_ms: float = DEFAULT_BUDGET_MS,
    persist_session: bool = True,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Internal hook runner with controllable session persistence for dry-run previews."""
    t0 = time.monotonic()
    budget_s = max(0.0, float(budget_ms)) / 1000.0
    if budget_s <= 0.0:
        return None, None

    clean_event = (event or "").strip().lower()
    clean_agent = (agent or "claude").strip().lower()
    if clean_event not in VALID_EVENTS or clean_agent not in VALID_AGENTS:
        return None, None
    if not isinstance(payload, dict):
        return None, None

    try:
        tacit_home = _resolve_home(home)
        if (tacit_home / "hooks" / "disabled").exists():
            return None, None
        allowed, hooks_cfg = _read_hook_config(tacit_home)
        if not allowed or _timed_out(t0, budget_s):
            return None, None

        if clean_event == "pretool":
            if hooks_cfg.get("pretool_guard") is not True:
                return None, None
            if payload.get("tool_name") != "Bash":
                return None, None

        project_key = normalize_project_key(str(payload.get("cwd") or ""))
        excluded_raw = hooks_cfg.get("excluded_projects") or []
        if project_key and isinstance(excluded_raw, list):
            excluded_keys = {
                normalize_project_key(str(x)) or str(x).strip().lower()
                for x in excluded_raw
                if isinstance(x, str) and x.strip()
            }
            if project_key in excluded_keys:
                return None, None

        db_path = tacit_home / "tacit.db"
        if not db_path.exists() or _timed_out(t0, budget_s):
            return None, None

        min_score = float(hooks_cfg.get("min_score", DEFAULT_MIN_SCORE))
        server_port = int(hooks_cfg.get("server_port", DEFAULT_SERVER_PORT))
        session_id = str(payload.get("session_id") or payload.get("sessionId") or "")
        sess_path = _session_file_path(tacit_home, session_id)
        already_injected = _load_session_injected(sess_path) if clean_event != "pretool" else set()

        conn = _connect_readonly(db_path)
        try:
            if _timed_out(t0, budget_s):
                return None, None
            if clean_event == "session-start":
                text, item_ids = _handle_session_start(conn, project_key, already_injected, server_port, t0, budget_s)
            elif clean_event == "prompt":
                prompt_text = str(payload.get("prompt") or "")
                if not prompt_text.strip():
                    return None, None
                text, item_ids = _handle_prompt(
                    conn, project_key, prompt_text, already_injected, min_score, server_port, t0, budget_s
                )
            else:
                text, item_ids = _handle_pretool(conn, project_key, payload, server_port)
        finally:
            conn.close()

        if not text or not item_ids or _timed_out(t0, budget_s):
            return None, None

        if persist_session and clean_event != "pretool":
            _save_session_injected(sess_path, already_injected | set(item_ids), t0, budget_s)

        if clean_event == "pretool":
            output = _format_pretool_ask(text)
            decision = "ask"
        else:
            output = _format_context_output(clean_agent, clean_event, text)
            decision = "inject"

        latency_ms = int((time.monotonic() - t0) * 1000.0)
        log_entry = _build_log_entry(
            agent=clean_agent,
            session_id=session_id,
            event=clean_event,
            project=project_key,
            item_ids=item_ids,
            chars=len(text),
            latency_ms=latency_ms,
            decision=decision,
        )
        return output, log_entry
    except Exception:
        return None, None


def run_hook(
    event: str,
    payload: dict[str, Any],
    *,
    agent: str = "claude",
    home: Path | None = None,
    budget_ms: float = DEFAULT_BUDGET_MS,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Execute a Tacit hook event within ``budget_ms`` and return ``(output_json, log_entry)``.

    Never raises; returns ``(None, None)`` on kill switch, missing DB, timeout, or any error.
    """
    return _run_hook_impl(event, payload, agent=agent, home=home, budget_ms=budget_ms, persist_session=True)


def _parse_cli_args(argv: list[str]) -> tuple[str, str, str | None] | None:
    event = ""
    agent = "claude"
    home_arg: str | None = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--agent" and i + 1 < len(argv):
            agent = argv[i + 1]
            i += 2
        elif tok.startswith("--agent="):
            agent = tok.split("=", 1)[1]
            i += 1
        elif tok == "--home" and i + 1 < len(argv):
            home_arg = argv[i + 1]
            i += 2
        elif tok.startswith("--home="):
            home_arg = tok.split("=", 1)[1]
            i += 1
        elif not tok.startswith("-") and not event:
            event = tok
            i += 1
        else:
            return None
    if event not in VALID_EVENTS or agent not in VALID_AGENTS:
        return None
    return event, agent, home_arg


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for ``tacit-hook``; always exits 0 silently on any error."""
    try:
        args = _parse_cli_args(sys.argv[1:] if argv is None else list(argv))
        if args is None:
            return
        event, agent, home_arg = args
        raw_stdin = sys.stdin.read()
        payload = json.loads(raw_stdin) if raw_stdin.strip() else {}
        if not isinstance(payload, dict):
            return
        home_path = _resolve_home(home_arg)
        output, log_entry = run_hook(
            event,
            payload,
            agent=agent,
            home=home_path,
            budget_ms=DEFAULT_BUDGET_MS,
        )
        if log_entry is not None:
            _append_injection_log(home_path, log_entry)
        if output is not None:
            sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    except Exception:
        return


if __name__ == "__main__":
    main()
