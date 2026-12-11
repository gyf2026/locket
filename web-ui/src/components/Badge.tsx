import React from "react";

export type BadgeTone = "neutral" | "ok" | "warn" | "bad" | "cloud" | "local" | "accent" | "recording" | "dialogue" | "person" | "agent";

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
  recording: "lk-pill lk-pill-recording",
  dialogue: "lk-pill lk-pill-dialogue",
  person: "lk-pill lk-pill-person",
  agent: "lk-pill lk-pill-agent",
};

export function Badge({ tone = "neutral", children, className = "" }: BadgeProps) {
  return <span className={`${TONE_CLASS[tone]} ${className}`.trim()}>{children}</span>;
}
