import { useState } from "react";
import { Flame, Plus, Trash2 } from "lucide-react";
import { api } from "../../../api/endpoints";
import { invalidateTags } from "../../../api/resource";
import {
  Button,
  Checkbox,
  IconButton,
  Input,
  Overlay,
  Toggle,
  useToast,
} from "../../../components/ui";
import { t } from "../../../copy";
import type { SettingsSectionProps } from "../SettingsLayout";

const CONFIRM_PHRASE = "确认清理";

export function PrivacySection({ draft, updateDraft, demo, onStateChanged }: SettingsSectionProps) {
  const { showToast } = useToast();
  const [kwInput, setKwInput] = useState("");
  const [startDay, setStartDay] = useState("");
  const [endDay, setEndDay] = useState("");
  const [reason, setReason] = useState("");
  const [addExclusion, setAddExclusion] = useState(false);

  const [confirmOpen, setConfirmOpen] = useState(false);
  const [ackChecked, setAckChecked] = useState(false);
  const [confirmText, setConfirmText] = useState("");
  const [incinerating, setIncinerating] = useState(false);
  const [lastResult, setLastResult] = useState<string | null>(null);

  const keywords = draft.silent_filter_keywords ?? [];
  const addKeyword = () => {
    const clean = kwInput.trim();
    if (!clean) return;
    if (!keywords.includes(clean)) {
      updateDraft((prev) => ({
        ...prev,
        silent_filter_keywords: [...(prev.silent_filter_keywords ?? []), clean],
      }));
    }
    setKwInput("");
  };

  const rangeValid = Boolean(startDay && endDay && startDay <= endDay);
  const canConfirm = ackChecked && confirmText.trim() === CONFIRM_PHRASE && !demo && !incinerating;

  const openConfirm = () => {
    if (demo || !rangeValid) return;
    setAckChecked(false);
    setConfirmText("");
    setConfirmOpen(true);
  };

  const handleIncinerate = async () => {
    if (!canConfirm) return;
    setIncinerating(true);
    try {
      const res = await api.privacy.incinerate({
        start_day: startDay,
        end_day: endDay,
        add_exclusion: addExclusion,
        reason: reason.trim() || undefined,
      });
      const summary = t("settings.privacy.incinerateResult", {
        events: res.events_deleted ?? 0,
        folios: res.folios_deleted ?? 0,
        bundles: res.bundles_deleted ?? 0,
      });
      setLastResult(summary);
      setConfirmOpen(false);
      invalidateTags(["state", "ledger", "substrate", "folios", "knowledge"]);
      onStateChanged?.();
      showToast(summary, { tone: "ok" });
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setIncinerating(false);
    }
  };

  return (
    <div className="st-section">
      <section className="st-card">
        <h2 className="st-card__title">静默过滤与采集暂停</h2>
        <Toggle
          checked={Boolean(draft.collection_paused)}
          onChange={(checked) => updateDraft((prev) => ({ ...prev, collection_paused: checked }))}
          label={t("settings.automation.collectionPaused")}
          description="临时停止所有后台原料扫描，适合处理敏感内容期间。"
        />
        <Toggle
          checked={Boolean(draft.silent_filter_enabled)}
          onChange={(checked) =>
            updateDraft((prev) => ({ ...prev, silent_filter_enabled: checked }))
          }
          label={t("settings.sources.silentFilter")}
          description="命中下方关键词的记录将被自动归入「已过滤」，不会参与编译。"
        />
        <div className="st-inline-add">
          <Input
            label={t("settings.sources.silentKeywords")}
            placeholder="输入敏感或个人关键词"
            value={kwInput}
            onChange={(e) => setKwInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addKeyword();
              }
            }}
          />
          <Button
            size="sm"
            variant="secondary"
            icon={<Plus size={14} />}
            onClick={addKeyword}
            style={{ alignSelf: "flex-end", height: 36 }}
          >
            {t("common.add")}
          </Button>
        </div>
        {keywords.length > 0 && (
          <div className="st-list">
            {keywords.map((kw) => (
              <div key={kw} className="st-item" style={{ padding: "6px var(--sp-3)" }}>
                <span className="st-item__meta">{kw}</span>
                <IconButton
                  size="sm"
                  variant="danger"
                  aria-label={`${t("common.remove")} ${kw}`}
                  onClick={() =>
                    updateDraft((prev) => ({
                      ...prev,
                      silent_filter_keywords: (prev.silent_filter_keywords ?? []).filter(
                        (k) => k !== kw,
                      ),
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

      <section className="st-card st-card--danger">
        <h2 className="st-card__title">{t("settings.privacy.incinerateTitle")}</h2>
        <div className="st-note st-note--warn">
          墓碑机制说明：按日期区间执行清理将永久删除该时段内的原始事件、片段、原料包与已编译档案；账本仅保留最小{" "}
          <span className="mono">purged</span> 墓碑哈希节点，用于维持整条哈希链可验证而不保留任何原文内容。
        </div>

        <div className="st-grid">
          <Input
            label="开始日期"
            type="date"
            mono
            value={startDay}
            onChange={(e) => setStartDay(e.target.value)}
          />
          <Input
            label="结束日期"
            type="date"
            mono
            value={endDay}
            onChange={(e) => setEndDay(e.target.value)}
            error={startDay && endDay && startDay > endDay ? "结束日期不能早于开始日期" : undefined}
          />
        </div>

        <Input
          label="清理原因（可选）"
          placeholder="例如：清理临时测试数据"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />

        <Checkbox
          label={t("settings.privacy.addExclusion")}
          checked={addExclusion}
          onChange={(e) => setAddExclusion(e.target.checked)}
        />

        <div className="st-row">
          <span className="st-card__sub">清理操作无法撤销，需在弹窗中完成二次确认。</span>
          <Button
            variant="danger"
            size="sm"
            icon={<Flame size={14} />}
            disabled={demo || !rangeValid}
            title={demo ? "示例模式只读" : undefined}
            onClick={openConfirm}
          >
            {t("settings.privacy.incinerateBtn")}
          </Button>
        </div>

        <div aria-live="polite">
          {lastResult && <div className="st-note st-note--ok">{lastResult}</div>}
        </div>
      </section>

      <Overlay
        open={confirmOpen}
        onClose={() => !incinerating && setConfirmOpen(false)}
        variant="dialog"
        size="sm"
        title={t("settings.privacy.incinerateConfirm")}
        description={`将永久清理 ${startDay} 至 ${endDay} 期间的全部本地记录与档案，仅保留账本 purged 墓碑记录。`}
        footer={
          <>
            <Button
              variant="secondary"
              size="sm"
              disabled={incinerating}
              onClick={() => setConfirmOpen(false)}
            >
              {t("common.cancel")}
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={incinerating}
              disabled={!canConfirm}
              title={demo ? "示例模式只读" : undefined}
              onClick={() => void handleIncinerate()}
            >
              {t("settings.privacy.incinerateBtn")}
            </Button>
          </>
        }
      >
        <div className="st-section" style={{ gap: "var(--sp-3)" }}>
          <Checkbox
            label="我已了解该清理不可恢复，账本将仅保留 purged 墓碑哈希。"
            checked={ackChecked}
            onChange={(e) => setAckChecked(e.target.checked)}
          />
          <Input
            label={`请输入「${CONFIRM_PHRASE}」以确认执行`}
            placeholder={CONFIRM_PHRASE}
            value={confirmText}
            onChange={(e) => setConfirmText(e.target.value)}
          />
        </div>
      </Overlay>
    </div>
  );
}
