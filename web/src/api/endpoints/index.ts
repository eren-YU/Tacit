import type {
  BundleManifestSummary,
  CompilePreviewPayload,
  CrystallizeReportV2,
  CurationAction,
  DailyTodoItem,
  DailyTodoPayload,
  DoctorReport,
  FolioDayV2,
  FolioRevisionDetail,
  FolioRevisionItem,
  GatewayMasked,
  HookPreviewResponse,
  HooksStatusResponse,
  IncinerateResult,
  InjectionFeedbackVerdict,
  InjectionItem,
  InjectionsResponse,
  KnowledgeBatchAction,
  KnowledgeCreatePayload,
  KnowledgeDetail,
  KnowledgeItem,
  KnowledgeListResponse,
  KnowledgePatchPayload,
  KnowledgeTimelineItem,
  LedgerStatusResponse,
  LedgerVerifyResponse,
  OnboardingCompletePayload,
  OnboardingCompleteResponse,
  OnboardingDetectResponse,
  PeriodReport,
  PluginDryRunResult,
  PluginScriptItem,
  PluginTemplateItem,
  SearchHitFolio,
  SubstrateDayDetail,
  SubstrateEventRow,
  TacitLawItem,
  UnifiedSearchResponse,
  UsedTrackItem,
  V2Settings,
  V2SettingsUpdatePatch,
  V2StateResponse,
  WeeklyMetricsResponse,
} from "../../types/api";
import { isDemoMode } from "../../demo/flag";
import { ApiError, apiFetch, COMPILE_TIMEOUT_MS, setDemoModeChecker } from "../client";

type DemoModule = typeof import("../../demo");
let demoPromise: Promise<DemoModule> | null = null;
function loadDemo(): Promise<DemoModule> {
  if (!demoPromise) {
    demoPromise = import("../../demo");
  }
  return demoPromise;
}

setDemoModeChecker(isDemoMode);

function demoReadOnly(): never {
  throw new ApiError(403, "DEMO_READONLY", "示例模式只读");
}

function buildQs(params: Record<string, string | number | boolean | undefined | null>): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "" || v === false) continue;
    qs.set(k, String(v));
  }
  const s = qs.toString();
  return s ? `?${s}` : "";
}

