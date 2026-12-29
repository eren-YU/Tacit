/** Format a numeric value with locale grouping; non-finite values return `—`. */
export function formatNumber(value: number | null | undefined, locale = "zh-CN"): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(locale).format(value);
}

/** Safely truncate text by Unicode code points without splitting surrogate pairs. */
export function truncate(
  text: string | null | undefined,
  maxLength = 80,
  ellipsis = "…"
): string {
  if (!text) return "";
  const normalized = text.trim();
  if (maxLength <= 0) return "";
  const chars = Array.from(normalized);
  if (chars.length <= maxLength) return normalized;
  const keep = Math.max(0, maxLength - Array.from(ellipsis).length);
  return `${chars.slice(0, keep).join("")}${ellipsis}`;
}

/** Format a count with a singular label and optional plural label (works for zh & en). */
export function pluralCount(count: number, singular: string, plural?: string): string {
  const n = Number.isFinite(count) ? count : 0;
  const unit = n === 1 || !plural ? singular : plural;
  return `${formatNumber(n)} ${unit}`;
}

/** Copy text to clipboard using Clipboard API with a textarea fallback. */
export async function copyToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to legacy copy path.
    }
  }
  if (typeof document === "undefined") return false;
  let textarea: HTMLTextAreaElement | null = null;
  try {
    textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.top = "-9999px";
    textarea.style.left = "-9999px";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    textarea.select();
    textarea.setSelectionRange(0, text.length);
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    if (textarea && textarea.parentNode) {
      textarea.parentNode.removeChild(textarea);
    }
  }
}

const ALLOWED_PROTOCOLS = new Set(["http:", "https:", "mailto:"]);
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/;

/**
 * Sanitize an href value so only relative paths, fragments, http(s), and mailto URLs pass.
 * Returns `null` for unsafe or malformed URLs.
 */
export function safeHref(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed || CONTROL_CHAR_RE.test(trimmed)) return null;
  if (trimmed.startsWith("//")) return null;
  if (
    trimmed.startsWith("/") ||
    trimmed.startsWith("./") ||
    trimmed.startsWith("../") ||
    trimmed.startsWith("#")
  ) {
    return trimmed;
  }
  try {
    const parsed = new URL(trimmed);
    if (!ALLOWED_PROTOCOLS.has(parsed.protocol.toLowerCase())) return null;
    return parsed.toString();
  } catch {
    return null;
  }
}
