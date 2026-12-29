"""Tests for Tacit v2.4 out-of-the-box onboarding, zero-key LLM backends, daemon & bare CLI."""

from __future__ import annotations

import json
import os
import stat
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import tacit.cli as cli_mod
from tacit.api.app import create_app
from tacit.core.config import (
    GatewayConfig,
    TacitConfig,
    get_bundles_dir,
    get_config_path,
    get_plugins_dir,
    is_local_keyless_url,
    load_config,
    resolve_gateway_readiness,
)
from tacit.core.db import TacitDB
from tacit.daemon import (
    daemon_status,
    find_free_port,
    get_server_state_path,
    stop_daemon,
)
from tacit.folio.compiler import FolioLLMCompiler
from tacit.folio.schema import ApiKeyRequiredError
from tacit.security.guardrails import TZ, iso
from tacit.substrate.discovery import (
    _infer_enclosing_root,
    _is_abs_path_str,
    detect_onboarding_environment,
)


def _sample_llm_folio(day: str, title: str = "十万公开库发布") -> dict[str, Any]:
    return {
        "id": day,
        "shippedLabel": "1 项封盘",
        "flowLabel": "DEEP FLOW 3h 00m",
        "dayThesis": "完成零配置启动链路与多后端编译验证。",
        "headline": "开箱即用基线就绪",
        "dayOverview": "今日打通环境探测、零密钥本地后端与后台守护进程，完成全流程测试。",
        "dayStats": [{"v": "3", "k": "后端"}, {"v": "0", "k": "泄露"}],
        "openLoops": ["持续观察新用户首次启动耗时"],
        "nextFirstCut": "补齐发布说明并执行端到端冒烟。",
        "tiles": [
            {
                "id": f"d{day[-2:]}-1",
                "track": "ENGINEERING",
                "timeSpan": "09:30–12:30",
                "title": title,
                "metric": "3/3 通过",
                "summary": "完成本地 CLI、Ollama 免密钥以及 Anthropic 原生协议适配。",
                "gfx": "gates",
                "origin": "首次启动配置步骤偏多",
                "pivot": "引入自动探测与免密钥后端",
                "outcome": "测试全绿且零秘密泄露",
                "proofFile": "VC-V24_DONE.json",
                "narrative": [
                    "梳理新用户首次运行路径，将目录与工具探测收敛至单页向导。",
                    "接入本地 CLI 与免密钥回环地址后，编译链路无需手工编辑配置文件。",
                ],
                "tacitLaw": "把首次可用时间压到三十秒以内。",
                "proofLines": [{"t": "add", "s": "+ backends_ok : 3/3"}],
                "resumeCmd": "检查发布文档与安装命令。",
                "starText": "构建零配置启动向导与免密钥多后端编译器。",
            }
        ],
    }


def _seed_bundle(db: TacitDB, day: str = "2026-12-28") -> None:
    day_dir = get_bundles_dir() / day
    day_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "TacitBundleV2",
        "day": day,
        "bundle_sha256": f"sha-{day}",
        "tier_a_count": 1,
        "tier_b_count": 1,
        "tier_c_count": 0,
        "total_clean_events": 2,
        "projects": ["demo-api"],
        "sources": {"git": 1, "agy": 1},
        "spectrum": [[9.5, 12.5, "ENGINEERING"]],
        "flow_minutes": 180,
    }
    (day_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (day_dir / "proofs.json").write_text(
        json.dumps([{"title": "VC-V24_DONE.json", "excerpt": "all checks green"}]),
        encoding="utf-8",
    )
    (day_dir / "decisions.json").write_text(
        json.dumps([{"title": "backend pivot", "excerpt": "support local CLI and keyless localhost"}]),
        encoding="utf-8",
    )
    (day_dir / "open_leads.json").write_text(json.dumps([]), encoding="utf-8")
    db.upsert_substrate_bundle(day, f"sha-{day}", manifest, f"{day}T18:00:00+08:00")


def _clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "TACIT_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


def _create_fake_home_with_repo_and_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    fake_home = tmp_path / "fake-home"
    proj_parent = fake_home / "Projects"
    repo_dir = proj_parent / "demo-api"
    repo_dir.mkdir(parents=True)

    # Write fake .gitconfig inside fake_home
    (fake_home / ".gitconfig").write_text(
        "[user]\n\tname = Builder One\n\temail = builder@example.org\n",
        encoding="utf-8",
    )

    # Fake Cursor workspaceStorage + built-in tool dirs
    (fake_home / ".config" / "Cursor" / "User" / "workspaceStorage").mkdir(parents=True)
    (fake_home / ".claude" / "projects").mkdir(parents=True)

    # Fake gh and claude binaries on PATH
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(parents=True)
    for name in ("gh", "claude"):
        exe = bin_dir / name
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    # Create a real git commit today authored by Builder One so 7-day scan finds days_with_data
    now = datetime.now(TZ)
    day_str = now.strftime("%Y-%m-%d")
    ts = iso(now)

    def git(*args: str, env_extra: dict[str, str] | None = None) -> None:
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            check=True,
            env=env,
            capture_output=True,
            text=True,
        )

    git("init")
    git("config", "user.name", "Builder One")
    git("config", "user.email", "builder@example.org")
    (repo_dir / "README.md").write_text("# demo-api\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-m", "Add initial service scaffold", env_extra={"GIT_AUTHOR_DATE": ts, "GIT_COMMITTER_DATE": ts})

    return fake_home, proj_parent, day_str


