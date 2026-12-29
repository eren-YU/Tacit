"""Taste Constitution formatting, dismissal-to-rule conversion, and penalty scoring."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, cast

from tacit.core.schemas import ProposalCard, TasteRule, TasteRuleKind

if TYPE_CHECKING:
    from tacit.core.db import TacitDB

_VALID_KINDS: set[str] = {"accept_pattern", "dismiss_rule", "tone_preference", "hard_ban"}
_DEFAULT_WEIGHTS: dict[TasteRuleKind, float] = {
    "hard_ban": 2.5,
    "dismiss_rule": 1.5,
    "tone_preference": 1.2,
    "accept_pattern": 1.0,
}
_DECAY_HALF_LIFE_DAYS = 90.0
_MIN_PERSISTED_WEIGHT = 0.1
_MAX_PERSISTED_WEIGHT = 5.0

_SECTION_LABELS: list[tuple[TasteRuleKind, str]] = [
    ("hard_ban", "HARD BANS（绝对禁令：命中即重罚或拦截）"),
    ("dismiss_rule", "DISMISS RULES（历史拦截规则：避免同类平庸产出）"),
    ("tone_preference", "TONE PREFERENCES（文风与结构偏好）"),
    ("accept_pattern", "ACCEPT PATTERNS（用户认可的高分模式）"),
]

_EN_STOPWORDS = {
    "avoid",
    "never",
    "dont",
    "with",
    "from",
    "that",
    "this",
    "like",
    "into",
    "about",
    "when",
    "your",
    "proposal",
    "skill",
    "article",
    "strategy",
    "rule",
    "make",
    "more",
    "less",
    "very",
    "also",
    "only",
    "just",
    "such",
    "than",
    "them",
    "then",
    "they",
    "will",
    "would",
    "should",
    "could",
    "without",
    "against",
    "using",
    "based",
    "write",
    "writing",
    "generated",
}

_ZH_FRAMING_SPLIT_RE = re.compile(
    r"(?:避免生成类似|避免出现|避免写|避免使用|不要生成|不要写|不要出现|不要使用|"
    r"禁止出现|禁止使用|禁止生成|拦截类似|拦截包含|少写|少用|严禁|拒绝|"
    r"类似|因为|缺乏|缺少|过于|太泛|提案|卡片|内容|标题|文章|策略|技能|风格|以及|并且|或者|的是)"
)
_QUOTED_RE = re.compile(r'[「"“\'《]([^」"”\'》]{2,40})[」"”\'》]')
_EN_WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{3,}")
_ZH_CHUNK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def format_taste_constitution(rules: list[TasteRule]) -> str:
    """Build a structured prompt block ordered by active rule priority and weight."""
    active_rules = [r for r in rules if r.active and r.rule_text.strip()]
    if not active_rules:
        return (
            "## Taste Constitution\n"
            "当前暂无自定义品味规则；默认执行最高强度反水词、强锚点证据与高可执行密度标准。"
        )

    active_rules.sort(key=lambda r: (-r.weight, r.created_at))
    lines = ["## Taste Constitution（用户品味宪法，严格遵守）"]
    for kind, header in _SECTION_LABELS:
        bucket = [r for r in active_rules if r.kind == kind]
        if not bucket:
            continue
        lines.append(f"\n### {header}")
        for rule in bucket:
            lines.append(f"- [weight={rule.weight:.1f}] {rule.rule_text.strip()}")
    return "\n".join(lines)


def create_rule_from_dismiss(
    proposal: ProposalCard,
    reason: str,
    rule_kind: str = "dismiss_rule",
    custom_text: str = "",
) -> TasteRule:
    """Convert a user proposal dismissal and optional feedback into a persisted TasteRule."""
    normalized_kind: TasteRuleKind = (
        cast(TasteRuleKind, rule_kind) if rule_kind in _VALID_KINDS else "dismiss_rule"
    )
    clean_custom = custom_text.strip()
    clean_reason = reason.strip()

    if clean_custom:
        rule_text = clean_custom
    elif clean_reason:
        tag = f"「{proposal.scarcity_tag}」" if proposal.scarcity_tag else ""
        rule_text = (
            f"避免生成 [{proposal.proposal_type}]{tag} 类似「{proposal.title[:60]}」的提案：{clean_reason}"
        )
    else:
        rule_text = (
            f"降低与 [{proposal.proposal_type}]「{proposal.title[:60]}」同构的选题权重，要求更强证据链与差异化切口。"
        )

    return TasteRule(
        rule_id=f"tr_{uuid.uuid4().hex[:12]}",
        kind=normalized_kind,
        rule_text=rule_text,
        source_proposal_id=proposal.proposal_id,
        weight=_DEFAULT_WEIGHTS[normalized_kind],
        active=True,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def _extract_rule_terms(rule_text: str) -> tuple[list[str], list[str]]:
    """Return (exact_quoted_phrases, keyword_tokens) from a taste rule."""
    quoted: list[str] = []
    seen_q: set[str] = set()
    for match in _QUOTED_RE.findall(rule_text):
        phrase = match.strip()
        low = phrase.lower()
        if phrase and low not in seen_q:
            seen_q.add(low)
            quoted.append(phrase)

    keywords: list[str] = []
    seen_k: set[str] = set()
    for tok in _EN_WORD_RE.findall(rule_text):
        low = tok.lower()
        if low in _EN_STOPWORDS or low in seen_k:
            continue
        seen_k.add(low)
        keywords.append(low)

    stripped = _ZH_FRAMING_SPLIT_RE.sub(" ", rule_text)
    for chunk in _ZH_CHUNK_RE.findall(stripped):
        if len(chunk) <= 6:
            if chunk not in seen_k:
                seen_k.add(chunk)
                keywords.append(chunk)
        else:
            # Extract 2-char/3-char stems? Keep 2-6 char subphrases cleanly without noise
            for span in (chunk[:4], chunk[-4:]):
                if span not in seen_k:
                    seen_k.add(span)
                    keywords.append(span)
            for idx in range(0, len(chunk) - 2, 2):
                tri = chunk[idx : idx + 3]
                if tri not in seen_k:
                    seen_k.add(tri)
                    keywords.append(tri)

    return quoted, keywords


def _term_in_text(term: str, text_lower: str) -> bool:
    low = term.lower()
    if term.isascii():
        return bool(re.search(rf"\b{re.escape(low)}\b", text_lower))
    return low in text_lower


def evaluate_taste_penalties(rules: list[TasteRule], text: str) -> tuple[float, list[str]]:
    """Check lightweight phrase/keyword overlaps against active hard_ban and dismiss_rule items."""
    if not rules or not text:
        return 0.0, []

    text_lower = text.lower()
    total_penalty = 0.0
    hits: list[str] = []

    for rule in sorted(rules, key=lambda r: (-r.weight, r.created_at)):
        if not rule.active or rule.kind not in ("hard_ban", "dismiss_rule"):
            continue
        quoted, keywords = _extract_rule_terms(rule.rule_text)
        matched_terms: list[str] = []

        for phrase in quoted:
            if _term_in_text(phrase, text_lower):
                matched_terms.append(phrase)

        kw_hits = [kw for kw in keywords if _term_in_text(kw, text_lower)]
        # Trigger on quoted phrase match, single exact short-rule keyword, or >=2 keyword overlaps
        triggered = False
        if matched_terms:
            triggered = True
        elif len(keywords) == 1 and kw_hits:
            triggered = True
            matched_terms.extend(kw_hits)
        elif len(kw_hits) >= 2:
            triggered = True
            matched_terms.extend(kw_hits[:3])

        if triggered:
            unique_terms = list(dict.fromkeys(matched_terms))[:3]
            base = 1.8 if rule.kind == "hard_ban" else 0.85
            penalty = base * min(max(rule.weight, 0.5), 3.0)
            total_penalty += penalty
            hits.append(f"[{rule.kind}] 命中 {', '.join(unique_terms)} ({rule.rule_text[:60]})")

    return round(min(5.0, total_penalty), 2), hits


def default_weight(kind: str) -> float:
    """Return the baseline weight for a taste rule kind."""
    return _DEFAULT_WEIGHTS.get(cast(TasteRuleKind, kind), 1.0)


def _parse_iso_datetime(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.strptime(raw[:10], "%Y-%m-%d")
        except ValueError:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_decayed_weight(
    kind: str,
    accept_count: int,
    dismiss_count: int,
    created_at: str,
    now: datetime | None = None,
) -> float:
    """Compute alpha/beta count-decayed taste rule weight with a 90-day half-life.

    Formula: ``default_weight(kind) * (alpha / (alpha + beta)) * (0.5 ** (age_days / 90.0))``
    where ``alpha = max(0, accept_count)`` and ``beta = max(0, dismiss_count)``.
    """
    base = default_weight(kind)
    alpha = max(0.0, float(accept_count or 0))
    beta = max(0.0, float(dismiss_count or 0))
    total = alpha + beta
    ratio = (alpha / total) if total > 0.0 else 0.5

    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    else:
        ref_now = ref_now.astimezone(timezone.utc)

    created_dt = _parse_iso_datetime(created_at)
    age_days = max(0.0, (ref_now - created_dt).total_seconds() / 86400.0) if created_dt else 0.0
    decay = 0.5 ** (age_days / _DECAY_HALF_LIFE_DAYS)
    return round(base * ratio * decay, 4)


def record_taste_feedback(
    db: TacitDB,
    rule_id: str,
    accepted: bool,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Increment accept_count or dismiss_count for a taste rule and recompute its decayed weight."""
    clean_id = (rule_id or "").strip()
    if not clean_id:
        return None

    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    else:
        ref_now = ref_now.astimezone(timezone.utc)
    updated_at = ref_now.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    with db._lock, db._conn() as conn:
        row = conn.execute(
            """
            SELECT rule_id, kind, rule_text, source_proposal_id, weight, active,
                   created_at, accept_count, dismiss_count, updated_at
            FROM taste_rules
            WHERE rule_id = ?
            """,
            (clean_id,),
        ).fetchone()
        if row is None:
            return None

        accept_count = int(row["accept_count"] if row["accept_count"] is not None else 1)
        dismiss_count = int(row["dismiss_count"] if row["dismiss_count"] is not None else 1)
        if accepted:
            accept_count += 1
        else:
            dismiss_count += 1

        raw_weight = compute_decayed_weight(
            str(row["kind"]),
            accept_count,
            dismiss_count,
            str(row["created_at"]),
            now=ref_now,
        )
        # Keep stored weight inside TasteRule schema bounds [0.1, 5.0].
        persisted_weight = round(
            max(_MIN_PERSISTED_WEIGHT, min(_MAX_PERSISTED_WEIGHT, raw_weight)),
            4,
        )
        conn.execute(
            """
            UPDATE taste_rules
            SET accept_count = ?, dismiss_count = ?, weight = ?, updated_at = ?
            WHERE rule_id = ?
            """,
            (accept_count, dismiss_count, persisted_weight, updated_at, clean_id),
        )

    return {
        "rule_id": str(row["rule_id"]),
        "kind": str(row["kind"]),
        "rule_text": str(row["rule_text"]),
        "source_proposal_id": str(row["source_proposal_id"]),
        "weight": persisted_weight,
        "decayed_weight": raw_weight,
        "active": bool(row["active"]),
        "created_at": str(row["created_at"]),
        "accept_count": accept_count,
        "dismiss_count": dismiss_count,
        "updated_at": updated_at,
    }
