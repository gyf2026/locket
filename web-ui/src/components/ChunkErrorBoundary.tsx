import React, { Component, type ReactNode } from "react";
import { RefreshCw, RotateCcw } from "lucide-react";
import { useI18n } from "../i18n";
import { Banner } from "./Banner";
import { Button } from "./Button";
import { Card } from "./Card";
import { useConfirm } from "./ConfirmDialog";
import { isChunkLoadError } from "../lib/chunkLoadError";

interface InnerProps {
  resetKey: string;
  children: ReactNode;
  fallback: (error: Error, reset: () => void) => ReactNode;
}

interface InnerState {
  error: Error | null;
  retryCount: number;
}

class ErrorBoundaryInner extends Component<InnerProps, InnerState> {
  state: InnerState = { error: null, retryCount: 0 };

  static getDerivedStateFromError(error: Error): Partial<InnerState> {
    return { error };
  }

  componentDidUpdate(prevProps: InnerProps) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.error !== null) {
      this.setState({ error: null });
    }
  }

  reset = () => {
    this.setState((prev) => ({ error: null, retryCount: prev.retryCount + 1 }));
  };

  render() {
    if (this.state.error) {
      return this.props.fallback(this.state.error, this.reset);
    }
    return <React.Fragment key={this.state.retryCount}>{this.props.children}</React.Fragment>;
  }
}

export interface ChunkErrorBoundaryProps {
  resetKey?: string;
  hasDirty?: boolean;
  children: ReactNode;
}

export function ChunkErrorBoundary({
  resetKey = "",
  hasDirty = false,
  children,
}: ChunkErrorBoundaryProps) {
  const { t } = useI18n();
  const confirm = useConfirm();

  const handleReloadPage = async () => {
    if (hasDirty) {
      const ok = await confirm({
        title: t("刷新页面"),
        message: t("当前还有未保存的修改，刷新页面将丢失草稿。确定刷新？"),
        confirmLabel: t("刷新页面"),
        cancelLabel: t("继续编辑"),
        danger: true,
      });
      if (!ok) return;
    }
    window.location.reload();
  };

  return (
    <ErrorBoundaryInner
      resetKey={resetKey}
      fallback={(error, reset) => {
        const chunk = isChunkLoadError(error);
        return (
          <Card className="space-y-3">
            <Banner tone="warn">
              {chunk
                ? t("页面模块加载失败，可能是服务已更新或网络中断。")
                : t("页面渲染出现异常。")}
            </Banner>
            <div className="flex flex-wrap items-center gap-2">
              {!chunk && (
                <Button size="sm" variant="primary" onClick={reset}>
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("重试加载")}</span>
                </Button>
              )}
              <Button
                size="sm"
                variant={chunk ? "primary" : "default"}
                onClick={() => void handleReloadPage()}
              >
                <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("刷新页面")}</span>
              </Button>
            </div>
          </Card>
        );
      }}
    >
      {children}
    </ErrorBoundaryInner>
  );
}
