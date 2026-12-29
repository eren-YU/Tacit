import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowRight, PauseCircle, RefreshCw } from "lucide-react";
import { api } from "../../api/endpoints";
import { invalidateTags, useResource } from "../../api/resource";
import { Link, useRouter } from "../../app/router";
import { buildPath } from "../../app/routes";
import { StatusBadge } from "../../components/domain";
import { Button, ErrorState, useToast } from "../../components/ui";
import { t } from "../../copy";
import { isDemoMode } from "../../demo/flag";
import { formatDayZh, todayStr } from "../../lib/dates";
import type { CurationAction, SubstrateEventRow, V2StateResponse } from "../../types/api";
import { AgentActivityFeed } from "./AgentActivityFeed";
import { BatonCard } from "./BatonCard";
import { CompileButton } from "./CompileButton";
import { EventTimeline, type TimelineFilter } from "./EventTimeline";
import { NoisePanel } from "./NoisePanel";
import { QuickLog } from "./QuickLog";
import { TodoList } from "./TodoList";
import { WeeklyCompoundCard } from "./WeeklyCompoundCard";
import "./today.css";

const READ_ONLY_TITLE = "示例模式只读";

export interface TodayPageProps {
  state: V2StateResponse | null;
  scanProgress?: { stage: string; pct: number } | null;
  onStateChanged?: () => void;
  onOpenSettings?: (section: string) => void;
}

function parseFilter(raw?: string): TimelineFilter {
  if (raw === "A" || raw === "B" || raw === "C" || raw === "star") return raw;
  return "all";
}

function stampTier(rows: SubstrateEventRow[], tier: "A" | "B" | "C"): SubstrateEventRow[] {
  return rows.map((row) => (row.tier ? row : { ...row, tier }));
}

