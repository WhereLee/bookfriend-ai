import { Component, type ErrorInfo, type ReactNode } from "react";
import { RotateCcw } from "lucide-react";

import { BrandMark } from "@/components/BrandMark";
import { Button } from "@/components/ui/Button";

interface ErrorBoundaryState {
  error: Error | null;
}

export class ErrorBoundary extends Component<{ children: ReactNode }, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo): void {
    // React already reports the error; the fallback below offers recovery.
  }

  render(): ReactNode {
    if (!this.state.error) return this.props.children;
    const message = this.state.error.message || "未知界面错误";
    return (
      <div className="bg-canvas text-fg flex min-h-dvh items-center justify-center px-4 py-10">
        <div
          role="alert"
          className="border-danger/30 bg-surface w-full max-w-lg rounded-2xl border p-6 shadow-[var(--shadow-modal)]"
        >
          <div className="flex items-center gap-3">
            <BrandMark size="md" />
            <div>
              <div className="text-accent-strong text-[11px] font-semibold tracking-[0.14em] uppercase">
                Local Harness
              </div>
              <div className="text-fg-subtle text-[11px]">界面遇到意外错误</div>
            </div>
          </div>
          <h1 className="text-fg mt-5 text-lg font-semibold tracking-[-0.015em]">
            这个界面暂时无法继续渲染
          </h1>
          <p className="text-fg-muted mt-2 text-sm leading-6">
            会话与工具数据仍保存在本机，重新加载页面不会丢失。若问题持续出现，请查看本地服务日志。
          </p>
          <pre className="tool-pre mt-3 max-h-40 overflow-y-auto">{message}</pre>
          <div className="mt-4 flex flex-wrap gap-2">
            <Button variant="primary" onClick={() => window.location.reload()}>
              <RotateCcw aria-hidden="true" className="size-4" />
              重新加载页面
            </Button>
            <Button variant="ghost" onClick={() => window.location.reload()}>
              刷新当前地址
            </Button>
          </div>
        </div>
      </div>
    );
  }
}
