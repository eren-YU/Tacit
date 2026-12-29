import { useState } from "react";
import { Copy, Eye, Plus, Trash2 } from "lucide-react";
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
import { copyToClipboard } from "../../../lib/format";
import type { HookPreviewResponse, HooksConfig } from "../../../types/api";
import type { SettingsSectionProps } from "../SettingsLayout";

const HOOK_EVENTS = [
  { id: "session", label: "会话启动 (session-start)" },
  { id: "prompt", label: "用户提问 (prompt)" },
  { id: "pretool", label: "工具调用前 (pretool)" },
] as const;

const PREVIEW_EVENTS = [
  { value: "session-start", label: "session-start" },
  { value: "prompt", label: "prompt" },
  { value: "pretool", label: "pretool" },
] as const;

const MCP_SNIPPET = JSON.stringify(
  {
    mcpServers: {
      tacit: {
        command: "tacit",
        args: ["mcp"],
      },
    },
  },
  null,
  2,
);

const DEFAULT_HOOKS: HooksConfig = {
  enabled: true,
  pretool_guard: false,
  min_score: 0.35,
  excluded_projects: [],
  events: ["session", "prompt"],
  server_port: 7420,
};

export function AgentsSection({ draft, updateDraft, demo, onStateChanged }: SettingsSectionProps) {
  const { showToast } = useToast();
  const statusRes = useResource("hooks-status", () => api.hooks.status(), { tags: ["hooks"] });

  const [busyAgent, setBusyAgent] = useState<string | null>(null);
  const [excludedInput, setExcludedInput] = useState("");
  const [previewProject, setPreviewProject] = useState("vortex-vl");
  const [previewEvent, setPreviewEvent] = useState("session-start");
  const [previewPrompt, setPreviewPrompt] = useState("");
  const [previewing, setPreviewing] = useState(false);
  const [previewRes, setPreviewRes] = useState<HookPreviewResponse | null>(null);

  const hooksCfg: HooksConfig = { ...DEFAULT_HOOKS, ...(draft.hooks ?? {}) };
  const mcpCfg = draft.mcp ?? { write_enabled: true, max_writes_per_session: 30 };

  const patchHooks = (patch: Partial<HooksConfig>) => {
    updateDraft((prev) => ({
      ...prev,
      hooks: { ...DEFAULT_HOOKS, ...(prev.hooks ?? {}), ...patch },
    }));
  };

  const toggleEvent = (evId: string, checked: boolean) => {
    const next = new Set(hooksCfg.events);
    if (checked) next.add(evId);
    else next.delete(evId);
    patchHooks({ events: Array.from(next) });
  };

  const handleInstall = async (agent: "claude" | "codex") => {
    if (demo || busyAgent) return;
    setBusyAgent(`install:${agent}`);
    try {
      await api.hooks.install({ agent, events: hooksCfg.events });
      invalidateTags(["hooks", "state"]);
      await statusRes.refetch();
      onStateChanged?.();
      showToast(t("settings.agents.hooksInstalledToast"), { tone: "ok" });
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBusyAgent(null);
    }
  };

  const handleUninstall = async (agent: "claude" | "codex") => {
    if (demo || busyAgent) return;
    setBusyAgent(`uninstall:${agent}`);
    try {
      await api.hooks.uninstall(agent);
      invalidateTags(["hooks", "state"]);
      await statusRes.refetch();
      onStateChanged?.();
      showToast(t("settings.agents.hooksUninstalledToast"), { tone: "ok" });
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setBusyAgent(null);
    }
  };

  const handlePreview = async () => {
    if (previewing) return;
    setPreviewing(true);
    try {
      const res = await api.hooks.preview({
        project: previewProject.trim() || undefined,
        event: previewEvent,
        prompt: previewPrompt.trim() || undefined,
      });
      setPreviewRes(res);
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setPreviewing(false);
    }
  };

  const handleCopy = async (text: string) => {
    const ok = await copyToClipboard(text);
    showToast(ok ? t("common.copied") : t("common.copyFailed"), { tone: ok ? "ok" : "danger" });
  };

  const addExcluded = () => {
    const clean = excludedInput.trim();
    if (!clean) return;
    if (!hooksCfg.excluded_projects.includes(clean)) {
      patchHooks({ excluded_projects: [...hooksCfg.excluded_projects, clean] });
    }
    setExcludedInput("");
  };

  const status = statusRes.data;
  const agentList: Array<{ key: "claude" | "codex"; label: string }> = [
    { key: "claude", label: "Claude Code" },
    { key: "codex", label: "Codex" },
  ];

  return (
    <div className="st-section">
      <section className="st-card">
        <div className="st-card__head">
          <h2 className="st-card__title">{t("settings.agents.hooksStatus")}</h2>
          {status && (
            <div className="st-actions">
              <Badge variant="neutral" size="sm">24h 注入 {status.injections_24h}</Badge>
              <Badge variant="neutral" size="sm">P95 {status.p95_latency_ms} ms</Badge>
            </div>
          )}
        </div>

        {status?.ephemeral_uvx && (
          <div className="st-note st-note--warn">
            当前检测到临时 uvx 运行路径，建议固定安装后重装 Hook 以保持稳定。
          </div>
        )}

        <div className="st-list">
          {agentList.map(({ key, label }) => {
            const info = status?.agents?.[key];
            const installed = Boolean(info?.installed);
            return (
              <div key={key} className="st-item">
                <div className="st-item__main">
                  <div className="st-actions">
                    <span className="st-item__title">{label}</span>
                    <Badge variant={installed ? "ok" : "neutral"} size="sm" dot>
                      {installed ? t("common.installed") : t("common.notInstalled")}
                    </Badge>
                  </div>
                  <span className="st-item__meta">{info?.path || "—"}</span>
                  {info?.events && info.events.length > 0 && (
                    <span className="st-card__sub">事件：{info.events.join(" / ")}</span>
                  )}
                  {info?.error && <span className="st-card__sub">{info.error}</span>}
                </div>
                <div className="st-actions">
                  <Button
                    size="sm"
                    variant={installed ? "secondary" : "primary"}
                    loading={busyAgent === `install:${key}`}
                    disabled={demo || Boolean(busyAgent)}
                    title={demo ? "示例模式只读" : undefined}
                    onClick={() => void handleInstall(key)}
                  >
                    {t("settings.agents.installHooks")}
                  </Button>
                  {installed && (
                    <Button
                      size="sm"
                      variant="ghost"
                      loading={busyAgent === `uninstall:${key}`}
                      disabled={demo || Boolean(busyAgent)}
                      title={demo ? "示例模式只读" : undefined}
                      onClick={() => void handleUninstall(key)}
                    >
                      {t("settings.agents.uninstallHooks")}
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </section>

      <section className="st-card">
        <h2 className="st-card__title">注入策略</h2>
        <Toggle
          checked={Boolean(hooksCfg.enabled)}
          onChange={(checked) => patchHooks({ enabled: checked })}
          label="启用记忆注入"
          description="仅注入你已在「记忆」页确认生效的条目。"
        />
        <Toggle
          checked={Boolean(hooksCfg.pretool_guard)}
          onChange={(checked) => patchHooks({ pretool_guard: checked })}
          label="启用 PreTool 风险提示"
          description="在危险工具调用前附加相关避坑约束提示（不会直接阻断）。"
        />
        <div className="st-check-grid">
          {HOOK_EVENTS.map((ev) => (
            <Checkbox
              key={ev.id}
              label={ev.label}
              checked={hooksCfg.events.includes(ev.id)}
              onChange={(e) => toggleEvent(ev.id, e.target.checked)}
            />
          ))}
        </div>
        <div className="st-grid">
          <Input
            label="最小匹配阈值 (min_score)"
            type="number"
            min={0}
            max={1}
            step={0.05}
            mono
            value={String(hooksCfg.min_score)}
            onChange={(e) => {
              const n = Number(e.target.value);
              patchHooks({ min_score: Number.isFinite(n) ? Math.max(0, Math.min(1, n)) : 0.35 });
            }}
          />
          <Input
            label="本地回调端口 (server_port)"
            type="number"
            min={1}
            max={65535}
            mono
            value={String(hooksCfg.server_port)}
            onChange={(e) => {
              const n = Number(e.target.value);
              patchHooks({
                server_port: Number.isFinite(n) ? Math.max(1, Math.min(65535, n)) : 7420,
              });
            }}
          />
        </div>
        <div className="st-inline-add">
          <Input
            label="排除项目 (excluded_projects)"
            mono
            placeholder="sandbox-demo"
            value={excludedInput}
            onChange={(e) => setExcludedInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addExcluded();
              }
            }}
          />
          <Button
            size="sm"
            variant="secondary"
            icon={<Plus size={14} />}
            onClick={addExcluded}
            style={{ alignSelf: "flex-end", height: 36 }}
          >
            添加
          </Button>
        </div>
        {hooksCfg.excluded_projects.length > 0 && (
          <div className="st-list">
            {hooksCfg.excluded_projects.map((proj) => (
              <div key={proj} className="st-item" style={{ padding: "6px var(--sp-3)" }}>
                <span className="st-item__meta">{proj}</span>
                <IconButton
                  size="sm"
                  variant="danger"
                  aria-label={`移除排除项目 ${proj}`}
                  onClick={() =>
                    patchHooks({
                      excluded_projects: hooksCfg.excluded_projects.filter((p) => p !== proj),
                    })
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
            <h2 className="st-card__title">{t("settings.agents.previewTitle")}</h2>
            <p className="st-card__sub">{t("settings.agents.previewDesc")}</p>
          </div>
          <Button
            size="sm"
            variant="secondary"
            icon={<Eye size={14} />}
            loading={previewing}
            onClick={() => void handlePreview()}
          >
            {t("common.preview")}
          </Button>
        </div>
        <div className="st-grid--3 st-grid">
          <Input
            label="项目"
            mono
            value={previewProject}
            onChange={(e) => setPreviewProject(e.target.value)}
          />
          <Select
            label="触发事件"
            options={PREVIEW_EVENTS}
            value={previewEvent}
            onChange={(e) => setPreviewEvent(e.target.value)}
          />
          <Input
            label="模拟提问"
            placeholder="可选关键词"
            value={previewPrompt}
            onChange={(e) => setPreviewPrompt(e.target.value)}
          />
        </div>
        <div aria-live="polite">
          {previewRes && (
            previewRes.matched && previewRes.context ? (
              <div className="st-section" style={{ gap: "var(--sp-2)" }}>
                <div className="st-row">
                  <span className="st-card__sub">
                    命中 {previewRes.item_ids.length} 条 · {previewRes.chars} 字符 · {previewRes.latency_ms} ms
                  </span>
                  <Button
                    size="sm"
                    variant="ghost"
                    icon={<Copy size={13} />}
                    onClick={() => void handleCopy(previewRes.context)}
                  >
                    {t("settings.agents.copySnippet")}
                  </Button>
                </div>
                <pre className="st-code">{previewRes.context}</pre>
              </div>
            ) : (
              <div className="st-note">{t("settings.agents.previewEmpty")}</div>
            )
          )}
        </div>
      </section>

      <section className="st-card">
        <div className="st-card__head">
          <h2 className="st-card__title">MCP 服务配置</h2>
          <Button
            size="sm"
            variant="secondary"
            icon={<Copy size={13} />}
            onClick={() => void handleCopy(MCP_SNIPPET)}
          >
            {t("common.copy")}
          </Button>
        </div>
        <Toggle
          checked={Boolean(mcpCfg.write_enabled)}
          onChange={(checked) =>
            updateDraft((prev) => ({
              ...prev,
              mcp: { ...(prev.mcp ?? { write_enabled: true, max_writes_per_session: 30 }), write_enabled: checked },
            }))
          }
          label="允许 MCP 写入 (mcp.write_enabled)"
          description="关闭后 Agent 仅能检索记忆，无法写入候选判断或随手记。"
        />
        <Input
          label="单会话写入上限"
          type="number"
          min={1}
          max={200}
          mono
          value={String(mcpCfg.max_writes_per_session ?? 30)}
          onChange={(e) => {
            const n = Number(e.target.value);
            updateDraft((prev) => ({
              ...prev,
              mcp: {
                ...(prev.mcp ?? { write_enabled: true, max_writes_per_session: 30 }),
                max_writes_per_session: Number.isFinite(n) ? Math.max(1, Math.min(200, n)) : 30,
              },
            }));
          }}
        />
        <pre className="st-code">{MCP_SNIPPET}</pre>
      </section>
    </div>
  );
}
