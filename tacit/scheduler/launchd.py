"""Safe, non-destructive macOS launchd plist preview generator and environment diagnostics."""

from __future__ import annotations

import os
import platform
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from tacit.core.config import (
    TacitConfig,
    get_db_path,
    get_repo_root,
    get_tacit_home,
    load_config,
    resolve_runtime_api_key,
)
from tacit.core.db import TacitDB

DEFAULT_LAUNCHD_LABEL = "io.tacit.nightly-refinery"
MIN_PYTHON_VERSION = (3, 11)

AI_SOURCE_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("agy_brain", "Antigravity Brain", "~/.gemini/antigravity/brain", "dir"),
    ("codex", "Codex CLI", "~/.codex", "dir"),
    ("claude_projects", "Claude Code Projects", "~/.claude/projects", "dir"),
    ("dsh_sessions", "DSH Sessions", "~/.dsh/sessions", "dir"),
    ("zcode_sqlite", "ZCode SQLite DB", "~/.zcode/cli/db/db.sqlite", "file"),
)

_COUNT_TABLES: tuple[tuple[str, str], ...] = (
    ("trace_events", "events"),
    ("intent_episodes", "episodes"),
    ("project_threads", "threads"),
    ("proposals", "proposals"),
    ("council_runs", "runs"),
    ("taste_rules", "taste_rules"),
)


def _normalize_path_preserve_symlinks(raw: str) -> str:
    """Expand `~` and make absolute without resolving virtualenv Python symlinks."""
    return os.path.abspath(os.path.expanduser(raw.strip()))


def generate_launchd_plist(
    python_exe: str | None = None,
    hour: int = 22,
    minute: int = 0,
    label: str = DEFAULT_LAUNCHD_LABEL,
    tacit_home: str | None = None,
    mode: str = "folio",
) -> str:
    """Generate a valid macOS launchd XML plist preview for nightly `tacit nightly` (or legacy council refine).

    This is a pure function: it never creates directories or writes to `~/Library/LaunchAgents`.
    """
    if isinstance(hour, bool) or not isinstance(hour, int) or not (0 <= hour <= 23):
        raise ValueError(f"hour must be an integer between 0 and 23, got {hour!r}")
    if isinstance(minute, bool) or not isinstance(minute, int) or not (0 <= minute <= 59):
        raise ValueError(f"minute must be an integer between 0 and 59, got {minute!r}")

    clean_label = (label or "").strip()
    if not clean_label or any(ch.isspace() or ch in {"/", "\\"} for ch in clean_label):
        raise ValueError(f"label must be a non-empty reverse-DNS identifier, got {label!r}")

    exe = (
        _normalize_path_preserve_symlinks(python_exe)
        if python_exe and python_exe.strip()
        else sys.executable
    )
    home_path = (
        Path(_normalize_path_preserve_symlinks(tacit_home))
        if tacit_home and tacit_home.strip()
        else get_tacit_home()
    )
    logs_dir = home_path / "logs"

    path_entries = list(
        dict.fromkeys(
            [
                os.path.dirname(exe),
                "/opt/homebrew/bin",
                "/usr/local/bin",
                "/usr/bin",
                "/bin",
            ]
        )
    )

    prog_args = (
        [exe, "-m", "tacit.cli", "refine", "--days", "1"]
        if mode == "council"
        else [exe, "-m", "tacit.cli", "nightly"]
    )

    payload: dict[str, Any] = {
        "Label": clean_label,
        "ProgramArguments": prog_args,
        "WorkingDirectory": str(get_repo_root()),
        "EnvironmentVariables": {
            "TACIT_HOME": str(home_path),
            "PATH": ":".join(entry for entry in path_entries if entry),
            "PYTHONUNBUFFERED": "1",
        },
        "StartCalendarInterval": {
            "Hour": hour,
            "Minute": minute,
        },
        "RunAtLoad": False,
        "StandardOutPath": str(logs_dir / "nightly-refinery.out.log"),
        "StandardErrorPath": str(logs_dir / "nightly-refinery.err.log"),
        "ProcessType": "Background",
        "LowPriorityIO": True,
    }
    return plistlib.dumps(payload, sort_keys=False).decode("utf-8")


