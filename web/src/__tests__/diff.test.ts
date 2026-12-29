import { describe, expect, it } from "vitest";
import { diffFolioFields, type DiffSegment, type FolioDiffInput } from "../lib/diff";

function reconstructBefore(segments: DiffSegment[]): string {
  return segments
    .filter((s) => !s.added)
    .map((s) => s.value)
    .join("");
}

function reconstructAfter(segments: DiffSegment[]): string {
  return segments
    .filter((s) => !s.removed)
    .map((s) => s.value)
    .join("");
}

describe("diffFolioFields", () => {
  it("marks identical folio fields as unchanged", () => {
    const folio: FolioDiffInput = {
      headline: "修复缓存失效竞态",
      dayThesis: "统一标签失效入口",
      dayOverview: "完成核心模块校验",
      nextFirstCut: "补充边界测试",
      tiles: [
        {
          id: "t1",
          title: "缓存层重构",
          summary: "收敛重复请求逻辑",
          narrative: ["定位并发竞争", "引入去重表"],
          tacitLaw: "状态写入口保持单一",
        },
      ],
    };

    const diffs = diffFolioFields(folio, folio);
    expect(diffs.every((d) => !d.changed)).toBe(true);

    const headlineDiff = diffs.find((d) => d.key === "headline");
    expect(headlineDiff?.segments).toEqual([{ value: "修复缓存失效竞态" }]);
  });

  it("computes CJK character-level added and removed segments for headline and dayThesis", () => {
    const before: FolioDiffInput = {
      headline: "修复接口超时问题",
      dayThesis: "优先缩短冷启动耗时",
      dayOverview: "完成日志采样调整",
      nextFirstCut: "观察次日延迟分位",
    };
    const after: FolioDiffInput = {
      headline: "修复网关超时异常",
      dayThesis: "优先降低冷启动延迟",
      dayOverview: "完成日志采样调整",
      nextFirstCut: "观察次日延迟分位",
    };

    const diffs = diffFolioFields(before, after);
    const headline = diffs.find((d) => d.key === "headline")!;
    const thesis = diffs.find((d) => d.key === "dayThesis")!;
    const overview = diffs.find((d) => d.key === "dayOverview")!;

    expect(headline.changed).toBe(true);
    expect(headline.scope).toBe("day");
    expect(headline.segments.some((s) => s.removed && s.value === "接口")).toBe(true);
    expect(headline.segments.some((s) => s.added && s.value === "网关")).toBe(true);
    expect(headline.segments.some((s) => s.removed && s.value === "问题")).toBe(true);
    expect(headline.segments.some((s) => s.added && s.value === "异常")).toBe(true);
    expect(reconstructBefore(headline.segments)).toBe(before.headline);
    expect(reconstructAfter(headline.segments)).toBe(after.headline);

    expect(thesis.changed).toBe(true);
    expect(thesis.segments.some((s) => s.removed && s.value.length > 0)).toBe(true);
    expect(thesis.segments.some((s) => s.added && s.value.length > 0)).toBe(true);
    expect(reconstructBefore(thesis.segments)).toBe(before.dayThesis);
    expect(reconstructAfter(thesis.segments)).toBe(after.dayThesis);

    expect(overview.changed).toBe(false);
  });

  it("diffs modified, added, and removed tiles including array narratives", () => {
    const before: FolioDiffInput = {
      tiles: [
        {
          id: "t-mod",
          title: "重试策略",
          summary: "旧版指数退避",
          narrative: ["第一步记录错误", "第二步重试请求"],
          tacitLaw: "避免无上限重试",
        },
        {
          id: "t-removed",
          title: "废弃草稿",
          summary: "不再保留",
        },
      ],
    };
    const after: FolioDiffInput = {
      tiles: [
        {
          id: "t-mod",
          title: "重试策略",
          summary: "新版抖动指数退避",
          narrative: "第一步记录错误\n第二步带抖动重试请求",
          tacitLaw: "避免无上限重试",
        },
        {
          id: "t-added",
          title: "监控告警",
          summary: "新增延迟阈值告警",
        },
      ],
    };

    const diffs = diffFolioFields(before, after);

    const modSummary = diffs.find((d) => d.key === "tile:t-mod:summary")!;
    expect(modSummary.changed).toBe(true);
    expect(modSummary.scope).toBe("tile");
    expect(modSummary.tileId).toBe("t-mod");
    expect(reconstructBefore(modSummary.segments)).toBe("旧版指数退避");
    expect(reconstructAfter(modSummary.segments)).toBe("新版抖动指数退避");
    expect(modSummary.segments.some((s) => s.removed && s.value.includes("旧"))).toBe(true);
    expect(modSummary.segments.some((s) => s.added && s.value.includes("新"))).toBe(true);

    const modNarrative = diffs.find((d) => d.key === "tile:t-mod:narrative")!;
    expect(modNarrative.changed).toBe(true);
    expect(modNarrative.segments.some((s) => s.added && s.value.includes("带抖动"))).toBe(true);
    expect(reconstructBefore(modNarrative.segments)).toBe("第一步记录错误\n第二步重试请求");
    expect(reconstructAfter(modNarrative.segments)).toBe("第一步记录错误\n第二步带抖动重试请求");

    const modLaw = diffs.find((d) => d.key === "tile:t-mod:tacitLaw")!;
    expect(modLaw.changed).toBe(false);

    const addedTitle = diffs.find((d) => d.key === "tile:t-added:title")!;
    expect(addedTitle.changed).toBe(true);
    expect(addedTitle.before).toBe("");
    expect(addedTitle.after).toBe("监控告警");
    expect(addedTitle.segments).toEqual([{ value: "监控告警", added: true }]);

    const removedSummary = diffs.find((d) => d.key === "tile:t-removed:summary")!;
    expect(removedSummary.changed).toBe(true);
    expect(removedSummary.before).toBe("不再保留");
    expect(removedSummary.after).toBe("");
    expect(removedSummary.segments).toEqual([{ value: "不再保留", removed: true }]);
  });
});
