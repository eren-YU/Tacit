import React, { useEffect, useMemo, useRef, useState } from "react";
import { folioApi } from "../../lib/folioApi";
import { buildLawsMarkdown, downloadMarkdownFile } from "../../lib/markdownExport";
import type {
  FolioDayV2,
  FolioSearchHit,
  HistorySearchModalProps,
  TacitLawItem,
} from "../../types/folio";
import { resolveTrackMeta } from "../../types/folio";

function toLocalSearchHit(day: FolioDayV2, qLower: string): FolioSearchHit {
  const trackSet = new Set<string>();
  let matchedSnippet = day.dayThesis || day.dayOverview || "";
  for (const tile of day.tiles || []) {
    if (tile.track) trackSet.add(tile.track.toUpperCase());
    if (qLower) {
      const hay = `${tile.title} ${tile.summary} ${tile.tacitLaw} ${tile.proofFile}`.toLowerCase();
      if (hay.includes(qLower)) {
        matchedSnippet = `${tile.title} — ${tile.summary}`;
      }
    }
  }
  return {
    day: day.id,
    shortDate: day.shortDate,
    displayDate: day.displayDate,
    weekday: day.weekday,
    headline: day.headline,
    dayThesis: day.dayThesis,
    tracks: Array.from(trackSet),
    matchedSnippet,
    tileCount: (day.tiles || []).length,
    userEdited: Boolean(day.userEdited),
  };
}

function filterFoliosLocally(
  folios: FolioDayV2[],
  q: string,
  month: string,
  track: string
): FolioSearchHit[] {
  const qLower = q.trim().toLowerCase();
  const trackUpper = track.trim().toUpperCase();
  return folios
    .filter((day) => {
      if (month && !day.id.startsWith(month)) return false;
      if (trackUpper) {
        const hasTrack = (day.tiles || []).some((t) => (t.track || "").toUpperCase() === trackUpper);
        if (!hasTrack) return false;
      }
      if (!qLower) return true;
      const haystack = [
        day.id,
        day.headline,
        day.dayThesis,
        day.dayOverview,
        ...(day.openLoops || []),
        ...(day.tiles || []).flatMap((t) => [t.title, t.summary, t.proofFile, t.tacitLaw, t.metric]),
      ]
        .join(" ")
        .toLowerCase();
      return haystack.includes(qLower);
    })
    .sort((a, b) => b.id.localeCompare(a.id))
    .map((day) => toLocalSearchHit(day, qLower));
}

function extractLawsLocally(folios: FolioDayV2[], q: string, track: string): TacitLawItem[] {
  const qLower = q.trim().toLowerCase();
  const trackUpper = track.trim().toUpperCase();
  const out: TacitLawItem[] = [];
  const sorted = [...folios].sort((a, b) => b.id.localeCompare(a.id));
  for (const day of sorted) {
    for (const tile of day.tiles || []) {
      const lawText = (tile.tacitLaw || "").trim();
      if (!lawText) continue;
      if (trackUpper && (tile.track || "").toUpperCase() !== trackUpper) continue;
      if (qLower) {
        const hay = `${lawText} ${tile.title} ${tile.proofFile} ${day.id}`.toLowerCase();
        if (!hay.includes(qLower)) continue;
      }
      out.push({
        day: day.id,
        displayDate: day.displayDate,
        tileId: tile.id,
        track: tile.track || "ENGINEERING",
        title: tile.title,
        metric: tile.metric,
        tacitLaw: lawText,
        proofFile: tile.proofFile,
      });
    }
  }
  return out;
}

