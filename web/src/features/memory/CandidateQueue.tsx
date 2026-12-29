import { useCallback, useEffect, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { Check, CheckCheck, Pencil, Undo2, X } from "lucide-react";
import type { KnowledgeItem, KnowledgeKind } from "../../types/api";
import { api } from "../../api/endpoints";
import { invalidateTags } from "../../api/resource";
import { useShortcut } from "../../app/shortcuts";
import { t } from "../../copy";
import { isDemoMode } from "../../demo/flag";
import { formatShortDay } from "../../lib/dates";
import { KnowledgeCard } from "../../components/domain";
import {
  Button,
  EmptyState,
  ErrorState,
  IconButton,
  Input,
  Overlay,
  Skeleton,
  Textarea,
  useToast,
} from "../../components/ui";

const KIND_LABELS: Record<KnowledgeKind, string> = {
  dead_end: "避坑",
  invariant: "不变量",
  decision: "决策",
  open_loop: "待解线索",
};

function formatOriginBadge(origin: string, originRef?: string): string {
  const raw = (origin || "").trim().toLowerCase();
  const ref = (originRef || "").trim().toLowerCase();
  const combined = raw === "agent" && ref ? ref : raw;
  if (combined.includes("claude")) return "来自 Claude Code";
  if (combined.includes("codex")) return "来自 Codex";
  if (combined.includes("agy")) return "来自 AGY";
  if (combined.includes("deepseek") || combined === "dsh") return "来自 DSH";
  if (combined.includes("zcode")) return "来自 ZCode";
  if (raw === "user" || raw === "manual" || raw === "human") return "来自人工记录";
  if (raw === "compiler" || raw === "extractor" || raw === "folio" || raw === "llm") {
    return "来自自动沉淀";
  }
  if (raw === "mcp") return "来自 MCP";
  if (raw === "agent") return "来自 Agent";
  return origin ? `来自 ${origin}` : "";
}

export interface QueueUndoEntry {
  item: KnowledgeItem;
  index: number;
  action: "confirm" | "reject";
}

export interface QueueState {
  items: KnowledgeItem[];
  focusedIndex: number;
  history: QueueUndoEntry[];
}

export type QueueAction =
  | { type: "navigate"; delta: 1 | -1 }
  | { type: "select"; index: number }
  | { type: "confirm"; itemId: string }
  | { type: "reject"; itemId: string }
  | { type: "undo" }
  | { type: "replace"; item: KnowledgeItem }
  | { type: "sync"; items: KnowledgeItem[] }
  | { type: "clear" };

export function applyQueueAction(state: QueueState, action: QueueAction): QueueState {
  switch (action.type) {
    case "navigate": {
      if (state.items.length === 0) return { ...state, focusedIndex: 0 };
      const nextIndex = Math.max(
        0,
        Math.min(state.items.length - 1, state.focusedIndex + action.delta)
      );
      return nextIndex === state.focusedIndex ? state : { ...state, focusedIndex: nextIndex };
    }
    case "select": {
      if (state.items.length === 0) return { ...state, focusedIndex: 0 };
      const nextIndex = Math.max(0, Math.min(state.items.length - 1, action.index));
      return { ...state, focusedIndex: nextIndex };
    }
    case "confirm":
    case "reject": {
      const idx = state.items.findIndex((it) => it.item_id === action.itemId);
      if (idx === -1) return state;
      const removed = state.items[idx];
      const nextItems = [...state.items.slice(0, idx), ...state.items.slice(idx + 1)];
      const nextFocus =
        nextItems.length === 0 ? 0 : Math.min(idx, nextItems.length - 1);
      return {
        items: nextItems,
        focusedIndex: nextFocus,
        history: [...state.history, { item: removed, index: idx, action: action.type }],
      };
    }
    case "undo": {
      if (state.history.length === 0) return state;
      const last = state.history[state.history.length - 1];
      const restHistory = state.history.slice(0, -1);
      const exists = state.items.some((it) => it.item_id === last.item.item_id);
      if (exists) {
        const existingIdx = state.items.findIndex((it) => it.item_id === last.item.item_id);
        return { items: state.items, focusedIndex: existingIdx, history: restHistory };
      }
      const insertAt = Math.max(0, Math.min(state.items.length, last.index));
      const nextItems = [
        ...state.items.slice(0, insertAt),
        last.item,
        ...state.items.slice(insertAt),
      ];
      return { items: nextItems, focusedIndex: insertAt, history: restHistory };
    }
    case "replace": {
      const idx = state.items.findIndex((it) => it.item_id === action.item.item_id);
      if (idx === -1) return state;
      const nextItems = state.items.slice();
      nextItems[idx] = action.item;
      return { ...state, items: nextItems };
    }
    case "sync": {
      const focusedId = state.items[state.focusedIndex]?.item_id;
      const keptIdx = focusedId ? action.items.findIndex((it) => it.item_id === focusedId) : -1;
      const nextFocus =
        action.items.length === 0
          ? 0
          : keptIdx >= 0
            ? keptIdx
            : Math.min(state.focusedIndex, action.items.length - 1);
      return { items: action.items, focusedIndex: nextFocus, history: state.history };
    }
    case "clear":
      return { items: [], focusedIndex: 0, history: [] };
  }
}

export interface CandidateQueueProps {
  items: KnowledgeItem[];
  loading?: boolean;
  error?: Error | null;
  selectedId?: string;
  readOnly?: boolean;
  onSelectDetail?: (item: KnowledgeItem) => void;
  onChanged?: () => void;
  onRetry?: () => void;
}

interface InlineDraft {
  title: string;
  body: string;
  project: string;
  trigger_terms: string;
}

export function CandidateQueue({
  items: serverItems,
  loading = false,
  error = null,
  selectedId,
  readOnly: readOnlyProp,
  onSelectDetail,
  onChanged,
  onRetry,
}: CandidateQueueProps) {
  const readOnly = readOnlyProp ?? isDemoMode();
  const { showToast } = useToast();

  const [queue, setQueue] = useState<QueueState>(() => ({
    items: serverItems,
    focusedIndex: 0,
    history: [],
  }));
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState<InlineDraft>({
    title: "",
    body: "",
    project: "",
    trigger_terms: "",
  });
  const [savingEdit, setSavingEdit] = useState(false);
  const [confirmAllOpen, setConfirmAllOpen] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const titleInputRef = useRef<HTMLInputElement | null>(null);
  const queueRef = useRef(queue);
  queueRef.current = queue;

  useEffect(() => {
    setQueue((prev) => applyQueueAction(prev, { type: "sync", items: serverItems }));
  }, [serverItems]);

  const focusedItem = queue.items[queue.focusedIndex] ?? null;

  const startEdit = useCallback(
    (item: KnowledgeItem | null) => {
      if (readOnly || !item) return;
      setEditingId(item.item_id);
      setDraft({
        title: item.title,
        body: item.body,
        project: item.project,
        trigger_terms: item.trigger_terms,
      });
      window.setTimeout(() => titleInputRef.current?.focus(), 0);
    },
    [readOnly]
  );

  const cancelEdit = useCallback(() => {
    setEditingId(null);
  }, []);

  const handleUndo = useCallback(async () => {
    if (readOnly) return;
    const current = queueRef.current;
    const last = current.history[current.history.length - 1];
    if (!last) return;

    setQueue((prev) => applyQueueAction(prev, { type: "undo" }));
    try {
      await api.knowledge.patch(last.item.item_id, {
        status: "candidate",
        reason: "撤销上次审核操作",
      });
      invalidateTags(["knowledge"]);
      onChanged?.();
      showToast("已撤销上次操作", { tone: "info" });
    } catch (err) {
      setQueue(current);
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    }
  }, [onChanged, readOnly, showToast]);

  const commitAction = useCallback(
    async (item: KnowledgeItem, action: "confirm" | "reject") => {
      if (readOnly) return;
      const snapshot = queueRef.current;
      setEditingId((cur) => (cur === item.item_id ? null : cur));
      setQueue((prev) => applyQueueAction(prev, { type: action, itemId: item.item_id }));

      try {
        if (action === "confirm") {
          await api.knowledge.patch(item.item_id, { status: "active" });
        } else {
          await api.knowledge.batch([item.item_id], "reject");
        }
        invalidateTags(["knowledge"]);
        onChanged?.();
        showToast(action === "confirm" ? t("memory.confirmedToast") : t("memory.rejectedToast"), {
          tone: action === "confirm" ? "ok" : "neutral",
          action: { label: t("common.undo"), onClick: () => void handleUndo() },
        });
      } catch (err) {
        setQueue(snapshot);
        showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
      }
    },
    [handleUndo, onChanged, readOnly, showToast]
  );

  const saveAndConfirm = useCallback(async () => {
    if (readOnly || !editingId || savingEdit) return;
    const trimmedTitle = draft.title.trim();
    if (!trimmedTitle) {
      showToast("标题不能为空", { tone: "warn" });
      return;
    }
    const target = queueRef.current.items.find((it) => it.item_id === editingId);
    if (!target) return;

    setSavingEdit(true);
    const snapshot = queueRef.current;
    const updatedLocal: KnowledgeItem = {
      ...target,
      title: trimmedTitle,
      body: draft.body,
      project: draft.project.trim(),
      trigger_terms: draft.trigger_terms.trim(),
      status: "active",
    };

    setEditingId(null);
    setQueue((prev) => applyQueueAction(prev, { type: "confirm", itemId: target.item_id }));

    try {
      await api.knowledge.patch(target.item_id, {
        title: updatedLocal.title,
        body: updatedLocal.body,
        project: updatedLocal.project,
        trigger_terms: updatedLocal.trigger_terms,
        status: "active",
        reason: "编辑并确认",
      });
      invalidateTags(["knowledge"]);
      onChanged?.();
      showToast(t("memory.confirmedToast"), {
        tone: "ok",
        action: { label: t("common.undo"), onClick: () => void handleUndo() },
      });
    } catch (err) {
      setQueue(snapshot);
      setEditingId(target.item_id);
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setSavingEdit(false);
    }
  }, [draft, editingId, handleUndo, onChanged, readOnly, savingEdit, showToast]);

  const handleConfirmAll = async () => {
    if (readOnly || queue.items.length === 0) return;
    const ids = queue.items.map((it) => it.item_id);
    const snapshot = queueRef.current;
    setBatchBusy(true);
    setConfirmAllOpen(false);
    setQueue((prev) => applyQueueAction(prev, { type: "clear" }));
    try {
      await api.knowledge.batch(ids, "confirm");
      invalidateTags(["knowledge"]);
      onChanged?.();
      showToast(`已确认 ${ids.length} 条记忆`, { tone: "ok" });
    } catch (err) {
      setQueue(snapshot);
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBatchBusy(false);
    }
  };

  const navEnabled = !editingId && !confirmAllOpen && queue.items.length > 0;
  useShortcut("memory", "j", () => setQueue((p) => applyQueueAction(p, { type: "navigate", delta: 1 })), {
    description: "下一条待确认",
    group: "记忆",
    enabled: navEnabled,
  });
  useShortcut("memory", "k", () => setQueue((p) => applyQueueAction(p, { type: "navigate", delta: -1 })), {
    description: "上一条待确认",
    group: "记忆",
    enabled: navEnabled,
  });
  useShortcut("memory", "y", () => focusedItem && void commitAction(focusedItem, "confirm"), {
    description: "确认当前记忆",
    group: "记忆",
    enabled: navEnabled && !readOnly,
  });
  useShortcut("memory", "n", () => focusedItem && void commitAction(focusedItem, "reject"), {
    description: "拒绝当前记忆",
    group: "记忆",
    enabled: navEnabled && !readOnly,
  });
  useShortcut("memory", "e", () => startEdit(focusedItem), {
    description: "编辑当前记忆",
    group: "记忆",
    enabled: navEnabled && !readOnly,
  });
  useShortcut("memory", "u", () => void handleUndo(), {
    description: "撤销上次审核",
    group: "记忆",
    enabled: !editingId && !confirmAllOpen && !readOnly && queue.history.length > 0,
  });
  useShortcut("memory", "enter", () => focusedItem && onSelectDetail?.(focusedItem), {
    description: "查看详情",
    group: "记忆",
    enabled: navEnabled && Boolean(onSelectDetail),
  });
  useShortcut("memory", "mod+enter", () => void saveAndConfirm(), {
    enabled: Boolean(editingId) && !readOnly,
    allowInInput: true,
  });
  useShortcut("memory", "escape", cancelEdit, {
    enabled: Boolean(editingId),
    allowInInput: true,
  });

  const handleEditKeyDown = (event: ReactKeyboardEvent<HTMLFormElement>) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      void saveAndConfirm();
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      cancelEdit();
    }
  };

  if (loading && queue.items.length === 0) {
    return (
      <div className="mem-queue" aria-live="polite">
        <Skeleton height={160} radius={16} delayMs={150} label={t("common.loading")} />
        <Skeleton height={48} radius={10} delayMs={150} label={t("common.loading")} />
      </div>
    );
  }

  if (error && queue.items.length === 0) {
    return <ErrorState message={error.message || t("common.error")} onRetry={onRetry} retryLabel={t("common.retry")} />;
  }

  if (queue.items.length === 0) {
    return (
      <EmptyState
        title={t("memory.emptyPending")}
        reason="新的工程判断经编译或 Agent 回写后会出现在这里等待确认。"
        action={
          queue.history.length > 0 && !readOnly ? (
            <Button variant="secondary" size="sm" icon={<Undo2 size={14} />} onClick={() => void handleUndo()}>
              撤销上次操作
            </Button>
          ) : undefined
        }
      />
    );
  }

  const readOnlyTitle = readOnly ? "示例模式只读" : undefined;

  return (
    <section className="mem-queue" aria-label="待确认记忆队列">
      <div className="mem-queue-bar">
        <span className="mem-queue-status" aria-live="polite">
          {`第 ${queue.focusedIndex + 1} / ${queue.items.length} 条 · j/k 切换 · y 确认 · n 拒绝 · e 编辑 · u 撤销`}
        </span>
        <div className="mem-queue-bar-actions">
          {queue.history.length > 0 && (
            <Button
              variant="ghost"
              size="sm"
              icon={<Undo2 size={13} aria-hidden="true" />}
              disabled={readOnly}
              title={readOnlyTitle ?? "撤销上次操作 (u)"}
              onClick={() => void handleUndo()}
            >
              {t("memory.undo")}
            </Button>
          )}
          <Button
            variant="secondary"
            size="sm"
            icon={<CheckCheck size={14} aria-hidden="true" />}
            disabled={readOnly || batchBusy}
            loading={batchBusy}
            title={readOnlyTitle}
            onClick={() => setConfirmAllOpen(true)}
          >
            全部确认
          </Button>
        </div>
      </div>

      {focusedItem && (
        <KnowledgeCard
          item={focusedItem}
          focused
          className="mem-queue-focused"
          onSelect={editingId === focusedItem.item_id ? undefined : onSelectDetail}
          actions={
            editingId === focusedItem.item_id ? (
              <form className="mem-queue-edit" style={{ width: "100%" }} onSubmit={(e) => { e.preventDefault(); void saveAndConfirm(); }} onKeyDown={handleEditKeyDown}>
                <Input
                  ref={titleInputRef}
                  label={t("memory.fieldTitle")}
                  value={draft.title}
                  onChange={(e) => setDraft((d) => ({ ...d, title: e.target.value }))}
                  disabled={savingEdit}
                />
                <Textarea
                  label={t("memory.fieldBody")}
                  rows={3}
                  value={draft.body}
                  onChange={(e) => setDraft((d) => ({ ...d, body: e.target.value }))}
                  disabled={savingEdit}
                />
                <div className="mem-form-row">
                  <Input
                    label={t("memory.fieldProject")}
                    value={draft.project}
                    onChange={(e) => setDraft((d) => ({ ...d, project: e.target.value }))}
                    disabled={savingEdit}
                  />
                  <Input
                    label="触发词"
                    value={draft.trigger_terms}
                    onChange={(e) => setDraft((d) => ({ ...d, trigger_terms: e.target.value }))}
                    disabled={savingEdit}
                  />
                </div>
                <div className="mem-form-actions">
                  <Button variant="ghost" size="sm" onClick={cancelEdit} disabled={savingEdit}>
                    {t("common.cancel")}
                  </Button>
                  <Button
                    variant="primary"
                    size="sm"
                    type="submit"
                    loading={savingEdit}
                    disabled={readOnly}
                    title={readOnlyTitle}
                    kbd="⌘Enter"
                  >
                    保存并确认
                  </Button>
                </div>
              </form>
            ) : (
              <>
                <Button
                  variant="primary"
                  size="sm"
                  icon={<Check size={14} aria-hidden="true" />}
                  disabled={readOnly}
                  title={readOnlyTitle}
                  kbd="y"
                  onClick={() => void commitAction(focusedItem, "confirm")}
                >
                  {t("memory.confirm")}
                </Button>
                <Button
                  variant="danger"
                  size="sm"
                  icon={<X size={14} aria-hidden="true" />}
                  disabled={readOnly}
                  title={readOnlyTitle}
                  kbd="n"
                  onClick={() => void commitAction(focusedItem, "reject")}
                >
                  {t("memory.reject")}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<Pencil size={13} aria-hidden="true" />}
                  disabled={readOnly}
                  title={readOnlyTitle}
                  kbd="e"
                  onClick={() => startEdit(focusedItem)}
                >
                  {t("memory.edit")}
                </Button>
                {onSelectDetail && (
                  <Button variant="ghost" size="sm" onClick={() => onSelectDetail(focusedItem)}>
                    {t("common.details")}
                  </Button>
                )}
              </>
            )
          }
        />
      )}

      {queue.items.length > 1 && (
        <div className="mem-compact-list" role="list" aria-label="其他待确认条目">
          {queue.items.map((item, idx) => {
            if (idx === queue.focusedIndex) return null;
            const originBadge = formatOriginBadge(item.origin, item.origin_ref);
            return (
              <div
                key={item.item_id}
                role="listitem"
                className="mem-compact-row"
                data-selected={selectedId === item.item_id ? "true" : undefined}
              >
                <button
                  type="button"
                  className="mem-compact-main"
                  onClick={() => {
                    setEditingId(null);
                    setQueue((prev) => applyQueueAction(prev, { type: "select", index: idx }));
                  }}
                >
                  <span className="dm-chip">{KIND_LABELS[item.kind] ?? item.kind}</span>
                  {originBadge && <span className="dm-origin">{originBadge}</span>}
                  <span className="mem-compact-title">{item.title}</span>
                  <span className="mem-compact-meta">
                    {`${item.project || "global"} · ${item.valid_from ? formatShortDay(item.valid_from) : "未标注"}`}
                  </span>
                </button>
                <div className="mem-compact-acts">
                  <IconButton
                    size="sm"
                    variant="secondary"
                    aria-label={`确认 ${item.title}`}
                    disabled={readOnly}
                    title={readOnlyTitle ?? "确认"}
                    onClick={() => void commitAction(item, "confirm")}
                  >
                    <Check size={14} aria-hidden="true" />
                  </IconButton>
                  <IconButton
                    size="sm"
                    variant="ghost"
                    aria-label={`拒绝 ${item.title}`}
                    disabled={readOnly}
                    title={readOnlyTitle ?? "拒绝"}
                    onClick={() => void commitAction(item, "reject")}
                  >
                    <X size={14} aria-hidden="true" />
                  </IconButton>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <Overlay
        open={confirmAllOpen}
        onClose={() => setConfirmAllOpen(false)}
        variant="dialog"
        size="sm"
        title="确认全部待确认记忆？"
        description={`将把当前 ${queue.items.length} 条待确认记忆全部设为「生效中」，之后可参与 Agent 注入。`}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setConfirmAllOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={batchBusy}
              disabled={readOnly}
              title={readOnlyTitle}
              onClick={() => void handleConfirmAll()}
            >
              全部确认
            </Button>
          </>
        }
      >
        <p className="mem-detail-body" style={{ fontSize: "var(--fs-small)" }}>
          仅确认你已核阅并认可的工程判断。
        </p>
      </Overlay>
    </section>
  );
}
