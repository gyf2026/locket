import React, { useState } from "react";
import { KeyRound } from "lucide-react";
import { useI18n } from "../i18n";
import { getAdminToken, setAdminToken } from "../lib/api";
import { Button } from "./Button";
import { Card } from "./Card";

export interface TokenPromptProps {
  onSubmitted: () => void;
}

export function TokenPrompt({ onSubmitted }: TokenPromptProps) {
  const { t } = useI18n();
  const [value, setValue] = useState(() => getAdminToken());

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setAdminToken(value);
    onSubmitted();
  };

  return (
    <div className="mx-auto max-w-xl px-4 py-10">
      <Card
        title={
          <span className="inline-flex items-center gap-2">
            <KeyRound className="h-5 w-5 text-[var(--accent)]" aria-hidden="true" />
            <span>{t("需要令牌")}</span>
          </span>
        }
      >
        <div className="space-y-3 text-sm leading-relaxed text-[var(--text-primary)]">
          <p className="m-0">
            {t("这个请求不是从本机直接发来的(其他设备、HTTPS 隧道或 Docker),需要令牌。")}
          </p>
          <p className="m-0">
            {t("完整管理(填写密钥、确认云端服务、创建令牌):在电脑上运行 ")}
            <code className="rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 font-mono text-xs">
              {t("locket token add 我 --scope owner")}
            </code>
            {t(",Docker 里运行 ")}
            <code className="rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 font-mono text-xs">
              {t("docker compose exec locket locket token add 我 --scope owner")}
            </code>
            。
          </p>
          <p className="m-0">
            {t("只做日常管理(暂停收音、切换模型):用 ")}
            <code className="rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 font-mono text-xs">
              --scope read,admin
            </code>
            {t(" 的令牌。")}
          </p>
          <p className="m-0 text-xs text-[var(--text-muted)]">
            {t("令牌只保存在这个浏览器标签页里,关闭后失效。")}
          </p>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 flex flex-wrap items-center gap-2">
          <input
            type="password"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder="lk_…"
            autoComplete="off"
            className="lk-input min-w-56 flex-1"
          />
          <Button type="submit" variant="primary">
            {t("进入")}
          </Button>
        </form>
      </Card>
    </div>
  );
}
