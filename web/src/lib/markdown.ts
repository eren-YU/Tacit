import { getWeekDays } from "./dates";

export interface FolioTrackMeta {
  key: string;
  label?: string;
  zh?: string;
}

export interface FolioProofLineInput {
  t?: string;
  s: string;
}

export interface FolioStatInput {
  v: string;
  k: string;
}

export interface FolioTileMarkdownInput {
  id: string;
  track?: string;
  timeSpan?: string;
  title: string;
  metric?: string;
  summary?: string;
  origin?: string;
  pivot?: string;
  outcome?: string;
  proofFile?: string;
  narrative?: string[];
  tacitLaw?: string;
  proofLines?: FolioProofLineInput[];
  resumeCmd?: string;
  starText?: string;
}

export interface FolioMarkdownInput {
  id: string;
  displayDate?: string;
  weekday?: string;
  headline: string;
  dayThesis?: string;
  dayOverview?: string;
  flowLabel?: string;
  shippedLabel?: string;
  dayStats?: FolioStatInput[];
  openLoops?: string[];
  nextFirstCut?: string;
  tiles?: FolioTileMarkdownInput[];
}

export interface WeekMarkdownOptions {
  tracks?: readonly FolioTrackMeta[];
  weeklySummary?: string;
  starSummary?: string;
}

function trackLabel(trackKey: string | undefined, tracks?: readonly FolioTrackMeta[]): string {
  const norm = (trackKey || "ENGINEERING").trim().toUpperCase() || "ENGINEERING";
  const found = tracks?.find((item) => item.key.trim().toUpperCase() === norm);
  return found?.zh || found?.label || norm;
}

/** Convert a single `FolioDayV2`-compatible record into clean Markdown. */
export function folioToMarkdown(
  folio: FolioMarkdownInput,
  tracks?: readonly FolioTrackMeta[]
): string {
  const datePart = [folio.displayDate || folio.id, folio.weekday].filter(Boolean).join(" · ");
  const tiles = folio.tiles ?? [];
  const lines: string[] = [
    `# ${datePart}（${folio.id}）— ${folio.headline}`,
    "",
  ];

  if (folio.dayThesis) {
    lines.push(`> ${folio.dayThesis}`, "");
  }

  const metaParts = [
    folio.flowLabel || "—",
    folio.shippedLabel || `${tiles.length} 张卡片`,
  ];
  lines.push(`- **当日节奏**：${metaParts.join(" · ")}`);

  if (folio.dayStats && folio.dayStats.length > 0) {
    lines.push(`- **关键指标**：${folio.dayStats.map((s) => `${s.k} ${s.v}`).join(" · ")}`);
  }

  if (folio.dayOverview) {
    lines.push("", "## 当日总览", "", folio.dayOverview, "");
  } else {
    lines.push("");
  }

  if (tiles.length > 0) {
    lines.push("## 工作卡片", "");
    tiles.forEach((tile, idx) => {
      const tag = trackLabel(tile.track, tracks);
      const metricSuffix = tile.metric ? `（${tile.metric}）` : "";
      lines.push(`### ${idx + 1}. [${tag}] ${tile.title}${metricSuffix}`);
      const details: string[] = [];
      if (tile.timeSpan) details.push(`**时段**：${tile.timeSpan}`);
      if (tile.proofFile) details.push(`**证据**：\`${tile.proofFile}\``);
      if (details.length > 0) lines.push(`- ${details.join(" · ")}`);
      if (tile.summary) lines.push(`- **摘要**：${tile.summary}`);
      if (tile.origin || tile.pivot || tile.outcome) {
        const flow = [tile.origin, tile.pivot ? `**${tile.pivot}**` : "", tile.outcome]
          .filter(Boolean)
          .join(" → ");
        lines.push(`- **脉络**：${flow}`);
      }
      if (tile.narrative && tile.narrative.length > 0) {
        const paragraphs = tile.narrative.map((p) => p.trim()).filter(Boolean);
        if (paragraphs.length > 0) lines.push("", ...paragraphs, "");
      }
      if (tile.proofLines && tile.proofLines.length > 0) {
        lines.push("```diff", ...tile.proofLines.map((pl) => pl.s), "```", "");
      }
      if (tile.tacitLaw) {
        lines.push(`> **复利卡**：${tile.tacitLaw}`, "");
      }
      if (tile.starText) {
        lines.push(`- **STAR 摘要**：${tile.starText}`);
      }
      if (tile.resumeCmd) {
        lines.push(`- **继续命令**：\`${tile.resumeCmd}\``);
      }
      lines.push("");
    });
  }

  lines.push("## 未收口事项", "");
  if (folio.openLoops && folio.openLoops.length > 0) {
    folio.openLoops.forEach((item) => lines.push(`- [ ] ${item}`));
  } else {
    lines.push("- 无未收口事项");
  }

  lines.push("", "## 下次切入点", "", folio.nextFirstCut || "—", "");
  return lines.join("\n");
}

/** Convert a week's worth of `FolioDayV2` records (plus optional summaries) into Markdown. */
export function weekFoliosToMarkdown(
  isoWeek: string,
  folios: readonly FolioMarkdownInput[],
  options?: WeekMarkdownOptions
): string {
  const days = getWeekDays(isoWeek);
  const rangeLabel = days.length === 7 ? `${days[0]} 至 ${days[6]}` : isoWeek;
  const sorted = [...folios].sort((a, b) => a.id.localeCompare(b.id));
  const lines: string[] = [`# 周报（${isoWeek} · ${rangeLabel}）`, ""];

  if (options?.weeklySummary?.trim()) {
    lines.push("## 本周精炼周报", "", options.weeklySummary.trim(), "");
  }
  if (options?.starSummary?.trim()) {
    lines.push("## STAR 成果表述", "", options.starSummary.trim(), "");
  }

  lines.push("## 每日卡片明细", "");
  if (sorted.length === 0) {
    lines.push("_本周暂无已编译记录。_", "");
    return lines.join("\n");
  }

  sorted.forEach((folio) => {
    const label = folio.displayDate ? `${folio.id}（${folio.displayDate}）` : folio.id;
    lines.push(`### ${label} — ${folio.headline}`);
    if (folio.dayThesis) {
      lines.push(`> ${folio.dayThesis}`, "");
    }
    const tiles = folio.tiles ?? [];
    tiles.forEach((tile, idx) => {
      const tag = trackLabel(tile.track, options?.tracks);
      const metric = tile.metric ? `（\`${tile.metric}\`）` : "";
      lines.push(`${idx + 1}. **[${tag}] ${tile.title}**${metric}：${tile.summary || "—"}`);
      if (tile.tacitLaw) {
        lines.push(`   - 复利卡：${tile.tacitLaw}`);
      }
    });
    lines.push("");
  });

  return lines.join("\n");
}

/** Trigger a client-side file download for plain text / Markdown content. */
export function downloadTextFile(
  filename: string,
  content: string,
  mimeType = "text/markdown;charset=utf-8"
): void {
  if (typeof document === "undefined" || typeof URL === "undefined") return;
  const normalized = content.endsWith("\n") ? content : `${content}\n`;
  const blob = new Blob([normalized], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  window.setTimeout(() => URL.revokeObjectURL(url), 1500);
}
