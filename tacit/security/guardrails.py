"""Privacy guardrails, secret redaction, timestamp parsing, and read-only source adapters."""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

from tacit.core.config import PrivacyExclusionWindow

TZ = ZoneInfo("Asia/Shanghai")
REDACTED = "[REDACTED_CREDENTIAL]"

LARK_READ_WHITELIST: tuple[tuple[str, str], ...] = (
    ("auth", "status"),
    ("im", "+chat-list"),
    ("im", "+chat-search"),
    ("im", "+chat-messages-list"),
    ("im", "+messages-mget"),
    ("im", "+messages-search"),
    ("im", "+chat-members-list"),
    ("docs", "+fetch"),
    ("wiki", "+space-list"),
    ("wiki", "+node-list"),
    ("wiki", "+node-get"),
    ("note", "+detail"),
    ("contact", "+get-user"),
    ("contact", "+search-user"),
)

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_UNCLOSED_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*",
    re.DOTALL,
)

_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bsess-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
)

_BEARER_RE = re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._\-+/=]{8,}")
_BASIC_RE = re.compile(r"(?i)\b(Basic)\s+[A-Za-z0-9+/=]{12,}")

# Key-value secret patterns (English and Chinese labels).
_SECRET_LABELS = (
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|session[_-]?token"
    r"|api[_-]?key|x-api-key|client[_-]?secret|secret[_-]?key"
    r"|password|passwd|pwd|secret|authorization|set-cookie|cookie"
    r"|密码|口令|密钥|令牌|凭证|授权"
)
_KV_QUOTED_RE = re.compile(
    rf"""(?i)(["']?(?:{_SECRET_LABELS})["']?\s*[:=：]\s*)(["'])([^"'\r\n]+)\2"""
)
_HEADER_LINE_RE = re.compile(
    r"(?im)((?:^|[\r\n])\s*(?:authorization|set-cookie|cookie)\s*[:=：]\s*)([^\r\n]+)"
)
_KV_UNQUOTED_RE = re.compile(
    rf"""(?i)((?:^|[\s,{{(\[;])["']?(?:{_SECRET_LABELS})["']?\s*[:=：]\s*)([^\s"',}}\]\);]+)"""
)

_URL_USERINFO_RE = re.compile(r"(https?://)[^/\s@\"'<>]+:[^/\s@\"'<>]+@")
_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>)\]\}?#]+)\?[^\s\"'<>)\]\}#]+")
_URL_SECRET_FRAG_RE = re.compile(
    r"(?i)(https?://[^\s\"'<>)\]\}#]+)#[^\s\"'<>)\]\}#]*(?:token|secret|key|code|auth)=[^\s\"'<>)\]\}#]*"
)

_SENSITIVE_PARTS: frozenset[str] = frozenset(
    {
        ".ssh",
        "cookies",
        "keychains",
        "keychain",
        "credentials",
        "login data",
        ".aws",
        ".gnupg",
    }
)
_SENSITIVE_BASENAMES: frozenset[str] = frozenset(
    {
        "auth.json",
        "login data",
        "cookies",
        "cookies-journal",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "authorized_keys",
        "known_hosts",
        ".netrc",
        "netrc",
        ".npmrc",
        ".pypirc",
        ".git-credentials",
    }
)
_SENSITIVE_SUBSTRINGS: tuple[str, ...] = (
    "credential",
    "private_key",
    "private-key",
    "secret",
    "token",
)
_SENSITIVE_SUFFIXES: tuple[str, ...] = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".kdbx",
    ".keystore",
)
_ALLOWED_ENV_NAMES: frozenset[str] = frozenset(
    {
        ".env.example",
        ".env.sample",
        ".env.template",
    }
)

