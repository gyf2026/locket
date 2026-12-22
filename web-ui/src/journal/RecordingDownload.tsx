import { Download, Loader2 } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { ApiError, apiDownloadBlob } from "../lib/api";

export function RecordingDownload({ id }: { id: string }) {
  const { t } = useI18n();
  const { showError, toast } = useToast();
  const [busy, setBusy] = useState(false);

  async function download() {
    setBusy(true);
    try {
      const blob = await apiDownloadBlob(`/api/admin/conversation/audio?id=${encodeURIComponent(id)}`);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `locket-${id.slice(2)}.wav`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (error) {
      if (error instanceof ApiError && error.status === 410) {
        toast(t("原音已过期、缺失或损坏，无法完整导出"), true);
      } else {
        showError(error);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <Button size="sm" variant="ghost" disabled={busy} onClick={download}>
      {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
        : <Download className="h-3.5 w-3.5" aria-hidden="true" />}
      <span>{busy ? t("正在拼接录音…") : t("下载完整录音")}</span>
    </Button>
  );
}
