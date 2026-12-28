"""Programmatic anchor verification and anti-slop scoring gate."""

from __future__ import annotations

import re
from typing import Any

from tacit.core.db import TacitDB

SLOP_TERMS: list[str] = [
    # Chinese AI clichés & empty corporate buzzwords
    "总而言之",
    "赋能",
    "不言而喻",
    "毋庸置疑",
    "综上所述",
    "值得注意",
    "闭环赋能",
    "抓手",
    "范式革命",
    "生态闭环",
    "降本增效",
    "底层逻辑",
    "打通闭环",
    "全链路赋能",
    "未来可期",
    "不可或缺",
    "众所周知",
    "毫无疑问",
    "一文读懂",
    "深度剖析",
    "颠覆性创新",
    # English AI clichés & filler
    "delve",
    "tapestry",
    "game-changer",
    "game changer",
    "leverage synergy",
    "in conclusion",
    "it is worth noting",
    "paradigm shift",
    "cutting-edge",
    "unlock the power",
    "seamlessly integrate",
    "holistic approach",
    "testament to",
    "navigate the landscape",
    "ever-evolving",
    "synergy",
]

_ASCII_PATTERN_CACHE: dict[str, re.Pattern[str]] = {
    term: re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
    for term in SLOP_TERMS
    if term.isascii()
}


def find_slop_terms(text: str) -> list[str]:
    """Return unique AI cliché / slop terms detected in the supplied text."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for term in SLOP_TERMS:
        key = term.lower()
        if key in seen:
            continue
        if term.isascii():
            matched = bool(_ASCII_PATTERN_CACHE[term].search(text))
        else:
            matched = term in text
        if matched:
            seen.add(key)
            found.append(term)
    return found


def verify_proposal_grounding(
    db: TacitDB,
    anchor_event_ids: list[str],
    artifact_markdown: str,
    sharp_claim: str,
) -> dict[str, Any]:
    """Verify event anchor existence in SQLite and compute anti-slop penalties."""
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in anchor_event_ids or []:
        eid = str(raw_id).strip()
        if eid and eid not in seen:
            seen.add(eid)
            clean_ids.append(eid)

    existing = db.existing_event_ids(clean_ids) if clean_ids else set()
    verified_ids = [eid for eid in clean_ids if eid in existing]
    missing_ids = [eid for eid in clean_ids if eid not in existing]
    verified_anchor_ratio = round(len(verified_ids) / len(clean_ids), 4) if clean_ids else 0.0

    combined_text = f"{sharp_claim or ''}\n{artifact_markdown or ''}"
    slop_terms_found = find_slop_terms(combined_text)
    slop_penalty = min(10.0, round(len(slop_terms_found) * 1.5, 2))
    anti_slop_score = max(0.0, round(10.0 - slop_penalty, 2))
    passes_hard_anchors = verified_anchor_ratio >= 0.8 and len(verified_ids) >= 1

    return {
        "verified_ids": verified_ids,
        "missing_ids": missing_ids,
        "verified_anchor_ratio": verified_anchor_ratio,
        "slop_terms_found": slop_terms_found,
        "slop_penalty": slop_penalty,
        "anti_slop_score": anti_slop_score,
        "passes_hard_anchors": passes_hard_anchors,
    }
