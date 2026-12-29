import { diffChars } from "diff";

export interface DiffSegment {
  value: string;
  added?: boolean;
  removed?: boolean;
}

export interface FieldDiff {
  key: string;
  label: string;
  scope: "day" | "tile";
  tileId?: string;
  tileTitle?: string;
  before: string;
  after: string;
  changed: boolean;
  segments: DiffSegment[];
}

export interface FolioTileDiffInput {
  id: string;
  title?: string;
  summary?: string;
  narrative?: string[] | string;
  tacitLaw?: string;
}

export interface FolioDiffInput {
  headline?: string;
  dayThesis?: string;
  dayOverview?: string;
  nextFirstCut?: string;
  tiles?: readonly FolioTileDiffInput[];
}

function normalizeNarrative(value: string[] | string | undefined): string {
  if (Array.isArray(value)) return value.join("\n");
  return value ?? "";
}

function buildFieldDiff(
  key: string,
  label: string,
  scope: "day" | "tile",
  beforeRaw: string | undefined,
  afterRaw: string | undefined,
  meta?: { tileId?: string; tileTitle?: string }
): FieldDiff {
  const before = beforeRaw ?? "";
  const after = afterRaw ?? "";
  const changed = before !== after;
  const rawSegments = changed
    ? diffChars(before, after)
    : before
      ? [{ value: before }]
      : [];
  const segments: DiffSegment[] = rawSegments.map((part) => {
    const seg: DiffSegment = { value: part.value };
    if ("added" in part && part.added) seg.added = true;
    if ("removed" in part && part.removed) seg.removed = true;
    return seg;
  });
  return {
    key,
    label,
    scope,
    ...(meta?.tileId ? { tileId: meta.tileId } : {}),
    ...(meta?.tileTitle ? { tileTitle: meta.tileTitle } : {}),
    before,
    after,
    changed,
    segments,
  };
}

/**
 * Compute character-level diffs between two `FolioDayV2`-compatible objects
 * across day summary fields and every matched/added/removed tile.
 */
export function diffFolioFields(a: FolioDiffInput, b: FolioDiffInput): FieldDiff[] {
  const diffs: FieldDiff[] = [
    buildFieldDiff("headline", "标题", "day", a.headline, b.headline),
    buildFieldDiff("dayThesis", "当日主旨", "day", a.dayThesis, b.dayThesis),
    buildFieldDiff("dayOverview", "当日总览", "day", a.dayOverview, b.dayOverview),
    buildFieldDiff("nextFirstCut", "下次切入点", "day", a.nextFirstCut, b.nextFirstCut),
  ];

  const tilesA = a.tiles ?? [];
  const tilesB = b.tiles ?? [];
  const mapA = new Map<string, FolioTileDiffInput>();
  for (const tile of tilesA) {
    mapA.set(tile.id, tile);
  }
  const seenIds = new Set<string>();
  const orderedPairs: Array<{ id: string; before?: FolioTileDiffInput; after?: FolioTileDiffInput }> = [];

  for (const tileB of tilesB) {
    seenIds.add(tileB.id);
    orderedPairs.push({ id: tileB.id, before: mapA.get(tileB.id), after: tileB });
  }
  for (const tileA of tilesA) {
    if (!seenIds.has(tileA.id)) {
      orderedPairs.push({ id: tileA.id, before: tileA, after: undefined });
    }
  }

  for (const pair of orderedPairs) {
    const titleLabel = pair.after?.title || pair.before?.title || pair.id;
    const meta = { tileId: pair.id, tileTitle: titleLabel };
    diffs.push(
      buildFieldDiff(`tile:${pair.id}:title`, "卡片标题", "tile", pair.before?.title, pair.after?.title, meta),
      buildFieldDiff(`tile:${pair.id}:summary`, "卡片摘要", "tile", pair.before?.summary, pair.after?.summary, meta),
      buildFieldDiff(
        `tile:${pair.id}:narrative`,
        "过程脉络",
        "tile",
        normalizeNarrative(pair.before?.narrative),
        normalizeNarrative(pair.after?.narrative),
        meta
      ),
      buildFieldDiff(`tile:${pair.id}:tacitLaw`, "复利卡", "tile", pair.before?.tacitLaw, pair.after?.tacitLaw, meta)
    );
  }

  return diffs;
}
