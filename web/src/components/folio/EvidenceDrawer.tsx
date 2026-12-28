import React, { useEffect, useMemo, useState } from "react";
import { folioApi } from "../../lib/folioApi";
import type {
  EvidenceDrawerProps,
  FolioTileV2,
  SubstrateDayDetail,
  SubstrateEventRow,
} from "../../types/folio";

type DrawerTab = "linked" | "all";
type TierFilter = "ALL" | "A" | "B" | "C";

const TIER_META: Record<"A" | "B" | "C", { label: string; short: string; cls: string }> = {
  A: { label: "Tier A · 铁证", short: "Tier A", cls: "tier-a" },
  B: { label: "Tier B · 决策/对话", short: "Tier B", cls: "tier-b" },
  C: { label: "Tier C · 待收口", short: "Tier C", cls: "tier-c" },
};

function formatTimeHHMM(raw: string): string {
  if (!raw) return "--:--";
  const match = raw.match(/(\d{2}:\d{2})/);
  if (match) return match[1];
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) return raw.slice(0, 16);
  return `${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}`;
}

function extractTokens(tile: FolioTileV2): string[] {
  const rawParts = [
    tile.proofFile,
    tile.title,
    tile.summary,
    ...(tile.proofLines || []).map((ln) => ln.s),
  ].join(" ");
  const fileSegments = (tile.proofFile || "")
    .split(/[\\/:\s,;|()]+/)
    .map((s) => s.trim().toLowerCase())
    .filter((s) => s.length >= 3);
  const words = rawParts
    .split(/[\s,.;:!?()[\]{}<>"'`/\\|·—–→+=-]+/)
    .map((s) => s.trim().toLowerCase())
    .filter((s) => s.length >= 2 && !/^\d+$/.test(s));
  const stopWords = new Set([
    "the", "and", "for", "with", "from", "that", "this", "into", "when", "then",
    "true", "false", "null", "none", "file", "line", "diff", "http", "https",
    "完成", "支持", "实现", "修复", "更新", "新增", "调整", "相关", "通过", "进行",
  ]);
  const set = new Set<string>();
  for (const t of [...fileSegments, ...words]) {
    if (!stopWords.has(t)) set.add(t);
    if (set.size >= 36) break;
  }
  return Array.from(set);
}

function matchTileEvents(
  allEvents: SubstrateEventRow[],
  tile: FolioTileV2 | null
): { items: SubstrateEventRow[]; mode: "exact" | "fuzzy" | "none" } {
  if (!tile || allEvents.length === 0) {
    return { items: [], mode: "none" };
  }
  const ids = (tile.evidenceIds || []).map((id) => id.trim()).filter(Boolean);
  if (ids.length > 0) {
    const byId = new Map<string, SubstrateEventRow>();
    allEvents.forEach((ev) => byId.set(ev.event_id, ev));
    const exact = ids.map((id) => byId.get(id)).filter((ev): ev is SubstrateEventRow => Boolean(ev));
    if (exact.length > 0) {
      return { items: exact, mode: "exact" };
    }
  }

  const proofNeedle = (tile.proofFile || "").trim().toLowerCase();
  const baseName = proofNeedle ? proofNeedle.split(/[\\/]/).pop() || "" : "";
  const tokens = extractTokens(tile);

  const scored: { ev: SubstrateEventRow; score: number }[] = [];
  for (const ev of allEvents) {
    const hay = `${ev.title} ${ev.source_ref} ${ev.project} ${ev.excerpt}`.toLowerCase();
    let score = 0;
    if (proofNeedle && proofNeedle.length >= 4 && hay.includes(proofNeedle)) {
      score += 12;
    } else if (baseName && baseName.length >= 4 && hay.includes(baseName)) {
      score += 8;
    }
    for (const tok of tokens) {
      if (hay.includes(tok)) {
        score += tok.length >= 5 ? 2 : 1;
      }
    }
    if (score >= 2) {
      scored.push({ ev, score });
    }
  }
  scored.sort((a, b) => b.score - a.score || (a.ev.tier < b.ev.tier ? -1 : a.ev.tier > b.ev.tier ? 1 : 0));
  return { items: scored.slice(0, 18).map((s) => s.ev), mode: "fuzzy" };
}

const EventCard: React.FC<{ ev: SubstrateEventRow }> = ({ ev }) => {
  const tier = TIER_META[ev.tier] || TIER_META.B;
  return (
    <article className="v22-ev-card">
      <div className="v22-ev-meta">
        <span className={`v22-tier-badge ${tier.cls}`}>{tier.label}</span>
        <span className="v22-ev-source">{ev.source || "unknown"}</span>
        <span className="v22-ev-time">{formatTimeHHMM(ev.occurred_at)}</span>
        {ev.project ? <span className="v22-ev-project">{ev.project}</span> : null}
      </div>
      <div className="v22-ev-title">{ev.title || "(无标题记录)"}</div>
      {ev.source_ref ? <div className="v22-ev-ref">{ev.source_ref}</div> : null}
      {ev.excerpt ? <pre className="v22-ev-excerpt">{ev.excerpt}</pre> : null}
    </article>
  );
};

export const EvidenceDrawer: React.FC<EvidenceDrawerProps> = ({
  open,
  day,
  tile,
  isSpecimen = false,
  onClose,
}) => {
  const [tab, setTab] = useState<DrawerTab>("linked");
  const [tierFilter, setTierFilter] = useState<TierFilter>("ALL");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [bundle, setBundle] = useState<SubstrateDayDetail | null>(null);

  useEffect(() => {
    if (!open) return;
    setTab(tile ? "linked" : "all");
    setTierFilter("ALL");
  }, [open, day, tile]);

  useEffect(() => {
    if (!open || !day || isSpecimen) {
      setLoading(false);
      setError(null);
      if (isSpecimen) setBundle(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    folioApi
      .getSubstrateDay(day)
      .then((res) => {
        if (!cancelled) {
          setBundle(res);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setBundle(null);
          setError(err instanceof Error ? err.message : "读取当天已存记录包失败");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, day, isSpecimen]);

  const allEvents = useMemo<SubstrateEventRow[]>(() => {
    if (!bundle) return [];
    return [...(bundle.proofs || []), ...(bundle.decisions || []), ...(bundle.open_leads || [])];
  }, [bundle]);

  const tierCounts = useMemo(() => {
    const counts = { A: 0, B: 0, C: 0 };
    allEvents.forEach((ev) => {
      if (ev.tier === "A" || ev.tier === "B" || ev.tier === "C") counts[ev.tier] += 1;
    });
    return counts;
  }, [allEvents]);

  const linkedMatch = useMemo(() => matchTileEvents(allEvents, tile), [allEvents, tile]);

  const filteredAllEvents = useMemo(() => {
    if (tierFilter === "ALL") return allEvents;
    return allEvents.filter((ev) => ev.tier === tierFilter);
  }, [allEvents, tierFilter]);

  return (
    <div
      className={`v22-drawer-backdrop ${open ? "open" : ""}`}
      aria-hidden={!open}
      onClick={onClose}
    >
      <aside
        className={`v22-drawer ${open ? "open" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-label="脱敏原文证据抽屉"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="v22-drawer-head">
          <div className="v22-drawer-head-main">
            <div className="v22-drawer-kicker">
              已存脱敏记录包 · {day || "—"}
              {isSpecimen ? " · 样刊模式" : ""}
            </div>
            <h2 className="v22-drawer-title">{tile ? tile.title : "当天原始记录核验"}</h2>
            {tile?.proofFile ? <div className="v22-drawer-subref">{tile.proofFile}</div> : null}
          </div>
          <button type="button" className="close-x" onClick={onClose} aria-label="关闭证据抽屉">
            ×
          </button>
        </header>

        <div className="v22-drawer-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "linked"}
            className={`v22-tab-btn ${tab === "linked" ? "active" : ""}`}
            onClick={() => setTab("linked")}
          >
            本卡关联原文
            {!isSpecimen && tile ? ` (${linkedMatch.items.length})` : ""}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "all"}
            className={`v22-tab-btn ${tab === "all" ? "active" : ""}`}
            onClick={() => setTab("all")}
          >
            {`当天全部已存记录 (${allEvents.length})`}
          </button>
        </div>

        <div className="v22-drawer-body">
          {isSpecimen ? (
            <div className="v22-drawer-stack">
              <div className="v22-notice info">
                当前为样刊示例，展示内置核验摘要；切回实况数据后可查看本地脱敏记录包原文。
              </div>
              {tile ? (
                <div className="proof-box" style={{ marginBottom: 0 }}>
                  <div className="proof-bar">
                    <span>{tile.proofFile || "specimen-proof"}</span>
                    <span>内置核验摘要</span>
                  </div>
                  <pre className="proof-pre">
                    {(tile.proofLines || []).length > 0
                      ? tile.proofLines.map((ln, idx) => {
                          const cls =
                            ln.t === "add"
                              ? "diff-add"
                              : ln.t === "del"
                              ? "diff-del"
                              : ln.t === "key"
                              ? "diff-key"
                              : "diff-dim";
                          return (
                            <span key={idx} className={cls}>
                              {ln.s}
                              {idx < tile.proofLines.length - 1 ? "\n" : ""}
                            </span>
                          );
                        })
                      : "（该样刊卡片暂无内置摘要行）"}
                  </pre>
                </div>
              ) : (
                <div className="v22-empty">请先点开一张日报卡片，或切换到实况模式查看当天全部已存记录。</div>
              )}
            </div>
          ) : loading ? (
            <div className="v22-empty">正在读取当天已保存的脱敏记录包…</div>
          ) : error ? (
            <div className="v22-notice err">读取失败：{error}</div>
          ) : tab === "linked" ? (
            <div className="v22-drawer-stack">
              {tile && (tile.proofLines || []).length > 0 ? (
                <div className="proof-box" style={{ marginBottom: 4 }}>
                  <div className="proof-bar">
                    <span>{tile.proofFile || "proof"}</span>
                    <span>卡片核验摘要</span>
                  </div>
                  <pre className="proof-pre">
                    {tile.proofLines.map((ln, idx) => {
                      const cls =
                        ln.t === "add"
                          ? "diff-add"
                          : ln.t === "del"
                          ? "diff-del"
                          : ln.t === "key"
                          ? "diff-key"
                          : "diff-dim";
                      return (
                        <span key={idx} className={cls}>
                          {ln.s}
                          {idx < tile.proofLines.length - 1 ? "\n" : ""}
                        </span>
                      );
                    })}
                  </pre>
                </div>
              ) : null}

              {!tile ? (
                <div className="v22-empty">当前未选中具体卡片，请切换到「当天全部已存记录」查看完整列表。</div>
              ) : linkedMatch.items.length === 0 ? (
                <div className="v22-empty">
                  未在当天记录包中找到直接关联条目。你可以切换到「当天全部已存记录」人工核对。
                </div>
              ) : (
                <>
                  <div className="v22-match-note">
                    {linkedMatch.mode === "exact"
                      ? `已按卡片绑定的证据 ID 精确匹配 ${linkedMatch.items.length} 条记录`
                      : `卡片未绑定精确 ID，已按文件名与关键词匹配 ${linkedMatch.items.length} 条候选记录`}
                  </div>
                  {linkedMatch.items.map((ev) => (
                    <EventCard key={ev.event_id} ev={ev} />
                  ))}
                </>
              )}
            </div>
          ) : (
            <div className="v22-drawer-stack">
              <div className="v22-tier-pills">
                {(
                  [
                    ["ALL", `全部 (${allEvents.length})`],
                    ["A", `Tier A (${tierCounts.A})`],
                    ["B", `Tier B (${tierCounts.B})`],
                    ["C", `Tier C (${tierCounts.C})`],
                  ] as [TierFilter, string][]
                ).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    className={`v22-pill-btn ${tierFilter === val ? "active" : ""}`}
                    onClick={() => setTierFilter(val)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {filteredAllEvents.length === 0 ? (
                <div className="v22-empty">该分类下当天没有已保存的记录。</div>
              ) : (
                filteredAllEvents.map((ev) => <EventCard key={ev.event_id} ev={ev} />)
              )}
            </div>
          )}
        </div>
      </aside>
    </div>
  );
};
