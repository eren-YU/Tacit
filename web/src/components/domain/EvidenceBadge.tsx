import React from "react";
import clsx from "clsx";

export type EvidenceMode = "linked" | "none" | "manual" | "fuzzy";

export interface EvidenceBadgeProps {
  count?: number;
  mode?: EvidenceMode;
  label?: string;
  title?: string;
  onClick?: (ev: React.MouseEvent<HTMLButtonElement>) => void;
  className?: string;
}

function resolveMode(count: number, mode?: EvidenceMode): EvidenceMode {
  if (mode) return mode;
  return count > 0 ? "linked" : "none";
}

function resolveText(mode: EvidenceMode, count: number, label?: string): string {
  if (label) return label;
  switch (mode) {
    case "linked":
      return `${count} 条证据`;
    case "manual":
      return "人工陈述";
    case "fuzzy":
      return count > 0 ? `${count} · 模糊匹配` : "模糊匹配";
    case "none":
    default:
      return "无证据";
  }
}

export const EvidenceBadge: React.FC<EvidenceBadgeProps> = ({
  count = 0,
  mode,
  label,
  title,
  onClick,
  className,
}) => {
  const resolved = resolveMode(count, mode);
  const text = resolveText(resolved, count, label);
  const classes = clsx("dm-evidence", `dm-evidence--${resolved}`, className);
  const defaultTitle =
    resolved === "none"
      ? "当前卡片暂未绑定原始事件证据"
      : resolved === "manual"
      ? "来源为人工编辑或口述记录"
      : resolved === "fuzzy"
      ? "按时间窗口与关键词模糊匹配，建议核验原始记录"
      : `已绑定 ${count} 条原始事件证据`;

  if (onClick) {
    return (
      <button
        type="button"
        className={classes}
        title={title ?? defaultTitle}
        onClick={(ev) => {
          ev.stopPropagation();
          onClick(ev);
        }}
      >
        {text}
      </button>
    );
  }

  return (
    <span className={classes} title={title ?? defaultTitle}>
      {text}
    </span>
  );
};
