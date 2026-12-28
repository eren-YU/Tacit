"""Safe atomic shipper for SKILL.md artifacts with frontmatter enforcement and backups."""

from __future__ import annotations

import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from tacit.core.schemas import ProposalCard

_INVALID_SLUG_CHARS = re.compile(r"[^a-z0-9_-]+")
_MULTI_HYPHEN = re.compile(r"-{2,}")
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def _safe_id_suffix(proposal_id: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "", proposal_id.lower())
    return (cleaned or "artifact")[:8]


def derive_skill_slug(proposal: ProposalCard) -> str:
    """Derive a path-traversal-safe kebab-case skill folder name."""
    raw = (proposal.artifact_name or "").strip() or (proposal.title or "").strip()
    # Strip any trailing SKILL.md or markdown extension and path separators.
    raw = raw.replace("\\", "/")
    if raw.lower().endswith("/skill.md"):
        raw = raw[: -len("/skill.md")]
    raw = raw.rsplit("/", 1)[-1]
    if raw.lower().endswith(".md"):
        raw = raw[:-3]

    normalized = raw.replace("..", " ").strip().lower()
    normalized = re.sub(r"[\s.]+", "-", normalized)
    normalized = _INVALID_SLUG_CHARS.sub("", normalized)
    normalized = _MULTI_HYPHEN.sub("-", normalized).strip("-_")

    if not normalized or normalized in {".", ".."}:
        return f"tacit-skill-{_safe_id_suffix(proposal.proposal_id)}"
    return normalized[:64].strip("-_") or f"tacit-skill-{_safe_id_suffix(proposal.proposal_id)}"


def _default_description(proposal: ProposalCard) -> str:
    candidate = (proposal.sharp_claim or proposal.title or "Forged Tacit skill").strip()
    single_line = re.sub(r"\s+", " ", candidate)
    return single_line[:240]


def _dump_frontmatter(data: dict[str, Any]) -> str:
    dumped = yaml.safe_dump(
        data,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=1000,
    ).strip()
    return f"---\n{dumped}\n---\n"


def _ensure_frontmatter(markdown: str, slug: str, proposal: ProposalCard) -> str:
    """Ensure SKILL.md starts with valid YAML frontmatter containing name and description."""
    content = markdown.lstrip("\ufeff")
    stripped = content.lstrip()
    match = _FRONTMATTER_RE.match(stripped)
    description = _default_description(proposal)

    if match:
        raw_yaml = match.group(1)
        body = stripped[match.end() :]
        try:
            parsed = yaml.safe_load(raw_yaml)
        except yaml.YAMLError:
            parsed = None

        if isinstance(parsed, dict):
            has_name = isinstance(parsed.get("name"), str) and bool(parsed["name"].strip())
            has_desc = (
                isinstance(parsed.get("description"), str) and bool(parsed["description"].strip())
            )
            if has_name and has_desc:
                normalized_text = stripped if stripped.endswith("\n") else f"{stripped}\n"
                return normalized_text

            updated: dict[str, Any] = dict(parsed)
            if not has_name:
                updated["name"] = slug
            if not has_desc:
                updated["description"] = description
            header = _dump_frontmatter(updated)
            body_clean = body.lstrip("\r\n")
            result = f"{header}\n{body_clean}" if body_clean else header
            return result if result.endswith("\n") else f"{result}\n"

    header = _dump_frontmatter({"name": slug, "description": description})
    body_clean = content.lstrip("\r\n")
    result = f"{header}\n{body_clean}" if body_clean else header
    return result if result.endswith("\n") else f"{result}\n"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _backup_if_different(target_file: Path, new_content: str) -> None:
    if not target_file.exists():
        return
    try:
        existing = target_file.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        existing = ""
    if existing == new_content:
        return

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = target_file.with_name(f"{target_file.name}.bak.{timestamp}")
    if backup_path.exists():
        micro_ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup_path = target_file.with_name(f"{target_file.name}.bak.{micro_ts}")
    shutil.copy2(str(target_file), str(backup_path))


def _resolve_targets(target_dirs: list[str], custom_dir: str) -> list[Path]:
    raw_dirs = [*target_dirs]
    if custom_dir and custom_dir.strip():
        raw_dirs.append(custom_dir.strip())

    resolved: list[Path] = []
    seen: set[Path] = set()
    for entry in raw_dirs:
        cleaned = (entry or "").strip()
        if not cleaned:
            continue
        path = Path(cleaned).expanduser().resolve()
        if path not in seen:
            seen.add(path)
            resolved.append(path)
    return resolved


def ship_skill(
    proposal: ProposalCard,
    target_dirs: list[str],
    custom_dir: str = "",
) -> list[str]:
    """Write a skill proposal's SKILL.md atomically to each target skill directory.

    Creates a ``SKILL.md.bak.<timestamp>`` backup beside any existing file whose
    contents differ before replacing it.
    """
    roots = _resolve_targets(target_dirs, custom_dir)
    if not roots:
        raise ValueError("At least one valid target directory is required to ship a skill.")

    slug = derive_skill_slug(proposal)
    final_content = _ensure_frontmatter(proposal.artifact_markdown, slug, proposal)
    written_paths: list[str] = []

    for root in roots:
        skill_dir = (root / slug).resolve()
        if not skill_dir.is_relative_to(root):
            raise ValueError(f"Unsafe skill destination outside target root: {skill_dir}")
        skill_file = (skill_dir / "SKILL.md").resolve()
        if not skill_file.is_relative_to(skill_dir):
            raise ValueError(f"Unsafe SKILL.md destination: {skill_file}")

        skill_dir.mkdir(parents=True, exist_ok=True)
        _backup_if_different(skill_file, final_content)
        _atomic_write_text(skill_file, final_content)
        written_paths.append(str(skill_file))

    return written_paths
