import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RouterProvider } from "../app/router";
import { ShortcutProvider } from "../app/shortcuts";
import { ToastProvider } from "../components/ui";
import { CandidateQueue } from "../features/memory/CandidateQueue";
import type { KnowledgeItem } from "../types/api";

const patchMock = vi.fn();
const batchMock = vi.fn();

vi.mock("../api/endpoints", () => ({
  api: {
    knowledge: {
      patch: (...args: unknown[]) => patchMock(...args),
      batch: (...args: unknown[]) => batchMock(...args),
    },
  },
}));

function makeItem(overrides: Partial<KnowledgeItem> & Pick<KnowledgeItem, "item_id" | "title">): KnowledgeItem {
  return {
    kind: "decision",
    project: "demo-app",
    body: "Sample engineering judgment body.",
    trigger_terms: "cache,retry",
    status: "candidate",
    confidence: 0.9,
    valid_from: "2026-12-28",
    valid_to: "",
    recorded_at: "2026-12-28T10:00:00Z",
    superseded_by: "",
    origin: "agent",
    origin_ref: "claude-code",
    evidence_ids: ["ev-1"],
    day_root: "root-hash",
    stats: {
      injected: 1,
      referenced: 0,
      helpful: 0,
      not_applicable: 0,
      outdated: 0,
      wrong: 0,
    },
    updated_at: "2026-12-28T10:00:00Z",
    ...overrides,
  };
}

function renderQueue(items: KnowledgeItem[], onChanged = vi.fn()) {
  return render(
    <RouterProvider>
      <ToastProvider>
        <ShortcutProvider activeScope="memory" singleKeyEnabled={true}>
          <CandidateQueue items={items} readOnly={false} onChanged={onChanged} />
        </ShortcutProvider>
      </ToastProvider>
    </RouterProvider>
  );
}

describe("CandidateQueue", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    patchMock.mockResolvedValue({ item: {} });
    batchMock.mockResolvedValue({ action: "reject", status: "archived", updated: [], missing: [], count: 1 });
  });

  it("renders focused amber card with Claude Code origin badge and compact sibling list", () => {
    const items = [
      makeItem({ item_id: "K1", title: "缓存键必须带版本号", origin: "agent", origin_ref: "claude-code" }),
      makeItem({ item_id: "K2", title: "超时重试增加随机抖动", origin: "user", origin_ref: "" }),
    ];

    const { container } = renderQueue(items);

    const focusedCard = container.querySelector(".dm-kcard--focused");
    expect(focusedCard).not.toBeNull();
    expect(focusedCard).toHaveAttribute("data-focused", "true");
    expect(focusedCard).toHaveTextContent("缓存键必须带版本号");
    expect(focusedCard).toHaveTextContent("来自 Claude Code");

    expect(screen.getByText(/第 1 \/ 2 条/)).toBeInTheDocument();
    expect(screen.getByRole("listitem")).toHaveTextContent("超时重试增加随机抖动");
    expect(screen.getByRole("listitem")).toHaveTextContent("来自人工记录");
  });

  it("navigates with j/k shortcuts", () => {
    const items = [
      makeItem({ item_id: "K1", title: "第一条记忆" }),
      makeItem({ item_id: "K2", title: "第二条记忆" }),
      makeItem({ item_id: "K3", title: "第三条记忆" }),
    ];

    const { container } = renderQueue(items);

    expect(container.querySelector(".dm-kcard--focused")).toHaveTextContent("第一条记忆");

    fireEvent.keyDown(document.body, { key: "j" });
    expect(screen.getByText(/第 2 \/ 3 条/)).toBeInTheDocument();
    expect(container.querySelector(".dm-kcard--focused")).toHaveTextContent("第二条记忆");

    fireEvent.keyDown(document.body, { key: "j" });
    expect(screen.getByText(/第 3 \/ 3 条/)).toBeInTheDocument();
    expect(container.querySelector(".dm-kcard--focused")).toHaveTextContent("第三条记忆");

    fireEvent.keyDown(document.body, { key: "k" });
    expect(screen.getByText(/第 2 \/ 3 条/)).toBeInTheDocument();
    expect(container.querySelector(".dm-kcard--focused")).toHaveTextContent("第二条记忆");
  });

  it("confirms with y, rejects with n, and undoes with u", async () => {
    const items = [
      makeItem({ item_id: "K1", title: "第一条记忆" }),
      makeItem({ item_id: "K2", title: "第二条记忆" }),
    ];
    const onChanged = vi.fn();

    const { container } = renderQueue(items, onChanged);

    // Confirm K1 with `y`
    fireEvent.keyDown(document.body, { key: "y" });
    await waitFor(() => {
      expect(patchMock).toHaveBeenCalledWith("K1", { status: "active" });
    });
    expect(container.querySelector(".dm-kcard--focused")).toHaveTextContent("第二条记忆");

    // Undo K1 with `u`
    fireEvent.keyDown(document.body, { key: "u" });
    await waitFor(() => {
      expect(patchMock).toHaveBeenCalledWith("K1", {
        status: "candidate",
        reason: "撤销上次审核操作",
      });
    });
    expect(container.querySelector(".dm-kcard--focused")).toHaveTextContent("第一条记忆");

    // Reject K1 with `n`
    fireEvent.keyDown(document.body, { key: "n" });
    await waitFor(() => {
      expect(batchMock).toHaveBeenCalledWith(["K1"], "reject");
    });
    expect(container.querySelector(".dm-kcard--focused")).toHaveTextContent("第二条记忆");

    // Undo reject with `u`
    fireEvent.keyDown(document.body, { key: "u" });
    await waitFor(() => {
      expect(patchMock).toHaveBeenCalledTimes(3);
    });
    expect(container.querySelector(".dm-kcard--focused")).toHaveTextContent("第一条记忆");
    expect(onChanged).toHaveBeenCalledTimes(4);
  });
});
