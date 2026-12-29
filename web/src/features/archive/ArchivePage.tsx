import React, { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import { ChevronLeft, ChevronRight, FileText } from "lucide-react";
import type {
  BundleManifestSummary,
  FolioDayV2,
  V2StateResponse,
} from "../../types/api";
import { api } from "../../api/endpoints";
import { useRouter } from "../../app/router";
import { usePrefs, type ArchiveViewMode } from "../../app/prefs";
import { useShortcut } from "../../app/shortcuts";
import { Button, IconButton, Segmented, useToast } from "../../components/ui";
import { FolioStack } from "./FolioStack";
import { WeekView } from "./WeekView";
import {
  formatDayZh,
  formatShortDay,
  getIsoWeek,
  getWeekDays,
  shiftIsoWeek,
  todayStr,
} from "../../lib/dates";
import { isDemoMode } from "../../demo/flag";
import { t } from "../../copy";
import "./archive.css";

const WeeklyReportDialog = React.lazy(() => import("./WeeklyReportDialog"));

export interface ArchivePageProps {
  state: V2StateResponse | null;
  isoWeek?: string;
  onStateChanged?: () => void;
  onOpenSettings?: (s: string) => void;
}

const WEEKDAY_SHORT = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"] as const;

function formatWeekTitle(isoWeek: string, weekDays: string[]): string {
  const match = /^(\d{4})-W(\d{1,2})$/i.exec(isoWeek);
  const year = match ? match[1] : isoWeek.slice(0, 4);
  const weekNum = match ? Number(match[2]) : "";
  const start = weekDays[0] ? formatShortDay(weekDays[0]).replace("-", ".") : "";
  const end = weekDays[6] ? formatShortDay(weekDays[6]).replace("-", ".") : "";
  return `${year} 第 ${weekNum} 周 · ${start}–${end}`;
}

export const ArchivePage: React.FC<ArchivePageProps> = ({
  state,
  isoWeek,
  onStateChanged,
}) => {
  const { route, navigate, updateQuery } = useRouter();
  const { archiveView, updatePrefs } = usePrefs();
  const { showToast } = useToast();
  const demo = isDemoMode();

  const currentIsoWeek = getIsoWeek(todayStr());

  const resolvedWeek = useMemo(() => {
    if (isoWeek) return isoWeek;
    if (state?.folios?.length) {
      const todayWeek = getIsoWeek(todayStr());
      const todayDays = new Set(getWeekDays(todayWeek));
      const hasCurrent = state.folios.some((f) => todayDays.has(f.id));
      if (!hasCurrent && demo) {
        return getIsoWeek(state.folios[0].id);
      }
    }
    return currentIsoWeek;
  }, [isoWeek, state?.folios, currentIsoWeek, demo]);

  const weekDays = useMemo(() => getWeekDays(resolvedWeek), [resolvedWeek]);
  const tracks = state?.tracks ?? state?.settings?.tracks;

  const foliosByDay = useMemo(() => {
    const map = new Map<string, FolioDayV2>();
    for (const f of state?.folios ?? []) {
      map.set(f.id, f);
    }
    return map;
  }, [state?.folios]);

  const bundlesByDay = useMemo(() => {
    const map = new Map<string, BundleManifestSummary>();
    for (const b of state?.bundles ?? []) {
      map.set(b.day, b);
    }
    return map;
  }, [state?.bundles]);

  const urlView: ArchiveViewMode | undefined =
    route.name === "archive-week" ? route.view : undefined;
  const view: ArchiveViewMode = urlView ?? archiveView;

  const pickDefaultDay = useCallback(
    (days: string[]) => {
      const today = todayStr();
      if (days.includes(today) && (foliosByDay.has(today) || bundlesByDay.has(today))) {
        return today;
      }
      for (let i = days.length - 1; i >= 0; i -= 1) {
        const d = days[i];
        if (foliosByDay.has(d) || (bundlesByDay.get(d)?.total_clean_events ?? 0) > 0) {
          return d;
        }
      }
      return days.includes(today) ? today : days[0] ?? today;
    },
    [foliosByDay, bundlesByDay]
  );

  const urlDay = route.name === "archive-week" ? route.day : undefined;
  const [activeDay, setActiveDay] = useState<string>(() =>
    urlDay && weekDays.includes(urlDay) ? urlDay : pickDefaultDay(weekDays)
  );

  useEffect(() => {
    if (urlDay && weekDays.includes(urlDay)) {
      setActiveDay(urlDay);
    } else if (!weekDays.includes(activeDay)) {
      setActiveDay(pickDefaultDay(weekDays));
    }
  }, [urlDay, weekDays, activeDay, pickDefaultDay]);

  const [reportOpen, setReportOpen] = useState(false);
  const [compilingDay, setCompilingDay] = useState<string | null>(null);
  const [progressMsg, setProgressMsg] = useState("");

  const selectDay = useCallback(
    (day: string) => {
      setActiveDay(day);
      if (route.name === "archive-week") {
        updateQuery({ day });
      }
    },
    [route.name, updateQuery]
  );

  const shiftActiveDay = useCallback(
    (delta: number) => {
      const idx = weekDays.indexOf(activeDay);
      if (idx === -1) return;
      const nextIdx = Math.max(0, Math.min(weekDays.length - 1, idx + delta));
      if (nextIdx !== idx) selectDay(weekDays[nextIdx]);
    },
    [weekDays, activeDay, selectDay]
  );

  const goWeek = useCallback(
    (nextWeek: string) => {
      navigate(`/archive/week/${encodeURIComponent(nextWeek)}?view=${view}`);
    },
    [navigate, view]
  );

  const setViewMode = useCallback(
    (next: ArchiveViewMode) => {
      updatePrefs({ archiveView: next });
      if (route.name === "archive-week") {
        updateQuery({ view: next });
      } else {
        navigate(`/archive/week/${encodeURIComponent(resolvedWeek)}?view=${next}`, {
          replace: true,
        });
      }
    },
    [updatePrefs, route.name, updateQuery, navigate, resolvedWeek]
  );

  const openDetail = useCallback(
    (day: string, tab?: "folio" | "raw", tileId?: string, evidenceTileId?: string) => {
      navigate({
        name: "archive-day",
        day,
        tab,
        tile: tileId,
        evidence: evidenceTileId,
      });
    },
    [navigate]
  );

  const handleCompileDay = useCallback(
    async (day: string) => {
      if (demo) return;
      setCompilingDay(day);
      setProgressMsg(`${formatDayZh(day)} ${t("today.compiling")}`);
      try {
        await api.folios.compileDay(day, false);
        setProgressMsg(t("today.compileSuccess", { day }));
        showToast(t("today.compileSuccess", { day }), { tone: "ok" });
        onStateChanged?.();
      } catch (err) {
        const reason = err instanceof Error ? err.message : t("common.error");
        setProgressMsg(t("today.compileFailed", { reason }));
        showToast(t("today.compileFailed", { reason }), { tone: "danger" });
      } finally {
        setCompilingDay(null);
      }
    },
    [demo, showToast, onStateChanged]
  );

  // Archive scope shortcuts (ZERO wheel hijacking!).
  useShortcut("archive", "j", () => shiftActiveDay(1), {
    description: t("archive.nextDay"),
  });
  useShortcut("archive", "k", () => shiftActiveDay(-1), {
    description: t("archive.prevDay"),
  });
  useShortcut("archive", "arrowright", () => shiftActiveDay(1), {
    description: t("archive.nextDay"),
  });
  useShortcut("archive", "arrowleft", () => shiftActiveDay(-1), {
    description: t("archive.prevDay"),
  });
  useShortcut("archive", "[", () => goWeek(shiftIsoWeek(resolvedWeek, -1)), {
    description: t("archive.prevWeek"),
  });
  useShortcut("archive", "]", () => goWeek(shiftIsoWeek(resolvedWeek, 1)), {
    description: t("archive.nextWeek"),
  });
  useShortcut(
    "archive",
    "w",
    () => setViewMode(view === "stack" ? "week" : "stack"),
    { description: t("archive.weekView") }
  );
  useShortcut("archive", "enter", () => openDetail(activeDay, "folio"), {
    description: t("archive.details"),
  });

  const weekFolios = useMemo(
    () => weekDays.map((d) => foliosByDay.get(d)).filter((f): f is FolioDayV2 => Boolean(f)),
    [weekDays, foliosByDay]
  );

  const gatewayConfigured = Boolean(
    state?.gateway &&
      (state.gateway.provider === "local_cli" ||
        (state.gateway.provider !== "offline" && state.gateway.has_api_key))
  );

  const viewTabs = [
    { value: "stack" as const, label: t("archive.cards") },
    { value: "week" as const, label: t("archive.weekView") },
  ];

  const activeIdx = weekDays.indexOf(activeDay);

  return (
    <div className="ar-page">
      <header className="ar-topbar">
        <div className="ar-week-nav">
          <IconButton
            aria-label={t("archive.prevWeek")}
            variant="secondary"
            size="sm"
            onClick={() => goWeek(shiftIsoWeek(resolvedWeek, -1))}
          >
            <ChevronLeft size={16} />
          </IconButton>
          <span className="ar-week-label">
            {formatWeekTitle(resolvedWeek, weekDays)}
          </span>
          <IconButton
            aria-label={t("archive.nextWeek")}
            variant="secondary"
            size="sm"
            onClick={() => goWeek(shiftIsoWeek(resolvedWeek, 1))}
          >
            <ChevronRight size={16} />
          </IconButton>
          <Button
            className="ar-this-week"
            variant="secondary"
            size="sm"
            onClick={() => goWeek(currentIsoWeek)}
          >
            {t("archive.thisWeek")}
          </Button>
        </div>

        <div className="ar-topbar-right">
          <Segmented
            size="sm"
            items={viewTabs}
            value={view}
            ariaLabel="切换视图"
            onChange={setViewMode}
          />
          <Button
            variant="secondary"
            size="sm"
            icon={<FileText size={14} />}
            onClick={() => setReportOpen(true)}
          >
            {t("archive.weekReport")}
          </Button>
        </div>
      </header>

      {progressMsg && (
        <div className="ar-live" aria-live="polite">
          {progressMsg}
        </div>
      )}

      <main>
        {view === "stack" ? (
          <FolioStack
            weekDays={weekDays}
            activeDay={activeDay}
            foliosByDay={foliosByDay}
            bundlesByDay={bundlesByDay}
            ledgerStates={state?.ledger}
            tracks={tracks}
            onOpenDetail={openDetail}
            onCompileDay={(d) => void handleCompileDay(d)}
            compilingDay={compilingDay}
          />
        ) : (
          <WeekView
            weekDays={weekDays}
            foliosByDay={foliosByDay}
            bundlesByDay={bundlesByDay}
            tracks={tracks}
            onOpenDay={(day, tileId) => openDetail(day, "folio", tileId)}
          />
        )}
      </main>

      <nav className="ar-strip" aria-label="本周日期">
        <IconButton
          className="ar-strip-arrow"
          aria-label={t("archive.prevDay")}
          size="sm"
          disabled={activeIdx <= 0}
          onClick={() => shiftActiveDay(-1)}
        >
          <ChevronLeft size={16} />
        </IconButton>
        <div className="ar-strip-list">
          {weekDays.map((day, idx) => {
            const folio = foliosByDay.get(day);
            const bundle = bundlesByDay.get(day);
            const isActive = day === activeDay;
            const hasRaw = Boolean(bundle && bundle.total_clean_events > 0);
            const stale = Boolean(
              folio &&
                bundle &&
                folio.bundleSha256 &&
                bundle.bundle_sha256 &&
                folio.bundleSha256 !== bundle.bundle_sha256
            );
            const dotMod = stale
              ? "ar-strip-dot--stale"
              : folio
              ? "ar-strip-dot--folio"
              : hasRaw
              ? "ar-strip-dot--raw"
              : "ar-strip-dot--empty";
            return (
              <button
                key={day}
                type="button"
                className={clsx("ar-strip-day", isActive && "is-active")}
                aria-current={isActive ? "date" : undefined}
                title={formatDayZh(day)}
                onClick={() => {
                  selectDay(day);
                  if (view === "week") openDetail(day, "folio");
                }}
              >
                <span className="ar-strip-wd">{WEEKDAY_SHORT[idx]}</span>
                <span className="ar-strip-num">{formatShortDay(day)}</span>
                <span className={clsx("ar-strip-dot", dotMod)} aria-hidden="true" />
              </button>
            );
          })}
        </div>
        <IconButton
          className="ar-strip-arrow"
          aria-label={t("archive.nextDay")}
          size="sm"
          disabled={activeIdx >= weekDays.length - 1}
          onClick={() => shiftActiveDay(1)}
        >
          <ChevronRight size={16} />
        </IconButton>
      </nav>

      {reportOpen && (
        <Suspense fallback={null}>
          <WeeklyReportDialog
            open={reportOpen}
            isoWeek={resolvedWeek}
            weekDays={weekDays}
            folios={weekFolios}
            tracks={tracks}
            gatewayConfigured={gatewayConfigured}
            onClose={() => setReportOpen(false)}
            onGatewayConfigured={onStateChanged}
          />
        </Suspense>
      )}
    </div>
  );
};
