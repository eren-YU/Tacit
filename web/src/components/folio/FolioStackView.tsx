import React, { useMemo } from "react";
import type {
  BundleManifestSummary,
  FolioDayV2,
  SettingsSectionId,
  SpectrumSegment,
  TrackConfigItem,
} from "../../types/folio";
import { resolveTrackMeta } from "../../types/folio";
import { GlassWorkbenchCard } from "./GlassWorkbenchCard";
import { MiniGraphic } from "./MiniGraphics";

const MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
const WEEKDAYS = ["SUNDAY", "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"];
const WEEKDAYS_ZH = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

export function formatDayHeading(day: string): {
  displayDate: string;
  weekday: string;
  weekdayZh: string;
  shortDate: string;
} {
  const parts = day.split("-").map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) {
    return { displayDate: day, weekday: "", weekdayZh: "", shortDate: day.slice(-5).replace("-", ".") };
  }
  const dt = new Date(parts[0], parts[1] - 1, parts[2]);
  return {
    displayDate: `${MONTHS[dt.getMonth()]} ${String(dt.getDate()).padStart(2, "0")}`,
    weekday: WEEKDAYS[dt.getDay()],
    weekdayZh: WEEKDAYS_ZH[dt.getDay()],
    shortDate: `${String(dt.getMonth() + 1).padStart(2, "0")}.${String(dt.getDate()).padStart(2, "0")}`,
  };
}

export const SpectrumStrip: React.FC<{
  segments: SpectrumSegment[];
  tracks?: TrackConfigItem[];
  compact?: boolean;
}> = ({ segments, tracks, compact = false }) => {
  const bar = segments.map(([s, e, track], i) => {
    const left = ((s / 24) * 100).toFixed(2);
    const width = Math.max(1.8, ((e - s) / 24) * 100).toFixed(2);
    const meta = resolveTrackMeta(track, tracks);
    return (
      <span
        key={`${track}-${i}`}
        className="spectrum-seg"
        style={{ left: `${left}%`, width: `${width}%`, background: meta.color }}
        title={meta.zh}
      />
    );
  });
  if (compact) {
    return <div className="ch-mini-spectrum">{bar}</div>;
  }
  return (
    <div className="spectrum-wrap">
      <div className="spectrum-bar">{bar}</div>
      <div className="spectrum-ticks">
        <span>00:00</span>
        <span>06:00</span>
        <span>12:00</span>
        <span>18:00</span>
        <span>24:00</span>
      </div>
    </div>
  );
};

interface FolioStackViewProps {
  selectedDay: string;
  folios: FolioDayV2[];
  bundles: BundleManifestSummary[];
  tracks: TrackConfigItem[];
  isSpecimen: boolean;
  hidden: boolean;
  hasApiKey: boolean;
  scanning: boolean;
  flippedDay: string | null;
  refreshToken?: string;
  recentActiveDaysCount?: number;
  onSelectDay: (dayStr: string) => void;
  onFlipToGlass: (dayStr: string) => void;
  onFlipToFolio: () => void;
  onOpenChronicle: (day: FolioDayV2, tileId: string | null) => void;
  onOpenSettings: (section?: SettingsSectionId) => void;
  onCompileDay: (day: string, force: boolean) => Promise<FolioDayV2>;
  onRescan14: () => Promise<void> | void;
  onStateChanged: () => Promise<void> | void;
  onToast: (msg: string) => void;
}

