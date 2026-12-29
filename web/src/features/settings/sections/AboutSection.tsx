import { Compass, RefreshCw } from "lucide-react";
import { api } from "../../../api/endpoints";
import { useResource } from "../../../api/resource";
import { usePrefs } from "../../../app/prefs";
import { useRouter } from "../../../app/router";
import { Badge, Button, Segmented, Toggle } from "../../../components/ui";
import { t } from "../../../copy";
import type { SettingsSectionProps } from "../SettingsLayout";

export function AboutSection({ draft, state, sseState, demo }: SettingsSectionProps) {
  const { theme, setTheme, singleKeyShortcuts, updatePrefs } = usePrefs();
  const { navigate } = useRouter();
  const doctorRes = useResource("doctor", () => api.settings.doctor(), { tags: ["doctor"] });

  const renderSseBadge = () => {
    if (demo) {
      return (
        <Badge variant="warn" dot>
          {t("demo.shortLabel")}
        </Badge>
      );
    }
    if (sseState === "connected") {
      return (
        <Badge variant="ok" dot>
          {t("common.live")}
        </Badge>
      );
    }
    if (sseState === "reconnecting") {
      return (
        <Badge variant="warn" dot>
          {t("common.reconnecting")}
        </Badge>
      );
    }
    if (sseState === "polling") {
      return (
        <Badge variant="neutral" dot>
          轮询降级
        </Badge>
      );
    }
    return (
      <Badge variant="neutral" dot>
        {t("common.offline")}
      </Badge>
    );
  };

  const doctor = doctorRes.data;
  const semanticOn = Boolean(state?.semantic_enabled);

  return (
    <div className="st-section">
      <section className="st-card">
        <div className="st-card__head">
          <h2 className="st-card__title">系统状态</h2>
          <Badge variant="neutral">
            {t("settings.about.versionLabel")} v{state?.version || "3.2.0"}
          </Badge>
        </div>

        <div className="st-list">
          <div className="st-item">
            <div className="st-item__main">
              <span className="st-item__title">实时事件通道 (SSE)</span>
              <span className="st-card__sub">连接正常时自动实时刷新今天、记忆与账本视图。</span>
            </div>
            {renderSseBadge()}
          </div>

          <div className="st-item">
            <div className="st-item__main">
              <span className="st-item__title">语义搜索状态</span>
              <span className="st-card__sub">
                向量引擎：{draft.embedding?.provider || "auto"}
                {draft.embedding?.model ? ` · ${draft.embedding.model}` : ""}
              </span>
            </div>
            <Badge variant={semanticOn ? "ok" : "neutral"} dot>
              {semanticOn ? t("common.on") : t("common.off")}
            </Badge>
          </div>
        </div>
      </section>

      <section className="st-card">
        <h2 className="st-card__title">界面与无障碍</h2>
        <div className="st-row">
          <div>
            <div className="ui-label">{t("settings.about.themeLabel")}</div>
            <p className="st-card__sub">在深色夜空 (Void) 与浅色纸感 (Paper) 之间切换。</p>
          </div>
          <Segmented
            ariaLabel={t("settings.about.themeLabel")}
            value={theme}
            onChange={(val) => setTheme(val === "paper" ? "paper" : "void")}
            items={[
              { value: "void", label: t("common.themeVoid") },
              { value: "paper", label: t("common.themePaper") },
            ]}
          />
        </div>

        <Toggle
          checked={singleKeyShortcuts}
          onChange={(checked) => updatePrefs({ singleKeyShortcuts: checked })}
          label="启用单键快捷键 (WCAG 2.1.4)"
          description="关闭后仅保留带 Cmd / Ctrl 修饰键的组合快捷键，防止误触或影响语音输入。"
        />

        <div className="st-row">
          <div>
            <div className="ui-label">{t("settings.about.reopenWelcome")}</div>
            <p className="st-card__sub">重新检查工作区目录、采集器与模型配置向导。</p>
          </div>
          <Button
            size="sm"
            variant="secondary"
            icon={<Compass size={14} />}
            onClick={() => navigate("/welcome")}
          >
            {t("settings.about.reopenWelcome")}
          </Button>
        </div>
      </section>

      <section className="st-card">
        <div className="st-card__head">
          <div>
            <h2 className="st-card__title">{t("settings.about.doctorTitle")}</h2>
            {doctor && (
              <p className="st-card__sub">
                {doctor.summary ||
                  (doctor.ready ? t("settings.about.doctorReady") : t("settings.about.doctorNotReady"))}
              </p>
            )}
          </div>
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshCw size={14} />}
            loading={doctorRes.refreshing}
            onClick={() => void doctorRes.refetch()}
          >
            {t("settings.about.doctorRun")}
          </Button>
        </div>

        {doctor && (
          <div className="st-list">
            {doctor.checks.map((chk) => {
              const variant = chk.status === "ok" ? "ok" : chk.status === "warn" ? "warn" : "danger";
              const label =
                chk.status === "ok"
                  ? t("common.ok")
                  : chk.status === "warn"
                    ? t("common.warn")
                    : t("common.fail");
              return (
                <div key={chk.id} className="st-item">
                  <div className="st-item__main">
                    <span className="st-item__title">{chk.name}</span>
                    <span className="st-card__sub">{chk.detail}</span>
                  </div>
                  <Badge variant={variant} size="sm" dot>
                    {label}
                  </Badge>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
