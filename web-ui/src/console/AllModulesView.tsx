import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronRight, RefreshCw } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useViewActive } from "../components/KeepAlive";
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonCard } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import type {
  AccessStatus,
  DeviceInfo,
  FeatureState,
  InputsOverviewResponse,
  SettingsResponse,
  TokenInfo,
} from "../lib/types";
import { navigateTo } from "../router";
import { useConsole } from "./ConsoleContext";
import { isPhoneToken } from "./consoleHelpers";

type ScopeFilter = "all" | "enabled" | "disabled";

const SCENE_LABELS: Record<string, string> = {
  auto: "沿用已有配置",
  agent: "跨 Agent 协作",
  meetings: "会议转写",
  library: "图片目录索引",
  conversation: "设备语音接入",
  companion: "日常跟进",
};

export function AllModulesView() {
  const { t } = useI18n();
  const { isOwner } = useConsole();
  const active = useViewActive();
  const [scope, setScope] = useState<ScopeFilter>("all");
  const [loading, setLoading] = useState(true);
  const [features, setFeatures] = useState<FeatureState | null>(null);
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [devices, setDevices] = useState<DeviceInfo[] | null>(null);
  const [tokens, setTokens] = useState<TokenInfo[] | null>(null);
  const [inputs, setInputs] = useState<InputsOverviewResponse | null>(null);
  const [access, setAccess] = useState<AccessStatus | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    const [f, s, d, tok, inp, acc] = await Promise.all([
      isOwner ? apiGet<FeatureState>("/api/admin/features").catch(() => null) : Promise.resolve(null),
      apiGet<SettingsResponse>("/api/admin/settings").catch(() => null),
      apiGet<{ items: DeviceInfo[] }>("/api/admin/devices").catch(() => null),
      apiGet<{ items: TokenInfo[] }>("/api/admin/tokens").catch(() => null),
      apiGet<InputsOverviewResponse>("/api/admin/inputs").catch(() => null),
      apiGet<AccessStatus>("/api/admin/access").catch(() => null),
    ]);
    setFeatures(f);
    setSettings(s);
    setDevices(d?.items ?? null);
    setTokens(tok?.items ?? null);
    setInputs(inp);
    setAccess(acc);
    setLoading(false);
  }, [isOwner]);

  useEffect(() => {
    if (!active) return;
    void loadAll();
  }, [active, loadAll]);

  const rows = useMemo(() => {
    const activeTokens = tokens ? tokens.filter((item) => !item.revoked) : null;
    const agentTokens = activeTokens
      ? activeTokens.filter(
          (item) =>
            !isPhoneToken(item) &&
            item.client !== "macos" &&
            item.client !== "windows" &&
            item.client !== "desktop-console",
        )
      : null;
    const phoneOrDesktop = activeTokens
      ? activeTokens.filter(
          (item) => isPhoneToken(item) || item.client === "macos" || item.client === "windows",
        )
      : null;

    const totalDevices =
      devices !== null && phoneOrDesktop !== null ? devices.length + phoneOrDesktop.length : null;
    const micDesc = settings
      ? settings.sources.mic.status?.state === "local_client"
        ? t("由本机客户端录音")
        : settings.sources.mic.enabled
          ? t("内置麦克风已启用")
          : t("内置麦克风未启用")
      : t("麦克风状态未知");

    const asrComp = features?.components?.transcription;
    const asrReady = settings
      ? settings.asr.provider === "cloud"
        ? settings.asr.cloud.configured
        : Boolean(settings.asr.model)
      : null;

    const vpComp = features?.components?.voiceprint;
    const imgComp = features?.components?.images;
    const networkEnabled = access
      ? access.lan_enabled || access.tailscale.mode !== "off" || Boolean(access.public_url)
      : null;

    return [
      {
        key: "models",
        title: t("模型与任务"),
        description: t("语音转写、检索与播报、记忆整理"),
        href: "#/console/models",
        statusText:
          asrReady === null && !settings?.search
            ? t("状态未知")
            : asrReady
              ? t("转写模型已就绪")
              : asrComp?.selected
                ? t("转写模型待配置")
                : settings?.llm?.enabled
                  ? t("记忆整理已启用")
                  : t("按需启用"),
        enabled:
          asrReady === null && settings === null
            ? null
            : Boolean(asrReady || settings?.search?.semantic || settings?.llm?.enabled || asrComp?.selected),
      },
      {
        key: "agents",
        title: t("Agent 与授权"),
        description: t("本机一键、其他终端、个人 Agent"),
        href: "#/console/agents",
        statusText: agentTokens === null ? t("状态未知") : t("{0} 个接入", agentTokens.length),
        enabled: agentTokens === null ? null : agentTokens.length > 0,
      },
      {
        key: "voice",
        title: t("声纹管理"),
        description: t("录入、归属、测试与阈值"),
        href: "#/console/models?tab=voice",
        statusText: settings
          ? settings.speaker.enabled
            ? settings.speaker.enrolled
              ? t("已开启 · 已录入样本")
              : t("已开启 · 待录入样本")
            : t("未开启")
          : t("状态未知"),
        enabled:
          settings === null && vpComp === undefined
            ? null
            : Boolean(settings?.speaker?.enabled || vpComp?.selected),
      },
      {
        key: "sources",
        title: t("资料目录"),
        description: t("索引图片、核对内容、按 Agent 授权"),
        href: "#/console/sources",
        statusText: inputs ? t("{0} 个目录", inputs.roots?.length ?? 0) : t("状态未知"),
        enabled:
          inputs === null && imgComp === undefined
            ? null
            : Boolean((inputs?.roots?.length ?? 0) > 0 || inputs?.images_enabled || imgComp?.selected),
      },
      {
        key: "network",
        title: t("网络接入"),
        description: t("局域网、Tailscale 与公网访问"),
        href: "#/console/devices?tab=network",
        statusText: access
          ? access.lan_enabled
            ? t("局域网已开启")
            : access.tailscale.mode !== "off"
              ? `Tailscale ${access.tailscale.mode}`
              : access.public_url
                ? t("已配置公网地址")
                : t("仅本机回环")
          : t("状态未知"),
        enabled: networkEnabled,
      },
      {
        key: "devices",
        title: t("设备与采集"),
        description: t("添加设备、管理接收与收音设置"),
        href: "#/console/devices",
        statusText:
          totalDevices === null && settings === null
            ? t("状态未知")
            : `${totalDevices === null ? t("设备数未知") : t("{0} 台已登记", totalDevices)} · ${micDesc}`,
        enabled:
          totalDevices === null && settings === null
            ? null
            : Boolean((totalDevices ?? 0) > 0 || settings?.sources?.mic?.enabled),
      },
    ];
  }, [access, devices, features, inputs, settings, t, tokens]);

  const filtered = rows.filter((row) => {
    if (scope === "all") return true;
    if (row.enabled === null) return false;
    return scope === "enabled" ? row.enabled : !row.enabled;
  });

  if (loading && !settings && !access) {
    return <SkeletonCard lines={4} />;
  }

  const sceneText = features
    ? features.scenes.map((s) => t(SCENE_LABELS[s] ?? s)).join(t("、"))
    : isOwner
      ? t("暂未读取到场景状态")
      : t("场景配置仅限本人查看");

  return (
    <div className="space-y-4">
      <Card
        title={t("已选场景")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" onClick={() => void loadAll()}>
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("刷新")}</span>
            </Button>
            <Button size="sm" variant="primary" onClick={() => navigateTo("#/console/models?tab=scenes")}>
              <span>{t("管理场景与组件")}</span>
            </Button>
          </div>
        }
      >
        <p className="m-0 text-sm text-[var(--text-muted)]">{sceneText || t("未选择场景")}</p>
      </Card>

      <Card
        title={t("配置模块")}
        actions={
          <SegmentedControl<ScopeFilter>
            size="sm"
            role="group"
            ariaLabel={t("按开启状态筛选")}
            value={scope}
            onChange={setScope}
            options={[
              { value: "all", label: t("全部") },
              { value: "enabled", label: t("已开启") },
              { value: "disabled", label: t("未开启") },
            ]}
          />
        }
      >
        {filtered.length === 0 ? (
          <p className="m-0 text-sm text-[var(--text-muted)]">{t("没有符合条件的模块。")}</p>
        ) : (
          <div className="divide-y divide-[var(--border-hairline)]">
            {filtered.map((item) => (
              <button
                key={item.key}
                type="button"
                onClick={() => navigateTo(item.href)}
                className="flex w-full cursor-pointer items-center justify-between gap-3 py-3 text-left transition-colors hover:bg-[var(--accent-soft)]/50 px-2 rounded-lg"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-[var(--text-primary)]">{item.title}</span>
                    {item.enabled === null ? (
                      <Badge tone="neutral">{t("未知")}</Badge>
                    ) : item.enabled ? (
                      <Badge tone="ok">{t("已开启")}</Badge>
                    ) : (
                      <Badge tone="neutral">{t("未开启")}</Badge>
                    )}
                  </div>
                  <p className="m-0 mt-0.5 text-xs text-[var(--text-muted)]">{item.description}</p>
                </div>
                <div className="flex shrink-0 items-center gap-1.5 text-xs font-medium text-[var(--accent-fg)]">
                  <span>{item.statusText}</span>
                  <ChevronRight className="h-4 w-4" aria-hidden="true" />
                </div>
              </button>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
