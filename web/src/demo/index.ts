import type { TrackConfigItem, UsedTrackItem, V2Settings, V2StateResponse } from "../types/api";
import {
  DEMO_CRYSTAL_REPORT,
  DEMO_FOLIOS,
  DEMO_FOLIO_REVISIONS,
  DEMO_LAWS,
  DEMO_LEDGER_STATUS,
  DEMO_LEDGER_VERIFY,
  DEMO_PERIOD_REPORT,
} from "./folios";
import {
  buildDemoKnowledgeDetail,
  DEMO_KNOWLEDGE,
  DEMO_KNOWLEDGE_ITEMS,
  DEMO_KNOWLEDGE_TIMELINE,
  DEMO_WEEKLY_METRICS,
} from "./memory";
import {
  DEMO_COMPILE_PREVIEW,
  DEMO_DOCTOR,
  DEMO_HOOKS_STATUS,
  DEMO_HOOK_PREVIEW,
  DEMO_INJECTIONS,
  DEMO_ONBOARDING_DETECT,
  DEMO_PLUGINS,
  DEMO_TODAY_SUBSTRATE,
  DEMO_TODOS,
} from "./today";

export { isDemoMode, setDemoMode } from "./flag";

const DEMO_TRACKS: TrackConfigItem[] = [
  {
    key: "MULTIMODAL",
    label: "MULTIMODAL",
    zh: "多模态产线",
    color: "var(--c-multi)",
    soft: "var(--c-multi-soft)",
    keywords: ["vortex", "parquet", "shard", "spot", "arrow"],
  },
  {
    key: "SPATIAL",
    label: "SPATIAL",
    zh: "空间与 3D",
    color: "var(--c-3d)",
    soft: "var(--c-3d-soft)",
    keywords: ["helios", "webgpu", "sdf", "octree", "mesh"],
  },
  {
    key: "HARBOR",
    label: "HARBOR",
    zh: "评测底座",
    color: "var(--c-harbor)",
    soft: "var(--c-harbor-soft)",
    keywords: ["aegis", "sandbox", "docker", "eval", "blind"],
  },
  {
    key: "COMMERCIAL",
    label: "COMMERCIAL",
    zh: "成本与商业",
    color: "var(--c-biz)",
    soft: "var(--c-biz-soft)",
    keywords: ["finops", "cost", "budget", "audit", "release"],
  },
  {
    key: "ENGINEERING",
    label: "ENGINEERING",
    zh: "通用工程",
    color: "var(--c-eng)",
    soft: "var(--c-eng-soft)",
    keywords: ["archive", "rsync", "sha256", "nvme"],
  },
];

const DEMO_GATEWAY = {
  provider: "offline" as const,
  base_url: "http://127.0.0.1:11434/v1",
  api_key: "",
  model_folio: "specimen-v3.2",
  local_cli_command: "codex",
  has_api_key: false,
  key_source: "demo",
  timeout_seconds: 90,
};

export const DEMO_SETTINGS: V2Settings = {
  timezone: "Asia/Shanghai",
  collection_paused: false,
  exclude_self_repo: true,
  silent_filter_enabled: true,
  silent_filter_keywords: ["valorant", "steam", "ranked match"],
  workspace_parents: ["~/Projects"],
  project_roots: ["~/Projects/vortex-vl", "~/Projects/helios-3d", "~/Projects/aegis-bench"],
  obsidian_vaults: [],
  git_author_filter_enabled: true,
  git_author_emails: ["builder@example.invalid"],
  git_author_names: ["Demo Builder"],
  auto_scan_enabled: true,
  auto_scan_interval_minutes: 30,
  auto_compile_nightly: false,
  auto_compile_hour: 22,
  tracks: DEMO_TRACKS,
  gateway: DEMO_GATEWAY,
  enabled_collectors: ["git", "claude_code", "codex", "file_rules", "inbox"],
  file_rules: [],
  disabled_plugins: [],
  editorial_style: "press",
  custom_compile_prompt: "",
  plugins_dir: "~/.tacit/plugins",
  onboarding_completed: true,
  config_version: 3,
  ledger: {
    seal_after_days: 2,
    sign: "off",
    timestamp: "off",
    min_evidence_coverage: 0.6,
    git: "auto",
  },
  hooks: {
    enabled: true,
    pretool_guard: false,
    min_score: 0.35,
    excluded_projects: [],
    events: ["session", "prompt"],
    server_port: 7420,
  },
  mcp: {
    write_enabled: true,
    max_writes_per_session: 30,
  },
  embedding: {
    provider: "off",
    model: "",
    base_url: "",
  },
};

export const DEMO_STATE: V2StateResponse = {
  version: "3.2.0",
  mode: "demo_specimen",
  folios: DEMO_FOLIOS,
  bundles: DEMO_TODAY_SUBSTRATE.manifest ? [DEMO_TODAY_SUBSTRATE.manifest] : [],
  tracks: DEMO_TRACKS,
  settings: DEMO_SETTINGS,
  sources: {
    active_roots: DEMO_SETTINGS.project_roots,
    auto_discovered_roots: DEMO_SETTINGS.project_roots,
    configured_roots: DEMO_SETTINGS.project_roots,
    updated_at: "2026-12-25T18:30:00Z",
    inbox_dir: "~/.tacit/inbox",
    sources_file: "~/.tacit/sources.json",
  },
  gateway: DEMO_GATEWAY,
  onboarding_completed: true,
  silent_filter_enabled: true,
  exclude_self_repo: true,
  last_substrate_scan_at: "2026-12-25T18:30:00Z",
  ledger: DEMO_LEDGER_STATUS.states,
  knowledge_candidates: DEMO_KNOWLEDGE.counts.candidate,
  semantic_enabled: false,
  hooks_installed: true,
};

export const DEMO_USED_TRACKS: UsedTrackItem[] = DEMO_TRACKS.map((tr) => {
  let tileCount = 0;
  const folioDays = new Set<string>();
  let lastDay = "";
  for (const folio of DEMO_FOLIOS) {
    for (const tile of folio.tiles) {
      if (tile.track.toUpperCase() === tr.key.toUpperCase()) {
        tileCount += 1;
        folioDays.add(folio.id);
        if (folio.id > lastDay) lastDay = folio.id;
      }
    }
  }
  return {
    key: tr.key,
    label: tr.label,
    zh: tr.zh,
    color: tr.color,
    soft: tr.soft,
    configured: true,
    count: tileCount,
    tile_count: tileCount,
    folio_count: folioDays.size,
    bundle_count: folioDays.size > 0 ? 1 : 0,
    last_day: lastDay,
  };
}).sort((a, b) => b.count - a.count);

export {
  buildDemoKnowledgeDetail,
  DEMO_COMPILE_PREVIEW,
  DEMO_CRYSTAL_REPORT,
  DEMO_DOCTOR,
  DEMO_FOLIOS,
  DEMO_FOLIO_REVISIONS,
  DEMO_HOOKS_STATUS,
  DEMO_HOOK_PREVIEW,
  DEMO_INJECTIONS,
  DEMO_KNOWLEDGE,
  DEMO_KNOWLEDGE_ITEMS,
  DEMO_KNOWLEDGE_TIMELINE,
  DEMO_LAWS,
  DEMO_LEDGER_STATUS,
  DEMO_LEDGER_VERIFY,
  DEMO_ONBOARDING_DETECT,
  DEMO_PERIOD_REPORT,
  DEMO_PLUGINS,
  DEMO_TODAY_SUBSTRATE,
  DEMO_TODOS,
  DEMO_WEEKLY_METRICS,
};
