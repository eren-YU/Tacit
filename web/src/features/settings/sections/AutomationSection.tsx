import { Input, Select, Toggle } from "../../../components/ui";
import { t } from "../../../copy";
import type { SettingsSectionProps } from "../SettingsLayout";

const TIMEZONE_PRESETS = [
  "Asia/Shanghai",
  "Asia/Tokyo",
  "UTC",
  "America/Los_Angeles",
  "America/New_York",
  "Europe/London",
] as const;

export function AutomationSection({ draft, updateDraft }: SettingsSectionProps) {
  const interval = draft.auto_scan_interval_minutes ?? 30;
  const hour = draft.auto_compile_hour ?? 22;
  const tzOptions = TIMEZONE_PRESETS.includes(draft.timezone as (typeof TIMEZONE_PRESETS)[number])
    ? TIMEZONE_PRESETS.map((z) => ({ value: z, label: z }))
    : [{ value: draft.timezone || "Asia/Shanghai", label: draft.timezone || "Asia/Shanghai" }, ...TIMEZONE_PRESETS.map((z) => ({ value: z, label: z }))];

  return (
    <div className="st-section">
      <section className="st-card">
        <h2 className="st-card__title">采集与定时任务</h2>
        <Toggle
          checked={Boolean(draft.collection_paused)}
          onChange={(checked) => updateDraft((prev) => ({ ...prev, collection_paused: checked }))}
          label={t("settings.automation.collectionPaused")}
          description="开启后暂停后台扫描与增量采集，已保存数据不受影响。"
        />
        <Toggle
          checked={Boolean(draft.auto_scan_enabled)}
          onChange={(checked) => updateDraft((prev) => ({ ...prev, auto_scan_enabled: checked }))}
          label={t("settings.automation.autoScan")}
          description="按固定间隔在本地增量扫描新的提交与对话线索。"
        />
        <div className="st-grid">
          <Input
            label={t("settings.automation.autoScanInterval")}
            type="number"
            min={5}
            max={240}
            step={5}
            mono
            disabled={!draft.auto_scan_enabled}
            value={String(interval)}
            onChange={(e) => {
              const n = Number(e.target.value);
              updateDraft((prev) => ({
                ...prev,
                auto_scan_interval_minutes: Number.isFinite(n) ? Math.max(5, Math.min(240, n)) : 30,
              }));
            }}
          />
          <Select
            label={t("settings.automation.timezone")}
            options={tzOptions}
            value={draft.timezone || "Asia/Shanghai"}
            onChange={(e) => updateDraft((prev) => ({ ...prev, timezone: e.target.value }))}
          />
        </div>
      </section>

      <section className="st-card">
        <h2 className="st-card__title">夜间自动编译</h2>
        <Toggle
          checked={Boolean(draft.auto_compile_nightly)}
          onChange={(checked) =>
            updateDraft((prev) => ({ ...prev, auto_compile_nightly: checked }))
          }
          label={t("settings.automation.autoCompileNightly")}
          description="在指定整点自动将当天去噪原料整理为日报卡片。"
        />
        <div className="st-grid">
          <Input
            label={t("settings.automation.autoCompileHour")}
            type="number"
            min={0}
            max={23}
            step={1}
            mono
            disabled={!draft.auto_compile_nightly}
            value={String(hour)}
            onChange={(e) => {
              const n = Number(e.target.value);
              updateDraft((prev) => ({
                ...prev,
                auto_compile_hour: Number.isFinite(n) ? Math.max(0, Math.min(23, n)) : 22,
              }));
            }}
          />
        </div>

        <div className="st-note">
          当前调度策略：
          {draft.collection_paused
            ? "后台采集已暂停。"
            : `${draft.auto_scan_enabled ? `每 ${interval} 分钟自动扫描` : "仅手动扫描"}；${
                draft.auto_compile_nightly ? `每日 ${String(hour).padStart(2, "0")}:00 自动编译` : "仅手动触发编译"
              }（${draft.timezone || "Asia/Shanghai"}）。`}
          {" "}如需无界面常驻调度，可在终端运行 <span className="mono">tacit daemon</span>。
        </div>
      </section>
    </div>
  );
}
