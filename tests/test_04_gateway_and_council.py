"""Comprehensive async tests for council packs, verifier, taste memory, gateways, and pipeline."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

import pytest

from tacit.core.config import GatewayConfig, TacitConfig
from tacit.core.db import TacitDB
from tacit.core.schemas import (
    DeadEndBranch,
    IntentEpisode,
    ProposalCard,
    ScoreBreakdown,
    TasteRule,
    TraceEvent,
)
from tacit.council.gateway import (
    PAYLOAD_END_TAG,
    PAYLOAD_START_TAG,
    OfflineStructuralGateway,
    OpenAICompatibleGateway,
    create_gateway,
    extract_json_block,
)
from tacit.council.packs import get_pack, list_packs, save_custom_pack
from tacit.council.pipeline import CouncilPipeline
from tacit.council.taste_memory import (
    create_rule_from_dismiss,
    evaluate_taste_penalties,
    format_taste_constitution,
)
from tacit.council.verifier import verify_proposal_grounding


# ── Helpers: Local Loopback Mock OpenAI-Compatible HTTP Server ───────────────


@dataclass
class RecordedRequest:
    method: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any]
    payload: dict[str, Any] = field(default_factory=dict)


MockHandler = Callable[
    [RecordedRequest, int],
    Awaitable[tuple[int, dict[str, Any], dict[str, str]]],
]


def _extract_embedded_payload(body: dict[str, Any]) -> dict[str, Any]:
    messages = body.get("messages") or []
    user_text = ""
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            user_text = str(msg.get("content") or "")
            break
    if PAYLOAD_START_TAG in user_text and PAYLOAD_END_TAG in user_text:
        start = user_text.index(PAYLOAD_START_TAG) + len(PAYLOAD_START_TAG)
        end = user_text.index(PAYLOAD_END_TAG, start)
        try:
            parsed = json.loads(user_text[start:end].strip())
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {}
    return {}


class MockOpenAIServer:
    """Minimal real loopback HTTP/1.1 mock for /v1/chat/completions."""

    def __init__(self, handler: MockHandler) -> None:
        self._handler = handler
        self._server: asyncio.AbstractServer | None = None
        self.base_url: str = ""
        self.requests: list[RecordedRequest] = []
        self.in_flight: int = 0
        self.max_in_flight: int = 0
        self.total_prompt_tokens: int = 0
        self.total_completion_tokens: int = 0
        self.total_tokens: int = 0
        self._counter: int = 0

    async def __aenter__(self) -> "MockOpenAIServer":
        self._server = await asyncio.start_server(self._handle_conn, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        host, port = sock.getsockname()[:2]
        self.base_url = f"http://{host}:{port}/v1"
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle_conn(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            header_bytes = await reader.readuntil(b"\r\n\r\n")
            header_text = header_bytes[:-4].decode("latin-1")
            lines = header_text.split("\r\n")
            request_line = lines[0].split(" ", 2)
            method, path = request_line[0], request_line[1]

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            content_length = int(headers.get("content-length", "0"))
            raw_body = await reader.readexactly(content_length) if content_length > 0 else b""
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}

            rec = RecordedRequest(
                method=method,
                path=path,
                headers=headers,
                body=body,
                payload=_extract_embedded_payload(body),
            )
            self._counter += 1
            idx = self._counter
            self.requests.append(rec)

            self.in_flight += 1
            if self.in_flight > self.max_in_flight:
                self.max_in_flight = self.in_flight
            try:
                status, resp_body, extra_headers = await self._handler(rec, idx)
            finally:
                self.in_flight -= 1

            if status == 200 and isinstance(resp_body, dict):
                usage = resp_body.get("usage") or {}
                p_tok = int(usage.get("prompt_tokens") or 0)
                c_tok = int(usage.get("completion_tokens") or 0)
                t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))
                self.total_prompt_tokens += p_tok
                self.total_completion_tokens += c_tok
                self.total_tokens += t_tok

            payload_bytes = json.dumps(resp_body, ensure_ascii=False).encode("utf-8")
            reason = {
                200: "OK",
                400: "Bad Request",
                401: "Unauthorized",
                422: "Unprocessable Entity",
                429: "Too Many Requests",
                500: "Internal Server Error",
            }.get(status, "Status")

            resp_headers = [
                f"HTTP/1.1 {status} {reason}",
                "Content-Type: application/json; charset=utf-8",
                f"Content-Length: {len(payload_bytes)}",
                "Connection: close",
            ]
            for hk, hv in extra_headers.items():
                resp_headers.append(f"{hk}: {hv}")
            writer.write(("\r\n".join(resp_headers) + "\r\n\r\n").encode("latin-1") + payload_bytes)
            await writer.drain()
        except Exception as exc:  # pragma: no cover - defensive test server guard
            err_bytes = json.dumps({"error": str(exc)}).encode("utf-8")
            writer.write(
                (
                    f"HTTP/1.1 500 Internal Server Error\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(err_bytes)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1")
                + err_bytes
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


def _chat_completion(
    content_obj: Any,
    *,
    model: str = "mock-gpt",
    prompt_tokens: int = 100,
    completion_tokens: int = 40,
    include_reasoning: bool = False,
) -> dict[str, Any]:
    content_str = (
        content_obj if isinstance(content_obj, str) else json.dumps(content_obj, ensure_ascii=False)
    )
    message: dict[str, Any] = {"role": "assistant", "content": content_str}
    if include_reasoning:
        message["reasoning_content"] = "HIDDEN_REASONING_MUST_NOT_LEAK"
        message["thinking"] = "HIDDEN_THINKING_MUST_NOT_LEAK"
    return {
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _seed_grounded_workspace(db: TacitDB, tz_name: str = "Asia/Shanghai") -> tuple[list[TraceEvent], list[IntentEpisode]]:
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    t1 = (now_local - timedelta(hours=4)).astimezone(timezone.utc)
    t2 = (now_local - timedelta(hours=3, minutes=30)).astimezone(timezone.utc)
    t3 = (now_local - timedelta(hours=3)).astimezone(timezone.utc)
    t4 = (now_local - timedelta(hours=2)).astimezone(timezone.utc)
    day = (now_local - timedelta(hours=3)).strftime("%Y-%m-%d")

    events = [
        TraceEvent(
            event_id="ev_fail_sqlite_lock",
            source="codex",
            kind="tool_failure",
            occurred_at=t1.isoformat(),
            day=day,
            project="tacit-engine",
            title="SQLite WAL lock timeout",
            excerpt="OperationalError: database is locked when concurrent workers wrote without busy_timeout.",
            source_ref="session://codex/001#L12",
            is_error=True,
        ),
        TraceEvent(
            event_id="ev_dead_end_pool",
            source="claude_code",
            kind="tool_failure",
            occurred_at=t2.isoformat(),
            day=day,
            project="tacit-engine",
            title="Naive connection pool retry failed",
            excerpt="Retrying writes with larger pool still deadlocked under BEGIN DEFERRED lock upgrades.",
            source_ref="session://claude/002#L44",
            is_error=True,
        ),
        TraceEvent(
            event_id="ev_fix_busy_timeout",
            source="git",
            kind="git_commit",
            occurred_at=t3.isoformat(),
            day=day,
            project="tacit-engine",
            title="feat: enable WAL + busy_timeout=10000 + RLock",
            excerpt="Commit abc1234 added PRAGMA busy_timeout=10000 and serialized writers cleanly.",
            source_ref="git://tacit-engine/abc1234",
            is_error=False,
        ),
        TraceEvent(
            event_id="ev_verify_zero_lock",
            source="harbor",
            kind="experiment_result",
            occurred_at=t4.isoformat(),
            day=day,
            project="tacit-engine",
            title="Stress test passed",
            excerpt="500 parallel async writers finished with zero OperationalError timeouts in 2.4s.",
            source_ref="bench://harbor/run-88",
            is_error=False,
        ),
    ]
    db.upsert_events(events)

    episodes = [
        IntentEpisode(
            episode_id="ep_sqlite_wal_01",
            day=day,
            project="tacit-engine",
            title="消除 SQLite 并发写锁超时",
            started_at=t1.isoformat(),
            ended_at=t4.isoformat(),
            duration_minutes=120,
            sources=["codex", "claude_code", "git", "harbor"],
            anomaly_trigger="并发写入触发 OperationalError: database is locked",
            dead_ends=[
                DeadEndBranch(
                    hypothesis="扩大连接池并发并增加简单重试即可化解锁竞争",
                    failure_signal="DEFERRED 事务升级写锁时依旧 100% 死锁超时",
                    anchor_event_ids=["ev_dead_end_pool"],
                    why_falsified="SQLite 单写者语义下连接池只会放大锁竞争窗口",
                ),
            ],
            pivot_signal="切换至 WAL + busy_timeout=10000 + RLock 串行写通道",
            breakthrough_outcome="500 并发写压力测试零锁超时，2.4s 全部完成",
            invariant_learned="SQLite 多线程写入必须同时配置 WAL、busy_timeout 与写锁串行化",
            counterfactual_cost_minutes=75,
            anchor_event_ids=[
                "ev_fail_sqlite_lock",
                "ev_dead_end_pool",
                "ev_fix_busy_timeout",
                "ev_verify_zero_lock",
            ],
            event_count=4,
            failure_count=2,
            commit_count=1,
        )
    ]
    db.replace_episodes(episodes, clear_all=True)
    return events, episodes


def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TacitDB:
    home = tmp_path / "tacit_home"
    monkeypatch.setenv("TACIT_HOME", str(home))
    return TacitDB(db_path=home / "tacit.db")


def _make_sample_proposal(
    *,
    proposal_id: str = "prop_sample_01",
    proposal_type: str = "skill",
    status: str = "inbox",
    title: str = "SQLite WAL 写锁防错护栏",
    scarcity_tag: str = "死胡同护栏",
    anchor_event_ids: list[str] | None = None,
    artifact_markdown: str = "# Draft\n\nInitial artifact content.",
) -> ProposalCard:
    now = datetime.now(timezone.utc).isoformat()
    return ProposalCard(
        proposal_id=proposal_id,
        run_id="run_sample_01",
        pack_id="ai-native-builder",
        proposal_type=proposal_type,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        title=title,
        sharp_claim="用 WAL + busy_timeout + RLock 消除并发写锁死锁。",
        why_survived="包含真实死胡同证伪与压测结果。",
        artifact_name="sqlite-wal-guardrail/SKILL.md",
        artifact_markdown=artifact_markdown,
        scarcity_tag=scarcity_tag,
        anchor_event_ids=anchor_event_ids if anchor_event_ids is not None else ["ev_fail_sqlite_lock"],
        episode_ids=["ep_sqlite_wal_01"],
        project="tacit-engine",
        score_breakdown=ScoreBreakdown(
            evidence_grounding=9.0,
            novelty_scarcity=8.5,
            leverage_reusability=9.0,
            anti_slop_clarity=9.2,
            taste_alignment=9.0,
            verified_anchor_ratio=1.0,
        ),
        created_at=now,
        updated_at=now,
    )


# ── 1. Council Packs ─────────────────────────────────────────────────────────


def test_list_packs_and_save_custom_pack_isolated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)

    builtin_packs = list_packs()
    assert len(builtin_packs) >= 4
    assert builtin_packs[0].pack_id == "ai-native-builder"
    assert all(p.builtin for p in builtin_packs)
    pack_ids = [p.pack_id for p in builtin_packs]
    assert len(pack_ids) == len(set(pack_ids))
    for pack in builtin_packs:
        roles = {seat.role for seat in pack.seats}
        assert "specialist" in roles
        assert "red_team" in roles

    custom_yaml = """
