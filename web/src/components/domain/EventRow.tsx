import React, { useState } from "react";
import clsx from "clsx";
import { Ban, ChevronDown, ChevronUp, LifeBuoy, RotateCcw, Star } from "lucide-react";
import type { CurationAction, FilteredEventRow, SubstrateEventRow } from "../../types/api";
import { formatClockTime } from "../../lib/dates";
import { TierTag } from "./TierTag";

const SOURCE_LABELS: Record<string, string> = {
  git: "Git",
  claude_code: "Claude Code",
  codex: "Codex",
  codex_memory: "Codex",
  agy: "AGY",
  deepseek_harness: "DSH",
  zcode: "ZCode",
  feishu: "飞书",
  obsidian: "Obsidian",
  inbox: "投递箱",
  ingest: "随手记",
  proof: "文件",
  harbor: "Harbor",
  focus: "焦点",
};

function formatSourceLabel(src: string): string {
  if (!src) return "未知";
  if (SOURCE_LABELS[src]) return SOURCE_LABELS[src];
  if (src.startsWith("plugin:")) return `插件·${src.slice(7)}`;
  return src;
}

export interface EventRowProps {
  event: SubstrateEventRow | FilteredEventRow;
  curation?: CurationAction;
  filtered?: boolean;
  busy?: boolean;
  defaultExpanded?: boolean;
  onCurate?: (eventId: string, action: CurationAction) => void;
  className?: string;
}

export const EventRow: React.FC<EventRowProps> = ({
  event,
  curation,
  filtered = false,
  busy = false,
  defaultExpanded = false,
  onCurate,
  className,
}) => {
  const [expanded, setExpanded] = useState(defaultExpanded);

  const tier = "tier" in event ? event.tier : undefined;
  const eventCuration = "curation" in event ? event.curation : undefined;
  const activeCuration: CurationAction = curation ?? eventCuration ?? "normal";
  const dropLabel = "drop_label" in event ? event.drop_label || event.drop_reason : "";

  const isStarred = activeCuration === "star";
  const isExcluded = activeCuration === "exclude";
  const isRescued = activeCuration === "rescue";

  const trimmedExcerpt = (event.excerpt || "").trim();
  const trimmedTitle = (event.title || "").trim();
  const hasExpandableExcerpt = Boolean(trimmedExcerpt && trimmedExcerpt !== trimmedTitle);

  return (
    <article
      className={clsx(
        "dm-event",
        isStarred && "dm-event--star",
        isExcluded && "dm-event--exclude",
        className
      )}
    >
      <div className="dm-event-top">
        <div className="dm-event-meta">
          <span className="dm-event-time">{formatClockTime(event.occurred_at)}</span>
          {tier && <TierTag tier={tier} compact />}
          <span className="dm-event-src">{formatSourceLabel(event.source)}</span>
          {event.project && (
            <span className="dm-event-proj" title={event.project}>
              {event.project}
            </span>
          )}
          {filtered && dropLabel && <span className="dm-chip">{dropLabel}</span>}
          {!filtered && isRescued && <span className="dm-chip dm-chip--edited">已捞回</span>}
        </div>

        {onCurate && (
          <div className="dm-event-actions">
            {filtered ? (
              <button
                type="button"
                className="dm-event-act dm-event-act--rescue"
                disabled={busy}
                onClick={() => onCurate(event.event_id, "rescue")}
              >
                <LifeBuoy size={13} aria-hidden="true" />
                <span>捞回</span>
              </button>
            ) : (
              <>
                <button
                  type="button"
                  className={clsx("dm-event-act dm-event-act--star", isStarred && "is-on")}
                  disabled={busy}
                  aria-pressed={isStarred}
                  title={isStarred ? "取消重点" : "标为重点，编译时优先收录"}
                  onClick={() => onCurate(event.event_id, isStarred ? "normal" : "star")}
                >
                  <Star size={13} aria-hidden="true" />
                  <span>重点</span>
                </button>
                <button
                  type="button"
                  className={clsx("dm-event-act dm-event-act--exclude", isExcluded && "is-on")}
                  disabled={busy}
                  aria-pressed={isExcluded}
                  title={isExcluded ? "恢复纳入编译" : "剔除此条记录"}
                  onClick={() => onCurate(event.event_id, isExcluded ? "normal" : "exclude")}
                >
                  {isExcluded ? (
                    <RotateCcw size={13} aria-hidden="true" />
                  ) : (
                    <Ban size={13} aria-hidden="true" />
                  )}
                  <span>{isExcluded ? "恢复" : "剔除"}</span>
                </button>
              </>
            )}
          </div>
        )}
      </div>

      <div className="dm-event-title-row">
        <div className="dm-event-title">{trimmedTitle || "（无标题记录）"}</div>
        {hasExpandableExcerpt && (
          <button
            type="button"
            className="dm-event-act"
            aria-expanded={expanded}
            aria-label={expanded ? "收起摘要" : "展开摘要"}
            onClick={() => setExpanded((prev) => !prev)}
          >
            {expanded ? (
              <ChevronUp size={13} aria-hidden="true" />
            ) : (
              <ChevronDown size={13} aria-hidden="true" />
            )}
            <span>{expanded ? "收起" : "摘要"}</span>
          </button>
        )}
      </div>

      {hasExpandableExcerpt && expanded && (
        <pre className="dm-event-excerpt">{trimmedExcerpt}</pre>
      )}
    </article>
  );
};
