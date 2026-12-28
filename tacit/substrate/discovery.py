"""Zero-config engineering project root discovery from session cwds and workspace parents."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tacit.core.config import TacitConfig, get_repo_root, get_sources_path
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import sensitive_path

_SKIP_DIR_NAMES = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "references",
    "artifacts",
    "chrome-profile",
    ".pytest_cache",
    ".mypy_cache",
    ".work",
    "vendor",
    "gopath",
    "toolchain",
}

_ROOT_MARKERS = (".git", "pyproject.toml", "package.json", "harbor-jobs", "harbor-review")


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(str(tmp), str(path))
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _is_excluded(candidate: Path, *, repo_root: Path, exclude_self: bool, obsidian_paths: set[Path]) -> bool:
    if sensitive_path(candidate):
        return True
    norm = str(candidate).replace("\\", "/")
    if any(seg in norm for seg in ("/.gemini/", "/.codex/", "/.claude/", "/.dsh/", "/.zcode/", "/.tacit/")):
        return True
    if "obsidian_vaults" in norm:
        return True
    try:
        resolved = candidate.resolve()
    except OSError:
        return True
    if exclude_self and (resolved == repo_root or resolved.is_relative_to(repo_root)):
        return True
    for obs in obsidian_paths:
        if resolved == obs or resolved.is_relative_to(obs):
            return True
    return False


def _has_project_marker(directory: Path) -> bool:
    return any((directory / marker).exists() for marker in _ROOT_MARKERS)


def _infer_enclosing_root(raw_cwd: str, home: Path, parent_paths: list[Path]) -> Path | None:
    if not raw_cwd or not raw_cwd.startswith("/"):
        return None
    path = Path(raw_cwd).expanduser()
    if path.is_file() or not path.exists():
        path = path.parent
    if not path.exists() or not path.is_dir():
        return None
    try:
        current = path.resolve()
        home_res = home.resolve()
    except OSError:
        return None
    if current == home_res:
        return None

    # First check if inside one of workspace_parents → snap to direct project child.
    for parent in parent_paths:
        try:
            if current == parent:
                return parent if _has_project_marker(parent) else None
            if current.is_relative_to(parent):
                rel = current.relative_to(parent)
                if rel.parts:
                    child = parent / rel.parts[0]
                    if child.is_dir():
                        return child
        except OSError:
            continue

    # Otherwise walk up at most 4 levels searching for a repo/project marker.
    probe = current
    for _ in range(4):
        if probe == home_res or probe.parent == probe:
            break
        if _has_project_marker(probe):
            return probe
        probe = probe.parent
    return None


def discover_project_roots(
    cfg: TacitConfig,
    session_events: list[TraceEvent],
    home: Path | None = None,
    *,
    repo_root: Path | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Auto-discover active project roots from session cwds + workspace parents."""
    home_dir = (home if home is not None else Path.home()).expanduser()
    self_repo = (repo_root if repo_root is not None else get_repo_root()).resolve()
    obsidian_paths = {Path(v).expanduser().resolve() for v in cfg.obsidian_vaults if v.strip()}

    parent_paths: list[Path] = []
    for raw_parent in cfg.workspace_parents:
        p = Path(raw_parent).expanduser()
        if p.exists() and p.is_dir() and not p.is_symlink() and not sensitive_path(p):
            try:
                parent_paths.append(p.resolve())
            except OSError:
                continue

    configured_roots: list[str] = []
    active_set: dict[str, str] = {}  # resolved_path -> source_reason

    def _register(candidate: Path, reason: str) -> None:
        try:
            resolved = candidate.resolve()
        except OSError:
            return
        if not resolved.exists() or not resolved.is_dir():
            return
        if _is_excluded(resolved, repo_root=self_repo, exclude_self=cfg.exclude_self_repo, obsidian_paths=obsidian_paths):
            return
        key = str(resolved)
        if key not in active_set:
            active_set[key] = reason

    for raw in cfg.project_roots:
        p = Path(raw).expanduser()
        if p.exists() and p.is_dir():
            configured_roots.append(str(p.resolve()))
            _register(p, "configured")

    # Scan workspace_parents up to depth 2 for project/Git repos.
    for parent in parent_paths:
        if _has_project_marker(parent):
            _register(parent, "workspace_parent")
        parent_depth = len(parent.parts)
        for cur_str, dirnames, _files in os.walk(parent, followlinks=False):
            cur = Path(cur_str)
            depth = len(cur.parts) - parent_depth
            if depth >= 1 and _has_project_marker(cur):
                _register(cur, "workspace_scan")
                # Do not descend into sub-packages of an already discovered repo unless depth == 1
                if depth >= 2:
                    dirnames[:] = []
                    continue
            if depth >= 2:
                dirnames[:] = []
                continue
            dirnames[:] = [
                d
                for d in sorted(dirnames)
                if d not in _SKIP_DIR_NAMES
                and not d.startswith(".")
                and not (cur / d).is_symlink()
                and not sensitive_path(cur / d)
            ]

    # Infer active project roots straight from session cwds (zero-config new repo onboarding).
    for ev in session_events:
        if not ev.cwd:
            continue
        inferred = _infer_enclosing_root(ev.cwd, home_dir, parent_paths)
        if inferred is not None:
            _register(inferred, "session_cwd")

    active_roots = sorted(active_set.keys())
    auto_discovered = sorted(k for k, v in active_set.items() if v != "configured")
    payload: dict[str, Any] = {
        "schema": "TacitSourcesV2",
        "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "active_roots": active_roots,
        "configured_roots": sorted(set(configured_roots)),
        "auto_discovered_roots": auto_discovered,
        "reasons": {k: active_set[k] for k in active_roots},
        "workspace_parents": [str(p) for p in parent_paths],
        "exclude_self_repo": cfg.exclude_self_repo,
    }
    if persist:
        _write_private_json(get_sources_path(), payload)
    return payload
