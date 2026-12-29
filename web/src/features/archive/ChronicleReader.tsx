import React from "react";
import clsx from "clsx";
import { Copy, Link2 } from "lucide-react";
import type { FolioDayV2, FolioTileV2, TrackConfigItem } from "../../types/api";
import { EvidenceBadge, SpectrumStrip, TrackTag, type EvidenceMode } from "../../components/domain";
import { Button, Input, Textarea } from "../../components/ui";
import { t } from "../../copy";

export interface ChronicleReaderProps {
  folio: FolioDayV2;
  draft: FolioDayV2;
  editing: boolean;
  activeTileId?: string;
  tracks?: readonly TrackConfigItem[];
  onSelectTile: (tileId: string) => void;
  onOpenEvidence: (tileId: string) => void;
  onChangeDraft: (next: FolioDayV2) => void;
  onCopyResumeCmd: (cmd: string) => void;
}

function getTileEvidenceMode(folio: FolioDayV2, tile: FolioTileV2): EvidenceMode {
  const hasIds = (tile.evidenceIds?.length ?? 0) > 0;
  if (folio.evidence?.legacy) return "fuzzy";
  if (hasIds) return "linked";
  if (folio.userEdited) return "manual";
  return "none";
}

export const ChronicleReader: React.FC<ChronicleReaderProps> = ({
  folio,
  draft,
  editing,
  activeTileId,
  tracks,
  onSelectTile,
  onOpenEvidence,
  onChangeDraft,
  onCopyResumeCmd,
}) => {
  const source = editing ? draft : folio;
  const visibleTrackKeys = Array.from(
    new Set([
      ...source.spectrum.map((s) => s[2]),
      ...source.tiles.map((item) => item.track),
    ])
  );

  const updateTile = (tileId: string, patch: Partial<FolioTileV2>) => {
    onChangeDraft({
      ...draft,
      tiles: draft.tiles.map((item) => (item.id === tileId ? { ...item, ...patch } : item)),
    });
  };

  return (
    <div className="ar-reader">
      <header className="ar-hero">
        {editing ? (
          <>
            <Input
              label="标题"
              value={draft.headline}
              onChange={(e) => onChangeDraft({ ...draft, headline: e.target.value })}
            />
            <Textarea
              label="当日主旨"
              rows={2}
              value={draft.dayThesis}
              onChange={(e) => onChangeDraft({ ...draft, dayThesis: e.target.value })}
            />
            <Textarea
              label="当日总览"
              rows={3}
              value={draft.dayOverview}
              onChange={(e) => onChangeDraft({ ...draft, dayOverview: e.target.value })}
            />
          </>
        ) : (
          <>
            <h1 className="ar-hero-title">{source.headline}</h1>
            {source.dayThesis && <p className="ar-hero-thesis">{source.dayThesis}</p>}
            {source.dayOverview && <p className="ar-narrative">{source.dayOverview}</p>}
          </>
        )}

        {source.dayStats.length > 0 && (
          <div className="ar-stats">
            {source.dayStats.map((stat, idx) => (
              <span key={`${stat.k}-${idx}`} className="ar-stat">
                <strong>{stat.v}</strong>
                <span>{stat.k}</span>
              </span>
            ))}
          </div>
        )}

        {source.spectrum.length > 0 && (
          <SpectrumStrip segments={source.spectrum} tracks={tracks} />
        )}
      </header>

      {source.tiles.map((tile) => {
        const isActive = activeTileId === tile.id;
        const evMode = getTileEvidenceMode(source, tile);
        const evCount = tile.evidenceIds?.length ?? 0;
        return (
          <article
            key={tile.id}
            id={`chapter-${tile.id}`}
            className={clsx("ar-chapter", isActive && "is-active")}
            onClick={() => onSelectTile(tile.id)}
          >
            <div className="ar-chapter-meta">
              <div className="ar-detail-bar-l">
                <TrackTag
                  track={tile.track}
                  tracks={tracks}
                  visibleKeys={visibleTrackKeys}
                />
                {tile.timeSpan && <span className="dm-tile-time">{tile.timeSpan}</span>}
              </div>
              {tile.metric && <span className="dm-tile-metric">{tile.metric}</span>}
            </div>

            {editing ? (
              <>
                <Input
                  label="章节标题"
                  value={tile.title}
                  onChange={(e) => updateTile(tile.id, { title: e.target.value })}
                />
                <Textarea
                  label="摘要"
                  rows={2}
                  value={tile.summary}
                  onChange={(e) => updateTile(tile.id, { summary: e.target.value })}
                />
                <Textarea
                  label={t("archive.narrativeLabel")}
                  rows={4}
                  value={tile.narrative.join("\n\n")}
                  onChange={(e) =>
                    updateTile(tile.id, {
                      narrative: e.target.value
                        .split(/\n{2,}/)
                        .map((p) => p.trim())
                        .filter(Boolean),
                    })
                  }
                />
                <Textarea
                  label={t("archive.tacitLawLabel")}
                  rows={2}
                  value={tile.tacitLaw}
                  onChange={(e) => updateTile(tile.id, { tacitLaw: e.target.value })}
                />
              </>
            ) : (
              <>
                <h2 className="ar-chapter-title">{tile.title}</h2>
                {(tile.origin || tile.pivot || tile.outcome) && (
                  <div className="ar-flow">
                    {[tile.origin, tile.pivot, tile.outcome].filter(Boolean).join(" → ")}
                  </div>
                )}
                {tile.summary && <p className="ar-hero-thesis">{tile.summary}</p>}
                {tile.narrative.map((para, idx) => (
                  <p key={idx} className="ar-narrative">
                    {para}
                  </p>
                ))}
                {tile.proofLines.length > 0 && (
                  <pre className="ar-proof" aria-label={t("archive.proofLabel")}>
                    {tile.proofLines.map((line, idx) => (
                      <div key={idx} className={`ar-proof-${line.t}`}>
                        {line.s}
                      </div>
                    ))}
                  </pre>
                )}
                {tile.tacitLaw && (
                  <aside className="ar-law">
                    <strong>{t("archive.tacitLawLabel")}：</strong>
                    {tile.tacitLaw}
                  </aside>
                )}
                {tile.starText && (
                  <p className="ar-empty-sub">
                    <strong>{t("archive.starTextLabel")}：</strong>
                    {tile.starText}
                  </p>
                )}
              </>
            )}

            <div className="dm-tile-foot">
              <span className="dm-tile-file" title={tile.proofFile || undefined}>
                {tile.proofFile || "—"}
              </span>
              <EvidenceBadge
                count={evCount}
                mode={evMode}
                label={evMode === "fuzzy" ? "模糊匹配（旧版日报）" : undefined}
                onClick={() => onOpenEvidence(tile.id)}
              />
              <Button
                variant="ghost"
                size="sm"
                icon={<Link2 size={13} />}
                onClick={(ev) => {
                  ev.stopPropagation();
                  onOpenEvidence(tile.id);
                }}
              >
                {t("archive.openEvidence")}
              </Button>
            </div>

            {tile.resumeCmd && (
              <div className="ar-cmd">
                <code>{tile.resumeCmd}</code>
                <Button
                  variant="ghost"
                  size="sm"
                  icon={<Copy size={13} />}
                  onClick={(ev) => {
                    ev.stopPropagation();
                    onCopyResumeCmd(tile.resumeCmd);
                  }}
                >
                  {t("common.copy")}
                </Button>
              </div>
            )}
          </article>
        );
      })}

      <section className="ar-loops">
        <h2 className="ar-ev-title">{t("today.openLoops")}</h2>
        {editing ? (
          <Textarea
            rows={3}
            value={draft.openLoops.join("\n")}
            onChange={(e) =>
              onChangeDraft({
                ...draft,
                openLoops: e.target.value
                  .split("\n")
                  .map((l) => l.trim())
                  .filter(Boolean),
              })
            }
          />
        ) : source.openLoops.length > 0 ? (
          <ul>
            {source.openLoops.map((loop, idx) => (
              <li key={idx}>{loop}</li>
            ))}
          </ul>
        ) : (
          <p className="ar-empty-sub">{t("common.none")}</p>
        )}

        <h2 className="ar-ev-title">{t("today.nextFirstCut")}</h2>
        {editing ? (
          <Textarea
            rows={2}
            value={draft.nextFirstCut}
            onChange={(e) => onChangeDraft({ ...draft, nextFirstCut: e.target.value })}
          />
        ) : (
          <p className="ar-narrative">{source.nextFirstCut || "—"}</p>
        )}
      </section>
    </div>
  );
};
