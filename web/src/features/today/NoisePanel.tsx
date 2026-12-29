import React, { useState } from "react";
import { ChevronDown, ChevronUp, Filter } from "lucide-react";
import { useShortcut } from "../../app/shortcuts";
import { EventRow } from "../../components/domain";
import { Kbd } from "../../components/ui";
import { t } from "../../copy";
import type { FilteredEventRow } from "../../types/api";

const READ_ONLY_TITLE = "示例模式只读";

export interface NoisePanelProps {
  filtered: FilteredEventRow[];
  onRescue?: (eventId: string) => void;
  readOnly?: boolean;
  open?: boolean;
  onToggle?: () => void;
}

export const NoisePanel: React.FC<NoisePanelProps> = ({
  filtered,
  onRescue,
  readOnly = false,
  open,
  onToggle,
}) => {
  const [internalOpen, setInternalOpen] = useState(false);
  const isControlled = open !== undefined;
  const isOpen = isControlled ? open : internalOpen;

  const handleToggle = () => {
    if (onToggle) {
      onToggle();
    }
    if (!isControlled) {
      setInternalOpen((prev) => !prev);
    }
  };

  useShortcut("today", "x", handleToggle, {
    group: "今天",
    description: "展开或收起已过滤记录",
  });

  return (
    <section className="td-card" aria-label={t("today.filtered")}>
      <button
        type="button"
        className="td-noise-toggle"
        aria-expanded={isOpen}
        onClick={handleToggle}
      >
        <span className="td-card-title">
          <Filter size={14} aria-hidden="true" />
          <span>{t("today.filteredCount", { count: filtered.length })}</span>
          {readOnly && (
            <span className="td-ro-tag" title={READ_ONLY_TITLE}>
              只读
            </span>
          )}
        </span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <Kbd singleKey>x</Kbd>
          {isOpen ? (
            <ChevronUp size={15} aria-hidden="true" />
          ) : (
            <ChevronDown size={15} aria-hidden="true" />
          )}
        </span>
      </button>

      {isOpen && (
        <div className="td-noise-body">
          {filtered.length === 0 ? (
            <p className="td-muted">{t("today.filteredEmpty")}</p>
          ) : (
            <div className="td-event-list">
              {filtered.map((row) => (
                <EventRow
                  key={row.event_id}
                  event={row}
                  filtered
                  onCurate={
                    !readOnly && onRescue ? (eventId) => onRescue(eventId) : undefined
                  }
                />
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
};
