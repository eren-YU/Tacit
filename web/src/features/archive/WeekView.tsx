import React, { useMemo } from "react";
import clsx from "clsx";
import type {
  BundleManifestSummary,
  FolioDayV2,
  FolioTileV2,
  TrackConfigItem,
} from "../../types/api";
import { SpectrumStrip } from "../../components/domain";
import { Button } from "../../components/ui";
import { formatDayZh, formatShortDay } from "../../lib/dates";
import { buildTrackColorMap } from "../../lib/trackColors";
import { t } from "../../copy";

export interface WeekViewProps {
  weekDays: string[];
  foliosByDay: Map<string, FolioDayV2>;
  bundlesByDay: Map<string, BundleManifestSummary>;
  tracks?: readonly TrackConfigItem[];
  onOpenDay: (day: string, tileId?: string) => void;
}

const WEEKDAY_SHORT = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"] as const;

function normalizeTrackKey(key: string): string {
  return (key || "ENGINEERING").trim().toUpperCase() || "ENGINEERING";
}

function getTrackLabel(key: string, tracks?: readonly TrackConfigItem[]): string {
  const norm = normalizeTrackKey(key);
  const found = tracks?.find((item) => normalizeTrackKey(item.key) === norm);
  return found?.zh || found?.label || key || "通用工程";
}

function parseStartMinutes(timeSpan: string | undefined): number | null {
  if (!timeSpan) return null;
  const match = /(\d{1,2}):(\d{2})/.exec(timeSpan);
  if (!match) return null;
  return Number(match[1]) * 60 + Number(match[2]);
}

function markCollidingMetrics(tiles: readonly FolioTileV2[]): Set<string> {
  const hidden = new Set<string>();
  const shown: Array<{ mins: number | null; textLen: number }> = [];
  for (const tile of tiles) {
    if (!tile.metric) continue;
    const mins = parseStartMinutes(tile.timeSpan);
    const textLen = Array.from(tile.metric).length;
    const collides = shown.some((prev) => {
      if (prev.mins === null || mins === null) return true;
      return Math.abs(prev.mins - mins) < 90 || (prev.textLen > 10 && textLen > 10);
    });
    if (collides) {
      hidden.add(tile.id);
    } else {
      shown.push({ mins, textLen });
    }
  }
  return hidden;
}

