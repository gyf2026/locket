import { useState } from "react";
import { Loader2, PenLine } from "lucide-react";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import { splitLines, splitTags } from "../lib/format";
import type { MemoryItem } from "../lib/types";

export interface QuickNoteModalProps {
  open: boolean;
  onClose: () => void;
  onCreated?: (item: MemoryItem) => void;
}

type NoteKind = "observation" | "activity";

export function QuickNoteModal({ open, onClose, onCreated }: QuickNoteModalProps) {
  const { t } = useI18n();
  const { toast, showError } = useToast();

  const [kind, setKind] = useState<NoteKind>("observation");
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [topics, setTopics] = useState("");
  const [people, setPeople] = useState("");
  const [myTodos, setMyTodos] = useState("");
  const [whereField, setWhereField] = useState("");
  const [nextSteps, setNextSteps] = useState("");
  const [saving, setSaving] = useState(false);

  const resetForm = () => {
    setKind("observation");
    setTitle("");
    setText("");
    setTopics("");
    setPeople("");
    setMyTodos("");
    setWhereField("");
    setNextSteps("");
  };

  const handleClose = () => {
    if (saving) return;
    onClose();
  };

  const handleSubmit = async () => {
    const trimmed = text.trim();
    if (!trimmed || saving) return;
    setSaving(true);
    try {
      const payload: Record<string, unknown> = {
        kind,
        title: title.trim(),
        text: trimmed,
        topics: splitTags(topics),
        people: splitTags(people),
      };
      if (kind === "observation") {
        payload.my_todos = splitLines(myTodos);
      } else {
        payload.where = whereField.trim();
        payload.next_steps = splitLines(nextSteps);
      }
      const created = await apiPost<MemoryItem>("/api/admin/memories/create", payload);
      toast(t("已记入记忆"));
      resetForm();
      onCreated?.(created);
      onClose();
    } catch (err) {
      showError(err);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={handleClose}
      title={
        <span className="inline-flex items-center gap-2 font-editorial text-lg">
          <PenLine className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
          <span>{t("记一条")}</span>
        </span>
      }
      maxWidthClass="max-w-lg"
      footer={
        <>
          <Button onClick={handleClose} disabled={saving}>
            {t("取消")}
          </Button>
          <Button variant="primary" onClick={() => void handleSubmit()} disabled={!text.trim() || saving}>
            {saving && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
            <span>{saving ? t("保存中…") : t("保存记忆")}</span>
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex items-center justify-between gap-2">
          <SegmentedControl<NoteKind>
            value={kind}
            onChange={setKind}
            options={[
              { value: "observation", label: t("随手记") },
              { value: "activity", label: t("活动记录") },
            ]}
          />
          <span className="text-xs text-[var(--text-muted)]">⌘/Ctrl + Enter</span>
        </div>

        <label className="block space-y-1">
          <span className="text-xs font-medium text-[var(--text-muted)]">{t("标题（可选）")}</span>
          <input
            type="text"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder={t("简短概括这条记忆")}
            className="lk-input w-full text-sm"
            maxLength={60}
          />
        </label>

        <label className="block space-y-1">
          <span className="text-xs font-medium text-[var(--text-muted)]">{t("正文内容")}</span>
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                e.preventDefault();
                void handleSubmit();
              }
            }}
            rows={4}
            placeholder={
              kind === "observation"
                ? t("写下你的想法、偏好、备忘或结论…")
                : t("记下刚完成的事和结果…")
            }
            className="lk-input w-full resize-y text-sm leading-relaxed"
          />
        </label>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">{t("主题标签（逗号分隔）")}</span>
            <input
              type="text"
              value={topics}
              onChange={(e) => setTopics(e.target.value)}
              placeholder={t("例如：工作，灵感")}
              className="lk-input w-full text-sm"
            />
          </label>
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">{t("人物标签（逗号分隔）")}</span>
            <input
              type="text"
              value={people}
              onChange={(e) => setPeople(e.target.value)}
              placeholder={t("例如：老王，小李")}
              className="lk-input w-full text-sm"
            />
          </label>
        </div>

        {kind === "observation" ? (
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">{t("待办事项（可选，每行一条）")}</span>
            <textarea
              value={myTodos}
              onChange={(e) => setMyTodos(e.target.value)}
              rows={2}
              placeholder={t("每行一条待办…")}
              className="lk-input w-full resize-y text-sm"
            />
          </label>
        ) : (
          <div className="space-y-3">
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("位置 / 上下文（可选）")}</span>
              <input
                type="text"
                value={whereField}
                onChange={(e) => setWhereField(e.target.value)}
                placeholder={t("项目路径、链接或文档名")}
                className="lk-input w-full text-sm"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("下一步（可选，每行一条）")}</span>
              <textarea
                value={nextSteps}
                onChange={(e) => setNextSteps(e.target.value)}
                rows={2}
                placeholder={t("每行一条后续计划…")}
                className="lk-input w-full resize-y text-sm"
              />
            </label>
          </div>
        )}
      </div>
    </Modal>
  );
}