def test_onboarding_detect_and_complete_api(isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    fake_secret = "sk-ant-mock-do-not-leak-987654"
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake_secret)

    fake_home, proj_parent, today_day = _create_fake_home_with_repo_and_tools(tmp_path, monkeypatch)

    # Mock local HTTP probes cleanly so the test never hits host ports
    def fake_httpx_get(url: str, *args: Any, **kwargs: Any) -> httpx.Response:
        if "11434/api/tags" in url:
            return httpx.Response(200, json={"models": [{"name": "qwen2.5-coder:7b"}]})
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr("tacit.substrate.discovery.httpx.get", fake_httpx_get)

    cfg = TacitConfig(workspace_parents=[], project_roots=[], onboarding_completed=False)
    detected = detect_onboarding_environment(cfg, home=fake_home, repo_root=tmp_path / "self-repo", probe_local_http=True)

    assert detected["already_completed"] is False
    assert detected["git_identity"] == {"name": "Builder One", "email": "builder@example.org"}
    assert any(
        Path(c["path"]) == proj_parent.resolve() and c["repo_count"] >= 1 and "demo-api" in c["sample_repos"]
        for c in detected["workspace_candidates"]
    )
    tools_by_id = {t["id"]: t for t in detected["detected_tools"]}
    assert tools_by_id["claude_code"]["detected"] is True
    assert tools_by_id["cursor"]["detected"] is True
    assert tools_by_id["cursor"]["template_id"] == "cursor_sessions"
    assert tools_by_id["github_gh"]["detected"] is True
    assert tools_by_id["github_gh"]["template_id"] == "github_activity"

    # Verify LLM candidates detect local CLI, env key (without leaking secret), and Ollama
    cand_ids = {c["id"] for c in detected["llm_candidates"]}
    assert "cli:claude" in cand_ids
    assert any(c["provider"] == "anthropic_native" and c["ready"] for c in detected["llm_candidates"])
    assert any("11434/v1" in str(c.get("base_url")) and c["ready"] for c in detected["llm_candidates"])
    assert fake_secret not in json.dumps(detected)

    # Exercise GET /api/v2/onboarding/detect + POST /api/v2/onboarding/complete
    # Also isolate git global config lookup when home=None inside the endpoint thread
    monkeypatch.setattr("tacit.api.v2.detect_onboarding_environment", lambda c: detect_onboarding_environment(c, home=fake_home, repo_root=tmp_path / "self-repo", probe_local_http=True))

    app = create_app(db_path=isolated_home / "tacit.db", serve_static=False)
    client = TestClient(app)

    state_before = client.get("/api/v2/state").json()
    assert state_before["onboarding_completed"] is False

    resp_detect = client.get("/api/v2/onboarding/detect")
    assert resp_detect.status_code == 200
    assert resp_detect.json()["git_identity"]["email"] == "builder@example.org"
    assert fake_secret not in resp_detect.text

    resp_complete = client.post(
        "/api/v2/onboarding/complete",
        json={
            "workspace_parents": [str(proj_parent)],
            "project_roots": [str(proj_parent / "demo-api")],
            "git_author_name": "Builder One",
            "git_author_email": "builder@example.org",
            "enabled_collectors": ["git", "claude_code"],
            "install_plugin_templates": ["cursor_sessions", "github_activity"],
            "gateway": {
                "provider": "local_cli",
                "local_cli_command": "claude",
            },
            "skip_llm": False,
            "scan_days": 7,
        },
    )
    assert resp_complete.status_code == 200
    body = resp_complete.json()
    assert body["ok"] is True
    assert body["onboarding_completed"] is True
    assert body["gateway"]["provider"] == "local_cli"
    assert body["gateway"]["local_cli_command"] == "claude"
    assert body["gateway"]["has_api_key"] is True
    assert body["gateway"]["key_source"] == "cli:claude"
    assert body["scan_summary"]["bundles_built"] >= 1
    assert today_day in body["scan_summary"]["days_with_data"]

    # Confirm onboarding_completed & plugins persisted on disk with 0600 config mode
    reloaded = load_config()
    assert reloaded.onboarding_completed is True
    assert "plugins" in reloaded.enabled_collectors
    assert "Builder One" in reloaded.git_author_names
    assert "builder@example.org" in reloaded.git_author_emails
    assert (get_plugins_dir() / "cursor_sessions.py").is_file()
    assert (get_plugins_dir() / "github_activity.py").is_file()
    cfg_mode = stat.S_IMODE(get_config_path().stat().st_mode)
    assert cfg_mode == 0o600

    state_after = client.get("/api/v2/state").json()
    assert state_after["onboarding_completed"] is True


