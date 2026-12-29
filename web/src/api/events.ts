import type { SseEventMessage, SseEventType } from "../types/api";
import { isDemoMode } from "../demo/flag";
import { isDemoModeChecked } from "./client";

export type SseConnectionState = "connected" | "reconnecting" | "polling";

const SSE_EVENT_TYPES: SseEventType[] = [
  "substrate.updated",
  "scan.progress",
  "todo.changed",
  "folio.updated",
  "ledger.changed",
  "knowledge.changed",
  "injection.logged",
  "heartbeat",
];

const INITIAL_BACKOFF_MS = 1_000;
const MAX_BACKOFF_MS = 30_000;
const POLL_FAILURE_THRESHOLD = 3;
const POLL_INTERVAL_MS = 60_000;

function checkDemoActive(): boolean {
  return isDemoMode() || isDemoModeChecked();
}

export function subscribeSse(
  onEvent: (msg: SseEventMessage) => void,
  onStatusChange?: (state: SseConnectionState) => void
): () => void {
  if (typeof EventSource === "undefined" || checkDemoActive()) {
    return () => {
      // no-op in demo mode or non-browser environments
    };
  }

  let closed = false;
  let source: EventSource | null = null;
  let reconnectTimer: number | null = null;
  let pollTimer: number | null = null;
  let consecutiveFailures = 0;
  let currentState: SseConnectionState | null = null;

  const setStatus = (next: SseConnectionState) => {
    if (closed || currentState === next) return;
    currentState = next;
    onStatusChange?.(next);
  };

  const stopPolling = () => {
    if (pollTimer !== null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const startPolling = () => {
    if (pollTimer !== null || closed) return;
    pollTimer = window.setInterval(() => {
      if (closed || checkDemoActive()) {
        stopPolling();
        return;
      }
      onEvent({
        event: "poll.tick",
        data: { reason: "sse_fallback" },
        at: new Date().toISOString(),
      });
    }, POLL_INTERVAL_MS);
  };

  const clearReconnect = () => {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  };

  const closeSource = () => {
    if (source) {
      source.close();
      source = null;
    }
  };

  const scheduleReconnect = () => {
    clearReconnect();
    if (closed || checkDemoActive()) return;
    const exponent = Math.max(0, consecutiveFailures - 1);
    const delay = Math.min(MAX_BACKOFF_MS, INITIAL_BACKOFF_MS * 2 ** exponent);
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, delay);
  };

  const handleEvent = (type: SseEventType) => (ev: MessageEvent<string>) => {
    if (closed) return;
    let payload: Record<string, unknown> = {};
    if (ev.data) {
      try {
        const parsed = JSON.parse(ev.data) as unknown;
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          payload = parsed as Record<string, unknown>;
        } else {
          payload = { value: parsed };
        }
      } catch {
        payload = { raw: ev.data };
      }
    }
    const at = typeof payload.at === "string" ? payload.at : new Date().toISOString();
    onEvent({ event: type, data: payload, at });
  };

  const connect = () => {
    if (closed || checkDemoActive()) return;
    closeSource();

    const es = new EventSource("/api/v2/events");
    source = es;

    es.onopen = () => {
      if (closed || source !== es) return;
      consecutiveFailures = 0;
      stopPolling();
      setStatus("connected");
    };

    for (const evType of SSE_EVENT_TYPES) {
      es.addEventListener(evType, handleEvent(evType) as EventListener);
    }

    es.onerror = () => {
      if (closed || source !== es) return;
      closeSource();
      consecutiveFailures += 1;
      if (consecutiveFailures >= POLL_FAILURE_THRESHOLD) {
        setStatus("polling");
        startPolling();
      } else {
        setStatus("reconnecting");
      }
      scheduleReconnect();
    };
  };

  const onOnline = () => {
    if (closed || checkDemoActive()) return;
    if (currentState !== "connected") {
      clearReconnect();
      consecutiveFailures = 0;
      setStatus("reconnecting");
      connect();
    }
  };

  window.addEventListener("online", onOnline);
  setStatus("reconnecting");
  connect();

  return () => {
    closed = true;
    window.removeEventListener("online", onOnline);
    clearReconnect();
    stopPolling();
    closeSource();
  };
}
