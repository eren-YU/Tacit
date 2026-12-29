import React from "react";
import clsx from "clsx";
import type { TrackConfigItem } from "../../types/api";
import { resolveTrackColor } from "../../lib/trackColors";

export interface TrackTagProps {
  track: string;
  tracks?: readonly TrackConfigItem[];
  visibleKeys?: readonly string[];
  label?: string;
  className?: string;
}

const FALLBACK_LABELS: Record<string, string> = {
  FEATURE: "功能研发",
  INFRA: "架构底座",
  QUALITY: "评测排障",
  PRODUCT: "产品商业",
  MULTIMODAL: "多模态产线",
  SPATIAL: "空间与 3D",
  HARBOR: "Harbor 底座",
  COMMERCIAL: "商业报价",
  ENGINEERING: "通用工程",
};

function resolveTrackLabel(key: string, tracks?: readonly TrackConfigItem[], override?: string): string {
  if (override) return override;
  const norm = (key || "ENGINEERING").trim().toUpperCase() || "ENGINEERING";
  const found = tracks?.find((item) => item.key.trim().toUpperCase() === norm);
  if (found) return found.zh || found.label || found.key;
  return FALLBACK_LABELS[norm] ?? (key || "通用工程");
}

export const TrackTag: React.FC<TrackTagProps> = ({
  track,
  tracks,
  visibleKeys,
  label,
  className,
}) => {
  const palette = resolveTrackColor(track, tracks, visibleKeys);
  const text = resolveTrackLabel(track, tracks, label);
  return (
    <span
      className={clsx("dm-track", className)}
      style={
        {
          "--dm-tc": palette.color,
          "--dm-ts": palette.soft,
        } as React.CSSProperties
      }
      title={text}
    >
      <span className="dm-track-dot" aria-hidden="true" />
      <span>{text}</span>
    </span>
  );
};
