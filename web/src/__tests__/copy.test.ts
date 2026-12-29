import { describe, expect, it, vi } from "vitest";
import { t, zh } from "../copy";

interface DirEntry {
  name: string;
  isDirectory(): boolean;
  isFile(): boolean;
}

interface NodeFs {
  readdirSync(dir: string, options: { withFileTypes: true }): DirEntry[];
  readFileSync(filePath: string, encoding: "utf8"): string;
}

interface NodePath {
  dirname(p: string): string;
  resolve(...paths: string[]): string;
  join(...paths: string[]): string;
  relative(from: string, to: string): string;
}

interface NodeUrl {
  fileURLToPath(url: string): string;
}

async function loadNodeModule<T>(specifier: string): Promise<T> {
  return (await import(/* @vite-ignore */ specifier)) as T;
}

const FORBIDDEN_JARGON = ["日栈", "时光栈", "画册", "结晶", "白盒流水台"] as const;

function collectSourceFiles(fs: NodeFs, path: NodePath, dir: string): string[] {
  const files: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "__tests__" || entry.name === "node_modules") continue;
      files.push(...collectSourceFiles(fs, path, fullPath));
    } else if (entry.isFile() && /\.(?:ts|tsx)$/.test(entry.name)) {
      files.push(fullPath);
    }
  }
  return files;
}

function lookupZhKey(key: string): string | undefined {
  const parts = key.split(".");
  let current: unknown = zh;
  for (const part of parts) {
    if (
      current &&
      typeof current === "object" &&
      Object.prototype.hasOwnProperty.call(current, part)
    ) {
      current = (current as Record<string, unknown>)[part];
    } else {
      return undefined;
    }
  }
  return typeof current === "string" ? current : undefined;
}

function flattenStrings(obj: unknown, prefix = ""): Array<{ key: string; value: string }> {
  const out: Array<{ key: string; value: string }> = [];
  if (typeof obj === "string") {
    out.push({ key: prefix, value: obj });
    return out;
  }
  if (!obj || typeof obj !== "object") return out;
  for (const [k, v] of Object.entries(obj)) {
    const nextPrefix = prefix ? `${prefix}.${k}` : k;
    out.push(...flattenStrings(v, nextPrefix));
  }
  return out;
}

describe("copy dictionary integrity", () => {
  it("resolves every literal t('...') / t(\"...\") call in web/src (excluding __tests__) against zh", async () => {
    const fs = await loadNodeModule<NodeFs>("node:fs");
    const path = await loadNodeModule<NodePath>("node:path");
    const url = await loadNodeModule<NodeUrl>("node:url");
    const srcRoot = path.resolve(path.dirname(url.fileURLToPath(import.meta.url)), "..");

    const files = collectSourceFiles(fs, path, srcRoot);
    expect(files.length).toBeGreaterThan(0);

    const callRe = /\bt\(\s*(?:"([^"\\]+)"|'([^'\\]+)')/g;
    const referencedKeys: Array<{ key: string; file: string }> = [];

    for (const filePath of files) {
      const content = fs.readFileSync(filePath, "utf8");
      const rel = path.relative(srcRoot, filePath);
      callRe.lastIndex = 0;
      let match: RegExpExecArray | null;
      while ((match = callRe.exec(content)) !== null) {
        const key = match[1] ?? match[2];
        if (key) {
          referencedKeys.push({ key, file: rel });
        }
      }
    }

    expect(referencedKeys.length).toBeGreaterThan(0);

    const missing = referencedKeys.filter(({ key }) => lookupZhKey(key) === undefined);
    expect(
      missing,
      missing.length > 0
        ? `Missing translation keys:\n${missing.map((m) => `  - ${m.key} (${m.file})`).join("\n")}`
        : undefined
    ).toEqual([]);
  });

  it("contains no legacy jargon in navigation, action labels, or dictionary entries", () => {
    const navAndActionEntries = [
      ...flattenStrings(zh.nav, "nav"),
      ...flattenStrings(zh.common, "common"),
      ...flattenStrings(zh.today, "today"),
      ...flattenStrings(zh.memory, "memory"),
      ...flattenStrings(zh.archive, "archive"),
      ...flattenStrings(zh.settings.sections, "settings.sections"),
      ...flattenStrings(zh, "zh"),
    ];

    const violations: string[] = [];
    for (const { key, value } of navAndActionEntries) {
      for (const term of FORBIDDEN_JARGON) {
        if (value.includes(term)) {
          violations.push(`${key}: "${value}" contains "${term}"`);
        }
      }
    }
    expect(violations).toEqual([]);
  });

  it("interpolates placeholders and falls back to the raw key when missing", () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    try {
      expect(t("nav.today")).toBe("今天");
      expect(t("today.compileSuccess", { day: "2026-12-28" })).toBe("已完成 2026-12-28 的记录编译");
      expect(t("nonexistent.section.key")).toBe("nonexistent.section.key");
      expect(warnSpy).toHaveBeenCalledTimes(1);
    } finally {
      warnSpy.mockRestore();
    }
  });
});
