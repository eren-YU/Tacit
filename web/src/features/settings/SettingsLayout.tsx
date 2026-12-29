import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import clsx from "clsx";
import {
  Bot,
  Clock,
  FolderGit2,
  Info,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Tags,
  type LucideIcon,
} from "lucide-react";
import { api } from "../../api/endpoints";
import type { SseConnectionState } from "../../api/events";
import { invalidateTags, useResource } from "../../api/resource";
import { Link, useRouter } from "../../app/router";
import { SETTINGS_SECTIONS, type SettingsSection } from "../../app/routes";
import { useShortcut } from "../../app/shortcuts";
import { Badge, Button, ErrorState, Overlay, Skeleton, useToast } from "../../components/ui";
import { t } from "../../copy";
import { isDemoMode } from "../../demo/flag";
import type { V2Settings, V2SettingsUpdatePatch, V2StateResponse } from "../../types/api";
import { AboutSection } from "./sections/AboutSection";
import { AgentsSection } from "./sections/AgentsSection";
import { AutomationSection } from "./sections/AutomationSection";
import { CompileSection } from "./sections/CompileSection";
import { LedgerSection } from "./sections/LedgerSection";
import { PrivacySection } from "./sections/PrivacySection";
import { SourcesSection } from "./sections/SourcesSection";
import { TracksSection } from "./sections/TracksSection";
import "./settings.css";

export interface SettingsSectionProps {
  draft: V2Settings;
  updateDraft: (updater: (prev: V2Settings) => V2Settings) => void;
  apiKeyInput: string;
  onApiKeyInputChange: (val: string) => void;
  isDirty: boolean;
  state: V2StateResponse | null;
  sseState?: SseConnectionState;
  demo: boolean;
  onStateChanged?: () => void;
}

export interface SettingsLayoutProps {
  section: SettingsSection;
  state: V2StateResponse | null;
  onStateChanged?: () => void;
  sseState?: SseConnectionState;
}

const SECTION_ICONS: Record<SettingsSection, LucideIcon> = {
  compile: Sparkles,
  sources: FolderGit2,
  tracks: Tags,
  automation: Clock,
  agents: Bot,
  ledger: ShieldCheck,
  privacy: ShieldAlert,
  about: Info,
};

function cloneSettings(input: V2Settings): V2Settings {
  return JSON.parse(JSON.stringify(input)) as V2Settings;
}

function normalizeForDiff(s: V2Settings): string {
  const normalized = {
    timezone: s.timezone,
    collection_paused: Boolean(s.collection_paused),
    exclude_self_repo: Boolean(s.exclude_self_repo),
    silent_filter_enabled: Boolean(s.silent_filter_enabled),
    silent_filter_keywords: s.silent_filter_keywords ?? [],
    workspace_parents: s.workspace_parents ?? [],
    project_roots: s.project_roots ?? [],
    obsidian_vaults: s.obsidian_vaults ?? [],
    git_author_filter_enabled: Boolean(s.git_author_filter_enabled),
    git_author_emails: s.git_author_emails ?? [],
    git_author_names: s.git_author_names ?? [],
    auto_scan_enabled: Boolean(s.auto_scan_enabled),
    auto_scan_interval_minutes: Number(s.auto_scan_interval_minutes ?? 30),
    auto_compile_nightly: Boolean(s.auto_compile_nightly),
    auto_compile_hour: Number(s.auto_compile_hour ?? 22),
    tracks: s.tracks ?? [],
    enabled_collectors: s.enabled_collectors ?? [],
    file_rules: s.file_rules ?? [],
    disabled_plugins: s.disabled_plugins ?? [],
    editorial_style: s.editorial_style ?? "press",
    custom_compile_prompt: s.custom_compile_prompt ?? "",
    ledger: s.ledger ?? null,
    hooks: s.hooks ?? null,
    mcp: s.mcp ?? null,
    embedding: s.embedding ?? null,
    gateway: {
      provider: s.gateway.provider,
      base_url: s.gateway.base_url ?? "",
      model_folio: s.gateway.model_folio ?? "",
      local_cli_command: s.gateway.local_cli_command ?? "",
      timeout_seconds: Number(s.gateway.timeout_seconds ?? 90),
    },
  };
  return JSON.stringify(normalized);
}

