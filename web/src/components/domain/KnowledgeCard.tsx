import React from "react";
import clsx from "clsx";
import { AlertTriangle, CircleDashed, GitBranch, ShieldCheck, type LucideIcon } from "lucide-react";
import type { KnowledgeItem, KnowledgeKind, KnowledgeStatus } from "../../types/api";
import { formatNumber } from "../../lib/format";

const KIND_META: Record<
  KnowledgeKind,
  { label: string; Icon: LucideIcon }
> = {
  dead_end: { label: "避坑", Icon: AlertTriangle },
  invariant: { label: "不变量", Icon: ShieldCheck },
  decision: { label: "决策", Icon: GitBranch },
  open_loop: { label: "待解线索", Icon: CircleDashed },
};

const STATUS_LABELS: Record<Exclude<KnowledgeStatus, "active">, string> = {
  candidate: "待确认",
  superseded: "已替代",
  falsified: "已证伪",
  resolved: "已解决",
  archived: "已归档",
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
  if (raw === "extractor" || raw === "folio" || raw === "llm" || raw === "compile") {
    return "来自自动沉淀";
  }
  if (raw === "agent") return "来自 Agent";
  if (raw === "mcp") return "来自 MCP";
  if (!origin) return "";
  return `来自 ${origin}`;
}

export interface KnowledgeCardProps {
  item: KnowledgeItem;
  focused?: boolean;
  compact?: boolean;
  onSelect?: (item: KnowledgeItem) => void;
  actions?: React.ReactNode;
  className?: string;
}

export const KnowledgeCard: React.FC<KnowledgeCardProps> = ({
  item,
  focused = false,
  compact = false,
  onSelect,
  actions,
  className,
}) => {
  const kindMeta = KIND_META[item.kind] ?? { label: item.kind, Icon: CircleDashed };
  const KindIcon = kindMeta.Icon;
  const originLabel = formatOriginLabel(item.origin, item.origin_ref);
  const evidenceCount = item.evidence_ids?.length ?? 0;
  const injected = item.stats?.injected ?? 0;
  const referenced = item.stats?.referenced ?? 0;
  const statusLabel = item.status !== "active" ? STATUS_LABELS[item.status] : "";

  return (
    <article
      className={clsx("dm-kcard", focused && "dm-kcard--focused", className)}
      data-focused={focused ? "true" : undefined}
    >
      <div className="dm-kcard-top">
        <div className="dm-kcard-tags">
          <span className={clsx("dm-kind", `dm-kind--${item.kind}`)}>
            <KindIcon size={12} aria-hidden={true} />
            <span>{kindMeta.label}</span>
          </span>
          {originLabel && <span className="dm-origin">{originLabel}</span>}
          {statusLabel && <span className="dm-chip">{statusLabel}</span>}
        </div>
      </div>

      {onSelect ? (
        <button
          type="button"
          className="dm-kcard-title-btn"
          onClick={() => onSelect(item)}
        >
          <h3 className="dm-kcard-title">{item.title}</h3>
        </button>
      ) : (
        <h3 className="dm-kcard-title">{item.title}</h3>
      )}

      {!compact && item.body && <p className="dm-kcard-body">{item.body}</p>}

      <div className="dm-kcard-meta">
        <span>{item.project || "global"}</span>
        <span className="dm-kcard-sep" aria-hidden="true">·</span>
        <span>{item.valid_from || "未标注日期"}</span>
        <span className="dm-kcard-sep" aria-hidden="true">·</span>
        <span>{`${formatNumber(evidenceCount)} 条证据`}</span>
        <span className="dm-kcard-sep" aria-hidden="true">·</span>
        <span>{`注入 ${formatNumber(injected)}`}</span>
        <span className="dm-kcard-sep" aria-hidden="true">·</span>
        <span>{`引用 ${formatNumber(referenced)}`}</span>
      </div>

      {actions && <div className="dm-kcard-actions">{actions}</div>}
    </article>
  );
};
