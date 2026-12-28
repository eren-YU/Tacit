import type { CrystallizeReportV2, FolioDayV2, TacitLawItem, TrackConfigItem } from "../types/folio";
import { resolveTrackMeta } from "../types/folio";

const WEEKDAY_SHORT_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

export function parseLocalDay(dayStr: string): Date {
  const parts = dayStr.split("-").map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), now.getDate());
  }
  return new Date(parts[0], parts[1] - 1, parts[2]);
}

export function formatIsoDay(dt: Date): string {
  const y = dt.getFullYear();
  const m = String(dt.getMonth() + 1).padStart(2, "0");
  const d = String(dt.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function getTodayIso(): string {
  return formatIsoDay(new Date());
}

/** Return YYYY-MM-DD of Monday for the week containing `dayStr` (Monday = start of week). */
export function getMondayOfWeek(dayStr: string): string {
  const dt = parseLocalDay(dayStr);
  const jsDay = dt.getDay(); // 0=Sun, 1=Mon ... 6=Sat
  const diffToMon = jsDay === 0 ? -6 : 1 - jsDay;
  const mon = new Date(dt.getFullYear(), dt.getMonth(), dt.getDate() + diffToMon);
  return formatIsoDay(mon);
}

/** Shift a week's Monday YYYY-MM-DD by `deltaWeeks` (e.g. -1 for previous week, +1 for next week). */
export function shiftWeekMonday(mondayStr: string, deltaWeeks: number): string {
  const dt = parseLocalDay(mondayStr);
  const next = new Date(dt.getFullYear(), dt.getMonth(), dt.getDate() + deltaWeeks * 7);
  return getMondayOfWeek(formatIsoDay(next));
}

export interface WeekSlotInfo {
  day: string; // YYYY-MM-DD
  shortDate: string; // MM.DD
  weekdayZh: string; // 周一..周日
  indexInWeek: number; // 0..6
  isFuture: boolean;
  isToday: boolean;
}

/** Build fixed 7-day Monday..Sunday slots for the week starting at `mondayStr`. */
export function buildWeekSlots(mondayStr: string, todayStr = getTodayIso()): WeekSlotInfo[] {
  const mon = parseLocalDay(getMondayOfWeek(mondayStr));
  const slots: WeekSlotInfo[] = [];
  for (let i = 0; i < 7; i += 1) {
    const cur = new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + i);
    const iso = formatIsoDay(cur);
    const shortDate = `${String(cur.getMonth() + 1).padStart(2, "0")}.${String(cur.getDate()).padStart(2, "0")}`;
    slots.push({
      day: iso,
      shortDate,
      weekdayZh: WEEKDAY_SHORT_ZH[i],
      indexInWeek: i,
      isFuture: iso > todayStr,
      isToday: iso === todayStr,
    });
  }
  return slots;
}

export function formatWeekRangeLabel(mondayStr: string): string {
  const slots = buildWeekSlots(mondayStr);
  return `${slots[0].shortDate} – ${slots[6].shortDate}`;
}

export function downloadMarkdownFile(filename: string, content: string): void {
  const safeName = filename.endsWith(".md") ? filename : `${filename}.md`;
  const blob = new Blob([content.endsWith("\n") ? content : `${content}\n`], {
    type: "text/markdown;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = safeName;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1500);
}

export function buildDayMarkdown(day: FolioDayV2, tracks?: TrackConfigItem[]): string {
  const lines: string[] = [
    `# ${day.displayDate}（${day.id} · ${day.weekday}）— ${day.headline}`,
    "",
    `> ${day.dayThesis}`,
    "",
    `- **心流与封盘**：${day.flowLabel || "—"} · ${day.shippedLabel || `${day.tiles.length} 项封盘`}`,
  ];
  if (day.dayStats && day.dayStats.length > 0) {
    lines.push(`- **当日指标**：${day.dayStats.map((s) => `${s.k} ${s.v}`).join(" · ")}`);
  }
  lines.push("", "## 今日总览", "", day.dayOverview, "");

  if (day.tiles.length > 0) {
    lines.push("## 核心战果", "");
    day.tiles.forEach((tile, idx) => {
      const tm = resolveTrackMeta(tile.track, tracks);
      lines.push(`### ${idx + 1}. [${tm.zh}] ${tile.title}（${tile.metric}）`);
      lines.push(`- **时段**：${tile.timeSpan || "—"} · **证据**：\`${tile.proofFile}\``);
      lines.push(`- **摘要**：${tile.summary}`);
      lines.push(`- **脉络**：${tile.origin} → **${tile.pivot}** → ${tile.outcome}`);
      if (tile.narrative && tile.narrative.length > 0) {
        lines.push("", ...tile.narrative.map((p) => p.trim()).filter(Boolean), "");
      }
      if (tile.proofLines && tile.proofLines.length > 0) {
        lines.push("```diff");
        tile.proofLines.forEach((pl) => lines.push(pl.s));
        lines.push("```", "");
      }
      if (tile.tacitLaw) {
        lines.push(`> **经验定律**：${tile.tacitLaw}`, "");
      }
      if (tile.starText) {
        lines.push(`- **STAR 战绩**：${tile.starText}`);
      }
      if (tile.resumeCmd) {
        lines.push(`- **续接指令**：\`${tile.resumeCmd}\``);
      }
      lines.push("");
    });
  }

  lines.push("## 未收口待办", "");
  if (day.openLoops.length > 0) {
    day.openLoops.forEach((item) => lines.push(`- [ ] ${item}`));
  } else {
    lines.push("- 无遗留事项");
  }

  lines.push("", "## 下一日第一刀", "", day.nextFirstCut || "—", "");
  return lines.join("\n");
}

export function buildWeekMarkdown(
  weekMonday: string,
  weekFolios: FolioDayV2[],
  report: CrystallizeReportV2 | null,
  tracks?: TrackConfigItem[]
): string {
  const slots = buildWeekSlots(weekMonday);
  const startDay = slots[0].day;
  const endDay = slots[6].day;
  const sorted = [...weekFolios].sort((a, b) => a.id.localeCompare(b.id));
  const lines: string[] = [
    `# 周度工程战报（${startDay} 至 ${endDay}）`,
    "",
  ];

  if (report) {
    lines.push("## 精炼周报", "", report.weekly.trim(), "");
    lines.push("## STAR 履历战绩", "", report.star.trim(), "");
  }

  lines.push("## 本周每日战果明细", "");
  if (sorted.length === 0) {
    lines.push("_本周暂无已编译日报。_", "");
  } else {
    sorted.forEach((day) => {
      lines.push(`### ${day.id}（${day.displayDate}）— ${day.headline}`);
      lines.push(`> ${day.dayThesis}`, "");
      day.tiles.forEach((t, idx) => {
        const tm = resolveTrackMeta(t.track, tracks);
        lines.push(`${idx + 1}. **[${tm.zh}] ${t.title}**（\`${t.metric}\`）：${t.summary}`);
        if (t.tacitLaw) {
          lines.push(`   - 经验定律：${t.tacitLaw}`);
        }
      });
      lines.push("");
    });
  }

  return lines.join("\n");
}

export function buildLawsMarkdown(laws: TacitLawItem[], tracks?: TrackConfigItem[]): string {
  const lines: string[] = [
    "# Tacit 经验定律清单",
    "",
    `> 共沉淀 ${laws.length} 条可复用工程经验`,
    "",
  ];
  const byTrack = new Map<string, TacitLawItem[]>();
  laws.forEach((item) => {
    const k = (item.track || "ENGINEERING").toUpperCase();
    const list = byTrack.get(k) || [];
    list.push(item);
    byTrack.set(k, list);
  });

  for (const [trackKey, items] of byTrack.entries()) {
    const tm = resolveTrackMeta(trackKey, tracks);
    lines.push(`## ${tm.zh}（${tm.label} · ${items.length}）`, "");
    items.forEach((it) => {
      lines.push(`- **${it.tacitLaw}**`);
      lines.push(`  - 来源：${it.day}《${it.title}》（${it.metric} · \`${it.proofFile}\`）`);
    });
    lines.push("");
  }
  return lines.join("\n");
}
