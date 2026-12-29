"""Runtime LLM Folio compiler (Anthropic native + Gemini native + OpenAI-compatible + local CLI, zero offline fake fallback)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from tacit.core.config import (
    DEFAULT_TRACKS,
    TacitConfig,
    TrackConfigItem,
    get_bundles_dir,
    get_folios_dir,
    is_local_keyless_url,
    load_config,
    resolve_runtime_api_key,
)
from tacit.core.db import TacitDB
from tacit.council.gateway import extract_json_block
from tacit.council.verifier import find_slop_terms
from tacit.folio.schema import (
    ApiKeyRequiredError,
    CrystallizeReportV2,
    FolioDayV2,
    format_day_labels,
)

GEMINI_DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"
ANTHROPIC_DEFAULT_BASE = "https://api.anthropic.com"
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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _redact_key(msg: str, key: str) -> str:
    if key and len(key) >= 6:
        return msg.replace(key, "[REDACTED]")
    return msg


def _resolve_backend(cfg: TacitConfig, api_key: str) -> tuple[str, str, str]:
    """Return (provider, base_url, model) for runtime Folio compilation."""
    base = (cfg.gateway.base_url or "").strip().rstrip("/")
    model = (cfg.gateway.model_folio or "").strip() or (cfg.gateway.model_specialist or "gemini-2.5-flash")
    provider = cfg.gateway.provider

    if provider == "local_cli":
        cmd = (cfg.gateway.local_cli_command or "codex").strip() or "codex"
        return "local_cli", "", f"cli:{cmd}"

    if provider == "anthropic_native" or (
        api_key.startswith("sk-ant-")
        and not any(x in base.lower() for x in ("openai", "deepseek", "googleapis"))
    ):
        if not base or any(x in base.lower() for x in ("openai.com", "googleapis.com")):
            base = ANTHROPIC_DEFAULT_BASE
        if not model or model.startswith(("gpt-", "gemini-", "deepseek-")):
            model = "claude-sonnet-4-20250514"
        return "anthropic_native", base, model

    if provider == "gemini_native" or (
        api_key.startswith("AIza") and "openai" not in base.lower() and "deepseek" not in base.lower()
    ):
        if not base or "openai.com" in base.lower():
            base = GEMINI_DEFAULT_BASE
        if model.startswith("gpt-"):
            model = "gemini-2.5-flash"
        return "gemini_native", base, model

    if not base:
        base = "https://api.openai.com/v1"
    return "openai_compatible", base, model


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


async def _call_gemini_native(
    *,
    base_url: str,
    model: str,
    api_key: str,
    system: str,
    user: str,
    timeout_s: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    endpoint = f"{base_url.rstrip('/')}/models/{model}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": 0.25, "responseMimeType": "application/json"},
    }
    async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
        resp = await client.post(endpoint, headers=headers, json=body)
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {_redact_key(resp.text[:280], api_key)}")
    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini API returned empty candidates.")
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
    if not text:
        raise RuntimeError("Gemini API returned empty text payload.")
    return text


async def _call_anthropic_native(
    *,
    base_url: str,
    model: str,
    api_key: str,
    system: str,
    user: str,
    timeout_s: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    base = base_url.rstrip("/")
    endpoint = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    body = {
        "model": model,
        "max_tokens": 4096,
        "temperature": 0.25,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
        resp = await client.post(endpoint, headers=headers, json=body)
    if resp.status_code != 200:
        raise RuntimeError(f"Anthropic API HTTP {resp.status_code}: {_redact_key(resp.text[:280], api_key)}")
    data = resp.json()
    blocks = data.get("content") or []
    if not isinstance(blocks, list):
        raise RuntimeError("Anthropic API returned invalid content payload.")
    text = "\n".join(
        str(b.get("text") or "")
        for b in blocks
        if isinstance(b, dict) and b.get("type", "text") == "text"
    ).strip()
    if not text:
        raise RuntimeError("Anthropic API returned empty text payload.")
    return text


async def _call_local_cli(
    *,
    cli_command: str,
    system: str,
    user: str,
    timeout_s: float,
) -> str:
    cmd_name = (cli_command or "codex").strip() or "codex"
    exe = shutil.which(cmd_name)
    if not exe:
        raise ApiKeyRequiredError(
            f"未在 PATH 中找到本机命令 {cli_command!r}，请先安装登录或改配 API Key。"
        )
    full_prompt = (
        f"{system.strip()}\n\n{user.strip()}\n\n"
        "IMPORTANT: Output ONLY a single valid JSON object with no surrounding prose."
    )
    exe_low = Path(exe).name.lower()
    if "claude" in exe_low:
        args = [exe, "-p"]
    elif "codex" in exe_low:
        args = [exe, "exec", "--sandbox", "read-only", "-"]
    elif "gemini" in exe_low:
        args = [exe, "-p", "Respond with valid JSON only."]
    else:
        args = [exe]
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(full_prompt.encode("utf-8")),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError as exc:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise RuntimeError(f"Local CLI {cmd_name!r} timed out after {timeout_s:.1f}s.") from exc
    stdout_text = stdout_b.decode("utf-8", errors="replace").strip()
    stderr_text = stderr_b.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        preview = (stderr_text or stdout_text)[:280]
        raise RuntimeError(f"Local CLI {cmd_name!r} exited {proc.returncode}: {preview}")
    if not stdout_text:
        raise RuntimeError(f"Local CLI {cmd_name!r} returned empty stdout.")
    return stdout_text


async def _call_openai_compatible(
    *,
    base_url: str,
    model: str,
    api_key: str,
    system: str,
    user: str,
    timeout_s: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    elif not is_local_keyless_url(base_url):
        headers["Authorization"] = "Bearer "
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.25,
        "response_format": {"type": "json_object"},
    }
    if model.lower().startswith("deepseek-"):
        payload["thinking"] = {"type": "disabled"}
    async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
        resp = await client.post(endpoint, headers=headers, json=payload)
        if resp.status_code in (400, 422):
            err_low = resp.text.lower()
            retried = False
            if "thinking" in payload and "thinking" in err_low:
                payload.pop("thinking", None)
                retried = True
            if "response_format" in payload and "response_format" in err_low:
                payload.pop("response_format", None)
                retried = True
            if retried:
                resp = await client.post(endpoint, headers=headers, json=payload)
    if resp.status_code != 200:
        raise RuntimeError(f"LLM API HTTP {resp.status_code}: {_redact_key(resp.text[:280], api_key)}")
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("LLM API returned empty choices.")
    content = (choices[0].get("message") or {}).get("content", "")
    if isinstance(content, list):
        content = "\n".join(str(x.get("text") or "") for x in content if isinstance(x, dict))
    text = str(content or "").strip()
    if not text:
        raise RuntimeError("LLM API returned empty completion content.")
    return text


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
    if provider == "local_cli":
        cli_command = (cfg.gateway.local_cli_command or "codex").strip() or "codex"
        raw = await _call_local_cli(
            cli_command=cli_command,
            system="Respond with valid JSON only.",
            user=ping_user,
            timeout_s=min(60.0, float(cfg.gateway.timeout_seconds)),
        )
    elif provider == "anthropic_native":
        raw = await _call_anthropic_native(
            base_url=base_url,
            model=model,
            api_key=api_key,
            system="Respond with valid JSON only.",
            user=ping_user,
            timeout_s=min(30.0, float(cfg.gateway.timeout_seconds)),
            transport=transport,
        )
    elif provider == "gemini_native":
        raw = await _call_gemini_native(
            base_url=base_url,
            model=model,
            api_key=api_key,
            system="Respond with valid JSON only.",
            user=ping_user,
            timeout_s=min(30.0, float(cfg.gateway.timeout_seconds)),
            transport=transport,
        )
    else:
        raw = await _call_openai_compatible(
            base_url=base_url,
            model=model,
            api_key=api_key,
            system="Respond with valid JSON only.",
            user=ping_user,
            timeout_s=min(30.0, float(cfg.gateway.timeout_seconds)),
            transport=transport,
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
        if provider == "local_cli":
            cli_command = (self.config.gateway.local_cli_command or "codex").strip() or "codex"
            return await _call_local_cli(
                cli_command=cli_command,
                system=system,
                user=user,
                timeout_s=timeout_s,
            )
        if provider == "anthropic_native":
            return await _call_anthropic_native(
                base_url=base_url,
                model=model,
                api_key=api_key,
                system=system,
                user=user,
                timeout_s=timeout_s,
                transport=self.transport,
            )
        if provider == "gemini_native":
            return await _call_gemini_native(
                base_url=base_url,
                model=model,
                api_key=api_key,
                system=system,
                user=user,
                timeout_s=timeout_s,
                transport=self.transport,
            )
        return await _call_openai_compatible(
            base_url=base_url,
            model=model,
            api_key=api_key,
            system=system,
            user=user,
            timeout_s=timeout_s,
            transport=self.transport,
        )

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
        bundle_dir = get_bundles_dir() / day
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

        folio = FolioDayV2.model_validate(payload)
        data = folio.model_dump()
        _write_private_json(get_folios_dir() / f"{day}.json", data)
        self.db.upsert_folio_v2(day, bundle_sha, model, provider, data, compiled_at)
        self.db.clear_crystallizations_v2()
        return folio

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

        bundle_dir = get_bundles_dir() / day
        base_folio = (
            current_folio
            or self.db.get_folio_v2(day)
            or _load_json_safe(get_folios_dir() / f"{day}.json", None)
        )
        manifest = _load_json_safe(bundle_dir / "manifest.json", None) or self.db.get_substrate_bundle(day)
        if not base_folio and not manifest:
            raise FileNotFoundError(f"未找到 {day} 的现有画册或冻结原料包。")

        manifest_dict = manifest if isinstance(manifest, dict) else {}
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

                folio = FolioDayV2.model_validate(parsed)
                data = folio.model_dump()
                _write_private_json(get_folios_dir() / f"{day}.json", data)
                self.db.upsert_folio_v2(day, bundle_sha, model, provider, data, folio.compiledAt)
                self.db.clear_crystallizations_v2()
                return folio
            except (ValidationError, ValueError) as exc:
                last_err = exc
                repair_note = str(exc)[:300]
                continue

        raise RuntimeError(f"Failed to rewrite valid FolioDayV2 for {day}: {last_err}")

    async def compile_day(self, day: str, *, force: bool = False) -> FolioDayV2:
        if not force:
            cached_pre = self.db.get_folio_v2(day)
            if cached_pre and cached_pre.get("userEdited") is True:
                return FolioDayV2.model_validate(cached_pre)

        api_key, provider, base_url, model = self._require_key()
        bundle_dir = get_bundles_dir() / day
        manifest = _load_json_safe(bundle_dir / "manifest.json", None) or self.db.get_substrate_bundle(day)
        if not manifest:
            raise FileNotFoundError(f"未找到 {day} 的冻结原料包，请先执行原料扫描（tacit substrate）。")

        bundle_sha = str(manifest.get("bundle_sha256") or "")
        if not force:
            cached = self.db.get_folio_v2(day)
            if cached:
                if cached.get("userEdited") is True:
                    return FolioDayV2.model_validate(cached)
                if bundle_sha and cached.get("bundleSha256") == bundle_sha:
                    return FolioDayV2.model_validate(cached)

        curation_map = self._get_day_curation_map(day)
        proofs, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "proofs.json", []), curation_map)
        decisions, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "decisions.json", []), curation_map)
        open_leads, _, _ = _prepare_bundle_items(_load_json_safe(bundle_dir / "open_leads.json", []), curation_map)
        style = self._editorial_style()
        max_title_len = 36 if style == "english" else 14
        labels = format_day_labels(day)
        flow_m = int(manifest.get("flow_minutes") or 0)
        default_flow_lbl = f"DEEP FLOW {flow_m // 60}h {flow_m % 60:02d}m" if flow_m > 0 else "FLOW ARCHIVED"
        system_folio = self._build_system_folio()

        repair_note = ""
        last_err: Exception | None = None
        for attempt in range(2):
            user_prompt = self._build_day_prompt(day, manifest, proofs, decisions, open_leads, repair_note)
            raw = await self._invoke(api_key, provider, base_url, model, system_folio, user_prompt)
            try:
                parsed = extract_json_block(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("LLM output JSON root must be an object.")
                parsed["id"] = day
                parsed["shortDate"] = parsed.get("shortDate") or labels["shortDate"]
                parsed["displayDate"] = parsed.get("displayDate") or labels["displayDate"]
                parsed["weekday"] = parsed.get("weekday") or labels["weekday"]
                parsed["spectrum"] = manifest.get("spectrum") or parsed.get("spectrum") or []
                parsed["flowLabel"] = parsed.get("flowLabel") or default_flow_lbl
                if style == "english":
                    parsed["shippedLabel"] = (
                        parsed.get("shippedLabel")
                        or f"{len(parsed.get('tiles') or [])} shipped"
                    )
                else:
                    parsed["shippedLabel"] = (
                        parsed.get("shippedLabel")
                        if int(manifest.get("tier_a_count") or 0) == 0 and parsed.get("shippedLabel")
                        else f"{len(parsed.get('tiles') or [])} 项封盘"
                    )
                parsed["userEdited"] = False
                parsed["bundleSha256"] = bundle_sha
                parsed["compiledModel"] = model
                parsed["compiledProvider"] = provider
                parsed["compiledAt"] = _utc_now_iso()

                folio = FolioDayV2.model_validate(parsed)
                issues = _validate_editorial_constraints(folio, editorial_style=style)
                if issues and attempt == 0:
                    repair_note = "; ".join(issues)
                    continue
                if issues:
                    # Final safety clamp on title length only if second attempt still slightly long.
                    for tile in folio.tiles:
                        tile.title = tile.title.replace("`", "")[:max_title_len].strip()
                    folio.headline = folio.headline.replace("`", "").strip()

                data = folio.model_dump()
                _write_private_json(get_folios_dir() / f"{day}.json", data)
                self.db.upsert_folio_v2(day, bundle_sha, model, provider, data, folio.compiledAt)
                return folio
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
