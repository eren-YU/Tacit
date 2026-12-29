import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { GitCompare, History, RotateCcw } from "lucide-react";
import type { FolioDayV2, FolioRevisionDetail, FolioRevisionItem } from "../../types/api";
import { api } from "../../api/endpoints";
import { Button, EmptyState, ErrorState, Overlay, Select, Skeleton, useToast } from "../../components/ui";
import { diffFolioFields } from "../../lib/diff";
import { formatClockTime, formatDayZh } from "../../lib/dates";
import { isDemoMode } from "../../demo/flag";
import { t } from "../../copy";
import "./archive.css";

export interface RevisionDrawerProps {
  open: boolean;
  day: string;
  onClose: () => void;
  onRestored?: (folio: FolioDayV2) => void;
}

function formatRevLabel(rev: FolioRevisionItem): string {
  const shortId = rev.rev_id.slice(0, 8);
  const when = formatClockTime(rev.created_at);
  const opLabel = rev.op || rev.author_kind || "rev";
  return `${shortId} · ${opLabel} · ${when}${rev.is_head ? `（${t("archive.revisionCurrent")}）` : ""}`;
}

export const RevisionDrawer: React.FC<RevisionDrawerProps> = ({
  open,
  day,
  onClose,
  onRestored,
}) => {
  const { showToast } = useToast();
  const demo = isDemoMode();

  const [revisions, setRevisions] = useState<FolioRevisionItem[]>([]);
  const [loadingList, setLoadingList] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  const [baseRevId, setBaseRevId] = useState("");
  const [targetRevId, setTargetRevId] = useState("");
  const [onlyChanged, setOnlyChanged] = useState(true);

  const detailCacheRef = useRef<Map<string, FolioRevisionDetail>>(new Map());
  const [detailTick, setDetailTick] = useState(0);
  const [loadingDiff, setLoadingDiff] = useState(false);

  const [confirmRev, setConfirmRev] = useState<FolioRevisionItem | null>(null);
  const [restoring, setRestoring] = useState(false);

  const fetchList = useCallback(async () => {
    if (!day) return;
    setLoadingList(true);
    setListError(null);
    try {
      const res = await api.folios.revisions(day);
      const list = res.revisions ?? [];
      setRevisions(list);
      if (list.length >= 2) {
        setTargetRevId((prev) => (list.some((r) => r.rev_id === prev) ? prev : list[0].rev_id));
        setBaseRevId((prev) => (list.some((r) => r.rev_id === prev) ? prev : list[1].rev_id));
      } else if (list.length === 1) {
        setTargetRevId(list[0].rev_id);
        setBaseRevId(list[0].rev_id);
      }
    } catch (err) {
      setListError(err instanceof Error ? err.message : t("common.error"));
    } finally {
      setLoadingList(false);
    }
  }, [day]);

  useEffect(() => {
    if (!open) return;
    detailCacheRef.current.clear();
    setDetailTick((n) => n + 1);
    void fetchList();
  }, [open, day, fetchList]);

  useEffect(() => {
    if (!open || !day) return;
    const ids = Array.from(new Set([baseRevId, targetRevId].filter(Boolean)));
    const missing = ids.filter((id) => !detailCacheRef.current.has(id));
    if (missing.length === 0) return;

    let cancelled = false;
    setLoadingDiff(true);
    void Promise.all(
      missing.map(async (revId) => {
        const res = await api.folios.revisionDetail(day, revId);
        detailCacheRef.current.set(revId, res.revision);
      })
    )
      .then(() => {
        if (!cancelled) setDetailTick((n) => n + 1);
      })
      .catch((err) => {
        if (!cancelled) {
          showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingDiff(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, day, baseRevId, targetRevId, showToast]);

  const diffs = useMemo(() => {
    void detailTick;
    const base = baseRevId ? detailCacheRef.current.get(baseRevId)?.folio : null;
    const target = targetRevId ? detailCacheRef.current.get(targetRevId)?.folio : null;
    if (!base || !target) return [];
    const all = diffFolioFields(base, target);
    return onlyChanged ? all.filter((d) => d.changed) : all;
  }, [baseRevId, targetRevId, onlyChanged, detailTick]);

  const handleRestore = async () => {
    if (!confirmRev || demo) return;
    setRestoring(true);
    try {
      const res = await api.folios.restore(day, confirmRev.rev_id);
      showToast(t("archive.restoredToast", { rev: confirmRev.rev_id.slice(0, 8) }), { tone: "ok" });
      setConfirmRev(null);
      onRestored?.(res.folio);
      await fetchList();
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setRestoring(false);
    }
  };

  const selectOptions = revisions.map((rev) => ({
    value: rev.rev_id,
    label: formatRevLabel(rev),
  }));

  const targetMeta = revisions.find((r) => r.rev_id === targetRevId);
  const baseMeta = revisions.find((r) => r.rev_id === baseRevId);

  return (
    <>
      <Overlay
        open={open}
        onClose={onClose}
        variant="drawer"
        size="xl"
        title={t("archive.revisionsTitle")}
        description={formatDayZh(day)}
      >
        <div className="ar-rev">
          {loadingList ? (
            <Skeleton lines={5} label={t("common.loading")} />
          ) : listError ? (
            <ErrorState message={listError} onRetry={() => void fetchList()} />
          ) : revisions.length === 0 ? (
            <EmptyState
              icon={<History size={20} />}
              title={t("archive.revisionsEmpty")}
            />
          ) : (
            <>
              <div className="ar-rev-list" aria-label={t("archive.revisions")}>
                {revisions.map((rev) => (
                  <div key={rev.rev_id} className="ar-rev-row">
                    <div className="ar-detail-bar-l">
                      <code className="dm-chip">{rev.rev_id.slice(0, 8)}</code>
                      <span className="dm-event-src">{rev.op || rev.author_kind}</span>
                      <span className="dm-event-time">{formatClockTime(rev.created_at)}</span>
                      {rev.is_head && (
                        <span className="dm-chip dm-chip--edited">
                          {t("archive.revisionCurrent")}
                        </span>
                      )}
                    </div>
                    <div className="ar-detail-bar-r">
                      {!rev.is_head && (
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<RotateCcw size={13} />}
                          disabled={demo}
                          title={demo ? "示例模式只读" : "恢复此版本"}
                          onClick={() => setConfirmRev(rev)}
                        >
                          恢复此版本
                        </Button>
                      )}
                    </div>
                  </div>
                ))}
              </div>

              <div className="ar-rev-row">
                <div style={{ flex: "1 1 200px", minWidth: 0 }}>
                  <Select
                    label={t("archive.compareFrom")}
                    value={baseRevId}
                    options={selectOptions}
                    onChange={(e) => setBaseRevId(e.target.value)}
                  />
                </div>
                <div style={{ flex: "1 1 200px", minWidth: 0 }}>
                  <Select
                    label={t("archive.compareTo")}
                    value={targetRevId}
                    options={selectOptions}
                    onChange={(e) => setTargetRevId(e.target.value)}
                  />
                </div>
                <Button
                  variant={onlyChanged ? "primary" : "secondary"}
                  size="sm"
                  icon={<GitCompare size={13} />}
                  onClick={() => setOnlyChanged((prev) => !prev)}
                >
                  {onlyChanged ? "仅看变更" : "显示全部字段"}
                </Button>
              </div>

              <section className="ar-diff" aria-live="polite" aria-label={t("archive.compareTitle")}>
                {loadingDiff ? (
                  <Skeleton lines={4} label={t("common.loading")} />
                ) : baseRevId === targetRevId ? (
                  <p className="ar-empty-sub">请选择两个不同的版本进行对比。</p>
                ) : diffs.length === 0 ? (
                  <p className="ar-empty-sub">{t("archive.diffUnchanged")}</p>
                ) : (
                  diffs.map((field) => (
                    <article key={field.key} className="ar-diff-field">
                      <div className="ar-diff-label">
                        {field.tileTitle ? `${field.tileTitle} · ${field.label}` : field.label}
                        {!field.changed && `（${t("archive.diffUnchanged")}）`}
                      </div>
                      <div className="ar-diff-text">
                        {field.segments.map((seg, idx) => {
                          if (seg.added) {
                            return (
                              <mark key={idx} className="ar-diff-add">
                                {seg.value}
                              </mark>
                            );
                          }
                          if (seg.removed) {
                            return (
                              <del key={idx} className="ar-diff-del">
                                {seg.value}
                              </del>
                            );
                          }
                          return <React.Fragment key={idx}>{seg.value}</React.Fragment>;
                        })}
                      </div>
                    </article>
                  ))
                )}

                {baseMeta && targetMeta && !baseMeta.is_head && baseMeta.rev_id !== targetMeta.rev_id && (
                  <div>
                    <Button
                      variant="secondary"
                      size="sm"
                      icon={<RotateCcw size={13} />}
                      disabled={demo}
                      title={demo ? "示例模式只读" : "恢复基准版本"}
                      onClick={() => setConfirmRev(baseMeta)}
                    >
                      恢复此版本（{baseMeta.rev_id.slice(0, 8)}）
                    </Button>
                  </div>
                )}
              </section>
            </>
          )}
        </div>
      </Overlay>

      <Overlay
        open={Boolean(confirmRev)}
        onClose={() => setConfirmRev(null)}
        variant="dialog"
        size="sm"
        title={t("archive.restoreConfirmTitle", {
          rev: confirmRev?.rev_id.slice(0, 8) ?? "",
        })}
        description={t("archive.restoreConfirmBody")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmRev(null)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              loading={restoring}
              disabled={demo}
              title={demo ? "示例模式只读" : undefined}
              onClick={() => void handleRestore()}
            >
              {t("common.confirm")}
            </Button>
          </>
        }
      >
        <p className="ar-empty-sub">
          将基于修订 <code>{confirmRev?.rev_id.slice(0, 8)}</code> 生成新的头部版本。
        </p>
      </Overlay>
    </>
  );
};

export default RevisionDrawer;
