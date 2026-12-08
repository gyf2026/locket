import { useEffect, useState } from "react";
import { Download, Laptop, Monitor } from "lucide-react";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import type { AccessStatus } from "../lib/types";
import { viaLabel } from "./consoleHelpers";

export type DesktopPlatform = "macos" | "windows";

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

function downloadConfig(config: { name: string }) {
  const blob = new Blob([JSON.stringify(config, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = config.name + ".locket.json";
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
}

export function DesktopSetup({ platform, access, onCreated }: {
  platform: DesktopPlatform;
  access: AccessStatus;
  onCreated: () => Promise<void>;
}) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const bases = access.desktop_bases;
  const [base, setBase] = useState(bases[0]?.url ?? "");
  const [name, setName] = useState("");
  const [consoleAccess, setConsoleAccess] = useState(false);
  const [creating, setCreating] = useState(false);
  const selected = bases.find(item => item.url === base);
  const direct = selected?.via === "local" && !access.require_access_token;
  const Icon = platform === "macos" ? Laptop : Monitor;

  useEffect(() => {
    if (!bases.some(item => item.url === base)) setBase(bases[0]?.url ?? "");
  }, [base, bases]);

  return (
    <Card title={
      <span className="inline-flex items-center gap-2">
        <Icon className="h-4 w-4" aria-hidden="true" />
        {t(platform === "macos" ? "接入 Mac 录音客户端" : "接入 Windows 录音客户端")}
      </span>
    }>
      <div className="space-y-5">
        <div className="flex flex-wrap gap-2">
          {DOWNLOADS[platform].map((item, index) => (
            <a key={item.file} href={"/downloads/" + item.file}
              className={`lk-btn px-3 py-1.5 text-sm${platform === "windows" && index === 0 ? " lk-btn-primary" : ""}`}>
              <Download className="h-4 w-4" aria-hidden="true" /> {t(item.label)}
            </a>
          ))}
        </div>
        <p className="m-0 text-sm text-[var(--text-muted)]">
          {t("同一台电脑可直接在客户端选择「使用本机服务」。连接另一台设备时，下载下方配置并导入客户端。")}
        </p>
        <form className="space-y-3 border-t border-[var(--border-hairline)] pt-4" onSubmit={async event => {
          event.preventDefault();
          if (!selected || creating) return;
          setCreating(true);
          try {
            const config = await apiPost<{ name: string }>("/api/admin/desktop/config", {
              platform, name: name.trim(), base, console: consoleAccess,
            });
            downloadConfig(config);
            toast(t("接入配置已下载"));
            await onCreated();
          } catch (err) {
            showError(err);
          } finally {
            setCreating(false);
          }
        }}>
          <label className="block space-y-1.5">
            <span className="text-sm font-medium">{t("客户端接入地址")}</span>
            <select className="lk-input block w-full text-sm" value={base} onChange={event => {
              setBase(event.target.value);
              setConsoleAccess(false);
            }}>
              {bases.map(item => (
                <option key={item.url} value={item.url}>{viaLabel(item.via, t)} · {item.url}</option>
              ))}
            </select>
          </label>
          <label className="block space-y-1.5">
            <span className="text-sm font-medium">{t("设备名称（选填）")}</span>
            <input
              className="lk-input block w-full text-sm" value={name} pattern="[A-Za-z0-9_-]{1,24}"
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
              type="checkbox" checked={consoleAccess}
              onChange={event => setConsoleAccess(event.target.checked)}
            />
            <span>{t("访问管理后台（可选）")}</span>
          </label>
          <p className="m-0 text-xs text-[var(--text-muted)]">
            {direct ? t("本机访问无需令牌。")
              : t("下载的文件包含接入令牌，请只导入你管理的客户端。")}
            {selected?.via === "lan" && (" " + t("局域网 HTTP 会明文传输令牌，请仅在可信网络使用。"))}
            {!access.network_enabled && (" " + t("当前已暂停网络录音，请在收音设置中恢复。"))}
          </p>
          <Button type="submit" variant="primary" disabled={creating || !selected}>
            <Download className="h-4 w-4" aria-hidden="true" />
            {t(creating ? "正在生成配置…" : "生成并下载配置")}
          </Button>
        </form>
      </div>
    </Card>
  );
}
