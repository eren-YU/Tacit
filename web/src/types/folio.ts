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

export type SpectrumSegment = [number, number, TrackKey];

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
}

export interface FilteredStats {
  self_or_cron?: number;
  non_work_personal?: number;
  ephemeral_noise?: number;
  total_dropped?: number;
  total_kept?: number;
}

export type CurationAction = "star" | "exclude" | "rescue" | "normal";

export type EditorialStylePreset = "press" | "concise" | "english";

export interface FileRuleConfigItem {
  id: string;
  label: string;
  root: string;
  glob: string;
  tier: "A" | "B" | "C";
  enabled: boolean;
}

export interface BundleManifestSummary {
  schema?: string;
  day: string;
  bundle_sha256: string;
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
  tier: "A" | "B" | "C";
  source: string;
  kind: string;
  occurred_at: string;
  project: string;
  title: string;
  excerpt: string;
  source_ref: string;
  time_basis: string;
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

export interface SubstrateDayDetail {
  manifest: BundleManifestSummary | null;
  proofs: SubstrateEventRow[];
  decisions: SubstrateEventRow[];
  open_leads: SubstrateEventRow[];
  filtered?: FilteredEventRow[];
  curation?: Record<string, CurationAction>;
  todos?: DailyTodoPayload;
  coverage: Record<string, { state: string; events_found: number; errors: string[]; limits: string }>;
}

export interface PluginScriptItem {
  id: string;
  filename: string;
  path: string;
  enabled: boolean;
  description: string;
  size_bytes: number;
}

export interface PluginTemplateItem {
  id: string;
  name: string;
  filename: string;
  description: string;
}

export interface PluginDryRunResult {
  plugin_id: string;
  ok: boolean;
  events_count: number;
  sample_events: SubstrateEventRow[];
  stderr: string;
  elapsed_ms: number;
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

export interface GatewayMasked {
  provider: "openai_compatible" | "gemini_native" | "anthropic_native" | "local_cli" | "offline";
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

export interface CrystallizeReportV2 {
  windowLabel: string;
  weekly: string;
  star: string;
  compiledModel?: string;
  compiledProvider?: string;
  compiledAt?: string;
  daysCovered?: string[];
}

export interface FolioSearchHit {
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

export const TRACK_COLOR_PRESETS: { id: string; label: string; color: string; soft: string }[] = [
  { id: "teal", label: "青碧", color: "var(--c-multi)", soft: "var(--c-multi-soft)" },
  { id: "blue", label: "靛蓝", color: "var(--c-harbor)", soft: "var(--c-harbor-soft)" },
  { id: "amber", label: "琥珀", color: "var(--c-3d)", soft: "var(--c-3d-soft)" },
  { id: "violet", label: "紫晶", color: "var(--c-biz)", soft: "var(--c-biz-soft)" },
  { id: "green", label: "松绿", color: "var(--c-pass)", soft: "rgba(52, 211, 153, 0.12)" },
  { id: "slate", label: "岩灰", color: "var(--c-eng)", soft: "var(--c-eng-soft)" },
];

export const DEFAULT_TRACKS: TrackConfigItem[] = [
  {
    key: "FEATURE",
    label: "FEATURE",
    zh: "功能研发",
    color: "var(--c-multi)",
    soft: "var(--c-multi-soft)",
    keywords: ["feat", "feature", "ui", "frontend", "react", "page", "component", "api", "endpoint", "功能", "界面"],
  },
  {
    key: "INFRA",
    label: "INFRA",
    zh: "架构底座",
    color: "var(--c-harbor)",
    soft: "var(--c-harbor-soft)",
    keywords: ["infra", "db", "sqlite", "docker", "cache", "storage", "pipeline", "scheduler", "perf", "底座", "架构", "并发"],
  },
  {
    key: "QUALITY",
    label: "QUALITY",
    zh: "评测排障",
    color: "var(--c-3d)",
    soft: "var(--c-3d-soft)",
    keywords: ["fix", "bug", "test", "pytest", "eval", "benchmark", "harbor", "verify", "gate", "评测", "修复", "排障"],
  },
  {
    key: "PRODUCT",
    label: "PRODUCT",
    zh: "产品商业",
    color: "var(--c-biz)",
    soft: "var(--c-biz-soft)",
    keywords: ["pricing", "cost", "finops", "quote", "doc", "readme", "release", "商业", "报价", "成本", "文档"],
  },
  {
    key: "ENGINEERING",
    label: "ENGINEERING",
    zh: "通用工程",
    color: "var(--c-eng)",
    soft: "var(--c-eng-soft)",
    keywords: [],
  },
];

export const TRACK_META: Record<string, { label: string; zh: string; color: string; soft: string }> = {
  FEATURE: { label: "FEATURE", zh: "功能研发", color: "var(--c-multi)", soft: "var(--c-multi-soft)" },
  INFRA: { label: "INFRA", zh: "架构底座", color: "var(--c-harbor)", soft: "var(--c-harbor-soft)" },
  QUALITY: { label: "QUALITY", zh: "评测排障", color: "var(--c-3d)", soft: "var(--c-3d-soft)" },
  PRODUCT: { label: "PRODUCT", zh: "产品商业", color: "var(--c-biz)", soft: "var(--c-biz-soft)" },
  MULTIMODAL: { label: "MULTIMODAL", zh: "多模态产线", color: "var(--c-multi)", soft: "var(--c-multi-soft)" },
  SPATIAL: { label: "SPATIAL", zh: "空间与 3D", color: "var(--c-3d)", soft: "var(--c-3d-soft)" },
  HARBOR: { label: "HARBOR", zh: "Harbor 底座", color: "var(--c-harbor)", soft: "var(--c-harbor-soft)" },
  COMMERCIAL: { label: "COMMERCIAL", zh: "商业报价", color: "var(--c-biz)", soft: "var(--c-biz-soft)" },
  ENGINEERING: { label: "ENGINEERING", zh: "通用工程", color: "var(--c-eng)", soft: "var(--c-eng-soft)" },
};

export function resolveTrackMeta(
  trackKey: string,
  tracks?: TrackConfigItem[]
): { key: string; label: string; zh: string; color: string; soft: string } {
  const key = (trackKey || "ENGINEERING").trim().toUpperCase() || "ENGINEERING";
  if (tracks && tracks.length > 0) {
    const found = tracks.find((t) => t.key.toUpperCase() === key);
    if (found) {
      return {
        key: found.key,
        label: found.label || found.key,
        zh: found.zh || found.label || found.key,
        color: found.color || "var(--c-eng)",
        soft: found.soft || "var(--c-eng-soft)",
      };
    }
  }
  const builtin = TRACK_META[key];
  if (builtin) {
    return { key, ...builtin };
  }
  return {
    key,
    label: key,
    zh: key,
    color: "var(--c-eng)",
    soft: "var(--c-eng-soft)",
  };
}

export type SettingsSectionId = "gateway" | "sources" | "tracks" | "automation" | "privacy";

export interface SettingsPageProps {
  open: boolean;
  initialSection?: SettingsSectionId;
  state: V2StateResponse | null;
  theme: "void" | "paper";
  onToggleTheme: () => void;
  onClose: () => void;
  onStateChanged: () => Promise<void>;
  onToast: (msg: string) => void;
  onReopenOnboarding?: () => void;
}

export interface EvidenceDrawerProps {
  open: boolean;
  day: string;
  tile: FolioTileV2 | null;
  isSpecimen?: boolean;
  onClose: () => void;
}

export interface HistorySearchModalProps {
  open: boolean;
  initialTab?: "days" | "laws";
  folios: FolioDayV2[];
  tracks: TrackConfigItem[];
  isSpecimen: boolean;
  onClose: () => void;
  onSelectDay: (dayStr: string, tileId?: string | null) => void;
  onToast: (msg: string) => void;
}
