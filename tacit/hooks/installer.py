"""Hook installer, uninstaller, diagnostics, and dry-run preview helpers."""

from __future__ import annotations

import json
import math
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import quote

from tacit.core.config import get_tacit_home, load_config
from tacit.hooks.formats import claude as claude_fmt
from tacit.hooks.formats import codex as codex_fmt

_VALID_AGENTS = frozenset({"claude", "codex", "all"})
_EPHEMERAL_MARKERS = (
    "/uv/cache/",
    "/.cache/uv/",
    "/uv-cache/",
    "/archive-v0/",
    "/builds-v0/",
    "/environments-v0/",
    "/uvx/",
)


def is_ephemeral_uvx_path(executable: str) -> bool:
    """Return True if ``executable`` resides inside a temporary ``uvx`` / uv cache directory."""
    raw = (executable or "").strip()
    if not raw:
        return False
    norm = raw.replace("\\", "/").lower()
    if any(marker in norm for marker in _EPHEMERAL_MARKERS):
        return True
    parts = [p for p in norm.split("/") if p]
    if any(part == "uvx" or part.startswith("uvx-") for part in parts):
        return True
    is_temp = norm.startswith(("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/"))
    if is_temp and any(part in {"uv", "uv-cache"} or part.startswith(("uv-", "uvx-")) for part in parts):
        return True
    return False


def resolve_hook_binary() -> str:
    """Locate the installed ``tacit-hook`` executable without resolving venv symlinks."""
    found = shutil.which("tacit-hook")
    if found:
        return os.path.abspath(found)
    exe_dir = Path(os.path.abspath(sys.executable)).parent
    for name in ("tacit-hook", "tacit-hook.exe"):
        candidate = exe_dir / name
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def _read_json_file(path: Path) -> tuple[dict[str, Any], bool, str]:
    """Return (data, existed, error_message)."""
    if not path.exists():
        return {}, False, ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {}, True, f"Invalid JSON in {path}: {exc}"
    if not isinstance(raw, dict):
        return {}, True, f"Expected JSON object in {path}"
    return raw, True, ""


def _backup_file(path: Path) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bak_path = path.with_name(f"{path.name}.tacit-bak-{ts}")
    counter = 1
    while bak_path.exists():
        bak_path = path.with_name(f"{path.name}.tacit-bak-{ts}-{counter}")
        counter += 1
    shutil.copy2(path, bak_path)
    return str(bak_path)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _target_agents(agent: str) -> list[str]:
    clean = (agent or "claude").strip().lower()
    if clean not in _VALID_AGENTS:
        raise ValueError(f"Unsupported agent {agent!r}; expected 'claude', 'codex', or 'all'.")
    return ["claude", "codex"] if clean == "all" else [clean]


def _agent_path(
    name: str,
    claude_settings_path: Path | str | None,
    codex_hooks_path: Path | str | None,
) -> Path:
    if name == "claude":
        return Path(claude_settings_path).expanduser().resolve() if claude_settings_path else claude_fmt.default_settings_path()
    return Path(codex_hooks_path).expanduser().resolve() if codex_hooks_path else codex_fmt.default_hooks_path()


