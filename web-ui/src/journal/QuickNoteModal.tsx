import { Squirrel } from "../components/Squirrel";
import { useState } from "react";
import { Loader2, PenLine } from "lucide-react";
import { Button } from "../components/Button";
import { useConfirm } from "../components/ConfirmDialog";
import { Modal } from "../components/Modal";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import { splitTags } from "../lib/format";
import { navigateTo } from "../router";

export interface QuickNoteModalProps {
  open: boolean;
  onClose: () => void;
  onCreated?: () => void;
}

type NoteMode = "fact" | "material";
const QUICK_TYPES = ["note", "todo", "decision", "progress", "blocker", "preference"] as const;

export function QuickNoteModal({ open, onClose, onCreated }: QuickNoteModalProps) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();

  const [mode, setMode] = useState<NoteMode>("fact");
  const [factType, setFactType] = useState<string>("note");
  const [text, setText] = useState("");
  const [entities, setEntities] = useState("");
  const [dueAt, setDueAt] = useState("");
  const [sensitive, setSensitive] = useState(false);
  const [saving, setSaving] = useState(false);
  const [receipt, setReceipt] = useState<{ id: number; text: string } | null>(null);

  const resetForm = () => {
    setReceipt(null);
    setMode("fact");
    setFactType("note");
    setText("");
    setEntities("");
    setDueAt("");
    setSensitive(false);
  };

  const handleClose = () => {
    if (saving) return;
    if (!receipt && (text.trim() || entities.trim() || dueAt.trim())) {
      void confirm({
        title: t("放弃未保存的修改？"),
        message: t("关闭后这些修改不会保存。"),
        confirmLabel: t("放弃修改"),
        danger: true,
      }).then((ok) => {
        if (!ok) return;
        resetForm();
        onClose();
      });
      return;
    }
    // 取消也要重置，下次打开不会带着上次填了一半的内容。
    resetForm();
    onClose();
  };

  const handleSubmit = async () => {
    const trimmed = text.trim();
    if (!trimmed || saving) return;
    setSaving(true);
    try {
      const sens = sensitive ? "sensitive" : "normal";
      if (mode === "fact") {
        const entList = splitTags(entities).map((name) => ({ name }));
        const { fact_id } = await apiPost<{ fact_id: number }>("/api/admin/context/fact", {
          type: factType,
          statement: trimmed,
          entities: entList,
          due_at: factType === "todo" ? dueAt.trim() || undefined : undefined,
          sensitivity: sens,
        });
        toast(t("已添加事实"));
        resetForm();
        onCreated?.();
        onClose();
        navigateTo(`#/journal/context?tab=facts&fact_id=${fact_id}`);
      } else {
        const { material_id } = await apiPost<{ material_id: number }>("/api/admin/context/report", {
          text: trimmed,
          sensitivity: sens,
        });
        setReceipt({ id: material_id, text: trimmed });
        onCreated?.();
      }
    } catch (err) {
      showError(err);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      hideCloseButton={saving}
      onClose={handleClose}
      title={
        <span className="inline-flex items-center gap-2 font-editorial text-lg">
          <PenLine className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
          <span>{t("记一条")}</span>
        </span>
      }
      maxWidthClass="max-w-lg"
      footer={receipt ? (
        <Button variant="primary" onClick={handleClose}>{t("完成")}</Button>
      ) : (
        <>
          <Button onClick={handleClose} disabled={saving}>
            {t("取消")}
          </Button>
          <Button variant="primary" onClick={() => void handleSubmit()} disabled={!text.trim() || saving}>
            {saving && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
            <span>{saving ? t("保存中…") : t("保存")}</span>
          </Button>
        </>
      )}
    >
      {receipt ? (
        <div className="space-y-3">
          <p className="font-medium"><Squirrel pose="saved" />{t("已保存为材料 #{0}", receipt.id)}</p>
          <p className="whitespace-pre-wrap break-words rounded-lg bg-[var(--bg-secondary)] p-3 text-sm">{receipt.text}</p>
          <p className="text-sm text-[var(--text-muted)]">{t("已进入整理队列，提取出的事实会显示在事实列表。")}</p>
        </div>
      ) : (
      <div className="space-y-4">
        <div className="flex items-center justify-between gap-2">
          <SegmentedControl<NoteMode>
            value={mode}
            onChange={setMode}
            options={[
              { value: "fact", label: t("直接记事实") },
              { value: "material", label: t("自由文本（待整理）") },
            ]}
          />
          <span className="text-xs text-[var(--text-muted)]">⌘/Ctrl + Enter</span>
        </div>

        {mode === "fact" && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("类型")}</span>
              <select
                value={factType}
                onChange={(e) => setFactType(e.target.value)}
                className="lk-input w-full text-sm"
              >
                {QUICK_TYPES.map((tp) => (
                  <option key={tp} value={tp}>
                    {t(
                      tp === "note"
                        ? "手记"
                        : tp === "todo"
                          ? "待办"
                          : tp === "decision"
                            ? "决定"
                            : tp === "progress"
                              ? "进展"
                              : tp === "blocker"
                                ? "阻塞"
                                : "偏好",
                    )}
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("关联对象（逗号分隔）")}</span>
              <input
                type="text"
                value={entities}
                onChange={(e) => setEntities(e.target.value)}
                placeholder={t("例如：Locket，王总")}
                className="lk-input w-full text-sm"
              />
            </label>
          </div>
        )}

        <label className="block space-y-1">
          <span className="text-xs font-medium text-[var(--text-muted)]">
            {mode === "fact" ? t("事实陈述") : t("原始记录正文")}
          </span>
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
              mode === "fact"
                ? t("写下明确结论、待办、偏好或进度…")
                : t("粘贴对话、备忘或大段文字，交由后台整理提取事实…")
            }
            className="lk-input w-full resize-y text-sm leading-relaxed"
          />
        </label>

        {mode === "fact" && factType === "todo" && (
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">{t("截止时间（可选）")}</span>
            <input
              type="text"
              value={dueAt}
              onChange={(e) => setDueAt(e.target.value)}
              placeholder="2026-12-15T18:00"
              className="lk-input w-full text-sm"
            />
          </label>
        )}

        <label className="flex items-center gap-2 text-xs text-[var(--text-muted)] cursor-pointer">
          <input
            type="checkbox"
            checked={sensitive}
            onChange={(e) => setSensitive(e.target.checked)}
          />
          <span>{t("标记为敏感内容（仅持 sensitive:read 权限的 Agent 可读）")}</span>
        </label>
      </div>
      )}
    </Modal>
  );
}
