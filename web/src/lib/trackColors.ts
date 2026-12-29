export interface TrackColorPair {
  color: string;
  soft: string;
}

export interface TrackColorInput {
  key: string;
  color?: string;
  soft?: string;
}

export const TRACK_PALETTE_10: readonly TrackColorPair[] = Array.from({ length: 10 }, (_, i) => ({
  color: `var(--trk-${i})`,
  soft: `var(--trk-${i}-soft)`,
}));

const CSS_COLOR_VAR_RE = /^var\(\s*--[a-zA-Z0-9_-]+\s*\)$/;
const TRK_VAR_RE = /^var\(\s*--trk-(\d+)\s*\)$/;
const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;
const FUNC_COLOR_RE = /^(?:rgb|rgba|hsl|hsla|oklch|oklab|color)\([^()]+\)$/i;

function normalizeKey(key: string): string {
  return (key || "ENGINEERING").trim().toUpperCase() || "ENGINEERING";
}

function fnv1a(input: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return hash >>> 0;
}

function isValidCssColor(raw: string | undefined): raw is string {
  if (!raw) return false;
  const trimmed = raw.trim();
  if (!trimmed) return false;
  return CSS_COLOR_VAR_RE.test(trimmed) || HEX_COLOR_RE.test(trimmed) || FUNC_COLOR_RE.test(trimmed);
}

function deriveSoftColor(color: string, explicitSoft?: string): string {
  if (isValidCssColor(explicitSoft)) return explicitSoft.trim();
  const trkMatch = TRK_VAR_RE.exec(color);
  if (trkMatch) return `var(--trk-${trkMatch[1]}-soft)`;
  const varMatch = /^var\(\s*(--[a-zA-Z0-9_-]+)\s*\)$/.exec(color);
  if (varMatch && !varMatch[1].endsWith("-soft")) {
    return `color-mix(in srgb, ${color} 14%, transparent)`;
  }
  return `color-mix(in srgb, ${color} 14%, transparent)`;
}

function paletteSlotForColor(color: string): number | null {
  const match = TRK_VAR_RE.exec(color);
  if (!match) return null;
  const idx = Number(match[1]);
  return idx >= 0 && idx < TRACK_PALETTE_10.length ? idx : null;
}

/**
 * Assign CSS color pairs to all `visibleKeys`.
 * - Honors valid, distinct user-assigned colors from `configuredTracks` first.
 * - Assigns remaining tracks via deterministic FNV-1a mod 10 + linear probing
 *   so any <= 10 visible tracks are guaranteed pairwise distinct.
 */
export function buildTrackColorMap(
  visibleKeys: readonly string[],
  configuredTracks?: readonly TrackColorInput[]
): Record<string, TrackColorPair> {
  const configByKey = new Map<string, TrackColorInput>();
  if (configuredTracks) {
    for (const item of configuredTracks) {
      configByKey.set(normalizeKey(item.key), item);
    }
  }

  const orderedKeys: string[] = [];
  const seen = new Set<string>();
  for (const rawKey of visibleKeys) {
    const norm = normalizeKey(rawKey);
    if (!seen.has(norm)) {
      seen.add(norm);
      orderedKeys.push(norm);
    }
  }

  const result: Record<string, TrackColorPair> = Object.create(null);
  const usedColors = new Set<string>();
  const usedSlots = new Set<number>();
  const unassigned: string[] = [];

  // Pass 1: honor valid, pairwise-distinct user-assigned colors.
  for (const key of orderedKeys) {
    const cfg = configByKey.get(key);
    if (cfg && isValidCssColor(cfg.color)) {
      const color = cfg.color.trim();
      const colorId = color.toLowerCase();
      if (!usedColors.has(colorId)) {
        const pair: TrackColorPair = {
          color,
          soft: deriveSoftColor(color, cfg.soft),
        };
        result[key] = pair;
        usedColors.add(colorId);
        const slot = paletteSlotForColor(color);
        if (slot !== null) usedSlots.add(slot);
        continue;
      }
    }
    unassigned.push(key);
  }

  // Pass 2: FNV-1a mod 10 + linear probing across the 10-slot palette.
  const n = TRACK_PALETTE_10.length;
  for (const key of unassigned) {
    const start = fnv1a(key) % n;
    let chosen: TrackColorPair | null = null;
    for (let offset = 0; offset < n; offset += 1) {
      const idx = (start + offset) % n;
      const candidate = TRACK_PALETTE_10[idx];
      const colorId = candidate.color.toLowerCase();
      if (!usedSlots.has(idx) && !usedColors.has(colorId)) {
        chosen = candidate;
        usedSlots.add(idx);
        usedColors.add(colorId);
        break;
      }
    }
    result[key] = chosen ?? TRACK_PALETTE_10[start];
  }

  return result;
}

/** Resolve the color pair for a single track key, optionally scoped to `visibleKeys`. */
export function resolveTrackColor(
  key: string,
  configuredTracks?: readonly TrackColorInput[],
  visibleKeys?: readonly string[]
): TrackColorPair {
  const norm = normalizeKey(key);
  if (visibleKeys && visibleKeys.length > 0) {
    const keysWithTarget = visibleKeys.some((k) => normalizeKey(k) === norm)
      ? visibleKeys
      : [...visibleKeys, norm];
    const map = buildTrackColorMap(keysWithTarget, configuredTracks);
    return map[norm] ?? TRACK_PALETTE_10[fnv1a(norm) % TRACK_PALETTE_10.length];
  }
  const cfg = configuredTracks?.find((item) => normalizeKey(item.key) === norm);
  if (cfg && isValidCssColor(cfg.color)) {
    const color = cfg.color.trim();
    return {
      color,
      soft: deriveSoftColor(color, cfg.soft),
    };
  }
  return TRACK_PALETTE_10[fnv1a(norm) % TRACK_PALETTE_10.length];
}
