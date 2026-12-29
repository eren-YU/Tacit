import { describe, expect, it } from "vitest";
import {
  buildTrackColorMap,
  resolveTrackColor,
  TRACK_PALETTE_10,
  type TrackColorInput,
} from "../lib/trackColors";

function fnv1a(input: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return hash >>> 0;
}

function findKeysInBucket(bucket: number, count: number): string[] {
  const keys: string[] = [];
  for (let i = 0; keys.length < count; i += 1) {
    const candidate = `TRACK_${i}`;
    if (fnv1a(candidate) % TRACK_PALETTE_10.length === bucket) {
      keys.push(candidate);
    }
  }
  return keys;
}

function expectPairwiseDistinct(
  keys: readonly string[],
  map: Record<string, { color: string; soft: string }>
): void {
  const normalized = keys.map((k) => (k || "ENGINEERING").trim().toUpperCase() || "ENGINEERING");
  const colors = normalized.map((k) => map[k].color.toLowerCase());
  const softs = normalized.map((k) => map[k].soft.toLowerCase());
  expect(new Set(colors).size).toBe(normalized.length);
  expect(new Set(softs).size).toBe(normalized.length);
}

describe("trackColors", () => {
  it("assigns pairwise distinct colors for 10 default visible tracks", () => {
    const keys = [
      "ENGINEERING",
      "INFRA",
      "BACKEND",
      "FRONTEND",
      "DATA",
      "SECURITY",
      "TESTING",
      "DOCS",
      "PRODUCT",
      "OPS",
    ];
    const map = buildTrackColorMap(keys);
    expectPairwiseDistinct(keys, map);
    expect(buildTrackColorMap(keys)).toEqual(map);
  });

  it("assigns pairwise distinct colors when all 10 keys hash-collide to the same bucket", () => {
    const collidingKeys = findKeysInBucket(0, 10);
    expect(collidingKeys).toHaveLength(10);
    for (const key of collidingKeys) {
      expect(fnv1a(key) % 10).toBe(0);
    }

    const map = buildTrackColorMap(collidingKeys);
    expectPairwiseDistinct(collidingKeys, map);
  });

  it("keeps any subset of 1..10 visible tracks distinct across multiple buckets", () => {
    for (const size of [1, 2, 5, 7, 10]) {
      const keys = findKeysInBucket(size % 10, size);
      const map = buildTrackColorMap(keys);
      expectPairwiseDistinct(keys, map);
    }
  });

  it("resolves user override collisions and preserves valid distinct overrides", () => {
    const visibleKeys = [
      "ALPHA",
      "BETA",
      "GAMMA",
      "DELTA",
      "EPSILON",
      "ZETA",
      "ETA",
      "THETA",
      "IOTA",
      "KAPPA",
    ];
    const configured: TrackColorInput[] = [
      { key: "alpha", color: "#2563eb" },
      { key: "beta", color: "#2563eb" }, // collides with alpha
      { key: "gamma", color: "var(--trk-3)" },
      { key: "delta", color: "var(--trk-3)" }, // collides with gamma
      { key: "epsilon", color: "not-a-valid-color" }, // ignored invalid color
      { key: "zeta", color: "rgb(12, 160, 110)", soft: "rgba(12, 160, 110, 0.16)" },
    ];

    const map = buildTrackColorMap(visibleKeys, configured);
    expectPairwiseDistinct(visibleKeys, map);

    expect(map.ALPHA.color).toBe("#2563eb");
    expect(map.ALPHA.soft).toContain("#2563eb");
    expect(map.GAMMA).toEqual({ color: "var(--trk-3)", soft: "var(--trk-3-soft)" });
    expect(map.ZETA).toEqual({
      color: "rgb(12, 160, 110)",
      soft: "rgba(12, 160, 110, 0.16)",
    });
    expect(map.BETA.color.toLowerCase()).not.toBe("#2563eb");
    expect(map.DELTA.color).not.toBe("var(--trk-3)");
  });

  it("resolves single track color consistently with or without visibleKeys", () => {
    const configured: TrackColorInput[] = [{ key: "CORE", color: "#0f766e" }];
    expect(resolveTrackColor("core", configured).color).toBe("#0f766e");

    const scoped = resolveTrackColor("OTHER", configured, ["CORE", "OTHER"]);
    expect(scoped.color).not.toBe("#0f766e");
  });
});
