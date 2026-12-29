import React from "react";
import clsx from "clsx";
import type { LedgerState } from "../../types/api";

export type StatusBadgeKind = LedgerState | "verify_failed" | "new_raw";

export interface StatusBadgeProps {
  status: StatusBadgeKind | string;
  label?: string;
  title?: string;
  className?: string;
}

const STATUS_META: Record<string, { label: string; sym: string; mod: string }> = {
  sealed: { label: "已封存", sym: "✓", mod: "sealed" },
  settling: { label: "沉淀中", sym: "◐", mod: "settling" },
  amended: { label: "已修订", sym: "✎", mod: "amended" },
  purged: { label: "已焚毁", sym: "⌀", mod: "purged" },
  verify_failed: { label: "校验失败", sym: "✗", mod: "verify_failed" },
  new_raw: { label: "有新原料", sym: "+", mod: "new_raw" },
  open: { label: "沉淀中", sym: "◐", mod: "open" },
};

export const StatusBadge: React.FC<StatusBadgeProps> = ({ status, label, title, className }) => {
  const meta = STATUS_META[status] ?? { label: status || "未知", sym: "○", mod: "open" };
  const text = label ?? meta.label;
  return (
    <span
      className={clsx("dm-status", `dm-status--${meta.mod}`, className)}
      title={title ?? `${text} ${meta.sym}`}
    >
      <span>{text}</span>
      <span className="dm-status-sym" aria-hidden="true">
        {meta.sym}
      </span>
    </span>
  );
};
