"""Claude Code hook configuration and output adapter (pure stdlib)."""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

AGENT_NAME = "claude"
HOOK_MARKER = "tacit-hook"
DEFAULT_TIMEOUT_SECONDS = 2

EVENT_MAP: dict[str, str] = {
    "session": "SessionStart",
    "session-start": "SessionStart",
    "prompt": "UserPromptSubmit",
    "pretool": "PreToolUse",
}

EVENT_CLI_ARG: dict[str, str] = {
    "session": "session-start",
    "session-start": "session-start",
    "prompt": "prompt",
    "pretool": "pretool",
}


def default_settings_path() -> Path:
    """Return the default Claude Code user settings file path."""
    return Path.home() / ".claude" / "settings.json"


def normalize_events(events: Sequence[str]) -> list[str]:
    """Normalize and validate requested hook event keys, preserving order."""
    out: list[str] = []
    for raw in events:
        key = str(raw).strip().lower()
        if key not in EVENT_CLI_ARG:
            raise ValueError(f"Unsupported hook event: {raw!r}")
        canonical = EVENT_CLI_ARG[key]
        if canonical not in out:
            out.append(canonical)
    return out


def build_hook_command(hook_binary: str, event: str) -> str:
    """Build the shell command string invoked by Claude Code for an event."""
    cli_event = EVENT_CLI_ARG[event]
    return f"{shlex.quote(hook_binary)} {cli_event} --agent {AGENT_NAME}"


def build_hook_entries(
    hook_binary: str,
    events: Sequence[str],
    *,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, list[dict[str, Any]]]:
    """Build Claude Code ``settings.json`` hook matcher entries keyed by hook event name."""
    entries: dict[str, list[dict[str, Any]]] = {}
    for canonical in normalize_events(events):
        hook_name = EVENT_MAP[canonical]
        group: dict[str, Any] = {
            "hooks": [
                {
                    "type": "command",
                    "command": build_hook_command(hook_binary, canonical),
                    "timeout": timeout_seconds,
                }
            ]
        }
        if canonical == "pretool":
            group["matcher"] = "Bash"
        entries.setdefault(hook_name, []).append(group)
    return entries


def format_context_output(event: str, context_text: str) -> dict[str, Any]:
    """Format an ``additionalContext`` payload for Claude Code hooks."""
    hook_name = EVENT_MAP.get(event, event)
    return {
        "hookSpecificOutput": {
            "hookEventName": hook_name,
            "additionalContext": context_text,
        }
    }


def format_pretool_ask(reason: str) -> dict[str, Any]:
    """Format a PreToolUse confirmation prompt payload (never uses ``deny``)."""
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }
    }


def _strip_tacit_from_group(group: Any) -> tuple[Any | None, int]:
    if not isinstance(group, dict):
        return group, 0
    sub_hooks = group.get("hooks")
    if isinstance(sub_hooks, list):
        kept: list[Any] = []
        removed = 0
        for item in sub_hooks:
            cmd = str(item.get("command") or "") if isinstance(item, dict) else ""
            if HOOK_MARKER in cmd:
                removed += 1
            else:
                kept.append(item)
        if not kept and removed > 0:
            return None, removed
        if removed > 0:
            updated = dict(group)
            updated["hooks"] = kept
            return updated, removed
        return group, 0
    cmd = str(group.get("command") or "")
    if HOOK_MARKER in cmd:
        return None, 1
    return group, 0


def remove_hooks(existing: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Remove all ``tacit-hook`` entries while preserving unrelated user hooks."""
    updated = deepcopy(existing) if isinstance(existing, dict) else {}
    hooks_section = updated.get("hooks")
    if not isinstance(hooks_section, dict):
        return updated, 0

    total_removed = 0
    new_hooks: dict[str, Any] = {}
    for event_name, groups in hooks_section.items():
        if not isinstance(groups, list):
            new_hooks[event_name] = groups
            continue
        kept_groups: list[Any] = []
        for group in groups:
            kept, removed = _strip_tacit_from_group(group)
            total_removed += removed
            if kept is not None:
                kept_groups.append(kept)
        if kept_groups:
            new_hooks[event_name] = kept_groups

    if new_hooks:
        updated["hooks"] = new_hooks
    else:
        updated.pop("hooks", None)
    return updated, total_removed


def merge_settings(
    existing: dict[str, Any],
    hook_binary: str,
    events: Sequence[str],
    *,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Idempotently merge Tacit hook entries into Claude Code settings JSON."""
    cleaned, _ = remove_hooks(existing)
    hooks_section = cleaned.get("hooks")
    if not isinstance(hooks_section, dict):
        hooks_section = {}
    entries = build_hook_entries(hook_binary, events, timeout_seconds=timeout_seconds)
    for event_name, groups in entries.items():
        current = hooks_section.get(event_name)
        if not isinstance(current, list):
            current = []
        hooks_section[event_name] = [*current, *groups]
    cleaned["hooks"] = hooks_section
    return cleaned


def inspect_installed(existing: dict[str, Any]) -> dict[str, Any]:
    """Inspect which Claude Code hook events contain ``tacit-hook`` entries."""
    hooks_section = existing.get("hooks") if isinstance(existing, dict) else None
    if not isinstance(hooks_section, dict):
        return {"installed": False, "events": [], "commands": []}

    found_events: list[str] = []
    commands: list[str] = []
    for event_name, groups in hooks_section.items():
        if not isinstance(groups, list):
            continue
        event_hit = False
        for group in groups:
            if not isinstance(group, dict):
                continue
            sub_hooks = group.get("hooks")
            if isinstance(sub_hooks, list):
                for item in sub_hooks:
                    if isinstance(item, dict) and HOOK_MARKER in str(item.get("command") or ""):
                        event_hit = True
                        commands.append(str(item["command"]))
            elif HOOK_MARKER in str(group.get("command") or ""):
                event_hit = True
                commands.append(str(group["command"]))
        if event_hit:
            found_events.append(str(event_name))

    return {
        "installed": bool(found_events),
        "events": found_events,
        "commands": commands,
    }
