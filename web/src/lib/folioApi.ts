import type {
  BundleManifestSummary,
  CompilePreviewPayload,
  CrystallizeReportV2,
  CurationAction,
  DailyTodoItem,
  DailyTodoPayload,
  DoctorReport,
  EditorialStylePreset,
  FileRuleConfigItem,
  FolioDayV2,
  FolioSearchHit,
  GatewayMasked,
  IncinerateResult,
  OnboardingCompletePayload,
  OnboardingCompleteResponse,
  OnboardingDetectResponse,
  PluginDryRunResult,
  PluginScriptItem,
  PluginTemplateItem,
  SubstrateDayDetail,
  SubstrateEventRow,
  TacitLawItem,
  TrackConfigItem,
  V2Settings,
  V2StateResponse,
} from "../types/folio";

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function reqJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  if (!resp.ok) {
    let code = "HTTP_ERROR";
    let message = `HTTP ${resp.status}`;
    try {
      const body = await resp.json();
      if (body && typeof body.detail === "object" && body.detail !== null) {
        code = String(body.detail.code || code);
        message = String(body.detail.message || message);
      } else if (body && typeof body.detail === "string") {
        message = body.detail;
      }
    } catch {
      // ignore non-json error body
    }
    throw new ApiError(resp.status, code, message);
  }
  return (await resp.json()) as T;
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

