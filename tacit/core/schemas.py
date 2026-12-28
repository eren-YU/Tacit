"""Frozen Pydantic v2 data models shared across collectors, graph, council, shippers, and API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

SourceName = Literal[
    "agy",
    "codex",
    "codex_memory",
    "claude_code",
    "deepseek_harness",
    "zcode",
    "git",
    "harbor",
    "obsidian",
    "feishu",
    "focus",
]

EventKind = Literal[
    "user_intent",
    "assistant_final",
    "tool_call",
    "tool_failure",
    "tool_recovery",
    "memory_summary",
    "git_commit",
    "experiment_result",
    "note_modified",
    "focus_snapshot",
    "meeting_decision",
]

ProposalType = Literal["skill", "article", "strategy"]
ProposalStatus = Literal["inbox", "accepted", "dismissed", "intercepted"]
TasteRuleKind = Literal["accept_pattern", "dismiss_rule", "tone_preference", "hard_ban"]


class TraceEvent(BaseModel):
    event_id: str
    source: str
    kind: str
    occurred_at: str
    day: str
    thread_id: str = ""
    project: str = ""
    cwd: str = ""
    title: str = ""
    role: str = "observation"
    excerpt: str
    source_ref: str
    time_basis: str = "event_timestamp"
    is_error: bool = False
    truncated: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class DeadEndBranch(BaseModel):
    hypothesis: str
    failure_signal: str
    anchor_event_ids: list[str] = Field(default_factory=list)
    why_falsified: str = ""


class IntentEpisode(BaseModel):
    episode_id: str
    day: str
    project: str
    title: str
    started_at: str
    ended_at: str
    duration_minutes: int = 0
    sources: list[str] = Field(default_factory=list)
    anomaly_trigger: str = ""
    dead_ends: list[DeadEndBranch] = Field(default_factory=list)
    pivot_signal: str = ""
    breakthrough_outcome: str = ""
    invariant_learned: str = ""
    counterfactual_cost_minutes: int = 0
    context_restore_prompt: str = ""
    anchor_event_ids: list[str] = Field(default_factory=list)
    event_count: int = 0
    failure_count: int = 0
    commit_count: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


class AtlasNode(BaseModel):
    node_id: str
    day: str
    label: str
    node_type: Literal["origin", "dead_end", "pivot", "milestone", "shipped", "blocker"]
    summary: str
    episode_id: str = ""
    anchor_event_ids: list[str] = Field(default_factory=list)


class AtlasEdge(BaseModel):
    source_id: str
    target_id: str
    relation: Literal["leads_to", "falsified_by", "pivoted_to", "unblocks", "ships"]
    label: str = ""


class ProjectThread(BaseModel):
    thread_id: str
    project: str
    title: str
    summary: str
    status: Literal["active", "shipping", "blocked", "completed"] = "active"
    first_seen_at: str
    last_seen_at: str
    active_days: int = 1
    episode_ids: list[str] = Field(default_factory=list)
    proposal_ids: list[str] = Field(default_factory=list)
    dead_ends_resolved: int = 0
    event_count: int = 0
    nodes: list[AtlasNode] = Field(default_factory=list)
    edges: list[AtlasEdge] = Field(default_factory=list)
    current_blocker: str = ""
    next_optimal_move: str = ""


class DebateTurn(BaseModel):
    round: int
    speaker: str
    role: Literal["archaeologist", "specialist", "red_team", "verifier", "user_reforge"]
    verdict: Literal["propose", "critique", "revise", "pass", "reject", "anchor_check", "reforge"]
    score: float | None = None
    content: str
    created_at: str


class ScoreBreakdown(BaseModel):
    evidence_grounding: float = Field(default=0.0, ge=0.0, le=10.0)
    novelty_scarcity: float = Field(default=0.0, ge=0.0, le=10.0)
    leverage_reusability: float = Field(default=0.0, ge=0.0, le=10.0)
    anti_slop_clarity: float = Field(default=0.0, ge=0.0, le=10.0)
    taste_alignment: float = Field(default=0.0, ge=0.0, le=10.0)
    verified_anchor_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    slop_terms_found: list[str] = Field(default_factory=list)


class ProposalCard(BaseModel):
    proposal_id: str
    run_id: str
    pack_id: str
    proposal_type: ProposalType
    status: ProposalStatus
    title: str
    sharp_claim: str
    why_survived: str
    artifact_name: str = ""
    artifact_markdown: str
    preview_excerpt: str = ""
    scarcity_tag: str = ""
    estimated_leverage: str = ""
    red_team_score: float = Field(default=0.0, ge=0.0, le=10.0)
    score_breakdown: ScoreBreakdown = Field(default_factory=ScoreBreakdown)
    intercept_reason: str = ""
    anchor_event_ids: list[str] = Field(default_factory=list)
    episode_ids: list[str] = Field(default_factory=list)
    project: str = ""
    debate_log: list[DebateTurn] = Field(default_factory=list)
    shipped_targets: list[str] = Field(default_factory=list)
    dismiss_reason: str = ""
    created_at: str
    updated_at: str


class ProposalDetail(ProposalCard):
    resolved_events: list[TraceEvent] = Field(default_factory=list)
    resolved_episodes: list[IntentEpisode] = Field(default_factory=list)


class CouncilSeat(BaseModel):
    id: str
    name: str
    role: Literal["archaeologist", "specialist", "red_team"]
    proposal_type: ProposalType | None = None
    model_slot: Literal["archaeologist", "specialist", "red_team"] = "specialist"
    charter: str
    focus_signals: list[str] = Field(default_factory=list)
    anti_patterns: list[str] = Field(default_factory=list)


class CouncilPack(BaseModel):
    pack_id: str
    name: str
    tagline: str
    description: str
    version: str = "1.0.0"
    author: str = "Tacit Core"
    persona: str = "AI-Native Builder"
    default_threshold: float = 8.8
    max_inbox_cards_per_run: int = 6
    seats: list[CouncilSeat] = Field(default_factory=list)
    rubric_weights: dict[str, float] = Field(default_factory=dict)
    builtin: bool = False
    raw_yaml: str = ""


class TasteRule(BaseModel):
    rule_id: str
    kind: TasteRuleKind
    rule_text: str
    source_proposal_id: str = ""
    weight: float = Field(default=1.0, ge=0.1, le=5.0)
    active: bool = True
    created_at: str


class CouncilRunSummary(BaseModel):
    run_id: str
    pack_id: str
    mode: str
    window_start: str
    window_end: str
    started_at: str
    finished_at: str = ""
    status: Literal["running", "completed", "failed"] = "running"
    events_analyzed: int = 0
    episodes_analyzed: int = 0
    candidates_generated: int = 0
    proposals_passed: int = 0
    proposals_intercepted: int = 0
    threshold: float = 8.8
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    compression_ratio: str = ""
    error_message: str = ""
    notes: str = ""


class CollectorStatus(BaseModel):
    source: str
    state: str
    events_found: int = 0
    errors: list[str] = Field(default_factory=list)
    last_checked_at: str = ""
    limits: str = ""
    elapsed_seconds: float = 0.0


class ScanResult(BaseModel):
    scan_id: str
    window_start: str
    window_end: str
    days: int
    total_events_ingested: int
    new_events: int
    episodes_built: int
    threads_built: int
    elapsed_seconds: float
    collectors: list[CollectorStatus] = Field(default_factory=list)


class MorningReentryCapsule(BaseModel):
    generated_at: str
    headline: str
    focus_project: str = ""
    unfinished_threads: list[str] = Field(default_factory=list)
    active_blockers: list[str] = Field(default_factory=list)
    recommended_first_move: str = ""
    reentry_prompt: str = ""
    source_episode_ids: list[str] = Field(default_factory=list)


class WrappedHighlight(BaseModel):
    label: str
    title: str
    metric: str
    detail: str
    project: str = ""


class WrappedReport(BaseModel):
    period_label: str
    window_start: str
    window_end: str
    generated_at: str
    total_events: int = 0
    total_episodes: int = 0
    total_dead_ends_mapped: int = 0
    total_commits: int = 0
    total_failures_recovered: int = 0
    tokens_burned: int = 0
    candidates_intercepted: int = 0
    skills_forged: int = 0
    articles_drafted: int = 0
    strategies_surfaced: int = 0
    compression_label: str = ""
    source_distribution: list[dict[str, Any]] = Field(default_factory=list)
    project_distribution: list[dict[str, Any]] = Field(default_factory=list)
    daily_intensity: list[dict[str, Any]] = Field(default_factory=list)
    headline_campaign: str = ""
    narrative_summary: str = ""
    highlights: list[WrappedHighlight] = Field(default_factory=list)
    top_invariants: list[str] = Field(default_factory=list)
    shipped_assets: list[dict[str, Any]] = Field(default_factory=list)


class DashboardOverview(BaseModel):
    collection_paused: bool
    onboarding_completed: bool
    active_pack_id: str
    active_pack_name: str
    red_team_threshold: float
    total_events: int
    total_episodes: int
    total_threads: int
    inbox_count: int
    accepted_count: int
    dismissed_count: int
    intercepted_count: int
    total_dead_ends: int
    total_tokens_burned: int
    compression_ratio: str
    latest_run: CouncilRunSummary | None = None
    morning_capsule: MorningReentryCapsule
    collectors: list[CollectorStatus] = Field(default_factory=list)
    last_scan_at: str = ""
    gateway_mode: str = "openai_compatible"
    gateway_has_key: bool = False
    focus_probe_enabled: bool = False
    scheduler_enabled: bool = False


class SearchHit(BaseModel):
    entity_type: Literal["event", "episode", "proposal"]
    id: str
    title: str
    snippet: str
    source: str = ""
    day: str = ""
    project: str = ""
    score: float = 0.0
    occurred_at: str = ""


class AcceptProposalRequest(BaseModel):
    targets: list[str] = Field(default_factory=list)
    custom_dir: str = ""
    export_format: Literal["md", "html", "both"] = "md"


class DismissProposalRequest(BaseModel):
    reason: str = ""
    create_taste_rule: bool = True
    rule_kind: TasteRuleKind = "dismiss_rule"
    rule_text: str = ""


class ReforgeProposalRequest(BaseModel):
    instruction: str


class ScanRequest(BaseModel):
    days: int = Field(default=7, ge=1, le=90)
    rescan: bool = False
    rebuild_graph: bool = True


class RefineRequest(BaseModel):
    days: int = Field(default=7, ge=1, le=90)
    pack_id: str | None = None
    threshold: float | None = Field(default=None, ge=5.0, le=10.0)


class IncinerateRequest(BaseModel):
    start_at: str
    end_at: str
    reason: str = ""
    add_exclusion: bool = True


class TasteRuleCreateRequest(BaseModel):
    kind: TasteRuleKind = "dismiss_rule"
    rule_text: str
    weight: float = Field(default=1.0, ge=0.1, le=5.0)
    source_proposal_id: str = ""
