import React, { useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  Eye,
  Play,
  RefreshCw,
  Settings2,
  Sparkles,
} from "lucide-react";
import { api } from "../../api/endpoints";
import { useRouter } from "../../app/router";
import { buildPath } from "../../app/routes";
import { useShortcut } from "../../app/shortcuts";
import {
  Button,
  Input,
  Overlay,
  Select,
  Skeleton,
  useToast,
} from "../../components/ui";
import { t } from "../../copy";
import type {
  CompilePreviewPayload,
  FolioDayV2,
  GatewayMasked,
  OnboardingDetectResponse,
  OnboardingLlmCandidate,
} from "../../types/api";

const READ_ONLY_TITLE = "示例模式只读";

export type CompileState = "NoMethod" | "Ready" | "Compiling" | "Done" | "Failed";

export interface DeriveCompileStateInput {
  gateway?: GatewayMasked | null;
  compiling?: boolean;
  succeeded?: boolean;
  error?: string | null;
}

const COMPILE_STAGES = [
  { label: "整理今日原料", pct: 20 },
  { label: "构建编译提示", pct: 42 },
  { label: "调用模型生成日报", pct: 74 },
  { label: "写入账本与校验", pct: 94 },
] as const;

export function isGatewayReady(gateway?: GatewayMasked | null): boolean {
  if (!gateway) return false;
  if (gateway.provider === "offline") return false;
  if (gateway.provider === "local_cli") {
    return Boolean((gateway.local_cli_command || "").trim());
  }
  if (gateway.has_api_key) return true;
  const url = (gateway.base_url || "").toLowerCase();
  const isLocal =
    url.includes("127.0.0.1") || url.includes("localhost") || url.includes("11434");
  return (
    gateway.provider === "openai_compatible" &&
    isLocal &&
    Boolean((gateway.model_folio || "").trim())
  );
}

export function deriveCompileState(input: DeriveCompileStateInput): CompileState {
  if (input.compiling) return "Compiling";
  if (input.error) return "Failed";
  if (input.succeeded) return "Done";
  if (!isGatewayReady(input.gateway)) return "NoMethod";
  return "Ready";
}

export interface MethodPanelProps {
  open: boolean;
  onClose: () => void;
  onConfigured: () => void;
  readOnly?: boolean;
}

