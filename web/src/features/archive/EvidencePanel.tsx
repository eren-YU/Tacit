import React, { useMemo } from "react";
import { Copy, ExternalLink, RefreshCw, X } from "lucide-react";
import type {
  FolioDayV2,
  FolioTileV2,
  SubstrateDayDetail,
  SubstrateEventRow,
} from "../../types/api";
import { EvidenceBadge } from "../../components/domain";
import { Button, IconButton, Skeleton, useToast } from "../../components/ui";
import { formatClockTime } from "../../lib/dates";
import { copyToClipboard } from "../../lib/format";
import { isDemoMode } from "../../demo/flag";
import { t } from "../../copy";

export interface EvidencePanelProps {
  folio: FolioDayV2;
  tile: FolioTileV2 | null;
  substrate: SubstrateDayDetail | null;
  loading?: boolean;
  compiling?: boolean;
  onRecompile?: () => void;
  onJumpToRawEvent?: (eventId: string) => void;
  onClose?: () => void;
}

function collectAllEvents(
  folio: FolioDayV2,
  substrate: SubstrateDayDetail | null
): SubstrateEventRow[] {
  const byId = new Map<string, SubstrateEventRow>();
  const add = (rows?: SubstrateEventRow[]) => {
    if (!rows) return;
    for (const row of rows) {
      if (row?.event_id && !byId.has(row.event_id)) {
        byId.set(row.event_id, row);
      }
    }
  };
  add(folio.evidence?.events);
  add(substrate?.proofs);
  add(substrate?.decisions);
  add(substrate?.open_leads);
  return Array.from(byId.values());
}

function fuzzyScore(tile: FolioTileV2, ev: SubstrateEventRow): number {
  const tokens = `${tile.title} ${tile.proofFile} ${tile.summary}`
    .toLowerCase()
    .split(/[^a-z0-9\u4e00-\u9fa5_-]+/)
    .filter((tok) => tok.length >= 2);
  if (tokens.length === 0) return 0;
  const hay = `${ev.title} ${ev.excerpt} ${ev.source_ref} ${ev.project}`.toLowerCase();
  let hits = 0;
  for (const tok of tokens) {
    if (hay.includes(tok)) hits += 1;
  }
  return Math.min(100, Math.round((hits / Math.min(tokens.length, 6)) * 100));
}

