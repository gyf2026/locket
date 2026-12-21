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
  const preserveLabel = t("重建记忆库（保留手动修改和确认内容）");
  const fullLabel = t("完全重建（重新对原始材料做完整重建）");
  const pending = Boolean(org && (org.pending || org.materials_pending || org.refresh_pending));
  const materialsPending = Boolean(org && (org.materials_pending ?? 0) > 0);
  const transcriptsPending = Boolean(org && org.pending > 0);
  const status = !org ? t("正在获取整理进度…")
    : !org.enabled ? t("先配置记忆整理模型")
    : org.materials_paused ? t("材料整理模型暂时不可用，{0} 条材料等待整理。恢复后会自动继续。", org.materials_pending ?? 0)
    : organize.busy ? t("正在整理…")
    : pending ? t("等待整理") : t("没有待整理的内容");

  async function rebuildPreserve() {
    if (await confirm({
      title: preserveLabel,
      message: t("将先自动备份当前数据库，再按当前规则逐条更新。新结果保存前保留已有事实和录音摘要。你手动修改和确认的内容会保留；重新生成时模型会自行判断，有补充时允许融合，有冲突时以你修改过的版本为准。可能产生较多模型调用费用。"),
      confirmLabel: t("确认重建记忆库"),
    })) await organize.run("preserve_user");
  }

  async function rebuildFull() {
    if (await confirm({
      title: fullLabel,
      message: t("将先自动备份当前数据库，再清空所有自动整理结果（含之前修改或确认过的整理事实与自动摘要），仅保留原始录音、转写、Agent 原始材料和独立手记，从头重新完整整理。此操作不可撤销（可通过备份恢复）且可能产生较多模型调用费用。"),
      confirmLabel: t("确认完全重建"),
      danger: true,
    })) await organize.run("full");
  }

  return (
    <div className="max-w-4xl space-y-4">
      <h1 className="font-editorial m-0 border-b border-[var(--border-hairline)] pb-3 text-2xl font-semibold"><Squirrel pose="read" busy={organize.busy} />{t("整理进度")}</h1>
      <Card title={<span className="flex items-center gap-2" role="status">
        {organize.busy && <Loader2 className="h-4 w-4 motion-safe:animate-spin" aria-hidden />}
        {status}
      </span>}>
        {org && <div className="space-y-3">
          <div className="my-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="flex flex-col justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
              <div>
                <div className="text-sm text-[var(--text-muted)]">{t("待整理材料（条）")}</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums">{org.materials_pending ?? "—"}</div>
              </div>
              <Button variant="primary" size="sm" className="w-full" disabled={organize.disabled || !materialsPending} onClick={() => void organize.run("materials")}>
                {t("立即整理新材料")}
              </Button>
            </div>
            <div className="flex flex-col justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
              <div>
                <div className="text-sm text-[var(--text-muted)]">{t("待整理转写（句）")}</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums">{org.pending}</div>
              </div>
              <Button variant="primary" size="sm" className="w-full" disabled={organize.disabled || !transcriptsPending} onClick={() => void organize.run("transcripts")}>
                {t("立即整理")}
              </Button>
            </div>
            <div className="flex flex-col justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
              <div>
                <div className="text-sm text-[var(--text-muted)]">{t("待重整记忆（条）")}</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums">{org.refresh_pending}</div>
              </div>
              <div className="flex flex-col gap-2">
                <Button size="sm" className="w-full whitespace-normal text-center leading-snug" disabled={organize.disabled} onClick={() => void rebuildPreserve()}>
                  {preserveLabel}
                </Button>
                <Button variant="danger" size="sm" className="w-full whitespace-normal text-center leading-snug" disabled={organize.disabled} onClick={() => void rebuildFull()}>
                  {fullLabel}
                </Button>
              </div>
            </div>
          </div>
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
    </div>
  );
}
