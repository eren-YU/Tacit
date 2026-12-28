"""Multi-stage Tacit Council pipeline: Archaeologist -> Parallel Specialists -> Verifier + Red-Team + Reforge."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, cast
from zoneinfo import ZoneInfo

from tacit.core.config import TacitConfig
from tacit.core.db import TacitDB
from tacit.core.schemas import (
    CouncilPack,
    CouncilRunSummary,
    CouncilSeat,
    DebateTurn,
    IntentEpisode,
    ProposalCard,
    ProposalStatus,
    ProposalType,
    ScoreBreakdown,
    TasteRule,
    TraceEvent,
)
from tacit.council.gateway import (
    PAYLOAD_END_TAG,
    PAYLOAD_START_TAG,
    BaseLLMGateway,
    GatewayResponse,
    create_gateway,
    extract_json_block,
)
from tacit.council.packs import get_pack
from tacit.council.taste_memory import evaluate_taste_penalties, format_taste_constitution
from tacit.council.verifier import verify_proposal_grounding

logger = logging.getLogger(__name__)

_SCORE_KEYS = (
    "evidence_grounding",
    "novelty_scarcity",
    "leverage_reusability",
    "anti_slop_clarity",
    "taste_alignment",
)
_DEFAULT_WEIGHTS: dict[str, float] = {
    "evidence_grounding": 0.25,
    "novelty_scarcity": 0.20,
    "leverage_reusability": 0.20,
    "anti_slop_clarity": 0.20,
    "taste_alignment": 0.15,
}
_VALID_PROPOSAL_TYPES: set[str] = {"skill", "article", "strategy"}
_FRONTMATTER_RE = re.compile(r"^---\s*\n.*?\n---\s*\n", re.DOTALL)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_redact(text: str, secret: str) -> str:
    if secret and len(secret) >= 6:
        return text.replace(secret, "[REDACTED]")
    return text


def _wrap_payload(payload: dict[str, Any]) -> str:
    return (
        f"{PAYLOAD_START_TAG}\n"
        f"{json.dumps(payload, ensure_ascii=False, indent=2)}\n"
        f"{PAYLOAD_END_TAG}"
    )


def _make_preview_excerpt(markdown: str, limit: int = 240) -> str:
    body = _FRONTMATTER_RE.sub("", markdown or "").strip()
    lines: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("> 离线"):
            continue
        lines.append(re.sub(r"[`*_>#]", "", line).strip())
        if sum(len(x) for x in lines) >= limit:
            break
    joined = " ".join(x for x in lines if x)
    if len(joined) > limit:
        return joined[: limit - 1].rstrip() + "…"
    return joined


def _normalize_weights(raw_weights: dict[str, float]) -> dict[str, float]:
    weights = {
        k: float(raw_weights[k]) if k in raw_weights and float(raw_weights[k]) >= 0 else _DEFAULT_WEIGHTS[k]
        for k in _SCORE_KEYS
    }
    total = sum(weights.values())
    if total <= 0:
        return dict(_DEFAULT_WEIGHTS)
    return {k: v / total for k, v in weights.items()}


def _clamp_score(value: Any, default: float = 5.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = default
    return round(min(10.0, max(0.0, num)), 2)


def _build_default_archaeologist_seat() -> CouncilSeat:
    return CouncilSeat(
        id="archaeologist",
        name="Trace Archaeologist",
        role="archaeologist",
        proposal_type=None,
        model_slot="archaeologist",
        charter="筛选高信噪比、包含真实失败与拐点的事件簇，仅引用真实 event_id。",
    )


def _build_default_red_team_seat() -> CouncilSeat:
    return CouncilSeat(
        id="red_team_gatekeeper",
        name="Red-Team Gatekeeper",
        role="red_team",
        proposal_type=None,
        model_slot="red_team",
        charter="严格核验锚点、反水词、稀缺性与杠杆价值，宁缺毋滥。",
    )


def _episode_signal_score(ep: IntentEpisode) -> float:
    return (
        len(ep.dead_ends) * 4.0
        + ep.failure_count * 2.0
        + ep.commit_count * 2.0
        + len(ep.sources) * 2.0
        + (3.0 if ep.invariant_learned else 0.0)
        + (2.0 if ep.breakthrough_outcome else 0.0)
        + min(ep.duration_minutes / 30.0, 4.0)
    )


def _sanitize_slug_filename(raw_name: str, proposal_type: ProposalType, title: str) -> str:
    clean = (raw_name or "").strip().replace("\\", "/")
    if clean and ".." not in clean and not clean.startswith("/"):
        return clean[:80]
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", title.lower()).strip("-")[:44] or f"{proposal_type}-artifact"
    if proposal_type == "skill":
        return f"{slug}/SKILL.md"
    return f"{slug}.md"


@dataclass
class _UsageTracker:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

    def add(self, resp: GatewayResponse) -> None:
        self.input_tokens += max(0, int(resp.input_tokens))
        self.output_tokens += max(0, int(resp.output_tokens))
        total = max(0, int(resp.total_tokens))
        self.total_tokens += total if total else max(0, int(resp.input_tokens) + int(resp.output_tokens))


async def _emit_progress(
    cb: Callable[[dict[str, Any]], Any] | None,
    stage: str,
    message: str,
    percent: float,
    **extra: Any,
) -> None:
    if cb is None:
        return
    payload = {"stage": stage, "message": message, "percent": round(percent, 1), **extra}
    try:
        res = cb(payload)
        if inspect.isawaitable(res):
            await res
    except Exception as exc:
        logger.debug("Progress callback ignored error: %s", exc)


class CouncilPipeline:
    """Orchestrates multi-seat knowledge distillation with hard grounding and anti-slop gates."""

    def __init__(
        self,
        db: TacitDB,
        config: TacitConfig,
        gateway: BaseLLMGateway | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.gateway: BaseLLMGateway = gateway or create_gateway(config.gateway)

    def _window_bounds(self, days: int) -> tuple[str, str, str, str]:
        safe_days = max(1, min(int(days), 365))
        try:
            tz = ZoneInfo(self.config.timezone)
        except Exception:
            tz = timezone.utc
        now_local = datetime.now(tz)
        start_local = (now_local - timedelta(days=safe_days)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_day = start_local.strftime("%Y-%m-%d")
        end_day = now_local.strftime("%Y-%m-%d")
        return (
            start_local.astimezone(timezone.utc).isoformat(),
            now_local.astimezone(timezone.utc).isoformat(),
            start_day,
            end_day,
        )

    @staticmethod
    def _synthesize_fallback_episodes(events: list[TraceEvent]) -> list[IntentEpisode]:
        """Group raw events into compact IntentEpisodes when none have been persisted yet."""
        grouped: dict[str, list[TraceEvent]] = {}
        for ev in events:
            key = f"{ev.day}::{ev.project or ev.source or 'workspace'}"
            grouped.setdefault(key, []).append(ev)

        episodes: list[IntentEpisode] = []
        for idx, (key, bucket) in enumerate(grouped.items()):
            bucket.sort(key=lambda e: e.occurred_at)
            day, proj = key.split("::", 1)
            failures = [e for e in bucket if e.is_error or e.kind == "tool_failure"]
            commits = [e for e in bucket if e.kind == "git_commit"]
            sources = sorted({e.source for e in bucket})
            anchors = [e.event_id for e in (failures[:4] + commits[:3] + bucket[:3])]
            dedup_anchors = list(dict.fromkeys(anchors))[:8]
            episodes.append(
                IntentEpisode(
                    episode_id=f"ep_raw_{day.replace('-', '')}_{idx:03d}",
                    day=day,
                    project=proj,
                    title=bucket[0].title or f"{proj} 工作轨迹 ({len(bucket)} 事件)",
                    started_at=bucket[0].occurred_at,
                    ended_at=bucket[-1].occurred_at,
                    sources=sources,
                    anomaly_trigger=failures[0].excerpt[:160] if failures else bucket[0].excerpt[:160],
                    breakthrough_outcome=commits[-1].excerpt[:180] if commits else bucket[-1].excerpt[:180],
                    anchor_event_ids=dedup_anchors,
                    event_count=len(bucket),
                    failure_count=len(failures),
                    commit_count=len(commits),
                )
            )
        return episodes

    def _compact_episode_dicts(self, episodes: list[IntentEpisode]) -> list[dict[str, Any]]:
        needed_ids: list[str] = []
        for ep in episodes:
            needed_ids.extend(ep.anchor_event_ids[:6])
            for de in ep.dead_ends[:4]:
                needed_ids.extend(de.anchor_event_ids[:2])
        ev_map = {e.event_id: e for e in self.db.get_events_by_ids(list(dict.fromkeys(needed_ids)))}

        compact: list[dict[str, Any]] = []
        for ep in episodes:
            snippets: list[dict[str, str]] = []
            for eid in list(dict.fromkeys(ep.anchor_event_ids))[:5]:
                ev = ev_map.get(eid)
                if ev:
                    snippets.append(
                        {
                            "event_id": ev.event_id,
                            "source": ev.source,
                            "kind": ev.kind,
                            "excerpt": ev.excerpt[:260],
                        }
                    )
            compact.append(
                {
                    "episode_id": ep.episode_id,
                    "day": ep.day,
                    "project": ep.project,
                    "title": ep.title,
                    "duration_minutes": ep.duration_minutes,
                    "sources": ep.sources,
                    "anomaly_trigger": ep.anomaly_trigger[:280],
                    "dead_ends": [
                        {
                            "hypothesis": d.hypothesis[:180],
                            "failure_signal": d.failure_signal[:180],
                            "why_falsified": d.why_falsified[:180],
                            "anchor_event_ids": d.anchor_event_ids[:4],
                        }
                        for d in ep.dead_ends[:4]
                    ],
                    "pivot_signal": ep.pivot_signal[:240],
                    "breakthrough_outcome": ep.breakthrough_outcome[:260],
                    "invariant_learned": ep.invariant_learned[:240],
                    "counterfactual_cost_minutes": ep.counterfactual_cost_minutes,
                    "anchor_event_ids": list(dict.fromkeys(ep.anchor_event_ids))[:10],
                    "event_count": ep.event_count,
                    "failure_count": ep.failure_count,
                    "commit_count": ep.commit_count,
                    "event_snippets": snippets,
                }
            )
        return compact

    @staticmethod
    def _episode_stats_for_candidate(
        candidate: dict[str, Any], episode_map: dict[str, IntentEpisode]
    ) -> dict[str, Any]:
        dead_ends = 0
        failures = 0
        commits = 0
        has_invariant = False
        for eid in candidate.get("episode_ids") or []:
            ep = episode_map.get(str(eid))
            if not ep:
                continue
            dead_ends += len(ep.dead_ends)
            failures += ep.failure_count
            commits += ep.commit_count
            if ep.invariant_learned.strip():
                has_invariant = True
        return {
            "dead_ends": dead_ends,
            "failures": failures,
            "commits": commits,
            "has_invariant": has_invariant,
        }

    def _compute_weighted_score(
        self,
        raw_scores: dict[str, Any],
        verifier: dict[str, Any],
        taste_penalty: float,
        weights: dict[str, float],
    ) -> tuple[float, ScoreBreakdown]:
        evidence = _clamp_score(raw_scores.get("evidence_grounding"), 5.0)
        novelty = _clamp_score(raw_scores.get("novelty_scarcity"), 5.0)
        leverage = _clamp_score(raw_scores.get("leverage_reusability"), 5.0)
        anti_slop = _clamp_score(raw_scores.get("anti_slop_clarity"), 5.0)
        taste = _clamp_score(raw_scores.get("taste_alignment"), 5.0)

        # Hard programmatic guardrails so an LLM cannot hallucinate high marks past real verifier failures
        verified_ratio = float(verifier.get("verified_anchor_ratio") or 0.0)
        verified_count = len(verifier.get("verified_ids") or [])
        slop_terms = list(verifier.get("slop_terms_found") or [])
        verifier_anti_slop = float(
            verifier["anti_slop_score"] if verifier.get("anti_slop_score") is not None else 10.0
        )

        if verified_count == 0:
            evidence = min(evidence, 2.0)
        elif verified_ratio < 0.5:
            evidence = min(evidence, 4.5)
        elif verified_ratio < 0.8:
            evidence = min(evidence, 7.2)

        if slop_terms:
            anti_slop = min(anti_slop, verifier_anti_slop)

        if taste_penalty > 0:
            taste = max(0.0, round(taste - taste_penalty, 2))

        breakdown = ScoreBreakdown(
            evidence_grounding=evidence,
            novelty_scarcity=novelty,
            leverage_reusability=leverage,
            anti_slop_clarity=anti_slop,
            taste_alignment=taste,
            verified_anchor_ratio=round(verified_ratio, 4),
            slop_terms_found=slop_terms,
        )
        weighted = (
            evidence * weights["evidence_grounding"]
            + novelty * weights["novelty_scarcity"]
            + leverage * weights["leverage_reusability"]
            + anti_slop * weights["anti_slop_clarity"]
            + taste * weights["taste_alignment"]
        )
        return round(min(10.0, max(0.0, weighted)), 2), breakdown

    @staticmethod
    def _build_intercept_reason(
        score: float,
        threshold: float,
        verifier: dict[str, Any],
        taste_hits: list[str],
        critique: str,
    ) -> str:
        reasons: list[str] = []
        ratio = float(verifier.get("verified_anchor_ratio") or 0.0)
        verified_count = len(verifier.get("verified_ids") or [])
        if verified_count == 0:
            reasons.append("零有效事件锚点（无法溯源）")
        elif ratio < 0.5:
            reasons.append(f"锚点核验率过低 ({ratio:.0%} < 50%)")
        if verifier.get("slop_terms_found"):
            reasons.append(f"命中 AI 套话: {', '.join(verifier['slop_terms_found'][:4])}")
        if taste_hits:
            reasons.append(f"违背品味规则 ({len(taste_hits)} 条)")
        if score < threshold:
            reasons.append(f"红队评分 {score:.2f} < 阈值 {threshold:.2f}")
        if not reasons and critique:
            return critique[:220]
        head = "；".join(reasons)
        if critique:
            return f"{head} | {critique[:160]}"
        return head

    async def _run_archaeologist(
        self,
        seat: CouncilSeat,
        compact_episodes: list[dict[str, Any]],
        taste_constitution: str,
        usage: _UsageTracker,
    ) -> tuple[dict[str, Any], DebateTurn]:
        system = (
            f"你是 Tacit 委员会的「{seat.name}」。\n"
            f"职责：{seat.charter}\n"
            f"重点信号：{'; '.join(seat.focus_signals)}\n"
            f"反模式：{'; '.join(seat.anti_patterns)}\n"
            f"{taste_constitution}\n"
            "严格只输出 JSON 对象，包含字段：\n"
            '{"briefing_summary": "...", "priority_episodes": [{"episode_id": "...", "project": "...", '
            '"title": "...", "signal_summary": "...", "core_invariant": "...", "anchor_event_ids": ["..."]}]}'
        )
        user = (
            "请从下列真实事件簇中筛选最高信噪比的候选集群，绝不编造不存在的 event_id 或事实：\n"
            + _wrap_payload({"stage": "archaeologist", "episodes": compact_episodes})
        )
        resp = await self.gateway.complete(system, user, model_slot="archaeologist", json_mode=True)
        usage.add(resp)
        try:
            parsed = extract_json_block(resp.text)
            if not isinstance(parsed, dict):
                parsed = {"briefing_summary": resp.text[:400], "priority_episodes": []}
        except ValueError:
            parsed = {
                "briefing_summary": resp.text[:400] or "考古学家返回非结构化简报，回退至原始高信号集群。",
                "priority_episodes": [],
            }
        turn = DebateTurn(
            round=0,
            speaker=seat.name,
            role="archaeologist",
            verdict="propose",
            score=None,
            content=str(parsed.get("briefing_summary") or "完成高信噪比轨迹筛选。")[:600],
            created_at=_now_iso(),
        )
        return parsed, turn

    async def _run_specialist_seat(
        self,
        seat: CouncilSeat,
        briefing: dict[str, Any],
        compact_episodes: list[dict[str, Any]],
        valid_episode_ids: set[str],
        taste_constitution: str,
        usage: _UsageTracker,
    ) -> list[tuple[CouncilSeat, dict[str, Any], DebateTurn]]:
        target_type: ProposalType = seat.proposal_type or "skill"
        system = (
            f"你是 Tacit 委员会专家席位「{seat.name}」，负责产出 `{target_type}` 提案。\n"
            f"职责：{seat.charter}\n"
            f"重点信号：{'; '.join(seat.focus_signals)}\n"
            f"严禁反模式：{'; '.join(seat.anti_patterns)}\n"
            f"{taste_constitution}\n"
            "零废话纪律：若当前轨迹没有足够硬核且稀缺的素材，请直接返回 {\"candidates\": []}，绝不凑数！\n"
            "禁用 AI 套话：总而言之、赋能、不言而喻、毋庸置疑、综上所述、值得注意、抓手、闭环赋能、范式革命、"
            "delve、tapestry、game-changer、in conclusion、it is worth noting。\n"
            "严格只输出 JSON 对象：\n"
            '{"candidates": [{"proposal_type": "'
            + target_type
            + '", "title": "...", "sharp_claim": "...", "why_survived": "...", '
            '"artifact_name": "...", "artifact_markdown": "...", "scarcity_tag": "...", '
            '"estimated_leverage": "...", "anchor_event_ids": ["..."], "episode_ids": ["..."], "project": "..."}]}'
        )
        user = (
            "请基于考古简报与下列真实轨迹产出最多 2 张最高信念候选提案（必须精确引用真实 anchor_event_ids 与 episode_ids）：\n"
            + _wrap_payload(
                {
                    "stage": "specialist",
                    "seat_id": seat.id,
                    "proposal_type": target_type,
                    "briefing": briefing,
                    "episodes": compact_episodes,
                }
            )
        )
        resp = await self.gateway.complete(system, user, model_slot=seat.model_slot, json_mode=True)
        usage.add(resp)

        try:
            parsed = extract_json_block(resp.text)
        except ValueError as exc:
            logger.warning("Specialist %s returned non-JSON output: %s", seat.id, exc)
            return []

        raw_list: list[Any] = []
        if isinstance(parsed, dict):
            raw_list = parsed.get("candidates") if isinstance(parsed.get("candidates"), list) else []
            if not raw_list and parsed.get("title") and parsed.get("artifact_markdown"):
                raw_list = [parsed]
        elif isinstance(parsed, list):
            raw_list = parsed

        results: list[tuple[CouncilSeat, dict[str, Any], DebateTurn]] = []
        for item in raw_list[:2]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            artifact_md = str(item.get("artifact_markdown") or "").strip()
            if not title or not artifact_md:
                continue
            ptype_raw = str(item.get("proposal_type") or target_type).strip()
            ptype: ProposalType = (
                cast(ProposalType, ptype_raw) if ptype_raw in _VALID_PROPOSAL_TYPES else target_type
            )
            anchors = [
                str(eid).strip()
                for eid in (item.get("anchor_event_ids") or [])
                if str(eid).strip()
            ]
            ep_ids = [
                str(eid).strip()
                for eid in (item.get("episode_ids") or [])
                if str(eid).strip() and (not valid_episode_ids or str(eid).strip() in valid_episode_ids)
            ]
            candidate = {
                "proposal_type": ptype,
                "title": title[:140],
                "sharp_claim": str(item.get("sharp_claim") or title).strip()[:400],
                "why_survived": str(item.get("why_survived") or "").strip()[:360],
                "artifact_name": _sanitize_slug_filename(str(item.get("artifact_name") or ""), ptype, title),
                "artifact_markdown": artifact_md,
                "scarcity_tag": str(item.get("scarcity_tag") or "").strip()[:32],
                "estimated_leverage": str(item.get("estimated_leverage") or "").strip()[:120],
                "anchor_event_ids": list(dict.fromkeys(anchors)),
                "episode_ids": list(dict.fromkeys(ep_ids)),
                "project": str(item.get("project") or "").strip()[:80],
            }
            turn = DebateTurn(
                round=1,
                speaker=seat.name,
                role="specialist",
                verdict="propose",
                score=None,
                content=f"提出 [{ptype}]「{candidate['title']}」：{candidate['sharp_claim'][:240]}",
                created_at=_now_iso(),
            )
            results.append((seat, candidate, turn))
        return results

    async def _run_red_team_eval(
        self,
        red_team_seat: CouncilSeat,
        candidate: dict[str, Any],
        verifier: dict[str, Any],
        taste_penalty: float,
        taste_hits: list[str],
        episode_stats: dict[str, Any],
        taste_constitution: str,
        weights: dict[str, float],
        threshold: float,
        round_num: int,
        usage: _UsageTracker,
    ) -> tuple[float, ScoreBreakdown, str, DebateTurn]:
        system = (
            f"你是 Tacit 委员会的「{red_team_seat.name}」。\n"
            f"职责：{red_team_seat.charter}\n"
            f"关注点：{'; '.join(red_team_seat.focus_signals)}\n"
            f"反模式：{'; '.join(red_team_seat.anti_patterns)}\n"
            f"{taste_constitution}\n"
            f"当前通行阈值：{threshold:.2f} / 10.0。严禁手软凑数。\n"
            "严格只输出 JSON 对象：\n"
            '{"evidence_grounding": 0-10, "novelty_scarcity": 0-10, "leverage_reusability": 0-10, '
            '"anti_slop_clarity": 0-10, "taste_alignment": 0-10, '
            '"critique": "锋利具体指出缺陷或为何放行", "why_survived": "若通过，一句话说明为何稀缺", '
            '"verdict": "pass|critique|reject"}'
        )
        user = "请结合程序化核验报告审视该提案：\n" + _wrap_payload(
            {
                "stage": "red_team",
                "threshold": threshold,
                "round": round_num,
                "rubric_weights": weights,
                "candidate": candidate,
                "verifier": verifier,
                "taste_penalty": taste_penalty,
                "taste_hits": taste_hits,
                "episode_stats": episode_stats,
            }
        )
        resp = await self.gateway.complete(system, user, model_slot="red_team", json_mode=True)
        usage.add(resp)

        try:
            parsed = extract_json_block(resp.text)
            if not isinstance(parsed, dict):
                parsed = {}
        except ValueError:
            parsed = {"critique": resp.text[:400]}

        score, breakdown = self._compute_weighted_score(parsed, verifier, taste_penalty, weights)
        critique = str(parsed.get("critique") or "").strip()[:800]
        if parsed.get("why_survived") and not candidate.get("why_survived"):
            candidate["why_survived"] = str(parsed["why_survived"]).strip()[:360]

        passes = (
            score >= threshold
            and float(verifier.get("verified_anchor_ratio") or 0.0) >= 0.5
            and len(verifier.get("verified_ids") or []) >= 1
        )
        verdict = "pass" if passes else ("reject" if score < 7.0 else "critique")
        turn = DebateTurn(
            round=round_num,
            speaker=red_team_seat.name,
            role="red_team",
            verdict=verdict,  # type: ignore[arg-type]
            score=score,
            content=critique or f"红队评分 {score:.2f} / 10.0。",
            created_at=_now_iso(),
        )
        return score, breakdown, critique, turn

    async def _run_revision(
        self,
        seat: CouncilSeat,
        candidate: dict[str, Any],
        verifier: dict[str, Any],
        critique: str,
        taste_hits: list[str],
        taste_constitution: str,
        round_num: int,
        usage: _UsageTracker,
        *,
        is_reforge: bool = False,
        instruction: str = "",
        evidence_snippets: list[dict[str, str]] | None = None,
    ) -> tuple[dict[str, Any], DebateTurn]:
        stage_label = "reforge" if is_reforge else "revise"
        system = (
            f"你是 Tacit 委员会席位「{seat.name}」。\n"
            f"职责：{seat.charter}\n"
            f"{taste_constitution}\n"
            "任务：依据批评意见或用户重锻指令重写提案。删掉全部 AI 套话与空洞铺垫，"
            "仅保留可被 verified_ids 证明的真实锚点，提升密度与可执行性。\n"
            "严格只输出 JSON 对象：\n"
            '{"title": "...", "sharp_claim": "...", "why_survived": "...", '
            '"artifact_name": "...", "artifact_markdown": "...", "scarcity_tag": "...", '
            '"estimated_leverage": "...", "anchor_event_ids": ["..."]}'
        )
        user = (
            ("请根据用户指令重锻以下提案：\n" if is_reforge else "请根据红队批评与核验报告完成第二轮修订：\n")
            + _wrap_payload(
                {
                    "stage": stage_label,
                    "candidate": candidate,
                    "verifier": verifier,
                    "critique": critique,
                    "instruction": instruction or critique,
                    "taste_hits": taste_hits,
                    "evidence_snippets": evidence_snippets or [],
                }
            )
        )
        resp = await self.gateway.complete(system, user, model_slot=seat.model_slot, json_mode=True)
        usage.add(resp)

        revised = dict(candidate)
        try:
            parsed = extract_json_block(resp.text)
            if isinstance(parsed, dict):
                for key in (
                    "title",
                    "sharp_claim",
                    "why_survived",
                    "artifact_name",
                    "artifact_markdown",
                    "scarcity_tag",
                    "estimated_leverage",
                ):
                    val = str(parsed.get(key) or "").strip()
                    if val:
                        revised[key] = val
                if isinstance(parsed.get("anchor_event_ids"), list) and parsed["anchor_event_ids"]:
                    revised["anchor_event_ids"] = list(
                        dict.fromkeys(str(x).strip() for x in parsed["anchor_event_ids"] if str(x).strip())
                    )
        except ValueError as exc:
            logger.warning("Revision output not valid JSON for %s: %s", seat.id, exc)

        revised["artifact_name"] = _sanitize_slug_filename(
            str(revised.get("artifact_name") or ""),
            cast(ProposalType, revised.get("proposal_type") or "skill"),
            str(revised.get("title") or "artifact"),
        )
        turn = DebateTurn(
            round=round_num,
            speaker=seat.name,
            role="specialist",
            verdict="reforge" if is_reforge else "revise",
            score=None,
            content=(
                f"已按指令重锻「{revised['title']}」并收敛证据锚点。"
                if is_reforge
                else f"已依据红队批评修订「{revised['title']}」，清理水词并收紧论证。"
            ),
            created_at=_now_iso(),
        )
        return revised, turn

    @staticmethod
    def _verifier_turn(verifier: dict[str, Any], round_num: int) -> DebateTurn:
        ratio = float(verifier.get("verified_anchor_ratio") or 0.0)
        slop = list(verifier.get("slop_terms_found") or [])
        slop_note = f"；检出水词 {len(slop)} 个: {', '.join(slop[:5])}" if slop else "；零 AI 水词"
        return DebateTurn(
            round=round_num,
            speaker="Anchor Verifier",
            role="verifier",
            verdict="anchor_check",
            score=round(ratio * 10.0, 2),
            content=(
                f"锚点核验：有效 {len(verifier.get('verified_ids') or [])} / "
                f"缺失 {len(verifier.get('missing_ids') or [])}（核验率 {ratio:.0%}）{slop_note}。"
            ),
            created_at=_now_iso(),
        )

    async def _evaluate_candidate(
        self,
        *,
        sem: asyncio.Semaphore,
        run_id: str,
        pack: CouncilPack,
        seat: CouncilSeat,
        red_team_seat: CouncilSeat,
        candidate: dict[str, Any],
        initial_turn: DebateTurn,
        archaeologist_turn: DebateTurn,
        episode_map: dict[str, IntentEpisode],
        taste_rules: list[TasteRule],
        taste_constitution: str,
        weights: dict[str, float],
        threshold: float,
        usage: _UsageTracker,
    ) -> ProposalCard:
        async with sem:
            debate_log: list[DebateTurn] = [archaeologist_turn, initial_turn]
            ep_stats = self._episode_stats_for_candidate(candidate, episode_map)

            # Round 1 verification + taste check + Red-Team
            verifier_r1 = verify_proposal_grounding(
                self.db,
                candidate.get("anchor_event_ids") or [],
                candidate.get("artifact_markdown") or "",
                candidate.get("sharp_claim") or "",
            )
            debate_log.append(self._verifier_turn(verifier_r1, round_num=1))

            text_r1 = f"{candidate['title']}\n{candidate['sharp_claim']}\n{candidate['artifact_markdown']}"
            taste_pen_r1, taste_hits_r1 = evaluate_taste_penalties(taste_rules, text_r1)
            score_r1, breakdown_r1, critique_r1, rt_turn_r1 = await self._run_red_team_eval(
                red_team_seat,
                candidate,
                verifier_r1,
                taste_pen_r1,
                taste_hits_r1,
                ep_stats,
                taste_constitution,
                weights,
                threshold,
                1,
                usage,
            )
            debate_log.append(rt_turn_r1)

            best_candidate = candidate
            best_verifier = verifier_r1
            best_score = score_r1
            best_breakdown = breakdown_r1
            best_critique = critique_r1
            best_taste_hits = taste_hits_r1

            # Round 2 revision if in refinement band [7.0, threshold)
            if 7.0 <= score_r1 < threshold and self.config.max_refinement_rounds >= 2:
                revised_cand, revise_turn = await self._run_revision(
                    seat,
                    candidate,
                    verifier_r1,
                    critique_r1,
                    taste_hits_r1,
                    taste_constitution,
                    round_num=2,
                    usage=usage,
                )
                debate_log.append(revise_turn)

                verifier_r2 = verify_proposal_grounding(
                    self.db,
                    revised_cand.get("anchor_event_ids") or [],
                    revised_cand.get("artifact_markdown") or "",
                    revised_cand.get("sharp_claim") or "",
                )
                debate_log.append(self._verifier_turn(verifier_r2, round_num=2))

                text_r2 = (
                    f"{revised_cand['title']}\n{revised_cand['sharp_claim']}\n"
                    f"{revised_cand['artifact_markdown']}"
                )
                taste_pen_r2, taste_hits_r2 = evaluate_taste_penalties(taste_rules, text_r2)
                score_r2, breakdown_r2, critique_r2, rt_turn_r2 = await self._run_red_team_eval(
                    red_team_seat,
                    revised_cand,
                    verifier_r2,
                    taste_pen_r2,
                    taste_hits_r2,
                    ep_stats,
                    taste_constitution,
                    weights,
                    threshold,
                    2,
                    usage,
                )
                debate_log.append(rt_turn_r2)

                r2_passes = (
                    score_r2 >= threshold
                    and float(verifier_r2.get("verified_anchor_ratio") or 0.0) >= 0.5
                    and len(verifier_r2.get("verified_ids") or []) >= 1
                )
                if r2_passes or score_r2 >= score_r1:
                    best_candidate = revised_cand
                    best_verifier = verifier_r2
                    best_score = score_r2
                    best_breakdown = breakdown_r2
                    best_critique = critique_r2
                    best_taste_hits = taste_hits_r2

            verified_ratio = float(best_verifier.get("verified_anchor_ratio") or 0.0)
            verified_count = len(best_verifier.get("verified_ids") or [])
            passes = best_score >= threshold and verified_ratio >= 0.5 and verified_count >= 1
            status: ProposalStatus = "inbox" if passes else "intercepted"
            intercept_reason = (
                ""
                if passes
                else self._build_intercept_reason(
                    best_score, threshold, best_verifier, best_taste_hits, best_critique
                )
            )
            now = _now_iso()
            artifact_md = best_candidate["artifact_markdown"]
            return ProposalCard(
                proposal_id=f"prop_{uuid.uuid4().hex[:12]}",
                run_id=run_id,
                pack_id=pack.pack_id,
                proposal_type=best_candidate["proposal_type"],
                status=status,
                title=best_candidate["title"],
                sharp_claim=best_candidate["sharp_claim"],
                why_survived=(
                    best_candidate.get("why_survived")
                    or ("通过程序化锚点核验与红队阈值审核。" if passes else "")
                ),
                artifact_name=best_candidate["artifact_name"],
                artifact_markdown=artifact_md,
                preview_excerpt=_make_preview_excerpt(artifact_md),
                scarcity_tag=best_candidate.get("scarcity_tag") or "",
                estimated_leverage=best_candidate.get("estimated_leverage") or "",
                red_team_score=best_score,
                score_breakdown=best_breakdown,
                intercept_reason=intercept_reason,
                anchor_event_ids=best_candidate.get("anchor_event_ids") or [],
                episode_ids=best_candidate.get("episode_ids") or [],
                project=best_candidate.get("project") or "",
                debate_log=debate_log,
                shipped_targets=[],
                dismiss_reason="",
                created_at=now,
                updated_at=now,
            )

    async def run(
        self,
        days: int = 7,
        pack_id: str | None = None,
        threshold: float | None = None,
        progress_cb: Callable[[dict[str, Any]], Any] | None = None,
    ) -> tuple[CouncilRunSummary, list[ProposalCard]]:
        """Execute a full multi-agent council refinement cycle and persist results to SQLite."""
        selected_pack_id = pack_id or self.config.active_pack_id
        pack = get_pack(selected_pack_id)

        if threshold is not None:
            effective_threshold = round(min(10.0, max(5.0, float(threshold))), 2)
        elif pack_id and pack_id != self.config.active_pack_id:
            effective_threshold = round(min(10.0, max(5.0, pack.default_threshold)), 2)
        else:
            effective_threshold = round(min(10.0, max(5.0, self.config.red_team_threshold)), 2)

        window_start, window_end, start_day, end_day = self._window_bounds(days)
        started_at = _now_iso()
        run_id = f"run_{uuid.uuid4().hex[:12]}"

        all_episodes = self.db.get_episodes(limit=400)
        episodes = [ep for ep in all_episodes if ep.day >= start_day and ep.day <= end_day]
        events = self.db.get_events(start_at=start_day, end_at=f"{end_day}T23:59:59Z", limit=2500)
        if not episodes and events:
            episodes = self._synthesize_fallback_episodes(events)

        taste_rules = self.db.get_taste_rules(active_only=True)
        taste_constitution = format_taste_constitution(taste_rules)
        weights = _normalize_weights(pack.rubric_weights)

        summary = CouncilRunSummary(
            run_id=run_id,
            pack_id=pack.pack_id,
            mode=self.gateway.provider_name,
            window_start=window_start,
            window_end=window_end,
            started_at=started_at,
            status="running",
            events_analyzed=len(events),
            episodes_analyzed=len(episodes),
            threshold=effective_threshold,
            compression_ratio=f"{len(events)} 轨迹 → 分析中…",
        )
        self.db.upsert_run(summary)
        usage = _UsageTracker()

        try:
            await _emit_progress(
                progress_cb,
                "init",
                f"已启动委员会「{pack.name}」(阈值 {effective_threshold:.1f}，模式 {self.gateway.provider_name})",
                5.0,
                run_id=run_id,
            )

            if not episodes:
                summary.status = "completed"
                summary.finished_at = _now_iso()
                summary.compression_ratio = f"{len(events)} 轨迹 → 0 张放行 (拦截 0)"
                summary.notes = "时间窗口内无可用事件簇，遵循零噪音空收件箱原则。"
                self.db.upsert_run(summary)
                await _emit_progress(progress_cb, "done", summary.notes, 100.0, run_id=run_id)
                return summary, []

            # Stage 1: Trace Archaeologist
            ranked_eps = sorted(episodes, key=_episode_signal_score, reverse=True)[:12]
            episode_map = {ep.episode_id: ep for ep in ranked_eps}
            compact_eps = self._compact_episode_dicts(ranked_eps)

            archaeologist_seat = next(
                (s for s in pack.seats if s.role == "archaeologist"),
                _build_default_archaeologist_seat(),
            )
            specialist_seats = [s for s in pack.seats if s.role == "specialist"]
            red_team_seat = next(
                (s for s in pack.seats if s.role == "red_team"),
                _build_default_red_team_seat(),
            )

            await _emit_progress(
                progress_cb,
                "archaeologist",
                f"Stage 1 · {archaeologist_seat.name} 正在蒸馏 {len(ranked_eps)} 个高信号事件簇",
                20.0,
                run_id=run_id,
            )
            briefing, archaeologist_turn = await self._run_archaeologist(
                archaeologist_seat, compact_eps, taste_constitution, usage
            )

            # Stage 2: Parallel Specialist Seats
            await _emit_progress(
                progress_cb,
                "specialists",
                f"Stage 2 · 并行召集 {len(specialist_seats)} 个专家席位起草候选提案",
                45.0,
                run_id=run_id,
            )
            spec_outcomes = await asyncio.gather(
                *(
                    self._run_specialist_seat(
                        seat,
                        briefing,
                        compact_eps,
                        set(episode_map.keys()),
                        taste_constitution,
                        usage,
                    )
                    for seat in specialist_seats
                ),
                return_exceptions=True,
            )

            candidates: list[tuple[CouncilSeat, dict[str, Any], DebateTurn]] = []
            seat_errors: list[str] = []
            for seat, outcome in zip(specialist_seats, spec_outcomes):
                if isinstance(outcome, BaseException):
                    err = _safe_redact(str(outcome), self.config.gateway.api_key)
                    logger.warning("Specialist seat %s failed: %s", seat.id, err)
                    seat_errors.append(f"{seat.id}: {err[:120]}")
                else:
                    candidates.extend(outcome)

            # Stage 3: Programmatic Anchor Verifier + Red-Team Gatekeeper + Round-2 Revision
            await _emit_progress(
                progress_cb,
                "red_team",
                f"Stage 3 · 核验与红队审查 {len(candidates)} 张候选提案 (含 Round-2 自动修订)",
                70.0,
                run_id=run_id,
                candidates=len(candidates),
            )
            eval_sem = asyncio.Semaphore(max(1, self.config.gateway.concurrency))
            evaluated_raw = await asyncio.gather(
                *(
                    self._evaluate_candidate(
                        sem=eval_sem,
                        run_id=run_id,
                        pack=pack,
                        seat=seat,
                        red_team_seat=red_team_seat,
                        candidate=cand,
                        initial_turn=init_turn,
                        archaeologist_turn=archaeologist_turn,
                        episode_map=episode_map,
                        taste_rules=taste_rules,
                        taste_constitution=taste_constitution,
                        weights=weights,
                        threshold=effective_threshold,
                        usage=usage,
                    )
                    for seat, cand, init_turn in candidates
                ),
                return_exceptions=True,
            )

            proposals: list[ProposalCard] = []
            for outcome in evaluated_raw:
                if isinstance(outcome, BaseException):
                    err = _safe_redact(str(outcome), self.config.gateway.api_key)
                    logger.warning("Candidate evaluation failed: %s", err)
                    seat_errors.append(f"eval: {err[:120]}")
                else:
                    proposals.append(outcome)

            # Enforce max_inbox_cards_per_run strictly by keeping highest-scoring inbox cards
            passing = [p for p in proposals if p.status == "inbox"]
            passing.sort(
                key=lambda p: (-p.red_team_score, -p.score_breakdown.verified_anchor_ratio, p.title)
            )
            for overflow in passing[pack.max_inbox_cards_per_run :]:
                overflow.status = "intercepted"
                overflow.intercept_reason = (
                    f"超出当前委员会单轮收件箱上限 ({pack.max_inbox_cards_per_run} 张)，保留更高分候选。"
                )

            # Persist all proposals (both inbox and intercepted for audit transparency)
            for card in proposals:
                self.db.upsert_proposal(card)

            passed_count = sum(1 for p in proposals if p.status == "inbox")
            intercepted_count = sum(1 for p in proposals if p.status == "intercepted")

            summary.status = "completed"
            summary.finished_at = _now_iso()
            summary.candidates_generated = len(proposals)
            summary.proposals_passed = passed_count
            summary.proposals_intercepted = intercepted_count
            summary.input_tokens = usage.input_tokens
            summary.output_tokens = usage.output_tokens
            summary.total_tokens = usage.total_tokens
            summary.compression_ratio = (
                f"{len(events)} 轨迹 → {passed_count} 张放行 (拦截 {intercepted_count})"
            )
            notes_parts: list[str] = []
            if passed_count == 0:
                notes_parts.append("Zero-Slop 空收件箱：本轮无提案达到红队阈值与硬锚点要求。")
            if self.gateway.provider_name == "offline":
                notes_parts.append("运行于离线结构化引擎（零外部密钥）。")
            if seat_errors:
                notes_parts.append(f"部分席位跳过: {'; '.join(seat_errors[:3])}")
            summary.notes = " ".join(notes_parts)

            self.db.upsert_run(summary)
            await _emit_progress(
                progress_cb,
                "done",
                summary.compression_ratio,
                100.0,
                run_id=run_id,
                passed=passed_count,
                intercepted=intercepted_count,
            )
            return summary, proposals

        except Exception as exc:
            safe_err = _safe_redact(str(exc), self.config.gateway.api_key)
            summary.status = "failed"
            summary.finished_at = _now_iso()
            summary.input_tokens = usage.input_tokens
            summary.output_tokens = usage.output_tokens
            summary.total_tokens = usage.total_tokens
            summary.error_message = safe_err[:500]
            summary.compression_ratio = f"{len(events)} 轨迹 → 运行失败"
            self.db.upsert_run(summary)
            await _emit_progress(progress_cb, "failed", safe_err[:200], 100.0, run_id=run_id)
            raise

    async def interactive_reforge(self, proposal_id: str, instruction: str) -> ProposalCard:
        """Re-run specialist + anchor check + Red-Team turn on an existing proposal per user instruction."""
        clean_instruction = (instruction or "").strip()
        if not clean_instruction:
            raise ValueError("Reforge instruction cannot be empty.")

        proposal = self.db.get_proposal(proposal_id)
        if not proposal:
            raise KeyError(f"Proposal not found: {proposal_id!r}")

        pack = get_pack(proposal.pack_id)
        specialist_seat = next(
            (s for s in pack.seats if s.role == "specialist" and s.proposal_type == proposal.proposal_type),
            next(
                (s for s in pack.seats if s.role == "specialist"),
                CouncilSeat(
                    id="reforge_specialist",
                    name="Reforge Specialist",
                    role="specialist",
                    proposal_type=proposal.proposal_type,
                    model_slot="specialist",
                    charter="根据用户重锻指令精修提案并严格锚定真实证据。",
                ),
            ),
        )
        red_team_seat = next(
            (s for s in pack.seats if s.role == "red_team"),
            _build_default_red_team_seat(),
        )

        taste_rules = self.db.get_taste_rules(active_only=True)
        taste_constitution = format_taste_constitution(taste_rules)
        weights = _normalize_weights(pack.rubric_weights)
        threshold = round(min(10.0, max(5.0, self.config.red_team_threshold or pack.default_threshold)), 2)

        episodes = self.db.get_episodes_by_ids(proposal.episode_ids)
        episode_map = {ep.episode_id: ep for ep in episodes}
        anchor_events = self.db.get_events_by_ids(proposal.anchor_event_ids)
        evidence_snippets = [
            {
                "event_id": ev.event_id,
                "source": ev.source,
                "kind": ev.kind,
                "excerpt": ev.excerpt[:260],
            }
            for ev in anchor_events[:8]
        ]

        next_round = max((t.round for t in proposal.debate_log), default=1) + 1
        user_turn = DebateTurn(
            round=next_round,
            speaker="User",
            role="user_reforge",
            verdict="reforge",
            score=None,
            content=clean_instruction[:600],
            created_at=_now_iso(),
        )

        candidate: dict[str, Any] = {
            "proposal_type": proposal.proposal_type,
            "title": proposal.title,
            "sharp_claim": proposal.sharp_claim,
            "why_survived": proposal.why_survived,
            "artifact_name": proposal.artifact_name,
            "artifact_markdown": proposal.artifact_markdown,
            "scarcity_tag": proposal.scarcity_tag,
            "estimated_leverage": proposal.estimated_leverage,
            "anchor_event_ids": list(proposal.anchor_event_ids),
            "episode_ids": list(proposal.episode_ids),
            "project": proposal.project,
        }

        usage = _UsageTracker()
        prev_verifier = verify_proposal_grounding(
            self.db,
            candidate["anchor_event_ids"],
            candidate["artifact_markdown"],
            candidate["sharp_claim"],
        )
        revised, spec_turn = await self._run_revision(
            specialist_seat,
            candidate,
            prev_verifier,
            clean_instruction,
            [],
            taste_constitution,
            round_num=next_round,
            usage=usage,
            is_reforge=True,
            instruction=clean_instruction,
            evidence_snippets=evidence_snippets,
        )

        verifier = verify_proposal_grounding(
            self.db,
            revised["anchor_event_ids"],
            revised["artifact_markdown"],
            revised["sharp_claim"],
        )
        ver_turn = self._verifier_turn(verifier, round_num=next_round)

        combined_text = f"{revised['title']}\n{revised['sharp_claim']}\n{revised['artifact_markdown']}"
        taste_penalty, taste_hits = evaluate_taste_penalties(taste_rules, combined_text)
        ep_stats = self._episode_stats_for_candidate(revised, episode_map)
        new_score, new_breakdown, critique, rt_turn = await self._run_red_team_eval(
            red_team_seat,
            revised,
            verifier,
            taste_penalty,
            taste_hits,
            ep_stats,
            taste_constitution,
            weights,
            threshold,
            next_round,
            usage,
        )

        now = _now_iso()
        proposal.title = revised["title"]
        proposal.sharp_claim = revised["sharp_claim"]
        proposal.why_survived = revised.get("why_survived") or proposal.why_survived
        proposal.artifact_name = revised["artifact_name"]
        proposal.artifact_markdown = revised["artifact_markdown"]
        proposal.preview_excerpt = _make_preview_excerpt(revised["artifact_markdown"])
        proposal.scarcity_tag = revised.get("scarcity_tag") or proposal.scarcity_tag
        proposal.estimated_leverage = revised.get("estimated_leverage") or proposal.estimated_leverage
        proposal.anchor_event_ids = revised["anchor_event_ids"]
        proposal.red_team_score = new_score
        proposal.score_breakdown = new_breakdown
        proposal.debate_log = [*proposal.debate_log, user_turn, spec_turn, ver_turn, rt_turn]
        proposal.updated_at = now

        passes = (
            new_score >= threshold
            and float(verifier.get("verified_anchor_ratio") or 0.0) >= 0.5
            and len(verifier.get("verified_ids") or []) >= 1
        )
        if proposal.status == "intercepted" and passes:
            proposal.status = "inbox"
            proposal.intercept_reason = ""
        elif proposal.status == "intercepted" and not passes:
            proposal.intercept_reason = self._build_intercept_reason(
                new_score, threshold, verifier, taste_hits, critique
            )

        self.db.upsert_proposal(proposal)
        return proposal
