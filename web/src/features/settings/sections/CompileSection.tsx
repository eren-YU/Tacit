import { useState } from "react";
import { Eye, EyeOff, PlugZap } from "lucide-react";
import { api } from "../../../api/endpoints";
import { Badge, Button, IconButton, Input, Segmented, Select, Textarea } from "../../../components/ui";
import { t } from "../../../copy";
import type { EditorialStylePreset, GatewayMasked } from "../../../types/api";
import type { SettingsSectionProps } from "../SettingsLayout";

const STYLE_OPTIONS: ReadonlyArray<{ value: EditorialStylePreset; label: string }> = [
  { value: "press", label: t("today.stylePress") },
  { value: "concise", label: t("today.styleConcise") },
  { value: "english", label: t("today.styleEnglish") },
];

const PROVIDER_OPTIONS: ReadonlyArray<{ value: GatewayMasked["provider"]; label: string }> = [
  { value: "openai_compatible", label: t("settings.compile.providerOpenAi") },
  { value: "gemini_native", label: t("settings.compile.providerGemini") },
  { value: "anthropic_native", label: t("settings.compile.providerAnthropic") },
  { value: "local_cli", label: t("settings.compile.providerLocalCli") },
  { value: "offline", label: t("settings.compile.providerOffline") },
];

export function CompileSection({
  draft,
  updateDraft,
  apiKeyInput,
  onApiKeyInputChange,
  isDirty,
  demo,
}: SettingsSectionProps) {
  const [showKey, setShowKey] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);

  const gw = draft.gateway;
  const isOffline = gw.provider === "offline";
  const isLocalCli = gw.provider === "local_cli";

  const updateGateway = (patch: Partial<GatewayMasked>) => {
    updateDraft((prev) => ({
      ...prev,
      gateway: { ...prev.gateway, ...patch },
    }));
  };

  const handleTest = async () => {
    if (demo || testing) return;
    setTesting(true);
    setTestResult(null);
    try {
      const res = await api.settings.testGateway();
      if (res.ok) {
        setTestResult({
          ok: true,
          text: t("settings.compile.testOk", { latency: res.latency_ms }),
        });
      } else {
        setTestResult({
          ok: false,
          text: t("settings.compile.testFail", { reason: res.message || t("common.unknown") }),
        });
      }
    } catch (err) {
      const reason = err instanceof Error ? err.message : t("common.networkError");
      setTestResult({ ok: false, text: t("settings.compile.testFail", { reason }) });
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="st-section">
      <section className="st-card">
        <div className="st-card__head">
          <h2 className="st-card__title">{t("settings.compile.styleLabel")}</h2>
        </div>
        <Segmented
          ariaLabel={t("settings.compile.styleLabel")}
          items={STYLE_OPTIONS}
          value={draft.editorial_style ?? "press"}
          onChange={(val) =>
            updateDraft((prev) => ({ ...prev, editorial_style: val as EditorialStylePreset }))
          }
        />
        <Textarea
          label={t("settings.compile.promptLabel")}
          placeholder={t("today.customPromptPlaceholder")}
          value={draft.custom_compile_prompt ?? ""}
          onChange={(e) =>
            updateDraft((prev) => ({ ...prev, custom_compile_prompt: e.target.value }))
          }
          rows={4}
        />
      </section>

      <section className="st-card">
        <div className="st-card__head">
          <div>
            <h2 className="st-card__title">{t("settings.compile.providerLabel")}</h2>
            <p className="st-card__sub">配置仅保存在本机，密钥文件权限为 0600。</p>
          </div>
          {gw.has_api_key && !isOffline && !isLocalCli && (
            <Badge variant="ok" dot>
              已配置密钥{gw.key_source ? ` · ${gw.key_source}` : ""}
            </Badge>
          )}
        </div>

        <div className="st-grid">
          <Select
            label={t("settings.compile.providerLabel")}
            options={PROVIDER_OPTIONS}
            value={gw.provider}
            onChange={(e) =>
              updateGateway({ provider: e.target.value as GatewayMasked["provider"] })
            }
          />

          {!isOffline && (
            <Input
              label={t("settings.compile.modelLabel")}
              mono
              value={gw.model_folio ?? ""}
              placeholder="gemini-2.5-flash"
              onChange={(e) => updateGateway({ model_folio: e.target.value })}
            />
          )}
        </div>

        {isLocalCli && (
          <Input
            label={t("settings.compile.cliCmdLabel")}
            mono
            value={gw.local_cli_command ?? ""}
            placeholder="codex"
            hint="通过本机已安装的 CLI 工具调用编译。"
            onChange={(e) => updateGateway({ local_cli_command: e.target.value })}
          />
        )}

        {!isOffline && !isLocalCli && (
          <>
            <Input
              label={t("settings.compile.baseUrlLabel")}
              mono
              value={gw.base_url ?? ""}
              placeholder="https://api.openai.com/v1"
              onChange={(e) => updateGateway({ base_url: e.target.value })}
            />
            <div className="st-grid">
              <Input
                label={t("settings.compile.apiKeyLabel")}
                type={showKey ? "text" : "password"}
                mono
                autoComplete="off"
                value={apiKeyInput}
                placeholder={gw.has_api_key ? t("settings.compile.apiKeyKeepPlaceholder") : "sk-..."}
                onChange={(e) => onApiKeyInputChange(e.target.value)}
                trailing={
                  <IconButton
                    size="sm"
                    aria-label={showKey ? "隐藏密钥" : "显示密钥"}
                    onClick={() => setShowKey((v) => !v)}
                  >
                    {showKey ? <EyeOff size={15} /> : <Eye size={15} />}
                  </IconButton>
                }
              />
              <Input
                label={t("settings.compile.timeoutLabel")}
                type="number"
                min={10}
                max={300}
                mono
                value={String(gw.timeout_seconds ?? 90)}
                onChange={(e) => {
                  const n = Number(e.target.value);
                  updateGateway({
                    timeout_seconds: Number.isFinite(n) ? Math.max(10, Math.min(300, n)) : 90,
                  });
                }}
              />
            </div>
          </>
        )}

        <div className="st-row">
          <p className="st-card__sub">
            {isDirty
              ? "检测到未保存的修改；测试连接将验证当前已保存的网关配置。"
              : "点击测试以验证当前模型网关连通性与延迟。"}
          </p>
          <Button
            variant="secondary"
            size="sm"
            icon={<PlugZap size={14} />}
            loading={testing}
            disabled={demo || testing || isOffline}
            title={demo ? "示例模式只读" : undefined}
            onClick={() => void handleTest()}
          >
            {testing ? t("common.testing") : t("common.test")}
          </Button>
        </div>

        <div aria-live="polite">
          {testResult && (
            <div className={testResult.ok ? "st-note st-note--ok" : "st-note st-note--danger"}>
              {testResult.text}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
