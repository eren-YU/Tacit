import React, { useEffect, useMemo, useRef } from "react";
import clsx from "clsx";
import { Layers, Star } from "lucide-react";
import { useShortcut } from "../../app/shortcuts";
import { EventRow } from "../../components/domain";
import { EmptyState, Kbd } from "../../components/ui";
import { t } from "../../copy";
import type { CurationAction, SubstrateEventRow, TrackConfigItem } from "../../types/api";

export type TimelineFilter = "all" | "A" | "B" | "C" | "star";

export interface EventTimelineProps {
  events: SubstrateEventRow[];
  curation: Record<string, string>;
  filter: TimelineFilter;
  onFilterChange: (f: TimelineFilter) => void;
  onCurate?: (eventId: string, action: CurationAction) => void;
  highlightEventId?: string;
  readOnly?: boolean;
  configuredTracks?: TrackConfigItem[];
}

const READ_ONLY_TITLE = "示例模式只读";

const FILTER_TABS: Array<{ key: TimelineFilter; label: string; shortcut: string }> = [
  { key: "all", label: t("common.all"), shortcut: "1" },
  { key: "A", label: t("today.tabProofs"), shortcut: "2" },
  { key: "B", label: t("today.tabDecisions"), shortcut: "3" },
  { key: "C", label: t("today.tabLeads"), shortcut: "4" },
  { key: "star", label: "★", shortcut: "5" },
];

function getEffectiveCuration(
  ev: SubstrateEventRow,
  curation: Record<string, string>
): CurationAction {
  const raw = curation[ev.event_id] ?? ev.curation ?? "normal";
  if (raw === "star" || raw === "exclude" || raw === "rescue" || raw === "normal") {
    return raw;
  }
  return "normal";
}

function resolveTrackColor(
  ev: SubstrateEventRow,
  tracks?: TrackConfigItem[]
): string | undefined {
  if (!tracks || tracks.length === 0) return undefined;
  const rawTrack = typeof ev.metadata?.track === "string" ? ev.metadata.track : "";
  if (rawTrack) {
    const found = tracks.find(
      (tr) => tr.key.toLowerCase() === rawTrack.toLowerCase()
    );
    if (found) return found.color;
  }
  const hay = `${ev.project} ${ev.title}`.toLowerCase();
  const matched = tracks.find((tr) =>
    tr.keywords.some((kw) => kw && hay.includes(kw.toLowerCase()))
  );
  return matched?.color;
}

export const EventTimeline: React.FC<EventTimelineProps> = ({
  events,
  curation,
  filter,
  onFilterChange,
  onCurate,
  highlightEventId,
  readOnly = false,
  configuredTracks,
}) => {
  const highlightRef = useRef<HTMLDivElement | null>(null);

  useShortcut("today", "1", () => onFilterChange("all"), {
    group: "今天",
    description: "筛选全部原料",
  });
  useShortcut("today", "2", () => onFilterChange("A"), {
    group: "今天",
    description: "筛选产出 (A)",
  });
  useShortcut("today", "3", () => onFilterChange("B"), {
    group: "今天",
    description: "筛选过程 (B)",
  });
  useShortcut("today", "4", () => onFilterChange("C"), {
    group: "今天",
    description: "筛选线索 (C)",
  });
  useShortcut("today", "5", () => onFilterChange("star"), {
    group: "今天",
    description: "筛选标星重点",
  });

  const sortedEvents = useMemo(
    () =>
      [...events].sort((a, b) =>
        (b.occurred_at || "").localeCompare(a.occurred_at || "")
      ),
    [events]
  );

  const counts = useMemo(() => {
    const c: Record<TimelineFilter, number> = { all: 0, A: 0, B: 0, C: 0, star: 0 };
    for (const ev of sortedEvents) {
      c.all += 1;
      if (ev.tier === "A" || ev.tier === "B" || ev.tier === "C") {
        c[ev.tier] += 1;
      }
      if (getEffectiveCuration(ev, curation) === "star") {
        c.star += 1;
      }
    }
    return c;
  }, [sortedEvents, curation]);

  const visibleEvents = useMemo(() => {
    if (filter === "all") return sortedEvents;
    if (filter === "star") {
      return sortedEvents.filter((ev) => getEffectiveCuration(ev, curation) === "star");
    }
    return sortedEvents.filter((ev) => ev.tier === filter);
  }, [sortedEvents, curation, filter]);

  useEffect(() => {
    if (!highlightEventId) return;
    const node = highlightRef.current;
    if (node && typeof node.scrollIntoView === "function") {
      node.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [highlightEventId, visibleEvents.length]);

  return (
    <section className="td-timeline" aria-label={t("today.materialsTitle")}>
      <div className="td-filter-bar" role="toolbar" aria-label={t("today.materialsTitle")}>
        <div className="td-filter-group">
          {FILTER_TABS.map((tab) => {
            const active = filter === tab.key;
            return (
              <button
                key={tab.key}
                type="button"
                className={clsx("td-filter-btn", active && "is-active")}
                aria-pressed={active}
                title={tab.key === "star" ? "标星重点" : tab.label}
                onClick={() => onFilterChange(tab.key)}
              >
                {tab.key === "star" ? (
                  <Star size={13} aria-label="标星" />
                ) : (
                  <span>{tab.label}</span>
                )}
                <span className="td-filter-cnt">{counts[tab.key]}</span>
                <Kbd singleKey>{tab.shortcut}</Kbd>
              </button>
            );
          })}
        </div>
        {readOnly && (
          <span className="td-ro-tag" title={READ_ONLY_TITLE}>
            {READ_ONLY_TITLE}
          </span>
        )}
      </div>

      {visibleEvents.length === 0 ? (
        <EmptyState
          icon={<Layers size={20} strokeWidth={1.6} />}
          title={filter === "all" ? t("today.materialsEmpty") : "当前筛选下暂无记录"}
          reason={
            filter !== "all" ? "点击「全部」或按 1 查看当日完整原料。" : undefined
          }
        />
      ) : (
        <div className="td-event-list">
          {visibleEvents.map((ev) => {
            const isHighlighted = Boolean(highlightEventId && ev.event_id === highlightEventId);
            const trackColor = resolveTrackColor(ev, configuredTracks);
            return (
              <div
                key={ev.event_id}
                ref={isHighlighted ? highlightRef : undefined}
                className={clsx(
                  "td-event-wrap",
                  isHighlighted && "td-event-wrap--highlight"
                )}
                style={
                  trackColor
                    ? ({ "--td-trk": trackColor } as React.CSSProperties)
                    : undefined
                }
              >
                <EventRow
                  event={ev}
                  curation={getEffectiveCuration(ev, curation)}
                  onCurate={!readOnly && onCurate ? onCurate : undefined}
                />
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
};