_SYNTHETIC_MARKERS: tuple[str, ...] = (
    "<heartbeat",
    "<environment_context",
    "# agents.md instructions",
    "<turn_aborted",
    "<subagent_notification",
    "<system-reminder",
    "<codex_internal_context",
    "<external_automation_run",
)
_STANDALONE_BLOCK_RE = re.compile(
    r"<(external_goal_objective|skill|external_browser_tabs)\b[^>]*>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)
_UNWRAP_USER_REQUEST_RE = re.compile(
    r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>",
    re.DOTALL,
)
_ADDITIONAL_METADATA_RE = re.compile(
    r"<ADDITIONAL_METADATA\b[^>]*>.*?</ADDITIONAL_METADATA>",
    re.DOTALL | re.IGNORECASE,
)
_STRIP_WRAPPER_RE = re.compile(
    r"<(system-reminder|external_browser_tabs|external_goal_objective|skill|environment_context)\b[^>]*>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)

_KNOWN_PROJECT_TOKENS: tuple[str, ...] = ("Tacit",)
_IGNORED_PROJECT_SEGMENTS: frozenset[str] = frozenset(
    {
        "",
        ".",
        "..",
        "/",
        "users",
        "home",
        "tmp",
        "var",
        "opt",
        "etc",
        "documents",
        "projects",
        "mvp",
        "self",
        "obsidian_vaults",
        "logs",
        "sessions",
        "archived_sessions",
        ".codex",
        ".claude",
        ".gemini",
        ".dsh",
        ".zcode",
        "antigravity",
        "brain",
        ".system_generated",
    }
)
_GENERIC_GROUP_DIRS: frozenset[str] = frozenset({"self", "work", "oss", "archive", "repos"})
_NUMERIC_STR_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def parse_ts(val: datetime | int | float | str, fallback_tz: tzinfo | None = None) -> datetime:
    """Parse an ISO timestamp, epoch seconds/ms, or datetime into Asia/Shanghai TZ.

    Raises ValueError on naive timestamp strings (or naive datetimes) unless
    `fallback_tz` is explicitly provided.
    """
    if isinstance(val, datetime):
        if val.tzinfo is None:
            if fallback_tz is None:
                raise ValueError(f"Naive datetime requires explicit fallback_tz: {val!r}")
            return val.replace(tzinfo=fallback_tz).astimezone(TZ)
        return val.astimezone(TZ)

    if isinstance(val, bool) or val is None:
        raise ValueError(f"Unsupported timestamp value: {val!r}")

    if isinstance(val, (int, float)):
        num = float(val)
        if not math.isfinite(num):
            raise ValueError(f"Non-finite numeric timestamp: {val!r}")
        seconds = num / 1000.0 if abs(num) >= 1e11 else num
        return datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone(TZ)

    if isinstance(val, str):
        raw = val.strip()
        if not raw:
            raise ValueError("Empty timestamp string")
        if _NUMERIC_STR_RE.match(raw) and (len(raw.lstrip("-").split(".")[0]) >= 9):
            num = float(raw)
            if not math.isfinite(num):
                raise ValueError(f"Non-finite numeric timestamp: {val!r}")
            seconds = num / 1000.0 if abs(num) >= 1e11 else num
            return datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone(TZ)
        normalized = raw
        if normalized.endswith(("Z", "z")):
            normalized = normalized[:-1] + "+00:00"
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            if fallback_tz is None:
                raise ValueError(f"Naive timestamp string is not allowed: {val!r}")
            dt = dt.replace(tzinfo=fallback_tz)
        return dt.astimezone(TZ)

    raise ValueError(f"Unsupported timestamp type: {type(val).__name__}")


def iso(dt_val: datetime | int | float | str) -> str:
    """Format a datetime or parseable timestamp as ISO-8601 in Asia/Shanghai TZ."""
    if isinstance(dt_val, datetime):
        dt = dt_val.replace(tzinfo=TZ) if dt_val.tzinfo is None else dt_val.astimezone(TZ)
    else:
        dt = parse_ts(dt_val)
    return dt.isoformat(timespec="seconds")


def redact(text: str) -> str:
    """Redact credentials, private keys, auth headers, secret key-values, and URL query strings."""
    if not text:
        return ""
    out = _PRIVATE_KEY_BLOCK_RE.sub(REDACTED, text)
    out = _UNCLOSED_PRIVATE_KEY_RE.sub(REDACTED, out)
    out = _BEARER_RE.sub(rf"\1 {REDACTED}", out)
    out = _BASIC_RE.sub(rf"\1 {REDACTED}", out)
    for pattern in _TOKEN_PATTERNS:
        out = pattern.sub(REDACTED, out)
    out = _HEADER_LINE_RE.sub(rf"\1{REDACTED}", out)
    out = _KV_QUOTED_RE.sub(rf"\1\2{REDACTED}\2", out)
    out = _KV_UNQUOTED_RE.sub(rf"\1{REDACTED}", out)
    out = _URL_USERINFO_RE.sub(rf"\1{REDACTED}@", out)
    out = _URL_QUERY_RE.sub(r"\1", out)
    out = _URL_SECRET_FRAG_RE.sub(r"\1", out)
    return out


def sensitive_path(path: str | Path) -> bool:
    """Return True if a filesystem path points to credentials, keys, cookies, or env secrets."""
    raw = str(path)
    p = Path(raw)
    name = p.name.lower()

    if name in _ALLOWED_ENV_NAMES:
        return False

    parts_lower = [part.lower() for part in p.parts]
    if any(part in _SENSITIVE_PARTS for part in parts_lower):
        return True

    if name in _SENSITIVE_BASENAMES:
        return True

    if name == ".env" or name.startswith((".env.", ".env-")):
        return True

    if name.endswith(_SENSITIVE_SUFFIXES):
        return True

    if any(sub in name for sub in _SENSITIVE_SUBSTRINGS):
        return True

    return False


@contextmanager
def readonly_sqlite(path: str | Path) -> Iterator[sqlite3.Connection]:
    """Open an SQLite database strictly read-only with query_only=ON and rollback on exit."""
    target = Path(path).expanduser().resolve()
    if sensitive_path(target):
        raise PermissionError(f"Refusing to open sensitive path: {target.name}")
    if not target.exists():
        raise FileNotFoundError(f"SQLite file does not exist: {target}")

    encoded = quote(str(target), safe="/:")
    uri = f"file:{encoded}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=3000")
        conn.execute("BEGIN")
        yield conn
    finally:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        conn.close()


def safe_git_cmd(repo: Path, *args: str) -> list[str]:
    """Construct a lock-free, pager-free, fsmonitor-disabled git command."""
    return [
        "git",
        "--no-optional-locks",
        "--no-pager",
        "-c",
        "core.fsmonitor=false",
        "-C",
        str(repo),
        *args,
    ]


def is_lark_cmd_allowed(argv: list[str]) -> bool:
    """Validate that a lark-cli command strictly matches the read-only whitelist."""
    if not argv or len(argv) < 3:
        return False
    exe = Path(argv[0]).name
    if exe != "lark-cli":
        return False
    pair = (argv[1], argv[2])
    return pair in LARK_READ_WHITELIST


def in_exclusion_window(occurred_at_iso: str, exclusions: list[PrivacyExclusionWindow]) -> bool:
    """Return True if the event timestamp falls inside any configured privacy exclusion window."""
    if not exclusions or not occurred_at_iso:
        return False
    try:
        ts = parse_ts(occurred_at_iso, fallback_tz=TZ)
    except ValueError:
        return False

    for window in exclusions:
        try:
            start = parse_ts(window.start_at, fallback_tz=TZ)
            end = parse_ts(window.end_at, fallback_tz=TZ)
        except ValueError:
            continue
        if start <= ts <= end:
            return True
    return False


def _clean_project_token(name: str) -> str:
    cleaned = unquote(name).strip()
    cleaned = re.split(r"[#?`'\"，。；：、（）【】\[\]()<>]", cleaned, maxsplit=1)[0].strip()
    cleaned = cleaned.strip(".,;:|/\\-_ ")
    if not cleaned or cleaned.lower() in {"file", "http", "https"} or cleaned.endswith(":"):
        return ""
    low = cleaned.lower()
    if low in {"multimodal", "multimodal coding", "多模态coding"}:
        return "multimodal coding"
    return cleaned


def _project_from_path(raw_path: str) -> str:
    if not raw_path:
        return ""
    cleaned = unquote(raw_path.strip())
    if cleaned.lower().startswith("file://"):
        cleaned = cleaned[7:]
    if cleaned.lower().startswith("file:"):
        return ""
    cleaned = re.split(r"[#?`'\"，。；：、（）【】\[\]()<>]", cleaned, maxsplit=1)[0].strip()
    if not cleaned:
        return ""

    parts = [p for p in Path(cleaned).expanduser().parts if p not in ("/", "")]
    if not parts:
        return ""

    # Look for explicit project container directories first (skip .claude/projects encoded dirs).
    for idx, part in enumerate(parts):
        low = part.lower()
        prev_low = parts[idx - 1].lower() if idx > 0 else ""
        if low == "projects" and prev_low != ".claude" and idx + 1 < len(parts):
            candidate = parts[idx + 1]
            if candidate.lower() in _GENERIC_GROUP_DIRS and idx + 2 < len(parts):
                candidate = parts[idx + 2]
            tok = _clean_project_token(candidate)
            if tok and tok.lower() not in _IGNORED_PROJECT_SEGMENTS:
                return tok
        if low == "mvp" and idx + 1 < len(parts):
            tok = _clean_project_token(parts[idx + 1])
            if tok and tok.lower() not in _IGNORED_PROJECT_SEGMENTS:
                return tok
        if low == "obsidian_vaults" and idx + 1 < len(parts):
            tok = _clean_project_token(parts[idx + 1])
            if tok and tok.lower() not in _IGNORED_PROJECT_SEGMENTS:
                return tok

    for idx, part in enumerate(parts):
        if part.lower() == "documents" and idx + 1 < len(parts):
            tok = _clean_project_token(parts[idx + 1])
            if tok and tok.lower() not in _IGNORED_PROJECT_SEGMENTS:
                return tok

    # Decode Claude Code encoded project directory names like -Users-x-Documents-Projects-self-Tacit
    home_name = Path.home().name.lower()
    for part in parts:
        if part.startswith("-Users-") or part.startswith("-home-"):
            for token in _KNOWN_PROJECT_TOKENS:
                if token.lower() in part.lower():
                    return _clean_project_token(token) or token
            m = re.search(
                r"(?i)-(?:projects|mvp|workspace|workspaces|repos|code|dev)-(?:(?:self|work|oss|archive)-)?(.+)$",
                part,
            )
            if m:
                tok = _clean_project_token(m.group(1))
                if tok and tok.lower() not in _IGNORED_PROJECT_SEGMENTS and tok.lower() != home_name:
                    return tok
            segs = [s for s in part.split("-") if s]
            for seg in reversed(segs):
                tok = _clean_project_token(seg)
                if tok and tok.lower() not in _IGNORED_PROJECT_SEGMENTS and tok.lower() != home_name:
                    return tok
            return ""

    # Last non-ignored segment for ordinary filesystem paths that are not internal tool stores.
    joined_low = "/".join(p.lower() for p in parts)
    if any(marker in joined_low for marker in ("/.codex/", "/.claude/", "/.gemini/", "/.dsh/", "/.zcode/")):
        return ""
    for part in reversed(parts):
        if "." in part and parts[-1] == part:
            continue
        tok = _clean_project_token(part)
        if tok and tok.lower() not in _IGNORED_PROJECT_SEGMENTS and tok.lower() != Path.home().name.lower():
            return tok
    return ""


def infer_project_name(cwd: str = "", source_ref: str = "", text: str = "") -> str:
    """Infer a concise, human-friendly project identifier from cwd, source_ref, or text."""
    for candidate in (cwd, source_ref):
        proj = _project_from_path(candidate)
        if proj:
            return proj

    if text:
        low_text = text.lower()
        for token in _KNOWN_PROJECT_TOKENS:
            if token.isascii():
                if re.search(rf"(?<![a-z0-9_]){re.escape(token.lower())}(?![a-z0-9_])", low_text):
                    return token
            elif token in text:
                return token

    return "general"


def make_event_id(source: str, identity: str, kind: str, text: str) -> str:
    """Return a deterministic 24-char SHA-256 hex digest identifying a trace event."""
    payload = f"{source}\0{identity}\0{kind}\0{text}".encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()[:24]


def strip_user_wrappers(text: str) -> str:
    """Unwrap <USER_REQUEST> and strip synthetic metadata/context XML blocks from user text."""
    if not text:
        return ""
    out = _ADDITIONAL_METADATA_RE.sub("", text)
    match = _UNWRAP_USER_REQUEST_RE.search(out)
    if match:
        out = match.group(1)
    out = _STRIP_WRAPPER_RE.sub("", out)
    return out.strip()


def synthetic_user_text(text: str) -> bool:
    """Return True if a user message is synthetic harness/system boilerplate rather than user intent."""
    if not text:
        return True
    stripped = text.strip()
    if not stripped:
        return True

    lower = stripped.lower()
    if lower.startswith("side conversation boundary."):
        return True
    for marker in _SYNTHETIC_MARKERS:
        if lower.startswith(marker) or marker in lower[:240]:
            return True

    remainder = _STANDALONE_BLOCK_RE.sub("", stripped).strip()
    if not remainder:
        return True

    return False