def _probe_binary(
    binary_name: str,
    version_args: tuple[str, ...] = (),
    *,
    timeout_seconds: float = 2.0,
) -> dict[str, Any]:
    """Check binary availability and optionally read a local version string (no network calls)."""
    found_path = shutil.which(binary_name) or ""
    if not found_path:
        return {"found": False, "path": "", "version": ""}

    version = ""
    if version_args:
        try:
            proc = subprocess.run(
                [found_path, *version_args],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            if proc.returncode == 0:
                combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
                for line in combined.splitlines():
                    stripped = line.strip()
                    if stripped:
                        version = stripped[:120]
                        break
        except (OSError, subprocess.SubprocessError):
            version = ""

    return {"found": True, "path": found_path, "version": version}


def _format_bytes(size_bytes: int) -> str:
    value = float(max(0, size_bytes))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size_bytes} B"


def _inspect_database_readonly(db_path: Path) -> dict[str, Any]:
    """Inspect SQLite file size and row counts strictly read-only without mutating disk state."""
    info: dict[str, Any] = {
        "exists": False,
        "path": str(db_path),
        "size_bytes": 0,
        "wal_size_bytes": 0,
        "counts": {alias: 0 for _, alias in _COUNT_TABLES},
        "proposal_statuses": {
            "inbox": 0,
            "accepted": 0,
            "dismissed": 0,
            "intercepted": 0,
        },
        "error": "",
    }
    if not db_path.is_file():
        return info

    info["exists"] = True
    try:
        info["size_bytes"] = int(db_path.stat().st_size)
        wal_path = Path(f"{db_path}-wal")
        if wal_path.is_file():
            info["wal_size_bytes"] = int(wal_path.stat().st_size)
    except OSError as exc:
        info["error"] = f"stat failed: {exc}"
        return info

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        for table_name, alias in _COUNT_TABLES:
            if table_name in tables:
                row = conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()
                info["counts"][alias] = int(row[0]) if row else 0
        if "proposals" in tables:
            for status, count in conn.execute(
                "SELECT status, COUNT(*) FROM proposals GROUP BY status"
            ).fetchall():
                info["proposal_statuses"][str(status)] = int(count)
    except sqlite3.Error as exc:
        info["error"] = f"sqlite read-only inspection failed: {exc}"
    finally:
        if conn is not None:
            conn.close()

    return info


def _make_check(
    check_id: str,
    name: str,
    status: str,
    required: bool,
    detail: str,
    value: Any,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "name": name,
        "status": status,
        "required": required,
        "detail": detail,
        "value": value,
    }


