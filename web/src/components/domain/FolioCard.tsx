import React, { useMemo } from "react";
import clsx from "clsx";
import type { FolioDayV2, FolioTileV2, LedgerState, TrackConfigItem } from "../../types/api";
import { SpectrumStrip } from "./SpectrumStrip";
import { StatusBadge } from "./StatusBadge";
import { Tile } from "./Tile";

export interface FolioCardProps {
  folio: FolioDayV2;
  tracks?: readonly TrackConfigItem[];
  compact?: boolean;
  isDemo?: boolean;
  ledgerState?: LedgerState | string;
  hasNewRaw?: boolean;
  verifyFailed?: boolean;
  onOpenDetail?: (folio: FolioDayV2) => void;
  onOpenRaw?: (folio: FolioDayV2) => void;
  onTileClick?: (folio: FolioDayV2, tile: FolioTileV2) => void;
  onEvidenceClick?: (folio: FolioDayV2, tile: FolioTileV2) => void;
  className?: string;
}

export const FolioCard: React.FC<FolioCardProps> = ({
  folio,
  tracks,
  compact = false,
  isDemo = false,
  ledgerState,
  hasNewRaw = false,
  verifyFailed = false,
  onOpenDetail,
  onOpenRaw,
  onTileClick,
  onEvidenceClick,
  className,
}) => {
  const effectiveState = ledgerState ?? folio.ledgerState;

  const visibleTrackKeys = useMemo(() => {
    const set = new Set<string>();
    for (const seg of folio.spectrum) set.add(seg[2]);
    for (const tile of folio.tiles) set.add(tile.track);
    return Array.from(set);
  }, [folio.spectrum, folio.tiles]);

  return (
    <section
      className={clsx("dm-folio", compact && "dm-folio--compact", className)}
      aria-label={`${folio.displayDate} 封盘画册`}
    >
      <header className="dm-folio-head">
        <div className="dm-folio-date-grp">
          <h2 className="dm-folio-date">{folio.displayDate}</h2>
          {folio.weekday && <span className="dm-folio-weekday">{folio.weekday}</span>}
          {isDemo && <span className="dm-chip dm-chip--demo">样刊示例</span>}
          {folio.userEdited && <span className="dm-chip dm-chip--edited">已人工校准</span>}
          {verifyFailed ? (
            <StatusBadge status="verify_failed" />
          ) : effectiveState ? (
            <StatusBadge status={effectiveState} />
          ) : null}
          {hasNewRaw && <StatusBadge status="new_raw" />}
        </div>

        <div className="dm-folio-meta">
          {folio.flowLabel && <span>{folio.flowLabel}</span>}
          {folio.shippedLabel && <span className="dm-chip">{folio.shippedLabel}</span>}
        </div>
      </header>

      <div className="dm-folio-lead-row">
        <p className="dm-folio-lead" title={folio.dayThesis}>
          {folio.dayThesis || folio.headline}
        </p>
        {(onOpenRaw || onOpenDetail) && (
          <div className="dm-folio-actions">
            {onOpenRaw && (
              <button
                type="button"
                className="dm-folio-btn"
                onClick={() => onOpenRaw(folio)}
              >
                原始流水
              </button>
            )}
            {onOpenDetail && (
              <button
                type="button"
                className="dm-folio-btn dm-folio-btn--primary"
                onClick={() => onOpenDetail(folio)}
              >
                全日纪事 →
              </button>
            )}
          </div>
        )}
      </div>

      <SpectrumStrip segments={folio.spectrum} tracks={tracks} compact={compact} />

      <div
        className={clsx(
          "dm-tiles-grid",
          folio.tiles.length === 3 && "dm-tiles-grid--3"
        )}
      >
        {folio.tiles.map((tile) => {
          const hasEvidenceIds = (tile.evidenceIds?.length ?? 0) > 0;
          const fallbackMode = hasEvidenceIds
            ? undefined
            : folio.userEdited
            ? "manual"
            : "none";
          return (
            <Tile
              key={tile.id}
              tile={tile}
              tracks={tracks}
              visibleTrackKeys={visibleTrackKeys}
              compact={compact}
              evidenceMode={fallbackMode}
              onClick={onTileClick ? (t) => onTileClick(folio, t) : undefined}
              onEvidenceClick={onEvidenceClick ? (t) => onEvidenceClick(folio, t) : undefined}
            />
          );
        })}
      </div>
    </section>
  );
};
