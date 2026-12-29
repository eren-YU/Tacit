import {
  createContext,
  createElement,
  useContext,
  useEffect,
  useRef,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import { usePrefs } from './prefs';

export type ShortcutScope = 'global' | 'today' | 'memory' | 'archive' | 'detail' | 'search';

export interface ShortcutOptions {
  description?: string;
  group?: string;
  enabled?: boolean;
  allowInInput?: boolean;
  preventDefault?: boolean;
}

export interface ShortcutEntry {
  id: string;
  scope: ShortcutScope;
  combo: string;
  description?: string;
  group?: string;
  enabled: boolean;
  allowInInput: boolean;
  isChord: boolean;
  isSingleKey: boolean;
}

interface ParsedStep {
  key: string;
  mod: boolean;
  ctrl: boolean;
  meta: boolean;
  alt: boolean;
  shift: boolean;
}

interface ParsedCombo {
  steps: ParsedStep[];
  isChord: boolean;
  hasModifier: boolean;
  isEscape: boolean;
  isSingleKey: boolean;
}

interface InternalShortcut {
  id: string;
  order: number;
  scope: ShortcutScope;
  combo: string;
  parsed: ParsedCombo;
  handlerRef: { current: (event: KeyboardEvent) => void };
  description?: string;
  group?: string;
  enabled: boolean;
  allowInInput: boolean;
  preventDefault: boolean;
}

const CHORD_TIMEOUT_MS = 900;

const SCOPE_PRIORITY: Record<ShortcutScope, number> = {
  search: 50,
  detail: 40,
  today: 30,
  memory: 30,
  archive: 30,
  global: 10,
};

const EMPTY_SHORTCUTS: ShortcutEntry[] = [];

const registry = new Map<string, InternalShortcut>();
const registryListeners = new Set<() => void>();
let cachedSnapshot: ShortcutEntry[] = EMPTY_SHORTCUTS;
let nextShortcutSeq = 0;

function toEntry(item: InternalShortcut): ShortcutEntry {
  return {
    id: item.id,
    scope: item.scope,
    combo: item.combo,
    description: item.description,
    group: item.group,
    enabled: item.enabled,
    allowInInput: item.allowInInput,
    isChord: item.parsed.isChord,
    isSingleKey: item.parsed.isSingleKey,
  };
}

function rebuildSnapshot() {
  cachedSnapshot = Array.from(registry.values())
    .sort((a, b) => a.order - b.order)
    .map(toEntry);
  for (const listener of registryListeners) {
    listener();
  }
}

function subscribeRegistry(listener: () => void): () => void {
  registryListeners.add(listener);
  return () => {
    registryListeners.delete(listener);
  };
}

export function getAllShortcuts(): ShortcutEntry[] {
  return cachedSnapshot;
}

export function useRegisteredShortcuts(): ShortcutEntry[] {
  return useSyncExternalStore(subscribeRegistry, getAllShortcuts, () => EMPTY_SHORTCUTS);
}

function normalizeEventKey(rawKey: string): string {
  if (rawKey === ' ') return 'space';
  if (rawKey.length === 1) return rawKey.toLowerCase();
  return rawKey.toLowerCase();
}

function parseStep(token: string): ParsedStep {
  const parts = token.trim().split('+').filter(Boolean);
  let mod = false;
  let ctrl = false;
  let meta = false;
  let alt = false;
  let shift = false;
  let key = '';

  for (const raw of parts) {
    const lower = raw.toLowerCase();
    if (lower === 'mod' || lower === 'cmdorctrl') {
      mod = true;
    } else if (lower === 'ctrl' || lower === 'control') {
      ctrl = true;
    } else if (lower === 'meta' || lower === 'cmd' || lower === 'command') {
      meta = true;
    } else if (lower === 'alt' || lower === 'option') {
      alt = true;
    } else if (lower === 'shift') {
      shift = true;
    } else if (lower === 'esc') {
      key = 'escape';
    } else if (lower === 'space') {
      key = 'space';
    } else if (raw === '+') {
      key = '+';
    } else {
      key = lower;
    }
  }

  return { key, mod, ctrl, meta, alt, shift };
}

function parseCombo(combo: string): ParsedCombo {
  const trimmed = combo.trim();
  const stepTokens = trimmed.split(/\s+/).filter(Boolean);
  const steps = stepTokens.map(parseStep);
  const isChord = steps.length > 1;
  const first = steps[0];
  const hasModifier = Boolean(
    first && !isChord && (first.mod || first.ctrl || first.meta || first.alt),
  );
  const isEscape = Boolean(first && !isChord && !hasModifier && !first.shift && first.key === 'escape');
  const isSingleKey = !hasModifier && !isEscape;
  return { steps, isChord, hasModifier, isEscape, isSingleKey };
}

function isAsciiLetter(key: string): boolean {
  return key.length === 1 && key >= 'a' && key <= 'z';
}

function matchesStep(event: KeyboardEvent, step: ParsedStep): boolean {
  const pressedKey = normalizeEventKey(event.key);
  if (pressedKey !== step.key) return false;

  if (step.mod) {
    if (!(event.metaKey || event.ctrlKey)) return false;
  } else {
    if (event.metaKey !== step.meta) return false;
    if (event.ctrlKey !== step.ctrl) return false;
  }

  if (event.altKey !== step.alt) return false;

  // Enforce Shift strictly for explicit shift combos, modified letters, and bare letters.
  // Allow Shift for punctuation like `?` which requires Shift on standard layouts.
  const shouldCheckShift =
    step.shift ||
    step.mod ||
    step.ctrl ||
    step.meta ||
    step.alt ||
    isAsciiLetter(step.key);
  if (shouldCheckShift && event.shiftKey !== step.shift) {
    return false;
  }

  return true;
}

function isEditableTarget(target: EventTarget | null): boolean {
  const el =
    target instanceof Element
      ? target
      : target instanceof Node
        ? target.parentElement
        : null;
  if (!el) return false;
  const tag = el.tagName.toLowerCase();
  if (tag === 'input' || tag === 'textarea' || tag === 'select') return true;
  if (el instanceof HTMLElement && el.isContentEditable) return true;
  const editableAncestor = el.closest('[contenteditable]');
  if (editableAncestor && editableAncestor.getAttribute('contenteditable') !== 'false') {
    return true;
  }
  return false;
}

function isScopeActive(
  scope: ShortcutScope,
  activeScope: ShortcutScope | undefined,
  activeScopes: readonly ShortcutScope[] | undefined,
): boolean {
  if (activeScopes !== undefined) {
    return scope === 'global' || activeScopes.includes(scope);
  }
  if (activeScope !== undefined) {
    return scope === 'global' || scope === activeScope;
  }
  return true;
}

const ShortcutContext = createContext<boolean>(false);

export interface ShortcutProviderProps {
  children: ReactNode;
  activeScope?: ShortcutScope;
  activeScopes?: readonly ShortcutScope[];
  singleKeyEnabled?: boolean;
}

export function ShortcutProvider({
  children,
  activeScope,
  activeScopes,
  singleKeyEnabled,
}: ShortcutProviderProps) {
  const { singleKeyShortcuts } = usePrefs();
  const allowSingleKey = singleKeyEnabled ?? singleKeyShortcuts;

  const configRef = useRef({ activeScope, activeScopes, allowSingleKey });
  configRef.current = { activeScope, activeScopes, allowSingleKey };

  const pendingChordRef = useRef<{ key: string; timer: number } | null>(null);

  const clearPendingChord = () => {
    if (pendingChordRef.current !== null) {
      window.clearTimeout(pendingChordRef.current.timer);
      pendingChordRef.current = null;
    }
  };

  useEffect(() => {
    if (!allowSingleKey) {
      clearPendingChord();
    }
  }, [allowSingleKey]);

  useEffect(() => {
    if (typeof window === 'undefined') return;

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      // Never intercept IME composition or Tab / wheel / bare theme keys.
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Tab') return;

      const { activeScope: scopeProp, activeScopes: scopesProp, allowSingleKey: singleOn } =
        configRef.current;
      const inEditable = isEditableTarget(event.target);
      const pressedKey = normalizeEventKey(event.key);
      const hasAnyMod = event.metaKey || event.ctrlKey || event.altKey;

      const candidates = Array.from(registry.values())
        .filter((item) => {
          if (!item.enabled) return false;
          if (!isScopeActive(item.scope, scopeProp, scopesProp)) return false;
          if (inEditable && !item.allowInInput) return false;
          if (!singleOn && item.parsed.isSingleKey) return false;
          return true;
        })
        .sort((a, b) => {
          const prioDiff = SCOPE_PRIORITY[b.scope] - SCOPE_PRIORITY[a.scope];
          return prioDiff !== 0 ? prioDiff : b.order - a.order;
        });

      // 1. Try completing a pending two-key chord (e.g. `g t`).
      if (pendingChordRef.current !== null) {
        const prefixKey = pendingChordRef.current.key;
        clearPendingChord();
        if (singleOn && !inEditable && !hasAnyMod) {
          const chordMatch = candidates.find(
            (item) =>
              item.parsed.isChord &&
              item.parsed.steps.length === 2 &&
              item.parsed.steps[0].key === prefixKey &&
              matchesStep(event, item.parsed.steps[1]),
          );
          if (chordMatch) {
            if (chordMatch.preventDefault) {
              event.preventDefault();
            }
            chordMatch.handlerRef.current(event);
            return;
          }
        }
      }

      // 2. Match direct modifier, Escape, or single-key shortcuts.
      const directMatch = candidates.find((item) => {
        if (item.parsed.isChord) return false;
        const step = item.parsed.steps[0];
        if (!step) return false;
        if (event.repeat && item.parsed.hasModifier) return false;
        return matchesStep(event, step);
      });
      if (directMatch) {
        if (directMatch.preventDefault) {
          event.preventDefault();
        }
        directMatch.handlerRef.current(event);
        return;
      }

      // 3. Arm chord prefix when single-key shortcuts are active.
      if (singleOn && !inEditable && !hasAnyMod && !event.repeat && !event.shiftKey) {
        const hasChordPrefix = candidates.some(
          (item) => item.parsed.isChord && item.parsed.steps[0]?.key === pressedKey,
        );
        if (hasChordPrefix) {
          clearPendingChord();
          const timer = window.setTimeout(() => {
            pendingChordRef.current = null;
          }, CHORD_TIMEOUT_MS);
          pendingChordRef.current = { key: pressedKey, timer };
        }
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      clearPendingChord();
    };
  }, []);

  return createElement(ShortcutContext.Provider, { value: true }, children);
}

export function useShortcut(
  scope: ShortcutScope,
  combo: string,
  handler: (event: KeyboardEvent) => void,
  options?: ShortcutOptions,
): void {
  const hasProvider = useContext(ShortcutContext);
  const handlerRef = useRef(handler);
  handlerRef.current = handler;

  const description = options?.description;
  const group = options?.group;
  const enabled = options?.enabled ?? true;
  const allowInInput = options?.allowInInput ?? false;
  const preventDefault = options?.preventDefault ?? true;

  useEffect(() => {
    if (!hasProvider || !combo.trim()) return;
    const order = ++nextShortcutSeq;
    const id = `sc-${order}`;
    const entry: InternalShortcut = {
      id,
      order,
      scope,
      combo: combo.trim(),
      parsed: parseCombo(combo),
      handlerRef,
      description,
      group,
      enabled,
      allowInInput,
      preventDefault,
    };
    registry.set(id, entry);
    rebuildSnapshot();
    return () => {
      registry.delete(id);
      rebuildSnapshot();
    };
  }, [hasProvider, scope, combo, description, group, enabled, allowInInput, preventDefault]);
}
