export type TrackKey = string;

export type GraphicKind =
  | "gates"
  | "pulses"
  | "funnel"
  | "scale"
  | "drop"
  | "ramp"
  | "scatter"
  | "branches"
  | "stamps"
  | "deck"
  | "slash"
  | "merge"
  | "gap"
  | "diff"
  | "breaker"
  | "sync"
  | "lock";

export type LedgerState = "open" | "settling" | "sealed" | "amended" | "purged";

export type CurationAction = "star" | "exclude" | "rescue" | "normal";

export type EditorialStylePreset = "press" | "concise" | "english";

export type KnowledgeKind = "dead_end" | "invariant" | "decision" | "open_loop";

export type KnowledgeStatus =
  | "candidate"
  | "active"
  | "superseded"
  | "falsified"
  | "resolved"
  | "archived";

export type KnowledgeBatchAction =
  | "confirm"
  | "reject"
  | "archive"
  | "falsify"
  | "resolve";

export type InjectionFeedbackVerdict =
  | "helpful"
  | "not_applicable"
  | "outdated"
  | "wrong";

export type SpectrumSegment = [number, number, TrackKey];

export interface TrackConfigItem {
  key: string;
  label: string;
  zh: string;
  color: string;
  soft: string;
  keywords: string[];
}

export interface ProofLineV2 {
  t: "add" | "del" | "key" | "dim";
  s: string;
}

export interface DayStatV2 {
  v: string;
  k: string;
}

export interface FolioTileV2 {
  id: string;
  track: TrackKey;
  timeSpan: string;
  title: string;
  metric: string;
  summary: string;
  gfx: GraphicKind;
  origin: string;
  pivot: string;
  outcome: string;
  proofFile: string;
  evidenceIds?: string[];
  narrative: string[];
  tacitLaw: string;
  proofLines: ProofLineV2[];
  resumeCmd: string;
  starText: string;
}

export interface EvidenceReport {
  total_tiles: number;
  tiles_with_evidence: number;
  coverage: number;
  evidence_ids: string[];
  resolved_ids?: string[];
  unresolved_ids?: string[];
  events?: SubstrateEventRow[];
  legacy?: boolean;
  [key: string]: unknown;
}

export interface FolioDayV2 {
  id: string;
  shortDate: string;
  displayDate: string;
  weekday: string;
  shippedLabel: string;
  flowLabel: string;
  dayThesis: string;
  headline: string;
  dayOverview: string;
  dayStats: DayStatV2[];
  openLoops: string[];
  nextFirstCut: string;
  spectrum: SpectrumSegment[];
  tiles: FolioTileV2[];
  userEdited?: boolean;
  bundleSha256?: string;
  compiledModel?: string;
  compiledProvider?: string;
  compiledAt?: string;
  headRev?: string;
  ledgerState?: LedgerState | string;
  evidence?: EvidenceReport;
}

export interface FolioRevisionItem {
  rev_id: string;
  day: string;
  parent_rev: string;
  op: string;
  author_kind: string;
  author_detail: string;
  day_root: string;
  prompt_digest: string;
  evidence: EvidenceReport | Record<string, unknown>;
  created_at: string;
  is_head: boolean;
}

export interface FolioRevisionDetail {
  rev_id: string;
  day: string;
  parent_rev: string;
  op: string;
  author_kind: string;
  author_detail: string;
  day_root: string;
  prompt_digest: string;
  evidence: EvidenceReport | Record<string, unknown>;
  created_at: string;
  object_present: boolean;
  folio: FolioDayV2 | null;
}

export interface LedgerChainEntry {
  seq: number;
  op: string;
  day: string;
  root: string;
  folio_head: string;
  counts: Record<string, number>;
  prior_root?: string;
  reason?: string;
  at: string;
  entry_hash: string;
  prev_hash?: string;
}

export interface LedgerGitInfo {
  mode: "auto" | "off" | string;
  available: boolean;
  initialized: boolean;
  sign: "off" | "ssh" | string;
  timestamp: "off" | "ots" | string;
  ots_available: boolean;
}

export interface LedgerStatusResponse {
  counts_by_state: Record<LedgerState | string, number>;
  total_days: number;
  states: Record<string, LedgerState | string>;
  latest_entries: LedgerChainEntry[];
  chain_length: number;
  git: LedgerGitInfo;
  seal_after_days: number;
  min_evidence_coverage: number;
}

export interface LedgerVerifyIssue {
  scope?: string;
  day?: string;
  code: string;
  message: string;
  seq?: number | null;
}

