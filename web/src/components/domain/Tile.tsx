import React from "react";
import clsx from "clsx";
import type { FolioTileV2, TrackConfigItem } from "../../types/api";
import { resolveTrackColor } from "../../lib/trackColors";
import { EvidenceBadge, type EvidenceMode } from "./EvidenceBadge";
import { MiniGraphic } from "./MiniGraphic";
import { TrackTag } from "./TrackTag";

export interface TileProps {
  tile: FolioTileV2;
  tracks?: readonly TrackConfigItem[];
  visibleTrackKeys?: readonly string[];
  compact?: boolean;
  evidenceMode?: EvidenceMode;
  onClick?: (tile: FolioTileV2) => void;
  onEvidenceClick?: (tile: FolioTileV2) => void;
  className?: string;
}

export const Tile: React.FC<TileProps> = ({
  tile,
  tracks,
  visibleTrackKeys,
  compact = false,
  evidenceMode,
  onClick,
  onEvidenceClick,
  className,
}) => {
  const palette = resolveTrackColor(tile.track, tracks, visibleTrackKeys);
  const evidenceCount = tile.evidenceIds?.length ?? 0;
  const interactive = Boolean(onClick);

  const handleMouseMove = (ev: React.MouseEvent<HTMLElement>) => {
    const rect = ev.currentTarget.getBoundingClientRect();
    ev.currentTarget.style.setProperty("--mx", `${ev.clientX - rect.left}px`);
    ev.currentTarget.style.setProperty("--my", `${ev.clientY - rect.top}px`);
  };

  const handleKeyDown = (ev: React.KeyboardEvent<HTMLElement>) => {
    if (!onClick) return;
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      onClick(tile);
    }
  };

  return (
    <article
      className={clsx(
        "dm-tile",
        interactive && "dm-tile--interactive",
        compact && "dm-tile--compact",
        className
      )}
      style={
        {
          "--dm-tc": palette.color,
          "--dm-ts": palette.soft,
        } as React.CSSProperties
      }
      role={interactive ? "button" : undefined}
      tabIndex={interactive ? 0 : undefined}
      onMouseMove={interactive ? handleMouseMove : undefined}
      onClick={onClick ? () => onClick(tile) : undefined}
      onKeyDown={interactive ? handleKeyDown : undefined}
    >
      <header className="dm-tile-head">
        <div className="dm-tile-head-l">
          <TrackTag track={tile.track} tracks={tracks} visibleKeys={visibleTrackKeys} />
          {tile.timeSpan && <span className="dm-tile-time">{tile.timeSpan}</span>}
        </div>
        {tile.metric && (
          <span className="dm-tile-metric" title={tile.metric}>
            {tile.metric}
          </span>
        )}
      </header>

      <div className="dm-tile-body">
        <h3 className="dm-tile-title">{tile.title}</h3>
        {!compact && tile.summary && <p className="dm-tile-summary">{tile.summary}</p>}
      </div>

      <div className="dm-tile-gfx">
        <MiniGraphic kind={tile.gfx} colorVar={palette.color} />
      </div>

      <footer className="dm-tile-foot">
        <span className="dm-tile-file" title={tile.proofFile || undefined}>
          {tile.proofFile || "—"}
        </span>
        <EvidenceBadge
          count={evidenceCount}
          mode={evidenceMode}
          onClick={onEvidenceClick ? () => onEvidenceClick(tile) : undefined}
        />
      </footer>
    </article>
  );
};
