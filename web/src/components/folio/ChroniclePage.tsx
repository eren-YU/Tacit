import React, { useEffect, useRef, useState } from "react";
import { folioApi } from "../../lib/folioApi";
import { buildDayMarkdown, downloadMarkdownFile } from "../../lib/markdownExport";
import type { FolioDayV2, FolioTileV2, TrackConfigItem } from "../../types/folio";
import { resolveTrackMeta } from "../../types/folio";
import { MiniGraphic } from "./MiniGraphics";
import { SpectrumStrip } from "./FolioStackView";

interface ChroniclePageProps {
  open: boolean;
  day: FolioDayV2 | null;
  focusTileId: string | null;
  allDays: FolioDayV2[];
  tracks: TrackConfigItem[];
  viewMode: "stack" | "river";
  theme: "void" | "paper";
  isSpecimen: boolean;
  onToggleTheme: () => void;
  onClose: () => void;
  onOpenDay: (day: FolioDayV2, tileId: string | null) => void;
  onGoRiver: () => void;
  onOpenEvidence: (dayStr: string, tile: FolioTileV2) => void;
  onFolioUpdated: (updated: FolioDayV2) => void;
  onCopy: (text: string, label: string) => void;
  onToast: (msg: string) => void;
}

function cloneDay(day: FolioDayV2): FolioDayV2 {
  return JSON.parse(JSON.stringify(day)) as FolioDayV2;
}

