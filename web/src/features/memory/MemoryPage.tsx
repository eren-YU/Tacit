import { useCallback, useEffect, useMemo, useState } from "react";
import { History, List, Plus, Search, X } from "lucide-react";
import type {
  KnowledgeItem,
  KnowledgeKind,
  KnowledgeListResponse,
  KnowledgeStatus,
  V2StateResponse,
} from "../../types/api";
import { api } from "../../api/endpoints";
import { invalidateTags } from "../../api/resource";
import { useRouter } from "../../app/router";
import { t } from "../../copy";
import { isDemoMode } from "../../demo/flag";
import {
  Button,
  IconButton,
  Input,
  Overlay,
  Select,
  Tabs,
  Textarea,
  useToast,
} from "../../components/ui";
import { BeliefTimeline } from "./BeliefTimeline";
import { CandidateQueue } from "./CandidateQueue";
import { KnowledgeDetail } from "./KnowledgeDetail";
import { KnowledgeList } from "./KnowledgeList";
import "./memory.css";

type MemoryTab = "candidate" | "active" | "inactive";

const KIND_OPTIONS = [
  { value: "", label: "全部类型" },
  { value: "dead_end", label: "避坑" },
  { value: "invariant", label: "不变量" },
  { value: "decision", label: "决策" },
  { value: "open_loop", label: "待解线索" },
] as const;

const CREATE_KIND_OPTIONS = KIND_OPTIONS.filter((o) => o.value !== "");

const CREATE_STATUS_OPTIONS = [
  { value: "active", label: "生效中" },
  { value: "candidate", label: "待确认" },
] as const;

function useIsDesktopSplit(): boolean {
  const [isDesktop, setIsDesktop] = useState<boolean>(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return true;
    }
    return window.matchMedia("(min-width: 1200px)").matches;
  });

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(min-width: 1200px)");
    const onChange = () => setIsDesktop(mq.matches);
    onChange();
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", onChange);
      return () => mq.removeEventListener("change", onChange);
    }
    return undefined;
  }, []);

  return isDesktop;
}

function normalizeTab(raw?: string): MemoryTab {
  if (raw === "active") return "active";
  if (raw === "inactive" || raw === "superseded") return "inactive";
  return "candidate";
}

function basenameProject(rootPath: string): string {
  const cleaned = rootPath.replace(/\/+$/, "");
  const parts = cleaned.split("/");
  return parts[parts.length - 1] || cleaned;
}

export interface MemoryPageProps {
  state?: V2StateResponse | null;
  itemId?: string;
  onCandidatesChanged?: () => void;
}

