import React, { useMemo, useState } from "react";
import { buildWeekSlots, formatWeekRangeLabel } from "../../lib/markdownExport";
import type { FolioDayV2, FolioTileV2, TrackConfigItem } from "../../types/folio";
import { resolveTrackMeta } from "../../types/folio";

interface CampaignRiverViewProps {
  weekMonday: string;
  weekFolios: FolioDayV2[];
  tracks: TrackConfigItem[];
  active: boolean;
  onSelectTile: (day: FolioDayV2, tileId: string) => void;
}

interface ResolvedLane {
  key: string;
  label: string;
  zh: string;
  color: string;
  y: number;
}

export const CampaignRiverView: React.FC<CampaignRiverViewProps> = ({
  weekMonday,
  weekFolios,
  tracks,
  active,
  onSelectTile,
}) => {
  const [hover, setHover] = useState<{ day: FolioDayV2; tile: FolioTileV2; x: number; y: number } | null>(null);

  const slots = useMemo(() => buildWeekSlots(weekMonday), [weekMonday]);
  const folioByDay = useMemo(() => {
    const map = new Map<string, FolioDayV2>();
    weekFolios.forEach((d) => map.set(d.id, d));
    return map;
  }, [weekFolios]);

  // Fixed 7 Monday..Sunday X positions inside viewBox 0..1040
  const xs = useMemo(() => slots.map((_, i) => Math.round(196 + (i / 6) * 780)), [slots]);

  // Build Y lanes dynamically from user's tracks + any extra/legacy track keys used in this week
  const activeLanes = useMemo<ResolvedLane[]>(() => {
    const orderedKeys: string[] = [];
    const seen = new Set<string>();
    const addKey = (raw: string) => {
      const k = (raw || "ENGINEERING").trim().toUpperCase();
      if (!seen.has(k)) {
        seen.add(k);
        orderedKeys.push(k);
      }
    };

    tracks.forEach((t) => addKey(t.key));
    weekFolios.forEach((d) => d.tiles.forEach((t) => addKey(t.track)));

    // Keep lanes that are either configured non-ENGINEERING tracks or actually used this week
    const usedKeys = new Set<string>();
    weekFolios.forEach((d) => d.tiles.forEach((t) => usedKeys.add((t.track || "ENGINEERING").toUpperCase())));

    const visibleKeys = orderedKeys.filter((k) => {
      if (usedKeys.has(k)) return true;
      if (k === "ENGINEERING") return orderedKeys.length <= 1;
      return tracks.some((t) => t.key.toUpperCase() === k);
    });

    const list = visibleKeys.length > 0 ? visibleKeys : ["ENGINEERING"];
    const n = list.length;
    const topY = n <= 3 ? 112 : 84;
    const bottomY = n <= 3 ? 344 : 386;

    return list.map((key, idx) => {
      const meta = resolveTrackMeta(key, tracks);
      const y = n === 1 ? Math.round((topY + bottomY) / 2) : Math.round(topY + (idx / (n - 1)) * (bottomY - topY));
      return {
        key: meta.key.toUpperCase(),
        label: meta.label,
        zh: meta.zh,
        color: meta.color,
        y,
      };
    });
  }, [tracks, weekFolios]);

  const { nodes, paths } = useMemo(() => {
    const nodeList: { day: FolioDayV2; lane: ResolvedLane; tile: FolioTileV2; cx: number; cy: number }[] = [];
    const bounds: Record<string, { x: number; y: number }[]> = {};
    const laneByKey = new Map(activeLanes.map((l) => [l.key, l]));

    slots.forEach((slot, di) => {
      const day = folioByDay.get(slot.day);
      if (!day) return;

      // Group tiles by normalized track key within this day
      const tilesByLane = new Map<string, FolioTileV2[]>();
      day.tiles.forEach((t) => {
        const k = (t.track || "ENGINEERING").trim().toUpperCase();
        const arr = tilesByLane.get(k) || [];
        arr.push(t);
        tilesByLane.set(k, arr);
      });

      for (const [laneKey, hits] of tilesByLane.entries()) {
        const lane = laneByKey.get(laneKey);
        if (!lane) continue;
        hits.forEach((tile, hi) => {
          const offset = hits.length > 1 ? (hi - (hits.length - 1) / 2) * 28 : 0;
          const cx = xs[di] + offset;
          const cy = lane.y + (hits.length > 1 ? (hi % 2 === 0 ? -4 : 4) : 0);
          nodeList.push({ day, lane, tile, cx, cy });
          (bounds[lane.key] ||= []).push({ x: cx, y: cy });
        });
      }
    });

    const pathList = activeLanes
      .map((lane) => {
        const pts = (bounds[lane.key] || []).sort((a, b) => a.x - b.x);
        if (pts.length < 2) return null;
        const dPath = pts.reduce((acc, p, i) => {
          if (i === 0) return `M ${p.x} ${p.y}`;
          const prev = pts[i - 1];
          const mx = (prev.x + p.x) / 2;
          return `${acc} C ${mx} ${prev.y}, ${mx} ${p.y}, ${p.x} ${p.y}`;
        }, "");
        return { key: lane.key, color: lane.color, dPath };
      })
      .filter(Boolean) as { key: string; color: string; dPath: string }[];

    return { nodes: nodeList, paths: pathList };
  }, [slots, folioByDay, activeLanes, xs]);

  const rangeLabel = formatWeekRangeLabel(weekMonday);
  const hoverMeta = hover ? resolveTrackMeta(hover.tile.track, tracks) : null;

  return (
    <>
      <section className={`river-view ${active ? "active-mode" : ""}`} aria-label="自然周七日战役画卷">
        <div className="river-header">
          <div>
            <div
              style={{
                fontFamily: "var(--font-mono)",
                fontSize: 10.5,
                letterSpacing: "0.14em",
                color: "var(--ink-3)",
                textTransform: "uppercase",
                marginBottom: 8,
              }}
            >
              {`自然周画卷 · ${rangeLabel}`}
            </div>
            <h2 className="river-title">
              {`本周 ${weekFolios.length} / 7 日推进轨迹`}
            </h2>
          </div>
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              justifyContent: "flex-end",
              gap: 12,
              fontFamily: "var(--font-mono)",
              fontSize: 11,
              color: "var(--ink-2)",
            }}
          >
            {activeLanes.map((l) => (
              <span key={l.key}>
                <b style={{ color: l.color }}>●</b> {l.zh}
              </span>
            ))}
          </div>
        </div>

        <div className="river-canvas">
          <svg viewBox="0 0 1040 448" preserveAspectRatio="xMidYMid meet">
            {/* Fixed Monday..Sunday columns */}
            {slots.map((slot, di) => {
              const hasDay = folioByDay.has(slot.day);
              return (
                <g key={slot.day}>
                  <line
                    x1={xs[di]}
                    y1="38"
                    x2={xs[di]}
                    y2="428"
                    stroke="var(--line)"
                    strokeDasharray={hasDay ? "3 4" : "2 7"}
                    opacity={hasDay ? 1 : 0.5}
                  />
                  <text
                    x={xs[di]}
                    y="18"
                    textAnchor="middle"
                    fill={hasDay ? "var(--ink)" : "var(--ink-3)"}
                    fontFamily="var(--font-mono)"
                    fontSize="11"
                    fontWeight={hasDay ? "600" : "400"}
                    opacity={hasDay ? 1 : 0.65}
                  >
                    {`${slot.weekdayZh} ${slot.shortDate}`}
                  </text>
                </g>
              );
            })}

            {/* Dynamic track lanes */}
            {activeLanes.map((l) => (
              <g key={l.key}>
                <line x1="142" y1={l.y} x2="1008" y2={l.y} stroke="var(--line)" opacity="0.28" />
                <text x="16" y={l.y + 4} fill="var(--ink)" fontFamily="var(--font-sans)" fontSize="12.5" fontWeight="600">
                  {l.zh}
                </text>
                <text x="16" y={l.y + 19} fill="var(--ink-3)" fontFamily="var(--font-mono)" fontSize="9.5">
                  {l.label}
                </text>
              </g>
            ))}

            {/* Connecting Bezier streams */}
            {paths.map((p) => (
              <g key={p.key}>
                <path d={p.dPath} stroke={p.color} strokeWidth="18" strokeLinecap="round" opacity="0.09" fill="none" />
                <path d={p.dPath} stroke={p.color} strokeWidth="2.4" strokeLinecap="round" fill="none" opacity="0.9" />
              </g>
            ))}

            {/* Nodes */}
            {nodes.map(({ day, lane, tile, cx, cy }) => {
              const color = lane.color;
              const hitsInLane = day.tiles.filter(
                (t) => (t.track || "ENGINEERING").trim().toUpperCase() === lane.key
              );
              const shortLbl = hitsInLane.length === 1 ? tile.title.slice(0, 7) : tile.metric.slice(0, 7);
              return (
                <g
                  key={`${day.id}-${tile.id}`}
                  className="river-node"
                  onMouseEnter={(ev) => setHover({ day, tile, x: ev.clientX, y: ev.clientY })}
                  onMouseMove={(ev) => setHover({ day, tile, x: ev.clientX, y: ev.clientY })}
                  onMouseLeave={() => setHover(null)}
                  onClick={() => {
                    setHover(null);
                    onSelectTile(day, tile.id);
                  }}
                >
                  <circle cx={cx} cy={cy} r="13" fill={color} opacity="0.16" />
                  <circle className="core" cx={cx} cy={cy} r="6.5" fill="var(--card)" stroke={color} strokeWidth="2.4" />
                  {shortLbl && (
                    <text
                      x={cx}
                      y={cy + 24}
                      textAnchor="middle"
                      fill="var(--ink-3)"
                      fontFamily="var(--font-mono)"
                      fontSize="9.5"
                    >
                      {shortLbl}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>

          {weekFolios.length === 0 && (
            <div className="river-empty-overlay">
              <p className="raw-cta-desc">本周暂无已编译日报。可点击底部箭头切换其他周，或回到日栈视角触发扫描与编译。</p>
            </div>
          )}
        </div>
      </section>

      <div
        className={`river-tooltip ${hover ? "show" : ""}`}
        style={hover ? { left: hover.x + 14, top: hover.y - 12 } : undefined}
      >
        {hover && hoverMeta && (
          <>
            <div style={{ fontFamily: "var(--font-mono)", fontSize: 10, color: hoverMeta.color, marginBottom: 4 }}>
              {`${hover.day.shortDate} · ${hoverMeta.zh} · ${hover.tile.metric}`}
            </div>
            <div style={{ fontFamily: "var(--font-serif)", fontSize: 16 }}>{hover.tile.title}</div>
            <div style={{ fontSize: 11, color: "var(--ink-3)", marginTop: 4 }}>点击进入深潜章节 →</div>
          </>
        )}
      </div>
    </>
  );
};
