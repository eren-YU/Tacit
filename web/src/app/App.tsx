import React, { Suspense, useCallback, useEffect, useState } from "react";
import { HelpCircle, Moon, MoreHorizontal, Search, Settings, Sparkles, Sun } from "lucide-react";
import { api } from "../api/endpoints";
import { subscribeSse, type SseConnectionState } from "../api/events";
import { invalidateTags, useResource } from "../api/resource";
import { IconButton, Kbd, Overlay, ShortcutHelp, Skeleton, ToastProvider, useToast } from "../components/ui";
import { t } from "../copy";
import { isDemoMode, setDemoMode } from "../demo/flag";
import { TodayPage } from "../features/today";
import { usePrefs } from "./prefs";
import { Link, RouterProvider, useRouter } from "./router";
import { ShortcutProvider, useShortcut } from "./shortcuts";
import "./app.css";

const MemoryPage = React.lazy(() =>
  import("../features/memory/MemoryPage").then((m) => ({ default: m.MemoryPage }))
);
const ArchivePage = React.lazy(() =>
  import("../features/archive/ArchivePage").then((m) => ({ default: m.ArchivePage }))
);
const DayDetail = React.lazy(() =>
  import("../features/archive/DayDetail").then((m) => ({ default: m.DayDetail }))
);
const SearchPalette = React.lazy(() =>
  import("../features/search/SearchPalette").then((m) => ({ default: m.SearchPalette }))
);
const SettingsLayout = React.lazy(() => import("../features/settings/SettingsLayout"));
const WelcomeFlow = React.lazy(() => import("../features/welcome/WelcomeFlow"));

