import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import clsx from "clsx";
import {
  Brain,
  Clock,
  FileText,
  Info,
  Search,
  Terminal,
  X,
} from "lucide-react";
import { api } from "../../api/endpoints";
import { Link, useRouter } from "../../app/router";
import { buildPath } from "../../app/routes";
import { useShortcut } from "../../app/shortcuts";
import { TrackTag } from "../../components/domain";
import {
  Badge,
  EmptyState,
  ErrorState,
  IconButton,
  Kbd,
  Overlay,
  Segmented,
  Select,
  Skeleton,
} from "../../components/ui";
import type { SelectOption, TabOption } from "../../components/ui";
import { t } from "../../copy";
import { isDemoMode } from "../../demo/flag";
import { formatClockTime, shiftDay, todayStr } from "../../lib/dates";
import { safeHref, truncate } from "../../lib/format";
import type {
  SearchHitEvent,
  SearchHitFolio,
  SearchHitMemory,
  TrackConfigItem,
  UnifiedSearchResponse,
  UsedTrackItem,
} from "../../types/api";
import "./search.css";

export interface SearchPaletteProps {
  open: boolean;
  onClose: () => void;
  configuredTracks?: TrackConfigItem[];
}

type SearchFilterType = "all" | "memory" | "folio" | "event";
type SearchTimeRange = "7d" | "30d" | "all";
type ResultGroupKey = "memory" | "folios" | "events";

interface RecentSearchItem {
  id: string;
  group: ResultGroupKey;
  title: string;
  subtitle: string;
  href: string;
  openedAt: string;
}

interface PaletteItem {
  key: string;
  id: string;
  group: ResultGroupKey;
  title: string;
  snippet: string;
  meta: string;
  badge?: string;
  badgeVariant?: "neutral" | "warn" | "danger" | "info" | "ok";
  tracks?: string[];
  href: string;
  isRecent?: boolean;
}

interface VisibleGroup {
  key: ResultGroupKey;
  label: string;
  total: number;
  expanded: boolean;
  items: PaletteItem[];
  startIndex: number;
}

const RECENT_STORAGE_KEY = "tacit.recentSearch";
const MAX_RECENT = 5;
const GROUP_LIMIT = 5;
const DEBOUNCE_MS = 180;
const QUERY_LIMIT = 50;

const GROUP_LABELS: Record<ResultGroupKey, string> = {
  memory: "记忆",
  folios: "日报",
  events: "原料",
};

const GROUP_ORDER: readonly ResultGroupKey[] = ["memory", "folios", "events"];

const TYPE_OPTIONS: readonly TabOption<SearchFilterType>[] = [
  { value: "all", label: t("search.tabAll") },
  { value: "memory", label: t("search.tabMemory") },
  { value: "folio", label: "日报" },
  { value: "event", label: t("search.tabEvents") },
];

const RANGE_OPTIONS: readonly SelectOption[] = [
  { value: "7d", label: "近 7 天" },
  { value: "30d", label: "近 30 天" },
  { value: "all", label: "全部时间" },
];

const KIND_LABELS: Record<string, string> = {
  dead_end: "避坑",
  invariant: "约束",
  decision: "决策",
  open_loop: "待续",
};

function rangeToSince(range: SearchTimeRange): string {
  if (range === "7d") return shiftDay(todayStr(), -7);
  if (range === "30d") return shiftDay(todayStr(), -30);
  return "";
}

function filterTypeToApiTypes(filterType: SearchFilterType): string | undefined {
  if (filterType === "memory") return "memory";
  if (filterType === "folio") return "folios";
  if (filterType === "event") return "events";
  return undefined;
}

function isValidGroup(value: unknown): value is ResultGroupKey {
  return value === "memory" || value === "folios" || value === "events";
}

