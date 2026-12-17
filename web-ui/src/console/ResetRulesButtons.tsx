import { Button } from "../components/Button";
import { useConfirm } from "../components/ConfirmDialog";
import { useI18n } from "../i18n";

export function ResetRulesButtons({ busy, group, section, onReset }: {
  busy: boolean;
  group: string;
  section: string;
  onReset: (all: boolean) => Promise<void>;
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const one = t("恢复该部分仓库规则");
  const all = t("恢复全部仓库规则");

  async function reset(entireGroup: boolean) {
    const title = entireGroup ? all : one;
    const ok = await confirm({
      title,
      message: entireGroup
        ? t("将用仓库最新规则替换「{0}」的所有分区，清除该组自定义规则和未保存修改。", group)
        : t("仅恢复「{0}」并清除这部分的未保存修改，其他分区保持不变。", section),
      confirmLabel: title,
      danger: true,
    });
    if (ok) await onReset(entireGroup);
  }

  return <>
    <Button disabled={busy} onClick={() => void reset(false)}>{one}</Button>
    <Button disabled={busy} onClick={() => void reset(true)}>{all}</Button>
  </>;
}
