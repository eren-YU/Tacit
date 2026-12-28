"""Build honest, evidence-grounded WrappedReport cognitive asset summaries."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from tacit.core.schemas import (
    CouncilRunSummary,
    IntentEpisode,
    ProjectThread,
    ProposalCard,
    TraceEvent,
    WrappedHighlight,
    WrappedReport,
)
from tacit.graph.causal_atlas import count_resolved_dead_ends
from tacit.graph.episodes import compact_text, normalize_project_display, normalize_project_key, parse_iso_ts


def _event_day(ev: TraceEvent) -> str:
    day = (ev.day or "").strip()
    if len(day) >= 10 and day[4:5] == "-" and day[7:8] == "-":
        return day[:10]
    return parse_iso_ts(ev.occurred_at).strftime("%Y-%m-%d")


def _compute_window(
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
    runs: list[CouncilRunSummary],
) -> tuple[str, str]:
    days: list[str] = []
    if events:
        days = sorted({_event_day(ev) for ev in events if ev.day or ev.occurred_at})
    elif episodes:
        days = sorted({ep.day for ep in episodes if ep.day})
    if days:
        return days[0], days[-1]
    run_starts = sorted(r.window_start[:10] for r in runs if r.window_start)
    run_ends = sorted(r.window_end[:10] for r in runs if r.window_end)
    return (run_starts[0] if run_starts else "", run_ends[-1] if run_ends else "")


def build_wrapped_report(
    events: list[TraceEvent],
    episodes: list[IntentEpisode],
    threads: list[ProjectThread],
    proposals: list[ProposalCard],
    runs: list[CouncilRunSummary],
    period_label: str = "近 7 天认知资产报告",
) -> WrappedReport:
    """Aggregate raw traces, episodes, threads, proposals, and runs into a WrappedReport."""
    now_iso = datetime.now(timezone.utc).isoformat()
    window_start, window_end = _compute_window(events, episodes, runs)

    total_events = len(events)
    total_episodes = len(episodes)
    total_dead_ends_mapped = sum(len(ep.dead_ends) for ep in episodes)
    total_commits = (
        sum(1 for ev in events if ev.kind == "git_commit")
        if events
        else sum(ep.commit_count for ep in episodes)
    )
    total_failures_recovered = (
        sum(count_resolved_dead_ends(ep) for ep in episodes)
        if episodes
        else sum(1 for ev in events if ev.kind == "tool_recovery")
    )
    total_cf_minutes = sum(max(0, ep.counterfactual_cost_minutes) for ep in episodes)
    tokens_burned = sum(max(0, r.total_tokens) for r in runs)

    prop_intercepted = sum(1 for p in proposals if p.status == "intercepted")
    run_intercepted = sum(max(0, r.proposals_intercepted) for r in runs)
    candidates_intercepted = max(prop_intercepted, run_intercepted)

    passed_proposals = [p for p in proposals if p.status in ("inbox", "accepted")]
    skills_forged = sum(1 for p in passed_proposals if p.proposal_type == "skill")
    articles_drafted = sum(1 for p in passed_proposals if p.proposal_type == "article")
    strategies_surfaced = sum(1 for p in passed_proposals if p.proposal_type == "strategy")
    passed_count = len(passed_proposals)

    if total_events == 0 and passed_count == 0:
        compression_label = "0 原始痕迹 · 等待首次扫描与精炼"
    elif total_events == 0:
        compression_label = f"0 原始痕迹 → {passed_count} 张放行真金"
    else:
        noise_pct = max(0.0, (1.0 - passed_count / total_events) * 100.0)
        compression_label = f"{total_events:,} 原始痕迹 → {passed_count} 张放行真金 ({noise_pct:.1f}% 降噪)"

    # Source distribution
    source_counter = Counter(ev.source for ev in events if ev.source)
    source_distribution: list[dict[str, Any]] = [
        {
            "source": src,
            "count": count,
            "pct": round(count * 100.0 / total_events, 1) if total_events > 0 else 0.0,
        }
        for src, count in sorted(source_counter.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    # Project distribution (merge event counts + episode dead-ends via normalized key)
    proj_event_counts: Counter[str] = Counter()
    proj_dead_ends: Counter[str] = Counter()
    proj_display_votes: dict[str, Counter[str]] = defaultdict(Counter)

    for ev in events:
        display = normalize_project_display(ev.project, cwd=ev.cwd, source=ev.source)
        key = normalize_project_key(display)
        proj_event_counts[key] += 1
        proj_display_votes[key][display] += 1

    for ep in episodes:
        display = normalize_project_display(ep.project)
        key = normalize_project_key(display)
        proj_dead_ends[key] += len(ep.dead_ends)
        proj_display_votes[key][display] += 1

    all_proj_keys = set(proj_event_counts) | set(proj_dead_ends)
    proj_rows: list[dict[str, Any]] = []
    for key in all_proj_keys:
        count = proj_event_counts[key]
        dead_cnt = proj_dead_ends[key]
        display = proj_display_votes[key].most_common(1)[0][0]
        proj_rows.append(
            {
                "project": display,
                "count": count,
                "dead_ends": dead_cnt,
                "pct": round(count * 100.0 / total_events, 1) if total_events > 0 else 0.0,
            }
        )
    proj_rows.sort(key=lambda r: (-int(r["count"]), -int(r["dead_ends"]), str(r["project"])))
    project_distribution = proj_rows[:12]

    # Daily intensity
    daily_buckets: dict[str, dict[str, int]] = defaultdict(lambda: {"events": 0, "errors": 0, "commits": 0})
    for ev in events:
        day = _event_day(ev)
        daily_buckets[day]["events"] += 1
        if ev.is_error or ev.kind == "tool_failure":
            daily_buckets[day]["errors"] += 1
        if ev.kind == "git_commit":
            daily_buckets[day]["commits"] += 1

    daily_intensity: list[dict[str, Any]] = [
        {
            "day": day,
            "events": vals["events"],
            "errors": vals["errors"],
            "commits": vals["commits"],
        }
        for day, vals in sorted(daily_buckets.items())
    ]

    # Headline campaign
    top_thread = max(threads, key=lambda t: (t.event_count, t.dead_ends_resolved, t.active_days), default=None)
    if top_thread is not None:
        headline_campaign = compact_text(
            f"{top_thread.project}（{top_thread.active_days} 天 · {top_thread.event_count} 条痕迹 · "
            f"{top_thread.dead_ends_resolved} 个死胡同已收敛）",
            100,
        )
    elif project_distribution:
        top_p = project_distribution[0]
        headline_campaign = compact_text(
            f"{top_p['project']}（{top_p['count']} 条痕迹 · {top_p['dead_ends']} 条死胡同）",
            100,
        )
    else:
        headline_campaign = "等待首次认知战役聚合"

    # Honest narrative summary
    if total_events == 0 and total_episodes == 0:
        narrative_summary = "当前窗口尚无本地只读痕迹。执行一次时光回溯扫描后，此处将自动汇总战役分布、死胡同拦截率与真金资产。"
    else:
        span_note = f"{window_start} 至 {window_end}" if window_start and window_end else period_label
        token_note = f"精炼共消耗 {tokens_burned:,} tokens。" if tokens_burned > 0 else "当前尚无大模型精炼消耗记录。"
        narrative_summary = compact_text(
            f"{span_note} 期间，共摄取 {total_events:,} 条原始痕迹并折叠为 {total_episodes} 段意图战役，"
            f"记录 {total_commits} 次提交、绘制 {total_dead_ends_mapped} 条死胡同分支"
            f"（其中 {total_failures_recovered} 条已确认收敛）。"
            f"经议会红队筛选后放行 {passed_count} 张资产、拦截 {candidates_intercepted} 张低信噪比候选；{token_note}",
            360,
        )

    # Highlights (3-5 crisp grounded cards)
    highlights: list[WrappedHighlight] = []
    if total_events > 0 or total_episodes > 0:
        if top_thread is not None:
            highlights.append(
                WrappedHighlight(
                    label="主力战役",
                    title=compact_text(top_thread.project, 40),
                    metric=f"{top_thread.event_count:,} 痕迹",
                    detail=compact_text(f"跨 {top_thread.active_days} 天推进，状态：{top_thread.status}", 90),
                    project=top_thread.project,
                )
            )
        elif project_distribution:
            top_p = project_distribution[0]
            highlights.append(
                WrappedHighlight(
                    label="主力战役",
                    title=str(top_p["project"]),
                    metric=f"{top_p['count']:,} 痕迹",
                    detail=f"占总活动 {top_p['pct']}%，共识别 {top_p['dead_ends']} 条死胡同",
                    project=str(top_p["project"]),
                )
            )

        highlights.append(
            WrappedHighlight(
                label="避坑账本",
                title="死胡同与故障收敛",
                metric=f"{total_failures_recovered}/{total_dead_ends_mapped}",
                detail=f"启发式估算避免重复排查约 {total_cf_minutes} 分钟（非实测工时）" if total_cf_minutes > 0 else "尚未观测到失败分支",
                project=top_thread.project if top_thread else "",
            )
        )

        highlights.append(
            WrappedHighlight(
                label="降噪效率",
                title="红队放行压缩率",
                metric=f"{passed_count} 张真金",
                detail=f"拦截 {candidates_intercepted} 张低质候选 · Skill {skills_forged} / 文章 {articles_drafted} / 战略 {strategies_surfaced}",
                project="",
            )
        )

        if passed_proposals:
            best = max(passed_proposals, key=lambda p: (p.red_team_score, p.proposal_id))
            highlights.append(
                WrappedHighlight(
                    label="最高分真金",
                    title=compact_text(best.title, 44),
                    metric=f"{best.red_team_score:.1f} 分",
                    detail=compact_text(best.sharp_claim, 90),
                    project=best.project,
                )
            )

        if daily_intensity:
            peak = max(daily_intensity, key=lambda d: (d["events"], d["commits"], -d["errors"]))
            highlights.append(
                WrappedHighlight(
                    label="峰值日",
                    title=peak["day"],
                    metric=f"{peak['events']:,} 事件",
                    detail=f"提交 {peak['commits']} 次 · 故障信号 {peak['errors']} 条",
                    project="",
                )
            )
    else:
        highlights = [
            WrappedHighlight(
                label="数据状态",
                title="等待首次扫描",
                metric="0 痕迹",
                detail="点击执行时光回溯扫描以加载本地只读轨迹",
                project="",
            ),
            WrappedHighlight(
                label="避坑账本",
                title="死胡同待绘制",
                metric="0/0",
                detail="系统将在扫描后自动配对假设、失败与拐点",
                project="",
            ),
            WrappedHighlight(
                label="精炼漏斗",
                title="议会红队待命",
                metric="0 张真金",
                detail="只有通过证据锚点与红队阈值的提案才会放行",
                project="",
            ),
        ]

    # Top invariants ranked by episode signal density
    ranked_eps = sorted(
        episodes,
        key=lambda ep: (len(ep.dead_ends) * 3 + ep.commit_count * 2 + ep.event_count * 0.1, parse_iso_ts(ep.started_at).timestamp()),
        reverse=True,
    )
    top_invariants: list[str] = []
    for ep in ranked_eps:
        inv = (ep.invariant_learned or "").strip()
        if inv and inv not in top_invariants:
            top_invariants.append(compact_text(inv, 200))
        if len(top_invariants) >= 8:
            break

    # Shipped assets (accepted first, then inbox, ordered by red_team_score DESC)
    ordered_assets = sorted(
        passed_proposals,
        key=lambda p: (0 if p.status == "accepted" else 1, -p.red_team_score, p.proposal_id),
    )
    shipped_assets: list[dict[str, Any]] = [
        {
            "title": p.title,
            "type": p.proposal_type,
            "score": round(float(p.red_team_score), 2),
            "status": p.status,
            "project": p.project,
        }
        for p in ordered_assets[:12]
    ]

    return WrappedReport(
        period_label=period_label,
        window_start=window_start,
        window_end=window_end,
        generated_at=now_iso,
        total_events=total_events,
        total_episodes=total_episodes,
        total_dead_ends_mapped=total_dead_ends_mapped,
        total_commits=total_commits,
        total_failures_recovered=total_failures_recovered,
        tokens_burned=tokens_burned,
        candidates_intercepted=candidates_intercepted,
        skills_forged=skills_forged,
        articles_drafted=articles_drafted,
        strategies_surfaced=strategies_surfaced,
        compression_label=compression_label,
        source_distribution=source_distribution,
        project_distribution=project_distribution,
        daily_intensity=daily_intensity,
        headline_campaign=headline_campaign,
        narrative_summary=narrative_summary,
        highlights=highlights[:5],
        top_invariants=top_invariants,
        shipped_assets=shipped_assets,
    )
