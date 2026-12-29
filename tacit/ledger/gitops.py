"""Non-interactive Git committing, optional SSH signing, and OpenTimestamps integration."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from tacit.core.config import LedgerConfig, load_config

_DEFAULT_GIT_USER_NAME = "Tacit Ledger"
_DEFAULT_GIT_USER_EMAIL = "ledger@local.tacit"
_ALLOWED_SIGNERS_NAME = ".allowed_signers"


def _noninteractive_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["SSH_ASKPASS"] = ""
    env["SSH_ASKPASS_REQUIRE"] = "never"
    env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    return env


def _run_cmd(
    args: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 15,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd) if cwd is not None else None,
        env=_noninteractive_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def git_available() -> bool:
    """Return True iff the ``git`` executable is available on ``PATH``."""
    return shutil.which("git") is not None


def ots_available() -> bool:
    """Return True iff the OpenTimestamps ``ots`` CLI is available on ``PATH``."""
    return shutil.which("ots") is not None


def _get_git_config(ledger_dir: Path, key: str) -> str:
    res = _run_cmd(["git", "config", "--local", "--get", key], cwd=ledger_dir)
    if res.returncode == 0:
        return res.stdout.strip()
    return ""


def _set_git_config(ledger_dir: Path, key: str, value: str) -> bool:
    res = _run_cmd(["git", "config", "--local", key, value], cwd=ledger_dir)
    return res.returncode == 0


def ensure_ledger_repo(ledger_dir: Path, cfg: LedgerConfig | None = None) -> bool:
    """Ensure ``ledger_dir`` is initialized as a local Git repository with safe defaults."""
    eff_cfg = cfg if cfg is not None else load_config().ledger
    if eff_cfg.git != "auto" or not git_available():
        return False

    repo = Path(ledger_dir).expanduser().resolve()
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        init_res = _run_cmd(["git", "init"], cwd=repo)
        if init_res.returncode != 0:
            return False

    if not _get_git_config(repo, "user.name"):
        _set_git_config(repo, "user.name", _DEFAULT_GIT_USER_NAME)
    if not _get_git_config(repo, "user.email"):
        _set_git_config(repo, "user.email", _DEFAULT_GIT_USER_EMAIL)

    gitignore = repo / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*.tmp-*\n", encoding="utf-8")
        try:
            os.chmod(gitignore, 0o600)
        except OSError:
            pass
    return True


def _resolve_ssh_signing_key(ledger_dir: Path) -> Path | None:
    configured = _get_git_config(ledger_dir, "user.signingkey")
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return candidate
    fallback = Path.home() / ".ssh" / "id_ed25519.pub"
    if fallback.is_file():
        return fallback
    return None


def _ensure_allowed_signers(ledger_dir: Path, pub_key_path: Path, email: str) -> Path | None:
    if not pub_key_path.is_file():
        return None
    try:
        key_text = pub_key_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    parts = key_text.split()
    if len(parts) < 2:
        return None
    principal = (email or _DEFAULT_GIT_USER_EMAIL).strip()
    entry = f"{principal} {parts[0]} {parts[1]}"
    signers_path = ledger_dir / _ALLOWED_SIGNERS_NAME
    existing = ""
    if signers_path.is_file():
        try:
            existing = signers_path.read_text(encoding="utf-8")
        except OSError:
            existing = ""
    lines = [ln.strip() for ln in existing.splitlines() if ln.strip()]
    if entry not in lines:
        lines.append(entry)
        signers_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            os.chmod(signers_path, 0o600)
        except OSError:
            pass
    return signers_path


def _head_commit(ledger_dir: Path) -> str:
    res = _run_cmd(["git", "rev-parse", "HEAD"], cwd=ledger_dir)
    return res.stdout.strip() if res.returncode == 0 else ""


def commit_ledger(
    ledger_dir: Path,
    op: str,
    day: str,
    root: str,
    cfg: LedgerConfig | None = None,
) -> dict[str, Any]:
    """Stage and commit ledger changes without ever prompting or blocking.

    When ``cfg.sign == 'ssh'``, attempts SSH signing with local ``.allowed_signers``;
    on any signing failure, retries unsigned and reports a warning.
    """
    eff_cfg = cfg if cfg is not None else load_config().ledger
    if eff_cfg.git != "auto":
        return {"committed": False, "signed": False, "skipped": True, "reason": "git_disabled"}
    if not git_available():
        return {"committed": False, "signed": False, "skipped": True, "reason": "git_unavailable"}

    repo = Path(ledger_dir).expanduser().resolve()
    if not ensure_ledger_repo(repo, eff_cfg):
        return {"committed": False, "signed": False, "skipped": True, "reason": "git_init_failed"}

    short_root = str(root or "")[:12]
    commit_msg = (
        f"tacit: {op} {day} root={short_root}\n\n"
        f"Tacit-Op: {op}\n"
        f"Tacit-Root: {root}\n"
    )

    warning = ""
    signed_requested = eff_cfg.sign == "ssh"
    if signed_requested:
        key_path = _resolve_ssh_signing_key(repo)
        if key_path is not None:
            _set_git_config(repo, "gpg.format", "ssh")
            _set_git_config(repo, "user.signingkey", str(key_path))
            email = _get_git_config(repo, "user.email") or _DEFAULT_GIT_USER_EMAIL
            signers_path = _ensure_allowed_signers(repo, key_path, email)
            if signers_path is not None:
                _set_git_config(repo, "gpg.ssh.allowedSignersFile", str(signers_path))
        else:
            signed_requested = False
            warning = "SSH signing key not found; committed unsigned."

    add_res = _run_cmd(["git", "add", "-A"], cwd=repo)
    if add_res.returncode != 0:
        return {
            "committed": False,
            "signed": False,
            "skipped": False,
            "error": (add_res.stderr or add_res.stdout).strip()[:240],
        }

    diff_res = _run_cmd(["git", "diff", "--cached", "--quiet"], cwd=repo)
    if diff_res.returncode == 0:
        return {"committed": False, "signed": False, "skipped": True, "reason": "clean"}

    if signed_requested:
        try:
            signed_res = _run_cmd(["git", "commit", "-S", "-m", commit_msg], cwd=repo, timeout=15)
        except subprocess.TimeoutExpired:
            signed_res = None
        if signed_res is not None and signed_res.returncode == 0:
            return {"committed": True, "signed": True, "commit": _head_commit(repo)}
        detail = (
            "timeout"
            if signed_res is None
            else (signed_res.stderr or signed_res.stdout).strip().splitlines()[0][:160]
            if (signed_res.stderr or signed_res.stdout).strip()
            else f"exit {signed_res.returncode}"
        )
        warning = f"SSH signing failed ({detail}); committed unsigned."

    try:
        unsigned_res = _run_cmd(
            ["git", "commit", "--no-gpg-sign", "-m", commit_msg],
            cwd=repo,
            timeout=15,
        )
    except subprocess.TimeoutExpired:
        return {
            "committed": False,
            "signed": False,
            "skipped": False,
            "error": "git commit timed out",
        }

    if unsigned_res.returncode != 0:
        return {
            "committed": False,
            "signed": False,
            "skipped": False,
            "error": (unsigned_res.stderr or unsigned_res.stdout).strip()[:240],
        }

    result: dict[str, Any] = {
        "committed": True,
        "signed": False,
        "commit": _head_commit(repo),
    }
    if warning:
        result["warning"] = warning
    return result


def verify_git_signatures(ledger_dir: Path) -> list[dict[str, Any]]:
    """Inspect commit signature statuses using ``git log --format=%H %G?``."""
    repo = Path(ledger_dir).expanduser().resolve()
    if not git_available() or not (repo / ".git").exists():
        return []

    args = ["git"]
    signers_path = repo / _ALLOWED_SIGNERS_NAME
    if signers_path.is_file():
        args.extend(["-c", f"gpg.ssh.allowedSignersFile={signers_path}"])
    args.extend(["log", "--format=%H%x09%G?%x09%s"])

    try:
        res = _run_cmd(args, cwd=repo, timeout=15)
    except subprocess.TimeoutExpired:
        return []
    if res.returncode != 0:
        return []

    results: list[dict[str, Any]] = []
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        commit_hash = parts[0].strip()
        status = parts[1].strip() if len(parts) > 1 else "E"
        subject = parts[2].strip() if len(parts) > 2 else ""
        results.append(
            {
                "commit": commit_hash,
                "status": status,
                "valid": status == "G",
                "subject": subject,
            }
        )
    return results


def stamp_ots(day_file: Path, cfg: LedgerConfig | None = None) -> dict[str, Any]:
    """Create an OpenTimestamps ``.ots`` proof beside ``day_file`` when enabled and installed."""
    eff_cfg = cfg if cfg is not None else load_config().ledger
    if eff_cfg.timestamp != "ots":
        return {"stamped": False, "skipped": True, "reason": "ots_disabled"}
    if not ots_available():
        return {"stamped": False, "skipped": True, "reason": "ots_unavailable"}
    target = Path(day_file).expanduser().resolve()
    if not target.is_file():
        return {"stamped": False, "skipped": True, "reason": "file_missing"}

    try:
        res = _run_cmd(["ots", "stamp", str(target)], cwd=target.parent, timeout=30)
    except subprocess.TimeoutExpired:
        return {"stamped": False, "skipped": False, "error": "ots stamp timed out"}

    ots_path = Path(f"{target}.ots")
    if res.returncode != 0:
        return {
            "stamped": False,
            "skipped": False,
            "error": (res.stderr or res.stdout).strip()[:240],
        }
    return {
        "stamped": ots_path.is_file(),
        "skipped": False,
        "ots_path": str(ots_path),
    }


def upgrade_ots_files(ledger_dir: Path) -> dict[str, Any]:
    """Attempt to upgrade all ``*.ots`` proof files beneath ``ledger_dir``."""
    if not ots_available():
        return {"upgraded": 0, "failed": 0, "skipped": True, "reason": "ots_unavailable", "files": []}

    root = Path(ledger_dir).expanduser().resolve()
    if not root.is_dir():
        return {"upgraded": 0, "failed": 0, "skipped": False, "files": []}

    upgraded = 0
    failed = 0
    files_report: list[dict[str, Any]] = []
    for ots_file in sorted(root.rglob("*.ots")):
        try:
            res = _run_cmd(["ots", "upgrade", str(ots_file)], cwd=ots_file.parent, timeout=30)
            ok = res.returncode == 0
            detail = (res.stdout or res.stderr).strip()[:160]
        except subprocess.TimeoutExpired:
            ok = False
            detail = "timeout"
        if ok:
            upgraded += 1
        else:
            failed += 1
        files_report.append({"path": str(ots_file), "ok": ok, "detail": detail})
    return {
        "upgraded": upgraded,
        "failed": failed,
        "skipped": False,
        "files": files_report,
    }
