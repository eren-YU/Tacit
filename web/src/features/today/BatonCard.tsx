import React from "react";
import { ArrowRight, Compass } from "lucide-react";
import { Link } from "../../app/router";
import { buildPath } from "../../app/routes";
import { Skeleton } from "../../components/ui";
import { t } from "../../copy";
import { formatDayZh } from "../../lib/dates";

export interface BatonCardProps {
  baton: string;
  fromDay: string;
  loading?: boolean;
}

export const BatonCard: React.FC<BatonCardProps> = ({ baton, fromDay, loading = false }) => {
  const text = baton.trim();
  const hasBaton = Boolean(text);

  return (
    <section className="td-card td-baton-card" aria-label={t("today.baton")}>
      <div className="td-card-head">
        <h2 className="td-card-title">
          <Compass size={14} aria-hidden="true" />
          <span>{t("today.baton")}</span>
        </h2>
        {fromDay && (
          <Link
            className="td-baton-link"
            to={buildPath({ name: "archive-day", day: fromDay })}
          >
            <span>{t("today.batonFrom", { day: formatDayZh(fromDay) })}</span>
            <ArrowRight size={12} aria-hidden="true" />
          </Link>
        )}
      </div>

      {loading && !hasBaton ? (
        <Skeleton lines={2} height={13} delayMs={180} />
      ) : hasBaton ? (
        <p className="td-baton-text">{text}</p>
      ) : (
        <p className="td-muted">{t("today.batonEmpty")}</p>
      )}
    </section>
  );
};