def test_infer_enclosing_root_cross_platform(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    projects = fake_home / "Projects"
    app_src = projects / "demo-app" / "src"
    app_src.mkdir(parents=True)

    # POSIX absolute path snaps to direct project child under parent_paths
    inferred = _infer_enclosing_root(str(app_src), fake_home, [projects])
    assert inferred == (projects / "demo-app").resolve()

    # Relative path is rejected
    assert _is_abs_path_str("projects/demo-app/src") is False
    assert _infer_enclosing_root("projects/demo-app/src", fake_home, [projects]) is None

    # Windows drive-letter absolute path is recognized cross-platform without resolving to POSIX CWD
    assert _is_abs_path_str(r"C:\dev\demo-app\src") is True
    assert _is_abs_path_str("D:/repos/demo-app") is True
    if os.name != "nt":
        assert _infer_enclosing_root(r"C:\dev\demo-app\src", fake_home, [projects]) is None


@pytest.mark.asyncio
async def test_local_cli_claude_backend_compiles_folio(isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    day = "2026-12-28"
    db = TacitDB()
    _seed_bundle(db, day)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    args_log = tmp_path / "claude-args.txt"
    payload_json = json.dumps(_sample_llm_folio(day, "本地CLI直连编译"), ensure_ascii=False)
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        f"pathlib.Path({str(args_log)!r}).write_text(' '.join(sys.argv[1:]), encoding='utf-8')\n"
        "_ = sys.stdin.read()\n"
        f"sys.stdout.write({payload_json!r})\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    cfg = TacitConfig(gateway=GatewayConfig(provider="local_cli", local_cli_command="claude", api_key=""))
    assert resolve_gateway_readiness(cfg) == (True, "cli:claude")

    compiler = FolioLLMCompiler(db=db, config=cfg)
    result = await compiler.compile_day(day)
    assert result.headline == "开箱即用基线就绪"
    assert result.compiledProvider == "local_cli"
    assert args_log.read_text(encoding="utf-8") == "-p"


@pytest.mark.asyncio
async def test_keyless_localhost_ollama_backend_compiles_folio(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    day = "2026-12-28"
    db = TacitDB()
    _seed_bundle(db, day)

    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["has_auth"] = "authorization" in request.headers
        content = json.dumps(_sample_llm_folio(day, "本地模型免密编译"), ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    url = "http://127.0.0.1:11434/v1"
    assert is_local_keyless_url(url) is True
    cfg = TacitConfig(
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url=url,
            model_folio="qwen2.5-coder:7b",
            api_key="",
        )
    )
    assert resolve_gateway_readiness(cfg) == (True, "local_endpoint")

    compiler = FolioLLMCompiler(db=db, config=cfg, transport=httpx.MockTransport(handler))
    result = await compiler.compile_day(day)
    assert result.headline == "开箱即用基线就绪"
    assert result.compiledProvider == "openai_compatible"
    assert seen["url"].endswith("/chat/completions")
    assert seen["has_auth"] is False


@pytest.mark.asyncio
async def test_anthropic_native_backend_compiles_folio(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    day = "2026-12-28"
    db = TacitDB()
    _seed_bundle(db, day)

    seen: dict[str, Any] = {}
    mock_key = "sk-ant-mock-header-check-123"

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["x_api_key"] = request.headers.get("x-api-key")
        seen["anthropic_version"] = request.headers.get("anthropic-version")
        content = json.dumps(_sample_llm_folio(day, "原生协议编译验证"), ensure_ascii=False)
        return httpx.Response(200, json={"content": [{"type": "text", "text": content}]})

    cfg = TacitConfig(
        gateway=GatewayConfig(
            provider="anthropic_native",
            base_url="https://api.anthropic.com",
            model_folio="claude-sonnet-4-20250514",
            api_key=mock_key,
        )
    )
    compiler = FolioLLMCompiler(db=db, config=cfg, transport=httpx.MockTransport(handler))
    result = await compiler.compile_day(day)
    assert result.headline == "开箱即用基线就绪"
    assert result.compiledProvider == "anthropic_native"
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["x_api_key"] == mock_key
    assert seen["anthropic_version"] == "2023-06-01"


@pytest.mark.asyncio
async def test_remote_provider_without_key_raises_api_key_required(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    day = "2026-12-28"
    db = TacitDB()
    _seed_bundle(db, day)

    cfg = TacitConfig(
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url="https://api.openai.com/v1",
            model_folio="gpt-4o-mini",
            api_key="",
        )
    )
    assert resolve_gateway_readiness(cfg) == (False, "none")

    compiler = FolioLLMCompiler(db=db, config=cfg)
    with pytest.raises(ApiKeyRequiredError):
        await compiler.compile_day(day)


def test_daemon_helpers_and_cli_surface(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. find_free_port skips occupied preferred port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        occupied_port = int(sock.getsockname()[1])
        chosen = find_free_port("127.0.0.1", preferred=occupied_port, max_tries=25)
        assert chosen != occupied_port
        assert chosen > occupied_port

    # 2. daemon_status when idle and when managed server.json + healthy probe exist
    monkeypatch.setattr("tacit.daemon.probe_health", lambda host, port, timeout=0.7: None)
    idle = daemon_status("127.0.0.1", occupied_port)
    assert idle["running"] is False
    assert idle["managed"] is False

    state_path = get_server_state_path()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({"pid": os.getpid(), "host": "127.0.0.1", "port": 17420, "log_path": str(isolated_home / "logs" / "server.log")}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "tacit.daemon.probe_health",
        lambda host, port, timeout=0.7: {"service": "tacit-os"} if (host, port) == ("127.0.0.1", 17420) else None,
    )
    running = daemon_status("127.0.0.1", 7420)
    assert running["running"] is True
    assert running["managed"] is True
    assert running["pid"] == os.getpid()
    assert running["port"] == 17420

    # 3. stop_daemon cleans up stale PID state cleanly
    state_path.write_text(json.dumps({"pid": 999999, "host": "127.0.0.1", "port": 17420}), encoding="utf-8")
    monkeypatch.setattr("tacit.daemon.is_pid_alive", lambda pid: False)
    stopped = stop_daemon()
    assert stopped == {"stopped": False, "pid": None}
    assert not state_path.exists()

    # 4. tacit --help hides legacy scan/refine/packs while exposing start/stop/today/log/done
    runner = CliRunner()
    help_res = runner.invoke(cli_mod.app, ["--help"])
    assert help_res.exit_code == 0
    for shown in ("start", "stop", "today", "log", "done"):
        assert shown in help_res.output
    for hidden in ("  scan ", "  refine ", "  packs "):
        assert hidden not in help_res.output

    # 5. Bare `tacit` invokes start_daemon(open_browser=True)
    called: list[dict[str, Any]] = []

    def fake_start_daemon(*args: Any, **kwargs: Any) -> dict[str, Any]:
        called.append({"args": args, "kwargs": kwargs})
        return {
            "running": True,
            "action": "started",
            "pid": 12345,
            "host": "127.0.0.1",
            "port": 7420,
            "url": "http://127.0.0.1:7420",
            "managed": True,
            "log_path": str(isolated_home / "logs" / "server.log"),
        }

    monkeypatch.setattr(cli_mod, "start_daemon", fake_start_daemon)
    bare_res = runner.invoke(cli_mod.app, [])
    assert bare_res.exit_code == 0
    assert len(called) == 1
    assert called[0]["kwargs"].get("open_browser") is True
    assert "http://127.0.0.1:7420" in bare_res.output