export interface LedgerVerifyDayReport {
  day: string;
  state: LedgerState | "untracked" | string;
  ok: boolean;
  purged: boolean;
  errors: LedgerVerifyIssue[];
  warnings: LedgerVerifyIssue[];
}

export interface LedgerVerifyResponse {
  ok: boolean;
  checked_days: number;
  errors: LedgerVerifyIssue[];
  warnings: LedgerVerifyIssue[];
  days: LedgerVerifyDayReport[];
}

export interface FilteredStats {
  self_or_cron?: number;
  non_work_personal?: number;
  ephemeral_noise?: number;
  total_dropped?: number;
  total_kept?: number;
}

export interface BundleManifestSummary {
  schema?: string;
  day: string;
  bundle_sha256: string;
  day_root?: string;
  tier_a_count: number;
  tier_b_count: number;
  tier_c_count: number;
  total_clean_events: number;
  filtered_count?: number;
  starred_count?: number;
  excluded_count?: number;
  filtered_stats?: FilteredStats;
  projects: string[];
  sources: Record<string, number>;
  spectrum: SpectrumSegment[];
  flow_minutes: number;
  updated_at: string;
  bundle_dir: string;
}

export interface SubstrateEventRow {
  event_id: string;
  tier?: "A" | "B" | "C";
  source: string;
  kind: string;
  occurred_at: string;
  day?: string;
  thread_id?: string;
  project: string;
  cwd?: string;
  title: string;
  role?: string;
  excerpt: string;
  source_ref: string;
  time_basis: string;
  is_error?: boolean;
  truncated?: boolean;
  curation?: CurationAction;
  metadata?: Record<string, unknown>;
}

export interface FilteredEventRow {
  event_id: string;
  source: string;
  kind: string;
  occurred_at: string;
  day: string;
  project: string;
  title: string;
  excerpt: string;
  source_ref: string;
  drop_reason: string;
  drop_label: string;
}

export interface DailyTodoItem {
  todo_id: string;
  day: string;
  text: string;
  project: string;
  done: boolean;
  source: string;
  position: number;
  created_at: string;
  updated_at: string;
}

export interface DailyTodoPayload {
  day: string;
  baton: string;
  baton_from_day: string;
  todos: DailyTodoItem[];
}

export interface SubstrateCoverageEntry {
  state: string;
  events_found: number;
  errors: string[];
  limits: string;
}

export interface SubstrateDayDetail {
  manifest: BundleManifestSummary | null;
  proofs: SubstrateEventRow[];
  decisions: SubstrateEventRow[];
  open_leads: SubstrateEventRow[];
  filtered?: FilteredEventRow[];
  curation?: Record<string, CurationAction>;
  todos?: DailyTodoPayload;
  coverage: Record<string, SubstrateCoverageEntry>;
}

export interface LedgerConfig {
  seal_after_days: number;
  sign: "off" | "ssh";
  timestamp: "off" | "ots";
  min_evidence_coverage: number;
  git: "auto" | "off";
}

export interface HooksConfig {
  enabled: boolean;
  pretool_guard: boolean;
  min_score: number;
  excluded_projects: string[];
  events: string[];
  server_port: number;
}

export interface McpConfig {
  write_enabled: boolean;
  max_writes_per_session: number;
}

export interface EmbeddingConfig {
  provider: "auto" | "ollama" | "openai_compatible" | "gemini" | "fastembed" | "off";
  model: string;
  base_url: string;
}

export interface FileRuleConfigItem {
  id: string;
  label: string;
  root: string;
  glob: string;
  tier: "A" | "B" | "C";
  enabled: boolean;
}

export interface GatewayMasked {
  provider:
    | "openai_compatible"
    | "gemini_native"
    | "anthropic_native"
    | "local_cli"
    | "offline";
  base_url: string;
  api_key: string;
  model_folio: string;
  local_cli_command?: string;
  has_api_key: boolean;
  key_source?: string;
  timeout_seconds?: number;
}

export interface V2SourcesInfo {
  active_roots: string[];
  auto_discovered_roots: string[];
  configured_roots: string[];
  updated_at: string;
  inbox_dir: string;
  sources_file: string;
}

