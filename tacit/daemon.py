"""Pure user-space local daemon lifecycle manager for Tacit OS.

All state is stored strictly under ``get_tacit_home()`` (``server.json`` and
``logs/server.log`` with mode ``0600``). Never touches OS service managers
such as ``~/Library/LaunchAgents`` or ``systemd``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from typing import Any
import webbrowser

import httpx

from tacit.core.config import get_tacit_home

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7420


def get_server_state_path() -> Path:
    """Return the path to the managed daemon state file."""
    return get_tacit_home() / "server.json"


def get_server_log_path() -> Path:
    """Return the path to the managed daemon log file."""
    return get_tacit_home() / "logs" / "server.log"


def _chmod_0600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _probe_host(host: str) -> str:
    clean = (host or DEFAULT_HOST).strip()
    if clean in {"0.0.0.0", ""}:
        return "127.0.0.1"
    if clean in {"::", "[::]"}:
        return "::1"
    return clean.strip("[]")


def _format_url(host: str, port: int) -> str:
    target = _probe_host(host)
    if ":" in target:
        return f"http://[{target}]:{port}"
    return f"http://{target}:{port}"


def browser_disabled() -> bool:
    """Return True when ``TACIT_NO_BROWSER`` suppresses opening a browser."""
    raw = os.environ.get("TACIT_NO_BROWSER", "").strip().lower()
    return raw not in {"", "0", "false", "no"}


def _maybe_open_browser(url: str, *, open_browser: bool) -> None:
    if not open_browser or browser_disabled():
        return
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _read_server_state() -> dict[str, Any] | None:
    path = get_server_state_path()
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except Exception:
        return None


def _write_server_state(payload: dict[str, Any]) -> Path:
    home = get_tacit_home()
    home.mkdir(parents=True, exist_ok=True)
    path = get_server_state_path()
    tmp_path = home / f".server.{os.getpid()}.tmp"
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _chmod_0600(tmp_path)
    os.replace(tmp_path, path)
    _chmod_0600(path)
    return path


def _log_tail(path: Path, max_lines: int = 25, max_chars: int = 2000) -> str:
    if not path.is_file():
        return "(no log output yet)"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"(unable to read log: {exc})"
    lines = text.splitlines()[-max_lines:]
    tail = "\n".join(lines).strip()
    if len(tail) > max_chars:
        tail = tail[-max_chars:]
    return tail or "(log file is empty)"


def is_pid_alive(pid: int) -> bool:
    """Check whether a process ID is currently alive across POSIX and Windows."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        process_query_limited = 0x1000
        still_active = 259
        error_access_denied = 5
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(process_query_limited, False, pid)
        if not handle:
            return kernel32.GetLastError() == error_access_denied
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except ValueError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def probe_health(host: str, port: int, timeout: float = 0.7) -> dict[str, Any] | None:
    """Probe Tacit's local ``/api/v1/health`` endpoint and verify service identity."""
    url = f"{_format_url(host, port)}/api/v1/health"
    try:
        resp = httpx.get(url, timeout=timeout)
    except (httpx.HTTPError, OSError, ValueError):
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    if isinstance(data, dict) and data.get("service") == "tacit-os":
        return data
    return None


def find_free_port(host: str = DEFAULT_HOST, preferred: int = DEFAULT_PORT, max_tries: int = 25) -> int:
    """Return the first bindable TCP port starting from ``preferred``."""
    bind_host = (host or DEFAULT_HOST).strip().strip("[]")
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    if preferred <= 0:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.bind((bind_host, 0))
            return int(sock.getsockname()[1])

    tries = max(1, max_tries)
    for offset in range(tries):
        candidate = preferred + offset
        if candidate > 65535:
            break
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((bind_host, candidate))
                return candidate
            except OSError:
                continue
    raise RuntimeError(
        f"No free TCP port found on {bind_host} starting at {preferred} (tried {tries} port(s))."
    )


