"""Distill raw TraceEvent streams into counterfactual IntentEpisode units."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from tacit.core.schemas import DeadEndBranch, IntentEpisode, TraceEvent
from tacit.knowledge.project_key import normalize_project_key as _shared_normalize_project_key

STANDALONE_KINDS = frozenset({"git_commit", "experiment_result", "meeting_decision"})
LOW_SIGNAL_NOISE_KINDS = frozenset({"focus_snapshot", "tool_call"})
UNRESOLVED_MARKER = "尚未观测到验证通过的替代路径"

_GENERIC_DIR_NAMES = frozenset(
    {
        "",
        ".",
        "..",
        "/",
        "users",
        "home",
        "tmp",
        "var",
        "private",
        "documents",
        "projects",
        "desktop",
        "downloads",
        "workspace",
        "workspaces",
        "repos",
        "repo",
        "src",
        "self",
        "mvp",
    }
)


def _is_generic_dir_name(name: str) -> bool:
    low = name.lower()
    return low in _GENERIC_DIR_NAMES or low == Path.home().name.lower()

_ERROR_LINE_RE = re.compile(
    r"(traceback|exception|assertionerror|typeerror|valueerror|keyerror|"
    r"attributeerror|module\s?not\s?found|modulenotfounderror|importerror|"
    r"filenotfounderror|permissionerror|syntaxerror|runtimeerror|indexerror|"
    r"nameerror|zerodivisionerror|timeout|timed out|exit code\s*[1-9]|"
    r"nonzero|non-zero|failed|failure|error:|fatal:|panic:|denied|blocked|"
    r"cannot find|no such file|status\s*(?:4\d\d|5\d\d)|conflict|"
    r"报错|失败|异常|超时|冲突|拒绝|无法|不存在|错误)",
    re.IGNORECASE,
)

_FAILURE_MOTIFS: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(r"(modulenotfound|importerror|no module named|cannot find module|missing dependency|未找到模块|缺少依赖)", re.I),
        "依赖/导入缺失",
        "执行前显式核对运行环境与依赖锁定，先验证模块可导入再跑主流程。",
    ),
    (
        re.compile(r"(filenotfound|no such file|path.*not exist|enoent|路径不存在|找不到文件)", re.I),
        "路径/文件定位偏差",
        "操作文件前先解析真实工作目录与存在性，避免硬编码相对路径。",
    ),
    (
        re.compile(r"(permissionerror|permission denied|eacces|unauthorized|forbidden|401|403|权限|未授权)", re.I),
        "权限/鉴权受限",
        "涉及受保护目录或接口时，先确认只读权限边界与凭证状态再触发写入或调用。",
    ),
    (
        re.compile(r"(timeout|timed out|deadline exceeded|hang|卡死|超时)", re.I),
        "超时/阻塞",
        "对外部调用与长任务强制设置显式超时与增量观测，避免盲等或无限重试。",
    ),
    (
        re.compile(r"(jsondecode|validationerror|pydantic|schema|typeerror|keyerror|attributeerror|invalid json|字段缺失|类型错误)", re.I),
        "数据结构/契约不匹配",
        "跨模块或解析外部输出时先做严格 schema 校验，不要依赖未验证的隐式字段。",
    ),
    (
        re.compile(r"(syntaxerror|indentationerror|compile|build failed|tsc|eslint|语法错误|编译失败)", re.I),
        "语法/构建错误",
        "修改代码后立即执行最小编译/类型检查，避免在未通过静态检查的前提下继续叠加改动。",
    ),
    (
        re.compile(r"(assertionerror|pytest|test failed|verifier|expected.*got|断言|测试失败|未通过)", re.I),
        "断言/验收未通过",
        "以失败用例的最小输入先复现真实契约差异，再修改实现并通过定向回归验证。",
    ),
    (
        re.compile(r"(docker|container|image|network|connection refused|econnrefused|502|503|504|容器|连接拒绝)", re.I),
        "环境/网络依赖故障",
        "先确认容器、端口与本地服务健康状态，再排查业务层逻辑。",
    ),
    (
        re.compile(r"(merge conflict|rebase|git.*conflict|detached head|non-fast-forward|合并冲突)", re.I),
        "Git 状态/合并冲突",
        "变更或变基前先确认工作区与分支基线，避免在脏状态上连续覆盖提交。",
    ),
    (
        re.compile(r"(out of memory|oom|memoryerror|rate.?limit|429|quota|配额|限流|内存溢出)", re.I),
        "资源/配额上限触发",
        "对批处理与模型调用控制并发与分片上限，触发限流/OOM 时先降载再续跑。",
    ),
]

_WHITESPACE_RE = re.compile(r"\s+")
_MARKDOWN_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*\s*")
_LEADING_BULLET_RE = re.compile(r"^[\s#>*\-•]+")


def parse_iso_ts(value: str) -> datetime:
    """Safely parse ISO-8601 timestamps into timezone-aware UTC datetimes."""
    raw = (value or "").strip()
    if not raw:
        return datetime.fromtimestamp(0, tz=timezone.utc)
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        try:
            return datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return datetime.fromtimestamp(0, tz=timezone.utc)


def normalize_project_display(raw_project: str, cwd: str = "", source: str = "") -> str:
    """Extract a clean, human-readable project name without full filesystem prefixes."""
    candidate = (raw_project or "").strip()
    if candidate:
        if "/" in candidate or "\\" in candidate:
            parts = [p for p in re.split(r"[/\\]+", candidate) if p]
            for part in reversed(parts):
                if not _is_generic_dir_name(part):
                    return part
        return _WHITESPACE_RE.sub(" ", candidate).strip()

    cwd_clean = (cwd or "").strip()
    if cwd_clean:
        parts = [p for p in re.split(r"[/\\]+", cwd_clean) if p]
        for part in reversed(parts):
            if not _is_generic_dir_name(part):
                return part

    if source:
        return f"{source}-workspace"
    return "workspace"


def normalize_project_key(project: str) -> str:
    """Canonical lowercase lookup key for grouping projects across days and sources."""
    display = normalize_project_display(project)
    shared = _shared_normalize_project_key(display)
    if shared:
        return shared
    return re.sub(r"\s+", " ", display.strip()).lower()


def compact_text(text: str, max_chars: int = 200) -> str:
    """Flatten whitespace and markdown fences into a crisp single-line snippet."""
    cleaned = _MARKDOWN_FENCE_RE.sub(" ", text or "")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    cleaned = _LEADING_BULLET_RE.sub("", cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[:max_chars]
    # Prefer cutting on natural punctuation or word boundary in the trailing third
    floor = max(12, int(max_chars * 0.65))
    for sep in ("。", "；", "！", "？", ". ", "; ", " | ", ", ", "，", " "):
        idx = cut.rfind(sep)
        if idx >= floor:
            return cut[: idx + (1 if sep in ("。", "；", "！", "？") else 0)].rstrip() + "…"
    return cut.rstrip() + "…"


def _event_day(ev: TraceEvent) -> str:
    day = (ev.day or "").strip()
    if len(day) >= 10 and day[4:5] == "-" and day[7:8] == "-":
        return day[:10]
    return parse_iso_ts(ev.occurred_at).strftime("%Y-%m-%d")


def _is_failure_event(ev: TraceEvent) -> bool:
    return bool(ev.is_error or ev.kind == "tool_failure")


def _extract_sharp_error_line(ev: TraceEvent, max_chars: int = 200) -> str:
    raw = (ev.excerpt or ev.title or "").strip()
    if not raw:
        return f"{ev.source}:{ev.kind} 未提供异常摘要"
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    error_lines = [ln for ln in lines if _ERROR_LINE_RE.search(ln)]
    if error_lines:
        # Prefer the last matching line for tracebacks, unless it's tiny noise
        chosen = error_lines[-1]
        if len(chosen) < 16 and len(error_lines) >= 2:
            chosen = f"{error_lines[-2]} | {chosen}"
        return compact_text(chosen, max_chars)
    return compact_text(lines[0] if lines else raw, max_chars)


def _classify_failure(text: str) -> tuple[str, str]:
    for pattern, label, rule in _FAILURE_MOTIFS:
        if pattern.search(text):
            return label, rule
    return "路径验证失败", "复现最小失败输入并核对假设前提，避免在未定位根因前重复同一操作。"


def _bucket_key_for_event(ev: TraceEvent) -> str:
    proj_raw = (ev.project or "").strip()
    if proj_raw:
        return f"proj:{normalize_project_key(proj_raw)}"
    if (ev.cwd or "").strip():
        derived = normalize_project_display("", cwd=ev.cwd)
        if derived != "workspace":
            return f"proj:{derived.lower()}"
    if (ev.thread_id or "").strip():
        return f"thread:{ev.thread_id.strip()}"
    return f"source:{(ev.source or 'unknown').lower()}"


def _dedupe_events(events: list[TraceEvent]) -> list[TraceEvent]:
    by_id: dict[str, TraceEvent] = {}
    for ev in events:
        if not ev.event_id:
            continue
        existing = by_id.get(ev.event_id)
        if existing is None:
            by_id[ev.event_id] = ev
        else:
            # Prefer event with richer excerpt or project label
            if len(ev.excerpt) > len(existing.excerpt) or (not existing.project and ev.project):
                by_id[ev.event_id] = ev
    return list(by_id.values())


def _split_bucket_into_chunks(
    bucket_events: list[TraceEvent],
    gap_minutes: int,
    thread_shift_minutes: int = 45,
) -> list[list[TraceEvent]]:
    ordered = sorted(bucket_events, key=lambda e: (parse_iso_ts(e.occurred_at), e.event_id))
    chunks: list[list[TraceEvent]] = []
    current: list[TraceEvent] = []
    prev_ts: datetime | None = None
    last_thread_id = ""
    last_thread_ts: datetime | None = None

    for ev in ordered:
        ts = parse_iso_ts(ev.occurred_at)
        ev_thread = (ev.thread_id or "").strip()
        should_split = False
        if prev_ts is not None:
            gap_min = (ts - prev_ts).total_seconds() / 60.0
            if gap_min > gap_minutes:
                should_split = True
            elif (
                ev_thread
                and last_thread_id
                and ev_thread != last_thread_id
                and last_thread_ts is not None
                and ((ts - last_thread_ts).total_seconds() / 60.0) > thread_shift_minutes
            ):
                should_split = True

        if should_split and current:
            chunks.append(current)
            current = []
            last_thread_id = ""
            last_thread_ts = None

        current.append(ev)
        prev_ts = ts
        if ev_thread:
            last_thread_id = ev_thread
            last_thread_ts = ts

    if current:
        chunks.append(current)
    return chunks


def _merge_single_event_noise(
    chunks: list[list[TraceEvent]],
    merge_window_minutes: int,
) -> list[list[TraceEvent]]:
    if not chunks:
        return []
    anchors: list[list[TraceEvent]] = []
    singles: list[TraceEvent] = []
    for ch in chunks:
        if len(ch) == 1 and ch[0].kind not in STANDALONE_KINDS:
            singles.append(ch[0])
        else:
            anchors.append(list(ch))

    kept_singles: list[list[TraceEvent]] = []
    for ev in singles:
        ev_ts = parse_iso_ts(ev.occurred_at)
        best_idx = -1
        best_dist = float("inf")
        for idx, group in enumerate(anchors):
            start_ts = parse_iso_ts(group[0].occurred_at)
            end_ts = parse_iso_ts(group[-1].occurred_at)
            if ev_ts < start_ts:
                dist = (start_ts - ev_ts).total_seconds() / 60.0
            elif ev_ts > end_ts:
                dist = (ev_ts - end_ts).total_seconds() / 60.0
            else:
                dist = 0.0
            if dist <= merge_window_minutes and dist < best_dist:
                best_dist = dist
                best_idx = idx

        if best_idx >= 0:
            anchors[best_idx].append(ev)
        else:
            # Drop isolated pure noise; keep substantive lone intent/failure/outcome
            if ev.kind in LOW_SIGNAL_NOISE_KINDS or len((ev.excerpt or "").strip()) < 24:
                continue
            kept_singles.append([ev])

    merged = anchors + kept_singles
    for group in merged:
        group.sort(key=lambda e: (parse_iso_ts(e.occurred_at), e.event_id))
    return merged


def _select_display_project(ep_events: list[TraceEvent]) -> str:
    names: list[str] = []
    for ev in ep_events:
        if (ev.project or "").strip():
            names.append(normalize_project_display(ev.project))
        elif (ev.cwd or "").strip():
            derived = normalize_project_display("", cwd=ev.cwd)
            if derived != "workspace":
                names.append(derived)
    if names:
        return Counter(names).most_common(1)[0][0]
    first = ep_events[0]
    return normalize_project_display(first.project, cwd=first.cwd, source=first.source)


def _extract_anomaly_trigger(ep_events: list[TraceEvent]) -> tuple[str, TraceEvent]:
    for ev in ep_events:
        if ev.kind == "user_intent" and (ev.excerpt or "").strip():
            return compact_text(ev.excerpt, 220), ev
    for ev in ep_events:
        if _is_failure_event(ev):
            return _extract_sharp_error_line(ev, 220), ev
    for ev in ep_events:
        if ev.kind in ("experiment_result", "meeting_decision", "git_commit", "note_modified") and (ev.excerpt or ev.title).strip():
            return compact_text(ev.title or ev.excerpt, 220), ev
    first = ep_events[0]
    return compact_text(first.excerpt or first.title or f"{first.source} {first.kind}", 220), first


def _find_hypothesis_event(ep_events: list[TraceEvent], failure_idx: int) -> TraceEvent | None:
    preferred_order = ("tool_call", "user_intent", "assistant_final", "experiment_result", "note_modified")
    window = ep_events[max(0, failure_idx - 6) : failure_idx]
    if not window:
        return None
    for kind in preferred_order:
        for ev in reversed(window):
            if ev.kind == kind and not _is_failure_event(ev) and (ev.excerpt or ev.title).strip():
                return ev
    for ev in reversed(window):
        if not _is_failure_event(ev):
            return ev
    return None


def _find_recovery_event(ep_events: list[TraceEvent], failure_idx: int) -> TraceEvent | None:
    window = ep_events[failure_idx + 1 : min(len(ep_events), failure_idx + 9)]
    for priority_kinds in (
        ("tool_recovery",),
        ("git_commit",),
        ("experiment_result",),
        ("assistant_final",),
    ):
        for ev in window:
            if ev.kind in priority_kinds and not _is_failure_event(ev) and (ev.excerpt or ev.title).strip():
                return ev
    return None


def _extract_dead_ends(
    ep_events: list[TraceEvent],
    anomaly_text: str,
) -> tuple[list[DeadEndBranch], int, int]:
    """Return (dead_ends, resolved_count, unresolved_count)."""
    raw_branches: list[dict[str, object]] = []
    seen_sig_to_idx: dict[str, int] = {}

    for idx, ev in enumerate(ep_events):
        if not _is_failure_event(ev):
            continue
        failure_sig = _extract_sharp_error_line(ev, 200)
        norm_sig = re.sub(r"\d+", "#", failure_sig.lower())[:90]

        if norm_sig in seen_sig_to_idx:
            entry = raw_branches[seen_sig_to_idx[norm_sig]]
            ids: list[str] = entry["ids"]  # type: ignore[assignment]
            if ev.event_id not in ids and len(ids) < 5:
                ids.append(ev.event_id)
            entry["repeats"] = int(entry["repeats"]) + 1  # type: ignore[arg-type]
            # Upgrade recovery if a later occurrence finally resolved
            if not entry["recovery_ev"]:
                later_rec = _find_recovery_event(ep_events, idx)
                if later_rec is not None:
                    entry["recovery_ev"] = later_rec
                    if later_rec.event_id not in ids and len(ids) < 5:
                        ids.append(later_rec.event_id)
            continue

        hyp_ev = _find_hypothesis_event(ep_events, idx)
        rec_ev = _find_recovery_event(ep_events, idx)
        ids = []
        if hyp_ev is not None:
            ids.append(hyp_ev.event_id)
        if ev.event_id not in ids:
            ids.append(ev.event_id)
        if rec_ev is not None and rec_ev.event_id not in ids and len(ids) < 5:
            ids.append(rec_ev.event_id)

        if hyp_ev is not None:
            hyp_text = compact_text(hyp_ev.title or hyp_ev.excerpt, 160)
            if hyp_ev.kind == "tool_call" and hyp_ev.title and hyp_ev.excerpt and hyp_ev.title != hyp_ev.excerpt:
                hyp_text = compact_text(f"{hyp_ev.title}: {hyp_ev.excerpt}", 160)
        elif (ev.title or "").strip():
            hyp_text = compact_text(ev.title, 140)
        else:
            hyp_text = compact_text(anomaly_text, 140) or "直接执行当前步骤"

        seen_sig_to_idx[norm_sig] = len(raw_branches)
        raw_branches.append(
            {
                "hypothesis": hyp_text,
                "failure_signal": failure_sig,
                "ids": ids,
                "recovery_ev": rec_ev,
                "has_hyp": hyp_ev is not None,
                "repeats": 1,
            }
        )

    # Prioritize branches that have both recovery and hypothesis, or higher retry frequency
    raw_branches.sort(
        key=lambda b: (
            1 if b["recovery_ev"] is not None else 0,
            1 if b["has_hyp"] else 0,
            int(b["repeats"]),  # type: ignore[arg-type]
        ),
        reverse=True,
    )

    # Keep top 8 distinct dead ends for readability and signal density
    selected = raw_branches[:8]
    dead_ends: list[DeadEndBranch] = []
    resolved = 0
    unresolved = 0

    for entry in selected:
        failure_sig = str(entry["failure_signal"])
        rec_ev = entry["recovery_ev"]
        motif_label, _ = _classify_failure(f"{entry['hypothesis']} {failure_sig}")
        repeats = int(entry["repeats"])  # type: ignore[arg-type]
        repeat_note = f"（重复触发 {repeats} 次）" if repeats > 1 else ""

        if isinstance(rec_ev, TraceEvent):
            resolved += 1
            rec_summary = compact_text(rec_ev.title or rec_ev.excerpt, 120)
            why = f"命中{motif_label}{repeat_note}；后续改用 {rec_ev.kind} 收敛：{rec_summary}"
        else:
            unresolved += 1
            why = f"命中{motif_label}{repeat_note}，{UNRESOLVED_MARKER}"

        dead_ends.append(
            DeadEndBranch(
                hypothesis=str(entry["hypothesis"]),
                failure_signal=failure_sig,
                anchor_event_ids=list(entry["ids"]),  # type: ignore[arg-type]
                why_falsified=compact_text(why, 220),
            )
        )

    return dead_ends, resolved, unresolved


def _extract_pivot_signal(ep_events: list[TraceEvent]) -> tuple[str, TraceEvent | None]:
    failure_indices = [i for i, e in enumerate(ep_events) if _is_failure_event(e)]
    if failure_indices:
        first_fail = failure_indices[0]
        # Highest tacit signal: user redirection bridging failure -> success
        success_after = [
            i for i, e in enumerate(ep_events)
            if i > first_fail and not _is_failure_event(e) and e.kind in ("tool_recovery", "git_commit", "experiment_result", "assistant_final")
        ]
        last_success = success_after[-1] if success_after else len(ep_events) - 1
        for i in range(first_fail + 1, last_success + 1):
            ev = ep_events[i]
            if ev.kind == "user_intent" and (ev.excerpt or "").strip():
                return compact_text(f"用户转向：{ev.excerpt}", 220), ev
        for i in range(first_fail + 1, len(ep_events)):
            ev = ep_events[i]
            if ev.kind == "tool_recovery" and (ev.excerpt or ev.title).strip():
                return compact_text(f"故障恢复：{ev.title or ev.excerpt}", 220), ev
        for i in range(first_fail + 1, len(ep_events)):
            ev = ep_events[i]
            if ev.kind in ("git_commit", "experiment_result") and not _is_failure_event(ev):
                return compact_text(f"切换后验证通过：{ev.title or ev.excerpt}", 220), ev
        return "", None

    # No failures: look for explicit decision or mid-session redirection
    for ev in ep_events:
        if ev.kind == "meeting_decision" and (ev.excerpt or ev.title).strip():
            return compact_text(ev.title or ev.excerpt, 220), ev
    if len(ep_events) >= 4:
        intents = [ev for ev in ep_events[1:] if ev.kind == "user_intent" and len((ev.excerpt or "").strip()) >= 16]
        if intents:
            pivot_ev = intents[-1]
            return compact_text(pivot_ev.excerpt, 220), pivot_ev
    return "", None


def _extract_breakthrough_outcome(
    ep_events: list[TraceEvent],
    dead_ends: list[DeadEndBranch],
    unresolved_count: int,
) -> tuple[str, TraceEvent | None]:
    commits = [ev for ev in ep_events if ev.kind == "git_commit"]
    if commits:
        latest = commits[-1]
        base = compact_text(latest.title or latest.excerpt, 180)
        suffix = f"（本段共 {len(commits)} 次提交）" if len(commits) > 1 else ""
        return compact_text(f"{base}{suffix}", 240), latest

    passing_exps = [ev for ev in ep_events if ev.kind == "experiment_result" and not _is_failure_event(ev)]
    if passing_exps:
        latest = passing_exps[-1]
        return compact_text(latest.title or latest.excerpt, 240), latest

    decisions = [ev for ev in ep_events if ev.kind == "meeting_decision"]
    if decisions:
        latest = decisions[-1]
        return compact_text(latest.title or latest.excerpt, 240), latest

    last_fail_idx = max((i for i, e in enumerate(ep_events) if _is_failure_event(e)), default=-1)
    finals = [
        ev for i, ev in enumerate(ep_events)
        if ev.kind == "assistant_final" and not _is_failure_event(ev) and i > last_fail_idx and (ev.excerpt or "").strip()
    ]
    if finals:
        latest = finals[-1]
        return compact_text(latest.excerpt, 240), latest

    recoveries = [
        ev for i, ev in enumerate(ep_events)
        if ev.kind == "tool_recovery" and i > last_fail_idx and (ev.excerpt or ev.title).strip()
    ]
    if recoveries:
        latest = recoveries[-1]
        return compact_text(latest.title or latest.excerpt, 240), latest

    if unresolved_count > 0 and dead_ends:
        latest_fail = next((ev for ev in reversed(ep_events) if _is_failure_event(ev)), ep_events[-1])
        unresolved_de = next(
            (de for de in reversed(dead_ends) if UNRESOLVED_MARKER in (de.why_falsified or "")),
            dead_ends[-1],
        )
        return compact_text(f"当前停留在未解决故障：{unresolved_de.failure_signal}", 240), latest_fail

    for kind in ("note_modified", "memory_summary", "assistant_final"):
        matches = [ev for ev in ep_events if ev.kind == kind and (ev.excerpt or ev.title).strip()]
        if matches:
            latest = matches[-1]
            return compact_text(latest.title or latest.excerpt, 240), latest

    tail = ep_events[-1]
    return compact_text(tail.title or tail.excerpt, 240), tail


def _distill_invariant(
    dead_ends: list[DeadEndBranch],
    pivot_signal: str,
    outcome: str,
    ep_events: list[TraceEvent],
) -> str:
    if dead_ends:
        primary = dead_ends[0]
        motif, rule = _classify_failure(f"{primary.hypothesis} {primary.failure_signal}")
        if UNRESOLVED_MARKER not in primary.why_falsified and pivot_signal:
            return compact_text(f"避坑[{motif}]：{rule} 实证拐点：{pivot_signal}", 220)
        if UNRESOLVED_MARKER not in primary.why_falsified:
            return compact_text(f"避坑[{motif}]：{rule}", 220)
        return compact_text(f"待解[{motif}]：已证伪「{compact_text(primary.hypothesis, 42)}」，{rule}", 220)

    if any(e.kind == "meeting_decision" for e in ep_events):
        return compact_text(f"决策约束：{outcome}", 200)
    if any(e.kind == "experiment_result" and not _is_failure_event(e) for e in ep_events):
        return compact_text(f"已验证基线：{outcome}", 200)
    if any(e.kind == "git_commit" for e in ep_events):
        return compact_text(f"交付沉淀：{outcome}", 200)
    return ""


def _estimate_counterfactual_cost(
    duration_minutes: int,
    failure_count: int,
    dead_ends: list[DeadEndBranch],
    resolved_count: int,
    unresolved_count: int,
) -> int:
    if not dead_ends and failure_count == 0:
        return 0
    raw = resolved_count * 18 + unresolved_count * 8
    extra_retries = max(0, failure_count - len(dead_ends))
    raw += min(25, extra_retries * 4)
    if raw == 0 and failure_count > 0:
        raw = min(30, 8 + failure_count * 4)
    cap = max(45, min(240, duration_minutes + 60))
    return int(max(10, min(cap, raw)))


def _select_anchor_event_ids(
    ep_events: list[TraceEvent],
    dead_ends: list[DeadEndBranch],
    key_events: Iterable[TraceEvent | None],
    limit: int = 16,
) -> list[str]:
    valid_ids = {ev.event_id for ev in ep_events}
    selected: list[str] = []

    def _add(eid: str) -> None:
        if eid and eid in valid_ids and eid not in selected and len(selected) < limit:
            selected.append(eid)

    for de in dead_ends:
        for eid in de.anchor_event_ids:
            _add(eid)
    for kev in key_events:
        if kev is not None:
            _add(kev.event_id)
    for ev in ep_events:
        if ev.kind in ("git_commit", "experiment_result", "meeting_decision"):
            _add(ev.event_id)
    for ev in ep_events:
        if ev.kind == "tool_recovery" or _is_failure_event(ev):
            _add(ev.event_id)
    for ev in ep_events:
        if ev.kind in ("user_intent", "assistant_final", "memory_summary", "note_modified"):
            _add(ev.event_id)
    for ev in ep_events:
        _add(ev.event_id)

    selected_set = set(selected)
    return [ev.event_id for ev in ep_events if ev.event_id in selected_set][:limit]


def _build_episode_title(
    project: str,
    ep_events: list[TraceEvent],
    anomaly: str,
    outcome: str,
) -> str:
    for ev in ep_events:
        t = (ev.title or "").strip()
        if t and len(t) >= 6 and ev.kind in ("git_commit", "meeting_decision", "experiment_result", "user_intent"):
            return compact_text(f"{project} · {t}", 56)
    seed = anomaly or outcome or f"{ep_events[0].source} 工作段"
    return compact_text(f"{project} · {seed}", 56)


def _build_context_restore_prompt(
    project: str,
    day: str,
    started_at: str,
    ended_at: str,
    anomaly_trigger: str,
    dead_ends: list[DeadEndBranch],
    pivot_signal: str,
    breakthrough_outcome: str,
    invariant_learned: str,
    anchor_ids: list[str],
    ep_events: list[TraceEvent],
    unresolved_count: int,
) -> str:
    refs: list[str] = []
    for ev in ep_events:
        ref = (ev.source_ref or "").strip()
        if ref and ref not in refs:
            refs.append(ref)
        if len(refs) >= 6:
            break

    lines = [
        f"请继续推进项目 `{project}`（参考时段：{day}，{started_at[:16]} → {ended_at[:16]} UTC）。",
        "",
        f"## 当前目标 / 触发问题\n{anomaly_trigger or '延续最近一次工程会话'}",
    ]
    if breakthrough_outcome:
        lines.append(f"\n## 最新状态 / 突破口\n{breakthrough_outcome}")
    if pivot_signal:
        lines.append(f"\n## 关键转向\n{pivot_signal}")
    if dead_ends:
        lines.append("\n## 已证伪死胡同（切勿重复尝试）")
        for de in dead_ends[:4]:
            lines.append(f"- 尝试：{de.hypothesis} -> 失败：{de.failure_signal}（{de.why_falsified}）")
    if invariant_learned:
        lines.append(f"\n## 必须遵守的不变量\n{invariant_learned}")
    if anchor_ids or refs:
        lines.append("\n## 关键证据锚点")
        if anchor_ids:
            lines.append(f"- Event IDs: {', '.join(anchor_ids[:8])}")
        if refs:
            lines.append(f"- Source Refs: {', '.join(refs[:6])}")

    if unresolved_count > 0:
        next_step = "优先定位并消除上述未解决故障，先运行最小复现验证替代方案，不要重复失败路径。"
    elif any(e.kind == "git_commit" for e in ep_events):
        next_step = "基于最新提交执行端到端回归验证，并检查是否还存在未覆盖的边界条件。"
    else:
        next_step = "在当前进展基础上收口最小可验证交付（测试通过或 git commit）。"
    lines.append(f"\n## 下一步动作\n{next_step}")
    return "\n".join(lines)


def _make_episode_id(day: str, bucket_key: str, ep_events: list[TraceEvent]) -> str:
    payload = f"{day}|{bucket_key}|{'|'.join(ev.event_id for ev in ep_events)}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    return f"ep-{digest}"


def build_episodes_from_events(
    events: list[TraceEvent],
    gap_minutes: int = 90,
) -> list[IntentEpisode]:
    """Group raw TraceEvents into counterfactual IntentEpisodes."""
    if not events:
        return []

    deduped = _dedupe_events(events)
    if not deduped:
        return []

    buckets: dict[tuple[str, str], list[TraceEvent]] = defaultdict(list)
    for ev in deduped:
        buckets[(_event_day(ev), _bucket_key_for_event(ev))].append(ev)

    effective_gap = max(1, int(gap_minutes))
    merge_window = max(effective_gap * 2, 180)
    episodes: list[IntentEpisode] = []

    for (day, bucket_key), bucket_events in sorted(buckets.items()):
        chunks = _split_bucket_into_chunks(bucket_events, gap_minutes=effective_gap)
        chunks = _merge_single_event_noise(chunks, merge_window_minutes=merge_window)

        for ep_events in chunks:
            if not ep_events:
                continue
            start_dt = parse_iso_ts(ep_events[0].occurred_at)
            end_dt = parse_iso_ts(ep_events[-1].occurred_at)
            duration_min = max(0, int(round((end_dt - start_dt).total_seconds() / 60.0)))

            project = _select_display_project(ep_events)
            sources = sorted({ev.source for ev in ep_events if ev.source})
            failure_count = sum(1 for ev in ep_events if _is_failure_event(ev))
            commit_count = sum(1 for ev in ep_events if ev.kind == "git_commit")

            anomaly_text, anomaly_ev = _extract_anomaly_trigger(ep_events)
            dead_ends, resolved_count, unresolved_count = _extract_dead_ends(ep_events, anomaly_text)
            pivot_signal, pivot_ev = _extract_pivot_signal(ep_events)
            breakthrough_outcome, outcome_ev = _extract_breakthrough_outcome(
                ep_events, dead_ends, unresolved_count
            )
            invariant_learned = _distill_invariant(dead_ends, pivot_signal, breakthrough_outcome, ep_events)
            cf_cost = _estimate_counterfactual_cost(
                duration_minutes=duration_min,
                failure_count=failure_count,
                dead_ends=dead_ends,
                resolved_count=resolved_count,
                unresolved_count=unresolved_count,
            )
            anchor_ids = _select_anchor_event_ids(
                ep_events=ep_events,
                dead_ends=dead_ends,
                key_events=(anomaly_ev, pivot_ev, outcome_ev),
                limit=16,
            )
            title = _build_episode_title(project, ep_events, anomaly_text, breakthrough_outcome)
            context_restore_prompt = _build_context_restore_prompt(
                project=project,
                day=day,
                started_at=ep_events[0].occurred_at,
                ended_at=ep_events[-1].occurred_at,
                anomaly_trigger=anomaly_text,
                dead_ends=dead_ends,
                pivot_signal=pivot_signal,
                breakthrough_outcome=breakthrough_outcome,
                invariant_learned=invariant_learned,
                anchor_ids=anchor_ids,
                ep_events=ep_events,
                unresolved_count=unresolved_count,
            )

            thread_ids = sorted({ev.thread_id for ev in ep_events if (ev.thread_id or "").strip()})
            has_passing_exp = any(
                ev.kind == "experiment_result" and not _is_failure_event(ev) for ev in ep_events
            )
            has_recovery = any(ev.kind == "tool_recovery" for ev in ep_events)

            episodes.append(
                IntentEpisode(
                    episode_id=_make_episode_id(day, bucket_key, ep_events),
                    day=day,
                    project=project,
                    title=title,
                    started_at=ep_events[0].occurred_at,
                    ended_at=ep_events[-1].occurred_at,
                    duration_minutes=duration_min,
                    sources=sources,
                    anomaly_trigger=anomaly_text,
                    dead_ends=dead_ends,
                    pivot_signal=pivot_signal,
                    breakthrough_outcome=breakthrough_outcome,
                    invariant_learned=invariant_learned,
                    counterfactual_cost_minutes=cf_cost,
                    context_restore_prompt=context_restore_prompt,
                    anchor_event_ids=anchor_ids,
                    event_count=len(ep_events),
                    failure_count=failure_count,
                    commit_count=commit_count,
                    metadata={
                        "bucket_key": bucket_key,
                        "thread_ids": thread_ids,
                        "resolved_dead_end_count": resolved_count,
                        "unresolved_dead_end_count": unresolved_count,
                        "has_passing_experiment": has_passing_exp,
                        "has_recovery": has_recovery,
                        "last_event_kind": ep_events[-1].kind,
                        "last_event_is_error": _is_failure_event(ep_events[-1]),
                        "cost_basis": "heuristic_estimate",
                        "cost_note": "基于失败密度、死胡同数量与会话时长计算的启发式节省估算。",
                    },
                )
            )

    episodes.sort(key=lambda ep: (parse_iso_ts(ep.started_at), ep.episode_id), reverse=True)
    return episodes