export interface V2Settings {
  timezone: string;
  collection_paused: boolean;
  exclude_self_repo: boolean;
  silent_filter_enabled: boolean;
  silent_filter_keywords: string[];
  workspace_parents: string[];
  project_roots: string[];
  obsidian_vaults: string[];
  git_author_filter_enabled: boolean;
  git_author_emails: string[];
  git_author_names: string[];
  auto_scan_enabled: boolean;
  auto_scan_interval_minutes: number;
  auto_compile_nightly: boolean;
  auto_compile_hour: number;
  tracks: TrackConfigItem[];
  gateway: GatewayMasked;
  enabled_collectors?: string[];
  file_rules?: FileRuleConfigItem[];
  disabled_plugins?: string[];
  editorial_style?: EditorialStylePreset;
  custom_compile_prompt?: string;
  plugins_dir?: string;
  onboarding_completed?: boolean;
  config_version?: number;
  ledger?: LedgerConfig;
  hooks?: HooksConfig;
  mcp?: McpConfig;
  embedding?: EmbeddingConfig;
}

export interface V2SettingsUpdatePatch {
  timezone?: string;
  collection_paused?: boolean;
  exclude_self_repo?: boolean;
  silent_filter_enabled?: boolean;
  silent_filter_keywords?: string[];
  workspace_parents?: string[];
  project_roots?: string[];
  obsidian_vaults?: string[];
  git_author_filter_enabled?: boolean;
  git_author_emails?: string[];
  git_author_names?: string[];
  auto_scan_enabled?: boolean;
  auto_scan_interval_minutes?: number;
  auto_compile_nightly?: boolean;
  auto_compile_hour?: number;
  tracks?: TrackConfigItem[];
  enabled_collectors?: string[];
  file_rules?: FileRuleConfigItem[];
  disabled_plugins?: string[];
  editorial_style?: EditorialStylePreset;
  custom_compile_prompt?: string;
  ledger?: Partial<LedgerConfig>;
  hooks?: Partial<HooksConfig>;
  mcp?: Partial<McpConfig>;
  embedding?: Partial<EmbeddingConfig>;
  gateway?: {
    provider?: string;
    base_url?: string;
    model_folio?: string;
    api_key?: string;
    local_cli_command?: string;
    timeout_seconds?: number;
    keep_existing?: boolean;
  };
}

export interface V2StateResponse {
  version: string;
  mode: string;
  folios: FolioDayV2[];
  bundles: BundleManifestSummary[];
  sources: V2SourcesInfo;
  gateway: GatewayMasked;
  tracks?: TrackConfigItem[];
  settings?: V2Settings;
  silent_filter_enabled: boolean;
  exclude_self_repo: boolean;
  last_substrate_scan_at: string;
  onboarding_completed?: boolean;
  ledger?: Record<string, LedgerState | string>;
  knowledge_candidates?: number;
  semantic_enabled?: boolean;
  hooks_installed?: boolean;
}

export interface CompilePreviewPayload {
  day: string;
  bundle_sha256: string;
  editorial_style: EditorialStylePreset;
  custom_compile_prompt: string;
  system_prompt: string;
  counts: {
    tier_a: number;
    tier_b: number;
    tier_c: number;
    starred: number;
    excluded: number;
    filtered: number;
  };
  items: {
    proofs: SubstrateEventRow[];
    decisions: SubstrateEventRow[];
    open_leads: SubstrateEventRow[];
  };
}

export interface CrystallizeReportV2 {
  windowLabel: string;
  weekly: string;
  star: string;
  compiledModel?: string;
  compiledProvider?: string;
  compiledAt?: string;
  daysCovered?: string[];
}

export interface PeriodFolioSummary {
  day: string;
  headline: string;
  dayThesis: string;
  tileCount: number;
  tracks: string[];
}

export interface PeriodReport {
  period: "month" | "quarter" | string;
  anchor: string;
  start_day: string;
  end_day: string;
  label: string;
  folio_count: number;
  available_days: string[];
  folios: PeriodFolioSummary[];
  cached: CrystallizeReportV2 | null;
}

export interface KnowledgeStats {
  injected: number;
  referenced: number;
  helpful: number;
  not_applicable: number;
  outdated: number;
  wrong: number;
  needs_review?: boolean;
}

export interface KnowledgeSummary {
  item_id: string;
  title: string;
  kind: string;
  status: string;
  project: string;
  missing?: boolean;
}

export interface KnowledgeLogEntry {
  id: number;
  item_id: string;
  op: string;
  actor: string;
  detail: Record<string, unknown>;
  at: string;
}

export interface KnowledgeItem {
  item_id: string;
  kind: KnowledgeKind;
  project: string;
  title: string;
  body: string;
  trigger_terms: string;
  status: KnowledgeStatus;
  confidence: number;
  valid_from: string;
  valid_to: string;
  recorded_at: string;
  superseded_by: string;
  origin: string;
  origin_ref: string;
  evidence_ids: string[];
  day_root: string;
  stats: KnowledgeStats;
  updated_at: string;
}

