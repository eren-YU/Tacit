import React, { useMemo } from "react";
import { ArrowRight, FileStack, Sparkles } from "lucide-react";
import type {
  BundleManifestSummary,
  FolioDayV2,
  TrackConfigItem,
} from "../../types/api";
import { FolioCard, SpectrumStrip, TierTag } from "../../components/domain";
import { Button } from "../../components/ui";
import { formatDayZh } from "../../lib/dates";
import { isDemoMode } from "../../demo/flag";

export interface FolioStackProps {
  weekDays: string[];
  activeDay: string;
  foliosByDay: Map<string, FolioDayV2>;
  bundlesByDay: Map<string, BundleManifestSummary>;
  ledgerStates?: Record<string, string>;
  tracks?: readonly TrackConfigItem[];
  onOpenDetail: (
    day: string,
    tab?: "folio" | "raw",
    tileId?: string,
    evidenceTileId?: string
  ) => void;
  onCompileDay: (day: string) => void;
  compilingDay?: string | null;
}

function computeHasNewRaw(
  folio: FolioDayV2 | undefined,
  bundle: BundleManifestSummary | undefined
): boolean {
  if (!folio || !bundle) return false;
  if (folio.bundleSha256 && bundle.bundle_sha256) {
    return folio.bundleSha256 !== bundle.bundle_sha256;
  }
  if (folio.compiledAt && bundle.updated_at) {
    return bundle.updated_at > folio.compiledAt;
  }
  return false;
}

export const FolioStack: React.FC<FolioStackProps> = ({
  weekDays,
  activeDay,
  foliosByDay,
  bundlesByDay,
  ledgerStates,
  tracks,
  onOpenDetail,
  onCompileDay,
  compilingDay,
}) => {
  const demo = isDemoMode();
  const folio = foliosByDay.get(activeDay);
  const bundle = bundlesByDay.get(activeDay);
  const isCompiling = compilingDay === activeDay;

  // Strictly at most 2 decorative background cards below TopNav.
  const backCount = useMemo(() => {
    const others = weekDays.filter(
      (day) =>
        day !== activeDay &&
        (foliosByDay.has(day) || (bundlesByDay.get(day)?.total_clean_events ?? 0) > 0)
    );
    return Math.min(2, others.length);
  }, [weekDays, activeDay, foliosByDay, bundlesByDay]);

  const hasRaw = Boolean(bundle && bundle.total_clean_events > 0);
  const ledgerState = folio ? ledgerStates?.[activeDay] ?? folio.ledgerState : undefined;
  const hasNewRaw = computeHasNewRaw(folio, bundle);

  return (
    <div className="ar-stack">
      {backCount >= 2 && (
        <div className="ar-stack-back ar-stack-back--2" aria-hidden="true" />
      )}
      {backCount >= 1 && (
        <div className="ar-stack-back ar-stack-back--1" aria-hidden="true" />
      )}

      <div className="ar-stack-front">
        {folio ? (
          <FolioCard
            folio={folio}
            tracks={tracks}
            isDemo={demo}
            ledgerState={ledgerState}
            hasNewRaw={hasNewRaw}
            onOpenDetail={(f) => onOpenDetail(f.id, "folio")}
            onOpenRaw={(f) => onOpenDetail(f.id, "raw")}
            onTileClick={(f, tile) => onOpenDetail(f.id, "folio", tile.id)}
            onEvidenceClick={(f, tile) =>
              onOpenDetail(f.id, "folio", tile.id, tile.id)
            }
          />
        ) : hasRaw && bundle ? (
          <section className="ar-raw-card" aria-label={`${formatDayZh(activeDay)} 未编译原料`}>
            <header className="ar-raw-head">
              <div>
                <h2 className="ar-raw-date">{formatDayZh(activeDay)}</h2>
              </div>
              <div className="ar-raw-tiers">
                <span className="ar-raw-tier-item">
                  <TierTag tier="A" compact />
                  <span>{bundle.tier_a_count}</span>
                </span>
                <span className="ar-raw-tier-item">
                  <TierTag tier="B" compact />
                  <span>{bundle.tier_b_count}</span>
                </span>
                <span className="ar-raw-tier-item">
                  <TierTag tier="C" compact />
                  <span>{bundle.tier_c_count}</span>
                </span>
              </div>
            </header>

            <p className="ar-empty-sub">
              当日已采集 {bundle.total_clean_events} 条有效原料，尚未编译为档案卡片。
            </p>

            {bundle.spectrum.length > 0 && (
              <SpectrumStrip segments={bundle.spectrum} tracks={tracks} />
            )}

            {bundle.projects.length > 0 && (
              <div className="ar-raw-projects" aria-label="涉及项目">
                {bundle.projects.slice(0, 8).map((proj) => (
                  <span key={proj} className="ar-raw-proj">
                    {proj}
                  </span>
                ))}
              </div>
            )}

            <div className="ar-raw-actions">
              <Button
                variant="primary"
                icon={<Sparkles size={15} />}
                loading={isCompiling}
                disabled={demo}
                title={demo ? "示例模式只读" : "编译当日档案卡片"}
                onClick={() => onCompileDay(activeDay)}
              >
                编译
              </Button>
              <Button
                variant="secondary"
                icon={<FileStack size={15} />}
                onClick={() => onOpenDetail(activeDay, "raw")}
              >
                查看原料
              </Button>
              <Button
                variant="ghost"
                icon={<ArrowRight size={15} />}
                onClick={() => onOpenDetail(activeDay, "folio")}
              >
                打开详情
              </Button>
            </div>
          </section>
        ) : (
          <section className="ar-empty-card" aria-label={`${formatDayZh(activeDay)} 空记录`}>
            <h2 className="ar-empty-title">这天没有记录</h2>
            <p className="ar-empty-sub">{formatDayZh(activeDay)} 暂无已编译卡片或原始事件。</p>
          </section>
        )}
      </div>
    </div>
  );
};
