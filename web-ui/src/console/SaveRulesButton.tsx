import { useState } from "react";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { useI18n } from "../i18n";

export function SaveRulesButton({ disabled, onSave }: {
  disabled: boolean;
  onSave: (history: boolean) => Promise<void>;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  function choose(history: boolean) {
    setOpen(false);
    void onSave(history);
  }
  const choice = "block w-full rounded-xl border border-[var(--border-hairline)] p-4 text-left text-sm hover:bg-[var(--bg-secondary)] focus-visible:outline-2";
  return (
    <>
      <Button variant="primary" disabled={disabled} onClick={() => setOpen(true)}>
        {t("保存整理规则")}
      </Button>
      <Modal open={open} onClose={() => setOpen(false)} title={t("选择整理规则的应用范围")}
        footer={<Button onClick={() => setOpen(false)}>{t("取消")}</Button>}>
        <div className="space-y-3">
          <button type="button" className={choice} disabled={disabled} onClick={() => choose(false)}>
            {t("仅应用于后续的整理")}
          </button>
          <button type="button" className={choice} disabled={disabled} onClick={() => choose(true)}>
            {t("重新整理历史材料，并应用于后续材料整理")}
            <span className="mt-1 block text-xs text-[var(--text-muted)]">
              {t("可能需要时间，材料较多时会分批整理")}
            </span>
          </button>
        </div>
      </Modal>
    </>
  );
}
