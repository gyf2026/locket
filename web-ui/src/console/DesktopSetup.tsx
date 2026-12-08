import { useEffect, useState } from "react";
import { Download, ExternalLink, Laptop, Link2, Monitor, RefreshCw, ShieldCheck } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CopyBox } from "../components/CopyBox";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost, setAdminToken } from "../lib/api";
import type { AccessStatus, TailscaleStatus } from "../lib/types";
import { viaLabel } from "./consoleHelpers";

export type DesktopPlatform = "macos" | "windows";
type DesktopMode = "local" | "lan" | "tailscale" | "public";

const CLI_INSTALL_COMMANDS: Record<DesktopPlatform, string> = {
  macos: "curl -LsSf https://raw.githubusercontent.com/gyf2026/locket/main/install-recorder.sh | sh",
  windows: 'powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket/main/install-recorder.ps1 | iex"',
};

const DOWNLOADS = {
  macos: [
    { file: "recorder-locket-macos-arm64.zip", label: "下载 macOS · Apple 芯片" },
    { file: "recorder-locket-macos-x64.zip", label: "下载 macOS · Intel" },
  ],
  windows: [
    { file: "recorder-locket-windows-x64-setup.exe", label: "下载 Windows 安装程序 · x64" },
    { file: "recorder-locket-windows-x64.zip", label: "下载 Windows 便携版 · ZIP" },
  ],
};

const FUNNEL_PORTS = [8443, 10000, 443];

