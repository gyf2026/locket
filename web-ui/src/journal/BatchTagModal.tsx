import { useState } from "react";
import { Loader2, Tags } from "lucide-react";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import { splitTags } from "../lib/format";
import type { MemoryItem } from "../lib/types";

export interface BatchTagModalProps {
  open: boolean;
  ids: string[];
  onClose: () => void;
  onUpdated: (items: MemoryItem[]) => void;
}

export function BatchTagModal({ open, ids, onClose, onUpdated }: BatchTagModalProps) {
  const { t } = useI18n();
  const { toast, showError } = useToast();

  const [addTopics, setAddTopics] = useState("");
  const [addPeople, setAddPeople] = useState("");
  const [removeTopics, setRemoveTopics] = useState("");
  const [removePeople, setRemovePeople] = useState("");
  const [saving, setSaving] = useState(false);

  const memoryIds = ids.filter((id) => id.startsWith("m:"));

  const resetForm = () => {
    setAddTopics("");
    setAddPeople("");
    setRemoveTopics("");
    setRemovePeople("");
  };

  const handleClose = () => {
    if (saving) return;
    // 取消也要清空，下次打开不会带着上次填了一半的内容。
    resetForm();
    onClose();
  };

  const handleSubmit = async () => {
    if (memoryIds.length === 0 || saving) return;
    setSaving(true);
    try {
      const res = await apiPost<{ updated: number; items: MemoryItem[] }>(
        "/api/admin/memories/batch_tag",
        {
          ids: memoryIds,
          add_topics: splitTags(addTopics),
          add_people: splitTags(addPeople),
          remove_topics: splitTags(removeTopics),
          remove_people: splitTags(removePeople),
        },
      );
      toast(t("已更新 {0} 条记忆标签", res.updated));
      resetForm();
      onUpdated(res.items || []);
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
          <Tags className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
          <span>{t("批量调整标签")}</span>
        </span>
      }
      maxWidthClass="max-w-md"
      footer={
        <>
          <Button onClick={handleClose} disabled={saving}>
            {t("取消")}
          </Button>
          <Button
            variant="primary"
            disabled={
              saving ||
              memoryIds.length === 0 ||
              !(addTopics.trim() || addPeople.trim() || removeTopics.trim() || removePeople.trim())
            }
            onClick={() => void handleSubmit()}
          >
            {saving && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
            <span>{t("应用到 {0} 条记忆", memoryIds.length)}</span>
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-[var(--text-muted)]">
          {t("批量标签只作用于已整理的记忆（不含原始转写分段），修改会记入修改历史。")}
        </p>
        <label className="block space-y-1">
          <span className="text-xs font-medium text-[var(--text-muted)]">{t("添加主题（逗号分隔）")}</span>
          <input
            type="text"
            value={addTopics}
            onChange={(e) => setAddTopics(e.target.value)}
            placeholder={t("例如：项目复盘")}
            className="lk-input w-full text-sm"
          />
        </label>
        <label className="block space-y-1">
          <span className="text-xs font-medium text-[var(--text-muted)]">{t("添加人物（逗号分隔）")}</span>
          <input
            type="text"
            value={addPeople}
            onChange={(e) => setAddPeople(e.target.value)}
            placeholder={t("例如：老李")}
            className="lk-input w-full text-sm"
          />
        </label>
        <label className="block space-y-1">
          <span className="text-xs font-medium text-[var(--text-muted)]">{t("移除主题（可选）")}</span>
          <input
            type="text"
            value={removeTopics}
            onChange={(e) => setRemoveTopics(e.target.value)}
            placeholder={t("留空表示不移除")}
            className="lk-input w-full text-sm"
          />
        </label>
        <label className="block space-y-1">
          <span className="text-xs font-medium text-[var(--text-muted)]">{t("移除人物（可选）")}</span>
          <input
            type="text"
            value={removePeople}
            onChange={(e) => setRemovePeople(e.target.value)}
            placeholder={t("留空表示不移除")}
            className="lk-input w-full text-sm"
          />
        </label>
      </div>
    </Modal>
  );
}
