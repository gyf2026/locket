import { useCallback, useRef, useState } from "react";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import type { LiveStatusState } from "../lib/useLiveStatus";

export type OrganizeMode = "new" | "materials" | "transcripts" | "preserve_user" | "full";

export interface OrganizeController {
  /** 本地正在提交整理请求。 */
  organizing: boolean;
  /** 服务端正在整理，或没有配置整理模型。 */
  busy: boolean;
  disabled: boolean;
  /** 按钮文案：失败后是「重试整理」。 */
  label: string;
  run: (mode?: OrganizeMode) => Promise<void>;
}

/**
 * 「立即整理」与「重建记忆库」的唯一实现：进度页和时间线页头共用同一个进行中状态，
 * 整理或重建完成后调用 onDone（外层据此刷新当前视图）并刷新实时状态。
 */
export function useOrganize(live: LiveStatusState, onDone?: () => void): OrganizeController {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const [organizing, setOrganizing] = useState(false);
  const running = useRef(false);

  const org = live.organize;
  const busy = Boolean(org?.busy) || organizing;
  const disabled = organizing || !org?.enabled || Boolean(org?.busy);

  const run = useCallback(async (mode: OrganizeMode = "new") => {
    if (running.current || !org?.enabled || org.busy) return;
    running.current = true;
    setOrganizing(true);
    try {
      if (mode === "preserve_user" || mode === "full") {
        const res = await apiPost<{
          ok: boolean;
          queued: boolean;
          mode: string;
          backup?: string;
        }>("/api/admin/organize/history", { mode });
        const msg = mode === "full"
          ? t("已自动备份并开始完全重建，正在从原始材料重新生成…")
          : t("已自动备份并开始重建记忆库，正在保留手动修改内容并重新生成…");
        toast(res.backup ? `${msg} (${res.backup})` : msg);
        onDone?.();
        return;
      }
      const res = await apiPost<{
        ok: boolean;
        summaries: number | null;
        profile?: number | null;
        recent_focus?: number | null;
        context_materials?: number | null;
        context_failed?: number | null;
      }>("/api/admin/organize", mode === "materials" || mode === "transcripts" ? { scope: mode } : {});
      if (mode === "materials") {
        toast(t("已整理 {0} 条材料", res.context_materials ?? 0));
        if (res.context_failed) toast(t("{0} 条材料整理失败", res.context_failed), true);
      } else if (mode === "transcripts") {
        toast(t("新增 {0} 条记忆", res.summaries ?? 0));
        if (res.profile === null || res.recent_focus === null) {
          toast(t("模型未能完成画像或近期关注整理。已保留之前的结果。"), true);
        }
      } else {
        const count = res.summaries ?? 0;
        const completed = [t("新增 {0} 条记忆", count)];
        if (res.context_materials) completed.push(t("已整理 {0} 条材料", res.context_materials));
        toast(completed.join(" · "));
        if (res.context_failed) toast(t("{0} 条材料整理失败", res.context_failed), true);
        if (res.profile === null || res.recent_focus === null) {
          toast(t("模型未能完成画像或近期关注整理。已保留之前的结果。"), true);
        }
      }
      onDone?.();
    } catch (err) {
      showError(err);
    } finally {
      await live.refreshNow();
      running.current = false;
      setOrganizing(false);
    }
  }, [live, onDone, org, showError, t, toast]);

  return {
    organizing,
    busy,
    disabled,
    label: busy ? t("整理中…") : t(org?.error ? "重试整理" : "立即整理"),
    run,
  };
}
