export class ApiError extends Error {
  status: number;
  code: string;
  details?: unknown;

  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export interface ApiFetchOptions extends RequestInit {
  timeoutMs?: number;
}

export const DEFAULT_TIMEOUT_MS = 20_000;
export const COMPILE_TIMEOUT_MS = 180_000;

let demoModeChecker: (() => boolean) | null = null;

export function setDemoModeChecker(fn: () => boolean): void {
  demoModeChecker = fn;
}

export function isDemoModeChecked(): boolean {
  try {
    return demoModeChecker ? Boolean(demoModeChecker()) : false;
  } catch {
    return false;
  }
}

export async function apiFetch<T>(url: string, init?: ApiFetchOptions): Promise<T> {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, signal: externalSignal, headers, body, ...rest } =
    init ?? {};

  const controller = new AbortController();
  let timedOut = false;

  const timer =
    timeoutMs > 0
      ? globalThis.setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : undefined;

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const mergedHeaders = new Headers(headers);
  if (body !== undefined && !(body instanceof FormData) && !mergedHeaders.has("Content-Type")) {
    mergedHeaders.set("Content-Type", "application/json");
  }

  try {
    const resp = await fetch(url, {
      ...rest,
      body,
      headers: mergedHeaders,
      signal: controller.signal,
    });

    if (!resp.ok) {
      let code = "HTTP_ERROR";
      let message = `HTTP ${resp.status}`;
      let details: unknown;

      const text = await resp.text();
      if (text) {
        try {
          const parsed = JSON.parse(text) as Record<string, unknown>;
          details = parsed;
          const detail = parsed?.detail;
          if (detail && typeof detail === "object") {
            const d = detail as Record<string, unknown>;
            if (d.code) code = String(d.code);
            if (d.message) message = String(d.message);
          } else if (typeof detail === "string" && detail.trim()) {
            message = detail;
          } else if (typeof parsed?.message === "string" && parsed.message.trim()) {
            message = parsed.message;
          }
        } catch {
          message = text.slice(0, 240);
        }
      }

      throw new ApiError(resp.status, code, message, details);
    }

    if (resp.status === 204) {
      return undefined as T;
    }

    const raw = await resp.text();
    if (!raw) {
      return undefined as T;
    }

    try {
      return JSON.parse(raw) as T;
    } catch (parseErr) {
      throw new ApiError(
        resp.status,
        "INVALID_JSON",
        "响应 JSON 解析失败",
        parseErr instanceof Error ? parseErr.message : String(parseErr)
      );
    }
  } catch (err) {
    if (err instanceof ApiError) {
      throw err;
    }
    if (timedOut) {
      throw new ApiError(0, "TIMEOUT", `请求超时（${Math.round(timeoutMs / 1000)}s）`);
    }
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiError(0, "ABORTED", "请求已取消");
    }
    const msg = err instanceof Error && err.message ? err.message : "网络连接失败";
    throw new ApiError(0, "NETWORK_ERROR", msg);
  } finally {
    if (timer !== undefined) {
      globalThis.clearTimeout(timer);
    }
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}
