"""Runtime LLM Folio compiler (Anthropic native + Gemini native + OpenAI-compatible + local CLI, zero offline fake fallback)."""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import ValidationError

from tacit.api.events import event_bus
from tacit.core.config import (
    DEFAULT_TRACKS,
    TacitConfig,
    TrackConfigItem,
    get_bundles_dir,
    get_folios_dir,
    get_ledger_dir,
    get_objects_dir,
    get_tacit_home,
    is_local_keyless_url,
    load_config,
    resolve_runtime_api_key,
)
from tacit.core.db import TacitDB
from tacit.council.verifier import find_slop_terms
from tacit.folio.schema import (
    ApiKeyRequiredError,
    CrystallizeReportV2,
    FolioDayV2,
    format_day_labels,
)
from tacit.knowledge.store import KnowledgeStore
from tacit.knowledge.sync import sync_knowledge_from_db
from tacit.ledger.chain import LedgerChain
from tacit.ledger.hashing import prompt_digest as compute_prompt_digest
from tacit.ledger.hashing import validate_evidence
from tacit.ledger.objects import ObjectStore
from tacit.ledger.seal import record_folio_revision
from tacit.llm.call import (
    ANTHROPIC_DEFAULT_BASE,
    GEMINI_DEFAULT_BASE,
    extract_json_block,
    invoke_raw,
    resolve_backend,
)
_SYSTEM_FOLIO_BASE_CONCISE = (
    "你是 Tacit v2.3 的工程总编（极简要点直出风格）。"
    "你只基于提供的 Tier A 物理铁证（proofs.json）、Tier B 决策折点（decisions.json）与 Tier C 未收口线索（open_leads.json）提炼高密度工程摘要。"
    "铁律：\n"
    "1. 严格输出单个合法 JSON 对象，不带 Markdown 解释或前后文字。\n"
    "2. 若 tier_a_proofs 非空，只有具备 Tier A 铁证或明确已闭环的 Tier B 事项才可写入 tiles（1~4 张），未完结/Tier C 事项必须归入 openLoops 与 nextFirstCut，严禁冒充已完成战果。\n"
    "3. 若 tier_a_proofs 为空，请诚实地仅生成 1~2 张阶段推进切片，并将 shippedLabel 写为「N 项推进」或「轻探索日」。\n"
    "4. 零幻觉：每个数字、commit、哈希、文件名与指标必须原样来自输入证据，严禁编造。\n"
    "5. 极致精炼：直给结论与数字，删除铺垫寒暄；tile.title <= 12 个汉字（禁止反引号），禁止 AI 套话；tile.summary 为 16~32 字一句话事实；tile.narrative 为 1~2 段短句（共 70~140 字：问题→动作→结果数字）；tile.tacitLaw 为 1 句可复用工程规则。\n"
)

_SYSTEM_FOLIO_BASE_ENGLISH = (
    "You are the Chief Editor of Tacit v2.3 (crisp English engineering chronicle, Stripe Press clarity)."
    "Synthesize strictly from the provided Tier A proofs (proofs.json), Tier B decisions (decisions.json), and Tier C open leads (open_leads.json)."
    "Hard rules:\n"
    "1. Output strictly a single valid JSON object with no Markdown fences or surrounding prose.\n"
    "2. Write all display copy (headline, dayThesis, dayOverview, dayStats, openLoops, nextFirstCut, shippedLabel, tile fields) in crisp, concrete English.\n"
    "3. If tier_a_proofs is non-empty, only verified Tier A proofs or closed Tier B outcomes belong in tiles (1-4 cards). Keep unfinished/Tier C items in openLoops and nextFirstCut.\n"
    "4. If tier_a_proofs is empty, emit 1-2 honest progress slices without fabricating shipped deliverables, and set shippedLabel to 'N in progress' or 'Light exploration'.\n"
    "5. Zero hallucination: preserve every number, commit hash, filename, and metric verbatim from the evidence.\n"
    "6. Sharp, restrained prose: tile.title <= 36 chars (no backticks), avoid AI clichés (delve, tapestry, game-changer, synergy, cutting-edge, paradigm shift); tile.summary 10-22 words; tile.narrative 2 tight paragraphs (real snag/rejected path + fix and verified metric); tile.tacitLaw 1 reusable first-principles takeaway.\n"
)

_SYSTEM_FOLIO_BASE = (
    "你是 Tacit v2.1 的首席出版编辑（Stripe Press × Apple Time Machine 风格）。"
    "你只基于提供的 Tier A 物理铁证（proofs.json）、Tier B 决策折点（decisions.json）与 Tier C 未收口线索（open_leads.json）进行高信噪比编译。"
    "铁律：\n"
    "1. 严格输出单个合法 JSON 对象，不带 Markdown 解释或前后文字。\n"
    "2. 若 tier_a_proofs 非空，只有具备 Tier A 铁证或明确已闭环的 Tier B 事项才可写入 tiles（1~4 张），未完结/Tier C 事项必须归入 openLoops 与 nextFirstCut，严禁冒充已完成战果。\n"
    "3. 若 tier_a_proofs 为空（例如周末或轻探索日），请诚实地仅生成 1~2 张阶段探索/推进切片（严禁虚构已完成交付），并将 shippedLabel 写为「N 项推进」或「轻探索日」。\n"
    "4. 零幻觉：每个数字、commit、哈希、文件名与指标必须原样来自输入证据，严禁编造。\n"
    "5. 语言克制锐利：tile.title <= 12 个汉字（禁止反引号），禁止 AI 套话（如赋能/抓手/闭环生态/里程碑式等）；tile.summary 为 24~44 字自然中文；tile.narrative 为 2 段真实工程叙事（共 140~240 字，务必写出真实踩坑、误区或被否决退路）；tile.tacitLaw 为 1 句可复用的第一性原理规律。\n"
)

_SYSTEM_REWRITE_BASE = (
    "你是 Tacit 的首席联合编辑。用户正在对本日 FolioDayV2 画册进行指令式定向重编。"
    "铁律：\n"
    "1. 严格输出单个合法的完整 FolioDayV2 JSON 对象，不带 Markdown 解释或前后文字。\n"
    "2. 精准执行用户的编辑指令（如补充遗漏工作、修正标题/分类/指标、合并或删减卡片），同时完整保留用户未要求改动的已有编辑内容。\n"
    "3. 若引用原料包中的事项，数字、文件名与 commit 必须基于提供的证据或用户明确指令，禁止 AI 套话。\n"
)

_SYSTEM_CRYSTALLIZE = (
    "你是 Tacit v2.1 的结晶总编。基于已核验的每日 FolioDayV2 战果 JSON，输出精炼周报与 STAR 履历战绩。"
    "严禁编造任何输入中不存在的数字；禁止 AI 套话；输出单个 JSON 对象：{\"weekly\": \"...\", \"star\": \"...\"}。"
)

