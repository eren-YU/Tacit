import { useState } from "react";
import { Download, Play, Plus, Trash2 } from "lucide-react";
import { api } from "../../../api/endpoints";
import { invalidateTags, useResource } from "../../../api/resource";
import {
  Badge,
  Button,
  Checkbox,
  IconButton,
  Input,
  Select,
  Toggle,
  useToast,
} from "../../../components/ui";
import { t } from "../../../copy";
import type { FileRuleConfigItem, PluginDryRunResult } from "../../../types/api";
import type { SettingsSectionProps } from "../SettingsLayout";

const COLLECTOR_DEFS = [
  { id: "git", label: "Git 提交历史" },
  { id: "claude_code", label: "Claude Code 会话" },
  { id: "codex", label: "Codex 会话" },
  { id: "agy", label: "Antigravity 会话" },
  { id: "inbox", label: "随手记 Inbox" },
  { id: "file_rules", label: "文件规则匹配" },
  { id: "plugins", label: "扩展脚本插件" },
] as const;

const TIER_OPTIONS = [
  { value: "A", label: "A 产出" },
  { value: "B", label: "B 过程" },
  { value: "C", label: "C 线索" },
] as const;

function StringListField({
  label,
  placeholder,
  values,
  onChange,
}: {
  label: string;
  placeholder: string;
  values: string[];
  onChange: (next: string[]) => void;
}) {
  const [entry, setEntry] = useState("");
  const add = () => {
    const clean = entry.trim();
    if (!clean) return;
    if (!values.includes(clean)) onChange([...values, clean]);
    setEntry("");
  };
  return (
    <div className="st-section" style={{ gap: "var(--sp-2)" }}>
      <div className="st-inline-add">
        <Input
          label={label}
          mono
          placeholder={placeholder}
          value={entry}
          onChange={(e) => setEntry(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
        />
        <Button
          size="sm"
          variant="secondary"
          icon={<Plus size={14} />}
          onClick={add}
          style={{ alignSelf: "flex-end", height: 36 }}
        >
          {t("common.add")}
        </Button>
      </div>
      {values.length > 0 && (
        <div className="st-list">
          {values.map((item) => (
            <div key={item} className="st-item" style={{ padding: "6px var(--sp-3)" }}>
              <span className="st-item__meta">{item}</span>
              <IconButton
                size="sm"
                variant="danger"
                aria-label={`${t("common.remove")} ${item}`}
                onClick={() => onChange(values.filter((v) => v !== item))}
              >
                <Trash2 size={14} />
              </IconButton>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function SourcesSection({ draft, updateDraft, demo }: SettingsSectionProps) {
  const { showToast } = useToast();
  const pluginsRes = useResource("plugins", () => api.plugins.list(), { tags: ["plugins"] });
  const [installingId, setInstallingId] = useState<string | null>(null);
  const [runningId, setRunningId] = useState<string | null>(null);
  const [dryRunResult, setDryRunResult] = useState<PluginDryRunResult | null>(null);
  const [dryRunError, setDryRunError] = useState<string | null>(null);

  const collectors = new Set(draft.enabled_collectors ?? COLLECTOR_DEFS.map((c) => c.id));
  const fileRules = draft.file_rules ?? [];
  const disabledPlugins = new Set(draft.disabled_plugins ?? []);

  const toggleCollector = (id: string, checked: boolean) => {
    const next = new Set(collectors);
    if (checked) next.add(id);
    else next.delete(id);
    updateDraft((prev) => ({ ...prev, enabled_collectors: Array.from(next) }));
  };

  const updateRule = (idx: number, patch: Partial<FileRuleConfigItem>) => {
    updateDraft((prev) => ({
      ...prev,
      file_rules: (prev.file_rules ?? []).map((r, i) => (i === idx ? { ...r, ...patch } : r)),
    }));
  };

  const addRule = () => {
    const item: FileRuleConfigItem = {
      id: `rule-${Date.now()}`,
      label: "新文件规则",
      root: "",
      glob: "**/reports/*.md",
      tier: "A",
      enabled: true,
    };
    updateDraft((prev) => ({ ...prev, file_rules: [...(prev.file_rules ?? []), item] }));
  };

  const handleInstallTemplate = async (templateId: string) => {
    if (demo || installingId) return;
    setInstallingId(templateId);
    try {
      await api.plugins.installTemplate(templateId);
      invalidateTags(["plugins"]);
      await pluginsRes.refetch();
      showToast(t("common.installed"), { tone: "ok" });
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setInstallingId(null);
    }
  };

  const handleDryRun = async (pluginId: string) => {
    if (demo || runningId) return;
    setRunningId(pluginId);
    setDryRunError(null);
    setDryRunResult(null);
    try {
      const res = await api.plugins.dryRun(pluginId, 3);
      setDryRunResult(res);
      if (res.ok) {
        showToast(t("settings.sources.pluginOk", { count: res.events_count }), { tone: "ok" });
      } else {
        setDryRunError(res.stderr || t("common.error"));
      }
    } catch (err) {
      const reason = err instanceof Error ? err.message : t("common.error");
      setDryRunError(t("settings.sources.pluginFail", { reason }));
    } finally {
      setRunningId(null);
    }
  };

  const plugins = pluginsRes.data?.plugins ?? [];
  const templates = pluginsRes.data?.templates ?? [];

  return (
    <div className="st-section">
      <section className="st-card">
        <h2 className="st-card__title">扫描目录</h2>
        <StringListField
          label={t("settings.sources.workspaceParents")}
          placeholder="~/Projects"
          values={draft.workspace_parents ?? []}
          onChange={(next) => updateDraft((prev) => ({ ...prev, workspace_parents: next }))}
        />
        <StringListField
          label={t("settings.sources.projectRoots")}
          placeholder="~/Projects/vortex-vl"
          values={draft.project_roots ?? []}
          onChange={(next) => updateDraft((prev) => ({ ...prev, project_roots: next }))}
        />
        <StringListField
          label={t("settings.sources.obsidianVaults")}
          placeholder="~/Documents/Notes"
          values={draft.obsidian_vaults ?? []}
          onChange={(next) => updateDraft((prev) => ({ ...prev, obsidian_vaults: next }))}
        />
        <Toggle
          checked={Boolean(draft.exclude_self_repo)}
          onChange={(checked) => updateDraft((prev) => ({ ...prev, exclude_self_repo: checked }))}
          label={t("settings.sources.excludeSelfRepo")}
          description="忽略 Tacit 自身仓库的提交与会话记录。"
        />
      </section>

      <section className="st-card">
        <h2 className="st-card__title">{t("settings.sources.gitAuthorFilter")}</h2>
        <Toggle
          checked={Boolean(draft.git_author_filter_enabled)}
          onChange={(checked) =>
            updateDraft((prev) => ({ ...prev, git_author_filter_enabled: checked }))
          }
          label={t("settings.sources.gitAuthorFilter")}
          description="仅采集匹配下方邮箱或用户名的 Git 提交。"
        />
        <div className="st-grid">
          <StringListField
            label={t("settings.sources.gitAuthorEmail")}
            placeholder="builder@example.invalid"
            values={draft.git_author_emails ?? []}
            onChange={(next) => updateDraft((prev) => ({ ...prev, git_author_emails: next }))}
          />
          <StringListField
            label={t("settings.sources.gitAuthorName")}
            placeholder="Demo Builder"
            values={draft.git_author_names ?? []}
            onChange={(next) => updateDraft((prev) => ({ ...prev, git_author_names: next }))}
          />
        </div>
      </section>

      <section className="st-card">
        <h2 className="st-card__title">{t("settings.sources.collectors")}</h2>
        <div className="st-check-grid">
          {COLLECTOR_DEFS.map((col) => (
            <Checkbox
              key={col.id}
              label={col.label}
              checked={collectors.has(col.id)}
              onChange={(e) => toggleCollector(col.id, e.target.checked)}
            />
          ))}
        </div>
      </section>

      <section className="st-card">
        <div className="st-card__head">
          <h2 className="st-card__title">{t("settings.sources.fileRules")}</h2>
          <Button size="sm" variant="secondary" icon={<Plus size={14} />} onClick={addRule}>
            添加规则
          </Button>
        </div>
        {fileRules.length === 0 ? (
          <p className="st-card__sub">{t("common.empty")}</p>
        ) : (
          <div className="st-list">
            {fileRules.map((rule, idx) => (
              <div key={rule.id} className="st-rule-row">
                <Checkbox
                  aria-label={`启用规则 ${rule.label}`}
                  checked={rule.enabled}
                  onChange={(e) => updateRule(idx, { enabled: e.target.checked })}
                />
                <Input
                  aria-label="规则名称"
                  placeholder="规则名称"
                  value={rule.label}
                  onChange={(e) => updateRule(idx, { label: e.target.value })}
                />
                <Input
                  aria-label="根目录"
                  mono
                  placeholder="全部项目根目录"
                  value={rule.root}
                  onChange={(e) => updateRule(idx, { root: e.target.value })}
                />
                <Input
                  aria-label="匹配 Glob"
                  mono
                  placeholder="**/reports/*.json"
                  value={rule.glob}
                  onChange={(e) => updateRule(idx, { glob: e.target.value })}
                />
                <Select
                  aria-label="层级"
                  options={TIER_OPTIONS}
                  value={rule.tier}
                  onChange={(e) => updateRule(idx, { tier: e.target.value as "A" | "B" | "C" })}
                />
                <IconButton
                  size="sm"
                  variant="danger"
                  aria-label={`删除规则 ${rule.label}`}
                  onClick={() =>
                    updateDraft((prev) => ({
                      ...prev,
                      file_rules: (prev.file_rules ?? []).filter((_, i) => i !== idx),
                    }))
                  }
                >
                  <Trash2 size={14} />
                </IconButton>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="st-card">
        <div className="st-card__head">
          <div>
            <h2 className="st-card__title">{t("settings.sources.plugins")}</h2>
            <p className="st-card__sub">
              目录：<span className="mono">{pluginsRes.data?.plugins_dir || draft.plugins_dir || "~/.tacit/plugins"}</span>
            </p>
          </div>
        </div>

        <div className="st-list">
          {plugins.length === 0 ? (
            <p className="st-card__sub">暂未安装自定义扩展脚本，可从下方模板快速安装。</p>
          ) : (
            plugins.map((p) => {
              const enabled = !disabledPlugins.has(p.id);
              return (
                <div key={p.id} className="st-item">
                  <div className="st-item__main">
                    <span className="st-item__title">{p.filename}</span>
                    <span className="st-card__sub">{p.description || p.path}</span>
                  </div>
                  <div className="st-actions">
                    <Toggle
                      ariaLabel={`启用插件 ${p.filename}`}
                      checked={enabled}
                      onChange={(checked) => {
                        const next = new Set(disabledPlugins);
                        if (checked) next.delete(p.id);
                        else next.add(p.id);
                        updateDraft((prev) => ({ ...prev, disabled_plugins: Array.from(next) }));
                      }}
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<Play size={13} />}
                      loading={runningId === p.id}
                      disabled={demo || runningId === p.id}
                      title={demo ? "示例模式只读" : undefined}
                      onClick={() => void handleDryRun(p.id)}
                    >
                      {t("settings.sources.pluginDryRun")}
                    </Button>
                  </div>
                </div>
              );
            })
          )}
        </div>

        {templates.length > 0 && (
          <div className="st-list">
            <span className="st-card__sub">可用模板</span>
            {templates.map((tpl) => {
              const already = plugins.some((p) => p.filename === tpl.filename || p.id === tpl.id);
              return (
                <div key={tpl.id} className="st-item">
                  <div className="st-item__main">
                    <div className="st-actions">
                      <span className="st-item__title">{tpl.name}</span>
                      {already && <Badge variant="ok" size="sm">{t("common.installed")}</Badge>}
                    </div>
                    <span className="st-card__sub">{tpl.description}</span>
                    <span className="st-item__meta">{tpl.filename}</span>
                  </div>
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={<Download size={13} />}
                    loading={installingId === tpl.id}
                    disabled={demo || already || installingId === tpl.id}
                    title={demo ? "示例模式只读" : undefined}
                    onClick={() => void handleInstallTemplate(tpl.id)}
                  >
                    {t("settings.sources.pluginInstallTemplate")}
                  </Button>
                </div>
              );
            })}
          </div>
        )}

        <div aria-live="polite">
          {dryRunError && <div className="st-note st-note--danger">{dryRunError}</div>}
          {dryRunResult && (
            <div className={dryRunResult.ok ? "st-note st-note--ok" : "st-note st-note--danger"}>
              {t("settings.sources.pluginOk", { count: dryRunResult.events_count })} ·{" "}
              {dryRunResult.elapsed_ms} ms
              {dryRunResult.stderr ? ` · ${dryRunResult.stderr}` : ""}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
