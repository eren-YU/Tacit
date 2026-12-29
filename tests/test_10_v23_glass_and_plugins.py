"""Tests for Tacit v2.3 glass-box curation, todos/CLI, HTTP ingest, universal file_rules, plugins, and editorial styles."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from tacit.api.app import create_app
from tacit.cli import app as cli_app
from tacit.collectors.base import CollectorContext
from tacit.core.config import (
    FileRuleConfig,
    GatewayConfig,
    TacitConfig,
    get_bundles_dir,
    get_plugins_dir,
    save_config,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import TraceEvent
from tacit.folio.compiler import FolioLLMCompiler
from tacit.security.guardrails import TZ, iso
from tacit.substrate.bundler import SubstrateBundler
from tacit.substrate.filters import filter_events_with_audit
from tacit.substrate.plugins import ScriptPluginCollector
from tacit.substrate.proofs import ProofArtifactCollector


def _mk_event(
    eid: str,
    *,
    source: str = "codex",
    kind: str = "user_intent",
    day: str = "2026-12-26",
    hhmm: str = "10:15",
    thread_id: str = "t-1",
    project: str = "acme-api",
    cwd: str = "/tmp/projects/acme-api",
    title: str = "Ship endpoint check",
    excerpt: str = "Verified latency under 20ms",
    source_ref: str = "/tmp/ref",
    is_error: bool = False,
) -> TraceEvent:
    return TraceEvent(
        event_id=eid,
        source=source,
        kind=kind,
        occurred_at=f"{day}T{hhmm}:00+08:00",
        day=day,
        thread_id=thread_id,
        project=project,
        cwd=cwd,
        title=title,
        role="user",
        excerpt=excerpt,
        source_ref=source_ref,
        is_error=is_error,
    )


def _sample_folio_payload(day: str, title: str = "接口压测封盘", *, english: bool = False) -> dict:
    if english:
        return {
            "id": day,
            "shippedLabel": "1 shipped",
            "flowLabel": "DEEP FLOW 3h 10m",
            "dayThesis": "Stabilized async queue backpressure and verified zero dropped jobs.",
            "headline": "Async Queue Hardening Complete",
            "dayOverview": "Eliminated worker queue spikes with bounded semaphores and validated throughput under load.",
            "dayStats": [{"v": "18ms", "k": "p99"}, {"v": "0", "k": "drops"}],
            "openLoops": ["Add alert rule for queue saturation"],
            "nextFirstCut": "Verify queue saturation alert threshold in staging.",
            "tiles": [
                {
                    "id": f"d{day[-2:]}-1",
                    "track": "ENGINEERING",
                    "timeSpan": "09:30–12:40",
                    "title": title,
                    "metric": "18ms p99",
                    "summary": "Replaced unbounded task spawning with bounded worker pools and verified zero drops.",
                    "gfx": "gates",
                    "origin": "Queue tail latency spiked",
                    "pivot": "Added bounded semaphore pool",
                    "outcome": "18ms p99 with zero drops",
                    "proofFile": "bench.json",
                    "evidenceIds": ["p-star"],
                    "narrative": [
                        "Initial load replay saturated worker threads and delayed shutdown hooks.",
                        "After enforcing bounded concurrency, p99 dropped to 18ms across 5,000 requests.",
                    ],
                    "tacitLaw": "Bound concurrency at the producer edge before tuning downstream workers.",
                    "proofLines": [{"t": "add", "s": "+ p99_ms : 18"}],
                    "resumeCmd": "Check staging queue saturation alerts.",
                    "starText": "Cut async queue p99 latency to 18ms with zero dropped jobs.",
                }
            ],
        }
    return {
        "id": day,
        "shippedLabel": "1 项封盘",
        "flowLabel": "DEEP FLOW 3h 10m",
        "dayThesis": "完成异步队列压测与限流修复，确认零丢包收口。",
        "headline": "异步队列限流收官",
        "dayOverview": "今日围绕高并发任务队列背压开展压测与改造，通过有界并发池消除尾延迟尖刺。",
        "dayStats": [{"v": "18ms", "k": "P99"}, {"v": "0", "k": "丢包"}],
        "openLoops": ["补充队列水位告警规则"],
        "nextFirstCut": "在预发环境检查队列水位告警阈值。",
        "tiles": [
            {
                "id": f"d{day[-2:]}-1",
                "track": "ENGINEERING",
                "timeSpan": "09:30–12:40",
                "title": title,
                "metric": "18ms P99",
                "summary": "把无界协程改为有界并发池，五千次压测零丢包通过。",
                "gfx": "gates",
                "origin": "高并发尾延迟毛刺",
                "pivot": "引入有界信号量池",
                "outcome": "P99 稳至 18ms",
                "proofFile": "bench.json",
                "narrative": [
                    "首轮无界并发压测触发线程争用，退出钩子明显拖慢。",
                    "改为有界信号量池后，五千次请求 P99 降至 18ms 且零丢包。",
                ],
                "tacitLaw": "先在生产端限制并发上限，再调优下游消费吞吐。",
                "proofLines": [{"t": "add", "s": "+ p99_ms : 18"}],
                "resumeCmd": "核查预发环境队列水位告警。",
                "starText": "主导异步队列限流改造，P99 降至 18ms 且零丢包。",
            }
        ],
    }


def test_filter_audit_writes_filtered_json_and_curation_flow(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    day = "2026-12-26"
    cfg = TacitConfig(
        obsidian_vaults=[],
        project_roots=[],
        silent_filter_enabled=True,
        silent_filter_keywords=["ranked match"],
    )
    dropped_ev = _mk_event(
        "ev-drop-1",
        thread_id="t-noise",
        cwd="",
        project="general",
        title="Evening ranked match replay",
        excerpt="api_key=sk-1234567890abcdef12345678 ranked match review",
        day=day,
    )
    tool_ev = _mk_event(
        "ev-tool-1",
        kind="tool_call",
        title="Run directory listing",
        excerpt="ls -la",
        day=day,
    )
    err_ev = _mk_event(
        "ev-err-1",
        kind="tool_failure",
        is_error=True,
        title="Quick typo check",
        excerpt="SyntaxError: invalid syntax",
        day=day,
    )
    keep_star_ev = _mk_event(
        "ev-keep-star",
        source="git",
        kind="git_commit",
        title="feat: bounded worker pool",
        excerpt="Cut p99 latency to 18ms",
        day=day,
    )
    keep_excl_ev = _mk_event(
        "ev-keep-excl",
        source="codex",
        kind="assistant_final",
        title="Minor readme wording tweak",
        excerpt="Adjusted punctuation only",
        day=day,
    )
    ingest_ev = _mk_event(
        "ev-ingest-safe",
        source="ingest",
        kind="user_note",
        cwd="",
        title="Manual note mentioning ranked match",
        excerpt="Should never be dropped despite ranked match keyword",
        day=day,
    )

    clean, dropped, stats = filter_events_with_audit(
        [dropped_ev, tool_ev, err_ev, keep_star_ev, keep_excl_ev, ingest_ev],
        cfg,
        repo_root=tmp_path / "other-tacit",
    )
    assert {e.event_id for e in clean} == {"ev-keep-star", "ev-keep-excl", "ev-ingest-safe"}
    assert stats["total_dropped"] == 3
    by_id = {row["event_id"]: row for row in dropped}
    assert by_id["ev-drop-1"]["drop_reason"] == "non_work_personal"
    assert by_id["ev-drop-1"]["drop_label"] == "非工作闲聊/过滤词"
    assert "sk-1234567890abcdef12345678" not in by_id["ev-drop-1"]["excerpt"]
    assert by_id["ev-tool-1"]["drop_label"] == "工具调用过程噪音"
    assert by_id["ev-err-1"]["drop_label"] == "临时语法或命令报错"

    # Seed bundle files and DB rows so curation API exercises real refresh_single_day_bundle.
    db = TacitDB()
    save_config(cfg)
    day_dir = get_bundles_dir() / day
    day_dir.mkdir(parents=True, exist_ok=True)
    proof_row = {**keep_star_ev.model_dump(), "curation": "normal"}
    dec_row = {**keep_excl_ev.model_dump(), "curation": "normal"}
    (day_dir / "proofs.json").write_text(json.dumps([proof_row], ensure_ascii=False), encoding="utf-8")
    (day_dir / "decisions.json").write_text(json.dumps([dec_row], ensure_ascii=False), encoding="utf-8")
    (day_dir / "open_leads.json").write_text("[]", encoding="utf-8")
    (day_dir / "filtered.json").write_text(json.dumps(dropped, ensure_ascii=False), encoding="utf-8")
    manifest = {
        "schema": "TacitBundleV2",
        "day": day,
        "bundle_sha256": "initial-sha",
        "tier_a_count": 1,
        "tier_b_count": 1,
        "tier_c_count": 0,
        "filtered_count": len(dropped),
        "starred_count": 0,
        "excluded_count": 0,
        "total_clean_events": 2,
        "projects": ["acme-api"],
        "sources": {"git": 1, "codex": 1},
        "spectrum": [[10.0, 11.0, "ENGINEERING"]],
        "flow_minutes": 60,
    }
    (day_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    db.upsert_substrate_bundle(day, "initial-sha", manifest, f"{day}T18:00:00+08:00")
    db.upsert_events([dropped_ev, tool_ev, err_ev, keep_star_ev, keep_excl_ev, ingest_ev])

    app = create_app(db_path=db.path, serve_static=False)
    client = TestClient(app)

    # Rescue a dropped event, star a proof, exclude a decision.
    r_rescue = client.post(f"/api/v2/substrate/{day}/curate", json={"event_id": "ev-drop-1", "action": "rescue"})
    assert r_rescue.status_code == 200
    assert r_rescue.json()["curation"]["ev-drop-1"] == "rescue"
    assert all(row["event_id"] != "ev-drop-1" for row in r_rescue.json()["filtered"])
    all_kept = r_rescue.json()["proofs"] + r_rescue.json()["decisions"] + r_rescue.json()["open_leads"]
    assert any(row["event_id"] == "ev-drop-1" for row in all_kept)

    r_star = client.post(f"/api/v2/substrate/{day}/curate", json={"event_id": "ev-keep-star", "action": "star"})
    assert r_star.status_code == 200
    assert r_star.json()["manifest"]["starred_count"] == 1

    r_excl = client.post(f"/api/v2/substrate/{day}/curate", json={"event_id": "ev-keep-excl", "action": "exclude"})
    assert r_excl.status_code == 200
    assert r_excl.json()["manifest"]["excluded_count"] == 1

    # Preview works without any API key and reflects excluded omission + starred priority.
    prev = client.get(f"/api/v2/folios/{day}/preview")
    assert prev.status_code == 200
    pbody = prev.json()
    assert pbody["counts"]["starred"] == 1
    assert pbody["counts"]["excluded"] == 1
    preview_proofs = pbody["items"]["proofs"]
    assert preview_proofs[0]["event_id"] == "ev-keep-star"
    assert preview_proofs[0]["starred"] is True
    assert "[★重点必选]" in preview_proofs[0]["title"]
    all_preview_ids = {
        row["event_id"]
        for bucket in ("proofs", "decisions", "open_leads")
        for row in pbody["items"][bucket]
    }
    assert "ev-keep-excl" not in all_preview_ids
    assert "ev-drop-1" in all_preview_ids


@pytest.mark.asyncio
async def test_mocked_compile_day_curation_and_editorial_styles(isolated_home: Path) -> None:
    day = "2026-12-26"
    db = TacitDB()
    day_dir = get_bundles_dir() / day
    day_dir.mkdir(parents=True, exist_ok=True)
    proofs = [
        {"event_id": "p-normal", "title": "Routine config sync", "excerpt": "minor sync", "curation": "normal"},
        {"event_id": "p-star", "title": "Async queue fix", "excerpt": "18ms p99", "curation": "star"},
        {"event_id": "p-excl", "title": "Excluded scratch item", "excerpt": "do not compile", "curation": "exclude"},
    ]
    (day_dir / "proofs.json").write_text(json.dumps(proofs, ensure_ascii=False), encoding="utf-8")
    (day_dir / "decisions.json").write_text("[]", encoding="utf-8")
    (day_dir / "open_leads.json").write_text("[]", encoding="utf-8")
    (day_dir / "filtered.json").write_text("[]", encoding="utf-8")
    manifest = {
        "schema": "TacitBundleV2",
        "day": day,
        "bundle_sha256": "cur-sha-1",
        "tier_a_count": 2,
        "tier_b_count": 0,
        "tier_c_count": 0,
        "filtered_count": 0,
        "starred_count": 1,
        "excluded_count": 1,
        "total_clean_events": 2,
        "projects": ["acme-api"],
        "sources": {"git": 2},
        "spectrum": [[9.5, 12.5, "ENGINEERING"]],
        "flow_minutes": 180,
    }
    (day_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    db.upsert_substrate_bundle(day, "cur-sha-1", manifest, f"{day}T18:00:00+08:00")
    db.set_event_curation(day, "p-star", "star", f"{day}T18:01:00+08:00")
    db.set_event_curation(day, "p-excl", "exclude", f"{day}T18:01:00+08:00")

    # Verify press, concise, and english style prompts include custom_compile_prompt.
    directive = "Highlight p99 latency numbers first."
    previews: dict[str, dict] = {}
    for style in ("press", "concise", "english"):
        cfg_s = TacitConfig(editorial_style=style, custom_compile_prompt=directive)
        previews[style] = FolioLLMCompiler(db=db, config=cfg_s).preview_day_payload(day)
        assert previews[style]["editorial_style"] == style
        assert directive in previews[style]["system_prompt"]
    assert previews["press"]["system_prompt"] != previews["concise"]["system_prompt"]
    assert "crisp English" in previews["english"]["system_prompt"]

    # Mock compile_day in english mode with a 28-char title (>14 chars) and inspect sent payload.
    captured_requests: list[dict] = []
    long_en_title = "Async Queue Backpressure Fix"
    assert len(long_en_title) > 14

    def handler(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content.decode("utf-8"))
        captured_requests.append(sent)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(_sample_folio_payload(day, long_en_title, english=True))}}
                ]
            },
        )

    cfg_en = TacitConfig(
        editorial_style="english",
        custom_compile_prompt=directive,
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url="https://api.example.com/v1",
            api_key="sk-mock-v23-key-123456",
            model_folio="demo-model",
        ),
    )
    compiler = FolioLLMCompiler(db=db, config=cfg_en, transport=httpx.MockTransport(handler))
    folio = await compiler.compile_day(day, force=True)

    assert len(captured_requests) == 1
    assert folio.tiles[0].title == long_en_title
    sys_msg = captured_requests[0]["messages"][0]["content"]
    user_msg = captured_requests[0]["messages"][1]["content"]
    assert directive in sys_msg
    assert "Excluded scratch item" not in user_msg
    assert "p-excl" not in user_msg
    assert "[★重点必选] Async queue fix" in user_msg
    assert user_msg.index("p-star") < user_msg.index("p-normal")


def test_todos_carryover_api_and_cli_workflow(isolated_home: Path) -> None:
    now_dt = datetime.now(TZ)
    today_day = now_dt.strftime("%Y-%m-%d")
    prev_day = (now_dt - timedelta(days=1)).strftime("%Y-%m-%d")

    cfg = TacitConfig(obsidian_vaults=[], project_roots=[], timezone="Asia/Shanghai")
    save_config(cfg)
    db = TacitDB()
    db.upsert_folio_v2(
        prev_day,
        "prev-sha",
        "demo-model",
        "openai_compatible",
        {
            "id": prev_day,
            "shortDate": "12.28",
            "displayDate": "DEC 28",
            "weekday": "MONDAY",
            "shippedLabel": "1 shipped",
            "flowLabel": "DEEP FLOW 2h 00m",
            "dayThesis": "Prepared queue benchmark harness.",
            "headline": "Benchmark Harness Ready",
            "dayOverview": "Completed staging harness setup.",
            "dayStats": [],
            "openLoops": ["Confirm staging alert thresholds"],
            "nextFirstCut": "Inspect staging queue latency chart first.",
            "spectrum": [],
            "tiles": [],
            "bundleSha256": "prev-sha",
        },
        iso(now_dt - timedelta(hours=12)),
    )

    app = create_app(db_path=db.path, serve_static=False)
    client = TestClient(app)

    # GET carry-over from previous folio.
    res_get = client.get(f"/api/v2/todos?day={today_day}")
    assert res_get.status_code == 200
    body = res_get.json()
    assert body["baton"] == "Inspect staging queue latency chart first."
    assert body["baton_from_day"] == prev_day
    assert any(t["text"] == "Confirm staging alert thresholds" and t["source"] == "carryover" for t in body["todos"])

    # POST / PATCH / DELETE lifecycle.
    res_add = client.post("/api/v2/todos", json={"day": today_day, "text": "Tag release notes", "project": "acme-api"})
    assert res_add.status_code == 200
    created_id = res_add.json()["todo_id"]
    res_patch = client.patch(f"/api/v2/todos/{created_id}", json={"done": True})
    assert res_patch.status_code == 200
    assert res_patch.json()["done"] is True
    res_del = client.delete(f"/api/v2/todos/{created_id}")
    assert res_del.status_code == 200
    assert res_del.json()["deleted"] is True

    # CLI workflow: tacit log, tacit today, tacit done.
    runner = CliRunner()
    log_res = runner.invoke(cli_app, ["log", "Finished cache benchmark", "-p", "acme-api", "-t", "A"])
    assert log_res.exit_code == 0, log_res.output
    assert "Finished cache benchmark" in log_res.output

    today_res = runner.invoke(cli_app, ["today"])
    assert today_res.exit_code == 0, today_res.output
    assert "Inspect staging queue latency chart first." in today_res.output
    assert "Confirm staging alert thresholds" in today_res.output
    assert "Finished cache benchmark" in today_res.output

    done_res = runner.invoke(cli_app, ["done", "1"])
    assert done_res.exit_code == 0, done_res.output
    after_todos = client.get(f"/api/v2/todos?day={today_day}").json()["todos"]
    assert after_todos[0]["done"] is True


def test_http_ingest_appears_immediately_and_survives_rescan(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    now_dt = datetime.now(TZ)
    today_day = now_dt.strftime("%Y-%m-%d")
    cfg = TacitConfig(obsidian_vaults=[], project_roots=[], enabled_collectors=["inbox", "file_rules"])
    save_config(cfg)
    db = TacitDB()
    app = create_app(db_path=db.path, serve_static=False)
    client = TestClient(app)

    # Empty day returns 404 by default and 200 envelope with include_empty=true.
    assert client.get(f"/api/v2/substrate/{today_day}").status_code == 404
    empty = client.get(f"/api/v2/substrate/{today_day}?include_empty=true")
    assert empty.status_code == 200
    assert empty.json()["manifest"] is None

    # Open HTTP ingest immediately appears and redacts secrets.
    secret = "sk-99887766554433221100aabb"
    ing = client.post(
        "/api/v2/ingest",
        json={
            "text": f"Closed load test with token={secret}",
            "title": "Load test complete",
            "project": "acme-api",
            "tier": "A",
            "day": today_day,
        },
    )
    assert ing.status_code == 200
    assert ing.json()["ok"] is True
    assert secret not in json.dumps(ing.json())
    ev_id = ing.json()["event"]["event_id"]

    sub_after = client.get(f"/api/v2/substrate/{today_day}?include_empty=true")
    assert sub_after.status_code == 200
    assert any(row["event_id"] == ev_id for row in sub_after.json()["proofs"])

    # Survives full substrate rescan.
    bundler = SubstrateBundler(db=db, config=cfg)
    bundler.build_bundles(days=2, rescan=True, home=tmp_path / "empty-home", repo_root=tmp_path / "other-tacit")
    sub_rescan = client.get(f"/api/v2/substrate/{today_day}?include_empty=true")
    assert sub_rescan.status_code == 200
    assert any(row["event_id"] == ev_id for row in sub_rescan.json()["proofs"])


def test_universal_file_rules_match_custom_glob_and_root(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    proj_root = tmp_path / "workspace" / "demo-service"
    (proj_root / "metrics").mkdir(parents=True)
    custom_root = tmp_path / "external-logs"
    (custom_root / "notes").mkdir(parents=True)

    (proj_root / "metrics" / "latency.report.json").write_text(
        json.dumps({"status": "passed", "elapsed_s": 12.4, "finished_at": "2026-12-26T11:00:00+08:00"}),
        encoding="utf-8",
    )
    (custom_root / "notes" / "release.customlog").write_text(
        "Deployed v2.3 staging cluster with zero errors.\n",
        encoding="utf-8",
    )
    (custom_root / "notes" / "ignored.skipme").write_text("should not match\n", encoding="utf-8")

    cfg = TacitConfig(
        project_roots=[str(proj_root)],
        obsidian_vaults=[],
        enabled_collectors=["file_rules"],
        file_rules=[
            FileRuleConfig(
                id="custom-metrics",
                label="Metrics report JSON",
                root="",
                glob="**/metrics/*.report.json",
                tier="A",
                enabled=True,
            ),
            FileRuleConfig(
                id="external-customlog",
                label="External custom log",
                root=str(custom_root),
                glob="**/*.customlog",
                tier="B",
                enabled=True,
            ),
            FileRuleConfig(
                id="disabled-skipme",
                label="Disabled rule",
                root=str(custom_root),
                glob="**/*.skipme",
                tier="A",
                enabled=False,
            ),
        ],
    )
    db = TacitDB()
    ctx = CollectorContext(
        config=cfg,
        db=db,
        start=datetime(2026, 12, 25, 0, 0, tzinfo=TZ),
        until=datetime(2026, 12, 28, 0, 0, tzinfo=TZ),
        rescan=True,
        home=tmp_path,
        deadline_monotonic=1e12,
        exclusions=[],
    )
    # Ensure mtime falls inside the scan window.
    target_ts = datetime(2026, 12, 26, 11, 5, tzinfo=TZ).timestamp()
    for p in (
        proj_root / "metrics" / "latency.report.json",
        custom_root / "notes" / "release.customlog",
        custom_root / "notes" / "ignored.skipme",
    ):
        os.utime(p, (target_ts, target_ts))

    res = ProofArtifactCollector().collect(ctx)
    matched_rules = {ev.metadata.get("rule_id"): ev for ev in res.events}
    assert set(matched_rules.keys()) == {"custom-metrics", "external-customlog"}
    assert matched_rules["custom-metrics"].metadata.get("tier") == "A"
    assert matched_rules["external-customlog"].metadata.get("tier") == "B"
    assert not any("ignored.skipme" in ev.title for ev in res.events)


def test_local_script_plugin_templates_dry_run_scan_and_disable(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    cfg = TacitConfig(
        obsidian_vaults=[],
        project_roots=[],
        enabled_collectors=["plugins"],
        disabled_plugins=[],
    )
    save_config(cfg)
    db = TacitDB()
    app = create_app(db_path=db.path, serve_static=False)
    client = TestClient(app)

    # Install all official templates and verify 0700 mode + listing.
    for tpl_id in ("github_activity", "cursor_sessions", "custom_template"):
        r_inst = client.post("/api/v2/plugins/install-template", json={"template_id": tpl_id})
        assert r_inst.status_code == 200
        body = r_inst.json()
        assert body["ok"] is True
        script_path = Path(body["path"])
        assert script_path.exists()
        assert stat.S_IMODE(script_path.stat().st_mode) == 0o700

    listing = client.get("/api/v2/plugins")
    assert listing.status_code == 200
    listed_ids = {p["id"] for p in listing.json()["plugins"]}
    assert {"github_activity", "cursor_sessions", "custom_template"}.issubset(listed_ids)

    # Add a custom JSONL emitting Python script into ~/.tacit/plugins/.
    now_dt = datetime.now(TZ)
    today_day = now_dt.strftime("%Y-%m-%d")
    occ = iso(now_dt - timedelta(minutes=5))
    plugin_file = get_plugins_dir() / "demo_emitter.py"
    plugin_file.write_text(
        "\n".join(
            [
                "#!/usr/bin/env python3",
                "# TACIT_DESC: Demo JSONL emitter for tests",
                "import json",
                f"print(json.dumps({{'title': 'Nightly benchmark green', 'excerpt': 'token=sk-11223344556677889900aabb passed', 'project': 'acme-api', 'tier': 'A', 'kind': 'plugin_check', 'occurred_at': '{occ}', 'source_ref': 'plugin://demo/1'}}))",
                "print('Plain text fallback note from plugin')",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(plugin_file, 0o700)

    # Dry-run preview works and redacts secrets.
    dry = client.post("/api/v2/plugins/demo_emitter/dry-run", json={"days": 3})
    assert dry.status_code == 200
    dbody = dry.json()
    assert dbody["ok"] is True
    assert dbody["events_count"] == 2
    assert "sk-11223344556677889900aabb" not in json.dumps(dbody)
    assert any(ev["title"] == "Nightly benchmark green" for ev in dbody["sample_events"])

    # Enabled plugin is collected during substrate scan.
    bundler = SubstrateBundler(db=db, config=cfg)
    bundler.build_bundles(days=2, rescan=True, home=tmp_path / "empty-home", repo_root=tmp_path / "other-tacit")
    sub = client.get(f"/api/v2/substrate/{today_day}?include_empty=true").json()
    assert any(row["source"] == "plugin:demo_emitter" and row["title"] == "Nightly benchmark green" for row in sub["proofs"])

    # Disable plugin via PUT /api/v2/settings and verify collector skips it.
    upd = client.put("/api/v2/settings", json={"disabled_plugins": ["demo_emitter"]})
    assert upd.status_code == 200
    assert "demo_emitter" in upd.json()["settings"]["disabled_plugins"]

    listing_after = client.get("/api/v2/plugins").json()["plugins"]
    demo_entry = next(p for p in listing_after if p["id"] == "demo_emitter")
    assert demo_entry["enabled"] is False

    disabled_cfg = TacitConfig(
        obsidian_vaults=[],
        project_roots=[],
        enabled_collectors=["plugins"],
        disabled_plugins=["demo_emitter"],
    )
    ctx = CollectorContext(
        config=disabled_cfg,
        db=db,
        start=now_dt - timedelta(days=1),
        until=now_dt + timedelta(hours=1),
        rescan=True,
        home=tmp_path,
        deadline_monotonic=1e12,
        exclusions=[],
    )
    col_res = ScriptPluginCollector().collect(ctx)
    assert not any(ev.source == "plugin:demo_emitter" for ev in col_res.events)


def test_bundler_writes_filtered_json_audit_file(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    now_dt = datetime.now(TZ)
    today_day = now_dt.strftime("%Y-%m-%d")
    occ = iso(now_dt - timedelta(minutes=2))
    plugins_dir = get_plugins_dir()
    plugins_dir.mkdir(parents=True, exist_ok=True)
    emitter = plugins_dir / "noise_probe.py"
    emitter.write_text(
        "\n".join(
            [
                "#!/usr/bin/env python3",
                "import json",
                f"print(json.dumps({{'title': 'Evening ranked match replay', 'excerpt': 'ranked match review', 'project': 'general', 'tier': 'B', 'kind': 'user_intent', 'occurred_at': '{occ}', 'source_ref': 'plugin://noise/1'}}))",
                f"print(json.dumps({{'title': 'API latency report green', 'excerpt': 'p99=18ms verified', 'project': 'acme-api', 'tier': 'A', 'kind': 'plugin_check', 'occurred_at': '{occ}', 'source_ref': 'plugin://noise/2'}}))",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(emitter, 0o700)

    cfg = TacitConfig(
        obsidian_vaults=[],
        project_roots=[],
        enabled_collectors=["plugins"],
        silent_filter_enabled=True,
        silent_filter_keywords=["ranked match"],
    )
    db = TacitDB()
    bundler = SubstrateBundler(db=db, config=cfg)
    bundler.build_bundles(days=2, rescan=True, home=tmp_path / "empty-home", repo_root=tmp_path / "other-tacit")

    filtered_path = get_bundles_dir() / today_day / "filtered.json"
    assert filtered_path.is_file()
    assert stat.S_IMODE(filtered_path.stat().st_mode) == 0o600
    rows = json.loads(filtered_path.read_text(encoding="utf-8"))
    assert len(rows) == 1
    assert rows[0]["title"] == "Evening ranked match replay"
    assert rows[0]["drop_reason"] == "non_work_personal"
    assert rows[0]["drop_label"] == "非工作闲聊/过滤词"