export const TodayPage: React.FC<TodayPageProps> = ({
  state,
  scanProgress = null,
  onStateChanged,
  onOpenSettings,
}) => {
  const { route, updateQuery } = useRouter();
  const { showToast } = useToast();
  const readOnly = isDemoMode();

  const day =
    readOnly && state?.bundles?.[0]?.day ? state.bundles[0].day : todayStr();

  const routeFilter = route.name === "today" ? parseFilter(route.filter) : "all";
  const highlightEventId = route.name === "today" ? route.event : undefined;

  const [filter, setFilter] = useState<TimelineFilter>(routeFilter);
  const [curationOverride, setCurationOverride] = useState<Record<string, string>>({});
  const [scanning, setScanning] = useState(false);

  useEffect(() => {
    setFilter(routeFilter);
  }, [routeFilter]);

  const substrateRes = useResource(
    `substrate:${day}`,
    () => api.substrate.getDay(day, true),
    { tags: ["substrate", `substrate:${day}`] }
  );

  const todosRes = useResource(
    `todos:${day}`,
    () => api.todos.list(day),
    { tags: ["todos", `todos:${day}`] }
  );

  const substrate = substrateRes.data;
  const todosPayload = todosRes.data ?? substrate?.todos;

  const events = useMemo(() => {
    if (!substrate) return [];
    return [
      ...stampTier(substrate.proofs || [], "A"),
      ...stampTier(substrate.decisions || [], "B"),
      ...stampTier(substrate.open_leads || [], "C"),
    ];
  }, [substrate]);

  const filteredRows = substrate?.filtered ?? [];
  const mergedCuration = useMemo(
    () => ({ ...(substrate?.curation || {}), ...curationOverride }),
    [substrate?.curation, curationOverride]
  );

  const projects = useMemo(() => {
    const set = new Set<string>(substrate?.manifest?.projects || []);
    for (const ev of events) {
      if (ev.project) set.add(ev.project);
    }
    return Array.from(set);
  }, [substrate?.manifest?.projects, events]);

  const todayFolio = state?.folios?.find((f) => f.id === day) ?? null;
  const isCompiled = Boolean(todayFolio);
  const ledgerStatus =
    state?.ledger?.[day] ?? todayFolio?.ledgerState ?? "settling";

  const handleFilterChange = (next: TimelineFilter) => {
    setFilter(next);
    updateQuery({ filter: next === "all" ? null : next });
  };

  const refreshSubstrate = useCallback(() => {
    setCurationOverride({});
    invalidateTags(["substrate", `substrate:${day}`]);
    void substrateRes.refetch();
  }, [day, substrateRes]);

  const handleCurate = async (eventId: string, action: CurationAction) => {
    if (readOnly) return;
    const prevAction = (mergedCuration[eventId] as CurationAction) || "normal";
    setCurationOverride((prev) => ({ ...prev, [eventId]: action }));

    try {
      await api.substrate.curate(day, eventId, action);
      invalidateTags(["substrate", `substrate:${day}`]);
      showToast({
        message: action === "rescue" ? t("today.filteredRescued") : t("today.curateUpdated"),
        tone: "ok",
        action: {
          label: t("common.undo"),
          onClick: () => {
            setCurationOverride((prev) => ({ ...prev, [eventId]: prevAction }));
            void api.substrate
              .curate(day, eventId, prevAction)
              .then(() => {
                invalidateTags(["substrate", `substrate:${day}`]);
                void substrateRes.refetch();
              })
              .catch(() => {
                showToast({ message: t("common.error"), tone: "danger" });
              });
          },
        },
      });
    } catch {
      setCurationOverride((prev) => ({ ...prev, [eventId]: prevAction }));
      showToast({ message: t("common.saveFailed"), tone: "danger" });
    }
  };

  const handleScanNow = async () => {
    if (readOnly || scanning) return;
    setScanning(true);
    try {
      const scanRes = await api.substrate.scan(7, false);
      const next = await substrateRes.refetch();
      onStateChanged?.();
      const found =
        typeof scanRes?.clean_events === "number"
          ? scanRes.clean_events
          : next?.manifest?.total_clean_events ?? events.length;
      showToast({
        message: t("today.scanDone", { count: found }),
        tone: "ok",
      });
    } catch {
      showToast({ message: t("common.error"), tone: "danger" });
    } finally {
      setScanning(false);
    }
  };

  const rawCount = substrate?.manifest?.total_clean_events ?? events.length;
  const filteredCount = substrate?.manifest?.filtered_count ?? filteredRows.length;
  const paused = Boolean(state?.settings?.collection_paused);
  const hooksInstalled = state?.hooks_installed ?? true;

  return (
    <div className="td-page">
      <header className="td-header">
        <div className="td-header-main">
          <div className="td-title-row">
            <h1 className="td-date">{formatDayZh(day)}</h1>
            <StatusBadge status={ledgerStatus} />
          </div>
          <div className="td-counts">
            <span>{`${rawCount} 条原料`}</span>
            <span aria-hidden="true">·</span>
            <span>{t("today.filteredCount", { count: filteredCount })}</span>
            {readOnly && (
              <>
                <span aria-hidden="true">·</span>
                <span title={READ_ONLY_TITLE}>{READ_ONLY_TITLE}</span>
              </>
            )}
          </div>
        </div>

        <div className="td-header-actions">
          {isCompiled && (
            <Link
              className="td-folio-link"
              to={buildPath({ name: "archive-day", day })}
            >
              <span>查看今日日报</span>
              <ArrowRight size={14} aria-hidden="true" />
            </Link>
          )}
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshCw size={14} />}
            loading={scanning}
            disabled={readOnly}
            title={readOnly ? READ_ONLY_TITLE : undefined}
            onClick={() => void handleScanNow()}
          >
            {scanning ? t("today.scanning") : t("today.scanNow")}
          </Button>
          <CompileButton
            day={day}
            gateway={state?.gateway}
            isCompiled={isCompiled}
            readOnly={readOnly}
            onCompiled={() => {
              onStateChanged?.();
              refreshSubstrate();
            }}
            onGatewayConfigured={() => onStateChanged?.()}
          />
        </div>
      </header>

      {scanProgress && (
        <div className="td-banner td-banner-info" aria-live="polite">
          <div className="td-progress-wrap">
            <div className="td-progress-head">
              <span>{scanProgress.stage || t("today.scanning")}</span>
              <span>{`${Math.max(0, Math.min(100, Math.round(scanProgress.pct)))}%`}</span>
            </div>
            <div className="td-progress-track">
              <div
                className="td-progress-bar"
                style={{ width: `${Math.max(0, Math.min(100, scanProgress.pct))}%` }}
              />
            </div>
          </div>
        </div>
      )}

      {paused && (
        <div className="td-banner" role="status">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <PauseCircle size={15} aria-hidden="true" />
            <span>后台采集已暂停，当前不会自动扫描新原料。</span>
          </span>
          {onOpenSettings ? (
            <button
              type="button"
              className="td-banner-link"
              onClick={() => onOpenSettings("automation")}
            >
              前往恢复 →
            </button>
          ) : (
            <Link
              className="td-banner-link"
              to={buildPath({ name: "settings", section: "automation" })}
            >
              前往恢复 →
            </Link>
          )}
        </div>
      )}

      {substrateRes.error && !substrate ? (
        <ErrorState
          message={substrateRes.error.message}
          onRetry={() => void substrateRes.refetch()}
        />
      ) : (
        <div className="td-grid">
          <aside className="td-rail">
            <BatonCard
              baton={todosPayload?.baton || ""}
              fromDay={todosPayload?.baton_from_day || ""}
              loading={todosRes.loading && !todosPayload}
            />
            <TodoList
              day={day}
              todos={todosPayload?.todos || []}
              readOnly={readOnly}
              loading={todosRes.loading && !todosPayload}
              onChanged={() => invalidateTags(["todos", `todos:${day}`])}
            />
            <QuickLog
              day={day}
              projects={projects}
              readOnly={readOnly}
              onLogged={refreshSubstrate}
            />
            <AgentActivityFeed
              day={day}
              hooksInstalled={hooksInstalled}
              readOnly={readOnly}
            />
            <WeeklyCompoundCard />
          </aside>

          <div className="td-main">
            <EventTimeline
              events={events}
              curation={mergedCuration}
              filter={filter}
              onFilterChange={handleFilterChange}
              onCurate={(id, act) => void handleCurate(id, act)}
              highlightEventId={highlightEventId}
              readOnly={readOnly}
              configuredTracks={state?.tracks}
            />
            <NoisePanel
              filtered={filteredRows}
              onRescue={(id) => void handleCurate(id, "rescue")}
              readOnly={readOnly}
            />
          </div>
        </div>
      )}
    </div>
  );
};