export interface KnowledgeDetail extends KnowledgeItem {
  logs: KnowledgeLogEntry[];
  superseded_items: KnowledgeItem[];
  superseded_by_item: KnowledgeItem | null;
  evidence_events: SubstrateEventRow[];
  relations?: {
    superseded_by: KnowledgeItem | null;
    supersedes: KnowledgeItem[];
  };
}

export interface KnowledgeListResponse {
  items: KnowledgeItem[];
  next_cursor: string;
  total: number;
  counts: {
    candidate: number;
    active: number;
    inactive: number;
  };
}

export interface KnowledgeTimelineItem extends KnowledgeItem {
  op: string;
  actor: string;
  reason: string;
  event_at: string;
  log_detail: Record<string, unknown>;
}

export interface KnowledgeCreatePayload {
  kind: KnowledgeKind;
  title: string;
  body?: string;
  project?: string;
  trigger_terms?: string;
  status?: KnowledgeStatus;
  confidence?: number;
  valid_from?: string;
  evidence_ids?: string[];
  day_root?: string;
}

export interface KnowledgePatchPayload {
  title?: string;
  body?: string;
  project?: string;
  trigger_terms?: string;
  status?: KnowledgeStatus;
  confidence?: number;
  valid_to?: string;
  superseded_by?: string;
  reason?: string;
}

export interface SearchHitMemory extends KnowledgeItem {
  score?: number;
  match_mode?: "fts" | "hybrid" | "fts+rrf" | string;
}

export interface SearchHitFolio {
  day: string;
  shortDate: string;
  displayDate: string;
  weekday: string;
  headline: string;
  dayThesis: string;
  tracks: string[];
  matchedSnippet: string;
  tileCount: number;
  userEdited?: boolean;
}

export type FolioSearchHit = SearchHitFolio;

export interface SearchHitEvent {
  event_id: string;
  source: string;
  kind: string;
  day: string;
  occurred_at: string;
  project: string;
  title: string;
  snippet: string;
  source_ref: string;
  is_error: boolean;
  score: number;
}

export interface UnifiedSearchResponse {
  query: string;
  memory: SearchHitMemory[];
  folios: SearchHitFolio[];
  events: SearchHitEvent[];
  semantic_enabled: boolean;
  semantic_reason: string;
}

export interface UsedTrackItem {
  key: string;
  label: string;
  zh: string;
  color: string;
  soft: string;
  configured: boolean;
  count: number;
  tile_count: number;
  folio_count: number;
  bundle_count: number;
  last_day: string;
}

export interface HookAgentStatus {
  path: string;
  existed: boolean;
  installed: boolean;
  events: string[];
  commands?: string[];
  error?: string;
}

export interface HooksStatusResponse {
  enabled: boolean;
  config_enabled: boolean;
  collection_paused: boolean;
  disabled_file: boolean;
  pretool_guard: boolean;
  min_score: number;
  excluded_projects: string[];
  agents: Record<string, HookAgentStatus>;
  injections_24h: number;
  p95_latency_ms: number;
  pending_log_lines: number;
  hook_binary: string;
  ephemeral_uvx: boolean;
}

export interface HookPreviewResponse {
  event: "session-start" | "prompt" | "pretool" | string;
  project: string;
  matched: boolean;
  context: string;
  chars: number;
  item_ids: string[];
  latency_ms: number;
  output: Record<string, unknown> | null;
  log_entry: Record<string, unknown> | null;
}

export interface InjectionFeedbackEntry {
  verdict: InjectionFeedbackVerdict | string;
  at?: string;
  note?: string;
}

export interface InjectionItem {
  id: number;
  at: string;
  agent: string;
  session_id: string;
  event: string;
  project: string;
  item_ids: string[];
  items: KnowledgeSummary[];
  chars: number;
  latency_ms: number;
  decision: string;
  feedback: Record<string, InjectionFeedbackEntry | string>;
}

export interface InjectionSessionGroup {
  session_id: string;
  agent: string;
  project: string;
  first_at: string;
  last_at: string;
  count: number;
  injections: InjectionItem[];
}

export interface InjectionsResponse {
  day: string;
  ingested: number;
  count: number;
  injections: InjectionItem[];
  sessions: InjectionSessionGroup[];
  items_by_id: Record<string, KnowledgeSummary>;
}