export function MemoryPage({ state, itemId, onCandidatesChanged }: MemoryPageProps) {
  const { route, navigate, updateQuery } = useRouter();
  const { showToast } = useToast();
  const isDesktop = useIsDesktopSplit();
  const readOnly = isDemoMode();
  const readOnlyTitle = readOnly ? "示例模式只读" : undefined;

  const routeQuery = route.name === "memory" ? route : null;
  const activeTab = normalizeTab(routeQuery?.status);
  const kindFilter = routeQuery?.kind ?? "";
  const projectFilter = routeQuery?.project ?? "";
  const showTimeline = activeTab === "inactive" && routeQuery?.view === "timeline";

  const [searchInput, setSearchInput] = useState(routeQuery?.q ?? "");
  const [debouncedQ, setDebouncedQ] = useState(routeQuery?.q ?? "");
  const [selectedId, setSelectedId] = useState<string | undefined>(itemId);

  const [items, setItems] = useState<KnowledgeItem[]>([]);
  const [nextCursor, setNextCursor] = useState("");
  const [counts, setCounts] = useState<{ candidate: number; active: number; inactive: number }>({
    candidate: state?.knowledge_candidates ?? 0,
    active: 0,
    inactive: 0,
  });
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const [knownProjects, setKnownProjects] = useState<string[]>([]);

  // Create dialog state
  const [createOpen, setCreateOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createKind, setCreateKind] = useState<KnowledgeKind>("invariant");
  const [createTitle, setCreateTitle] = useState("");
  const [createBody, setCreateBody] = useState("");
  const [createProject, setCreateProject] = useState("");
  const [createTerms, setCreateTerms] = useState("");
  const [createStatus, setCreateStatus] = useState<KnowledgeStatus>("active");

  useEffect(() => {
    setSelectedId(itemId);
  }, [itemId]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQ(searchInput.trim());
    }, 220);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const patchMemoryQuery = useCallback(
    (patch: { status?: string | null; kind?: string | null; project?: string | null; q?: string | null; view?: string | null }) => {
      if (route.name === "memory") {
        updateQuery(patch);
        return;
      }
      const next = new URLSearchParams();
      const merged: Record<string, string | null | undefined> = {
        status: patch.status !== undefined ? patch.status : activeTab,
        kind: patch.kind !== undefined ? patch.kind : kindFilter || null,
        project: patch.project !== undefined ? patch.project : projectFilter || null,
        q: patch.q !== undefined ? patch.q : debouncedQ || null,
        view: patch.view !== undefined ? patch.view : showTimeline ? "timeline" : null,
      };
      for (const [k, v] of Object.entries(merged)) {
        if (v) next.set(k, v);
      }
      const qs = next.toString();
      navigate(qs ? `/memory?${qs}` : "/memory");
    },
    [route.name, updateQuery, navigate, activeTab, kindFilter, projectFilter, debouncedQ, showTimeline]
  );

  useEffect(() => {
    if (route.name === "memory" && (route.q ?? "") !== debouncedQ) {
      updateQuery({ q: debouncedQ || null });
    }
  }, [debouncedQ, route, updateQuery]);

  const fetchList = useCallback(
    async (cursor = "", append = false) => {
      if (append) setLoadingMore(true);
      else setLoading(true);
      setError(null);
      try {
        const res: KnowledgeListResponse = await api.knowledge.list({
          status: activeTab,
          kind: kindFilter || undefined,
          project: projectFilter || undefined,
          q: debouncedQ || undefined,
          cursor: cursor || undefined,
          limit: activeTab === "candidate" ? 100 : 30,
        });
        setCounts(res.counts);
        setNextCursor(res.next_cursor || "");
        setItems((prev) => (append ? [...prev, ...res.items] : res.items));
        setKnownProjects((prev) => {
          const next = new Set(prev);
          for (const it of res.items) {
            if (it.project) next.add(it.project);
          }
          return Array.from(next).sort();
        });
      } catch (err) {
        setError(err instanceof Error ? err : new Error(t("common.error")));
      } finally {
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [activeTab, kindFilter, projectFilter, debouncedQ]
  );

  useEffect(() => {
    void fetchList("", false);
  }, [fetchList, refreshTick]);

  const projectOptions = useMemo(() => {
    const set = new Set<string>(knownProjects);
    for (const bundle of state?.bundles ?? []) {
      for (const proj of bundle.projects ?? []) {
        if (proj) set.add(proj);
      }
    }
    for (const root of state?.settings?.project_roots ?? []) {
      const name = basenameProject(root);
      if (name) set.add(name);
    }
    set.add("global");
    return [
      { value: "", label: "全部项目" },
      ...Array.from(set)
        .sort()
        .map((p) => ({ value: p, label: p })),
    ];
  }, [knownProjects, state]);

  const handleTabChange = (nextTab: MemoryTab) => {
    patchMemoryQuery({
      status: nextTab,
      view: nextTab === "inactive" ? routeQuery?.view ?? null : null,
    });
  };

  const handleToggleTimeline = () => {
    patchMemoryQuery({ view: showTimeline ? null : "timeline" });
  };

  const handleSelectItem = (targetId: string) => {
    if (isDesktop) {
      setSelectedId(targetId);
    } else {
      navigate(`/memory/${encodeURIComponent(targetId)}`);
    }
  };

  const handleSelectKnowledge = (item: KnowledgeItem) => {
    handleSelectItem(item.item_id);
  };

  const handleMutated = useCallback(() => {
    invalidateTags(["knowledge"]);
    setRefreshTick((n) => n + 1);
    onCandidatesChanged?.();
  }, [onCandidatesChanged]);

  const handleCreate = async () => {
    if (readOnly || creating) return;
    const title = createTitle.trim();
    if (!title) {
      showToast("请填写记忆标题", { tone: "warn" });
      return;
    }
    setCreating(true);
    try {
      const res = await api.knowledge.create({
        kind: createKind,
        title,
        body: createBody.trim(),
        project: createProject.trim(),
        trigger_terms: createTerms.trim(),
        status: createStatus,
        confidence: 0.9,
      });
      setCreateOpen(false);
      setCreateTitle("");
      setCreateBody("");
      setCreateProject("");
      setCreateTerms("");
      showToast(t("memory.createdToast"), { tone: "ok" });
      handleMutated();
      if (res.item?.item_id) {
        handleSelectItem(res.item.item_id);
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setCreating(false);
    }
  };

  // On narrow viewports, /memory/:id renders a focused detail page with back link.
  if (!isDesktop && itemId) {
    return (
      <div className="mem-page">
        <KnowledgeDetail
          itemId={itemId}
          readOnly={readOnly}
          enableMemoryEditShortcut
          onBack={() => navigate("/memory")}
          onChanged={handleMutated}
          onSelectItem={(id) => navigate(`/memory/${encodeURIComponent(id)}`)}
        />
      </div>
    );
  }

  const showRightDetail = isDesktop && Boolean(selectedId);

  return (
    <div className="mem-page">
      <header className="mem-header">
        <div className="mem-heading">
          <h1 className="mem-title">{t("memory.title")}</h1>
          <p className="mem-subtitle">{t("memory.subtitle")}</p>
        </div>
        <Button
          variant="primary"
          size="sm"
          icon={<Plus size={14} aria-hidden="true" />}
          disabled={readOnly}
          title={readOnlyTitle}
          onClick={() => setCreateOpen(true)}
        >
          新建记忆
        </Button>
      </header>

      <div className="mem-toolbar">
        <Tabs<MemoryTab>
          ariaLabel="记忆状态标签"
          value={activeTab}
          onChange={handleTabChange}
          items={[
            { value: "candidate", label: t("memory.pending"), badge: counts.candidate },
            { value: "active", label: t("memory.active"), badge: counts.active },
            { value: "inactive", label: t("memory.superseded"), badge: counts.inactive },
          ]}
        />

        <div className="mem-filters">
          <div className="mem-filter-select">
            <Select
              aria-label="按类型筛选"
              value={kindFilter}
              options={KIND_OPTIONS}
              onChange={(e) => patchMemoryQuery({ kind: e.target.value || null })}
            />
          </div>
          <div className="mem-filter-select">
            <Select
              aria-label="按项目筛选"
              value={projectFilter}
              options={projectOptions}
              onChange={(e) => patchMemoryQuery({ project: e.target.value || null })}
            />
          </div>
          <div className="mem-filter-search">
            <Input
              aria-label="搜索记忆"
              placeholder={t("memory.filterSearchPlaceholder")}
              leading={<Search size={14} aria-hidden="true" />}
              trailing={
                searchInput ? (
                  <IconButton
                    size="sm"
                    aria-label={t("common.clear")}
                    onClick={() => {
                      setSearchInput("");
                      setDebouncedQ("");
                    }}
                  >
                    <X size={13} aria-hidden="true" />
                  </IconButton>
                ) : undefined
              }
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
            />
          </div>
        </div>
      </div>

      <div className={showRightDetail ? "mem-split mem-split--with-detail" : "mem-split"}>
        <main className="mem-main-col">
          {activeTab === "inactive" && (
            <div className="mem-inactive-bar">
              <span className="mem-tl-meta">
                {showTimeline ? t("memory.timeline") : `共 ${counts.inactive} 条已失效记录`}
              </span>
              <Button
                variant={showTimeline ? "primary" : "secondary"}
                size="sm"
                icon={showTimeline ? <List size={14} aria-hidden="true" /> : <History size={14} aria-hidden="true" />}
                onClick={handleToggleTimeline}
              >
                {showTimeline ? "返回列表视图" : "按时间线查看"}
              </Button>
            </div>
          )}

          {activeTab === "candidate" ? (
            <CandidateQueue
              items={items}
              loading={loading}
              error={error}
              selectedId={selectedId}
              readOnly={readOnly}
              onSelectDetail={handleSelectKnowledge}
              onChanged={handleMutated}
              onRetry={() => void fetchList("", false)}
            />
          ) : showTimeline ? (
            <BeliefTimeline
              readOnly={readOnly}
              refreshKey={refreshTick}
              onSelectItem={handleSelectItem}
              onChanged={handleMutated}
            />
          ) : (
            <KnowledgeList
              items={items}
              selectedId={selectedId}
              loading={loading}
              loadingMore={loadingMore}
              error={error}
              hasMore={Boolean(nextCursor)}
              emptyTitle={
                activeTab === "active" ? t("memory.emptyActive") : t("memory.emptySuperseded")
              }
              emptyReason={
                kindFilter || projectFilter || debouncedQ
                  ? "当前筛选条件下没有匹配结果，可尝试清空筛选。"
                  : activeTab === "active"
                    ? "在「待确认」中确认候选记忆，或点击右上角「新建记忆」。"
                    : "被取代、证伪、解决或归档的历史判断会集中展示在这里。"
              }
              onSelect={handleSelectKnowledge}
              onLoadMore={() => void fetchList(nextCursor, true)}
              onRetry={() => void fetchList("", false)}
            />
          )}
        </main>

        {showRightDetail && selectedId && (
          <aside className="mem-detail-pane">
            <KnowledgeDetail
              itemId={selectedId}
              readOnly={readOnly}
              onClose={() => {
                setSelectedId(undefined);
                if (route.name === "memory-detail") {
                  navigate("/memory");
                }
              }}
              onChanged={handleMutated}
              onSelectItem={handleSelectItem}
            />
          </aside>
        )}
      </div>

      <Overlay
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        variant="dialog"
        size="md"
        title="新建记忆"
        description="新增一条可跨天复用的工程判断，默认可在确认后注入 Agent。"
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setCreateOpen(false)} disabled={creating}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={creating}
              disabled={readOnly}
              title={readOnlyTitle}
              onClick={() => void handleCreate()}
            >
              {t("common.create")}
            </Button>
          </>
        }
      >
        <form
          className="mem-form"
          onSubmit={(e) => {
            e.preventDefault();
            void handleCreate();
          }}
        >
          <div className="mem-form-row">
            <Select
              label={t("memory.fieldKind")}
              value={createKind}
              options={CREATE_KIND_OPTIONS}
              onChange={(e) => setCreateKind(e.target.value as KnowledgeKind)}
            />
            <Select
              label={t("memory.status")}
              value={createStatus}
              options={CREATE_STATUS_OPTIONS}
              onChange={(e) => setCreateStatus(e.target.value as KnowledgeStatus)}
            />
          </div>
          <Input
            label={t("memory.fieldTitle")}
            placeholder="简洁描述这条可复用结论…"
            value={createTitle}
            onChange={(e) => setCreateTitle(e.target.value)}
            required
          />
          <Textarea
            label={t("memory.fieldBody")}
            rows={4}
            placeholder="补充触发条件、踩坑依据或实测对比…"
            value={createBody}
            onChange={(e) => setCreateBody(e.target.value)}
          />
          <div className="mem-form-row">
            <Input
              label={t("memory.fieldProject")}
              placeholder="例如：vortex-vl 或留空为 global"
              value={createProject}
              onChange={(e) => setCreateProject(e.target.value)}
            />
            <Input
              label="触发词"
              placeholder="空格分隔，如 retry backoff 429"
              value={createTerms}
              onChange={(e) => setCreateTerms(e.target.value)}
            />
          </div>
        </form>
      </Overlay>
    </div>
  );
}
