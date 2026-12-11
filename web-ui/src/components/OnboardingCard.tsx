import { useState } from "react";
import { ArrowRight, X } from "lucide-react";
import { OrganizeControl } from "../console/OrganizeControl";
import { useI18n } from "../i18n";
import type { StatusResponse } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo } from "../router";
import { Button } from "./Button";
import { Card } from "./Card";

const DISMISS_KEY = "locket-onboarding-dismissed";

function isDismissed(): boolean {
  try {
    return localStorage.getItem(DISMISS_KEY) === "1";
  } catch {
    return false;
  }
}

function nextStep(status: StatusResponse): { title: string; detail: string; route?: string; organize?: boolean } {
  if (status.counts.summaries + status.counts.conversations > 0) {
    return { title: "找回第一条记忆", detail: "在上下文与事实页搜索刚才录音或上报的内容。", route: "#/journal/context" };
  }
  if (status.counts.segments > 0) {
    return status.privacy.llm.mode === "off"
      ? { title: "配置记忆整理模型", detail: "转写已入库。配置模型后，就能把转写整理成可检索的记忆。", route: "#/journal/settings" }
      : { title: "整理第一条记忆", detail: "转写已入库，可以立即整理成可检索的记忆。", organize: true };
  }
  if (status.pipeline?.retryable) {
    return { title: "检查录音转写", detail: "录音已保存，转写失败。可以从转写结果页重新转写。", route: "#/journal/timeline?section=transcript" };
  }
  if (status.privacy.asr.mode === "off") {
    return { title: "配置语音识别", detail: "选择语音识别模型，就能开始转写录音。", route: "#/console/models?tab=asr" };
  }
  if (status.pipeline?.queued) {
    return { title: "等待第一次转写", detail: "录音已进入转写队列。" };
  }
  return { title: "录一段可以找回的内容", detail: "开启麦克风或上传一段录音。说一句带有好记关键词的话。",
    route: "#/console/devices?tab=capture" };
}

export function OnboardingCard({ live }: { live: LiveStatusState }) {
  const { t } = useI18n();
  const [dismissed, setDismissed] = useState(isDismissed);
  const status = live.status;
  if (!status || dismissed || status.counts.summaries + status.counts.conversations > 1) return null;

  function dismiss() {
    setDismissed(true);
    try {
      localStorage.setItem(DISMISS_KEY, "1");
    } catch {
      // The guide still closes for this visit.
    }
  }

  const next = nextStep(status);
  const route = next.route;

  return (
    <Card
      title={t("第一条记忆")}
      subtitle={t(next.detail)}
      actions={<Button size="sm" variant="ghost" onClick={dismiss} aria-label={t("收起引导")}><X className="h-4 w-4" /></Button>}
    >
      {route ? (
        <Button size="sm" variant="primary" onClick={() => {
          if (route === "#/journal/context") dismiss();
          navigateTo(route);
        }}>
          {t(next.title)}<ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
        </Button>
      ) : next.organize ? (
        <OrganizeControl live={live} enabled />
      ) : (
        <p className="m-0 text-sm">{t(next.title)}</p>
      )}
    </Card>
  );
}
