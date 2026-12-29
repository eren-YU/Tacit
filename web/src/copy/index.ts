import { zh } from "./zh";

export { zh };

const warnedKeys = new Set<string>();

function isDevEnv(): boolean {
  try {
    const meta = import.meta as unknown as { env?: { DEV?: boolean } };
    return Boolean(meta.env?.DEV);
  } catch {
    return false;
  }
}

function lookupKey(key: string): string | undefined {
  const parts = key.split(".");
  let current: unknown = zh;
  for (const part of parts) {
    if (current && typeof current === "object" && Object.prototype.hasOwnProperty.call(current, part)) {
      current = (current as Record<string, unknown>)[part];
    } else {
      return undefined;
    }
  }
  return typeof current === "string" ? current : undefined;
}

export function t(key: string, vars?: Record<string, string | number>): string {
  const raw = lookupKey(key);
  if (raw === undefined) {
    if (isDevEnv() && !warnedKeys.has(key)) {
      warnedKeys.add(key);
      console.warn(`[copy] Missing translation key: "${key}"`);
    }
    return key;
  }
  if (!vars) return raw;
  return raw.replace(/\{(\w+)\}/g, (match, name: string) =>
    Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match
  );
}