def install_hooks(
    agent: str = "claude",
    events: Sequence[str] = ("session", "prompt"),
    dry_run: bool = False,
    claude_settings_path: Path | str | None = None,
    codex_hooks_path: Path | str | None = None,
    hook_binary: str | None = None,
) -> dict[str, Any]:
    """Idempotently install ``tacit-hook`` entries into Claude Code and/or Codex configs."""
    targets_list = _target_agents(agent)
    normalized_events = claude_fmt.normalize_events(events)

    explicit_binary = (hook_binary or "").strip()
    if explicit_binary:
        binary = explicit_binary
    else:
        if is_ephemeral_uvx_path(sys.executable):
            raise RuntimeError(
                f"Refusing to install hooks from ephemeral uvx environment ({sys.executable}). "
                "Install persistently (e.g., `uv tool install tacit-os` or `pipx install tacit-os`) "
                "or pass hook_binary explicitly."
            )
        binary = resolve_hook_binary()
        if not binary:
            raise RuntimeError(
                "Could not locate `tacit-hook` binary on PATH or next to the current Python executable."
            )
        if is_ephemeral_uvx_path(binary):
            raise RuntimeError(
                f"Refusing to install hooks pointing at ephemeral uvx path ({binary}). "
                "Install persistently (e.g., `uv tool install tacit-os` or `pipx install tacit-os`) "
                "or pass hook_binary explicitly."
            )

    results: dict[str, dict[str, Any]] = {}
    for name in targets_list:
        cfg_path = _agent_path(name, claude_settings_path, codex_hooks_path)
        existing, existed, err = _read_json_file(cfg_path)
        if err:
            raise ValueError(err)

        if name == "claude":
            merged = claude_fmt.merge_settings(existing, binary, normalized_events)
            inspected = claude_fmt.inspect_installed(merged)
        else:
            merged = codex_fmt.merge_hooks_config(existing, binary, normalized_events)
            inspected = codex_fmt.inspect_installed(merged)

        backup_path = ""
        if not dry_run:
            if existed:
                backup_path = _backup_file(cfg_path)
            _atomic_write_json(cfg_path, merged)

        results[name] = {
            "path": str(cfg_path),
            "existed": existed,
            "written": not dry_run,
            "backup_path": backup_path,
            "installed": inspected["installed"],
            "events": inspected["events"],
            "preview": merged,
        }

    return {
        "ok": True,
        "agent": agent.strip().lower(),
        "events": normalized_events,
        "hook_binary": binary,
        "dry_run": dry_run,
        "targets": results,
    }


def uninstall_hooks(
    agent: str = "all",
    claude_settings_path: Path | str | None = None,
    codex_hooks_path: Path | str | None = None,
) -> dict[str, Any]:
    """Remove ``tacit-hook`` entries from Claude Code and/or Codex configs while keeping user hooks."""
    targets_list = _target_agents(agent)
    results: dict[str, dict[str, Any]] = {}
    for name in targets_list:
        cfg_path = _agent_path(name, claude_settings_path, codex_hooks_path)
        existing, existed, err = _read_json_file(cfg_path)
        if not existed:
            results[name] = {
                "path": str(cfg_path),
                "existed": False,
                "removed_count": 0,
                "backup_path": "",
            }
            continue
        if err:
            results[name] = {
                "path": str(cfg_path),
                "existed": True,
                "removed_count": 0,
                "backup_path": "",
                "error": err,
            }
            continue

        if name == "claude":
            updated, removed_count = claude_fmt.remove_hooks(existing)
        else:
            updated, removed_count = codex_fmt.remove_hooks(existing)

        backup_path = ""
        if removed_count > 0:
            backup_path = _backup_file(cfg_path)
            _atomic_write_json(cfg_path, updated)

        results[name] = {
            "path": str(cfg_path),
            "existed": True,
            "removed_count": removed_count,
            "backup_path": backup_path,
        }

    return {"ok": True, "agent": agent.strip().lower(), "targets": results}


def _p95(values: list[int]) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return int(ordered[idx])


def _read_db_metrics_24h(db: Any) -> tuple[int, int]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    rows: list[Any] = []
    if db is None:
        return 0, 0
    try:
        if hasattr(db, "_conn"):
            with db._conn() as conn:
                rows = conn.execute(
                    "SELECT latency_ms, decision, item_ids FROM injection_log WHERE at >= ?",
                    (cutoff,),
                ).fetchall()
        elif hasattr(db, "path"):
            db_path = Path(db.path)
            if db_path.exists():
                uri = f"file:{quote(db_path.as_posix(), safe='/:')}?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=1.0)
                try:
                    rows = conn.execute(
                        "SELECT latency_ms, decision, item_ids FROM injection_log WHERE at >= ?",
                        (cutoff,),
                    ).fetchall()
                finally:
                    conn.close()
    except Exception:
        return 0, 0

    count = 0
    latencies: list[int] = []
    for r in rows:
        latencies.append(int(r[0] or 0))
        decision = str(r[1] or "")
        item_ids_raw = str(r[2] or "[]")
        if decision in {"inject", "ask"} or item_ids_raw not in {"", "[]"}:
            count += 1
    return count, _p95(latencies)