function downloadConfig(config: { name: string }) {
  const blob = new Blob([JSON.stringify(config, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = config.name + ".locket.json";
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
}

function pickInitialMode(access: AccessStatus): DesktopMode {
  const bases = access.desktop_bases;
  if (bases.some(item => item.via === "public" || item.via === "custom")) return "public";
  if (bases.some(item => item.via === "tailscale")) return "tailscale";
  if (bases.some(item => item.via === "lan")) return "lan";
  if (access.public_url || access.tailscale?.mode === "funnel" || (access.tailscale?.installed && access.tailscale?.running)) {
    return "public";
  }
  return "lan";
}

export function DesktopSetup({ platform, access, onCreated, onRefreshLive, onOpenNetwork, onRestart }: {
  platform: DesktopPlatform;
  access: AccessStatus;
  onCreated: () => Promise<void>;
  onRefreshLive: () => Promise<void>;
  onOpenNetwork: () => void;
  onRestart: () => Promise<void>;
}) {
  const { t } = useI18n();
  const { toast, showError } = useToast();

  const localBase = access.desktop_bases.find(item => item.via === "local")?.url ?? "";
  const lanBases = access.desktop_bases.filter(item => item.via === "lan");
  const tailscaleBases = access.desktop_bases.filter(item => item.via === "tailscale");
  const publicBases = access.desktop_bases.filter(item => item.via === "public" || item.via === "custom");
  const previewLanUrls = access.lan_urls.map(entry => entry.base || `http://${entry.ip}:${access.port}`);
  const ts = access.tailscale;
  const funnelFree = ts.mode === "funnel"
    || (ts.port != null && FUNNEL_PORTS.includes(ts.port))
    || Boolean(ts.free_ports?.some(port => FUNNEL_PORTS.includes(port)));
  const canAutoFunnel = !access.in_container && Boolean(ts.installed && ts.running && ts.funnel_allowed && funnelFree);

  const [mode, setMode] = useState<DesktopMode>(() => pickInitialMode(access));
  const [selectedLanUrl, setSelectedLanUrl] = useState(lanBases[0]?.url ?? previewLanUrls[0] ?? "");
  const [selectedPublicUrl, setSelectedPublicUrl] = useState(publicBases[0]?.url ?? "");
  const [name, setName] = useState("");
  const [consoleAccess, setConsoleAccess] = useState(false);
  const [creating, setCreating] = useState<"pair" | "config" | null>(null);
  const [pairingUrl, setPairingUrl] = useState("");

  // Inline setup states
  const [ownerToken, setOwnerToken] = useState("");
  const [generatedOwnerToken, setGeneratedOwnerToken] = useState("");
  const [protecting, setProtecting] = useState(false);
  const [funnelConfirm, setFunnelConfirm] = useState(false);
  const [publicUrlInput, setPublicUrlInput] = useState(access.public_url || "");
  const [savingPublicUrl, setSavingPublicUrl] = useState(false);
  const [dockerLanInput, setDockerLanInput] = useState(access.docker_lan_url || "");
  const [savingDockerLan, setSavingDockerLan] = useState(false);
  const [switchingServe, setSwitchingServe] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    const candidateLan = lanBases.map(item => item.url);
    const lanPool = candidateLan.length > 0 ? candidateLan : previewLanUrls;
    if (lanPool.length > 0 && !lanPool.includes(selectedLanUrl)) {
      setSelectedLanUrl(lanPool[0]);
    } else if (lanPool.length === 0 && selectedLanUrl) {
      setSelectedLanUrl("");
    }
  }, [lanBases, previewLanUrls, selectedLanUrl]);

  useEffect(() => {
    if (publicBases.length > 0 && !publicBases.some(item => item.url === selectedPublicUrl)) {
      setSelectedPublicUrl(publicBases[0].url);
    } else if (publicBases.length === 0 && selectedPublicUrl) {
      setSelectedPublicUrl("");
    }
  }, [publicBases, selectedPublicUrl]);

  useEffect(() => {
    if (mode === "local" && (access.in_container || !localBase)) {
      setMode(pickInitialMode(access));
    } else if (mode === "tailscale" && tailscaleBases.length === 0) {
      setMode(pickInitialMode(access));
    }
  }, [access, localBase, mode, tailscaleBases.length]);

  useEffect(() => {
    setPublicUrlInput(access.public_url || "");
  }, [access.public_url]);

  useEffect(() => {
    setDockerLanInput(access.docker_lan_url || "");
  }, [access.docker_lan_url]);

  useEffect(() => {
    setPairingUrl("");
  }, [mode, selectedLanUrl, selectedPublicUrl, name, consoleAccess]);

  const Icon = platform === "macos" ? Laptop : Monitor;

  const readyBase = mode === "local"
    ? localBase
    : mode === "lan"
      ? (lanBases.find(item => item.url === selectedLanUrl)?.url ?? lanBases[0]?.url ?? "")
      : mode === "tailscale"
        ? (tailscaleBases[0]?.url ?? "")
        : (publicBases.find(item => item.url === selectedPublicUrl)?.url ?? publicBases[0]?.url ?? "");

  const canEnableLanInline = mode === "lan" && lanBases.length === 0 && !access.in_container && !access.host_locked && previewLanUrls.length > 0;
  const canAutoFunnelInline = mode === "public" && publicBases.length === 0 && access.require_access_token && canAutoFunnel;
  const targetLanUrl = previewLanUrls.includes(selectedLanUrl) ? selectedLanUrl : (previewLanUrls[0] ?? "");

  const handleRefreshDetection = async () => {
    setRefreshing(true);
    try {
      await onCreated();
    } finally {
      setRefreshing(false);
    }
  };

  const handleEnableProtection = async () => {
    if (protecting) return;
    setProtecting(true);
    try {
      const res = await apiPost<{ ok: boolean; name: string; token: string }>("/api/admin/access/enable_protection", {});
      setAdminToken(res.token);
      setGeneratedOwnerToken(res.token);
      await onCreated();
      await onRefreshLive();
      toast(t("已自动生成管理员令牌并开启鉴权"));
    } catch (err) {
      showError(err);
    } finally {
      setProtecting(false);
    }
  };

  const handleProtect = async () => {
    const token = ownerToken.trim();
    if (!token || protecting) return;
    setProtecting(true);
    try {
      await apiPost("/api/admin/access/require_token", {}, token);
      setAdminToken(token);
      setOwnerToken("");
      await onCreated();
      await onRefreshLive();
      toast(t("控制台已要求令牌"));
    } catch (err) {
      showError(err);
    } finally {
      setProtecting(false);
    }
  };

  const handleSavePublicUrl = async () => {
    if (savingPublicUrl) return;
    setSavingPublicUrl(true);
    try {
      await apiPost("/api/admin/access/public_url", { url: publicUrlInput.trim() });
      await onCreated();
      toast(t("已保存"));
    } catch (err) {
      showError(err);
    } finally {
      setSavingPublicUrl(false);
    }
  };

  const handleSaveDockerLan = async () => {
    if (savingDockerLan) return;
    setSavingDockerLan(true);
    try {
      await apiPost("/api/admin/access/docker_lan_url", { url: dockerLanInput.trim() });
      await onCreated();
      toast(t("已保存"));
    } catch (err) {
      showError(err);
    } finally {
      setSavingDockerLan(false);
    }
  };

  const handleSwitchServe = async () => {
    if (switchingServe) return;
    setSwitchingServe(true);
    try {
      await apiPost("/api/admin/access/tailscale", { mode: "serve", confirm: false });
      await onCreated();
      setMode("tailscale");
      toast(t("已开启"));
    } catch (err) {
      showError(err);
    } finally {
      setSwitchingServe(false);
    }
  };

  const runConfigAction = async (kind: "pair" | "config") => {
    if (creating) return;
    setCreating(kind);
    try {
      let targetBase = readyBase;
      let lanNewlyEnabled = false;
      let funnelNewlyEnabled = false;

      if (!targetBase && canEnableLanInline) {
        await apiPost("/api/admin/access/lan", { enabled: true });
        targetBase = targetLanUrl;
        lanNewlyEnabled = true;
      } else if (!targetBase && canAutoFunnelInline) {
        if (!funnelConfirm) {
          toast(t("请先勾选确认"), true);
          return;
        }
        const res = await apiPost<{ ok: boolean; tailscale: TailscaleStatus }>("/api/admin/access/tailscale", {
          mode: "funnel",
          confirm: true,
        });
        const funnelUrl = res.tailscale?.url;
        if (!funnelUrl) {
          throw new Error(t("Tailscale Funnel 已开启，但未获取到公网地址，请刷新后重试。"));
        }
        targetBase = funnelUrl;
        funnelNewlyEnabled = true;
      }

      if (!targetBase) return;

      if (kind === "pair") {
        const res = await apiPost<{ url: string }>("/api/admin/desktop/pair", {
          platform,
          name: name.trim(),
          base: targetBase,
          console: consoleAccess,
        });
        setPairingUrl(res.url);
        toast(
          lanNewlyEnabled
            ? t("已开启局域网接入并生成配对链接，请重启服务后在客户端配对")
            : funnelNewlyEnabled
              ? t("已自动开启 Tailscale Funnel 并生成配对链接")
              : t("一次性配对链接已生成"),
        );
      } else {
        const config = await apiPost<{ name: string }>("/api/admin/desktop/config", {
          platform,
          name: name.trim(),
          base: targetBase,
          console: consoleAccess,
        });
        downloadConfig(config);
        toast(
          lanNewlyEnabled
            ? t("已开启局域网接入并下载配置，请重启服务使其生效")
            : funnelNewlyEnabled
              ? t("已自动开启 Tailscale Funnel 并下载配置")
              : t("接入配置已下载"),
        );
      }
      await onCreated();
    } catch (err) {
      showError(err);
    } finally {
      setCreating(null);
    }
  };

  const showConfigForm = Boolean(readyBase) || canEnableLanInline || canAutoFunnelInline;

  const customPublicUrlSection = (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <input
          type="url"
          className="lk-input min-w-0 flex-1 text-sm"
          aria-label={t("自定义公网 HTTPS 地址（域名或 IP:端口）")}
          placeholder="https://locket.example.com:8443"
          value={publicUrlInput}
          onChange={event => setPublicUrlInput(event.target.value)}
        />
        <Button
          type="button"
          size="sm"
          disabled={savingPublicUrl || !publicUrlInput.trim()}
          onClick={() => void handleSavePublicUrl()}
        >
          {t("保存公网地址")}
        </Button>
      </div>
      <p className="m-0 text-xs text-[var(--text-muted)]">
        {t("支持填写反向代理、端口转发或内网穿透绑定的 HTTPS 公网域名/IP 与端口。")}
      </p>
    </div>
  );

  return (
    <Card title={
      <span className="inline-flex items-center gap-2">
        <Icon className="h-4 w-4" aria-hidden="true" />
        {t(platform === "macos" ? "接入 Mac 录音客户端" : "接入 Windows 录音客户端")}
      </span>
    }>
      <div className="space-y-5">
        {/* Step 1: Install desktop client (CLI primary, direct download secondary) */}
        <div className="space-y-2.5">
          <div className="space-y-1">
            <h3 className="m-0 text-sm font-semibold">{t("推荐：命令行一键安装（免系统安全拦截）")}</h3>
            <p className="m-0 text-xs text-[var(--text-muted)]">
              {t(platform === "macos"
                ? "在目标 Mac 的终端粘贴执行，自动安装到「应用程序」（启动台和聚焦搜索可见），升级时直接重跑即可。"
                : "在目标 Windows 的 PowerShell 粘贴执行，自动静默安装（生成桌面与开始菜单快捷方式，支持系统卸载），升级时直接重跑即可。")}
            </p>
          </div>
          <CopyBox text={CLI_INSTALL_COMMANDS[platform]} />
          <details className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-xs">
            <summary className="cursor-pointer font-medium text-[var(--text-muted)] select-none">
              {t("或者直接下载安装包（浏览器下载可能触发系统安全提示）")}
            </summary>
            <div className="mt-2.5 space-y-2">
              <div className="flex flex-wrap gap-2">
                {DOWNLOADS[platform].map(item => (
                  <a key={item.file} href={"/downloads/" + item.file} className="lk-btn px-3 py-1.5 text-sm">
                    <Download className="h-4 w-4" aria-hidden="true" /> {t(item.label)}
                  </a>
                ))}
              </div>
              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t(platform === "macos"
                  ? "未签名包经浏览器下载后会带有隔离标记，首次打开可能被 macOS「无法验证开发者」拦截；优先推荐使用上方命令行安装。"
                  : "未签名安装包经浏览器下载后，首次运行可能弹出 Windows SmartScreen 安全提示；优先推荐使用上方 PowerShell 命令安装。")}
              </p>
            </div>
          </details>
        </div>

        <p className="m-0 text-sm text-[var(--text-muted)]">
          {t("同一台电脑可直接在客户端选择「使用本机服务」。连接另一台设备时，下方生成一次性配对链接粘贴进客户端即可（也可下载配置文件）。")}
        </p>

        {/* Step 2: Connection / pairing */}
        <div className="space-y-4 border-t border-[var(--border-hairline)] pt-4">
          <label className="block space-y-1.5">
            <span className="text-sm font-medium">{t("客户端接入地址")}</span>
            <select
              className="lk-input block w-full text-sm"
              value={mode}
              onChange={event => {
                setMode(event.target.value as DesktopMode);
                setConsoleAccess(false);
              }}
            >
              {!access.in_container && localBase && (
                <option value="local">{t("本机")} · {localBase}</option>
              )}
              <option value="lan">
                {lanBases.length > 0
                  ? `${t("局域网")} · ${lanBases[0].url}`
                  : access.in_container
                    ? `${t("局域网")}（${t("未配置")}）`
                    : `${t("局域网")}（${t("未开启")}）`}
              </option>
              {tailscaleBases.length > 0 && (
                <option value="tailscale">{t("Tailscale（仅 Tailnet）")} · {tailscaleBases[0].url}</option>
              )}
              <option value="public">
                {publicBases.length > 0
                  ? `${t("公网")} · ${publicBases[0].url}`
                  : (access.public_url || ts.mode === "funnel") && !access.require_access_token
                    ? `${t("公网（含 Funnel）")}（${t("需启用令牌鉴权")}）`
                    : `${t("公网（含 Funnel）")}（${t("未配置")}）`}
              </option>
            </select>
          </label>

          {generatedOwnerToken && (
            <div className="space-y-2 rounded-lg border border-[var(--ok-border,var(--border-hairline))] bg-[var(--bg-canvas)] p-3.5">
              <Banner tone="ok">
                {t("已自动生成管理员令牌并开启公网访问保护（当前浏览器已自动登录），请妥善保存此令牌（仅显示一次）：")}
              </Banner>
              <CopyBox text={generatedOwnerToken} />
            </div>
          )}

          {/* Inline blockers / guidance when chosen mode is not yet ready */}
          {mode === "lan" && lanBases.length === 0 && (
            access.in_container ? (
              <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
                <p className="m-0 text-sm text-[var(--text-muted)]">
                  {t("当前为容器部署，尚未设置宿主机局域网地址。填写 Docker 宿主机 IP 与映射端口并保存后，即可生成局域网配对链接。")}
                </p>
                <div className="flex flex-wrap gap-2">
                  <input
                    className="lk-input min-w-0 flex-1 text-sm"
                    placeholder="http://192.168.1.20:8765"
                    value={dockerLanInput}
                    disabled={access.docker_lan_locked}
                    onChange={event => setDockerLanInput(event.target.value)}
                  />
                  <Button
                    type="button"
                    size="sm"
                    disabled={savingDockerLan || access.docker_lan_locked || !dockerLanInput.trim()}
                    onClick={() => void handleSaveDockerLan()}
                  >
                    {t("保存")}
                  </Button>
                </div>
              </div>
            ) : access.host_locked ? (
              <Banner tone="info">
                {t("监听地址被环境变量 LOCKET_SERVER_HOST 固定，无法通过页面开启局域网接入。")}
              </Banner>
            ) : previewLanUrls.length === 0 ? (
              <Banner tone="warn">
                {t("当前未检测到本机局域网 IP，无法生成局域网配置；可切换上方接入方式为「公网（含 Funnel）」。")}
              </Banner>
            ) : null
          )}

          {mode === "public" && publicBases.length === 0 && !access.require_access_token && (
            <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
              <Banner tone="warn">
                {(access.public_url || ts.mode === "funnel")
                  ? t("已检测到公网地址或 Tailscale Funnel，但公网访问需先启用访问令牌鉴权，开启后即可直接生成配对链接。")
                  : t("开启公网访问（包括 Tailscale Funnel 或自定义公网 HTTPS）前，请先启用访问令牌鉴权以保护控制台和数据。")}
              </Banner>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant="primary"
                  disabled={protecting}
                  onClick={() => void handleEnableProtection()}
                >
                  <ShieldCheck className="h-4 w-4" aria-hidden="true" />
                  {protecting ? t("正在开启…") : t("一键生成管理员令牌并开启鉴权")}
                </Button>
              </div>
              <details className="text-xs">
                <summary className="cursor-pointer font-medium text-[var(--text-muted)] select-none">
                  {t("已有管理员令牌？手动输入")}
                </summary>
                <div className="mt-2.5 space-y-2.5">
                  <p className="m-0 text-[var(--text-muted)]">
                    {t("在运行 Locket 的电脑终端创建 owner 令牌，再粘贴到下方启用并登录：")}
                  </p>
                  <CopyBox text="locket token add console-owner --scope owner" />
                  <div className="flex flex-wrap gap-2">
                    <input
                      className="lk-input min-w-48 flex-1 text-sm"
                      type="password"
                      autoComplete="off"
                      aria-label={t("owner 令牌")}
                      placeholder={t("owner 令牌")}
                      value={ownerToken}
                      onChange={event => setOwnerToken(event.target.value)}
                    />
                    <Button
                      type="button"
                      disabled={protecting || !ownerToken.trim()}
                      onClick={() => void handleProtect()}
                    >
                      {t("启用令牌鉴权并登录")}
                    </Button>
                  </div>
                </div>
              </details>
            </div>
          )}

          {mode === "public" && publicBases.length === 0 && access.require_access_token && !canAutoFunnel && (
            <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
              {!access.in_container && !ts.installed && (
                <Banner tone="info" actions={
                  <div className="flex flex-wrap gap-2">
                    <a
                      href="https://tailscale.com/download"
                      target="_blank"
                      rel="noreferrer"
                      className="lk-btn lk-btn-primary inline-flex items-center gap-1 px-2.5 py-1 text-xs no-underline"
                    >
                      <span>{t("下载 Tailscale")}</span>
                      <ExternalLink className="h-3 w-3" aria-hidden="true" />
                    </a>
                    <Button type="button" size="sm" disabled={refreshing} onClick={() => void handleRefreshDetection()}>
                      <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
                      <span>{t("刷新检测")}</span>
                    </Button>
                  </div>
                }>
                  {t("未检测到本机安装 Tailscale。如果使用 Tailscale Funnel，请先下载安装并登录 Tailscale，再点击「刷新检测」自动启用；也可以在下方直接填写你已有的公网 HTTPS 地址。")}
                </Banner>
              )}

              {!access.in_container && ts.installed && !ts.running && (
                <Banner tone="warn" actions={
                  <Button type="button" size="sm" variant="primary" disabled={refreshing} onClick={() => void handleRefreshDetection()}>
                    <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
                    <span>{t("刷新检测")}</span>
                  </Button>
                }>
                  {t("检测到已安装 Tailscale，但尚未运行或登录。请先打开并登录 Tailscale，然后点击「刷新检测」即可自动开启 Funnel；也可以在下方填写自定义公网 HTTPS 地址。")}
                </Banner>
              )}

              {!access.in_container && ts.installed && ts.running && !ts.funnel_allowed && (
                <Banner tone="warn" actions={
                  <Button type="button" size="sm" disabled={switchingServe} onClick={() => void handleSwitchServe()}>
                    {t("改用 Tailscale Serve（仅 Tailnet）")}
                  </Button>
                }>
                  {t("本机 Tailscale 已登录（{0}），但你的 tailnet 尚未开启 Funnel 权限。可在 Tailscale 后台开启 Funnel，或直接改用 Serve（同账号设备可用），或在下方填写公网 HTTPS 地址。", ts.dns_name || "Tailscale")}
                </Banner>
              )}

              {!access.in_container && ts.installed && ts.running && ts.funnel_allowed && !funnelFree && (
                <Banner tone="warn" actions={
                  <Button type="button" size="sm" disabled={switchingServe} onClick={() => void handleSwitchServe()}>
                    {t("改用 Tailscale Serve（仅 Tailnet）")}
                  </Button>
                }>
                  {t("Tailscale Funnel 仅支持 8443、10000、443 端口且当前均被占用。可释放端口后重试，或改用 Tailscale Serve，或在下方填写公网 HTTPS 地址。")}
                </Banner>
              )}

              <div className="space-y-1.5">
                <span className="block text-sm font-medium">{t("配置自定义公网 HTTPS 地址")}</span>
                {customPublicUrlSection}
              </div>
            </div>
          )}

          {/* Main pairing / config generation form */}
          {showConfigForm && (
            <form
              className="space-y-3"
              onSubmit={event => {
                event.preventDefault();
                void runConfigAction("pair");
              }}
            >
              {mode === "lan" && lanBases.length > 0 && access.restart_needed.length > 0 && (
                <Banner tone="warn" actions={
                  <Button type="button" size="sm" variant="primary" onClick={() => void onRestart()}>{t("重启服务")}</Button>
                }>
                  {t("刚开启局域网接入，请先重启 Locket 服务后再从其他电脑连接。")}
                </Banner>
              )}

              {canEnableLanInline && (
                <Banner tone="info">
                  {t("当前尚未开启局域网接入。填写下方设备名称并点击按钮后，将自动开启局域网接入（{0}）并生成配对链接；随后请重启 Locket 服务使其生效。", targetLanUrl)}
                </Banner>
              )}

              {canAutoFunnelInline && (
                <div className="space-y-2.5">
                  <Banner tone="info">
                    {t("检测到本机已安装并登录 Tailscale（{0}）。勾选确认并点击下方按钮后，将自动为你开启 Tailscale Funnel 公网访问并生成配对链接。", ts.dns_name || "Tailscale")}
                  </Banner>
                  <label className="flex items-start gap-2 text-xs leading-relaxed cursor-pointer">
                    <input
                      type="checkbox"
                      className="mt-0.5 shrink-0"
                      checked={funnelConfirm}
                      onChange={event => setFunnelConfirm(event.target.checked)}
                    />
                    <span>{t("我了解，开启 Tailscale Funnel 会公开此地址（所有请求仍需有效令牌）。")}</span>
                  </label>
                </div>
              )}

              {mode === "lan" && ((lanBases.length > 1) || (lanBases.length === 0 && previewLanUrls.length > 1)) && (
                <label className="block space-y-1.5">
                  <span className="text-sm font-medium">{t("选择局域网地址")}</span>
                  <select
                    className="lk-input block w-full text-sm"
                    value={targetLanUrl}
                    onChange={event => setSelectedLanUrl(event.target.value)}
                  >
                    {(lanBases.length > 0 ? lanBases.map(item => item.url) : previewLanUrls).map(url => (
                      <option key={url} value={url}>{url}</option>
                    ))}
                  </select>
                </label>
              )}

              {mode === "public" && publicBases.length > 1 && (
                <label className="block space-y-1.5">
                  <span className="text-sm font-medium">{t("选择公网接入地址")}</span>
                  <select
                    className="lk-input block w-full text-sm"
                    value={readyBase}
                    onChange={event => setSelectedPublicUrl(event.target.value)}
                  >
                    {publicBases.map(item => (
                      <option key={item.url} value={item.url}>{viaLabel(item.via, t)} · {item.url}</option>
                    ))}
                  </select>
                </label>
              )}

              <label className="block space-y-1.5">
                <span className="text-sm font-medium">{t("设备名称（选填）")}</span>
                <input
                  className="lk-input block w-full text-sm"
                  value={name}
                  pattern="[A-Za-z0-9_-]{1,24}"
                  placeholder={platform === "macos" ? "macbook" : "work-pc"}
                  onChange={event => setName(event.target.value)}
                  maxLength={24}
                />
              </label>

              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked disabled />
                <span>{t("上传录音（必选）")}</span>
              </label>

              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={consoleAccess}
                  onChange={event => setConsoleAccess(event.target.checked)}
                />
                <span>{t("访问管理后台（可选）")}</span>
              </label>

              <p className="m-0 text-xs text-[var(--text-muted)]">
                {mode === "local"
                  ? (!access.require_access_token
                    ? t("同一台电脑可直接在客户端选择「使用本机服务」，无需配对；本机地址（127.0.0.1）导入到其他电脑会无法连接。")
                    : t("当前已开启令牌鉴权，本机客户端也需通过配对链接或配置文件接入；此地址仅限本机使用（127.0.0.1）。"))
                  : t("一次性配对链接和配置文件均包含接入凭据，请只提供给你管理的客户端。")}
                {mode === "lan" && (" " + t("局域网 HTTP 会明文传输令牌，请仅在可信网络使用。"))}
                {!access.network_enabled && (" " + t("当前已暂停网络录音，请在收音设置中恢复。"))}
              </p>

              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="submit"
                  variant="primary"
                  disabled={creating !== null || (canAutoFunnelInline && !funnelConfirm)}
                >
                  <Link2 className="h-4 w-4" aria-hidden="true" />
                  {creating === "pair"
                    ? t("正在生成配对链接…")
                    : canEnableLanInline
                      ? t("开启局域网并生成配对链接")
                      : canAutoFunnelInline
                        ? t("自动开启 Funnel 并生成配对链接")
                        : t("生成一次性配对链接")}
                </Button>
                <Button
                  type="button"
                  disabled={creating !== null || (canAutoFunnelInline && !funnelConfirm)}
                  onClick={() => void runConfigAction("config")}
                >
                  <Download className="h-4 w-4" aria-hidden="true" />
                  {creating === "config" ? t("正在生成配置…") : t("改为下载 JSON 配置")}
                </Button>
                {mode === "public" && publicBases.length > 0 && (
                  <Button type="button" size="sm" variant="ghost" onClick={onOpenNetwork}>
                    {t("管理公网与 Tailscale 设置")}
                  </Button>
                )}
              </div>

              {pairingUrl && (
                <div aria-live="polite" className="space-y-2 rounded-lg border border-[var(--ok-border,var(--border-hairline))] bg-[var(--bg-canvas)] p-3.5">
                  <CopyBox text={pairingUrl} />
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {t("打开目标电脑上的 Locket 录音客户端，粘贴此配对链接并点击「配对并连接」。链接 10 分钟内有效，使用一次后立即失效。")}
                  </p>
                </div>
              )}

              {canAutoFunnelInline && (
                <details className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 text-xs">
                  <summary className="cursor-pointer font-medium text-[var(--text-muted)] select-none">
                    {t("或者使用自定义公网 HTTPS 地址（域名 / IP 端口）")}
                  </summary>
                  <div className="mt-2.5">{customPublicUrlSection}</div>
                </details>
              )}
            </form>
          )}
        </div>
      </div>
    </Card>
  );
}