export const folioApi = {
  getState: () => reqJson<V2StateResponse>("/api/v2/state"),
  getSubstrateDay: (day: string, includeEmpty = false) =>
    reqJson<SubstrateDayDetail>(
      `/api/v2/substrate/${encodeURIComponent(day)}${includeEmpty ? "?include_empty=true" : ""}`
    ),
  curateEvent: (day: string, event_id: string, action: CurationAction) =>
    reqJson<SubstrateDayDetail>(`/api/v2/substrate/${encodeURIComponent(day)}/curate`, {
      method: "POST",
      body: JSON.stringify({ event_id, action }),
    }),
  previewCompileDay: (day: string) =>
    reqJson<CompilePreviewPayload>(`/api/v2/folios/${encodeURIComponent(day)}/preview`),
  ingestNote: (payload: {
    text: string;
    title?: string;
    project?: string;
    tier?: "A" | "B" | "C";
    day?: string;
    kind?: string;
    occurred_at?: string;
    source_ref?: string;
  }) =>
    reqJson<{ ok: boolean; event: SubstrateEventRow; manifest: BundleManifestSummary }>("/api/v2/ingest", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getTodos: (day?: string) => {
    const suffix = day ? `?day=${encodeURIComponent(day)}` : "";
    return reqJson<DailyTodoPayload>(`/api/v2/todos${suffix}`);
  },
  addTodo: (payload: { day?: string; text: string; project?: string }) =>
    reqJson<{ todo?: DailyTodoItem } & Partial<DailyTodoItem>>("/api/v2/todos", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  toggleTodo: (todoId: string, done?: boolean) =>
    reqJson<{ todo?: DailyTodoItem } & Partial<DailyTodoItem>>(
      `/api/v2/todos/${encodeURIComponent(todoId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(done === undefined ? {} : { done }),
      }
    ),
  deleteTodo: (todoId: string) =>
    reqJson<{ ok: boolean; deleted?: boolean }>(`/api/v2/todos/${encodeURIComponent(todoId)}`, {
      method: "DELETE",
    }),
  getPlugins: () =>
    reqJson<{ plugins: PluginScriptItem[]; templates: PluginTemplateItem[]; plugins_dir: string }>(
      "/api/v2/plugins"
    ),
  installPluginTemplate: (template_id: string) =>
    reqJson<{ ok?: boolean; plugin?: PluginScriptItem; plugins?: PluginScriptItem[]; path?: string; id?: string; filename?: string }>(
      "/api/v2/plugins/install-template",
      {
        method: "POST",
        body: JSON.stringify({ template_id }),
      }
    ),
  dryRunPlugin: (plugin_id: string, days = 3) =>
    reqJson<PluginDryRunResult>(`/api/v2/plugins/${encodeURIComponent(plugin_id)}/dry-run`, {
      method: "POST",
      body: JSON.stringify({ days }),
    }),
  scanSubstrate: (days = 7, rescan = false) =>
    reqJson<Record<string, unknown>>("/api/v2/substrate/scan", {
      method: "POST",
      body: JSON.stringify({ days, rescan }),
    }),
  compileFolios: (days = 7, force = false) =>
    reqJson<{ folios: FolioDayV2[]; count: number }>("/api/v2/folios/compile", {
      method: "POST",
      body: JSON.stringify({ days, force }),
    }),
  compileDay: (day: string, force = false) =>
    reqJson<{ folio: FolioDayV2 }>(`/api/v2/folios/${encodeURIComponent(day)}/compile`, {
      method: "POST",
      body: JSON.stringify({ force }),
    }),
  updateFolioDay: (day: string, folio: FolioDayV2) =>
    reqJson<{ folio: FolioDayV2 }>(`/api/v2/folios/${encodeURIComponent(day)}`, {
      method: "PUT",
      body: JSON.stringify(folio),
    }),
  rewriteFolioDay: (day: string, instruction: string, currentFolio?: FolioDayV2) =>
    reqJson<{ folio: FolioDayV2 }>(`/api/v2/folios/${encodeURIComponent(day)}/rewrite`, {
      method: "POST",
      body: JSON.stringify({ instruction, current_folio: currentFolio }),
    }),
  searchFolios: (params: { q?: string; month?: string; track?: string; limit?: number } = {}) => {
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    if (params.month) qs.set("month", params.month);
    if (params.track) qs.set("track", params.track);
    if (params.limit) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return reqJson<{ hits: FolioSearchHit[]; count: number }>(`/api/v2/folios/search${suffix}`);
  },
  listLaws: (params: { q?: string; track?: string; limit?: number } = {}) => {
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    if (params.track) qs.set("track", params.track);
    if (params.limit) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return reqJson<{ laws: TacitLawItem[]; count: number }>(`/api/v2/laws${suffix}`);
  },
  getCachedCrystallize: (opts: { days?: number; startDay?: string; endDay?: string } = {}) => {
    const qs = new URLSearchParams();
    if (opts.days) qs.set("days", String(opts.days));
    if (opts.startDay) qs.set("start_day", opts.startDay);
    if (opts.endDay) qs.set("end_day", opts.endDay);
    return reqJson<{ cached: CrystallizeReportV2 | null }>(`/api/v2/crystallize?${qs.toString()}`);
  },
  crystallize: (opts: { days?: number; startDay?: string; endDay?: string; force?: boolean } = {}) =>
    reqJson<CrystallizeReportV2>("/api/v2/crystallize", {
      method: "POST",
      body: JSON.stringify({
        days: opts.days ?? 7,
        start_day: opts.startDay || "",
        end_day: opts.endDay || "",
        force: Boolean(opts.force),
      }),
    }),
  getSettings: () => reqJson<{ settings: V2Settings }>("/api/v2/settings"),
  updateSettings: (patch: V2SettingsUpdatePatch) =>
    reqJson<{ settings: V2Settings; gateway: GatewayMasked }>("/api/v2/settings", {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  updateGateway: (patch: {
    provider?: string;
    base_url?: string;
    model_folio?: string;
    api_key?: string;
    local_cli_command?: string;
    timeout_seconds?: number;
    keep_existing?: boolean;
  }) =>
    reqJson<{ gateway: GatewayMasked }>("/api/v2/gateway", {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  detectOnboarding: () => reqJson<OnboardingDetectResponse>("/api/v2/onboarding/detect"),
  completeOnboarding: (payload: OnboardingCompletePayload) =>
    reqJson<OnboardingCompleteResponse>("/api/v2/onboarding/complete", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  testGateway: () =>
    reqJson<{ ok: boolean; provider: string; model: string; latency_ms: number; message: string }>(
      "/api/v2/gateway/test",
      { method: "POST" }
    ),
  getDoctor: () => reqJson<DoctorReport>("/api/v2/doctor"),
  incinerateWindow: (payload: { start_day: string; end_day: string; add_exclusion?: boolean; reason?: string }) =>
    reqJson<IncinerateResult>("/api/v2/privacy/incinerate", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
