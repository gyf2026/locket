import { useState } from "react";
import { ArrowRight, Bot, Cpu, Mic, Sparkles, X } from "lucide-react";
import { useI18n } from "../i18n";
import { navigateTo } from "../router";
import { Button } from "./Button";
import { Card } from "./Card";

const DISMISS_KEY = "locket-onboarding-dismissed";

function isOnboardingDismissed(): boolean {
  try {
    return localStorage.getItem(DISMISS_KEY) === "1";
  } catch {
    return false;
  }
}

export interface OnboardingCardProps {
  visible: boolean;
}

export function OnboardingCard({ visible }: OnboardingCardProps) {
  const { t } = useI18n();
  const [dismissed, setDismissed] = useState(isOnboardingDismissed);

  if (!visible || dismissed) return null;

  const handleDismiss = () => {
    setDismissed(true);
    try {
      localStorage.setItem(DISMISS_KEY, "1");
    } catch {
      // Ignore storage errors
    }
  };

  const scenarios = [
    {
      key: "models",
      icon: Cpu,
      title: t("1. 配置语音识别与整理模型"),
      description: t("选择本机语音识别模型并配置记忆整理大模型，让录音自动转写并生成摘要。"),
      actionLabel: t("去配置模型"),
      hash: "#/console/models?tab=asr",
    },
    {
      key: "devices",
      icon: Mic,
      title: t("2. 开启录音或接入设备"),
      description: t("直接开启电脑麦克风，或接入桌面客户端、手机、小智与 ESP32 设备。"),
      actionLabel: t("前往录音与设备"),
      hash: "#/console/devices",
    },
    {
      key: "agents",
      icon: Bot,
      title: t("3. 连接你的 AI Agent"),
      description: t("一键配置本机 Claude Code、Codex、Kiro 等平台，或接入线上个人 Agent。"),
      actionLabel: t("连接外部 Agent"),
      hash: "#/console/agents",
    },
  ];

  return (
    <Card
      title={
        <span className="inline-flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
          <span>{t("快速开始：3 步用好 Locket")}</span>
        </span>
      }
      subtitle={t("你还没有录音转写和模型配置，可以从以下任意场景开始：")}
      actions={
        <Button
          size="sm"
          variant="ghost"
          onClick={handleDismiss}
          aria-label={t("不再提示")}
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
          <span>{t("收起引导")}</span>
        </Button>
      }
    >
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        {scenarios.map((item) => {
          const Icon = item.icon;
          return (
            <div
              key={item.key}
              className="flex flex-col justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5"
            >
              <div className="space-y-1.5">
                <div className="flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                  <Icon className="h-4 w-4 shrink-0 text-[var(--accent)]" aria-hidden="true" />
                  <span>{item.title}</span>
                </div>
                <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                  {item.description}
                </p>
              </div>
              <div>
                <Button size="sm" variant="primary" onClick={() => navigateTo(item.hash)}>
                  <span>{item.actionLabel}</span>
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                </Button>
              </div>
            </div>
          );
        })}
      </div>
    </Card>
  );
}