export const MethodPanel: React.FC<MethodPanelProps> = ({
  open,
  onClose,
  onConfigured,
  readOnly = false,
}) => {
  const { showToast } = useToast();
  const [detectData, setDetectData] = useState<OnboardingDetectResponse | null>(null);
  const [loadingDetect, setLoadingDetect] = useState(false);
  const [saving, setSaving] = useState(false);
  const [provider, setProvider] = useState("openai_compatible");
  const [baseUrl, setBaseUrl] = useState("https://api.openai.com/v1");
  const [modelFolio, setModelFolio] = useState("gpt-4o-mini");
  const [apiKey, setApiKey] = useState("");

  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoadingDetect(true);
    void api.onboarding
      .detect()
      .then((res) => {
        if (active) setDetectData(res);
      })
      .catch(() => {
        if (active) setDetectData(null);
      })
      .finally(() => {
        if (active) setLoadingDetect(false);
      });
    return () => {
      active = false;
    };
  }, [open]);

  const applyCandidate = async (cand: OnboardingLlmCandidate) => {
    if (readOnly || saving) return;
    if (!cand.ready && cand.provider !== "local_cli") {
      setProvider(cand.provider || "openai_compatible");
      if (cand.base_url) setBaseUrl(cand.base_url);
      if (cand.model_folio) setModelFolio(cand.model_folio);
      return;
    }
    setSaving(true);
    try {
      await api.settings.updateGateway({
        provider: cand.provider,
        base_url: cand.base_url,
        model_folio: cand.model_folio,
        local_cli_command: cand.local_cli_command,
        keep_existing: true,
      });
      showToast({ message: `已切换至 ${cand.label}`, tone: "ok" });
      onConfigured();
      onClose();
    } catch {
      showToast({ message: t("common.saveFailed"), tone: "danger" });
    } finally {
      setSaving(false);
    }
  };

  const handleSaveManual = async (e: React.FormEvent) => {
    e.preventDefault();
    if (readOnly || saving) return;
    setSaving(true);
    try {
      await api.settings.updateGateway({
        provider,
        base_url: baseUrl.trim(),
        model_folio: modelFolio.trim(),
        api_key: apiKey.trim() || undefined,
        keep_existing: !apiKey.trim(),
      });
      setApiKey("");
      showToast({ message: t("common.saved"), tone: "ok" });
      onConfigured();
      onClose();
    } catch {
      showToast({ message: t("common.saveFailed"), tone: "danger" });
    } finally {
      setSaving(false);
    }
  };

  const candidates = detectData?.llm_candidates ?? [];

  return (
    <Overlay
      open={open}
      onClose={onClose}
      variant="dialog"
      size="md"
      title={t("today.chooseCompileMode")}
      description="选择已检测到的本地 CLI / Ollama，或直接填入 API Key。"
    >
      <div className="td-method-list">
        {loadingDetect ? (
          <Skeleton lines={2} height={36} delayMs={150} />
        ) : candidates.length > 0 ? (
          candidates.map((cand) => (
            <div key={cand.id} className="td-method-item">
              <div className="td-method-meta">
                <strong>{cand.label}</strong>
                <span className="td-card-meta">
                  {cand.model_folio || cand.local_cli_command || cand.provider}
                  {cand.source_note ? ` · ${cand.source_note}` : ""}
                </span>
              </div>
              <Button
                size="sm"
                variant={cand.ready ? "primary" : "secondary"}
                disabled={readOnly || saving}
                title={readOnly ? READ_ONLY_TITLE : undefined}
                onClick={() => void applyCandidate(cand)}
              >
                {cand.ready ? "使用" : "配置"}
              </Button>
            </div>
          ))
        ) : (
          <p className="td-muted">未检测到本地 CLI 或 Ollama，可直接填写下方 API Key。</p>
        )}
      </div>

      <form className="td-method-form" onSubmit={(e) => void handleSaveManual(e)}>
        <Select
          label="服务类型"
          value={provider}
          onChange={(e) => setProvider(e.target.value)}
          options={[
            { value: "openai_compatible", label: t("settings.compile.providerOpenAi") },
            { value: "gemini_native", label: t("settings.compile.providerGemini") },
            { value: "anthropic_native", label: t("settings.compile.providerAnthropic") },
          ]}
          disabled={readOnly || saving}
        />
        <Input
          label={t("settings.compile.baseUrlLabel")}
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
          mono
          disabled={readOnly || saving}
        />
        <Input
          label={t("settings.compile.modelLabel")}
          value={modelFolio}
          onChange={(e) => setModelFolio(e.target.value)}
          mono
          disabled={readOnly || saving}
        />
        <Input
          label={t("settings.compile.apiKeyLabel")}
          type="password"
          value={apiKey}
          onChange={(e) => setApiKey(e.target.value)}
          placeholder="sk-..."
          mono
          disabled={readOnly || saving}
        />
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <Button variant="ghost" size="sm" onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button
            type="submit"
            variant="primary"
            size="sm"
            loading={saving}
            disabled={readOnly || !modelFolio.trim()}
            title={readOnly ? READ_ONLY_TITLE : undefined}
          >
            {t("common.save")}
          </Button>
        </div>
      </form>
    </Overlay>
  );
};

export interface CompileButtonProps {
  day: string;
  gateway?: GatewayMasked | null;
  isCompiled?: boolean;
  readOnly?: boolean;
  onCompiled?: (folio: FolioDayV2) => void;
  onGatewayConfigured?: () => void;
}