async function demoFilterKnowledge(params: {
  status?: string;
  kind?: string;
  project?: string;
  q?: string;
  limit?: number;
}): Promise<KnowledgeListResponse> {
  const { DEMO_KNOWLEDGE_ITEMS } = await loadDemo();
  const st = (params.status || "").trim().toLowerCase();
  const kd = (params.kind || "").trim().toLowerCase();
  const proj = (params.project || "").trim().toLowerCase();
  const q = (params.q || "").trim().toLowerCase();

  const inactiveSet = new Set(["superseded", "falsified", "resolved", "archived"]);
  const filtered = DEMO_KNOWLEDGE_ITEMS.filter((item) => {
    if (st && st !== "all") {
      if (st === "inactive" ? !inactiveSet.has(item.status) : item.status !== st) {
        return false;
      }
    }
    if (kd && kd !== "all" && item.kind !== kd) return false;
    if (proj && proj !== "all" && item.project.toLowerCase() !== proj) return false;
    if (q) {
      const hay = `${item.title} ${item.body} ${item.trigger_terms} ${item.project}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const cap = params.limit ? Math.max(1, params.limit) : 50;
  return {
    items: filtered.slice(0, cap),
    next_cursor: "",
    total: filtered.length,
    counts: {
      candidate: DEMO_KNOWLEDGE_ITEMS.filter((i) => i.status === "candidate").length,
      active: DEMO_KNOWLEDGE_ITEMS.filter((i) => i.status === "active").length,
      inactive: DEMO_KNOWLEDGE_ITEMS.filter((i) => inactiveSet.has(i.status)).length,
    },
  };
}

async function demoUnifiedSearch(params: {
  q?: string;
  types?: string;
  since?: string;
  track?: string;
  limit?: number;
}): Promise<UnifiedSearchResponse> {
  const { DEMO_FOLIOS, DEMO_TODAY_SUBSTRATE } = await loadDemo();
  const q = (params.q || "").trim().toLowerCase();
  const since = (params.since || "").trim();
  const track = (params.track || "").trim().toUpperCase();
  const requested = params.types
    ? new Set(params.types.split(",").map((s) => s.trim().toLowerCase()).filter(Boolean))
    : new Set(["memory", "folios", "events"]);
  const cap = params.limit ?? 20;

  if (!q) {
    return { query: "", memory: [], folios: [], events: [], semantic_enabled: false, semantic_reason: "demo" };
  }

  const memory = requested.has("memory")
    ? (await demoFilterKnowledge({ q, limit: cap })).items.map((it) => ({ ...it, match_mode: "fts" }))
    : [];

  const folios: SearchHitFolio[] = requested.has("folios")
    ? DEMO_FOLIOS.filter((f) => {
        if (since && f.id < since) return false;
        if (track && !f.tiles.some((t) => t.track.toUpperCase() === track)) return false;
        const hay = `${f.headline} ${f.dayThesis} ${f.dayOverview} ${f.tiles.map((t) => `${t.title} ${t.summary} ${t.tacitLaw}`).join(" ")}`.toLowerCase();
        return hay.includes(q);
      })
        .slice(0, cap)
        .map((f) => ({
          day: f.id,
          shortDate: f.shortDate,
          displayDate: f.displayDate,
          weekday: f.weekday,
          headline: f.headline,
          dayThesis: f.dayThesis,
          tracks: Array.from(new Set(f.tiles.map((t) => t.track))),
          matchedSnippet: f.dayThesis,
          tileCount: f.tiles.length,
          userEdited: f.userEdited,
        }))
    : [];

  const allEvents = [
    ...DEMO_TODAY_SUBSTRATE.proofs,
    ...DEMO_TODAY_SUBSTRATE.decisions,
    ...DEMO_TODAY_SUBSTRATE.open_leads,
  ];
  const events = requested.has("events")
    ? allEvents
        .filter((ev) => {
          if (since && (ev.day || ev.occurred_at.slice(0, 10)) < since) return false;
          return `${ev.title} ${ev.excerpt} ${ev.project} ${ev.source_ref}`.toLowerCase().includes(q);
        })
        .slice(0, cap)
        .map((ev) => ({
          event_id: ev.event_id,
          source: ev.source,
          kind: ev.kind,
          day: ev.day || ev.occurred_at.slice(0, 10),
          occurred_at: ev.occurred_at,
          project: ev.project,
          title: ev.title,
          snippet: ev.excerpt.slice(0, 240),
          source_ref: ev.source_ref,
          is_error: Boolean(ev.is_error),
          score: 0.8,
        }))
    : [];

  return {
    query: params.q || "",
    memory,
    folios,
    events,
    semantic_enabled: false,
    semantic_reason: "demo_mode",
  };
}

export const api = {
  state: {
    get: async (): Promise<V2StateResponse> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_STATE;
      return apiFetch<V2StateResponse>("/api/v2/state");
    },
  },

  substrate: {
    getDay: async (day: string, includeEmpty = false): Promise<SubstrateDayDetail> => {
      if (isDemoMode()) {
        const { DEMO_TODAY_SUBSTRATE } = await loadDemo();
        if (day === DEMO_TODAY_SUBSTRATE.manifest?.day) return DEMO_TODAY_SUBSTRATE;
        if (includeEmpty) {
          return {
            manifest: null,
            proofs: [],
            decisions: [],
            open_leads: [],
            filtered: [],
            curation: {},
            coverage: {},
          };
        }
        return DEMO_TODAY_SUBSTRATE;
      }
      const qs = buildQs({ include_empty: includeEmpty ? "true" : undefined });
      return apiFetch<SubstrateDayDetail>(`/api/v2/substrate/${encodeURIComponent(day)}${qs}`);
    },
    curate: async (day: string, eventId: string, action: CurationAction): Promise<SubstrateDayDetail> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch<SubstrateDayDetail>(`/api/v2/substrate/${encodeURIComponent(day)}/curate`, {
        method: "POST",
        body: JSON.stringify({ event_id: eventId, action }),
      });
    },
    scan: async (days = 7, rescan = false): Promise<Record<string, unknown>> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch<Record<string, unknown>>("/api/v2/substrate/scan", {
        method: "POST",
        body: JSON.stringify({ days, rescan }),
        timeoutMs: COMPILE_TIMEOUT_MS,
      });
    },
    ingest: async (payload: {
      text: string;
      title?: string;
      project?: string;
      tier?: "A" | "B" | "C";
      day?: string;
      kind?: string;
      occurred_at?: string;
      source_ref?: string;
    }): Promise<{ ok: boolean; event: SubstrateEventRow; manifest: BundleManifestSummary }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/ingest", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },
  },

  todos: {
    list: async (day?: string): Promise<DailyTodoPayload> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_TODOS;
      return apiFetch<DailyTodoPayload>(`/api/v2/todos${buildQs({ day })}`);
    },
    add: async (
      day: string,
      text: string,
      project = ""
    ): Promise<{ todo?: DailyTodoItem } & Partial<DailyTodoItem>> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/todos", {
        method: "POST",
        body: JSON.stringify({ day, text, project }),
      });
    },
    toggle: async (
      id: string,
      done?: boolean
    ): Promise<{ todo?: DailyTodoItem } & Partial<DailyTodoItem>> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch(`/api/v2/todos/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify(done === undefined ? {} : { done }),
      });
    },
    remove: async (id: string): Promise<{ ok: boolean; deleted?: boolean; todo_id?: string }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch(`/api/v2/todos/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
    },
  },

  folios: {
    list: async (): Promise<FolioDayV2[]> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_FOLIOS;
      const st = await apiFetch<V2StateResponse>("/api/v2/state");
      return st.folios;
    },
    get: async (day: string): Promise<{ folio: FolioDayV2 }> => {
      if (isDemoMode()) {
        const { DEMO_FOLIOS } = await loadDemo();
        const hit = DEMO_FOLIOS.find((f) => f.id === day);
        if (!hit) throw new ApiError(404, "FOLIO_NOT_FOUND", `示例数据中无 ${day}`);
        return { folio: hit };
      }
      return apiFetch<{ folio: FolioDayV2 }>(`/api/v2/folios/${encodeURIComponent(day)}`);
    },
    preview: async (day: string): Promise<CompilePreviewPayload> => {
      if (isDemoMode()) return { ...(await loadDemo()).DEMO_COMPILE_PREVIEW, day };
      return apiFetch<CompilePreviewPayload>(`/api/v2/folios/${encodeURIComponent(day)}/preview`);
    },
    compileDay: async (day: string, force = false): Promise<{ folio: FolioDayV2 }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch<{ folio: FolioDayV2 }>(`/api/v2/folios/${encodeURIComponent(day)}/compile`, {
        method: "POST",
        body: JSON.stringify({ force }),
        timeoutMs: COMPILE_TIMEOUT_MS,
      });
    },
    compileDays: async (days = 7, force = false): Promise<{ folios: FolioDayV2[]; count: number }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch<{ folios: FolioDayV2[]; count: number }>("/api/v2/folios/compile", {
        method: "POST",
        body: JSON.stringify({ days, force }),
        timeoutMs: COMPILE_TIMEOUT_MS,
      });
    },
    save: async (day: string, folio: FolioDayV2): Promise<{ folio: FolioDayV2 }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch<{ folio: FolioDayV2 }>(`/api/v2/folios/${encodeURIComponent(day)}`, {
        method: "PUT",
        body: JSON.stringify(folio),
      });
    },
    rewrite: async (
      day: string,
      instruction: string,
      currentFolio?: FolioDayV2
    ): Promise<{ folio: FolioDayV2 }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch<{ folio: FolioDayV2 }>(`/api/v2/folios/${encodeURIComponent(day)}/rewrite`, {
        method: "POST",
        body: JSON.stringify({ instruction, current_folio: currentFolio }),
        timeoutMs: COMPILE_TIMEOUT_MS,
      });
    },
    revisions: async (day: string): Promise<{ day: string; revisions: FolioRevisionItem[] }> => {
      if (isDemoMode()) {
        const { DEMO_FOLIO_REVISIONS } = await loadDemo();
        return { day, revisions: DEMO_FOLIO_REVISIONS[day] || [] };
      }
      return apiFetch<{ day: string; revisions: FolioRevisionItem[] }>(
        `/api/v2/folios/${encodeURIComponent(day)}/revisions`
      );
    },
    revisionDetail: async (
      day: string,
      rev: string
    ): Promise<{ day: string; revision: FolioRevisionDetail }> => {
      if (isDemoMode()) {
        const { DEMO_FOLIO_REVISIONS, DEMO_FOLIOS } = await loadDemo();
        const meta = (DEMO_FOLIO_REVISIONS[day] || []).find((r) => r.rev_id === rev);
        const folio = DEMO_FOLIOS.find((f) => f.id === day) || null;
        if (!meta) throw new ApiError(404, "REVISION_NOT_FOUND", `示例修订不存在: ${rev}`);
        return {
          day,
          revision: {
            rev_id: meta.rev_id,
            day: meta.day,
            parent_rev: meta.parent_rev,
            op: meta.op,
            author_kind: meta.author_kind,
            author_detail: meta.author_detail,
            day_root: meta.day_root,
            prompt_digest: meta.prompt_digest,
            evidence: meta.evidence,
            created_at: meta.created_at,
            object_present: true,
            folio,
          },
        };
      }
      return apiFetch<{ day: string; revision: FolioRevisionDetail }>(
        `/api/v2/folios/${encodeURIComponent(day)}/revisions/${encodeURIComponent(rev)}`
      );
    },
    restore: async (
      day: string,
      revId: string
    ): Promise<{ day: string; rev_id: string; restored_from: string; folio: FolioDayV2 }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch(`/api/v2/folios/${encodeURIComponent(day)}/restore`, {
        method: "POST",
        body: JSON.stringify({ rev_id: revId }),
      });
    },
    crystallize: async (req: {
      days?: number;
      start_day?: string;
      end_day?: string;
      force?: boolean;
    }): Promise<CrystallizeReportV2> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch<CrystallizeReportV2>("/api/v2/crystallize", {
        method: "POST",
        body: JSON.stringify({
          days: req.days ?? 7,
          start_day: req.start_day || "",
          end_day: req.end_day || "",
          force: Boolean(req.force),
        }),
        timeoutMs: COMPILE_TIMEOUT_MS,
      });
    },
    crystallizeCached: async (
      days = 7,
      start = "",
      end = ""
    ): Promise<{ cached: CrystallizeReportV2 | null }> => {
      if (isDemoMode()) return { cached: (await loadDemo()).DEMO_CRYSTAL_REPORT };
      const qs = buildQs({ days, start_day: start, end_day: end });
      return apiFetch<{ cached: CrystallizeReportV2 | null }>(`/api/v2/crystallize${qs}`);
    },
    crystallizePeriod: async (
      period: "month" | "quarter" = "month",
      anchor = ""
    ): Promise<PeriodReport> => {
      if (isDemoMode()) {
        const { DEMO_PERIOD_REPORT } = await loadDemo();
        return { ...DEMO_PERIOD_REPORT, period, anchor: anchor || DEMO_PERIOD_REPORT.anchor };
      }
      return apiFetch<PeriodReport>(`/api/v2/crystallize/period${buildQs({ period, anchor })}`);
    },
    laws: async (params: { q?: string; track?: string; limit?: number } = {}): Promise<{ laws: TacitLawItem[]; count: number }> => {
      if (isDemoMode()) {
        const { DEMO_LAWS } = await loadDemo();
        const q = (params.q || "").trim().toLowerCase();
        const track = (params.track || "").trim().toUpperCase();
        const list = DEMO_LAWS.filter((l) => {
          if (track && l.track.toUpperCase() !== track) return false;
          if (q && !`${l.title} ${l.tacitLaw} ${l.proofFile}`.toLowerCase().includes(q)) return false;
          return true;
        });
        return { laws: list.slice(0, params.limit ?? 200), count: list.length };
      }
      return apiFetch<{ laws: TacitLawItem[]; count: number }>(
        `/api/v2/laws${buildQs({ q: params.q, track: params.track, limit: params.limit })}`
      );
    },
  },

  ledger: {
    status: async (): Promise<LedgerStatusResponse> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_LEDGER_STATUS;
      return apiFetch<LedgerStatusResponse>("/api/v2/ledger/status");
    },
    verify: async (
      opts: { day?: string; all?: boolean; deep?: boolean } = {}
    ): Promise<LedgerVerifyResponse> => {
      if (isDemoMode()) {
        const { DEMO_LEDGER_VERIFY } = await loadDemo();
        if (opts.day) {
          const matched = DEMO_LEDGER_VERIFY.days.filter((d) => d.day === opts.day);
          return { ...DEMO_LEDGER_VERIFY, checked_days: matched.length, days: matched };
        }
        return DEMO_LEDGER_VERIFY;
      }
      const qs = buildQs({
        day: opts.day,
        all: opts.all ? "true" : undefined,
        deep: opts.deep ? "true" : undefined,
      });
      return apiFetch<LedgerVerifyResponse>(`/api/v2/ledger/verify${qs}`);
    },
  },

  knowledge: {
    list: async (params: {
      status?: string;
      kind?: string;
      project?: string;
      q?: string;
      cursor?: string;
      limit?: number;
    } = {}): Promise<KnowledgeListResponse> => {
      if (isDemoMode()) return demoFilterKnowledge(params);
      return apiFetch<KnowledgeListResponse>(`/api/v2/knowledge${buildQs(params)}`);
    },
    get: async (id: string): Promise<{ item: KnowledgeDetail }> => {
      if (isDemoMode()) {
        const { buildDemoKnowledgeDetail } = await loadDemo();
        const detail = buildDemoKnowledgeDetail(id);
        if (!detail) throw new ApiError(404, "KNOWLEDGE_NOT_FOUND", `示例记忆不存在: ${id}`);
        return { item: detail };
      }
      return apiFetch<{ item: KnowledgeDetail }>(`/api/v2/knowledge/${encodeURIComponent(id)}`);
    },
    create: async (
      payload: KnowledgeCreatePayload
    ): Promise<{ item: KnowledgeItem; action: string }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/knowledge", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },
    patch: async (
      id: string,
      patch: KnowledgePatchPayload
    ): Promise<{ item: KnowledgeItem }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch(`/api/v2/knowledge/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
    },
    batch: async (
      ids: string[],
      action: KnowledgeBatchAction
    ): Promise<{ action: string; status: string; updated: string[]; missing: string[]; count: number }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/knowledge/batch", {
        method: "POST",
        body: JSON.stringify({ ids, action }),
      });
    },
    timeline: async (limit = 100): Promise<{ items: KnowledgeTimelineItem[]; count: number }> => {
      if (isDemoMode()) {
        const { DEMO_KNOWLEDGE_TIMELINE } = await loadDemo();
        const items = DEMO_KNOWLEDGE_TIMELINE.slice(0, limit);
        return { items, count: items.length };
      }
      return apiFetch(`/api/v2/knowledge/timeline${buildQs({ limit })}`);
    },
    revertSupersede: async (id: string): Promise<{ item: KnowledgeItem }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch(`/api/v2/knowledge/${encodeURIComponent(id)}/revert-supersede`, {
        method: "POST",
      });
    },
  },

  search: {
    query: async (params: {
      q?: string;
      types?: string;
      since?: string;
      track?: string;
      limit?: number;
    } = {}): Promise<UnifiedSearchResponse> => {
      if (isDemoMode()) return demoUnifiedSearch(params);
      return apiFetch<UnifiedSearchResponse>(`/api/v2/search${buildQs(params)}`);
    },
    usedTracks: async (
      since = ""
    ): Promise<{ tracks: UsedTrackItem[]; count: number; since: string }> => {
      if (isDemoMode()) {
        const { DEMO_USED_TRACKS } = await loadDemo();
        return { tracks: DEMO_USED_TRACKS, count: DEMO_USED_TRACKS.length, since };
      }
      return apiFetch(`/api/v2/tracks/used${buildQs({ since })}`);
    },
  },

  hooks: {
    status: async (): Promise<HooksStatusResponse> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_HOOKS_STATUS;
      return apiFetch<HooksStatusResponse>("/api/v2/hooks/status");
    },
    install: async (payload: {
      agent: "claude" | "codex" | "all";
      events?: string[];
      dry_run?: boolean;
    }): Promise<Record<string, unknown>> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/hooks/install", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },
    uninstall: async (agent: "claude" | "codex" | "all"): Promise<Record<string, unknown>> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/hooks/uninstall", {
        method: "POST",
        body: JSON.stringify({ agent }),
      });
    },
    preview: async (
      params: { project?: string; event?: string; prompt?: string } = {}
    ): Promise<HookPreviewResponse> => {
      if (isDemoMode()) {
        const { DEMO_HOOK_PREVIEW } = await loadDemo();
        return {
          ...DEMO_HOOK_PREVIEW,
          project: params.project ?? DEMO_HOOK_PREVIEW.project,
          event: params.event ?? DEMO_HOOK_PREVIEW.event,
        };
      }
      return apiFetch<HookPreviewResponse>(`/api/v2/hooks/preview${buildQs(params)}`);
    },
  },

  injections: {
    list: async (day = "", limit = 100): Promise<InjectionsResponse> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_INJECTIONS;
      return apiFetch<InjectionsResponse>(`/api/v2/injections${buildQs({ day, limit })}`);
    },
    feedback: async (
      id: number,
      itemId: string,
      verdict: InjectionFeedbackVerdict,
      note = ""
    ): Promise<{ injection: InjectionItem }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch(`/api/v2/injections/${encodeURIComponent(String(id))}/feedback`, {
        method: "POST",
        body: JSON.stringify({ item_id: itemId, verdict, note }),
      });
    },
  },

  metrics: {
    weekly: async (week = ""): Promise<WeeklyMetricsResponse> => {
      if (isDemoMode()) {
        const { DEMO_WEEKLY_METRICS } = await loadDemo();
        return week ? { ...DEMO_WEEKLY_METRICS, week } : DEMO_WEEKLY_METRICS;
      }
      return apiFetch<WeeklyMetricsResponse>(`/api/v2/metrics/weekly${buildQs({ week })}`);
    },
  },

  settings: {
    get: async (): Promise<{ settings: V2Settings; gateway: GatewayMasked }> => {
      if (isDemoMode()) {
        const { DEMO_SETTINGS } = await loadDemo();
        return { settings: DEMO_SETTINGS, gateway: DEMO_SETTINGS.gateway };
      }
      return apiFetch("/api/v2/settings");
    },
    update: async (
      patch: V2SettingsUpdatePatch
    ): Promise<{ settings: V2Settings; gateway: GatewayMasked }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/settings", {
        method: "PUT",
        body: JSON.stringify(patch),
      });
    },
    updateGateway: async (patch: {
      provider?: string;
      base_url?: string;
      model_folio?: string;
      api_key?: string;
      local_cli_command?: string;
      timeout_seconds?: number;
      keep_existing?: boolean;
    }): Promise<{ gateway: GatewayMasked }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/gateway", {
        method: "PUT",
        body: JSON.stringify(patch),
      });
    },
    testGateway: async (): Promise<{
      ok: boolean;
      provider: string;
      model: string;
      latency_ms: number;
      message: string;
    }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/gateway/test", { method: "POST" });
    },
    doctor: async (): Promise<DoctorReport> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_DOCTOR;
      return apiFetch<DoctorReport>("/api/v2/doctor");
    },
  },

  onboarding: {
    detect: async (): Promise<OnboardingDetectResponse> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_ONBOARDING_DETECT;
      return apiFetch<OnboardingDetectResponse>("/api/v2/onboarding/detect");
    },
    complete: async (payload: OnboardingCompletePayload): Promise<OnboardingCompleteResponse> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/onboarding/complete", {
        method: "POST",
        body: JSON.stringify(payload),
        timeoutMs: COMPILE_TIMEOUT_MS,
      });
    },
  },

  plugins: {
    list: async (): Promise<{
      plugins: PluginScriptItem[];
      templates: PluginTemplateItem[];
      plugins_dir: string;
    }> => {
      if (isDemoMode()) return (await loadDemo()).DEMO_PLUGINS;
      return apiFetch("/api/v2/plugins");
    },
    installTemplate: async (
      id: string
    ): Promise<{
      ok?: boolean;
      plugin?: PluginScriptItem;
      plugins?: PluginScriptItem[];
      path?: string;
      id?: string;
      filename?: string;
    }> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/plugins/install-template", {
        method: "POST",
        body: JSON.stringify({ template_id: id }),
      });
    },
    dryRun: async (id: string, days = 3): Promise<PluginDryRunResult> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch(`/api/v2/plugins/${encodeURIComponent(id)}/dry-run`, {
        method: "POST",
        body: JSON.stringify({ days }),
      });
    },
  },

  privacy: {
    incinerate: async (payload: {
      start_day: string;
      end_day: string;
      add_exclusion?: boolean;
      reason?: string;
    }): Promise<IncinerateResult> => {
      if (isDemoMode()) demoReadOnly();
      return apiFetch("/api/v2/privacy/incinerate", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },
  },
};
