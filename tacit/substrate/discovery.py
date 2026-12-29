"""Zero-config engineering project root discovery from session cwds and workspace parents."""

from __future__ import annotations

import configparser
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from tacit.core.config import ENV_API_KEY_CANDIDATES, TacitConfig, get_repo_root, get_sources_path
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import sensitive_path

COMMON_DEV_PARENTS: tuple[str, ...] = (
    "~/Projects",
    "~/Documents/Projects",
    "~/Documents/mvp",
    "~/GitHub",
    "~/Repos",
    "~/repos",
    "~/src",
    "~/work",
    "~/workspace",
    "~/code",
    "~/dev",
    "~/Desktop",
)

_LOCAL_CLI_SPECS: tuple[tuple[str, str], ...] = (
    ("claude", "Claude Code CLI"),
    ("codex", "Codex CLI"),
    ("gemini", "Gemini CLI"),
)

_ENV_LLM_SPECS: dict[str, tuple[str, str, str, str]] = {
    "ANTHROPIC_API_KEY": (
        "Anthropic Claude (ENV)",
        "anthropic_native",
        "https://api.anthropic.com",
        "claude-sonnet-4-20250514",
    ),
    "GEMINI_API_KEY": (
        "Gemini (ENV)",
        "gemini_native",
        "https://generativelanguage.googleapis.com/v1beta",
        "gemini-2.5-flash",
    ),
    "DEEPSEEK_API_KEY": (
        "DeepSeek (ENV)",
        "openai_compatible",
        "https://api.deepseek.com/v1",
        "deepseek-chat",
    ),
    "OPENAI_API_KEY": (
        "OpenAI (ENV)",
        "openai_compatible",
        "https://api.openai.com/v1",
        "gpt-4o-mini",
    ),
    "TACIT_API_KEY": (
        "Tacit API Key (ENV)",
        "openai_compatible",
        "https://api.openai.com/v1",
        "gpt-4o-mini",
    ),
}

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


def _is_windows_abs_str(raw_cwd: str) -> bool:
    return len(raw_cwd) >= 3 and raw_cwd[0].isalpha() and raw_cwd[1] == ":" and raw_cwd[2] in ("\\", "/")


def _is_abs_path_str(raw_cwd: str) -> bool:
    if not raw_cwd:
        return False
    if Path(raw_cwd).expanduser().is_absolute():
        return True
    return _is_windows_abs_str(raw_cwd)


def _expand_for_home(raw: str, home_dir: Path) -> Path:
    text = (raw or "").strip()
    if text == "~":
        return home_dir
    if text.startswith("~/") or text.startswith("~\\"):
        return home_dir / text[2:]
    return Path(text).expanduser()


def _infer_enclosing_root(raw_cwd: str, home: Path, parent_paths: list[Path]) -> Path | None:
    if not _is_abs_path_str(raw_cwd):
        return None
    path = Path(raw_cwd).expanduser()
    # A Windows drive-letter path on POSIX is not native-absolute; avoid resolving .parent to CWD.
    if not path.is_absolute():
        return None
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


def _read_git_identity(home: Path | None, home_dir: Path) -> dict[str, str]:
    """Read git user.name/email from global config or from an isolated home's .gitconfig."""
    if home is None:
        name = ""
        email = ""
        for field in ("user.name", "user.email"):
            try:
                proc = subprocess.run(
                    ["git", "config", "--global", "--get", field],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if proc.returncode == 0:
                val = (proc.stdout or "").strip()
                if field == "user.name":
                    name = val
                else:
                    email = val
        return {"name": name, "email": email}

    gitconfig = home_dir / ".gitconfig"
    if not gitconfig.is_file() or gitconfig.is_symlink():
        return {"name": "", "email": ""}
    try:
        raw = gitconfig.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"name": "", "email": ""}

    # configparser rejects leading whitespace unless lines are stripped safely.
    normalized = "\n".join(line.lstrip() for line in raw.splitlines())
    parser = configparser.ConfigParser(interpolation=None, strict=False, inline_comment_prefixes=("#", ";"))
    try:
        parser.read_string(normalized)
        if parser.has_section("user"):
            return {
                "name": parser.get("user", "name", fallback="").strip().strip('"'),
                "email": parser.get("user", "email", fallback="").strip().strip('"'),
            }
    except configparser.Error:
        pass

    in_user = False
    name = ""
    email = ""
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            in_user = stripped[1:-1].strip().lower() == "user"
            continue
        if in_user and "=" in stripped:
            k, v = stripped.split("=", 1)
            key = k.strip().lower()
            val = v.strip().strip('"')
            if key == "name" and not name:
                name = val
            elif key == "email" and not email:
                email = val
    return {"name": name, "email": email}


