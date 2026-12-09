import { ConsoleLoadError } from "./ConsoleLoadError";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowRight, Cpu, Mic, Pause, Play, Radio, ShieldCheck, Users } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { OnboardingCard } from "../components/OnboardingCard";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtBytes, fmtTime, micStateLabel } from "../lib/format";
import type { InputSourceStatus, SettingsResponse } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo } from "../router";
import { OrganizeControl } from "./OrganizeControl";
import {
  inputDisplayName,
  inputStatusBadge,
  micStateTone,
  modeBadge,
  useConsoleAction,
} from "./consoleHelpers";

export interface OverviewViewProps {
  live: LiveStatusState;
}

export function OverviewView({ live }: OverviewViewProps) {
  const { t, tb, lang } = useI18n();
  const act = useConsoleAction(live);

  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [inputs, setInputs] = useState<InputSourceStatus[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busySource, setBusySource] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [s, inp] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        apiGet<{ items: InputSourceStatus[] }>("/api/admin/inputs").catch(() => ({ items: [] })),
      ]);
      setSettings(s);
      setInputs(inp.items ?? []);
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Refresh inputs when live status updates sources/mic state
  useEffect(() => {
    if (!live.status) return;
    apiGet<{ items: InputSourceStatus[] }>("/api/admin/inputs")
      .then((res) => setInputs(res.items ?? []))
      .catch(() => {});
  }, [live.status]);

  const status = live.status;

  const mergedInputs = useMemo(() => {
    const liveSources = new Map(
      (status?.sources ?? []).map((src) => [src.name, src]),
    );
    if (inputs.length > 0) {
      return inputs.map((item) => {
        const fromStatus = liveSources.get(item.name);
        return {
          ...item,
          online: fromStatus ? fromStatus.online : item.online,
          paused: fromStatus?.paused ?? item.paused,
          muted: fromStatus?.muted ?? item.muted,
          mode: fromStatus?.mode !== undefined ? fromStatus.mode : item.mode,
          last_audio_at:
            item.last_audio_at || fromStatus?.last_audio_at || fromStatus?.last_audio || null,
        };
      });
    }
    const fallback: InputSourceStatus[] = [];
    if (status?.mic) {
      fallback.push({
        name: "mic",
        kind: "mic",
        online: status.mic.running,
        paused: status.mic.paused,
        muted: false,
        mode: status.mic.state,
        last_audio_at: null,
        enabled: status.mic.enabled,
      });
    }
    for (const s of status?.sources ?? []) {
      if (s.name === "mic") continue;
      fallback.push({
        name: s.name,
        kind: s.kind,
        online: s.online,
        paused: Boolean(s.paused),
        muted: Boolean(s.muted),
        mode: s.mode ?? null,
        last_audio_at: s.last_audio_at ?? s.last_audio ?? null,
        enabled: true,
      });
    }
    return fallback;
  }, [inputs, status]);

  const usableInputs = mergedInputs.filter((i) => i.kind !== "mic" || i.enabled);
  const canPauseAll = usableInputs.some((i) => !i.paused);
  const canResumeAll = usableInputs.some((i) => i.paused);

  const togglePause = async (paused: boolean, source?: string) => {
    const key = source ?? "__all__";
    setBusySource(key);
    try {
      await act(
        () => apiPost("/api/admin/listening", source ? { paused, source } : { paused }),
        paused ? t("已暂停接收") : t("已恢复接收"),
      );
      await loadData();
    } finally {
      setBusySource(null);
    }
  };

  const handleEnableMic = async () => {
    setBusySource("mic");
    try {
      await act(() => apiPost("/api/admin/mic", { enabled: true }), t("已打开麦克风"));
      await loadData();
    } finally {
      setBusySource(null);
    }
  };

  if (loadFailed) return <ConsoleLoadError retry={loadData} loading={loading} />;

  if (loading && !status) {
    return (
      <Card title={t("概览")}>
        <p className="m-0 text-sm text-[var(--text-muted)]">{t("加载中…")}</p>
      </Card>
    );
  }

  const mic = status?.mic;
  const p = status?.pipeline ?? {};
  const inContainer = Boolean(status?.storage?.in_container ?? settings?.in_container);
  const showOnboarding = Boolean(
    status &&
      settings &&
      status.counts.segments === 0 &&
      status.counts.summaries === 0 &&
      !settings.llm.enabled &&
      !settings.asr.model,
  );
  const canEnableMic = Boolean(
    mic && !mic.enabled && mic.state !== "local_client" && !inContainer,
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="m-0 text-xl font-semibold tracking-tight">{t("概览")}</h1>
        {status?.serve && (
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <Badge tone="neutral">v{status.serve.version}</Badge>
            {status.serve.git_commit && (
              <Badge tone="neutral" className="font-mono">
                {status.serve.git_commit}
              </Badge>
            )}
            {status.serve.pid && (
              <Badge tone="neutral" className="font-mono">
                PID {status.serve.pid}
              </Badge>
            )}
          </div>
        )}
      </div>

      <OnboardingCard visible={showOnboarding} />

      {settings && !settings.llm.enabled && !showOnboarding && (
        <Card
          title={t("启用记忆整理与语音问答")}
          subtitle={t(
            "录音在本机转写。整理成摘要、交谈记忆和画像需要一个大模型,默认推荐云端服务商。没有配置时转写仍会保存并可检索。",
          )}
          actions={
            <Button variant="primary" onClick={() => navigateTo("#/console/models")}>
              <span>{t("去配置模型")}</span>
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Button>
          }
        >
          <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
            <span>{t("支持 GLM、DeepSeek、OpenAI、OpenRouter、本地 Ollama 或自定义 OpenAI 兼容接口。")}</span>
          </div>
        </Card>
      )}

      {/* 4-card precision status strip */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Card
          title={
            <span className="flex items-center gap-1.5 text-sm">
              <Mic className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
              <span>{t("电脑麦克风")}</span>
            </span>
          }
          actions={
            mic?.state === "listening" ? (
              <Button
                size="sm"
                disabled={busySource !== null}
                onClick={() => togglePause(true, "mic")}
              >
                <Pause className="h-3 w-3" aria-hidden="true" />
                <span>{t("暂停麦克风")}</span>
              </Button>
            ) : mic?.state === "paused" ? (
              <Button
                size="sm"
                variant="primary"
                disabled={busySource !== null}
                onClick={() => togglePause(false, "mic")}
              >
                <Play className="h-3 w-3" aria-hidden="true" />
                <span>{t("恢复麦克风")}</span>
              </Button>
            ) : canEnableMic ? (
              <Button
                size="sm"
                variant="primary"
                disabled={busySource !== null}
                onClick={() => void handleEnableMic()}
              >
                <Mic className="h-3 w-3" aria-hidden="true" />
                <span>{t("开启麦克风")}</span>
              </Button>
            ) : undefined
          }
        >
          <div className="space-y-1.5">
            {mic ? (
              <Badge tone={micStateTone(mic.state)}>{micStateLabel(mic.state, t)}</Badge>
            ) : (
              <Badge>—</Badge>
            )}
            {mic?.error && (
              <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                {tb(mic.error)}
              </p>
            )}
          </div>
        </Card>

        <Card
          title={
            <span className="flex items-center gap-1.5 text-sm">
              <Radio className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
              <span>{t("语音识别")}</span>
            </span>
          }
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/models?tab=asr")}>
              {t("设置")}
            </Button>
          }
        >
          <div className="flex flex-wrap items-center gap-2">
            {status ? modeBadge(status.privacy.asr.mode, t) : <Badge>—</Badge>}
            <span className="text-xs text-[var(--text-muted)]">
              {status ? tb(status.privacy.asr.detail) : "—"}
            </span>
          </div>
        </Card>

        <Card
          title={
            <span className="flex items-center gap-1.5 text-sm">
              <Cpu className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
              <span>{t("记忆整理")}</span>
            </span>
          }
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/models")}>
              {t("设置")}
            </Button>
          }
        >
          <div className="space-y-2.5">
            <div className="flex flex-wrap items-center gap-2">
              {status ? modeBadge(status.privacy.llm.mode, t) : <Badge>—</Badge>}
              <span className="text-xs text-[var(--text-muted)]">
                {status ? tb(status.privacy.llm.detail) : "—"}
              </span>
            </div>
            <OrganizeControl
              enabled={Boolean(settings?.llm.enabled)}
              live={live}
              onOrganized={() => void loadData()}
            />
          </div>
        </Card>

        <Card
          title={
            <span className="flex items-center gap-1.5 text-sm">
              <Users className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
              <span>{t("说话人")}</span>
            </span>
          }
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/models?tab=voice")}>
              {t("设置")}
            </Button>
          }
        >
          <div className="flex flex-wrap items-center gap-2">
            {status ? modeBadge(status.privacy.speaker.mode, t) : <Badge>—</Badge>}
            <span className="text-xs text-[var(--text-muted)]">
              {status ? tb(status.privacy.speaker.detail) : "—"}
            </span>
          </div>
        </Card>
      </div>

      {/* Unified Input Sources & Pipeline Panel */}
      <Card
        title={t("录音状态")}
        subtitle={t("查看收音、最近音频和转写队列")}
        actions={
          usableInputs.length > 0 ? (
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                disabled={!canPauseAll || busySource !== null}
                onClick={() => togglePause(true)}
              >
                {t("全部暂停")}
              </Button>
              <Button
                size="sm"
                variant="primary"
                disabled={!canResumeAll || busySource !== null}
                onClick={() => togglePause(false)}
              >
                {t("全部恢复")}
              </Button>
            </div>
          ) : undefined
        }
      >
        <div className="space-y-3">
          {mergedInputs.length > 0 ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>{t("名称")}</th>
                    <th>{t("类型")}</th>
                    <th>{t("状态")}</th>
                    <th>{t("最近音频")}</th>
                    <th className="text-right">{t("操作")}</th>
                  </tr>
                </thead>
                <tbody>
                  {mergedInputs.map((item) => {
                    const isMicOff = item.kind === "mic" && !item.enabled;
                    return (
                      <tr key={item.name}>
                        <td className="font-medium text-sm">{inputDisplayName(item.name, t)}</td>
                        <td className="text-xs font-mono text-[var(--text-muted)]">{item.kind}</td>
                        <td>{inputStatusBadge(item, t)}</td>
                        <td className="text-xs tabular-nums text-[var(--text-muted)]">
                          {fmtTime(item.last_audio_at, lang)}
                        </td>
                        <td className="text-right">
                          {!isMicOff && (
                            <Button
                              size="sm"
                              variant={item.paused ? "primary" : "default"}
                              disabled={busySource !== null}
                              onClick={() => togglePause(!item.paused, item.name)}
                            >
                              {item.paused ? t("恢复接收") : t("暂停接收")}
                            </Button>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="m-0 text-sm text-[var(--text-muted)]">{t("当前没有活跃输入源")}</p>
          )}

          <div className="flex flex-wrap items-center gap-4 border-t border-[var(--border-hairline)] pt-2.5 text-xs tabular-nums text-[var(--text-muted)]">
            <span>
              {t("识别队列 {0},已处理 {1},失败 {2},无语音 {3}", p.queued ?? 0, p.processed ?? 0, p.failed ?? 0, p.empty ?? 0)}
            </span>
          </div>
        </div>
      </Card>

      {/* Service & Data Panels */}
      {status && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          <Card
            title={
              <span className="flex items-center gap-1.5 text-sm">
                <ShieldCheck className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("服务")}</span>
              </span>
            }
          >
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
              <dt className="text-[var(--text-muted)]">{t("状态")}</dt>
              <dd className="m-0">
                {status.serve.running ? (
                  <Badge tone="ok">{t("运行中")}</Badge>
                ) : (
                  <Badge tone="bad">{t("未运行")}</Badge>
                )}
              </dd>
              <dt className="text-[var(--text-muted)]">{t("启动于")}</dt>
              <dd className="m-0 tabular-nums">{fmtTime(status.serve.started, lang)}</dd>
              <dt className="text-[var(--text-muted)]">{t("版本")}</dt>
              <dd className="m-0 font-mono text-xs self-center">{status.serve.version}</dd>
              <dt className="text-[var(--text-muted)]">{t("时区")}</dt>
              <dd className="m-0 font-mono text-xs self-center">{status.timezone}</dd>
            </dl>
          </Card>

          <Card title={<span className="text-sm">{t("数据")}</span>}>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm tabular-nums">
              <dt className="text-[var(--text-muted)]">{t("转写分段")}</dt>
              <dd className="m-0 font-medium">{status.counts.segments}</dd>
              <dt className="text-[var(--text-muted)]">{t("交谈 / 摘要")}</dt>
              <dd className="m-0 font-medium">
                {status.counts.conversations} / {status.counts.summaries}
              </dd>
              <dt className="text-[var(--text-muted)]">{t("Agent 观察")}</dt>
              <dd className="m-0 font-medium">{status.counts.observations}</dd>
              <dt className="text-[var(--text-muted)]">{t("录音")}</dt>
              <dd className="m-0 text-xs self-center">
                {t(
                  "{0} 段,{1}(保存 {2} 段)",
                  status.audio.files,
                  fmtBytes(status.audio.bytes),
                  status.audio.kept,
                )}
              </dd>
              <dt className="text-[var(--text-muted)]">{t("持久化")}</dt>
              <dd className="m-0">
                {status.storage.persistent ? (
                  <Badge tone="ok">{t("是")}</Badge>
                ) : (
                  <Badge tone="bad">{t("否")}</Badge>
                )}
              </dd>
            </dl>
          </Card>

          <Card title={<span className="text-sm">{t("最近")}</span>}>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm tabular-nums">
              <dt className="text-[var(--text-muted)]">{t("转写")}</dt>
              <dd className="m-0">{fmtTime(status.last.segment, lang)}</dd>
              <dt className="text-[var(--text-muted)]">{t("摘要")}</dt>
              <dd className="m-0">{fmtTime(status.last.summary, lang)}</dd>
              <dt className="text-[var(--text-muted)]">{t("交谈")}</dt>
              <dd className="m-0">{fmtTime(status.last.conversation, lang)}</dd>
              <dt className="text-[var(--text-muted)]">{t("画像")}</dt>
              <dd className="m-0">{fmtTime(status.last.profile, lang)}</dd>
            </dl>
          </Card>
        </div>
      )}
    </div>
  );
}