function readRecentItems(): RecentSearchItem[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(RECENT_STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const valid: RecentSearchItem[] = [];
    for (const entry of parsed) {
      if (!entry || typeof entry !== "object") continue;
      const obj = entry as Record<string, unknown>;
      const href = typeof obj.href === "string" ? safeHref(obj.href) : null;
      if (
        typeof obj.id !== "string" ||
        !isValidGroup(obj.group) ||
        typeof obj.title !== "string" ||
        !href
      ) {
        continue;
      }
      valid.push({
        id: obj.id,
        group: obj.group,
        title: obj.title,
        subtitle: typeof obj.subtitle === "string" ? obj.subtitle : "",
        href,
        openedAt: typeof obj.openedAt === "string" ? obj.openedAt : "",
      });
      if (valid.length >= MAX_RECENT) break;
    }
    return valid;
  } catch {
    return [];
  }
}

function persistRecentItems(items: RecentSearchItem[]): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      RECENT_STORAGE_KEY,
      JSON.stringify(items.slice(0, MAX_RECENT)),
    );
  } catch {
    // Ignore storage quota / privacy mode errors.
  }
}

function removeRecentItems(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(RECENT_STORAGE_KEY);
  } catch {
    // Ignore storage errors.
  }
}

function mapMemoryHit(hit: SearchHitMemory): PaletteItem {
  const day = (hit.valid_from || hit.recorded_at || "").slice(0, 10);
  const metaParts = [hit.project, day].filter(Boolean);
  return {
    key: `memory:${hit.item_id}`,
    id: hit.item_id,
    group: "memory",
    title: hit.title || hit.item_id,
    snippet: truncate(hit.body, 110),
    meta: metaParts.join(" · "),
    badge: KIND_LABELS[hit.kind] ?? hit.kind,
    badgeVariant: hit.kind === "dead_end" ? "danger" : hit.kind === "invariant" ? "ok" : "info",
    href: buildPath({ name: "memory-detail", id: hit.item_id }),
  };
}

function mapFolioHit(hit: SearchHitFolio): PaletteItem {
  const maybeTileId = (hit as SearchHitFolio & { tileId?: string }).tileId;
  const href = buildPath({
    name: "archive-day",
    day: hit.day,
    ...(maybeTileId ? { tile: maybeTileId } : {}),
  });
  return {
    key: `folios:${hit.day}`,
    id: hit.day,
    group: "folios",
    title: hit.headline || hit.displayDate || hit.day,
    snippet: truncate(hit.matchedSnippet || hit.dayThesis, 110),
    meta: `${hit.day} · ${hit.tileCount} 张卡片`,
    tracks: hit.tracks,
    href,
  };
}

function mapEventHit(hit: SearchHitEvent): PaletteItem {
  const clock = formatClockTime(hit.occurred_at);
  const timeLabel = clock === "—" ? hit.day : `${hit.day} ${clock}`;
  const metaParts = [timeLabel, hit.source, hit.project].filter(Boolean);
  return {
    key: `events:${hit.event_id}`,
    id: hit.event_id,
    group: "events",
    title: hit.title || hit.source_ref || hit.event_id,
    snippet: truncate(hit.snippet, 110),
    meta: metaParts.join(" · "),
    badge: hit.is_error ? "错误" : undefined,
    badgeVariant: hit.is_error ? "danger" : "neutral",
    href: buildPath({
      name: "archive-day",
      day: hit.day,
      tab: "raw",
      event: hit.event_id,
    }),
  };
}

function groupIcon(group: ResultGroupKey) {
  if (group === "memory") return <Brain size={14} className="sp-item-icon" aria-hidden="true" />;
  if (group === "folios") return <FileText size={14} className="sp-item-icon" aria-hidden="true" />;
  return <Terminal size={14} className="sp-item-icon" aria-hidden="true" />;
}

