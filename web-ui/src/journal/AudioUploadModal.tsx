import { useRef, useState } from "react";
import { FileAudio, Loader2, UploadCloud } from "lucide-react";
import { UploadResult } from "../components/UploadResult";
import type { IngestResult } from "../lib/types";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiIngestFile } from "../lib/api";
import { fmtBytes } from "../lib/format";

export interface AudioUploadModalProps {
  open: boolean;
  onClose: () => void;
  onUploaded?: () => void;
}

const ALLOWED_EXTS = new Set([".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm", ".mp4", ".aac"]);
const MAX_BYTES = 50 * 1024 * 1024;

function getExt(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot).toLowerCase() : "";
}

export function AudioUploadModal({ open, onClose, onUploaded }: AudioUploadModalProps) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [result, setResult] = useState<IngestResult | null>(null);
  const [uploading, setUploading] = useState(false);

  const validateAndPick = (file: File | undefined | null) => {
    if (!file || uploading) return;
    setResult(null);
    setSelectedFile(null);
    if (!ALLOWED_EXTS.has(getExt(file.name))) {
      toast(t("不支持该音频格式"), true);
      return;
    }
    if (file.size > MAX_BYTES) {
      toast(t("音频文件超过 50 MB 上限"), true);
      return;
    }
    setSelectedFile(file);
  };

  const handleUpload = async () => {
    if (!selectedFile) return;
    setUploading(true);
    try {
      const res = await apiIngestFile(selectedFile);
      setResult(res);
      setSelectedFile(null);
      onUploaded?.();
    } catch (err) {
      showError(err);
    } finally {
      setUploading(false);
    }
  };

  const handleClose = () => {
    if (uploading) return;
    setSelectedFile(null);
    setDragging(false);
    setResult(null);
    onClose();
  };

  return (
    <Modal
      open={open}
      hideCloseButton={uploading}
      onClose={handleClose}
      title={t("上传音频文件")}
      maxWidthClass="max-w-md"
      footer={
        <>
          <Button onClick={handleClose} disabled={uploading}>
            {result ? t("完成") : t("取消")}
          </Button>
          {!result && <Button
            variant="primary"
            onClick={handleUpload}
            disabled={!selectedFile || uploading}
          >
            {uploading && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
            <span>{uploading ? t("正在上传并入队…") : t("上传音频")}</span>
          </Button>}
        </>
      }
    >
      <div className="space-y-3">
        <div
          role="button"
          aria-disabled={uploading}
          tabIndex={uploading ? -1 : 0}
          onClick={() => !uploading && inputRef.current?.click()}
          onKeyDown={(e) => {
            if (!uploading && (e.key === "Enter" || e.key === " ")) {
              e.preventDefault();
              inputRef.current?.click();
            }
          }}
          onDragOver={(e) => {
            e.preventDefault();
            if (!uploading) setDragging(true);
          }}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false);
          }}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            if (!uploading) validateAndPick(e.dataTransfer.files?.[0]);
          }}
          className={`flex flex-col items-center justify-center rounded-xl border-2 border-dashed px-5 py-8 text-center transition-colors ${
            uploading
              ? "cursor-not-allowed opacity-50 border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35"
              : dragging
                ? "cursor-pointer border-[var(--accent)] bg-[var(--accent-soft)]/50"
                : "cursor-pointer border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35 hover:border-[var(--text-muted)]"
          }`}
        >
          <UploadCloud className="mb-2.5 h-8 w-8 text-[var(--accent)]" aria-hidden="true" />
          <div className="text-sm font-medium text-[var(--text-primary)]">
            {t("拖拽音频文件到此处，或点击选择文件")}
          </div>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            {t("支持 .wav、.mp3、.m4a、.ogg、.flac、.webm、.mp4、.aac，最大 50 MB。")}
          </p>
        </div>
        <input
          ref={inputRef}
          type="file"
          accept=".wav,.mp3,.m4a,.ogg,.flac,.webm,.mp4,.aac"
          className="hidden"
          disabled={uploading}
          onChange={(e) => {
            validateAndPick(e.target.files?.[0]);
            e.target.value = "";
          }}
        />

        {result && <UploadResult result={result} onView={handleClose} />}

        {selectedFile && (
          <div className="flex items-center gap-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2.5 text-sm">
            <FileAudio className="h-4 w-4 shrink-0 text-[var(--accent)]" aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate font-medium text-[var(--text-primary)]">
              {selectedFile.name}
            </span>
            <span className="shrink-0 text-xs text-[var(--text-muted)]">
              {fmtBytes(selectedFile.size)}
            </span>
          </div>
        )}
      </div>
    </Modal>
  );
}
