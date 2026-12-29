import { useState } from "react";
import { Copy, ShieldCheck } from "lucide-react";
import { api } from "../../../api/endpoints";
import { useResource } from "../../../api/resource";
import { StatusBadge } from "../../../components/domain";
import { Button, Input, Toggle, useToast } from "../../../components/ui";
import { t } from "../../../copy";
import { copyToClipboard, truncate } from "../../../lib/format";
import type { LedgerConfig, LedgerVerifyResponse } from "../../../types/api";
import type { SettingsSectionProps } from "../SettingsLayout";

const DEFAULT_LEDGER: LedgerConfig = {
  seal_after_days: 2,
  sign: "off",
  timestamp: "off",
  min_evidence_coverage: 0.6,
  git: "auto",
};

const BACKUP_CMD = "tacit backup --out ~/tacit-backup.tar.gz";

export function LedgerSection({ draft, updateDraft }: SettingsSectionProps) {
  const { showToast } = useToast();
  const statusRes = useResource("ledger-status", () => api.ledger.status(), { tags: ["ledger"] });
  const [verifying, setVerifying] = useState(false);
  const [verifyResult, setVerifyResult] = useState<LedgerVerifyResponse | null>(null);

  const cfg: LedgerConfig = { ...DEFAULT_LEDGER, ...(draft.ledger ?? {}) };
  const patchLedger = (patch: Partial<LedgerConfig>) => {
    updateDraft((prev) => ({
      ...prev,
      ledger: { ...DEFAULT_LEDGER, ...(prev.ledger ?? {}), ...patch },
    }));
  };

  const handleVerify = async () => {
    if (verifying) return;
    setVerifying(true);
    try {
      const res = await api.ledger.verify({ all: true });
      setVerifyResult(res);
      showToast(
        res.ok
          ? t("ledger.verifyPassed", { count: res.checked_days })
          : t("ledger.verifyFailed", { count: res.errors.length }),
        { tone: res.ok ? "ok" : "danger" },
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("common.error"), { tone: "danger" });
    } finally {
      setVerifying(false);
    }
  };

  const handleCopyBackup = async () => {
    const ok = await copyToClipboard(BACKUP_CMD);
    showToast(ok ? t("common.copied") : t("common.copyFailed"), { tone: ok ? "ok" : "danger" });
  };

  const status = statusRes.data;
  const counts = status?.counts_by_state ?? {};
  const entries = status?.latest_entries ?? [];

  return (
    <div className="st-section">
      <section className="st-card">
        <div className="st-card__head">
          <h2 className="st-card__title">账本摘要</h2>
          <Button
            size="sm"
            variant="secondary"
            icon={<ShieldCheck size={14} />}
            loading={verifying}
            onClick={() => void handleVerify()}
          >
            {verifying ? t("ledger.verifying") : t("ledger.verifyNow")}
          </Button>
        </div>

        <div className="st-grid--stats st-grid">
          <div className="st-stat">
            <span className="st-stat__val">{status?.total_days ?? 0}</span>
            <span className="st-stat__key">{t("ledger.totalEntries")}</span>
          </div>
          <div className="st-stat">
            <span className="st-stat__val">{status?.chain_length ?? 0}</span>
            <span className="st-stat__key">哈希链长度</span>
          </div>
          <div className="st-stat">
            <span className="st-stat__val">{counts.sealed ?? 0}</span>
            <span className="st-stat__key">已封存</span>
          </div>
          <div className="st-stat">
            <span className="st-stat__val">{counts.amended ?? 0}</span>
            <span className="st-stat__key">已修订</span>
          </div>
          <div className="st-stat">
            <span className="st-stat__val">{counts.purged ?? 0}</span>
            <span className="st-stat__key">已焚毁</span>
          </div>
        </div>

        <div aria-live="polite">
          {verifyResult && (
            <div className={verifyResult.ok ? "st-note st-note--ok" : "st-note st-note--danger"}>
              {verifyResult.ok
                ? t("ledger.verifyPassed", { count: verifyResult.checked_days })
                : t("ledger.verifyFailed", { count: verifyResult.errors.length })}
              {verifyResult.errors.length > 0 && (
                <ul style={{ marginTop: "var(--sp-2)", paddingLeft: "var(--sp-4)" }}>
                  {verifyResult.errors.map((issue, idx) => (
                    <li key={`${issue.code}-${idx}`}>
                      {t("ledger.issuesTitle")}：{issue.day ? `${issue.day} · ` : ""}
                      {issue.message}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      </section>

      <section className="st-card">
        <h2 className="st-card__title">封存与签名策略</h2>
        <div className="st-grid">
          <Input
            label="自动封存天数 (seal_after_days)"
            type="number"
            min={0}
            max={30}
            mono
            value={String(cfg.seal_after_days)}
            onChange={(e) => {
              const n = Number(e.target.value);
              patchLedger({
                seal_after_days: Number.isFinite(n) ? Math.max(0, Math.min(30, n)) : 2,
              });
            }}
          />
          <Input
            label="最小证据覆盖率 (min_evidence_coverage)"
            type="number"
            min={0}
            max={1}
            step={0.05}
            mono
            value={String(cfg.min_evidence_coverage)}
            onChange={(e) => {
              const n = Number(e.target.value);
              patchLedger({
                min_evidence_coverage: Number.isFinite(n) ? Math.max(0, Math.min(1, n)) : 0.6,
              });
            }}
          />
        </div>
        <Toggle
          checked={cfg.sign === "ssh"}
          onChange={(checked) => patchLedger({ sign: checked ? "ssh" : "off" })}
          label="SSH 签名封存 (off / ssh)"
          description="封存提交使用本机 SSH 密钥进行签名校验。"
        />
        <Toggle
          checked={cfg.timestamp === "ots"}
          onChange={(checked) => patchLedger({ timestamp: checked ? "ots" : "off" })}
          label="OpenTimestamps 时间戳锚定 (off / ots)"
          description={
            status?.git?.ots_available
              ? "检测到本机已安装 ots 客户端，可启用外部存在性锚定。"
              : "未检测到本机 ots 客户端，开启后将在可用时生效。"
          }
        />
        <Toggle
          checked={cfg.git === "auto"}
          onChange={(checked) => patchLedger({ git: checked ? "auto" : "off" })}
          label="自动写入本地 Git 账本"
          description="在本地隐藏仓库中记录每日哈希摘要与修订链。"
        />
      </section>

      <section className="st-card">
        <h2 className="st-card__title">最近哈希链记录</h2>
        {entries.length === 0 ? (
          <p className="st-card__sub">{t("common.empty")}</p>
        ) : (
          <div className="st-table-wrap">
            <table className="st-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>日期</th>
                  <th>操作</th>
                  <th>Root</th>
                  <th>{t("ledger.chainHead")}</th>
                  <th>时间</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((entry) => (
                  <tr key={`${entry.seq}-${entry.entry_hash}`}>
                    <td className="mono">{entry.seq}</td>
                    <td className="mono">{entry.day}</td>
                    <td>
                      <StatusBadge status={entry.op === "seal" ? "sealed" : entry.op === "purge" ? "purged" : "amended"} label={entry.op} />
                    </td>
                    <td className="mono" title={entry.root}>{truncate(entry.root, 12, "…")}</td>
                    <td className="mono" title={entry.entry_hash}>{truncate(entry.entry_hash, 12, "…")}</td>
                    <td className="mono">{entry.at.slice(0, 19).replace("T", " ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="st-card">
        <div className="st-card__head">
          <div>
            <h2 className="st-card__title">本地备份提示</h2>
            <p className="st-card__sub">建议定期导出加密或离线备份包。</p>
          </div>
          <Button
            size="sm"
            variant="secondary"
            icon={<Copy size={13} />}
            onClick={() => void handleCopyBackup()}
          >
            {t("common.copy")}
          </Button>
        </div>
        <pre className="st-code">{BACKUP_CMD}</pre>
      </section>
    </div>
  );
}
