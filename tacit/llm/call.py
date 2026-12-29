"""Shared multi-provider async LLM call helpers with schema validation and retries."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from tacit.core.config import (
    TacitConfig,
    is_local_keyless_url,
    load_config,
    resolve_gateway_readiness,
    resolve_runtime_api_key,
)
from tacit.folio.schema import ApiKeyRequiredError

GEMINI_DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"
ANTHROPIC_DEFAULT_BASE = "https://api.anthropic.com"
OPENAI_DEFAULT_BASE = "https://api.openai.com/v1"

_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*\r?\n?(.*?)```", re.DOTALL)

T = TypeVar("T", bound=BaseModel)


def _redact_key(msg: str, key: str) -> str:
    if key and len(key) >= 6:
        return msg.replace(key, "[REDACTED]")
    return msg


def _prompt_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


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


def extract_json_block(raw: str) -> Any:
    """Robustly extract a JSON object or array from raw text, markdown fences, or prose."""
    cleaned = (raw or "").strip()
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


def resolve_backend(cfg: TacitConfig, api_key: str) -> tuple[str, str, str]:
    """Return ``(provider, base_url, model)`` for the configured gateway."""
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
        base = OPENAI_DEFAULT_BASE
    return "openai_compatible", base, model


def _require_backend(cfg: TacitConfig) -> tuple[str, str, str, str]:
    """Validate gateway readiness and return ``(api_key, provider, base_url, model)``."""
    if cfg.gateway.provider == "offline":
        raise ApiKeyRequiredError(
            "Gateway is in offline mode. Configure an API key, local CLI, or loopback endpoint."
        )
    ready, _source = resolve_gateway_readiness(cfg)
    if not ready:
        if cfg.gateway.provider == "local_cli":
            cmd = (cfg.gateway.local_cli_command or "codex").strip() or "codex"
            raise ApiKeyRequiredError(
                f"Local CLI command {cmd!r} was not found in PATH. Install it or configure an API key."
            )
        raise ApiKeyRequiredError(
            "No usable LLM API key or keyless loopback endpoint is configured."
        )
    if cfg.gateway.provider == "local_cli":
        provider, base_url, model = resolve_backend(cfg, "")
        return "", provider, base_url, model
    api_key, _key_source = resolve_runtime_api_key(cfg)
    if not api_key and cfg.gateway.provider == "openai_compatible" and is_local_keyless_url(cfg.gateway.base_url):
        provider, base_url, model = resolve_backend(cfg, "")
        return "", provider, base_url, model
    provider, base_url, model = resolve_backend(cfg, api_key)
    return api_key, provider, base_url, model


async def _call_gemini_native(
    *,
    base_url: str,
    model: str,
    api_key: str,
    system: str,
    user: str,
    timeout_s: float,
    transport: httpx.AsyncBaseTransport | None = None,
    json_mode: bool = True,
    temperature: float = 0.25,
) -> str:
    endpoint = f"{base_url.rstrip('/')}/models/{model}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    gen_config: dict[str, Any] = {"temperature": temperature}
    if json_mode:
        gen_config["responseMimeType"] = "application/json"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": gen_config,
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
    temperature: float = 0.25,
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
        "temperature": temperature,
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
    json_mode: bool = True,
) -> str:
    cmd_name = (cli_command or "codex").strip() or "codex"
    exe = shutil.which(cmd_name)
    if not exe:
        raise ApiKeyRequiredError(
            f"Local CLI command {cli_command!r} was not found in PATH. Install it or configure an API key."
        )
    if json_mode:
        full_prompt = (
            f"{system.strip()}\n\n{user.strip()}\n\n"
            "IMPORTANT: Output ONLY a single valid JSON object with no surrounding prose."
        )
    else:
        full_prompt = f"{system.strip()}\n\n{user.strip()}"
    exe_low = Path(exe).name.lower()
    if "claude" in exe_low:
        args = [exe, "-p"]
    elif "codex" in exe_low:
        args = [exe, "exec", "--sandbox", "read-only", "-"]
    elif "gemini" in exe_low:
        prompt_flag = "Respond with valid JSON only." if json_mode else "Follow the instructions on stdin."
        args = [exe, "-p", prompt_flag]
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
    json_mode: bool = True,
    temperature: float = 0.25,
) -> str:
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    elif not is_local_keyless_url(base_url):
        headers["Authorization"] = "Bearer "
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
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


async def invoke_raw(
    api_key: str,
    provider: str,
    base_url: str,
    model: str,
    system: str,
    user: str,
    timeout_s: float = 90,
    transport: Any = None,
    local_cli_command: str = "codex",
    *,
    json_mode: bool = True,
    temperature: float = 0.25,
) -> str:
    """Invoke a configured LLM provider and return the raw text response.

    Compatible with ``FolioLLMCompiler._invoke`` and injectable with an ``httpx`` transport.
    """
    timeout = float(timeout_s)
    if provider == "local_cli":
        cli_cmd = (local_cli_command or "codex").strip() or "codex"
        return await _call_local_cli(
            cli_command=cli_cmd,
            system=system,
            user=user,
            timeout_s=timeout,
            json_mode=json_mode,
        )
    if provider == "anthropic_native":
        return await _call_anthropic_native(
            base_url=base_url or ANTHROPIC_DEFAULT_BASE,
            model=model,
            api_key=api_key,
            system=system,
            user=user,
            timeout_s=timeout,
            transport=transport,
            temperature=temperature,
        )
    if provider == "gemini_native":
        return await _call_gemini_native(
            base_url=base_url or GEMINI_DEFAULT_BASE,
            model=model,
            api_key=api_key,
            system=system,
            user=user,
            timeout_s=timeout,
            transport=transport,
            json_mode=json_mode,
            temperature=temperature,
        )
    if provider == "openai_compatible":
        return await _call_openai_compatible(
            base_url=base_url or OPENAI_DEFAULT_BASE,
            model=model,
            api_key=api_key,
            system=system,
            user=user,
            timeout_s=timeout,
            transport=transport,
            json_mode=json_mode,
            temperature=temperature,
        )
    raise ApiKeyRequiredError(f"Unsupported LLM provider: {provider!r}")


async def complete_json(
    system: str,
    user: str,
    schema: type[T],
    *,
    cfg: TacitConfig | None = None,
    transport: Any = None,
    max_attempts: int = 2,
) -> tuple[T, dict[str, Any]]:
    """Call the configured LLM, extract JSON, validate against ``schema``, and retry on error.

    Raises ``ApiKeyRequiredError`` if the gateway is not ready.
    Returns ``(validated_model, {"provider": ..., "model": ..., "prompt_digest": ...})``.
    """
    effective_cfg = cfg if cfg is not None else load_config()
    api_key, provider, base_url, model = _require_backend(effective_cfg)
    digest = _prompt_digest({"system": system, "user": user, "schema": schema.__name__, "mode": "json"})
    attempts = max(1, int(max_attempts))
    timeout_s = float(effective_cfg.gateway.timeout_seconds)
    cli_cmd = (effective_cfg.gateway.local_cli_command or "codex").strip() or "codex"
    last_exc: Exception | None = None
    attempt_user = user

    for _ in range(attempts):
        raw = await invoke_raw(
            api_key,
            provider,
            base_url,
            model,
            system,
            attempt_user,
            timeout_s=timeout_s,
            transport=transport,
            local_cli_command=cli_cmd,
            json_mode=True,
            temperature=0.25,
        )
        try:
            parsed = extract_json_block(raw)
            validated = schema.model_validate(parsed)
            return validated, {
                "provider": provider,
                "model": model,
                "prompt_digest": digest,
            }
        except (ValueError, ValidationError) as exc:
            last_exc = exc
            err_detail = str(exc)[:1200]
            attempt_user = (
                f"{user}\n\n"
                "[Previous output failed JSON/schema validation. "
                "Fix every error below and return ONLY valid JSON matching the schema.]\n"
                f"Validation error:\n{err_detail}\n"
            )

    assert last_exc is not None
    raise last_exc


async def complete_text(
    system: str,
    user: str,
    *,
    cfg: TacitConfig | None = None,
    transport: Any = None,
) -> tuple[str, dict[str, Any]]:
    """Call the configured LLM and return ``(text, {"provider": ..., "model": ..., "prompt_digest": ...})``.

    Raises ``ApiKeyRequiredError`` if the gateway is not ready.
    """
    effective_cfg = cfg if cfg is not None else load_config()
    api_key, provider, base_url, model = _require_backend(effective_cfg)
    digest = _prompt_digest({"system": system, "user": user, "mode": "text"})
    text = await invoke_raw(
        api_key,
        provider,
        base_url,
        model,
        system,
        user,
        timeout_s=float(effective_cfg.gateway.timeout_seconds),
        transport=transport,
        local_cli_command=(effective_cfg.gateway.local_cli_command or "codex").strip() or "codex",
        json_mode=False,
        temperature=float(effective_cfg.gateway.temperature),
    )
    return text, {
        "provider": provider,
        "model": model,
        "prompt_digest": digest,
    }
