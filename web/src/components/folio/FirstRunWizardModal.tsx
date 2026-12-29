import React, { useCallback, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { folioApi } from "../../lib/folioApi";
import type {
  OnboardingCompletePayload,
  OnboardingCompleteResponse,
  OnboardingDetectResponse,
  OnboardingLlmCandidate,
  OnboardingToolCandidate,
  OnboardingWorkspaceCandidate,
} from "../../types/folio";

type ManualProvider = "openai_compatible" | "anthropic_native" | "gemini_native";

const MANUAL_PROVIDER_DEFAULTS: Record<ManualProvider, { label: string; baseUrl: string; model: string; placeholder: string }> = {
  openai_compatible: {
    label: "OpenAI 兼容（DeepSeek / OpenAI / 中转）",
    baseUrl: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    placeholder: "sk-...",
  },
  anthropic_native: {
    label: "Anthropic Claude 原生",
    baseUrl: "https://api.anthropic.com",
    model: "claude-sonnet-4-20250514",
    placeholder: "sk-ant-...",
  },
  gemini_native: {
    label: "Google Gemini 原生",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta",
    model: "gemini-2.5-flash",
    placeholder: "AIza...",
  },
};

const BASE_BUILTIN_COLLECTORS = ["inbox", "file_rules"];

function isLocalEndpoint(url: string): boolean {
  const trimmed = (url || "").trim();
  if (!trimmed) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost" || parsed.hostname === "::1";
  } catch {
    return false;
  }
}

function classifyLlmBadge(cand: OnboardingLlmCandidate): { text: string; tone: "cli" | "env" | "local" } {
  if (cand.provider === "local_cli" || cand.id.startsWith("cli:")) {
    return { text: "本机 CLI", tone: "cli" };
  }
  if (isLocalEndpoint(cand.base_url)) {
    return { text: "本地 Ollama · LM Studio", tone: "local" };
  }
  return { text: "环境变量密钥", tone: "env" };
}

export interface FirstRunWizardModalProps {
  open: boolean;
  onClose: () => void;
  onCompleted: (resp: OnboardingCompleteResponse) => Promise<void> | void;
  onToast: (msg: string, durationMs?: number) => void;
}

