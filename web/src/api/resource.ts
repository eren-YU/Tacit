import { useCallback, useEffect, useRef, useState } from "react";

interface CacheEntry {
  data: unknown;
  hasData: boolean;
  error: Error | null;
  updatedAt: number;
  stale: boolean;
  tags: Set<string>;
}

interface KeyListener {
  onUpdate: () => void;
  onInvalidate: () => void;
}

const cache = new Map<string, CacheEntry>();
const inFlight = new Map<string, Promise<unknown>>();
const listeners = new Map<string, Set<KeyListener>>();

function ensureEntry(key: string): CacheEntry {
  let entry = cache.get(key);
  if (!entry) {
    entry = {
      data: undefined,
      hasData: false,
      error: null,
      updatedAt: 0,
      stale: false,
      tags: new Set<string>(),
    };
    cache.set(key, entry);
  }
  return entry;
}

function notifyUpdate(key: string): void {
  const subs = listeners.get(key);
  if (!subs) return;
  for (const listener of subs) {
    listener.onUpdate();
  }
}

function notifyInvalidate(key: string): void {
  const subs = listeners.get(key);
  if (!subs) return;
  for (const listener of subs) {
    listener.onInvalidate();
  }
}

function runFetch<T>(key: string, fetcher: () => Promise<T>, force = false): Promise<T> {
  const existing = inFlight.get(key);
  if (existing && !force) {
    return existing as Promise<T>;
  }

  const entry = ensureEntry(key);

  const promise = fetcher()
    .then((result) => {
      // Avoid older response overwriting newer forced request
      if (inFlight.get(key) === promise || !inFlight.has(key)) {
        entry.data = result;
        entry.hasData = true;
        entry.error = null;
        entry.updatedAt = Date.now();
        entry.stale = false;
      }
      return result;
    })
    .catch((err) => {
      const normalized = err instanceof Error ? err : new Error(String(err));
      if (inFlight.get(key) === promise || !inFlight.has(key)) {
        entry.error = normalized;
      }
      throw normalized;
    })
    .finally(() => {
      if (inFlight.get(key) === promise) {
        inFlight.delete(key);
      }
      notifyUpdate(key);
    });

  inFlight.set(key, promise);
  notifyUpdate(key);
  return promise;
}

export function invalidateTags(tags: string[]): void {
  if (!tags || tags.length === 0) return;
  const tagSet = new Set(tags);
  const matchedKeys: string[] = [];

  for (const [key, entry] of cache.entries()) {
    let hit = false;
    for (const tag of entry.tags) {
      if (tagSet.has(tag)) {
        hit = true;
        break;
      }
    }
    if (hit) {
      entry.stale = true;
      matchedKeys.push(key);
    }
  }

  for (const key of matchedKeys) {
    notifyInvalidate(key);
  }
}

export function clearResourceCache(): void {
  const activeKeys = Array.from(listeners.keys());
  cache.clear();
  inFlight.clear();
  for (const key of activeKeys) {
    notifyInvalidate(key);
  }
}

export interface UseResourceOptions<T> {
  tags?: string[];
  enabled?: boolean;
  initialData?: T;
}

export interface MutateOptions {
  onRollback?: (error: unknown) => void;
  revalidate?: boolean;
}

export interface UseResourceResult<T> {
  data: T | undefined;
  error: Error | null;
  loading: boolean;
  refreshing: boolean;
  isStale: boolean;
  refetch: () => Promise<T | undefined>;
  mutate: (
    updater: T | ((prev: T | undefined) => T),
    requestFn?: () => Promise<unknown>,
    options?: MutateOptions
  ) => Promise<void>;
}

export function useResource<T>(
  key: string | null,
  fetcher: () => Promise<T>,
  options?: UseResourceOptions<T>
): UseResourceResult<T> {
  const enabled = options?.enabled !== false && Boolean(key);
  const tags = options?.tags;
  const initialData = options?.initialData;

  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  const [, setVersion] = useState(0);
  const bump = useCallback(() => setVersion((v) => v + 1), []);

  // Register tags on cache entry whenever key/tags change
  const tagsKey = tags ? tags.join("\0") : "";
  useEffect(() => {
    if (!key) return;
    const entry = ensureEntry(key);
    if (tags) {
      for (const tag of tags) {
        if (tag) entry.tags.add(tag);
      }
    }
    if (!entry.hasData && initialData !== undefined) {
      entry.data = initialData;
      entry.hasData = true;
      entry.stale = true;
    }
  }, [key, tagsKey, initialData]);

  // Subscribe to cache updates and invalidations
  useEffect(() => {
    if (!key) return;
    const listener: KeyListener = {
      onUpdate: bump,
      onInvalidate: () => {
        bump();
        if (enabled) {
          void runFetch(key, () => fetcherRef.current(), false).catch(() => {
            // error stored on cache entry
          });
        }
      },
    };
    let subs = listeners.get(key);
    if (!subs) {
      subs = new Set<KeyListener>();
      listeners.set(key, subs);
    }
    subs.add(listener);

    return () => {
      subs?.delete(listener);
      if (subs && subs.size === 0) {
        listeners.delete(key);
      }
    };
  }, [key, enabled, bump]);

  // Initial fetch & SWR revalidation on mount / key change
  useEffect(() => {
    if (!enabled || !key) return;
    void runFetch(key, () => fetcherRef.current(), false).catch(() => {
      // error stored on cache entry
    });
  }, [key, enabled]);

  const refetch = useCallback(async (): Promise<T | undefined> => {
    if (!key) return undefined;
    try {
      return await runFetch(key, () => fetcherRef.current(), true);
    } catch {
      return undefined;
    }
  }, [key]);

  const mutate = useCallback(
    async (
      updater: T | ((prev: T | undefined) => T),
      requestFn?: () => Promise<unknown>,
      mutateOptions?: MutateOptions
    ): Promise<void> => {
      if (!key) return;
      const entry = ensureEntry(key);
      const prevData = entry.data as T | undefined;
      const prevHasData = entry.hasData;
      const prevUpdatedAt = entry.updatedAt;

      const nextData =
        typeof updater === "function"
          ? (updater as (prev: T | undefined) => T)(prevData)
          : updater;

      entry.data = nextData;
      entry.hasData = true;
      entry.error = null;
      entry.updatedAt = Date.now();
      entry.stale = false;
      notifyUpdate(key);

      if (!requestFn) return;

      try {
        await requestFn();
        if (mutateOptions?.revalidate) {
          await runFetch(key, () => fetcherRef.current(), true);
        }
      } catch (err) {
        entry.data = prevData;
        entry.hasData = prevHasData;
        entry.updatedAt = prevUpdatedAt;
        entry.error = err instanceof Error ? err : new Error(String(err));
        notifyUpdate(key);
        if (mutateOptions?.onRollback) {
          mutateOptions.onRollback(err);
          return;
        }
        throw err;
      }
    },
    [key]
  );

  const entry = key ? cache.get(key) : undefined;
  const fetching = key ? inFlight.has(key) : false;
  const hasCached = Boolean(entry?.hasData);
  const data = hasCached ? (entry?.data as T) : initialData;
  const hasAnyData = hasCached || initialData !== undefined;

  return {
    data,
    error: entry?.error ?? null,
    loading: enabled && fetching && !hasAnyData,
    refreshing: enabled && fetching && hasAnyData,
    isStale: Boolean(entry?.stale),
    refetch,
    mutate,
  };
}
