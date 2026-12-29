import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  ChevronDown,
  Copy,
  Download,
  Edit3,
  History,
  PanelRight,
  RefreshCw,
  Save,
  Sparkles,
  Wand2,
} from "lucide-react";
import type {
  CurationAction,
  FolioDayV2,
  SubstrateDayDetail,
  SubstrateEventRow,
  V2StateResponse,
} from "../../types/api";
import { api } from "../../api/endpoints";
import { useResource } from "../../api/resource";
import { useRouter } from "../../app/router";
import { usePrefs } from "../../app/prefs";
import { useShortcut } from "../../app/shortcuts";
import { StatusBadge } from "../../components/domain";
import {
  Button,
  EmptyState,
  Overlay,
  Segmented,
  Select,
  Skeleton,
  Textarea,
  useToast,
} from "../../components/ui";
import { EventTimeline, NoisePanel, type TimelineFilter } from "../today";
import { ChronicleReader } from "./ChronicleReader";
import { EvidencePanel } from "./EvidencePanel";
import { formatDayZh, getIsoWeek } from "../../lib/dates";
import { copyToClipboard } from "../../lib/format";
import { downloadTextFile, folioToMarkdown } from "../../lib/markdown";
import { isDemoMode } from "../../demo/flag";
import { t } from "../../copy";
import "./archive.css";

const RevisionDrawer = React.lazy(() => import("./RevisionDrawer"));

export interface DayDetailProps {
  day: string;
  state: V2StateResponse | null;
  tab?: "folio" | "raw";
  tileId?: string;
  evidenceTileId?: string;
  revOpen?: boolean;
  highlightEventId?: string;
  onStateChanged?: () => void;
  onOpenSettings?: (s: string) => void;
}

function useIsNarrow(query: string): boolean {
  const [matches, setMatches] = useState(() =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia(query).matches
      : false
  );
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mql = window.matchMedia(query);
    const update = () => setMatches(mql.matches);
    update();
    mql.addEventListener("change", update);
    return () => mql.removeEventListener("change", update);
  }, [query]);
  return matches;
}

