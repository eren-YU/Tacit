import { useEffect, useState } from "react";
import { ArrowRight, History, RotateCcw, Undo2 } from "lucide-react";
import type { KnowledgeKind, KnowledgeStatus, KnowledgeTimelineItem } from "../../types/api";
import { api } from "../../api/endpoints";
import { invalidateTags, useResource } from "../../api/resource";
import { t } from "../../copy";
import { isDemoMode } from "../../demo/flag";
import { formatClockTime, formatShortDay } from "../../lib/dates";
import { Badge, Button, EmptyState, ErrorState, Skeleton, useToast } from "../../components/ui";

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
  supersede: "取代",
  falsify: "证伪",
  archive: "归档",
  resolve: "解决",
  confirm: "确认",
  restore: "恢复",
  revert_supersede: "撤销取代",
  status_change: "状态变更",
};

function formatActor(actor: string): string {
  const raw = (actor || "").trim().toLowerCase();
  if (!raw || raw === "user" || raw === "human" || raw === "manual") return "人工";
  if (raw.includes("claude")) return "Claude Code";
  if (raw.includes("codex")) return "Codex";
  if (raw.includes("agy")) return "AGY";
  if (raw.includes("compiler") || raw.includes("extractor") || raw.includes("folio")) {
    return "自动沉淀";
  }
  return actor;
}

function formatEventTime(iso: string): string {
  if (!iso) return "—";
  const day = iso.slice(0, 10);
  if (/^\d{4}-\d{2}-\d{2}$/.test(day)) {
    return `${formatShortDay(day)} ${formatClockTime(iso)}`;
  }
  return formatClockTime(iso);
}

function getTransition(entry: KnowledgeTimelineItem): { fromLabel: string; toLabel: string } {
  const detail = entry.log_detail || {};
  const fromRaw = typeof detail.from === "string" ? detail.from : "";
  const toRaw = typeof detail.to === "string" ? detail.to : entry.status;
  const fromLabel =
    fromRaw && fromRaw in STATUS_LABELS
      ? STATUS_LABELS[fromRaw as KnowledgeStatus]
      : fromRaw || "生效中";
  const toLabel =
    toRaw && toRaw in STATUS_LABELS
      ? STATUS_LABELS[toRaw as KnowledgeStatus]
      : toRaw || "已失效";
  return { fromLabel, toLabel };
}

export interface BeliefTimelineProps {
  onSelectItem?: (itemId: string) => void;
  onChanged?: () => void;
  readOnly?: boolean;
  refreshKey?: number;
}

