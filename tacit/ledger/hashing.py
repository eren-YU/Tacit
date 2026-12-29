"""Deterministic RFC 8785 (JCS) canonicalization, hashing, and evidence validation."""

from __future__ import annotations

import hashlib
import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Any

import rfc8785
from pydantic import BaseModel

DAY_ROOT_SCHEMA = "tacit.day/3"
PROMPT_SCHEMA = "tacit.prompt/1"

# IEEE 754 double-precision safe integer bounds required by RFC 8785 JCS.
_MAX_SAFE_INT = 9_007_199_254_740_991
_MIN_SAFE_INT = -9_007_199_254_740_991

# Transient presentation/ledger fields excluded from folio_digest so storing them
# alongside a folio record never invalidates its content-addressed head_rev.
FOLIO_TRANSIENT_KEYS: frozenset[str] = frozenset({"ledgerState", "evidence", "headRev"})


def normalize_for_jcs(value: Any) -> Any:
    """Recursively normalize Python values so RFC 8785 JCS serialization never fails.

    Rules:
    - ``bool`` is preserved before ``int`` checks.
    - Non-finite floats (``NaN``, ``Infinity``, ``-Infinity``) become strings.
    - ``-0.0`` normalizes to ``0``.
    - Integers outside IEEE 754 safe bounds become decimal strings.
    - ``Decimal``, ``Path``, ``bytes``, ``tuple``, ``set``, and Pydantic models
      are coerced into deterministic JSON-compatible primitives.
    - Mapping keys are coerced to ``str``.
    """
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        if _MIN_SAFE_INT <= value <= _MAX_SAFE_INT:
            return value
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            if math.isnan(value):
                return "NaN"
            return "Infinity" if value > 0 else "-Infinity"
        if value == 0.0:
            return 0
        try:
            rfc8785.dumps(value)
            return value
        except Exception:
            return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            return str(value)
        as_float = float(value)
        if math.isfinite(as_float):
            try:
                rfc8785.dumps(as_float)
                return as_float
            except Exception:
                return str(value)
        return str(value)
    if isinstance(value, BaseModel):
        return normalize_for_jcs(value.model_dump(mode="json"))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, dict):
        return {str(k): normalize_for_jcs(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_for_jcs(item) for item in value]
    if isinstance(value, (set, frozenset)):
        normalized_items = [normalize_for_jcs(item) for item in value]
        normalized_items.sort(
            key=lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
        return normalized_items
    return str(value)


def canonical_bytes(obj: Any) -> bytes:
    """Serialize an arbitrary value into RFC 8785 canonical JSON UTF-8 bytes."""
    normalized = normalize_for_jcs(obj)
    return rfc8785.dumps(normalized)


def digest(obj: Any) -> str:
    """Return the lowercase SHA-256 hex digest of an object's RFC 8785 JCS bytes."""
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def strip_event_curation(event_record: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of an event record without the mutable ``curation`` key."""
    return {k: v for k, v in event_record.items() if k != "curation"}


def event_digest(event_record: dict[str, Any]) -> str:
    """Compute the content digest of an event record excluding ``curation``."""
    return digest(strip_event_curation(event_record))


def day_root(
    day: str,
    tiers: dict[str, list[dict[str, Any]]],
    curation: dict[str, str],
    filtered_records: list[dict[str, Any]],
) -> str:
    """Compute the canonical ``tacit.day/3`` root hash over tiered events, curation, and filtered set."""
    event_tuples: list[list[str]] = []
    for tier_name, records in (tiers or {}).items():
        tier_str = str(tier_name)
        for rec in records or []:
            if isinstance(rec, dict):
                eid = str(rec.get("event_id") or "")
                ev_d = event_digest(rec)
            else:
                eid = ""
                ev_d = digest(rec)
            event_tuples.append([tier_str, eid, ev_d])
    event_tuples.sort(key=lambda item: (item[0], item[1], item[2]))

    curation_pairs = sorted(
        [[str(eid), str(act)] for eid, act in (curation or {}).items()],
        key=lambda pair: (pair[0], pair[1]),
    )

    filtered_digests = sorted(
        event_digest(rec) if isinstance(rec, dict) else digest(rec)
        for rec in (filtered_records or [])
    )
    filtered_hash = digest(filtered_digests)

    payload = {
        "schema": DAY_ROOT_SCHEMA,
        "day": str(day),
        "events": event_tuples,
        "curation": curation_pairs,
        "filtered": filtered_hash,
    }
    return digest(payload)


def strip_folio_transient(folio_payload: dict[str, Any] | BaseModel) -> dict[str, Any]:
    """Return a copy of a folio dict excluding ``FOLIO_TRANSIENT_KEYS``."""
    raw = (
        folio_payload.model_dump(mode="json")
        if isinstance(folio_payload, BaseModel)
        else dict(folio_payload)
    )
    return {k: v for k, v in raw.items() if k not in FOLIO_TRANSIENT_KEYS}


def folio_digest(folio_payload: dict[str, Any] | BaseModel) -> str:
    """Compute the canonical digest of a folio payload.

    Explicitly excludes ``ledgerState``, ``evidence``, and ``headRev`` (see
    ``FOLIO_TRANSIENT_KEYS``) so attaching ledger metadata to a stored folio
    never invalidates its ``head_rev`` digest.
    """
    return digest(strip_folio_transient(folio_payload))


def prompt_digest(system: str, user: str) -> str:
    """Compute the canonical SHA-256 digest of a system + user prompt pair."""
    return digest(
        {
            "schema": PROMPT_SCHEMA,
            "system": str(system or ""),
            "user": str(user or ""),
        }
    )


def validate_evidence(
    folio_or_dict: dict[str, Any] | BaseModel,
    bundle_event_ids: set[str],
) -> dict[str, Any]:
    """Filter each tile's ``evidenceIds`` in-place to valid IDs in ``bundle_event_ids``.

    Returns a summary dict:
    ``{"tiles": {tid: {"valid": n, "invalid": m}}, "invalid_total": int, "coverage": float}``,
    where ``coverage`` is the fraction of tiles that retain at least one valid evidence ID
    (``1.0`` when there are no tiles).
    """
    valid_ids = {str(eid) for eid in bundle_event_ids if eid}
    tiles = (
        folio_or_dict.get("tiles") or []
        if isinstance(folio_or_dict, dict)
        else getattr(folio_or_dict, "tiles", None) or []
    )

    tile_stats: dict[str, dict[str, int]] = {}
    invalid_total = 0
    covered_tiles = 0
    total_tiles = 0

    for idx, tile in enumerate(tiles):
        if isinstance(tile, dict):
            tid = str(tile.get("id") or f"tile-{idx}")
            raw_ids = tile.get("evidenceIds") or []
        elif hasattr(tile, "evidenceIds"):
            tid = str(getattr(tile, "id", "") or f"tile-{idx}")
            raw_ids = getattr(tile, "evidenceIds") or []
        else:
            continue

        total_tiles += 1
        kept: list[str] = []
        seen: set[str] = set()
        invalid_count = 0
        for raw_eid in raw_ids:
            eid = str(raw_eid or "").strip()
            if not eid:
                invalid_count += 1
                continue
            if eid in valid_ids:
                if eid not in seen:
                    kept.append(eid)
                    seen.add(eid)
            else:
                invalid_count += 1

        if isinstance(tile, dict):
            tile["evidenceIds"] = kept
        else:
            tile.evidenceIds = kept

        valid_count = len(kept)
        if valid_count > 0:
            covered_tiles += 1
        invalid_total += invalid_count
        tile_stats[tid] = {"valid": valid_count, "invalid": invalid_count}

    coverage = round(covered_tiles / total_tiles, 4) if total_tiles > 0 else 1.0
    return {
        "tiles": tile_stats,
        "invalid_total": invalid_total,
        "coverage": coverage,
    }
