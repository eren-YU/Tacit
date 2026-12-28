"""Build cross-day causal DAG ProjectThreads from IntentEpisodes and Proposals."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from typing import Literal

from tacit.core.schemas import AtlasEdge, AtlasNode, IntentEpisode, ProjectThread, ProposalCard
from tacit.graph.episodes import (
    UNRESOLVED_MARKER,
    compact_text,
    normalize_project_display,
    normalize_project_key,
    parse_iso_ts,
)

_COMPLETION_RE = re.compile(
    r"(已合并|merged|completed|shipped|上线|已发布|全部通过|all tests pass|100%\s*pass|done)",
    re.IGNORECASE,
)


def count_resolved_dead_ends(ep: IntentEpisode) -> int:
    """Count resolved dead-end branches honestly using metadata or branch markers."""
    meta_val = ep.metadata.get("resolved_dead_end_count") if ep.metadata else None
    if isinstance(meta_val, int) and meta_val >= 0:
        return min(meta_val, len(ep.dead_ends)) if ep.dead_ends else 0
    return sum(1 for de in ep.dead_ends if UNRESOLVED_MARKER not in (de.why_falsified or ""))


def count_unresolved_dead_ends(ep: IntentEpisode) -> int:
    """Count dead-end branches without verified recovery."""
    meta_val = ep.metadata.get("unresolved_dead_end_count") if ep.metadata else None
    if isinstance(meta_val, int) and meta_val >= 0:
        return min(meta_val, len(ep.dead_ends)) if ep.dead_ends else 0
    return sum(1 for de in ep.dead_ends if UNRESOLVED_MARKER in (de.why_falsified or ""))


def _make_thread_id(project_key: str) -> str:
    digest = hashlib.sha256(project_key.encode("utf-8")).hexdigest()[:12]
    return f"th-{digest}"


def _make_node_id(project_key: str, role: str, idx: int, seed: str) -> str:
    digest = hashlib.sha256(f"{project_key}|{role}|{idx}|{seed}".encode("utf-8")).hexdigest()[:10]
    return f"nd-{digest}"


def _infer_status(
    group_eps: list[IntentEpisode],
    linked_proposals: list[ProposalCard],
    global_latest_ts_epoch: float,
) -> Literal["active", "shipping", "blocked", "completed"]:
    latest = group_eps[-1]
    latest_unresolved = count_unresolved_dead_ends(latest)
    latest_is_err = bool(latest.metadata.get("last_event_is_error")) if latest.metadata else False
    latest_outcome = latest.breakthrough_outcome or ""
    total_commits = sum(ep.commit_count for ep in group_eps)
    has_passing_exp = any(bool(ep.metadata.get("has_passing_experiment")) for ep in group_eps)
    latest_has_passing_exp = bool(latest.metadata.get("has_passing_experiment"))
    latest_resolved = count_resolved_dead_ends(latest)

    if (
        latest_outcome.startswith("当前停留在未解决故障")
        or (latest_unresolved > 0 and latest.commit_count == 0 and not latest_has_passing_exp)
        or (latest_is_err and latest.commit_count == 0 and latest_resolved == 0 and not latest_has_passing_exp)
    ):
        return "blocked"

    accepted = [p for p in linked_proposals if p.status == "accepted"]
    inbox = [p for p in linked_proposals if p.status == "inbox"]
    if accepted or (latest.commit_count > 0 and inbox):
        return "shipping"

    latest_epoch = parse_iso_ts(latest.ended_at).timestamp()
    age_days = max(0.0, (global_latest_ts_epoch - latest_epoch) / 86400.0)
    explicit_done = bool(_COMPLETION_RE.search(latest_outcome))

    if (total_commits > 0 or has_passing_exp) and (
        explicit_done
        or (latest.commit_count > 0 and not inbox and age_days >= 1.5)
        or (latest_has_passing_exp and not inbox and age_days >= 1.5)
    ):
        return "completed"

    return "active"


def _add_edge(
    edges: list[AtlasEdge],
    seen: set[tuple[str, str, str]],
    source_id: str,
    target_id: str,
    relation: Literal["leads_to", "falsified_by", "pivoted_to", "unblocks", "ships"],
    label: str = "",
) -> None:
    if not source_id or not target_id or source_id == target_id:
        return
    key = (source_id, target_id, relation)
    if key in seen:
        return
    seen.add(key)
    edges.append(AtlasEdge(source_id=source_id, target_id=target_id, relation=relation, label=label))


def _episode_real_anchors(ep: IntentEpisode, preferred: list[str] | None = None, limit: int = 6) -> list[str]:
    allowed = set(ep.anchor_event_ids)
    for de in ep.dead_ends:
        allowed.update(de.anchor_event_ids)
    out: list[str] = []
    if preferred:
        for eid in preferred:
            if eid in allowed and eid not in out and len(out) < limit:
                out.append(eid)
    for eid in ep.anchor_event_ids:
        if eid not in out and len(out) < limit:
            out.append(eid)
    return out


def _build_thread_dag(
    project_key: str,
    group_eps: list[IntentEpisode],
    status: Literal["active", "shipping", "blocked", "completed"],
    current_blocker: str,
) -> tuple[list[AtlasNode], list[AtlasEdge]]:
    nodes: list[AtlasNode] = []
    edges: list[AtlasEdge] = []
    seen_edges: set[tuple[str, str, str]] = set()
    dead_end_budget = 10
    dead_ends_added = 0
    node_seq = 0

    first_ep = group_eps[0]
    origin_id = _make_node_id(project_key, "origin", node_seq, first_ep.episode_id)
    node_seq += 1
    nodes.append(
        AtlasNode(
            node_id=origin_id,
            day=first_ep.day,
            label=compact_text(f"起点 · {first_ep.day[5:] if len(first_ep.day) >= 10 else first_ep.day}", 28),
            node_type="origin",
            summary=compact_text(first_ep.anomaly_trigger or first_ep.title, 180),
            episode_id=first_ep.episode_id,
            anchor_event_ids=_episode_real_anchors(first_ep, limit=4),
        )
    )

    spine_id = origin_id
    prev_was_pivot_or_dead = False
    unresolved_dead_node_ids: list[str] = []
    last_ep_dead_node_ids: list[str] = []

    for ep_idx, ep in enumerate(group_eps):
        is_last = ep_idx == len(group_eps) - 1
        ep_dead_ids: list[str] = []

        # Dead-end branches
        if dead_ends_added < dead_end_budget and ep.dead_ends:
            take = min(2, dead_end_budget - dead_ends_added, len(ep.dead_ends))
            for de_idx, de in enumerate(ep.dead_ends[:take]):
                de_id = _make_node_id(project_key, "dead_end", node_seq, f"{ep.episode_id}:{de_idx}")
                node_seq += 1
                dead_ends_added += 1
                nodes.append(
                    AtlasNode(
                        node_id=de_id,
                        day=ep.day,
                        label=compact_text(f"死胡同 · {de.hypothesis}", 28),
                        node_type="dead_end",
                        summary=compact_text(f"{de.failure_signal} — {de.why_falsified}", 190),
                        episode_id=ep.episode_id,
                        anchor_event_ids=_episode_real_anchors(ep, preferred=de.anchor_event_ids, limit=4),
                    )
                )
                _add_edge(edges, seen_edges, spine_id, de_id, "falsified_by", "证伪")
                ep_dead_ids.append(de_id)
                if UNRESOLVED_MARKER in (de.why_falsified or ""):
                    unresolved_dead_node_ids.append(de_id)

        # Pivot node bridging dead-ends or cross-day redirection
        pivot_id = ""
        if ep.pivot_signal and (ep_dead_ids or ep_idx > 0):
            pivot_id = _make_node_id(project_key, "pivot", node_seq, ep.episode_id)
            node_seq += 1
            nodes.append(
                AtlasNode(
                    node_id=pivot_id,
                    day=ep.day,
                    label=compact_text(f"拐点 · {ep.day[5:] if len(ep.day) >= 10 else ep.day}", 28),
                    node_type="pivot",
                    summary=compact_text(ep.pivot_signal, 180),
                    episode_id=ep.episode_id,
                    anchor_event_ids=_episode_real_anchors(ep, limit=4),
                )
            )
            if ep_dead_ids:
                for de_id in ep_dead_ids:
                    _add_edge(edges, seen_edges, de_id, pivot_id, "pivoted_to", "转向")
            else:
                _add_edge(edges, seen_edges, spine_id, pivot_id, "pivoted_to", "重定向")
            spine_id = pivot_id
            prev_was_pivot_or_dead = True

        # Intermediate milestone node (skip duplicating the final episode unless active with multi-step progress)
        if not is_last:
            ms_id = _make_node_id(project_key, "milestone", node_seq, ep.episode_id)
            node_seq += 1
            ms_label_seed = "代码提交" if ep.commit_count > 0 else (ep.day[5:] if len(ep.day) >= 10 else ep.day)
            nodes.append(
                AtlasNode(
                    node_id=ms_id,
                    day=ep.day,
                    label=compact_text(f"里程碑 · {ms_label_seed}", 28),
                    node_type="milestone",
                    summary=compact_text(ep.breakthrough_outcome or ep.invariant_learned or ep.title, 180),
                    episode_id=ep.episode_id,
                    anchor_event_ids=_episode_real_anchors(ep, limit=5),
                )
            )
            if prev_was_pivot_or_dead:
                _add_edge(edges, seen_edges, spine_id, ms_id, "unblocks", "打通")
            else:
                _add_edge(edges, seen_edges, spine_id, ms_id, "leads_to", "推进")
            if ep_dead_ids and not pivot_id:
                for de_id in ep_dead_ids:
                    if de_id not in unresolved_dead_node_ids:
                        _add_edge(edges, seen_edges, de_id, ms_id, "pivoted_to", "修正收敛")
            spine_id = ms_id
            prev_was_pivot_or_dead = False
        else:
            last_ep_dead_node_ids = ep_dead_ids

    # Terminal node representing latest status
    last_ep = group_eps[-1]
    if status == "blocked":
        term_id = _make_node_id(project_key, "blocker", node_seq, last_ep.episode_id)
        nodes.append(
            AtlasNode(
                node_id=term_id,
                day=last_ep.day,
                label="当前卡点",
                node_type="blocker",
                summary=compact_text(current_blocker or last_ep.breakthrough_outcome or last_ep.anomaly_trigger, 190),
                episode_id=last_ep.episode_id,
                anchor_event_ids=_episode_real_anchors(last_ep, limit=5),
            )
        )
        blocker_sources = [nid for nid in last_ep_dead_node_ids if nid in unresolved_dead_node_ids]
        if blocker_sources:
            for de_id in blocker_sources:
                _add_edge(edges, seen_edges, de_id, term_id, "leads_to", "阻塞")
        else:
            _add_edge(edges, seen_edges, spine_id, term_id, "falsified_by", "阻塞")
    elif status in ("shipping", "completed"):
        term_id = _make_node_id(project_key, "shipped", node_seq, last_ep.episode_id)
        nodes.append(
            AtlasNode(
                node_id=term_id,
                day=last_ep.day,
                label="交付收敛" if status == "shipping" else "阶段完结",
                node_type="shipped",
                summary=compact_text(last_ep.breakthrough_outcome or last_ep.invariant_learned or last_ep.title, 190),
                episode_id=last_ep.episode_id,
                anchor_event_ids=_episode_real_anchors(last_ep, limit=5),
            )
        )
        _add_edge(edges, seen_edges, spine_id, term_id, "ships", "交付" if status == "shipping" else "收口")
        if last_ep_dead_node_ids:
            for de_id in last_ep_dead_node_ids:
                has_out = any(e.source_id == de_id for e in edges)
                if not has_out:
                    _add_edge(edges, seen_edges, de_id, term_id, "pivoted_to", "绕开收敛")
    else:
        # Active thread: add terminal milestone so latest state is explicitly anchored
        term_id = _make_node_id(project_key, "milestone", node_seq, f"tail:{last_ep.episode_id}")
        nodes.append(
            AtlasNode(
                node_id=term_id,
                day=last_ep.day,
                label=compact_text(f"最新进展 · {last_ep.day[5:] if len(last_ep.day) >= 10 else last_ep.day}", 28),
                node_type="milestone",
                summary=compact_text(last_ep.breakthrough_outcome or last_ep.title, 190),
                episode_id=last_ep.episode_id,
                anchor_event_ids=_episode_real_anchors(last_ep, limit=5),
            )
        )
        rel: Literal["leads_to", "unblocks"] = "unblocks" if prev_was_pivot_or_dead else "leads_to"
        _add_edge(edges, seen_edges, spine_id, term_id, rel, "打通" if rel == "unblocks" else "推进")
        if last_ep_dead_node_ids:
            for de_id in last_ep_dead_node_ids:
                has_out = any(e.source_id == de_id for e in edges)
                if not has_out and de_id not in unresolved_dead_node_ids:
                    _add_edge(edges, seen_edges, de_id, term_id, "pivoted_to", "修正收敛")

    return nodes, edges


def _find_current_blocker(
    group_eps: list[IntentEpisode],
    status: Literal["active", "shipping", "blocked", "completed"],
) -> tuple[str, str]:
    """Return (blocker_text, hypothesis_to_avoid)."""
    latest = group_eps[-1]
    if status == "blocked":
        for de in reversed(latest.dead_ends):
            if UNRESOLVED_MARKER in (de.why_falsified or ""):
                return compact_text(de.failure_signal, 160), compact_text(de.hypothesis, 70)
        if latest.dead_ends:
            return compact_text(latest.dead_ends[-1].failure_signal, 160), compact_text(latest.dead_ends[-1].hypothesis, 70)
        return compact_text(latest.breakthrough_outcome or latest.anomaly_trigger, 160), ""

    # On active threads, scan recent tail episodes until a commit/passing experiment clears prior faults
    if status == "active":
        latest_epoch = parse_iso_ts(latest.ended_at).timestamp()
        for ep in reversed(group_eps[-3:]):
            age_days = (latest_epoch - parse_iso_ts(ep.ended_at).timestamp()) / 86400.0
            if age_days > 2.0:
                break
            for de in reversed(ep.dead_ends):
                if UNRESOLVED_MARKER in (de.why_falsified or ""):
                    return compact_text(de.failure_signal, 140), compact_text(de.hypothesis, 70)
            if ep.commit_count > 0 or bool(ep.metadata.get("has_passing_experiment")):
                break
    return "", ""


def _build_next_move(
    status: Literal["active", "shipping", "blocked", "completed"],
    current_blocker: str,
    avoid_hypothesis: str,
    latest: IntentEpisode,
    linked_proposals: list[ProposalCard],
) -> str:
    inbox_count = sum(1 for p in linked_proposals if p.status == "inbox")
    if current_blocker:
        avoid = f"，避开已证伪方向「{avoid_hypothesis}」" if avoid_hypothesis else ""
        return compact_text(f"优先解除卡点「{compact_text(current_blocker, 64)}」{avoid}，先做最小复现。", 160)
    if inbox_count > 0:
        return compact_text(f"审阅该主线 {inbox_count} 张待放行提案，并围绕「{latest.title}」执行回归验收。", 160)
    if status == "shipping":
        return compact_text(f"核验已交付产物在真实工作流中的命中率，确认「{latest.title}」端到端闭环。", 160)
    if status == "completed":
        if latest.invariant_learned:
            return compact_text(f"已收敛；复用该主线不变量即可：{latest.invariant_learned}", 160)
        return compact_text("已收口，仅在出现新回归或需求扩展时重新开启主线。", 140)
    outcome_hint = compact_text(latest.breakthrough_outcome or latest.anomaly_trigger, 60)
    return compact_text(f"从「{outcome_hint}」续推下一步最小可验证改动并固化为提交。", 160)


def _match_proposals_for_thread(
    project_key: str,
    episode_id_set: set[str],
    proposals: list[ProposalCard],
) -> list[ProposalCard]:
    matched: list[ProposalCard] = []
    seen: set[str] = set()
    for prop in proposals:
        if prop.proposal_id in seen:
            continue
        prop_proj_key = normalize_project_key(prop.project) if (prop.project or "").strip() else ""
        ep_overlap = bool(episode_id_set.intersection(prop.episode_ids))
        if (prop_proj_key and prop_proj_key == project_key) or ep_overlap:
            seen.add(prop.proposal_id)
            matched.append(prop)
    matched.sort(key=lambda p: (p.red_team_score, p.proposal_id), reverse=True)
    return matched


def build_project_threads(
    episodes: list[IntentEpisode],
    proposals: list[ProposalCard] | None = None,
) -> list[ProjectThread]:
    """Aggregate IntentEpisodes across days into causal DAG ProjectThreads."""
    if not episodes:
        return []

    props = proposals or []
    grouped: dict[str, list[IntentEpisode]] = defaultdict(list)
    for ep in episodes:
        key = normalize_project_key(ep.project)
        grouped[key].append(ep)

    global_latest_epoch = max(parse_iso_ts(ep.ended_at).timestamp() for ep in episodes)
    threads: list[ProjectThread] = []

    for project_key, group_eps in grouped.items():
        group_eps.sort(key=lambda ep: (parse_iso_ts(ep.started_at), ep.episode_id))
        display_counts = Counter(normalize_project_display(ep.project) for ep in group_eps)
        display_project = display_counts.most_common(1)[0][0]

        episode_ids = [ep.episode_id for ep in group_eps]
        episode_id_set = set(episode_ids)
        linked_proposals = _match_proposals_for_thread(project_key, episode_id_set, props)
        proposal_ids = [p.proposal_id for p in linked_proposals]

        active_days = len({ep.day for ep in group_eps if ep.day}) or 1
        dead_ends_resolved = sum(count_resolved_dead_ends(ep) for ep in group_eps)
        total_commits = sum(ep.commit_count for ep in group_eps)
        event_count = sum(ep.event_count for ep in group_eps)

        status = _infer_status(group_eps, linked_proposals, global_latest_epoch)
        current_blocker, avoid_hyp = _find_current_blocker(group_eps, status)
        nodes, edges = _build_thread_dag(project_key, group_eps, status, current_blocker)

        latest = group_eps[-1]
        first = group_eps[0]
        next_move = _build_next_move(status, current_blocker, avoid_hyp, latest, linked_proposals)

        topic_raw = latest.title.split("·", 1)[-1].strip() if "·" in latest.title else latest.title
        title = compact_text(f"{display_project} · {topic_raw}", 60)

        status_text = {
            "active": "推进中",
            "shipping": "交付中",
            "blocked": "受阻",
            "completed": "已收口",
        }[status]
        tail_fact = f"当前卡点：{current_blocker}" if current_blocker else f"最新进展：{latest.breakthrough_outcome or latest.anomaly_trigger}"
        summary = compact_text(
            f"[{status_text}] 横跨 {active_days} 天、{len(group_eps)} 段战役（{event_count} 条痕迹，{total_commits} 次提交，{dead_ends_resolved} 个死胡同已收敛）。{tail_fact}",
            260,
        )

        threads.append(
            ProjectThread(
                thread_id=_make_thread_id(project_key),
                project=display_project,
                title=title,
                summary=summary,
                status=status,
                first_seen_at=first.started_at,
                last_seen_at=latest.ended_at,
                active_days=active_days,
                episode_ids=episode_ids,
                proposal_ids=proposal_ids,
                dead_ends_resolved=dead_ends_resolved,
                event_count=event_count,
                nodes=nodes,
                edges=edges,
                current_blocker=current_blocker,
                next_optimal_move=next_move,
            )
        )

    threads.sort(key=lambda th: (th.event_count, parse_iso_ts(th.last_seen_at)), reverse=True)
    return threads
