"""Capture a real local bundle/folio day snapshot into a private replay case."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import yaml

from tacit.core.config import get_bundles_dir, get_folios_dir, get_replay_dir
from tacit.replay.runner import build_case_prompt, save_cassette

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SAFE_CASE_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _write_private_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(str(tmp), str(path))
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def capture_day_case(
    day: str,
    *,
    out_dir: Path | None = None,
    case_name: str = "",
) -> Path:
    """Snapshot bundles/<day>/ (and optional folios/<day>.json) as a replay case.

    Defaults to storing under ~/.tacit/replay/<case_name>/ (respecting TACIT_HOME).
    """
    clean_day = (day or "").strip()
    if not _DAY_RE.match(clean_day):
        raise ValueError(f"Invalid day format {day!r}; expected YYYY-MM-DD.")

    src_bundle = get_bundles_dir() / clean_day
    if not src_bundle.exists() or not src_bundle.is_dir():
        raise FileNotFoundError(f"Bundle directory not found for {clean_day}: {src_bundle}")
    if not (src_bundle / "manifest.json").exists():
        raise FileNotFoundError(f"Bundle manifest missing for {clean_day}: {src_bundle / 'manifest.json'}")

    resolved_name = (case_name or f"case-{clean_day}").strip()
    if not _SAFE_CASE_RE.match(resolved_name) or resolved_name in {".", ".."}:
        raise ValueError(f"Invalid case_name {case_name!r}; use letters, digits, '.', '_', or '-'.")

    root = Path(out_dir) if out_dir is not None else get_replay_dir()
    case_dir = root / resolved_name
    bundle_dst = case_dir / "bundle"
    bundle_dst.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src_bundle, bundle_dst, dirs_exist_ok=True)

    starter_expect = {
        "case": resolved_name,
        "description": f"Captured replay case for {clean_day}",
        "editorial_style": "press",
        "min_evidence_coverage": 0.8,
        "max_invalid_evidence": 0,
        "max_headline_length": 40,
        "max_tile_title_length": 14,
        "min_tiles": 1,
        "max_tiles": 6,
        "min_must_mention_hit_rate": 1.0,
        "must_mention": [],
        "banned_terms_extra": [],
        "knowledge": {
            "must_extract": [],
            "must_not_extract": [],
        },
    }
    expect_path = case_dir / "expect.yaml"
    if not expect_path.exists():
        _write_private_text(
            expect_path,
            yaml.safe_dump(starter_expect, allow_unicode=True, sort_keys=False),
        )

    folio_path = get_folios_dir() / f"{clean_day}.json"
    if folio_path.exists():
        raw_folio = folio_path.read_text(encoding="utf-8")
        _system, _user, prompt_digest = build_case_prompt(case_dir)
        save_cassette(case_dir, prompt_digest, raw_folio)

    return case_dir
