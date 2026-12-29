import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Copy, Download, Settings2, Sparkles } from "lucide-react";
import type {
  CrystallizeReportV2,
  FolioDayV2,
  PeriodReport,
  TrackConfigItem,
} from "../../types/api";
import { api } from "../../api/endpoints";
import {
  Button,
  Overlay,
  Skeleton,
  Tabs,
  useToast,
} from "../../components/ui";
import { MethodPanel } from "../today";
import { copyToClipboard } from "../../lib/format";
import { todayStr } from "../../lib/dates";
import { downloadTextFile, weekFoliosToMarkdown } from "../../lib/markdown";
import { isDemoMode } from "../../demo/flag";
import { t } from "../../copy";
import "./archive.css";

type ReportTab = "weekly" | "star" | "month" | "quarter";

export interface WeeklyReportDialogProps {
  open: boolean;
  isoWeek: string;
  weekDays: string[];
  folios: FolioDayV2[];
  tracks?: readonly TrackConfigItem[];
  gatewayConfigured: boolean;
  onClose: () => void;
  onGatewayConfigured?: () => void;
}

const REPORT_TABS = [
  { value: "weekly" as const, label: "周报" },
  { value: "star" as const, label: "STAR" },
  { value: "month" as const, label: "月报" },
  { value: "quarter" as const, label: "季报" },
];

