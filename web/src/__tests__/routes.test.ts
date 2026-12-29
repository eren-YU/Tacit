import { describe, expect, it } from "vitest";
import {
  buildPath,
  isSettingsSection,
  parseRoute,
  SETTINGS_SECTIONS,
  type Route,
} from "../app/routes";

function parseFullUrl(url: string): Route {
  const parsed = new URL(url, "http://localhost");
  return parseRoute(parsed.pathname, parsed.search);
}

describe("routes parseRoute / buildPath", () => {
  const roundTripCases: Array<{ url: string; expected: Route }> = [
    { url: "/", expected: { name: "root" } },
    { url: "/today", expected: { name: "today" } },
    { url: "/memory", expected: { name: "memory" } },
    { url: "/memory/K123", expected: { name: "memory-detail", id: "K123" } },
    { url: "/archive", expected: { name: "archive" } },
    {
      url: "/archive/week/2026-W52?view=week&day=2026-12-27",
      expected: {
        name: "archive-week",
        isoWeek: "2026-W52",
        view: "week",
        day: "2026-12-27",
      },
    },
    {
      url: "/archive/day/2026-12-28?tab=raw&tile=t1&evidence=t1&rev=r2&event=ev1",
      expected: {
        name: "archive-day",
        day: "2026-12-28",
        tab: "raw",
        tile: "t1",
        evidence: "t1",
        rev: "r2",
        event: "ev1",
      },
    },
    { url: "/settings/agents", expected: { name: "settings", section: "agents" } },
    { url: "/welcome?step=3", expected: { name: "welcome", step: "3" } },
  ];

  it.each(roundTripCases)("round-trips %s", ({ url, expected }) => {
    const parsed = parseFullUrl(url);
    expect(parsed).toEqual(expected);
    expect(buildPath(parsed)).toBe(url);
  });

  it("maps unknown paths to not-found", () => {
    const unknownPaths = [
      "/does-not-exist",
      "/memory/a/b/c",
      "/archive/month/2026-12",
      "/settings/agents/extra",
      "/welcome/step/2",
    ];
    for (const pathname of unknownPaths) {
      const route = parseRoute(pathname);
      expect(route).toEqual({ name: "not-found", pathname });
      expect(buildPath(route)).toBe(pathname);
    }
  });

  it("normalizes slashes and omits invalid enum query params", () => {
    expect(parseRoute("//today///")).toEqual({ name: "today" });
    expect(parseRoute("/settings")).toEqual({ name: "settings", section: "compile" });
    expect(parseRoute("/settings/unknown-section")).toEqual({
      name: "settings",
      section: "compile",
    });
    expect(parseFullUrl("/archive/week/2026-W52?view=invalid&day=2026-12-27")).toEqual({
      name: "archive-week",
      isoWeek: "2026-W52",
      day: "2026-12-27",
    });
    expect(parseFullUrl("/archive/day/2026-12-28?tab=invalid")).toEqual({
      name: "archive-day",
      day: "2026-12-28",
    });
  });

  it("validates settings sections and encodes dynamic segments", () => {
    for (const section of SETTINGS_SECTIONS) {
      expect(isSettingsSection(section)).toBe(true);
    }
    expect(isSettingsSection("invalid")).toBe(false);

    const route: Route = { name: "memory-detail", id: "K 1/2" };
    const encoded = buildPath(route);
    expect(encoded).toBe("/memory/K%201%2F2");
    expect(parseRoute("/memory/K%201%2F2")).toEqual({ name: "memory-detail", id: "K 1/2" });
  });
});
