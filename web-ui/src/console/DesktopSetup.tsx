import { useEffect, useRef, useState } from "react";
import { Download, Laptop, Link2, Monitor } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CheckboxRow } from "../components/CheckboxRow";
import { CopyBox } from "../components/CopyBox";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import type { AccessStatus } from "../lib/types";
import { useConsole } from "./ConsoleContext";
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

function pickInitialMode(access: AccessStatus): DesktopMode {
  const bases = access.desktop_bases;
  if (bases.some(item => item.via === "public" || item.via === "custom")) return "public";
  if (bases.some(item => item.via === "tailscale")) return "tailscale";
  if (bases.some(item => item.via === "lan")) return "lan";
  if (!access.in_container && bases.some(item => item.via === "local")) return "local";
  if (access.public_url || access.tailscale?.mode === "funnel" || (access.tailscale?.installed && access.tailscale?.running)) {
    return "public";
  }
  return "lan";
}

/**
 * 桌面录音客户端接入引导。
 * 网络接入（局域网 / 令牌鉴权 / 公网 / Tailscale）统一在「网络接入」页签设置，
 * 这里只负责选地址、生成一次性授权链接；地址没准备好时给一句说明和跳转按钮。
 */
export function DesktopSetup({ platform: fixedPlatform, access, onCreated, onOpenNetwork, onRestart }: {
  platform?: DesktopPlatform;
  access: AccessStatus;
  onCreated: () => Promise<void>;
  onOpenNetwork: () => void;
  onRestart: () => Promise<void>;
}) {
  const { t } = useI18n();
  const { isOwner } = useConsole();
  const { toast, showError } = useToast();

  const [selectedPlatform, setSelectedPlatform] = useState<DesktopPlatform>("windows");
  const platform = fixedPlatform ?? selectedPlatform;
  const localBase = access.desktop_bases.find(item => item.via === "local")?.url ?? "";
  const lanBases = access.desktop_bases.filter(item => item.via === "lan");
  const tailscaleBases = access.desktop_bases.filter(item => item.via === "tailscale");
  const publicBases = access.desktop_bases.filter(item => item.via === "public" || item.via === "custom");
  const previewLanUrls = access.lan_urls.map(entry => entry.base || `http://${entry.ip}:${access.port}`);
  const ts = access.tailscale;

  const [mode, setMode] = useState<DesktopMode>(() => pickInitialMode(access));
  const [selectedLanUrl, setSelectedLanUrl] = useState(lanBases[0]?.url ?? "");
  const [selectedPublicUrl, setSelectedPublicUrl] = useState(publicBases[0]?.url ?? "");
  const [name, setName] = useState("");
  const [consoleAccess, setConsoleAccess] = useState(false);
  const [creating, setCreating] = useState(false);
  const [pairingUrl, setPairingUrl] = useState("");

  useEffect(() => {
    const pool = lanBases.map(item => item.url);
    if (pool.length > 0 && !pool.includes(selectedLanUrl)) {
      setSelectedLanUrl(pool[0]);
    } else if (pool.length === 0 && selectedLanUrl) {
      setSelectedLanUrl("");
    }
  }, [lanBases, selectedLanUrl]);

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

  const Icon = platform === "macos" ? Laptop : Monitor;

  const readyBase = mode === "local"
    ? localBase
    : mode === "lan"
      ? (lanBases.find(item => item.url === selectedLanUrl)?.url ?? lanBases[0]?.url ?? "")
      : mode === "tailscale"
        ? (tailscaleBases[0]?.url ?? "")
        : (publicBases.find(item => item.url === selectedPublicUrl)?.url ?? publicBases[0]?.url ?? "");

  const request = useRef(0);
  useEffect(() => {
    setPairingUrl("");
    setCreating(false);
    return () => { request.current += 1; };
  }, [platform, mode, readyBase, consoleAccess, isOwner]);

  const handleCreatePairing = async () => {
    if (!isOwner || creating || !readyBase) return;
    const id = ++request.current;
    setCreating(true);
    try {
      const res = await apiPost<{ url: string }>("/api/admin/desktop/pair", {
        platform,
        name: name.trim(),
        base: readyBase,
        console: consoleAccess,
      });
      if (id !== request.current) return;
      setPairingUrl(res.url);
      await onCreated();
      toast(t("一次性授权链接已生成"));
    } catch (err) {
      if (id === request.current) showError(err);
    } finally {
      if (id === request.current) setCreating(false);
    }
  };

  let blocker: { tone: "info" | "warn"; text: string } | null = null;
  if (!readyBase) {
    if (mode === "lan") {
      if (access.in_container) {
        blocker = {
          tone: "info",
          text: t("当前为容器部署，尚未设置宿主机局域网地址。请到「网络接入」填写 Docker 宿主机 IP 与映射端口。"),
        };
      } else if (access.host_locked) {
        blocker = {
          tone: "info",
          text: t("监听地址被环境变量 LOCKET_SERVER_HOST 固定，无法通过页面开启局域网接入。"),
        };
      } else if (previewLanUrls.length === 0) {
        blocker = {
          tone: "warn",
          text: t("当前未检测到本机局域网 IP，无法生成局域网配置；可切换上方接入方式为「公网（含 Funnel）」。"),
        };
      } else {
        blocker = {
          tone: "info",
          text: t("当前尚未开启局域网接入。请到「网络接入」开启并重启 Locket 服务后再回来生成授权链接。"),
        };
      }
    } else if (mode === "public") {
      blocker = {
        tone: "warn",
        text: t("公网接入尚未配置。请到「网络接入」启用令牌鉴权，并开启 Tailscale Funnel 或填写公网 HTTPS 地址。"),
      };
    } else {
      blocker = {
        tone: "info",
        text: t("当前接入方式还没有可用地址，请到「网络接入」完成配置。"),
      };
    }
  }

  return (
    <Card title={
      <span className="inline-flex items-center gap-2">
        <Icon className="h-4 w-4" aria-hidden="true" />
        {fixedPlatform ? t(platform === "macos" ? "接入 Mac 录音客户端" : "接入 Windows 录音客户端") : t("桌面客户端授权链接")}
      </span>
    }>
      <div className="space-y-5">
        {fixedPlatform && (
          <>
            {/* Step 1: Install desktop client (CLI primary, direct download secondary) */}
            <div className="space-y-2.5">
              <div className="space-y-1">
                <h3 className="m-0 text-sm font-semibold">{t("推荐：命令行一键安装（免系统安全拦截）")}</h3>
                <p className="m-0 text-xs text-[var(--text-muted)]">
                  {t(platform === "macos"
                    ? "在目标 Mac 的终端粘贴执行（支持多线程加速与增量秒级升级），自动安装到「应用程序」并保留已有配置与录音队列。"
                    : "在目标 Windows 的 PowerShell 粘贴执行（支持多线程加速与增量秒级升级），自动静默安装并保留已有配置与录音队列。")}
                </p>
              </div>
              <CopyBox text={CLI_INSTALL_COMMANDS[platform]} />
              <details className="lk-details">
                <summary>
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
              {t("同一台电脑可直接在桌面客户端选择「使用本机服务」，无需粘贴链接（若已开启令牌鉴权，则仍需生成授权链接）。连接其他电脑时，在下方生成一次性授权链接并粘贴进客户端即可。")}
            </p>
          </>
        )}

        {/* Step 2: Connection / pairing (owner-only) */}
        <div className={fixedPlatform ? "space-y-4 border-t border-[var(--border-hairline)] pt-4" : "space-y-4"}>
          {!isOwner ? (
            <Banner tone="warn">
              {t("仅本人（owner）可生成桌面端一次性授权链接。请联系系统所有者生成授权链接后再在客户端配对。")}
            </Banner>
          ) : (
            <>
              {!fixedPlatform && (
                <label className="block space-y-1.5">
                  <span className="text-sm font-medium">{t("客户端系统")}</span>
                  <select className="lk-input block w-full text-sm" value={platform}
                    onChange={event => setSelectedPlatform(event.target.value as DesktopPlatform)}>
                    <option value="windows">Windows</option>
                    <option value="macos">macOS</option>
                  </select>
                </label>
              )}
              <label className="block space-y-1.5">
                <span className="text-sm font-medium">{t("客户端接入地址")}</span>
                <select
                  className="lk-input block w-full text-sm"
                  value={mode}
                  onChange={event => {
                    const nextMode = event.target.value as DesktopMode;
                    setMode(nextMode);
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

              {blocker && (
                <Banner
                  tone={blocker.tone}
                  actions={
                    <Button type="button" size="sm" variant="primary" onClick={onOpenNetwork}>
                      {t("去网络接入设置")}
                    </Button>
                  }
                >
                  {blocker.text}
                </Banner>
              )}

              {readyBase && (
                <form
                  className="space-y-3"
                  onSubmit={event => {
                    event.preventDefault();
                    void handleCreatePairing();
                  }}
                >
                  {mode === "lan" && access.restart_needed.length > 0 && (
                    <Banner tone="warn" actions={
                      <Button type="button" size="sm" variant="primary" onClick={() => void onRestart()}>{t("重启服务")}</Button>
                    }>
                      {t("刚开启局域网接入，请先重启 Locket 服务后再从其他电脑连接。")}
                    </Banner>
                  )}

                  {mode === "lan" && lanBases.length > 1 && (
                    <label className="block space-y-1.5">
                      <span className="text-sm font-medium">{t("选择局域网地址")}</span>
                      <select
                        className="lk-input block w-full text-sm"
                        value={readyBase}
                        onChange={event => setSelectedLanUrl(event.target.value)}
                      >
                        {lanBases.map(item => (
                          <option key={item.url} value={item.url}>{item.url}</option>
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

                  <div className="space-y-2">
                    <CheckboxRow
                      checked
                      disabled
                      onChange={() => {}}
                      label={t("上传录音（必选）")}
                    />
                    <CheckboxRow
                      checked={consoleAccess}
                      onChange={setConsoleAccess}
                      label={t("访问管理后台（可选）")}
                    />
                  </div>

                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {mode === "local"
                      ? access.require_access_token
                        ? t("当前已开启令牌鉴权，本机客户端也需使用一次性授权链接；配对成功后将自动关闭后台内置麦克风（显示「已启用本地客户端」），默认使用桌面客户端录音。此地址仅限本机使用（127.0.0.1）。")
                        : t("同一台电脑可直接在桌面客户端选择「使用本机服务」，无需粘贴链接。若需要重新绑定，也可生成本机一次性授权链接（127.0.0.1）。")
                      : t("一次性授权链接包含接入凭据，请只提供给你管理的客户端。")}
                    {mode === "lan" && (" " + t("局域网 HTTP 会明文传输令牌，请仅在可信网络使用。"))}
                    {!access.network_enabled && (" " + t("当前已暂停网络录音，请在收音设置中恢复。"))}
                  </p>

                  <div className="flex flex-wrap items-center gap-2">
                    <Button type="submit" variant="primary" disabled={creating}>
                      <Link2 className="h-4 w-4" aria-hidden="true" />
                      {creating ? t("正在生成授权链接…") : t("生成一次性授权链接")}
                    </Button>
                    {fixedPlatform && mode === "public" && (
                      <Button type="button" size="sm" variant="ghost" onClick={onOpenNetwork}>
                        {t("管理公网与 Tailscale 设置")}
                      </Button>
                    )}
                  </div>

                  {pairingUrl && (
                    <div aria-live="polite" className="space-y-2 rounded-lg border border-[var(--ok-border,var(--border-hairline))] bg-[var(--bg-canvas)] p-3.5">
                      <Banner tone="info">
                        {t("当前仅签发一次性授权链接，客户端尚未配对或上传音频。")}
                      </Banner>
                      <CopyBox key={pairingUrl} label={t("一次性授权链接")} text={pairingUrl} />
                      <p className="m-0 text-xs text-[var(--text-muted)]">
                        {t("打开目标电脑上的 Locket 录音客户端，粘贴此授权链接并点击「配对并连接」。链接 10 分钟内有效，使用一次后立即失效。")}
                      </p>
                    </div>
                  )}

                  <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 text-xs text-[var(--text-muted)] space-y-1">
                    <div className="font-semibold text-[var(--text-primary)]">{t("配对与验证步骤")}</div>
                    <div>{t("1. 生成一次性授权链接：仅表示已签发配对凭据，客户端尚未接入。")}</div>
                    <div>{t("2. 客户端完成配对：在目标桌面客户端粘贴链接并配对后，设备才会出现在录音设备列表中。")}</div>
                    <div>{t("3. 首次上传音频：客户端开始录音并上传第一段音频后，状态才会显示「测试通过」。")}</div>
                  </div>
                </form>
              )}
            </>
          )}
        </div>
      </div>
    </Card>
  );
}
