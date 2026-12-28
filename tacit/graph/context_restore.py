"""Synthesize ultra-crisp MorningReentryCapsule for zero-cold-start session resume."""

from __future__ import annotations

from datetime import datetime, timezone

from tacit.core.schemas import IntentEpisode, MorningReentryCapsule, ProjectThread, ProposalCard
from tacit.graph.causal_atlas import count_unresolved_dead_ends
from tacit.graph.episodes import UNRESOLVED_MARKER, compact_text, normalize_project_key, parse_iso_ts

_STATUS_LABEL = {
    "blocked": "受阻",
    "shipping": "交付中",
    "active": "推进中",
    "completed": "已收口",
}


def _select_focus_thread(threads: list[ProjectThread]) -> ProjectThread | None:
    if not threads:
        return None
    status_weight = {"blocked": 3, "shipping": 2, "active": 2, "completed": 0}
    return max(
        threads,
        key=lambda th: (
            status_weight.get(th.status, 0) + (1 if th.current_blocker else 0),
            parse_iso_ts(th.last_seen_at).timestamp(),
            th.event_count,
        ),
    )


def build_morning_capsule(
    episodes: list[IntentEpisode],
    threads: list[ProjectThread],
    proposals: list[ProposalCard] | None = None,
) -> MorningReentryCapsule:
    """Build a crisp morning re-entry capsule from recent episodes, threads, and proposals."""
    now_iso = datetime.now(timezone.utc).isoformat()
    props = proposals or []

    if not episodes and not threads:
        return MorningReentryCapsule(
            generated_at=now_iso,
            headline="等待首次时光回溯扫描",
            focus_project="",
            unfinished_threads=[],
            active_blockers=[],
            recommended_first_move="执行首次时光回溯扫描，从本地只读轨迹构建工作战役、死胡同与复入胶囊。",
            reentry_prompt="",
            source_episode_ids=[],
        )

    ordered_eps = sorted(episodes, key=lambda ep: (parse_iso_ts(ep.ended_at), ep.episode_id), reverse=True)
    focus_thread = _select_focus_thread(threads)

    if focus_thread is not None:
        focus_project = focus_thread.project
        focus_key = normalize_project_key(focus_project)
    else:
        focus_project = ordered_eps[0].project
        focus_key = normalize_project_key(focus_project)

    focus_eps = [ep for ep in ordered_eps if normalize_project_key(ep.project) == focus_key]
    if not focus_eps:
        focus_eps = ordered_eps[:3]

    unfinished_threads: list[str] = []
    for th in sorted(threads, key=lambda t: (t.status != "blocked", -parse_iso_ts(t.last_seen_at).timestamp())):
        if th.status == "completed":
            continue
        label = _STATUS_LABEL.get(th.status, th.status)
        unfinished_threads.append(
            compact_text(f"[{label}] {th.title}（{th.active_days}天 · {th.event_count}痕迹）", 96)
        )
        if len(unfinished_threads) >= 4:
            break

    active_blockers: list[str] = []
    seen_blockers: set[str] = set()
    for th in threads:
        if th.current_blocker:
            entry = compact_text(f"{th.project}: {th.current_blocker}", 120)
            if entry not in seen_blockers:
                seen_blockers.add(entry)
                active_blockers.append(entry)
        if len(active_blockers) >= 4:
            break

    if len(active_blockers) < 4:
        for ep in ordered_eps:
            if count_unresolved_dead_ends(ep) > 0 and ep.dead_ends:
                unresolved_de = next(
                    (de for de in reversed(ep.dead_ends) if UNRESOLVED_MARKER in (de.why_falsified or "")),
                    ep.dead_ends[-1],
                )
                entry = compact_text(f"{ep.project}: {unresolved_de.failure_signal}", 120)
                if entry not in seen_blockers:
                    seen_blockers.add(entry)
                    active_blockers.append(entry)
            if len(active_blockers) >= 4:
                break

    inbox_count = sum(1 for p in props if p.status == "inbox")
    total_dead_ends = sum(len(ep.dead_ends) for ep in ordered_eps)

    if active_blockers and focus_thread and focus_thread.current_blocker:
        headline = compact_text(
            f"{focus_project} 存在未解除卡点：{compact_text(focus_thread.current_blocker, 44)}；"
            f"共 {len(unfinished_threads)} 条未收口主线。",
            110,
        )
    elif inbox_count > 0:
        headline = compact_text(
            f"聚焦 {focus_project} · {inbox_count} 张真金提案待拍板，{total_dead_ends} 条死胡同已标记避坑。",
            110,
        )
    elif unfinished_threads:
        headline = compact_text(
            f"聚焦 {focus_project} · {len(unfinished_threads)} 条推进中主线，{total_dead_ends} 条死胡同已沉淀。",
            110,
        )
    else:
        headline = compact_text(
            f"近期主线 {focus_project} 已基本收敛，{total_dead_ends} 条踩坑路径可供直接复用。",
            110,
        )

    if focus_thread and focus_thread.next_optimal_move:
        recommended_first_move = focus_thread.next_optimal_move
    elif focus_eps:
        latest_ep = focus_eps[0]
        if latest_ep.dead_ends and count_unresolved_dead_ends(latest_ep) > 0:
            unresolved_de = next(
                (de for de in reversed(latest_ep.dead_ends) if UNRESOLVED_MARKER in (de.why_falsified or "")),
                latest_ep.dead_ends[-1],
            )
            recommended_first_move = compact_text(
                f"优先解除「{compact_text(unresolved_de.failure_signal, 60)}」，再推进最小验证提交。",
                150,
            )
        else:
            recommended_first_move = compact_text(
                f"从「{compact_text(latest_ep.breakthrough_outcome or latest_ep.title, 64)}」续接并完成回归验证。",
                150,
            )
    else:
        recommended_first_move = "核查最近活跃主线并执行最小可验证下一步。"

    source_episode_ids: list[str] = []
    for ep in focus_eps[:4]:
        if ep.episode_id not in source_episode_ids:
            source_episode_ids.append(ep.episode_id)
    for th in threads:
        if th.status == "blocked" and th.episode_ids:
            tail_id = th.episode_ids[-1]
            if tail_id not in source_episode_ids and len(source_episode_ids) < 6:
                source_episode_ids.append(tail_id)

    avoid_lines: list[str] = []
    seen_avoid: set[str] = set()
    invariants: list[str] = []
    anchor_ids: list[str] = []

    for ep in focus_eps[:4]:
        for de in ep.dead_ends:
            sig = f"{compact_text(de.hypothesis, 60)} -> {compact_text(de.failure_signal, 75)}"
            if sig not in seen_avoid and len(avoid_lines) < 4:
                seen_avoid.add(sig)
                avoid_lines.append(sig)
        if ep.invariant_learned and ep.invariant_learned not in invariants and len(invariants) < 3:
            invariants.append(compact_text(ep.invariant_learned, 120))
        for eid in ep.anchor_event_ids:
            if eid not in anchor_ids and len(anchor_ids) < 8:
                anchor_ids.append(eid)

    if focus_eps:
        latest_focus = focus_eps[0]
        header_line = f"请直接续接项目 `{focus_project}`（最近活动：{latest_focus.day}，{latest_focus.ended_at[:16]} UTC）。"
    elif focus_thread:
        header_line = f"请直接续接项目 `{focus_project}`（主线状态：{focus_thread.status}，最近活动：{focus_thread.last_seen_at[:10]}）。"
    else:
        header_line = f"请直接续接项目 `{focus_project}`。"
    prompt_parts = [
        header_line,
        "",
        f"## 当前焦点\n{headline}",
    ]
    if unfinished_threads:
        prompt_parts.append("\n## 未收口主线")
        prompt_parts.extend(f"- {item}" for item in unfinished_threads)
    if active_blockers:
        prompt_parts.append("\n## 活跃卡点")
        prompt_parts.extend(f"- {blk}" for blk in active_blockers)
    if avoid_lines:
        prompt_parts.append("\n## 切勿重复的已证伪路径")
        prompt_parts.extend(f"- {line}" for line in avoid_lines)
    if invariants:
        prompt_parts.append("\n## 既有不变量")
        prompt_parts.extend(f"- {inv}" for inv in invariants)
    if anchor_ids:
        prompt_parts.append(f"\n## 关键证据锚点\nEvent IDs: {', '.join(anchor_ids)}")
    prompt_parts.append(f"\n## 推荐第一步\n{recommended_first_move}")

    return MorningReentryCapsule(
        generated_at=now_iso,
        headline=headline,
        focus_project=focus_project,
        unfinished_threads=unfinished_threads,
        active_blockers=active_blockers,
        recommended_first_move=recommended_first_move,
        reentry_prompt="\n".join(prompt_parts),
        source_episode_ids=source_episode_ids,
    )
