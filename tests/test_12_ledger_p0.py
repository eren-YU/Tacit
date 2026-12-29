"""P0 acceptance tests for Tacit v3.2 verifiable ledger, migrations, evidence, and backups."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from tacit.core.config import GatewayConfig, LedgerConfig, TacitConfig, save_config
from tacit.core.db import SCHEMA_SQL, TacitDB
from tacit.core.migrations import LATEST_SCHEMA_VERSION
from tacit.core.schemas import TraceEvent
from tacit.folio.compiler import FolioLLMCompiler
from tacit.ledger.backup import create_backup, restore_backup
from tacit.ledger.chain import LedgerChain
from tacit.ledger.hashing import (
    canonical_bytes,
    day_root,
    digest,
    folio_digest,
    validate_evidence,
)
from tacit.ledger.objects import ObjectStore
from tacit.ledger.seal import (
    get_folio_revision_detail,
    get_folio_revisions,
    restore_folio_revision,
    seal_due_days,
)
from tacit.ledger.verify import verify_ledger
from tacit.substrate.bundler import SubstrateBundler

_TZ = ZoneInfo("Asia/Shanghai")


def _past_day(days_ago: int) -> str:
    return (datetime.now(_TZ).date() - timedelta(days=days_ago)).isoformat()


def _make_config(
    *,
    git: str = "off",
    seal_after_days: int = 2,
    min_evidence_coverage: float = 0.6,
) -> TacitConfig:
    return TacitConfig(
        timezone="Asia/Shanghai",
        enabled_collectors=["inbox"],
        workspace_parents=[],
        project_roots=[],
        obsidian_vaults=[],
        exclude_self_repo=True,
        silent_filter_enabled=False,
        gateway=GatewayConfig(
            provider="openai_compatible",
            base_url="http://127.0.0.1:9999/v1",
            api_key="test-key-fictional-0001",
            model_folio="fictional-folio-model",
            timeout_seconds=15,
        ),
        ledger=LedgerConfig(
            seal_after_days=seal_after_days,
            sign="off",
            timestamp="off",
            min_evidence_coverage=min_evidence_coverage,
            git=git,  # type: ignore[arg-type]
        ),
    )


def _make_event(
    event_id: str,
    day: str,
    *,
    source: str = "ingest",
    kind: str = "experiment_result",
    project: str = "project-alpha",
    title: str = "Benchmark run passed",
    excerpt: str = "Latency dropped from 120ms to 18ms across 500 fictional requests.",
    hour: int = 10,
    minute: int = 15,
    tier: str = "A",
) -> TraceEvent:
    return TraceEvent(
        event_id=event_id,
        source=source,
        kind=kind,
        occurred_at=f"{day}T{hour:02d}:{minute:02d}:00+08:00",
        day=day,
        thread_id=f"thread-{event_id}",
        project=project,
        cwd=f"/tmp/fictional/{project}",
        title=title,
        role="observation",
        excerpt=excerpt,
        source_ref=f"fictional://{project}/{event_id}",
        time_basis="event_timestamp",
        metadata={"tier": tier},
    )


def _make_folio_payload(
    day: str,
    *,
    evidence_ids: list[str],
    headline: str = "索引延迟压降六倍",
    tile_id: str = "t-01",
    tile_title: str = "索引压缩收敛",
    summary: str = "通过分片重建把查询延迟从 120ms 压至 18ms。",
    narrative: list[str] | None = None,
    tacit_law: str = "先度量尾延迟分布再调整索引扇出参数。",
) -> dict[str, Any]:
    return {
        "id": day,
        "shippedLabel": "1 项封盘",
        "flowLabel": "DEEP FLOW 1h 20m",
        "dayThesis": "完成虚构基准集分片索引压缩并验证查询尾延迟下降。",
        "headline": headline,
        "dayOverview": "今日在 project-alpha 上完成分片索引基线采集、压缩参数调优与全量回归核验。",
        "dayStats": [
            {"v": "18ms", "k": "P95延迟"},
            {"v": "500", "k": "样本量"},
        ],
        "openLoops": ["补充冷启动缓存预热对比"],
        "nextFirstCut": "在测试集运行冷启动三轮基准采样",
        "tiles": [
            {
                "id": tile_id,
                "track": "INFRA",
                "timeSpan": "10:15–11:35",
                "title": tile_title,
                "metric": "120ms→18ms",
                "summary": summary,
                "gfx": "gates",
                "origin": "旧索引尾延迟高",
                "pivot": "切换分片压缩策略",
                "outcome": "尾延迟降至 18ms",
                "proofFile": "fictional://project-alpha/bench.json",
                "evidenceIds": list(evidence_ids),
                "narrative": narrative
                or [
                    "先排除单纯增大缓存池的方案，冷启动下 P95 仍高于 110ms。",
                    "改为压缩分片倒排表后，500 次请求回归验证尾延迟稳定在 18ms。",
                ],
                "tacitLaw": tacit_law,
                "proofLines": [{"t": "add", "s": "+ p95=18ms (n=500)"}],
                "resumeCmd": "pytest -q tests/bench_fictional.py",
                "starText": "重构分片索引使测试集查询 P95 从 120ms 降至 18ms。",
            }
        ],
    }


def _make_mock_transport(
    replies: list[dict[str, Any]],
) -> tuple[httpx.MockTransport, list[dict[str, Any]]]:
    requests_seen: list[dict[str, Any]] = []
    call_idx = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        idx = min(call_idx["n"], len(replies) - 1)
        call_idx["n"] += 1
        content = json.dumps(replies[idx], ensure_ascii=False)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
        )

    return httpx.MockTransport(handler), requests_seen


def _build_bundle_for_day(
    db: TacitDB,
    cfg: TacitConfig,
    tmp_path: Path,
    events: list[TraceEvent],
    *,
    days: int = 7,
) -> dict[str, Any]:
    fake_home = tmp_path / "fake_home"
    fake_repo = tmp_path / "fake_repo"
    fake_home.mkdir(parents=True, exist_ok=True)
    fake_repo.mkdir(parents=True, exist_ok=True)
    db.upsert_events(events)
    bundler = SubstrateBundler(db=db, config=cfg)
    return bundler.build_bundles(days=days, rescan=True, home=fake_home, repo_root=fake_repo)


# ── Criterion 1: Canonical JCS day_root determinism & safe float handling ─────


def test_p0_01_jcs_day_root_determinism_and_safe_floats() -> None:
    day = "2026-12-20"
    ev_1_a = {
        "event_id": "ev-001",
        "title": "Alpha commit",
        "score": 1.25,
        "curation": "normal",
        "metadata": {"z": 1, "a": 2},
    }
    ev_1_b = {
        "metadata": {"a": 2, "z": 1},
        "curation": "star",  # excluded by event_digest
        "score": 1.25,
        "title": "Alpha commit",
        "event_id": "ev-001",
    }
    ev_2_a = {"event_id": "ev-002", "title": "Beta note", "tags": ["x", "y"]}
    ev_2_b = {"tags": ["x", "y"], "title": "Beta note", "event_id": "ev-002"}

    filt_1 = {"event_id": "ev-f1", "drop_reason": "noise", "a": 1, "b": 2}
    filt_2 = {"event_id": "ev-f2", "drop_reason": "noise", "b": 2, "a": 1}

    root_a = day_root(
        day,
        {"A": [ev_1_a, ev_2_a], "B": [], "C": []},
        {"ev-001": "star", "ev-002": "normal"},
        [filt_1, filt_2],
    )
    root_b = day_root(
        day,
        {"C": [], "B": [], "A": [ev_2_b, ev_1_b]},
        {"ev-002": "normal", "ev-001": "star"},
        [dict(reversed(list(filt_2.items()))), dict(reversed(list(filt_1.items())))],
    )

    assert len(root_a) == 64
    assert root_a == root_b

    # Content or curation map mutation must alter day_root.
    ev_1_mut = {**ev_1_a, "title": "Alpha commit modified"}
    assert (
        day_root(day, {"A": [ev_1_mut, ev_2_a], "B": [], "C": []}, {"ev-001": "star"}, [filt_1, filt_2])
        != root_a
    )
    assert (
        day_root(day, {"A": [ev_1_a, ev_2_a], "B": [], "C": []}, {"ev-001": "exclude"}, [filt_1, filt_2])
        != root_a
    )

    # Safe float, non-finite, -0.0, huge int, Decimal, Path, bytes, set, bool vs int handling.
    exotic = {
        "nan": float("nan"),
        "pos_inf": float("inf"),
        "neg_inf": float("-inf"),
        "neg_zero": -0.0,
        "huge_int": 9_007_199_254_740_992,
        "dec_finite": Decimal("3.5"),
        "dec_nan": Decimal("NaN"),
        "path": Path("/tmp/fictional/file.json"),
        "raw": b"\x0a\x0b",
        "tags": {"b", "a"},
        "flag_true": True,
        "num_one": 1,
    }
    raw_bytes = canonical_bytes(exotic)
    parsed = json.loads(raw_bytes.decode("utf-8"))
    assert parsed["nan"] == "NaN"
    assert parsed["pos_inf"] == "Infinity"
    assert parsed["neg_inf"] == "-Infinity"
    assert parsed["neg_zero"] == 0
    assert parsed["huge_int"] == "9007199254740992"
    assert parsed["dec_nan"] == "NaN"
    assert parsed["raw"] == "0a0b"
    assert parsed["tags"] == ["a", "b"]
    assert parsed["flag_true"] is True
    assert parsed["num_one"] == 1
    assert digest({"x": -0.0}) == digest({"x": 0})
    assert digest({"x": True}) != digest({"x": 1})

    # day_root succeeds on events containing special floats.
    float_ev = {"event_id": "ev-float", "metrics": {"a": float("nan"), "b": float("inf"), "z": -0.0}}
    float_ev_alt = {"event_id": "ev-float", "metrics": {"z": 0, "b": float("inf"), "a": float("nan")}}
    assert day_root(day, {"A": [float_ev]}, {}, []) == day_root(day, {"A": [float_ev_alt]}, {}, [])

    # folio_digest ignores transient presentation/ledger keys.
    base_folio = _make_folio_payload(day, evidence_ids=["ev-001"])
    enriched_folio = {
        **base_folio,
        "ledgerState": "sealed",
        "evidence": {"coverage": 1.0},
        "headRev": "a" * 64,
    }
    assert folio_digest(base_folio) == folio_digest(enriched_folio)


# ── Criterion 2: Rescanning unchanged bundle 10x creates 0 new revisions/entries ─


def test_p0_02_rescan_unchanged_bundle_ten_times_is_idempotent(
    isolated_home: Path,
    temp_db: TacitDB,
    tmp_path: Path,
) -> None:
    cfg = _make_config(git="off", seal_after_days=2)
    save_config(cfg)
    day = _past_day(3)
    ev = _make_event("ev-idem-001", day, title="Stable benchmark event")
    _build_bundle_for_day(temp_db, cfg, tmp_path, [ev], days=7)

    chain = LedgerChain(isolated_home / "ledger")
    revs_initial = temp_db.get_bundle_revisions(day)
    chain_initial = chain.read_entries()
    assert len(revs_initial) == 1
    assert revs_initial[0]["op"] == "seal"
    assert revs_initial[0]["state"] == "sealed"
    assert len(chain_initial) == 1

    bundler = SubstrateBundler(db=temp_db, config=cfg)
    fake_home = tmp_path / "fake_home"
    fake_repo = tmp_path / "fake_repo"
    for _ in range(10):
        bundler.build_bundles(days=7, rescan=True, home=fake_home, repo_root=fake_repo)

    assert len(temp_db.get_bundle_revisions(day)) == len(revs_initial)
    assert len(chain.read_entries()) == len(chain_initial)
    assert chain.verify_chain() == []


# ── Criterion 3: Sealing past day + late event amend keeps prior revision ─────


def test_p0_03_seal_past_day_then_late_event_amends_and_preserves_history(
    isolated_home: Path,
    temp_db: TacitDB,
    tmp_path: Path,
) -> None:
    cfg = _make_config(git="off", seal_after_days=2)
    save_config(cfg)
    past_day = _past_day(4)
    recent_day = _past_day(1)

    ev_past = _make_event("ev-seal-001", past_day, title="Initial sealed event")
    ev_recent = _make_event("ev-recent-001", recent_day, title="Recent settling event")
    _build_bundle_for_day(temp_db, cfg, tmp_path, [ev_past, ev_recent], days=7)

    # Confirm boundary: past day sealed, recent day (age 1 < 2) remains settling.
    assert temp_db.get_latest_bundle_revision(recent_day)["state"] == "settling"
    sealed_rev = temp_db.get_latest_bundle_revision(past_day)
    assert sealed_rev is not None
    assert sealed_rev["op"] == "seal"
    assert sealed_rev["state"] == "sealed"
    seal_rev_id = sealed_rev["rev_id"]

    # Calling seal_due_days explicitly on the settling day with today shifted +2 days seals it;
    # on current today it leaves recent_day unsealed and does not re-seal past_day.
    today_str = datetime.now(_TZ).date().isoformat()
    assert seal_due_days(temp_db, cfg=cfg.ledger, today=today_str) == []

    # Inject a late event into the already-sealed past day and refresh.
    late_ev = _make_event(
        "ev-seal-late-002",
        past_day,
        title="Late arriving proof",
        excerpt="Follow-up verification artifact ingested after initial seal.",
        hour=18,
    )
    temp_db.upsert_events([late_ev])
    bundler = SubstrateBundler(db=temp_db, config=cfg)
    bundler.refresh_single_day_bundle(past_day)

    revs = temp_db.get_bundle_revisions(past_day)
    assert len(revs) == 2
    newest, previous = revs[0], revs[1]
    assert newest["op"] == "amend"
    assert newest["state"] == "amended"
    assert newest["parent_rev"] == seal_rev_id
    assert newest["diff"]["prior_root"] == seal_rev_id
    assert newest["diff"]["added"] == 1

    # Previous revision remains fully queryable.
    assert previous["rev_id"] == seal_rev_id
    assert previous["op"] == "seal"
    assert previous["state"] == "sealed"
    prev_digests = temp_db.get_event_digests(seal_rev_id)
    assert {r["event_id"] for r in prev_digests} == {"ev-seal-001"}

    # Chain records seal then amend with intact hash links.
    chain = LedgerChain(isolated_home / "ledger")
    entries = chain.read_entries()
    assert len(entries) == 2
    assert entries[0]["op"] == "seal"
    assert entries[0]["root"] == seal_rev_id
    assert entries[1]["op"] == "amend"
    assert entries[1]["root"] == newest["rev_id"]
    assert entries[1]["prior_root"] == seal_rev_id
    assert entries[1]["prev"] == entries[0]["entry_hash"]
    assert chain.verify_chain() == []

    report = verify_ledger(temp_db, day=past_day, deep=True, cfg=cfg.ledger)
    assert report["ok"] is True


# ── Criterion 4: Manual edit, folio_revisions detail/diff, and restore ────────


def test_p0_04_manual_edit_and_restore_folio_revision(
    isolated_home: Path,
    temp_db: TacitDB,
    tmp_path: Path,
) -> None:
    cfg = _make_config(git="off", seal_after_days=2)
    save_config(cfg)
    day = _past_day(3)
    ev = _make_event("ev-fol-001", day)
    _build_bundle_for_day(temp_db, cfg, tmp_path, [ev], days=7)

    ai_payload = _make_folio_payload(
        day,
        evidence_ids=["ev-fol-001"],
        headline="AI初版索引优化结论",
        tile_title="AI初版标题",
    )
    transport, _seen = _make_mock_transport([ai_payload])
    compiler = FolioLLMCompiler(db=temp_db, config=cfg, transport=transport)
    ai_folio = asyncio.run(compiler.compile_day(day, force=True))
    ai_rev_id = ai_folio.headRev
    assert ai_rev_id
    assert ai_folio.userEdited is False

    # Apply a manual edit.
    edited_payload = ai_folio.model_dump()
    edited_payload["headline"] = "人工修订后的最终标题"
    edited_payload["tiles"][0]["title"] = "人工修订卡片"
    manual_folio = compiler.save_manual_folio(day, edited_payload)
    edit_rev_id = manual_folio.headRev
    assert manual_folio.userEdited is True
    assert edit_rev_id != ai_rev_id

    revs = get_folio_revisions(temp_db, day)
    assert len(revs) == 2
    assert revs[0]["rev_id"] == edit_rev_id
    assert revs[0]["op"] == "manual_edit"
    assert revs[0]["author_kind"] == "user"
    assert revs[0]["parent_rev"] == ai_rev_id
    assert revs[0]["is_head"] is True
    assert revs[1]["rev_id"] == ai_rev_id
    assert revs[1]["op"] == "compile"
    assert revs[1]["author_kind"] == "model"
    assert revs[1]["is_head"] is False

    # Both revision details are readable from ObjectStore and show concrete diffable content.
    ai_detail = get_folio_revision_detail(temp_db, day, ai_rev_id)
    edit_detail = get_folio_revision_detail(temp_db, day, edit_rev_id)
    assert ai_detail is not None and ai_detail["object_present"] is True
    assert edit_detail is not None and edit_detail["object_present"] is True
    assert ai_detail["folio"]["headline"] == "AI初版索引优化结论"
    assert edit_detail["folio"]["headline"] == "人工修订后的最终标题"
    assert ai_detail["folio"]["tiles"][0]["title"] != edit_detail["folio"]["tiles"][0]["title"]

    # Restore AI revision; note production record_folio_revision deduplicates by content-addressed
    # folio_digest(rev_id), so head_rev flips back to ai_rev_id while manual_edit remains preserved.
    restored = restore_folio_revision(temp_db, day, ai_rev_id, cfg=cfg.ledger)
    assert restored["restored_from"] == ai_rev_id
    assert restored["folio"]["userEdited"] is False
    assert restored["folio"]["headline"] == "AI初版索引优化结论"

    current = temp_db.get_folio_v2(day)
    assert current is not None
    assert current["userEdited"] is False
    assert current["headline"] == "AI初版索引优化结论"
    assert current["headRev"] == restored["rev_id"]

    revs_after = get_folio_revisions(temp_db, day)
    rev_ids_after = {r["rev_id"] for r in revs_after}
    assert {ai_rev_id, edit_rev_id}.issubset(rev_ids_after)
    by_id = {r["rev_id"]: r for r in revs_after}
    assert by_id[restored["rev_id"]]["is_head"] is True
    assert by_id[edit_rev_id]["is_head"] is False

    # Sealed day ledger chain records the folio transitions cleanly.
    chain = LedgerChain(isolated_home / "ledger")
    folio_entries = [e for e in chain.read_entries() if e["op"] == "folio" and e["day"] == day]
    assert len(folio_entries) >= 2
    assert folio_entries[-1]["folio_head"] == restored["rev_id"]
    assert chain.verify_chain() == []


# ── Criterion 5: validate_evidence & compile_day repair retry on low coverage ─


def test_p0_05_validate_evidence_and_compile_day_repair_retry(
    isolated_home: Path,
    temp_db: TacitDB,
    tmp_path: Path,
) -> None:
    # Unit check: validate_evidence strips fabricated IDs and reports invalid_total & coverage.
    sample_folio = _make_folio_payload(
        "2026-12-20",
        evidence_ids=["ev-valid-1", "ev-fake-999", "ev-valid-1", "  "],
        tile_id="t-1",
    )
    sample_folio["tiles"].append(
        {
            **sample_folio["tiles"][0],
            "id": "t-2",
            "evidenceIds": ["ev-fake-888"],
        }
    )
    report = validate_evidence(sample_folio, {"ev-valid-1"})
    assert report["invalid_total"] == 3  # ev-fake-999, blank, ev-fake-888
    assert report["coverage"] == 0.5
    assert report["tiles"]["t-1"] == {"valid": 1, "invalid": 2}
    assert report["tiles"]["t-2"] == {"valid": 0, "invalid": 1}
    assert sample_folio["tiles"][0]["evidenceIds"] == ["ev-valid-1"]
    assert sample_folio["tiles"][1]["evidenceIds"] == []

    # Integration check: compile_day triggers repair retry when attempt 0 coverage < min_evidence_coverage.
    cfg = _make_config(git="off", seal_after_days=2, min_evidence_coverage=0.6)
    save_config(cfg)
    day = _past_day(3)
    ev = _make_event("ev-real-001", day)
    _build_bundle_for_day(temp_db, cfg, tmp_path, [ev], days=7)

    attempt_0 = _make_folio_payload(day, evidence_ids=["ev-fabricated-999"], tile_id="d-tile-1")
    attempt_1 = _make_folio_payload(day, evidence_ids=["ev-real-001"], tile_id="d-tile-1")
    transport, requests_seen = _make_mock_transport([attempt_0, attempt_1])

    compiler = FolioLLMCompiler(db=temp_db, config=cfg, transport=transport)
    folio = asyncio.run(compiler.compile_day(day, force=True))

    assert len(requests_seen) == 2
    retry_user_msg = requests_seen[1]["messages"][1]["content"]
    assert "d-tile-1" in retry_user_msg
    assert "evidenceIds" in retry_user_msg
    assert folio.tiles[0].evidenceIds == ["ev-real-001"]
    assert folio.evidence["invalid_total"] == 0
    assert folio.evidence["coverage"] == 1.0


# ── Criterion 6: incinerate_days_v2 deletes objects, digests, writes tombstone ─


def test_p0_06_incinerate_days_v2_purges_objects_and_passes_verify(
    isolated_home: Path,
    temp_db: TacitDB,
    tmp_path: Path,
) -> None:
    cfg = _make_config(git="off", seal_after_days=2)
    save_config(cfg)
    purge_day = _past_day(4)
    keep_day = _past_day(3)

    ev_purge = _make_event("ev-purge-001", purge_day, title="Ephemeral day event")
    ev_keep = _make_event("ev-keep-001", keep_day, title="Retained day event")
    _build_bundle_for_day(temp_db, cfg, tmp_path, [ev_purge, ev_keep], days=7)

    purge_bundle_rev = temp_db.get_latest_bundle_revision(purge_day)
    assert purge_bundle_rev is not None
    purge_rev_id = purge_bundle_rev["rev_id"]

    # Compile a folio for purge_day so its folio object is also stored in ObjectStore.
    transport, _seen = _make_mock_transport(
        [_make_folio_payload(purge_day, evidence_ids=["ev-purge-001"])]
    )
    compiler = FolioLLMCompiler(db=temp_db, config=cfg, transport=transport)
    purge_folio = asyncio.run(compiler.compile_day(purge_day, force=True))

    store = ObjectStore(isolated_home / "objects")
    ev_digests_before = temp_db.get_event_digests(purge_rev_id)
    assert len(ev_digests_before) == 1
    ev_obj_digest = ev_digests_before[0]["digest"]
    folio_obj_digest = purge_folio.headRev
    assert store.exists(ev_obj_digest) is True
    assert store.exists(folio_obj_digest) is True

    inc_res = temp_db.incinerate_days_v2(purge_day, purge_day)
    assert inc_res["purged_days"] == 1
    assert inc_res["objects_deleted"] >= 2
    assert store.exists(ev_obj_digest) is False
    assert store.exists(folio_obj_digest) is False
    assert temp_db.get_event_digests(purge_rev_id) == []
    assert temp_db.get_events_for_day(purge_day) == []
    assert temp_db.get_folio_v2(purge_day) is None
    assert temp_db.get_substrate_bundle(purge_day) is None
    assert not (isolated_home / "bundles" / purge_day).exists()
    assert not (isolated_home / "folios" / f"{purge_day}.json").exists()

    # Tombstone revision & ledger chain entry recorded.
    tombstone_rev = temp_db.get_latest_bundle_revision(purge_day)
    assert tombstone_rev is not None
    assert tombstone_rev["op"] == "purge"
    assert tombstone_rev["state"] == "purged"
    assert tombstone_rev["parent_rev"] == purge_rev_id

    chain = LedgerChain(isolated_home / "ledger")
    purge_entry = chain.get_day_entry(purge_day)
    assert purge_entry is not None
    assert purge_entry["op"] == "purge"
    assert purge_entry["root"] == ""
    assert purge_entry["folio_head"] == ""
    assert purge_entry["prior_root"] == purge_rev_id
    manifest = chain.read_day_manifest(purge_day)
    assert manifest is not None
    assert manifest["state"] == "purged"
    assert manifest["op"] == "purge"

    # Full verification succeeds and reports the incinerated day as purged.
    verify_res = verify_ledger(temp_db, verify_all=True, deep=True, cfg=cfg.ledger)
    assert verify_res["ok"] is True
    by_day = {d["day"]: d for d in verify_res["days"]}
    assert by_day[purge_day]["purged"] is True
    assert by_day[purge_day]["state"] == "purged"
    assert by_day[purge_day]["ok"] is True
    assert by_day[keep_day]["purged"] is False
    assert by_day[keep_day]["state"] == "sealed"
    assert by_day[keep_day]["ok"] is True


# ── Criterion 7: Tampering proofs.json or ObjectStore fails verify_ledger ────


def test_p0_07_tamper_detection_bundle_proofs_and_object_store(
    isolated_home: Path,
    temp_db: TacitDB,
    tmp_path: Path,
) -> None:
    cfg = _make_config(git="off", seal_after_days=2)
    save_config(cfg)
    day = _past_day(3)
    ev = _make_event("ev-tamper-001", day, title="Immutable sealed proof")
    _build_bundle_for_day(temp_db, cfg, tmp_path, [ev], days=7)

    assert verify_ledger(temp_db, day=day, deep=True, cfg=cfg.ledger)["ok"] is True

    # Tamper a single byte in bundles/<day>/proofs.json.
    proofs_path = isolated_home / "bundles" / day / "proofs.json"
    orig_proofs = proofs_path.read_bytes()
    assert b"Immutable" in orig_proofs
    proofs_path.write_bytes(orig_proofs.replace(b"Immutable", b"Jmmutable", 1))

    res_bundle_tamper = verify_ledger(temp_db, day=day, deep=False, cfg=cfg.ledger)
    assert res_bundle_tamper["ok"] is False
    assert any(
        err["day"] == day and err["code"] == "day_root_mismatch"
        for err in res_bundle_tamper["errors"]
    )
    day_report = next(d for d in res_bundle_tamper["days"] if d["day"] == day)
    assert day_report["ok"] is False

    # Restore proofs.json and tamper an ObjectStore file instead.
    proofs_path.write_bytes(orig_proofs)
    assert verify_ledger(temp_db, day=day, deep=True, cfg=cfg.ledger)["ok"] is True

    rev_id = temp_db.get_latest_bundle_revision(day)["rev_id"]
    ev_digest = temp_db.get_event_digests(rev_id)[0]["digest"]
    store = ObjectStore(isolated_home / "objects")
    obj_path = store.path_for(ev_digest)
    orig_obj = obj_path.read_bytes()
    assert b"Immutable" in orig_obj
    obj_path.write_bytes(orig_obj.replace(b"Immutable", b"Jmmutable", 1))

    assert verify_ledger(temp_db, day=day, deep=False, cfg=cfg.ledger)["ok"] is True
    res_deep_tamper = verify_ledger(temp_db, day=day, deep=True, cfg=cfg.ledger)
    assert res_deep_tamper["ok"] is False
    assert any(
        err["day"] == day and err["code"] == "object_corrupt_or_missing"
        for err in res_deep_tamper["errors"]
    )
    deep_day_report = next(d for d in res_deep_tamper["days"] if d["day"] == day)
    assert deep_day_report["ok"] is False


# ── Criterion 8: Legacy v2.4 DB migration -> v4, backup, cache hit, CJK FTS ──


def test_p0_08_legacy_v24_migration_idempotent_backup_cache_hit_and_trigram_fts(
    isolated_home: Path,
) -> None:
    db_path = isolated_home / "tacit.db"
    legacy_day = "2026-12-20"
    legacy_sha = "abc123legacysha256"
    legacy_folio = _make_folio_payload(
        legacy_day,
        evidence_ids=["ev-leg-001"],
        headline="异步落盘吞吐翻倍",
        tile_title="落盘流水线",
        summary="采用批量刷盘与双缓冲队列实现异步落盘吞吐翻倍。",
        tacit_law="将磁盘同步与计算热路径解耦可显著降低尾延迟。",
    )
    legacy_folio["bundleSha256"] = legacy_sha
    legacy_folio["compiledModel"] = "legacy-model"
    legacy_folio["compiledProvider"] = "openai_compatible"
    legacy_folio["compiledAt"] = "2026-12-20T22:00:00Z"

    legacy_manifest = {
        "schema": "TacitBundleV2",
        "day": legacy_day,
        "bundle_sha256": legacy_sha,
        "tier_a_count": 1,
        "tier_b_count": 0,
        "tier_c_count": 0,
        "filtered_count": 0,
        "projects": ["project-alpha"],
        "flow_minutes": 80,
    }
    legacy_bundle_dir = isolated_home / "bundles" / legacy_day
    legacy_bundle_dir.mkdir(parents=True, exist_ok=True)
    (legacy_bundle_dir / "manifest.json").write_text(
        json.dumps(legacy_manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Create a pure v2.4 SQLite database (no user_version, unicode61 FTS, no ledger/knowledge tables).
    raw_conn = sqlite3.connect(str(db_path))
    try:
        raw_conn.executescript(SCHEMA_SQL)
        raw_conn.execute(
            """
            INSERT INTO trace_events (
                event_id, source, kind, occurred_at, day, thread_id, project, cwd,
                title, role, excerpt, source_ref, time_basis, is_error, truncated, metadata_json
            ) VALUES (?, 'ingest', 'experiment_result', ?, ?, 'th-leg', 'project-alpha', '/tmp/fictional',
                      ?, 'observation', ?, 'fictional://legacy/1', 'event_timestamp', 0, 0, '{}')
            """,
            (
                "ev-leg-001",
                f"{legacy_day}T10:00:00+08:00",
                legacy_day,
                "向量检索优化方案上线",
                "完成分片压缩与并发预取，修复分片压缩超时问题。",
            ),
        )
        raw_conn.execute(
            "INSERT INTO trace_events_fts (event_id, title, project, excerpt, source_ref) VALUES (?, ?, ?, ?, ?)",
            (
                "ev-leg-001",
                "向量检索优化方案上线",
                "project-alpha",
                "完成分片压缩与并发预取，修复分片压缩超时问题。",
                "fictional://legacy/1",
            ),
        )
        raw_conn.execute(
            "INSERT INTO substrate_bundles (day, bundle_sha256, manifest_json, updated_at) VALUES (?, ?, ?, ?)",
            (legacy_day, legacy_sha, json.dumps(legacy_manifest, ensure_ascii=False), "2026-12-20T21:00:00Z"),
        )
        raw_conn.execute(
            "INSERT INTO folios_v2 (day, bundle_sha256, model, provider, folio_json, compiled_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                legacy_day,
                legacy_sha,
                "legacy-model",
                "openai_compatible",
                json.dumps(legacy_folio, ensure_ascii=False),
                "2026-12-20T22:00:00Z",
            ),
        )
        raw_conn.execute(
            "INSERT INTO folios_v2_fts (day, headline, day_thesis, day_overview, tiles_text, tracks_text) VALUES (?, ?, ?, ?, ?, ?)",
            (legacy_day, "异步落盘吞吐翻倍", legacy_folio["dayThesis"], legacy_folio["dayOverview"], "落盘流水线", "INFRA"),
        )
        raw_conn.execute(
            "INSERT INTO taste_rules (rule_id, kind, rule_text, source_proposal_id, weight, active, created_at) VALUES (?, ?, ?, '', 1.0, 1, ?)",
            ("rule-leg-1", "prefer", "Keep metrics verbatim", "2026-12-20T20:00:00Z"),
        )
        raw_conn.commit()

        assert raw_conn.execute("PRAGMA user_version").fetchone()[0] == 0
        fts_sql = raw_conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='trace_events_fts'"
        ).fetchone()[0]
        assert "unicode61" in fts_sql.lower()
        assert (
            raw_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('bundle_revisions','knowledge_items')"
            ).fetchall()
            == []
        )
        folio_cols = {r[1] for r in raw_conn.execute("PRAGMA table_info(folios_v2)").fetchall()}
        assert "head_rev" not in folio_cols
    finally:
        raw_conn.close()

    # Open with TacitDB -> triggers automatic backup + migration to schema v4.
    db = TacitDB(db_path)
    backups = sorted(isolated_home.glob("tacit.db.bak-v0-*"))
    assert len(backups) == 1
    assert backups[0].stat().st_size > 0
    bak_conn = sqlite3.connect(str(backups[0]))
    try:
        assert bak_conn.execute("PRAGMA user_version").fetchone()[0] == 0
    finally:
        bak_conn.close()

    with db._conn() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION == 4
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {
            "bundle_revisions",
            "event_digests",
            "folio_revisions",
            "knowledge_items",
            "knowledge_fts",
            "knowledge_log",
            "injection_log",
            "shipped_skills",
            "metrics_daily",
        }.issubset(tables)
        for fts_tbl in ("trace_events_fts", "folios_v2_fts", "knowledge_fts"):
            sql_def = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (fts_tbl,)
            ).fetchone()[0]
            assert "trigram" in sql_def.lower()

        # Verify direct trigram MATCH finds mid-sentence Chinese substrings.
        ev_match = conn.execute(
            "SELECT event_id FROM trace_events_fts WHERE trace_events_fts MATCH ?",
            ('"检索优化方"',),
        ).fetchall()
        assert [r[0] for r in ev_match] == ["ev-leg-001"]
        fol_match = conn.execute(
            "SELECT day FROM folios_v2_fts WHERE folios_v2_fts MATCH ?",
            ('"落盘吞吐翻"',),
        ).fetchall()
        assert [r[0] for r in fol_match] == [legacy_day]

    # Public search helpers also return the Chinese substring matches.
    assert any(h.id == "ev-leg-001" for h in db.search_fts("检索优化方"))
    assert any(h["day"] == legacy_day for h in db.search_folios_v2(query="落盘吞吐翻"))

    # Backfilled revisions & head_rev exist.
    b_revs_1 = db.get_bundle_revisions(legacy_day)
    f_revs_1 = db.get_folio_revisions_rows(legacy_day)
    assert len(b_revs_1) == 1
    assert len(f_revs_1) == 1
    migrated_folio = db.get_folio_v2(legacy_day)
    assert migrated_folio is not None and migrated_folio["headRev"] == f_revs_1[0]["rev_id"]

    # Re-opening / re-running init_schema is strictly idempotent.
    db2 = TacitDB(db_path)
    db2.init_schema()
    assert len(db2.get_bundle_revisions(legacy_day)) == 1
    assert len(db2.get_folio_revisions_rows(legacy_day)) == 1
    assert len(list(isolated_home.glob("tacit.db.bak-v0-*"))) == 1
    with db2._conn() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4

    # Existing legacy folio remains a cache hit (no LLM recompilation triggered).
    def fail_handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("LLM transport must not be called on legacy folio cache hit")

    cfg = _make_config(git="off", seal_after_days=2)
    save_config(cfg)
    compiler = FolioLLMCompiler(db=db2, config=cfg, transport=httpx.MockTransport(fail_handler))
    cached_res = asyncio.run(compiler.compile_day(legacy_day, force=False))
    assert cached_res.id == legacy_day
    assert cached_res.headline == "异步落盘吞吐翻倍"


# ── Criterion 9: create_backup + restore_backup round-trip verification ──────


def test_p0_09_backup_and_restore_round_trip_passes_verification(
    isolated_home: Path,
    temp_db: TacitDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_config(git="auto", seal_after_days=2)
    save_config(cfg)
    day = _past_day(3)
    ev = _make_event("ev-bkp-001", day, title="Backup round-trip proof")
    _build_bundle_for_day(temp_db, cfg, tmp_path, [ev], days=7)

    transport, _seen = _make_mock_transport(
        [_make_folio_payload(day, evidence_ids=["ev-bkp-001"], headline="备份恢复核验通过")]
    )
    compiler = FolioLLMCompiler(db=temp_db, config=cfg, transport=transport)
    orig_folio = asyncio.run(compiler.compile_day(day, force=True))

    assert verify_ledger(temp_db, verify_all=True, deep=True, cfg=cfg.ledger)["ok"] is True

    archive_path = tmp_path / "backups" / "tacit-backup.tar.gz"
    backup_res = create_backup(archive_path, tacit_home=isolated_home)
    assert backup_res["ok"] is True
    assert archive_path.is_file()
    assert archive_path.stat().st_size > 0
    assert (archive_path.stat().st_mode & 0o777) == 0o600
    for item in ("tacit.db", "config.json", "objects", "bundles", "folios", "ledger"):
        assert item in backup_res["items"]

    restore_home = tmp_path / "restored_tacit"
    restore_res = restore_backup(archive_path, tacit_home=restore_home)
    assert restore_res["ok"] is True
    assert restore_res["files_restored"] > 0
    assert restore_res["verify"]["ok"] is True
    assert restore_res["verify"]["checked_days"] >= 1

    monkeypatch.setenv("TACIT_HOME", str(restore_home))
    restored_db = TacitDB(restore_home / "tacit.db")
    deep_verify = verify_ledger(restored_db, verify_all=True, deep=True, cfg=cfg.ledger)
    assert deep_verify["ok"] is True
    restored_folio = restored_db.get_folio_v2(day)
    assert restored_folio is not None
    assert restored_folio["headline"] == "备份恢复核验通过"
    assert restored_folio["headRev"] == orig_folio.headRev
    assert ObjectStore(restore_home / "objects").verify_digest(orig_folio.headRev) is True
