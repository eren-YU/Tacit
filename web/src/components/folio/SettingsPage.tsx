import React, { useEffect, useState } from "react";
import { folioApi } from "../../lib/folioApi";
import type {
  DoctorReport,
  EditorialStylePreset,
  FileRuleConfigItem,
  IncinerateResult,
  PluginDryRunResult,
  PluginScriptItem,
  SettingsPageProps,
  SettingsSectionId,
  TrackConfigItem,
} from "../../types/folio";
import { DEFAULT_TRACKS, TRACK_COLOR_PRESETS } from "../../types/folio";

const NAV_ITEMS: { id: SettingsSectionId; num: string; label: string; dot: string }[] = [
  { id: "gateway", num: "01", label: "大模型 API 与文风", dot: "var(--c-multi)" },
  { id: "sources", num: "02", label: "数据源、规则与插件", dot: "var(--c-harbor)" },
  { id: "tracks", num: "03", label: "分类标签自定义", dot: "var(--c-3d)" },
  { id: "automation", num: "04", label: "自动扫描与定时编译", dot: "var(--c-biz)" },
  { id: "privacy", num: "05", label: "隐私过滤与清理数据", dot: "var(--v22-danger)" },
];

const EDITORIAL_STYLE_OPTIONS: {
  id: EditorialStylePreset;
  label: string;
  desc: string;
}[] = [
  {
    id: "press",
    label: "精炼出版风（默认）",
    desc: "克制锐利，突出因果转折与最终结果",
  },
  {
    id: "concise",
    label: "极简要点直出",
    desc: "去掉背景铺垫，直接列结论与关键数据",
  },
  {
    id: "english",
    label: "英文技术日志 English",
    desc: "以简洁英文工程日志输出（保留完整英文标题）",
  },
];

const DEFAULT_ENABLED_COLLECTORS = [
  "git",
  "claude_code",
  "codex",
  "agy",
  "inbox",
  "file_rules",
  "plugins",
];

const CORE_COLLECTORS: { id: string; title: string; desc: string }[] = [
  { id: "git", title: "Git 提交", desc: "扫描活跃工程仓库里属于你的代码提交" },
  { id: "claude_code", title: "Claude Code", desc: "读取本地 Claude Code 会话与关键改动" },
  { id: "codex", title: "Codex", desc: "读取本地 Codex 对话与任务记录" },
  { id: "agy", title: "Antigravity", desc: "读取本地 Antigravity 会话日志" },
  { id: "inbox", title: "投递箱与随手记", desc: "收编投递箱文件、tacit log 与 HTTP 笔记" },
  { id: "file_rules", title: "文件通配符规则", desc: "按下方规则自动抓取报告与基准结果" },
  { id: "plugins", title: "本地脚本插件", desc: "运行 ~/.tacit/plugins/ 中已启用的脚本" },
];

const NICHE_COLLECTORS: { id: string; title: string; desc: string }[] = [
  { id: "deepseek_harness", title: "DeepSeek Harness (DSH)", desc: "读取本地 DSH 运行与会话日志" },
  { id: "zcode", title: "ZCode", desc: "读取本地 ZCode 会话记录" },
  { id: "feishu", title: "飞书", desc: "读取本地导出的飞书工作记录" },
  { id: "focus", title: "窗口焦点", desc: "读取本地应用活跃时长（可选）" },
  { id: "harbor", title: "Harbor", desc: "读取 Harbor 评测任务产物" },
  { id: "obsidian", title: "Obsidian 笔记库", desc: "仅在配置了库路径时抓取工作笔记" },
];

const DEFAULT_FILE_RULES: FileRuleConfigItem[] = [
  { id: "reports-json", label: "评测与验收 JSON", root: "", glob: "**/reports/*.json", tier: "A", enabled: true },
  { id: "reports-md", label: "技术与复盘报告 MD", root: "", glob: "**/reports/*.md", tier: "A", enabled: true },
  { id: "benchmarks", label: "基准压测结果", root: "", glob: "**/benchmark*.json", tier: "A", enabled: true },
  { id: "eval-result", label: "任务运行结果 result.json", root: "", glob: "**/result.json", tier: "A", enabled: true },
];

const PLUGIN_TEMPLATE_BUTTONS: { id: string; label: string }[] = [
  { id: "github_activity", label: "一键安装 GitHub PR/Issue 模板" },
  { id: "cursor_sessions", label: "一键安装 Cursor 会话模板" },
  { id: "custom_template", label: "一键安装通用自定义模板" },
];

const QUICK_INGEST_SNIPPETS: { id: string; label: string; desc: string; cmd: string }[] = [
  {
    id: "today",
    label: "查看今日待办与实时记录",
    desc: "在终端快速看交接棒、待办清单和今天已抓到的事件",
    cmd: "tacit today",
  },
  {
    id: "log",
    label: "命令行随手记一笔",
    desc: "直接写入今天的数据底座，重扫也不会丢失",
    cmd: `tacit log "完成了接口压测" -p api`,
  },
  {
    id: "curl",
    label: "HTTP 开放投递接口",
    desc: "供脚本、CI 或任何外部工具通过 POST 写入事件",
    cmd: `curl -X POST http://127.0.0.1:7420/api/v2/ingest -H "Content-Type: application/json" -d '{"text":"完成了接口压测","project":"api","tier":"A"}'`,
  },
];

const LOCAL_CLI_OPTIONS: {
  id: "claude" | "codex" | "gemini";
  label: string;
  desc: string;
}[] = [
  { id: "claude", label: "claude", desc: "调用本机已登录的 Claude Code CLI（只读）" },
  { id: "codex", label: "codex", desc: "调用本机已登录的 Codex CLI（只读沙箱）" },
  { id: "gemini", label: "gemini", desc: "调用本机已登录的 Gemini CLI（只读）" },
];

const GATEWAY_PRESETS = [
  {
    id: "local_cli",
    label: "本机 CLI 免 Key",
    provider: "local_cli",
    base_url: "",
    model_folio: "",
  },
  {
    id: "anthropic",
    label: "Anthropic Claude",
    provider: "anthropic_native",
    base_url: "https://api.anthropic.com",
    model_folio: "claude-sonnet-4-20250514",
  },
  {
    id: "ollama",
    label: "本地 Ollama (免 Key)",
    provider: "openai_compatible",
    base_url: "http://127.0.0.1:11434/v1",
    model_folio: "qwen2.5-coder:7b",
  },
  {
    id: "gemini",
    label: "Gemini 原生",
    provider: "gemini_native",
    base_url: "https://generativelanguage.googleapis.com",
    model_folio: "gemini-2.5-flash",
  },
  {
    id: "deepseek",
    label: "DeepSeek",
    provider: "openai_compatible",
    base_url: "https://api.deepseek.com/v1",
    model_folio: "deepseek-chat",
  },
  {
    id: "openai",
    label: "OpenAI 兼容网关",
    provider: "openai_compatible",
    base_url: "https://api.openai.com/v1",
    model_folio: "gpt-4.1-mini",
  },
] as const;

function isLocalKeylessBaseUrl(rawUrl: string): boolean {
  const trimmed = rawUrl.trim();
  if (!trimmed) return false;
  try {
    const parsed = new URL(trimmed);
    const host = parsed.hostname.toLowerCase();
    return host === "127.0.0.1" || host === "localhost" || host === "::1" || host === "[::1]";
  } catch {
    return false;
  }
}

interface TrackDraft extends TrackConfigItem {
  draftId: string;
  keywordsText: string;
}

interface FileRuleDraft extends FileRuleConfigItem {
  draftId: string;
}

function toTrackDrafts(items?: TrackConfigItem[]): TrackDraft[] {
  const src = items && items.length > 0 ? items : DEFAULT_TRACKS;
  return src.map((t, idx) => ({
    ...t,
    draftId: `${t.key || "TRACK"}-${idx}`,
    keywordsText: (t.keywords || []).join(", "),
  }));
}

function toFileRuleDrafts(items?: FileRuleConfigItem[]): FileRuleDraft[] {
  const src = Array.isArray(items) ? items : DEFAULT_FILE_RULES;
  return src.map((rule, idx) => ({
    id: rule.id || `rule-${idx + 1}`,
    label: rule.label || "",
    root: rule.root || "",
    glob: rule.glob || "",
    tier: rule.tier === "B" || rule.tier === "C" ? rule.tier : "A",
    enabled: rule.enabled !== false,
    draftId: `${rule.id || "rule"}-${idx}`,
  }));
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

async function copyText(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback below
    }
  }
  try {
    const el = document.createElement("textarea");
    el.value = text;
    el.setAttribute("readonly", "true");
    el.style.position = "fixed";
    el.style.opacity = "0";
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

function normalizeList(items: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of items) {
    const val = raw.trim();
    if (!val || seen.has(val)) continue;
    seen.add(val);
    out.push(val);
  }
  return out;
}

