import React from "react";

export type BadgeTone = "neutral" | "ok" | "warn" | "bad" | "cloud" | "local" | "accent";

export interface BadgeProps {
  tone?: BadgeTone;
  children: React.ReactNode;
  className?: string;
}

const TONE_CLASS: Record<BadgeTone, string> = {
  neutral: "lk-pill",
  ok: "lk-pill lk-pill-ok",
  warn: "lk-pill lk-pill-warn",
  bad: "lk-pill lk-pill-bad",
  cloud: "lk-pill lk-pill-cloud",
  local: "lk-pill lk-pill-local",
  accent: "lk-pill lk-pill-accent",
};

export function Badge({ tone = "neutral", children, className = "" }: BadgeProps) {
  return <span className={`${TONE_CLASS[tone]} ${className}`.trim()}>{children}</span>;
}
