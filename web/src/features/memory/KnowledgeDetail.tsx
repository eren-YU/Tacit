import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import {
  Archive,
  ArrowLeft,
  Check,
  CheckCircle2,
  ExternalLink,
  Pencil,
  RotateCcw,
  ShieldAlert,
  Undo2,
  X,
} from "lucide-react";
import type {
  KnowledgeDetail as KnowledgeDetailData,
  KnowledgeItem,
  KnowledgeKind,
  KnowledgeLogEntry,
  KnowledgeStatus,
} from "../../types/api";
import { api } from "../../api/endpoints";
import { invalidateTags, useResource } from "../../api/resource";
import { Link } from "../../app/router";
import { useShortcut } from "../../app/shortcuts";
import { t } from "../../copy";
import { isDemoMode } from "../../demo/flag";
import { formatClockTime, formatShortDay } from "../../lib/dates";
import { formatNumber } from "../../lib/format";
import { EventRow } from "../../components/domain";
import {
  Badge,
  Button,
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

const STATUS_LABELS: Record<KnowledgeStatus, string> = {
  candidate: "待确认",
  active: "生效中",
  superseded: "已替代",
  falsified: "已证伪",
  resolved: "已解决",
  archived: "已归档",
};

const OP_LABELS: Record<string, string> = {
  create: "创建",
  update: "更新",
  merge: "合并",
  confirm: "确认",
  falsify: "证伪",
  supersede: "取代",
  revert_supersede: "撤销取代",
  archive: "归档",
  resolve: "解决",
  restore: "恢复",
  status_change: "状态变更",
};

function formatOriginLabel(origin: string, originRef?: string): string {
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

function formatActor(actor: string): string {
  const raw = (actor || "").trim().toLowerCase();
  if (!raw || raw === "user" || raw === "manual" || raw === "human") return "人工";
  if (raw.includes("claude")) return "Claude Code";
  if (raw.includes("codex")) return "Codex";
  if (raw.includes("compiler") || raw.includes("extractor") || raw.includes("folio")) {
    return "自动沉淀";
  }
  return actor;
}

function parseSourceLink(originRef: string, validFrom: string): { href: string; label: string } | null {
  const ref = (originRef || "").trim();
  const match = /^folio:(\d{4}-\d{2}-\d{2})(?:#(.+))?$/.exec(ref);
  if (match) {
    const day = match[1];
    const tile = match[2];
    const href = tile
      ? `/archive/day/${encodeURIComponent(day)}?tile=${encodeURIComponent(tile)}`
      : `/archive/day/${encodeURIComponent(day)}`;
    return { href, label: tile ? `查看来源档案 (${day} · ${tile})` : `查看来源档案 (${day})` };
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(validFrom || "")) {
    return {
      href: `/archive/day/${encodeURIComponent(validFrom)}`,
      label: `查看当日档案 (${validFrom})`,
    };
  }
  return null;
}

function buildEightWeekBins(logs: KnowledgeLogEntry[], fallbackIso: string): number[] {
  const timestamps = logs
    .map((l) => Date.parse(l.at))
    .filter((ms) => Number.isFinite(ms));
  if (timestamps.length === 0) {
    const fb = Date.parse(fallbackIso);
    if (Number.isFinite(fb)) timestamps.push(fb);
  }
  if (timestamps.length === 0) return [0, 0, 0, 0, 0, 0, 0, 0];

  const anchor = Math.max(...timestamps, Date.now());
  const weekMs = 7 * 86_400_000;
  const bins = [0, 0, 0, 0, 0, 0, 0, 0];
  for (const ts of timestamps) {
    const diffWeeks = Math.floor((anchor - ts) / weekMs);
    if (diffWeeks >= 0 && diffWeeks < 8) {
      bins[7 - diffWeeks] += 1;
    }
  }
  return bins;
}

function formatLogTime(iso: string): string {
  if (!iso) return "—";
  const day = iso.slice(0, 10);
  if (/^\d{4}-\d{2}-\d{2}$/.test(day)) {
    return `${formatShortDay(day)} ${formatClockTime(iso)}`;
  }
  return formatClockTime(iso);
}

export interface KnowledgeDetailProps {
  itemId: string;
  onBack?: () => void;
  onClose?: () => void;
  onChanged?: (updated?: KnowledgeItem) => void;
  onSelectItem?: (id: string) => void;
  readOnly?: boolean;
  enableMemoryEditShortcut?: boolean;
}

interface EditDraft {
  title: string;
  body: string;
  project: string;
  trigger_terms: string;
  confidencePct: string;
  reason: string;
}

export function KnowledgeDetail({
  itemId,
  onBack,
  onClose,
  onChanged,
  onSelectItem,
  readOnly: readOnlyProp,
  enableMemoryEditShortcut = false,
}: KnowledgeDetailProps) {
  const readOnly = readOnlyProp ?? isDemoMode();
  const { showToast } = useToast();
  const titleInputRef = useRef<HTMLInputElement | null>(null);

  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [falsifyOpen, setFalsifyOpen] = useState(false);
  const [falsifyReason, setFalsifyReason] = useState("");
  const [draft, setDraft] = useState<EditDraft>({
    title: "",
    body: "",
    project: "",
    trigger_terms: "",
    confidencePct: "80",
    reason: "",
  });

  const { data, error, loading, refetch } = useResource<{ item: KnowledgeDetailData }>(
    `knowledge:detail:${itemId}`,
    () => api.knowledge.get(itemId),
    { tags: ["knowledge", `knowledge:${itemId}`] }
  );

  const item = data?.item ?? null;

  useEffect(() => {
    setEditing(false);
    setFalsifyOpen(false);
    setFalsifyReason("");
  }, [itemId]);

  const startEdit = useCallback(() => {
    if (readOnly || !item) return;
    setDraft({
      title: item.title,
      body: item.body,
      project: item.project,
      trigger_terms: item.trigger_terms,
      confidencePct: String(Math.round((item.confidence ?? 0.8) * 100)),
      reason: "",
    });
    setEditing(true);
    window.setTimeout(() => titleInputRef.current?.focus(), 0);
  }, [item, readOnly]);

  const saveEdit = useCallback(async () => {
    if (readOnly || !item || busy) return;
    const trimmedTitle = draft.title.trim();
    if (!trimmedTitle) {
      showToast("标题不能为空", { tone: "warn" });
      return;
    }
    const pct = Number(draft.confidencePct);
    const confidence = Number.isFinite(pct) ? Math.max(0, Math.min(1, pct / 100)) : item.confidence;

    setBusy(true);
    try {
      const res = await api.knowledge.patch(item.item_id, {
        title: trimmedTitle,
        body: draft.body,
        project: draft.project.trim(),
        trigger_terms: draft.trigger_terms.trim(),
        confidence,
        reason: draft.reason.trim() || undefined,
      });
      setEditing(false);
      showToast(t("memory.savedToast"), { tone: "ok" });
      invalidateTags(["knowledge", `knowledge:${item.item_id}`]);
      await refetch();
      onChanged?.(res.item);
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBusy(false);
    }
  }, [busy, draft, item, onChanged, readOnly, refetch, showToast]);

  useShortcut("detail", "e", startEdit, {
    description: "编辑记忆详情",
    group: "记忆",
    enabled: Boolean(item) && !editing && !falsifyOpen && !readOnly,
  });
  useShortcut("memory", "e", startEdit, {
    enabled: enableMemoryEditShortcut && Boolean(item) && !editing && !falsifyOpen && !readOnly,
  });
  useShortcut("detail", "mod+enter", () => void saveEdit(), {
    enabled: editing && !readOnly,
    allowInInput: true,
  });
  useShortcut("detail", "escape", () => setEditing(false), {
    enabled: editing,
    allowInInput: true,
  });

  const handleEditKeyDown = (event: ReactKeyboardEvent<HTMLFormElement>) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      void saveEdit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      setEditing(false);
    }
  };

  const applyStatus = async (status: KnowledgeStatus, reason?: string) => {
    if (readOnly || !item) return;
    setBusy(true);
    try {
      const res = await api.knowledge.patch(item.item_id, {
        status,
        reason: reason?.trim() || undefined,
      });
      showToast(`状态已更新为「${STATUS_LABELS[status]}」`, { tone: "ok" });
      invalidateTags(["knowledge", `knowledge:${item.item_id}`, "knowledge:timeline"]);
      await refetch();
      onChanged?.(res.item);
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBusy(false);
    }
  };

  const handleRejectCandidate = async () => {
    if (readOnly || !item) return;
    setBusy(true);
    try {
      await api.knowledge.batch([item.item_id], "reject");
      showToast(t("memory.rejectedToast"), { tone: "neutral" });
      invalidateTags(["knowledge", `knowledge:${item.item_id}`, "knowledge:timeline"]);
      await refetch();
      onChanged?.();
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBusy(false);
    }
  };

  const handleRevertSupersede = async (targetId: string) => {
    if (readOnly) return;
    setBusy(true);
    try {
      const res = await api.knowledge.revertSupersede(targetId);
      showToast(t("memory.revertedToast"), { tone: "ok" });
      invalidateTags(["knowledge", `knowledge:${itemId}`, `knowledge:${targetId}`, "knowledge:timeline"]);
      await refetch();
      onChanged?.(res.item);
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBusy(false);
    }
  };

  const sparkBins = useMemo(
    () => buildEightWeekBins(item?.logs ?? [], item?.updated_at ?? item?.recorded_at ?? ""),
    [item]
  );

  if (loading && !item) {
    return (
      <div className="mem-detail" aria-live="polite">
        <Skeleton height={24} width="40%" delayMs={120} label={t("common.loading")} />
        <Skeleton lines={4} delayMs={120} label={t("common.loading")} />
      </div>
    );
  }

  if (error && !item) {
    return (
      <div className="mem-detail">
        {onBack && (
          <Button variant="ghost" size="sm" icon={<ArrowLeft size={14} />} onClick={onBack}>
            {t("common.back")}
          </Button>
        )}
        <ErrorState message={error.message || t("common.error")} onRetry={() => void refetch()} retryLabel={t("common.retry")} />
      </div>
    );
  }

  if (!item) return null;

  const readOnlyTitle = readOnly ? "示例模式只读" : undefined;
  const originLabel = formatOriginLabel(item.origin, item.origin_ref);
  const sourceLink = parseSourceLink(item.origin_ref, item.valid_from);
  const terms = (item.trigger_terms || "")
    .split(/[\s,，]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  const supersededByItem = item.relations?.superseded_by ?? item.superseded_by_item;
  const supersedesItems = item.relations?.supersedes ?? item.superseded_items ?? [];
  const logsNewestFirst = [...(item.logs ?? [])].reverse();
  const maxBin = Math.max(1, ...sparkBins);
  const stats = item.stats ?? { injected: 0, referenced: 0, helpful: 0, not_applicable: 0, outdated: 0, wrong: 0 };

  return (
    <article className="mem-detail" aria-label="记忆详情">
      <div className="mem-detail-top">
        {onBack ? (
          <Button variant="ghost" size="sm" icon={<ArrowLeft size={14} aria-hidden="true" />} onClick={onBack}>
            返回记忆列表
          </Button>
        ) : (
          <span className="mem-section-title">{item.item_id}</span>
        )}
        {onClose && (
          <IconButton aria-label={t("common.close")} size="sm" onClick={onClose}>
            <X size={16} aria-hidden="true" />
          </IconButton>
        )}
      </div>

      <div className="mem-detail-badges">
        <span className={`dm-kind dm-kind--${item.kind}`}>{KIND_LABELS[item.kind] ?? item.kind}</span>
        <Badge
          variant={
            item.status === "active"
              ? "ok"
              : item.status === "falsified"
                ? "danger"
                : item.status === "superseded" || item.status === "candidate"
                  ? "warn"
                  : "neutral"
          }
          size="sm"
        >
          {STATUS_LABELS[item.status] ?? item.status}
        </Badge>
        {originLabel && <span className="dm-origin">{originLabel}</span>}
        <span className="dm-event-proj">{item.project || "global"}</span>
        <span className="dm-chip">{`置信度 ${Math.round((item.confidence ?? 0) * 100)}%`}</span>
      </div>

      {editing ? (
        <form className="mem-form" onSubmit={(e) => { e.preventDefault(); void saveEdit(); }} onKeyDown={handleEditKeyDown}>
          <Input
            ref={titleInputRef}
            label={t("memory.fieldTitle")}
            value={draft.title}
            onChange={(e) => setDraft((d) => ({ ...d, title: e.target.value }))}
            disabled={busy}
          />
          <Textarea
            label={t("memory.fieldBody")}
            rows={4}
            value={draft.body}
            onChange={(e) => setDraft((d) => ({ ...d, body: e.target.value }))}
            disabled={busy}
          />
          <div className="mem-form-row">
            <Input
              label={t("memory.fieldProject")}
              value={draft.project}
              onChange={(e) => setDraft((d) => ({ ...d, project: e.target.value }))}
              disabled={busy}
            />
            <Input
              label="置信度 (0–100)"
              type="number"
              min={0}
              max={100}
              value={draft.confidencePct}
              onChange={(e) => setDraft((d) => ({ ...d, confidencePct: e.target.value }))}
              disabled={busy}
            />
          </div>
          <Input
            label="触发词"
            value={draft.trigger_terms}
            onChange={(e) => setDraft((d) => ({ ...d, trigger_terms: e.target.value }))}
            disabled={busy}
          />
          <Input
            label={t("memory.fieldReason")}
            placeholder="可选，记录本次修改原因"
            value={draft.reason}
            onChange={(e) => setDraft((d) => ({ ...d, reason: e.target.value }))}
            disabled={busy}
          />
          <div className="mem-form-actions">
            <Button variant="ghost" size="sm" onClick={() => setEditing(false)} disabled={busy}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              size="sm"
              type="submit"
              loading={busy}
              disabled={readOnly}
              title={readOnlyTitle}
              kbd="⌘Enter"
            >
              {t("common.save")}
            </Button>
          </div>
        </form>
      ) : (
        <>
          <h2 className="mem-detail-title">{item.title}</h2>
          {item.body && <p className="mem-detail-body">{item.body}</p>}
          {terms.length > 0 && (
            <div className="mem-terms" aria-label="触发词">
              {terms.map((term) => (
                <span key={term} className="mem-term">
                  {term}
                </span>
              ))}
            </div>
          )}
          <div className="mem-detail-actions">
            <Button
              variant="secondary"
              size="sm"
              icon={<Pencil size={13} aria-hidden="true" />}
              disabled={readOnly || busy}
              title={readOnlyTitle ?? "编辑 (e)"}
              kbd="e"
              onClick={startEdit}
            >
              {t("memory.edit")}
            </Button>

            {item.status === "candidate" && (
              <>
                <Button
                  variant="primary"
                  size="sm"
                  icon={<Check size={14} aria-hidden="true" />}
                  disabled={readOnly || busy}
                  title={readOnlyTitle}
                  onClick={() => void applyStatus("active", "详情页确认")}
                >
                  {t("memory.confirm")}
                </Button>
                <Button
                  variant="danger"
                  size="sm"
                  icon={<X size={14} aria-hidden="true" />}
                  disabled={readOnly || busy}
                  title={readOnlyTitle}
                  onClick={() => void handleRejectCandidate()}
                >
                  {t("memory.reject")}
                </Button>
              </>
            )}

            {item.status === "active" && (
              <>
                {item.kind === "open_loop" && (
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={<CheckCircle2 size={14} aria-hidden="true" />}
                    disabled={readOnly || busy}
                    title={readOnlyTitle}
                    onClick={() => void applyStatus("resolved", "已解决")}
                  >
                    标记解决
                  </Button>
                )}
                <Button
                  variant="danger"
                  size="sm"
                  icon={<ShieldAlert size={14} aria-hidden="true" />}
                  disabled={readOnly || busy}
                  title={readOnlyTitle}
                  onClick={() => {
                    setFalsifyReason("");
                    setFalsifyOpen(true);
                  }}
                >
                  证伪
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  icon={<Archive size={14} aria-hidden="true" />}
                  disabled={readOnly || busy}
                  title={readOnlyTitle}
                  onClick={() => void applyStatus("archived", "归档")}
                >
                  归档
                </Button>
              </>
            )}

            {item.status === "superseded" && (
              <Button
                variant="secondary"
                size="sm"
                icon={<Undo2 size={14} aria-hidden="true" />}
                disabled={readOnly || busy}
                title={readOnlyTitle}
                onClick={() => void handleRevertSupersede(item.item_id)}
              >
                撤销取代
              </Button>
            )}

            {(item.status === "falsified" ||
              item.status === "resolved" ||
              item.status === "archived") && (
              <Button
                variant="secondary"
                size="sm"
                icon={<RotateCcw size={14} aria-hidden="true" />}
                disabled={readOnly || busy}
                title={readOnlyTitle}
                onClick={() => void applyStatus("active", "恢复生效")}
              >
                恢复
              </Button>
            )}
          </div>
        </>
      )}

      <section className="mem-detail-section">
        <div className="mem-section-head">
          <h3 className="mem-section-title">{t("memory.sourceLabel")}</h3>
          <span className="mem-tl-meta">
            {`${item.valid_from || "未标注"}${item.valid_to ? ` → ${item.valid_to}` : ""}`}
          </span>
        </div>
        {sourceLink && (
          <Link to={sourceLink.href} className="mem-source-link">
            <ExternalLink size={13} aria-hidden="true" />
            <span>{sourceLink.label}</span>
          </Link>
        )}
        {item.evidence_events && item.evidence_events.length > 0 ? (
          <div className="mem-evidence-list">
            {item.evidence_events.map((ev) => (
              <EventRow key={ev.event_id} event={ev} />
            ))}
          </div>
        ) : item.evidence_ids && item.evidence_ids.length > 0 ? (
          <>
            <div className="mem-terms">
              {item.evidence_ids.map((eid) => (
                <span key={eid} className="mem-term">
                  {eid}
                </span>
              ))}
            </div>
            <p className="mem-evidence-note">
              {`已绑定 ${item.evidence_ids.length} 条引用 ID，当前响应未附带原始事件摘录。`}
            </p>
          </>
        ) : (
          <p className="mem-evidence-note">暂无绑定证据事件。</p>
        )}
      </section>

      <section className="mem-detail-section">
        <div className="mem-section-head">
          <h3 className="mem-section-title">注入与反馈统计</h3>
          {stats.needs_review && (
            <Badge variant="warn" size="sm">
              待复核
            </Badge>
          )}
        </div>
        <div className="mem-stats-row">
          <div className="mem-stats-grid">
            <div className="mem-stat">
              <span className="mem-stat-val">{formatNumber(stats.injected)}</span>
              <span className="mem-stat-key">注入</span>
            </div>
            <div className="mem-stat">
              <span className="mem-stat-val">{formatNumber(stats.referenced)}</span>
              <span className="mem-stat-key">引用</span>
            </div>
            <div className="mem-stat">
              <span className="mem-stat-val">{formatNumber(stats.helpful)}</span>
              <span className="mem-stat-key">有用</span>
            </div>
            <div className="mem-stat">
              <span className="mem-stat-val">{formatNumber(stats.not_applicable)}</span>
              <span className="mem-stat-key">不适用</span>
            </div>
            <div className="mem-stat">
              <span className="mem-stat-val">{formatNumber(stats.outdated)}</span>
              <span className="mem-stat-key">过时</span>
            </div>
            <div className="mem-stat">
              <span className="mem-stat-val">{formatNumber(stats.wrong)}</span>
              <span className="mem-stat-key">错误</span>
            </div>
          </div>
          <div className="mem-spark-wrap">
            <svg
              className="mem-spark"
              viewBox="0 0 128 36"
              role="img"
              aria-label="近 8 周变更记录柱状图"
            >
              {sparkBins.map((val, idx) => {
                const h = val > 0 ? Math.max(4, Math.round((val / maxBin) * 30)) : 3;
                return (
                  <rect
                    key={idx}
                    x={idx * 16 + 2}
                    y={34 - h}
                    width={11}
                    height={h}
                    rx={2}
                    className={val > 0 ? "mem-spark-bar" : "mem-spark-bar--zero"}
                  >
                    <title>{`${idx + 1}/8 周：${val} 条变更`}</title>
                  </rect>
                );
              })}
            </svg>
            <span className="mem-spark-label">近 8 周变更记录</span>
          </div>
        </div>
      </section>

      {(supersededByItem || supersedesItems.length > 0 || item.superseded_by) && (
        <section className="mem-detail-section">
          <h3 className="mem-section-title">取代关系</h3>
          {(supersededByItem || item.superseded_by) && (
            <div className="mem-relation">
              <button
                type="button"
                className="mem-relation-btn"
                onClick={() => onSelectItem?.(supersededByItem?.item_id || item.superseded_by)}
              >
                {t("memory.supersededBy", {
                  title: supersededByItem?.title || item.superseded_by,
                })}
              </button>
              <Button
                variant="secondary"
                size="sm"
                icon={<Undo2 size={13} aria-hidden="true" />}
                disabled={readOnly || busy}
                title={readOnlyTitle}
                onClick={() => void handleRevertSupersede(item.item_id)}
              >
                撤销取代
              </Button>
            </div>
          )}
          {supersedesItems.map((old) => (
            <div key={old.item_id} className="mem-relation">
              <button
                type="button"
                className="mem-relation-btn"
                onClick={() => onSelectItem?.(old.item_id)}
              >
                {`已取代「${old.title}」`}
              </button>
              <Button
                variant="ghost"
                size="sm"
                icon={<Undo2 size={13} aria-hidden="true" />}
                disabled={readOnly || busy}
                title={readOnlyTitle}
                onClick={() => void handleRevertSupersede(old.item_id)}
              >
                撤销取代
              </Button>
            </div>
          ))}
        </section>
      )}

      <section className="mem-detail-section">
        <h3 className="mem-section-title">审计日志</h3>
        {logsNewestFirst.length === 0 ? (
          <p className="mem-evidence-note">暂无审计记录。</p>
        ) : (
          <div className="mem-audit">
            {logsNewestFirst.map((log) => {
              const reason =
                log.detail && typeof log.detail.reason === "string" ? log.detail.reason : "";
              return (
                <div key={log.id} className="mem-audit-item">
                  <div className="mem-audit-head">
                    <span className="dm-chip">{OP_LABELS[log.op] ?? log.op}</span>
                    <span>{formatActor(log.actor)}</span>
                    <span>·</span>
                    <span>{formatLogTime(log.at)}</span>
                  </div>
                  {reason && <p className="mem-audit-reason">{reason}</p>}
                </div>
              );
            })}
          </div>
        )}
      </section>

      <Overlay
        open={falsifyOpen}
        onClose={() => setFalsifyOpen(false)}
        variant="dialog"
        size="sm"
        title="标记为已证伪"
        description="记录证伪依据后，该条记忆将不再注入 Agent，并出现在判断变更时间线中。"
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setFalsifyOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={busy}
              disabled={readOnly}
              title={readOnlyTitle}
              onClick={async () => {
                setFalsifyOpen(false);
                await applyStatus("falsified", falsifyReason || "人工证伪");
              }}
            >
              确认证伪
            </Button>
          </>
        }
      >
        <Textarea
          label={t("memory.fieldReason")}
          rows={3}
          placeholder="例如：实测基准表明旧假设在某场景下失效…"
          value={falsifyReason}
          onChange={(e) => setFalsifyReason(e.target.value)}
        />
      </Overlay>
    </article>
  );
}