def _scan_parent_repos(
    parent: Path,
    *,
    repo_root: Path,
    exclude_self: bool,
    obsidian_paths: set[Path],
) -> list[str]:
    """Count direct or depth<=2 project/git repos under one workspace parent."""
    found: dict[str, str] = {}
    parent_depth = len(parent.parts)
    for cur_str, dirnames, _files in os.walk(parent, followlinks=False):
        cur = Path(cur_str)
        depth = len(cur.parts) - parent_depth
        if depth >= 1 and _has_project_marker(cur):
            if not _is_excluded(cur, repo_root=repo_root, exclude_self=exclude_self, obsidian_paths=obsidian_paths):
                try:
                    found[str(cur.resolve())] = cur.name
                except OSError:
                    pass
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
    if not found and _has_project_marker(parent):
        if not _is_excluded(parent, repo_root=repo_root, exclude_self=exclude_self, obsidian_paths=obsidian_paths):
            found[str(parent)] = parent.name
    return sorted(found.values(), key=str.lower)


def _probe_local_http_llms() -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    # Ollama
    try:
        resp = httpx.get("http://127.0.0.1:11434/api/tags", timeout=0.35)
        if resp.status_code == 200:
            data = resp.json()
            model_name = "qwen2.5-coder:7b"
            models = data.get("models") if isinstance(data, dict) else None
            if isinstance(models, list):
                for item in models:
                    if isinstance(item, dict):
                        cand = str(item.get("name") or item.get("model") or "").strip()
                        if cand:
                            model_name = cand
                            break
            candidates.append(
                {
                    "id": "local:ollama",
                    "label": "Ollama 本地模型",
                    "provider": "openai_compatible",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "model_folio": model_name,
                    "local_cli_command": "",
                    "ready": True,
                    "source_note": "检测到本机 Ollama 服务（免填 Key）",
                }
            )
    except Exception:
        pass

    # LM Studio
    try:
        resp = httpx.get("http://127.0.0.1:1234/v1/models", timeout=0.35)
        if resp.status_code == 200:
            data = resp.json()
            model_id = "local-model"
            models = data.get("data") if isinstance(data, dict) else None
            if isinstance(models, list):
                for item in models:
                    if isinstance(item, dict):
                        cand = str(item.get("id") or "").strip()
                        if cand:
                            model_id = cand
                            break
            candidates.append(
                {
                    "id": "local:lmstudio",
                    "label": "LM Studio 本地模型",
                    "provider": "openai_compatible",
                    "base_url": "http://127.0.0.1:1234/v1",
                    "model_folio": model_id,
                    "local_cli_command": "",
                    "ready": True,
                    "source_note": "检测到本机 LM Studio 服务（免填 Key）",
                }
            )
    except Exception:
        pass

    return candidates


