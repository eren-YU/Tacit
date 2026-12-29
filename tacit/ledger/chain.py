"""Append-only hash-chained ledger log (``chain.jsonl``) and zero-content day manifests."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tacit.core.config import get_ledger_dir
from tacit.ledger.hashing import digest

CHAIN_SCHEMA = "tacit.ledger/1"
DAY_MANIFEST_SCHEMA = "tacit.day_manifest/1"
VALID_CHAIN_OPS: frozenset[str] = frozenset({"seal", "amend", "folio", "purge", "migrate"})
_ALLOWED_COUNT_KEYS: tuple[str, ...] = ("A", "B", "C", "filtered")
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sanitize_counts(counts: dict[str, Any] | None) -> dict[str, int]:
    """Keep strictly integer tier/filtered counts; never persist titles, excerpts, or projects."""
    raw = counts or {}
    out: dict[str, int] = {}
    for key in _ALLOWED_COUNT_KEYS:
        val = raw.get(key, 0)
        if isinstance(val, bool):
            out[key] = int(val)
        elif isinstance(val, (int, float)):
            out[key] = max(0, int(val))
        else:
            try:
                out[key] = max(0, int(str(val)))
            except ValueError:
                out[key] = 0
    return out


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{target.name}.tmp-{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex[:8]}"
    tmp_path = target.parent / tmp_name
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(target))
        os.chmod(target, 0o600)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


class LedgerChain:
    """Append-only ``chain.jsonl`` manager and ``days/YYYY/MM/<day>.json`` manifest writer."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root).expanduser().resolve() if root is not None else get_ledger_dir()
        self.chain_path = self.root / "chain.jsonl"
        self._lock = threading.RLock()

    def day_manifest_path(self, day: str) -> Path:
        """Return ``<root>/days/YYYY/MM/<day>.json`` for a validated ``YYYY-MM-DD`` day."""
        clean = (day or "").strip()[:10]
        if not _DAY_RE.match(clean):
            raise ValueError(f"Invalid YYYY-MM-DD day: {day!r}")
        yyyy, mm, _dd = clean.split("-")
        return self.root / "days" / yyyy / mm / f"{clean}.json"

    def read_entries(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Read entries from ``chain.jsonl`` in ascending sequence order."""
        with self._lock:
            if not self.chain_path.is_file():
                return []
            entries: list[dict[str, Any]] = []
            for raw_line in self.chain_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    entries.append(parsed)
        if limit is not None and limit >= 0:
            return entries[-limit:] if limit > 0 else []
        return entries

    def latest_entry(self) -> dict[str, Any] | None:
        """Return the last entry in ``chain.jsonl``, or ``None`` if empty."""
        entries = self.read_entries(limit=1)
        return entries[-1] if entries else None

    def get_day_entry(self, day: str) -> dict[str, Any] | None:
        """Return the latest chain entry recorded for ``day``, or ``None`` if absent."""
        clean = (day or "").strip()[:10]
        for entry in reversed(self.read_entries()):
            if str(entry.get("day") or "") == clean:
                return entry
        return None

    def append_entry(
        self,
        op: str,
        day: str,
        root: str = "",
        folio_head: str = "",
        counts: dict[str, int] | None = None,
        *,
        prior_root: str = "",
        reason: str = "",
        at: str | None = None,
    ) -> dict[str, Any]:
        """Append a single hash-chained entry to ``chain.jsonl`` and return it."""
        clean_op = (op or "").strip().lower()
        if clean_op not in VALID_CHAIN_OPS:
            raise ValueError(f"Invalid ledger chain op: {op!r}")
        clean_day = (day or "").strip()[:10]
        if not _DAY_RE.match(clean_day):
            raise ValueError(f"Invalid YYYY-MM-DD day for chain entry: {day!r}")

        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            prev_entry = self.latest_entry()
            seq = int(prev_entry["seq"]) + 1 if prev_entry and "seq" in prev_entry else 1
            prev_hash = str(prev_entry.get("entry_hash") or "") if prev_entry else ""

            entry: dict[str, Any] = {
                "schema": CHAIN_SCHEMA,
                "seq": seq,
                "prev": prev_hash,
                "op": clean_op,
                "day": clean_day,
                "root": str(root or ""),
                "folio_head": str(folio_head or ""),
                "counts": _sanitize_counts(counts),
                "at": str(at or _utc_now_iso()),
            }
            if prior_root:
                entry["prior_root"] = str(prior_root)
            if reason:
                entry["reason"] = str(reason)[:120]

            entry["entry_hash"] = digest(entry)
            line = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"

            fd = os.open(str(self.chain_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(self.chain_path, 0o600)
            return entry

    def write_day_manifest(self, day: str, data: dict[str, Any]) -> Path:
        """Write a zero-content human-readable day manifest at ``days/YYYY/MM/<day>.json``."""
        target = self.day_manifest_path(day)
        clean_day = (day or "").strip()[:10]
        manifest: dict[str, Any] = {
            "schema": DAY_MANIFEST_SCHEMA,
            "day": clean_day,
            "state": str(data.get("state") or ""),
            "op": str(data.get("op") or ""),
            "day_root": str(data.get("day_root") or data.get("root") or ""),
            "folio_head": str(data.get("folio_head") or ""),
            "counts": _sanitize_counts(data.get("counts") if isinstance(data.get("counts"), dict) else None),
            "updated_at": str(data.get("updated_at") or _utc_now_iso()),
        }
        if data.get("prior_root"):
            manifest["prior_root"] = str(data["prior_root"])
        if data.get("reason"):
            manifest["reason"] = str(data["reason"])[:120]
        if data.get("seq") is not None:
            manifest["seq"] = int(data["seq"])
        if data.get("entry_hash"):
            manifest["entry_hash"] = str(data["entry_hash"])
        _atomic_write_json(target, manifest)
        return target

    def read_day_manifest(self, day: str) -> dict[str, Any] | None:
        """Load the day manifest if it exists, or return ``None``."""
        try:
            target = self.day_manifest_path(day)
        except ValueError:
            return None
        if not target.is_file():
            return None
        try:
            parsed = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None

    def verify_chain(self) -> list[dict[str, Any]]:
        """Validate sequence numbering, prev-hash links, op names, counts hygiene, and entry hashes.

        Returns an empty list when the chain is absent or completely intact.
        """
        errors: list[dict[str, Any]] = []
        with self._lock:
            if not self.chain_path.is_file():
                return errors
            lines = self.chain_path.read_text(encoding="utf-8").splitlines()

        expected_seq = 1
        expected_prev = ""
        for line_no, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                entry = json.loads(stripped)
            except json.JSONDecodeError as exc:
                errors.append(
                    {
                        "line": line_no,
                        "seq": None,
                        "code": "invalid_json",
                        "message": f"Malformed JSON at line {line_no}: {exc}",
                    }
                )
                return errors

            if not isinstance(entry, dict):
                errors.append(
                    {
                        "line": line_no,
                        "seq": None,
                        "code": "invalid_entry_type",
                        "message": f"Expected JSON object at line {line_no}",
                    }
                )
                return errors

            seq = entry.get("seq")
            if seq != expected_seq:
                errors.append(
                    {
                        "line": line_no,
                        "seq": seq,
                        "code": "seq_mismatch",
                        "message": f"Expected seq={expected_seq}, got {seq!r}",
                    }
                )

            if entry.get("schema") != CHAIN_SCHEMA:
                errors.append(
                    {
                        "line": line_no,
                        "seq": seq,
                        "code": "schema_mismatch",
                        "message": f"Unexpected chain schema: {entry.get('schema')!r}",
                    }
                )

            prev = str(entry.get("prev") or "")
            if prev != expected_prev:
                errors.append(
                    {
                        "line": line_no,
                        "seq": seq,
                        "code": "prev_hash_mismatch",
                        "message": f"Expected prev={expected_prev!r}, got {prev!r}",
                    }
                )

            op = str(entry.get("op") or "")
            if op not in VALID_CHAIN_OPS:
                errors.append(
                    {
                        "line": line_no,
                        "seq": seq,
                        "code": "invalid_op",
                        "message": f"Invalid op {op!r} at seq={seq}",
                    }
                )

            counts = entry.get("counts")
            if not isinstance(counts, dict) or any(
                k not in _ALLOWED_COUNT_KEYS or isinstance(v, bool) or not isinstance(v, int)
                for k, v in counts.items()
            ):
                errors.append(
                    {
                        "line": line_no,
                        "seq": seq,
                        "code": "invalid_counts",
                        "message": f"Chain counts must contain only integer tier keys at seq={seq}",
                    }
                )

            recorded_hash = str(entry.get("entry_hash") or "")
            body = {k: v for k, v in entry.items() if k != "entry_hash"}
            computed_hash = digest(body)
            if recorded_hash != computed_hash:
                errors.append(
                    {
                        "line": line_no,
                        "seq": seq,
                        "code": "entry_hash_mismatch",
                        "message": f"entry_hash mismatch at seq={seq}: recorded={recorded_hash[:12]} computed={computed_hash[:12]}",
                    }
                )

            expected_seq = (int(seq) + 1) if isinstance(seq, int) else (expected_seq + 1)
            expected_prev = recorded_hash

        return errors