pack_id: qa-custom-pack
name: QA Custom Council
tagline: Isolated custom test pack
description: Stored strictly inside temporary TACIT_HOME
default_threshold: 8.5
max_inbox_cards_per_run: 3
rubric_weights:
  evidence_grounding: 0.3
  novelty_scarcity: 0.2
  leverage_reusability: 0.2
  anti_slop_clarity: 0.2
  taste_alignment: 0.1
seats:
  - id: arch_custom
    name: Custom Archaeologist
    role: archaeologist
    model_slot: archaeologist
    charter: Surface verified failure-to-fix clusters.
  - id: spec_skill
    name: Custom Skill Forger
    role: specialist
    proposal_type: skill
    model_slot: specialist
    charter: Write sharp executable SKILL.md files.
  - id: rt_custom
    name: Custom Red Team
    role: red_team
    model_slot: red_team
    charter: Reject ungrounded slop strictly.
"""
    saved = save_custom_pack(custom_yaml)
    assert saved.pack_id == "qa-custom-pack"
    assert saved.builtin is False

    expected_path = tmp_path / "tacit_home" / "packs" / "qa-custom-pack.yaml"
    assert expected_path.is_file()

    loaded = get_pack("qa-custom-pack", strict=True)
    assert loaded.name == "QA Custom Council"
    assert loaded.builtin is False
    assert any(p.pack_id == "qa-custom-pack" for p in list_packs())

    # Validation & path-traversal rejection checks
    bad_payloads = [
        "",
        "not: [valid: yaml",
        "- just\n- a\n- list\n",
        "pack_id: ../escape\nname: Bad\ntagline: x\ndescription: x\nseats: []\n",
        "pack_id: UPPER_BAD\nname: Bad\ntagline: x\ndescription: x\nseats: []\n",
        custom_yaml.replace("default_threshold: 8.5", "default_threshold: 11.0"),
        custom_yaml.replace("role: red_team", "role: archaeologist"),
        custom_yaml.replace("role: specialist", "role: archaeologist"),
        custom_yaml.replace("id: spec_skill", "id: arch_custom"),
    ]
    for bad in bad_payloads:
        with pytest.raises(ValueError):
            save_custom_pack(bad)


# ── 2. Grounding & Anti-Slop Verifier ────────────────────────────────────────


def test_verify_proposal_grounding_real_fabricated_and_slop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = _isolated_env(monkeypatch, tmp_path)
    _seed_grounded_workspace(db)

    # 100% real event IDs and clean prose
    clean = verify_proposal_grounding(
        db,
        ["ev_fail_sqlite_lock", "ev_fix_busy_timeout", "ev_fail_sqlite_lock"],
        "## Guardrail\n启用 `PRAGMA busy_timeout=10000` 与 WAL 模式，并用 RLock 串行写事务。",
        "并发写锁超时的根因是 DEFERRED 升级锁竞争，不是连接池过小。",
    )
    assert clean["verified_ids"] == ["ev_fail_sqlite_lock", "ev_fix_busy_timeout"]
    assert clean["missing_ids"] == []
    assert clean["verified_anchor_ratio"] == 1.0
    assert clean["passes_hard_anchors"] is True
    assert clean["slop_terms_found"] == []
    assert clean["slop_penalty"] == 0.0
    assert clean["anti_slop_score"] == 10.0

    # Fabricated event IDs (all fake and partial fake < 0.8)
    all_fake = verify_proposal_grounding(
        db,
        ["ev_fake_001", "ev_fake_002"],
        "Clean text referencing nonexistent anchors.",
        "Sharp claim.",
    )
    assert all_fake["verified_ids"] == []
    assert all_fake["missing_ids"] == ["ev_fake_001", "ev_fake_002"]
    assert all_fake["verified_anchor_ratio"] == 0.0
    assert all_fake["passes_hard_anchors"] is False

    partial_fake = verify_proposal_grounding(
        db,
        ["ev_fail_sqlite_lock", "ev_fake_a", "ev_fake_b", "ev_fake_c"],
        "Clean text with only one real anchor.",
        "Partial claim.",
    )
    assert partial_fake["verified_ids"] == ["ev_fail_sqlite_lock"]
    assert len(partial_fake["missing_ids"]) == 3
    assert partial_fake["verified_anchor_ratio"] == 0.25
    assert partial_fake["passes_hard_anchors"] is False

    # Empty anchor list
    empty_anchors = verify_proposal_grounding(db, [], "Clean body.", "Claim.")
    assert empty_anchors["verified_anchor_ratio"] == 0.0
    assert empty_anchors["passes_hard_anchors"] is False

    # Slop-heavy prose
    slop = verify_proposal_grounding(
        db,
        ["ev_fail_sqlite_lock"],
        "总而言之，这个方案能赋能团队，毋庸置疑是一个 game-changer，让我们 delve into 细节。",
        "值得注意的工程升级。",
    )
    found_lower = {term.lower() for term in slop["slop_terms_found"]}
    for expected in ("总而言之", "赋能", "毋庸置疑", "game-changer", "delve"):
        assert expected.lower() in found_lower
    assert slop["slop_penalty"] > 0
    assert slop["anti_slop_score"] < 3.0


# ── 3. Taste Memory ──────────────────────────────────────────────────────────


def test_taste_memory_constitution_dismiss_and_penalties() -> None:
    empty_prompt = format_taste_constitution([])
    assert "Taste Constitution" in empty_prompt

    now = datetime.now(timezone.utc).isoformat()
    rules = [
        TasteRule(
            rule_id="r_accept",
            kind="accept_pattern",
            rule_text="保留具体命令和失败断言",
            weight=1.0,
            active=True,
            created_at=now,
        ),
        TasteRule(
            rule_id="r_tone",
            kind="tone_preference",
            rule_text="短句直给，避免铺垫",
            weight=1.2,
            active=True,
            created_at=now,
        ),
        TasteRule(
            rule_id="r_dismiss_hi",
            kind="dismiss_rule",
            rule_text="避免写「周报复盘」和空泛 KPI",
            weight=2.0,
            active=True,
            created_at=now,
        ),
        TasteRule(
            rule_id="r_hard_ban",
            kind="hard_ban",
            rule_text="严禁出现「万能模板」或 blockchain hype",
            weight=2.5,
            active=True,
            created_at=now,
        ),
        TasteRule(
            rule_id="r_inactive",
            kind="hard_ban",
            rule_text="严禁出现「已停用规则」",
            weight=3.0,
            active=False,
            created_at=now,
        ),
    ]

    constitution = format_taste_constitution(rules)
    assert constitution.index("HARD BANS") < constitution.index("DISMISS RULES")
    assert constitution.index("DISMISS RULES") < constitution.index("TONE PREFERENCES")
    assert constitution.index("TONE PREFERENCES") < constitution.index("ACCEPT PATTERNS")
    assert "万能模板" in constitution
    assert "已停用规则" not in constitution

    # create_rule_from_dismiss variants
    prop = _make_sample_proposal()
    derived = create_rule_from_dismiss(prop, "过于基础，缺乏新意")
    assert derived.kind == "dismiss_rule"
    assert derived.weight == 1.5
    assert derived.source_proposal_id == prop.proposal_id
    assert derived.active is True
    assert "过于基础，缺乏新意" in derived.rule_text
    assert prop.scarcity_tag in derived.rule_text

    custom_ban = create_rule_from_dismiss(
        prop, "ignored", rule_kind="hard_ban", custom_text="严禁出现「自动周报」"
    )
    assert custom_ban.kind == "hard_ban"
    assert custom_ban.weight == 2.5
    assert custom_ban.rule_text == "严禁出现「自动周报」"

    fallback = create_rule_from_dismiss(prop, "", rule_kind="unknown_kind")
    assert fallback.kind == "dismiss_rule"
    assert prop.title[:10] in fallback.rule_text

    # evaluate_taste_penalties
    clean_pen, clean_hits = evaluate_taste_penalties(rules, "启用 WAL 与 busy_timeout 消除锁冲突。")
    assert clean_pen == 0.0
    assert clean_hits == []

    # Inactive rule must never trigger
    inactive_pen, inactive_hits = evaluate_taste_penalties(rules, "这里有已停用规则关键词。")
    assert inactive_pen == 0.0
    assert inactive_hits == []

    # Hard ban quoted phrase + dismiss rule quoted phrase -> high penalty capped at <= 5.0
    ban_pen, ban_hits = evaluate_taste_penalties(rules, "这是一份万能模板，适合做周报复盘。")
    assert ban_pen == 5.0
    assert len(ban_hits) == 2
    assert any("[hard_ban]" in h for h in ban_hits)
    assert any("[dismiss_rule]" in h for h in ban_hits)

    # Single dismiss keyword overlap
    kw_rule = TasteRule(
        rule_id="r_kw",
        kind="dismiss_rule",
        rule_text="avoid microservices boilerplate",
        weight=1.0,
        active=True,
        created_at=now,
    )
    kw_pen, kw_hits = evaluate_taste_penalties([kw_rule], "Ship a microservices boilerplate scaffold.")
    assert kw_pen > 0.0
    assert len(kw_hits) == 1


# ── 4. Real Loopback OpenAICompatibleGateway ─────────────────────────────────


@pytest.mark.asyncio
async def test_openai_gateway_http_auth_semaphore_tokens_retry_and_redaction() -> None:
    secret_key = "sk-test-secret-key-987654"
    attempt_counter = 0

    async def handler(rec: RecordedRequest, idx: int) -> tuple[int, dict[str, Any], dict[str, str]]:
        nonlocal attempt_counter
        assert rec.method == "POST"
        assert rec.path == "/v1/chat/completions"
        assert rec.headers.get("authorization") == f"Bearer {secret_key}"

        mode = rec.payload.get("mode")
        if mode == "retry_429":
            attempt_counter += 1
            if attempt_counter == 1:
                return 429, {"error": "rate limited"}, {"Retry-After": "0"}
            return 200, _chat_completion(
                {"status": "recovered"},
                model=rec.body["model"],
                prompt_tokens=30,
                completion_tokens=12,
                include_reasoning=True,
            ), {}

        if mode == "no_json_mode":
            if "response_format" in rec.body:
                return 400, {"error": "response_format json_object unsupported"}, {}
            return 200, _chat_completion('{"fallback": true}', model=rec.body["model"]), {}

        if mode == "concurrency":
            await asyncio.sleep(0.06)
            return 200, _chat_completion({"slot": rec.body["model"]}, prompt_tokens=10, completion_tokens=5), {}

        if mode == "error_leak":
            return 401, {"error": f"bad key {secret_key}"}, {}

        return 200, _chat_completion("OK", model=rec.body["model"], prompt_tokens=5, completion_tokens=1), {}

    async with MockOpenAIServer(handler) as srv:
        cfg = GatewayConfig(
            provider="openai_compatible",
            base_url=srv.base_url,
            api_key=secret_key,
            model_archaeologist="arch-model",
            model_specialist="spec-model",
            model_red_team="rt-model",
            concurrency=2,
            timeout_seconds=15,
        )
        gw = OpenAICompatibleGateway(cfg)

        # 1) 429 retry + Bearer header + token usage + hidden reasoning ignored
        resp = await gw.complete(
            "system",
            f"{PAYLOAD_START_TAG}{json.dumps({'mode': 'retry_429'})}{PAYLOAD_END_TAG}",
            model_slot="red_team",
            json_mode=True,
        )
        assert attempt_counter == 2
        assert resp.model == "rt-model"
        assert resp.input_tokens == 30
        assert resp.output_tokens == 12
        assert resp.total_tokens == 42
        assert extract_json_block(resp.text) == {"status": "recovered"}
        assert "HIDDEN_REASONING" not in resp.text
        assert "HIDDEN_THINKING" not in resp.text
        assert srv.requests[0].body["response_format"] == {"type": "json_object"}

        # 2) response_format rejection falls back cleanly
        resp_rf = await gw.complete(
            "system",
            f"{PAYLOAD_START_TAG}{json.dumps({'mode': 'no_json_mode'})}{PAYLOAD_END_TAG}",
            model_slot="archaeologist",
            json_mode=True,
        )
        assert extract_json_block(resp_rf.text) == {"fallback": True}
        assert resp_rf.model == "arch-model"

        # 3) Concurrency semaphore caps concurrent HTTP calls at config.concurrency (2)
        srv.max_in_flight = 0
        payload_conc = f"{PAYLOAD_START_TAG}{json.dumps({'mode': 'concurrency'})}{PAYLOAD_END_TAG}"
        results = await asyncio.gather(
            *(gw.complete("sys", payload_conc, model_slot="specialist") for _ in range(6))
        )
        assert len(results) == 6
        assert srv.max_in_flight <= 2
        assert all(r.total_tokens == 15 for r in results)

        # 4) Secret redaction on error response
        with pytest.raises(RuntimeError) as exc_info:
            await gw.complete(
                "sys",
                f"{PAYLOAD_START_TAG}{json.dumps({'mode': 'error_leak'})}{PAYLOAD_END_TAG}",
            )
        assert secret_key not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

        # 5) test_connection works against live loopback server and rejects empty key
        conn_ok = await gw.test_connection()
        assert conn_ok["ok"] is True
        assert conn_ok["provider"] == "openai_compatible"
        assert conn_ok["model"] == "arch-model"

        empty_gw = OpenAICompatibleGateway(GatewayConfig(base_url=srv.base_url, api_key=""))
        conn_empty = await empty_gw.test_connection()
        assert conn_empty["ok"] is False


# ── 5. CouncilPipeline.run() full end-to-end via real loopback HTTP server ───


@pytest.mark.asyncio
async def test_council_pipeline_pass_revise_intercept_and_token_accounting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = _isolated_env(monkeypatch, tmp_path)
    _seed_grounded_workspace(db)
    api_key = "sk-pipeline-test-key-123456"
    revise_calls: list[str] = []

    async def handler(rec: RecordedRequest, idx: int) -> tuple[int, dict[str, Any], dict[str, str]]:
        assert rec.headers.get("authorization") == f"Bearer {api_key}"
        payload = rec.payload
        stage = payload.get("stage")

        if stage == "archaeologist":
            return 200, _chat_completion(
                {
                    "briefing_summary": "筛选出 SQLite WAL 锁超时闭环事件簇。",
                    "priority_episodes": [
                        {
                            "episode_id": "ep_sqlite_wal_01",
                            "project": "tacit-engine",
                            "title": "消除 SQLite 并发写锁超时",
                            "signal_summary": "2 次失败，1 条证伪分支，1 次修复提交",
                            "core_invariant": "WAL + busy_timeout + RLock",
                            "anchor_event_ids": ["ev_fail_sqlite_lock", "ev_fix_busy_timeout"],
                        }
                    ],
                },
                model=rec.body["model"],
                prompt_tokens=120,
                completion_tokens=45,
            ), {}

        if stage == "specialist":
            seat_id = payload.get("seat_id")
            if seat_id == "skill_forger":
                return 200, _chat_completion(
                    {
                        "candidates": [
                            {
                                "proposal_type": "skill",
                                "title": "SQLite 并发写锁护栏清单",
                                "sharp_claim": "并发写入超时并非连接池不足，必须启用 WAL + busy_timeout=10000 + RLock。",
                                "why_survived": "直接来自 500 并发压测通过记录。",
                                "artifact_name": "sqlite-wal-guardrail/SKILL.md",
                                "artifact_markdown": "## Trigger\n出现 database is locked 时强制检查 PRAGMA 配置。\n",
                                "scarcity_tag": "死胡同护栏",
                                "estimated_leverage": "节省 75 分钟排查",
                                "anchor_event_ids": ["ev_fail_sqlite_lock", "ev_fix_busy_timeout"],
                                "episode_ids": ["ep_sqlite_wal_01"],
                                "project": "tacit-engine",
                            }
                        ]
                    },
                    model=rec.body["model"],
                    prompt_tokens=200,
                    completion_tokens=80,
                ), {}
            if seat_id == "tech_essayist":
                return 200, _chat_completion(
                    {
                        "candidates": [
                            {
                                "proposal_type": "article",
                                "title": "为什么扩大连接池反而恶化 SQLite 锁死",
                                "sharp_claim": "初步草案：DEFERRED 锁升级下的重试风暴。",
                                "why_survived": "待第二轮补充压测数字。",
                                "artifact_name": "sqlite-pool-myth.md",
                                "artifact_markdown": "## 现象\n初版正文待补强证据。",
                                "scarcity_tag": "反直觉复盘",
                                "estimated_leverage": "长文主干",
                                "anchor_event_ids": ["ev_dead_end_pool", "ev_verify_zero_lock"],
                                "episode_ids": ["ep_sqlite_wal_01"],
                                "project": "tacit-engine",
                            }
                        ]
                    },
                    model=rec.body["model"],
                    prompt_tokens=180,
                    completion_tokens=70,
                ), {}
            # strategic_chief emits an ungrounded slop-heavy candidate
            return 200, _chat_completion(
                {
                    "candidates": [
                        {
                            "proposal_type": "strategy",
                            "title": "全面推进架构升级",
                            "sharp_claim": "总而言之，赋能全链路并带来 game-changer 范式革命。",
                            "why_survived": "虚构理由",
                            "artifact_name": "empty-strategy.md",
                            "artifact_markdown": "毋庸置疑，这是一个 delve 式的规划。",
                            "scarcity_tag": "空谈",
                            "estimated_leverage": "未知",
                            "anchor_event_ids": ["ev_fabricated_999"],
                            "episode_ids": ["ep_sqlite_wal_01"],
                            "project": "tacit-engine",
                        }
                    ]
                },
                model=rec.body["model"],
                prompt_tokens=150,
                completion_tokens=60,
            ), {}

        if stage == "revise":
            cand = payload.get("candidate") or {}
            revise_calls.append(cand.get("title", ""))
            return 200, _chat_completion(
                {
                    "title": "为什么扩大连接池反而恶化 SQLite 锁死",
                    "sharp_claim": "单写者模型下连接池只会放大 DEFERRED 锁升级竞争，WAL + RLock 让 500 并发零超时。",
                    "why_survived": "补充了 500 并发压测 2.4s 零错误数据。",
                    "artifact_name": "sqlite-pool-myth.md",
                    "artifact_markdown": "## 证据\n扩大连接池 100% 超时；启用 WAL + busy_timeout=10000 后 2.4s 完成。",
                    "scarcity_tag": "反直觉复盘",
                    "estimated_leverage": "可拆解为长文与短帖",
                    "anchor_event_ids": ["ev_dead_end_pool", "ev_verify_zero_lock"],
                },
                model=rec.body["model"],
                prompt_tokens=160,
                completion_tokens=90,
            ), {}

        if stage == "red_team":
            cand = payload.get("candidate") or {}
            round_num = int(payload.get("round") or 1)
            ptype = cand.get("proposal_type")

            if ptype == "skill":
                scores = {
                    "evidence_grounding": 9.4,
                    "novelty_scarcity": 9.1,
                    "leverage_reusability": 9.3,
                    "anti_slop_clarity": 9.4,
                    "taste_alignment": 9.2,
                    "critique": "硬锚点完整、无水词、可直接执行。",
                    "verdict": "pass",
                }
            elif ptype == "article" and round_num == 1:
                # Borderline score 8.0 triggers round-2 revision!
                scores = {
                    "evidence_grounding": 8.0,
                    "novelty_scarcity": 8.0,
                    "leverage_reusability": 8.0,
                    "anti_slop_clarity": 8.0,
                    "taste_alignment": 8.0,
                    "critique": "观点有潜力，但缺少压测数字，请补充具体对比。",
                    "verdict": "critique",
                }
            elif ptype == "article" and round_num == 2:
                # Promoted after round-2 revision!
                scores = {
                    "evidence_grounding": 9.2,
                    "novelty_scarcity": 9.0,
                    "leverage_reusability": 9.1,
                    "anti_slop_clarity": 9.3,
                    "taste_alignment": 9.0,
                    "critique": "第二轮已补齐 500 并发压测证据，准予放行。",
                    "verdict": "pass",
                }
            else:
                # Even if Red-Team naively returns high scores, hard verifier must block it!
                scores = {
                    "evidence_grounding": 9.5,
                    "novelty_scarcity": 9.5,
                    "leverage_reusability": 9.5,
                    "anti_slop_clarity": 9.5,
                    "taste_alignment": 9.5,
                    "critique": "未达硬核证据要求。",
                    "verdict": "reject",
                }
            return 200, _chat_completion(
                scores, model=rec.body["model"], prompt_tokens=110, completion_tokens=50
            ), {}

        raise AssertionError(f"Unexpected council stage: {stage!r}")

    async with MockOpenAIServer(handler) as srv:
        cfg = TacitConfig(
            active_pack_id="ai-native-builder",
            red_team_threshold=8.8,
            max_refinement_rounds=2,
            gateway=GatewayConfig(
                provider="openai_compatible",
                base_url=srv.base_url,
                api_key=api_key,
                concurrency=3,
                timeout_seconds=15,
            ),
        )
        pipeline = CouncilPipeline(db, cfg)
        summary, proposals = await pipeline.run(days=7)

        by_type = {p.proposal_type: p for p in proposals}
        assert set(by_type.keys()) == {"skill", "article", "strategy"}

        # High-scoring grounded skill passed directly
        skill_card = by_type["skill"]
        assert skill_card.status == "inbox"
        assert skill_card.red_team_score >= 8.8
        assert skill_card.intercept_reason == ""

        # Borderline article triggered round-2 revision and got promoted
        article_card = by_type["article"]
        assert revise_calls == ["为什么扩大连接池反而恶化 SQLite 锁死"]
        assert article_card.status == "inbox"
        assert article_card.red_team_score >= 8.8
        assert "500 并发" in article_card.sharp_claim
        assert "busy_timeout=10000" in article_card.artifact_markdown
        assert any(t.round == 2 and t.verdict == "revise" for t in article_card.debate_log)
        assert any(t.round == 2 and t.role == "red_team" and t.verdict == "pass" for t in article_card.debate_log)

        # Ungrounded slop-heavy strategy was blocked despite naive high LLM scores
        strategy_card = by_type["strategy"]
        assert strategy_card.status == "intercepted"
        assert strategy_card.intercept_reason != ""
        assert strategy_card.score_breakdown.verified_anchor_ratio == 0.0
        assert len(strategy_card.score_breakdown.slop_terms_found) >= 2
        assert strategy_card.score_breakdown.evidence_grounding <= 2.0

        # Exact token accounting matches sum across all real HTTP responses
        assert summary.status == "completed"
        assert summary.proposals_passed == 2
        assert summary.proposals_intercepted == 1
        assert summary.input_tokens == srv.total_prompt_tokens
        assert summary.output_tokens == srv.total_completion_tokens
        assert summary.total_tokens == srv.total_tokens
        assert summary.total_tokens == summary.input_tokens + summary.output_tokens

        # Persisted DB state matches summary
        persisted_runs = db.get_runs(limit=5)
        assert persisted_runs[0].total_tokens == srv.total_tokens
        counts = db.count_proposals_by_status()
        assert counts["inbox"] == 2
        assert counts["intercepted"] == 1


@pytest.mark.asyncio
async def test_zero_slop_empty_inbox_guarantee(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = _isolated_env(monkeypatch, tmp_path)
    _seed_grounded_workspace(db)
    api_key = "sk-zero-slop-key-123456"

    async def handler(rec: RecordedRequest, idx: int) -> tuple[int, dict[str, Any], dict[str, str]]:
        stage = rec.payload.get("stage")
        if stage == "archaeologist":
            return 200, _chat_completion(
                {"briefing_summary": "低质量候选测试。", "priority_episodes": []},
                prompt_tokens=60,
                completion_tokens=20,
            ), {}
        if stage == "specialist":
            return 200, _chat_completion(
                {
                    "candidates": [
                        {
                            "proposal_type": rec.payload.get("proposal_type", "skill"),
                            "title": f"平庸提案 {rec.payload.get('seat_id')}",
                            "sharp_claim": "先分析问题再解决问题。",
                            "why_survived": "",
                            "artifact_name": "mediocre.md",
                            "artifact_markdown": "常规步骤清单，无死胡同价值。",
                            "scarcity_tag": "平庸",
                            "estimated_leverage": "低",
                            "anchor_event_ids": ["ev_fail_sqlite_lock"],
                            "episode_ids": ["ep_sqlite_wal_01"],
                            "project": "tacit-engine",
                        }
                    ]
                },
                prompt_tokens=80,
                completion_tokens=30,
            ), {}
        if stage == "red_team":
            return 200, _chat_completion(
                {
                    "evidence_grounding": 6.5,
                    "novelty_scarcity": 5.5,
                    "leverage_reusability": 6.0,
                    "anti_slop_clarity": 6.8,
                    "taste_alignment": 6.2,
                    "critique": "缺乏稀缺性与可执行断言，驳回。",
                    "verdict": "reject",
                },
                prompt_tokens=50,
                completion_tokens=25,
            ), {}
        raise AssertionError(f"Unexpected stage {stage!r}")

    async with MockOpenAIServer(handler) as srv:
        cfg = TacitConfig(
            active_pack_id="ai-native-builder",
            red_team_threshold=8.8,
            gateway=GatewayConfig(
                provider="openai_compatible",
                base_url=srv.base_url,
                api_key=api_key,
                timeout_seconds=15,
            ),
        )
        summary, proposals = await CouncilPipeline(db, cfg).run(days=7)

    assert len(proposals) == 3
    assert summary.proposals_passed == 0
    assert summary.proposals_intercepted == 3
    assert db.count_proposals_by_status()["inbox"] == 0
    assert db.count_proposals_by_status()["intercepted"] == 3
    assert all(p.status == "intercepted" and p.intercept_reason for p in proposals)
    assert "Zero-Slop" in summary.notes
    assert summary.total_tokens == srv.total_tokens


# ── 6. Interactive Reforge ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_interactive_reforge_appends_user_turn_and_updates_db(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = _isolated_env(monkeypatch, tmp_path)
    _seed_grounded_workspace(db)
    api_key = "sk-reforge-key-123456"

    original = _make_sample_proposal(
        proposal_id="prop_reforge_01",
        status="intercepted",
        anchor_event_ids=["ev_fail_sqlite_lock", "ev_fix_busy_timeout"],
        artifact_markdown="# Old Draft\n\nNeeds stronger invariants.",
    )
    original.intercept_reason = "红队评分 7.80 < 阈值 8.80"
    db.upsert_proposal(original)

    async def handler(rec: RecordedRequest, idx: int) -> tuple[int, dict[str, Any], dict[str, str]]:
        stage = rec.payload.get("stage")
        if stage == "reforge":
            assert "补齐 PRAGMA 断言" in str(rec.payload.get("instruction") or "")
            return 200, _chat_completion(
                {
                    "title": "SQLite WAL 写锁防错护栏（重锻版）",
                    "sharp_claim": "强制校验 WAL + busy_timeout=10000 + RLock 三项不变量。",
                    "why_survived": "用户重锻后补齐可执行断言。",
                    "artifact_name": "sqlite-wal-guardrail/SKILL.md",
                    "artifact_markdown": (
                        "# Reforged Skill\n\n"
                        "## 硬性断言\n"
                        "- `PRAGMA journal_mode=WAL`\n"
                        "- `PRAGMA busy_timeout=10000`\n"
                        "- 写事务经 RLock 串行化\n"
                    ),
                    "scarcity_tag": "硬性护栏",
                    "estimated_leverage": "零锁死回归",
                    "anchor_event_ids": ["ev_fail_sqlite_lock", "ev_fix_busy_timeout"],
                },
                prompt_tokens=90,
                completion_tokens=60,
            ), {}
        if stage == "red_team":
            return 200, _chat_completion(
                {
                    "evidence_grounding": 9.3,
                    "novelty_scarcity": 9.0,
                    "leverage_reusability": 9.4,
                    "anti_slop_clarity": 9.2,
                    "taste_alignment": 9.1,
                    "critique": "重锻后断言清晰，准予晋升收件箱。",
                    "verdict": "pass",
                },
                prompt_tokens=70,
                completion_tokens=30,
            ), {}
        raise AssertionError(f"Unexpected reforge stage: {stage!r}")

    async with MockOpenAIServer(handler) as srv:
        cfg = TacitConfig(
            active_pack_id="ai-native-builder",
            red_team_threshold=8.8,
            gateway=GatewayConfig(
                provider="openai_compatible",
                base_url=srv.base_url,
                api_key=api_key,
                timeout_seconds=15,
            ),
        )
        pipeline = CouncilPipeline(db, cfg)

        with pytest.raises(ValueError):
            await pipeline.interactive_reforge(original.proposal_id, "   ")
        with pytest.raises(KeyError):
            await pipeline.interactive_reforge("prop_does_not_exist", "tighten")

        updated = await pipeline.interactive_reforge(original.proposal_id, "补齐 PRAGMA 断言并删去空话")

    user_turns = [t for t in updated.debate_log if t.role == "user_reforge"]
    assert len(user_turns) == 1
    assert user_turns[0].verdict == "reforge"
    assert "补齐 PRAGMA 断言" in user_turns[0].content
    assert "PRAGMA busy_timeout=10000" in updated.artifact_markdown
    assert updated.status == "inbox"
    assert updated.intercept_reason == ""

    reloaded = db.get_proposal(original.proposal_id)
    assert reloaded is not None
    assert reloaded.artifact_markdown == updated.artifact_markdown
    assert any(t.role == "user_reforge" for t in reloaded.debate_log)
    assert reloaded.status == "inbox"


# ── 7. OfflineStructuralGateway Zero-Key End-to-End ──────────────────────────


@pytest.mark.asyncio
async def test_offline_structural_gateway_runs_end_to_end_without_api_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = _isolated_env(monkeypatch, tmp_path)
    _seed_grounded_workspace(db)

    # Factory automatically falls back to OfflineStructuralGateway when api_key is blank
    fallback_gw = create_gateway(GatewayConfig(provider="openai_compatible", api_key=""))
    assert isinstance(fallback_gw, OfflineStructuralGateway)

    cfg = TacitConfig(
        active_pack_id="ai-native-builder",
        red_team_threshold=8.0,
        gateway=GatewayConfig(provider="offline", api_key=""),
    )
    gw = create_gateway(cfg.gateway)
    assert isinstance(gw, OfflineStructuralGateway)
    conn = await gw.test_connection()
    assert conn["ok"] is True
    assert conn["provider"] == "offline"
    assert conn["model"] == "offline-structural-v1"

    pipeline = CouncilPipeline(db, cfg, gateway=gw)
    summary, proposals = await pipeline.run(days=7)

    assert summary.status == "completed"
    assert summary.mode == "offline"
    assert summary.candidates_generated >= 1
    assert summary.total_tokens > 0
    assert "离线结构化引擎" in summary.notes
    assert len(proposals) == summary.candidates_generated

    for card in proposals:
        assert card.score_breakdown.verified_anchor_ratio == 1.0
        assert card.score_breakdown.slop_terms_found == []
        persisted = db.get_proposal(card.proposal_id)
        assert persisted is not None

    reforged = await pipeline.interactive_reforge(
        proposals[0].proposal_id, "收敛执行护栏并强调只读排查"
    )
    assert any(t.role == "user_reforge" for t in reforged.debate_log)
    assert "收敛执行护栏并强调只读排查" in reforged.artifact_markdown
