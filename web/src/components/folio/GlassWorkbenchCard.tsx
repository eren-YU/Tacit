import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { folioApi } from "../../lib/folioApi";
import { getTodayIso } from "../../lib/markdownExport";
import type {
  CompilePreviewPayload,
  CurationAction,
  DailyTodoItem,
  DailyTodoPayload,
  FilteredEventRow,
  FolioDayV2,
  SettingsSectionId,
  SubstrateDayDetail,
  SubstrateEventRow,
} from "../../types/folio";

const MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
const WEEKDAYS_ZH = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

const SOURCE_LABELS: Record<string, string> = {
  git: "Git",
  claude_code: "Claude",
  codex: "Codex",
  codex_memory: "Codex",
  agy: "AGY",
  deepseek_harness: "DSH",
  zcode: "ZCode",
  feishu: "飞书",
  obsidian: "Obsidian",
  inbox: "投递箱",
  ingest: "随手记",
  proof: "文件",
  harbor: "Harbor",
  focus: "焦点",
};

const STYLE_LABELS: Record<string, string> = {
  press: "精炼出版风（默认）",
  concise: "极简要点直出",
  english: "英文技术日志 English",
};

const COMPILE_STAGES = [
  "① 锁定有效原料",
  "② 请求大模型编译",
  "③ 校验标题与去套话",
  "④ 封盘落盘",
];

type TimelineFilter = "all" | "star" | "A" | "B" | "C";

function formatCardDate(day: string): { displayDate: string; weekdayZh: string } {
  const parts = day.split("-").map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) {
    return { displayDate: day, weekdayZh: "" };
  }
  const dt = new Date(parts[0], parts[1] - 1, parts[2]);
  return {
    displayDate: `${MONTHS[dt.getMonth()]} ${String(dt.getDate()).padStart(2, "0")}`,
    weekdayZh: WEEKDAYS_ZH[dt.getDay()],
  };
}

function formatSourceLabel(src: string): string {
  if (!src) return "未知";
  if (SOURCE_LABELS[src]) return SOURCE_LABELS[src];
  if (src.startsWith("plugin:")) return `插件·${src.slice(7)}`;
  return src;
}

function formatClock(occurredAt: string): string {
  if (!occurredAt) return "--:--";
  const parsed = new Date(occurredAt);
  if (!Number.isNaN(parsed.getTime())) {
    return `${String(parsed.getHours()).padStart(2, "0")}:${String(parsed.getMinutes()).padStart(2, "0")}`;
  }
  const m = occurredAt.match(/T(\d{2}:\d{2})/);
  return m ? m[1] : "--:--";
}

function unwrapTodo(res: { todo?: DailyTodoItem } & Partial<DailyTodoItem>): DailyTodoItem | null {
  if (res.todo && res.todo.todo_id) return res.todo;
  if (res.todo_id) return res as DailyTodoItem;
  return null;
}

export interface GlassWorkbenchCardProps {
  day: string;
  hasCompiledFolio: boolean;
  compiledFolioSha?: string;
  hasApiKey: boolean;
  scanning: boolean;
  refreshToken?: string;
  recentActiveDaysCount?: number;
  onFlipToFolio?: () => void;
  onCompileDay: (day: string, force: boolean) => Promise<FolioDayV2>;
  onRescan14: () => Promise<void> | void;
  onOpenSettings: (section?: SettingsSectionId) => void;
  onStateChanged: () => Promise<void> | void;
  onToast: (msg: string) => void;
}

