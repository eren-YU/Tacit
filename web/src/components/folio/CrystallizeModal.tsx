import React, { useEffect, useState } from "react";
import { SPECIMEN_CRYSTAL_TEXTS } from "../../data/specimenFolios";
import { folioApi } from "../../lib/folioApi";
import { buildWeekMarkdown, buildWeekSlots, downloadMarkdownFile } from "../../lib/markdownExport";
import type { CrystallizeReportV2, FolioDayV2, SettingsSectionId, TrackConfigItem } from "../../types/folio";

interface CrystallizeModalProps {
  open: boolean;
  weekMonday: string;
  weekFolios: FolioDayV2[];
  tracks: TrackConfigItem[];
  isSpecimen: boolean;
  hasApiKey: boolean;
  onClose: () => void;
  onOpenSettings: (section?: SettingsSectionId) => void;
  onCopy: (text: string, label: string) => void;
  onToast: (msg: string) => void;
}

export const CrystallizeModal: React.FC<CrystallizeModalProps> = ({
  open,
  weekMonday,
  weekFolios,
  tracks,
  isSpecimen,
  hasApiKey,
  onClose,
  onOpenSettings,
  onCopy,
  onToast,
}) => {
  const [mode, setMode] = useState<"weekly" | "star">("weekly");
  const [report, setReport] = useState<CrystallizeReportV2 | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const slots = buildWeekSlots(weekMonday);
  const startDay = slots[0].day;
  const endDay = slots[6].day;
  const hasWeekFolios = weekFolios.length > 0;

  useEffect(() => {
    setReport(null);
    setErr("");
  }, [weekMonday, isSpecimen]);

  useEffect(() => {
    if (!open || isSpecimen || !hasWeekFolios) return;
    let cancelled = false;
    folioApi
      .getCachedCrystallize({ startDay, endDay })
      .then((res) => {
        if (!cancelled && res.cached) {
          setReport(res.cached);
        }
      })
      .catch(() => {
        // Ignore cache lookup failure; user can still generate live.
      });
    return () => {
      cancelled = true;
    };
  }, [open, isSpecimen, hasWeekFolios, startDay, endDay]);

  if (!open) return null;

  const generateLive = async () => {
    setBusy(true);
    setErr("");
    try {
      const res = await folioApi.crystallize({
        startDay,
        endDay,
        force: Boolean(report),
      });
      setReport(res);
      onToast(`✓ 已生成 ${startDay} 至 ${endDay} 周报`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadWeekMd = () => {
    const reportForExport: CrystallizeReportV2 | null = isSpecimen
      ? {
          windowLabel: `${startDay} – ${endDay}`,
          weekly: SPECIMEN_CRYSTAL_TEXTS.weekly,
          star: SPECIMEN_CRYSTAL_TEXTS.star,
        }
      : report;
    const md = buildWeekMarkdown(weekMonday, weekFolios, reportForExport, tracks);
    downloadMarkdownFile(`tacit-week-${startDay}.md`, md);
    onToast("✓ 已下载本周 Markdown 战报");
  };

  const text = isSpecimen
    ? SPECIMEN_CRYSTAL_TEXTS[mode]
    : report
    ? report[mode]
    : "";

  return (
    <div
      className="overlay open"
      role="dialog"
      aria-modal="true"
      onClick={(ev) => ev.target === ev.currentTarget && onClose()}
    >
      <div className="specimen">
        <div className="spec-head" style={{ marginBottom: 16 }}>
          <div>
            <div className="track-tag" style={{ ["--accent-c" as string]: "var(--c-3d)" }}>
              <span className="track-dot" />
              {isSpecimen ? "示例周报" : "自然周结晶"}
            </div>
            <h3 className="spec-title" style={{ fontSize: 26 }}>
              {`自然周战报 · ${startDay} 至 ${endDay}`}
            </h3>
          </div>
          <button type="button" className="close-x" aria-label="关闭周报弹窗" onClick={onClose}>
            ×
          </button>
        </div>

        <div className="crystal-tabs">
          <button
            type="button"
            className={`crystal-tab ${mode === "weekly" ? "active" : ""}`}
            onClick={() => setMode("weekly")}
          >
            精炼周报
          </button>
          <button
            type="button"
            className={`crystal-tab ${mode === "star" ? "active" : ""}`}
            onClick={() => setMode("star")}
          >
            STAR 履历战绩
          </button>
        </div>

        {text ? (
          <>
            <div className="crystal-output">{text}</div>
            {err && (
              <div className="status-msg err" style={{ marginBottom: 12 }}>
                {err}
              </div>
            )}
            <div className="spec-actions" style={{ flexWrap: "wrap" }}>
              {!isSpecimen && (
                <button type="button" className="btn-action" disabled={busy} onClick={generateLive}>
                  {busy ? "正在重新生成…" : "重新生成周报"}
                </button>
              )}
              <button type="button" className="btn-action" onClick={handleDownloadWeekMd}>
                下载本周战报 (.md)
              </button>
              <button
                type="button"
                className="btn-action solid"
                onClick={() => onCopy(text, mode === "weekly" ? "精炼周报" : "STAR 履历战绩")}
              >
                一键复制全文
              </button>
            </div>
          </>
        ) : (
          <div className="engine-note">
            <p>
              {hasWeekFolios
                ? `本周（${startDay} 至 ${endDay}）已有 ${weekFolios.length} 天日报。点击下方按钮，即可汇总生成本周精炼周报与 STAR 履历战绩。`
                : `本周（${startDay} 至 ${endDay}）尚未编译日报。请先完成当周某日编译，或点击底部箭头切换至有记录的周。`}
            </p>
            {err && <div className="status-msg err">{err}</div>}
            <div className="spec-actions" style={{ flexWrap: "wrap" }}>
              {hasApiKey && hasWeekFolios ? (
                <button type="button" className="btn-action solid" disabled={busy} onClick={generateLive}>
                  {busy ? "正在生成本周战报…" : "生成本周战报"}
                </button>
              ) : (
                <button
                  type="button"
                  className="btn-action solid"
                  onClick={() => {
                    onClose();
                    onOpenSettings("gateway");
                  }}
                >
                  前往设置配置密钥
                </button>
              )}
              {hasWeekFolios && (
                <button type="button" className="btn-action" onClick={handleDownloadWeekMd}>
                  下载本周战报 (.md)
                </button>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