_SYSTEM_CRYSTALLIZE_PERIOD = (
    "你是 Tacit v3.2 的周期结晶总编。基于已核验的每日 FolioDayV2 战果与周期内知识演进（新增定律、被替代/证伪条目、已关闭待办），"
    "输出高信噪比周期复盘与履历战绩。"
    "严禁编造输入中不存在的数字；禁止 AI 套话；输出单个合法 JSON 对象："
    "{\"summary\": \"...\", \"weekly\": \"...\", \"star\": \"...\", \"themes\": [\"...\"], \"knowledge_highlights\": [\"...\"]}。"
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _resolve_backend(cfg: TacitConfig, api_key: str) -> tuple[str, str, str]:
    """Return (provider, base_url, model) for runtime Folio compilation."""
    return resolve_backend(cfg, api_key)


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(str(tmp), str(path))
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _period_bounds(period: str, anchor_day: str) -> tuple[str, str]:
    dt = datetime.strptime(anchor_day[:10], "%Y-%m-%d").date()
    if period == "month":
        last_day = calendar.monthrange(dt.year, dt.month)[1]
        return f"{dt.year:04d}-{dt.month:02d}-01", f"{dt.year:04d}-{dt.month:02d}-{last_day:02d}"
    if period == "quarter":
        q_start_month = ((dt.month - 1) // 3) * 3 + 1
        q_end_month = q_start_month + 2
        last_day = calendar.monthrange(dt.year, q_end_month)[1]
        return (
            f"{dt.year:04d}-{q_start_month:02d}-01",
            f"{dt.year:04d}-{q_end_month:02d}-{last_day:02d}",
        )
    start_dt = dt - timedelta(days=6)
    return start_dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d")


async def test_gateway_connection(
    cfg: TacitConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Validate real runtime LLM connectivity without ever using an offline fake fallback."""
    if cfg.gateway.provider == "offline":
        raise ApiKeyRequiredError(
            "当前为离线模式（拒绝离线模板冒充 AI）。请配置 Anthropic / Gemini / DeepSeek / OpenAI 密钥、本机 CLI，或本地无密端点。"
        )
    if cfg.gateway.provider == "local_cli":
        cmd = (cfg.gateway.local_cli_command or "codex").strip() or "codex"
        if not shutil.which(cmd):
            raise ApiKeyRequiredError(
                f"未在 PATH 中找到本机命令 {cfg.gateway.local_cli_command!r}，请先安装登录或改配 API Key。"
            )
        api_key, key_source = "", f"cli:{cmd}"
    else:
        api_key, key_source = resolve_runtime_api_key(cfg)
        if not api_key:
            if cfg.gateway.provider == "openai_compatible" and is_local_keyless_url(cfg.gateway.base_url):
                key_source = "local_endpoint"
            else:
                raise ApiKeyRequiredError(
                    "未检测到可用 API Key。请在「API 驱动」中填写 Anthropic / Gemini / DeepSeek / OpenAI 密钥，或设置环境变量。"
                )
    provider, base_url, model = _resolve_backend(cfg, api_key)
    t0 = time.monotonic()
    ping_user = 'Return JSON: {"ok": true}'
    timeout_s = min(60.0 if provider == "local_cli" else 30.0, float(cfg.gateway.timeout_seconds))
    cli_command = (cfg.gateway.local_cli_command or "codex").strip() or "codex"
    raw = await invoke_raw(
        api_key,
        provider,
        base_url,
        model,
        "Respond with valid JSON only.",
        ping_user,
        timeout_s=timeout_s,
        transport=transport,
        local_cli_command=cli_command,
    )
    extract_json_block(raw)
    latency_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": True,
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "key_source": key_source,
        "latency_ms": latency_ms,
        "message": f"连通成功 · {provider} ({model}) · {latency_ms} ms",
    }


def _load_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _validate_editorial_constraints(folio: FolioDayV2, *, editorial_style: str = "press") -> list[str]:
    issues: list[str] = []
    max_title_len = 36 if editorial_style == "english" else 14
    if "`" in folio.headline:
        issues.append("headline must not contain backticks")
    for idx, tile in enumerate(folio.tiles, 1):
        if "`" in tile.title:
            issues.append(f"tile[{idx}].title must not contain backticks")
        if len(tile.title) > max_title_len:
            issues.append(
                f"tile[{idx}].title length {len(tile.title)} exceeds {max_title_len} chars: {tile.title}"
            )
        slop = find_slop_terms(f"{tile.title} {tile.summary} {' '.join(tile.narrative)} {tile.tacitLaw}")
        if slop:
            issues.append(f"tile[{idx}] contains AI slop terms: {', '.join(slop)}")
    return issues


def _prepare_bundle_items(
    raw_items: Any,
    curation_map: dict[str, str],
) -> tuple[list[dict[str, Any]], int, int]:
    """Exclude user-dropped items and highlight starred items so they appear first in prompts."""
    if not isinstance(raw_items, list):
        return [], 0, 0
    starred_rows: list[dict[str, Any]] = []
    normal_rows: list[dict[str, Any]] = []
    starred_count = 0
    excluded_count = 0

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        eid = str(item.get("event_id") or "")
        action = curation_map.get(eid) if (eid and eid in curation_map) else str(item.get("curation") or "normal")
        if action == "exclude":
            excluded_count += 1
            continue
        if action == "star":
            starred_count += 1
            item["curation"] = "star"
            item["starred"] = True
            title = str(item.get("title") or "")
            if not title.startswith("[★重点必选]"):
                item["title"] = f"[★重点必选] {title}".strip()
            starred_rows.append(item)
        else:
            normal_rows.append(item)
    return [*starred_rows, *normal_rows], starred_count, excluded_count


class FolioLLMCompiler:
    """Compiles frozen ~/.tacit/bundles/YYYY-MM-DD/ snapshots into verified FolioDayV2 entries."""

    def __init__(
        self,
        db: TacitDB | None = None,
        config: TacitConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db = db if db is not None else TacitDB()
        self.config = config if config is not None else load_config()
        self.transport = transport

    def _require_key(self) -> tuple[str, str, str, str]:
        if self.config.gateway.provider == "offline":
            raise ApiKeyRequiredError(
                "Tacit v2.1 运行时编译强制需要真实大模型后端（拒绝离线模板冒充 AI）。请在「API 驱动」配置密钥或本机 CLI。"
            )
        if self.config.gateway.provider == "local_cli":
            cmd = (self.config.gateway.local_cli_command or "codex").strip() or "codex"
            if not shutil.which(cmd):
                raise ApiKeyRequiredError(
                    f"未在 PATH 中找到本机命令 {self.config.gateway.local_cli_command!r}，请先安装登录或改配 API Key。"
                )
            provider, base_url, model = _resolve_backend(self.config, "")
            return "", provider, base_url, model
        api_key, _src = resolve_runtime_api_key(self.config)
        if not api_key:
            if (
                self.config.gateway.provider == "openai_compatible"
                and is_local_keyless_url(self.config.gateway.base_url)
            ):
                provider, base_url, model = _resolve_backend(self.config, "")
                return "", provider, base_url, model
            raise ApiKeyRequiredError(
                "Tacit v2.1 运行时编译强制需要真实大模型 API Key（拒绝离线模板冒充 AI）。请在「API 驱动」配置密钥。"
            )
        provider, base_url, model = _resolve_backend(self.config, api_key)
        return api_key, provider, base_url, model

    async def _invoke(self, api_key: str, provider: str, base_url: str, model: str, system: str, user: str) -> str:
        timeout_s = float(self.config.gateway.timeout_seconds)
        cli_command = (self.config.gateway.local_cli_command or "codex").strip() or "codex"
        return await invoke_raw(
            api_key,
            provider,
            base_url,
            model,
            system,
            user,
            timeout_s=timeout_s,
            transport=self.transport,
            local_cli_command=cli_command,
        )

    def _storage_dirs(self) -> tuple[Path, Path, ObjectStore, LedgerChain]:
        db_parent = Path(self.db.path).expanduser().resolve().parent
        tacit_home = get_tacit_home()
        if db_parent == tacit_home:
            return (
                get_bundles_dir(),
                get_folios_dir(),
                ObjectStore(get_objects_dir()),
                LedgerChain(get_ledger_dir()),
            )
        return (
            db_parent / "bundles",
            db_parent / "folios",
            ObjectStore(db_parent / "objects"),
            LedgerChain(db_parent / "ledger"),
        )

    def _collect_bundle_event_ids(
        self, day: str, bundle_dir: Path, manifest: dict[str, Any]
    ) -> set[str]:
        ids: set[str] = set()
        for filename in ("proofs.json", "decisions.json", "open_leads.json"):
            rows = _load_json_safe(bundle_dir / filename, [])
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        eid = str(row.get("event_id") or "").strip()
                        if eid:
                            ids.add(eid)
        if not ids:
            rev_id = str(manifest.get("day_root") or "")
            if not rev_id:
                latest = self.db.get_latest_bundle_revision(day)
                if latest is not None and str(latest.get("op") or "") != "purge":
                    rev_id = str(latest.get("rev_id") or "")
            if rev_id:
                for row in self.db.get_event_digests(rev_id):
                    if row.get("tier") in {"A", "B", "C"} and row.get("event_id"):
                        ids.add(str(row["event_id"]))
        return ids

    def _is_folio_user_protected(self, day: str, cached: dict[str, Any]) -> bool:
        if cached.get("userEdited") is True:
            return True
        head_rev = str(cached.get("headRev") or "")
        if not head_rev:
            return False
        for row in self.db.get_folio_revisions_rows(day):
            if row.get("rev_id") == head_rev:
                return row.get("author_kind") == "user"
        return False

    def _persist_folio(
        self,
        day: str,
        folio: FolioDayV2,
        *,
        op: str,
        author_kind: str,
        author_detail: str,
        bundle_sha: str,
        day_root_hex: str,
        prompt_digest_hex: str,
        evidence_report: dict[str, Any],
        clear_crystallizations: bool = False,
    ) -> FolioDayV2:
        _bundles_dir, folios_dir, objects_store, ledger_chain = self._storage_dirs()
        latest_bundle_rev = self.db.get_latest_bundle_revision(day)
        eff_day_root = day_root_hex or (
            str(latest_bundle_rev["rev_id"])
            if (latest_bundle_rev is not None and str(latest_bundle_rev.get("op") or "") != "purge")
            else ""
        )
        ledger_state = str(latest_bundle_rev["state"]) if latest_bundle_rev is not None else ""

        folio.schemaVersion = 2
        folio.ledgerState = ledger_state
        folio.evidence = evidence_report
        data = folio.model_dump()

        self.db.upsert_folio_v2(
            day, bundle_sha, folio.compiledModel, folio.compiledProvider, data, folio.compiledAt
        )
        rev_id = record_folio_revision(
            self.db,
            day=day,
            folio_payload=data,
            op=op,
            author_kind=author_kind,
            author_detail=author_detail,
            day_root_hex=eff_day_root,
            prompt_digest_hex=prompt_digest_hex,
            evidence_report=evidence_report,
            objects=objects_store,
            chain=ledger_chain,
            cfg=self.config.ledger,
        )
        folio.headRev = rev_id
        data["headRev"] = rev_id
        _write_private_json(folios_dir / f"{day}.json", data)
        self.db.upsert_folio_v2(
            day, bundle_sha, folio.compiledModel, folio.compiledProvider, data, folio.compiledAt
        )
        if clear_crystallizations:
            self.db.clear_crystallizations_v2()

        try:
            sync_knowledge_from_db(self.db, actor="system")
        except Exception:
            pass
        event_bus.publish("folio.updated", {"day": day, "rev": rev_id})
        event_bus.publish("knowledge.changed", {"day": day})
        return folio

    def _editorial_style(self) -> str:
        raw = str(getattr(self.config, "editorial_style", "press") or "press").strip().lower()
        return raw if raw in {"press", "concise", "english"} else "press"

    def _custom_compile_prompt(self) -> str:
        return str(getattr(self.config, "custom_compile_prompt", "") or "").strip()

    def _configured_tracks(self) -> list[TrackConfigItem]:
        if self.config.tracks:
            return list(self.config.tracks)
        return [TrackConfigItem.model_validate(t) for t in DEFAULT_TRACKS]

    def _build_system_folio(self) -> str:
        style = self._editorial_style()
        tracks = self._configured_tracks()
        track_keys = " | ".join(t.key for t in tracks)
        if style == "english":
            track_desc = ", ".join(f"{t.key} ({t.label})" for t in tracks)
            prompt = (
                f"{_SYSTEM_FOLIO_BASE_ENGLISH}"
                f"7. Choose track from configured keys: {track_keys} ({track_desc}); "
                "gfx must be one of gates|pulses|funnel|scale|drop|ramp|scatter|branches|stamps|deck|slash|merge|gap|diff|breaker|sync|lock.\n"
                "8. Populate each tile's evidenceIds with supporting event_id values from tier_a_proofs / tier_b_decisions when present.\n"
                '9. Items marked "starred": true or "[★重点必选]" were explicitly starred by the user — prioritize them into primary tiles.'
            )
        else:
            base = _SYSTEM_FOLIO_BASE_CONCISE if style == "concise" else _SYSTEM_FOLIO_BASE
            track_desc = "、".join(f"{t.key}（{t.zh}）" for t in tracks)
            prompt = (
                f"{base}"
                f"6. track 请从配置分类中选择：{track_keys}（含义：{track_desc}）；"
                "gfx 仅限 gates|pulses|funnel|scale|drop|ramp|scatter|branches|stamps|deck|slash|merge|gap|diff|breaker|sync|lock。\n"
                "7. 每个 tile 的 evidenceIds 请引用支撑该卡片的 tier_a_proofs / tier_b_decisions 中的 event_id 列表（若输入项含 event_id）。\n"
                '8. 若输入项标记为 "starred": true 或标题含 "[★重点必选]"，这是用户手动标星的重点事项，务必优先纳入 tiles 卡片呈现。'
            )
        custom = self._custom_compile_prompt()
        if custom:
            if style == "english":
                prompt += f"\n\nUser Editorial Directives (follow strictly without violating zero-hallucination or JSON rules):\n{custom}"
            else:
                prompt += f"\n\n用户附加编辑指令（在不违反零幻觉与 JSON 格式前提下严格执行）：\n{custom}"
        return prompt

    def _build_system_rewrite(self) -> str:
        style = self._editorial_style()
        tracks = self._configured_tracks()
        track_keys = " | ".join(t.key for t in tracks)
        prompt = (
            f"{_SYSTEM_REWRITE_BASE}"
            f"4. track 可使用配置分类（{track_keys}）或保留原有分类；"
            "gfx 仅限 gates|pulses|funnel|scale|drop|ramp|scatter|branches|stamps|deck|slash|merge|gap|diff|breaker|sync|lock；"
            "若能对应原料包证据，可在 tile.evidenceIds 中填入匹配的 event_id。\n"
            f"5. 当前文风预设：{style}（press=出版精炼中文，concise=极简工程中文，english=英文技术日志）。"
        )
        custom = self._custom_compile_prompt()
        if custom:
            prompt += f"\n\n用户附加编辑指令：\n{custom}"
        return prompt

    def _get_day_curation_map(self, day: str) -> dict[str, str]:
        getter = getattr(self.db, "get_day_curation", None)
        if not callable(getter):
            return {}
        try:
            raw = getter(day)
            return dict(raw) if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def preview_day_payload(self, day: str) -> dict[str, Any]:
        """Build the exact curation-filtered LLM payload and system prompt without requiring an API key."""
        bundles_dir, _folios_dir, _objects_store, _ledger_chain = self._storage_dirs()
        bundle_dir = bundles_dir / day
        manifest = _load_json_safe(bundle_dir / "manifest.json", None) or self.db.get_substrate_bundle(day) or {}
        if not isinstance(manifest, dict):
            manifest = {}
        curation_map = self._get_day_curation_map(day)
        raw_proofs = _load_json_safe(bundle_dir / "proofs.json", [])
        raw_decisions = _load_json_safe(bundle_dir / "decisions.json", [])
        raw_open_leads = _load_json_safe(bundle_dir / "open_leads.json", [])
        raw_filtered = _load_json_safe(bundle_dir / "filtered.json", [])

        proofs, p_star, p_excl = _prepare_bundle_items(raw_proofs, curation_map)
        decisions, d_star, d_excl = _prepare_bundle_items(raw_decisions, curation_map)
        open_leads, o_star, o_excl = _prepare_bundle_items(raw_open_leads, curation_map)
        filtered_count = len(raw_filtered) if isinstance(raw_filtered, list) else int(manifest.get("filtered_count") or 0)

        return {
            "day": day,
            "bundle_sha256": str(manifest.get("bundle_sha256") or ""),
            "editorial_style": self._editorial_style(),
            "custom_compile_prompt": self._custom_compile_prompt(),
            "system_prompt": self._build_system_folio(),
            "counts": {
                "tier_a": len(proofs),
                "tier_b": len(decisions),
                "tier_c": len(open_leads),
                "starred": p_star + d_star + o_star,
                "excluded": p_excl + d_excl + o_excl,
                "filtered": filtered_count,
            },
            "items": {
                "proofs": proofs,
                "decisions": decisions,
                "open_leads": open_leads,
            },
        }

    def _build_day_prompt(
        self,
        day: str,
        manifest: dict[str, Any],
        proofs: list[dict[str, Any]],
        decisions: list[dict[str, Any]],
        open_leads: list[dict[str, Any]],
        repair_note: str = "",
    ) -> str:
        style = self._editorial_style()
        labels = format_day_labels(day)
        tracks = self._configured_tracks()
        sample_track = tracks[0].key if tracks else "ENGINEERING"
        if style == "english":
            schema_example = {
                "id": day,
                "shortDate": labels["shortDate"],
                "displayDate": labels["displayDate"],
                "weekday": labels["weekday"],
                "shippedLabel": "N shipped",
                "flowLabel": "DEEP FLOW Xh Ym",
                "dayThesis": "One crisp sentence summarizing the day's real engineering progress.",
                "headline": "Sharp 4-8 word English headline",
                "dayOverview": "2-3 concise sentences outlining the strategic arc without fluff.",
                "dayStats": [{"v": "val", "k": "label"}, {"v": "val", "k": "label"}, {"v": "val", "k": "label"}],
                "openLoops": ["Open loop 1", "Open loop 2"],
                "nextFirstCut": "Concrete first executable move for tomorrow morning",
                "tiles": [
                    {
                        "id": f"d{day[-2:]}-1",
                        "track": sample_track,
                        "timeSpan": "HH:MM–HH:MM",
                        "title": "Concise title <= 36 chars",
                        "metric": "1 key metric badge",
                        "summary": "10-22 word crisp engineering summary.",
                        "gfx": "gates",
                        "origin": "Starting state",
                        "pivot": "Key decision or snag",
                        "outcome": "Verified outcome",
                        "proofFile": "Actual filename or commit",
                        "evidenceIds": ["ev-..."],
                        "narrative": ["Para 1: snag or rejected path", "Para 2: fix and verified metric"],
                        "tacitLaw": "1 reusable first-principles takeaway",
                        "proofLines": [{"t": "add", "s": "+ key metric from proofs.json"}],
                        "resumeCmd": "Actionable resume instruction",
                        "starText": "1 resume-ready STAR bullet",
                    }
                ],
            }
        else:
            schema_example = {
                "id": day,
                "shortDate": labels["shortDate"],
                "displayDate": labels["displayDate"],
                "weekday": labels["weekday"],
                "shippedLabel": "N 项封盘",
                "flowLabel": "DEEP FLOW Xh Ym",
                "dayThesis": "38~54 字一句话总结今日最核心的真实推进。",
                "headline": "8~16 字典藏衬线大标题",
                "dayOverview": "90~160 字全天战略脉络，不写套话。",
                "dayStats": [{"v": "值", "k": "短标签"}, {"v": "值", "k": "短标签"}, {"v": "值", "k": "短标签"}],
                "openLoops": ["未收口事项 1", "未收口事项 2"],
                "nextFirstCut": "明日开工第一刀（清晰可执行指令）",
                "tiles": [
                    {
                        "id": f"d{day[-2:]}-1",
                        "track": sample_track,
                        "timeSpan": "HH:MM–HH:MM",
                        "title": "不超过12字标题",
                        "metric": "1 个核心量化徽章",
                        "summary": "24~44 字精华微注",
                        "gfx": "gates",
                        "origin": "起点短语",
                        "pivot": "破局折点短语",
                        "outcome": "封盘结果短语",
                        "proofFile": "真实证据文件名或 commit",
                        "evidenceIds": ["ev-..."],
                        "narrative": ["第1段：现场与踩坑/被否决退路", "第2段：破局动作与最终核验数字"],
                        "tacitLaw": "1 句可复用经验定律",
                        "proofLines": [{"t": "add", "s": "+ key metric from proofs.json"}],
                        "resumeCmd": "一键复制的续接指令",
                        "starText": "1 句可进履历的 STAR 战绩",
                    }
                ],
            }
        payload = {
            "day": day,
            "editorial_style": style,
            "projects": manifest.get("projects", []),
            "flow_minutes": manifest.get("flow_minutes", 0),
            "tier_a_proofs": proofs[:40],
            "tier_b_decisions": decisions[:50],
            "tier_c_open_leads": open_leads[:25],
        }
        if style == "english":
            prompt = (
                f"Compile the frozen {day} substrate bundle below into strict FolioDayV2 JSON in crisp English.\n"
                f"Schema example:\n{json.dumps(schema_example, ensure_ascii=False)}\n\n"
                f"Frozen bundle:\n{json.dumps(payload, ensure_ascii=False)}"
            )
            if repair_note:
                prompt += f"\n\nPrevious output failed hard validation. Fix and re-emit full JSON: {repair_note}"
            return prompt
        prompt = (
            f"请把以下 {day} 冻结原料包编译为严格的 FolioDayV2 JSON。\n"
            f"JSON 结构样例：\n{json.dumps(schema_example, ensure_ascii=False)}\n\n"
            f"冻结原料包：\n{json.dumps(payload, ensure_ascii=False)}"
        )
        if repair_note:
            prompt += f"\n\n上一轮输出未通过硬校验，请修正后重新输出完整 JSON：{repair_note}"
        return prompt

    def save_manual_folio(self, day: str, folio_data: dict[str, Any]) -> FolioDayV2:
        """Validate and persist a human-edited FolioDayV2 with userEdited=True protection."""
        payload = dict(folio_data)
        labels = format_day_labels(day)
        existing = self.db.get_folio_v2(day) or {}
        bundle = self.db.get_substrate_bundle(day) or {}

        payload["id"] = day
        payload["shortDate"] = str(payload.get("shortDate") or existing.get("shortDate") or labels["shortDate"])
        payload["displayDate"] = str(payload.get("displayDate") or existing.get("displayDate") or labels["displayDate"])
        payload["weekday"] = str(payload.get("weekday") or existing.get("weekday") or labels["weekday"])
        if not payload.get("shippedLabel"):
            payload["shippedLabel"] = existing.get("shippedLabel") or f"{len(payload.get('tiles') or [])} 项封盘"
        if not payload.get("flowLabel"):
            payload["flowLabel"] = existing.get("flowLabel") or "FLOW ARCHIVED"
        if "spectrum" not in payload or payload["spectrum"] is None:
            payload["spectrum"] = existing.get("spectrum") or bundle.get("spectrum") or []

        bundle_sha = str(
            payload.get("bundleSha256")
            or existing.get("bundleSha256")
            or bundle.get("bundle_sha256")
            or "manual"
        )
        model = str(payload.get("compiledModel") or existing.get("compiledModel") or "manual")
        provider = str(payload.get("compiledProvider") or existing.get("compiledProvider") or "manual")
        compiled_at = _utc_now_iso()

        payload["userEdited"] = True
        payload["bundleSha256"] = bundle_sha
        payload["compiledModel"] = model
        payload["compiledProvider"] = provider
        payload["compiledAt"] = compiled_at
        payload["schemaVersion"] = 2

        bundles_dir, _folios_dir, _objects_store, _ledger_chain = self._storage_dirs()
        bundle_dir = bundles_dir / day
        manifest_dict = _load_json_safe(bundle_dir / "manifest.json", None) or bundle
        if not isinstance(manifest_dict, dict):
            manifest_dict = {}
        bundle_event_ids = self._collect_bundle_event_ids(day, bundle_dir, manifest_dict)
        folio = FolioDayV2.model_validate(payload)
        evidence_report = validate_evidence(folio, bundle_event_ids)
        return self._persist_folio(
            day,
            folio,
            op="manual_edit",
            author_kind="user",
            author_detail="user",
            bundle_sha=bundle_sha,
            day_root_hex=str(manifest_dict.get("day_root") or ""),
            prompt_digest_hex="",
            evidence_report=evidence_report,
            clear_crystallizations=True,
        )

    async def rewrite_day(
        self,
        day: str,
        instruction: str,
        current_folio: dict[str, Any] | None = None,
    ) -> FolioDayV2:
        """Apply a user editorial rewrite instruction using real LLM + raw day bundle context."""
        api_key, provider, base_url, model = self._require_key()
        clean_instruction = (instruction or "").strip()
        if not clean_instruction:
            raise ValueError("重编指令不能为空。")

        bundles_dir, folios_dir, _objects_store, _ledger_chain = self._storage_dirs()
        bundle_dir = bundles_dir / day
        base_folio = (
            current_folio
            or self.db.get_folio_v2(day)
            or _load_json_safe(folios_dir / f"{day}.json", None)
        )
        manifest = _load_json_safe(bundle_dir / "manifest.json", None) or self.db.get_substrate_bundle(day)
        if not base_folio and not manifest:
            raise FileNotFoundError(f"未找到 {day} 的现有画册或冻结原料包。")

        manifest_dict = manifest if isinstance(manifest, dict) else {}
        bundle_event_ids = self._collect_bundle_event_ids(day, bundle_dir, manifest_dict)
        curation_map = self._get_day_curation_map(day)
        proofs, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "proofs.json", []), curation_map)
        decisions, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "decisions.json", []), curation_map)
        open_leads, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "open_leads.json", []), curation_map)
        labels = format_day_labels(day)
        system_prompt = self._build_system_rewrite()

        context_payload = {
            "day": day,
            "instruction": clean_instruction,
            "current_folio": base_folio,
            "raw_bundle": {
                "projects": manifest_dict.get("projects", []),
                "flow_minutes": manifest_dict.get("flow_minutes", 0),
                "tier_a_proofs": proofs[:40],
                "tier_b_decisions": decisions[:50],
                "tier_c_open_leads": open_leads[:25],
            },
        }

        repair_note = ""
        last_err: Exception | None = None
        for _attempt in range(2):
            user_prompt = (
                f"请严格按用户指令对 {day} 的 FolioDayV2 画册进行定向重编，保留未受影响的已有编辑内容，"
                f"并输出完整 FolioDayV2 JSON：\n{json.dumps(context_payload, ensure_ascii=False)}"
            )
            if repair_note:
                user_prompt += f"\n\n上一轮 JSON 未通过 Schema 校验，请修正后重新输出完整 JSON：{repair_note}"
            raw = await self._invoke(api_key, provider, base_url, model, system_prompt, user_prompt)
            try:
                parsed = extract_json_block(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("LLM rewrite output JSON root must be an object.")
                base_dict = base_folio if isinstance(base_folio, dict) else {}
                bundle_sha = str(
                    manifest_dict.get("bundle_sha256")
                    or base_dict.get("bundleSha256")
                    or "rewrite"
                )
                parsed["id"] = day
                parsed["shortDate"] = parsed.get("shortDate") or base_dict.get("shortDate") or labels["shortDate"]
                parsed["displayDate"] = parsed.get("displayDate") or base_dict.get("displayDate") or labels["displayDate"]
                parsed["weekday"] = parsed.get("weekday") or base_dict.get("weekday") or labels["weekday"]
                parsed["spectrum"] = (
                    parsed.get("spectrum")
                    or base_dict.get("spectrum")
                    or manifest_dict.get("spectrum")
                    or []
                )
                parsed["flowLabel"] = parsed.get("flowLabel") or base_dict.get("flowLabel") or "FLOW ARCHIVED"
                parsed["shippedLabel"] = (
                    parsed.get("shippedLabel")
                    or base_dict.get("shippedLabel")
                    or f"{len(parsed.get('tiles') or [])} 项封盘"
                )
                parsed["userEdited"] = True
                parsed["bundleSha256"] = bundle_sha
                parsed["compiledModel"] = model
                parsed["compiledProvider"] = provider
                parsed["compiledAt"] = _utc_now_iso()
                parsed["schemaVersion"] = 2

                folio = FolioDayV2.model_validate(parsed)
                evidence_report = validate_evidence(folio, bundle_event_ids)
                p_digest = compute_prompt_digest(system_prompt, user_prompt)
                return self._persist_folio(
                    day,
                    folio,
                    op="rewrite",
                    author_kind="model",
                    author_detail=f"{provider}:{model}",
                    bundle_sha=bundle_sha,
                    day_root_hex=str(manifest_dict.get("day_root") or ""),
                    prompt_digest_hex=p_digest,
                    evidence_report=evidence_report,
                    clear_crystallizations=True,
                )
            except (ValidationError, ValueError) as exc:
                last_err = exc
                repair_note = str(exc)[:300]
                continue

        raise RuntimeError(f"Failed to rewrite valid FolioDayV2 for {day}: {last_err}")

    async def compile_day(self, day: str, *, force: bool = False) -> FolioDayV2:
        if not force:
            cached_pre = self.db.get_folio_v2(day)
            if cached_pre and self._is_folio_user_protected(day, cached_pre):
                return FolioDayV2.model_validate(cached_pre)

        api_key, provider, base_url, model = self._require_key()
        bundles_dir, _folios_dir, _objects_store, _ledger_chain = self._storage_dirs()
        bundle_dir = bundles_dir / day
        manifest = _load_json_safe(bundle_dir / "manifest.json", None) or self.db.get_substrate_bundle(day)
        if not manifest:
            raise FileNotFoundError(f"未找到 {day} 的冻结原料包，请先执行原料扫描（tacit substrate）。")

        manifest_dict = manifest if isinstance(manifest, dict) else {}
        bundle_sha = str(manifest_dict.get("bundle_sha256") or "")
        manifest_day_root = str(manifest_dict.get("day_root") or "")
        if not force:
            cached = self.db.get_folio_v2(day)
            if cached:
                if self._is_folio_user_protected(day, cached):
                    return FolioDayV2.model_validate(cached)
                cached_bundle_sha = str(cached.get("bundleSha256") or "")
                cached_day_root = str(cached.get("day_root") or "")
                if not cached_day_root:
                    head_rev = str(cached.get("headRev") or "")
                    if head_rev:
                        for rev in self.db.get_folio_revisions_rows(day):
                            if rev.get("rev_id") == head_rev:
                                cached_day_root = str(rev.get("day_root") or "")
                                break
                if manifest_day_root and cached_day_root and cached_day_root == manifest_day_root:
                    return FolioDayV2.model_validate(cached)
                has_distinct_v3_root = bool(cached_day_root and cached_day_root != cached_bundle_sha)
                if not (manifest_day_root and has_distinct_v3_root) and bundle_sha and cached_bundle_sha == bundle_sha:
                    return FolioDayV2.model_validate(cached)

        bundle_event_ids = self._collect_bundle_event_ids(day, bundle_dir, manifest_dict)
        curation_map = self._get_day_curation_map(day)
        proofs, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "proofs.json", []), curation_map)
        decisions, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "decisions.json", []), curation_map)
        open_leads, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "open_leads.json", []), curation_map)
        style = self._editorial_style()
        max_title_len = 36 if style == "english" else 14
        labels = format_day_labels(day)
        flow_m = int(manifest_dict.get("flow_minutes") or 0)
        default_flow_lbl = f"DEEP FLOW {flow_m // 60}h {flow_m % 60:02d}m" if flow_m > 0 else "FLOW ARCHIVED"
        system_folio = self._build_system_folio()

        repair_note = ""
        last_err: Exception | None = None
        for attempt in range(2):
            user_prompt = self._build_day_prompt(day, manifest_dict, proofs, decisions, open_leads, repair_note)
            raw = await self._invoke(api_key, provider, base_url, model, system_folio, user_prompt)
            try:
                parsed = extract_json_block(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("LLM output JSON root must be an object.")
                parsed["id"] = day
                parsed["shortDate"] = parsed.get("shortDate") or labels["shortDate"]
                parsed["displayDate"] = parsed.get("displayDate") or labels["displayDate"]
                parsed["weekday"] = parsed.get("weekday") or labels["weekday"]
                parsed["spectrum"] = manifest_dict.get("spectrum") or parsed.get("spectrum") or []
                parsed["flowLabel"] = parsed.get("flowLabel") or default_flow_lbl
                if style == "english":
                    parsed["shippedLabel"] = (
                        parsed.get("shippedLabel")
                        or f"{len(parsed.get('tiles') or [])} shipped"
                    )
                else:
                    parsed["shippedLabel"] = (
                        parsed.get("shippedLabel")
                        if int(manifest_dict.get("tier_a_count") or 0) == 0 and parsed.get("shippedLabel")
                        else f"{len(parsed.get('tiles') or [])} 项封盘"
                    )
                parsed["userEdited"] = False
                parsed["bundleSha256"] = bundle_sha
                parsed["compiledModel"] = model
                parsed["compiledProvider"] = provider
                parsed["compiledAt"] = _utc_now_iso()
                parsed["schemaVersion"] = 2

                folio = FolioDayV2.model_validate(parsed)
                issues = _validate_editorial_constraints(folio, editorial_style=style)
                evidence_report = validate_evidence(folio, bundle_event_ids)
                repair_parts = list(issues)
                if (
                    attempt == 0
                    and bundle_event_ids
                    and float(evidence_report.get("coverage", 1.0))
                    < float(self.config.ledger.min_evidence_coverage)
                ):
                    missing_tiles = [
                        tid
                        for tid, stat in (evidence_report.get("tiles") or {}).items()
                        if int(stat.get("valid", 0)) == 0
                    ]
                    if missing_tiles:
                        repair_parts.append(
                            f"tiles missing valid evidenceIds from bundle: {', '.join(missing_tiles)}"
                        )
                if repair_parts and attempt == 0:
                    repair_note = "; ".join(repair_parts)
                    continue
                if issues:
                    # Final safety clamp on title length only if second attempt still slightly long.
                    for tile in folio.tiles:
                        tile.title = tile.title.replace("`", "")[:max_title_len].strip()
                    folio.headline = folio.headline.replace("`", "").strip()

                p_digest = compute_prompt_digest(system_folio, user_prompt)
                return self._persist_folio(
                    day,
                    folio,
                    op="compile",
                    author_kind="model",
                    author_detail=f"{provider}:{model}",
                    bundle_sha=bundle_sha,
                    day_root_hex=manifest_day_root,
                    prompt_digest_hex=p_digest,
                    evidence_report=evidence_report,
                    clear_crystallizations=False,
                )
            except (ValidationError, ValueError) as exc:
                last_err = exc
                repair_note = str(exc)[:300]
                continue

        raise RuntimeError(f"Failed to compile valid FolioDayV2 for {day}: {last_err}")

    async def compile_days(self, *, days: int = 8, force: bool = False) -> list[FolioDayV2]:
        import asyncio

        self._require_key()
        bundles = self.db.list_substrate_bundles(limit=max(1, days))
        if not bundles:
            return []
        target_days = [str(b.get("day") or "") for b in bundles[:days] if b.get("day")]
        sem = asyncio.Semaphore(3)

        async def _run(day_str: str) -> FolioDayV2:
            async with sem:
                return await self.compile_day(day_str, force=force)

        return list(await asyncio.gather(*(_run(d) for d in target_days)))

    async def crystallize(
        self,
        *,
        days: int = 5,
        start_day: str = "",
        end_day: str = "",
        force: bool = False,
    ) -> CrystallizeReportV2:
        api_key, provider, base_url, model = self._require_key()
        s_day = (start_day or "").strip()
        e_day = (end_day or "").strip()
        use_range = bool(s_day and e_day)

        if use_range:
            folios = self.db.list_folios_v2(limit=365, start_day=s_day, end_day=e_day)
        else:
            folios = self.db.list_folios_v2(limit=max(1, days))
        if not folios:
            raise RuntimeError("尚无已编译画册，请先用 API Key 编译至少 1 天再执行结晶。")

        covered = [str(f.get("id") or "") for f in folios if f.get("id")]
        digest = hashlib.sha256(
            json.dumps([(f.get("id"), f.get("bundleSha256")) for f in folios], ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        if use_range:
            cache_key = f"crystal:range:{s_day}:{e_day}:{digest}"
            label = f"{s_day} – {e_day}"
        else:
            cache_key = f"crystal:{days}:{digest}"
            label = f"{covered[-1]} – {covered[0]}" if len(covered) > 1 else covered[0]

        if not force:
            cached = self.db.get_crystallization_v2(cache_key)
            if cached:
                return CrystallizeReportV2.model_validate(cached)

        compact = [
            {
                "day": f.get("id"),
                "headline": f.get("headline"),
                "tiles": [
                    {
                        "track": t.get("track"),
                        "title": t.get("title"),
                        "metric": t.get("metric"),
                        "summary": t.get("summary"),
                        "starText": t.get("starText"),
                    }
                    for t in (f.get("tiles") or [])
                ],
            }
            for f in folios
        ]
        user = f"周期：{label}\n核验战果：\n{json.dumps(compact, ensure_ascii=False)}"
        raw = await self._invoke(api_key, provider, base_url, model, _SYSTEM_CRYSTALLIZE, user)
        parsed = extract_json_block(raw)
        if not isinstance(parsed, dict) or not parsed.get("weekly") or not parsed.get("star"):
            raise RuntimeError("LLM crystallization output missing weekly/star fields.")

        report = CrystallizeReportV2(
            windowLabel=label,
            weekly=str(parsed["weekly"]).strip(),
            star=str(parsed["star"]).strip(),
            compiledModel=model,
            compiledProvider=provider,
            compiledAt=_utc_now_iso(),
            daysCovered=covered,
        )
        self.db.upsert_crystallization_v2(cache_key, label, report.model_dump(), report.compiledAt)
        return report

    async def crystallize_period(
        self,
        period: Literal["week", "month", "quarter"] = "week",
        *,
        start_day: str = "",
        end_day: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        """Crystallize a week/month/quarter summary incorporating knowledge changes, cached by head_rev digest."""
        clean_period = period if period in ("week", "month", "quarter") else "week"
        s_day = (start_day or "").strip()[:10]
        e_day = (end_day or "").strip()[:10]
        if s_day and e_day:
            if s_day > e_day:
                s_day, e_day = e_day, s_day
        else:
            latest_folios = self.db.list_folios_v2(limit=1)
            if latest_folios and latest_folios[0].get("id"):
                anchor_day = str(latest_folios[0]["id"])[:10]
            else:
                try:
                    tz = ZoneInfo(self.config.timezone)
                except Exception:
                    tz = timezone.utc
                anchor_day = datetime.now(tz).strftime("%Y-%m-%d")
            s_day, e_day = _period_bounds(clean_period, anchor_day)

        folios = self.db.list_folios_v2(limit=365, start_day=s_day, end_day=e_day)
        if not folios:
            raise RuntimeError("尚无已编译画册，请先用 API Key 编译至少 1 天再执行结晶。")

        covered = [str(f.get("id") or "") for f in folios if f.get("id")]
        head_pairs = sorted(
            (str(f.get("id") or ""), str(f.get("headRev") or f.get("bundleSha256") or ""))
            for f in folios
        )
        head_digest = hashlib.sha256(
            json.dumps(head_pairs, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        cache_key = f"crystal_period:{clean_period}:{s_day}:{e_day}:{head_digest}"
        label = f"{s_day} – {e_day}"

        if not force:
            cached = self.db.get_crystallization_v2(cache_key)
            if cached:
                return cached

        api_key, provider, base_url, model = self._require_key()

        k_store = KnowledgeStore(self.db)
        inv_items: list[dict[str, Any]] = []
        cursor = ""
        while True:
            page = k_store.list_items(kind="invariant", cursor=cursor, limit=200)
            inv_items.extend(page["items"])
            cursor = page["next_cursor"]
            if not cursor:
                break
        new_invariants = [
            it
            for it in inv_items
            if it.get("status") in {"candidate", "active"}
            and (
                (s_day <= str(it.get("valid_from") or "")[:10] <= e_day)
                or (s_day <= str(it.get("recorded_at") or "")[:10] <= e_day)
            )
        ]

        timeline = k_store.get_timeline(limit=500)
        window_events = [
            ev
            for ev in timeline
            if s_day <= str(ev.get("event_at") or ev.get("updated_at") or "")[:10] <= e_day
        ]
        superseded = [ev for ev in window_events if ev.get("status") == "superseded"]
        falsified = [ev for ev in window_events if ev.get("status") == "falsified"]
        resolved_loops = [
            ev
            for ev in window_events
            if ev.get("kind") == "open_loop" and ev.get("status") == "resolved"
        ]

        knowledge_changes = {
            "new_invariants": [
                {
                    "item_id": it["item_id"],
                    "title": it["title"],
                    "project": it["project"],
                    "valid_from": it["valid_from"],
                }
                for it in new_invariants[:30]
            ],
            "superseded": [
                {
                    "item_id": it["item_id"],
                    "title": it["title"],
                    "reason": str(it.get("reason") or ""),
                    "event_at": str(it.get("event_at") or ""),
                }
                for it in superseded[:20]
            ],
            "falsified": [
                {
                    "item_id": it["item_id"],
                    "title": it["title"],
                    "reason": str(it.get("reason") or ""),
                    "event_at": str(it.get("event_at") or ""),
                }
                for it in falsified[:20]
            ],
            "resolved_open_loops": [
                {
                    "item_id": it["item_id"],
                    "title": it["title"],
                    "reason": str(it.get("reason") or ""),
                    "event_at": str(it.get("event_at") or ""),
                }
                for it in resolved_loops[:20]
            ],
        }

        compact_folios = [
            {
                "day": f.get("id"),
                "headline": f.get("headline"),
                "dayThesis": f.get("dayThesis"),
                "tiles": [
                    {
                        "track": t.get("track"),
                        "title": t.get("title"),
                        "metric": t.get("metric"),
                        "summary": t.get("summary"),
                        "tacitLaw": t.get("tacitLaw"),
                        "starText": t.get("starText"),
                    }
                    for t in (f.get("tiles") or [])
                ],
            }
            for f in folios
        ]
        user = (
            f"周期类型：{clean_period}\n"
            f"时间范围：{label}\n"
            f"核验画册：\n{json.dumps(compact_folios, ensure_ascii=False)}\n\n"
            f"知识演进（新增定律/被替代/被证伪/已关闭待办）：\n{json.dumps(knowledge_changes, ensure_ascii=False)}"
        )
        raw = await self._invoke(api_key, provider, base_url, model, _SYSTEM_CRYSTALLIZE_PERIOD, user)
        parsed = extract_json_block(raw)
        if not isinstance(parsed, dict):
            raise RuntimeError("LLM period crystallization output must be a JSON object.")
        summary_text = str(parsed.get("summary") or parsed.get("weekly") or "").strip()
        weekly_text = str(parsed.get("weekly") or summary_text).strip()
        star_text = str(parsed.get("star") or "").strip()
        if not summary_text or not star_text:
            raise RuntimeError("LLM period crystallization output missing summary/star fields.")
        themes = [str(x).strip() for x in (parsed.get("themes") or []) if str(x).strip()][:12]
        highlights = [
            str(x).strip() for x in (parsed.get("knowledge_highlights") or []) if str(x).strip()
        ][:12]

        result: dict[str, Any] = {
            "period": clean_period,
            "startDay": s_day,
            "endDay": e_day,
            "windowLabel": label,
            "summary": summary_text,
            "weekly": weekly_text,
            "star": star_text,
            "themes": themes,
            "knowledgeHighlights": highlights,
            "knowledgeChanges": knowledge_changes,
            "daysCovered": covered,
            "folioHeadDigest": head_digest,
            "compiledModel": model,
            "compiledProvider": provider,
            "compiledAt": _utc_now_iso(),
        }
        self.db.upsert_crystallization_v2(cache_key, label, result, result["compiledAt"])
        return result

    def get_cached_crystallization(
        self,
        *,
        days: int = 8,
        start_day: str = "",
        end_day: str = "",
    ) -> CrystallizeReportV2 | None:
        """Return cached crystallization matching the current compiled folios without invoking LLM."""
        s_day = (start_day or "").strip()
        e_day = (end_day or "").strip()
        if s_day and e_day:
            folios = self.db.list_folios_v2(limit=365, start_day=s_day, end_day=e_day)
            if not folios:
                return None
            digest = hashlib.sha256(
                json.dumps([(f.get("id"), f.get("bundleSha256")) for f in folios], ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
            cached = self.db.get_crystallization_v2(f"crystal:range:{s_day}:{e_day}:{digest}")
            if cached:
                return CrystallizeReportV2.model_validate(cached)
            return None

        folios = self.db.list_folios_v2(limit=max(1, days))
        if not folios:
            return None
        digest = hashlib.sha256(
            json.dumps([(f.get("id"), f.get("bundleSha256")) for f in folios], ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        for candidate_days in dict.fromkeys([days, len(folios), 8, 7, 5]):
            cached = self.db.get_crystallization_v2(f"crystal:{candidate_days}:{digest}")
            if cached:
                return CrystallizeReportV2.model_validate(cached)
        return None
