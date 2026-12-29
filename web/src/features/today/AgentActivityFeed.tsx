import React, { useMemo, useState } from "react";
import clsx from "clsx";
import { Activity, PlugZap } from "lucide-react";
import { api } from "../../api/endpoints";
import { useResource } from "../../api/resource";
import { Link } from "../../app/router";
import { buildPath } from "../../app/routes";
import { EmptyState, ErrorState, Skeleton, useToast } from "../../components/ui";
import { t } from "../../copy";
import { formatClockTime } from "../../lib/dates";
import type {
  InjectionItem,
  InjectionSessionGroup,
  KnowledgeSummary,
} from "../../types/api";

const READ_ONLY_TITLE = "示例模式只读";

export interface AgentActivityFeedProps {
  day: string;
  hooksInstalled?: boolean;
  readOnly?: boolean;
  refreshKey?: number;
}

function formatAgentLabel(agent: string): string {
  const lower = (agent || "").toLowerCase();
  if (lower.includes("claude")) return "Claude Code";
  if (lower.includes("codex")) return "Codex";
  return agent || "Agent";
}

function formatKChip(itemId: string): string {
  const clean = itemId.trim();
  const tail = clean.startsWith("K") || clean.startsWith("k") ? clean.slice(1) : clean;
  return `#K${tail.slice(0, 4)}`;
}

function getVerdict(
  inj: InjectionItem,
  itemId: string,
  localOverrides: Record<string, string>
): string {
  const override = localOverrides[`${inj.id}:${itemId}`];
  if (override) return override;
  const entry = inj.feedback?.[itemId];
  if (!entry) return "";
  return typeof entry === "string" ? entry : entry.verdict || "";
}

function groupSessions(
  injections: InjectionItem[],
  provided?: InjectionSessionGroup[]
): InjectionSessionGroup[] {
  const list =
    provided && provided.length > 0
      ? [...provided]
      : (() => {
          const map = new Map<string, InjectionSessionGroup>();
          for (const inj of injections) {
            const key = inj.session_id || `sess-${inj.id}`;
            const cur = map.get(key);
            if (!cur) {
              map.set(key, {
                session_id: key,
                agent: inj.agent,
                project: inj.project,
                first_at: inj.at,
                last_at: inj.at,
                count: 1,
                injections: [inj],
              });
            } else {
              cur.count += 1;
              cur.injections.push(inj);
              if ((inj.at || "") < cur.first_at) cur.first_at = inj.at;
              if ((inj.at || "") > cur.last_at) cur.last_at = inj.at;
            }
          }
          return Array.from(map.values());
        })();

  return list.sort((a, b) => (b.last_at || "").localeCompare(a.last_at || ""));
}

export const AgentActivityFeed: React.FC<AgentActivityFeedProps> = ({
  day,
  hooksInstalled = true,
  readOnly = false,
  refreshKey = 0,
}) => {
  const { showToast } = useToast();
  const [localVerdicts, setLocalVerdicts] = useState<Record<string, string>>({});
  const [pendingKey, setPendingKey] = useState<string>("");

  const { data, error, loading, refetch } = useResource(
    `injections:${day}:${refreshKey}`,
    () => api.injections.list(day),
    { tags: ["injections", `injections:${day}`] }
  );

  const sessions = useMemo(
    () => (data ? groupSessions(data.injections || [], data.sessions) : []),
    [data]
  );

  const itemsById = useMemo<Record<string, KnowledgeSummary>>(() => {
    const map: Record<string, KnowledgeSummary> = { ...(data?.items_by_id || {}) };
    for (const inj of data?.injections || []) {
      for (const it of inj.items || []) {
        if (!map[it.item_id]) map[it.item_id] = it;
      }
    }
    return map;
  }, [data]);

  const handleMarkNotApplicable = async (inj: InjectionItem, itemId: string) => {
    if (readOnly) return;
    const key = `${inj.id}:${itemId}`;
    setPendingKey(key);
    setLocalVerdicts((prev) => ({ ...prev, [key]: "not_applicable" }));
    try {
      await api.injections.feedback(inj.id, itemId, "not_applicable");
      showToast({ message: t("today.agentFeedbackSaved"), tone: "ok" });
    } catch {
      setLocalVerdicts((prev) => {
        const next = { ...prev };
        delete next[key];
        return next;
      });
      showToast({ message: t("common.saveFailed"), tone: "danger" });
    } finally {
      setPendingKey("");
    }
  };

  const totalCount = data?.count ?? 0;

  return (
    <section className="td-card" aria-label={t("today.agentActivity")}>
      <div className="td-card-head">
        <h2 className="td-card-title">
          <Activity size={14} aria-hidden="true" />
          <span>{t("today.agentActivity")}</span>
        </h2>
        {totalCount > 0 && (
          <span className="td-card-meta">
            {t("today.agentInjectCount", { count: totalCount })}
          </span>
        )}
      </div>

      {!hooksInstalled && sessions.length === 0 ? (
        <EmptyState
          icon={<PlugZap size={20} strokeWidth={1.6} />}
          title="尚未安装 Agent Hook"
          reason="安装后可在 Claude Code 与 Codex 会话启动时自动注入已确认的记忆。"
          action={
            <Link
              className="td-folio-link"
              to={buildPath({ name: "settings", section: "agents" })}
            >
              {t("settings.agents.installHooks")}
            </Link>
          }
        />
      ) : loading && !data ? (
        <Skeleton lines={3} height={16} delayMs={200} />
      ) : error && !data ? (
        <ErrorState message={error.message} onRetry={() => void refetch()} />
      ) : sessions.length === 0 ? (
        <p className="td-muted">{t("today.agentActivityEmpty")}</p>
      ) : (
        <div className="td-sess-list">
          {sessions.map((sess) => (
            <article key={sess.session_id} className="td-sess">
              <div className="td-sess-head">
                <span>
                  {formatAgentLabel(sess.agent)}
                  {sess.project ? ` · ${sess.project}` : ""}
                </span>
                <span>{formatClockTime(sess.last_at)}</span>
              </div>

              {sess.injections.map((inj) =>
                inj.item_ids.map((itemId) => {
                  const summary = itemsById[itemId];
                  const fullTitle = summary?.title || itemId;
                  const verdict = getVerdict(inj, itemId, localVerdicts);
                  const isBad = verdict === "not_applicable";
                  const key = `${inj.id}:${itemId}`;
                  return (
                    <div key={key} className="td-inj-item">
                      <Link
                        className="td-kchip"
                        to={buildPath({ name: "memory-detail", id: itemId })}
                        title={summary ? `${fullTitle} (${summary.project || "通用"})` : itemId}
                      >
                        <span>{formatKChip(itemId)}</span>
                        <span className="td-kchip-title">{fullTitle}</span>
                      </Link>
                      <button
                        type="button"
                        className={clsx("td-fb-btn", isBad && "is-done")}
                        disabled={readOnly || isBad || pendingKey === key}
                        title={readOnly ? READ_ONLY_TITLE : "标记此记忆不适用于本次会话"}
                        onClick={() => void handleMarkNotApplicable(inj, itemId)}
                      >
                        {isBad ? "已标不该注入" : "不该注入"}
                      </button>
                    </div>
                  );
                })
              )}
            </article>
          ))}
        </div>
      )}
    </section>
  );
};
