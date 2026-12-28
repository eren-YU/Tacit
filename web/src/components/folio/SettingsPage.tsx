import React, { useEffect, useState } from "react";
import { folioApi } from "../../lib/folioApi";
import type {
  DoctorReport,
  IncinerateResult,
  SettingsPageProps,
  SettingsSectionId,
  TrackConfigItem,
} from "../../types/folio";
import { DEFAULT_TRACKS, TRACK_COLOR_PRESETS } from "../../types/folio";

const NAV_ITEMS: { id: SettingsSectionId; num: string; label: string; dot: string }[] = [
  { id: "gateway", num: "01", label: "大模型 API", dot: "var(--c-multi)" },
  { id: "sources", num: "02", label: "目录与 Git 身份", dot: "var(--c-harbor)" },
  { id: "tracks", num: "03", label: "分类标签自定义", dot: "var(--c-3d)" },
  { id: "automation", num: "04", label: "自动扫描与定时编译", dot: "var(--c-biz)" },
  { id: "privacy", num: "05", label: "隐私过滤与清理数据", dot: "var(--v22-danger)" },
];

const GATEWAY_PRESETS = [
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

interface TrackDraft extends TrackConfigItem {
  draftId: string;
  keywordsText: string;
}

function toTrackDrafts(items?: TrackConfigItem[]): TrackDraft[] {
  const src = items && items.length > 0 ? items : DEFAULT_TRACKS;
  return src.map((t, idx) => ({
    ...t,
    draftId: `${t.key || "TRACK"}-${idx}`,
    keywordsText: (t.keywords || []).join(", "),
  }));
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
}) => {
  const [section, setSection] = useState<SettingsSectionId>(initialSection);
  const [busy, setBusy] = useState<string | null>(null);
  const [gatewayMsg, setGatewayMsg] = useState<{ kind: "ok" | "err" | "info"; text: string } | null>(null);

  // Section 1: Gateway
  const [provider, setProvider] = useState("openai_compatible");
  const [baseUrl, setBaseUrl] = useState("");
  const [modelFolio, setModelFolio] = useState("");
  const [apiKeyDraft, setApiKeyDraft] = useState("");
  const [timeoutSec, setTimeoutSec] = useState(90);
  const [hasApiKey, setHasApiKey] = useState(false);
  const [keySource, setKeySource] = useState("");

  // Section 2: Sources & Git Author
  const [workspaceParents, setWorkspaceParents] = useState<string[]>([]);
  const [projectRoots, setProjectRoots] = useState<string[]>([]);
  const [gitFilterEnabled, setGitFilterEnabled] = useState(true);
  const [gitEmails, setGitEmails] = useState<string[]>([]);
  const [gitNames, setGitNames] = useState<string[]>([]);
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
      setTimeoutSec(gw.timeout_seconds ?? 90);
      setHasApiKey(Boolean(gw.has_api_key));
      setKeySource(gw.key_source || "");
      setApiKeyDraft("");
    }
    if (s) {
      setWorkspaceParents(s.workspace_parents || []);
      setProjectRoots(s.project_roots || []);
      setGitFilterEnabled(Boolean(s.git_author_filter_enabled));
      setGitEmails(s.git_author_emails || []);
      setGitNames(s.git_author_names || []);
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

  useEffect(() => {
    if (open && section === "sources") {
      loadDoctor();
    }
  }, [open, section]);

  const handleSaveGateway = async () => {
    setBusy("gateway-save");
    setGatewayMsg(null);
    try {
      const payload: {
        provider: string;
        base_url: string;
        model_folio: string;
        timeout_seconds: number;
        api_key?: string;
        keep_existing?: boolean;
      } = {
        provider,
        base_url: baseUrl.trim(),
        model_folio: modelFolio.trim(),
        timeout_seconds: Math.max(10, Math.min(300, Number(timeoutSec) || 90)),
      };
      if (apiKeyDraft.trim()) {
        payload.api_key = apiKeyDraft.trim();
      } else {
        payload.keep_existing = true;
      }
      const res = await folioApi.updateSettings({ gateway: payload });
      setHasApiKey(Boolean(res.gateway.has_api_key));
      setKeySource(res.gateway.key_source || "");
      setApiKeyDraft("");
      await onStateChanged();
      setGatewayMsg({ kind: "ok", text: "API 配置已保存。" });
      onToast("✓ 已保存大模型 API 配置");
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
              {keyBadgeReady ? "API Key 已就绪" : "API Key 未配置"}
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
        </aside>

        <div className="v22-settings-panel">
          {section === "gateway" ? (
            <div className="v22-card">
              <div className="v22-card-head">
                <div>
                  <h2 className="v22-card-title">大模型 API</h2>
                  <p className="v22-card-desc">
                    仅在你点击「生成日报」或开启夜间定时编译时调用。本地记录扫描本身完全免费、离线运行。
                  </p>
                </div>
              </div>

              <div className="v22-field-group">
                <span className="v22-label">快速预设</span>
                <div className="preset-row" style={{ marginBottom: 0 }}>
                  {GATEWAY_PRESETS.map((p) => (
                    <button
                      key={p.id}
                      type="button"
                      className={`preset-btn ${
                        provider === p.provider && baseUrl.trim() === p.base_url ? "active" : ""
                      }`}
                      onClick={() => {
                        setProvider(p.provider);
                        setBaseUrl(p.base_url);
                        setModelFolio(p.model_folio);
                      }}
                    >
                      {p.label}
                    </button>
                  ))}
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
                    <option value="openai_compatible">OpenAI 兼容网关</option>
                    <option value="gemini_native">Gemini 原生接口</option>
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
                    placeholder="https://api.example.com/v1"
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
                    placeholder="deepseek-chat / gemini-2.5-flash"
                  />
                </div>
              </div>

              <div>
                <label className="v22-label" htmlFor="gw-api-key">
                  API Key（留空则保持当前已存密钥）
                </label>
                <input
                  id="gw-api-key"
                  type="password"
                  className="v22-input mono"
                  value={apiKeyDraft}
                  onChange={(e) => setApiKeyDraft(e.target.value)}
                  placeholder={
                    hasApiKey
                      ? `已配置（来源：${keySource || "local"}），输入新密钥可覆盖`
                      : "粘贴你的 API Key"
                  }
                  autoComplete="off"
                />
                <div className="v22-hint" style={{ marginTop: 6 }}>
                  {hasApiKey
                    ? `当前已检测到密钥，来源：${keySource || "local_config"}。`
                    : "尚未保存 API Key；密钥仅存放在本机配置中，不会回显明文。"}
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
                  {busy === "gateway-save" ? "保存中…" : "保存 API 配置"}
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