export const DayDetail: React.FC<DayDetailProps> = ({
  day,
  state,
  tab = "folio",
  tileId,
  evidenceTileId,
  revOpen = false,
  highlightEventId,
  onStateChanged,
}) => {
  const { navigate, updateQuery, registerBlocker } = useRouter();
  const { evidencePanel, updatePrefs } = usePrefs();
  const { showToast } = useToast();
  const demo = isDemoMode();
  const isBelow1200 = useIsNarrow("(max-width: 1199px)");

  const tracks = state?.tracks ?? state?.settings?.tracks;
  const fallbackFolio = useMemo(
    () => state?.folios.find((f) => f.id === day),
    [state?.folios, day]
  );

  const folioRes = useResource<{ folio: FolioDayV2 }>(
    `folio:${day}`,
    () => api.folios.get(day),
    {
      tags: ["folios", `folio:${day}`],
      initialData: fallbackFolio ? { folio: fallbackFolio } : undefined,
    }
  );
  const subRes = useResource<SubstrateDayDetail>(
    `substrate:${day}`,
    () => api.substrate.getDay(day, true),
    { tags: ["substrate", `substrate:${day}`] }
  );

  const folio = folioRes.data?.folio ?? fallbackFolio ?? null;
  const substrate = subRes.data ?? null;

  const [activeTab, setActiveTab] = useState<"folio" | "raw">(tab);
  useEffect(() => {
    setActiveTab(tab);
  }, [tab]);

  const [activeTileId, setActiveTileId] = useState<string>(tileId || evidenceTileId || "");
  useEffect(() => {
    if (evidenceTileId) {
      setActiveTileId(evidenceTileId);
    } else if (tileId) {
      setActiveTileId(tileId);
    } else if (folio?.tiles[0]?.id && !folio.tiles.some((item) => item.id === activeTileId)) {
      setActiveTileId(folio.tiles[0].id);
    }
  }, [tileId, evidenceTileId, folio, activeTileId]);

  const [evOpen, setEvOpen] = useState<boolean>(
    Boolean(evidenceTileId) || (!isBelow1200 && evidencePanel)
  );
  useEffect(() => {
    if (evidenceTileId) setEvOpen(true);
  }, [evidenceTileId]);

  const [revisionOpen, setRevisionOpen] = useState(revOpen);
  useEffect(() => {
    setRevisionOpen(revOpen);
  }, [revOpen]);

  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<FolioDayV2 | null>(folio);
  const [saving, setSaving] = useState(false);
  const [dirtyConfirmOpen, setDirtyConfirmOpen] = useState(false);

  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const [rewriteOpen, setRewriteOpen] = useState(false);
  const [rewriteInstruction, setRewriteInstruction] = useState("");
  const [rewriting, setRewriting] = useState(false);
  const [compiling, setCompiling] = useState(false);

  const [timelineFilter, setTimelineFilter] = useState<TimelineFilter>("all");
  const [noiseOpen, setNoiseOpen] = useState(false);
  const [pendingCurate, setPendingCurate] = useState<{
    eventId: string;
    action: CurationAction;
  } | null>(null);

  useEffect(() => {
    if (!editing && folio) setDraft(folio);
  }, [folio, editing]);

  const isDirty = useMemo(() => {
    if (!editing || !folio || !draft) return false;
    return JSON.stringify(folio) !== JSON.stringify(draft);
  }, [editing, folio, draft]);

  useEffect(() => {
    if (!isDirty) return;
    return registerBlocker(() => {
      return window.confirm(`${t("common.unsavedChanges")}，确定放弃更改并离开？`);
    });
  }, [isDirty, registerBlocker]);

  useEffect(() => {
    if (!menuOpen) return;
    const onDocClick = (ev: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(ev.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  const ledgerState = state?.ledger?.[day] ?? folio?.ledgerState;
  const isSealed = ledgerState === "sealed";
  const hasNewRaw = Boolean(
    folio &&
      substrate?.manifest &&
      folio.bundleSha256 &&
      substrate.manifest.bundle_sha256 &&
      folio.bundleSha256 !== substrate.manifest.bundle_sha256
  );

  const activeTile = useMemo(
    () => folio?.tiles.find((item) => item.id === activeTileId) ?? folio?.tiles[0] ?? null,
    [folio, activeTileId]
  );

  const toggleEvidence = useCallback(() => {
    setEvOpen((prev) => {
      const next = !prev;
      if (!isBelow1200) updatePrefs({ evidencePanel: next });
      return next;
    });
  }, [isBelow1200, updatePrefs]);

  const handleSave = useCallback(async () => {
    if (!draft || demo) return;
    setSaving(true);
    try {
      const res = await api.folios.save(day, draft);
      await folioRes.mutate(res, undefined);
      setEditing(false);
      setDraft(res.folio);
      showToast(t("common.saved"), { tone: "ok" });
      onStateChanged?.();
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.saveFailed"), {
        tone: "danger",
      });
    } finally {
      setSaving(false);
    }
  }, [draft, demo, day, folioRes, showToast, onStateChanged]);

  const requestExitEdit = useCallback(() => {
    if (isDirty) {
      setDirtyConfirmOpen(true);
    } else {
      setEditing(false);
      if (folio) setDraft(folio);
    }
  }, [isDirty, folio]);

  const handleCompile = async () => {
    if (demo) return;
    setCompiling(true);
    try {
      const res = await api.folios.compileDay(day, Boolean(folio));
      await folioRes.mutate(res, undefined);
      setDraft(res.folio);
      showToast(t("today.compileSuccess", { day }), { tone: "ok" });
      onStateChanged?.();
    } catch (err) {
      showToast(
        t("today.compileFailed", {
          reason: err instanceof Error ? err.message : t("common.error"),
        }),
        { tone: "danger" }
      );
    } finally {
      setCompiling(false);
    }
  };

  const handleRewrite = async () => {
    if (!rewriteInstruction.trim() || !folio || demo) return;
    setRewriting(true);
    try {
      const res = await api.folios.rewrite(day, rewriteInstruction.trim(), draft ?? folio);
      await folioRes.mutate(res, undefined);
      setDraft(res.folio);
      setRewriteOpen(false);
      setRewriteInstruction("");
      showToast("AI 修改完成，已生成修订", { tone: "ok" });
      onStateChanged?.();
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setRewriting(false);
    }
  };

  const executeCurate = async (eventId: string, action: CurationAction) => {
    if (demo) return;
    try {
      const updated = await api.substrate.curate(day, eventId, action);
      await subRes.mutate(updated, undefined);
      showToast(action === "rescue" ? t("today.filteredRescued") : t("today.curateUpdated"), {
        tone: "ok",
      });
      onStateChanged?.();
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    }
  };

  const handleCurate = (eventId: string, action: CurationAction) => {
    if (demo) return;
    if (isSealed) {
      setPendingCurate({ eventId, action });
      return;
    }
    void executeCurate(eventId, action);
  };

  const handleSelectTile = (id: string) => {
    setActiveTileId(id);
    updateQuery({ tile: id });
    const el = document.getElementById(`chapter-${id}`);
    el?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const handleOpenEvidence = (id: string) => {
    setActiveTileId(id);
    setEvOpen(true);
    if (!isBelow1200) updatePrefs({ evidencePanel: true });
    updateQuery({ tile: id, evidence: id });
  };

  const handleCopyMarkdown = async () => {
    if (!folio) return;
    const ok = await copyToClipboard(folioToMarkdown(folio, tracks));
    showToast(ok ? t("common.copied") : t("common.copyFailed"), {
      tone: ok ? "ok" : "danger",
    });
    setMenuOpen(false);
  };

  const handleDownloadMarkdown = () => {
    if (!folio) return;
    downloadTextFile(`tacit-${day}.md`, folioToMarkdown(folio, tracks));
    setMenuOpen(false);
  };

  const handleCopyResumeCmd = async (cmd?: string) => {
    const target =
      cmd || activeTile?.resumeCmd || folio?.tiles.find((item) => item.resumeCmd)?.resumeCmd;
    if (!target) {
      showToast("当前没有可复制的继续命令", { tone: "info" });
      return;
    }
    const ok = await copyToClipboard(target);
    showToast(ok ? t("common.copied") : t("common.copyFailed"), {
      tone: ok ? "ok" : "danger",
    });
    setMenuOpen(false);
  };

  useShortcut("detail", "v", toggleEvidence, { description: t("archive.openEvidence") });
  useShortcut(
    "detail",
    "e",
    () => {
      if (!demo && folio && activeTab === "folio") {
        setDraft(folio);
        setEditing(true);
      }
    },
    { description: t("common.edit") }
  );
  useShortcut(
    "detail",
    "r",
    () => {
      setRevisionOpen(true);
      updateQuery({ rev: "open" });
    },
    { description: t("archive.revisions") }
  );
  useShortcut(
    "detail",
    "mod+s",
    () => {
      if (editing) void handleSave();
    },
    { allowInInput: true, enabled: editing, description: t("common.save") }
  );
  useShortcut(
    "detail",
    "escape",
    () => {
      if (editing) requestExitEdit();
    },
    { allowInInput: true, enabled: editing, description: t("common.cancel") }
  );

  const allRawEvents: SubstrateEventRow[] = useMemo(() => {
    if (!substrate) return [];
    return [
      ...(substrate.proofs ?? []),
      ...(substrate.decisions ?? []),
      ...(substrate.open_leads ?? []),
    ];
  }, [substrate]);

  const curationMap: Record<string, string> = useMemo(
    () => ({ ...(substrate?.curation ?? {}) }),
    [substrate?.curation]
  );

  const tabItems = [
    { value: "folio" as const, label: "日报" },
    { value: "raw" as const, label: t("archive.materials") },
  ];

  const effectiveDraft = draft ?? folio;

  return (
    <div className="ar-detail">
      <header className="ar-detail-bar">
        <div className="ar-detail-bar-l">
          <Button
            variant="ghost"
            size="sm"
            icon={<ArrowLeft size={14} />}
            onClick={() => navigate(`/archive/week/${getIsoWeek(day)}`)}
          >
            {t("common.back")}
          </Button>
          <h1 className="ar-detail-day">{formatDayZh(day)}</h1>
          {ledgerState && <StatusBadge status={ledgerState} />}
          {hasNewRaw && <StatusBadge status="new_raw" />}
        </div>

        <div className="ar-detail-bar-r">
          <Segmented
            size="sm"
            items={tabItems}
            value={activeTab}
            ariaLabel="切换日报与原料"
            onChange={(val) => {
              setActiveTab(val);
              updateQuery({ tab: val });
            }}
          />
          {activeTab === "folio" && folio && (
            <>
              <Button
                variant={evOpen ? "primary" : "secondary"}
                size="sm"
                icon={<PanelRight size={14} />}
                kbd="v"
                onClick={toggleEvidence}
              >
                {t("evidence.title")}
              </Button>
              {!editing ? (
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<Edit3 size={14} />}
                  kbd="e"
                  disabled={demo}
                  title={demo ? "示例模式只读" : undefined}
                  onClick={() => {
                    setDraft(folio);
                    setEditing(true);
                  }}
                >
                  {t("common.edit")}
                </Button>
              ) : (
                <Button
                  variant="primary"
                  size="sm"
                  icon={<Save size={14} />}
                  loading={saving}
                  disabled={demo}
                  title={demo ? "示例模式只读" : undefined}
                  onClick={() => void handleSave()}
                >
                  {t("common.save")}
                </Button>
              )}
              <div className="ar-menu" ref={menuRef}>
                <Button
                  variant="secondary"
                  size="sm"
                  aria-expanded={menuOpen}
                  aria-haspopup="menu"
                  onClick={() => setMenuOpen((prev) => !prev)}
                >
                  <span>{t("common.more")}</span>
                  <ChevronDown size={13} aria-hidden="true" />
                </Button>
                {menuOpen && (
                  <div className="ar-menu-pop" role="menu">
                    <button
                      type="button"
                      role="menuitem"
                      className="ar-menu-item"
                      disabled={demo}
                      title={demo ? "示例模式只读" : undefined}
                      onClick={() => {
                        setMenuOpen(false);
                        setRewriteOpen(true);
                      }}
                    >
                      <Wand2 size={14} />
                      <span>让 AI 修改</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="ar-menu-item"
                      onClick={() => void handleCopyMarkdown()}
                    >
                      <Copy size={14} />
                      <span>复制完整 Markdown</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="ar-menu-item"
                      onClick={handleDownloadMarkdown}
                    >
                      <Download size={14} />
                      <span>下载 Markdown</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="ar-menu-item"
                      onClick={() => void handleCopyResumeCmd()}
                    >
                      <Copy size={14} />
                      <span>复制继续命令</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="ar-menu-item"
                      onClick={() => {
                        setMenuOpen(false);
                        setRevisionOpen(true);
                        updateQuery({ rev: "open" });
                      }}
                    >
                      <History size={14} />
                      <span>{t("archive.revisions")}</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="ar-menu-item"
                      disabled={demo || compiling}
                      title={demo ? "示例模式只读" : undefined}
                      onClick={() => {
                        setMenuOpen(false);
                        void handleCompile();
                      }}
                    >
                      <RefreshCw size={14} />
                      <span>{t("today.recompileToday")}</span>
                    </button>
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </header>

      {editing && (
        <div className="ar-detail-edit-banner" role="status" aria-live="polite">
          <span>正在编辑 · 保存后将产生一条人工修订</span>
          <div className="ar-detail-bar-r">
            <Button variant="ghost" size="sm" onClick={requestExitEdit}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={saving}
              disabled={demo}
              title={demo ? "示例模式只读" : undefined}
              onClick={() => void handleSave()}
            >
              {t("common.save")}
            </Button>
          </div>
        </div>
      )}

      {activeTab === "raw" ? (
        <div className="ar-raw-wrap">
          {subRes.loading ? (
            <Skeleton lines={5} label={t("common.loading")} />
          ) : (
            <>
              <EventTimeline
                events={allRawEvents}
                curation={curationMap}
                filter={timelineFilter}
                onFilterChange={setTimelineFilter}
                onCurate={handleCurate}
                highlightEventId={highlightEventId}
                readOnly={demo}
                configuredTracks={tracks ? [...tracks] : undefined}
              />
              <NoisePanel
                filtered={substrate?.filtered ?? []}
                onRescue={(eventId) => handleCurate(eventId, "rescue")}
                readOnly={demo}
                open={noiseOpen}
                onToggle={() => setNoiseOpen((prev) => !prev)}
              />
            </>
          )}
        </div>
      ) : folioRes.loading && !folio ? (
        <Skeleton lines={6} label={t("common.loading")} />
      ) : !folio || !effectiveDraft ? (
        <EmptyState
          title={t("archive.emptyDay")}
          reason="可先查看当日原始记录，或直接编译生成档案卡片。"
          action={
            <div className="ar-detail-bar-l">
              <Button
                variant="primary"
                icon={<Sparkles size={15} />}
                loading={compiling}
                disabled={demo}
                title={demo ? "示例模式只读" : undefined}
                onClick={() => void handleCompile()}
              >
                编译
              </Button>
              <Button variant="secondary" onClick={() => setActiveTab("raw")}>
                查看原料
              </Button>
            </div>
          }
        />
      ) : (
        <>
          <div className="ar-detail-select">
            <Select
              aria-label="选择章节"
              value={activeTile?.id ?? ""}
              options={folio.tiles.map((item) => ({
                value: item.id,
                label: item.title,
              }))}
              onChange={(e) => handleSelectTile(e.target.value)}
            />
          </div>

          <div
            className={
              !isBelow1200 && evOpen
                ? "ar-detail-grid"
                : "ar-detail-grid ar-detail-grid--no-ev"
            }
          >
            <nav className="ar-detail-nav" aria-label="章节导航">
              {folio.tiles.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className={
                    item.id === activeTile?.id ? "ar-nav-item is-active" : "ar-nav-item"
                  }
                  title={item.title}
                  onClick={() => handleSelectTile(item.id)}
                >
                  <span className="ar-nav-item-text">{item.title}</span>
                </button>
              ))}
            </nav>

            <main className="ar-detail-main">
              <ChronicleReader
                folio={folio}
                draft={effectiveDraft}
                editing={editing}
                activeTileId={activeTile?.id}
                tracks={tracks}
                onSelectTile={(id) => {
                  setActiveTileId(id);
                  updateQuery({ tile: id });
                }}
                onOpenEvidence={handleOpenEvidence}
                onChangeDraft={setDraft}
                onCopyResumeCmd={(cmd) => void handleCopyResumeCmd(cmd)}
              />
            </main>

            {!isBelow1200 && evOpen && (
              <aside className="ar-detail-aside">
                <EvidencePanel
                  folio={folio}
                  tile={activeTile}
                  substrate={substrate}
                  loading={subRes.loading}
                  compiling={compiling}
                  onRecompile={() => void handleCompile()}
                  onJumpToRawEvent={(eventId) => {
                    setActiveTab("raw");
                    updateQuery({ tab: "raw", event: eventId });
                  }}
                  onClose={toggleEvidence}
                />
              </aside>
            )}
          </div>

          {isBelow1200 && folio && (
            <Overlay
              open={evOpen}
              onClose={() => setEvOpen(false)}
              variant="drawer"
              size="md"
              title={t("evidence.title")}
            >
              <EvidencePanel
                folio={folio}
                tile={activeTile}
                substrate={substrate}
                loading={subRes.loading}
                compiling={compiling}
                onRecompile={() => void handleCompile()}
                onJumpToRawEvent={(eventId) => {
                  setEvOpen(false);
                  setActiveTab("raw");
                  updateQuery({ tab: "raw", event: eventId });
                }}
              />
            </Overlay>
          )}
        </>
      )}

      {revisionOpen && (
        <Suspense fallback={null}>
          <RevisionDrawer
            open={revisionOpen}
            day={day}
            onClose={() => {
              setRevisionOpen(false);
              updateQuery({ rev: null });
            }}
            onRestored={(restored) => {
              void folioRes.mutate({ folio: restored }, undefined);
              setDraft(restored);
              onStateChanged?.();
            }}
          />
        </Suspense>
      )}

      <Overlay
        open={rewriteOpen}
        onClose={() => setRewriteOpen(false)}
        variant="dialog"
        size="sm"
        title="让 AI 修改"
        description="输入修改要求，生成的新版本将保留修订记录。"
        footer={
          <>
            <Button variant="ghost" onClick={() => setRewriteOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              icon={<Wand2 size={14} />}
              loading={rewriting}
              disabled={demo || !rewriteInstruction.trim()}
              title={demo ? "示例模式只读" : undefined}
              onClick={() => void handleRewrite()}
            >
              开始修改
            </Button>
          </>
        }
      >
        <Textarea
          label="修改指令"
          rows={4}
          placeholder="例如：精简第二章叙述，突出量化收益与风险边界…"
          value={rewriteInstruction}
          onChange={(e) => setRewriteInstruction(e.target.value)}
        />
      </Overlay>

      <Overlay
        open={dirtyConfirmOpen}
        onClose={() => setDirtyConfirmOpen(false)}
        variant="dialog"
        size="sm"
        title={t("common.unsavedChanges")}
        description="退出编辑将丢弃尚未保存的修改。"
        footer={
          <>
            <Button variant="ghost" onClick={() => setDirtyConfirmOpen(false)}>
              继续编辑
            </Button>
            <Button
              variant="danger"
              onClick={() => {
                setDirtyConfirmOpen(false);
                setEditing(false);
                if (folio) setDraft(folio);
              }}
            >
              放弃更改
            </Button>
          </>
        }
      >
        <p className="ar-empty-sub">确定放弃当前更改吗？</p>
      </Overlay>

      <Overlay
        open={Boolean(pendingCurate)}
        onClose={() => setPendingCurate(null)}
        variant="dialog"
        size="sm"
        title="修改已封存日期的原料？"
        description="该日期账本已封存。调整原料收录状态后，建议重新编译以保持证据与摘要一致。"
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingCurate(null)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              disabled={demo}
              title={demo ? "示例模式只读" : undefined}
              onClick={() => {
                const req = pendingCurate;
                setPendingCurate(null);
                if (req) void executeCurate(req.eventId, req.action);
              }}
            >
              {t("common.confirm")}
            </Button>
          </>
        }
      >
        <p className="ar-empty-sub">确认继续调整此条事件？</p>
      </Overlay>
    </div>
  );
};
