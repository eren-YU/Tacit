import React from "react";
import { TrendingUp } from "lucide-react";
import { api } from "../../api/endpoints";
import { useResource } from "../../api/resource";
import { Link } from "../../app/router";
import { buildPath } from "../../app/routes";
import { ErrorState, Skeleton } from "../../components/ui";
import { t } from "../../copy";

export interface WeeklyCompoundCardProps {
  week?: string;
}

export const WeeklyCompoundCard: React.FC<WeeklyCompoundCardProps> = ({ week = "" }) => {
  const { data, error, loading, refetch } = useResource(
    `metrics:weekly:${week || "current"}`,
    () => api.metrics.weekly(week),
    { tags: ["metrics"] }
  );

  return (
    <section className="td-card" aria-label={t("today.compoundCard")}>
      <div className="td-card-head">
        <h2 className="td-card-title">
          <TrendingUp size={14} aria-hidden="true" />
          <span>{t("today.compoundCard")}</span>
        </h2>
        {data?.week && <span className="td-card-meta">{data.week}</span>}
      </div>

      {loading && !data ? (
        <Skeleton height={56} delayMs={200} />
      ) : error && !data ? (
        <ErrorState message={error.message} onRetry={() => void refetch()} />
      ) : data ? (
        <>
          <div className="td-metrics-grid">
            <Link className="td-metric-tile" to={buildPath({ name: "memory" })}>
              <span className="td-metric-val">{data.injections}</span>
              <span className="td-metric-lbl">注入</span>
            </Link>
            <Link
              className="td-metric-tile"
              to={buildPath({ name: "memory", status: "active" })}
            >
              <span className="td-metric-val">{data.referenced}</span>
              <span className="td-metric-lbl">被引用</span>
            </Link>
            <Link
              className="td-metric-tile"
              to={buildPath({ name: "memory", status: "active", view: "timeline" })}
            >
              <span className="td-metric-val">{data.avoided_recurrences}</span>
              <span className="td-metric-lbl">避免复发</span>
            </Link>
          </div>
          <p className="td-muted">{t("today.compoundCardHint")}</p>
        </>
      ) : (
        <p className="td-muted">{t("today.compoundCardEmpty")}</p>
      )}
    </section>
  );
};
