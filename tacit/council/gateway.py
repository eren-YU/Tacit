"""LLM gateway abstractions: OpenAI-compatible, local CLI bridge, and offline structural fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import httpx

from tacit.core.config import GatewayConfig
from tacit.council.verifier import find_slop_terms

logger = logging.getLogger(__name__)

PAYLOAD_START_TAG = "<TACIT_JSON_PAYLOAD>"
PAYLOAD_END_TAG = "</TACIT_JSON_PAYLOAD>"

_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*\n(.*?)```", re.DOTALL)


@dataclass
class GatewayResponse:
    text: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    model: str
    provider: str


def _redact_secret(message: str, secret: str) -> str:
    if secret and len(secret) >= 6:
        return message.replace(secret, "[REDACTED]")
    return message


def _scan_balanced_json(text: str) -> Any:
    """Scan text for balanced JSON object/array spans respecting string escapes."""
    length = len(text)
    for start in range(length):
        opener = text[start]
        if opener not in "{[":
            continue
        closer = "}" if opener == "{" else "]"
        depth = 0
        in_string = False
        escape = False
        for idx in range(start, length):
            ch = text[idx]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    candidate = text[start : idx + 1]
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        break
    raise ValueError(f"Could not extract valid JSON block from text: {text[:180]!r}")


def extract_json_block(text: str) -> Any:
    """Robustly extract a JSON object or array from raw text or markdown code fences."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("Cannot extract JSON from empty text.")

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    for match in _FENCE_RE.finditer(cleaned):
        block = match.group(1).strip()
        if not block:
            continue
        try:
            return json.loads(block)
        except json.JSONDecodeError:
            try:
                return _scan_balanced_json(block)
            except ValueError:
                continue

    return _scan_balanced_json(cleaned)


class BaseLLMGateway(ABC):
    """Abstract async gateway used by all council seats."""

    provider_name: str = "unknown"

    @abstractmethod
    async def complete(
        self,
        system: str,
        user: str,
        *,
        model_slot: str = "specialist",
        json_mode: bool = False,
    ) -> GatewayResponse:
        """Send a single structured prompt to the underlying model backend."""

    @abstractmethod
    async def test_connection(self) -> dict[str, Any]:
        """Run a lightweight connectivity check without exposing secrets."""