export interface RecurrenceItem {
  item_id: string;
  title: string;
  project: string;
  status: string;
  injected_count: number;
  injection_log_ids: number[];
  session_ids: string[];
  first_injected_at: string;
  recurrences_in_window: number;
  recurrences_before_injection: number;
  recurrences_after_injection: number;
  historical_recurrences: number;
  matched_episode_ids: string[];
  avoided: boolean;
  reason: string;
}

export interface SkillUsageItem {
  slug: string;
  proposal_id: string;
  paths: string[];
  content_digest: string;
  shipped_at: string;
  invocations: number;
  invocations_total: number;
  window_days: number;
  last_invoked_at: string;
  days_since_last_use: number | null;
  suggest_archive: boolean;
}

export interface WeeklyMetricsResponse {
  week: string;
  start_day: string;
  end_day: string;
  injections: number;
  sessions_covered: number;
  total_sessions: number;
  coverage_rate: number;
  referenced: number;
  reference_rate: number;
  helpful: number;
  not_applicable: number;
  wrong: number;
  helpful_rate: number;
  avoided_recurrences: number;
  avoided_item_ids: string[];
  total_recurrences: number;
  recurrence_items: RecurrenceItem[];
  new_invariants: number;
  candidates: number;
  active_total: number;
  superseded_this_week: number;
  skills: SkillUsageItem[];
}

export interface OnboardingWorkspaceCandidate {
  path: string;
  repo_count: number;
  sample_repos: string[];
  recommended: boolean;
}

export interface OnboardingToolCandidate {
  id: string;
  label: string;
  detected: boolean;
  kind: "builtin" | "plugin_template";
  template_id: string;
  detail: string;
  recommended: boolean;
}

export interface OnboardingLlmCandidate {
  id: string;
  label: string;
  provider: string;
  base_url: string;
  model_folio: string;
  local_cli_command?: string;
  ready: boolean;
  source_note: string;
}

export interface OnboardingDetectResponse {
  workspace_candidates: OnboardingWorkspaceCandidate[];
  git_identity: { name: string; email: string };
  detected_tools: OnboardingToolCandidate[];
  llm_candidates: OnboardingLlmCandidate[];
  recommended_llm_id: string;
  already_completed: boolean;
}

export interface OnboardingCompletePayload {
  workspace_parents?: string[] | null;
  project_roots?: string[] | null;
  git_author_name?: string | null;
  git_author_email?: string | null;
  enabled_collectors?: string[] | null;
  install_plugin_templates?: string[];
  gateway?: {
    provider?: string;
    base_url?: string;
    model_folio?: string;
    api_key?: string;
    local_cli_command?: string;
    timeout_seconds?: number;
    keep_existing?: boolean;
  } | null;
  skip_llm?: boolean;
  scan_days?: number;
}

export interface OnboardingCompleteResponse {
  ok: boolean;
  onboarding_completed: boolean;
  scan_summary: {
    clean_events: number;
    bundles_built: number;
    days_with_data: string[];
  };
  settings: V2Settings;
  gateway: GatewayMasked;
}

export interface PluginTemplateItem {
  id: string;
  name: string;
  filename: string;
  description: string;
}

export interface PluginScriptItem {
  id: string;
  filename: string;
  path: string;
  enabled: boolean;
  description: string;
  size_bytes: number;
}

export interface PluginDryRunResult {
  plugin_id: string;
  ok: boolean;
  events_count: number;
  sample_events: SubstrateEventRow[];
  stderr: string;
  elapsed_ms: number;
}

export interface DoctorCheckItem {
  id: string;
  name: string;
  status: "ok" | "warn" | "error" | string;
  required: boolean;
  detail: string;
  value?: unknown;
}

export interface DoctorReport {
  checks: DoctorCheckItem[];
  ready: boolean;
  summary: string;
}

export interface IncinerateResult {
  events_deleted: number;
  episodes_deleted: number;
  folios_deleted?: number;
  bundles_deleted?: number;
  files_deleted?: number;
  exclusion_added?: boolean;
}

export type SseEventType =
  | "substrate.updated"
  | "scan.progress"
  | "todo.changed"
  | "folio.updated"
  | "ledger.changed"
  | "knowledge.changed"
  | "injection.logged"
  | "heartbeat"
  | "poll.tick";

export interface SseEventMessage {
  event: SseEventType | string;
  data: Record<string, unknown>;
  at: string;
}

export interface TacitLawItem {
  day: string;
  displayDate: string;
  tileId: string;
  track: string;
  title: string;
  metric: string;
  tacitLaw: string;
  proofFile: string;
}