export const HistorySearchModal: React.FC<HistorySearchModalProps> = ({
  open,
  initialTab = "days",
  folios,
  tracks,
  isSpecimen,
  onClose,
  onSelectDay,
  onToast,
}) => {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [activeTab, setActiveTab] = useState<"days" | "laws">(initialTab);
  const [query, setQuery] = useState("");
  const [month, setMonth] = useState("");
  const [track, setTrack] = useState("");
  const [remoteHits, setRemoteHits] = useState<FolioSearchHit[] | null>(null);
  const [remoteLaws, setRemoteLaws] = useState<TacitLawItem[] | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    setActiveTab(initialTab);
    window.setTimeout(() => inputRef.current?.focus(), 60);
  }, [open, initialTab]);

  const months = useMemo(() => {
    const set = new Set<string>();
    folios.forEach((d) => {
      if (/^\d{4}-\d{2}/.test(d.id)) set.add(d.id.slice(0, 7));
    });
    return Array.from(set).sort((a, b) => b.localeCompare(a));
  }, [folios]);

  const localHits = useMemo(
    () => filterFoliosLocally(folios, query, month, track),
    [folios, query, month, track]
  );

  const localLaws = useMemo(
    () => extractLawsLocally(folios, query, track),
    [folios, query, track]
  );

  useEffect(() => {
    if (!open || activeTab !== "days") return;
    const trimmed = query.trim();
    if (isSpecimen || !trimmed) {
      setRemoteHits(null);
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    const timer = window.setTimeout(() => {
      folioApi
        .searchFolios({ q: trimmed, month: month || undefined, track: track || undefined, limit: 120 })
        .then((res) => {
          if (!cancelled) {
            setRemoteHits(res.hits || []);
            setLoading(false);
          }
        })
        .catch(() => {
          if (!cancelled) {
            setRemoteHits(null);
            setLoading(false);
          }
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, activeTab, query, month, track, isSpecimen]);

  useEffect(() => {
    if (!open || activeTab !== "laws") return;
    if (isSpecimen) {
      setRemoteLaws(null);
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    const timer = window.setTimeout(() => {
      folioApi
        .listLaws({ q: query.trim() || undefined, track: track || undefined, limit: 200 })
        .then((res) => {
          if (!cancelled) {
            setRemoteLaws(res.laws || []);
            setLoading(false);
          }
        })
        .catch(() => {
          if (!cancelled) {
            setRemoteLaws(null);
            setLoading(false);
          }
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, activeTab, query, track, isSpecimen]);

  const displayedHits = remoteHits ?? localHits;
  const displayedLaws = remoteLaws ?? localLaws;

  const handleDownloadLaws = () => {
    downloadMarkdownFile("tacit-laws.md", buildLawsMarkdown(displayedLaws, tracks));
    onToast("✓ 已下载经验清单 Markdown");
  };

  return (
    <div
      className={`v22-search-overlay ${open ? "open" : ""}`}
      aria-hidden={!open}
      onClick={onClose}
    >
      <div
        className="v22-search-modal"
        role="dialog"
        aria-modal="true"
        aria-label="搜索历史日报与经验清单"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="v22-search-head">
          <div className="v22-search-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "days"}
              className={`v22-tab-btn ${activeTab === "days" ? "active" : ""}`}
              onClick={() => setActiveTab("days")}
            >
              搜老日报
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "laws"}
              className={`v22-tab-btn ${activeTab === "laws" ? "active" : ""}`}
              onClick={() => setActiveTab("laws")}
            >
              经验清单
            </button>
          </div>
          <div className="v22-search-head-right">
            {activeTab === "laws" ? (
              <button
                type="button"
                className="v22-btn-sm"
                onClick={handleDownloadLaws}
                disabled={displayedLaws.length === 0}
              >
                下载经验清单 (.md)
              </button>
            ) : null}
            <button type="button" className="close-x" onClick={onClose} aria-label="关闭搜索窗口">
              ×
            </button>
          </div>
        </div>

        <div className="v22-search-controls">
          <div className="v22-search-input-row">
            <input
              ref={inputRef}
              type="text"
              className="v22-input v22-search-input"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={
                activeTab === "days"
                  ? "搜标题、干过的活、技术关键词或项目名…"
                  : "筛查经验条目、卡片标题或证据文件名…"
              }
            />
            {activeTab === "days" ? (
              <select
                className="v22-select"
                value={month}
                onChange={(e) => setMonth(e.target.value)}
                aria-label="按月份筛选"
              >
                <option value="">全部月份</option>
                {months.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            ) : null}
          </div>

          <div className="v22-pill-row">
            <button
              type="button"
              className={`v22-pill-btn ${track === "" ? "active" : ""}`}
              onClick={() => setTrack("")}
            >
              全部分类
            </button>
            {tracks.map((tr) => {
              const active = track.toUpperCase() === tr.key.toUpperCase();
              return (
                <button
                  key={tr.key}
                  type="button"
                  className={`v22-pill-btn ${active ? "active" : ""}`}
                  onClick={() => setTrack(active ? "" : tr.key)}
                >
                  <span className="v22-dot" style={{ background: tr.color }} />
                  {tr.zh}
                </button>
              );
            })}
          </div>
        </div>

        <div className="v22-search-body">
          {loading ? (
            <div className="v22-empty">检索中…</div>
          ) : activeTab === "days" ? (
            displayedHits.length === 0 ? (
              <div className="v22-empty">没有找到匹配的老日报，换个关键词或放宽月份/分类筛选试试。</div>
            ) : (
              <div className="v22-hit-list">
                {displayedHits.map((hit) => (
                  <button
                    key={hit.day}
                    type="button"
                    className="v22-hit-row"
                    onClick={() => {
                      onSelectDay(hit.day, null);
                      onClose();
                    }}
                  >
                    <div className="v22-hit-top">
                      <span className="v22-hit-date">{`${hit.day} · ${hit.displayDate}`}</span>
                      <span className="v22-hit-meta">
                        {hit.userEdited ? <span className="v22-edited-badge">已手动编辑</span> : null}
                        <span>{`${hit.tileCount} 张卡片`}</span>
                      </span>
                    </div>
                    <div className="v22-hit-headline">{hit.headline}</div>
                    {hit.matchedSnippet ? (
                      <div className="v22-hit-snippet">{hit.matchedSnippet}</div>
                    ) : null}
                    {hit.tracks && hit.tracks.length > 0 ? (
                      <div className="v22-hit-tracks">
                        {hit.tracks.slice(0, 5).map((tk) => {
                          const tm = resolveTrackMeta(tk, tracks);
                          return (
                            <span
                              key={tk}
                              className="v22-track-chip"
                              style={{ color: tm.color, background: tm.soft }}
                            >
                              {tm.zh}
                            </span>
                          );
                        })}
                      </div>
                    ) : null}
                  </button>
                ))}
              </div>
            )
          ) : displayedLaws.length === 0 ? (
            <div className="v22-empty">暂无符合条件的经验条目。</div>
          ) : (
            <div className="v22-law-list">
              {displayedLaws.map((item, idx) => {
                const tm = resolveTrackMeta(item.track, tracks);
                return (
                  <article key={`${item.day}-${item.tileId}-${idx}`} className="v22-law-card">
                    <div className="v22-law-top">
                      <span
                        className="v22-track-chip"
                        style={{ color: tm.color, background: tm.soft }}
                      >
                        {tm.zh}
                      </span>
                      <span className="v22-law-metric">{item.metric}</span>
                    </div>
                    <p className="v22-law-body">{item.tacitLaw}</p>
                    <button
                      type="button"
                      className="v22-law-source"
                      onClick={() => {
                        onSelectDay(item.day, item.tileId);
                        onClose();
                      }}
                    >
                      <span>{`${item.day} · ${item.title}`}</span>
                      <span className="v22-law-jump">跳转到当日卡片 →</span>
                    </button>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
