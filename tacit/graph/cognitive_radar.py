"""Quantitative Cognitive Entropy & Dark Knowledge Radar engine for Tacit."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from tacit.core.schemas import (
    IntentEpisode,
    ProjectThread,
    ProposalCard,
    TraceEvent,
)
from tacit.graph.causal_atlas import count_resolved_dead_ends
from tacit.graph.episodes import (
    compact_text,
    normalize_project_display,
    normalize_project_key,
    parse_iso_ts,
)

_HIGH_SIGNAL_OTHER_KINDS = frozenset(
    {"experiment_result", "meeting_decision", "memory_summary", "note_modified"}
)
_RECOVERY_KINDS = frozenset({"tool_recovery", "git_commit"})
_MAX_RECOVERY_WINDOW_MINUTES = 24 * 60
_HIGH_SCORE_SKILL_THRESHOLD = 8.0
_UNSHIPPED_SKILL_ALERT_THRESHOLD = 8.5
_OTHER_ASSET_THRESHOLD = 7.5


def _clamp_100(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return round(max(0.0, min(100.0, value)), 1)


def _is_failure_event(ev: TraceEvent) -> bool:
    return ev.kind == "tool_failure" or bool(ev.is_error)


def _is_valid_ts(dt: datetime) -> bool:
    return dt.year > 1970


def _event_day(ev: TraceEvent) -> str:
    day = (ev.day or "").strip()
    if len(day) >= 10 and day[4:5] == "-" and day[7:8] == "-":
        return day[:10]
    ts = parse_iso_ts(ev.occurred_at)
    return ts.strftime("%Y-%m-%d") if _is_valid_ts(ts) else "unknown"


def _episode_day(ep: IntentEpisode) -> str:
    day = (ep.day or "").strip()
    if len(day) >= 10 and day[4:5] == "-" and day[7:8] == "-":
        return day[:10]
    ts = parse_iso_ts(ep.started_at)
    return ts.strftime("%Y-%m-%d") if _is_valid_ts(ts) else "unknown"


def _compute_entropy(
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
) -> tuple[float, float, float, float, int]:
    """Return (entropy_score, avg_projects_per_day, avg_sources_per_day, switch_rate_pct, active_days)."""
    day_projects: dict[str, set[str]] = defaultdict(set)
    day_sources: dict[str, set[str]] = defaultdict(set)
    day_items: dict[str, list[tuple[datetime, str, str, str]]] = defaultdict(list)

    if events:
        for ev in events:
            day = _event_day(ev)
            display = normalize_project_display(ev.project, cwd=ev.cwd, source=ev.source)
            proj_key = normalize_project_key(display)
            src = (ev.source or "unknown").strip() or "unknown"
            day_projects[day].add(proj_key)
            day_sources[day].add(src)
            day_items[day].append((parse_iso_ts(ev.occurred_at), ev.event_id, proj_key, src))
    elif episodes:
        for ep in episodes:
            day = _episode_day(ep)
            proj_key = normalize_project_key(ep.project)
            day_projects[day].add(proj_key)
            srcs = [s.strip() for s in ep.sources if (s or "").strip()] or ["unknown"]
            for src in srcs:
                day_sources[day].add(src)
            day_items[day].append((parse_iso_ts(ep.started_at), ep.episode_id, proj_key, srcs[0]))
    else:
        return 0.0, 0.0, 0.0, 0.0, 0

    active_days = len(day_projects)
    avg_projects = sum(len(s) for s in day_projects.values()) / active_days
    avg_sources = sum(len(s) for s in day_sources.values()) / active_days

    project_pressure = min(1.0, max(0.0, (avg_projects - 1.0) / 5.0))
    source_pressure = min(1.0, max(0.0, (avg_sources - 1.0) / 4.0))

    weighted_switches = 0.0
    total_transitions = 0
    for items in day_items.values():
        if len(items) < 2:
            continue
        ordered = sorted(items, key=lambda row: (row[0], row[1]))
        for idx in range(1, len(ordered)):
            _, _, prev_proj, prev_src = ordered[idx - 1]
            _, _, curr_proj, curr_src = ordered[idx]
            total_transitions += 1
            if prev_proj != curr_proj:
                weighted_switches += 1.0
            elif prev_src != curr_src:
                weighted_switches += 0.45

    switch_rate = (weighted_switches / total_transitions) if total_transitions > 0 else 0.0
    score = _clamp_100((0.45 * project_pressure + 0.20 * source_pressure + 0.35 * switch_rate) * 100.0)
    return score, avg_projects, avg_sources, round(switch_rate * 100.0, 1), active_days


def _compute_recovery_velocity(
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
) -> tuple[float, int, int, int, int]:
    """Return (recovery_velocity, recovered_events, failure_events, resolved_dead_ends, total_dead_ends)."""
    by_project: dict[str, list[tuple[datetime, str, TraceEvent]]] = defaultdict(list)
    for ev in events:
        proj_key = normalize_project_key(
            normalize_project_display(ev.project, cwd=ev.cwd, source=ev.source)
        )
        by_project[proj_key].append((parse_iso_ts(ev.occurred_at), ev.event_id, ev))

    failure_events = 0
    recovered_events = 0
    speed_credits: list[float] = []

    for items in by_project.values():
        ordered = sorted(items, key=lambda row: (row[0], row[1]))
        n = len(ordered)
        for idx in range(n):
            t_fail, _, ev = ordered[idx]
            if not _is_failure_event(ev):
                continue
            failure_events += 1
            fail_valid = _is_valid_ts(t_fail)
            for j in range(idx + 1, n):
                t_cand, _, cand = ordered[j]
                if cand.kind not in _RECOVERY_KINDS:
                    continue
                cand_valid = _is_valid_ts(t_cand)
                if fail_valid and cand_valid:
                    lag_min = max(0.0, (t_cand - t_fail).total_seconds() / 60.0)
                    if lag_min > _MAX_RECOVERY_WINDOW_MINUTES:
                        break
                    speed = max(0.25, min(1.0, 1.0 / (1.0 + lag_min / 30.0)))
                else:
                    speed = 0.5
                recovered_events += 1
                speed_credits.append(speed)
                break

    total_dead_ends = sum(len(ep.dead_ends) for ep in episodes)
    resolved_dead_ends = sum(count_resolved_dead_ends(ep) for ep in episodes)

    event_score: float | None = None
    if failure_events > 0:
        event_ratio = recovered_events / failure_events
        avg_speed = (sum(speed_credits) / recovered_events) if recovered_events > 0 else 0.0
        event_score = event_ratio * (0.70 + 0.30 * avg_speed)

    ep_ratio: float | None = (resolved_dead_ends / total_dead_ends) if total_dead_ends > 0 else None

    if event_score is not None and ep_ratio is not None:
        velocity = _clamp_100((0.65 * event_score + 0.35 * ep_ratio) * 100.0)
    elif event_score is not None:
        velocity = _clamp_100(event_score * 100.0)
    elif ep_ratio is not None:
        velocity = _clamp_100(ep_ratio * 100.0)
    else:
        velocity = 0.0

    return velocity, recovered_events, failure_events, resolved_dead_ends, total_dead_ends


def _compute_compounding_index(
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
    proposals: list[ProposalCard],
) -> tuple[float, int, int, int]:
    """Return (compounding_index, accepted_skills, inbox_high_skills, unique_invariants)."""
    accepted_skills = sum(
        1 for p in proposals if p.status == "accepted" and p.proposal_type == "skill"
    )
    inbox_high_skills = sum(
        1
        for p in proposals
        if p.status == "inbox"
        and p.proposal_type == "skill"
        and float(p.red_team_score) >= _HIGH_SCORE_SKILL_THRESHOLD
    )
    other_passed = sum(
        1
        for p in proposals
        if p.status in ("accepted", "inbox")
        and not (
            p.proposal_type == "skill"
            and (p.status == "accepted" or float(p.red_team_score) >= _HIGH_SCORE_SKILL_THRESHOLD)
        )
        and float(p.red_team_score) >= _OTHER_ASSET_THRESHOLD
    )
    unique_invariants = len(
        {(ep.invariant_learned or "").strip() for ep in episodes if (ep.invariant_learned or "").strip()}
    )

    units = (
        accepted_skills * 3.0
        + inbox_high_skills * 1.8
        + other_passed * 1.0
        + unique_invariants * 0.8
    )
    if units <= 0.0:
        return 0.0, accepted_skills, inbox_high_skills, unique_invariants

    total_events = len(events)
    if total_events > 0:
        denom = max(3.0, math.sqrt(total_events) * 1.2)
        score = _clamp_100((units / denom) * 100.0)
    else:
        score = _clamp_100((units / 10.0) * 100.0)

    return score, accepted_skills, inbox_high_skills, unique_invariants


def _compute_grounding_integrity(proposals: list[ProposalCard]) -> float:
    if not proposals:
        return 0.0
    ratios = [
        max(0.0, min(1.0, float(p.score_breakdown.verified_anchor_ratio or 0.0)))
        for p in proposals
    ]
    return _clamp_100((sum(ratios) / len(ratios)) * 100.0)


def _compute_focus_coherence(episodes: list[IntentEpisode]) -> tuple[float, float, float]:
    """Return (focus_coherence, avg_duration_minutes, avg_events_per_episode)."""
    if not episodes:
        return 0.0, 0.0, 0.0

    pairs: list[tuple[int, int]] = [
        (max(0, int(ep.duration_minutes)), max(0, int(ep.event_count or len(ep.anchor_event_ids))))
        for ep in episodes
    ]
    count = len(pairs)
    avg_duration = sum(d for d, _ in pairs) / count
    avg_events = sum(c for _, c in pairs) / count
    deep_share = sum(1 for d, c in pairs if d >= 15 or c >= 8) / count
    micro_penalty = sum(1 for d, c in pairs if d < 5 and c <= 2) / count

    duration_score = min(1.0, avg_duration / 45.0)
    depth_score = min(1.0, avg_events / 12.0)
    raw = 0.45 * duration_score + 0.35 * depth_score + 0.20 * deep_share - 0.15 * micro_penalty
    return _clamp_100(raw * 100.0), avg_duration, avg_events


def _compute_signal_subtraction(proposals: list[ProposalCard]) -> tuple[float, int, int]:
    """Return (signal_subtraction, intercepted_count, dismissed_count)."""
    if not proposals:
        return 0.0, 0, 0
    intercepted = sum(1 for p in proposals if p.status == "intercepted")
    dismissed = sum(1 for p in proposals if p.status == "dismissed")
    score = _clamp_100((intercepted * 100.0) / len(proposals))
    return score, intercepted, dismissed


def _build_agent_leverage_matrix(events: list[TraceEvent]) -> list[dict[str, Any]]:
    if not events:
        return []

    buckets: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "total_events": 0,
            "user_intents": 0,
            "failures": 0,
            "recoveries": 0,
            "commits": 0,
            "other_high_signal": 0,
        }
    )
    for ev in events:
        src = (ev.source or "unknown").strip() or "unknown"
        stats = buckets[src]
        stats["total_events"] += 1
        if ev.kind == "user_intent":
            stats["user_intents"] += 1
        if _is_failure_event(ev):
            stats["failures"] += 1
        if ev.kind == "tool_recovery":
            stats["recoveries"] += 1
        if ev.kind == "git_commit":
            stats["commits"] += 1
        if ev.kind in _HIGH_SIGNAL_OTHER_KINDS:
            stats["other_high_signal"] += 1

    rows: list[dict[str, Any]] = []
    for src, stats in buckets.items():
        total = stats["total_events"]
        intents = stats["user_intents"]
        failures = stats["failures"]
        recoveries = stats["recoveries"]
        commits = stats["commits"]
        other_hs = stats["other_high_signal"]

        intent_denom = intents if intents > 0 else max(1, math.ceil(total / 8))
        commit_ratio = min(1.0, commits / intent_denom)
        if failures > 0:
            recovery_ratio = min(1.0, recoveries / failures)
        elif commits > 0 or recoveries > 0:
            recovery_ratio = 1.0
        else:
            recovery_ratio = 0.5
        failure_penalty = min(1.0, failures / total) if total > 0 else 0.0
        signal_density = (
            min(1.0, (intents + commits * 2.0 + recoveries * 1.5 + other_hs) / total)
            if total > 0
            else 0.0
        )
        leverage_score = _clamp_100(
            (
                0.40 * signal_density
                + 0.35 * commit_ratio
                + 0.25 * recovery_ratio
                - 0.25 * failure_penalty
            )
            * 100.0
        )
        rows.append(
            {
                "source": src,
                "total_events": total,
                "user_intents": intents,
                "failures": failures,
                "recoveries": recoveries,
                "commits": commits,
                "leverage_score": leverage_score,
            }
        )

    rows.sort(key=lambda r: (-float(r["leverage_score"]), -int(r["total_events"]), str(r["source"])))
    return rows


def _build_attention_hotspots(
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
) -> list[dict[str, Any]]:
    if not events and not episodes:
        return []

    proj_events: Counter[str] = Counter()
    proj_failures: Counter[str] = Counter()
    proj_episodes: Counter[str] = Counter()
    proj_dead_ends: Counter[str] = Counter()
    proj_ep_events: Counter[str] = Counter()
    proj_ep_failures: Counter[str] = Counter()
    display_votes: dict[str, Counter[str]] = defaultdict(Counter)

    for ev in events:
        display = normalize_project_display(ev.project, cwd=ev.cwd, source=ev.source)
        key = normalize_project_key(display)
        proj_events[key] += 1
        if _is_failure_event(ev):
            proj_failures[key] += 1
        display_votes[key][display] += 1

    for ep in episodes:
        display = normalize_project_display(ep.project)
        key = normalize_project_key(display)
        proj_episodes[key] += 1
        proj_dead_ends[key] += len(ep.dead_ends)
        proj_ep_events[key] += max(0, int(ep.event_count))
        proj_ep_failures[key] += max(0, int(ep.failure_count))
        display_votes[key][display] += 1

    all_keys = set(proj_events) | set(proj_episodes)
    total_events = len(events)
    total_ep_events = sum(proj_ep_events.values())

    rows: list[dict[str, Any]] = []
    for key in all_keys:
        ev_cnt = proj_events[key]
        ep_cnt = proj_episodes[key]
        dead_cnt = proj_dead_ends[key]
        display = display_votes[key].most_common(1)[0][0]

        if ev_cnt > 0:
            fail_denom = ev_cnt
            fail_cnt = proj_failures[key]
            share_pct = round(ev_cnt * 100.0 / total_events, 1) if total_events > 0 else 0.0
        else:
            fail_denom = proj_ep_events[key]
            fail_cnt = proj_ep_failures[key]
            if total_events > 0:
                share_pct = 0.0
            elif total_ep_events > 0:
                share_pct = round(proj_ep_events[key] * 100.0 / total_ep_events, 1)
            else:
                share_pct = round(ep_cnt * 100.0 / len(episodes), 1) if episodes else 0.0

        failure_rate = round(min(100.0, fail_cnt * 100.0 / fail_denom), 1) if fail_denom > 0 else 0.0
        rows.append(
            {
                "project": display,
                "events": ev_cnt,
                "episodes": ep_cnt,
                "dead_ends": dead_cnt,
                "failure_rate": failure_rate,
                "share_pct": share_pct,
            }
        )

    rows.sort(key=lambda r: (-int(r["events"]), -int(r["dead_ends"]), -int(r["episodes"]), str(r["project"])))
    return rows[:6]


def _build_risk_alerts(
    *,
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
    threads: list[ProjectThread],
    proposals: list[ProposalCard],
    hotspots: list[dict[str, Any]],
    entropy_score: float,
    avg_projects: float,
    grounding_integrity: float,
    focus_coherence: float,
    avg_duration: float,
    avg_events_per_ep: float,
    failure_events: int,
    resolved_dead_ends: int,
    total_dead_ends: int,
) -> list[str]:
    alerts: list[str] = []

    blocked = [t for t in threads if t.status == "blocked"]
    if blocked:
        names = "、".join(t.project for t in blocked[:2])
        if len(blocked) > 2:
            names += f" 等 {len(blocked)} 条线"
        blocker_hint = compact_text(blocked[0].current_blocker, 44)
        detail = f"，首处瓶颈：{blocker_hint}" if blocker_hint else ""
        alerts.append(f"阻塞线程告警：{len(blocked)} 条项目线处于 blocked（{names}）{detail}。")

    high_fail_hotspots = [
        h for h in hotspots if (h["events"] >= 3 or h["dead_ends"] >= 2) and h["failure_rate"] >= 20.0
    ]
    if high_fail_hotspots:
        top_fail = max(high_fail_hotspots, key=lambda h: (h["failure_rate"], h["events"]))
        alerts.append(
            f"高故障密度：{top_fail['project']} 失败率达 {top_fail['failure_rate']:.1f}%"
            f"（{top_fail['events']} 条事件 / {top_fail['dead_ends']} 条死胡同）。"
        )
    elif len(events) >= 5 and failure_events >= 3:
        overall_fail_rate = failure_events * 100.0 / len(events)
        if overall_fail_rate >= 20.0:
            alerts.append(
                f"全局故障密度偏高：{len(events)} 条轨迹中出现 {failure_events} 次故障信号"
                f"（{overall_fail_rate:.1f}%）。"
            )

    if entropy_score >= 65.0:
        alerts.append(
            f"上下文切换过热：认知熵值 {entropy_score:.1f}，日均横跨 {avg_projects:.1f} 个项目，"
            "建议冻结次要支线。"
        )

    unshipped_skills = [
        p
        for p in proposals
        if p.status == "inbox"
        and p.proposal_type == "skill"
        and float(p.red_team_score) >= _UNSHIPPED_SKILL_ALERT_THRESHOLD
    ]
    if unshipped_skills:
        best = max(unshipped_skills, key=lambda p: float(p.red_team_score))
        alerts.append(
            f"高分技能待验收：信箱积压 {len(unshipped_skills)} 个 >= {_UNSHIPPED_SKILL_ALERT_THRESHOLD:.1f} 分技能"
            f"（最高 {best.red_team_score:.1f} 分：{compact_text(best.title, 26)}）。"
        )

    unresolved_dead_ends = max(0, total_dead_ends - resolved_dead_ends)
    if unresolved_dead_ends >= 3:
        alerts.append(
            f"死胡同未闭环：{unresolved_dead_ends}/{total_dead_ends} 条失败分支尚未记录恢复证据。"
        )

    if proposals and grounding_integrity < 70.0:
        alerts.append(
            f"证据锚定偏弱：提案平均锚点核验率仅 {grounding_integrity:.1f}%，放行资产存在幻觉风险。"
        )

    if len(episodes) >= 3 and focus_coherence < 35.0:
        alerts.append(
            f"心流高度碎片化：平均战役仅 {avg_duration:.0f} 分钟 / {avg_events_per_ep:.1f} 条事件，"
            f"连贯分 {focus_coherence:.1f}。"
        )

    return alerts[:5]


def _build_summary_verdict(
    *,
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
    threads: list[ProjectThread],
    proposals: list[ProposalCard],
    entropy_score: float,
    recovery_velocity: float,
    compounding_index: float,
    grounding_integrity: float,
    focus_coherence: float,
    signal_subtraction: float,
    avg_projects: float,
    accepted_skills: int,
    unique_invariants: int,
) -> str:
    if not events and not episodes and not threads and not proposals:
        return "当前窗口尚无本地轨迹与提案数据，认知雷达处于待机状态；先跑一次只读扫描再谈熵值与复利。"

    blocked_count = sum(1 for t in threads if t.status == "blocked")
    unshipped_skills = [
        p
        for p in proposals
        if p.status == "inbox"
        and p.proposal_type == "skill"
        and float(p.red_team_score) >= _UNSHIPPED_SKILL_ALERT_THRESHOLD
    ]

    if entropy_score >= 65.0 and focus_coherence < 45.0:
        return (
            f"日均横跳 {avg_projects:.1f} 个项目、认知熵值 {entropy_score:.0f}，"
            "碎片切换正在吞噬深度心流；先砍支线再开新会话。"
        )

    if blocked_count > 0 and recovery_velocity < 55.0:
        return (
            f"{blocked_count} 条项目线仍卡在阻塞态，恢复速度仅 {recovery_velocity:.0f}；"
            "眼下最值钱的不是继续推进，而是先把未闭环死胡同打穿。"
        )

    if unshipped_skills:
        top_score = max(float(p.red_team_score) for p in unshipped_skills)
        return (
            f"信箱里压着 {len(unshipped_skills)} 个高分技能提案未落地（最高 {top_score:.1f} 分），"
            "继续堆轨迹只会抬高熵值，先验收交付才是真复利。"
        )

    if compounding_index >= 60.0 and grounding_integrity >= 80.0 and entropy_score < 60.0:
        return (
            f"熵值受控（{entropy_score:.0f}），{accepted_skills} 个已沉淀技能与 {unique_invariants} 条不变量"
            f"托起 {compounding_index:.0f} 分复利指数，正处于高信噪比复利区间。"
        )

    if len(events) >= 20 and compounding_index < 20.0:
        return (
            f"已摄取 {len(events):,} 条原始痕迹但复利指数仅 {compounding_index:.0f}，"
            "大量排查经验仍停留在一次性对话里，急需压成可复用资产。"
        )

    weak_candidates: list[tuple[float, str]] = [
        (compounding_index, f"复利转化偏薄（{compounding_index:.0f}）"),
        (focus_coherence, f"心流连贯度偏弱（{focus_coherence:.0f}）"),
    ]
    if episodes or any(_is_failure_event(ev) for ev in events):
        weak_candidates.append((recovery_velocity, f"故障收敛速度仅 {recovery_velocity:.0f}"))
    if proposals:
        weak_candidates.append((grounding_integrity, f"证据锚定仅 {grounding_integrity:.0f}"))
        weak_candidates.append((signal_subtraction, f"红队降噪减法仅 {signal_subtraction:.0f}%"))
    _, bottleneck = min(weak_candidates, key=lambda item: item[0])
    return (
        f"当前认知熵值 {entropy_score:.0f}、恢复速度 {recovery_velocity:.0f}、"
        f"心流连贯 {focus_coherence:.0f}，主要短板在于{bottleneck}。"
    )


def build_cognitive_radar(
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
    threads: list[ProjectThread],
    proposals: list[ProposalCard],
) -> dict[str, Any]:
    """Compute the Cognitive Entropy & Dark Knowledge Radar snapshot."""
    entropy_score, avg_projects, avg_sources, switch_rate_pct, active_days = _compute_entropy(
        events, episodes
    )
    (
        recovery_velocity,
        recovered_events,
        failure_events,
        resolved_dead_ends,
        total_dead_ends,
    ) = _compute_recovery_velocity(events, episodes)
    compounding_index, accepted_skills, inbox_high_skills, unique_invariants = (
        _compute_compounding_index(events, episodes, proposals)
    )
    grounding_integrity = _compute_grounding_integrity(proposals)
    focus_coherence, avg_duration, avg_events_per_ep = _compute_focus_coherence(episodes)
    signal_subtraction, intercepted_count, dismissed_count = _compute_signal_subtraction(proposals)

    if active_days == 0:
        entropy_hint = "暂无活跃日轨迹"
    else:
        entropy_hint = (
            f"越低越聚焦 · 日均 {avg_projects:.1f} 项目 / {avg_sources:.1f} 源，切换 {switch_rate_pct:.0f}%"
        )

    if failure_events == 0 and total_dead_ends == 0:
        recovery_hint = "当前窗口暂无故障信号"
    else:
        recovery_hint = (
            f"故障恢复 {recovered_events}/{failure_events} · 死胡同收敛 {resolved_dead_ends}/{total_dead_ends}"
        )

    if not events and accepted_skills == 0 and inbox_high_skills == 0 and unique_invariants == 0:
        compounding_hint = "尚未沉淀技能或不变量"
    else:
        compounding_hint = (
            f"已收技能 {accepted_skills} · 高分待收 {inbox_high_skills} · 不变量 {unique_invariants}"
        )

    grounding_hint = (
        f"基于 {len(proposals)} 张提案的平均锚点核验率"
        if proposals
        else "尚无提案参与锚点校验"
    )
    focus_hint = (
        f"均值 {avg_duration:.0f} 分钟 / {avg_events_per_ep:.1f} 事件（{len(episodes)} 段战役）"
        if episodes
        else "尚无意图战役片段"
    )
    subtraction_hint = (
        f"红队拦截 {intercepted_count}/{len(proposals)}（用户驳回 {dismissed_count}）"
        if proposals
        else "尚无候选进入红队评审"
    )

    axes: list[dict[str, Any]] = [
        {
            "key": "entropy_score",
            "label": "认知熵值",
            "score": entropy_score,
            "hint": entropy_hint,
        },
        {
            "key": "recovery_velocity",
            "label": "恢复速度",
            "score": recovery_velocity,
            "hint": recovery_hint,
        },
        {
            "key": "compounding_index",
            "label": "复利指数",
            "score": compounding_index,
            "hint": compounding_hint,
        },
        {
            "key": "grounding_integrity",
            "label": "证据锚定",
            "score": grounding_integrity,
            "hint": grounding_hint,
        },
        {
            "key": "focus_coherence",
            "label": "心流连贯",
            "score": focus_coherence,
            "hint": focus_hint,
        },
        {
            "key": "signal_subtraction",
            "label": "降噪减法",
            "score": signal_subtraction,
            "hint": subtraction_hint,
        },
    ]

    agent_leverage_matrix = _build_agent_leverage_matrix(events)
    attention_hotspots = _build_attention_hotspots(events, episodes)
    risk_alerts = _build_risk_alerts(
        events=events,
        episodes=episodes,
        threads=threads,
        proposals=proposals,
        hotspots=attention_hotspots,
        entropy_score=entropy_score,
        avg_projects=avg_projects,
        grounding_integrity=grounding_integrity,
        focus_coherence=focus_coherence,
        avg_duration=avg_duration,
        avg_events_per_ep=avg_events_per_ep,
        failure_events=failure_events,
        resolved_dead_ends=resolved_dead_ends,
        total_dead_ends=total_dead_ends,
    )
    summary_verdict = _build_summary_verdict(
        events=events,
        episodes=episodes,
        threads=threads,
        proposals=proposals,
        entropy_score=entropy_score,
        recovery_velocity=recovery_velocity,
        compounding_index=compounding_index,
        grounding_integrity=grounding_integrity,
        focus_coherence=focus_coherence,
        signal_subtraction=signal_subtraction,
        avg_projects=avg_projects,
        accepted_skills=accepted_skills,
        unique_invariants=unique_invariants,
    )

    return {
        "entropy_score": entropy_score,
        "recovery_velocity": recovery_velocity,
        "compounding_index": compounding_index,
        "grounding_integrity": grounding_integrity,
        "focus_coherence": focus_coherence,
        "signal_subtraction": signal_subtraction,
        "axes": axes,
        "agent_leverage_matrix": agent_leverage_matrix,
        "attention_hotspots": attention_hotspots,
        "risk_alerts": risk_alerts,
        "summary_verdict": summary_verdict,
    }
