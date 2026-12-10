import { useCallback, useRef, useState } from "react";
import { Button } from "./Button";
import { Modal } from "./Modal";
import { useI18n } from "../i18n";

export interface PasswordPromptOptions {
  title?: string;
  message?: string;
  confirmLabel?: string;
}

/**
 * 二次密码输入框(WP10c)：批量/范围删除超过 10 条时使用。
 * 返回用户输入的密码；取消返回 null。密码随请求体传给后端校验。
 */
export function usePasswordPrompt(): {
  prompt: (options?: PasswordPromptOptions) => Promise<string | null>;
  modal: React.ReactNode;
} {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<PasswordPromptOptions>({});
  const [value, setValue] = useState("");
  const resolverRef = useRef<((value: string | null) => void) | null>(null);

  const settle = useCallback((result: string | null) => {
    setOpen(false);
    const resolve = resolverRef.current;
    resolverRef.current = null;
    resolve?.(result);
  }, []);

  const prompt = useCallback((opts: PasswordPromptOptions = {}) => {
    setOptions(opts);
    setValue("");
    setOpen(true);
    return new Promise<string | null>((resolve) => {
      resolverRef.current = resolve;
    });
  }, []);

  const modal = (
    <Modal
      open={open}
      onClose={() => settle(null)}
      title={options.title ?? t("需要输入控制台密码")}
      maxWidthClass="max-w-md"
      footer={
        <>
          <Button onClick={() => settle(null)}>{t("取消")}</Button>
          <Button variant="danger" disabled={!value.trim()} onClick={() => settle(value)}>
            {options.confirmLabel ?? t("删除")}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-sm leading-relaxed text-[var(--text-primary)]">
          {options.message ?? t("一次删除超过 10 条记录，需要再次输入控制台访问密码。")}
        </p>
        <label className="block space-y-1">
          <span className="text-xs font-medium text-[var(--text-muted)]">{t("控制台访问密码")}</span>
          <input
            type="password"
            autoComplete="current-password"
            className="lk-input w-full text-sm"
            value={value}
            autoFocus
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && value.trim()) settle(value);
            }}
          />
        </label>
      </div>
    </Modal>
  );

  return { prompt, modal };
}
