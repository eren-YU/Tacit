import { useCallback, useEffect, useMemo, useSyncExternalStore } from 'react';

export type ThemeMode = 'void' | 'paper';
export type ArchiveViewMode = 'stack' | 'week';

export interface PrefsState {
  theme: ThemeMode;
  singleKeyShortcuts: boolean;
  archiveView: ArchiveViewMode;
  evidencePanel: boolean;
  demo: boolean;
}

export interface UsePrefsResult extends PrefsState {
  prefs: PrefsState;
  updatePrefs: (patch: Partial<PrefsState>) => void;
  setTheme: (theme: ThemeMode) => void;
}

const KEYS = {
  theme: 'tacit.theme',
  singleKeyShortcuts: 'tacit.singleKeyShortcuts',
  archiveView: 'tacit.archive.view',
  evidencePanel: 'tacit.evidencePanel',
  demo: 'tacit.demo',
} as const;

const LOCAL_KEY_SET: ReadonlySet<string> = new Set([
  KEYS.theme,
  KEYS.singleKeyShortcuts,
  KEYS.archiveView,
  KEYS.evidencePanel,
]);

function readLocal(key: string): string | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage.getItem(key) : null;
  } catch {
    return null;
  }
}

function writeLocal(key: string, value: string): void {
  try {
    if (typeof window !== 'undefined') {
      window.localStorage.setItem(key, value);
    }
  } catch {
    // Ignore storage errors (private mode, quota, disabled storage).
  }
}

function readSession(key: string): string | null {
  try {
    return typeof window !== 'undefined' ? window.sessionStorage.getItem(key) : null;
  } catch {
    return null;
  }
}

function writeSession(key: string, value: string): void {
  try {
    if (typeof window !== 'undefined') {
      window.sessionStorage.setItem(key, value);
    }
  } catch {
    // Ignore storage errors.
  }
}

function detectSystemTheme(): ThemeMode {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'paper' : 'void';
  }
  return 'void';
}

function parseBool(raw: string | null, fallback: boolean): boolean {
  if (raw === 'true') return true;
  if (raw === 'false') return false;
  return fallback;
}

function parseTheme(raw: string | null): ThemeMode {
  if (raw === 'void' || raw === 'paper') return raw;
  return detectSystemTheme();
}

function parseArchiveView(raw: string | null): ArchiveViewMode {
  return raw === 'week' ? 'week' : 'stack';
}

function applyThemeToDocument(theme: ThemeMode): void {
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.dataset.theme = theme;
  }
}

function readSnapshotFromStorage(): PrefsState {
  return {
    theme: parseTheme(readLocal(KEYS.theme)),
    singleKeyShortcuts: parseBool(readLocal(KEYS.singleKeyShortcuts), true),
    archiveView: parseArchiveView(readLocal(KEYS.archiveView)),
    evidencePanel: parseBool(readLocal(KEYS.evidencePanel), true),
    demo: parseBool(readSession(KEYS.demo), false),
  };
}

let cachedPrefs: PrefsState | null = null;
const listeners = new Set<() => void>();
let storageListenerAttached = false;

function ensureSnapshot(): PrefsState {
  if (cachedPrefs === null) {
    cachedPrefs = readSnapshotFromStorage();
    applyThemeToDocument(cachedPrefs.theme);
  }
  return cachedPrefs;
}

function isSamePrefs(a: PrefsState, b: PrefsState): boolean {
  return (
    a.theme === b.theme &&
    a.singleKeyShortcuts === b.singleKeyShortcuts &&
    a.archiveView === b.archiveView &&
    a.evidencePanel === b.evidencePanel &&
    a.demo === b.demo
  );
}

function emit() {
  for (const listener of listeners) {
    listener();
  }
}

function ensureStorageListener() {
  if (storageListenerAttached || typeof window === 'undefined') return;
  storageListenerAttached = true;
  window.addEventListener('storage', (event: StorageEvent) => {
    if (event.key !== null && !LOCAL_KEY_SET.has(event.key)) return;
    const next = readSnapshotFromStorage();
    const prev = cachedPrefs;
    cachedPrefs = next;
    applyThemeToDocument(next.theme);
    if (!prev || !isSamePrefs(prev, next)) {
      emit();
    }
  });
}

function subscribe(listener: () => void): () => void {
  ensureStorageListener();
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function loadPrefs(): PrefsState {
  const next = readSnapshotFromStorage();
  if (!cachedPrefs || !isSamePrefs(cachedPrefs, next)) {
    cachedPrefs = next;
  }
  applyThemeToDocument(cachedPrefs.theme);
  return cachedPrefs;
}

export function savePrefs(patch: Partial<PrefsState>): PrefsState {
  const prev = ensureSnapshot();
  const next: PrefsState = {
    theme: patch.theme === 'void' || patch.theme === 'paper' ? patch.theme : prev.theme,
    singleKeyShortcuts:
      typeof patch.singleKeyShortcuts === 'boolean'
        ? patch.singleKeyShortcuts
        : prev.singleKeyShortcuts,
    archiveView:
      patch.archiveView === 'stack' || patch.archiveView === 'week'
        ? patch.archiveView
        : prev.archiveView,
    evidencePanel:
      typeof patch.evidencePanel === 'boolean' ? patch.evidencePanel : prev.evidencePanel,
    demo: typeof patch.demo === 'boolean' ? patch.demo : prev.demo,
  };

  if (patch.theme === 'void' || patch.theme === 'paper') {
    writeLocal(KEYS.theme, next.theme);
  }
  if (typeof patch.singleKeyShortcuts === 'boolean') {
    writeLocal(KEYS.singleKeyShortcuts, String(next.singleKeyShortcuts));
  }
  if (patch.archiveView === 'stack' || patch.archiveView === 'week') {
    writeLocal(KEYS.archiveView, next.archiveView);
  }
  if (typeof patch.evidencePanel === 'boolean') {
    writeLocal(KEYS.evidencePanel, String(next.evidencePanel));
  }
  if (typeof patch.demo === 'boolean') {
    writeSession(KEYS.demo, String(next.demo));
  }

  cachedPrefs = next;
  applyThemeToDocument(next.theme);
  if (!isSamePrefs(prev, next)) {
    emit();
  }
  return next;
}

export function getTheme(): ThemeMode {
  return ensureSnapshot().theme;
}

export function setTheme(theme: ThemeMode): void {
  savePrefs({ theme });
}

export function getSingleKeyShortcuts(): boolean {
  return ensureSnapshot().singleKeyShortcuts;
}

export function usePrefs(): UsePrefsResult {
  const prefs = useSyncExternalStore(subscribe, ensureSnapshot, ensureSnapshot);

  useEffect(() => {
    applyThemeToDocument(prefs.theme);
  }, [prefs.theme]);

  const updatePrefs = useCallback((patch: Partial<PrefsState>) => {
    savePrefs(patch);
  }, []);

  const handleSetTheme = useCallback((theme: ThemeMode) => {
    setTheme(theme);
  }, []);

  return useMemo<UsePrefsResult>(
    () => ({
      ...prefs,
      prefs,
      updatePrefs,
      setTheme: handleSetTheme,
    }),
    [prefs, updatePrefs, handleSetTheme],
  );
}

// Sync initial theme attribute on module load in browser environments.
if (typeof document !== 'undefined') {
  ensureSnapshot();
}