function ShellContent() {
  const { route, navigate, replace } = useRouter();
  const { theme, setTheme } = usePrefs();
  const { showToast } = useToast();

  const [demoActive, setDemoActive] = useState<boolean>(() => isDemoMode());
  const [searchOpen, setSearchOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [sseState, setSseState] = useState<SseConnectionState>("reconnecting");
  const [scanProgress, setScanProgress] = useState<{ stage: string; pct: number } | null>(null);

  const stateRes = useResource(
    `state:${demoActive ? "demo" : "live"}`,
    () => api.state.get(),
    { tags: ["state", "folios", "ledger"] }
  );

  const state = stateRes.data ?? null;
  const candidateCount = state?.knowledge_candidates ?? 0;
  const gatewayReady = Boolean(state?.gateway?.has_api_key);

  const refreshState = useCallback(() => {
    invalidateTags(["state", "folios", "ledger", "knowledge", "substrate", "todos", "injections", "metrics"]);
    void stateRes.refetch();
  }, [stateRes]);

  useEffect(() => {
    if (route.name === "root") {
      if (state && !state.onboarding_completed && !demoActive) {
        replace("/welcome");
      } else {
        replace("/today");
      }
    }
  }, [route.name, state, demoActive, replace]);

  useEffect(() => {
    if (demoActive) {
      setSseState("polling");
      return undefined;
    }
    return subscribeSse(
      (msg) => {
        switch (msg.event) {
          case "substrate.updated":
            invalidateTags(["substrate", "state"]);
            break;
          case "scan.progress": {
            const pct = Number(msg.data?.pct ?? 0);
            const stage = String(msg.data?.stage ?? "");
            if (pct >= 100 || stage === "done") {
              setScanProgress(null);
              invalidateTags(["substrate", "state"]);
            } else {
              setScanProgress({ stage, pct });
            }
            break;
          }
          case "todo.changed":
            invalidateTags(["todos"]);
            break;
          case "folio.updated":
            invalidateTags(["folios", "state"]);
            break;
          case "ledger.changed":
            invalidateTags(["ledger", "state"]);
            break;
          case "knowledge.changed":
            invalidateTags(["knowledge", "state"]);
            break;
          case "injection.logged":
            invalidateTags(["injections", "metrics"]);
            break;
          default:
            break;
        }
      },
      (nextStatus) => {
        setSseState(nextStatus);
        if (nextStatus === "polling") {
          invalidateTags(["state", "substrate", "knowledge"]);
        }
      }
    );
  }, [demoActive]);

  const handleToggleDemo = useCallback(
    (next: boolean) => {
      setDemoMode(next);
      setDemoActive(next);
      setMoreOpen(false);
      invalidateTags(["state", "substrate", "todos", "folios", "ledger", "knowledge", "injections", "metrics"]);
      if (next) {
        navigate("/today");
        showToast({ message: "已进入示例模式，所有操作只读" });
      } else {
        showToast({ message: "已返回我的数据" });
      }
    },
    [navigate, showToast]
  );

  const toggleTheme = useCallback(() => {
    setTheme(theme === "void" ? "paper" : "void");
  }, [theme, setTheme]);

  useShortcut("global", "mod+k", () => setSearchOpen(true), { description: t("nav.search") });
  useShortcut("global", "/", () => setSearchOpen(true), { description: t("nav.search") });
  useShortcut("global", "?", () => setHelpOpen(true), { description: "快捷键帮助" });
  useShortcut("global", "mod+shift+l", toggleTheme, { description: "切换主题" });
  useShortcut("global", "g t", () => navigate("/today"), { description: t("nav.today") });
  useShortcut("global", "g m", () => navigate("/memory"), { description: t("nav.memory") });
  useShortcut("global", "g a", () => navigate("/archive"), { description: t("nav.archive") });
  useShortcut("global", "g s", () => navigate("/settings/compile"), { description: t("nav.settings") });
  useShortcut(
    "global",
    "Escape",
    () => {
      if (searchOpen) setSearchOpen(false);
      else if (helpOpen) setHelpOpen(false);
      else if (moreOpen) setMoreOpen(false);
    },
    { description: "关闭当前浮层", allowInInput: true }
  );

  const isToday = route.name === "today" || route.name === "root";
  const isMemory = route.name === "memory" || route.name === "memory-detail";
  const isArchive =
    route.name === "archive" || route.name === "archive-week" || route.name === "archive-day";
  const isWelcome = route.name === "welcome";

  const mainClass = isWelcome ? "app-main app-main--wide" : "app-main";

  const openSettings = useCallback(
    (section: string) => {
      navigate(`/settings/${section || "compile"}`);
    },
    [navigate]
  );

  return (
    <div className="app-shell">
      {!isWelcome && (
        <header className="app-nav">
          <div className="app-nav-left">
            <Link to="/today" className="app-brand">
              Tacit<span className="app-brand-dot">.</span>
            </Link>
            <nav className="app-nav-links" aria-label="主导航">
              <Link
                to="/today"
                className="app-nav-link"
                aria-current={isToday ? "page" : undefined}
              >
                {t("nav.today")}
              </Link>
              <Link
                to="/memory"
                className="app-nav-link"
                aria-current={isMemory ? "page" : undefined}
              >
                {t("nav.memory")}
                {candidateCount > 0 && (
                  <span className="app-nav-badge" aria-label={`待确认 ${candidateCount} 条`}>
                    {candidateCount}
                  </span>
                )}
              </Link>
              <Link
                to="/archive"
                className="app-nav-link"
                aria-current={isArchive ? "page" : undefined}
              >
                {t("nav.archive")}
              </Link>
            </nav>
          </div>

          <div className="app-nav-right">
            <button
              type="button"
              className="app-search-btn app-desktop-only"
              onClick={() => setSearchOpen(true)}
              aria-label={t("nav.search")}
            >
              <Search size={14} aria-hidden="true" />
              <span>{t("nav.search")}</span>
              <Kbd>⌘K</Kbd>
            </button>
            <span className="app-mobile-only">
              <IconButton
                aria-label={t("nav.search")}
                onClick={() => setSearchOpen(true)}
              >
                <Search size={16} />
              </IconButton>
            </span>
            <span className="app-settings-wrap app-desktop-only">
              <IconButton
                aria-label={t("nav.settings")}
                onClick={() => navigate("/settings/compile")}
              >
                <Settings size={16} />
              </IconButton>
              {!gatewayReady && state && <span className="app-api-dot" title="未配置编译方式" />}
            </span>
            <span className="app-mobile-only">
              <IconButton
                aria-label="更多"
                onClick={() => setMoreOpen(true)}
              >
                <MoreHorizontal size={18} />
              </IconButton>
            </span>
          </div>
        </header>
      )}

      {!isWelcome && demoActive && (
        <div className="app-demo-banner" role="status">
          <span>正在浏览示例数据，所有操作只读</span>
          <button type="button" className="app-demo-exit" onClick={() => handleToggleDemo(false)}>
            返回我的数据
          </button>
        </div>
      )}

      <main className={mainClass}>
        {route.name === "today" || route.name === "root" ? (
          <TodayPage
            state={state}
            scanProgress={scanProgress}
            onStateChanged={refreshState}
            onOpenSettings={openSettings}
          />
        ) : route.name === "memory" ? (
          <Suspense fallback={<div className="app-loading"><Skeleton lines={5} height={18} /></div>}>
            <MemoryPage state={state} onCandidatesChanged={refreshState} />
          </Suspense>
        ) : route.name === "memory-detail" ? (
          <Suspense fallback={<div className="app-loading"><Skeleton lines={5} height={18} /></div>}>
            <MemoryPage state={state} itemId={route.id} onCandidatesChanged={refreshState} />
          </Suspense>
        ) : route.name === "archive" ? (
          <Suspense fallback={<div className="app-loading"><Skeleton lines={4} height={20} /></div>}>
            <ArchivePage
              state={state}
              onStateChanged={refreshState}
              onOpenSettings={openSettings}
            />
          </Suspense>
        ) : route.name === "archive-week" ? (
          <Suspense fallback={<div className="app-loading"><Skeleton lines={4} height={20} /></div>}>
            <ArchivePage
              state={state}
              isoWeek={route.isoWeek}
              onStateChanged={refreshState}
              onOpenSettings={openSettings}
            />
          </Suspense>
        ) : route.name === "archive-day" ? (
          <Suspense fallback={<div className="app-loading"><Skeleton lines={5} height={18} /></div>}>
            <DayDetail
              day={route.day}
              state={state}
              tab={route.tab}
              tileId={route.tile}
              evidenceTileId={route.evidence}
              revOpen={Boolean(route.rev)}
              highlightEventId={route.event}
              onStateChanged={refreshState}
              onOpenSettings={openSettings}
            />
          </Suspense>
        ) : route.name === "settings" ? (
          <Suspense fallback={<div className="app-loading"><Skeleton lines={4} height={20} /></div>}>
            <SettingsLayout
              section={route.section}
              state={state}
              onStateChanged={refreshState}
              sseState={sseState}
            />
          </Suspense>
        ) : route.name === "welcome" ? (
          <Suspense fallback={<div className="app-loading"><Skeleton lines={3} height={24} /></div>}>
            <WelcomeFlow
              initialStep={route.step ? Number(route.step) || undefined : undefined}
              onCompleted={() => {
                refreshState();
                navigate("/today");
              }}
              onEnterDemo={() => handleToggleDemo(true)}
            />
          </Suspense>
        ) : null}
      </main>

      {searchOpen && (
        <Suspense fallback={null}>
          <SearchPalette
            open={searchOpen}
            onClose={() => setSearchOpen(false)}
            configuredTracks={state?.tracks}
          />
        </Suspense>
      )}

      <ShortcutHelp open={helpOpen} onClose={() => setHelpOpen(false)} />

      <Overlay
        open={moreOpen}
        onClose={() => setMoreOpen(false)}
        title="更多"
        variant="sheet"
      >
        <div className="app-more-menu">
          <Link to="/settings/compile" className="app-more-item" onClick={() => setMoreOpen(false)}>
            <span>{t("nav.settings")}</span>
            <Settings size={16} aria-hidden="true" />
          </Link>
          <button
            type="button"
            className="app-more-item"
            onClick={() => {
              toggleTheme();
              setMoreOpen(false);
            }}
          >
            <span>{theme === "void" ? "切换为纸张亮色" : "切换为夜空暗色"}</span>
            {theme === "void" ? <Sun size={16} aria-hidden="true" /> : <Moon size={16} aria-hidden="true" />}
          </button>
          <button
            type="button"
            className="app-more-item"
            onClick={() => handleToggleDemo(!demoActive)}
          >
            <span>{demoActive ? "返回我的数据" : "浏览示例数据"}</span>
            <Sparkles size={16} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="app-more-item"
            onClick={() => {
              setMoreOpen(false);
              setHelpOpen(true);
            }}
          >
            <span>快捷键帮助</span>
            <HelpCircle size={16} aria-hidden="true" />
          </button>
        </div>
      </Overlay>
    </div>
  );
}

export function App() {
  return (
    <ToastProvider>
      <RouterProvider>
        <ShortcutProvider>
          <ShellContent />
        </ShortcutProvider>
      </RouterProvider>
    </ToastProvider>
  );
}

export default App;