def detect_onboarding_environment(
    cfg: TacitConfig,
    home: Path | None = None,
    *,
    repo_root: Path | None = None,
    probe_local_http: bool = True,
) -> dict[str, Any]:
    """Probe local workspaces, git identity, dev tools, and zero-key LLM options for first-run setup."""
    home_dir = (home if home is not None else Path.home()).expanduser()
    self_repo = (repo_root if repo_root is not None else get_repo_root()).resolve()
    obsidian_paths = {Path(v).expanduser().resolve() for v in cfg.obsidian_vaults if v.strip()}

    workspace_candidates: list[dict[str, Any]] = []
    seen_parents: set[str] = set()
    for raw_parent in dict.fromkeys([*cfg.workspace_parents, *COMMON_DEV_PARENTS]):
        if not raw_parent or not raw_parent.strip():
            continue
        candidate = _expand_for_home(raw_parent, home_dir)
        if not candidate.exists() or not candidate.is_dir() or candidate.is_symlink() or sensitive_path(candidate):
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        key = str(resolved)
        if key in seen_parents:
            continue
        seen_parents.add(key)
        repo_names = _scan_parent_repos(
            resolved,
            repo_root=self_repo,
            exclude_self=cfg.exclude_self_repo,
            obsidian_paths=obsidian_paths,
        )
        cnt = len(repo_names)
        workspace_candidates.append(
            {
                "path": key,
                "repo_count": cnt,
                "sample_repos": repo_names[:5],
                "recommended": cnt > 0,
            }
        )
    workspace_candidates.sort(key=lambda item: (not item["recommended"], -item["repo_count"], item["path"]))

    git_identity = _read_git_identity(home, home_dir)

    cursor_roots = [
        home_dir / "Library" / "Application Support" / "Cursor" / "User" / "workspaceStorage",
        home_dir / ".config" / "Cursor" / "User" / "workspaceStorage",
    ]
    if home is None:
        appdata = os.environ.get("APPDATA")
        if appdata:
            cursor_roots.append(Path(appdata) / "Cursor" / "User" / "workspaceStorage")
    cursor_detected = any(p.is_dir() and not p.is_symlink() for p in cursor_roots)

    git_detected = shutil.which("git") is not None
    claude_detected = (home_dir / ".claude" / "projects").is_dir()
    codex_detected = (home_dir / ".codex").is_dir()
    agy_detected = (home_dir / ".gemini" / "antigravity" / "brain").is_dir()
    gh_detected = shutil.which("gh") is not None

    detected_tools: list[dict[str, Any]] = [
        {
            "id": "git",
            "label": "Git 提交记录",
            "detected": git_detected,
            "kind": "builtin",
            "template_id": "",
            "detail": "已找到 git CLI" if git_detected else "未在 PATH 找到 git",
            "recommended": git_detected,
        },
        {
            "id": "claude_code",
            "label": "Claude Code",
            "detected": claude_detected,
            "kind": "builtin",
            "template_id": "",
            "detail": "检测到 ~/.claude/projects" if claude_detected else "未检测到本机会话目录",
            "recommended": claude_detected,
        },
        {
            "id": "codex",
            "label": "Codex",
            "detected": codex_detected,
            "kind": "builtin",
            "template_id": "",
            "detail": "检测到 ~/.codex" if codex_detected else "未检测到本机会话目录",
            "recommended": codex_detected,
        },
        {
            "id": "agy",
            "label": "Antigravity (AGY)",
            "detected": agy_detected,
            "kind": "builtin",
            "template_id": "",
            "detail": "检测到 ~/.gemini/antigravity/brain" if agy_detected else "未检测到本机会话目录",
            "recommended": agy_detected,
        },
        {
            "id": "cursor",
            "label": "Cursor",
            "detected": cursor_detected,
            "kind": "plugin_template",
            "template_id": "cursor_sessions",
            "detail": "检测到 Cursor 工作区会话库，可一键启用只读插件" if cursor_detected else "未检测到 Cursor 会话库",
            "recommended": cursor_detected,
        },
        {
            "id": "github_gh",
            "label": "GitHub CLI (gh)",
            "detected": gh_detected,
            "kind": "plugin_template",
            "template_id": "github_activity",
            "detail": "已找到 gh CLI，可一键启用 PR/Issue 只读插件" if gh_detected else "未在 PATH 找到 gh",
            "recommended": gh_detected,
        },
    ]

    llm_candidates: list[dict[str, Any]] = []
    for cmd, label in _LOCAL_CLI_SPECS:
        ready = shutil.which(cmd) is not None
        llm_candidates.append(
            {
                "id": f"cli:{cmd}",
                "label": label,
                "provider": "local_cli",
                "base_url": "",
                "model_folio": f"cli:{cmd}",
                "local_cli_command": cmd,
                "ready": ready,
                "source_note": "复用本机已登录 CLI（免填 Key）",
            }
        )

    for env_name in ENV_API_KEY_CANDIDATES:
        env_val = (os.environ.get(env_name) or "").strip()
        if not env_val:
            continue
        spec = _ENV_LLM_SPECS.get(env_name)
        if spec is None:
            continue
        label, provider, base_url, model_folio = spec
        llm_candidates.append(
            {
                "id": f"env:{env_name}",
                "label": label,
                "provider": provider,
                "base_url": base_url,
                "model_folio": model_folio,
                "local_cli_command": "",
                "ready": True,
                "source_note": f"读取环境变量 {env_name}（不会写入磁盘）",
            }
        )

    if probe_local_http:
        llm_candidates.extend(_probe_local_http_llms())

    recommended_llm_id = next((c["id"] for c in llm_candidates if c.get("ready")), "skip")

    return {
        "workspace_candidates": workspace_candidates,
        "git_identity": git_identity,
        "detected_tools": detected_tools,
        "llm_candidates": llm_candidates,
        "recommended_llm_id": recommended_llm_id,
        "already_completed": bool(cfg.onboarding_completed),
    }
