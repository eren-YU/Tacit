"""Content-addressed local JSON object store with 0600 atomic writes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from tacit.core.config import get_objects_dir
from tacit.ledger.hashing import canonical_bytes, digest

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _normalize_digest(digest_hex: str) -> str:
    cleaned = (digest_hex or "").strip().lower()
    if not _SHA256_RE.match(cleaned):
        raise ValueError(f"Invalid SHA-256 hex digest: {digest_hex!r}")
    return cleaned


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{target.name}.tmp-{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex[:8]}"
    tmp_path = target.parent / tmp_name
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(target))
        os.chmod(target, 0o600)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


class ObjectStore:
    """Content-addressed SHA-256 object store at ``<root>/sha256/<prefix>/<digest>.json``."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root).expanduser().resolve() if root is not None else get_objects_dir()

    def path_for(self, digest_hex: str) -> Path:
        """Return the storage path for a validated 64-char SHA-256 hex digest."""
        norm = _normalize_digest(digest_hex)
        return self.root / "sha256" / norm[:2] / f"{norm}.json"

    def exists(self, digest_hex: str) -> bool:
        """Return True iff the object exists on disk."""
        try:
            return self.path_for(digest_hex).is_file()
        except ValueError:
            return False

    def put(self, obj: Any) -> str:
        """Hash ``obj`` via RFC 8785 JCS and atomically store it if absent."""
        raw = canonical_bytes(obj)
        d_hex = hashlib.sha256(raw).hexdigest()
        target = self.path_for(d_hex)
        if not target.is_file():
            _atomic_write_bytes(target, raw)
        return d_hex

    def put_raw(self, digest_hex: str, obj: Any) -> str:
        """Store ``obj`` under an explicit SHA-256 hex digest if absent.

        Serializes mappings/lists/values with RFC 8785 JCS so stored bytes remain
        canonical and deterministic. ``bytes`` and ``str`` inputs are written directly.
        """
        norm = _normalize_digest(digest_hex)
        target = self.path_for(norm)
        if target.is_file():
            return norm
        if isinstance(obj, (bytes, bytearray)):
            raw = bytes(obj)
        elif isinstance(obj, str):
            raw = obj.encode("utf-8")
        else:
            raw = canonical_bytes(obj)
        _atomic_write_bytes(target, raw)
        return norm

    def get(self, digest_hex: str) -> Any | None:
        """Load and decode a stored JSON object, returning ``None`` if absent or unreadable."""
        try:
            target = self.path_for(digest_hex)
        except ValueError:
            return None
        if not target.is_file():
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return None

    def delete(self, digest_hex: str) -> bool:
        """Delete a stored object if it exists, returning True iff a file was removed."""
        try:
            target = self.path_for(digest_hex)
        except ValueError:
            return False
        if not target.is_file():
            return False
        target.unlink()
        return True

    def verify_digest(self, digest_hex: str) -> bool:
        """Verify that a stored object exists and matches its SHA-256 digest."""
        try:
            norm = _normalize_digest(digest_hex)
            target = self.path_for(norm)
        except ValueError:
            return False
        if not target.is_file():
            return False
        try:
            raw = target.read_bytes()
        except OSError:
            return False
        if hashlib.sha256(raw).hexdigest() == norm:
            return True
        # Fallback for externally serialized JSON representing the same JCS payload.
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            return False
        return digest(parsed) == norm
