"""Safe local script plugin runner for ~/.tacit/plugins/*.py and *.sh JSONL emitters."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tacit.collectors.base import BaseCollector, CollectorContext, CollectorResult, make_status
from tacit.core.config import TacitConfig, get_plugins_dir, get_tacit_home
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import (
    TZ,
    in_exclusion_window,
    iso,
    make_event_id,
    parse_ts,
    redact,
    sensitive_path,
)

PLUGIN_TIMEOUT_SECONDS = 15.0
MAX_EVENTS_PER_PLUGIN = 200
MAX_STDERR_CHARS = 1200
ALLOWED_PLUGIN_SUFFIXES = frozenset({".py", ".sh"})
VALID_TIERS = frozenset({"A", "B", "C"})

_GITHUB_ACTIVITY_SCRIPT = '''#!/usr/bin/env python3
# TACIT_DESC: 通过 gh CLI 只读拉取本人近期 PR 与 Issue（未安装 gh 时安全跳过）
"""Read-only GitHub PR and Issue activity plugin using the local `gh` CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime


def _parse_iso(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _run_search(gh_bin: str, resource: str, since_day: str) -> list[dict]:
    cmd = [
        gh_bin,
        "search",
        resource,
        "--author",
        "@me",
        "--json",
        "number,title,url,repository,updatedAt,state",
        "--limit",
        "30",
    ]
    if since_day:
        cmd.extend(["--updated", f">={since_day}"])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=6.0, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def main() -> int:
    gh_bin = shutil.which("gh")
    if not gh_bin:
        return 0

    since_raw = os.environ.get("TACIT_SINCE", "")
    until_raw = os.environ.get("TACIT_UNTIL", "")
    since_dt = _parse_iso(since_raw)
    until_dt = _parse_iso(until_raw)
    since_day = since_raw[:10] if len(since_raw) >= 10 else ""

    for resource, kind_name, label in (("prs", "github_pr", "PR"), ("issues", "github_issue", "Issue")):
        for item in _run_search(gh_bin, resource, since_day):
            updated_at = str(item.get("updatedAt") or "")
            dt = _parse_iso(updated_at)
            if dt and since_dt and dt < since_dt:
                continue
            if dt and until_dt and dt > until_dt:
                continue
            repo_obj = item.get("repository") or {}
            repo_name = str(repo_obj.get("nameWithOwner") or repo_obj.get("name") or "github")
            state = str(item.get("state") or "open").lower()
            number = item.get("number")
            title = str(item.get("title") or "").strip()
            url = str(item.get("url") or "").strip()
            if not title:
                continue
            tier = "A" if (resource == "prs" and state == "merged") else "B"
            event = {
                "title": f"[{label} #{number}] {title}" if number else title,
                "excerpt": f"{repo_name} · {label} {state} · {title}",
                "project": repo_name.split("/")[-1],
                "tier": tier,
                "kind": kind_name,
                "occurred_at": updated_at,
                "source_ref": url or f"github://{repo_name}/{resource}/{number}",
            }
            print(json.dumps(event, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_CURSOR_SESSIONS_SCRIPT = '''#!/usr/bin/env python3
# TACIT_DESC: 只读读取 Cursor workspaceStorage/*/state.vscdb 对话与 Composer 提示
"""Read-only Cursor workspaceStorage SQLite session plugin (macOS/Linux/Windows)."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote


def _parse_iso(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_item_ts(value: object, fallback_dt: datetime) -> datetime:
    if isinstance(value, (int, float)):
        secs = value / 1000.0 if abs(value) >= 1e11 else float(value)
        try:
            return datetime.fromtimestamp(secs, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return fallback_dt
    if isinstance(value, str):
        parsed = _parse_iso(value)
        if parsed:
            return parsed
    return fallback_dt


def _storage_roots() -> list[Path]:
    home = Path.home()
    candidates = [
        home / "Library" / "Application Support" / "Cursor" / "User" / "workspaceStorage",
        Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config")) / "Cursor" / "User" / "workspaceStorage",
    ]
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "Cursor" / "User" / "workspaceStorage")
    return [p for p in candidates if p.is_dir() and not p.is_symlink()]


def _workspace_project(ws_dir: Path) -> str:
    ws_json = ws_dir / "workspace.json"
    if not ws_json.is_file() or ws_json.is_symlink():
        return "cursor"
    try:
        data = json.loads(ws_json.read_text(encoding="utf-8", errors="replace"))
        folder = unquote(str(data.get("folder") or "")).rstrip("/")
        if folder:
            return Path(folder.removeprefix("file://")).name or "cursor"
    except Exception:
        pass
    return "cursor"


def _emit_row(title: str, text: str, project: str, dt: datetime, ref: str, kind: str = "user_intent") -> None:
    clean = " ".join(text.split()).strip()
    if not clean:
        return
    print(
        json.dumps(
            {
                "title": (title or clean)[:120],
                "excerpt": clean[:1200],
                "project": project,
                "tier": "B",
                "kind": kind,
                "occurred_at": dt.isoformat(timespec="seconds"),
                "source_ref": ref,
            },
            ensure_ascii=False,
        )
    )


def main() -> int:
    roots = _storage_roots()
    if not roots:
        return 0

    since_dt = _parse_iso(os.environ.get("TACIT_SINCE", ""))
    until_dt = _parse_iso(os.environ.get("TACIT_UNTIL", ""))
    since_ts = since_dt.timestamp() - 86400 if since_dt else 0.0

    for root in roots:
        for ws_dir in sorted(root.iterdir()):
            if not ws_dir.is_dir() or ws_dir.is_symlink():
                continue
            db_path = ws_dir / "state.vscdb"
            if not db_path.is_file() or db_path.is_symlink():
                continue
            try:
                st = db_path.stat()
            except OSError:
                continue
            if since_ts and st.st_mtime < since_ts:
                continue

            project = _workspace_project(ws_dir)
            fallback_dt = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
            uri = f"file:{quote(str(db_path.resolve()), safe='/:')}?mode=ro"
            conn = None
            try:
                conn = sqlite3.connect(uri, uri=True, timeout=3.0)
                conn.execute("PRAGMA query_only=ON")
                rows = conn.execute(
                    "SELECT key, value FROM ItemTable WHERE key IN "
                    "('aiService.prompts', 'composer.composerData', 'workbench.panel.aichat.view.aichat.chatdata')"
                ).fetchall()
            except sqlite3.Error:
                continue
            finally:
                if conn is not None:
                    conn.close()

            for key, raw_val in rows:
                try:
                    payload = json.loads(raw_val) if isinstance(raw_val, str) else None
                except json.JSONDecodeError:
                    continue
                if key == "aiService.prompts" and isinstance(payload, list):
                    for idx, item in enumerate(payload[-40:]):
                        if not isinstance(item, dict):
                            continue
                        dt = _parse_item_ts(item.get("timestamp") or item.get("createdAt"), fallback_dt)
                        if (since_dt and dt < since_dt) or (until_dt and dt > until_dt):
                            continue
                        text = str(item.get("text") or "")
                        _emit_row(f"Cursor Prompt · {project}", text, project, dt, f"cursor://{ws_dir.name}/prompt/{idx}")
                elif key == "composer.composerData" and isinstance(payload, dict):
                    composers = payload.get("allComposers")
                    if not isinstance(composers, list):
                        continue
                    for idx, comp in enumerate(composers[-40:]):
                        if not isinstance(comp, dict):
                            continue
                        dt = _parse_item_ts(comp.get("lastUpdatedAt") or comp.get("createdAt"), fallback_dt)
                        if (since_dt and dt < since_dt) or (until_dt and dt > until_dt):
                            continue
                        name = str(comp.get("name") or "").strip()
                        subtitle = str(comp.get("subtitle") or comp.get("text") or name).strip()
                        _emit_row(name or f"Cursor Composer · {project}", subtitle, project, dt, f"cursor://{ws_dir.name}/composer/{idx}")
                elif key == "workbench.panel.aichat.view.aichat.chatdata" and isinstance(payload, dict):
                    tabs = payload.get("tabs")
                    if not isinstance(tabs, list):
                        continue
                    for t_idx, tab in enumerate(tabs[-10:]):
                        if not isinstance(tab, dict):
                            continue
                        bubbles = tab.get("bubbles")
                        if not isinstance(bubbles, list):
                            continue
                        for b_idx, bubble in enumerate(bubbles[-20:]):
                            if not isinstance(bubble, dict) or bubble.get("type") != "user":
                                continue
                            dt = _parse_item_ts(bubble.get("timestamp") or tab.get("lastSendTime"), fallback_dt)
                            if (since_dt and dt < since_dt) or (until_dt and dt > until_dt):
                                continue
                            text = str(bubble.get("text") or "")
                            _emit_row(f"Cursor Chat · {project}", text, project, dt, f"cursor://{ws_dir.name}/chat/{t_idx}/{b_idx}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_CUSTOM_TEMPLATE_SCRIPT = '''#!/usr/bin/env python3
# TACIT_DESC: 通用自定义 JSONL 插件骨架（读取时间窗口并输出标准工作事件）
"""Minimal Tacit plugin skeleton.

Tacit passes three env vars:
  - TACIT_SINCE: ISO-8601 window start
  - TACIT_UNTIL: ISO-8601 window end
  - TACIT_HOME:  Tacit data directory

Print one JSON object per line to stdout:
  {"title": "...", "excerpt": "...", "project": "app", "tier": "A|B|C",
   "kind": "plugin_event", "occurred_at": "ISO-8601", "source_ref": "..."}
Plain non-JSON text lines are also accepted and treated as tier B events.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone


def main() -> None:
    since = os.environ.get("TACIT_SINCE", "")
    until = os.environ.get("TACIT_UNTIL", "")
    _home = os.environ.get("TACIT_HOME", "")

    # Replace this with your own read-only data query filtered by [since, until].
    items: list[dict[str, str]] = []
    # items.append({
    #     "title": "Sample milestone",
    #     "excerpt": f"Window {since} .. {until}",
    #     "project": "my-project",
    #     "tier": "A",
    #     "kind": "plugin_event",
    #     "occurred_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    #     "source_ref": "plugin://custom_template/1",
    # })
    for item in items:
        print(json.dumps(item, ensure_ascii=False))


if __name__ == "__main__":
    main()
'''

BUILTIN_PLUGIN_TEMPLATES: dict[str, dict[str, str]] = {
    "github_activity": {
        "id": "github_activity",
        "name": "GitHub PR / Issue 动态",
        "filename": "github_activity.py",
        "description": "通过 gh CLI 只读拉取本人近期 PR 与 Issue（未安装 gh 时安全跳过）",
        "script": _GITHUB_ACTIVITY_SCRIPT,
    },
    "cursor_sessions": {
        "id": "cursor_sessions",
        "name": "Cursor 会话记录",
        "filename": "cursor_sessions.py",
        "description": "只读读取 Cursor workspaceStorage/*/state.vscdb 对话与 Composer 提示",
        "script": _CURSOR_SESSIONS_SCRIPT,
    },
    "custom_template": {
        "id": "custom_template",
        "name": "通用自定义插件骨架",
        "filename": "custom_template.py",
        "description": "约 30 行带注释的 Python JSONL 插件模板，可对接任意只读数据源",
        "script": _CUSTOM_TEMPLATE_SCRIPT,
    },
}


def _tz(name: str) -> Any:
    try:
        return ZoneInfo(name)
    except Exception:
        return TZ


def _scan_plugin_scripts() -> list[Path]:
    plugins_dir = get_plugins_dir()
    if not plugins_dir.exists() or not plugins_dir.is_dir() or plugins_dir.is_symlink():
        return []
    found: list[Path] = []
    for entry in sorted(plugins_dir.iterdir()):
        if entry.is_symlink() or not entry.is_file():
            continue
        if entry.name.startswith("."):
            continue
        if entry.suffix.lower() not in ALLOWED_PLUGIN_SUFFIXES:
            continue
        if sensitive_path(entry):
            continue
        found.append(entry)
    return found


def _extract_plugin_description(path: Path) -> str:
    try:
        head = path.read_text(encoding="utf-8", errors="replace").splitlines()[:24]
    except OSError:
        return ""
    for line in head:
        stripped = line.strip()
        if stripped.startswith("# TACIT_DESC:"):
            return redact(stripped.split(":", 1)[1].strip())[:140]
    for line in head:
        stripped = line.strip()
        if not stripped or stripped.startswith("#!") or stripped.startswith("# -*-") or stripped.startswith("from __future__"):
            continue
        if stripped.startswith("#"):
            return redact(stripped.lstrip("# ").strip())[:140]
        if stripped.startswith(('"""', "'''")):
            quote_tok = stripped[:3]
            body = stripped[3:]
            if body.endswith(quote_tok) and len(body) >= 3:
                body = body[:-3]
            if body.strip():
                return redact(body.strip())[:140]
    return ""


def _default_event_dt(start: datetime, until: datetime, tz: Any) -> datetime:
    now_dt = datetime.now(tz)
    if start <= now_dt <= until:
        return now_dt
    return until


def _parse_plugin_stdout(
    stdout: str,
    script_path: Path,
    *,
    start: datetime,
    until: datetime,
    tz: Any,
    cfg: TacitConfig,
) -> list[TraceEvent]:
    stem = script_path.stem
    source = f"plugin:{stem}"
    fallback_dt = _default_event_dt(start, until, tz)
    max_chars = max(500, int(getattr(cfg, "excerpt_max_chars", 4000)))
    events: list[TraceEvent] = []

    for idx, raw_line in enumerate(stdout.splitlines(), 1):
        if len(events) >= MAX_EVENTS_PER_PLUGIN:
            break
        line = raw_line.strip()
        if not line:
            continue

        parsed: Any = None
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                parsed = None

        if isinstance(parsed, dict):
            raw_title = str(parsed.get("title") or "").strip()
            raw_body = str(parsed.get("excerpt") or parsed.get("text") or "").strip()
            if not raw_title and not raw_body:
                continue
            if not raw_title:
                raw_title = raw_body.splitlines()[0][:80]
            if not raw_body:
                raw_body = raw_title
            project = str(parsed.get("project") or stem).strip() or stem
            raw_tier = str(parsed.get("tier") or "B").strip().upper()
            tier = raw_tier if raw_tier in VALID_TIERS else "B"
            kind = str(parsed.get("kind") or "plugin_event").strip() or "plugin_event"
            source_ref = str(parsed.get("source_ref") or f"plugin://{stem}#L{idx}").strip()

            occ_raw = parsed.get("occurred_at") or parsed.get("timestamp")
            if occ_raw:
                try:
                    ev_dt = parse_ts(occ_raw, fallback_tz=tz).astimezone(tz)
                    time_basis = "event_timestamp"
                except (ValueError, TypeError):
                    ev_dt = fallback_dt
                    time_basis = "plugin_run_time"
            else:
                ev_dt = fallback_dt
                time_basis = "plugin_run_time"
        else:
            raw_body = line
            raw_title = line[:80]
            project = stem
            tier = "B"
            kind = "plugin_event"
            source_ref = f"plugin://{stem}#L{idx}"
            ev_dt = fallback_dt
            time_basis = "plugin_run_time"

        if ev_dt < start or ev_dt > until:
            continue
        occ_iso = iso(ev_dt)
        if in_exclusion_window(occ_iso, cfg.privacy_exclusions):
            continue

        clean_title = redact(raw_title).strip()[:180]
        clean_excerpt = redact(raw_body).strip()[:max_chars]
        clean_ref = redact(source_ref).strip()
        if not clean_excerpt:
            continue

        ev_id = make_event_id(source, f"{stem}:{clean_ref}", kind, clean_excerpt[:240])
        events.append(
            TraceEvent(
                event_id=ev_id,
                source=source,
                kind=kind,
                occurred_at=occ_iso,
                day=ev_dt.strftime("%Y-%m-%d"),
                thread_id=f"{source}:{ev_id}",
                project=project,
                cwd=str(script_path.parent),
                title=clean_title or stem,
                role="observation",
                excerpt=clean_excerpt,
                source_ref=clean_ref,
                time_basis=time_basis,
                is_error=False,
                metadata={
                    "tier": tier,
                    "plugin_id": stem,
                    "filename": script_path.name,
                },
            )
        )
    return events


def _run_plugin_script(
    script_path: Path,
    *,
    start: datetime,
    until: datetime,
    tz: Any,
    cfg: TacitConfig,
) -> tuple[bool, list[TraceEvent], str]:
    if script_path.suffix.lower() == ".py":
        argv = [sys.executable, str(script_path)]
    elif script_path.suffix.lower() == ".sh":
        argv = ["/bin/sh", str(script_path)]
    else:
        return False, [], f"Unsupported plugin extension: {script_path.suffix}"

    env = os.environ.copy()
    env["TACIT_SINCE"] = iso(start)
    env["TACIT_UNTIL"] = iso(until)
    env["TACIT_HOME"] = str(get_tacit_home())
    env["PYTHONUNBUFFERED"] = "1"

    try:
        proc = subprocess.run(
            argv,
            cwd=str(script_path.parent),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PLUGIN_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, [], f"Plugin {script_path.stem} timed out after {PLUGIN_TIMEOUT_SECONDS:.0f}s"
    except OSError as exc:
        return False, [], redact(str(exc))[:MAX_STDERR_CHARS]

    stderr_text = redact((proc.stderr or "").strip())[:MAX_STDERR_CHARS]
    if proc.returncode != 0:
        msg = stderr_text or f"Exited with code {proc.returncode}"
        return False, [], msg

    events = _parse_plugin_stdout(
        proc.stdout or "",
        script_path,
        start=start,
        until=until,
        tz=tz,
        cfg=cfg,
    )
    return True, events, stderr_text


def list_plugins(cfg: TacitConfig) -> dict[str, Any]:
    """List installed local plugin scripts and built-in read-only templates."""
    disabled = set(getattr(cfg, "disabled_plugins", []) or [])
    plugins: list[dict[str, Any]] = []
    for script in _scan_plugin_scripts():
        try:
            size_bytes = script.stat().st_size
        except OSError:
            size_bytes = 0
        stem = script.stem
        plugins.append(
            {
                "id": stem,
                "filename": script.name,
                "path": str(script),
                "enabled": stem not in disabled,
                "description": _extract_plugin_description(script),
                "size_bytes": size_bytes,
            }
        )

    templates = [
        {
            "id": tpl["id"],
            "name": tpl["name"],
            "filename": tpl["filename"],
            "description": tpl["description"],
        }
        for tpl in BUILTIN_PLUGIN_TEMPLATES.values()
    ]
    return {
        "plugins": plugins,
        "templates": templates,
        "plugins_dir": str(get_plugins_dir()),
    }


def install_plugin_template(template_id: str) -> dict[str, Any]:
    """Atomically install a built-in read-only template script into ~/.tacit/plugins/ with 0700 mode."""
    tpl = BUILTIN_PLUGIN_TEMPLATES.get((template_id or "").strip())
    if tpl is None:
        raise ValueError(f"Unknown plugin template: {template_id}")

    plugins_dir = get_plugins_dir()
    plugins_dir.mkdir(parents=True, exist_ok=True)
    target = plugins_dir / tpl["filename"]
    tmp = plugins_dir / f".{target.name}.tmp-{os.getpid()}"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tpl["script"])
        os.replace(str(tmp), str(target))
        os.chmod(target, 0o700)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)

    return {
        "ok": True,
        "template_id": tpl["id"],
        "plugin_id": target.stem,
        "filename": target.name,
        "path": str(target),
        "mode": "0700",
    }


def dry_run_plugin(plugin_id: str, cfg: TacitConfig, days: int = 3) -> dict[str, Any]:
    """Execute one installed plugin script strictly from ~/.tacit/plugins/ without writing to SQLite."""
    started = time.monotonic()
    clean_id = (plugin_id or "").strip()
    target: Path | None = None
    for script in _scan_plugin_scripts():
        if script.stem == clean_id or script.name == clean_id:
            target = script
            break

    if target is None:
        return {
            "plugin_id": clean_id,
            "ok": False,
            "events_count": 0,
            "sample_events": [],
            "stderr": f"Plugin not found: {clean_id}",
            "elapsed_ms": int(round((time.monotonic() - started) * 1000)),
        }

    tz = _tz(cfg.timezone)
    until = datetime.now(tz)
    window_days = max(1, min(int(days or 3), 30))
    start = until - timedelta(days=window_days)

    ok, events, stderr_text = _run_plugin_script(target, start=start, until=until, tz=tz, cfg=cfg)
    return {
        "plugin_id": target.stem,
        "ok": ok,
        "events_count": len(events),
        "sample_events": [ev.model_dump() for ev in events[:20]],
        "stderr": stderr_text,
        "elapsed_ms": int(round((time.monotonic() - started) * 1000)),
    }


class ScriptPluginCollector(BaseCollector):
    """Runs enabled local JSONL emitter scripts from ~/.tacit/plugins/."""

    source_name = "plugins"

    def collect(self, ctx: CollectorContext) -> CollectorResult:
        started = time.monotonic()
        scripts = _scan_plugin_scripts()
        disabled = set(getattr(ctx.config, "disabled_plugins", []) or [])
        enabled_scripts = [s for s in scripts if s.stem not in disabled]
        if not enabled_scripts:
            return CollectorResult(
                status=make_status(self.source_name, "ok", 0, started, limits="no enabled plugins")
            )

        tz = _tz(ctx.config.timezone)
        start = ctx.start.astimezone(tz) if ctx.start.tzinfo else ctx.start.replace(tzinfo=tz)
        until = ctx.until.astimezone(tz) if ctx.until.tzinfo else ctx.until.replace(tzinfo=tz)

        events: list[TraceEvent] = []
        errors: list[str] = []
        limits = ""

        for script in enabled_scripts:
            if not ctx.has_time():
                limits = "deadline reached during plugin scan"
                break
            ok, plugin_events, stderr_text = _run_plugin_script(
                script,
                start=start,
                until=until,
                tz=tz,
                cfg=ctx.config,
            )
            if ok:
                events.extend(plugin_events)
            else:
                errors.append(f"{script.name}: {stderr_text[:200]}")

        state = "ok" if not errors else ("partial" if events else "error")
        return CollectorResult(
            status=make_status(self.source_name, state, len(events), started, errors=errors, limits=limits),
            events=events,
        )
