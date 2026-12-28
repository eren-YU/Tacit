import React from "react";
import type {
  BundleManifestSummary,
  FolioDayV2,
  SettingsSectionId,
  SpectrumSegment,
  TrackConfigItem,
} from "../../types/folio";
import { resolveTrackMeta } from "../../types/folio";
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
  hasAnyLiveData: boolean;
  isSpecimen: boolean;
  hidden: boolean;
  hasApiKey: boolean;
  compiling: boolean;
  scanning: boolean;
  onSelectDay: (dayStr: string) => void;
  onOpenChronicle: (day: FolioDayV2, tileId: string | null) => void;
  onOpenSettings: (section?: SettingsSectionId) => void;
  onCompileDay: (day: string) => void;
  onRescan14: () => void;
  onSwitchSpecimen: () => void;
}

export const FolioStackView: React.FC<FolioStackViewProps> = ({
  selectedDay,
  folios,
  bundles,
  tracks,
  hasAnyLiveData,
  isSpecimen,
  hidden,
  hasApiKey,
  compiling,
  scanning,
  onSelectDay,
  onOpenChronicle,
  onOpenSettings,
  onCompileDay,
  onRescan14,
  onSwitchSpecimen,
}) => {
  const showCompiled = isSpecimen || folios.length > 0;
  const selectedHasFolio = folios.some((d) => d.id === selectedDay);
  const selectedHasBundle = bundles.some((b) => b.day === selectedDay);
  const isRestDay = !selectedHasFolio && (isSpecimen || !selectedHasBundle);

  // Completely empty first-run state in live mode (no folios and no bundles anywhere yet)
  if (!isSpecimen && !hasAnyLiveData) {
    return (
      <section className={`stack-view ${hidden ? "hidden-mode" : ""}`} aria-label="原料基座空状态">
        <article className="folio" data-depth="0">
          <div className="raw-empty">
            <div className="track-tag" style={{ ["--accent-c" as string]: "var(--c-pass)" }}>
              <span className="track-dot" />
              LOCAL SUBSTRATE · ~/.tacit/
            </div>
            <h1 className="folio-date" style={{ fontSize: 34 }}>
              尚未扫到本机工作记录
            </h1>
            <p className="raw-cta-desc" style={{ maxWidth: 460 }}>
              Tacit 以只读方式自动发现你的本地项目仓库与工作证据，静默过滤无关噪音。点击下方按钮开始扫描，或打开设置确认扫描目录。
            </p>
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap", justifyContent: "center" }}>
              <button type="button" className="btn-action solid" disabled={scanning} onClick={onRescan14}>
                {scanning ? "正在扫描近 14 天…" : "重新扫描近 14 天本地记录"}
              </button>
              <button type="button" className="btn-action" onClick={() => onOpenSettings("sources")}>
                打开设置检查目录
              </button>
              <button type="button" className="btn-action" onClick={onSwitchSpecimen}>
                预览五日样刊示例
              </button>
            </div>
          </div>
        </article>
      </section>
    );
  }

  // Selected a past/today empty rest day inside the active natural week
  if (isRestDay) {
    const hd = formatDayHeading(selectedDay);
    return (
      <section className={`stack-view ${hidden ? "hidden-mode" : ""}`} aria-label="休整日空卡片">
        <article className="folio rest-folio" data-depth="0">
          <header className="folio-header">
            <div className="folio-date-group">
              <h1 className="folio-date">{hd.displayDate}</h1>
              <span className="folio-weekday">{`${hd.weekdayZh} · ${selectedDay}`}</span>
              {isSpecimen && <span className="specimen-ribbon">样刊示例 · 周末留白</span>}
            </div>
            <div className="folio-meta">
              <span className="folio-pill">休整日</span>
            </div>
          </header>

          <div className="rest-day-body">
            <span className="rest-eyebrow">REST DAY · 当日留白</span>
            <h2 className="rest-title">当日暂无工作记录 · 休整日</h2>
            <p className="rest-desc">
              {isSpecimen
                ? "当前处于五日样刊示例模式（周一至周五有记录）。你可以点击底部其他工作日查看，或切回实盘画册。"
                : "这一天没有扫描到提交记录、运行证据或工作日志。如果当天确实有工作尚未收录，可以补扫近 14 天或检查扫描目录。"}
            </p>
            {!isSpecimen && (
              <div className="rest-actions">
                <button type="button" className="btn-action solid" disabled={scanning} onClick={onRescan14}>
                  {scanning ? "正在补扫本地记录…" : "重新扫描近 14 天本地记录"}
                </button>
                <button type="button" className="btn-action" onClick={() => onOpenSettings("sources")}>
                  打开设置检查目录
                </button>
              </div>
            )}
          </div>
        </article>
      </section>
    );
  }

  const activeIdx = showCompiled
    ? Math.max(0, folios.findIndex((d) => d.id === selectedDay))
    : Math.max(0, bundles.findIndex((b) => b.day === selectedDay));

  return (
    <section className={`stack-view ${hidden ? "hidden-mode" : ""}`} aria-label="每日封盘卡片栈">
      {showCompiled
        ? folios.map((day, idx) => (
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
                  {isSpecimen && <span className="specimen-ribbon">样刊示例 · 非实时编译</span>}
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
          ))
        : bundles.map((b, idx) => {
            const hd = formatDayHeading(b.day);
            const flowH = Math.floor((b.flow_minutes || 0) / 60);
            const flowM = String((b.flow_minutes || 0) % 60).padStart(2, "0");
            const fs = b.filtered_stats || {};
            const sourceChips = Object.entries(b.sources || {}).slice(0, 6);
            return (
              <article
                key={b.day}
                className="folio"
                data-idx={idx}
                data-depth={idx - activeIdx}
                onClick={() => {
                  if (idx !== activeIdx) onSelectDay(b.day);
                }}
              >
                <header className="folio-header">
                  <div className="folio-date-group">
                    <h1 className="folio-date">{hd.displayDate}</h1>
                    <span className="folio-weekday">{hd.weekday}</span>
                    <span className="specimen-ribbon">原料已就绪 · 待编译</span>
                  </div>
                  <div className="folio-meta">
                    <span>{`FLOW ${flowH}h ${flowM}m`}</span>
                    <span className="folio-pill">{`${b.total_clean_events} 条净记录`}</span>
                  </div>
                </header>

                <div className="folio-lead-row">
                  <p className="folio-lead">
                    已冻结 ~/.tacit/bundles/{b.day}/（SHA {b.bundle_sha256.slice(0, 10)}），配置模型后即可编译为正式日报。
                  </p>
                  <button
                    type="button"
                    className="btn-chronicle"
                    onClick={(ev) => {
                      ev.stopPropagation();
                      onOpenSettings("sources");
                    }}
                  >
                    检查扫描源 →
                  </button>
                </div>

                <SpectrumStrip segments={b.spectrum} tracks={tracks} />

                <div className="raw-card-body">
                  <div className="raw-panel">
                    <div className="raw-tier-grid">
                      <div className="raw-tier-box">
                        <div className="raw-tier-num" style={{ color: "var(--c-pass)" }}>
                          {b.tier_a_count}
                        </div>
                        <div className="raw-tier-lbl">物理铁证</div>
                      </div>
                      <div className="raw-tier-box">
                        <div className="raw-tier-num" style={{ color: "var(--c-multi)" }}>
                          {b.tier_b_count}
                        </div>
                        <div className="raw-tier-lbl">决策折点</div>
                      </div>
                      <div className="raw-tier-box">
                        <div className="raw-tier-num" style={{ color: "var(--c-3d)" }}>
                          {b.tier_c_count}
                        </div>
                        <div className="raw-tier-lbl">待收口线索</div>
                      </div>
                    </div>

                    <div>
                      <div className="field-label" style={{ marginBottom: 7 }}>
                        自动发现活跃项目
                      </div>
                      <div className="raw-chip-row">
                        {(b.projects.length ? b.projects : ["暂无关联项目"]).map((p) => (
                          <span key={p} className="raw-chip">
                            {p}
                          </span>
                        ))}
                      </div>
                    </div>

                    <div className="raw-filter-line">
                      来源：{sourceChips.map(([k, v]) => `${k}(${v})`).join(" · ") || "无"}
                      <br />
                      已静默过滤：自研/定时 {fs.self_or_cron ?? 0} · 个人事项 {fs.non_work_personal ?? 0} · 琐碎噪声{" "}
                      {fs.ephemeral_noise ?? 0}
                    </div>
                  </div>

                  <div className="raw-panel cta-panel">
                    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                      <span className="track-tag" style={{ ["--accent-c" as string]: "var(--c-3d)" }}>
                        <span className="track-dot" />
                        AI 编译待启动
                      </span>
                      <h2 className="raw-cta-heading">配置大模型密钥，将当日原料整理为可读日报</h2>
                      <p className="raw-cta-desc">
                        在设置页填入 Gemini / DeepSeek / OpenAI 密钥，Tacit 会严格基于已冻结的脱敏证据生成日报摘要、因果脉络与经验定律。
                      </p>
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                      <button
                        type="button"
                        className="btn-action solid"
                        disabled={compiling}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          if (hasApiKey) onCompileDay(b.day);
                          else onOpenSettings("gateway");
                        }}
                      >
                        {compiling ? "正在调用模型编译…" : hasApiKey ? `立即编译 ${b.day} →` : "前往设置配置密钥 →"}
                      </button>
                      <button
                        type="button"
                        className="btn-action"
                        onClick={(ev) => {
                          ev.stopPropagation();
                          onSwitchSpecimen();
                        }}
                      >
                        先看看五日样刊示例
                      </button>
                    </div>
                  </div>
                </div>
              </article>
            );
          })}
    </section>
  );
};