export const WeeklyReportDialog: React.FC<WeeklyReportDialogProps> = ({
  open,
  isoWeek,
  weekDays,
  folios,
  tracks,
  gatewayConfigured,
  onClose,
  onGatewayConfigured,
}) => {
  const { showToast } = useToast();
  const demo = isDemoMode();

  const [tab, setTab] = useState<ReportTab>("weekly");
  const [weeklyReport, setWeeklyReport] = useState<CrystallizeReportV2 | null>(null);
  const [loadingWeekly, setLoadingWeekly] = useState(false);

  const [periodReports, setPeriodReports] = useState<Record<"month" | "quarter", PeriodReport | null>>({
    month: null,
    quarter: null,
  });
  const [loadingPeriod, setLoadingPeriod] = useState(false);

  const [generating, setGenerating] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");
  const [methodOpen, setMethodOpen] = useState(false);

  const startDay = weekDays[0] || "";
  const endDay = weekDays[weekDays.length - 1] || todayStr();

  const loadWeeklyCache = useCallback(async () => {
    setLoadingWeekly(true);
    try {
      const res = await api.folios.crystallizeCached(7, startDay, endDay);
      setWeeklyReport(res.cached ?? null);
    } catch {
      setWeeklyReport(null);
    } finally {
      setLoadingWeekly(false);
    }
  }, [startDay, endDay]);

  const loadPeriod = useCallback(
    async (kind: "month" | "quarter") => {
      setLoadingPeriod(true);
      try {
        const res = await api.folios.crystallizePeriod(kind, endDay);
        setPeriodReports((prev) => ({ ...prev, [kind]: res }));
      } catch (err) {
        showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
      } finally {
        setLoadingPeriod(false);
      }
    },
    [endDay, showToast]
  );

  useEffect(() => {
    if (!open) return;
    setStatusMsg("");
    void loadWeeklyCache();
  }, [open, loadWeeklyCache]);

  useEffect(() => {
    if (!open) return;
    if (tab === "month" && !periodReports.month) {
      void loadPeriod("month");
    } else if (tab === "quarter" && !periodReports.quarter) {
      void loadPeriod("quarter");
    }
  }, [open, tab, periodReports.month, periodReports.quarter, loadPeriod]);

  const activePeriod = tab === "month" || tab === "quarter" ? periodReports[tab] : null;
  const activeReport =
    tab === "month" || tab === "quarter" ? activePeriod?.cached ?? null : weeklyReport;

  const handleGenerate = async (force = false) => {
    if (demo) return;
    if (!gatewayConfigured) {
      setMethodOpen(true);
      return;
    }
    setGenerating(true);
    setStatusMsg(t("archive.reportGenerating"));
    try {
      const rangeStart = activePeriod ? activePeriod.start_day : startDay;
      const rangeEnd = activePeriod ? activePeriod.end_day : endDay;
      const days = tab === "month" ? 31 : tab === "quarter" ? 92 : 7;
      const generated = await api.folios.crystallize({
        days,
        start_day: rangeStart,
        end_day: rangeEnd,
        force,
      });
      if (tab === "month" || tab === "quarter") {
        setPeriodReports((prev) => ({
          ...prev,
          [tab]: prev[tab] ? { ...prev[tab]!, cached: generated } : null,
        }));
      } else {
        setWeeklyReport(generated);
      }
      setStatusMsg("已生成最新总结");
      showToast("已生成最新报告", { tone: "ok" });
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("common.error");
      setStatusMsg(msg);
      showToast(msg, { tone: "danger" });
    } finally {
      setGenerating(false);
    }
  };

  const markdownText = useMemo(() => {
    if (tab === "month" || tab === "quarter") {
      if (activePeriod?.cached?.weekly) {
        return `# ${activePeriod.label}\n\n${activePeriod.cached.weekly}\n\n## STAR\n\n${activePeriod.cached.star || "—"}\n`;
      }
      const lines = [`# ${activePeriod?.label || (tab === "month" ? "月报" : "季报")}`, ""];
      if (activePeriod?.folios.length) {
        for (const item of activePeriod.folios) {
          lines.push(`- **${item.day}** ${item.headline}（${item.tileCount} 张卡片）`);
        }
      }
      return lines.join("\n");
    }
    return weekFoliosToMarkdown(isoWeek, folios, {
      tracks,
      weeklySummary: weeklyReport?.weekly,
      starSummary: weeklyReport?.star,
    });
  }, [tab, activePeriod, isoWeek, folios, tracks, weeklyReport]);

  const handleCopy = async () => {
    const ok = await copyToClipboard(markdownText);
    showToast(ok ? t("common.copied") : t("common.copyFailed"), {
      tone: ok ? "ok" : "danger",
    });
  };

  const handleDownload = () => {
    const suffix = tab === "star" ? "star" : tab;
    downloadTextFile(`tacit-${isoWeek}-${suffix}.md`, markdownText);
    showToast(t("common.download"), { tone: "ok" });
  };

  const bodyText =
    tab === "star"
      ? activeReport?.star
      : activeReport?.weekly;

  const isLoading = tab === "month" || tab === "quarter" ? loadingPeriod : loadingWeekly;

  return (
    <>
      <Overlay
        open={open}
        onClose={onClose}
        variant="dialog"
        size="lg"
        title={t("archive.weekReport")}
        description={`${isoWeek} · ${startDay}–${endDay}`}
        footer={
          <>
            <Button
              variant="ghost"
              size="sm"
              icon={<Copy size={14} />}
              onClick={() => void handleCopy()}
            >
              {t("common.copy")}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={<Download size={14} />}
              onClick={handleDownload}
            >
              {t("common.exportMd")}
            </Button>
            <Button
              variant="primary"
              size="sm"
              icon={<Sparkles size={14} />}
              loading={generating}
              disabled={demo}
              title={demo ? "示例模式只读" : undefined}
              onClick={() => void handleGenerate(Boolean(activeReport))}
            >
              {activeReport ? t("archive.reportRegenerate") : t("archive.reportGenerate")}
            </Button>
          </>
        }
      >
        <div className="ar-rep">
          <Tabs items={REPORT_TABS} value={tab} onChange={setTab} ariaLabel="报告类型" />

          {!gatewayConfigured && !demo && (
            <div className="ar-ev-note ar-ev-note--fuzzy">
              <div className="ar-rep-controls">
                <span>尚未配置编译模型，配置后可自动生成精炼周报与 STAR 成果表述。</span>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<Settings2 size={13} />}
                  onClick={() => setMethodOpen(true)}
                >
                  配置编译方式
                </Button>
              </div>
            </div>
          )}

          <div className="ar-live" aria-live="polite">
            {statusMsg ||
              (activePeriod
                ? `${activePeriod.label} · ${activePeriod.folio_count} 天已编译`
                : `${folios.length} 天已编译`)}
          </div>

          {isLoading ? (
            <Skeleton lines={5} label={t("common.loading")} />
          ) : bodyText ? (
            <pre className="ar-rep-body">{bodyText}</pre>
          ) : tab === "month" || tab === "quarter" ? (
            <div className="ar-rep-body">
              {activePeriod && activePeriod.folios.length > 0 ? (
                activePeriod.folios.map((item) => (
                  <div key={item.day} style={{ marginBottom: 8 }}>
                    <strong>{item.day}</strong> · {item.headline}（{item.tileCount} 张卡片）
                  </div>
                ))
              ) : (
                <span>{t("archive.reportEmpty")}</span>
              )}
            </div>
          ) : (
            <p className="ar-ev-note">{t("archive.reportEmpty")}</p>
          )}
        </div>
      </Overlay>

      <MethodPanel
        open={methodOpen}
        onClose={() => setMethodOpen(false)}
        onConfigured={() => {
          setMethodOpen(false);
          onGatewayConfigured?.();
        }}
        readOnly={demo}
      />
    </>
  );
};

export default WeeklyReportDialog;
