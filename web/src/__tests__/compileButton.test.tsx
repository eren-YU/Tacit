import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RouterProvider } from "../app/router";
import { ShortcutProvider } from "../app/shortcuts";
import { ToastProvider } from "../components/ui";
import {
  CompileButton,
  deriveCompileState,
  isGatewayReady,
} from "../features/today/CompileButton";
import type { FolioDayV2, GatewayMasked } from "../types/api";

const compileDayMock = vi.fn();
const compileDaysMock = vi.fn();
const previewMock = vi.fn();
const detectMock = vi.fn();

vi.mock("../api/endpoints", () => ({
  api: {
    folios: {
      compileDay: (...args: unknown[]) => compileDayMock(...args),
      compileDays: (...args: unknown[]) => compileDaysMock(...args),
      preview: (...args: unknown[]) => previewMock(...args),
    },
    onboarding: {
      detect: (...args: unknown[]) => detectMock(...args),
    },
    settings: {
      updateGateway: vi.fn(),
    },
  },
}));

const READY_GATEWAY: GatewayMasked = {
  provider: "openai_compatible",
  base_url: "https://api.example.invalid/v1",
  api_key: "sk-***",
  model_folio: "demo-model",
  has_api_key: true,
};

const OFFLINE_GATEWAY: GatewayMasked = {
  provider: "offline",
  base_url: "",
  api_key: "",
  model_folio: "",
  has_api_key: false,
};

const LOCAL_OLLAMA_GATEWAY: GatewayMasked = {
  provider: "openai_compatible",
  base_url: "http://127.0.0.1:11434/v1",
  api_key: "",
  model_folio: "local-llm",
  has_api_key: false,
};

const LOCAL_CLI_GATEWAY: GatewayMasked = {
  provider: "local_cli",
  base_url: "",
  api_key: "",
  model_folio: "",
  local_cli_command: "mock-cli",
  has_api_key: false,
};

const SAMPLE_FOLIO: FolioDayV2 = {
  id: "2026-12-28",
  shortDate: "12-28",
  displayDate: "12月28日",
  weekday: "周一",
  shippedLabel: "2 项",
  flowLabel: "2h",
  dayThesis: "完成测试基线",
  headline: "测试基线建设",
  dayOverview: "补齐前端单元测试。",
  dayStats: [],
  openLoops: [],
  nextFirstCut: "检查覆盖率",
  spectrum: [],
  tiles: [],
};

function renderWithProviders(ui: React.ReactElement) {
  return render(
    <RouterProvider>
      <ToastProvider>
        <ShortcutProvider activeScope="today" singleKeyEnabled={true}>
          {ui}
        </ShortcutProvider>
      </ToastProvider>
    </RouterProvider>
  );
}

describe("deriveCompileState & isGatewayReady", () => {
  it("evaluates gateway readiness accurately", () => {
    expect(isGatewayReady(null)).toBe(false);
    expect(isGatewayReady(OFFLINE_GATEWAY)).toBe(false);
    expect(isGatewayReady(READY_GATEWAY)).toBe(true);
    expect(isGatewayReady(LOCAL_OLLAMA_GATEWAY)).toBe(true);
    expect(isGatewayReady(LOCAL_CLI_GATEWAY)).toBe(true);
    expect(
      isGatewayReady({ ...LOCAL_CLI_GATEWAY, local_cli_command: "   " })
    ).toBe(false);
    expect(
      isGatewayReady({ ...READY_GATEWAY, has_api_key: false })
    ).toBe(false);
  });

  it("derives NoMethod / Ready / Compiling / Done / Failed with proper priority", () => {
    expect(deriveCompileState({ gateway: OFFLINE_GATEWAY })).toBe("NoMethod");
    expect(deriveCompileState({ gateway: READY_GATEWAY })).toBe("Ready");
    expect(
      deriveCompileState({
        gateway: READY_GATEWAY,
        compiling: true,
        succeeded: true,
        error: "ignored",
      })
    ).toBe("Compiling");
    expect(
      deriveCompileState({
        gateway: READY_GATEWAY,
        succeeded: true,
        error: "timeout",
      })
    ).toBe("Failed");
    expect(
      deriveCompileState({
        gateway: OFFLINE_GATEWAY,
        succeeded: true,
      })
    ).toBe("Done");
  });
});

describe("CompileButton rendering & transitions", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    detectMock.mockResolvedValue({ llm_candidates: [] });
  });

  it("shows choose-mode label when no gateway method is configured", () => {
    renderWithProviders(
      <CompileButton day="2026-12-28" gateway={OFFLINE_GATEWAY} />
    );
    expect(screen.getByRole("button", { name: /选择编译方式/ })).toBeInTheDocument();
  });

  it("switches label between compile and recompile based on isCompiled", () => {
    const { rerender } = renderWithProviders(
      <CompileButton day="2026-12-28" gateway={READY_GATEWAY} isCompiled={false} />
    );
    expect(screen.getByRole("button", { name: /编译今天/ })).toBeInTheDocument();

    rerender(
      <RouterProvider>
        <ToastProvider>
          <ShortcutProvider activeScope="today" singleKeyEnabled={true}>
            <CompileButton day="2026-12-28" gateway={READY_GATEWAY} isCompiled={true} />
          </ShortcutProvider>
        </ToastProvider>
      </RouterProvider>
    );
    expect(screen.getByRole("button", { name: /重新编译/ })).toBeInTheDocument();
  });

  it("transitions through Compiling to Done and invokes onCompiled", async () => {
    let resolveCompile!: (value: { folio: FolioDayV2 }) => void;
    compileDayMock.mockReturnValue(
      new Promise<{ folio: FolioDayV2 }>((res) => {
        resolveCompile = res;
      })
    );
    const onCompiled = vi.fn();

    renderWithProviders(
      <CompileButton
        day="2026-12-28"
        gateway={READY_GATEWAY}
        onCompiled={onCompiled}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: /编译今天/ }));

    expect(await screen.findByText(/编译中…/)).toBeInTheDocument();
    expect(screen.getByText(/步骤 1\/4/)).toBeInTheDocument();

    await act(async () => {
      resolveCompile({ folio: SAMPLE_FOLIO });
    });

    await waitFor(() => {
      expect(onCompiled).toHaveBeenCalledWith(SAMPLE_FOLIO);
    });
    expect(compileDayMock).toHaveBeenCalledWith("2026-12-28", false);
  });

  it("shows Failed alert with retry action when compilation rejects", async () => {
    compileDayMock.mockRejectedValueOnce(new Error("gateway timeout"));

    renderWithProviders(
      <CompileButton day="2026-12-28" gateway={READY_GATEWAY} />
    );

    fireEvent.click(screen.getByRole("button", { name: /编译今天/ }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("编译失败：gateway timeout");
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });

  it("opens the dropdown menu with secondary compile actions", () => {
    renderWithProviders(
      <CompileButton day="2026-12-28" gateway={READY_GATEWAY} />
    );

    fireEvent.click(screen.getByRole("button", { name: "更多编译选项" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "预览原始输入" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "强制重编" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "编译近 7 天" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "选择编译方式" })).toBeInTheDocument();
  });
});
