import React, { useMemo } from "react";
import clsx from "clsx";
import type { SpectrumSegment, TrackConfigItem } from "../../types/api";
import { buildTrackColorMap } from "../../lib/trackColors";

export interface SpectrumStripProps {
  segments: readonly SpectrumSegment[];
  tracks?: readonly TrackConfigItem[];
  compact?: boolean;
  showAxis?: boolean;
  className?: string;
}

const AXIS_TICKS = ["00:00", "06:00", "12:00", "18:00", "24:00"] as const;

function trackTitle(track: string, tracks?: readonly TrackConfigItem[]): string {
  const norm = (track || "ENGINEERING").trim().toUpperCase();
  const found = tracks?.find((t) => t.key.trim().toUpperCase() === norm);
  return found?.zh || found?.label || track || "通用工程";
}

export const SpectrumStrip: React.FC<SpectrumStripProps> = ({
  segments,
  tracks,
  compact = false,
  showAxis,
  className,
}) => {
  const displayAxis = showAxis ?? !compact;

  const colorMap = useMemo(() => {
    const keys = segments.map((seg) => seg[2]);
    return buildTrackColorMap(keys, tracks);
  }, [segments, tracks]);

  return (
    <div
      className={clsx("dm-spectrum", compact && "dm-spectrum--compact", className)}
      role="img"
      aria-label={`24 小时工作流分布，共 ${segments.length} 个时段`}
    >
      <div className="dm-spectrum-rail">
        {segments.map(([rawStart, rawEnd, track], idx) => {
          const start = Math.max(0, Math.min(24, Number.isFinite(rawStart) ? rawStart : 0));
          const end = Math.max(start, Math.min(24, Number.isFinite(rawEnd) ? rawEnd : start));
          const leftPct = (start / 24) * 100;
          const widthPct = Math.min(100 - leftPct, Math.max(1.8, ((end - start) / 24) * 100));
          const norm = (track || "ENGINEERING").trim().toUpperCase() || "ENGINEERING";
          const pair = colorMap[norm];
          return (
            <span
              key={`${norm}-${idx}`}
              className="dm-spectrum-seg"
              style={{
                left: `${leftPct.toFixed(2)}%`,
                width: `${widthPct.toFixed(2)}%`,
                backgroundColor: pair?.color ?? "var(--ink-3)",
              }}
              title={`${trackTitle(track, tracks)} · ${start.toFixed(1)}h–${end.toFixed(1)}h`}
            />
          );
        })}
      </div>
      {displayAxis && (
        <div className="dm-spectrum-axis" aria-hidden="true">
          {AXIS_TICKS.map((tick) => (
            <span key={tick}>{tick}</span>
          ))}
        </div>
      )}
    </div>
  );
};
