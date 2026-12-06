import { useI18n } from "../i18n";
import type { IngestResult } from "../lib/types";
import { Banner } from "./Banner";

export function UploadResult({ result, onView }: { result: IngestResult; onView?: () => void }) {
  const { t } = useI18n();
  return (
    <Banner tone={result.queued ? "ok" : "info"}>
      <p className="m-0 break-words">
        {result.queued
          ? t("{0} 已加入转写队列，共 {1} 段。", result.filename, result.queued_segments)
          : t("{0} 中未检测到可转写的语音，请检查文件或选择另一段录音。", result.filename)}
      </p>
      {result.transcript_date && (
        <a
          className="mt-1 inline-block underline underline-offset-2"
          href={`#/journal/timeline?${new URLSearchParams({ date: result.transcript_date, section: "transcript" })}`}
          onClick={onView}
        >
          {t("查看 {0} 的转写", result.transcript_date)}
        </a>
      )}
    </Banner>
  );
}