export const WeekView: React.FC<WeekViewProps> = ({
  weekDays,
  foliosByDay,
  bundlesByDay,
  tracks,
  onOpenDay,
}) => {
  const { activeDays, presentTracks, colorMap } = useMemo(() => {
    const active: string[] = [];
    const trackOrder: string[] = [];
    const seen = new Set<string>();
    const addTrack = (raw: string) => {
      const norm = normalizeTrackKey(raw);
      if (!seen.has(norm)) {
        seen.add(norm);
        trackOrder.push(norm);
      }
    };

    for (const day of weekDays) {
      const folio = foliosByDay.get(day);
      const bundle = bundlesByDay.get(day);
      const hasRaw = Boolean(bundle && bundle.total_clean_events > 0);
      if (folio || hasRaw) {
        active.push(day);
      }
      if (folio) {
        for (const tile of folio.tiles) addTrack(tile.track);
        for (const seg of folio.spectrum) addTrack(seg[2]);
      } else if (bundle) {
        for (const seg of bundle.spectrum) addTrack(seg[2]);
      }
    }

    return {
      activeDays: active,
      presentTracks: trackOrder,
      colorMap: buildTrackColorMap(trackOrder, tracks),
    };
  }, [weekDays, foliosByDay, bundlesByDay, tracks]);

  // Sparse layout when fewer than 3 active days — avoids an empty 49-cell grid.
  if (activeDays.length < 3) {
    return (
      <section className="ar-sparse" aria-label={t("archive.weekView")}>
        <p className="ar-sparse-banner">本周刚开始，已有 {activeDays.length} 天记录</p>
        {activeDays.length === 0 ? (
          <p className="ar-empty-sub">{t("archive.emptyWeek")}</p>
        ) : (
          activeDays.map((day) => {
            const folio = foliosByDay.get(day);
            const bundle = bundlesByDay.get(day);
            const tiles = folio?.tiles ?? [];
            const hiddenMetrics = markCollidingMetrics(tiles);
            return (
              <article key={day} className="ar-sparse-row">
                <div className="ar-sparse-top">
                  <strong>{formatDayZh(day)}</strong>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => onOpenDay(day)}
                  >
                    {t("archive.details")}
                  </Button>
                </div>
                {folio?.spectrum && folio.spectrum.length > 0 ? (
                  <SpectrumStrip segments={folio.spectrum} tracks={tracks} compact />
                ) : bundle?.spectrum && bundle.spectrum.length > 0 ? (
                  <SpectrumStrip segments={bundle.spectrum} tracks={tracks} compact />
                ) : null}
                {tiles.length > 0 ? (
                  <div className="ar-sparse-nodes">
                    {tiles.map((tile) => {
                      const pair = colorMap[normalizeTrackKey(tile.track)];
                      const hideMetric = hiddenMetrics.has(tile.id);
                      const fullTitle = `${tile.title}${tile.metric ? ` · ${tile.metric}` : ""}`;
                      return (
                        <button
                          key={tile.id}
                          type="button"
                          className="ar-week-node"
                          style={
                            {
                              "--tc": pair?.color ?? "var(--accent)",
                              "--ts": pair?.soft ?? "var(--accent-soft)",
                            } as React.CSSProperties
                          }
                          title={fullTitle}
                          onClick={() => onOpenDay(day, tile.id)}
                        >
                          <span className="ar-week-node-title">{tile.title}</span>
                          {tile.metric && (
                            <span
                              className={clsx(
                                "ar-week-metric",
                                hideMetric && "ar-week-metric--collides"
                              )}
                            >
                              {tile.metric}
                            </span>
                          )}
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <span className="ar-empty-sub">
                    {bundle ? `${bundle.total_clean_events} 条原料 · ${t("archive.dayUncompiled")}` : "这天没有记录"}
                  </span>
                )}
              </article>
            );
          })
        )}
      </section>
    );
  }

  const trackRows = presentTracks.length > 0 ? presentTracks : ["ENGINEERING"];

  return (
    <section className="ar-week" aria-label={t("archive.weekView")}>
      {presentTracks.length > 0 && (
        <div className="ar-week-legend" aria-label="本周出现分类">
          {presentTracks.map((trk) => {
            const pair = colorMap[trk];
            return (
              <span
                key={trk}
                className="dm-track"
                style={
                  {
                    "--dm-tc": pair?.color ?? "var(--ink-2)",
                    "--dm-ts": pair?.soft ?? "var(--surface-2)",
                  } as React.CSSProperties
                }
              >
                <span className="dm-track-dot" aria-hidden="true" />
                <span>{getTrackLabel(trk, tracks)}</span>
              </span>
            );
          })}
        </div>
      )}

      <div className="ar-week-scroll">
        <div className="ar-week-grid">
          <div className="ar-week-track-cell">分类 / 日期</div>
          {weekDays.map((day, idx) => (
            <button
              key={day}
              type="button"
              className="ar-week-head-cell"
              onClick={() => onOpenDay(day)}
              title={formatDayZh(day)}
            >
              <span>{WEEKDAY_SHORT[idx] ?? ""}</span>
              <strong>{formatShortDay(day)}</strong>
            </button>
          ))}

          {trackRows.map((trk) => {
            const pair = colorMap[trk];
            return (
              <React.Fragment key={trk}>
                <div className="ar-week-track-cell" title={getTrackLabel(trk, tracks)}>
                  <span
                    className="ar-week-dot"
                    style={{ backgroundColor: pair?.color ?? "var(--ink-3)" }}
                    aria-hidden="true"
                  />
                  <span className="ar-week-node-title">{getTrackLabel(trk, tracks)}</span>
                </div>
                {weekDays.map((day) => {
                  const folio = foliosByDay.get(day);
                  const cellTiles =
                    folio?.tiles.filter((tile) => normalizeTrackKey(tile.track) === trk) ?? [];
                  const hiddenMetrics = markCollidingMetrics(cellTiles);
                  return (
                    <div key={`${trk}-${day}`} className="ar-week-cell">
                      {cellTiles.map((tile) => {
                        const fullTitle = `${tile.title}${tile.metric ? ` · ${tile.metric}` : ""}`;
                        const hideMetric = hiddenMetrics.has(tile.id);
                        return (
                          <button
                            key={tile.id}
                            type="button"
                            className="ar-week-node"
                            style={
                              {
                                "--tc": pair?.color ?? "var(--accent)",
                                "--ts": pair?.soft ?? "var(--accent-soft)",
                              } as React.CSSProperties
                            }
                            title={fullTitle}
                            onClick={() => onOpenDay(day, tile.id)}
                          >
                            <span className="ar-week-node-title">{tile.title}</span>
                            {tile.metric && (
                              <span
                                className={clsx(
                                  "ar-week-metric",
                                  hideMetric && "ar-week-metric--collides"
                                )}
                              >
                                {tile.metric}
                              </span>
                            )}
                          </button>
                        );
                      })}
                    </div>
                  );
                })}
              </React.Fragment>
            );
          })}
        </div>
      </div>
    </section>
  );
};
