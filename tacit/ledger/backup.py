"""Safe snapshot backup and path-traversal-proof restore for a Tacit sovereign store."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tacit.core.config import LedgerConfig, get_tacit_home
from tacit.core.db import TacitDB
from tacit.ledger.verify import verify_ledger

BACKUP_SCHEMA = "tacit.backup/1"
_BACKUP_DIRS = ("objects", "bundles", "folios", "ledger")
_BACKUP_FILES = ("tacit.db", "config.json")
_ALLOWED_TOP_LEVEL = frozenset((*_BACKUP_DIRS, *_BACKUP_FILES, "backup_manifest.json"))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _snapshot_sqlite(src_path: Path, dst_path: Path) -> None:
    """Create a consistent SQLite snapshot using ``sqlite3.Connection.backup()``."""
    src_uri = f"file:{src_path}?mode=ro"
    src = sqlite3.connect(src_uri, uri=True, timeout=30.0)
    dst = sqlite3.connect(str(dst_path), timeout=30.0)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _is_safe_member(member: tarfile.TarInfo, dest_root: Path) -> Path:
    """Validate a tar member against traversal, links, devices, and disallowed roots."""
    if member.issym() or member.islnk() or member.isdev() or member.ischr() or member.isblk() or member.isfifo():
        raise ValueError(f"Refusing unsafe tar member type: {member.name!r}")

    raw_name = member.name.replace("\\", "/")
    if raw_name.startswith("/") or raw_name.startswith("~"):
        raise ValueError(f"Refusing absolute tar member path: {member.name!r}")
    if ":" in raw_name.split("/", 1)[0]:
        raise ValueError(f"Refusing drive-qualified tar member path: {member.name!r}")

    rel_parts = [p for p in raw_name.split("/") if p and p != "."]
    if not rel_parts:
        raise ValueError(f"Refusing empty tar member path: {member.name!r}")
    if any(p == ".." for p in rel_parts):
        raise ValueError(f"Refusing path traversal tar member: {member.name!r}")
    if rel_parts[0] not in _ALLOWED_TOP_LEVEL:
        raise ValueError(f"Refusing unexpected top-level archive entry: {rel_parts[0]!r}")

    target = (dest_root / Path(*rel_parts)).resolve()
    try:
        target.relative_to(dest_root.resolve())
    except ValueError as exc:
        raise ValueError(f"Tar member escapes destination root: {member.name!r}") from exc
    return target


def _load_ledger_config_from_home(home: Path) -> LedgerConfig:
    cfg_path = home / "config.json"
    if not cfg_path.is_file():
        return LedgerConfig()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("ledger"), dict):
            return LedgerConfig.model_validate(raw["ledger"])
    except Exception:
        pass
    return LedgerConfig()


def create_backup(out_path: Path, tacit_home: Path | None = None) -> dict[str, Any]:
    """Create a compressed tar.gz backup of SQLite snapshot + objects/bundles/folios/ledger/config."""
    home = Path(tacit_home).expanduser().resolve() if tacit_home is not None else get_tacit_home()
    out = Path(out_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    now_iso = _utc_now_iso()

    tmp_archive = out.parent / f".{out.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    included_items: list[str] = []

    try:
        with tempfile.TemporaryDirectory(prefix="tacit-backup-") as tmp_dir:
            tmp_path = Path(tmp_dir)
            with tarfile.open(tmp_archive, "w:gz") as tf:
                db_path = home / "tacit.db"
                if db_path.is_file():
                    snap_path = tmp_path / "tacit.db"
                    _snapshot_sqlite(db_path, snap_path)
                    tf.add(snap_path, arcname="tacit.db", recursive=False)
                    included_items.append("tacit.db")

                cfg_path = home / "config.json"
                if cfg_path.is_file():
                    tf.add(cfg_path, arcname="config.json", recursive=False)
                    included_items.append("config.json")

                for dirname in _BACKUP_DIRS:
                    src_dir = home / dirname
                    if src_dir.is_dir():
                        tf.add(src_dir, arcname=dirname, recursive=True)
                        included_items.append(dirname)

                manifest_bytes = (
                    json.dumps(
                        {
                            "schema": BACKUP_SCHEMA,
                            "created_at": now_iso,
                            "items": included_items,
                        },
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                    )
                    + "\n"
                ).encode("utf-8")
                info = tarfile.TarInfo(name="backup_manifest.json")
                info.size = len(manifest_bytes)
                info.mode = 0o600
                tf.addfile(info, io.BytesIO(manifest_bytes))

        os.replace(str(tmp_archive), str(out))
        os.chmod(out, 0o600)
    finally:
        if tmp_archive.exists():
            tmp_archive.unlink(missing_ok=True)

    return {
        "ok": True,
        "path": str(out),
        "size_bytes": out.stat().st_size,
        "items": included_items,
        "created_at": now_iso,
    }


def restore_backup(archive_path: Path, tacit_home: Path | None = None) -> dict[str, Any]:
    """Safely extract a Tacit backup archive and verify the restored ledger."""
    archive = Path(archive_path).expanduser().resolve()
    if not archive.is_file():
        raise FileNotFoundError(f"Backup archive not found: {archive}")

    home = Path(tacit_home).expanduser().resolve() if tacit_home is not None else get_tacit_home()
    home.mkdir(parents=True, exist_ok=True)

    files_restored = 0
    with tarfile.open(archive, "r:gz") as tf:
        members = tf.getmembers()
        # Validate every member before writing anything to disk.
        validated: list[tuple[tarfile.TarInfo, Path]] = [
            (member, _is_safe_member(member, home)) for member in members
        ]

        # Clear stale WAL/SHM files if replacing tacit.db.
        resolved_db = (home / "tacit.db").resolve()
        if any(target == resolved_db for _m, target in validated):
            for suffix in ("-wal", "-shm"):
                stale = home / f"tacit.db{suffix}"
                if stale.exists():
                    stale.unlink(missing_ok=True)

        for member, target in validated:
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_target = target.parent / f".{target.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
            try:
                fd = os.open(str(tmp_target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        dst.write(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
                os.replace(str(tmp_target), str(target))
                os.chmod(target, 0o600)
            finally:
                src.close()
                if tmp_target.exists():
                    tmp_target.unlink(missing_ok=True)
            files_restored += 1

    db_path = home / "tacit.db"
    if db_path.is_file():
        ledger_cfg = _load_ledger_config_from_home(home)
        db = TacitDB(db_path)
        verify_res = verify_ledger(db, verify_all=True, cfg=ledger_cfg)
    else:
        verify_res = {
            "ok": False,
            "checked_days": 0,
            "errors": [{"scope": "backup", "code": "db_missing", "message": "tacit.db missing after restore"}],
            "warnings": [],
            "days": [],
        }

    return {
        "ok": bool(verify_res.get("ok")),
        "tacit_home": str(home),
        "files_restored": files_restored,
        "verify": verify_res,
    }