def diagnose_environment(
    db: TacitDB | None = None,
    config: TacitConfig | None = None,
) -> dict[str, Any]:
    """Run read-only environment diagnostics for Tacit and nightly launchd scheduling.

    Never writes files, never triggers network calls, and never exposes API keys or secrets.
    """
    cfg = config if config is not None else load_config()
    db_path = db.path if db is not None else get_db_path()
    repo_root = get_repo_root()
    checks: list[dict[str, Any]] = []

    # 1. Python version
    py_ver = platform.python_version()
    py_ok = sys.version_info[:2] >= MIN_PYTHON_VERSION
    min_py_str = f"{MIN_PYTHON_VERSION[0]}.{MIN_PYTHON_VERSION[1]}"
    checks.append(
        _make_check(
            "python_version",
            "Python Version",
            "ok" if py_ok else "error",
            True,
            f"Python {py_ver} ({'meets' if py_ok else 'below'} >= {min_py_str})",
            {
                "version": py_ver,
                "executable": sys.executable,
                "minimum": min_py_str,
            },
        )
    )

    # 2. zstd binary
    zstd_info = _probe_binary("zstd", ("--version",))
    checks.append(
        _make_check(
            "zstd",
            "zstd Binary",
            "ok" if zstd_info["found"] else "warn",
            False,
            (
                zstd_info["version"] or zstd_info["path"]
                if zstd_info["found"]
                else "Not found in PATH (optional, used for compressed trace archives)"
            ),
            zstd_info,
        )
    )

    # 3. git binary
    git_info = _probe_binary("git", ("--version",))
    checks.append(
        _make_check(
            "git",
            "git Binary",
            "ok" if git_info["found"] else "warn",
            False,
            (
                git_info["version"] or git_info["path"]
                if git_info["found"]
                else "Not found in PATH (optional, needed for git commit history collector)"
            ),
            git_info,
        )
    )

    # 4. lark-cli binary (local version/presence only; no network calls)
    lark_info = _probe_binary("lark-cli", ("--version",))
    if lark_info["found"]:
        lark_detail = lark_info["version"] or f"Present at {lark_info['path']}"
        lark_detail += f" (enable_lark_cli={str(bool(cfg.enable_lark_cli)).lower()}, no network check)"
    else:
        lark_detail = (
            "Not found in PATH "
            f"(optional; enable_lark_cli={str(bool(cfg.enable_lark_cli)).lower()}, no network check)"
        )
    checks.append(
        _make_check(
            "lark_cli",
            "lark-cli Binary",
            "ok" if lark_info["found"] else "warn",
            False,
            lark_detail,
            {**lark_info, "enabled_in_config": bool(cfg.enable_lark_cli)},
        )
    )

    # 5. osascript binary (presence only; never executed)
    if sys.platform != "darwin":
        checks.append(
            _make_check(
                "osascript",
                "osascript Binary",
                "ok",
                False,
                "Skipped on non-macOS platform (optional macOS focus probe)",
                {"found": False, "path": "", "version": "", "platform": sys.platform},
            )
        )
    else:
        osascript_info = _probe_binary("osascript")
        checks.append(
            _make_check(
                "osascript",
                "osascript Binary",
                "ok" if osascript_info["found"] else "warn",
                False,
                (
                    f"Present at {osascript_info['path']} (optional, used for macOS focus probe)"
                    if osascript_info["found"]
                    else "Not found in PATH (optional, macOS focus probe unavailable)"
                ),
                osascript_info,
            )
        )

    # 6. Built frontend status (prefer packaged tacit/_web_dist/)
    packaged_index = Path(__file__).resolve().parents[1] / "_web_dist" / "index.html"
    fallback_index = repo_root / "web" / "dist" / "index.html"
    web_index = packaged_index if packaged_index.is_file() else fallback_index
    web_built = web_index.is_file()
    checks.append(
        _make_check(
            "web_dist",
            "Web UI Build",
            "ok" if web_built else "warn",
            False,
            (
                f"Built at {web_index}"
                if web_built
                else f"Missing {packaged_index} (API still runs; run frontend build for bundled SPA)"
            ),
            {"built": web_built, "path": str(web_index)},
        )
    )

    # 7. Existing project roots count
    configured_roots = list(cfg.project_roots)
    existing_roots_count = sum(1 for root in configured_roots if Path(root).expanduser().exists())
    checks.append(
        _make_check(
            "project_roots",
            "Project Roots",
            "ok" if existing_roots_count > 0 else "warn",
            False,
            f"{existing_roots_count}/{len(configured_roots)} configured project roots exist on disk",
            {"existing": existing_roots_count, "configured": len(configured_roots)},
        )
    )

    # 8. Existing Obsidian vaults count (Option B standalone mode is healthy with 0 vaults)
    configured_vaults = list(cfg.obsidian_vaults)
    existing_vaults_count = sum(
        1 for vault in configured_vaults if Path(vault).expanduser().exists()
    )
    if len(configured_vaults) == 0:
        vault_status = "ok"
        vault_detail = "Standalone ~/.tacit substrate active (0 external Obsidian vaults coupled)"
    elif existing_vaults_count > 0:
        vault_status = "ok"
        vault_detail = f"{existing_vaults_count}/{len(configured_vaults)} configured Obsidian vaults exist on disk"
    else:
        vault_status = "warn"
        vault_detail = f"0/{len(configured_vaults)} configured Obsidian vaults exist on disk"
    checks.append(
        _make_check(
            "obsidian_vaults",
            "Obsidian Vaults",
            vault_status,
            False,
            vault_detail,
            {"existing": existing_vaults_count, "configured": len(configured_vaults)},
        )
    )

    # 9. AI data source directory/file presence (metadata only; never read contents)
    ai_sources: list[dict[str, Any]] = []
    found_sources = 0
    for source_id, display_name, raw_path, kind in AI_SOURCE_SPECS:
        expanded = Path(raw_path).expanduser()
        exists = expanded.is_dir() if kind == "dir" else expanded.is_file()
        if exists:
            found_sources += 1
        ai_sources.append(
            {
                "id": source_id,
                "name": display_name,
                "path": raw_path,
                "kind": kind,
                "exists": exists,
            }
        )
    checks.append(
        _make_check(
            "ai_sources",
            "AI Data Sources",
            "ok" if found_sources > 0 else "warn",
            False,
            f"{found_sources}/{len(ai_sources)} read-only AI trace sources present",
            {"found": found_sources, "total": len(ai_sources), "sources": ai_sources},
        )
    )

    # 10. Database size and counts (strictly read-only)
    db_info = _inspect_database_readonly(db_path)
    if db_info["error"]:
        db_status = "error"
        db_detail = db_info["error"]
    elif not db_info["exists"]:
        db_status = "warn"
        db_detail = f"Database not initialized yet at {db_info['path']}"
    else:
        db_status = "ok"
        counts = db_info["counts"]
        db_detail = (
            f"{_format_bytes(db_info['size_bytes'])} "
            f"(WAL {_format_bytes(db_info['wal_size_bytes'])}) · "
            f"events={counts['events']}, episodes={counts['episodes']}, "
            f"threads={counts['threads']}, proposals={counts['proposals']}, "
            f"runs={counts['runs']}, taste_rules={counts['taste_rules']}"
        )
    checks.append(
        _make_check(
            "database",
            "Local SQLite Database",
            db_status,
            False,
            db_detail,
            db_info,
        )
    )

    # 11. Gateway key configured boolean (never exposes key value or masked characters)
    resolved_key, key_source = resolve_runtime_api_key(cfg)
    gateway_key_configured = bool(resolved_key)
    provider = cfg.gateway.provider
    gw_status = (
        "ok"
        if gateway_key_configured or provider in {"local_cli", "offline"}
        else "warn"
    )
    gw_detail = (
        f"provider={provider}, key_configured={str(gateway_key_configured).lower()} ({key_source})"
        if gw_status == "ok"
        else f"provider={provider}, key_configured=false (Folio compilation requires API key)"
    )
    checks.append(
        _make_check(
            "gateway_key",
            "Gateway Key",
            gw_status,
            False,
            gw_detail,
            {"provider": provider, "configured": gateway_key_configured, "source": key_source},
        )
    )

    # 12. Non-collision note with daily-work-records
    tacit_plist_path = Path("~/Library/LaunchAgents").expanduser() / f"{DEFAULT_LAUNCHD_LABEL}.plist"
    tacit_plist_exists = tacit_plist_path.exists()
    checks.append(
        _make_check(
            "daily_work_records_isolation",
            "Scheduler Isolation (daily-work-records)",
            "ok",
            False,
            (
                f"Isolated label '{DEFAULT_LAUNCHD_LABEL}' with separate state/logs under "
                f"TACIT_HOME; does not modify or collide with daily-work-records jobs or vaults. "
                f"LaunchAgent plist currently {'installed' if tacit_plist_exists else 'not installed'} "
                f"(preview generator is read-only)."
            ),
            {
                "label": DEFAULT_LAUNCHD_LABEL,
                "plist_installed": tacit_plist_exists,
                "collides_with_daily_work_records": False,
                "non_destructive_note": (
                    "Tacit uses its own launchd label (io.tacit.nightly-refinery) and "
                    "TACIT_HOME logs/database, leaving daily-work-records completely untouched."
                ),
            },
        )
    )

    ok_count = sum(1 for c in checks if c["status"] == "ok")
    warn_count = sum(1 for c in checks if c["status"] == "warn")
    error_count = sum(1 for c in checks if c["status"] == "error")
    ready = error_count == 0

    summary = (
        f"{'Ready' if ready else 'Not ready'} — "
        f"{ok_count} ok, {warn_count} warnings, {error_count} errors "
        f"(Python {py_ver}; {found_sources}/{len(ai_sources)} AI sources; "
        f"{db_info['counts']['events']} events; "
        f"gateway key {'configured' if gateway_key_configured else 'not configured'})."
    )

    return {
        "checks": checks,
        "ready": ready,
        "summary": summary,
    }


__all__ = [
    "DEFAULT_LAUNCHD_LABEL",
    "generate_launchd_plist",
    "diagnose_environment",
]