export const ChroniclePage: React.FC<ChroniclePageProps> = ({
  open,
  day,
  focusTileId,
  allDays,
  tracks,
  viewMode,
  theme,
  isSpecimen,
  onToggleTheme,
  onClose,
  onOpenDay,
  onGoRiver,
  onOpenEvidence,
  onFolioUpdated,
  onCopy,
  onToast,
}) => {
  const containerRef = useRef<HTMLElement | null>(null);
  const [activeSec, setActiveSec] = useState<string>("ch-overview");
  const [pulseId, setPulseId] = useState<string | null>(null);

  const [isEditing, setIsEditing] = useState(false);
  const [draft, setDraft] = useState<FolioDayV2 | null>(null);
  const [saving, setSaving] = useState(false);
  const [confirmDeleteTileId, setConfirmDeleteTileId] = useState<string | null>(null);

  const [rewriteInput, setRewriteInput] = useState("");
  const [rewriting, setRewriting] = useState(false);
  const [rewriteErr, setRewriteErr] = useState("");

  useEffect(() => {
    setIsEditing(false);
    setDraft(null);
    setConfirmDeleteTileId(null);
    setRewriteInput("");
    setRewriteErr("");
  }, [day?.id, open]);

  useEffect(() => {
    if (!open || !day || !containerRef.current) return;
    const container = containerRef.current;
    if (focusTileId) {
      const id = `ch-${focusTileId}`;
      requestAnimationFrame(() => {
        const el = container.querySelector<HTMLElement>(`#${id}`);
        if (el) {
          container.scrollTop = Math.max(0, el.offsetTop - 24);
          setActiveSec(id);
          setPulseId(focusTileId);
          window.setTimeout(() => setPulseId(null), 1500);
        } else {
          container.scrollTop = 0;
          setActiveSec("ch-overview");
        }
      });
    } else {
      container.scrollTop = 0;
      setActiveSec("ch-overview");
    }
  }, [open, day?.id, focusTileId]);

  const handleScroll = () => {
    const el = containerRef.current;
    if (!el || !open) return;
    const secs = Array.from(el.querySelectorAll<HTMLElement>("[data-ch-sec]"));
    if (!secs.length) return;
    const st = el.scrollTop;
    let current = secs[0].dataset.chSec || "ch-overview";
    for (const s of secs) {
      if (s.offsetTop - 120 <= st) current = s.dataset.chSec || current;
    }
    if (st + el.clientHeight >= el.scrollHeight - 40) current = "ch-closure";
    setActiveSec(current);
  };

  if (!day) {
    return <section className="chronicle-view" aria-hidden="true" />;
  }

  const activeDay = isEditing && draft ? draft : day;
  const dayIdx = allDays.findIndex((d) => d.id === day.id);
  const prevDay = dayIdx < allDays.length - 1 ? allDays[dayIdx + 1] : null;
  const nextDay = dayIdx > 0 ? allDays[dayIdx - 1] : null;
  const backLabel = viewMode === "river" ? "← 返回战役画卷" : "← 返回时光栈";

  const trackCounts: Record<string, number> = {};
  activeDay.tiles.forEach((t) => {
    trackCounts[t.track] = (trackCounts[t.track] || 0) + 1;
  });

  const jumpTo = (secId: string) => {
    const el = containerRef.current?.querySelector<HTMLElement>(`#${secId}`);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
      setActiveSec(secId);
    }
  };

  const startEdit = () => {
    if (isSpecimen) return;
    setDraft(cloneDay(day));
    setIsEditing(true);
    setConfirmDeleteTileId(null);
  };

  const cancelEdit = () => {
    setIsEditing(false);
    setDraft(null);
    setConfirmDeleteTileId(null);
  };

  const saveEdit = async () => {
    if (!draft || isSpecimen) return;
    setSaving(true);
    try {
      const cleaned: FolioDayV2 = {
        ...draft,
        openLoops: draft.openLoops.map((l) => l.trim()).filter(Boolean),
        tiles: draft.tiles.map((t) => ({
          ...t,
          narrative: t.narrative.map((p) => p.trim()).filter(Boolean),
        })),
      };
      const res = await folioApi.updateFolioDay(day.id, cleaned);
      onFolioUpdated(res.folio);
      setIsEditing(false);
      setDraft(null);
      setConfirmDeleteTileId(null);
      onToast("✓ 已保存修改（已锁定防覆盖）");
    } catch (err) {
      onToast(`保存失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSaving(false);
    }
  };

  const patchDraft = (patch: Partial<FolioDayV2>) => {
    setDraft((prev) => (prev ? { ...prev, ...patch } : prev));
  };

  const patchTile = (tileId: string, patch: Partial<FolioTileV2>) => {
    setDraft((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        tiles: prev.tiles.map((t) => (t.id === tileId ? { ...t, ...patch } : t)),
      };
    });
  };

  const deleteTile = (tileId: string) => {
    setDraft((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        tiles: prev.tiles.filter((t) => t.id !== tileId),
      };
    });
    setConfirmDeleteTileId(null);
  };

  const handleRewrite = async () => {
    const instruction = rewriteInput.trim();
    if (!instruction || isSpecimen || rewriting) return;
    setRewriting(true);
    setRewriteErr("");
    try {
      const res = await folioApi.rewriteFolioDay(day.id, instruction, day);
      onFolioUpdated(res.folio);
      setRewriteInput("");
      onToast("✓ 已按你的指令重编本日纪事");
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setRewriteErr(msg);
      onToast(`重编失败：${msg}`);
    } finally {
      setRewriting(false);
    }
  };

  const handleDownloadMd = () => {
    downloadMarkdownFile(`tacit-${day.id}.md`, buildDayMarkdown(activeDay, tracks));
    onToast(`✓ 已下载 tacit-${day.id}.md`);
  };

  return (
    <section
      ref={containerRef}
      className={`chronicle-view ${open ? "open" : ""}`}
      aria-label="全日深潜纪事详情页"
      aria-hidden={!open}
      onScroll={handleScroll}
    >
      <div className="chronicle-shell">
        <aside className="ch-rail">
          <div className="ch-rail-top">
            <button type="button" className="ch-back" onClick={onClose}>
              {backLabel} <span className="ch-kbd">Esc</span>
            </button>
            <button type="button" className="ch-theme-btn" title="切换昼夜典藏风 (T)" onClick={onToggleTheme}>
              {theme === "void" ? "◐" : "◑"}
            </button>
          </div>

          <div className="ch-date-block">
            <div className="ch-date">{activeDay.displayDate}</div>
            <div className="ch-weekday">
              {activeDay.weekday} · {activeDay.flowLabel}
            </div>
            <SpectrumStrip segments={activeDay.spectrum} tracks={tracks} compact />
            <div className="ch-stats">
              {activeDay.dayStats.slice(0, 3).map((s, i) => (
                <div key={`${s.k}-${i}`} className="ch-stat">
                  <div className="ch-stat-v">{s.v}</div>
                  <div className="ch-stat-k">{s.k}</div>
                </div>
              ))}
            </div>
          </div>

          <nav className="ch-nav" aria-label="章节导航">
            <div className="ch-nav-label">CHAPTERS</div>
            <button
              type="button"
              className={`ch-nav-item ${activeSec === "ch-overview" ? "active" : ""}`}
              onClick={() => jumpTo("ch-overview")}
            >
              <span className="ch-nav-num">00</span>
              <span className="ch-nav-dot" style={{ background: "var(--ink-3)" }} />
              <span className="ch-nav-txt">今日总览与战略脉络</span>
            </button>
            {activeDay.tiles.map((t, i) => {
              const tm = resolveTrackMeta(t.track, tracks);
              const secId = `ch-${t.id}`;
              return (
                <button
                  key={t.id}
                  type="button"
                  className={`ch-nav-item ${activeSec === secId ? "active" : ""}`}
                  onClick={() => jumpTo(secId)}
                >
                  <span className="ch-nav-num">{`0${i + 1}`}</span>
                  <span className="ch-nav-dot" style={{ background: tm.color }} />
                  <span className="ch-nav-txt">{t.title}</span>
                </button>
              );
            })}
            <button
              type="button"
              className={`ch-nav-item ${activeSec === "ch-closure" ? "active" : ""}`}
              onClick={() => jumpTo("ch-closure")}
            >
              <span className="ch-nav-num">{`0${activeDay.tiles.length + 1}`}</span>
              <span className="ch-nav-dot" style={{ background: "var(--c-pass)" }} />
              <span className="ch-nav-txt">日终封盘存档与接力</span>
            </button>
          </nav>

          <div className="ch-rail-actions">
            {isEditing ? (
              <>
                <button type="button" className="ch-rail-btn solid" disabled={saving} onClick={saveEdit}>
                  {saving ? "保存中…" : "保存修改"}
                </button>
                <button type="button" className="ch-rail-btn" disabled={saving} onClick={cancelEdit}>
                  取消编辑
                </button>
              </>
            ) : (
              <>
                <button
                  type="button"
                  className="ch-rail-btn"
                  disabled={isSpecimen}
                  title={isSpecimen ? "样刊示例仅供预览，请切回实盘画册后再编辑" : "直接手动修改本日内容"}
                  onClick={startEdit}
                >
                  ✎ 编辑本日
                </button>
                <button
                  type="button"
                  className="ch-rail-btn solid"
                  onClick={() => onCopy(buildDayMarkdown(activeDay, tracks), "本日完整战报")}
                >
                  复制本日完整战报
                </button>
                <button type="button" className="ch-rail-btn" onClick={handleDownloadMd}>
                  下载本日 Markdown (.md)
                </button>
              </>
            )}
            <div className="ch-day-switch">
              <button
                type="button"
                className="ch-day-btn"
                disabled={!prevDay || isEditing}
                onClick={() => prevDay && onOpenDay(prevDay, null)}
              >
                {prevDay ? `← ${prevDay.shortDate}` : "← 最早"}
              </button>
              <button
                type="button"
                className="ch-day-btn"
                disabled={!nextDay || isEditing}
                onClick={() => nextDay && onOpenDay(nextDay, null)}
              >
                {nextDay ? `${nextDay.shortDate} →` : "最新 →"}
              </button>
            </div>
          </div>
        </aside>

        <article className="ch-article">
          {isEditing && draft && (
            <div className="ch-edit-banner">
              <span className="ch-edit-banner-txt">正在编辑 {day.id} · 保存后将锁定防覆盖，自动重编不会冲掉你的修改</span>
              <div className="ch-edit-banner-actions">
                <button type="button" className="btn-action" disabled={saving} onClick={cancelEdit}>
                  取消
                </button>
                <button type="button" className="btn-action solid" disabled={saving} onClick={saveEdit}>
                  {saving ? "保存中…" : "保存修改"}
                </button>
              </div>
            </div>
          )}

          <header className="ch-overview" id="ch-overview" data-ch-sec="ch-overview">
            <div className="ch-eyebrow">
              <span>
                CHRONICLE EDITION · {activeDay.id} · {activeDay.weekday}
                {activeDay.compiledModel ? ` · ${activeDay.compiledModel}` : ""}
              </span>
              {activeDay.userEdited && <span className="ch-edited-pill">已人工校准 · 防覆盖保护</span>}
            </div>

            {isEditing && draft ? (
              <>
                <div className="ch-edit-field">
                  <label className="ch-edit-label">当日主标题</label>
                  <input
                    type="text"
                    className="ch-edit-input headline"
                    value={draft.headline}
                    onChange={(ev) => patchDraft({ headline: ev.target.value })}
                  />
                </div>
                <div className="ch-edit-field">
                  <label className="ch-edit-label">一句话总论（展示在日栈卡片顶部）</label>
                  <input
                    type="text"
                    className="ch-edit-input"
                    value={draft.dayThesis}
                    onChange={(ev) => patchDraft({ dayThesis: ev.target.value })}
                  />
                </div>
                <div className="ch-edit-field">
                  <label className="ch-edit-label">今日总览正文</label>
                  <textarea
                    className="ch-edit-textarea"
                    rows={4}
                    value={draft.dayOverview}
                    onChange={(ev) => patchDraft({ dayOverview: ev.target.value })}
                  />
                </div>
              </>
            ) : (
              <>
                <h1 className="ch-headline">{activeDay.headline}</h1>
                <p className="ch-overview-prose">{activeDay.dayOverview}</p>
              </>
            )}

            <div className="ch-legend">
              {Object.entries(trackCounts).map(([k, cnt]) => {
                const tm = resolveTrackMeta(k, tracks);
                return (
                  <span key={k} className="ch-legend-pill">
                    <span className="track-dot" style={{ background: tm.color }} />
                    {tm.zh} · {cnt}
                  </span>
                );
              })}
              <span className="ch-legend-pill">{activeDay.shippedLabel}</span>
            </div>

            {!isEditing && !isSpecimen && (
              <div className="ch-rewrite-bar">
                <div className="ch-rewrite-row">
                  <input
                    type="text"
                    className="ch-rewrite-input"
                    placeholder="漏了某项工作或想调整侧重点？输入一句话要求（如：把下午修好的鉴权 Bug 补上）…"
                    value={rewriteInput}
                    disabled={rewriting}
                    onChange={(ev) => {
                      setRewriteInput(ev.target.value);
                      if (rewriteErr) setRewriteErr("");
                    }}
                    onKeyDown={(ev) => {
                      if (ev.key === "Enter" && !ev.nativeEvent.isComposing) {
                        ev.preventDefault();
                        void handleRewrite();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="ch-rewrite-btn"
                    disabled={rewriting || !rewriteInput.trim()}
                    onClick={() => void handleRewrite()}
                  >
                    {rewriting ? "重编中…" : "AI 补漏重编"}
                  </button>
                </div>
                {rewriteErr && <div className="ch-rewrite-err">{rewriteErr}</div>}
              </div>
            )}
          </header>

          {activeDay.tiles.map((tile, i) => {
            const tm = resolveTrackMeta(tile.track, tracks);
            const trackOptions = tracks.some((t) => t.key.toUpperCase() === tile.track.toUpperCase())
              ? tracks
              : [
                  ...tracks,
                  {
                    key: tile.track,
                    label: tm.label,
                    zh: tm.zh,
                    color: tm.color,
                    soft: tm.soft,
                    keywords: [],
                  },
                ];

            return (
              <section
                key={tile.id}
                className={`ch-section ${pulseId === tile.id ? "pulse" : ""}`}
                id={`ch-${tile.id}`}
                data-ch-sec={`ch-${tile.id}`}
                style={{ ["--accent-c" as string]: tm.color, ["--accent-soft" as string]: tm.soft }}
              >
                {isEditing && draft ? (
                  <>
                    <div className="ch-edit-tile-head">
                      <span className="ch-kicker-idx">{`编辑卡片 0${i + 1}`}</span>
                      {confirmDeleteTileId === tile.id ? (
                        <span className="ch-edit-del-confirm">
                          <span style={{ fontSize: 11.5, color: "#F87171" }}>确认删除此卡片？</span>
                          <button type="button" className="ch-edit-del-btn" onClick={() => deleteTile(tile.id)}>
                            确认删除
                          </button>
                          <button
                            type="button"
                            className="ch-edit-add-btn"
                            style={{ padding: "3px 9px", fontSize: 11 }}
                            onClick={() => setConfirmDeleteTileId(null)}
                          >
                            取消
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="ch-edit-del-btn"
                          onClick={() => setConfirmDeleteTileId(tile.id)}
                        >
                          删除此卡片
                        </button>
                      )}
                    </div>

                    <div className="ch-edit-tile-grid">
                      <div className="ch-edit-field">
                        <label className="ch-edit-label">卡片标题</label>
                        <input
                          type="text"
                          className="ch-edit-input"
                          value={tile.title}
                          onChange={(ev) => patchTile(tile.id, { title: ev.target.value })}
                        />
                      </div>
                      <div className="ch-edit-field">
                        <label className="ch-edit-label">所属分类</label>
                        <select
                          className="ch-edit-select"
                          value={tile.track}
                          onChange={(ev) => patchTile(tile.id, { track: ev.target.value })}
                        >
                          {trackOptions.map((opt) => (
                            <option key={opt.key} value={opt.key}>
                              {opt.zh}（{opt.label}）
                            </option>
                          ))}
                        </select>
                      </div>
                      <div className="ch-edit-field">
                        <label className="ch-edit-label">时段</label>
                        <input
                          type="text"
                          className="ch-edit-input mono"
                          value={tile.timeSpan}
                          onChange={(ev) => patchTile(tile.id, { timeSpan: ev.target.value })}
                        />
                      </div>
                      <div className="ch-edit-field">
                        <label className="ch-edit-label">关键指标</label>
                        <input
                          type="text"
                          className="ch-edit-input mono"
                          value={tile.metric}
                          onChange={(ev) => patchTile(tile.id, { metric: ev.target.value })}
                        />
                      </div>
                    </div>

                    <div className="ch-edit-field">
                      <label className="ch-edit-label">一句话摘要（展示在日栈卡片）</label>
                      <input
                        type="text"
                        className="ch-edit-input"
                        value={tile.summary}
                        onChange={(ev) => patchTile(tile.id, { summary: ev.target.value })}
                      />
                    </div>

                    <div className="ch-edit-field">
                      <label className="ch-edit-label">章节正文（空行分段）</label>
                      <textarea
                        className="ch-edit-textarea"
                        rows={4}
                        value={tile.narrative.join("\n\n")}
                        onChange={(ev) =>
                          patchTile(tile.id, {
                            narrative: ev.target.value.split(/\n{2,}/),
                          })
                        }
                      />
                    </div>

                    <div className="ch-edit-tile-grid-3">
                      <div className="ch-edit-field">
                        <label className="ch-edit-label">起点</label>
                        <input
                          type="text"
                          className="ch-edit-input"
                          value={tile.origin}
                          onChange={(ev) => patchTile(tile.id, { origin: ev.target.value })}
                        />
                      </div>
                      <div className="ch-edit-field">
                        <label className="ch-edit-label">破局折点</label>
                        <input
                          type="text"
                          className="ch-edit-input"
                          value={tile.pivot}
                          onChange={(ev) => patchTile(tile.id, { pivot: ev.target.value })}
                        />
                      </div>
                      <div className="ch-edit-field">
                        <label className="ch-edit-label">封盘结果</label>
                        <input
                          type="text"
                          className="ch-edit-input"
                          value={tile.outcome}
                          onChange={(ev) => patchTile(tile.id, { outcome: ev.target.value })}
                        />
                      </div>
                    </div>

                    <div className="ch-edit-field">
                      <label className="ch-edit-label">经验定律</label>
                      <textarea
                        className="ch-edit-textarea"
                        rows={2}
                        value={tile.tacitLaw}
                        onChange={(ev) => patchTile(tile.id, { tacitLaw: ev.target.value })}
                      />
                    </div>

                    <div className="ch-edit-field">
                      <label className="ch-edit-label">续接指令</label>
                      <input
                        type="text"
                        className="ch-edit-input mono"
                        value={tile.resumeCmd}
                        onChange={(ev) => patchTile(tile.id, { resumeCmd: ev.target.value })}
                      />
                    </div>

                    <div className="ch-edit-field">
                      <label className="ch-edit-label">STAR 履历战绩</label>
                      <textarea
                        className="ch-edit-textarea"
                        rows={2}
                        value={tile.starText}
                        onChange={(ev) => patchTile(tile.id, { starText: ev.target.value })}
                      />
                    </div>
                  </>
                ) : (
                  <>
                    <div className="ch-kicker-row">
                      <span className="ch-kicker-idx">{`CHAPTER 0${i + 1}`}</span>
                      <span>·</span>
                      <span style={{ color: tm.color, fontWeight: 600 }}>{tm.zh}</span>
                      <span>·</span>
                      <span>{tile.timeSpan}</span>
                      <span>·</span>
                      <span>{tile.proofFile}</span>
                    </div>

                    <div className="ch-title-row">
                      <h2 className="ch-sec-title">{tile.title}</h2>
                      <span
                        className="metric-badge"
                        style={{ ["--accent-c" as string]: tm.color, ["--accent-soft" as string]: tm.soft }}
                      >
                        {tile.metric}
                      </span>
                    </div>

                    <div className="ch-figure">
                      <MiniGraphic kind={tile.gfx} colorVar={tm.color} />
                    </div>

                    <div className="ch-prose">
                      {tile.narrative.map((p, pi) => (
                        <p key={pi}>{p}</p>
                      ))}
                    </div>

                    <div className="causal-axis">
                      <div className="c-step">
                        <span className="c-kicker">起点</span>
                        <span className="c-val">{tile.origin}</span>
                      </div>
                      <span className="c-arrow">→</span>
                      <div className="c-step">
                        <span className="c-kicker pivot">⚡ 破局折点</span>
                        <span className="c-val">{tile.pivot}</span>
                      </div>
                      <span className="c-arrow">→</span>
                      <div className="c-step">
                        <span className="c-kicker done">✓ 封盘结果</span>
                        <span className="c-val">{tile.outcome}</span>
                      </div>
                    </div>

                    <button
                      type="button"
                      className="proof-box clickable"
                      title="点击展开已存脱敏原文抽屉"
                      onClick={() => onOpenEvidence(day.id, tile)}
                    >
                      <div className="proof-bar">
                        <span>{tile.proofFile}</span>
                        <span className="proof-open-hint">查看已存脱敏原文 →</span>
                      </div>
                      <pre className="proof-pre">
                        {tile.proofLines.map((ln, li) => {
                          const cls =
                            ln.t === "add"
                              ? "diff-add"
                              : ln.t === "del"
                              ? "diff-del"
                              : ln.t === "key"
                              ? "diff-key"
                              : "diff-dim";
                          return (
                            <span key={li} className={cls}>
                              {ln.s}
                              {li < tile.proofLines.length - 1 ? "\n" : ""}
                            </span>
                          );
                        })}
                      </pre>
                    </button>

                    <blockquote className="ch-law">
                      <div className="ch-law-kicker">经验定律</div>
                      <div className="ch-law-text">{tile.tacitLaw}</div>
                    </blockquote>

                    <div className="ch-sec-actions">
                      <button type="button" className="btn-action" onClick={() => onCopy(tile.resumeCmd, "续接指令")}>
                        复制续接指令
                      </button>
                      <button
                        type="button"
                        className="btn-action solid"
                        onClick={() => onCopy(tile.starText, "STAR 履历战绩")}
                      >
                        提取 STAR 履历战绩
                      </button>
                    </div>
                  </>
                )}
              </section>
            );
          })}

          <section className="ch-section" id="ch-closure" data-ch-sec="ch-closure">
            <div className="ch-kicker-row">
              <span className="ch-kicker-idx" style={{ color: "var(--c-pass)" }}>
                {`CHAPTER 0${activeDay.tiles.length + 1}`}
              </span>
              <span>·</span>
              <span style={{ color: "var(--c-pass)", fontWeight: 600 }}>日终存档</span>
              <span>·</span>
              <span>安心合上电脑</span>
            </div>
            <h2 className="ch-sec-title" style={{ marginBottom: 6 }}>
              日终封盘存档与明日接力
            </h2>
            <p style={{ fontSize: 13.5, color: "var(--ink-3)", marginBottom: 10 }}>
              未收口事项已安全落盘存档，无需靠大脑记忆过夜。
            </p>

            {isEditing && draft ? (
              <div className="closure-grid">
                <div className="closure-card">
                  <div className="closure-head">{`未收口待办（${draft.openLoops.length}）`}</div>
                  <div>
                    {draft.openLoops.map((item, li) => (
                      <div key={li} className="ch-edit-loop-row">
                        <input
                          type="text"
                          className="ch-edit-input"
                          value={item}
                          onChange={(ev) => {
                            const next = [...draft.openLoops];
                            next[li] = ev.target.value;
                            patchDraft({ openLoops: next });
                          }}
                        />
                        <button
                          type="button"
                          className="ch-edit-loop-del"
                          aria-label="删除此待办"
                          onClick={() => {
                            patchDraft({ openLoops: draft.openLoops.filter((_, idx) => idx !== li) });
                          }}
                        >
                          ×
                        </button>
                      </div>
                    ))}
                    <button
                      type="button"
                      className="ch-edit-add-btn"
                      onClick={() => patchDraft({ openLoops: [...draft.openLoops, ""] })}
                    >
                      + 新增待办
                    </button>
                  </div>
                </div>
                <div className="closure-card baton">
                  <div className="ch-edit-field" style={{ marginBottom: 0 }}>
                    <label className="ch-edit-label" style={{ color: "var(--c-pass)" }}>
                      下一日第一刀
                    </label>
                    <textarea
                      className="ch-edit-textarea"
                      rows={5}
                      value={draft.nextFirstCut}
                      onChange={(ev) => patchDraft({ nextFirstCut: ev.target.value })}
                    />
                  </div>
                </div>
              </div>
            ) : (
              <div className="closure-grid">
                <div className="closure-card">
                  <div className="closure-head">{`已安全存档的未收口事项（${activeDay.openLoops.length}）`}</div>
                  <ul className="loop-list">
                    {activeDay.openLoops.map((l, li) => (
                      <li key={li} className="loop-item">
                        <span className="loop-dot" />
                        <span>{l}</span>
                      </li>
                    ))}
                  </ul>
                </div>
                <div className="closure-card baton">
                  <div>
                    <div className="closure-head pass" style={{ marginBottom: 10 }}>
                      下一日第一刀
                    </div>
                    <p className="baton-text">{activeDay.nextFirstCut}</p>
                  </div>
                  <button
                    type="button"
                    className="btn-action solid"
                    style={{ flex: "0 0 auto" }}
                    onClick={() => onCopy(activeDay.nextFirstCut, "明日开工指令")}
                  >
                    复制明日开工指令
                  </button>
                </div>
              </div>
            )}
          </section>

          <footer className="ch-footer-nav">
            {prevDay ? (
              <button
                type="button"
                className="ch-foot-btn"
                disabled={isEditing}
                onClick={() => onOpenDay(prevDay, null)}
              >
                <div className="ch-foot-k">{`← 前一日 · ${prevDay.displayDate}`}</div>
                <div className="ch-foot-v">{prevDay.headline}</div>
              </button>
            ) : (
              <button type="button" className="ch-foot-btn" onClick={onGoRiver}>
                <div className="ch-foot-k">← 回到总览</div>
                <div className="ch-foot-v">展开本周七日画卷</div>
              </button>
            )}
            {nextDay ? (
              <button
                type="button"
                className="ch-foot-btn next"
                disabled={isEditing}
                onClick={() => onOpenDay(nextDay, null)}
              >
                <div className="ch-foot-k">{`${nextDay.displayDate} · 后一日 →`}</div>
                <div className="ch-foot-v">{nextDay.headline}</div>
              </button>
            ) : (
              <button type="button" className="ch-foot-btn next" onClick={onGoRiver}>
                <div className="ch-foot-k">宏观视角 →</div>
                <div className="ch-foot-v">返回本周七日画卷</div>
              </button>
            )}
          </footer>
        </article>
      </div>
    </section>
  );
};