class OpenAICompatibleGateway(BaseLLMGateway):
    """Async OpenAI-compatible Chat Completions gateway with concurrency limits and retries."""

    provider_name = "openai_compatible"

    def __init__(self, config: GatewayConfig) -> None:
        self.config = config
        self._semaphore = asyncio.Semaphore(max(1, config.concurrency))

    def _model_for_slot(self, model_slot: str) -> str:
        if model_slot == "archaeologist":
            return self.config.model_archaeologist
        if model_slot == "red_team":
            return self.config.model_red_team
        return self.config.model_specialist

    @staticmethod
    def _extract_content(message: dict[str, Any]) -> str:
        # Deliberately read only final message content; never touch hidden reasoning/thinking fields.
        content = message.get("content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif isinstance(item, str):
                    parts.append(item)
            return "\n".join(parts)
        return str(content or "")

    async def complete(
        self,
        system: str,
        user: str,
        *,
        model_slot: str = "specialist",
        json_mode: bool = False,
    ) -> GatewayResponse:
        model = self._model_for_slot(model_slot)
        endpoint = f"{self.config.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.config.temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        async with self._semaphore:
            data = await self._post_with_retry(endpoint, headers, payload, json_mode=json_mode)

        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("Upstream LLM gateway returned empty choices list.")
        message = choices[0].get("message") or {}
        text = self._extract_content(message)

        usage = data.get("usage") or {}
        input_tokens = int(usage.get("prompt_tokens") or 0)
        output_tokens = int(usage.get("completion_tokens") or 0)
        total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens))

        return GatewayResponse(
            text=text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            model=str(data.get("model") or model),
            provider=self.provider_name,
        )

    async def _post_with_retry(
        self,
        endpoint: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        *,
        json_mode: bool,
    ) -> dict[str, Any]:
        tried_without_response_format = False
        retries_left = 1

        async with httpx.AsyncClient(timeout=float(self.config.timeout_seconds)) as client:
            while True:
                try:
                    resp = await client.post(endpoint, headers=headers, json=payload)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if retries_left > 0:
                        retries_left -= 1
                        await asyncio.sleep(1.0)
                        continue
                    safe_err = _redact_secret(str(exc), self.config.api_key)
                    raise RuntimeError(f"LLM gateway request failed: {safe_err}") from None

                if resp.status_code == 200:
                    return resp.json()

                body_preview = _redact_secret(resp.text[:320], self.config.api_key)

                # Graceful fallback if an OpenAI-compatible provider rejects response_format
                if (
                    json_mode
                    and not tried_without_response_format
                    and resp.status_code in (400, 422)
                    and ("response_format" in body_preview.lower() or "json_object" in body_preview.lower())
                ):
                    logger.info("Gateway rejected response_format; retrying without json_mode.")
                    payload = {k: v for k, v in payload.items() if k != "response_format"}
                    tried_without_response_format = True
                    continue

                if resp.status_code in (429, 500, 502, 503, 504) and retries_left > 0:
                    retries_left -= 1
                    retry_after = resp.headers.get("Retry-After", "")
                    delay = 1.2
                    if retry_after.isdigit():
                        delay = min(5.0, float(retry_after))
                    await asyncio.sleep(delay)
                    continue

                raise RuntimeError(
                    f"LLM gateway HTTP {resp.status_code} at {self.config.base_url.rstrip('/')}: {body_preview}"
                )

    async def test_connection(self) -> dict[str, Any]:
        started = time.monotonic()
        model = self._model_for_slot("archaeologist")
        if not self.config.api_key.strip():
            return {
                "ok": False,
                "provider": self.provider_name,
                "model": model,
                "latency_ms": 0,
                "message": "API key is empty.",
            }
        endpoint = f"{self.config.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with OK only."}],
            "max_tokens": 16,
            "temperature": 0,
        }
        try:
            async with httpx.AsyncClient(timeout=min(20.0, float(self.config.timeout_seconds))) as client:
                resp = await client.post(endpoint, headers=headers, json=payload)
            latency_ms = int((time.monotonic() - started) * 1000)
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "ok": True,
                    "provider": self.provider_name,
                    "model": str(data.get("model") or model),
                    "latency_ms": latency_ms,
                    "message": "Connected successfully.",
                }
            detail = _redact_secret(resp.text[:240], self.config.api_key)
            return {
                "ok": False,
                "provider": self.provider_name,
                "model": model,
                "latency_ms": latency_ms,
                "message": f"HTTP {resp.status_code}: {detail}",
            }
        except Exception as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            return {
                "ok": False,
                "provider": self.provider_name,
                "model": model,
                "latency_ms": latency_ms,
                "message": _redact_secret(str(exc), self.config.api_key),
            }