export function BeliefTimeline({
  onSelectItem,
  onChanged,
  readOnly: readOnlyProp,
  refreshKey = 0,
}: BeliefTimelineProps) {
  const readOnly = readOnlyProp ?? isDemoMode();
  const { showToast } = useToast();
  const [busyId, setBusyId] = useState<string | null>(null);

  const { data, error, loading, refetch } = useResource(
    "knowledge:timeline",
    () => api.knowledge.timeline(100),
    { tags: ["knowledge", "knowledge:timeline"] }
  );

  useEffect(() => {
    if (refreshKey > 0) {
      void refetch();
    }
  }, [refreshKey, refetch]);

  const items = data?.items ?? [];

  const handleRevertSupersede = async (entry: KnowledgeTimelineItem) => {
    if (readOnly) return;
    setBusyId(entry.item_id);
    try {
      await api.knowledge.revertSupersede(entry.item_id);
      showToast(t("memory.revertedToast"), { tone: "ok" });
      invalidateTags(["knowledge", "knowledge:timeline"]);
      await refetch();
      onChanged?.();
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBusyId(null);
    }
  };

  const handleRestore = async (entry: KnowledgeTimelineItem) => {
    if (readOnly) return;
    setBusyId(entry.item_id);
    try {
      await api.knowledge.patch(entry.item_id, {
        status: "active",
        reason: "从判断变更时间线恢复",
      });
      showToast("已恢复为生效中", { tone: "ok" });
      invalidateTags(["knowledge", "knowledge:timeline"]);
      await refetch();
      onChanged?.();
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBusyId(null);
    }
  };

  if (loading && items.length === 0) {
    return (
      <div className="mem-timeline" aria-live="polite">
        <Skeleton height={96} radius={16} delayMs={150} label={t("common.loading")} />
        <Skeleton height={96} radius={16} delayMs={150} label={t("common.loading")} />
      </div>
    );
  }

  if (error && items.length === 0) {
    return (
      <ErrorState
        message={error.message || t("common.error")}
        onRetry={() => void refetch()}
        retryLabel={t("common.retry")}
      />
    );
  }

  if (items.length === 0) {
    return (
      <EmptyState
        icon={<History size={20} strokeWidth={1.6} />}
        title={t("memory.timelineEmpty")}
        reason="当记忆被取代、证伪或归档时，变更脉络会记录在这里。"
      />
    );
  }

  return (
    <div className="mem-timeline" aria-label={t("memory.timeline")}>
      {items.map((entry, idx) => {
        const { fromLabel, toLabel } = getTransition(entry);
        const opLabel = OP_LABELS[entry.op] ?? entry.op;
        const isSuperseded = entry.status === "superseded";
        const isInactive =
          entry.status === "falsified" ||
          entry.status === "archived" ||
          entry.status === "resolved";
        const badgeVariant =
          entry.op === "falsify"
            ? "danger"
            : entry.op === "supersede"
              ? "warn"
              : entry.op === "revert_supersede" || entry.op === "restore"
                ? "ok"
                : "neutral";

        return (
          <article key={`${entry.item_id}-${entry.event_at}-${idx}`} className="mem-tl-item">
            <div className="mem-tl-head">
              <div className="mem-detail-badges">
                <Badge variant={badgeVariant} size="sm">
                  {opLabel}
                </Badge>
                <span className="dm-chip">{KIND_LABELS[entry.kind] ?? entry.kind}</span>
                {entry.project && <span className="dm-event-proj">{entry.project}</span>}
              </div>
              <span className="mem-tl-transition">
                <span>{fromLabel}</span>
                <ArrowRight size={13} aria-hidden="true" />
                <span>{toLabel}</span>
              </span>
            </div>

            {onSelectItem ? (
              <button
                type="button"
                className="mem-tl-title-btn"
                onClick={() => onSelectItem(entry.item_id)}
              >
                {entry.title}
              </button>
            ) : (
              <h3 className="mem-tl-title-btn">{entry.title}</h3>
            )}

            {entry.reason && <p className="mem-tl-reason">{entry.reason}</p>}

            <div className="mem-tl-foot">
              <span className="mem-tl-meta">
                {`${formatActor(entry.actor)} · ${formatEventTime(entry.event_at)}`}
              </span>
              <div className="mem-detail-actions">
                {isSuperseded && (
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={<Undo2 size={13} aria-hidden="true" />}
                    disabled={readOnly || busyId !== null}
                    loading={busyId === entry.item_id}
                    title={readOnly ? "示例模式只读" : "撤销取代并恢复生效"}
                    onClick={() => void handleRevertSupersede(entry)}
                  >
                    撤销
                  </Button>
                )}
                {isInactive && (
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={<RotateCcw size={13} aria-hidden="true" />}
                    disabled={readOnly || busyId !== null}
                    loading={busyId === entry.item_id}
                    title={readOnly ? "示例模式只读" : "恢复为生效中"}
                    onClick={() => void handleRestore(entry)}
                  >
                    恢复
                  </Button>
                )}
                {entry.status === "active" && (
                  <Badge variant="ok" size="sm">
                    已生效
                  </Badge>
                )}
              </div>
            </div>
          </article>
        );
      })}
    </div>
  );
}