function buildUpdatePatch(draft: V2Settings, apiKeyInput: string): V2SettingsUpdatePatch {
  const trimmedKey = apiKeyInput.trim();
  return {
    timezone: draft.timezone,
    collection_paused: draft.collection_paused,
    exclude_self_repo: draft.exclude_self_repo,
    silent_filter_enabled: draft.silent_filter_enabled,
    silent_filter_keywords: draft.silent_filter_keywords,
    workspace_parents: draft.workspace_parents,
    project_roots: draft.project_roots,
    obsidian_vaults: draft.obsidian_vaults,
    git_author_filter_enabled: draft.git_author_filter_enabled,
    git_author_emails: draft.git_author_emails,
    git_author_names: draft.git_author_names,
    auto_scan_enabled: draft.auto_scan_enabled,
    auto_scan_interval_minutes: draft.auto_scan_interval_minutes,
    auto_compile_nightly: draft.auto_compile_nightly,
    auto_compile_hour: draft.auto_compile_hour,
    tracks: draft.tracks,
    enabled_collectors: draft.enabled_collectors,
    file_rules: draft.file_rules,
    disabled_plugins: draft.disabled_plugins,
    editorial_style: draft.editorial_style,
    custom_compile_prompt: draft.custom_compile_prompt,
    ledger: draft.ledger,
    hooks: draft.hooks,
    mcp: draft.mcp,
    embedding: draft.embedding,
    gateway: {
      provider: draft.gateway.provider,
      base_url: draft.gateway.base_url,
      model_folio: draft.gateway.model_folio,
      local_cli_command: draft.gateway.local_cli_command,
      timeout_seconds: draft.gateway.timeout_seconds,
      ...(trimmedKey ? { api_key: trimmedKey, keep_existing: false } : { keep_existing: true }),
    },
  };
}

