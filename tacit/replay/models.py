"""Pydantic v2 models for the Tacit replay regression harness."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class KnowledgeExpectation(BaseModel):
    """Optional assertions over extracted knowledge items when present in replay output."""

    must_extract: list[str] = Field(default_factory=list)
    must_not_extract: list[str] = Field(default_factory=list)


class ReplayExpectation(BaseModel):
    """Deterministic acceptance contract loaded from a replay case's expect.yaml."""

    case: str = ""
    description: str = ""
    editorial_style: Literal["press", "concise", "english"] = "press"
    min_evidence_coverage: float = Field(default=0.8, ge=0.0, le=1.0)
    max_invalid_evidence: int = Field(default=0, ge=0)
    max_headline_length: int = Field(default=40, ge=1, le=80)
    max_tile_title_length: int = Field(default=14, ge=1, le=40)
    min_tiles: int = Field(default=1, ge=0)
    max_tiles: int = Field(default=6, ge=1)
    min_must_mention_hit_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    must_mention: list[str] = Field(default_factory=list)
    banned_terms_extra: list[str] = Field(default_factory=list)
    knowledge: KnowledgeExpectation = Field(default_factory=KnowledgeExpectation)


class ReplayCaseResult(BaseModel):
    """Deterministic evaluation result for a single replay case."""

    case: str
    case_dir: str = ""
    status: Literal["pass", "fail", "miss", "error"]
    prompt_digest: str = ""
    schema_ok: bool = False
    coverage: float = 0.0
    invalid_evidence: int = 0
    slop_terms: list[str] = Field(default_factory=list)
    banned_terms: list[str] = Field(default_factory=list)
    editorial_issues: list[str] = Field(default_factory=list)
    must_mention_hit_rate: float = 1.0
    missing_mentions: list[str] = Field(default_factory=list)
    knowledge_missing: list[str] = Field(default_factory=list)
    knowledge_forbidden_found: list[str] = Field(default_factory=list)
    checks: dict[str, bool] = Field(default_factory=dict)
    issues: list[str] = Field(default_factory=list)
    message: str = ""
    recorded_to: str = ""


class ReplaySuiteReport(BaseModel):
    """Aggregate report returned by run_replay_suite."""

    ok: bool
    mode: Literal["recorded", "live"] = "recorded"
    total: int = 0
    passed: int = 0
    failed: int = 0
    missed: int = 0
    errors: int = 0
    avg_coverage: float = 0.0
    regression_threshold: float = 0.05
    baseline_path: str = ""
    regressions: list[str] = Field(default_factory=list)
    results: list[ReplayCaseResult] = Field(default_factory=list)
