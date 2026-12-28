"""Council Pack loader, validator, and custom YAML pack storage."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml

from tacit.core.config import get_council_packs_dir, get_user_packs_dir
from tacit.core.schemas import CouncilPack

logger = logging.getLogger(__name__)

DEFAULT_PACK_ID = "ai-native-builder"
_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")


def _validate_pack_payload(raw: Any, raw_yaml: str, *, builtin: bool) -> CouncilPack:
    if not isinstance(raw, dict):
        raise ValueError("Council pack YAML must be a mapping object at the top level.")

    pack_id = str(raw.get("pack_id", "")).strip()
    if not _PACK_ID_RE.match(pack_id):
        raise ValueError(
            f"Invalid pack_id {pack_id!r}: must match {_PACK_ID_RE.pattern} (lowercase alphanumeric, '-' or '_')."
        )

    payload = dict(raw)
    payload["pack_id"] = pack_id
    payload["builtin"] = builtin
    payload["raw_yaml"] = raw_yaml

    pack = CouncilPack.model_validate(payload)

    if not (5.0 <= pack.default_threshold <= 10.0):
        raise ValueError("default_threshold must be between 5.0 and 10.0.")
    if pack.max_inbox_cards_per_run < 1:
        raise ValueError("max_inbox_cards_per_run must be at least 1.")

    roles = [seat.role for seat in pack.seats]
    if "specialist" not in roles:
        raise ValueError("Council pack must define at least one seat with role='specialist'.")
    if "red_team" not in roles:
        raise ValueError("Council pack must define at least one seat with role='red_team'.")

    seat_ids = [seat.id for seat in pack.seats]
    if len(seat_ids) != len(set(seat_ids)):
        raise ValueError("Council pack seat IDs must be unique.")

    for key, val in pack.rubric_weights.items():
        if val < 0:
            raise ValueError(f"Rubric weight for {key!r} must be non-negative.")

    return pack


def _load_pack_file(path: Path, *, builtin: bool) -> CouncilPack:
    raw_yaml = path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_yaml)
    return _validate_pack_payload(parsed, raw_yaml, builtin=builtin)


def _iter_yaml_files(directory: Path) -> list[Path]:
    if not directory.exists() or not directory.is_dir():
        return []
    files = list(directory.glob("*.yaml")) + list(directory.glob("*.yml"))
    return sorted(files, key=lambda p: p.name.lower())


def list_packs() -> list[CouncilPack]:
    """Load builtin packs and user custom packs from disk."""
    packs_by_id: dict[str, CouncilPack] = {}

    for path in _iter_yaml_files(get_council_packs_dir()):
        try:
            pack = _load_pack_file(path, builtin=True)
            packs_by_id[pack.pack_id] = pack
        except Exception as exc:
            logger.warning("Skipping invalid builtin council pack %s: %s", path, exc)

    for path in _iter_yaml_files(get_user_packs_dir()):
        try:
            pack = _load_pack_file(path, builtin=False)
            packs_by_id[pack.pack_id] = pack
        except Exception as exc:
            logger.warning("Skipping invalid user council pack %s: %s", path, exc)

    ordered = list(packs_by_id.values())
    ordered.sort(key=lambda p: (0 if p.pack_id == DEFAULT_PACK_ID else 1, not p.builtin, p.pack_id))
    return ordered


def get_pack(pack_id: str, *, strict: bool = False) -> CouncilPack:
    """Return a council pack by ID, falling back to the default pack unless strict=True."""
    packs = list_packs()
    target = pack_id.strip() if pack_id else DEFAULT_PACK_ID
    for pack in packs:
        if pack.pack_id == target:
            return pack

    if strict:
        raise KeyError(f"Unknown council pack: {target!r}")

    for pack in packs:
        if pack.pack_id == DEFAULT_PACK_ID:
            return pack
    if packs:
        return packs[0]
    raise RuntimeError(
        f"No valid council packs found in {get_council_packs_dir()} or {get_user_packs_dir()}."
    )


def save_custom_pack(yaml_text: str) -> CouncilPack:
    """Safely validate and persist a user-defined council pack YAML file."""
    if not yaml_text or not yaml_text.strip():
        raise ValueError("Pack YAML text cannot be empty.")

    try:
        parsed = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML syntax: {exc}") from exc

    pack = _validate_pack_payload(parsed, yaml_text, builtin=False)

    user_dir = get_user_packs_dir().resolve()
    user_dir.mkdir(parents=True, exist_ok=True)
    dest = (user_dir / f"{pack.pack_id}.yaml").resolve()
    if dest.parent != user_dir:
        raise ValueError("Resolved pack path escapes user packs directory.")

    dest.write_text(yaml_text if yaml_text.endswith("\n") else yaml_text + "\n", encoding="utf-8")
    return pack
