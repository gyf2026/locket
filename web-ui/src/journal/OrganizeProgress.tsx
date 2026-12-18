import { Squirrel } from "../components/Squirrel";
import { useEffect } from "react";
import { Loader2 } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { useI18n } from "../i18n";
import { fmtTime } from "../lib/format";
import type { LiveStatusState } from "../lib/useLiveStatus";
import type { OrganizeController } from "./useOrganize";

export function OrganizeProgress({ live, organize }: {
  live: LiveStatusState;
  organize: OrganizeController;
}) {
  const { t, lang } = useI18n();
  const confirm = useConfirm();
  const { organize: org, refreshNow } = live;
  useEffect(() => { void refreshNow(); }, [refreshNow]);
  const full = t("立即重新整理全部材料（包含历史记忆）");
  const pending = Boolean(org && (org.pending || org.materials_pending || org.refresh_pending));
  const status = !org ? t("正在获取整理进度…")
    : !org.enabled ? t("先配置记忆整理模型")
    : organize.busy ? t("正在整理…")
    : pending ? t("等待整理") : t("没有待整理的内容");

  async function reorganizeAll() {
    if (await confirm({
      title: full,
      message: t("将按当前规则分批整理新材料和历史记忆，跳过已忽略的材料和手动编辑的摘要。可能产生较多模型调用费用。"),
      confirmLabel: t("确认重新整理"),
    })) await organize.run(true);
  }

  return (
    <div className="max-w-4xl space-y-4">
      <h1 className="font-editorial m-0 border-b border-[var(--border-hairline)] pb-3 text-2xl font-semibold"><Squirrel pose="read" busy={organize.busy} />{t("整理进度")}</h1>
      <Card title={<span className="flex items-center gap-2" role="status">
        {organize.busy && <Loader2 className="h-4 w-4 motion-safe:animate-spin" aria-hidden />}
        {status}
      </span>}>
        {org && <div className="space-y-3">
          <dl className="my-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
            {[
              [t("待整理材料（条）"), org.materials_pending ?? "—"],
              [t("待整理转写（句）"), org.pending],
              [t("待重整记忆（条）"), org.refresh_pending],
            ].map(([label, value]) => (
              <div key={label} className="flex items-center justify-between gap-1 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 sm:block">
                <dt className="text-sm text-[var(--text-muted)]">{label}</dt>
                <dd className="m-0 text-2xl font-semibold tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          {org.last_success_at && <div className="text-sm text-[var(--text-muted)]">{t("上次成功整理转写")} · {fmtTime(org.last_success_at, lang)}</div>}
          {org.error && (
            <Banner tone="bad">
              {t(org.error === "model" ? "上次整理失败，请检查整理模型连接后重试。" : "上次整理结果未能保存，请重试。")}
            </Banner>
          )}
          <div className="flex flex-wrap gap-3 text-sm">
            {!!org.materials_failed && <a className="text-[var(--accent-fg)] hover:underline" href="#/journal/overview">{t("{0} 条材料整理失败", org.materials_failed)}</a>}
            {!org.enabled && <a className="text-[var(--accent-fg)] hover:underline" href="#/journal/settings">{t("查看整理设置")}</a>}
          </div>
        </div>}
        {live.error && (
          <Banner tone="bad" className="mt-3" actions={<Button size="sm" onClick={() => void refreshNow()}>{t("刷新状态")}</Button>}>
            {t("整理进度可能已过时，请检查连接。")}
          </Banner>
        )}
      </Card>
      <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap">
        <Button variant="primary" disabled={organize.disabled || !pending} onClick={() => void organize.run()}>{t("立即整理新材料")}</Button>
        <Button disabled={organize.disabled} onClick={() => void reorganizeAll()}>{full}</Button>
      </div>
    </div>
  );
}
