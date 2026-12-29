import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  Copy,
  Cpu,
  Download,
  GitCommitHorizontal,
  KeyRound,
  RefreshCw,
  Server,
  ShieldCheck,
  SkipForward,
  Sparkles,
  Terminal,
} from "lucide-react";
import clsx from "clsx";
import { api } from "../../api/endpoints";
import { subscribeSse } from "../../api/events";
import { clearResourceCache, invalidateTags } from "../../api/resource";
import { savePrefs } from "../../app/prefs";
import { useRouter } from "../../app/router";
import { useShortcut } from "../../app/shortcuts";
import {
  Badge,
  Button,
  Checkbox,
  ErrorState,
  IconButton,
  Input,
  Segmented,
  Select,
  Skeleton,
  useToast,
} from "../../components/ui";
import { t } from "../../copy";
import { isDemoMode, setDemoMode } from "../../demo/flag";
import type {
  HookPreviewResponse,
  OnboardingCompleteResponse,
  OnboardingDetectResponse,
  OnboardingLlmCandidate,
} from "../../types/api";
import "./welcome.css";

const TOTAL_STEPS = 5;
const DEMO_READONLY_TITLE = "示例模式只读";
const FALLBACK_CLI_TOOLS = ["claude", "codex", "gemini", "ollama"] as const;

type LlmMode = "local_cli" | "local_endpoint" | "api_key" | "skip";
type ApiProvider = "openai_compatible" | "gemini_native" | "anthropic_native";
type HookAgentChoice = "all" | "claude" | "codex";

export interface WelcomeFlowProps {
  initialStep?: number;
  onCompleted?: () => void;
  onEnterDemo?: () => void;
}

function clampStep(value: number | undefined): number {
  if (!value || Number.isNaN(value)) return 1;
  return Math.max(1, Math.min(TOTAL_STEPS, Math.trunc(value)));
}

function parseStepParam(raw: string | undefined): number | undefined {
  if (!raw) return undefined;
  const num = Number(raw);
  if (!Number.isInteger(num) || num < 1 || num > TOTAL_STEPS) return undefined;
  return num;
}

function stageLabel(stage: string): string {
  switch (stage) {
    case "collect_stage1":
      return "正在采集代码提交与本地记录…";
    case "collect_stage2":
      return "正在采集 Agent 会话与扩展源…";
    case "filter":
      return "正在去噪与过滤非工作内容…";
    case "bundle":
      return "正在构建近 7 天原料包…";
    case "done":
      return "扫描完成";
    default:
      return "正在准备本地扫描…";
  }
}

function inferLlmMode(candidate: OnboardingLlmCandidate): LlmMode {
  if (candidate.provider === "local_cli") return "local_cli";
  if (candidate.id.startsWith("env:")) return "api_key";
  if (
    candidate.id.includes("ollama") ||
    candidate.base_url.includes("127.0.0.1") ||
    candidate.base_url.includes("localhost")
  ) {
    return "local_endpoint";
  }
  return "api_key";
}

function buildFallbackMemorySnippet(project: string): string {
  const safeProject = project.trim() || "your-project";
  return [
    `<tacit-memory project="${safeProject}">`,
    "[INVARIANT] 确认第一条工程约束后，新会话启动时会在此自动注入",
    "[DEAD_END] 确认踩坑记录后，Agent 会提前规避已知死路",
    "</tacit-memory>",
  ].join("\n");
}

function formatImportSummary(summary: OnboardingCompleteResponse["scan_summary"] | null): string {
  if (!summary) return "欢迎进入 Tacit 工作台";
  const days = summary.days_with_data.length;
  return `已导入 ${days} 天 · ${summary.clean_events} 条记录`;
}

function extractProjectName(rawPath: string): string {
  const trimmed = rawPath.replace(/[\\/]+$/, "");
  const parts = trimmed.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || trimmed;
}