export function SearchPalette({ open, onClose, configuredTracks }: SearchPaletteProps) {
  const { navigate } = useRouter();
  const listboxId = useId();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const itemRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const reqSeqRef = useRef(0);

  const [query, setQuery] = useState("");
  const [filterType, setFilterType] = useState<SearchFilterType>("all");
  const [timeRange, setTimeRange] = useState<SearchTimeRange>("all");
  const [track, setTrack] = useState("");
  const [usedTracks, setUsedTracks] = useState<UsedTrackItem[]>([]);
  const [results, setResults] = useState<UnifiedSearchResponse | null>(null);
  const [semanticEnabled, setSemanticEnabled] = useState<boolean | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retryTick, setRetryTick] = useState(0);
  const [expanded, setExpanded] = useState<Record<ResultGroupKey, boolean>>({
    memory: false,
    folios: false,
    events: false,
  });
  const [activeIndex, setActiveIndex] = useState(0);
  const [recent, setRecent] = useState<RecentSearchItem[]>(() => readRecentItems());

  const since = useMemo(() => rangeToSince(timeRange), [timeRange]);
  const trimmedQuery = query.trim();
  const demo = isDemoMode();

  useShortcut("search", "escape", onClose, {
    enabled: open,
    allowInInput: true,
    description: t("shortcuts.items.closeOverlay"),
    group: t("shortcuts.scopes.search"),
  });

  useEffect(() => {
    if (!open) return;
    setRecent(readRecentItems());
    setActiveIndex(0);
    setError(null);
  }, [open]);

  // Dynamically load used tracks from backend (never hardcoded).
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    api.search
      .usedTracks(since)
      .then((res) => {
        if (cancelled) return;
        const list = Array.isArray(res.tracks) ? res.tracks : [];
        setUsedTracks(list);
        setTrack((prev) => {
          if (!prev) return "";
          return list.some((item) => item.key.toUpperCase() === prev.toUpperCase())
            ? prev
            : "";
        });
      })
      .catch(() => {
        if (!cancelled) setUsedTracks([]);
      });
    return () => {
      cancelled = true;
    };
  }, [open, since]);

  // Probe semantic_enabled once on open when no search has run yet.
  useEffect(() => {
    if (!open || semanticEnabled !== null) return;
    let cancelled = false;
    api.search
      .query({ q: "" })
      .then((res) => {
        if (!cancelled) {
          setSemanticEnabled(Boolean(res.semantic_enabled));
        }
      })
      .catch(() => {
        // Keep silent on empty query metadata probe failure.
      });
    return () => {
      cancelled = true;
    };
  }, [open, semanticEnabled]);

  // Debounced unified search call.
  useEffect(() => {
    if (!open) return;
    const seq = ++reqSeqRef.current;

    if (!trimmedQuery) {
      setResults(null);
      setLoading(false);
      setError(null);
      return;
    }

    setLoading(true);
    setError(null);
    const timer = window.setTimeout(() => {
      api.search
        .query({
          q: trimmedQuery,
          types: filterTypeToApiTypes(filterType),
          since: since || undefined,
          track: track || undefined,
          limit: QUERY_LIMIT,
        })
        .then((res) => {
          if (reqSeqRef.current !== seq) return;
          setResults(res);
          setSemanticEnabled(Boolean(res.semantic_enabled));
          setLoading(false);
          setActiveIndex(0);
        })
        .catch((err) => {
          if (reqSeqRef.current !== seq) return;
          setError(err instanceof Error && err.message ? err.message : t("search.error"));
          setLoading(false);
        });
    }, DEBOUNCE_MS);

    return () => {
      window.clearTimeout(timer);
    };
  }, [open, trimmedQuery, filterType, since, track, retryTick]);

  const trackOptions = useMemo<SelectOption[]>(() => {
    const opts: SelectOption[] = [{ value: "", label: t("archive.allTracks") }];
    for (const item of usedTracks) {
      opts.push({
        value: item.key,
        label: item.zh || item.label || item.key,
      });
    }
    return opts;
  }, [usedTracks]);

  const { visibleGroups, flatItems, totalMatches } = useMemo(() => {
    if (!trimmedQuery || !results) {
      const recentItems: PaletteItem[] = recent.slice(0, MAX_RECENT).map((rec) => ({
        key: `recent:${rec.group}:${rec.href}`,
        id: rec.id,
        group: rec.group,
        title: rec.title,
        snippet: rec.subtitle,
        meta: GROUP_LABELS[rec.group],
        href: rec.href,
        isRecent: true,
      }));
      return {
        visibleGroups: [] as VisibleGroup[],
        flatItems: recentItems,
        totalMatches: 0,
      };
    }

    const mapped: Record<ResultGroupKey, PaletteItem[]> = {
      memory: (results.memory || []).map(mapMemoryHit),
      folios: (results.folios || []).map(mapFolioHit),
      events: (results.events || []).map(mapEventHit),
    };

    const allowedKeys: ResultGroupKey[] =
      filterType === "memory"
        ? ["memory"]
        : filterType === "folio"
          ? ["folios"]
          : filterType === "event"
            ? ["events"]
            : [...GROUP_ORDER];

    const groups: VisibleGroup[] = [];
    const flattened: PaletteItem[] = [];
    let total = 0;

    for (const gKey of allowedKeys) {
      const list = mapped[gKey];
      if (list.length === 0) continue;
      total += list.length;
      const isExpanded = expanded[gKey];
      const shown = isExpanded ? list : list.slice(0, GROUP_LIMIT);
      groups.push({
        key: gKey,
        label: GROUP_LABELS[gKey],
        total: list.length,
        expanded: isExpanded,
        items: shown,
        startIndex: flattened.length,
      });
      flattened.push(...shown);
    }

    return {
      visibleGroups: groups,
      flatItems: flattened,
      totalMatches: total,
    };
  }, [trimmedQuery, results, recent, filterType, expanded]);

  useEffect(() => {
    if (flatItems.length === 0) {
      if (activeIndex !== 0) setActiveIndex(0);
      return;
    }
    if (activeIndex >= flatItems.length) {
      setActiveIndex(flatItems.length - 1);
    }
  }, [flatItems.length, activeIndex]);

  useEffect(() => {
    const active = flatItems[activeIndex];
    if (!active) return;
    const node = itemRefs.current[active.key];
    if (node && typeof node.scrollIntoView === "function") {
      node.scrollIntoView({ block: "nearest" });
    }
  }, [activeIndex, flatItems]);

  const handleOpenItem = useCallback(
    (item: PaletteItem) => {
      const target = safeHref(item.href);
      if (!target) return;
      const entry: RecentSearchItem = {
        id: item.id,
        group: item.group,
        title: item.title,
        subtitle: item.snippet || item.meta,
        href: target,
        openedAt: new Date().toISOString(),
      };
      setRecent((prev) => {
        const next = [
          entry,
          ...prev.filter((r) => !(r.group === entry.group && r.href === entry.href)),
        ].slice(0, MAX_RECENT);
        persistRecentItems(next);
        return next;
      });
      onClose();
      navigate(target);
    },
    [navigate, onClose],
  );

  const handleClearRecent = useCallback(() => {
    setRecent([]);
    removeRecentItems();
  }, []);

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    const target = event.target as HTMLElement | null;
    const tag = target?.tagName.toLowerCase();

    if (event.key === "ArrowDown") {
      if (flatItems.length === 0 || tag === "select") return;
      event.preventDefault();
      setActiveIndex((prev) => (prev + 1) % flatItems.length);
      return;
    }

    if (event.key === "ArrowUp") {
      if (flatItems.length === 0 || tag === "select") return;
      event.preventDefault();
      setActiveIndex((prev) => (prev - 1 + flatItems.length) % flatItems.length);
      return;
    }

    if (event.key === "Tab" && visibleGroups.length > 1) {
      const inInputOrResults =
        tag === "input" || Boolean(target?.closest("[data-sp-results='true']"));
      if (inInputOrResults) {
        event.preventDefault();
        let currentIdx = 0;
        for (let i = 0; i < visibleGroups.length; i += 1) {
          const g = visibleGroups[i];
          if (activeIndex >= g.startIndex && activeIndex < g.startIndex + g.items.length) {
            currentIdx = i;
            break;
          }
        }
        const delta = event.shiftKey ? -1 : 1;
        const nextGroup =
          visibleGroups[(currentIdx + delta + visibleGroups.length) % visibleGroups.length];
        setActiveIndex(nextGroup.startIndex);
      }
      return;
    }

    if (event.key === "Enter") {
      if (tag === "button" || tag === "a" || tag === "select") return;
      const chosen = flatItems[activeIndex];
      if (!chosen) return;
      event.preventDefault();
      handleOpenItem(chosen);
    }
  };

  const activeItem = flatItems[activeIndex];
  const statusText = !trimmedQuery
    ? ""
    : loading
      ? t("search.searching")
      : error
        ? t("search.error")
        : t("search.resultCount", { count: totalMatches });

  const renderItem = (item: PaletteItem, idx: number) => {
    const isSelected = idx === activeIndex;
    const optionId = `${listboxId}-opt-${idx}`;
    return (
      <button
        key={item.key}
        id={optionId}
        ref={(el) => {
          itemRefs.current[item.key] = el;
        }}
        type="button"
        role="option"
        aria-selected={isSelected}
        className={clsx("sp-item", isSelected && "is-active")}
        onMouseEnter={() => setActiveIndex(idx)}
        onClick={() => handleOpenItem(item)}
      >
        <span className="sp-item-top">
          <span className="sp-item-title-row">
            {item.isRecent ? (
              <Clock size={14} className="sp-item-icon" aria-hidden="true" />
            ) : (
              groupIcon(item.group)
            )}
            <span className="sp-item-title">{item.title}</span>
          </span>
          {item.badge && (
            <Badge size="sm" variant={item.badgeVariant ?? "neutral"}>
              {item.badge}
            </Badge>
          )}
        </span>
        {item.snippet && <span className="sp-item-snippet">{item.snippet}</span>}
        <span className="sp-item-meta">
          <span>{item.meta}</span>
          {item.tracks &&
            item.tracks.slice(0, 3).map((tk) => (
              <TrackTag key={tk} track={tk} tracks={configuredTracks} />
            ))}
        </span>
      </button>
    );
  };

  return (
    <Overlay
      open={open}
      onClose={onClose}
      variant="dialog"
      size="lg"
      showCloseButton={false}
      ariaLabel={t("search.title")}
      initialFocusRef={inputRef}
      className="sp-dialog"
      bodyClassName="sp-body"
    >
      <div className="sp-shell" onKeyDown={handleKeyDown}>
        <div className="sp-input-row">
          <Search size={18} className="sp-search-icon" aria-hidden="true" />
          <input
            ref={inputRef}
            type="text"
            role="combobox"
            aria-expanded="true"
            aria-controls={listboxId}
            aria-autocomplete="list"
            aria-activedescendant={activeItem ? `${listboxId}-opt-${activeIndex}` : undefined}
            aria-label={t("search.title")}
            className="sp-input"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveIndex(0);
            }}
            placeholder={t("search.placeholder")}
          />
          {query && (
            <button
              type="button"
              className="sp-clear-recent"
              aria-label="清空输入"
              onClick={() => {
                setQuery("");
                setActiveIndex(0);
                inputRef.current?.focus();
              }}
            >
              {t("common.clear")}
            </button>
          )}
          <IconButton size="sm" aria-label={t("common.close")} onClick={onClose}>
            <X size={16} aria-hidden="true" />
          </IconButton>
        </div>

        <div className="sp-filters">
          <Segmented
            size="sm"
            items={TYPE_OPTIONS}
            value={filterType}
            onChange={(val) => {
              setFilterType(val);
              setActiveIndex(0);
            }}
            ariaLabel="按类型筛选"
          />
          <div className="sp-filter-selects">
            <Select
              aria-label="按时间范围筛选"
              options={RANGE_OPTIONS}
              value={timeRange}
              className="sp-select"
              onChange={(e) => {
                setTimeRange(e.target.value as SearchTimeRange);
                setActiveIndex(0);
              }}
            />
            <Select
              aria-label="按分类筛选"
              options={trackOptions}
              value={track}
              className="sp-select"
              onChange={(e) => {
                setTrack(e.target.value);
                setActiveIndex(0);
              }}
            />
          </div>
        </div>

        {semanticEnabled === false && (
          <div className="sp-notice" role="status">
            <span className="sp-notice-text">
              <Info size={13} aria-hidden="true" />
              <span>语义检索未启用（当前为中文 trigram 全文检索）</span>
            </span>
            <Link to="/settings/about" className="sp-notice-link" onClick={onClose}>
              前往设置查看
            </Link>
          </div>
        )}

        {trimmedQuery && (
          <div className="sp-status-bar" role="status" aria-live="polite">
            <span>{statusText}</span>
            {demo && <span>{t("demo.shortLabel")}</span>}
          </div>
        )}

        <div
          id={listboxId}
          role="listbox"
          aria-label="搜索结果"
          data-sp-results="true"
          className="sp-results"
        >
          {!trimmedQuery ? (
            flatItems.length > 0 ? (
              <section className="sp-group" aria-label="最近打开">
                <div className="sp-group-head">
                  <span className="sp-group-label">最近打开</span>
                  <button
                    type="button"
                    className="sp-clear-recent"
                    onClick={handleClearRecent}
                  >
                    {t("common.clear")}
                  </button>
                </div>
                {flatItems.map((item, idx) => renderItem(item, idx))}
              </section>
            ) : (
              <EmptyState
                className="sp-state-pad"
                icon={<Search size={20} strokeWidth={1.6} />}
                title={t("search.title")}
                reason={t("search.emptyPrompt")}
              />
            )
          ) : loading && !results ? (
            <div className="sp-state-pad">
              <Skeleton lines={4} delayMs={0} label={t("search.searching")} />
            </div>
          ) : error ? (
            <ErrorState
              className="sp-state-pad"
              message={error}
              onRetry={() => setRetryTick((tick) => tick + 1)}
              retryLabel={t("common.retry")}
            />
          ) : visibleGroups.length === 0 && !loading ? (
            <EmptyState
              className="sp-state-pad"
              icon={<Search size={20} strokeWidth={1.6} />}
              title={t("search.noResults", { query: trimmedQuery })}
              reason={t("search.emptyPrompt")}
            />
          ) : (
            visibleGroups.map((group) => {
              const hasMore = group.total > GROUP_LIMIT;
              return (
                <section key={group.key} className="sp-group" aria-label={group.label}>
                  <div className="sp-group-head">
                    <div>
                      <span className="sp-group-label">{group.label}</span>
                      <span className="sp-group-count">{group.total}</span>
                    </div>
                    {hasMore && (
                      <button
                        type="button"
                        className="sp-expand-btn"
                        onClick={() =>
                          setExpanded((prev) => ({
                            ...prev,
                            [group.key]: !prev[group.key],
                          }))
                        }
                      >
                        {group.expanded
                          ? t("common.collapse")
                          : `${t("common.viewAll")} (${group.total})`}
                      </button>
                    )}
                  </div>
                  {group.items.map((item, offset) =>
                    renderItem(item, group.startIndex + offset),
                  )}
                </section>
              );
            })
          )}
        </div>

        <div className="sp-footer">
          <div className="sp-hints">
            <span className="sp-hint">
              <Kbd>↑</Kbd>
              <Kbd>↓</Kbd>
              <span>选择</span>
            </span>
            <span className="sp-hint">
              <Kbd>Tab</Kbd>
              <span>切换分组</span>
            </span>
            <span className="sp-hint">
              <Kbd>Enter</Kbd>
              <span>打开</span>
            </span>
            <span className="sp-hint">
              <Kbd>Esc</Kbd>
              <span>关闭</span>
            </span>
          </div>
        </div>
      </div>
    </Overlay>
  );
}
