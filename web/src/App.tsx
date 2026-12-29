import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CampaignRiverView } from "./components/folio/CampaignRiverView";
import { ChroniclePage } from "./components/folio/ChroniclePage";
import { CrystallizeModal } from "./components/folio/CrystallizeModal";
import { EvidenceDrawer } from "./components/folio/EvidenceDrawer";
import { FirstRunWizardModal } from "./components/folio/FirstRunWizardModal";
import { FolioStackView } from "./components/folio/FolioStackView";
import { HistorySearchModal } from "./components/folio/HistorySearchModal";
import { SettingsPage } from "./components/folio/SettingsPage";
import { SPECIMEN_FOLIOS } from "./data/specimenFolios";
import { folioApi } from "./lib/folioApi";
import {
  buildWeekSlots,
  getMondayOfWeek,
  getTodayIso,
  shiftWeekMonday,
} from "./lib/markdownExport";
import type {
  FolioDayV2,
  FolioTileV2,
  OnboardingCompleteResponse,
  SettingsSectionId,
  V2StateResponse,
} from "./types/folio";
import { DEFAULT_TRACKS } from "./types/folio";

const SPECIMEN_ANCHOR_DAY = "2026-12-25";
const SPECIMEN_MAX_DAY = "2026-12-27";

export default function App() {
  const [theme, setTheme] = useState<"void" | "paper">(() => {
    try {
      return localStorage.getItem("tacit-folio-theme") === "paper" ? "paper" : "void";
    } catch {
      return "void";
    }
  });
  const [state, setState] = useState<V2StateResponse | null>(null);
  const [sourceMode, setSourceMode] = useState<"live" | "specimen">("live");
  const [viewMode, setViewMode] = useState<"stack" | "river">("stack");

  const todayIso = getTodayIso();
  const [weekMonday, setWeekMonday] = useState<string>(() => getMondayOfWeek(todayIso));
  const [selectedDay, setSelectedDay] = useState<string>(todayIso);

  const [chronicleOpen, setChronicleOpen] = useState(false);
  const [chronicleDay, setChronicleDay] = useState<FolioDayV2 | null>(null);
  const [chronicleFocusTileId, setChronicleFocusTileId] = useState<string | null>(null);

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsSection, setSettingsSection] = useState<SettingsSectionId>("gateway");
  const [wizardOpen, setWizardOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [crystalOpen, setCrystalOpen] = useState(false);

  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [evidenceDay, setEvidenceDay] = useState("");
  const [evidenceTile, setEvidenceTile] = useState<FolioTileV2 | null>(null);

  const [flippedDay, setFlippedDay] = useState<string | null>(null);
  const [scanning, setScanning] = useState(false);

  const [toastMsg, setToastMsg] = useState("");
  const [toastShow, setToastShow] = useState(false);
  const toastTimer = useRef<number | null>(null);
  const wheelLock = useRef<number>(0);
  const initializedWeekRef = useRef(false);
  const autoScanRanRef = useRef(false);
  const autoWizardCheckedRef = useRef(false);

  const showToast = useCallback((msg: string, durationMs = 2100) => {
    setToastMsg(msg);
    setToastShow(true);
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToastShow(false), durationMs);
  }, []);

  const copyText = useCallback(
    (text: string, label: string) => {
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(text).catch(() => {});
      }
      showToast(`✓ 已复制${label}`);
    },
    [showToast]
  );

  const findLatestLiveDay = useCallback((next: V2StateResponse): string | null => {
    const days = [...next.folios.map((d) => d.id), ...next.bundles.map((b) => b.day)];
    if (!days.length) return null;
    return [...new Set(days)].sort((a, b) => b.localeCompare(a))[0];
  }, []);

  const loadState = useCallback(
    async (silent = false) => {
      try {
        const next = await folioApi.getState();
        setState(next);

        if (!initializedWeekRef.current) {
          initializedWeekRef.current = true;
          const latest = findLatestLiveDay(next);
          if (latest) {
            setWeekMonday(getMondayOfWeek(latest));
            setSelectedDay(latest);
          } else {
            const curToday = getTodayIso();
            setWeekMonday(getMondayOfWeek(curToday));
            setSelectedDay(curToday);
          }
        }

        if (!autoWizardCheckedRef.current) {
          autoWizardCheckedRef.current = true;
          if (
            next.onboarding_completed === false &&
            next.folios.length === 0 &&
            next.bundles.length === 0
          ) {
            setWizardOpen(true);
          }
        }

        // Auto free background scan (once per session)
        if (!autoScanRanRef.current) {
          autoScanRanRef.current = true;
          const autoEnabled = next.settings?.auto_scan_enabled !== false;
          const paused = Boolean(next.settings?.collection_paused);
          if (autoEnabled && !paused) {
            const intervalMin = Math.max(5, Number(next.settings?.auto_scan_interval_minutes || 15));
            const lastTs = next.last_substrate_scan_at ? Date.parse(next.last_substrate_scan_at) : NaN;
            const stale = Number.isNaN(lastTs) || Date.now() - lastTs > intervalMin * 60_000;
            if (stale) {
              folioApi
                .scanSubstrate(7, false)
                .then(() => folioApi.getState())
                .then((refreshed) => setState(refreshed))
                .catch(() => {
                  // Silent background scan should never interrupt the user with errors
                });
            }
          }
        }
      } catch (err) {
        if (!silent) {
          showToast(`读取状态失败：${err instanceof Error ? err.message : String(err)}`);
        }
      }
    },
    [findLatestLiveDay, showToast]
  );

  useEffect(() => {
    void loadState(false);
  }, [loadState]);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      localStorage.setItem("tacit-folio-theme", theme);
    } catch {
      // ignore storage failures
    }
  }, [theme]);

  const toggleTheme = useCallback(() => {
    setTheme((prev) => (prev === "void" ? "paper" : "void"));
  }, []);

  const isSpecimen = sourceMode === "specimen";
  const liveFolios = useMemo(() => state?.folios || [], [state?.folios]);
  const liveBundles = useMemo(() => state?.bundles || [], [state?.bundles]);
  const displayFolios = isSpecimen ? SPECIMEN_FOLIOS : liveFolios;
  const activeTracks = useMemo(
    () => (state?.tracks && state.tracks.length > 0 ? state.tracks : DEFAULT_TRACKS),
    [state?.tracks]
  );

  const effectiveToday = isSpecimen ? SPECIMEN_MAX_DAY : todayIso;
  const currentAnchorMonday = isSpecimen ? getMondayOfWeek(SPECIMEN_ANCHOR_DAY) : getMondayOfWeek(todayIso);

  const weekSlots = useMemo(() => buildWeekSlots(weekMonday, effectiveToday), [weekMonday, effectiveToday]);
  const weekStart = weekSlots[0].day;
  const weekEnd = weekSlots[6].day;

  const weekFolios = useMemo(
    () =>
      displayFolios
        .filter((d) => d.id >= weekStart && d.id <= weekEnd)
        .sort((a, b) => b.id.localeCompare(a.id)),
    [displayFolios, weekStart, weekEnd]
  );

  const weekBundles = useMemo(
    () =>
      isSpecimen
        ? []
        : liveBundles
            .filter((b) => b.day >= weekStart && b.day <= weekEnd)
            .sort((a, b) => b.day.localeCompare(a.day)),
    [isSpecimen, liveBundles, weekStart, weekEnd]
  );

  const hasFolioSet = useMemo(() => new Set(displayFolios.map((d) => d.id)), [displayFolios]);
  const hasBundleSet = useMemo(
    () => new Set(isSpecimen ? [] : liveBundles.map((b) => b.day)),
    [isSpecimen, liveBundles]
  );

  // Ordered active non-future days inside the selected week (newest first)
  const activeDaysInWeek = useMemo(() => {
    if (isSpecimen) return weekFolios.map((d) => d.id);
    const merged = new Set<string>([...weekFolios.map((d) => d.id), ...weekBundles.map((b) => b.day)]);
    return [...merged].filter((d) => d <= todayIso).sort((a, b) => b.localeCompare(a));
  }, [isSpecimen, weekFolios, weekBundles, todayIso]);

  const pickBestDayInWeek = useCallback(
    (mon: string, mode: "live" | "specimen") => {
      const slots = buildWeekSlots(mon, mode === "specimen" ? SPECIMEN_MAX_DAY : getTodayIso());
      const start = slots[0].day;
      const end = slots[6].day;
      const fols = mode === "specimen" ? SPECIMEN_FOLIOS : liveFolios;
      const buns = mode === "specimen" ? [] : liveBundles;
      const maxDay = mode === "specimen" ? SPECIMEN_MAX_DAY : getTodayIso();
      const merged = new Set<string>([
        ...fols.filter((d) => d.id >= start && d.id <= end).map((d) => d.id),
        ...buns.filter((b) => b.day >= start && b.day <= end).map((b) => b.day),
      ]);
      const activeIds = [...merged].filter((d) => d <= maxDay).sort((a, b) => b.localeCompare(a));
      if (activeIds.length > 0) return activeIds[0];
      const curToday = getTodayIso();
      if (mode === "live" && curToday >= start && curToday <= end) return curToday;
      return start;
    },
    [liveFolios, liveBundles]
  );

  const selectDay = useCallback((dayStr: string) => {
    setSelectedDay(dayStr);
    setFlippedDay(null);
  }, []);

  const handleShiftWeek = useCallback(
    (delta: number) => {
      const nextMon = shiftWeekMonday(weekMonday, delta);
      if (!isSpecimen && nextMon > getMondayOfWeek(todayIso)) return;
      setWeekMonday(nextMon);
      selectDay(pickBestDayInWeek(nextMon, sourceMode));
      setViewMode("stack");
    },
    [weekMonday, isSpecimen, todayIso, pickBestDayInWeek, sourceMode, selectDay]
  );

  const handleJumpThisWeek = useCallback(() => {
    const mon = isSpecimen ? getMondayOfWeek(SPECIMEN_ANCHOR_DAY) : getMondayOfWeek(todayIso);
    setWeekMonday(mon);
    selectDay(pickBestDayInWeek(mon, sourceMode));
    setViewMode("stack");
  }, [isSpecimen, todayIso, pickBestDayInWeek, sourceMode, selectDay]);

  const switchSourceMode = useCallback(
    (nextMode: "live" | "specimen") => {
      setSourceMode(nextMode);
      setViewMode("stack");
      setFlippedDay(null);
      if (nextMode === "specimen") {
        setWeekMonday(getMondayOfWeek(SPECIMEN_ANCHOR_DAY));
        setSelectedDay(SPECIMEN_ANCHOR_DAY);
      } else {
        const latest = state ? findLatestLiveDay(state) : null;
        const target = latest || getTodayIso();
        setWeekMonday(getMondayOfWeek(target));
        setSelectedDay(target);
      }
    },
    [state, findLatestLiveDay]
  );

  const openChronicle = useCallback((day: FolioDayV2, tileId: string | null) => {
    setWeekMonday(getMondayOfWeek(day.id));
    setSelectedDay(day.id);
    setChronicleDay(day);
    setChronicleFocusTileId(tileId);
    setChronicleOpen(true);
  }, []);

  const closeChronicle = useCallback(() => {
    setChronicleOpen(false);
    setEvidenceOpen(false);
  }, []);

  const openSettings = useCallback((section: SettingsSectionId = "gateway") => {
    setSettingsSection(section);
    setSettingsOpen(true);
  }, []);

  const openEvidence = useCallback((dayStr: string, tile: FolioTileV2) => {
    setEvidenceDay(dayStr);
    setEvidenceTile(tile);
    setEvidenceOpen(true);
  }, []);

  const handleSelectDayFromSearch = useCallback(
    (dayStr: string, tileId?: string | null) => {
      const target = displayFolios.find((d) => d.id === dayStr) || liveFolios.find((d) => d.id === dayStr);
      setSearchOpen(false);
      setWeekMonday(getMondayOfWeek(dayStr));
      setSelectedDay(dayStr);
      if (target) {
        setChronicleDay(target);
        setChronicleFocusTileId(tileId || null);
        setChronicleOpen(true);
      } else {
        setViewMode("stack");
        showToast(`已定位至 ${dayStr}`);
      }
    },
    [displayFolios, liveFolios, showToast]
  );

  const handleFolioUpdated = useCallback(
    (updated: FolioDayV2) => {
      setChronicleDay(updated);
      setState((prev) => {
        if (!prev) return prev;
        const exists = prev.folios.some((f) => f.id === updated.id);
        const nextFolios = exists
          ? prev.folios.map((f) => (f.id === updated.id ? updated : f))
          : [updated, ...prev.folios].sort((a, b) => b.id.localeCompare(a.id));
        return { ...prev, folios: nextFolios };
      });
      void loadState(true);
    },
    [loadState]
  );

  const handleCompileDay = useCallback(
    async (day: string, force = false): Promise<FolioDayV2> => {
      const res = await folioApi.compileDay(day, force);
      handleFolioUpdated(res.folio);
      showToast(`✓ 已编译 ${day}`);
      return res.folio;
    },
    [handleFolioUpdated, showToast]
  );

  const handleRescan14 = useCallback(async () => {
    setScanning(true);
    try {
      await folioApi.scanSubstrate(14, true);
      await loadState(false);
      showToast("✓ 已重新扫描近 14 天本地记录");
    } catch (err) {
      showToast(`扫描失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setScanning(false);
    }
  }, [loadState, showToast]);

  const handleOnboardingCompleted = useCallback(
    async (resp: OnboardingCompleteResponse) => {
      setWizardOpen(false);
      setSourceMode("live");
      setViewMode("stack");
      setFlippedDay(null);
      const curToday = getTodayIso();
      setWeekMonday(getMondayOfWeek(curToday));
      setSelectedDay(curToday);
      await loadState(true);
      const x = resp.scan_summary?.clean_events ?? 0;
      const y = resp.scan_summary?.days_with_data?.length ?? 0;
      showToast(
        `✓ 已导入近 7 天共 ${x} 条真实记录（分布在 ${y} 天，点底部亮起的日期即可回看）`,
        4500
      );
    },
    [loadState, showToast]
  );

  const anyOverlayOpen = chronicleOpen || settingsOpen || wizardOpen || crystalOpen || searchOpen || evidenceOpen;

  const stepActiveDay = useCallback(
    (direction: "older" | "newer") => {
      if (viewMode === "river") {
        if (direction === "newer") {
          setViewMode("stack");
          if (activeDaysInWeek.length > 0) {
            setSelectedDay(activeDaysInWeek[activeDaysInWeek.length - 1]);
          }
        }
        return;
      }

      if (activeDaysInWeek.length === 0) {
        if (direction === "older" && weekFolios.length > 0) setViewMode("river");
        return;
      }

      const curIdx = activeDaysInWeek.indexOf(selectedDay);
      if (curIdx === -1) {
        setSelectedDay(activeDaysInWeek[0]);
        return;
      }

      if (direction === "older") {
        if (curIdx < activeDaysInWeek.length - 1) {
          selectDay(activeDaysInWeek[curIdx + 1]);
        } else if (weekFolios.length > 0) {
          setViewMode("river");
        }
      } else if (curIdx > 0) {
        selectDay(activeDaysInWeek[curIdx - 1]);
      }
    },
    [viewMode, activeDaysInWeek, selectedDay, weekFolios.length, selectDay]
  );

  useEffect(() => {
    const onWheel = (ev: WheelEvent) => {
      if (anyOverlayOpen) return;
      const target = ev.target as HTMLElement | null;
      if (target?.closest(".glass-scroll, .glass-modal-backdrop")) return;
      const now = Date.now();
      if (now - wheelLock.current < 280 || Math.abs(ev.deltaY) < 18) return;
      wheelLock.current = now;
      if (ev.deltaY > 0) stepActiveDay("older");
      else stepActiveDay("newer");
    };
    window.addEventListener("wheel", onWheel, { passive: true });
    return () => window.removeEventListener("wheel", onWheel);
  }, [anyOverlayOpen, stepActiveDay]);

  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      // Global Cmd+K / Ctrl+K toggles history search modal
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        setSearchOpen((prev) => !prev);
        return;
      }

      const target = ev.target as HTMLElement | null;
      const isEditingInput =
        target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT");

      if (ev.key === "Escape") {
        if (evidenceOpen) {
          setEvidenceOpen(false);
        } else if (wizardOpen) {
          return;
        } else if (searchOpen || crystalOpen) {
          setSearchOpen(false);
          setCrystalOpen(false);
        } else if (settingsOpen) {
          setSettingsOpen(false);
        } else if (chronicleOpen && !isEditingInput) {
          closeChronicle();
        }
        return;
      }

      if (isEditingInput) return;

      if (ev.key.toLowerCase() === "t") {
        toggleTheme();
        return;
      }
      if (anyOverlayOpen) return;
      if (ev.key === "Tab") {
        ev.preventDefault();
        setViewMode((m) => (m === "stack" ? "river" : "stack"));
        return;
      }
      if (ev.key === "Enter" && viewMode === "stack" && flippedDay !== selectedDay) {
        const hit = weekFolios.find((d) => d.id === selectedDay);
        if (hit) openChronicle(hit, null);
        return;
      }
      if (ev.key === "ArrowDown" || ev.key === "ArrowRight" || ev.key === "j") {
        stepActiveDay("older");
      } else if (ev.key === "ArrowUp" || ev.key === "ArrowLeft" || ev.key === "k") {
        stepActiveDay("newer");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    anyOverlayOpen,
    evidenceOpen,
    wizardOpen,
    searchOpen,
    crystalOpen,
    settingsOpen,
    chronicleOpen,
    closeChronicle,
    toggleTheme,
    viewMode,
    weekFolios,
    selectedDay,
    flippedDay,
    openChronicle,
    stepActiveDay,
  ]);

  const recentActiveDaysCount = useMemo(
    () => liveBundles.filter((b) => b.total_clean_events > 0 && b.day !== selectedDay).length,
    [liveBundles, selectedDay]
  );
  const refreshToken = state?.last_substrate_scan_at || "";

  const hasApiKey = Boolean(state?.gateway.has_api_key);
  const canGoNextWeek = isSpecimen ? true : shiftWeekMonday(weekMonday, 1) <= getMondayOfWeek(todayIso);
  const showThisWeekBtn = weekMonday !== currentAnchorMonday;

  return (
    <>
      <div className="atmosphere" />

      <header className="hud">
        <div
          className="brand"
          title="回到本周最新记录"
          onClick={() => {
            closeChronicle();
            handleJumpThisWeek();
          }}
        >
          <span className="brand-mark">Tacit</span>
          <span className="brand-dot">.</span>
          <span className="brand-edition">FOLIO EDITION · v2.2</span>
        </div>

        <nav className="hud-center" aria-label="视角切换">
          <button
            type="button"
            className={`mode-btn ${viewMode === "stack" ? "active" : ""}`}
            onClick={() => {
              closeChronicle();
              setViewMode("stack");
            }}
          >
            日栈 · Stack
          </button>
          <button
            type="button"
            className={`mode-btn ${viewMode === "river" ? "active" : ""}`}
            onClick={() => {
              closeChronicle();
              setViewMode("river");
            }}
          >
            画卷 · River
          </button>
        </nav>

        <div className="hud-right">
          <div className="hud-source-pill" aria-label="数据源模式">
            <button
              type="button"
              className={`hud-source-btn ${sourceMode === "live" ? "active" : ""}`}
              onClick={() => switchSourceMode("live")}
            >
              {liveFolios.length > 0 ? "实盘画册" : "实盘原料"}
            </button>
            <button
              type="button"
              className={`hud-source-btn ${sourceMode === "specimen" ? "active" : ""}`}
              onClick={() => switchSourceMode("specimen")}
            >
              样刊示例
            </button>
          </div>
          <button type="button" className="hud-btn" onClick={() => setSearchOpen(true)} title="搜索历史日报与经验定律 (⌘K)">
            <span>搜历史</span>
            <span className="hud-kbd">⌘K</span>
          </button>
          <button
            type="button"
            className="hud-btn"
            onClick={() => openSettings(hasApiKey ? "sources" : "gateway")}
            title={hasApiKey ? "打开设置" : "打开设置（模型密钥待配置）"}
          >
            <span className={`api-dot ${hasApiKey ? "" : "warn"}`} />
            <span>⚙ 设置</span>
          </button>
          <button type="button" className="hud-btn primary" onClick={() => setCrystalOpen(true)}>
            ✦ 结晶
          </button>
          <button type="button" className="hud-btn icon-only" title="切换昼夜典藏风 (T)" onClick={toggleTheme}>
            <span>{theme === "void" ? "◐" : "◑"}</span>
          </button>
        </div>
      </header>

      <main className={`stage ${anyOverlayOpen ? "blurred" : ""}`}>
        <FolioStackView
          selectedDay={selectedDay}
          folios={weekFolios}
          bundles={weekBundles}
          tracks={activeTracks}
          isSpecimen={isSpecimen}
          hidden={viewMode !== "stack"}
          hasApiKey={hasApiKey}
          scanning={scanning}
          flippedDay={flippedDay}
          refreshToken={refreshToken}
          recentActiveDaysCount={recentActiveDaysCount}
          onSelectDay={selectDay}
          onFlipToGlass={(dayStr) => setFlippedDay(dayStr)}
          onFlipToFolio={() => setFlippedDay(null)}
          onOpenChronicle={openChronicle}
          onOpenSettings={openSettings}
          onCompileDay={handleCompileDay}
          onRescan14={handleRescan14}
          onStateChanged={() => loadState(true)}
          onToast={showToast}
        />
        <CampaignRiverView
          weekMonday={weekMonday}
          weekFolios={weekFolios}
          tracks={activeTracks}
          active={viewMode === "river"}
          onSelectTile={openChronicle}
        />
      </main>

      <footer className="scrubber" aria-label="自然周七日索引">
        <button
          type="button"
          className="scrub-nav-btn"
          aria-label="上一周"
          title="上一周"
          onClick={() => handleShiftWeek(-1)}
        >
          ←
        </button>

        <div className="scrub-days">
          {weekSlots.map((slot) => {
            const hasData = hasFolioSet.has(slot.day) || hasBundleSet.has(slot.day);
            const isActive = viewMode === "stack" && slot.day === selectedDay;
            const cls = slot.isFuture
              ? "scrub-dot future"
              : hasData
              ? `scrub-dot has-data ${isActive ? "active" : ""}`
              : `scrub-dot rest ${isActive ? "active" : ""}`;
            const title = slot.isFuture
              ? `${slot.day}（未到来）`
              : hasData
              ? `${slot.day}（点击查看记录）`
              : "当日无记录（点击可查看或单独补扫）";
            return (
              <button
                key={slot.day}
                type="button"
                className={cls}
                disabled={slot.isFuture}
                title={title}
                onClick={() => {
                  setViewMode("stack");
                  selectDay(slot.day);
                }}
              >
                <span className="pip" />
                <span>{`${slot.weekdayZh} ${slot.shortDate}`}</span>
              </button>
            );
          })}
        </div>

        <button
          type="button"
          className="scrub-nav-btn"
          aria-label="下一周"
          title="下一周"
          disabled={!canGoNextWeek}
          onClick={() => handleShiftWeek(1)}
        >
          →
        </button>

        {showThisWeekBtn && (
          <button type="button" className="scrub-today-btn" onClick={handleJumpThisWeek}>
            本周
          </button>
        )}
      </footer>

      <ChroniclePage
        open={chronicleOpen}
        day={chronicleDay}
        focusTileId={chronicleFocusTileId}
        allDays={displayFolios}
        tracks={activeTracks}
        viewMode={viewMode}
        theme={theme}
        isSpecimen={isSpecimen}
        onToggleTheme={toggleTheme}
        onClose={closeChronicle}
        onOpenDay={openChronicle}
        onGoRiver={() => {
          closeChronicle();
          setViewMode("river");
        }}
        onOpenEvidence={openEvidence}
        onFolioUpdated={handleFolioUpdated}
        onCopy={copyText}
        onToast={showToast}
      />

      <SettingsPage
        open={settingsOpen}
        initialSection={settingsSection}
        state={state}
        theme={theme}
        onToggleTheme={toggleTheme}
        onClose={() => setSettingsOpen(false)}
        onStateChanged={() => loadState(true)}
        onToast={showToast}
        onReopenOnboarding={() => {
          setSettingsOpen(false);
          setWizardOpen(true);
        }}
      />

      <FirstRunWizardModal
        open={wizardOpen}
        onClose={() => setWizardOpen(false)}
        onCompleted={handleOnboardingCompleted}
        onToast={showToast}
      />

      <HistorySearchModal
        open={searchOpen}
        folios={displayFolios}
        tracks={activeTracks}
        isSpecimen={isSpecimen}
        onClose={() => setSearchOpen(false)}
        onSelectDay={handleSelectDayFromSearch}
        onToast={showToast}
      />

      <EvidenceDrawer
        open={evidenceOpen}
        day={evidenceDay}
        tile={evidenceTile}
        isSpecimen={isSpecimen}
        onClose={() => setEvidenceOpen(false)}
      />

      <CrystallizeModal
        open={crystalOpen}
        weekMonday={weekMonday}
        weekFolios={weekFolios}
        tracks={activeTracks}
        isSpecimen={isSpecimen}
        hasApiKey={hasApiKey}
        onClose={() => setCrystalOpen(false)}
        onOpenSettings={openSettings}
        onCopy={copyText}
        onToast={showToast}
      />

      <div className={`toast ${toastShow ? "show" : ""}`}>{toastMsg}</div>
    </>
  );
}