export function WelcomeFlow({
  initialStep,
  onCompleted,
  onEnterDemo,
}: WelcomeFlowProps) {
  const { route, navigate, updateQuery } = useRouter();
  const { showToast } = useToast();
  const demoMode = isDemoMode();

  const urlStep = route.name === "welcome" ? parseStepParam(route.step) : undefined;
  const [step, setStep] = useState<number>(() => urlStep ?? clampStep(initialStep));
  const [maxVisited, setMaxVisited] = useState<number>(() => urlStep ?? clampStep(initialStep));

  // Step 2: detection state
  const [detectData, setDetectData] = useState<OnboardingDetectResponse | null>(null);
  const [detectLoading, setDetectLoading] = useState(false);
  const [detectError, setDetectError] = useState<string | null>(null);
  const detectedOnceRef = useRef(false);
  const initializedFromDetectRef = useRef(false);

  const [selectedWorkspaces, setSelectedWorkspaces] = useState<string[]>([]);
  const [customWorkspace, setCustomWorkspace] = useState("");
  const [gitName, setGitName] = useState("");
  const [gitEmail, setGitEmail] = useState("");
  const [selectedCollectors, setSelectedCollectors] = useState<string[]>(["git"]);
  const [selectedTemplates, setSelectedTemplates] = useState<string[]>([]);

  // Step 3: compile mode state
  const [llmMode, setLlmMode] = useState<LlmMode>("skip");
  const [cliCommand, setCliCommand] = useState("claude");
  const [localBaseUrl, setLocalBaseUrl] = useState("http://127.0.0.1:11434/v1");
  const [localModel, setLocalModel] = useState("qwen2.5:14b");
  const [apiProvider, setApiProvider] = useState<ApiProvider>("openai_compatible");
  const [apiBaseUrl, setApiBaseUrl] = useState("https://api.openai.com/v1");
  const [apiModel, setApiModel] = useState("gpt-4o-mini");
  const [apiKey, setApiKey] = useState("");
  const [selectedEnvId, setSelectedEnvId] = useState<string>("");

  // Step 4: import state
  const [importing, setImporting] = useState(false);
  const [scanPct, setScanPct] = useState(0);
  const [scanStage, setScanStage] = useState("");
  const [importError, setImportError] = useState<string | null>(null);
  const [completeResult, setCompleteResult] = useState<OnboardingCompleteResponse | null>(null);

  // Step 5: hook preview & install state
  const [previewProject, setPreviewProject] = useState("");
  const [hookPreview, setHookPreview] = useState<HookPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [hookAgent, setHookAgent] = useState<HookAgentChoice>("all");
  const [installingHook, setInstallingHook] = useState(false);
  const [hookInstalled, setHookInstalled] = useState(false);
  const [hookError, setHookError] = useState<string | null>(null);

  const previewAutoFetchedRef = useRef(false);

  // Sync step when URL ?step= changes externally (e.g. browser back/forward)
  useEffect(() => {
    if (route.name === "welcome" && urlStep !== undefined && urlStep !== step) {
      setStep(urlStep);
      setMaxVisited((prev) => Math.max(prev, urlStep));
    }
  }, [route.name, urlStep, step]);

  const goToStep = useCallback(
    (target: number) => {
      const next = clampStep(target);
      setStep(next);
      setMaxVisited((prev) => Math.max(prev, next));
      if (route.name === "welcome") {
        updateQuery({ step: String(next) }, { replace: true });
      }
    },
    [route.name, updateQuery],
  );

  // WCAG 2.1.4-safe modified shortcuts (no bare single-key interference)
  useShortcut("global", "alt+arrowright", () => {
    if (step < TOTAL_STEPS) goToStep(step + 1);
  });
  useShortcut("global", "alt+arrowleft", () => {
    if (step > 1) goToStep(step - 1);
  });

  const runDetect = useCallback(async () => {
    setDetectLoading(true);
    setDetectError(null);
    try {
      const res = await api.onboarding.detect();
      setDetectData(res);
      if (!initializedFromDetectRef.current) {
        initializedFromDetectRef.current = true;
        const recWs = res.workspace_candidates.filter((w) => w.recommended).map((w) => w.path);
        setSelectedWorkspaces(
          recWs.length > 0 ? recWs : res.workspace_candidates.slice(0, 1).map((w) => w.path),
        );
        setGitName(res.git_identity?.name || "");
        setGitEmail(res.git_identity?.email || "");

        const recCollectors = res.detected_tools
          .filter((tool) => tool.kind === "builtin" && tool.recommended)
          .map((tool) => tool.id);
        setSelectedCollectors(recCollectors.length > 0 ? recCollectors : ["git"]);

        const recTemplates = res.detected_tools
          .filter((tool) => tool.kind === "plugin_template" && tool.recommended && tool.template_id)
          .map((tool) => tool.template_id);
        setSelectedTemplates(recTemplates);

        const preferredLlm =
          res.llm_candidates.find((c) => c.id === res.recommended_llm_id && c.ready) ||
          res.llm_candidates.find((c) => c.ready);
        if (preferredLlm) {
          const mode = inferLlmMode(preferredLlm);
          setLlmMode(mode);
          if (mode === "local_cli") {
            setCliCommand(preferredLlm.local_cli_command || "claude");
          } else if (mode === "local_endpoint") {
            if (preferredLlm.base_url) setLocalBaseUrl(preferredLlm.base_url);
            if (preferredLlm.model_folio) setLocalModel(preferredLlm.model_folio);
          } else if (mode === "api_key") {
            if (
              preferredLlm.provider === "openai_compatible" ||
              preferredLlm.provider === "gemini_native" ||
              preferredLlm.provider === "anthropic_native"
            ) {
              setApiProvider(preferredLlm.provider);
            }
            if (preferredLlm.base_url) setApiBaseUrl(preferredLlm.base_url);
            if (preferredLlm.model_folio) setApiModel(preferredLlm.model_folio);
            if (preferredLlm.id.startsWith("env:")) setSelectedEnvId(preferredLlm.id);
          }
        }
      }
    } catch (err) {
      setDetectError(err instanceof Error ? err.message : "环境探测失败");
    } finally {
      setDetectLoading(false);
    }
  }, []);

  useEffect(() => {
    if (step >= 2 && !detectedOnceRef.current) {
      detectedOnceRef.current = true;
      void runDetect();
    }
  }, [step, runDetect]);

  const cliCandidates = useMemo(
    () => (detectData?.llm_candidates || []).filter((c) => c.provider === "local_cli"),
    [detectData],
  );
  const localHttpCandidates = useMemo(
    () =>
      (detectData?.llm_candidates || []).filter(
        (c) =>
          c.provider !== "local_cli" &&
          !c.id.startsWith("env:") &&
          (c.id.includes("ollama") ||
            c.base_url.includes("127.0.0.1") ||
            c.base_url.includes("localhost")),
      ),
    [detectData],
  );
  const envCandidates = useMemo(
    () => (detectData?.llm_candidates || []).filter((c) => c.id.startsWith("env:")),
    [detectData],
  );

  // Build concise status chips for claude / codex / gemini / ollama
  const toolChips = useMemo(() => {
    const tools = detectData?.detected_tools || [];
    const llms = detectData?.llm_candidates || [];
    return FALLBACK_CLI_TOOLS.map((key) => {
      const toolHit = tools.find((item) => item.id.toLowerCase().includes(key));
      const llmHit = llms.find(
        (item) =>
          item.id.toLowerCase().includes(key) ||
          (item.local_cli_command || "").toLowerCase().includes(key) ||
          item.label.toLowerCase().includes(key),
      );
      return {
        key,
        detected: Boolean(toolHit?.detected || llmHit?.ready),
      };
    });
  }, [detectData]);

  const handleEnterDemo = () => {
    if (onEnterDemo) {
      onEnterDemo();
      return;
    }
    setDemoMode(true);
    savePrefs({ demo: true });
    clearResourceCache();
    navigate("/today");
  };

  const toggleItem = (list: string[], value: string, setter: (next: string[]) => void) => {
    if (list.includes(value)) {
      setter(list.filter((item) => item !== value));
    } else {
      setter([...list, value]);
    }
  };

  const handleAddWorkspace = () => {
    const trimmed = customWorkspace.trim();
    if (!trimmed) return;
    if (!selectedWorkspaces.includes(trimmed)) {
      setSelectedWorkspaces((prev) => [...prev, trimmed]);
    }
    setCustomWorkspace("");
  };

  const workspaceOptions = useMemo(() => {
    const seen = new Set<string>();
    const merged: { path: string; repoCount?: number; samples?: string[] }[] = [];
    for (const ws of detectData?.workspace_candidates || []) {
      seen.add(ws.path);
      merged.push({ path: ws.path, repoCount: ws.repo_count, samples: ws.sample_repos });
    }
    for (const path of selectedWorkspaces) {
      if (!seen.has(path)) {
        merged.push({ path });
      }
    }
    return merged;
  }, [detectData, selectedWorkspaces]);

  const buildGatewayPayload = () => {
    if (llmMode === "skip") return null;
    if (llmMode === "local_cli") {
      const cmd = cliCommand.trim() || "claude";
      return {
        provider: "local_cli",
        local_cli_command: cmd,
        model_folio: `cli:${cmd}`,
        base_url: "",
      };
    }
    if (llmMode === "local_endpoint") {
      return {
        provider: "openai_compatible",
        base_url: localBaseUrl.trim() || "http://127.0.0.1:11434/v1",
        model_folio: localModel.trim() || "qwen2.5:14b",
        api_key: "",
      };
    }
    return {
      provider: apiProvider,
      base_url: apiBaseUrl.trim(),
      model_folio: apiModel.trim(),
      api_key: selectedEnvId && !apiKey.trim() ? undefined : apiKey.trim(),
      keep_existing: Boolean(selectedEnvId && !apiKey.trim()),
    };
  };

  const llmModeSummary = useMemo(() => {
    if (llmMode === "skip") return "稍后配置（离线）";
    if (llmMode === "local_cli") return `本地 CLI · ${cliCommand.trim() || "claude"}`;
    if (llmMode === "local_endpoint") return `本地接口 · ${localModel.trim() || "ollama"}`;
    return `API · ${apiModel.trim() || apiProvider}`;
  }, [llmMode, cliCommand, localModel, apiModel, apiProvider]);

  const handleImport = useCallback(async () => {
    if (demoMode) return;
    setImporting(true);
    setImportError(null);
    setScanPct(8);
    setScanStage("collect_stage1");

    const unsubscribe = subscribeSse((msg) => {
      if (msg.event !== "scan.progress") return;
      const pct = Number(msg.data?.pct);
      const stage = typeof msg.data?.stage === "string" ? msg.data.stage : "";
      if (!Number.isNaN(pct)) {
        setScanPct((prev) => Math.max(prev, Math.min(100, Math.round(pct))));
      }
      if (stage) setScanStage(stage);
    });

    try {
      const res = await api.onboarding.complete({
        workspace_parents: selectedWorkspaces,
        git_author_name: gitName.trim() || null,
        git_author_email: gitEmail.trim() || null,
        enabled_collectors: selectedCollectors,
        install_plugin_templates: selectedTemplates,
        skip_llm: llmMode === "skip",
        gateway: buildGatewayPayload(),
        scan_days: 7,
      });
      setCompleteResult(res);
      setScanPct(100);
      setScanStage("done");
      const firstRoot = res.settings?.project_roots?.[0] || selectedWorkspaces[0] || "";
      if (firstRoot) setPreviewProject(extractProjectName(firstRoot));
      invalidateTags(["state", "substrate", "settings", "hooks", "folios"]);
      showToast(formatImportSummary(res.scan_summary), { tone: "ok" });
    } catch (err) {
      setImportError(err instanceof Error ? err.message : "导入失败，请检查目录权限后重试");
    } finally {
      unsubscribe();
      setImporting(false);
    }
  }, [
    demoMode,
    selectedWorkspaces,
    gitName,
    gitEmail,
    selectedCollectors,
    selectedTemplates,
    llmMode,
    cliCommand,
    localBaseUrl,
    localModel,
    apiProvider,
    apiBaseUrl,
    apiModel,
    apiKey,
    selectedEnvId,
    showToast,
  ]);

  const fetchHookPreview = useCallback(async (projectOverride?: string) => {
    setPreviewLoading(true);
    setPreviewError(null);
    const targetProject = projectOverride !== undefined ? projectOverride : previewProject;
    try {
      const res = await api.hooks.preview({
        event: "session-start",
        project: targetProject.trim(),
      });
      setHookPreview(res);
    } catch (err) {
      setPreviewError(err instanceof Error ? err.message : "预览生成失败");
    } finally {
      setPreviewLoading(false);
    }
  }, [previewProject]);

  useEffect(() => {
    if (step !== 5 || previewAutoFetchedRef.current) return;
    previewAutoFetchedRef.current = true;
    const defaultProj =
      previewProject ||
      extractProjectName(completeResult?.settings?.project_roots?.[0] || selectedWorkspaces[0] || "");
    if (defaultProj && !previewProject) setPreviewProject(defaultProj);
    void fetchHookPreview(defaultProj);
  }, [step, previewProject, completeResult, selectedWorkspaces, fetchHookPreview]);

  const finishAndNavigate = useCallback(
    (hookJustInstalled: boolean) => {
      const summary = formatImportSummary(completeResult?.scan_summary || null);
      const message = hookJustInstalled ? `${t("settings.agents.hooksInstalledToast")} · ${summary}` : summary;
      showToast(message, { tone: "ok" });
      if (onCompleted) {
        onCompleted();
      } else {
        navigate("/today");
      }
    },
    [completeResult, showToast, onCompleted, navigate],
  );

  const handleInstallHook = async () => {
    if (demoMode) return;
    setInstallingHook(true);
    setHookError(null);
    try {
      await api.hooks.install({ agent: hookAgent, events: ["session-start", "prompt"] });
      setHookInstalled(true);
      invalidateTags(["hooks", "state"]);
      finishAndNavigate(true);
    } catch (err) {
      setHookError(err instanceof Error ? err.message : "安装失败，请稍后在设置中重试");
    } finally {
      setInstallingHook(false);
    }
  };

  const verbatimPreview = hookPreview?.context?.trim()
    ? hookPreview.context
    : buildFallbackMemorySnippet(previewProject);

  const handleCopyPreview = async () => {
    try {
      await navigator.clipboard.writeText(verbatimPreview);
      showToast(t("common.copied"), { tone: "ok" });
    } catch {
      showToast(t("common.copyFailed"), { tone: "danger" });
    }
  };

  const renderHeader = () => (
    <header className="wl-head">
      <div className="wl-brand">
        <span>{t("common.appName")}</span>
        {demoMode && <Badge variant="warn" size="sm">{t("demo.shortLabel")}</Badge>}
      </div>
      <div className="wl-progress-nav" aria-label="引导进度">
        <div className="wl-dots" role="tablist" aria-label="设置步骤">
          {Array.from({ length: TOTAL_STEPS }, (_, idx) => {
            const num = idx + 1;
            const active = num === step;
            const done = num < step;
            const reachable = num <= maxVisited;
            return (
              <button
                key={num}
                type="button"
                role="tab"
                aria-selected={active}
                aria-label={t("welcome.stepOf", { current: num, total: TOTAL_STEPS })}
                className={clsx("wl-dot", active && "is-active", done && "is-done")}
                disabled={!reachable}
                onClick={() => goToStep(num)}
              />
            );
          })}
        </div>
        <span className="wl-step-counter">
          {t("welcome.stepOf", { current: step, total: TOTAL_STEPS })}
        </span>
      </div>
    </header>
  );

  const renderStep1 = () => (
    <>
      <div className="wl-body">
        <span className="wl-kicker">Tacit · {t("common.version")}</span>
        <h1 className="wl-title wl-title--hero">Agent 时代个人工作的可信记忆层</h1>
        <p className="wl-lead">{t("welcome.step1.desc")}</p>
        <ul className="wl-points">
          <li className="wl-point">
            <span className="wl-point__icon" aria-hidden="true"><ShieldCheck size={16} /></span>
            <span>{t("welcome.step1.point1")}</span>
          </li>
          <li className="wl-point">
            <span className="wl-point__icon" aria-hidden="true"><Sparkles size={16} /></span>
            <span>{t("welcome.step1.point2")}</span>
          </li>
          <li className="wl-point">
            <span className="wl-point__icon" aria-hidden="true"><GitCommitHorizontal size={16} /></span>
            <span>{t("welcome.step1.point3")}</span>
          </li>
        </ul>
      </div>
      <footer className="wl-foot">
        <span />
        <div className="wl-foot__actions">
          <Button variant="secondary" onClick={handleEnterDemo}>先看示例</Button>
          <Button variant="primary" icon={<ArrowRight size={15} />} onClick={() => goToStep(2)}>
            开始设置
          </Button>
        </div>
      </footer>
    </>
  );

  const renderStep2 = () => (
    <>
      <div className="wl-body">
        <div>
          <span className="wl-kicker">步骤 02</span>
          <h1 className="wl-title">环境探测</h1>
        </div>
        {detectLoading ? (
          <Skeleton lines={5} delayMs={0} label={t("common.loading")} />
        ) : detectError ? (
          <ErrorState message={detectError} onRetry={() => void runDetect()} retryLabel={t("common.retry")} />
        ) : (
          <>
            <section className="wl-section">
              <div className="wl-preview-head">
                <h2 className="wl-section__title">{t("welcome.step2.workspacesLabel")}</h2>
                <Button variant="ghost" size="sm" icon={<RefreshCw size={13} />} onClick={() => void runDetect()}>
                  {t("common.refresh")}
                </Button>
              </div>
              {workspaceOptions.length === 0 ? (
                <p className="ui-field-hint">{t("welcome.step2.emptyWorkspaces")}</p>
              ) : (
                <div className="wl-list">
                  {workspaceOptions.map((ws) => (
                    <div key={ws.path} className="wl-item">
                      <Checkbox
                        checked={selectedWorkspaces.includes(ws.path)}
                        onChange={() => toggleItem(selectedWorkspaces, ws.path, setSelectedWorkspaces)}
                        label={<span className="mono">{ws.path}</span>}
                        description={
                          ws.samples && ws.samples.length > 0
                            ? `${ws.samples.join("、")}`
                            : undefined
                        }
                      />
                      {ws.repoCount !== undefined && (
                        <Badge variant="neutral" size="sm">{ws.repoCount} 个仓库</Badge>
                      )}
                    </div>
                  ))}
                </div>
              )}
              <div className="wl-inline-add">
                <Input
                  label="补充目录"
                  placeholder="~/Projects"
                  mono
                  value={customWorkspace}
                  onChange={(e) => setCustomWorkspace(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      handleAddWorkspace();
                    }
                  }}
                />
                <Button variant="secondary" onClick={handleAddWorkspace}>{t("common.add")}</Button>
              </div>
            </section>

            <section className="wl-section">
              <h2 className="wl-section__title">Git 身份</h2>
              <div className="wl-grid-2">
                <Input
                  label={t("welcome.step2.gitNameLabel")}
                  value={gitName}
                  onChange={(e) => setGitName(e.target.value)}
                  placeholder="Your Name"
                />
                <Input
                  label={t("welcome.step2.gitEmailLabel")}
                  value={gitEmail}
                  onChange={(e) => setGitEmail(e.target.value)}
                  placeholder="you@example.com"
                  mono
                />
              </div>
            </section>

            <section className="wl-section">
              <h2 className="wl-section__title">已探测工具与采集器</h2>
              <div className="wl-chips">
                {toolChips.map((chip) => (
                  <Badge key={chip.key} variant={chip.detected ? "ok" : "neutral"} dot>
                    {chip.key} · {chip.detected ? t("welcome.step3.detected") : t("welcome.step3.notDetected")}
                  </Badge>
                ))}
              </div>
              <div className="wl-list">
                {(detectData?.detected_tools || []).map((tool) => {
                  const isPlugin = tool.kind === "plugin_template" && Boolean(tool.template_id);
                  const checked = isPlugin
                    ? selectedTemplates.includes(tool.template_id)
                    : selectedCollectors.includes(tool.id);
                  return (
                    <div key={tool.id} className="wl-item">
                      <Checkbox
                        checked={checked}
                        onChange={() =>
                          isPlugin
                            ? toggleItem(selectedTemplates, tool.template_id, setSelectedTemplates)
                            : toggleItem(selectedCollectors, tool.id, setSelectedCollectors)
                        }
                        label={tool.label}
                        description={tool.detail}
                      />
                      <div className="wl-item__meta">
                        <Badge variant={tool.detected ? "ok" : "neutral"} size="sm">
                          {tool.detected ? t("welcome.step3.detected") : t("welcome.step3.notDetected")}
                        </Badge>
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          </>
        )}
      </div>
      <footer className="wl-foot">
        <Button variant="ghost" icon={<ArrowLeft size={15} />} onClick={() => goToStep(1)}>
          {t("common.prev")}
        </Button>
        <div className="wl-foot__actions">
          <Button variant="primary" icon={<ArrowRight size={15} />} onClick={() => goToStep(3)}>
            {t("common.next")}
          </Button>
        </div>
      </footer>
    </>
  );

  const renderStep3 = () => (
    <>
      <div className="wl-body">
        <div>
          <span className="wl-kicker">步骤 03</span>
          <h1 className="wl-title">编译方式</h1>
          <p className="wl-lead">选择用于整理每日卡片的模型来源，也可先跳过并使用离线整理。</p>
        </div>

        <div className="wl-grid-2" role="radiogroup" aria-label="编译方式">
          <button
            type="button"
            role="radio"
            aria-checked={llmMode === "local_cli"}
            className={clsx("wl-mode-card", llmMode === "local_cli" && "is-selected")}
            onClick={() => setLlmMode("local_cli")}
          >
            <span className="wl-mode-card__title"><Terminal size={15} />{t("settings.compile.providerLocalCli")}</span>
            <span className="wl-mode-card__desc">复用本机 claude / codex / gemini CLI</span>
          </button>

          <button
            type="button"
            role="radio"
            aria-checked={llmMode === "local_endpoint"}
            className={clsx("wl-mode-card", llmMode === "local_endpoint" && "is-selected")}
            onClick={() => setLlmMode("local_endpoint")}
          >
            <span className="wl-mode-card__title"><Server size={15} />Ollama / 本地接口</span>
            <span className="wl-mode-card__desc">连接本地 OpenAI 兼容服务</span>
          </button>

          <button
            type="button"
            role="radio"
            aria-checked={llmMode === "api_key"}
            className={clsx("wl-mode-card", llmMode === "api_key" && "is-selected")}
            onClick={() => setLlmMode("api_key")}
          >
            <span className="wl-mode-card__title"><KeyRound size={15} />API Key</span>
            <span className="wl-mode-card__desc">OpenAI 兼容、Gemini 或 Anthropic</span>
          </button>

          <button
            type="button"
            role="radio"
            aria-checked={llmMode === "skip"}
            className={clsx("wl-mode-card", llmMode === "skip" && "is-selected")}
            onClick={() => setLlmMode("skip")}
          >
            <span className="wl-mode-card__title"><SkipForward size={15} />稍后再说</span>
            <span className="wl-mode-card__desc">先导入原料，随时在设置中配置</span>
          </button>
        </div>

        {llmMode === "local_cli" && (
          <div className="wl-panel">
            {cliCandidates.length > 0 && (
              <div className="wl-chips">
                {cliCandidates.map((cand) => (
                  <Button
                    key={cand.id}
                    size="sm"
                    variant={cliCommand === cand.local_cli_command ? "primary" : "secondary"}
                    onClick={() => setCliCommand(cand.local_cli_command || "claude")}
                  >
                    {cand.label} · {cand.ready ? t("welcome.step4.ready") : t("welcome.step3.notDetected")}
                  </Button>
                ))}
              </div>
            )}
            <Input
              label={t("settings.compile.cliCmdLabel")}
              value={cliCommand}
              onChange={(e) => setCliCommand(e.target.value)}
              placeholder="claude"
              mono
            />
          </div>
        )}

        {llmMode === "local_endpoint" && (
          <div className="wl-panel">
            {localHttpCandidates.length > 0 && (
              <div className="wl-chips">
                {localHttpCandidates.map((cand) => (
                  <Button
                    key={cand.id}
                    size="sm"
                    variant={localModel === cand.model_folio ? "primary" : "secondary"}
                    onClick={() => {
                      if (cand.base_url) setLocalBaseUrl(cand.base_url);
                      if (cand.model_folio) setLocalModel(cand.model_folio);
                    }}
                  >
                    {cand.label}
                  </Button>
                ))}
              </div>
            )}
            <div className="wl-grid-2">
              <Input
                label={t("settings.compile.baseUrlLabel")}
                value={localBaseUrl}
                onChange={(e) => setLocalBaseUrl(e.target.value)}
                mono
              />
              <Input
                label={t("settings.compile.modelLabel")}
                value={localModel}
                onChange={(e) => setLocalModel(e.target.value)}
                mono
              />
            </div>
          </div>
        )}

        {llmMode === "api_key" && (
          <div className="wl-panel">
            {envCandidates.length > 0 && (
              <div className="wl-chips">
                {envCandidates.map((cand) => (
                  <Button
                    key={cand.id}
                    size="sm"
                    variant={selectedEnvId === cand.id ? "primary" : "secondary"}
                    onClick={() => {
                      setSelectedEnvId(cand.id);
                      if (
                        cand.provider === "openai_compatible" ||
                        cand.provider === "gemini_native" ||
                        cand.provider === "anthropic_native"
                      ) {
                        setApiProvider(cand.provider);
                      }
                      if (cand.base_url) setApiBaseUrl(cand.base_url);
                      if (cand.model_folio) setApiModel(cand.model_folio);
                    }}
                  >
                    {cand.label}
                  </Button>
                ))}
              </div>
            )}
            <div className="wl-grid-2">
              <Select
                label="接口类型"
                value={apiProvider}
                onChange={(e) => setApiProvider(e.target.value as ApiProvider)}
                options={[
                  { value: "openai_compatible", label: t("settings.compile.providerOpenAi") },
                  { value: "gemini_native", label: t("settings.compile.providerGemini") },
                  { value: "anthropic_native", label: t("settings.compile.providerAnthropic") },
                ]}
              />
              <Input
                label={t("settings.compile.modelLabel")}
                value={apiModel}
                onChange={(e) => setApiModel(e.target.value)}
                mono
              />
            </div>
            <Input
              label={t("settings.compile.baseUrlLabel")}
              value={apiBaseUrl}
              onChange={(e) => setApiBaseUrl(e.target.value)}
              mono
            />
            <Input
              label={t("settings.compile.apiKeyLabel")}
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(e) => {
                setApiKey(e.target.value);
                if (e.target.value.trim()) setSelectedEnvId("");
              }}
              placeholder={selectedEnvId ? "已选择环境变量密钥（留空保留）" : "sk-..."}
              mono
            />
          </div>
        )}

        {llmMode === "skip" && (
          <div className="wl-panel">
            <span className="ui-field-hint">
              将先完成本地采集与记忆预览，不会调用任何外部模型。之后可随时在「设置 → 编译方式」中开启。
            </span>
          </div>
        )}
      </div>

      <footer className="wl-foot">
        <Button variant="ghost" icon={<ArrowLeft size={15} />} onClick={() => goToStep(2)}>
          {t("common.prev")}
        </Button>
        <div className="wl-foot__actions">
          <Button
            variant="ghost"
            onClick={() => {
              setLlmMode("skip");
              goToStep(4);
            }}
          >
            稍后再说
          </Button>
          <Button variant="primary" icon={<ArrowRight size={15} />} onClick={() => goToStep(4)}>
            {t("common.next")}
          </Button>
        </div>
      </footer>
    </>
  );

  const renderStep4 = () => {
    const summary = completeResult?.scan_summary;
    return (
      <>
        <div className="wl-body">
          <div>
            <span className="wl-kicker">步骤 04</span>
            <h1 className="wl-title">导入近 7 天</h1>
            <p className="wl-lead">保存设置并扫描最近 7 天的本地记录，构建可检索的原料包。</p>
          </div>

          <div className="wl-chips">
            <Badge variant="neutral" icon={<Cpu size={12} />}>{selectedWorkspaces.length} 个工作区</Badge>
            <Badge variant="neutral">{selectedCollectors.length + selectedTemplates.length} 个采集源</Badge>
            <Badge variant="info">{llmModeSummary}</Badge>
          </div>

          {demoMode && (
            <div className="wl-panel">
              <span className="ui-field-hint">示例模式下不会写入本地配置或触发扫描，可直接点击「下一步」预览 Agent 记忆注入。</span>
            </div>
          )}

          {(importing || completeResult) && (
            <div className="wl-progress" aria-live="polite">
              <div className="wl-progress__head">
                <span>
                  {importing
                    ? stageLabel(scanStage) || t("welcome.step5.scanning", { days: 7 })
                    : "导入已完成"}
                </span>
                <span className="mono">{scanPct}%</span>
              </div>
              <div
                className="wl-progress__track"
                role="progressbar"
                aria-valuenow={scanPct}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label="近 7 天扫描进度"
              >
                <div className="wl-progress__fill" style={{ width: `${scanPct}%` }} />
              </div>
            </div>
          )}

          {importError && <div className="wl-error" role="alert">{importError}</div>}

          {summary && (
            <>
              <div className="wl-grid-3">
                <div className="wl-stat">
                  <span className="wl-stat__value">{summary.days_with_data.length}</span>
                  <span className="wl-stat__label">导入天数</span>
                </div>
                <div className="wl-stat">
                  <span className="wl-stat__value">{summary.clean_events}</span>
                  <span className="wl-stat__label">有效记录</span>
                </div>
                <div className="wl-stat">
                  <span className="wl-stat__value">{summary.bundles_built}</span>
                  <span className="wl-stat__label">原料包</span>
                </div>
              </div>
              <p className="ui-field-hint">
                {t("welcome.step5.summary", {
                  bundles: summary.bundles_built,
                  events: summary.clean_events,
                })}
              </p>
              {summary.days_with_data.length > 0 && (
                <div className="wl-chips">
                  {summary.days_with_data.map((day) => (
                    <Badge key={day} variant="ok" size="sm" className="mono">{day}</Badge>
                  ))}
                </div>
              )}
            </>
          )}
        </div>

        <footer className="wl-foot">
          <Button
            variant="ghost"
            icon={<ArrowLeft size={15} />}
            disabled={importing}
            onClick={() => goToStep(3)}
          >
            {t("common.prev")}
          </Button>
          <div className="wl-foot__actions">
            {!completeResult && (
              <Button
                variant={demoMode ? "primary" : "ghost"}
                disabled={importing}
                onClick={() => goToStep(5)}
              >
                {demoMode ? t("common.next") : "稍后导入"}
              </Button>
            )}
            {completeResult ? (
              <Button
                variant="primary"
                icon={<ArrowRight size={15} />}
                onClick={() => goToStep(5)}
              >
                {t("common.next")}
              </Button>
            ) : (
              <Button
                variant="primary"
                icon={<Download size={15} />}
                loading={importing}
                disabled={demoMode || importing}
                title={demoMode ? DEMO_READONLY_TITLE : undefined}
                onClick={() => void handleImport()}
              >
                开始导入
              </Button>
            )}
          </div>
        </footer>
      </>
    );
  };

  const renderStep5 = () => (
    <>
      <div className="wl-body">
        <div>
          <span className="wl-kicker">步骤 05</span>
          <h1 className="wl-title">让 Agent 记住你的坑</h1>
          <p className="wl-lead">安装轻量 Hook 后，每次打开会话都会按项目注入你确认过的记忆约束。</p>
        </div>

        <div className="wl-inline-add">
          <Input
            label="预览项目（可选）"
            value={previewProject}
            onChange={(e) => setPreviewProject(e.target.value)}
            placeholder="例如：my-repo"
            mono
          />
          <Button
            variant="secondary"
            loading={previewLoading}
            icon={<RefreshCw size={14} />}
            onClick={() => void fetchHookPreview()}
          >
            {t("common.refresh")}
          </Button>
        </div>

        <section className="wl-section">
          <div className="wl-preview-head">
            <h2 className="wl-section__title">{t("settings.agents.previewTitle")}</h2>
            <div className="wl-item__meta">
              {hookPreview && (
                <Badge variant={hookPreview.matched ? "ok" : "neutral"} size="sm">
                  {hookPreview.matched ? "已命中记忆" : t("settings.agents.previewEmpty")}
                </Badge>
              )}
              <IconButton
                aria-label={t("settings.agents.copySnippet")}
                size="sm"
                onClick={() => void handleCopyPreview()}
              >
                <Copy size={14} />
              </IconButton>
            </div>
          </div>

          {previewLoading && !hookPreview ? (
            <Skeleton lines={4} delayMs={0} label={t("common.loading")} />
          ) : previewError ? (
            <div className="wl-error" role="alert">{previewError}</div>
          ) : (
            <pre className="wl-preview-box mono" aria-label="tacit-memory 注入预览">
              <code>{verbatimPreview}</code>
            </pre>
          )}
        </section>

        <section className="wl-section">
          <span className="wl-section__title">目标 Agent</span>
          <Segmented
            ariaLabel="目标 Agent"
            value={hookAgent}
            onChange={(val) => setHookAgent(val)}
            items={[
              { value: "all", label: "全部" },
              { value: "claude", label: "Claude Code" },
              { value: "codex", label: "Codex" },
            ]}
          />
          {hookInstalled && (
            <Badge variant="ok" icon={<CheckCircle2 size={12} />}>{t("common.installed")}</Badge>
          )}
        </section>

        {hookError && <div className="wl-error" role="alert">{hookError}</div>}
      </div>

      <footer className="wl-foot">
        <Button
          variant="ghost"
          icon={<ArrowLeft size={15} />}
          disabled={installingHook}
          onClick={() => goToStep(4)}
        >
          {t("common.prev")}
        </Button>
        <div className="wl-foot__actions">
          <Button
            variant="secondary"
            disabled={installingHook}
            onClick={() => finishAndNavigate(false)}
          >
            以后再说
          </Button>
          <Button
            variant="primary"
            loading={installingHook}
            disabled={demoMode || installingHook}
            title={demoMode ? DEMO_READONLY_TITLE : undefined}
            onClick={() => void handleInstallHook()}
          >
            {t("common.install")}
          </Button>
        </div>
      </footer>
    </>
  );

  return (
    <main className="wl-shell" aria-label={t("welcome.title")}>
      <section className="wl-card">
        {renderHeader()}
        {step === 1 && renderStep1()}
        {step === 2 && renderStep2()}
        {step === 3 && renderStep3()}
        {step === 4 && renderStep4()}
        {step === 5 && renderStep5()}
      </section>
    </main>
  );
}

export default WelcomeFlow;