class LocalCLIGateway(BaseLLMGateway):
    """Optional read-only bridge to a locally installed coding CLI (codex / claude)."""

    provider_name = "local_cli"

    def __init__(self, config: GatewayConfig) -> None:
        self.config = config
        self._semaphore = asyncio.Semaphore(max(1, min(config.concurrency, 2)))

    def _resolve_binary(self) -> tuple[str, list[str]]:
        cmd = (self.config.local_cli_command or "codex").strip()
        exe = shutil.which(cmd)
        if not exe:
            raise RuntimeError(
                f"Local CLI {cmd!r} not found in PATH. Install it or switch gateway provider to openai_compatible/offline."
            )
        base = os.path.basename(exe).lower()
        if "claude" in base:
            return exe, [exe, "-p"]
        if "codex" in base:
            return exe, [exe, "exec", "--sandbox", "read-only", "-"]
        return exe, [exe]

    async def complete(
        self,
        system: str,
        user: str,
        *,
        model_slot: str = "specialist",
        json_mode: bool = False,
    ) -> GatewayResponse:
        exe, args = self._resolve_binary()
        json_hint = "\n\nRespond with a single valid JSON object only." if json_mode else ""
        full_prompt = f"[SYSTEM]\n{system.strip()}\n\n[USER]\n{user.strip()}{json_hint}\n"

        async with self._semaphore:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(full_prompt.encode("utf-8")),
                    timeout=float(self.config.timeout_seconds),
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
                raise RuntimeError(
                    f"Local CLI {os.path.basename(exe)} timed out after {self.config.timeout_seconds}s."
                ) from None

        if proc.returncode != 0:
            err_msg = stderr_b.decode("utf-8", errors="replace").strip()[:320]
            raise RuntimeError(
                f"Local CLI {os.path.basename(exe)} exited with code {proc.returncode}: {err_msg}"
            )

        out_text = stdout_b.decode("utf-8", errors="replace").strip()
        in_est = max(1, len(full_prompt) // 4)
        out_est = max(1, len(out_text) // 4)
        return GatewayResponse(
            text=out_text,
            input_tokens=in_est,
            output_tokens=out_est,
            total_tokens=in_est + out_est,
            model=f"cli:{os.path.basename(exe)}",
            provider=self.provider_name,
        )

    async def test_connection(self) -> dict[str, Any]:
        cmd = (self.config.local_cli_command or "codex").strip()
        exe = shutil.which(cmd)
        if not exe:
            return {
                "ok": False,
                "provider": self.provider_name,
                "model": f"cli:{cmd}",
                "latency_ms": 0,
                "message": f"CLI executable {cmd!r} not found in PATH.",
            }
        return {
            "ok": True,
            "provider": self.provider_name,
            "model": f"cli:{os.path.basename(exe)}",
            "latency_ms": 0,
            "message": f"Found local CLI at {exe} (read-only invocation mode).",
        }


def _extract_embedded_payload(user: str) -> dict[str, Any]:
    if PAYLOAD_START_TAG in user and PAYLOAD_END_TAG in user:
        start = user.index(PAYLOAD_START_TAG) + len(PAYLOAD_START_TAG)
        end = user.index(PAYLOAD_END_TAG, start)
        raw = user[start:end].strip()
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    try:
        parsed = extract_json_block(user)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    return {}


def _slugify(text: str, fallback: str = "tacit-artifact") -> str:
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    if len(ascii_part) >= 4:
        return ascii_part[:48]
    return fallback


class OfflineStructuralGateway(BaseLLMGateway):
    """Deterministic zero-key fallback grounded strictly in the provided episode payload."""

    provider_name = "offline"

    def __init__(self, config: GatewayConfig | None = None) -> None:
        self.config = config or GatewayConfig(provider="offline")

    async def complete(
        self,
        system: str,
        user: str,
        *,
        model_slot: str = "specialist",
        json_mode: bool = False,
    ) -> GatewayResponse:
        payload = _extract_embedded_payload(user)
        stage = str(payload.get("stage", "")).strip()

        if stage == "archaeologist" or model_slot == "archaeologist":
            result = self._run_archaeologist(payload)
        elif stage == "red_team" or model_slot == "red_team":
            result = self._run_red_team(payload)
        elif stage in ("revise", "reforge"):
            result = self._run_revise(payload)
        else:
            result = self._run_specialist(payload)

        text = json.dumps(result, ensure_ascii=False, indent=2)
        in_est = max(1, (len(system) + len(user)) // 4)
        out_est = max(1, len(text) // 4)
        return GatewayResponse(
            text=text,
            input_tokens=in_est,
            output_tokens=out_est,
            total_tokens=in_est + out_est,
            model="offline-structural-v1",
            provider=self.provider_name,
        )

    @staticmethod
    def _episode_signal_score(ep: dict[str, Any]) -> float:
        dead_ends = ep.get("dead_ends") or []
        sources = ep.get("sources") or []
        return (
            len(dead_ends) * 4.0
            + float(ep.get("failure_count") or 0) * 2.0
            + float(ep.get("commit_count") or 0) * 2.0
            + len(sources) * 1.5
            + (3.0 if ep.get("invariant_learned") else 0.0)
            + (2.0 if ep.get("breakthrough_outcome") else 0.0)
        )

    def _run_archaeologist(self, payload: dict[str, Any]) -> dict[str, Any]:
        episodes = list(payload.get("episodes") or [])
        ranked = sorted(episodes, key=self._episode_signal_score, reverse=True)
        selected = ranked[:6]
        highlights: list[dict[str, Any]] = []
        for ep in selected:
            dead_ends = ep.get("dead_ends") or []
            anchor_ids = list(dict.fromkeys(ep.get("anchor_event_ids") or []))[:6]
            highlights.append(
                {
                    "episode_id": ep.get("episode_id", ""),
                    "project": ep.get("project", ""),
                    "title": ep.get("title", ""),
                    "signal_summary": (
                        f"异常触发: {ep.get('anomaly_trigger') or '未显式标注'} | "
                        f"死胡同: {len(dead_ends)} 条 | 失败: {ep.get('failure_count', 0)} 次 | "
                        f"提交: {ep.get('commit_count', 0)} 次"
                    ),
                    "core_invariant": ep.get("invariant_learned") or ep.get("breakthrough_outcome") or "",
                    "anchor_event_ids": anchor_ids,
                }
            )

        summary = (
            f"从 {len(episodes)} 个事件簇中离线结构化筛选出 {len(highlights)} 个高信噪比候选集群，"
            "优先保留包含死胡同证伪、失败恢复与提交验证的闭环轨迹。"
            if highlights
            else "当前时间窗口内未检测到满足高信噪比条件的事件簇。"
        )
        return {
            "briefing_summary": summary,
            "priority_episodes": highlights,
        }

    def _run_specialist(self, payload: dict[str, Any]) -> dict[str, Any]:
        proposal_type = str(payload.get("proposal_type") or "skill")
        episodes = list(payload.get("episodes") or [])
        if not episodes:
            return {"candidates": []}

        ranked = sorted(episodes, key=self._episode_signal_score, reverse=True)
        target_ep = ranked[0]
        # Prefer a distinct second episode if available and type is article/strategy
        if proposal_type == "article" and len(ranked) > 1:
            target_ep = ranked[1] if self._episode_signal_score(ranked[1]) >= 4 else ranked[0]
        elif proposal_type == "strategy" and len(ranked) > 2:
            target_ep = ranked[2] if self._episode_signal_score(ranked[2]) >= 4 else ranked[0]

        anchors = list(dict.fromkeys(target_ep.get("anchor_event_ids") or []))
        ep_id = str(target_ep.get("episode_id") or "")
        project = str(target_ep.get("project") or "workspace")
        ep_title = str(target_ep.get("title") or project)
        anomaly = str(target_ep.get("anomaly_trigger") or "轨迹中出现异常阻力或重复摩擦").strip()
        dead_ends = list(target_ep.get("dead_ends") or [])
        pivot = str(target_ep.get("pivot_signal") or "通过最小只读排查定位真实约束").strip()
        outcome = str(target_ep.get("breakthrough_outcome") or "完成关键修复或状态收敛").strip()
        invariant = str(target_ep.get("invariant_learned") or "").strip()
        sources = list(target_ep.get("sources") or [])
        cost_min = int(target_ep.get("counterfactual_cost_minutes") or target_ep.get("duration_minutes") or 0)
        failure_count = int(target_ep.get("failure_count") or 0)
        commit_count = int(target_ep.get("commit_count") or 0)

        for d in dead_ends:
            for eid in d.get("anchor_event_ids") or []:
                if eid and eid not in anchors:
                    anchors.append(eid)
        anchors = anchors[:8]

        dead_end_lines = (
            "\n".join(
                f"- **假设**: {d.get('hypothesis', '未记录')}\n"
                f"  - **证伪信号**: {d.get('failure_signal', '未记录')}\n"
                f"  - **为何失效**: {d.get('why_falsified') or '与真实约束冲突'}"
                for d in dead_ends[:4]
            )
            if dead_ends
            else "- 当前轨迹未显式记录多条被证伪分支，建议补齐失败证据后再固化。"
        )
        anchor_bullets = "\n".join(f"- `{eid}`" for eid in anchors[:6]) or "- 无"
        effective_invariant = invariant or outcome

        if proposal_type == "skill":
            slug = _slugify(f"{project}-guardrail", "workflow-guardrail")
            title = f"{project} 排障与防错护栏：{ep_title[:36]}"
            sharp_claim = f"将「{anomaly[:52]}」对应的 {failure_count} 次失败与证伪条件固化为前置检查清单，避免下次重踩同一死胡同。"
            artifact_name = f"{slug}/SKILL.md"
            artifact_md = (
                f"---\n"
                f"name: {slug}\n"
                f"description: 当 {project} 出现「{anomaly[:80]}」或类似失败信号时触发；强制先校验不变量再执行变更。\n"
                f"---\n\n"
                f"# {title}\n\n"
                f"> 离线结构化草案（基于真实轨迹 `{ep_id}` 生成，零外部密钥）\n\n"
                f"## Trigger\n"
                f"- 项目/上下文：`{project}`（关联来源：{', '.join(sources) or 'trace'}）\n"
                f"- 异常信号：{anomaly}\n\n"
                f"## 被证伪的死胡同（禁止重复）\n"
                f"{dead_end_lines}\n\n"
                f"## 执行护栏\n"
                f"1. **只读复现前置条件**：确认当前状态与锚点记录一致，禁止跳过诊断直接打补丁。\n"
                f"2. **沿拐点收敛**：{pivot}\n"
                f"3. **硬性不变量断言**：{effective_invariant}\n"
                f"4. **变更验证**：复跑最小失败用例并确认零回归（本次轨迹记录提交 {commit_count} 次）。\n\n"
                f"## 证据锚点\n"
                f"{anchor_bullets}\n"
            )
            scarcity_tag = "死胡同护栏" if dead_ends else "基础操作清单"
            leverage = f"预计下次同类排障节省约 {max(15, cost_min)} 分钟"
        elif proposal_type == "article":
            slug = _slugify(f"{project}-field-note", "field-note")
            title = f"在 {project} 踩完 {len(dead_ends)} 条死胡同后，真正改变结果的是这个不变量"
            sharp_claim = (
                f"直觉会把「{anomaly[:48]}」归因于表面错误，但真实轨迹显示决定胜负的拐点是：{pivot[:64]}。"
            )
            artifact_name = f"{slug}.md"
            artifact_md = (
                f"# {title}\n\n"
                f"> 离线结构化初稿（证据锚定自 `{ep_id}`，待需要时可接入外部 LLM 润色）\n\n"
                f"## 现场\n"
                f"在 `{project}` 的这一段工作轨迹里，问题从「{anomaly}」开始，横跨 {len(sources) or 1} 个数据源，"
                f"留下了 {failure_count} 次失败记录与 {commit_count} 次提交。耗费约 {max(10, cost_min)} 分钟反事实成本后才真正止血。\n\n"
                f"## 哪些直觉判断被证伪了\n"
                f"{dead_end_lines}\n\n"
                f"## 真正的拐点\n"
                f"{pivot}\n\n"
                f"最终结果：{outcome}\n\n"
                f"## 可迁移的工程不变量\n"
                f"> {effective_invariant}\n\n"
                f"## 核验锚点\n"
                f"{anchor_bullets}\n"
            )
            scarcity_tag = "反直觉复盘" if dead_ends else "轨迹切片"
            leverage = "可拆解为长文主干 + 短帖对比图"
        else:
            # Strategy: aggregate across top episodes
            project_counts: dict[str, int] = {}
            total_dead_ends = 0
            total_failures = 0
            strat_anchors: list[str] = []
            strat_ep_ids: list[str] = []
            for ep in ranked[:4]:
                p = str(ep.get("project") or "workspace")
                project_counts[p] = project_counts.get(p, 0) + int(ep.get("event_count") or 1)
                total_dead_ends += len(ep.get("dead_ends") or [])
                total_failures += int(ep.get("failure_count") or 0)
                if ep.get("episode_id"):
                    strat_ep_ids.append(str(ep["episode_id"]))
                for eid in ep.get("anchor_event_ids") or []:
                    if eid and eid not in strat_anchors:
                        strat_anchors.append(eid)
            anchors = strat_anchors[:8] or anchors
            anchor_bullets = "\n".join(f"- `{eid}`" for eid in anchors[:6]) or "- 无"
            top_proj = max(project_counts.items(), key=lambda kv: kv[1])[0] if project_counts else project
            slug = _slugify(f"{top_proj}-focus-memo", "focus-memo")
            title = f"下周算力与注意力重配：收口 {top_proj} 的 {total_failures} 次摩擦热点"
            sharp_claim = (
                f"当前 {len(ranked[:4])} 个高信号集群共出现 {total_dead_ends} 条死胡同与 {total_failures} 次失败；"
                f"优先将 {top_proj} 的排障约束沉淀为自动化门禁，比继续横向开新坑 ROI 更高。"
            )
            artifact_name = f"{slug}.md"
            project_lines = "\n".join(
                f"- `{p}`: {cnt} 条关键轨迹事件" for p, cnt in sorted(project_counts.items(), key=lambda x: -x[1])
            )
            artifact_md = (
                f"# {title}\n\n"
                f"> 离线结构化战略备忘（基于 {len(strat_ep_ids)} 个真实事件簇）\n\n"
                f"## 注意力热点分布\n"
                f"{project_lines}\n\n"
                f"## 核心取舍（Stop / Double-Down）\n"
                f"- **Stop（暂停）**：在 `{top_proj}` 的高频失败未加前置校验前，暂停横向新增同类分支。\n"
                f"- **Double-Down（押注）**：优先固化不变量——{effective_invariant}\n"
                f"- **下一步单点动作**：为 `{top_proj}` 增加最小可复现检查门禁，覆盖本次已证伪路径。\n\n"
                f"## 证据锚点\n"
                f"{anchor_bullets}\n"
            )
            ep_id = strat_ep_ids[0] if strat_ep_ids else ep_id
            scarcity_tag = "注意力重配" if total_dead_ends >= 1 else "单点观察"
            leverage = f"降低 {top_proj} 重复调试摩擦，覆盖 {total_failures} 次历史失败"
            return {
                "candidates": [
                    {
                        "proposal_type": "strategy",
                        "title": title,
                        "sharp_claim": sharp_claim,
                        "why_survived": f"汇总了 {len(strat_ep_ids)} 个真实事件簇与 {len(anchors)} 个核验锚点。",
                        "artifact_name": artifact_name,
                        "artifact_markdown": artifact_md,
                        "scarcity_tag": scarcity_tag,
                        "estimated_leverage": leverage,
                        "anchor_event_ids": anchors,
                        "episode_ids": strat_ep_ids or ([ep_id] if ep_id else []),
                        "project": top_proj,
                    }
                ]
            }

        return {
            "candidates": [
                {
                    "proposal_type": proposal_type,
                    "title": title,
                    "sharp_claim": sharp_claim,
                    "why_survived": f"直接锚定 `{ep_id}` 的 {len(dead_ends)} 条死胡同与 {len(anchors)} 个真实事件。",
                    "artifact_name": artifact_name,
                    "artifact_markdown": artifact_md,
                    "scarcity_tag": scarcity_tag,
                    "estimated_leverage": leverage,
                    "anchor_event_ids": anchors,
                    "episode_ids": [ep_id] if ep_id else [],
                    "project": project,
                }
            ]
        }

    def _run_revise(self, payload: dict[str, Any]) -> dict[str, Any]:
        candidate = dict(payload.get("candidate") or {})
        critique = str(payload.get("critique") or "").strip()
        instruction = str(payload.get("instruction") or critique).strip()
        verifier = dict(payload.get("verifier") or {})
        verified_ids = list(verifier.get("verified_ids") or candidate.get("anchor_event_ids") or [])
        slop_found = list(verifier.get("slop_terms_found") or [])

        artifact_md = str(candidate.get("artifact_markdown") or "")
        sharp_claim = str(candidate.get("sharp_claim") or "")
        title = str(candidate.get("title") or "")

        for term in slop_found:
            artifact_md = re.sub(re.escape(term), "", artifact_md, flags=re.IGNORECASE)
            sharp_claim = re.sub(re.escape(term), "", sharp_claim, flags=re.IGNORECASE)

        if instruction:
            note_header = "## 修订回应（Reforge）" if payload.get("stage") == "reforge" else "## 红队修订收敛"
            if note_header not in artifact_md:
                artifact_md = artifact_md.rstrip() + f"\n\n{note_header}\n- 已依据指令收紧表达：{instruction[:240]}\n"
            else:
                artifact_md = artifact_md.rstrip() + f"\n- 追加修订：{instruction[:240]}\n"

        if verified_ids:
            candidate["anchor_event_ids"] = verified_ids

        return {
            "title": title,
            "sharp_claim": sharp_claim.strip(),
            "why_survived": str(candidate.get("why_survived") or "经过锚点清洗与红队反馈收紧。") + "（已移除冗余表述并收敛锚点）",
            "artifact_name": str(candidate.get("artifact_name") or ""),
            "artifact_markdown": artifact_md.strip(),
            "scarcity_tag": str(candidate.get("scarcity_tag") or "修订稿"),
            "estimated_leverage": str(candidate.get("estimated_leverage") or "基于真实锚点可立即复用"),
            "anchor_event_ids": list(candidate.get("anchor_event_ids") or []),
        }

    def _run_red_team(self, payload: dict[str, Any]) -> dict[str, Any]:
        candidate = dict(payload.get("candidate") or {})
        verifier = dict(payload.get("verifier") or {})
        episode_stats = dict(payload.get("episode_stats") or {})
        taste_penalty = float(payload.get("taste_penalty") or 0.0)
        taste_hits = list(payload.get("taste_hits") or [])
        threshold = float(payload.get("threshold") or 8.8)

        anchor_ratio = float(verifier.get("verified_anchor_ratio") or 0.0)
        verified_count = len(verifier.get("verified_ids") or [])
        missing_count = len(verifier.get("missing_ids") or [])
        anti_slop_cap = float(verifier.get("anti_slop_score") if verifier.get("anti_slop_score") is not None else 9.0)
        slop_found = list(verifier.get("slop_terms_found") or [])

        artifact_md = str(candidate.get("artifact_markdown") or "")
        sharp_claim = str(candidate.get("sharp_claim") or "")
        if not slop_found:
            slop_found = find_slop_terms(f"{sharp_claim}\n{artifact_md}")

        dead_ends = int(episode_stats.get("dead_ends") or 0)
        failures = int(episode_stats.get("failures") or 0)
        commits = int(episode_stats.get("commits") or 0)
        has_invariant = bool(episode_stats.get("has_invariant"))

        evidence_grounding = 2.0 if verified_count == 0 else min(9.6, 5.2 + anchor_ratio * 3.8 + min(verified_count, 4) * 0.15)
        if missing_count:
            evidence_grounding = max(0.0, evidence_grounding - min(2.5, missing_count * 0.7))

        novelty_scarcity = 6.2 + min(2.1, dead_ends * 1.1) + (0.8 if has_invariant else 0.0) + min(0.5, failures * 0.15)
        leverage_reusability = 6.6 + (1.0 if len(artifact_md) >= 240 else 0.0) + (0.8 if "## " in artifact_md else 0.0) + (0.6 if commits >= 1 or dead_ends >= 1 else 0.0)
        anti_slop_clarity = min(9.4, anti_slop_cap) if not slop_found else max(2.0, anti_slop_cap - 0.3)
        taste_alignment = max(1.0, 9.2 - taste_penalty)

        # Clamp strictly
        evidence_grounding = round(min(10.0, max(0.0, evidence_grounding)), 2)
        novelty_scarcity = round(min(10.0, max(0.0, novelty_scarcity)), 2)
        leverage_reusability = round(min(10.0, max(0.0, leverage_reusability)), 2)
        anti_slop_clarity = round(min(10.0, max(0.0, anti_slop_clarity)), 2)
        taste_alignment = round(min(10.0, max(0.0, taste_alignment)), 2)

        avg = (evidence_grounding + novelty_scarcity + leverage_reusability + anti_slop_clarity + taste_alignment) / 5.0
        issues: list[str] = []
        if verified_count == 0 or anchor_ratio < 0.8:
            issues.append(f"锚点核验率仅 {anchor_ratio:.0%}（有效 {verified_count}，缺失 {missing_count}）")
        if slop_found:
            issues.append(f"检出 AI 套话/水词: {', '.join(slop_found)}")
        if dead_ends == 0:
            issues.append("缺少明确的死胡同证伪链，稀缺性不足")
        if taste_hits:
            issues.append(f"触发用户品味拦截规则 ({len(taste_hits)} 条)")

        if avg >= threshold and not issues:
            critique = "离线红队核验通过：锚点完整、包含真实证伪链且未检出 AI 套话。建议接入外部 LLM 做进一步语言锋利度打磨。"
        elif issues:
            critique = "离线红队提出硬性扣分项：" + "；".join(issues) + "。"
        else:
            critique = f"综合分 {avg:.2f} 未达阈值 {threshold:.2f}，需补充更强的反直觉证据链或具体可执行断言。"

        return {
            "evidence_grounding": evidence_grounding,
            "novelty_scarcity": novelty_scarcity,
            "leverage_reusability": leverage_reusability,
            "anti_slop_clarity": anti_slop_clarity,
            "taste_alignment": taste_alignment,
            "critique": critique,
            "verdict": "pass" if avg >= threshold and anchor_ratio >= 0.5 and verified_count >= 1 else "critique",
            "why_survived": "通过了真实事件锚点核验与基础反套话检查。" if avg >= threshold else "",
        }

    async def test_connection(self) -> dict[str, Any]:
        return {
            "ok": True,
            "provider": self.provider_name,
            "model": "offline-structural-v1",
            "latency_ms": 0,
            "message": "Offline deterministic structural engine active (zero-key mode).",
        }


def create_gateway(config: GatewayConfig) -> BaseLLMGateway:
    """Instantiate the appropriate LLM gateway from GatewayConfig."""
    if config.provider == "openai_compatible" and config.api_key.strip():
        return OpenAICompatibleGateway(config)
    if config.provider == "local_cli":
        return LocalCLIGateway(config)
    return OfflineStructuralGateway(config)
