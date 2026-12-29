import React from "react";
import clsx from "clsx";

export interface TierTagProps {
  tier: "A" | "B" | "C";
  compact?: boolean;
  className?: string;
}

const TIER_META: Record<"A" | "B" | "C", { short: string; full: string }> = {
  A: { short: "A", full: "A 产出" },
  B: { short: "B", full: "B 过程" },
  C: { short: "C", full: "C 线索" },
};

export const TierTag: React.FC<TierTagProps> = ({ tier, compact = false, className }) => {
  const safeTier = tier === "A" || tier === "B" || tier === "C" ? tier : "B";
  const meta = TIER_META[safeTier];
  return (
    <span
      className={clsx("dm-tier", `dm-tier--${safeTier}`, className)}
      title={meta.full}
      aria-label={meta.full}
    >
      {compact ? meta.short : meta.full}
    </span>
  );
};
