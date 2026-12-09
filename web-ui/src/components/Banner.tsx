import React from "react";
import { AlertCircle, AlertTriangle, CheckCircle2, Info } from "lucide-react";

export type BannerTone = "info" | "warn" | "bad" | "ok";

export interface BannerProps {
  tone?: BannerTone;
  children: React.ReactNode;
  actions?: React.ReactNode;
  className?: string;
}

const TONE_CLASS: Record<BannerTone, string> = {
  info: "lk-banner lk-banner-info",
  warn: "lk-banner lk-banner-warn",
  bad: "lk-banner lk-banner-bad",
  ok: "lk-banner lk-banner-ok",
};

const TONE_ICON: Record<BannerTone, React.ReactNode> = {
  info: <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />,
  warn: <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />,
  bad: <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />,
  ok: <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />,
};

export function Banner({ tone = "info", children, actions, className = "" }: BannerProps) {
  return (
    <div
      role={tone === "bad" ? "alert" : "status"}
      className={`lk-anim-rise ${TONE_CLASS[tone]} flex flex-wrap items-start justify-between gap-3 ${className}`.trim()}
    >
      <div className="flex min-w-0 flex-1 items-start gap-2.5">
        {TONE_ICON[tone]}
        <div className="min-w-0 flex-1 leading-relaxed">{children}</div>
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  );
}
