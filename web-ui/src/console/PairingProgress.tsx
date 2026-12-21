import { useEffect, useState } from "react";
import { Button } from "../components/Button";
import { CopyBox } from "../components/CopyBox";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";

interface SetupStatus {
  state: "waiting" | "paired" | "expired" | "unavailable";
  name?: string;
  online?: boolean;
  audio_received?: boolean;
  expires_at?: string;
}

export function PairingProgress({ setup, onDevices }: {
  setup: { url: string; setup_id?: string };
  onDevices: () => void;
}) {
  const { t, lang } = useI18n();
  const [status, setStatus] = useState<SetupStatus>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!setup.setup_id) return;
    const controller = new AbortController();
    let timer: number;
    const poll = async () => {
      try {
        const result = await apiPost<SetupStatus>("/api/admin/devices/setup/status",
          { setup_id: setup.setup_id }, undefined, controller.signal);
        if (controller.signal.aborted) return;
        setStatus(result);
        setFailed(false);
        if (result.audio_received || result.state === "expired" || result.state === "unavailable") return;
      } catch {
        if (controller.signal.aborted) return;
        setFailed(true);
      }
      timer = window.setTimeout(poll, 4000);
    };
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [setup.setup_id]);

  return (
    <div className="space-y-3 rounded-xl bg-[var(--bg-canvas)] p-3 text-sm">
      {(!status || status.state === "waiting") && <>
        <CopyBox text={setup.url} />
        <p>{t("连接设备热点，在「高级选项」粘贴自定义 OTA 地址并单独保存，再切回 Wi-Fi 页联网。请在 10 分钟内完成首次配对。")}</p>
      </>}
      <div role="status">
        {failed ? t("暂时无法刷新进度，正在重试。") :
          status?.state === "paired" ? <>
            <p>✓ {t("已配对")} · {status.name} · {status.online ? t("已连接") : t("无实时连接")}</p>
            <p>{status.audio_received ? t("已收到音频，转写结果请在记忆仓库查看。") : t("等待设备发送音频。请在设备端确认录音状态。")}</p>
          </> : status?.state === "expired" ? t("地址已过期，请重新生成。") :
          status?.state === "unavailable" ? t("地址已失效，请先核对已接入设备。") :
          status?.expires_at ? t("等待设备配对，有效期至 {0}", fmtTime(status.expires_at, lang)) : null}
      </div>
      <Button size="sm" onClick={onDevices}>{t("已接入设备")} →</Button>
    </div>
  );
}
