import React, { useMemo, useRef, useState } from "react";
import clsx from "clsx";
import { PenLine, Send } from "lucide-react";
import { api } from "../../api/endpoints";
import { useShortcut } from "../../app/shortcuts";
import { Button, Kbd, Select, Textarea, useToast } from "../../components/ui";
import { t } from "../../copy";

const READ_ONLY_TITLE = "示例模式只读";
const TIERS: Array<{ value: "A" | "B" | "C"; label: string; title: string }> = [
  { value: "A", label: "A", title: "A 产出" },
  { value: "B", label: "B", title: "B 过程" },
  { value: "C", label: "C", title: "C 线索" },
];

export interface QuickLogProps {
  day: string;
  projects?: string[];
  onLogged?: () => void;
  readOnly?: boolean;
}

export const QuickLog: React.FC<QuickLogProps> = ({
  day,
  projects = [],
  onLogged,
  readOnly = false,
}) => {
  const { showToast } = useToast();
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const [text, setText] = useState("");
  const [project, setProject] = useState("general");
  const [tier, setTier] = useState<"A" | "B" | "C">("B");
  const [saving, setSaving] = useState(false);

  useShortcut(
    "today",
    "l",
    () => {
      if (readOnly) return;
      areaRef.current?.focus();
    },
    { group: "今天", description: t("shortcuts.items.quickNote"), enabled: !readOnly }
  );

  const projectOptions = useMemo(() => {
    const uniq = Array.from(new Set(projects.filter((p) => p && p.trim())));
    if (!uniq.includes("general")) uniq.unshift("general");
    return uniq.map((p) => ({
      value: p,
      label: p === "general" ? "通用" : p,
    }));
  }, [projects]);

  const handleSubmit = async () => {
    const clean = text.trim();
    if (!clean || readOnly || saving) return;

    const firstLine = clean.split(/\r?\n/)[0]?.slice(0, 80) || "";
    setSaving(true);
    try {
      await api.substrate.ingest({
        text: clean,
        title: firstLine,
        project,
        tier,
        day,
        kind: tier === "A" ? "manual_proof" : tier === "C" ? "open_loop" : "manual_note",
      });
      setText("");
      showToast({ message: t("today.quickNoteSaved"), tone: "ok" });
      onLogged?.();
    } catch {
      showToast({ message: t("common.saveFailed"), tone: "danger" });
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="td-card" aria-label={t("today.quickNote")}>
      <div className="td-card-head">
        <h2 className="td-card-title">
          <PenLine size={14} aria-hidden="true" />
          <span>{t("today.quickNote")}</span>
        </h2>
        <Kbd singleKey>l</Kbd>
      </div>

      <form
        className="td-quicklog"
        onSubmit={(e) => {
          e.preventDefault();
          void handleSubmit();
        }}
      >
        <Textarea
          ref={areaRef}
          rows={3}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              void handleSubmit();
            }
          }}
          placeholder="记下决策、踩坑或线索，⌘Enter 写入"
          aria-label={t("today.quickNote")}
          disabled={readOnly || saving}
          title={readOnly ? READ_ONLY_TITLE : undefined}
        />

        <div className="td-quicklog-row">
          <div className="td-quicklog-controls">
            <Select
              fieldClassName="td-quicklog-proj"
              value={project}
              onChange={(e) => setProject(e.target.value)}
              options={projectOptions}
              aria-label="关联项目"
              disabled={readOnly || saving}
            />
            <div className="td-tier-pills" role="group" aria-label="记录层级">
              {TIERS.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  className={clsx("td-tier-pill", tier === opt.value && "is-active")}
                  aria-pressed={tier === opt.value}
                  title={opt.title}
                  disabled={readOnly || saving}
                  onClick={() => setTier(opt.value)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          <Button
            type="submit"
            size="sm"
            variant="primary"
            icon={<Send size={13} />}
            loading={saving}
            disabled={readOnly || !text.trim()}
            title={readOnly ? READ_ONLY_TITLE : "⌘Enter 提交"}
            kbd="⌘↵"
            kbdSingleKey={false}
          >
            {t("today.quickNoteSubmit")}
          </Button>
        </div>
      </form>
    </section>
  );
};
