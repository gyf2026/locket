import { useCallback, useEffect, useState } from "react";
import { ChevronDown, Cpu, ExternalLink, Globe, QrCode, Smartphone, Trash2, Wifi } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { AccessStatus, DeviceInfo, PhoneAddResult } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";
import { useConsoleAction } from "./consoleHelpers";

type DevicesTab = "devices" | "network" | "phone";

export interface DevicesViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
  onRestart: () => Promise<void>;
}

export function DevicesView({ route, live, onRestart }: DevicesViewProps) {
  const { t, tb, lang } = useI18n();
  const confirm = useConfirm();
  const { toast } = useToast();
  const act = useConsoleAction(live);

  const rawTab = route.params.get("tab");
  const activeTab: DevicesTab =
    rawTab === "network" || rawTab === "phone" ? rawTab : "devices";

  const setTab = (next: DevicesTab) => {
    navigateTo(`#/console/devices?tab=${next}`);
  };

  const [devices, setDevices] = useState<DeviceInfo[]>([]);
  const [access, setAccess] = useState<AccessStatus | null>(null);
  const [loading, setLoading] = useState(true);

  // Devices tab state
  const [setupBase, setSetupBase] = useState("");
  const [setupUrl, setSetupUrl] = useState("");
  const [generatingSetup, setGeneratingSetup] = useState(false);
  const [approvalCode, setApprovalCode] = useState("");

  // Network tab state
  const [funnelConfirm, setFunnelConfirm] = useState(false);
  const [publicUrlInput, setPublicUrlInput] = useState("");

  // Phone tab state
  const [phoneName, setPhoneName] = useState("");
  const [phoneResult, setPhoneResult] = useState<PhoneAddResult | null>(null);

  const loadData = useCallback(async () => {
    try {
      const [devRes, accRes] = await Promise.all([
        apiGet<{ items: DeviceInfo[] }>("/api/admin/devices"),
        apiGet<AccessStatus>("/api/admin/access"),
      ]);
      setDevices(devRes.items ?? []);
      setAccess(accRes);
      setPublicUrlInput(accRes.public_url || "");
      const bases = accRes.xiaozhi_setup_bases ?? [];
      setSetupBase((prev) => (prev && bases.includes(prev) ? prev : bases[0] || ""));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Handlers: Devices
  const handleGenerateSetup = async () => {
    if (!setupBase) return;
    setGeneratingSetup(true);
    setSetupUrl("");
    try {
      const res = await act(() =>
        apiPost<{ url: string }>("/api/admin/devices/setup", { base: setupBase }),
      );
      if (res?.url) {
        setSetupUrl(res.url);
      }
    } finally {
      setGeneratingSetup(false);
    }
  };

  const handleApproveDevice = async () => {
    const res = await act(
      () => apiPost("/api/admin/devices/approve", { code: approvalCode.trim() }),
      t("设备已确认"),
    );
    if (res) {
      setApprovalCode("");
      await loadData();
    }
  };

  const handleRemoveDevice = async (deviceName: string) => {
    const ok = await confirm({
      title: t("移除"),
      message: t("移除 {0}?设备需要重新配对。", deviceName),
      confirmLabel: t("移除"),
      danger: true,
    });
    if (!ok) return;
    await act(() => apiPost("/api/admin/devices/remove", { name: deviceName }), t("已移除"));
    await loadData();
  };

  // Handlers: Network
  const handleToggleLan = async (enabled: boolean) => {
    await act(() => apiPost("/api/admin/access/lan", { enabled }));
    await loadData();
  };

  const handleSetTailscale = async (mode: "off" | "serve" | "funnel", confirmFlag = false) => {
    await act(
      () => apiPost("/api/admin/access/tailscale", { mode, confirm: confirmFlag }),
      mode === "off" ? t("已关闭") : t("已开启"),
    );
    await loadData();
  };

  const handleSavePublicUrl = async () => {
    await act(
      () => apiPost("/api/admin/access/public_url", { url: publicUrlInput.trim() }),
      t("已保存"),
    );
    await loadData();
  };

  // Handlers: Phone
  const handleGeneratePhoneQr = async () => {
    const res = await act(() =>
      apiPost<PhoneAddResult>("/api/admin/phone", { name: phoneName.trim() || "phone" }),
    );
    if (res) {
      setPhoneResult(res);
    }
  };

  if (loading && !access) {
    return (
      <Card title={t("设备与网络")}>
        <p className="m-0 text-sm text-[var(--text-muted)]">{t("加载中…")}</p>
      </Card>
    );
  }

  if (!access) return null;

  const bases = access.xiaozhi_setup_bases ?? [];
  const ts = access.tailscale;
  const remoteBases = Array.from(
    new Set([ts?.url, access.public_url].filter((u): u is string => Boolean(u && u.startsWith("https://")))),
  );
  const publicSetupBases = new Set(bases.filter((u) => u.startsWith("https://")));
  const hasLanSetup = bases.some((u) => u.startsWith("http://"));
  const funnelPorts = [8443, 10000, 443];
  const funnelFree = Boolean(
    ts && funnelPorts.some((p) => (ts.free_ports ?? []).includes(p) || p === ts.port),
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="m-0 text-xl font-semibold tracking-tight">{t("设备与网络")}</h1>
        <SegmentedControl<DevicesTab>
          value={activeTab}
          onChange={setTab}
          ariaLabel={t("设备与网络")}
          options={[
            { value: "devices", label: t("设备列表") },
            { value: "network", label: t("网络接入") },
            { value: "phone", label: t("添加手机") },
          ]}
        />
      </div>

      {/* TAB 1: DEVICES */}
      {activeTab === "devices" && (
        <div className="space-y-4">
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <Cpu className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("小智热点配网")}</span>
              </span>
            }
            subtitle={t("按小智将使用的网络选择配网地址。同一局域网可用本地地址，跨网可用公网 HTTPS。")}
          >
            {bases.length > 0 ? (
              <div className="space-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  <select
                    aria-label={t("配网接入地址")}
                    className="lk-input min-w-64 flex-1 text-sm"
                    value={setupBase}
                    onChange={(e) => {
                      setSetupBase(e.target.value);
                      setSetupUrl("");
                    }}
                  >
                    {bases.map((url) => (
                      <option key={url} value={url}>
                        {url}
                      </option>
                    ))}
                  </select>
                  <Button
                    variant="primary"
                    disabled={generatingSetup || !setupBase}
                    onClick={handleGenerateSetup}
                  >
                    {t("生成配网地址")}
                  </Button>
                </div>

                {setupUrl && (
                  <div className="space-y-2" aria-live="polite">
                    <CopyBox text={setupUrl} />
                    <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                      {t(
                        "连接小智的热点，在配网页的「高级选项」里把这个地址填入「自定义 OTA 地址」并保存，再选 Wi-Fi。首次连接后自动配对。地址须在 10 分钟内首次使用，只能配对一台设备。",
                      )}
                    </p>
                  </div>
                )}
              </div>
            ) : (
              <Banner
                tone="warn"
                actions={
                  <Button size="sm" onClick={() => setTab("network")}>
                    {t("网络接入")}
                  </Button>
                }
              >
                {t("请先启用局域网接入、Tailscale Funnel 或其他公网 HTTPS 隧道。")}
              </Banner>
            )}
          </Card>

          <Card
            title={t("确认新设备")}
            subtitle={t(
              "小智设备第一次连上 Locket 时,屏幕会显示并朗读 6 位激活码。输入后设备才能上传音频。",
            )}
          >
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                inputMode="numeric"
                maxLength={6}
                className="lk-input w-40 font-mono text-sm tracking-widest"
                placeholder={t("6 位激活码")}
                value={approvalCode}
                onChange={(e) => setApprovalCode(e.target.value)}
              />
              <Button variant="primary" onClick={handleApproveDevice}>
                {t("确认")}
              </Button>
            </div>
          </Card>

          <Card title={t("设备列表")}>
            {devices.length > 0 ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>{t("名称")}</th>
                      <th>{t("状态")}</th>
                      <th>{t("最近在线")}</th>
                      <th className="text-right">{t("操作")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {devices.map((dev) => (
                      <tr key={dev.device_id || dev.name}>
                        <td className="font-medium text-sm">{dev.name}</td>
                        <td>
                          {dev.approved ? (
                            <Badge tone="ok">{t("已确认")}</Badge>
                          ) : (
                            <Badge tone="warn">{t("待确认")}</Badge>
                          )}
                        </td>
                        <td className="text-xs tabular-nums text-[var(--text-muted)]">
                          {fmtTime(dev.last_seen_at, lang)}
                        </td>
                        <td className="text-right">
                          <Button
                            size="sm"
                            variant="danger"
                            onClick={() => handleRemoveDevice(dev.name)}
                          >
                            <Trash2 className="h-3 w-3" aria-hidden="true" />
                            <span>{t("移除")}</span>
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="m-0 text-sm text-[var(--text-muted)]">{t("还没有设备。")}</p>
            )}
          </Card>
        </div>
      )}

      {/* TAB 2: NETWORK */}
      {activeTab === "network" && (
        <div className="space-y-4">
          <p className="m-0 text-sm text-[var(--text-muted)]">
            {t("局域网和 HTTPS 都支持 ESP32 设备、手机等终端。")}
          </p>

          {access.restart_needed.length > 0 && (
            <Banner
              tone="warn"
              actions={
                <Button size="sm" variant="primary" onClick={onRestart}>
                  {t("重启服务")}
                </Button>
              }
            >
              {t("以下修改需要重启服务才会生效:")}
              {access.restart_needed.map((item) => tb(item)).join(t("、"))}
            </Banner>
          )}

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {/* LAN Access */}
            <Card
              title={
                <span className="flex items-center gap-1.5">
                  <Wifi className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                  <span>{t("局域网接入")}</span>
                </span>
              }
              actions={
                <Badge tone={access.lan_enabled ? "ok" : "neutral"}>
                  {access.lan_enabled ? t("已开启") : t("未开启")}
                </Badge>
              }
            >
              <div className="space-y-3">
                {access.host_locked && (
                  <Banner tone="info">
                    {access.in_container
                      ? t("容器里监听地址固定为 0.0.0.0,局域网设备可以直接访问宿主机的端口。")
                      : t("监听地址被环境变量 LOCKET_SERVER_HOST 固定,这里不能修改。")}
                  </Banner>
                )}

                <label className="inline-flex items-start gap-2 text-sm cursor-pointer">
                  <input
                    type="checkbox"
                    className="mt-0.5 shrink-0"
                    checked={access.lan_enabled}
                    disabled={access.host_locked}
                    onChange={(e) => handleToggleLan(e.target.checked)}
                  />
                  <span>{t("允许局域网设备接入。更改后需重启 Locket。")}</span>
                </label>

                {access.lan_enabled && access.lan_urls.length > 0 ? (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>{t("本机地址")}</th>
                          <th>{t("ESP32 音频地址")}</th>
                          <th>{t("小智配网地址")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {access.lan_urls.map((u) => (
                          <tr key={u.ip}>
                            <td className="font-mono text-xs">{u.ip}</td>
                            <td>
                              <code className="font-mono text-xs break-all">{u.ws}</code>
                            </td>
                            <td>
                              <code className="font-mono text-xs break-all">{u.ota}</code>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : access.lan_enabled ? (
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {t("没有检测到局域网地址。")}
                  </p>
                ) : null}

                {hasLanSetup && (
                  <div>
                    <Button size="sm" onClick={() => setTab("devices")}>
                      {t("生成小智局域网配网地址")}
                    </Button>
                  </div>
                )}
              </div>
            </Card>

            {/* HTTPS Remote Access */}
            <Card
              title={
                <span className="flex items-center gap-1.5">
                  <Globe className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                  <span>{t("HTTPS 远程接入")}</span>
                </span>
              }
              actions={
                <Badge tone={remoteBases.length > 0 ? "ok" : "neutral"}>
                  {remoteBases.length > 0 ? t("已配置") : t("未配置")}
                </Badge>
              }
            >
              <div className="space-y-4">
                {remoteBases.map((url) => {
                  const base = url.replace(/\/$/, "");
                  const hostType =
                    url === ts?.url && ts.mode === "serve" ? t("仅 Tailnet") : t("公网");
                  return (
                    <div
                      key={url}
                      className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3"
                    >
                      <div className="text-xs font-semibold text-[var(--text-primary)]">
                        {hostType}
                      </div>
                      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
                        <dt className="text-[var(--text-muted)]">{t("ESP32 音频地址")}</dt>
                        <dd className="m-0 font-mono break-all">
                          {base.replace(/^https:/, "wss:")}/ws/audio
                        </dd>
                        <dt className="text-[var(--text-muted)]">{t("小智配网地址")}</dt>
                        <dd className="m-0 font-mono break-all">{base}/xiaozhi/ota/</dd>
                      </dl>
                      {publicSetupBases.has(url) && (
                        <div>
                          <Button size="sm" onClick={() => setTab("devices")}>
                            {t("生成小智 HTTPS 配网地址")}
                          </Button>
                        </div>
                      )}
                    </div>
                  );
                })}

                <details className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)]">
                  <summary className="flex cursor-pointer items-center justify-between px-3.5 py-2.5 text-sm font-medium select-none">
                    <span>{t("配置 Tailscale Serve / Funnel")}</span>
                    <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                  </summary>
                  <div className="space-y-3 border-t border-[var(--border-hairline)] p-3.5 text-sm">
                    {access.in_container ? (
                      <p className="m-0 text-xs text-[var(--text-muted)]">
                        {t("容器里不能控制 Tailscale。请在宿主机上运行 tailscale serve,或用下面的「其他隧道」。")}
                      </p>
                    ) : !ts?.installed ? (
                      <p className="m-0 text-xs text-[var(--text-muted)]">
                        {t("没有检测到 Tailscale。")}{" "}
                        <a
                          href="https://tailscale.com/download"
                          target="_blank"
                          rel="noopener"
                          className="inline-flex items-center gap-1 text-[var(--accent)] hover:underline"
                        >
                          <span>{t("下载 Tailscale")}</span>
                          <ExternalLink className="h-3 w-3" aria-hidden="true" />
                        </a>
                        {t(",登录后刷新这个页面。")}
                      </p>
                    ) : !ts.running ? (
                      <p className="m-0 text-xs text-[var(--text-muted)]">
                        {(ts.error && tb(ts.error)) ||
                          t("Tailscale 没有运行或没有登录。请先打开 Tailscale。")}
                      </p>
                    ) : (
                      <div className="space-y-3">
                        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
                          <dt className="text-[var(--text-muted)]">{t("设备")}</dt>
                          <dd className="m-0 font-mono">{ts.dns_name || "—"}</dd>
                          <dt className="text-[var(--text-muted)]">{t("状态")}</dt>
                          <dd className="m-0">
                            <Badge
                              tone={
                                ts.mode === "off"
                                  ? "neutral"
                                  : ts.mode === "funnel"
                                    ? "warn"
                                    : "ok"
                              }
                            >
                              {ts.mode === "serve"
                                ? t("已开启(只有你的 tailnet 设备能访问)")
                                : ts.mode === "funnel"
                                  ? t("已开启 Funnel(公网可以访问)")
                                  : t("未开启")}
                            </Badge>
                          </dd>
                          <dt className="text-[var(--text-muted)]">{t("地址")}</dt>
                          <dd className="m-0 font-mono break-all">
                            {ts.url ? (
                              <a
                                href={ts.url}
                                target="_blank"
                                rel="noopener"
                                className="text-[var(--accent)] hover:underline"
                              >
                                {ts.url}
                              </a>
                            ) : (
                              "—"
                            )}
                          </dd>
                        </dl>

                        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                          {ts.port
                            ? t("Locket 使用 Tailscale 的 HTTPS 端口 {0}。", ts.port)
                            : t(
                                "Locket 会选一个没有被占用的 HTTPS 端口(优先 8443),不会改动你已有的 Tailscale Serve 和 Funnel 配置。",
                              )}
                        </p>

                        <div className="flex flex-wrap gap-2">
                          <Button
                            size="sm"
                            disabled={ts.mode === "serve"}
                            onClick={() => handleSetTailscale("serve", false)}
                          >
                            {t("开启 Serve（仅 Tailnet）")}
                          </Button>
                          {ts.mode !== "off" && (
                            <Button
                              size="sm"
                              variant="danger"
                              onClick={() => handleSetTailscale("off", false)}
                            >
                              {t("关闭")}
                            </Button>
                          )}
                        </div>

                        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                          {t(
                            "Serve 仅供能访问你的 Tailnet 的网络使用。普通外部 Wi-Fi 上的小智可用 Funnel 或其他公网隧道。",
                          )}
                        </p>

                        <div className="space-y-2 border-t border-[var(--border-hairline)] pt-2.5">
                          <h4 className="m-0 text-xs font-semibold">{t("公网访问(Funnel)")}</h4>
                          {ts.funnel_allowed ? (
                            <div className="space-y-2">
                              <label className="inline-flex items-start gap-2 text-xs leading-relaxed cursor-pointer">
                                <input
                                  type="checkbox"
                                  className="mt-0.5 shrink-0"
                                  checked={funnelConfirm}
                                  onChange={(e) => setFunnelConfirm(e.target.checked)}
                                />
                                <span>
                                  {t(
                                    "我了解，Funnel 会公开此地址。设备上传音频仍需有效令牌。",
                                  )}
                                </span>
                              </label>
                              {!funnelFree && (
                                <p className="m-0 text-xs text-[var(--warn-fg)]">
                                  {t(
                                    "Funnel 只能用 8443、10000、443 端口,它们都已经被别的服务使用。",
                                  )}
                                </p>
                              )}
                              <div>
                                <Button
                                  size="sm"
                                  disabled={ts.mode === "funnel" || !funnelFree}
                                  onClick={() => {
                                    if (!funnelConfirm) {
                                      toast(t("请先勾选确认"), true);
                                      return;
                                    }
                                    void handleSetTailscale("funnel", true);
                                  }}
                                >
                                  {t("开启 Funnel")}
                                </Button>
                              </div>
                            </div>
                          ) : (
                            <p className="m-0 text-xs text-[var(--text-muted)]">
                              {t(
                                "这台设备没有 Funnel 权限。需要时在 Tailscale 管理后台的访问策略里允许 funnel。",
                              )}
                            </p>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                </details>

                <details className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)]">
                  <summary className="flex cursor-pointer items-center justify-between px-3.5 py-2.5 text-sm font-medium select-none">
                    <span>{t("其他隧道(Cloudflare Tunnel 等)")}</span>
                    <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                  </summary>
                  <div className="space-y-2.5 border-t border-[var(--border-hairline)] p-3.5">
                    <p className="m-0 text-xs text-[var(--text-muted)]">
                      {t("将隧道转发到 {0}，然后填写它的公网地址。", `http://127.0.0.1:${access.port}`)}
                    </p>
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        className="lk-input min-w-56 flex-1 text-sm"
                        placeholder="https://locket.example.com"
                        value={publicUrlInput}
                        onChange={(e) => setPublicUrlInput(e.target.value)}
                      />
                      <Button onClick={handleSavePublicUrl}>{t("保存")}</Button>
                    </div>
                  </div>
                </details>
              </div>
            </Card>
          </div>
        </div>
      )}

      {/* TAB 3: PHONE */}
      {activeTab === "phone" && (
        <Card
          title={
            <span className="flex items-center gap-1.5">
              <Smartphone className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
              <span>{t("添加手机")}</span>
            </span>
          }
          subtitle={t(
            "生成一个只能上传音频的令牌和录音链接。用手机扫描二维码,在浏览器里打开即可录音。",
          )}
        >
          {access.https_url ? (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  maxLength={30}
                  className="lk-input w-56 text-sm"
                  placeholder={t("名称,如 iphone")}
                  value={phoneName}
                  onChange={(e) => setPhoneName(e.target.value)}
                />
                <Button variant="primary" onClick={handleGeneratePhoneQr}>
                  <QrCode className="h-4 w-4" aria-hidden="true" />
                  <span>{t("生成二维码")}</span>
                </Button>
              </div>

              {phoneResult && (
                <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4">
                  <img
                    src={phoneResult.qr}
                    alt={t("手机录音二维码")}
                    width={220}
                    height={220}
                    className="h-56 w-56 rounded-lg border border-[var(--border-hairline)] bg-white p-2"
                  />
                  <CopyBox text={phoneResult.url} label={t("或在手机上打开:")} />
                  <Banner tone="info">
                    {t(
                      "链接里含有令牌 {0},只显示这一次,不要发给别人。不用时在「Agent 与令牌」页吊销。",
                      phoneResult.name,
                    )}
                  </Banner>
                </div>
              )}
            </div>
          ) : (
            <Banner
              tone="warn"
              actions={
                <Button size="sm" onClick={() => setTab("network")}>
                  {t("网络接入")}
                </Button>
              }
            >
              {t("先开启 Tailscale 访问，或填写其他隧道的公网地址。")}
            </Banner>
          )}
        </Card>
      )}
    </div>
  );
}
