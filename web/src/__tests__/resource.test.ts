import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearResourceCache, invalidateTags, useResource } from "../api/resource";

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("useResource", () => {
  beforeEach(() => {
    clearResourceCache();
  });

  afterEach(() => {
    act(() => {
      clearResourceCache();
    });
    vi.restoreAllMocks();
  });

  it("fetches and caches data across remounts", async () => {
    let callCount = 0;
    const d1 = createDeferred<{ count: number }>();
    const d2 = createDeferred<{ count: number }>();
    const fetcher = vi.fn(() => {
      callCount += 1;
      return callCount === 1 ? d1.promise : d2.promise;
    });

    const first = renderHook(() => useResource("metrics:today", fetcher, { tags: ["metrics"] }));
    expect(first.result.current.loading).toBe(true);
    expect(first.result.current.data).toBeUndefined();

    await act(async () => {
      d1.resolve({ count: 3 });
      await d1.promise;
    });

    await waitFor(() => {
      expect(first.result.current.loading).toBe(false);
      expect(first.result.current.data).toEqual({ count: 3 });
    });

    first.unmount();

    const second = renderHook(() => useResource("metrics:today", fetcher, { tags: ["metrics"] }));
    expect(second.result.current.loading).toBe(false);
    expect(second.result.current.refreshing).toBe(true);
    expect(second.result.current.data).toEqual({ count: 3 });

    await act(async () => {
      d2.resolve({ count: 5 });
      await d2.promise;
    });

    await waitFor(() => {
      expect(second.result.current.refreshing).toBe(false);
      expect(second.result.current.data).toEqual({ count: 5 });
    });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("deduplicates concurrent in-flight requests for the same key", async () => {
    const deferred = createDeferred<{ label: string }>();
    const fetcher = vi.fn(() => deferred.promise);

    const hookA = renderHook(() => useResource("shared:key", fetcher));
    const hookB = renderHook(() => useResource("shared:key", fetcher));

    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(hookA.result.current.loading).toBe(true);
    expect(hookB.result.current.loading).toBe(true);

    await act(async () => {
      deferred.resolve({ label: "synced" });
      await deferred.promise;
    });

    await waitFor(() => {
      expect(hookA.result.current.data).toEqual({ label: "synced" });
      expect(hookB.result.current.data).toEqual({ label: "synced" });
    });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it("refetches only entries matching invalidateTags", async () => {
    let knowledgeVer = 1;
    let archiveVer = 1;
    const knowledgeFetcher = vi.fn(async () => ({ ver: knowledgeVer }));
    const archiveFetcher = vi.fn(async () => ({ ver: archiveVer }));

    const knowledgeHook = renderHook(() =>
      useResource("knowledge:list", knowledgeFetcher, { tags: ["knowledge"] })
    );
    const archiveHook = renderHook(() =>
      useResource("archive:list", archiveFetcher, { tags: ["archive"] })
    );

    await waitFor(() => {
      expect(knowledgeHook.result.current.data).toEqual({ ver: 1 });
      expect(archiveHook.result.current.data).toEqual({ ver: 1 });
    });

    knowledgeVer = 2;
    archiveVer = 2;

    await act(async () => {
      invalidateTags(["knowledge"]);
    });

    await waitFor(() => {
      expect(knowledgeHook.result.current.data).toEqual({ ver: 2 });
    });
    expect(knowledgeFetcher).toHaveBeenCalledTimes(2);
    expect(archiveFetcher).toHaveBeenCalledTimes(1);
    expect(archiveHook.result.current.data).toEqual({ ver: 1 });
  });

  it("applies optimistic mutate and rolls back on request rejection", async () => {
    const fetcher = vi.fn(async () => ["item-1"]);
    const { result } = renderHook(() => useResource("todos:today", fetcher, { tags: ["todos"] }));

    await waitFor(() => {
      expect(result.current.data).toEqual(["item-1"]);
    });

    const reqDeferred = createDeferred<void>();
    const onRollback = vi.fn();

    let mutatePromise!: Promise<void>;
    act(() => {
      mutatePromise = result.current.mutate(
        (prev) => [...(prev ?? []), "item-2"],
        () => reqDeferred.promise,
        { onRollback }
      );
    });

    expect(result.current.data).toEqual(["item-1", "item-2"]);

    const failure = new Error("server unavailable");
    await act(async () => {
      reqDeferred.reject(failure);
      await mutatePromise;
    });

    expect(result.current.data).toEqual(["item-1"]);
    expect(result.current.error).toBe(failure);
    expect(onRollback).toHaveBeenCalledWith(failure);

    // Without onRollback, mutate should reject after restoring prior data.
    let thrown: unknown = null;
    await act(async () => {
      try {
        await result.current.mutate(
          ["broken"],
          () => Promise.reject(new Error("boom"))
        );
      } catch (err) {
        thrown = err;
      }
    });
    expect(thrown).toBeInstanceOf(Error);
    expect((thrown as Error).message).toBe("boom");
    expect(result.current.data).toEqual(["item-1"]);
  });

  it("skips fetching when disabled or key is null", async () => {
    const fetcher = vi.fn(async () => "never");
    const disabled = renderHook(() => useResource("disabled:key", fetcher, { enabled: false }));
    const nullKey = renderHook(() => useResource(null, fetcher));

    expect(disabled.result.current.loading).toBe(false);
    expect(nullKey.result.current.loading).toBe(false);
    expect(fetcher).not.toHaveBeenCalled();
  });
});
