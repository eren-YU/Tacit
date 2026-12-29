"""Shared async LLM invocation layer with structured JSON validation."""

from __future__ import annotations

from tacit.llm.call import (
    ANTHROPIC_DEFAULT_BASE,
    GEMINI_DEFAULT_BASE,
    OPENAI_DEFAULT_BASE,
    complete_json,
    complete_text,
    extract_json_block,
    invoke_raw,
    resolve_backend,
)

__all__ = [
    "ANTHROPIC_DEFAULT_BASE",
    "GEMINI_DEFAULT_BASE",
    "OPENAI_DEFAULT_BASE",
    "complete_json",
    "complete_text",
    "extract_json_block",
    "invoke_raw",
    "resolve_backend",
]
