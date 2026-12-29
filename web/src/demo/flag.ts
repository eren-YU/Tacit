const DEMO_SESSION_KEY = "tacit.demo";

let memoryDemoFlag = false;

export function isDemoMode(): boolean {
  if (typeof window === "undefined") {
    return memoryDemoFlag;
  }
  try {
    return window.sessionStorage.getItem(DEMO_SESSION_KEY) === "1";
  } catch {
    return memoryDemoFlag;
  }
}

export function setDemoMode(enabled: boolean): void {
  memoryDemoFlag = Boolean(enabled);
  if (typeof window === "undefined") return;
  try {
    if (enabled) {
      window.sessionStorage.setItem(DEMO_SESSION_KEY, "1");
    } else {
      window.sessionStorage.removeItem(DEMO_SESSION_KEY);
    }
  } catch {
    // ignore storage errors in restricted contexts
  }
}
