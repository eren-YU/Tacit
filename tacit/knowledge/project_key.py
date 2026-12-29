"""Stdlib-only project key normalizer shared across collectors, episodes, knowledge, and hooks."""

from __future__ import annotations

import re

_GENERIC_PROJECT_NAMES = frozenset(
    {
        "",
        ".",
        "..",
        "/",
        "general",
        "default",
        "unknown",
        "users",
        "home",
        "tmp",
        "var",
        "private",
        "documents",
        "projects",
        "desktop",
        "downloads",
        "workspace",
        "workspaces",
        "repos",
        "repo",
        "src",
        "self",
        "mvp",
    }
)

_NON_KEY_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


def normalize_project_key(raw: str | None) -> str:
    """Normalize a project name or path into a stable lowercase lookup key.

    Returns ``""`` for empty or generic directory names (meaning global scope).
    """
    text = (raw or "").strip()
    if not text:
        return ""
    if "/" in text or "\\" in text:
        parts = [p for p in re.split(r"[/\\]+", text) if p and p not in {".", ".."}]
        text = parts[-1] if parts else ""
    low = text.strip().lower()
    if not low or low in _GENERIC_PROJECT_NAMES:
        return ""
    cleaned = _NON_KEY_RE.sub("-", low).strip("-")
    if not cleaned or cleaned in _GENERIC_PROJECT_NAMES:
        return ""
    return cleaned
