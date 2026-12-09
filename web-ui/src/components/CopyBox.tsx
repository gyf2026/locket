import { copyText } from "../lib/copyText";
import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { useI18n } from "../i18n";
import { Button } from "./Button";
import { useToast } from "./Toast";

export interface CopyBoxProps {
  text: string;
  label?: string;
  className?: string;
}

export function CopyBox({ text, label, className = "" }: CopyBoxProps) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await copyText(text);
      setCopied(true);
      toast(t("已复制"));
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      toast(t("复制失败,请手动选中复制"), true);
    }
  };

  return (
    <div className={`space-y-1.5 ${className}`.trim()}>
      {label && <div className="text-xs text-[var(--text-muted)]">{label}</div>}
      <div className="relative rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3">
        <pre className="m-0 overflow-x-auto pr-20 font-mono text-xs leading-relaxed whitespace-pre-wrap break-all">
          {text}
        </pre>
        <Button
          size="sm"
          onClick={handleCopy}
          className="absolute top-2 right-2"
        >
          {copied ? (
            <Check className="h-3.5 w-3.5 text-[var(--ok-fg)]" aria-hidden="true" />
          ) : (
            <Copy className="h-3.5 w-3.5" aria-hidden="true" />
          )}
          <span>{copied ? t("已复制") : t("复制")}</span>
        </Button>
      </div>
    </div>
  );
}