export const EvidencePanel: React.FC<EvidencePanelProps> = ({
  folio,
  tile,
  substrate,
  loading = false,
  compiling = false,
  onRecompile,
  onJumpToRawEvent,
  onClose,
}) => {
  const { showToast } = useToast();
  const demo = isDemoMode();

  const allEvents = useMemo(
    () => collectAllEvents(folio, substrate),
    [folio, substrate]
  );
  const eventMap = useMemo(() => {
    const map = new Map<string, SubstrateEventRow>();
    for (const ev of allEvents) map.set(ev.event_id, ev);
    return map;
  }, [allEvents]);

  const evidenceIds = tile?.evidenceIds ?? [];
  const isLegacyFuzzy = Boolean(
    tile &&
      (folio.evidence?.legacy === true ||
        (evidenceIds.length === 0 && !folio.evidence && allEvents.length > 0))
  );

  const fuzzyMatches = useMemo(() => {
    if (!tile || !isLegacyFuzzy) return [];
    return allEvents
      .map((ev) => ({ ev, score: fuzzyScore(tile, ev) }))
      .filter((entry) => entry.score >= 25)
      .sort((a, b) => b.score - a.score)
      .slice(0, 6);
  }, [tile, isLegacyFuzzy, allEvents]);

  const handleCopy = async (text: string) => {
    const ok = await copyToClipboard(text);
    showToast(ok ? t("common.copied") : t("common.copyFailed"), {
      tone: ok ? "ok" : "danger",
    });
  };

  return (
    <div className="ar-ev" aria-label={t("evidence.title")}>
      <div className="ar-ev-head">
        <h3 className="ar-ev-title">{t("evidence.title")}</h3>
        {onClose && (
          <IconButton
            aria-label={t("common.close")}
            size="sm"
            onClick={onClose}
          >
            <X size={15} />
          </IconButton>
        )}
      </div>

      {tile && <p className="ar-empty-sub">{tile.title}</p>}

      {loading ? (
        <Skeleton lines={4} label={t("common.loading")} />
      ) : !tile ? (
        <p className="ar-ev-note">{t("evidence.empty")}</p>
      ) : isLegacyFuzzy ? (
        /* Mode 3: Legacy fuzzy */
        <>
          <div className="ar-detail-bar-l">
            <EvidenceBadge mode="fuzzy" label="模糊匹配（旧版日报）" count={fuzzyMatches.length} />
          </div>
          <div className="ar-ev-note ar-ev-note--fuzzy">
            <p style={{ margin: 0 }}>{t("evidence.fuzzyHint")}</p>
            {onRecompile && (
              <div style={{ marginTop: 8 }}>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<RefreshCw size={13} />}
                  loading={compiling}
                  disabled={demo}
                  title={demo ? "示例模式只读" : "重新编译以精确绑定"}
                  onClick={onRecompile}
                >
                  重新编译以精确绑定
                </Button>
              </div>
            )}
          </div>
          {fuzzyMatches.length === 0 ? (
            <p className="ar-ev-note">本章无证据绑定</p>
          ) : (
            fuzzyMatches.map(({ ev, score }) => (
              <article key={ev.event_id} className="ar-ev-item">
                <div className="ar-detail-bar-l">
                  <span className="dm-event-time">{formatClockTime(ev.occurred_at)}</span>
                  <span className="dm-event-src">{ev.source}</span>
                  <span className="dm-chip">{t("evidence.matchedScore", { score })}</span>
                </div>
                <strong className="dm-event-title">{ev.title}</strong>
                {ev.excerpt && <pre className="ar-ev-excerpt">{ev.excerpt}</pre>}
                <div className="ar-detail-bar-l">
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={<Copy size={12} />}
                    onClick={() => void handleCopy(ev.source_ref || ev.event_id)}
                  >
                    {t("evidence.copyRef")}
                  </Button>
                  {onJumpToRawEvent && (
                    <Button
                      variant="ghost"
                      size="sm"
                      icon={<ExternalLink size={12} />}
                      onClick={() => onJumpToRawEvent(ev.event_id)}
                    >
                      {t("archive.materials")}
                    </Button>
                  )}
                </div>
              </article>
            ))
          )}
        </>
      ) : evidenceIds.length > 0 ? (
        /* Mode 1: Exact binding */
        <>
          <div className="ar-detail-bar-l">
            <EvidenceBadge mode="linked" count={evidenceIds.length} />
            <span className="ar-empty-sub">{t("evidence.exactHint")}</span>
          </div>
          <div className="ar-ev-ids" aria-label="绑定事件编号">
            {evidenceIds.map((id) => {
              const found = eventMap.has(id);
              return (
                <span
                  key={id}
                  className={found ? "ar-ev-id" : "ar-ev-id ar-ev-id--miss"}
                  title={found ? id : `${id}（未在当日原料中解析）`}
                >
                  {id}
                </span>
              );
            })}
          </div>
          {evidenceIds.map((id) => {
            const ev = eventMap.get(id);
            if (!ev) {
              return (
                <div key={id} className="ar-ev-note">
                  <code>{id}</code>：未在当前原料清单中解析到明细。
                </div>
              );
            }
            return (
              <article key={id} className="ar-ev-item">
                <div className="ar-detail-bar-l">
                  <span className="dm-event-time">{formatClockTime(ev.occurred_at)}</span>
                  <span className="dm-event-src">{ev.source}</span>
                  {ev.project && <span className="dm-event-proj">{ev.project}</span>}
                </div>
                <strong className="dm-event-title">{ev.title}</strong>
                {ev.excerpt && <pre className="ar-ev-excerpt">{ev.excerpt}</pre>}
                <div className="ar-detail-bar-l">
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={<Copy size={12} />}
                    onClick={() => void handleCopy(ev.source_ref || ev.event_id)}
                  >
                    {t("evidence.copyRef")}
                  </Button>
                  {onJumpToRawEvent && (
                    <Button
                      variant="ghost"
                      size="sm"
                      icon={<ExternalLink size={12} />}
                      onClick={() => onJumpToRawEvent(ev.event_id)}
                    >
                      {t("archive.materials")}
                    </Button>
                  )}
                </div>
              </article>
            );
          })}
        </>
      ) : (
        /* Mode 2: Empty binding */
        <>
          <div className="ar-detail-bar-l">
            <EvidenceBadge mode={folio.userEdited ? "manual" : "none"} />
          </div>
          <div className="ar-ev-note">
            <strong>本章无证据绑定</strong>
            <p style={{ margin: "6px 0 0" }}>
              {folio.userEdited ? t("evidence.humanHint") : t("evidence.unboundHint")}
            </p>
            {onRecompile && !folio.userEdited && (
              <div style={{ marginTop: 8 }}>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<RefreshCw size={13} />}
                  loading={compiling}
                  disabled={demo}
                  title={demo ? "示例模式只读" : "重新编译以精确绑定"}
                  onClick={onRecompile}
                >
                  重新编译以精确绑定
                </Button>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
};