export const CompileButton: React.FC<CompileButtonProps> = ({
  day,
  gateway,
  isCompiled = false,
  readOnly = false,
  onCompiled,
  onGatewayConfigured,
}) => {
  const { navigate } = useRouter();
  const { showToast } = useToast();
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [methodOpen, setMethodOpen] = useState(false);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewData, setPreviewData] = useState<CompilePreviewPayload | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  const [compiling, setCompiling] = useState(false);
  const [stageIdx, setStageIdx] = useState(0);
  const [succeeded, setSucceeded] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const state = deriveCompileState({
    gateway,
    compiling,
    succeeded,
    error: errorMsg,
  });

  useEffect(() => {
    if (!menuOpen) return;
    const onDocClick = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  useEffect(() => {
    if (!compiling) return;
    setStageIdx(0);
    const id = window.setInterval(() => {
      setStageIdx((prev) => Math.min(prev + 1, COMPILE_STAGES.length - 1));
    }, 1800);
    return () => window.clearInterval(id);
  }, [compiling]);

  const openPreview = async () => {
    setMenuOpen(false);
    setPreviewOpen(true);
    setPreviewLoading(true);
    try {
      const data = await api.folios.preview(day);
      setPreviewData(data);
    } catch {
      setPreviewData(null);
      showToast({ message: t("common.error"), tone: "danger" });
    } finally {
      setPreviewLoading(false);
    }
  };

  const runCompile = async (force = false) => {
    if (readOnly || compiling) return;
    if (!isGatewayReady(gateway)) {
      setMethodOpen(true);
      return;
    }
    setMenuOpen(false);
    setErrorMsg(null);
    setSucceeded(false);
    setCompiling(true);
    try {
      const res = await api.folios.compileDay(day, force);
      setSucceeded(true);
      onCompiled?.(res.folio);
      showToast({
        message: t("today.compileSuccess", { day }),
        tone: "ok",
        action: {
          label: "查看",
          onClick: () => navigate(buildPath({ name: "archive-day", day })),
        },
      });
      window.setTimeout(() => setSucceeded(false), 2500);
    } catch (err) {
      const reason = err instanceof Error ? err.message : t("common.unknown");
      setErrorMsg(reason);
    } finally {
      setCompiling(false);
    }
  };

  const runCompileWeek = async () => {
    if (readOnly || compiling) return;
    if (!isGatewayReady(gateway)) {
      setMethodOpen(true);
      return;
    }
    setMenuOpen(false);
    setErrorMsg(null);
    setCompiling(true);
    try {
      const res = await api.folios.compileDays(7, false);
      showToast({ message: `已编译近 7 天（${res.count} 份）`, tone: "ok" });
      if (res.folios.length > 0) {
        onCompiled?.(res.folios[0]);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : t("common.unknown"));
    } finally {
      setCompiling(false);
    }
  };

  useShortcut(
    "today",
    "c",
    () => {
      if (readOnly || compiling) return;
      if (state === "NoMethod") {
        setMethodOpen(true);
      } else {
        void runCompile(false);
      }
    },
    {
      group: "今天",
      description: t("shortcuts.items.compile"),
      enabled: !readOnly && !compiling,
    }
  );

  const primaryLabel =
    state === "Compiling"
      ? t("today.compiling")
      : state === "NoMethod"
        ? t("today.chooseCompileMode")
        : isCompiled
          ? t("today.recompileToday")
          : t("today.compileToday");

  const stage = COMPILE_STAGES[stageIdx];

  return (
    <div ref={wrapRef} className="td-compile">
      <div className="td-compile-split">
        <Button
          variant="primary"
          size="sm"
          icon={<Sparkles size={14} />}
          loading={compiling}
          disabled={readOnly}
          title={readOnly ? READ_ONLY_TITLE : undefined}
          kbd={state === "Compiling" ? undefined : "c"}
          onClick={() => {
            if (state === "NoMethod") {
              setMethodOpen(true);
            } else {
              void runCompile(false);
            }
          }}
        >
          {primaryLabel}
        </Button>
        <Button
          variant="primary"
          size="sm"
          className="td-compile-caret"
          aria-label="更多编译选项"
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          disabled={compiling}
          onClick={() => setMenuOpen((prev) => !prev)}
        >
          <ChevronDown size={14} aria-hidden="true" />
        </Button>
      </div>

      {menuOpen && (
        <div className="td-menu" role="menu">
          <button
            type="button"
            role="menuitem"
            className="td-menu-item"
            onClick={() => void openPreview()}
          >
            <Eye size={14} aria-hidden="true" />
            <span>预览原始输入</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="td-menu-item"
            disabled={readOnly}
            title={readOnly ? READ_ONLY_TITLE : undefined}
            onClick={() => void runCompile(true)}
          >
            <RefreshCw size={14} aria-hidden="true" />
            <span>强制重编</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="td-menu-item"
            disabled={readOnly}
            title={readOnly ? READ_ONLY_TITLE : undefined}
            onClick={() => void runCompileWeek()}
          >
            <Play size={14} aria-hidden="true" />
            <span>编译近 7 天</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="td-menu-item"
            onClick={() => {
              setMenuOpen(false);
              setMethodOpen(true);
            }}
          >
            <Settings2 size={14} aria-hidden="true" />
            <span>{t("today.chooseCompileMode")}</span>
          </button>
        </div>
      )}

      {state === "Compiling" && (
        <div className="td-progress-wrap td-compile-prog" aria-live="polite">
          <div className="td-progress-head">
            <span>{`步骤 ${stageIdx + 1}/4 · ${stage.label}`}</span>
            <span>{stage.pct}%</span>
          </div>
          <div className="td-progress-track">
            <div className="td-progress-bar" style={{ width: `${stage.pct}%` }} />
          </div>
        </div>
      )}

      {state === "Failed" && errorMsg && (
        <div className="td-compile-err" role="alert">
          <span>{t("today.compileFailed", { reason: errorMsg })}</span>
          <Button
            size="sm"
            variant="secondary"
            disabled={readOnly}
            title={readOnly ? READ_ONLY_TITLE : undefined}
            onClick={() => void runCompile(false)}
          >
            {t("common.retry")}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => void openPreview()}>
            {t("common.preview")}
          </Button>
        </div>
      )}

      <MethodPanel
        open={methodOpen}
        onClose={() => setMethodOpen(false)}
        onConfigured={() => {
          setErrorMsg(null);
          onGatewayConfigured?.();
        }}
        readOnly={readOnly}
      />

      <Overlay
        open={previewOpen}
        onClose={() => setPreviewOpen(false)}
        variant="dialog"
        size="lg"
        title={t("today.compilePreviewTitle")}
        description={t("today.compilePreviewDesc")}
      >
        {previewLoading ? (
          <Skeleton lines={4} height={18} delayMs={150} />
        ) : previewData ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div className="td-preview-stats">
              <span>{`A 产出: ${previewData.counts.tier_a}`}</span>
              <span>{`B 过程: ${previewData.counts.tier_b}`}</span>
              <span>{`C 线索: ${previewData.counts.tier_c}`}</span>
              <span>{`重点: ${previewData.counts.starred}`}</span>
              <span>{`剔除: ${previewData.counts.excluded}`}</span>
              <span>{`已过滤: ${previewData.counts.filtered}`}</span>
            </div>
            <pre className="td-preview-pre">{previewData.system_prompt}</pre>
            <pre className="td-preview-pre">
              {JSON.stringify(previewData.items, null, 2)}
            </pre>
          </div>
        ) : (
          <p className="td-muted">{t("common.empty")}</p>
        )}
      </Overlay>
    </div>
  );
};