export const GlassWorkbenchCard: React.FC<GlassWorkbenchCardProps> = ({
  day,
  hasCompiledFolio,
  compiledFolioSha,
  hasApiKey,
  scanning,
  refreshToken = "",
  recentActiveDaysCount = 0,
  onFlipToFolio,
  onCompileDay,
  onRescan14,
  onOpenSettings,
  onStateChanged,
  onToast,
}) => {
  const [detail, setDetail] = useState<SubstrateDayDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadErr, setLoadErr] = useState("");
  const [filter, setFilter] = useState<TimelineFilter>("all");
  const [busyEventId, setBusyEventId] = useState<string | null>(null);
  const [noiseOpen, setNoiseOpen] = useState(false);

  // Todos state
  const [todoText, setTodoText] = useState("");
  const [todoBusy, setTodoBusy] = useState(false);

  // Quick ingest state
  const [ingestText, setIngestText] = useState("");
  const [ingestProject, setIngestProject] = useState("");
  const [ingestTier, setIngestTier] = useState<"A" | "B" | "C">("B");
  const [ingestBusy, setIngestBusy] = useState(false);

  // Preview modal state
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewData, setPreviewData] = useState<CompilePreviewPayload | null>(null);
  const [previewErr, setPreviewErr] = useState("");

  // 4-stage compile progress state
  const [compileStage, setCompileStage] = useState<number>(-1);
  const [compileErr, setCompileErr] = useState("");
  const stageTimersRef = useRef<number[]>([]);

  const clearStageTimers = useCallback(() => {
    stageTimersRef.current.forEach((id) => window.clearTimeout(id));
    stageTimersRef.current = [];
  }, []);

  useEffect(() => clearStageTimers, [clearStageTimers]);

  const fetchDay = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      setLoadErr("");
      try {
        const next = await folioApi.getSubstrateDay(day, true);
        setDetail(next);
      } catch (err) {
        setLoadErr(err instanceof Error ? err.message : String(err));
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [day]
  );

  useEffect(() => {
    clearStageTimers();
    setFilter("all");
    setNoiseOpen(false);
    setPreviewOpen(false);
    setPreviewData(null);
    setCompileStage(-1);
    setCompileErr("");
    void fetchDay(false);
  }, [day, fetchDay, clearStageTimers]);

  const prevRefreshTokenRef = useRef<string | null>(null);
  useEffect(() => {
    if (prevRefreshTokenRef.current === null) {
      prevRefreshTokenRef.current = refreshToken;
      return;
    }
    if (prevRefreshTokenRef.current !== refreshToken) {
      prevRefreshTokenRef.current = refreshToken;
      void fetchDay(true);
    }
  }, [refreshToken, fetchDay]);

  const isToday = day === getTodayIso();
  const hd = useMemo(() => formatCardDate(day), [day]);

  const curationMap = useMemo(() => detail?.curation || {}, [detail?.curation]);

  const allEvents = useMemo<SubstrateEventRow[]>(() => {
    if (!detail) return [];
    const combined = [...(detail.proofs || []), ...(detail.decisions || []), ...(detail.open_leads || [])];
    const annotated = combined.map((ev) => ({
      ...ev,
      curation: (curationMap[ev.event_id] || ev.curation || "normal") as CurationAction,
    }));
    return annotated.sort((a, b) => (b.occurred_at || "").localeCompare(a.occurred_at || ""));
  }, [detail, curationMap]);

  const counts = useMemo(() => {
    let starred = 0;
    let excluded = 0;
    let tierA = 0;
    let tierB = 0;
    let tierC = 0;
    for (const ev of allEvents) {
      if (ev.curation === "star") starred += 1;
      if (ev.curation === "exclude") excluded += 1;
      if (ev.tier === "A") tierA += 1;
      else if (ev.tier === "B") tierB += 1;
      else tierC += 1;
    }
    return { total: allEvents.length, active: allEvents.length - excluded, starred, excluded, tierA, tierB, tierC };
  }, [allEvents]);

  const filteredTimeline = useMemo(() => {
    if (filter === "all") return allEvents;
    if (filter === "star") return allEvents.filter((ev) => ev.curation === "star");
    return allEvents.filter((ev) => ev.tier === filter);
  }, [allEvents, filter]);

  const noiseItems = useMemo<FilteredEventRow[]>(() => detail?.filtered || [], [detail?.filtered]);
  const todosPayload: DailyTodoPayload = detail?.todos || {
    day,
    baton: "",
    baton_from_day: "",
    todos: [],
  };

  const hasNewBundleUpdate = Boolean(
    hasCompiledFolio &&
      detail?.manifest?.bundle_sha256 &&
      compiledFolioSha &&
      detail.manifest.bundle_sha256 !== compiledFolioSha
  );

  const patchTodos = useCallback((updater: (prev: DailyTodoItem[]) => DailyTodoItem[]) => {
    setDetail((prev) => {
      if (!prev) return prev;
      const cur: DailyTodoPayload = prev.todos || {
        day,
        baton: "",
        baton_from_day: "",
        todos: [],
      };
      return {
        ...prev,
        todos: { ...cur, todos: updater(cur.todos || []) },
      };
    });
  }, [day]);

  const handleCurate = useCallback(
    async (eventId: string, action: CurationAction, successMsg: string) => {
      setBusyEventId(eventId);
      try {
        const updated = await folioApi.curateEvent(day, eventId, action);
        setDetail(updated);
        void onStateChanged();
        onToast(successMsg);
      } catch (err) {
        onToast(`操作失败：${err instanceof Error ? err.message : String(err)}`);
      } finally {
        setBusyEventId(null);
      }
    },
    [day, onStateChanged, onToast]
  );

  const handleAddTodo = useCallback(
    async (ev?: React.FormEvent) => {
      if (ev) ev.preventDefault();
      const text = todoText.trim();
      if (!text || todoBusy) return;
      setTodoBusy(true);
      try {
        const res = await folioApi.addTodo({ day, text });
        const created = unwrapTodo(res);
        setTodoText("");
        if (created) {
          patchTodos((prev) => [...prev, created]);
        } else {
          await fetchDay(true);
        }
      } catch (err) {
        onToast(`新增待办失败：${err instanceof Error ? err.message : String(err)}`);
      } finally {
        setTodoBusy(false);
      }
    },
    [day, todoText, todoBusy, patchTodos, fetchDay, onToast]
  );

  const handleToggleTodo = useCallback(
    async (item: DailyTodoItem) => {
      const nextDone = !item.done;
      patchTodos((prev) => prev.map((t) => (t.todo_id === item.todo_id ? { ...t, done: nextDone } : t)));
      try {
        const res = await folioApi.toggleTodo(item.todo_id, nextDone);
        const updated = unwrapTodo(res);
        if (updated) {
          patchTodos((prev) => prev.map((t) => (t.todo_id === item.todo_id ? updated : t)));
        }
      } catch (err) {
        patchTodos((prev) => prev.map((t) => (t.todo_id === item.todo_id ? item : t)));
        onToast(`更新待办失败：${err instanceof Error ? err.message : String(err)}`);
      }
    },
    [patchTodos, onToast]
  );

  const handleDeleteTodo = useCallback(
    async (todoId: string) => {
      const prevTodos = todosPayload.todos;
      patchTodos((prev) => prev.filter((t) => t.todo_id !== todoId));
      try {
        await folioApi.deleteTodo(todoId);
      } catch (err) {
        patchTodos(() => prevTodos);
        onToast(`删除待办失败：${err instanceof Error ? err.message : String(err)}`);
      }
    },
    [todosPayload.todos, patchTodos, onToast]
  );

  const handleIngest = useCallback(
    async (ev?: React.FormEvent) => {
      if (ev) ev.preventDefault();
      const text = ingestText.trim();
      if (!text || ingestBusy) return;
      setIngestBusy(true);
      try {
        await folioApi.ingestNote({
          text,
          project: ingestProject.trim() || "general",
          tier: ingestTier,
          day,
        });
        setIngestText("");
        await fetchDay(true);
        void onStateChanged();
        onToast(`✓ 已记入 ${day} 流水台`);
      } catch (err) {
        onToast(`记录失败：${err instanceof Error ? err.message : String(err)}`);
      } finally {
        setIngestBusy(false);
      }
    },
    [day, ingestText, ingestProject, ingestTier, ingestBusy, fetchDay, onStateChanged, onToast]
  );

  const handleOpenPreview = useCallback(async () => {
    setPreviewOpen(true);
    setPreviewLoading(true);
    setPreviewErr("");
    try {
      const data = await folioApi.previewCompileDay(day);
      setPreviewData(data);
    } catch (err) {
      setPreviewErr(err instanceof Error ? err.message : String(err));
    } finally {
      setPreviewLoading(false);
    }
  }, [day]);

  useEffect(() => {
    if (!previewOpen) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.stopPropagation();
        setPreviewOpen(false);
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [previewOpen]);

  const isCompiling = compileStage >= 0;

  const handleCompileClick = useCallback(async () => {
    if (!hasApiKey) {
      onToast("请先配置大模型 API 密钥");
      onOpenSettings("gateway");
      return;
    }
    if (isCompiling) return;
    clearStageTimers();
    setCompileErr("");
    setCompileStage(0);

    stageTimersRef.current.push(
      window.setTimeout(() => setCompileStage((s) => (s === 0 ? 1 : s)), 420),
      window.setTimeout(() => setCompileStage((s) => (s >= 0 && s < 2 ? 2 : s)), 2600)
    );

    try {
      await onCompileDay(day, hasCompiledFolio);
      clearStageTimers();
      setCompileStage(3);
      stageTimersRef.current.push(
        window.setTimeout(() => {
          setCompileStage(-1);
          onFlipToFolio?.();
        }, 480)
      );
    } catch (err) {
      clearStageTimers();
      setCompileStage(-1);
      setCompileErr(err instanceof Error ? err.message : String(err));
    }
  }, [hasApiKey, isCompiling, clearStageTimers, onCompileDay, day, hasCompiledFolio, onOpenSettings, onToast, onFlipToFolio]);

  const handleRescanClick = useCallback(async () => {
    await onRescan14();
    await fetchDay(true);
  }, [onRescan14, fetchDay]);

  const progressPct = compileStage === 0 ? 22 : compileStage === 1 ? 54 : compileStage === 2 ? 80 : compileStage === 3 ? 100 : 0;

  return (
    <article className="folio glass-folio" data-depth="0">
      <header className="glass-header">
        <div className="glass-header-left">
          <h1 className="glass-date">{hd.displayDate}</h1>
          <span className="glass-weekday">{`${hd.weekdayZh} · ${day}`}</span>
          <span className="glass-mode-pill">白盒流水台</span>
          {hasNewBundleUpdate && (
            <span className="glass-update-badge" title="原料已变化，可更新本日画册">
              <span className="glass-update-dot" />
              +新记录 · 可更新
            </span>
          )}
        </div>
        <div className="glass-header-right">
          <span className="glass-stat-pill">{`${counts.active} 条有效 · ${noiseItems.length} 条噪音`}</span>
          <button
            type="button"
            className="glass-icon-btn"
            disabled={loading}
            onClick={() => void fetchDay(false)}
          >
            {loading ? "加载中…" : "刷新"}
          </button>
          {hasCompiledFolio && onFlipToFolio && (
            <button type="button" className="glass-flip-btn back" onClick={onFlipToFolio}>
              ← 返回封盘画册
            </button>
          )}
        </div>
      </header>

      <div className="glass-grid">
        {/* Left Column: Carry-over baton + Todo checklist + Quick ingest */}
        <section className="glass-col" aria-label="今日待办与随手记">
          <div className={`glass-baton ${todosPayload.baton ? "" : "empty"}`}>
            <div className="glass-baton-top">
              <span className="glass-baton-label">第一刀 · 昨日接力</span>
              {todosPayload.baton_from_day && (
                <span className="glass-baton-from">{`来自 ${todosPayload.baton_from_day}`}</span>
              )}
            </div>
            <p className="glass-baton-text">
              {todosPayload.baton || "暂无上一日的接力提示。可以先写一条今日待办，或随手记下第一项进展。"}
            </p>
          </div>

          <div className="glass-section-head">
            <span className="glass-section-title">今日待办清单</span>
            <span className="glass-section-meta">
              {`${todosPayload.todos.filter((t) => t.done).length}/${todosPayload.todos.length} 已完成`}
            </span>
          </div>

          <div className="glass-todo-list glass-scroll">
            {todosPayload.todos.length === 0 ? (
              <div className="glass-todo-empty">今天还没有待办项，在下方输入回车即可添加。</div>
            ) : (
              todosPayload.todos.map((item) => (
                <div key={item.todo_id} className={`glass-todo-item ${item.done ? "done" : ""}`}>
                  <input
                    type="checkbox"
                    className="glass-todo-check"
                    checked={Boolean(item.done)}
                    onChange={() => void handleToggleTodo(item)}
                    aria-label={`标记待办：${item.text}`}
                  />
                  <div className="glass-todo-body">
                    <div className="glass-todo-text">{item.text}</div>
                    {(item.source === "carryover" || item.project) && (
                      <div className="glass-todo-tags">
                        {item.source === "carryover" && <span className="glass-mini-tag carry">接力</span>}
                        {item.project && <span className="glass-mini-tag">{item.project}</span>}
                      </div>
                    )}
                  </div>
                  <button
                    type="button"
                    className="glass-todo-del"
                    title="删除待办"
                    onClick={() => void handleDeleteTodo(item.todo_id)}
                  >
                    ×
                  </button>
                </div>
              ))
            )}
          </div>

          <form className="glass-todo-add" onSubmit={(ev) => void handleAddTodo(ev)}>
            <input
              type="text"
              className="glass-input"
              placeholder="+ 新增待办，回车添加…"
              value={todoText}
              onChange={(ev) => setTodoText(ev.target.value)}
            />
            <button type="submit" className="glass-small-btn" disabled={!todoText.trim() || todoBusy}>
              添加
            </button>
          </form>

          <form className="glass-ingest" onSubmit={(ev) => void handleIngest(ev)}>
            <div className="glass-ingest-controls">
              <span className="glass-section-title">随手记一笔</span>
              <div className="glass-tier-pills" role="group" aria-label="记录级别">
                {(
                  [
                    { id: "A", label: "产出A" },
                    { id: "B", label: "进展B" },
                    { id: "C", label: "待办C" },
                  ] as const
                ).map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    data-tier={t.id}
                    className={`glass-tier-pill ${ingestTier === t.id ? "active" : ""}`}
                    onClick={() => setIngestTier(t.id)}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="glass-ingest-row">
              <input
                type="text"
                className="glass-input"
                placeholder="记下刚完成的产出、关键结论或临时想法…"
                value={ingestText}
                onChange={(ev) => setIngestText(ev.target.value)}
              />
              <input
                type="text"
                className="glass-input"
                style={{ flex: "0 0 88px" }}
                placeholder="项目名"
                value={ingestProject}
                onChange={(ev) => setIngestProject(ev.target.value)}
                title="可选：关联项目名称"
              />
              <button type="submit" className="glass-ingest-submit" disabled={!ingestText.trim() || ingestBusy}>
                {ingestBusy ? "写入中…" : "记一笔"}
              </button>
            </div>
          </form>
        </section>

        {/* Right Column: Live white-box event timeline */}
        <section className="glass-col" aria-label="当日白盒事件时间线">
          <div className="glass-section-head">
            <span className="glass-section-title">白盒事件时间线</span>
            <span className="glass-section-meta">
              {`★重点 ${counts.starred}${counts.excluded > 0 ? ` · 已剔除 ${counts.excluded}` : ""}`}
            </span>
          </div>

          <div className="glass-filter-bar" role="tablist" aria-label="筛选记录">
            {(
              [
                { id: "all", label: `全部 ${counts.total}` },
                { id: "star", label: `★重点 ${counts.starred}` },
                { id: "A", label: `A产出 ${counts.tierA}` },
                { id: "B", label: `B过程 ${counts.tierB}` },
                { id: "C", label: `C线索 ${counts.tierC}` },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={filter === tab.id}
                className={`glass-filter-pill ${filter === tab.id ? "active" : ""}`}
                onClick={() => setFilter(tab.id)}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="glass-timeline glass-scroll">
            {isToday && allEvents.length === 0 && recentActiveDaysCount > 0 && !loadErr && (
              <div className="glass-prior-banner" role="status">
                <span className="glass-prior-dot" />
                <span>
                  {`今天暂未产生新记录 · 已抓到前几天共 ${recentActiveDaysCount} 天的工作流水，点击底部带亮点的日期即可回看或编译画册。`}
                </span>
              </div>
            )}
            {loadErr ? (
              <div className="glass-empty-timeline">
                <h3>读取当日记录失败</h3>
                <p>{loadErr}</p>
                <button type="button" className="glass-small-btn" onClick={() => void fetchDay(false)}>
                  重试
                </button>
              </div>
            ) : loading && !detail ? (
              <div className="glass-empty-timeline">
                <p>正在读取本日实时原料…</p>
              </div>
            ) : filteredTimeline.length === 0 ? (
              <div className="glass-empty-timeline">
                <h3>{allEvents.length === 0 ? "今天还没有捕到工作记录" : "当前筛选下没有记录"}</h3>
                <p>
                  {allEvents.length === 0
                    ? "你可以先在左侧「随手记一笔」立刻录入，或补扫近 14 天本地记录、检查扫描目录。"
                    : "切换上方筛选标签，或在下方噪音抽屉里捞回被拦截的内容。"}
                </p>
                {allEvents.length === 0 && (
                  <div className="glass-empty-actions">
                    <button
                      type="button"
                      className="glass-small-btn"
                      disabled={scanning}
                      onClick={() => void handleRescanClick()}
                    >
                      {scanning ? "正在补扫…" : "补扫近 14 天"}
                    </button>
                    <button type="button" className="glass-small-btn" onClick={() => onOpenSettings("sources")}>
                      检查扫描目录
                    </button>
                  </div>
                )}
              </div>
            ) : (
              filteredTimeline.map((ev) => {
                const isStarred = ev.curation === "star";
                const isExcluded = ev.curation === "exclude";
                const isRescued = ev.curation === "rescue";
                const busy = busyEventId === ev.event_id;
                return (
                  <div
                    key={ev.event_id}
                    className={`glass-event-card ${isStarred ? "starred" : ""} ${isExcluded ? "excluded" : ""}`}
                  >
                    <div className="glass-event-top">
                      <div className="glass-event-meta">
                        <span className="glass-src-chip">{formatSourceLabel(ev.source)}</span>
                        <span className={`glass-tier-badge tier-${ev.tier}`}>{ev.tier}</span>
                        <span className="glass-event-time">{formatClock(ev.occurred_at)}</span>
                        {ev.project && <span className="glass-event-proj" title={ev.project}>{ev.project}</span>}
                        {isRescued && <span className="glass-rescue-tag">已捞回</span>}
                      </div>
                      <div className="glass-event-actions">
                        <button
                          type="button"
                          className={`glass-curate-btn star ${isStarred ? "active" : ""}`}
                          disabled={busy}
                          title={isStarred ? "取消重点" : "标为重点，AI 编译时优先保留"}
                          onClick={() =>
                            void handleCurate(
                              ev.event_id,
                              isStarred ? "normal" : "star",
                              isStarred ? "已取消重点标记" : "★ 已标为重点，编译时将优先收录"
                            )
                          }
                        >
                          ★ 重点
                        </button>
                        <button
                          type="button"
                          className={`glass-curate-btn exclude ${isExcluded ? "active" : ""}`}
                          disabled={busy}
                          title={isExcluded ? "恢复纳入编译" : "剔除这条记录，不喂给 AI"}
                          onClick={() =>
                            void handleCurate(
                              ev.event_id,
                              isExcluded ? "normal" : "exclude",
                              isExcluded ? "已恢复纳入编译" : "已剔除，编译时将跳过"
                            )
                          }
                        >
                          {isExcluded ? "恢复" : "× 剔除"}
                        </button>
                      </div>
                    </div>
                    <div className="glass-event-title">{ev.title || "（无标题记录）"}</div>
                    {ev.excerpt && ev.excerpt.trim() !== (ev.title || "").trim() && (
                      <div className="glass-event-excerpt">{ev.excerpt}</div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </section>
      </div>

      {/* Collapsible Noise Audit Drawer */}
      <div className="glass-noise-drawer">
        <button
          type="button"
          className="glass-noise-toggle"
          onClick={() => setNoiseOpen((prev) => !prev)}
          aria-expanded={noiseOpen}
        >
          <span>{`已拦截噪音 (${noiseItems.length} 条) — 点此查看或捞回`}</span>
          <span>{noiseOpen ? "收起 ▴" : "展开 ▾"}</span>
        </button>
        {noiseOpen && (
          <div className="glass-noise-list glass-scroll">
            {noiseItems.length === 0 ? (
              <div style={{ fontSize: 11.5, color: "var(--ink-3)", padding: "6px 4px", textAlign: "center" }}>
                当前没有被自动拦截的噪音记录。
              </div>
            ) : (
              noiseItems.map((item) => (
                <div key={item.event_id} className="glass-noise-row">
                  <div className="glass-noise-info">
                    <span className="glass-drop-label">{item.drop_label || item.drop_reason || "已过滤"}</span>
                    <span className="glass-src-chip">{formatSourceLabel(item.source)}</span>
                    <span className="glass-event-time">{formatClock(item.occurred_at)}</span>
                    <span className="glass-noise-title" title={item.excerpt || item.title}>
                      {item.title || item.excerpt || "（无标题）"}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="glass-rescue-btn"
                    disabled={busyEventId === item.event_id}
                    onClick={() => void handleCurate(item.event_id, "rescue", "✓ 已捞回至有效时间线")}
                  >
                    捞回
                  </button>
                </div>
              ))
            )}
          </div>
        )}
      </div>

      {/* Compile Footer */}
      <footer className="glass-footer">
        <div className="glass-footer-row">
          <div className="glass-footer-left">
            <button
              type="button"
              className="glass-preview-btn"
              disabled={counts.active === 0}
              title={counts.active === 0 ? "当天暂无可喂给 AI 的有效原料" : "查看将提交给大模型的完整原料与系统指令"}
              onClick={() => void handleOpenPreview()}
            >
              预览喂给 AI 的原料
            </button>
            {compileErr ? (
              <span className="glass-compile-err">{compileErr}</span>
            ) : (
              <span className="glass-compile-hint">
                {counts.active > 0
                  ? `将基于 ${counts.active} 条有效记录${counts.starred > 0 ? `（含 ${counts.starred} 条重点）` : ""}生成画册`
                  : "录入或扫到至少 1 条记录后即可编译"}
              </span>
            )}
          </div>
          <button
            type="button"
            className="glass-compile-btn"
            disabled={isCompiling || (hasApiKey && counts.active === 0)}
            onClick={() => void handleCompileClick()}
          >
            {isCompiling
              ? "编译中…"
              : !hasApiKey
              ? "配置密钥后编译"
              : hasCompiledFolio
              ? "更新本日画册"
              : "编译本日画册"}
          </button>
        </div>

        {isCompiling && (
          <div className="glass-progress" aria-live="polite">
            <div className="glass-progress-track">
              <div className="glass-progress-fill" style={{ width: `${progressPct}%` }} />
            </div>
            <div className="glass-progress-steps">
              {COMPILE_STAGES.map((label, idx) => {
                const cls = idx < compileStage ? "done" : idx === compileStage ? "active" : "";
                return (
                  <span key={label} className={`glass-step ${cls}`}>
                    {idx < compileStage ? "✓ " : ""}
                    {label}
                  </span>
                );
              })}
            </div>
          </div>
        )}
      </footer>

      {/* Portal Preview Modal so fixed positioning escapes .folio transform/overflow */}
      {previewOpen &&
        createPortal(
          <div
            className="glass-modal-backdrop"
            role="dialog"
            aria-modal="true"
            aria-label="预览喂给 AI 的原料"
            onClick={() => setPreviewOpen(false)}
          >
            <div className="glass-modal" onClick={(ev) => ev.stopPropagation()}>
              <div className="glass-modal-head">
                <div>
                  <h2 className="glass-modal-title">{`喂给 AI 的原料预览 · ${day}`}</h2>
                  <div className="glass-modal-sub">
                    {previewData
                      ? `文风：${STYLE_LABELS[previewData.editorial_style] || previewData.editorial_style} · SHA ${(previewData.bundle_sha256 || "").slice(0, 12)}`
                      : "正在整理当日有效原料…"}
                  </div>
                </div>
                <button type="button" className="close-x" onClick={() => setPreviewOpen(false)} aria-label="关闭预览">
                  ×
                </button>
              </div>

              <div className="glass-modal-body glass-scroll">
                {previewLoading ? (
                  <p style={{ fontSize: 13, color: "var(--ink-2)" }}>正在读取编译原料与提示词…</p>
                ) : previewErr ? (
                  <p style={{ fontSize: 13, color: "#f87171" }}>{`预览失败：${previewErr}`}</p>
                ) : previewData ? (
                  <>
                    <div className="glass-preview-counts">
                      {[
                        { k: "A 产出", v: previewData.counts.tier_a },
                        { k: "B 过程", v: previewData.counts.tier_b },
                        { k: "C 线索", v: previewData.counts.tier_c },
                        { k: "★ 重点", v: previewData.counts.starred },
                        { k: "已剔除", v: previewData.counts.excluded },
                        { k: "已过滤噪音", v: previewData.counts.filtered },
                      ].map((stat) => (
                        <div key={stat.k} className="glass-preview-stat">
                          <div className="glass-preview-stat-v">{stat.v}</div>
                          <div className="glass-preview-stat-k">{stat.k}</div>
                        </div>
                      ))}
                    </div>

                    {previewData.custom_compile_prompt && (
                      <div>
                        <div className="glass-preview-block-title">附加编译指令</div>
                        <div
                          style={{
                            padding: "10px 12px",
                            borderRadius: 10,
                            border: "1px solid var(--line)",
                            background: "var(--tile)",
                            fontSize: 12,
                            color: "var(--ink)",
                            lineHeight: 1.55,
                          }}
                        >
                          {previewData.custom_compile_prompt}
                        </div>
                      </div>
                    )}

                    <div>
                      <div className="glass-preview-block-title">系统提示词（实际发送）</div>
                      <pre className="glass-preview-prompt glass-scroll">{previewData.system_prompt}</pre>
                    </div>

                    {(
                      [
                        { key: "proofs", title: "A 级产出铁证", rows: previewData.items.proofs || [] },
                        { key: "decisions", title: "B 级过程与决策", rows: previewData.items.decisions || [] },
                        { key: "open_leads", title: "C 级待收口线索", rows: previewData.items.open_leads || [] },
                      ] as const
                    ).map(
                      (grp) =>
                        grp.rows.length > 0 && (
                          <div key={grp.key} className="glass-preview-group">
                            <div className="glass-preview-block-title">{`${grp.title} (${grp.rows.length})`}</div>
                            {grp.rows.map((row) => (
                              <div
                                key={row.event_id}
                                className={`glass-preview-item ${row.curation === "star" ? "starred" : ""}`}
                              >
                                <div className="glass-preview-item-left">
                                  <span className="glass-src-chip">{formatSourceLabel(row.source)}</span>
                                  {row.curation === "star" && <span style={{ color: "var(--c-3d)", fontSize: 11 }}>★</span>}
                                  <span className="glass-preview-item-title">{row.title || row.excerpt}</span>
                                </div>
                                <span className="glass-preview-item-meta">
                                  {`${formatClock(row.occurred_at)} · ${row.project || "general"}`}
                                </span>
                              </div>
                            ))}
                          </div>
                        )
                    )}
                  </>
                ) : null}
              </div>
            </div>
          </div>,
          document.body
        )}
    </article>
  );
};