const ToggleRow: React.FC<{
  title: string;
  desc: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}> = ({ title, desc, checked, onChange }) => (
  <label className="v22-toggle-row">
    <div className="v22-toggle-copy">
      <div className="v22-toggle-title">{title}</div>
      <div className="v22-toggle-desc">{desc}</div>
    </div>
    <input
      type="checkbox"
      className="v22-switch-input"
      checked={checked}
      onChange={(e) => onChange(e.target.checked)}
    />
    <span className="v22-switch-track" aria-hidden="true" />
  </label>
);

const ChipListEditor: React.FC<{
  label: string;
  hint?: string;
  placeholder: string;
  values: string[];
  onChange: (next: string[]) => void;
}> = ({ label, hint, placeholder, values, onChange }) => {
  const [draft, setDraft] = useState("");
  const addItem = () => {
    const trimmed = draft.trim();
    if (!trimmed) return;
    if (!values.includes(trimmed)) {
      onChange([...values, trimmed]);
    }
    setDraft("");
  };
  return (
    <div className="v22-field-group">
      <span className="v22-label">{label}</span>
      <div className="v22-chip-input-row">
        <input
          type="text"
          className="v22-input mono"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={placeholder}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              addItem();
            }
          }}
        />
        <button type="button" className="v22-btn-sm" onClick={addItem}>
          + 添加
        </button>
      </div>
      {values.length > 0 ? (
        <div className="v22-chip-list">
          {values.map((val) => (
            <span key={val} className="v22-chip">
              <span>{val}</span>
              <button
                type="button"
                className="v22-chip-del"
                aria-label={`移除 ${val}`}
                onClick={() => onChange(values.filter((v) => v !== val))}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      ) : (
        <div className="v22-hint">暂未添加条目</div>
      )}
      {hint ? <div className="v22-hint">{hint}</div> : null}
    </div>
  );
};

export const SettingsPage: React.FC<SettingsPageProps> = ({
  open,
  initialSection = "gateway",
  state,
  theme,
  onToggleTheme,
  onClose,
  onStateChanged,
  onToast,
  onReopenOnboarding,
}) => {
  const [section, setSection] = useState<SettingsSectionId>(initialSection);
  const [busy, setBusy] = useState<string | null>(null);
  const [gatewayMsg, setGatewayMsg] = useState<{ kind: "ok" | "err" | "info"; text: string } | null>(null);

  // Section 1: Gateway & Editorial Style
  const [provider, setProvider] = useState("openai_compatible");
  const [baseUrl, setBaseUrl] = useState("");
  const [modelFolio, setModelFolio] = useState("");
  const [localCliCommand, setLocalCliCommand] = useState("codex");
  const [apiKeyDraft, setApiKeyDraft] = useState("");
  const [timeoutSec, setTimeoutSec] = useState(90);
  const [hasApiKey, setHasApiKey] = useState(false);
  const [keySource, setKeySource] = useState("");
  const [editorialStyle, setEditorialStyle] = useState<EditorialStylePreset>("press");
  const [customCompilePrompt, setCustomCompilePrompt] = useState("");

  // Section 2: Sources, Collector Switches, File Rules & Plugins
  const [workspaceParents, setWorkspaceParents] = useState<string[]>([]);
  const [projectRoots, setProjectRoots] = useState<string[]>([]);
  const [gitFilterEnabled, setGitFilterEnabled] = useState(true);
  const [gitEmails, setGitEmails] = useState<string[]>([]);
  const [gitNames, setGitNames] = useState<string[]>([]);
  const [enabledCollectors, setEnabledCollectors] = useState<string[]>(DEFAULT_ENABLED_COLLECTORS);
  const [fileRuleDrafts, setFileRuleDrafts] = useState<FileRuleDraft[]>(() => toFileRuleDrafts());
  const [disabledPlugins, setDisabledPlugins] = useState<string[]>([]);
  const [pluginsList, setPluginsList] = useState<PluginScriptItem[]>([]);
  const [pluginsDir, setPluginsDir] = useState("~/.tacit/plugins");
  const [pluginsLoading, setPluginsLoading] = useState(false);
  const [pluginMsg, setPluginMsg] = useState<{ kind: "ok" | "err" | "info"; text: string } | null>(null);
  const [pluginDryRuns, setPluginDryRuns] = useState<Record<string, PluginDryRunResult>>({});
  const [dryRunningId, setDryRunningId] = useState<string | null>(null);
  const [rulesMsg, setRulesMsg] = useState<{ kind: "ok" | "err" | "info"; text: string } | null>(null);
  const [copiedSnippetId, setCopiedSnippetId] = useState<string | null>(null);
  const [doctor, setDoctor] = useState<DoctorReport | null>(null);
  const [doctorLoading, setDoctorLoading] = useState(false);
  const [scanMsg, setScanMsg] = useState<{ kind: "ok" | "err" | "info"; text: string } | null>(null);

  // Section 3: Tracks
  const [trackDrafts, setTrackDrafts] = useState<TrackDraft[]>(() => toTrackDrafts());

  // Section 4: Automation
  const [autoScanEnabled, setAutoScanEnabled] = useState(true);
  const [autoScanInterval, setAutoScanInterval] = useState(30);
  const [autoCompileNightly, setAutoCompileNightly] = useState(false);
  const [autoCompileHour, setAutoCompileHour] = useState(21);
  const [timezone, setTimezone] = useState("Asia/Shanghai");

  // Section 5: Privacy & Incinerate
  const [collectionPaused, setCollectionPaused] = useState(false);
  const [excludeSelfRepo, setExcludeSelfRepo] = useState(true);
  const [silentFilterEnabled, setSilentFilterEnabled] = useState(true);
  const [silentKeywords, setSilentKeywords] = useState<string[]>([]);
  const [incStart, setIncStart] = useState("");
  const [incEnd, setIncEnd] = useState("");
  const [incAddExclusion, setIncAddExclusion] = useState(false);
  const [incConfirming, setIncConfirming] = useState(false);
  const [incResult, setIncResult] = useState<IncinerateResult | null>(null);
  const [incError, setIncError] = useState<string | null>(null);

  const applySettingsObject = (s: NonNullable<typeof state>["settings"] | undefined, gwFallback?: NonNullable<typeof state>["gateway"]) => {
    const gw = s?.gateway || gwFallback;
    if (gw) {
      setProvider(gw.provider || "openai_compatible");
      setBaseUrl(gw.base_url || "");
      setModelFolio(gw.model_folio || "");
      setLocalCliCommand((gw.local_cli_command || "codex").trim() || "codex");
      setTimeoutSec(gw.timeout_seconds ?? 90);
      setHasApiKey(Boolean(gw.has_api_key));
      setKeySource(gw.key_source || "");
      setApiKeyDraft("");
    }
    if (s) {
      setEditorialStyle(
        s.editorial_style === "concise" || s.editorial_style === "english" ? s.editorial_style : "press"
      );
      setCustomCompilePrompt(s.custom_compile_prompt || "");
      setWorkspaceParents(s.workspace_parents || []);
      setProjectRoots(s.project_roots || []);
      setGitFilterEnabled(Boolean(s.git_author_filter_enabled));
      setGitEmails(s.git_author_emails || []);
      setGitNames(s.git_author_names || []);
      setEnabledCollectors(
        Array.isArray(s.enabled_collectors) ? s.enabled_collectors : DEFAULT_ENABLED_COLLECTORS
      );
      setFileRuleDrafts(toFileRuleDrafts(s.file_rules));
      setDisabledPlugins(Array.isArray(s.disabled_plugins) ? s.disabled_plugins : []);
      if (s.plugins_dir) {
        setPluginsDir(s.plugins_dir);
      }
      setTrackDrafts(toTrackDrafts(s.tracks));
      setAutoScanEnabled(Boolean(s.auto_scan_enabled));
      setAutoScanInterval(Math.max(5, Math.min(360, Number(s.auto_scan_interval_minutes) || 30)));
      setAutoCompileNightly(Boolean(s.auto_compile_nightly));
      setAutoCompileHour(Math.max(0, Math.min(23, Number(s.auto_compile_hour) || 21)));
      setTimezone(s.timezone || "Asia/Shanghai");
      setCollectionPaused(Boolean(s.collection_paused));
      setExcludeSelfRepo(Boolean(s.exclude_self_repo));
      setSilentFilterEnabled(Boolean(s.silent_filter_enabled));
      setSilentKeywords(s.silent_filter_keywords || []);
    }
  };

  useEffect(() => {
    if (!open) return;
    setSection(initialSection || "gateway");
    setGatewayMsg(null);
    setScanMsg(null);
    setRulesMsg(null);
    setPluginMsg(null);
    setIncConfirming(false);
    setIncError(null);
    applySettingsObject(state?.settings, state?.gateway);

    let cancelled = false;
    folioApi
      .getSettings()
      .then((res) => {
        if (!cancelled && res.settings) {
          applySettingsObject(res.settings);
        }
      })
      .catch(() => {
        // Fallback to state?.settings already applied
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialSection]);

  const loadDoctor = async () => {
    setDoctorLoading(true);
    try {
      const report = await folioApi.getDoctor();
      setDoctor(report);
    } catch (err) {
      setDoctor(null);
      setScanMsg({ kind: "err", text: err instanceof Error ? err.message : "体检失败" });
    } finally {
      setDoctorLoading(false);
    }
  };

  const loadPlugins = async () => {
    setPluginsLoading(true);
    try {
      const res = await folioApi.getPlugins();
      setPluginsList(res.plugins || []);
      if (res.plugins_dir) {
        setPluginsDir(res.plugins_dir);
      }
    } catch (err) {
      setPluginMsg({
        kind: "err",
        text: err instanceof Error ? err.message : "加载本地脚本插件失败",
      });
    } finally {
      setPluginsLoading(false);
    }
  };

  useEffect(() => {
    if (open && section === "sources") {
      loadDoctor();
      loadPlugins();
    }
  }, [open, section]);

  const handleSaveGateway = async () => {
    setBusy("gateway-save");
    setGatewayMsg(null);
    try {
      const normalizedCli = (localCliCommand || "codex").trim() || "codex";
      const payload: {
        provider: string;
        base_url: string;
        model_folio: string;
        local_cli_command: string;
        timeout_seconds: number;
        api_key?: string;
        keep_existing?: boolean;
      } = {
        provider,
        base_url: baseUrl.trim(),
        model_folio: modelFolio.trim(),
        local_cli_command: normalizedCli,
        timeout_seconds: Math.max(10, Math.min(300, Number(timeoutSec) || 90)),
      };
      if (provider !== "local_cli" && apiKeyDraft.trim()) {
        payload.api_key = apiKeyDraft.trim();
      } else {
        payload.keep_existing = true;
      }
      const res = await folioApi.updateSettings({
        gateway: payload,
        editorial_style: editorialStyle,
        custom_compile_prompt: customCompilePrompt.trim(),
      });
      setLocalCliCommand((res.gateway.local_cli_command || normalizedCli).trim() || "codex");
      setHasApiKey(Boolean(res.gateway.has_api_key));
      setKeySource(res.gateway.key_source || "");
      setApiKeyDraft("");
      await onStateChanged();
      setGatewayMsg({ kind: "ok", text: "API 与汇报文风配置已保存。" });
      onToast("✓ 已保存 API 与汇报文风配置");
    } catch (err) {
      setGatewayMsg({ kind: "err", text: err instanceof Error ? err.message : "保存 API 配置失败" });
    } finally {
      setBusy(null);
    }
  };

  const handleTestGateway = async () => {
    setBusy("gateway-test");
    setGatewayMsg(null);
    try {
      const res = await folioApi.testGateway();
      setGatewayMsg({
        kind: res.ok ? "ok" : "err",
        text: `${res.ok ? "连通正常" : "连通失败"} · ${res.model} · ${res.latency_ms}ms${res.message ? `（${res.message}）` : ""}`,
      });
    } catch (err) {
      setGatewayMsg({ kind: "err", text: err instanceof Error ? err.message : "测试连通性失败" });
    } finally {
      setBusy(null);
    }
  };

  const handleSaveSources = async () => {
    setBusy("sources-save");
    setScanMsg(null);
    try {
      await folioApi.updateSettings({
        workspace_parents: normalizeList(workspaceParents),
        project_roots: normalizeList(projectRoots),
        git_author_filter_enabled: gitFilterEnabled,
        git_author_emails: normalizeList(gitEmails),
        git_author_names: normalizeList(gitNames),
      });
      await onStateChanged();
      await loadDoctor();
      setScanMsg({ kind: "ok", text: "目录与 Git 身份配置已保存并刷新体检。" });
      onToast("✓ 已保存目录与身份配置");
    } catch (err) {
      setScanMsg({ kind: "err", text: err instanceof Error ? err.message : "保存失败" });
    } finally {
      setBusy(null);
    }
  };

  const toggleCollector = (collectorId: string, checked: boolean) => {
    setEnabledCollectors((prev) => {
      const next = new Set(prev);
      if (checked) {
        next.add(collectorId);
      } else {
        next.delete(collectorId);
      }
      return Array.from(next);
    });
  };

  const handleSaveCollectorsAndRules = async () => {
    setBusy("rules-save");
    setRulesMsg(null);
    try {
      const cleanedRules: FileRuleConfigItem[] = fileRuleDrafts
        .map((r, idx) => ({
          id: (r.id || `rule-${idx + 1}`).trim().replace(/\s+/g, "-"),
          label: r.label.trim() || `自定义规则 ${idx + 1}`,
          root: r.root.trim(),
          glob: r.glob.trim(),
          tier: (r.tier === "B" || r.tier === "C" ? r.tier : "A") as "A" | "B" | "C",
          enabled: Boolean(r.enabled),
        }))
        .filter((r) => Boolean(r.glob));

      const res = await folioApi.updateSettings({
        enabled_collectors: normalizeList(enabledCollectors),
        file_rules: cleanedRules,
        disabled_plugins: normalizeList(disabledPlugins),
      });
      setEnabledCollectors(
        Array.isArray(res.settings.enabled_collectors)
          ? res.settings.enabled_collectors
          : normalizeList(enabledCollectors)
      );
      setFileRuleDrafts(
        toFileRuleDrafts(
          Array.isArray(res.settings.file_rules) ? res.settings.file_rules : cleanedRules
        )
      );
      if (Array.isArray(res.settings.disabled_plugins)) {
        setDisabledPlugins(res.settings.disabled_plugins);
      }
      await onStateChanged();
      await loadDoctor();
      setRulesMsg({ kind: "ok", text: "数据源开关与文件规则已保存。" });
      onToast("✓ 已保存数据源与规则配置");
    } catch (err) {
      setRulesMsg({ kind: "err", text: err instanceof Error ? err.message : "保存规则失败" });
    } finally {
      setBusy(null);
    }
  };

  const handleInstallTemplate = async (templateId: string, label: string) => {
    setBusy(`tpl-${templateId}`);
    setPluginMsg(null);
    try {
      await folioApi.installPluginTemplate(templateId);
      await loadPlugins();
      await onStateChanged();
      setPluginMsg({ kind: "ok", text: `已安装模板：${label}。可点击「试跑预览」立即检查输出。` });
      onToast(`✓ 已安装 ${label}`);
    } catch (err) {
      setPluginMsg({ kind: "err", text: err instanceof Error ? err.message : "安装模板失败" });
    } finally {
      setBusy(null);
    }
  };

  const handleTogglePlugin = async (pluginId: string, enabled: boolean) => {
    const prevDisabled = disabledPlugins;
    const nextSet = new Set(prevDisabled);
    if (enabled) {
      nextSet.delete(pluginId);
    } else {
      nextSet.add(pluginId);
    }
    const nextDisabled = Array.from(nextSet);
    setDisabledPlugins(nextDisabled);
    setPluginsList((prev) =>
      prev.map((p) => (p.id === pluginId ? { ...p, enabled } : p))
    );
    setBusy(`plugin-toggle-${pluginId}`);
    setPluginMsg(null);
    try {
      await folioApi.updateSettings({ disabled_plugins: nextDisabled });
      await onStateChanged();
      onToast(enabled ? `✓ 已启用插件 ${pluginId}` : `已停用插件 ${pluginId}`);
    } catch (err) {
      setDisabledPlugins(prevDisabled);
      setPluginsList((prev) =>
        prev.map((p) => (p.id === pluginId ? { ...p, enabled: !enabled } : p))
      );
      setPluginMsg({ kind: "err", text: err instanceof Error ? err.message : "切换插件状态失败" });
    } finally {
      setBusy(null);
    }
  };

  const handleDryRunPlugin = async (pluginId: string) => {
    setDryRunningId(pluginId);
    setPluginMsg(null);
    try {
      const result = await folioApi.dryRunPlugin(pluginId, 3);
      setPluginDryRuns((prev) => ({ ...prev, [pluginId]: result }));
      setPluginMsg({
        kind: result.ok ? "ok" : "err",
        text: `${pluginId} 试跑${result.ok ? "完成" : "异常"}：捕获 ${result.events_count} 条，耗时 ${result.elapsed_ms}ms`,
      });
    } catch (err) {
      setPluginMsg({ kind: "err", text: err instanceof Error ? err.message : "插件试跑失败" });
    } finally {
      setDryRunningId(null);
    }
  };

  const handleCopySnippet = async (id: string, cmd: string) => {
    const ok = await copyText(cmd);
    if (ok) {
      setCopiedSnippetId(id);
      onToast("✓ 命令已复制到剪贴板");
      window.setTimeout(() => {
        setCopiedSnippetId((curr) => (curr === id ? null : curr));
      }, 1600);
    } else {
      onToast("复制失败，请手动选中命令复制");
    }
  };

  const handleManualScan = async () => {
    setBusy("scan-now");
    setScanMsg({ kind: "info", text: "正在重新扫描最近 14 天本地记录包，请稍候…" });
    try {
      await folioApi.scanSubstrate(14, true);
      await onStateChanged();
      await loadDoctor();
      setScanMsg({ kind: "ok", text: "本地记录包扫描完成（免费，未调用大模型）。" });
      onToast("✓ 本地记录包已重新扫描");
    } catch (err) {
      setScanMsg({ kind: "err", text: err instanceof Error ? err.message : "扫描失败" });
    } finally {
      setBusy(null);
    }
  };

  const handleSaveTracks = async () => {
    setBusy("tracks-save");
    try {
      const cleaned: TrackConfigItem[] = trackDrafts
        .map((t) => {
          const code = (t.key || t.label || "CUSTOM")
            .trim()
            .toUpperCase()
            .replace(/[^A-Z0-9_]/g, "_");
          const keywords = normalizeList(t.keywordsText.split(/[,，]/));
          return {
            key: code || "CUSTOM",
            label: (t.label || code || "CUSTOM").trim().toUpperCase(),
            zh: t.zh.trim() || code || "自定义",
            color: t.color || "var(--c-eng)",
            soft: t.soft || "var(--c-eng-soft)",
            keywords,
          };
        })
        .filter((t) => Boolean(t.key));
      if (cleaned.length === 0) {
        onToast("请至少保留一个分类标签");
        return;
      }
      await folioApi.updateSettings({ tracks: cleaned });
      await onStateChanged();
      setTrackDrafts(toTrackDrafts(cleaned));
      onToast("✓ 已保存分类标签配置");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "保存分类标签失败");
    } finally {
      setBusy(null);
    }
  };

  const handleSaveAutomation = async () => {
    setBusy("auto-save");
    try {
      const clampedInterval = Math.max(5, Math.min(360, Number(autoScanInterval) || 30));
      setAutoScanInterval(clampedInterval);
      await folioApi.updateSettings({
        auto_scan_enabled: autoScanEnabled,
        auto_scan_interval_minutes: clampedInterval,
        auto_compile_nightly: autoCompileNightly,
        auto_compile_hour: autoCompileHour,
        timezone: timezone.trim() || "Asia/Shanghai",
      });
      await onStateChanged();
      onToast("✓ 已保存自动扫描与定时编译设置");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "保存自动任务设置失败");
    } finally {
      setBusy(null);
    }
  };

  const handleSavePrivacy = async () => {
    setBusy("privacy-save");
    try {
      await folioApi.updateSettings({
        collection_paused: collectionPaused,
        exclude_self_repo: excludeSelfRepo,
        silent_filter_enabled: silentFilterEnabled,
        silent_filter_keywords: normalizeList(silentKeywords),
      });
      await onStateChanged();
      onToast("✓ 已保存隐私过滤设置");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "保存隐私设置失败");
    } finally {
      setBusy(null);
    }
  };

  const handleIncinerate = async () => {
    if (!incStart || !incEnd) {
      setIncError("请先选择起止日期。");
      return;
    }
    if (incStart > incEnd) {
      setIncError("开始日期不能晚于结束日期。");
      return;
    }
    setBusy("incinerate");
    setIncError(null);
    setIncResult(null);
    try {
      const res = await folioApi.incinerateWindow({
        start_day: incStart,
        end_day: incEnd,
        add_exclusion: incAddExclusion,
        reason: "manual_ui_incinerate",
      });
      setIncResult(res);
      setIncConfirming(false);
      await onStateChanged();
      onToast("✓ 已彻底清理所选时段的本地记录");
    } catch (err) {
      setIncError(err instanceof Error ? err.message : "清理失败");
    } finally {
      setBusy(null);
    }
  };

  const activeRoots = state?.sources.active_roots || [];
  const inboxDir = state?.sources.inbox_dir || "~/.tacit/inbox";
  const keyBadgeReady = hasApiKey || Boolean(state?.gateway.has_api_key);
  const effectiveKeySource = keySource || state?.gateway.key_source || "";
  const isLocalCli = provider === "local_cli";
  const isLocalOllama = provider === "openai_compatible" && isLocalKeylessBaseUrl(baseUrl);
  const readyBadgeLabel = !keyBadgeReady
    ? "大模型未配置"
    : effectiveKeySource.startsWith("cli:")
      ? `本机 CLI 已就绪 (${effectiveKeySource.slice(4)})`
      : effectiveKeySource === "local_endpoint"
        ? "本地免 Key 已就绪"
        : "API Key 已就绪";

  return (
    <section
      className={`v22-settings-view ${open ? "open" : ""}`}
      aria-label="系统设置"
      aria-hidden={!open}
    >
      <div className="v22-settings-shell">
        <aside className="v22-settings-rail">
          <div className="ch-rail-top">
            <button type="button" className="ch-back" onClick={onClose}>
              ← 返回日报 <span className="ch-kbd">Esc</span>
            </button>
            <button
              type="button"
              className="ch-theme-btn"
              title="切换昼夜典藏风 (T)"
              onClick={onToggleTheme}
            >
              {theme === "void" ? "◐" : "◑"}
            </button>
          </div>

          <div className="v22-settings-brand">
            <h1 className="v22-settings-title">系统设置</h1>
            <span className={`v22-status-badge ${keyBadgeReady ? "ok" : "warn"}`}>
              <span className="v22-dot" style={{ background: "currentColor" }} />
              {readyBadgeLabel}
            </span>
          </div>

          <nav className="v22-settings-nav" aria-label="设置分区">
            {NAV_ITEMS.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`ch-nav-item ${section === item.id ? "active" : ""}`}
                onClick={() => setSection(item.id)}
              >
                <span className="ch-nav-num">{item.num}</span>
                <span className="ch-nav-dot" style={{ background: item.dot }} />
                <span className="ch-nav-txt">{item.label}</span>
              </button>
            ))}
          </nav>

          {onReopenOnboarding ? (
            <div className="v22-rail-footer">
              <button
                type="button"
                className="v22-rail-wizard-btn"
                onClick={onReopenOnboarding}
              >
                重新打开 30 秒环境探测向导
              </button>
            </div>
          ) : null}
        </aside>

        <div className="v22-settings-panel">
          {section === "gateway" ? (
            <div className="v22-card">
              <div className="v22-card-head">
                <div>
                  <h2 className="v22-card-title">大模型 API 与汇报文风</h2>
                  <p className="v22-card-desc">
                    仅在你点击「生成日报」或开启夜间定时编译时调用。本地记录扫描本身完全免费、离线运行。
                  </p>
                </div>
              </div>

              <div className="v22-field-group">
                <span className="v22-label">快速预设</span>
                <div className="preset-row" style={{ marginBottom: 0 }}>
                  {GATEWAY_PRESETS.map((p) => {
                    const active =
                      p.provider === "local_cli"
                        ? provider === "local_cli"
                        : provider === p.provider && baseUrl.trim() === p.base_url;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        className={`preset-btn ${active ? "active" : ""}`}
                        onClick={() => {
                          setProvider(p.provider);
                          if (p.provider === "local_cli") {
                            setLocalCliCommand((curr) => (curr || "codex").trim() || "codex");
                          } else {
                            setBaseUrl(p.base_url);
                            setModelFolio(p.model_folio);
                          }
                        }}
                      >
                        {p.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="v22-grid-2">
                <div>
                  <label className="v22-label" htmlFor="gw-provider">
                    接口协议
                  </label>
                  <select
                    id="gw-provider"
                    className="v22-select"
                    value={provider}
                    onChange={(e) => setProvider(e.target.value)}
                  >
                    <option value="local_cli">本机 CLI（免 Key）</option>
                    <option value="anthropic_native">Anthropic Claude 原生接口</option>
                    <option value="gemini_native">Gemini 原生接口</option>
                    <option value="openai_compatible">OpenAI 兼容网关 / Ollama</option>
                    <option value="offline">暂不启用模型（离线）</option>
                  </select>
                </div>
                <div>
                  <label className="v22-label" htmlFor="gw-timeout">
                    请求超时（秒）
                  </label>
                  <input
                    id="gw-timeout"
                    type="number"
                    min={10}
                    max={300}
                    className="v22-input mono"
                    value={timeoutSec}
                    onChange={(e) => setTimeoutSec(Number(e.target.value))}
                  />
                </div>
              </div>

              {isLocalCli ? (
                <>
                  <div className="v22-field-group">
                    <span className="v22-label">本机命令行工具（local_cli_command）</span>
                    <div
                      className="v22-style-grid"
                      role="radiogroup"
                      aria-label="选择本机命令行工具"
                    >
                      {LOCAL_CLI_OPTIONS.map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          role="radio"
                          aria-checked={localCliCommand === opt.id}
                          className={`v22-style-card ${localCliCommand === opt.id ? "active" : ""}`}
                          onClick={() => setLocalCliCommand(opt.id)}
                        >
                          <span className="v22-style-title mono">{opt.label}</span>
                          <span className="v22-style-desc">{opt.desc}</span>
                        </button>
                      ))}
                    </div>
                  </div>
                  <div className="v22-notice info">
                    直接调用本机已登录的命令行工具编译日报，无需填写 API Key
                  </div>
                </>
              ) : (
                <>
                  <div className="v22-grid-2">
                    <div>
                      <label className="v22-label" htmlFor="gw-base-url">
                        Base URL
                      </label>
                      <input
                        id="gw-base-url"
                        type="text"
                        className="v22-input mono"
                        value={baseUrl}
                        onChange={(e) => setBaseUrl(e.target.value)}
                        placeholder={
                          provider === "anthropic_native"
                            ? "https://api.anthropic.com"
                            : provider === "gemini_native"
                              ? "https://generativelanguage.googleapis.com"
                              : "http://127.0.0.1:11434/v1"
                        }
                      />
                    </div>
                    <div>
                      <label className="v22-label" htmlFor="gw-model">
                        模型名称
                      </label>
                      <input
                        id="gw-model"
                        type="text"
                        className="v22-input mono"
                        value={modelFolio}
                        onChange={(e) => setModelFolio(e.target.value)}
                        placeholder={
                          provider === "anthropic_native"
                            ? "claude-sonnet-4-20250514"
                            : provider === "gemini_native"
                              ? "gemini-2.5-flash"
                              : "deepseek-chat / qwen2.5-coder:7b"
                        }
                      />
                    </div>
                  </div>

                  <div>
                    <label className="v22-label" htmlFor="gw-api-key">
                      {isLocalOllama
                        ? "API Key（本机地址免 Key，可留空）"
                        : "API Key（留空则保持当前已存密钥）"}
                    </label>
                    <input
                      id="gw-api-key"
                      type="password"
                      className="v22-input mono"
                      value={apiKeyDraft}
                      onChange={(e) => setApiKeyDraft(e.target.value)}
                      placeholder={
                        isLocalOllama
                          ? "本地 localhost / 127.0.0.1 服务无需填写 API Key"
                          : hasApiKey
                            ? `已配置（来源：${keySource || "local"}），输入新密钥可覆盖`
                            : "粘贴你的 API Key"
                      }
                      autoComplete="off"
                    />
                    <div className="v22-hint" style={{ marginTop: 6 }}>
                      {isLocalOllama
                        ? "检测到本地回环地址（localhost / 127.0.0.1 / ::1），连接本地 Ollama / LM Studio 等服务时无需填写 API Key。"
                        : hasApiKey
                          ? `当前已检测到密钥，来源：${keySource || "local_config"}。`
                          : "尚未保存 API Key；密钥仅存放在本机配置中，不会回显明文。"}
                    </div>
                  </div>
                </>
              )}

              <div className="v22-subsection-divider" />

              <div className="v22-field-group">
                <span className="v22-label">汇报文风</span>
                <div className="v22-style-grid" role="radiogroup" aria-label="汇报文风">
                  {EDITORIAL_STYLE_OPTIONS.map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      role="radio"
                      aria-checked={editorialStyle === opt.id}
                      className={`v22-style-card ${editorialStyle === opt.id ? "active" : ""}`}
                      onClick={() => setEditorialStyle(opt.id)}
                    >
                      <span className="v22-style-title">{opt.label}</span>
                      <span className="v22-style-desc">{opt.desc}</span>
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <label className="v22-label" htmlFor="gw-custom-prompt">
                  自定义附加编译指令（可选）
                </label>
                <textarea
                  id="gw-custom-prompt"
                  className="v22-textarea"
                  rows={3}
                  value={customCompilePrompt}
                  onChange={(e) => setCustomCompilePrompt(e.target.value)}
                  placeholder="自定义附加编译指令：突出性能指标，少写背景铺垫"
                />
                <div className="v22-hint" style={{ marginTop: 6 }}>
                  生成日报时会追加在系统指令末尾，可随时调整汇报侧重点；留空则使用所选文风默认风格。
                </div>
              </div>

              {gatewayMsg ? <div className={`v22-notice ${gatewayMsg.kind}`}>{gatewayMsg.text}</div> : null}

              <div className="v22-actions-row">
                <button
                  type="button"
                  className="btn-action"
                  disabled={busy !== null}
                  onClick={handleTestGateway}
                >
                  {busy === "gateway-test" ? "测试中…" : "测试连通性"}
                </button>
                <button
                  type="button"
                  className="btn-action solid"
                  disabled={busy !== null}
                  onClick={handleSaveGateway}
                >
                  {busy === "gateway-save" ? "保存中…" : "保存 API 与文风配置"}
                </button>
              </div>
            </div>
          ) : null}

          {section === "sources" ? (
            <>
              <div className="v22-card">
                <div className="v22-card-head">
                  <div>
                    <h2 className="v22-card-title">目录与 Git 身份</h2>
                    <p className="v22-card-desc">
                      告诉 Tacit 去哪里自动发现 Git 仓库，以及在多人协作仓库里如何只统计你自己的提交。
                    </p>
                  </div>
                </div>

                <ChipListEditor
                  label="工作区扫描父目录"
                  placeholder="例如：~/Projects"
                  hint="Tacit 会扫描这些目录下一层的 Git 仓库。"
                  values={workspaceParents}
                  onChange={setWorkspaceParents}
                />

                <ChipListEditor
                  label="手动指定项目目录"
                  placeholder="例如：~/work/my-app"
                  hint="适合放在零散位置、不在父目录里的单个仓库。"
                  values={projectRoots}
                  onChange={setProjectRoots}
                />

                <div className="v22-field-group">
                  <span className="v22-label">{`当前自动发现的仓库（${activeRoots.length}）`}</span>
                  {activeRoots.length > 0 ? (
                    <div className="v22-chip-list">
                      {activeRoots.map((root) => (
                        <span key={root} className="v22-chip readonly">
                          {root}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <div className="v22-hint">暂未发现仓库，请先添加扫描目录并重新扫描。</div>
                  )}
                </div>

                <div className="v22-notice info">
                  外部投递目录：<code style={{ fontFamily: "var(--font-mono)" }}>{inboxDir}</code>
                  （你也可以手动把文档或 JSON 记录丢进这个目录，扫描时会自动收编）。
                </div>

                <ToggleRow
                  title="仅统计我自己的 Git 提交"
                  desc="多人协作仓库开启后，会自动过滤同事的提交，只保留匹配你邮箱或署名的记录。"
                  checked={gitFilterEnabled}
                  onChange={setGitFilterEnabled}
                />

                <ChipListEditor
                  label="我的 Git 邮箱"
                  placeholder="例如：dev@example.com"
                  values={gitEmails}
                  onChange={setGitEmails}
                />

                <ChipListEditor
                  label="我的 Git 署名"
                  placeholder="例如：Your Name"
                  values={gitNames}
                  onChange={setGitNames}
                />

                <div className="v22-actions-row">
                  <button
                    type="button"
                    className="btn-action solid"
                    disabled={busy !== null}
                    onClick={handleSaveSources}
                  >
                    {busy === "sources-save" ? "保存中…" : "保存目录与身份配置"}
                  </button>
                </div>
              </div>

              <div className="v22-card">
                <div className="v22-card-head">
                  <div>
                    <h2 className="v22-card-title">数据源、文件规则与插件扩展</h2>
                    <p className="v22-card-desc">
                      默认只开启通用核心采集源。可按需配置通配符文件规则，或通过本地脚本插件扩展任意工具。
                    </p>
                  </div>
                </div>

                <div className="v22-field-group">
                  <span className="v22-label">核心采集源开关</span>
                  <div className="v22-collector-grid">
                    {CORE_COLLECTORS.map((col) => {
                      const checked = enabledCollectors.includes(col.id);
                      return (
                        <label key={col.id} className={`v22-collector-card ${checked ? "active" : ""}`}>
                          <div className="v22-toggle-copy">
                            <div className="v22-collector-head">
                              <span className="v22-toggle-title">{col.title}</span>
                              <span className="v22-collector-code">{col.id}</span>
                            </div>
                            <div className="v22-toggle-desc">{col.desc}</div>
                          </div>
                          <input
                            type="checkbox"
                            className="v22-switch-input"
                            checked={checked}
                            onChange={(e) => toggleCollector(col.id, e.target.checked)}
                          />
                          <span className="v22-switch-track" aria-hidden="true" />
                        </label>
                      );
                    })}
                  </div>
                </div>

                <details className="v22-niche-details">
                  <summary className="v22-niche-summary">
                    显示可选小众扩展源 (DSH / ZCode / 飞书 / 窗口焦点 / Harbor)
                  </summary>
                  <div className="v22-collector-grid v22-niche-body">
                    {NICHE_COLLECTORS.map((col) => {
                      const checked = enabledCollectors.includes(col.id);
                      return (
                        <label key={col.id} className={`v22-collector-card ${checked ? "active" : ""}`}>
                          <div className="v22-toggle-copy">
                            <div className="v22-collector-head">
                              <span className="v22-toggle-title">{col.title}</span>
                              <span className="v22-collector-code">{col.id}</span>
                            </div>
                            <div className="v22-toggle-desc">{col.desc}</div>
                          </div>
                          <input
                            type="checkbox"
                            className="v22-switch-input"
                            checked={checked}
                            onChange={(e) => toggleCollector(col.id, e.target.checked)}
                          />
                          <span className="v22-switch-track" aria-hidden="true" />
                        </label>
                      );
                    })}
                  </div>
                </details>

                <div className="v22-subsection-divider" />

                <div className="v22-field-group">
                  <div className="v22-subhead-row">
                    <div>
                      <span className="v22-label" style={{ marginBottom: 2 }}>
                        通用文件通配符规则 (file_rules)
                      </span>
                      <div className="v22-hint">
                        匹配到的报告、评测结果会自动进入对应级别（A 产出 / B 过程 / C 线索）。
                      </div>
                    </div>
                  </div>

                  <div className="v22-rule-list">
                    {fileRuleDrafts.map((rule, idx) => (
                      <div key={rule.draftId} className={`v22-rule-row ${rule.enabled ? "" : "muted"}`}>
                        <div className="v22-rule-top">
                          <label className="v22-check-inline v22-rule-enable">
                            <input
                              type="checkbox"
                              checked={rule.enabled}
                              onChange={(e) =>
                                setFileRuleDrafts((prev) =>
                                  prev.map((row, i) =>
                                    i === idx ? { ...row, enabled: e.target.checked } : row
                                  )
                                )
                              }
                            />
                            <span>启用</span>
                          </label>
                          <input
                            type="text"
                            className="v22-input"
                            value={rule.label}
                            placeholder="规则说明，如：评测与验收 JSON"
                            onChange={(e) =>
                              setFileRuleDrafts((prev) =>
                                prev.map((row, i) =>
                                  i === idx ? { ...row, label: e.target.value } : row
                                )
                              )
                            }
                          />
                          <select
                            className="v22-select mono"
                            aria-label="规则级别"
                            value={rule.tier}
                            onChange={(e) => {
                              const nextTier =
                                e.target.value === "B" || e.target.value === "C"
                                  ? e.target.value
                                  : "A";
                              setFileRuleDrafts((prev) =>
                                prev.map((row, i) =>
                                  i === idx ? { ...row, tier: nextTier } : row
                                )
                              );
                            }}
                          >
                            <option value="A">Tier A 产出</option>
                            <option value="B">Tier B 过程</option>
                            <option value="C">Tier C 线索</option>
                          </select>
                          <button
                            type="button"
                            className="v22-btn-sm danger"
                            onClick={() =>
                              setFileRuleDrafts((prev) => prev.filter((_, i) => i !== idx))
                            }
                          >
                            删除
                          </button>
                        </div>
                        <div className="v22-grid-2">
                          <input
                            type="text"
                            className="v22-input mono"
                            value={rule.glob}
                            placeholder="通配符，如：**/reports/*.md"
                            onChange={(e) =>
                              setFileRuleDrafts((prev) =>
                                prev.map((row, i) =>
                                  i === idx ? { ...row, glob: e.target.value } : row
                                )
                              )
                            }
                          />
                          <input
                            type="text"
                            className="v22-input mono"
                            value={rule.root}
                            placeholder="留空表示扫活跃工程仓"
                            onChange={(e) =>
                              setFileRuleDrafts((prev) =>
                                prev.map((row, i) =>
                                  i === idx ? { ...row, root: e.target.value } : row
                                )
                              )
                            }
                          />
                        </div>
                      </div>
                    ))}
                    {fileRuleDrafts.length === 0 ? (
                      <div className="v22-hint">暂无文件规则，点击下方按钮新增或恢复默认规则。</div>
                    ) : null}
                  </div>
                </div>

                {rulesMsg ? <div className={`v22-notice ${rulesMsg.kind}`}>{rulesMsg.text}</div> : null}

                <div className="v22-actions-row">
                  <button
                    type="button"
                    className="v22-btn-sm"
                    onClick={() =>
                      setFileRuleDrafts((prev) => {
                        const uid = `custom-${Date.now().toString(36)}-${prev.length + 1}`;
                        return [
                          ...prev,
                          {
                            draftId: uid,
                            id: uid,
                            label: "自定义文件规则",
                            root: "",
                            glob: "**/reports/*.md",
                            tier: "A",
                            enabled: true,
                          },
                        ];
                      })
                    }
                  >
                    + 新增文件规则
                  </button>
                  <button
                    type="button"
                    className="v22-btn-sm"
                    onClick={() => setFileRuleDrafts(toFileRuleDrafts(DEFAULT_FILE_RULES))}
                  >
                    恢复默认规则
                  </button>
                  <button
                    type="button"
                    className="btn-action solid"
                    disabled={busy !== null}
                    onClick={handleSaveCollectorsAndRules}
                  >
                    {busy === "rules-save" ? "保存中…" : "保存数据源与规则配置"}
                  </button>
                </div>
              </div>

              <div className="v22-card">
                <div className="v22-card-head">
                  <div>
                    <h2 className="v22-card-title">本地脚本插件工作台</h2>
                    <p className="v22-card-desc">
                      插件目录：
                      <code className="v22-inline-code">{pluginsDir}</code>
                      。把可执行脚本放进这里就能扩展任何数据源。
                    </p>
                  </div>
                  <button
                    type="button"
                    className="v22-btn-sm"
                    disabled={pluginsLoading}
                    onClick={loadPlugins}
                  >
                    {pluginsLoading ? "刷新中…" : "刷新插件"}
                  </button>
                </div>

                <div className="v22-notice info">
                  JSONL 协议：脚本向 stdout 逐行输出{" "}
                  <code className="v22-inline-code">
                    {`{"title":"标题","excerpt":"摘要","project":"项目","tier":"A"}`}
                  </code>
                  （运行时自动传入 <code className="v22-inline-code">TACIT_SINCE</code> /{" "}
                  <code className="v22-inline-code">TACIT_UNTIL</code>）。
                </div>

                <div className="v22-field-group">
                  <span className="v22-label">一键安装官方只读模板</span>
                  <div className="v22-actions-row">
                    {PLUGIN_TEMPLATE_BUTTONS.map((tpl) => (
                      <button
                        key={tpl.id}
                        type="button"
                        className="v22-btn-sm"
                        disabled={busy !== null}
                        onClick={() => handleInstallTemplate(tpl.id, tpl.label)}
                      >
                        {busy === `tpl-${tpl.id}` ? "安装中…" : tpl.label}
                      </button>
                    ))}
                  </div>
                </div>

                {pluginMsg ? <div className={`v22-notice ${pluginMsg.kind}`}>{pluginMsg.text}</div> : null}

                {pluginsList.length > 0 ? (
                  <div className="v22-plugin-list">
                    {pluginsList.map((pl) => {
                      const isEnabled = !disabledPlugins.includes(pl.id) && pl.enabled !== false;
                      const dryRun = pluginDryRuns[pl.id];
                      const isRunning = dryRunningId === pl.id;
                      return (
                        <div key={pl.id} className="v22-plugin-item">
                          <div className="v22-plugin-row">
                            <div className="v22-plugin-meta">
                              <div className="v22-plugin-title-line">
                                <span className="v22-plugin-name">{pl.filename || pl.id}</span>
                                <span className="v22-plugin-size">{formatBytes(pl.size_bytes)}</span>
                                {!isEnabled ? (
                                  <span className="v22-doctor-tag warn">已停用</span>
                                ) : null}
                              </div>
                              <div className="v22-toggle-desc">
                                {pl.description || pl.path}
                              </div>
                            </div>
                            <div className="v22-plugin-actions">
                              <button
                                type="button"
                                className="v22-btn-sm"
                                disabled={isRunning}
                                onClick={() => handleDryRunPlugin(pl.id)}
                              >
                                {isRunning ? "试跑中…" : "▶ 试跑预览"}
                              </button>
                              <label className="v22-plugin-switch" title={isEnabled ? "停用插件" : "启用插件"}>
                                <input
                                  type="checkbox"
                                  className="v22-switch-input"
                                  checked={isEnabled}
                                  disabled={busy === `plugin-toggle-${pl.id}`}
                                  onChange={(e) => handleTogglePlugin(pl.id, e.target.checked)}
                                />
                                <span className="v22-switch-track" aria-hidden="true" />
                              </label>
                            </div>
                          </div>

                          {dryRun ? (
                            <div className={`v22-dryrun-box ${dryRun.ok ? "ok" : "err"}`}>
                              <div className="v22-dryrun-head">
                                <span>
                                  {dryRun.ok ? "✓ 试跑成功" : "× 试跑异常"} · 捕获{" "}
                                  <strong>{dryRun.events_count}</strong> 条 · 耗时{" "}
                                  <strong>{dryRun.elapsed_ms}</strong> ms
                                </span>
                              </div>
                              {dryRun.stderr ? (
                                <pre className="v22-dryrun-stderr">{dryRun.stderr}</pre>
                              ) : null}
                              {dryRun.sample_events && dryRun.sample_events.length > 0 ? (
                                <div className="v22-dryrun-samples">
                                  {dryRun.sample_events.slice(0, 5).map((ev, i) => (
                                    <div key={ev.event_id || i} className="v22-dryrun-sample">
                                      <span
                                        className={`v22-tier-badge tier-${(ev.tier || "B").toLowerCase()}`}
                                      >
                                        {ev.tier || "B"}
                                      </span>
                                      <span className="v22-dryrun-sample-title">{ev.title}</span>
                                      {ev.project ? (
                                        <span className="v22-ev-project">{ev.project}</span>
                                      ) : null}
                                    </div>
                                  ))}
                                </div>
                              ) : (
                                <div className="v22-hint">近 3 天未输出事件（脚本运行正常或本地暂无数据）。</div>
                              )}
                            </div>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <div className="v22-empty" style={{ padding: "22px 16px" }}>
                    {pluginsLoading
                      ? "正在读取插件目录…"
                      : "暂未安装本地插件。可点击上方按钮一键安装模板，或把自定义 .py / .sh 脚本放入插件目录。"}
                  </div>
                )}
              </div>

              <div className="v22-card">
                <div className="v22-card-head">
                  <div>
                    <h2 className="v22-card-title">终端与 HTTP 随手投递速查</h2>
                    <p className="v22-card-desc">
                      不用打开浏览器也能随时看进度、记一笔，或从 CI 与外部脚本直接写入当天数据底座。
                    </p>
                  </div>
                </div>

                <div className="v22-snippet-list">
                  {QUICK_INGEST_SNIPPETS.map((snip) => (
                    <div key={snip.id} className="v22-snippet-row">
                      <div className="v22-snippet-top">
                        <div>
                          <div className="v22-toggle-title">{snip.label}</div>
                          <div className="v22-toggle-desc">{snip.desc}</div>
                        </div>
                        <button
                          type="button"
                          className="v22-btn-sm"
                          onClick={() => handleCopySnippet(snip.id, snip.cmd)}
                        >
                          {copiedSnippetId === snip.id ? "✓ 已复制" : "复制"}
                        </button>
                      </div>
                      <pre className="v22-snippet-code">{snip.cmd}</pre>
                    </div>
                  ))}
                </div>
              </div>

              <div className="v22-card">
                <div className="v22-card-head">
                  <div>
                    <h2 className="v22-card-title">数据源体检与手动扫描</h2>
                    <p className="v22-card-desc">
                      {doctor?.summary || "检查本机 Git、会话日志与配置状态，并可随时重扫最近 14 天记录包。"}
                    </p>
                  </div>
                  <button
                    type="button"
                    className="v22-btn-sm"
                    disabled={doctorLoading}
                    onClick={loadDoctor}
                  >
                    {doctorLoading ? "体检中…" : "刷新体检"}
                  </button>
                </div>

                {scanMsg ? <div className={`v22-notice ${scanMsg.kind}`}>{scanMsg.text}</div> : null}

                {doctor?.checks && doctor.checks.length > 0 ? (
                  <div className="v22-doctor-list">
                    {doctor.checks.map((chk) => {
                      const cls =
                        chk.status === "ok" ? "ok" : chk.status === "error" ? "error" : "warn";
                      const tagLabel =
                        chk.status === "ok" ? "正常" : chk.status === "error" ? "异常" : "提示";
                      return (
                        <div key={chk.id} className="v22-doctor-row">
                          <div className="v22-doctor-main">
                            <span className={`v22-doctor-dot ${cls}`} />
                            <div>
                              <div className="v22-doctor-name">{chk.name}</div>
                              <div className="v22-doctor-detail">{chk.detail}</div>
                            </div>
                          </div>
                          <span className={`v22-doctor-tag ${cls}`}>{tagLabel}</span>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <div className="v22-hint">
                    {doctorLoading ? "正在读取体检报告…" : "暂无体检结果，点击「刷新体检」重试。"}
                  </div>
                )}

                <div className="v22-actions-row">
                  <button
                    type="button"
                    className="btn-action"
                    disabled={busy !== null}
                    onClick={handleManualScan}
                  >
                    {busy === "scan-now" ? "扫描中…" : "立即重新扫描本地记录包"}
                  </button>
                </div>
              </div>
            </>
          ) : null}

          {section === "tracks" ? (
            <div className="v22-card">
              <div className="v22-card-head">
                <div>
                  <h2 className="v22-card-title">分类标签自定义</h2>
                  <p className="v22-card-desc">
                    自定义工作主线名称、配色与自动匹配关键词（逗号分隔）。至少保留一个分类。
                  </p>
                </div>
              </div>

              <div className="v22-track-list">
                {trackDrafts.map((tr, idx) => (
                  <div key={tr.draftId} className="v22-track-row">
                    <div className="v22-track-row-top">
                      <input
                        type="text"
                        className="v22-input"
                        value={tr.zh}
                        placeholder="中文名，如：功能研发"
                        onChange={(e) =>
                          setTrackDrafts((prev) =>
                            prev.map((row, i) => (i === idx ? { ...row, zh: e.target.value } : row))
                          )
                        }
                      />
                      <input
                        type="text"
                        className="v22-input mono"
                        value={tr.label}
                        placeholder="CODE"
                        onChange={(e) => {
                          const upper = e.target.value.toUpperCase().replace(/[^A-Z0-9_]/g, "");
                          setTrackDrafts((prev) =>
                            prev.map((row, i) =>
                              i === idx ? { ...row, key: upper, label: upper } : row
                            )
                          );
                        }}
                      />
                      <div className="v22-swatch-row" aria-label="选择颜色预设">
                        {TRACK_COLOR_PRESETS.map((preset) => (
                          <button
                            key={preset.id}
                            type="button"
                            className={`v22-swatch ${tr.color === preset.color ? "active" : ""}`}
                            title={preset.label}
                            style={{ background: preset.color }}
                            onClick={() =>
                              setTrackDrafts((prev) =>
                                prev.map((row, i) =>
                                  i === idx
                                    ? { ...row, color: preset.color, soft: preset.soft }
                                    : row
                                )
                              )
                            }
                          />
                        ))}
                      </div>
                      <button
                        type="button"
                        className="v22-btn-sm danger"
                        disabled={trackDrafts.length <= 1}
                        onClick={() =>
                          setTrackDrafts((prev) => prev.filter((_, i) => i !== idx))
                        }
                      >
                        删除
                      </button>
                    </div>
                    <input
                      type="text"
                      className="v22-input mono"
                      value={tr.keywordsText}
                      placeholder="自动匹配关键词（逗号分隔），如：feat, ui, react, 功能"
                      onChange={(e) =>
                        setTrackDrafts((prev) =>
                          prev.map((row, i) =>
                            i === idx ? { ...row, keywordsText: e.target.value } : row
                          )
                        )
                      }
                    />
                  </div>
                ))}
              </div>

              <div className="v22-actions-row">
                <button
                  type="button"
                  className="v22-btn-sm"
                  onClick={() =>
                    setTrackDrafts((prev) => {
                      const preset = TRACK_COLOR_PRESETS[prev.length % TRACK_COLOR_PRESETS.length];
                      return [
                        ...prev,
                        {
                          draftId: `NEW-${Date.now()}-${prev.length}`,
                          key: `TRACK_${prev.length + 1}`,
                          label: `TRACK_${prev.length + 1}`,
                          zh: "新分类",
                          color: preset.color,
                          soft: preset.soft,
                          keywords: [],
                          keywordsText: "",
                        },
                      ];
                    })
                  }
                >
                  + 新增分类
                </button>
                <button
                  type="button"
                  className="v22-btn-sm"
                  onClick={() => setTrackDrafts(toTrackDrafts(DEFAULT_TRACKS))}
                >
                  恢复默认通用工程分类
                </button>
                <button
                  type="button"
                  className="btn-action solid"
                  disabled={busy !== null}
                  onClick={handleSaveTracks}
                >
                  {busy === "tracks-save" ? "保存中…" : "保存分类标签"}
                </button>
              </div>
            </div>
          ) : null}

          {section === "automation" ? (
            <div className="v22-card">
              <div className="v22-card-head">
                <div>
                  <h2 className="v22-card-title">自动扫描与定时编译</h2>
                  <p className="v22-card-desc">
                    把免费本地扫描和消耗 Token 的大模型日报生成分开控制，花多少算力你说了算。
                  </p>
                </div>
              </div>

              <ToggleRow
                title="自动刷新本地记录包"
                desc="打开网页与后台运行时自动刷新本地记录包 — 免费不调大模型"
                checked={autoScanEnabled}
                onChange={setAutoScanEnabled}
              />

              <div className="v22-grid-2">
                <div>
                  <label className="v22-label" htmlFor="auto-interval">
                    自动扫描间隔（5–360 分钟）
                  </label>
                  <input
                    id="auto-interval"
                    type="number"
                    min={5}
                    max={360}
                    className="v22-input mono"
                    value={autoScanInterval}
                    onChange={(e) => setAutoScanInterval(Number(e.target.value))}
                  />
                </div>
                <div>
                  <label className="v22-label" htmlFor="auto-tz">
                    时区
                  </label>
                  <input
                    id="auto-tz"
                    type="text"
                    className="v22-input mono"
                    value={timezone}
                    onChange={(e) => setTimezone(e.target.value)}
                    placeholder="Asia/Shanghai"
                  />
                </div>
              </div>

              <ToggleRow
                title="每晚定时自动生成当日日报"
                desc="每晚定时自动调大模型生成当日日报 — 会消耗 API Token，默认关闭"
                checked={autoCompileNightly}
                onChange={setAutoCompileNightly}
              />

              <div className="v22-grid-2">
                <div>
                  <label className="v22-label" htmlFor="auto-hour">
                    定时编译触发时间
                  </label>
                  <select
                    id="auto-hour"
                    className="v22-select mono"
                    value={autoCompileHour}
                    onChange={(e) => setAutoCompileHour(Number(e.target.value))}
                  >
                    {Array.from({ length: 24 }, (_, h) => (
                      <option key={h} value={h}>
                        {`${h}:00`}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="v22-actions-row">
                <button
                  type="button"
                  className="btn-action solid"
                  disabled={busy !== null}
                  onClick={handleSaveAutomation}
                >
                  {busy === "auto-save" ? "保存中…" : "保存自动任务设置"}
                </button>
              </div>
            </div>
          ) : null}

          {section === "privacy" ? (
            <>
              <div className="v22-card">
                <div className="v22-card-head">
                  <div>
                    <h2 className="v22-card-title">隐私过滤</h2>
                    <p className="v22-card-desc">
                      在记录入库前就完成脱敏和噪声剔除，非工作对话不会进入日报或外发给大模型。
                    </p>
                  </div>
                </div>

                <ToggleRow
                  title="暂停一切本地记录扫描"
                  desc="开启后不会再读取 Git、会话日志或投递目录，已有日报不受影响。"
                  checked={collectionPaused}
                  onChange={setCollectionPaused}
                />

                <ToggleRow
                  title="排除 Tacit 自身开发记录"
                  desc="避免把维护本工具时的提交和会话混进你的日常工作战报。"
                  checked={excludeSelfRepo}
                  onChange={setExcludeSelfRepo}
                />

                <ToggleRow
                  title="自动过滤非工作闲聊与游戏会话"
                  desc="命中下方关键词或私人闲聊特征的记录会被静默丢弃。"
                  checked={silentFilterEnabled}
                  onChange={setSilentFilterEnabled}
                />

                <ChipListEditor
                  label="自定义静默过滤关键词"
                  placeholder="例如：闲聊、游戏、private"
                  values={silentKeywords}
                  onChange={setSilentKeywords}
                />

                <div className="v22-actions-row">
                  <button
                    type="button"
                    className="btn-action solid"
                    disabled={busy !== null}
                    onClick={handleSavePrivacy}
                  >
                    {busy === "privacy-save" ? "保存中…" : "保存隐私过滤设置"}
                  </button>
                </div>
              </div>

              <div className="v22-card danger">
                <div className="v22-card-head">
                  <div>
                    <h2 className="v22-card-title">按日期彻底清理本地记录</h2>
                    <p className="v22-card-desc">
                      直接从本机 SQLite 数据库和磁盘记录包中永久删除指定时段的数据，不可恢复。
                    </p>
                  </div>
                </div>

                <div className="v22-grid-2">
                  <div>
                    <label className="v22-label" htmlFor="inc-start">
                      开始日期
                    </label>
                    <input
                      id="inc-start"
                      type="date"
                      className="v22-input mono"
                      value={incStart}
                      onChange={(e) => {
                        setIncStart(e.target.value);
                        setIncConfirming(false);
                      }}
                    />
                  </div>
                  <div>
                    <label className="v22-label" htmlFor="inc-end">
                      结束日期
                    </label>
                    <input
                      id="inc-end"
                      type="date"
                      className="v22-input mono"
                      value={incEnd}
                      onChange={(e) => {
                        setIncEnd(e.target.value);
                        setIncConfirming(false);
                      }}
                    />
                  </div>
                </div>

                <label className="v22-check-inline">
                  <input
                    type="checkbox"
                    checked={incAddExclusion}
                    onChange={(e) => setIncAddExclusion(e.target.checked)}
                  />
                  <span>同时将该时段加入永久排除名单（以后重扫也不再抓回）</span>
                </label>

                {incError ? <div className="v22-notice err">{incError}</div> : null}

                {incResult ? (
                  <div className="v22-notice ok">
                    {`清理完成：事件 ${incResult.events_deleted} 条 · 片段 ${incResult.episodes_deleted} 条 · 日报 ${incResult.folios_deleted ?? 0} 篇 · 记录包 ${incResult.bundles_deleted ?? 0} 个 · 磁盘文件 ${incResult.files_deleted ?? 0} 个${incResult.exclusion_added ? " · 已加入永久排除名单" : ""}。`}
                  </div>
                ) : null}

                {!incConfirming ? (
                  <div className="v22-actions-row">
                    <button
                      type="button"
                      className="v22-btn-sm danger"
                      disabled={busy !== null}
                      onClick={() => {
                        setIncError(null);
                        if (!incStart || !incEnd) {
                          setIncError("请先选择起止日期。");
                          return;
                        }
                        if (incStart > incEnd) {
                          setIncError("开始日期不能晚于结束日期。");
                          return;
                        }
                        setIncConfirming(true);
                      }}
                    >
                      彻底删除该时段数据库与磁盘文件
                    </button>
                  </div>
                ) : (
                  <div className="v22-confirm-bar">
                    <span className="v22-confirm-text">
                      {`确认永久删除 ${incStart} 至 ${incEnd} 的所有本地记录？此操作无法撤销。`}
                    </span>
                    <button
                      type="button"
                      className="v22-btn-sm"
                      disabled={busy !== null}
                      onClick={() => setIncConfirming(false)}
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      className="v22-btn-sm danger"
                      disabled={busy !== null}
                      onClick={handleIncinerate}
                    >
                      {busy === "incinerate" ? "清理中…" : "确认彻底删除"}
                    </button>
                  </div>
                )}
              </div>
            </>
          ) : null}
        </div>
      </div>
    </section>
  );
};