def _count_pending_log_lines(home: Path) -> int:
    log_path = home / "hooks" / "injections.jsonl"
    if not log_path.exists():
        return 0
    try:
        with log_path.open("r", encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())
    except OSError:
        return 0


def _load_hooks_settings(tacit_home: Path, home_explicit: bool) -> dict[str, Any]:
    if not home_explicit:
        cfg = load_config()
        return {
            "config_enabled": bool(cfg.hooks.enabled),
            "collection_paused": bool(cfg.collection_paused),
            "pretool_guard": bool(cfg.hooks.pretool_guard),
            "min_score": float(cfg.hooks.min_score),
            "excluded_projects": list(cfg.hooks.excluded_projects),
        }
    cfg_path = tacit_home / "config.json"
    data, existed, err = _read_json_file(cfg_path)
    if not existed or err:
        return {
            "config_enabled": True,
            "collection_paused": False,
            "pretool_guard": False,
            "min_score": 0.35,
            "excluded_projects": [],
        }
    hooks_sec = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    return {
        "config_enabled": hooks_sec.get("enabled", True) is not False,
        "collection_paused": data.get("collection_paused") is True,
        "pretool_guard": hooks_sec.get("pretool_guard") is True,
        "min_score": float(hooks_sec.get("min_score", 0.35)),
        "excluded_projects": list(hooks_sec.get("excluded_projects") or []),
    }


