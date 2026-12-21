import { AlertTriangle, RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";

export function BootScreen() {
  return (
    <div
      className="chat-canvas text-fg flex min-h-dvh flex-col items-center justify-center gap-4 px-6"
      role="status"
      aria-live="polite"
    >
      <div className="text-center">
        <div className="text-[15px] font-semibold tracking-[-0.01em]">Local Harness</div>
        <div className="text-fg-muted mt-1 text-xs">正在连接本地服务…</div>
      </div>
      <Spinner />
    </div>
  );
}

export function BootError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="bg-canvas text-fg flex min-h-dvh items-center justify-center px-4 py-10">
      <div
        role="alert"
        className="border-danger/30 bg-surface w-full max-w-md rounded-xl border p-5 shadow-[var(--shadow-modal)]"
      >
        <AlertTriangle aria-hidden="true" className="text-danger size-5" />
        <h1 className="text-fg mt-3 text-[15px] font-semibold">无法连接本地服务</h1>
        <p className="text-fg-muted mt-1.5 text-sm leading-6 break-words">{message}</p>
        <p className="text-fg-subtle mt-2 text-xs leading-5">
          请确认本地服务仍在运行，且浏览器访问的是它正在监听的 loopback 地址与端口。
        </p>
        <Button variant="primary" size="sm" className="mt-4" onClick={onRetry}>
          <RefreshCw aria-hidden="true" className="size-3.5" />
          重试连接
        </Button>
      </div>
    </div>
  );
}