export const FirstRunWizardModal: React.FC<FirstRunWizardModalProps> = ({
  open,
  onClose,
  onCompleted,
  onToast,
}) => {
  const [detecting, setDetecting] = useState(false);
  const [detectErr, setDetectErr] = useState("");
  const [detected, setDetected] = useState<OnboardingDetectResponse | null>(null);

  // Block 1: Workspace directories + Git identity
  const [selectedDirs, setSelectedDirs] = useState<string[]>([]);
  const [customDirs, setCustomDirs] = useState<string[]>([]);
  const [newDirInput, setNewDirInput] = useState("");
  const [gitName, setGitName] = useState("");
  const [gitEmail, setGitEmail] = useState("");

  // Block 2: Tools
  const [selectedToolIds, setSelectedToolIds] = useState<string[]>([]);

  // Block 3: LLM choice ("manual" | "skip" | candidate.id)
  const [llmChoice, setLlmChoice] = useState<string>("skip");
  const [manualProvider, setManualProvider] = useState<ManualProvider>("openai_compatible");
  const [manualBaseUrl, setManualBaseUrl] = useState(MANUAL_PROVIDER_DEFAULTS.openai_compatible.baseUrl);
  const [manualModel, setManualModel] = useState(MANUAL_PROVIDER_DEFAULTS.openai_compatible.model);
  const [manualApiKey, setManualApiKey] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [submitErr, setSubmitErr] = useState("");

  const runDetect = useCallback(async () => {
    setDetecting(true);
    setDetectErr("");
    setSubmitErr("");
    try {
      const resp = await folioApi.detectOnboarding();
      setDetected(resp);

      const wsCandidates = resp.workspace_candidates || [];
      const defaultDirs = wsCandidates.filter((w) => w.recommended).map((w) => w.path);
      setSelectedDirs(defaultDirs);
      setCustomDirs([]);
      setNewDirInput("");

      setGitName(resp.git_identity?.name || "");
      setGitEmail(resp.git_identity?.email || "");

      const toolCandidates = resp.detected_tools || [];
      const defaultTools = toolCandidates
        .filter((t) => t.recommended || t.detected)
        .map((t) => t.id);
      setSelectedToolIds(defaultTools);

      const readyLlms = (resp.llm_candidates || []).filter((c) => c.ready);
      const rec = resp.recommended_llm_id;
      if (rec && rec !== "skip" && readyLlms.some((c) => c.id === rec)) {
        setLlmChoice(rec);
      } else if (readyLlms.length > 0) {
        setLlmChoice(readyLlms[0].id);
      } else {
        setLlmChoice("skip");
      }
    } catch (err) {
      setDetectErr(err instanceof Error ? err.message : String(err));
    } finally {
      setDetecting(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    void runDetect();
  }, [open, runDetect]);

  useEffect(() => {
    if (!open) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape" && !submitting) {
        ev.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, submitting, onClose]);

  const workspaceCandidates = useMemo<OnboardingWorkspaceCandidate[]>(
    () => detected?.workspace_candidates || [],
    [detected]
  );

  const detectedTools = useMemo<OnboardingToolCandidate[]>(
    () => detected?.detected_tools || [],
    [detected]
  );

  const readyLlmCandidates = useMemo<OnboardingLlmCandidate[]>(
    () => (detected?.llm_candidates || []).filter((c) => c.ready),
    [detected]
  );

  const toggleDir = useCallback((path: string) => {
    setSelectedDirs((prev) =>
      prev.includes(path) ? prev.filter((item) => item !== path) : [...prev, path]
    );
  }, []);

  const handleAddCustomDir = useCallback(() => {
    const val = newDirInput.trim();
    if (!val) return;
    setCustomDirs((prev) => (prev.includes(val) ? prev : [...prev, val]));
    setSelectedDirs((prev) => (prev.includes(val) ? prev : [...prev, val]));
    setNewDirInput("");
  }, [newDirInput]);

  const removeCustomDir = useCallback((path: string) => {
    setCustomDirs((prev) => prev.filter((item) => item !== path));
    setSelectedDirs((prev) => prev.filter((item) => item !== path));
  }, []);

  const toggleTool = useCallback((id: string) => {
    setSelectedToolIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]
    );
  }, []);

  const handleManualProviderChange = useCallback((next: ManualProvider) => {
    setManualProvider(next);
    setManualBaseUrl(MANUAL_PROVIDER_DEFAULTS[next].baseUrl);
    setManualModel(MANUAL_PROVIDER_DEFAULTS[next].model);
  }, []);

  const handleSubmit = useCallback(async () => {
    if (submitting) return;
    setSubmitErr("");

    const allDirs = [...new Set([...selectedDirs, ...customDirs].map((s) => s.trim()).filter(Boolean))];
    const pendingDir = newDirInput.trim();
    if (pendingDir && !allDirs.includes(pendingDir)) {
      allDirs.push(pendingDir);
    }

    const enabledCollectors = new Set<string>(BASE_BUILTIN_COLLECTORS);
    const installPluginTemplates: string[] = [];

    for (const tool of detectedTools) {
      if (!selectedToolIds.includes(tool.id)) continue;
      if (tool.kind === "plugin_template") {
        const tplId =
          tool.template_id ||
          (tool.id === "cursor" ? "cursor_sessions" : tool.id === "github_gh" ? "github_activity" : "");
        if (tplId && !installPluginTemplates.includes(tplId)) {
          installPluginTemplates.push(tplId);
        }
      } else {
        enabledCollectors.add(tool.id);
      }
    }
    if (installPluginTemplates.length > 0) {
      enabledCollectors.add("plugins");
    }

    let skipLlm = false;
    let gatewayPayload: OnboardingCompletePayload["gateway"] = null;

    if (llmChoice === "skip") {
      skipLlm = true;
    } else if (llmChoice === "manual") {
      const trimmedBase = manualBaseUrl.trim();
      const trimmedModel = manualModel.trim();
      const trimmedKey = manualApiKey.trim();
      const keylessLocal = manualProvider === "openai_compatible" && isLocalEndpoint(trimmedBase);
      if (!trimmedKey && !keylessLocal) {
        setSubmitErr("请先填写 API Key，或选择本机 CLI / 跳过模型先免费使用。");
        return;
      }
      gatewayPayload = {
        provider: manualProvider,
        base_url: trimmedBase,
        model_folio: trimmedModel,
        api_key: trimmedKey,
      };
    } else {
      const chosen = readyLlmCandidates.find((c) => c.id === llmChoice);
      if (!chosen) {
        skipLlm = true;
      } else if (chosen.provider === "local_cli") {
        gatewayPayload = {
          provider: "local_cli",
          base_url: "",
          model_folio: chosen.model_folio,
          local_cli_command: chosen.local_cli_command || chosen.id.replace(/^cli:/, ""),
          keep_existing: true,
        };
      } else if (isLocalEndpoint(chosen.base_url)) {
        gatewayPayload = {
          provider: chosen.provider,
          base_url: chosen.base_url,
          model_folio: chosen.model_folio,
          api_key: "",
        };
      } else {
        gatewayPayload = {
          provider: chosen.provider,
          base_url: chosen.base_url,
          model_folio: chosen.model_folio,
          keep_existing: true,
        };
      }
    }

    setSubmitting(true);
    try {
      const payload: OnboardingCompletePayload = {
        workspace_parents: allDirs,
        git_author_name: gitName.trim() || null,
        git_author_email: gitEmail.trim() || null,
        enabled_collectors: [...enabledCollectors],
        install_plugin_templates: installPluginTemplates,
        gateway: gatewayPayload,
        skip_llm: skipLlm,
        scan_days: 7,
      };
      const resp = await folioApi.completeOnboarding(payload);
      await onCompleted(resp);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setSubmitErr(msg);
      onToast(`启用失败：${msg}`);
    } finally {
      setSubmitting(false);
    }
  }, [
    submitting,
    selectedDirs,
    customDirs,
    newDirInput,
    detectedTools,
    selectedToolIds,
    llmChoice,
    manualBaseUrl,
    manualModel,
    manualApiKey,
    manualProvider,
    readyLlmCandidates,
    gitName,
    gitEmail,
    onCompleted,
    onToast,
  ]);

  if (!open) return null;

  return createPortal(
    <div
      className="wiz-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="欢迎使用 Tacit — 30 秒环境配置向导"
      onClick={() => {
        if (!submitting) onClose();
      }}
    >
      <div className="wiz-modal" onClick={(ev) => ev.stopPropagation()}>
        <header className="wiz-head">
          <div>
            <span className="wiz-eyebrow">FIRST-RUN WELCOME · 30 秒自动配置</span>
            <h2 className="wiz-title">让 Tacit 认识你的工作区</h2>
            <p className="wiz-sub">
              已自动探测本机代码目录、开发工具与可用大模型；确认后立即免费导入近 7 天真实工作流。
            </p>
          </div>
          <button
            type="button"
            className="close-x"
            aria-label="关闭向导"
            disabled={submitting}
            onClick={onClose}
          >
            ×
          </button>
        </header>

        <div className="wiz-body glass-scroll">
          {detecting ? (
            <div className="wiz-loading">
              <span className="wiz-spinner" />
              <span>正在探测你的代码目录、已装工具与可用模型…</span>
            </div>
          ) : detectErr ? (
            <div className="wiz-error-box">
              <span>{`环境探测失败：${detectErr}`}</span>
              <button type="button" className="glass-small-btn" onClick={() => void runDetect()}>
                重新探测
              </button>
            </div>
          ) : (
            <>
              {/* Block 1: Code Directories & Git Identity */}
              <section className="wiz-block">
                <div className="wiz-block-head">
                  <span className="wiz-step-num">①</span>
                  <div>
                    <h3 className="wiz-block-title">代码目录与 Git 身份</h3>
                    <p className="wiz-block-desc">
                      勾选你平时放代码的父目录，只扫描里面的 Git 与工程记录，随时可在设置里增删。
                    </p>
                  </div>
                </div>

                <div className="wiz-ws-list">
                  {workspaceCandidates.length === 0 ? (
                    <div className="wiz-muted-note">
                      暂未在常见位置发现代码目录，请在下方手动添加（例如 ~/Projects）。
                    </div>
                  ) : (
                    workspaceCandidates.map((ws) => {
                      const checked = selectedDirs.includes(ws.path);
                      return (
                        <label
                          key={ws.path}
                          className={`wiz-ws-card ${checked ? "checked" : ""}`}
                        >
                          <input
                            type="checkbox"
                            className="glass-todo-check"
                            checked={checked}
                            onChange={() => toggleDir(ws.path)}
                          />
                          <div className="wiz-ws-main">
                            <div className="wiz-ws-top">
                              <span className="wiz-ws-path">{ws.path}</span>
                              <span className={`wiz-badge ${ws.repo_count > 0 ? "ok" : ""}`}>
                                {ws.repo_count > 0 ? `${ws.repo_count} 个仓库` : "空目录"}
                              </span>
                            </div>
                            {ws.sample_repos.length > 0 && (
                              <div className="wiz-chips">
                                {ws.sample_repos.map((name) => (
                                  <span key={name} className="wiz-chip">
                                    {name}
                                  </span>
                                ))}
                              </div>
                            )}
                          </div>
                        </label>
                      );
                    })
                  )}

                  {customDirs.length > 0 && (
                    <div className="wiz-custom-dirs">
                      {customDirs.map((dir) => (
                        <span key={dir} className="wiz-custom-chip">
                          <span>{dir}</span>
                          <button
                            type="button"
                            aria-label={`移除目录 ${dir}`}
                            onClick={() => removeCustomDir(dir)}
                          >
                            ×
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                <div className="wiz-add-dir-row">
                  <input
                    type="text"
                    className="glass-input"
                    placeholder="输入其他代码目录路径，如 ~/Projects 或 ~/workspace"
                    value={newDirInput}
                    onChange={(ev) => setNewDirInput(ev.target.value)}
                    onKeyDown={(ev) => {
                      if (ev.key === "Enter") {
                        ev.preventDefault();
                        handleAddCustomDir();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="glass-small-btn"
                    disabled={!newDirInput.trim()}
                    onClick={handleAddCustomDir}
                  >
                    + 添加其他代码目录
                  </button>
                </div>

                <div className="wiz-git-row">
                  <label className="wiz-field">
                    <span>Git 姓名</span>
                    <input
                      type="text"
                      className="glass-input"
                      placeholder="用于只统计你自己的提交"
                      value={gitName}
                      onChange={(ev) => setGitName(ev.target.value)}
                    />
                  </label>
                  <label className="wiz-field">
                    <span>Git 邮箱</span>
                    <input
                      type="text"
                      className="glass-input"
                      placeholder="name@example.com"
                      value={gitEmail}
                      onChange={(ev) => setGitEmail(ev.target.value)}
                    />
                  </label>
                </div>
              </section>

              {/* Block 2: Detected Developer Tools */}
              <section className="wiz-block">
                <div className="wiz-block-head">
                  <span className="wiz-step-num">②</span>
                  <div>
                    <h3 className="wiz-block-title">已检测到的开发工具</h3>
                    <p className="wiz-block-desc">
                      勾选后自动开启采集；勾选 Cursor 或 GitHub gh 时，将自动安装对应的只读插件模板。
                    </p>
                  </div>
                </div>

                <div className="wiz-tools-grid">
                  {detectedTools.map((tool) => {
                    const checked = selectedToolIds.includes(tool.id);
                    const isPlugin = tool.kind === "plugin_template";
                    return (
                      <label
                        key={tool.id}
                        className={`wiz-tool-card ${checked ? "checked" : ""} ${tool.detected ? "" : "undetected"}`}
                      >
                        <input
                          type="checkbox"
                          className="glass-todo-check"
                          checked={checked}
                          onChange={() => toggleTool(tool.id)}
                        />
                        <div className="wiz-tool-main">
                          <div className="wiz-tool-top">
                            <span className="wiz-tool-name">{tool.label}</span>
                            {tool.detected ? (
                              <span className="wiz-badge ok">已检测到</span>
                            ) : (
                              <span className="wiz-badge muted">未检测到</span>
                            )}
                          </div>
                          <div className="wiz-tool-detail">
                            {tool.detail || (isPlugin ? "启用后自动安装只读插件模板" : "本地内置采集器")}
                          </div>
                          {isPlugin && (
                            <span className="wiz-plugin-note">
                              {`自动安装模板：${tool.template_id || (tool.id === "cursor" ? "cursor_sessions" : "github_activity")}`}
                            </span>
                          )}
                        </div>
                      </label>
                    );
                  })}
                </div>
              </section>

              {/* Block 3: LLM Driver */}
              <section className="wiz-block">
                <div className="wiz-block-head">
                  <span className="wiz-step-num">③</span>
                  <div>
                    <h3 className="wiz-block-title">大模型驱动（免找 Key 自动识别）</h3>
                    <p className="wiz-block-desc">
                      仅在点击「编译画册」或「结晶周报」时才会调用模型；平时抓取和看白盒工作台完全免费本地运行。
                    </p>
                  </div>
                </div>

                <div className="wiz-llm-list">
                  {readyLlmCandidates.map((cand) => {
                    const badge = classifyLlmBadge(cand);
                    const selected = llmChoice === cand.id;
                    return (
                      <label
                        key={cand.id}
                        className={`wiz-llm-card ${selected ? "selected" : ""}`}
                      >
                        <input
                          type="radio"
                          name="wiz-llm"
                          className="wiz-radio"
                          checked={selected}
                          onChange={() => setLlmChoice(cand.id)}
                        />
                        <div className="wiz-llm-main">
                          <div className="wiz-llm-top">
                            <span className="wiz-llm-name">{cand.label}</span>
                            <span className={`wiz-badge llm-${badge.tone}`}>{badge.text}</span>
                            {detected?.recommended_llm_id === cand.id && (
                              <span className="wiz-badge ok">推荐</span>
                            )}
                          </div>
                          <div className="wiz-llm-meta">
                            <span>{cand.source_note}</span>
                            {cand.model_folio && (
                              <span className="wiz-llm-model">{cand.model_folio}</span>
                            )}
                          </div>
                        </div>
                      </label>
                    );
                  })}

                  <label className={`wiz-llm-card ${llmChoice === "manual" ? "selected" : ""}`}>
                    <input
                      type="radio"
                      name="wiz-llm"
                      className="wiz-radio"
                      checked={llmChoice === "manual"}
                      onChange={() => setLlmChoice("manual")}
                    />
                    <div className="wiz-llm-main">
                      <div className="wiz-llm-top">
                        <span className="wiz-llm-name">手动填写 API Key</span>
                        <span className="wiz-badge muted">自定义网关</span>
                      </div>
                      <div className="wiz-llm-meta">
                        <span>支持 Anthropic Claude、Gemini、DeepSeek、OpenAI 及兼容中转接口</span>
                      </div>
                    </div>
                  </label>

                  {llmChoice === "manual" && (
                    <div className="wiz-manual-form">
                      <div className="wiz-manual-grid">
                        <label className="wiz-field">
                          <span>接口协议</span>
                          <select
                            className="glass-input"
                            value={manualProvider}
                            onChange={(ev) => handleManualProviderChange(ev.target.value as ManualProvider)}
                          >
                            {(Object.keys(MANUAL_PROVIDER_DEFAULTS) as ManualProvider[]).map((key) => (
                              <option key={key} value={key}>
                                {MANUAL_PROVIDER_DEFAULTS[key].label}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="wiz-field">
                          <span>模型名称</span>
                          <input
                            type="text"
                            className="glass-input"
                            value={manualModel}
                            onChange={(ev) => setManualModel(ev.target.value)}
                            placeholder="deepseek-chat"
                          />
                        </label>
                      </div>
                      <div className="wiz-manual-grid">
                        <label className="wiz-field">
                          <span>接口地址 Base URL</span>
                          <input
                            type="text"
                            className="glass-input"
                            value={manualBaseUrl}
                            onChange={(ev) => setManualBaseUrl(ev.target.value)}
                            placeholder="https://api.deepseek.com/v1"
                          />
                        </label>
                        <label className="wiz-field">
                          <span>API Key（仅存本机 0600 配置）</span>
                          <input
                            type="password"
                            className="glass-input"
                            value={manualApiKey}
                            onChange={(ev) => setManualApiKey(ev.target.value)}
                            placeholder={MANUAL_PROVIDER_DEFAULTS[manualProvider].placeholder}
                          />
                        </label>
                      </div>
                    </div>
                  )}

                  <label className={`wiz-llm-card ${llmChoice === "skip" ? "selected" : ""}`}>
                    <input
                      type="radio"
                      name="wiz-llm"
                      className="wiz-radio"
                      checked={llmChoice === "skip"}
                      onChange={() => setLlmChoice("skip")}
                    />
                    <div className="wiz-llm-main">
                      <div className="wiz-llm-top">
                        <span className="wiz-llm-name">先跳过模型，免费使用实时白盒工作台</span>
                        <span className="wiz-badge muted">零配置</span>
                      </div>
                      <div className="wiz-llm-meta">
                        <span>照常抓取待办、提交与对话记录；之后随时可在设置里一键开启 AI 编译。</span>
                      </div>
                    </div>
                  </label>
                </div>
              </section>
            </>
          )}
        </div>

        <footer className="wiz-foot">
          <div className="wiz-foot-left">
            {submitErr ? (
              <span className="wiz-err-text">{submitErr}</span>
            ) : (
              <span className="wiz-foot-hint">
                所有配置仅保存在本机，不会上传原始代码或密钥。
              </span>
            )}
          </div>
          <div className="wiz-foot-actions">
            <button
              type="button"
              className="glass-small-btn"
              disabled={submitting}
              onClick={onClose}
            >
              稍后再说
            </button>
            <button
              type="button"
              className="wiz-submit-btn"
              disabled={detecting || Boolean(detectErr) || submitting}
              onClick={() => void handleSubmit()}
            >
              {submitting ? "正在启用并导入近 7 天…" : "一键启用并导入近 7 天工作流"}
            </button>
          </div>
        </footer>
      </div>
    </div>,
    document.body
  );
};
