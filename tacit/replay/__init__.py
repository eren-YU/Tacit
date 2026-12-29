"""Deterministic replay regression harness for Tacit Folio compilation."""

from __future__ import annotations

from tacit.replay.capture import capture_day_case
from tacit.replay.models import (
    KnowledgeExpectation,
    ReplayCaseResult,
    ReplayExpectation,
    ReplaySuiteReport,
)
from tacit.replay.runner import (
    build_case_prompt,
    compute_prompt_digest,
    discover_cases,
    evaluate_case,
    load_cassette,
    run_replay_suite,
    save_cassette,
)

__all__ = [
    "KnowledgeExpectation",
    "ReplayCaseResult",
    "ReplayExpectation",
    "ReplaySuiteReport",
    "build_case_prompt",
    "capture_day_case",
    "compute_prompt_digest",
    "discover_cases",
    "evaluate_case",
    "load_cassette",
    "run_replay_suite",
    "save_cassette",
]
