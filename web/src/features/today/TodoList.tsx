import React, { useEffect, useRef, useState } from "react";
import clsx from "clsx";
import { Check, CheckSquare, Plus, Trash2 } from "lucide-react";
import { api } from "../../api/endpoints";
import { useShortcut } from "../../app/shortcuts";
import { Button, IconButton, Input, Skeleton, useToast } from "../../components/ui";
import { t } from "../../copy";
import type { DailyTodoItem } from "../../types/api";

const FOLD_THRESHOLD = 8;
const READ_ONLY_TITLE = "示例模式只读";

export interface TodoListProps {
  day: string;
  todos: DailyTodoItem[];
  onChanged?: () => void;
  readOnly?: boolean;
  loading?: boolean;
}

export const TodoList: React.FC<TodoListProps> = ({
  day,
  todos,
  onChanged,
  readOnly = false,
  loading = false,
}) => {
  const { showToast } = useToast();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [items, setItems] = useState<DailyTodoItem[]>(todos);
  const [draft, setDraft] = useState("");
  const [adding, setAdding] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    setItems(todos);
  }, [todos]);

  useShortcut(
    "today",
    "n",
    () => {
      if (readOnly) return;
      inputRef.current?.focus();
    },
    { group: "今天", description: "添加今日待办", enabled: !readOnly }
  );

  const doneCount = items.filter((it) => it.done).length;
  const shouldFold = !expanded && items.length > FOLD_THRESHOLD;
  const visibleItems = shouldFold ? items.slice(0, FOLD_THRESHOLD) : items;
  const hiddenCount = items.length - visibleItems.length;

  const handleToggle = async (item: DailyTodoItem) => {
    if (readOnly) return;
    const prevDone = item.done;
    const nextDone = !prevDone;

    setItems((prev) =>
      prev.map((it) => (it.todo_id === item.todo_id ? { ...it, done: nextDone } : it))
    );

    try {
      await api.todos.toggle(item.todo_id, nextDone);
      onChanged?.();
      showToast({
        message: nextDone ? "已完成待办" : "已恢复未完成",
        tone: "ok",
        action: {
          label: t("common.undo"),
          onClick: () => {
            setItems((prev) =>
              prev.map((it) => (it.todo_id === item.todo_id ? { ...it, done: prevDone } : it))
            );
            void api.todos
              .toggle(item.todo_id, prevDone)
              .then(() => onChanged?.())
              .catch(() => {
                setItems((prev) =>
                  prev.map((it) => (it.todo_id === item.todo_id ? { ...it, done: nextDone } : it))
                );
                showToast({ message: t("common.error"), tone: "danger" });
              });
          },
        },
      });
    } catch {
      setItems((prev) =>
        prev.map((it) => (it.todo_id === item.todo_id ? { ...it, done: prevDone } : it))
      );
      showToast({ message: t("common.saveFailed"), tone: "danger" });
    }
  };

  const handleDelete = async (item: DailyTodoItem) => {
    if (readOnly) return;
    const prevList = items;
    setItems((prev) => prev.filter((it) => it.todo_id !== item.todo_id));

    try {
      await api.todos.remove(item.todo_id);
      onChanged?.();
      showToast({
        message: "已删除待办",
        tone: "neutral",
        action: {
          label: t("common.undo"),
          onClick: () => {
            void api.todos
              .add(item.day || day, item.text, item.project || "")
              .then((res) => {
                const created = res.todo ?? (res.todo_id ? (res as DailyTodoItem) : undefined);
                if (created && item.done) {
                  return api.todos.toggle(created.todo_id, true);
                }
                return undefined;
              })
              .then(() => onChanged?.())
              .catch(() => {
                setItems(prevList);
                showToast({ message: t("common.error"), tone: "danger" });
              });
          },
        },
      });
    } catch {
      setItems(prevList);
      showToast({ message: t("common.error"), tone: "danger" });
    }
  };

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = draft.trim();
    if (!text || readOnly || adding) return;

    setAdding(true);
    try {
      const res = await api.todos.add(day, text, "");
      const created = res.todo ?? (res.todo_id ? (res as DailyTodoItem) : undefined);
      if (created) {
        setItems((prev) => [...prev, created]);
      }
      setDraft("");
      onChanged?.();
    } catch {
      showToast({ message: t("common.saveFailed"), tone: "danger" });
    } finally {
      setAdding(false);
    }
  };

  return (
    <section className="td-card" aria-label={t("today.todo")}>
      <div className="td-card-head">
        <h2 className="td-card-title">
          <CheckSquare size={14} aria-hidden="true" />
          <span>{t("today.todo")}</span>
        </h2>
        <span className="td-card-meta">
          {items.length > 0
            ? t("today.todoDoneCount", { done: doneCount, total: items.length })
            : "0"}
        </span>
      </div>

      {loading && items.length === 0 ? (
        <Skeleton lines={3} height={14} delayMs={180} />
      ) : items.length === 0 ? (
        <p className="td-muted">{t("today.todoEmpty")}</p>
      ) : (
        <ul className="td-todo-list">
          {visibleItems.map((item) => (
            <li
              key={item.todo_id}
              className={clsx("td-todo-item", item.done && "is-done")}
            >
              <button
                type="button"
                className="td-todo-check"
                disabled={readOnly}
                title={readOnly ? READ_ONLY_TITLE : undefined}
                aria-pressed={item.done}
                onClick={() => void handleToggle(item)}
              >
                <span className="td-todo-box" aria-hidden="true">
                  {item.done && <Check size={11} strokeWidth={2.6} />}
                </span>
                <span className="td-todo-text">{item.text}</span>
              </button>
              {item.project && <span className="td-todo-proj">{item.project}</span>}
              <IconButton
                size="sm"
                className="td-todo-del"
                aria-label={t("today.todoDelete")}
                disabled={readOnly}
                title={readOnly ? READ_ONLY_TITLE : t("today.todoDelete")}
                onClick={() => void handleDelete(item)}
              >
                <Trash2 size={13} aria-hidden="true" />
              </IconButton>
            </li>
          ))}
        </ul>
      )}

      {items.length > FOLD_THRESHOLD && (
        <button
          type="button"
          className="td-fold-btn"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          {expanded ? t("common.collapse") : `另有 ${hiddenCount} 条`}
        </button>
      )}

      <form className="td-todo-add" onSubmit={(e) => void handleAdd(e)}>
        <Input
          ref={inputRef}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={t("today.todoAddPlaceholder")}
          aria-label={t("today.todo")}
          disabled={readOnly || adding}
          title={readOnly ? READ_ONLY_TITLE : undefined}
        />
        <Button
          type="submit"
          size="sm"
          variant="secondary"
          icon={<Plus size={14} />}
          loading={adding}
          disabled={readOnly || !draft.trim()}
          title={readOnly ? READ_ONLY_TITLE : undefined}
          kbd="n"
        >
          {t("common.add")}
        </Button>
      </form>
    </section>
  );
};
