import { Fragment, useMemo, useState } from "react";
import { usePrefs } from "../../app/prefs";
import {
  useRegisteredShortcuts,
  useShortcut,
  type ShortcutEntry,
  type ShortcutScope,
} from "../../app/shortcuts";
import { Badge } from "./Badge";
import { Kbd } from "./Button";
import { Overlay } from "./Overlay";
import { EmptyState } from "./States";

const SCOPE_ORDER: readonly ShortcutScope[] = [
  "global",
  "today",
  "memory",
  "archive",
  "detail",
  "search",
];

const SCOPE_LABELS: Record<ShortcutScope, string> = {
  global: "全局",
  today: "今日",
  memory: "记忆",
  archive: "封盘档案",
  detail: "详情",
  search: "搜索",
};

function isApplePlatform(): boolean {
  if (typeof navigator === "undefined") return true;
  return /mac|iphone|ipad|ipod/i.test(navigator.platform || navigator.userAgent);
}

function formatKeyPart(part: string, apple: boolean): string {
  const lower = part.toLowerCase();
  if (lower === "mod" || lower === "cmdorctrl") return apple ? "⌘" : "Ctrl";
  if (lower === "meta" || lower === "cmd" || lower === "command") return apple ? "⌘" : "Meta";
  if (lower === "ctrl" || lower === "control") return apple ? "⌃" : "Ctrl";
  if (lower === "alt" || lower === "option") return apple ? "⌥" : "Alt";
  if (lower === "shift") return apple ? "⇧" : "Shift";
  if (lower === "escape" || lower === "esc") return "Esc";
  if (lower === "space") return "Space";
  if (lower === "arrowleft") return "←";
  if (lower === "arrowright") return "→";
  if (lower === "arrowup") return "↑";
  if (lower === "arrowdown") return "↓";
  if (lower === "enter") return "↵";
  return part.length === 1 ? part.toUpperCase() : part;
}

function ComboKeys({ combo }: { combo: string }) {
  const apple = isApplePlatform();
  const steps = combo.trim().split(/\s+/).filter(Boolean);

  return (
    <span className="ui-shortcuts__keys">
      {steps.map((step, stepIndex) => {
        const parts = step.split("+").filter(Boolean);
        return (
          <Fragment key={`${step}-${stepIndex}`}>
            {stepIndex > 0 && (
              <span className="ui-field-hint" aria-hidden="true">
                →
              </span>
            )}
            {parts.map((part, partIndex) => (
              <Kbd key={`${part}-${partIndex}`}>{formatKeyPart(part, apple)}</Kbd>
            ))}
          </Fragment>
        );
      })}
    </span>
  );
}

export interface ShortcutHelpProps {
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  onClose?: () => void;
  shortcuts?: readonly ShortcutEntry[];
  title?: string;
}

export function ShortcutHelp({
  open: controlledOpen,
  onOpenChange,
  onClose,
  shortcuts: shortcutsProp,
  title = "键盘快捷键",
}: ShortcutHelpProps) {
  const { singleKeyShortcuts } = usePrefs();
  const registeredShortcuts = useRegisteredShortcuts();
  const [internalOpen, setInternalOpen] = useState(false);

  const isControlled = controlledOpen !== undefined;
  const open = isControlled ? controlledOpen : internalOpen;

  const setOpen = (next: boolean) => {
    if (!isControlled) {
      setInternalOpen(next);
    }
    onOpenChange?.(next);
    if (!next) {
      onClose?.();
    }
  };

  useShortcut(
    "global",
    "?",
    () => {
      setOpen(!open);
    },
    {
      description: "显示快捷键速查",
      group: "全局",
      enabled: !isControlled,
    },
  );

  const grouped = useMemo(() => {
    const source = shortcutsProp ?? registeredShortcuts;
    const seen = new Set<string>();
    const byScope = new Map<ShortcutScope, ShortcutEntry[]>();

    for (const entry of source) {
      if (!entry.enabled) continue;
      const dedupeKey = `${entry.scope}|${entry.combo}|${entry.description ?? ""}`;
      if (seen.has(dedupeKey)) continue;
      seen.add(dedupeKey);

      const bucket = byScope.get(entry.scope);
      if (bucket) {
        bucket.push(entry);
      } else {
        byScope.set(entry.scope, [entry]);
      }
    }

    return SCOPE_ORDER.filter((scope) => (byScope.get(scope)?.length ?? 0) > 0).map(
      (scope) => ({
        scope,
        label: SCOPE_LABELS[scope],
        items: byScope.get(scope) ?? [],
      }),
    );
  }, [shortcutsProp, registeredShortcuts]);

  return (
    <Overlay
      open={open}
      onClose={() => setOpen(false)}
      variant="dialog"
      size="md"
      title={title}
      description={
        singleKeyShortcuts
          ? "单键快捷键已启用；在输入框内不会触发单键操作。"
          : "单键快捷键已关闭；仅组合键与 Esc 保持可用。"
      }
    >
      {grouped.length === 0 ? (
        <EmptyState
          title="暂无已注册快捷键"
          reason="进入具体工作台视图后，可在此查看当前可用的键盘操作。"
        />
      ) : (
        <div className="ui-shortcuts">
          {grouped.map((group) => (
            <section key={group.scope} className="ui-shortcuts__group">
              <h3 className="ui-shortcuts__heading">{group.label}</h3>
              <ul className="ui-shortcuts__list">
                {group.items.map((item) => {
                  const paused = item.isSingleKey && !singleKeyShortcuts;
                  return (
                    <li key={item.id} className="ui-shortcuts__row">
                      <span>
                        {item.description ?? item.combo}{" "}
                        {paused && (
                          <Badge size="sm" variant="neutral">
                            已关闭
                          </Badge>
                        )}
                      </span>
                      <ComboKeys combo={item.combo} />
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </div>
      )}
    </Overlay>
  );
}
