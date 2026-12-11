import { useEffect, useState } from "react";
import { ArrowUpRight, AudioLines, Bot, Fingerprint, Mic, RefreshCw } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { SkeletonCard } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";

interface OverviewStats {
  agents: { configured: number; syncs_24h: number };
  transcripts: { segments_24h: number; queued: number; failed: number };
  sources: { configured: number; recording: number };
  voiceprints: { people: number };
}

export function OverviewView() {
  const { t, lang } = useI18n();
  const active = useViewActive();
  const [stats, setStats] = useState<OverviewStats | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let loading = false;

    async function refresh() {
      if (loading) return;
      loading = true;
      try {
        const next = await apiGet<OverviewStats>("/api/admin/overview", controller.signal);
        if (controller.signal.aborted) return;
        setStats(next);
        setFailed(false);
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      } finally {
        loading = false;
      }
    }

    void refresh();
    const interval = window.setInterval(() => void refresh(), 15000);
    return () => {
      controller.abort();
      window.clearInterval(interval);
    };
  }, [active, attempt]);

  const formatCount = new Intl.NumberFormat(lang === "en" ? "en-US" : "zh-CN");
  const count = (value: number | undefined) => value === undefined ? "—" : formatCount.format(value);
  const cards = [
    {
      title: "Agent 接入",
      href: "#/console/agents",
      icon: Bot,
      metrics: [
        { label: "已配置来源", value: stats?.agents.configured },
        { label: "近 24 小时同步次数", value: stats?.agents.syncs_24h, detail: "按已保存的 Agent 同步批次统计" },
      ],
    },
    {
      title: "声音转写",
      href: "#/journal/timeline?section=transcript",
      icon: AudioLines,
      metrics: [
        { label: "近 24 小时转写分段", value: stats?.transcripts.segments_24h, detail: "按录音时间统计已保存的转写" },
        { label: "待转写", value: stats?.transcripts.queued },
        { label: "转写失败", value: stats?.transcripts.failed, alert: Boolean(stats?.transcripts.failed), detail: "尚未重新转写成功的记录" },
      ],
    },
    {
      title: "声音来源",
      href: "#/console/devices",
      icon: Mic,
      metrics: [
        { label: "已配置声音来源", value: stats?.sources.configured },
        { label: "录音中", value: stats?.sources.recording },
      ],
    },
    {
      title: "声纹数量",
      href: "#/console/models?tab=voice",
      icon: Fingerprint,
      metrics: [
        { label: "已录入人数", value: stats?.voiceprints.people },
      ],
    },
  ];

  return (
    <div className="space-y-4">
      <h1 className="m-0 text-xl font-semibold tracking-tight">{t("概览")}</h1>
      {failed && (
        <Banner tone={stats ? "warn" : "bad"} actions={
          <Button size="sm" onClick={() => {
            setFailed(false);
            setAttempt((current) => current + 1);
          }}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            {t("重试")}
          </Button>
        }>
          {t(stats ? "概览暂时无法刷新，显示上次获取的数据。" : "暂时无法读取概览统计。")}
        </Banner>
      )}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {!stats && !failed ? Array.from({ length: 4 }, (_, index) => (
          <SkeletonCard key={index} lines={2} />
        )) : cards.map(({ title, href, icon: Icon, metrics }) => (
          <a
            key={title}
            href={href}
            className="lk-card group flex flex-col gap-4 p-4 text-[var(--text-primary)] no-underline transition-colors hover:border-[var(--accent)] focus-visible:outline-2 focus-visible:outline-[var(--accent)] sm:p-5"
          >
            <div className="flex items-center justify-between gap-3">
              <div className="flex min-w-0 items-center gap-2.5">
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--accent-soft)] text-[var(--accent-fg)]">
                  <Icon className="h-4 w-4" aria-hidden="true" />
                </span>
                <h2 className="m-0 text-base font-semibold">{t(title)}</h2>
              </div>
              <ArrowUpRight className="h-4 w-4 shrink-0 text-[var(--text-muted)] group-hover:text-[var(--accent-fg)]" aria-hidden="true" />
            </div>
            <dl className="m-0 grid grid-cols-1 gap-2 sm:min-h-24">
              {metrics.map(({ label, value, alert, detail }) => (
                <div key={label} title={detail ? t(detail) : undefined} className="flex items-center justify-between gap-3 border-t border-[var(--border-hairline)] pt-2">
                  <dt className="text-sm text-[var(--text-muted)]">{t(label)}</dt>
                  <dd className={`m-0 shrink-0 font-semibold tabular-nums ${alert ? "text-[var(--bad-fg)]" : ""}`}>
                    {count(value)}
                  </dd>
                </div>
              ))}
            </dl>
          </a>
        ))}
      </div>
    </div>
  );
}
