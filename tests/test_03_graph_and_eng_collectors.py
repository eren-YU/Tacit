"""Tests for engineering/knowledge collectors and cognitive graph builders."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tacit.collectors.base import CollectorContext
from tacit.collectors.focus_probe import FocusProbeCollector, capture_single_focus_snapshot
from tacit.collectors.git_harbor import GitCollector, HarborCollector
from tacit.collectors.obsidian_feishu import FeishuCollector, ObsidianCollector
from tacit.collectors.orchestrator import CollectorOrchestrator
from tacit.core.config import TacitConfig
from tacit.core.db import TacitDB
from tacit.core.schemas import (
    CouncilRunSummary,
    DeadEndBranch,
    IntentEpisode,
    ProposalCard,
    TraceEvent,
)
from tacit.graph.causal_atlas import build_project_threads
from tacit.graph.context_restore import build_morning_capsule
from tacit.graph.episodes import UNRESOLVED_MARKER, build_episodes_from_events
from tacit.graph.wrapped import build_wrapped_report

TZ = ZoneInfo("Asia/Shanghai")


def _make_ctx(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    start: datetime,
    until: datetime,
    **config_overrides: object,
) -> CollectorContext:
    tacit_home = tmp_path / "tacit_home"
    tacit_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TACIT_HOME", str(tacit_home))
    cfg = TacitConfig(
        project_roots=config_overrides.pop("project_roots", []),  # type: ignore[arg-type]
        obsidian_vaults=config_overrides.pop("obsidian_vaults", []),  # type: ignore[arg-type]
        export_dir=str(tacit_home / "exports"),
        **config_overrides,
    )
    return CollectorContext(
        start=start,
        until=until,
        home=tmp_path / "home",
        config=cfg,
    )


def _git_run(repo: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=merged_env,
        capture_output=True,
        text=True,
        check=True,
    )


def _make_event(
    event_id: str,
    *,
    occurred_at: str,
    kind: str,
    excerpt: str,
    source: str = "codex",
    project: str = "Tacit",
    thread_id: str = "thread-1",
    title: str = "",
    is_error: bool = False,
    cwd: str = "/tmp/projects/Tacit",
    source_ref: str | None = None,
) -> TraceEvent:
    day = occurred_at[:10]
    return TraceEvent(
        event_id=event_id,
        source=source,
        kind=kind,
        occurred_at=occurred_at,
        day=day,
        thread_id=thread_id,
        project=project,
        cwd=cwd,
        title=title or f"{kind} {event_id}",
        role="user" if kind == "user_intent" else "observation",
        excerpt=excerpt,
        source_ref=source_ref or f"trace://{source}/{event_id}",
        is_error=is_error,
    )


def _make_proposal(
    proposal_id: str,
    *,
    project: str = "Tacit",
    episode_ids: list[str] | None = None,
    status: str = "inbox",
    proposal_type: str = "skill",
    score: float = 9.1,
    title: str = "Schema validation guard",
) -> ProposalCard:
    return ProposalCard(
        proposal_id=proposal_id,
        run_id="run-1",
        pack_id="ai-native-builder",
        proposal_type=proposal_type,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        title=title,
        sharp_claim="Validate external JSON strictly before persistence.",
        why_survived="Grounded in verified recovery commit.",
        artifact_name=f"{proposal_id}.md",
        artifact_markdown="# Artifact\nContent",
        red_team_score=score,
        anchor_event_ids=["ev-1"],
        episode_ids=episode_ids or [],
        project=project,
        created_at="2026-12-27T12:00:00+08:00",
        updated_at="2026-12-27T12:00:00+08:00",
    )


def _make_run(
    run_id: str = "run-1",
    *,
    window_start: str = "2026-12-26T00:00:00+08:00",
    window_end: str = "2026-12-27T23:59:59+08:00",
    total_tokens: int = 12000,
    proposals_intercepted: int = 3,
) -> CouncilRunSummary:
    return CouncilRunSummary(
        run_id=run_id,
        pack_id="ai-native-builder",
        mode="offline",
        window_start=window_start,
        window_end=window_end,
        started_at=window_start,
        finished_at=window_end,
        status="completed",
        total_tokens=total_tokens,
        proposals_intercepted=proposals_intercepted,
    )


def _create_temp_repo_with_two_commits(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "projects" / "demo-repo"
    repo.mkdir(parents=True)
    _git_run(repo, "init")
    _git_run(repo, "config", "user.name", "Tacit Tester")
    _git_run(repo, "config", "user.email", "tester@example.com")

    old_ts = "2026-12-01T10:00:00+08:00"
    (repo / "old.txt").write_text("legacy line\n", encoding="utf-8")
    _git_run(repo, "add", "old.txt")
    _git_run(
        repo,
        "commit",
        "-m",
        "Legacy commit outside window",
        env={"GIT_AUTHOR_DATE": old_ts, "GIT_COMMITTER_DATE": old_ts},
    )

    in_ts = "2026-12-27T11:30:00+08:00"
    (repo / "app.py").write_text("def greet():\n    return 'hello tacit'\n", encoding="utf-8")
    _git_run(repo, "add", "app.py")
    _git_run(
        repo,
        "commit",
        "-m",
        "Add greeting handler",
        env={"GIT_AUTHOR_DATE": in_ts, "GIT_COMMITTER_DATE": in_ts},
    )
    return repo, old_ts, in_ts


# ---------------------------------------------------------------------------
# 1. GitCollector
# ---------------------------------------------------------------------------


def test_git_collector_captures_commit_and_stat_inside_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _old_ts, _in_ts = _create_temp_repo_with_two_commits(tmp_path)
    start = datetime(2026, 12, 26, 0, 0, tzinfo=TZ)
    until = datetime(2026, 12, 28, 0, 0, tzinfo=TZ)
    ctx = _make_ctx(tmp_path, monkeypatch, start, until, project_roots=[str(repo.parent)])

    result = GitCollector().collect(ctx)

    assert result.status.state == "ok"
    assert len(result.events) == 1
    ev = result.events[0]
    assert ev.source == "git"
    assert ev.kind == "git_commit"
    assert "Add greeting handler" in ev.title
    assert "app.py" in ev.excerpt
    assert "1 file changed" in ev.excerpt
    assert ev.metadata["files_changed"] == 1
    assert ev.metadata["insertions"] == 2
    assert ev.metadata["repo_name"] == "demo-repo"
    assert ev.metadata["author"] == "Tacit Tester"
    assert ev.day == "2026-12-27"


def test_git_collector_zero_commits_outside_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _old_ts, _in_ts = _create_temp_repo_with_two_commits(tmp_path)
    start = datetime(2026, 12, 10, 0, 0, tzinfo=TZ)
    until = datetime(2026, 12, 15, 0, 0, tzinfo=TZ)
    ctx = _make_ctx(tmp_path, monkeypatch, start, until, project_roots=[str(repo.parent)])

    result = GitCollector().collect(ctx)

    assert result.events == []
    assert result.status.events_found == 0
    assert result.status.state == "empty"


# ---------------------------------------------------------------------------
# 2. HarborCollector
# ---------------------------------------------------------------------------


def test_harbor_collector_extracts_experiment_result_and_filters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "workspace"
    valid_path = root / "harbor-jobs" / "job1" / "result.json"
    valid_path.parent.mkdir(parents=True)
    valid_path.write_text(
        json.dumps(
            {
                "job_name": "job1",
                "finished_at": "2026-12-27T14:00:00+08:00",
                "n_trials": 4,
                "n_errors": 0,
                "stats": {
                    "evals": {
                        "bench-eval": {
                            "n_trials": 4,
                            "passed": 3,
                            "failed": 1,
                            "reward_stats": {
                                "reward": {
                                    "mean": 0.75,
                                    "min": 0.0,
                                    "max": 1.0,
                                    "count": 4,
                                }
                            },
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    old_path = root / "harbor-jobs" / "job-old" / "result.json"
    old_path.parent.mkdir(parents=True)
    old_path.write_text(
        json.dumps(
            {
                "job_name": "job-old",
                "finished_at": "2026-11-01T10:00:00+08:00",
                "stats": {"evals": {"bench-eval": {"n_trials": 2}}},
            }
        ),
        encoding="utf-8",
    )

    skipped_path = root / "node_modules" / "pkg" / "result.json"
    skipped_path.parent.mkdir(parents=True)
    skipped_path.write_text(
        json.dumps(
            {
                "job_name": "should-skip",
                "finished_at": "2026-12-27T14:00:00+08:00",
                "stats": {"evals": {"bench-eval": {"n_trials": 1}}},
            }
        ),
        encoding="utf-8",
    )

    non_harbor = root / "misc" / "result.json"
    non_harbor.parent.mkdir(parents=True)
    non_harbor.write_text(json.dumps({"hello": "world"}), encoding="utf-8")

    start = datetime(2026, 12, 26, 0, 0, tzinfo=TZ)
    until = datetime(2026, 12, 28, 0, 0, tzinfo=TZ)
    ctx = _make_ctx(tmp_path, monkeypatch, start, until, project_roots=[str(root)])

    result = HarborCollector().collect(ctx)

    assert result.status.state == "ok"
    assert len(result.events) == 1
    ev = result.events[0]
    assert ev.source == "harbor"
    assert ev.kind == "experiment_result"
    assert ev.is_error is False
    assert ev.metadata["job_name"] == "job1"
    assert ev.metadata["evals"]["bench-eval"]["reward_stats"]["reward"]["mean"] == 0.75
    assert ev.day == "2026-12-27"


def test_harbor_collector_flags_error_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "workspace"
    err_path = root / "harbor-jobs" / "job-err" / "result.json"
    err_path.parent.mkdir(parents=True)
    err_path.write_text(
        json.dumps(
            {
                "finished_at": "2026-12-27T15:00:00+08:00",
                "stats": {
                    "evals": {
                        "broken-suite": {
                            "n_trials": 2,
                            "n_errors": 2,
                            "reward_stats": {"reward": {"mean": 0.0}},
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    start = datetime(2026, 12, 26, 0, 0, tzinfo=TZ)
    until = datetime(2026, 12, 28, 0, 0, tzinfo=TZ)
    ctx = _make_ctx(tmp_path, monkeypatch, start, until, project_roots=[str(root)])

    result = HarborCollector().collect(ctx)

    assert len(result.events) == 1
    assert result.events[0].is_error is True
    assert result.events[0].metadata["job_name"] == "job-err"


# ---------------------------------------------------------------------------
# 3. ObsidianCollector
# ---------------------------------------------------------------------------


def test_obsidian_collector_daily_and_regular_notes_skip_excluded_dirs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = tmp_path / "vault"
    in_window_epoch = datetime(2026, 12, 27, 15, 0, tzinfo=TZ).timestamp()

    daily = vault / "工作记录" / "每日记录" / "202612" / "2026-12-27.md"
    daily.parent.mkdir(parents=True)
    daily.write_text(
        "\n".join(
            [
                "# 2026-12-27 工作记录",
                "",
                "## 今日概览",
                "完成了本地认知图谱与工程收集器的端到端联调并验证了窗口过滤。",
                "",
                "## 关键决策",
                "决定统一使用严格只读模式采集本地记录，禁止写入外部用户目录。",
                "",
                "## 原始证据",
                "这段原始证据附录内容应该被 ObsidianCollector 自动跳过。",
            ]
        ),
        encoding="utf-8",
    )
    os.utime(daily, (in_window_epoch, in_window_epoch))

    regular = vault / "notes" / "architecture.md"
    regular.parent.mkdir(parents=True)
    regular.write_text(
        "# 架构笔记\n\n## 数据流\n采集器输出统一 TraceEvent 后进入意图战役折叠。\n",
        encoding="utf-8",
    )
    os.utime(regular, (in_window_epoch, in_window_epoch))

    hidden_obsidian = vault / ".obsidian" / "workspace-note.md"
    hidden_obsidian.parent.mkdir(parents=True)
    hidden_obsidian.write_text("should never be collected from .obsidian dir\n", encoding="utf-8")
    os.utime(hidden_obsidian, (in_window_epoch, in_window_epoch))

    archived = vault / "归档" / "old-summary.md"
    archived.parent.mkdir(parents=True)
    archived.write_text("should never be collected from archived dir\n", encoding="utf-8")
    os.utime(archived, (in_window_epoch, in_window_epoch))

    evidence = vault / "工作记录" / "每日记录" / "202612" / "运行记录" / "证据" / "raw.md"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("should never be collected from evidence dir\n", encoding="utf-8")
    os.utime(evidence, (in_window_epoch, in_window_epoch))

    start = datetime(2026, 12, 26, 0, 0, tzinfo=TZ)
    until = datetime(2026, 12, 28, 0, 0, tzinfo=TZ)
    ctx = _make_ctx(tmp_path, monkeypatch, start, until, obsidian_vaults=[str(vault)])

    result = ObsidianCollector().collect(ctx)

    assert result.status.state == "ok"
    assert len(result.events) == 3

    refs = " ".join(ev.source_ref for ev in result.events)
    assert ".obsidian" not in refs
    assert "归档" not in refs
    assert "运行记录/证据" not in refs
    assert "原始证据" not in refs

    by_title = {ev.title: ev for ev in result.events}
    assert any("今日概览" in t and ev.kind == "note_modified" for t, ev in by_title.items())
    assert any("关键决策" in t and ev.kind == "meeting_decision" for t, ev in by_title.items())
    assert any(t == "architecture" and ev.kind == "note_modified" for t, ev in by_title.items())


# ---------------------------------------------------------------------------
# 4. FeishuCollector
# ---------------------------------------------------------------------------


def test_feishu_collector_imports_jsonl_and_skips_subprocess_when_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = tmp_path / "vault"
    import_dir = vault / "导入来源" / "feishu"
    import_dir.mkdir(parents=True)
    jsonl_file = import_dir / "sync.jsonl"
    lines = [
        json.dumps(
            {
                "id": "msg-1",
                "type": "meeting",
                "title": "评审关键决策纪要",
                "content": "确认本周优先修复图谱与采集器接口契约。",
                "occurred_at": "2026-12-27T10:30:00+08:00",
                "project": "Tacit",
            }
        ),
        json.dumps(
            {
                "id": "msg-2",
                "type": "chat",
                "title": "日常进展同步",
                "text": "本地测试已准备完成。",
                "occurred_at": "2026-12-27T11:00:00+08:00",
            }
        ),
        json.dumps(
            {
                "id": "msg-old",
                "type": "chat",
                "title": "过期消息",
                "text": "超出时间窗口。",
                "occurred_at": "2026-12-01T09:00:00+08:00",
            }
        ),
        "{not-valid-json",
    ]
    jsonl_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    called = False

    def _forbid_subprocess(*args: object, **kwargs: object) -> None:
        nonlocal called
        called = True
        raise AssertionError("subprocess.run must not be called when enable_lark_cli is False")

    monkeypatch.setattr(subprocess, "run", _forbid_subprocess)

    start = datetime(2026, 12, 26, 0, 0, tzinfo=TZ)
    until = datetime(2026, 12, 28, 0, 0, tzinfo=TZ)
    ctx = _make_ctx(
        tmp_path,
        monkeypatch,
        start,
        until,
        obsidian_vaults=[str(vault)],
        enable_lark_cli=False,
    )

    result = FeishuCollector().collect(ctx)

    assert called is False
    assert result.status.state == "ok"
    assert "lark-cli=disabled" in result.status.limits
    assert len(result.events) == 2
    kinds = {ev.kind for ev in result.events}
    assert kinds == {"meeting_decision", "note_modified"}
    assert all(ev.source == "feishu" for ev in result.events)


def test_feishu_collector_disabled_state_without_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbid_subprocess(*args: object, **kwargs: object) -> None:
        raise AssertionError("subprocess.run must not be called when enable_lark_cli is False")

    monkeypatch.setattr(subprocess, "run", _forbid_subprocess)

    start = datetime(2026, 12, 26, 0, 0, tzinfo=TZ)
    until = datetime(2026, 12, 28, 0, 0, tzinfo=TZ)
    ctx = _make_ctx(tmp_path, monkeypatch, start, until, enable_lark_cli=False)

    result = FeishuCollector().collect(ctx)

    assert result.events == []
    assert result.status.state == "disabled"
    assert "lark-cli=disabled" in result.status.limits


# ---------------------------------------------------------------------------
# 5. FocusProbeCollector
# ---------------------------------------------------------------------------


def test_focus_probe_disabled_by_default_without_osascript(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbid_osascript(*args: object, **kwargs: object) -> None:
        raise AssertionError("osascript / subprocess.run must not be called when focus probe is disabled")

    monkeypatch.setattr(subprocess, "run", _forbid_osascript)

    now = datetime.now(TZ)
    ctx = _make_ctx(tmp_path, monkeypatch, now - timedelta(minutes=5), now)
    assert ctx.config.focus_probe.enabled is False

    result = FocusProbeCollector().collect(ctx)

    assert result.events == []
    assert result.status.events_found == 0
    assert result.status.state == "disabled"
    assert capture_single_focus_snapshot(ctx.config) is None


# ---------------------------------------------------------------------------
# CollectorOrchestrator (isolated paused scan)
# ---------------------------------------------------------------------------


def test_orchestrator_paused_scan_stays_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tacit_home = tmp_path / "tacit_home"
    monkeypatch.setenv("TACIT_HOME", str(tacit_home))
    db = TacitDB(tacit_home / "tacit.db")
    cfg = TacitConfig(
        collection_paused=True,
        project_roots=[],
        obsidian_vaults=[],
        export_dir=str(tacit_home / "exports"),
    )
    orch = CollectorOrchestrator(config=cfg, db=db)
    scan = orch.run_scan(days=7, rebuild_graph=False, now=datetime(2026, 12, 27, 18, 0, tzinfo=TZ))

    assert scan.total_events_ingested == 0
    assert scan.new_events == 0
    assert scan.collectors
    assert all(st.state == "paused" for st in scan.collectors)


# ---------------------------------------------------------------------------
# 6. build_episodes_from_events
# ---------------------------------------------------------------------------


def test_build_episodes_failure_pivot_recovery_commit_and_anchor_subset() -> None:
    events = [
        _make_event(
            "ev-1",
            occurred_at="2026-12-27T10:00:00+08:00",
            kind="user_intent",
            excerpt="Fix failing schema validation in collector pipeline",
            title="Start schema fix",
        ),
        _make_event(
            "ev-2",
            occurred_at="2026-12-27T10:04:00+08:00",
            kind="tool_call",
            excerpt="Run pytest tests/test_schema.py",
            title="Run schema tests",
        ),
        _make_event(
            "ev-3",
            occurred_at="2026-12-27T10:06:00+08:00",
            kind="tool_failure",
            excerpt="Traceback...\nValidationError: missing required field 'home'",
            title="pytest failed with ValidationError",
            is_error=True,
        ),
        _make_event(
            "ev-4",
            occurred_at="2026-12-27T10:12:00+08:00",
            kind="user_intent",
            excerpt="Stop patching the parser; validate against Pydantic model directly",
            title="User pivot",
        ),
        _make_event(
            "ev-5",
            occurred_at="2026-12-27T10:20:00+08:00",
            kind="tool_recovery",
            excerpt="Switched to strict Pydantic validation and all schema tests passed",
            title="Recovered via Pydantic validation",
        ),
        _make_event(
            "ev-6",
            occurred_at="2026-12-27T10:28:00+08:00",
            kind="git_commit",
            source="git",
            excerpt="commit abcdef123456\nsubject: Enforce Pydantic schema contract",
            title="abcdef12 Enforce Pydantic schema contract",
        ),
        # Far-removed isolated low-signal noise event; dropped from episodes so anchor_event_ids is a strict subset.
        _make_event(
            "ev-noise",
            occurred_at="2026-12-27T20:00:00+08:00",
            kind="focus_snapshot",
            source="focus",
            excerpt="Terminal",
            title="Terminal",
            thread_id="focus:terminal",
        ),
    ]
    input_ids = {ev.event_id for ev in events}

    episodes = build_episodes_from_events(events)

    assert len(episodes) == 1
    ep = episodes[0]
    assert ep.project == "Tacit"
    assert ep.failure_count == 1
    assert ep.commit_count == 1
    assert ep.counterfactual_cost_minutes > 0

    assert len(ep.dead_ends) == 1
    de = ep.dead_ends[0]
    assert "ValidationError" in de.failure_signal
    assert UNRESOLVED_MARKER not in de.why_falsified
    assert de.anchor_event_ids
    assert set(de.anchor_event_ids).issubset(input_ids)

    assert "用户转向" in ep.pivot_signal
    assert "Pydantic" in ep.pivot_signal
    assert "Enforce Pydantic schema contract" in ep.breakthrough_outcome
    assert ep.invariant_learned.startswith("避坑[")
    assert "Tacit" in ep.context_restore_prompt
    assert "已证伪死胡同" in ep.context_restore_prompt
    assert "关键转向" in ep.context_restore_prompt
    assert "必须遵守的不变量" in ep.context_restore_prompt

    assert ep.anchor_event_ids
    assert set(ep.anchor_event_ids) < input_ids
    assert "ev-noise" not in ep.anchor_event_ids


def test_build_episodes_empty_unresolved_and_anchor_limit() -> None:
    assert build_episodes_from_events([]) == []

    unresolved_events = [
        _make_event(
            "u-1",
            occurred_at="2026-12-27T09:00:00+08:00",
            kind="user_intent",
            excerpt="Try opening legacy endpoint",
        ),
        _make_event(
            "u-2",
            occurred_at="2026-12-27T09:05:00+08:00",
            kind="tool_failure",
            excerpt="TimeoutError: request timed out after 10s",
            is_error=True,
        ),
    ]
    unresolved_eps = build_episodes_from_events(unresolved_events)
    assert len(unresolved_eps) == 1
    assert unresolved_eps[0].metadata["unresolved_dead_end_count"] == 1
    assert UNRESOLVED_MARKER in unresolved_eps[0].dead_ends[0].why_falsified

    many_events = [
        _make_event(
            f"m-{i:02d}",
            occurred_at=f"2026-12-27T10:{i:02d}:00+08:00",
            kind="assistant_final",
            excerpt=f"Detailed progress note number {i} for Tacit pipeline.",
        )
        for i in range(20)
    ]
    many_ids = {ev.event_id for ev in many_events}
    many_eps = build_episodes_from_events(many_events)
    assert len(many_eps) == 1
    assert len(many_eps[0].anchor_event_ids) == 16
    assert set(many_eps[0].anchor_event_ids) < many_ids


# ---------------------------------------------------------------------------
# 7. build_project_threads
# ---------------------------------------------------------------------------


def test_build_project_threads_multiday_dag_and_proposal_linking() -> None:
    ep_day1 = IntentEpisode(
        episode_id="ep-d1",
        day="2026-12-26",
        project="/tmp/projects/Tacit",
        title="Tacit · Fix collector contract",
        started_at="2026-12-26T10:00:00+08:00",
        ended_at="2026-12-26T11:00:00+08:00",
        duration_minutes=60,
        sources=["codex", "git"],
        anomaly_trigger="CollectorResult signature mismatch",
        dead_ends=[
            DeadEndBranch(
                hypothesis="Pass source kwarg to CollectorResult",
                failure_signal="TypeError: unexpected keyword argument 'source'",
                anchor_event_ids=["ev-1", "ev-2"],
                why_falsified="命中数据结构/契约不匹配；后续改用 tool_recovery 收敛",
            )
        ],
        pivot_signal="用户转向：Remove source kwarg and align with base.py",
        breakthrough_outcome="abc12345 Align collector signatures",
        invariant_learned="避坑[数据结构/契约不匹配]：修改调用前先核对基类签名。",
        counterfactual_cost_minutes=18,
        anchor_event_ids=["ev-1", "ev-2", "ev-3"],
        event_count=6,
        failure_count=1,
        commit_count=1,
        metadata={"resolved_dead_end_count": 1, "unresolved_dead_end_count": 0},
    )
    ep_day2 = IntentEpisode(
        episode_id="ep-d2",
        day="2026-12-27",
        project="tacit",
        title="Tacit · Ship graph verification tests",
        started_at="2026-12-27T09:00:00+08:00",
        ended_at="2026-12-27T10:00:00+08:00",
        duration_minutes=60,
        sources=["git"],
        anomaly_trigger="Verify DAG construction",
        dead_ends=[],
        pivot_signal="",
        breakthrough_outcome="def67890 Add DAG regression suite",
        invariant_learned="交付沉淀：DAG 回归测试通过。",
        anchor_event_ids=["ev-4"],
        event_count=4,
        failure_count=0,
        commit_count=1,
        metadata={"resolved_dead_end_count": 0, "unresolved_dead_end_count": 0},
    )

    prop_by_proj = _make_proposal("prop-by-proj", project="Tacit", status="accepted", score=9.4)
    prop_by_ep = _make_proposal("prop-by-ep", project="OtherLabel", episode_ids=["ep-d1"], status="inbox", score=9.0)
    prop_unrelated = _make_proposal("prop-other", project="Unrelated", episode_ids=["ep-999"], status="inbox", score=9.5)

    threads = build_project_threads([ep_day2, ep_day1], proposals=[prop_by_proj, prop_by_ep, prop_unrelated])

    assert len(threads) == 1
    th = threads[0]
    assert th.active_days == 2
    assert th.dead_ends_resolved == 1
    assert th.event_count == 10
    assert th.status == "shipping"
    assert set(th.proposal_ids) == {"prop-by-proj", "prop-by-ep"}

    node_ids = {n.node_id for n in th.nodes}
    node_types = {n.node_type for n in th.nodes}
    assert {"origin", "dead_end", "pivot", "milestone", "shipped"}.issubset(node_types)
    assert th.edges
    relations = {e.relation for e in th.edges}
    assert {"falsified_by", "pivoted_to", "unblocks", "ships"}.issubset(relations)
    for edge in th.edges:
        assert edge.source_id in node_ids
        assert edge.target_id in node_ids
        assert edge.source_id != edge.target_id


def test_build_project_threads_empty_and_blocked() -> None:
    assert build_project_threads([]) == []

    blocked_ep = IntentEpisode(
        episode_id="ep-blk",
        day="2026-12-27",
        project="Harbor",
        title="Harbor · Container failure",
        started_at="2026-12-27T11:00:00+08:00",
        ended_at="2026-12-27T11:30:00+08:00",
        dead_ends=[
            DeadEndBranch(
                hypothesis="Run verifier without network",
                failure_signal="ConnectionRefusedError: port 8080",
                anchor_event_ids=["h-1"],
                why_falsified=f"命中环境/网络依赖故障，{UNRESOLVED_MARKER}",
            )
        ],
        breakthrough_outcome="当前停留在未解决故障：ConnectionRefusedError: port 8080",
        anchor_event_ids=["h-1"],
        event_count=2,
        failure_count=1,
        commit_count=0,
        metadata={"resolved_dead_end_count": 0, "unresolved_dead_end_count": 1},
    )
    threads = build_project_threads([blocked_ep])
    assert len(threads) == 1
    assert threads[0].status == "blocked"
    assert "ConnectionRefusedError" in threads[0].current_blocker
    assert any(n.node_type == "blocker" for n in threads[0].nodes)


# ---------------------------------------------------------------------------
# 8. build_morning_capsule & build_wrapped_report
# ---------------------------------------------------------------------------


def test_build_morning_capsule_empty_and_populated() -> None:
    empty = build_morning_capsule([], [], [])
    assert empty.headline
    assert empty.focus_project == ""
    assert empty.unfinished_threads == []
    assert empty.active_blockers == []
    assert empty.source_episode_ids == []
    assert empty.recommended_first_move

    ep = IntentEpisode(
        episode_id="ep-focus",
        day="2026-12-27",
        project="Tacit",
        title="Tacit · Resolve blocker",
        started_at="2026-12-27T10:00:00+08:00",
        ended_at="2026-12-27T11:00:00+08:00",
        dead_ends=[
            DeadEndBranch(
                hypothesis="Call make_event_id with 3 args",
                failure_signal="TypeError: missing text argument",
                anchor_event_ids=["e-1"],
                why_falsified=f"命中数据结构/契约不匹配，{UNRESOLVED_MARKER}",
            )
        ],
        invariant_learned="避坑[数据结构/契约不匹配]：核对参数签名。",
        breakthrough_outcome="当前停留在未解决故障：TypeError: missing text argument",
        anchor_event_ids=["e-1"],
        event_count=3,
        failure_count=1,
        metadata={"resolved_dead_end_count": 0, "unresolved_dead_end_count": 1},
    )
    threads = build_project_threads([ep])
    capsule = build_morning_capsule([ep], threads, proposals=[_make_proposal("p-1", status="inbox")])

    assert capsule.focus_project == "Tacit"
    assert capsule.unfinished_threads
    assert capsule.active_blockers
    assert "TypeError" in capsule.active_blockers[0]
    assert "Tacit" in capsule.reentry_prompt
    assert "ep-focus" in capsule.source_episode_ids


def test_build_morning_capsule_threads_only_no_index_error() -> None:
    ep = IntentEpisode(
        episode_id="ep-seed",
        day="2026-12-27",
        project="Tacit",
        title="Tacit · Seed thread",
        started_at="2026-12-27T10:00:00+08:00",
        ended_at="2026-12-27T10:30:00+08:00",
        anchor_event_ids=["e-1"],
        event_count=2,
        commit_count=1,
    )
    threads = build_project_threads([ep])
    capsule = build_morning_capsule([], threads, proposals=[])
    assert capsule.focus_project == "Tacit"


def test_build_wrapped_report_empty_and_partial_no_zero_division() -> None:
    empty = build_wrapped_report([], [], [], [], [])
    assert empty.total_events == 0
    assert empty.total_episodes == 0
    assert empty.total_dead_ends_mapped == 0
    assert empty.total_commits == 0
    assert empty.total_failures_recovered == 0
    assert empty.source_distribution == []
    assert empty.project_distribution == []
    assert empty.daily_intensity == []
    assert len(empty.highlights) == 3
    assert "0 原始痕迹" in empty.compression_label

    ep = IntentEpisode(
        episode_id="ep-only",
        day="2026-12-27",
        project="Tacit",
        title="Tacit · Solo episode",
        started_at="2026-12-27T10:00:00+08:00",
        ended_at="2026-12-27T10:30:00+08:00",
        dead_ends=[
            DeadEndBranch(
                hypothesis="Guess field name",
                failure_signal="KeyError: 'foo'",
                why_falsified="已收敛",
            )
        ],
        commit_count=1,
        counterfactual_cost_minutes=18,
        invariant_learned="避坑：校验字段。",
        event_count=2,
        metadata={"resolved_dead_end_count": 1},
    )
    partial = build_wrapped_report(
        [],
        [ep],
        build_project_threads([ep]),
        [_make_proposal("p-in", status="inbox")],
        [_make_run(total_tokens=5000, proposals_intercepted=2)],
    )
    assert partial.total_events == 0
    assert partial.total_episodes == 1
    assert partial.total_commits == 1
    assert partial.total_failures_recovered == 1
    assert partial.candidates_intercepted == 2
    assert partial.tokens_burned == 5000
    assert partial.project_distribution[0]["pct"] == 0.0
    assert "0 原始痕迹 → 1 张放行真金" == partial.compression_label


def test_build_wrapped_report_populated() -> None:
    events = [
        _make_event(
            "w-1",
            occurred_at="2026-12-26T10:00:00+08:00",
            kind="user_intent",
            source="codex",
            project="Tacit",
            excerpt="Inspect collectors",
        ),
        _make_event(
            "w-2",
            occurred_at="2026-12-26T10:10:00+08:00",
            kind="tool_failure",
            source="codex",
            project="Tacit",
            excerpt="TypeError: unexpected kwarg",
            is_error=True,
        ),
        _make_event(
            "w-3",
            occurred_at="2026-12-27T11:00:00+08:00",
            kind="git_commit",
            source="git",
            project="Tacit",
            excerpt="commit 111\nsubject: Fix collector kwarg",
        ),
        _make_event(
            "w-4",
            occurred_at="2026-12-27T14:00:00+08:00",
            kind="experiment_result",
            source="harbor",
            project="Harbor",
            excerpt="reward mean 0.8",
        ),
    ]
    episodes = build_episodes_from_events(events)
    proposals = [
        _make_proposal("p-acc", status="accepted", proposal_type="skill", score=9.5, title="Accepted skill"),
        _make_proposal("p-in", status="inbox", proposal_type="article", score=9.1, title="Draft article"),
        _make_proposal("p-int", status="intercepted", proposal_type="strategy", score=6.2, title="Rejected slop"),
    ]
    threads = build_project_threads(episodes, proposals=proposals)
    runs = [_make_run(total_tokens=18000, proposals_intercepted=4)]

    report = build_wrapped_report(events, episodes, threads, proposals, runs, period_label="测试周报")

    assert report.period_label == "测试周报"
    assert report.window_start == "2026-12-26"
    assert report.window_end == "2026-12-27"
    assert report.total_events == 4
    assert report.total_episodes == len(episodes)
    assert report.total_commits == 1
    assert report.tokens_burned == 18000
    assert report.candidates_intercepted == 4
    assert report.skills_forged == 1
    assert report.articles_drafted == 1
    assert report.strategies_surfaced == 0
    assert "50.0% 降噪" in report.compression_label
    assert sum(row["count"] for row in report.source_distribution) == 4
    assert [row["day"] for row in report.daily_intensity] == ["2026-12-26", "2026-12-27"]
    assert 3 <= len(report.highlights) <= 5
    assert report.headline_campaign
    assert "18,000 tokens" in report.narrative_summary
    assert [a["status"] for a in report.shipped_assets] == ["accepted", "inbox"]