export const FolioStackView: React.FC<FolioStackViewProps> = ({
  selectedDay,
  folios,
  bundles,
  tracks,
  isSpecimen,
  hidden,
  hasApiKey,
  scanning,
  flippedDay,
  refreshToken = "",
  recentActiveDaysCount = 0,
  onSelectDay,
  onFlipToGlass,
  onFlipToFolio,
  onOpenChronicle,
  onOpenSettings,
  onCompileDay,
  onRescan14,
  onStateChanged,
  onToast,
}) => {
  const bundleByDay = useMemo(() => {
    const map = new Map<string, BundleManifestSummary>();
    for (const b of bundles) map.set(b.day, b);
    return map;
  }, [bundles]);

  const liveEntries = useMemo(() => {
    if (isSpecimen) return [];
    const folioMap = new Map<string, FolioDayV2>();
    for (const f of folios) folioMap.set(f.id, f);
    const daySet = new Set<string>([...folioMap.keys(), ...bundleByDay.keys()]);
    if (selectedDay && !daySet.has(selectedDay)) {
      daySet.add(selectedDay);
    }
    return [...daySet]
      .sort((a, b) => b.localeCompare(a))
      .map((day) => ({
        day,
        folio: folioMap.get(day) || null,
        bundle: bundleByDay.get(day) || null,
      }));
  }, [isSpecimen, folios, bundleByDay, selectedDay]);

  // Specimen mode: preserve the 5-day editorial sample deck cleanly
  if (isSpecimen) {
    const selectedHasFolio = folios.some((d) => d.id === selectedDay);
    if (!selectedHasFolio) {
      const hd = formatDayHeading(selectedDay);
      return (
        <section className={`stack-view ${hidden ? "hidden-mode" : ""}`} aria-label="休整日空卡片">
          <article className="folio rest-folio" data-depth="0">
            <header className="folio-header">
              <div className="folio-date-group">
                <h1 className="folio-date">{hd.displayDate}</h1>
                <span className="folio-weekday">{`${hd.weekdayZh} · ${selectedDay}`}</span>
                <span className="specimen-ribbon">样刊示例 · 周末留白</span>
              </div>
              <div className="folio-meta">
                <span className="folio-pill">休整日</span>
              </div>
            </header>

            <div className="rest-day-body">
              <span className="rest-eyebrow">REST DAY · 当日留白</span>
              <h2 className="rest-title">当日暂无工作记录 · 休整日</h2>
              <p className="rest-desc">
                当前处于五日样刊示例模式（周一至周五有记录）。你可以点击底部其他工作日查看，或切回实盘画册。
              </p>
            </div>
          </article>
        </section>
      );
    }

    const activeIdx = Math.max(0, folios.findIndex((d) => d.id === selectedDay));
    return (
      <section className={`stack-view ${hidden ? "hidden-mode" : ""}`} aria-label="每日封盘卡片栈">
        {folios.map((day, idx) => (
          <article
            key={day.id}
            className="folio"
            data-idx={idx}
            data-depth={idx - activeIdx}
            onClick={() => {
              if (idx !== activeIdx) onSelectDay(day.id);
            }}
          >
            <header className="folio-header">
              <div className="folio-date-group">
                <h1
                  className="folio-date"
                  title={`打开 ${day.displayDate} 全日深潜纪事`}
                  onClick={(ev) => {
                    if (idx !== activeIdx) return;
                    ev.stopPropagation();
                    onOpenChronicle(day, null);
                  }}
                >
                  {day.displayDate}
                </h1>
                <span className="folio-weekday">{day.weekday}</span>
                <span className="specimen-ribbon">样刊示例 · 非实时编译</span>
                {day.userEdited && <span className="edited-badge">已人工校准</span>}
              </div>
              <div className="folio-meta">
                <span>{day.flowLabel}</span>
                <span className="folio-pill">{day.shippedLabel}</span>
              </div>
            </header>

            <div className="folio-lead-row">
              <p className="folio-lead" title={day.dayThesis}>
                {day.dayThesis}
              </p>
              <button
                type="button"
                className="btn-chronicle"
                onClick={(ev) => {
                  if (idx !== activeIdx) return;
                  ev.stopPropagation();
                  onOpenChronicle(day, null);
                }}
              >
                全日纪事 →
              </button>
            </div>

            <SpectrumStrip segments={day.spectrum} tracks={tracks} />

            <div className="folio-body">
              <div className={`tiles-grid count-${day.tiles.length}`}>
                {day.tiles.map((tile) => {
                  const tm = resolveTrackMeta(tile.track, tracks);
                  return (
                    <button
                      key={tile.id}
                      type="button"
                      className="tile"
                      style={
                        {
                          "--accent-c": tm.color,
                          "--accent-soft": tm.soft,
                          "--tile-glow": tm.soft,
                        } as React.CSSProperties
                      }
                      onMouseMove={(ev) => {
                        const r = ev.currentTarget.getBoundingClientRect();
                        ev.currentTarget.style.setProperty("--mx", `${ev.clientX - r.left}px`);
                        ev.currentTarget.style.setProperty("--my", `${ev.clientY - r.top}px`);
                      }}
                      onClick={(ev) => {
                        ev.stopPropagation();
                        if (idx !== activeIdx) {
                          onSelectDay(day.id);
                          return;
                        }
                        onOpenChronicle(day, tile.id);
                      }}
                    >
                      <div className="tile-top">
                        <span className="track-wrap">
                          <span className="track-tag">
                            <span className="track-dot" />
                            {tm.zh}
                          </span>
                          <span className="tile-time">{tile.timeSpan}</span>
                        </span>
                        <span className="metric-badge">{tile.metric}</span>
                      </div>
                      <div className="tile-copy">
                        <div className="tile-title">{tile.title}</div>
                        <div className="tile-summary">{tile.summary}</div>
                      </div>
                      <div className="tile-graphic">
                        <MiniGraphic kind={tile.gfx} colorVar={tm.color} />
                      </div>
                      <div className="tile-foot">
                        <span className="tile-proof-hint">{tile.proofFile}</span>
                        <span className="tile-enter">深潜章节 →</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          </article>
        ))}
      </section>
    );
  }

  // Live mode: flip-card stack (封盘画册 ⇄ 白盒流水台)
  const activeIdx = Math.max(0, liveEntries.findIndex((e) => e.day === selectedDay));

  return (
    <section className={`stack-view ${hidden ? "hidden-mode" : ""}`} aria-label="每日封盘与白盒流水台">
      {liveEntries.map((entry, idx) => {
        const isActive = idx === activeIdx;
        const day = entry.folio;
        const bundle = entry.bundle;
        const hasNewUpdate = Boolean(
          day && bundle?.bundle_sha256 && bundle.bundle_sha256 !== (day.bundleSha256 || "")
        );
        const showGlass = isActive && (!day || flippedDay === entry.day);

        if (showGlass) {
          return (
            <GlassWorkbenchCard
              key={`glass-${entry.day}`}
              day={entry.day}
              hasCompiledFolio={Boolean(day)}
              compiledFolioSha={day?.bundleSha256}
              hasApiKey={hasApiKey}
              scanning={scanning}
              refreshToken={refreshToken}
              recentActiveDaysCount={recentActiveDaysCount}
              onFlipToFolio={day ? onFlipToFolio : undefined}
              onCompileDay={onCompileDay}
              onRescan14={onRescan14}
              onOpenSettings={onOpenSettings}
              onStateChanged={onStateChanged}
              onToast={onToast}
            />
          );
        }

        if (day) {
          return (
            <article
              key={day.id}
              className="folio"
              data-idx={idx}
              data-depth={idx - activeIdx}
              onClick={() => {
                if (!isActive) onSelectDay(day.id);
              }}
            >
              <header className="folio-header">
                <div className="folio-date-group">
                  <h1
                    className="folio-date"
                    title={`打开 ${day.displayDate} 全日深潜纪事`}
                    onClick={(ev) => {
                      if (!isActive) return;
                      ev.stopPropagation();
                      onOpenChronicle(day, null);
                    }}
                  >
                    {day.displayDate}
                  </h1>
                  <span className="folio-weekday">{day.weekday}</span>
                  {day.userEdited && <span className="edited-badge">已人工校准</span>}
                  {hasNewUpdate && isActive && (
                    <button
                      type="button"
                      className="glass-update-badge"
                      title="检测到新记录或筛选变化，点击打开白盒流水台更新"
                      onClick={(ev) => {
                        ev.stopPropagation();
                        onFlipToGlass(day.id);
                      }}
                    >
                      <span className="glass-update-dot" />
                      +新记录 · 可更新
                    </button>
                  )}
                </div>
                <div className="folio-meta" style={{ flexWrap: "wrap", justifyContent: "flex-end" }}>
                  <span>{day.flowLabel}</span>
                  <span className="folio-pill">{day.shippedLabel}</span>
                  {isActive && (
                    <button
                      type="button"
                      className="glass-flip-btn"
                      onClick={(ev) => {
                        ev.stopPropagation();
                        onFlipToGlass(day.id);
                      }}
                    >
                      白盒流水台
                    </button>
                  )}
                </div>
              </header>

              <div className="folio-lead-row">
                <p className="folio-lead" title={day.dayThesis}>
                  {day.dayThesis}
                </p>
                <button
                  type="button"
                  className="btn-chronicle"
                  onClick={(ev) => {
                    if (!isActive) return;
                    ev.stopPropagation();
                    onOpenChronicle(day, null);
                  }}
                >
                  全日纪事 →
                </button>
              </div>

              <SpectrumStrip segments={day.spectrum} tracks={tracks} />

              <div className="folio-body">
                <div className={`tiles-grid count-${day.tiles.length}`}>
                  {day.tiles.map((tile) => {
                    const tm = resolveTrackMeta(tile.track, tracks);
                    return (
                      <button
                        key={tile.id}
                        type="button"
                        className="tile"
                        style={
                          {
                            "--accent-c": tm.color,
                            "--accent-soft": tm.soft,
                            "--tile-glow": tm.soft,
                          } as React.CSSProperties
                        }
                        onMouseMove={(ev) => {
                          const r = ev.currentTarget.getBoundingClientRect();
                          ev.currentTarget.style.setProperty("--mx", `${ev.clientX - r.left}px`);
                          ev.currentTarget.style.setProperty("--my", `${ev.clientY - r.top}px`);
                        }}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          if (!isActive) {
                            onSelectDay(day.id);
                            return;
                          }
                          onOpenChronicle(day, tile.id);
                        }}
                      >
                        <div className="tile-top">
                          <span className="track-wrap">
                            <span className="track-tag">
                              <span className="track-dot" />
                              {tm.zh}
                            </span>
                            <span className="tile-time">{tile.timeSpan}</span>
                          </span>
                          <span className="metric-badge">{tile.metric}</span>
                        </div>
                        <div className="tile-copy">
                          <div className="tile-title">{tile.title}</div>
                          <div className="tile-summary">{tile.summary}</div>
                        </div>
                        <div className="tile-graphic">
                          <MiniGraphic kind={tile.gfx} colorVar={tm.color} />
                        </div>
                        <div className="tile-foot">
                          <span className="tile-proof-hint">{tile.proofFile}</span>
                          <span className="tile-enter">深潜章节 →</span>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            </article>
          );
        }

        // Uncompiled back-card spine in the Z-stack
        const hd = formatDayHeading(entry.day);
        return (
          <article
            key={`raw-spine-${entry.day}`}
            className="folio"
            data-idx={idx}
            data-depth={idx - activeIdx}
            onClick={() => onSelectDay(entry.day)}
          >
            <header className="folio-header">
              <div className="folio-date-group">
                <h1 className="folio-date">{hd.displayDate}</h1>
                <span className="folio-weekday">{hd.weekday}</span>
                <span className="glass-mode-pill">白盒待编译</span>
              </div>
              <div className="folio-meta">
                <span className="folio-pill">{`${bundle?.total_clean_events ?? 0} 条记录`}</span>
              </div>
            </header>
          </article>
        );
      })}
    </section>
  );
};