def hooks_status(
    db: Any = None,
    claude_settings_path: Path | str | None = None,
    codex_hooks_path: Path | str | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Report hook installation state, kill-switch status, 24h injection count, and p95 latency."""
    tacit_home = Path(home).expanduser().resolve() if home else get_tacit_home()
    settings = _load_hooks_settings(tacit_home, home is not None)
    disabled_file = (tacit_home / "hooks" / "disabled").exists()

    agents: dict[str, dict[str, Any]] = {}
    for name in ("claude", "codex"):
        cfg_path = _agent_path(name, claude_settings_path, codex_hooks_path)
        data, existed, err = _read_json_file(cfg_path)
        if existed and not err:
            info = claude_fmt.inspect_installed(data) if name == "claude" else codex_fmt.inspect_installed(data)
        else:
            info = {"installed": False, "events": [], "commands": []}
        entry: dict[str, Any] = {
            "path": str(cfg_path),
            "existed": existed,
            **info,
        }
        if err:
            entry["error"] = err
        agents[name] = entry

    injections_24h, p95_latency_ms = _read_db_metrics_24h(db)
    binary = resolve_hook_binary()

    return {
        "enabled": bool(settings["config_enabled"] and not settings["collection_paused"] and not disabled_file),
        "config_enabled": settings["config_enabled"],
        "collection_paused": settings["collection_paused"],
        "disabled_file": disabled_file,
        "pretool_guard": settings["pretool_guard"],
        "min_score": settings["min_score"],
        "excluded_projects": settings["excluded_projects"],
        "agents": agents,
        "injections_24h": injections_24h,
        "p95_latency_ms": p95_latency_ms,
        "pending_log_lines": _count_pending_log_lines(tacit_home),
        "hook_binary": binary,
        "ephemeral_uvx": is_ephemeral_uvx_path(binary or sys.executable),
    }


def hooks_doctor(home: Path | None = None) -> dict[str, Any]:
    """Run sample payloads for all 3 hook events via ``run_hook`` and report validity & latency."""
    from tacit.hooks.entry import run_hook

    tacit_home = Path(home).expanduser().resolve() if home else get_tacit_home()
    doctor_session_id = "__tacit_doctor__"
    doctor_session_file = tacit_home / "hooks" / "sessions" / f"{doctor_session_id}.json"
    existed_session_file = doctor_session_file.exists()

    sample_payloads: list[tuple[str, dict[str, Any]]] = [
        ("session-start", {"cwd": str(tacit_home), "session_id": doctor_session_id}),
        ("prompt", {"cwd": str(tacit_home), "session_id": doctor_session_id, "prompt": "tacit hook doctor check"}),
        (
            "pretool",
            {
                "cwd": str(tacit_home),
                "session_id": doctor_session_id,
                "tool_name": "Bash",
                "tool_input": {"command": "echo tacit-doctor"},
            },
        ),
    ]

    events_report: dict[str, dict[str, Any]] = {}
    checks: list[dict[str, Any]] = []
    all_ok = True

    try:
        for ev, payload in sample_payloads:
            t0 = time.perf_counter()
            output, log_entry = run_hook(ev, payload, agent="claude", home=tacit_home, budget_ms=300.0)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            valid = True
            detail = "no output (ok)"
            if output is not None:
                try:
                    json.dumps(output, ensure_ascii=False)
                except Exception as exc:
                    valid = False
                    detail = f"non-serializable output: {exc}"
                if valid and ev == "pretool":
                    hso = output.get("hookSpecificOutput") if isinstance(output, dict) else None
                    if not isinstance(hso, dict) or hso.get("permissionDecision") == "deny":
                        valid = False
                        detail = "invalid pretool output or forbidden deny decision"
                if valid and ev != "pretool":
                    hso = output.get("hookSpecificOutput") if isinstance(output, dict) else None
                    if not isinstance(hso, dict) or "additionalContext" not in hso:
                        valid = False
                        detail = "missing hookSpecificOutput.additionalContext"
                if valid:
                    detail = f"injected ({len((log_entry or {}).get('item_ids') or [])} item(s))"

            within_budget = elapsed_ms <= 300.0
            ev_ok = valid and within_budget
            if not ev_ok:
                all_ok = False
            events_report[ev] = {
                "ok": ev_ok,
                "valid_output": valid,
                "latency_ms": elapsed_ms,
                "within_budget": within_budget,
                "detail": detail,
                "has_output": output is not None,
            }
            checks.append(
                {
                    "name": f"hook:{ev}",
                    "status": "ok" if ev_ok else "error",
                    "detail": f"{elapsed_ms:.1f}ms — {detail}",
                }
            )
    finally:
        if not existed_session_file and doctor_session_file.exists():
            doctor_session_file.unlink(missing_ok=True)

    binary = resolve_hook_binary()
    ephemeral = is_ephemeral_uvx_path(binary or sys.executable)
    return {
        "ok": all_ok,
        "home": str(tacit_home),
        "db_exists": (tacit_home / "tacit.db").exists(),
        "disabled_file": (tacit_home / "hooks" / "disabled").exists(),
        "hook_binary": binary,
        "ephemeral_uvx": ephemeral,
        "events": events_report,
        "checks": checks,
    }


def preview_injection(
    project: str = "",
    event: str = "session-start",
    prompt: str = "",
    home: Path | None = None,
) -> dict[str, Any]:
    """Dry-run preview returning the exact ``<tacit-memory>`` text without mutating session state."""
    from tacit.hooks.entry import _run_hook_impl

    tacit_home = Path(home).expanduser().resolve() if home else get_tacit_home()
    payload: dict[str, Any] = {
        "cwd": project,
        "session_id": "__tacit_preview__",
        "prompt": prompt,
    }
    if event == "pretool":
        payload["tool_name"] = "Bash"
        payload["tool_input"] = {"command": prompt}

    output, log_entry = _run_hook_impl(
        event,
        payload,
        agent="claude",
        home=tacit_home,
        budget_ms=300.0,
        persist_session=False,
    )
    context = ""
    if isinstance(output, dict):
        hso = output.get("hookSpecificOutput")
        if isinstance(hso, dict):
            context = str(hso.get("additionalContext") or hso.get("permissionDecisionReason") or "")
        elif "additionalContext" in output:
            context = str(output.get("additionalContext") or "")

    return {
        "event": event,
        "project": project,
        "matched": output is not None,
        "context": context,
        "chars": len(context),
        "item_ids": list((log_entry or {}).get("item_ids") or []),
        "latency_ms": int((log_entry or {}).get("latency_ms") or 0),
        "output": output,
        "log_entry": log_entry,
    }