def daemon_status(
    default_host: str = DEFAULT_HOST,
    default_port: int = DEFAULT_PORT,
) -> dict[str, Any]:
    """Inspect managed ``server.json`` and fall back to probing for a foreground server."""
    log_path = str(get_server_log_path())
    state = _read_server_state()
    if state is not None:
        raw_pid = state.get("pid")
        pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0 else None
        host = str(state.get("host") or default_host)
        raw_port = state.get("port")
        port = raw_port if isinstance(raw_port, int) and not isinstance(raw_port, bool) and raw_port > 0 else default_port
        if pid is not None and is_pid_alive(pid) and probe_health(host, port) is not None:
            return {
                "running": True,
                "pid": pid,
                "host": host,
                "port": port,
                "url": _format_url(host, port),
                "managed": True,
                "log_path": str(state.get("log_path") or log_path),
            }

    if probe_health(default_host, default_port) is not None:
        return {
            "running": True,
            "pid": None,
            "host": default_host,
            "port": default_port,
            "url": _format_url(default_host, default_port),
            "managed": False,
            "log_path": log_path,
        }

    return {
        "running": False,
        "pid": None,
        "host": default_host,
        "port": default_port,
        "url": _format_url(default_host, default_port),
        "managed": False,
        "log_path": log_path,
    }


def start_daemon(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    open_browser: bool = False,
    wait_seconds: float = 8.0,
) -> dict[str, Any]:
    """Start Tacit as a detached user-space background server, or reuse a running one."""
    st = daemon_status(host, port)
    if st["running"]:
        _maybe_open_browser(str(st["url"]), open_browser=open_browser)
        return {**st, "action": "reused"}

    chosen_port = find_free_port(host, port)
    url = _format_url(host, chosen_port)
    log_path = get_server_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    log_fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    _chmod_0600(log_path)

    cmd = [sys.executable, "-m", "tacit.cli", "serve", "--host", host, "--port", str(chosen_port)]
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
        "env": os.environ.copy(),
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    else:
        popen_kwargs["start_new_session"] = True

    with os.fdopen(log_fd, "ab") as log_handle:
        popen_kwargs["stdout"] = log_handle
        proc = subprocess.Popen(cmd, **popen_kwargs)

    deadline = time.monotonic() + max(0.2, wait_seconds)
    healthy = False
    while time.monotonic() < deadline:
        if probe_health(host, chosen_port, timeout=0.5) is not None:
            healthy = True
            break
        if proc.poll() is not None:
            break
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(0.15, remaining))

    if not healthy and probe_health(host, chosen_port, timeout=0.5) is not None:
        healthy = True

    if not healthy:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        tail = _log_tail(log_path)
        raise RuntimeError(
            f"Tacit daemon failed to become healthy at {url} within {wait_seconds:.1f}s.\n"
            f"Log ({log_path}):\n{tail}"
        )

    started_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    _write_server_state(
        {
            "pid": proc.pid,
            "host": host,
            "port": chosen_port,
            "url": url,
            "started_at": started_at,
            "log_path": str(log_path),
        }
    )
    _maybe_open_browser(url, open_browser=open_browser)
    return {
        "running": True,
        "action": "started",
        "pid": proc.pid,
        "host": host,
        "port": chosen_port,
        "url": url,
        "managed": True,
        "log_path": str(log_path),
    }


def stop_daemon() -> dict[str, Any]:
    """Stop the managed daemon via SIGTERM and remove ``server.json``."""
    state_path = get_server_state_path()
    state = _read_server_state()
    if state is None:
        state_path.unlink(missing_ok=True)
        return {"stopped": False, "pid": None}

    raw_pid = state.get("pid")
    pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0 else None
    if pid is None or not is_pid_alive(pid):
        state_path.unlink(missing_ok=True)
        return {"stopped": False, "pid": None}

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        state_path.unlink(missing_ok=True)
        return {"stopped": False, "pid": None}

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if os.name != "nt":
            try:
                reaped_pid, _ = os.waitpid(pid, os.WNOHANG)
                if reaped_pid == pid:
                    break
            except ChildProcessError:
                pass
        if not is_pid_alive(pid):
            break
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(0.1, remaining))

    state_path.unlink(missing_ok=True)
    return {"stopped": True, "pid": pid}