export function SettingsLayout({ section, state, onStateChanged, sseState }: SettingsLayoutProps) {
  const demo = isDemoMode();
  const { navigate, registerBlocker } = useRouter();
  const { showToast } = useToast();

  const settingsRes = useResource("settings", () => api.settings.get(), {
    tags: ["settings"],
    initialData: state?.settings
      ? { settings: state.settings, gateway: state.settings.gateway }
      : undefined,
  });

  const [loaded, setLoaded] = useState<V2Settings | null>(() =>
    settingsRes.data?.settings ? cloneSettings(settingsRes.data.settings) : null,
  );
  const [draft, setDraft] = useState<V2Settings | null>(() =>
    settingsRes.data?.settings ? cloneSettings(settingsRes.data.settings) : null,
  );
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [pendingNavUrl, setPendingNavUrl] = useState<string | null>(null);
  const allowNextNavRef = useRef(false);

  const isDirty = useMemo(() => {
    if (!loaded || !draft) return false;
    if (apiKeyInput.trim().length > 0) return true;
    return normalizeForDiff(loaded) !== normalizeForDiff(draft);
  }, [loaded, draft, apiKeyInput]);

  useEffect(() => {
    const incoming = settingsRes.data?.settings;
    if (!incoming) return;
    if (!loaded || !isDirty) {
      setLoaded(cloneSettings(incoming));
      setDraft(cloneSettings(incoming));
    }
  }, [settingsRes.data?.settings]); // eslint-disable-line react-hooks/exhaustive-deps

  // Block navigation outside /settings/* while unsaved changes exist (skip in demo mode).
  useEffect(() => {
    if (!isDirty || demo) return;
    return registerBlocker((nextUrl) => {
      if (allowNextNavRef.current) {
        allowNextNavRef.current = false;
        return true;
      }
      if (nextUrl.startsWith("/settings/") || nextUrl === "/settings") {
        return true;
      }
      setPendingNavUrl(nextUrl);
      return false;
    });
  }, [isDirty, demo, registerBlocker]);

  useEffect(() => {
    if (!isDirty || demo) return;
    const onBeforeUnload = (ev: BeforeUnloadEvent) => {
      ev.preventDefault();
      ev.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [isDirty, demo]);

  const updateDraft = useCallback((updater: (prev: V2Settings) => V2Settings) => {
    setDraft((prev) => (prev ? updater(prev) : prev));
  }, []);

  const handleDiscard = useCallback(() => {
    if (!loaded) return;
    setDraft(cloneSettings(loaded));
    setApiKeyInput("");
  }, [loaded]);

  const handleSave = useCallback(async () => {
    if (!draft || demo || saving) return;
    setSaving(true);
    try {
      const res = await api.settings.update(buildUpdatePatch(draft, apiKeyInput));
      setLoaded(cloneSettings(res.settings));
      setDraft(cloneSettings(res.settings));
      setApiKeyInput("");
      invalidateTags(["settings", "state", "ledger", "hooks"]);
      onStateChanged?.();
      showToast(t("common.saved"), { tone: "ok" });
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("common.saveFailed");
      showToast(`${t("common.saveFailed")}：${msg}`, { tone: "danger" });
    } finally {
      setSaving(false);
    }
  }, [draft, apiKeyInput, demo, saving, onStateChanged, showToast]);

  useShortcut(
    "global",
    "mod+s",
    () => {
      void handleSave();
    },
    { enabled: isDirty && !demo && !saving, allowInInput: true },
  );

  const sectionTitle = t(`settings.sections.${section}`);
  const sectionDesc = t(`settings.${section}.desc`);

  const sectionProps: SettingsSectionProps | null = draft
    ? {
        draft,
        updateDraft,
        apiKeyInput,
        onApiKeyInputChange: setApiKeyInput,
        isDirty,
        state,
        sseState,
        demo,
        onStateChanged,
      }
    : null;

  const renderSection = () => {
    if (settingsRes.error && !draft) {
      return (
        <ErrorState
          message={settingsRes.error.message || t("common.networkError")}
          onRetry={() => void settingsRes.refetch()}
        />
      );
    }
    if (!sectionProps) {
      return (
        <div className="st-card">
          <Skeleton lines={5} />
        </div>
      );
    }
    switch (section) {
      case "compile":
        return <CompileSection {...sectionProps} />;
      case "sources":
        return <SourcesSection {...sectionProps} />;
      case "tracks":
        return <TracksSection {...sectionProps} />;
      case "automation":
        return <AutomationSection {...sectionProps} />;
      case "agents":
        return <AgentsSection {...sectionProps} />;
      case "ledger":
        return <LedgerSection {...sectionProps} />;
      case "privacy":
        return <PrivacySection {...sectionProps} />;
      case "about":
        return <AboutSection {...sectionProps} />;
    }
  };

  return (
    <div className="st-shell">
      <nav className="st-nav" aria-label={t("settings.title")}>
        <div className="st-nav__heading">{t("settings.title")}</div>
        {SETTINGS_SECTIONS.map((id) => {
          const Icon = SECTION_ICONS[id];
          const label = t(`settings.sections.${id}`);
          const active = id === section;
          return (
            <Link
              key={id}
              to={`/settings/${id}`}
              className={clsx("st-nav__item", active && "is-active")}
              aria-current={active ? "page" : undefined}
            >
              <span className="st-nav__icon" aria-hidden="true">
                <Icon size={16} />
              </span>
              <span>{label}</span>
            </Link>
          );
        })}
      </nav>

      <main className="st-main">
        <header className="st-header">
          <div className="st-header__text">
            <h1 className="st-title">{sectionTitle}</h1>
            <p className="st-desc">{sectionDesc}</p>
          </div>
          {demo && (
            <Badge variant="warn" dot>
              示例模式只读
            </Badge>
          )}
        </header>

        {renderSection()}
      </main>

      {isDirty && (
        <div className="st-savebar" role="region" aria-label="有未保存的修改">
          <span className="st-savebar__label">有未保存的修改</span>
          <div className="st-actions">
            <Button variant="ghost" size="sm" onClick={handleDiscard} disabled={saving}>
              放弃
            </Button>
            <Button
              variant="primary"
              size="sm"
              loading={saving}
              disabled={demo || saving}
              title={demo ? "示例模式只读" : undefined}
              onClick={() => void handleSave()}
            >
              {t("common.save")}
            </Button>
          </div>
        </div>
      )}

      <Overlay
        open={pendingNavUrl !== null}
        onClose={() => setPendingNavUrl(null)}
        variant="dialog"
        size="sm"
        title="有未保存的修改"
        description="离开当前设置页面将丢失尚未保存的修改，确定要继续吗？"
        footer={
          <>
            <Button variant="secondary" size="sm" onClick={() => setPendingNavUrl(null)}>
              留在此页
            </Button>
            <Button
              variant="danger"
              size="sm"
              onClick={() => {
                const target = pendingNavUrl;
                setPendingNavUrl(null);
                handleDiscard();
                if (target) {
                  allowNextNavRef.current = true;
                  navigate(target);
                }
              }}
            >
              放弃并离开
            </Button>
          </>
        }
      >
        <p className="st-desc">你也可以先留在此页点击「保存」，然后再切换页面。</p>
      </Overlay>
    </div>
  );
}

export default SettingsLayout;
